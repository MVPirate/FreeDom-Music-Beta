import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from httpx import ASGITransport, AsyncClient

from test_artist_catalog import source_track

with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
    import api
    import bot
    from backend import database as db, mini_playlist_import as imports, parser
    from backend import beta_import


URL = "https://music.yandex.ru/users/test/playlists/1"


def telegram_auth(user_id):
    values = {"auth_date": "1770000000", "user": json.dumps({"id": user_id, "first_name": "Test"})}
    data = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    key = hmac.digest(b"WebAppData", api.TELEGRAM_BOT_TOKEN.encode(), hashlib.sha256)
    values["hash"] = hmac.new(key, data.encode(), "sha256").hexdigest()
    return {"Authorization": "TWA " + urlencode(values)}


class MiniPlaylistImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.enterContext(patch.dict(os.environ, {"PUBLIC_BETA": "0"}))
        self.enterContext(patch.object(db, "DB_PATH", str(self.path / "music.db")))
        await db.init_db()
        self.http = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test", headers=telegram_auth(502),
        ))
        self.playlist = SimpleNamespace(
            title="Проверка", tracks=[source_track(i, f"Song {i}") for i in range(1, 5)],
            track_count=4, visibility="public",
        )
        self.enterContext(patch.object(parser, "get_yandex_client", return_value=SimpleNamespace(
            users_playlists=lambda **kwargs: self.playlist,
        )))

    async def preview(self):
        response = await self.http.post("/api/playlist-import/preview", json={"url": URL})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def publish_catalog_track(self):
        tracks, _, _ = parser.parse_yandex_import(URL)
        track = tracks[0]
        await db.save_yandex_metadata([track], None)
        owner = (await db.get_user(880))["id"]
        audio = self.path / "catalog.mp3"
        audio.write_bytes(b"catalog")
        await db.save_yandex_import(
            "1", owner, track["artist"], track["title"], 180, None, 0, None,
            audio=(str(audio), "https://music.yandex.ru/track/1", 320, 180), auto_approve=True,
        )

    async def test_invalid_private_and_unauthenticated(self):
        response = await self.http.get("/api/playlist-import", headers={"Authorization": "TWA invalid"})
        self.assertEqual(response.status_code, 401)
        for url in ("not a URL", "https://spotify.com/playlist/1", "https://music.yandex.ru/album/1"):
            response = await self.http.post("/api/playlist-import/preview", json={"url": url})
            self.assertEqual(response.status_code, 400)
            self.assertIn("Поделиться", response.json()["detail"])
        self.playlist.visibility = "private"
        response = await self.http.post("/api/playlist-import/preview", json={"url": URL})
        self.assertEqual(response.status_code, 400)
        self.assertIn("доступ по ссылке", response.json()["detail"])

    async def test_legacy_import_selects_100_newest_and_adds_catalog_matches(self):
        from test_beta_import import use_legacy_import_queue

        use_legacy_import_queue(self)
        self.enterContext(patch.dict(os.environ, {"PUBLIC_BETA": "1", "BETA_AUDIO_SEARCH": "1"}))
        self.playlist.tracks = [source_track(i, f"Song {i}") for i in range(1, 109)]
        self.playlist.track_count = 108
        for i, track in enumerate(self.playlist.tracks, 1):
            track.timestamp = datetime.fromtimestamp(1700000000 + (0 if i == 108 else i), timezone.utc).isoformat()
        await self.publish_catalog_track()
        preview = await self.preview()
        self.assertEqual((preview["total"], preview["ready"], preview["search"], preview["limited"]),
                         (108, 1, 100, 7))
        self.assertEqual(preview["search_order"], "recent")
        started = await self.http.post(f"/api/playlist-import/{preview['id']}/start", json={})
        self.assertEqual(started.status_code, 200, started.text)
        async with db.get_db() as conn, conn.execute(
            "SELECT source_id, state FROM mini_playlist_import_items WHERE batch_id = ?", (preview["id"],),
        ) as cursor:
            states = {row["source_id"]: row["state"] for row in await cursor.fetchall()}
        self.assertEqual({source for source, state in states.items() if state.startswith("beta_")},
                         {str(i) for i in range(8, 108)})
        self.assertEqual(states["1"], "done")
        self.assertEqual(states["108"], "limited")
        self.assertEqual((await beta_import.claim())["source_id"], "107")

    async def test_trusted_playlist_exceeds_beta_limits_but_waits_in_shared_queue(self):
        from test_beta_import import use_legacy_import_queue

        use_legacy_import_queue(self)
        self.enterContext(patch.dict(os.environ, {
            "PUBLIC_BETA": "1", "BETA_AUDIO_SEARCH": "1", "BETA_ACTIVE_IMPORTERS": "1", "BETA_UNIQUE_TASKS": "1",
        }))
        self.playlist.tracks = [source_track(i, f"Song {i}") for i in range(1, 502)]
        self.playlist.track_count = 501
        response = await self.http.post("/api/playlist-import/preview", json={"url": URL})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["search"], response.json()["limited"]), (100, 401))

        other = (await db.get_user(503))["id"]
        user = (await db.get_user(502))["id"]
        await beta_import.set_trusted_importer(502, granted=True)
        self.assertIsNone(await beta_import.quota_remaining(user))
        self.assertIsNotNone(await beta_import.trusted_importer(502))
        self.assertIsNone(await beta_import.trusted_importer(503))
        for headers in (telegram_auth(502), telegram_auth(503), {"Authorization": "TWA invalid"}):
            flags = await self.http.get("/api/beta", headers=headers)
            self.assertEqual(flags.status_code, 200)
            self.assertNotIn("trusted_import", flags.json())

        day = beta_import.datetime.now(beta_import.TIMEZONE).date().isoformat()
        async with db.get_db() as conn:
            await conn.executemany("INSERT INTO beta_quota VALUES (?, ?, ?, NULL, 'spent')",
                                   [(user, str(i), day) for i in range(1000, 1500)])
            await conn.commit()
        original_tracks = self.playlist.tracks
        self.playlist.tracks, self.playlist.track_count = [source_track(999, "Ordinary")], 1
        ordinary = await imports.fetch_preview(other, URL)
        await imports.start(other, ordinary["id"], None, None)
        self.playlist.tracks, self.playlist.track_count = original_tracks, 501
        preview = await self.preview()
        self.assertEqual((preview["total"], preview["search"]), (501, 501))
        await imports.start(user, preview["id"], None, None)
        async with db.get_db() as conn:
            state = await beta_import.one(conn, "SELECT state FROM beta_batches WHERE id=?", (preview["id"],))
            self.assertEqual(state["state"], "waiting")
        occupying_job = await beta_import.claim()
        self.assertEqual(occupying_job["source_id"], "999")
        self.assertTrue(await beta_import.cancel(other, ordinary["id"]))
        await beta_import.complete(occupying_job)
        job = await beta_import.claim()
        self.assertEqual(job["source_id"], "1")
        async with db.get_db() as conn:
            usage = await beta_import.quota_usage(conn, user, day)
            self.assertEqual(usage["total"], 501)
        await beta_import.set_trusted_importer(502, granted=False)
        self.assertEqual(await beta_import.quota_remaining(user), (0, 0))
        await beta_import.complete(job)
        self.assertIsNone(await beta_import.claim())
        status = (await imports.statuses(user, preview["id"]))[0]
        self.assertGreater(status["counts"]["limited"], 0)
        self.assertEqual(status["counts"]["queued"], 0)

    async def test_admin_can_grant_and_revoke_trusted_import_by_private_reply(self):
        panel = bot.Message.model_construct(chat=SimpleNamespace(type="private"))
        callback = SimpleNamespace(message=panel, from_user=SimpleNamespace(id=3210),
                                   answer=AsyncMock(), data="admin_moderators:add")
        prompt = SimpleNamespace(message_id=55)
        reply = SimpleNamespace(chat=panel.chat, from_user=callback.from_user, text="502",
                                reply_to_message=prompt, answer=AsyncMock())
        with (patch.object(bot, "ADMIN_ID", 3210),
              patch.object(bot, "trusted_import_prompt_id", None),
              patch.object(bot.Message, "answer", AsyncMock(return_value=prompt)),
              patch.object(bot.Message, "edit_text", AsyncMock()) as edit,
              patch.object(bot.bot, "send_message", AsyncMock()) as send):
            callback.from_user.id = 999
            await bot.process_admin_panel(callback)
            self.assertIsNone(bot.trusted_import_prompt_id)
            callback.from_user.id = 3210
            await bot.process_admin_panel(callback)
            reply.text = "-502"
            await bot.handle_text(reply)
            self.assertEqual(await beta_import.trusted_importer_ids(), [])
            reply.text = "502"
            await bot.handle_text(reply)
            self.assertEqual(await beta_import.trusted_importer_ids(), [502])
            self.assertEqual(send.await_args.args[0], 502)
            self.assertIn("безлимитный импорт", send.await_args.args[1])
            await bot.process_admin_panel(callback)
            await bot.handle_text(reply)
            send.assert_awaited_once()
            callback.data = "admin_moderators:remove:0:502"
            await bot.process_admin_panel(callback)
            self.assertEqual(await beta_import.trusted_importer_ids(), [])
            self.assertIn("отозван", edit.await_args.args[0])

            callback.data = "admin_moderators:add"
            await bot.process_admin_panel(callback)
            reply.text = "987"
            send.side_effect = bot.TelegramForbiddenError(method=None, message="Bot cannot initiate the conversation")
            await bot.handle_text(reply)
            self.assertIn("отправит /start", reply.answer.await_args.args[0])
            self.assertFalse((await beta_import.trusted_importer(987))["notified"])
            send.side_effect = None
            start = SimpleNamespace(from_user=SimpleNamespace(id=987, username=None, first_name="Test", last_name=None), chat=panel.chat, answer=AsyncMock())
            await bot.cmd_start(start, SimpleNamespace(args=None))
            self.assertTrue((await beta_import.trusted_importer(987))["notified"])
            self.assertTrue(start.answer.await_args.kwargs["reply_markup"].remove_keyboard)
            self.assertIn("«Открыть плеер»", start.answer.await_args.args[0])

    async def test_concurrent_start_and_worker_handoff(self):
        await self.publish_catalog_track()
        preview = await self.preview()
        user_id = (await db.get_user(502))["id"]
        self.assertEqual(preview["ready"], 1)
        self.assertEqual((await db.check_download_limit(user_id))["used"], 0)
        await db.reserve_downloads(user_id, (await db.check_download_limit(user_id))["limit"] - 2)
        url = f"/api/playlist-import/{preview['id']}"
        responses = await asyncio.gather(*[
            self.http.post(url + "/start", json={"new_title": "Мой импорт"}) for _ in range(2)
        ])
        self.assertTrue(all(result.status_code == 200 for result in responses))
        initial = responses[0].json()
        self.assertEqual(initial["playlist_id"], responses[1].json()["playlist_id"])
        self.assertEqual(initial["counts"], dict(ready=1, queued=2, moderation=0, waiting=0, limited=1, failed=0))
        self.assertTrue(initial["can_open"])
        self.assertEqual((await db.check_download_limit(user_id))["remaining"], 0)
        self.assertEqual(len(await db.get_user_playlists(user_id)), 1)
        self.assertEqual(len((await self.http.get(f"/api/playlists/{initial['playlist_id']}")).json()["tracks"]), 1)
        self.assertEqual((await self.http.get(url, headers=telegram_auth(999))).status_code, 404)
        self.assertEqual((await self.http.post(url + "/start", json={}, headers=telegram_auth(999))).status_code, 404)

        queue = bot.ImportQueue(2)
        audio = self.path / "moderation.mp3"
        audio.write_bytes(b"moderation")

        async def fake_audio_search(task):
            if task["source_id"] == "2":
                await beta_import.complete(task, (str(audio), "https://music.yandex.ru/track/2", 320, 180))
            else:
                await beta_import.complete(task, retry=300)

        with (patch.object(bot, "download_queue", queue),
              patch.object(bot, "process_beta_recording", fake_audio_search),
              patch.dict(os.environ, {"YANDEX_IMPORT_HITMO_RESERVE": "0"})):
            worker = asyncio.create_task(bot.download_worker(queue))
            try:
                for _ in range(100):
                    current = (await self.http.get(url)).json()
                    if current["counts"]["moderation"] and current["counts"]["waiting"]:
                        break
                    await asyncio.sleep(.02)
                self.assertEqual(current["counts"], dict(ready=1, queued=0, moderation=1, waiting=1, limited=1, failed=0))
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

        self.assertEqual((await db.check_download_limit(user_id))["remaining"], 0)
        self.assertEqual(await imports.pending_items(), [])
        async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test",
                               headers=telegram_auth(502)) as reopened:
            self.assertEqual((await reopened.get("/api/playlist-import")).json()["batches"][0], current)
            pending = (await db.get_pending_tracks())[0]
            await db.update_track_status(pending["id"], "approved", (await db.get_user(880))["id"])
            next_status = (await reopened.get(url)).json()
            self.assertEqual(next_status["counts"]["ready"], 2)
            self.assertEqual(next_status["counts"]["moderation"], 0)

    async def test_exhausted_quota_still_adds_catalog_to_likes(self):
        await self.publish_catalog_track()
        preview = await self.preview()
        user_id = (await db.get_user(502))["id"]
        quota = (await db.check_download_limit(user_id))["limit"]
        await db.reserve_downloads(user_id, quota)
        someone_else = (await db.get_user(503))["id"]
        playlist = await db.create_user_playlist(someone_else, "Чужой")
        url = f"/api/playlist-import/{preview['id']}/start"
        forbidden = await self.http.post(url, json={"playlist_id": playlist["id"]})
        self.assertEqual(forbidden.status_code, 404)
        response = await self.http.post(url, json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["counts"]["limited"], 3)
        self.assertTrue(response.json()["can_open"])
        self.assertEqual(len((await self.http.get("/api/likes")).json()["tracks"]), 1)
        self.assertEqual((await db.check_download_limit(user_id))["used"], quota)



    async def test_unfinished_worker_lease_can_be_reclaimed(self):
        preview = await self.preview()
        user_id = (await db.get_user(502))["id"]
        await imports.start(user_id, preview["id"], None, None)
        first = await beta_import.claim()
        with patch.object(beta_import, "time", return_value=beta_import.time() + beta_import.LEASE + 1):
            recovered = [await beta_import.claim() for _ in range(3)]
            current = next(item for item in recovered if item["source_id"] == first["source_id"])
            self.assertNotEqual(first["token"], current["token"])
            self.assertFalse(await beta_import.complete(first))
            await asyncio.gather(beta_import.complete(current), beta_import.complete(current))
        self.assertEqual((await db.check_download_limit(user_id))["remaining"], 1)
