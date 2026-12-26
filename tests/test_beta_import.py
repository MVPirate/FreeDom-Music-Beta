import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from test_artist_catalog import source_track
from test_mini_playlist_import import URL, api, bot, db, imports, parser, telegram_auth
from backend import beta, beta_import


def use_legacy_import_queue(test):
    # Seed batches using the pre-card import path while exercising the real queue and workers.
    test.enterContext(patch.object(imports, "saves_link_cards", return_value=False))


class SharedBetaImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self, *, legacy=True):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.enterContext(patch.object(db, "DB_PATH", str(self.path / "beta.db")))
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1", "BETA_AUDIO_SEARCH": "1",
                                                   "BETA_ACTIVE_IMPORTERS": "10", "BETA_UNIQUE_TASKS": "50"}))
        if legacy:
            use_legacy_import_queue(self)
        self.enterContext(patch.object(beta.shutil, "disk_usage", return_value=SimpleNamespace(free=4 * 1024**3)))
        self.enterContext(patch("logging.Logger.info"))
        await db.init_db()
        self.http = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test"))

    def request(self, telegram_id, method, suffix, **kwargs):
        return self.http.request(method, "/api/playlist-import" + suffix, headers=telegram_auth(telegram_id), **kwargs)

    async def draft(self, telegram_id, ids, *, dates=None):
        account = await db.get_user(telegram_id)
        tracks = []
        for index, source_id in enumerate(ids):
            entry = {
                "source_id": str(source_id), "title": f"Track {source_id}", "artist": "Artist",
                "duration": 180, "recording": [str(source_id), f"Track {source_id}", 180000, "[]", None],
                "releases": [],
            }
            if dates:
                entry["added_at"] = dates[index]
            tracks.append(entry)
        await db.save_yandex_metadata(tracks, None)
        async with db.get_db() as conn:
            batch_id = uuid4().hex
            await conn.execute("""
                INSERT INTO mini_playlist_imports (id, user_id, title, total, duplicates, unavailable, preview, created)
                VALUES (?, ?, 'Beta test', ?, 0, 0, ?, ?)
            """, (batch_id, account["id"], len(tracks), json.dumps(tracks), imports.time()))
            await conn.commit()
        return account["id"], batch_id

    async def rows(self, sql, args=()):
        async with db.get_db() as conn:
            return [tuple(row) for row in await beta_import.rows(conn, sql, args)]

    async def start(self, telegram_id, batch_id, body=None):
        response = await self.request(telegram_id, "POST", f"/{batch_id}/start", json=body or {})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def audio(self, token):
        path = self.path / f"{token}.mp3"
        path.write_bytes(b"fake audio")
        return str(path), "https://music.yandex.ru/track/1", 320, 180

    async def test_external_search_ticket_publishes_and_reuses_one_recording(self):
        from backend import external_catalog, external_streams

        page = "https://soundcloud.com/scottbuckley/life-in-silico-cc-by"
        entry = dict(source_id="sc:scottbuckley/life-in-silico-cc-by", soundcloud_page=page,
                     artist="Scott Buckley", title="Life In Silico", duration=236)
        route = "/api/search/external"
        headers = telegram_auth(700)
        with (patch.dict(os.environ, {"BETA_EXTERNAL_STREAMS": "1"}),
              patch.object(external_catalog, "search", AsyncMock(return_value=[entry]))):
            response = await self.http.get(route, params={"q": "Life In Silico"}, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            row, = response.json()["tracks"]
            self.assertNotIn("soundcloud_page", row)
            payload = {"ticket": row["ticket"]}
            self.assertEqual((await self.http.post(route, json=payload, headers=telegram_auth(701))).status_code, 400)
            response = await self.http.post(route, json=payload, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            batch = response.json()
            self.assertTrue(batch["in_progress"])

            job = await beta_import.claim()
            self.assertEqual(job["soundcloud_page"], page)
            await beta_import.complete(job, external_source=("soundcloud", page))
            result = await self.http.get("/api/playlist-import/" + batch["id"], headers=headers)
            track = result.json()["ready_track"]
            self.assertEqual(track["title"], entry["title"])
            self.assertEqual(await external_streams.widget_page(track["id"]), page)

            other_headers = telegram_auth(701)
            response = await self.http.get(route, params={"q": "Life In Silico"}, headers=other_headers)
            payload = {"ticket": response.json()["tracks"][0]["ticket"]}
            response = await self.http.post(route, json=payload, headers=other_headers)
            self.assertEqual(response.json()["ready_track"]["id"], track["id"])
            self.assertIsNone(await beta_import.claim())

    def test_soundcloud_accepts_license_suffix_but_requires_full_duration_and_version(self):
        from backend import downloader, external_streams

        page = "https://soundcloud.com/scottbuckley/life-in-silico-cc-by"
        job = {"artist": "Scott Buckley", "title": "Life In Silico", "duration": 236}
        metadata = {"reason": "title_mismatch", "source_title": "Life In Silico (CC-BY)",
                    "source_artist": "Scott Buckley", "source_duration": 236.36, "source_has_full_format": True}

        def inspect(_page, _match, *, details):
            details.update(metadata)
            return "mismatch"

        with (patch.object(downloader, "_sc_search", return_value=[{"webpage_url": page}]),
              patch.object(downloader, "inspect_soundcloud_metadata", side_effect=inspect)):
            self.assertEqual(external_streams._find_exact_soundcloud(job), ("soundcloud", page))
            metadata["source_has_full_format"] = False
            self.assertIsNone(external_streams._find_exact_soundcloud(job))
            metadata.update(source_has_full_format=True, source_duration=30)
            self.assertIsNone(external_streams._find_exact_soundcloud(job))
            metadata.update(source_duration=236, source_title="Life In Silico (Live) (CC-BY)")
            self.assertIsNone(external_streams._find_exact_soundcloud(job))

    async def test_soundcloud_precedes_hitmo_and_unconfirmed_sources_go_to_review(self):
        from backend import external_streams

        soundcloud = ("soundcloud", "https://soundcloud.com/artist/track")
        hitmo = ("hitmo", "https://ru.hitmox.net/song/123")
        with (patch.dict(os.environ, {"BETA_EXTERNAL_STREAMS": "1"}),
              patch.object(external_streams, "_find_exact_soundcloud", return_value=soundcloud) as sc,
              patch.object(external_streams, "_find_exact_hitmo", return_value=hitmo) as hm,
              patch.object(external_streams, "_widget_identity", return_value=("42", "Artist")) as identity):
            self.assertEqual(await external_streams.find_exact_source({}), soundcloud)
            hm.assert_not_called()
            sc.return_value = None
            self.assertEqual(await external_streams.find_exact_source({}), hitmo)
            hm.return_value = None
            self.assertIsNone(await external_streams.find_exact_source({}))

            _, batch = await self.draft(700, [123])
            await self.start(700, batch)
            job = await beta_import.claim()
            await beta_import.complete(job, external_source=soundcloud)
            track, = await self.rows("SELECT id FROM tracks WHERE status='approved' AND file_path IS NULL")
            response = await self.http.get(f"/api/get_stream_url/{track[0]}", headers=telegram_auth(700))
            self.assertEqual(response.json()["soundcloud_widget"], soundcloud[1])
            identity.return_value = ("1065730321", "Artist")
            response = await self.http.get(f"/api/get_stream_url/{track[0]}", headers=telegram_auth(700))
            self.assertEqual(response.status_code, 404)

            user, second = await self.draft(701, [124])
            await self.start(701, second)
            job = await beta_import.claim()
            await beta_import.complete(job, retry_reason="not_found")
            self.assertEqual((await imports.statuses(user, second))[0]["counts"]["moderation"], 1)

    async def test_legacy_yandex_stream_is_not_served_or_downloaded(self):
        from backend import external_streams

        with (patch.dict(os.environ, {"BETA_EXTERNAL_STREAMS": "1", "BETA_EXTERNAL_YANDEX": "1"}),
              patch.object(external_streams, "_find_exact_soundcloud", return_value=None),
              patch.object(external_streams, "_find_exact_hitmo", return_value=("hitmo", "page")) as hitmo):
            user, batch = await self.draft(700, [123])
            await self.start(700, batch)
            job = await beta_import.claim()
            self.assertEqual(await external_streams.find_exact_source(job), ("hitmo", "page"))
            hitmo.return_value = None
            self.assertIsNone(await external_streams.find_exact_source(job))
            await beta_import.complete(job, external_source=("yandex", "https://music.yandex.ru/track/444"))
            track, = await self.rows("SELECT id, file_path FROM tracks WHERE status='approved'")
            self.assertIsNone(track[1])
            response = await self.http.get(f"/api/get_stream_url/{track[0]}", headers=telegram_auth(700))
            self.assertEqual(response.status_code, 404, response.text)
            signed = api.generate_stream_token(track[0], user)
            response = await self.http.get(f"/api/stream/{track[0]}?{signed}")
            self.assertEqual(response.status_code, 404, response.text)
            with (patch("backend.downloader.download_track_smart", new=AsyncMock(return_value=(None, None, None))),
                  patch("backend.downloader.search_yandex_direct", new=AsyncMock()) as direct):
                record = await db.get_track_by_id(track[0])
                async with external_streams.delivery_file(record) as path:
                    self.assertIsNone(path)
                direct.assert_not_awaited()

    async def test_external_track_settles_without_audio_and_uses_stream_gateway(self):
        from backend import external_streams

        with patch.dict(os.environ, {"BETA_EXTERNAL_STREAMS": "1"}):
            user, batch = await self.draft(700, [123])
            await self.start(700, batch)
            job = await beta_import.claim()
            page = "https://ru.hitmox.net/song/123"
            await beta_import.complete(job, external_source=("hitmo", page))
            status = (await imports.statuses(user, batch))[0]
            self.assertEqual(status["counts"]["ready"], 1)
            rows = await self.rows("SELECT id, file_path FROM tracks WHERE status='approved'")
            self.assertEqual(len(rows), 1)
            track, file_path = rows[0]
            self.assertIsNone(file_path)
            direct = "https://cdn16.deliciousoranges.com/test.mp3"
            with patch.object(external_streams, "_resolve_hitmo", return_value=direct):
                response = await self.http.get(f"/api/get_stream_url/{track}", headers=telegram_auth(700))
                self.assertEqual(response.json()["url"], direct)
                signed = api.generate_stream_token(track, user)
                response = await self.http.get(f"/api/stream/{track}?{signed}")
                self.assertEqual((response.status_code, response.headers["Location"]), (307, direct))
            record = await db.get_track_by_id(track)

            async def download(_track, *, uploads_dir, candidate_match, **_kwargs):
                candidate_match.confirmed = True
                path = uploads_dir / "download.mp3"
                path.write_bytes(b"fixture")
                return str(path), None, page

            with patch("backend.downloader.download_track_smart", new=AsyncMock(side_effect=download)) as downloader:
                async with external_streams.delivery_file(record) as path:
                    self.assertTrue(Path(path).is_file())
                self.assertFalse(Path(path).exists())
                downloader.assert_awaited_once()
            self.assertIsNone((await db.get_track_by_id(track))["file_path"])


    async def test_legacy_quota_and_activity_follow_shared_publication_and_refund(self):
        user, first = await self.draft(700, [801, 802])
        _, second = await self.draft(701, [801])
        await self.start(700, first)
        await self.start(701, second)

        async def profile():
            response = await self.http.get("/api/profile", headers=telegram_auth(700))
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        self.assertEqual(await beta_import.quota_remaining(user), (beta_import.DAY_LIMIT - 2, beta_import.BETA_LIMIT - 2))
        self.assertEqual(await imports.recent_activity(), [])
        jobs = [await beta_import.claim(), await beta_import.claim()]
        shared = next(job for job in jobs if job["source_id"] == "801")
        other = next(job for job in jobs if job["source_id"] == "802")
        await beta_import.complete(shared, self.audio("shared"), approved=True)
        async with db.get_db() as conn:
            await beta_import.settle(conn, other["source_id"])
            await conn.execute("UPDATE users SET points = points - 1 WHERE id=?", (user,))
            await conn.execute("INSERT INTO transactions(user_id, amount, reason) VALUES (?, -1, 'spent')", (user,))
            await conn.execute("""
                INSERT INTO transactions(user_id, amount, reason, created_at) VALUES (?, 999, 'old', '2000-01-01')
            """, (user,))
            await conn.commit()
        result = await profile()
        self.assertNotIn("import_quota", result)
        self.assertEqual(await beta_import.quota_remaining(user), (beta_import.DAY_LIMIT - 1, beta_import.BETA_LIMIT - 1))
        self.assertGreater(result["points_earned_today"], result["points"])
        self.assertLess(result["points_earned_today"], 999)
        events = await imports.recent_activity()
        self.assertEqual([(row["title"], row["source"], row["published"]) for row in events],
                         [("Track 801", "yandex", 1)])
        self.assertEqual((await imports.statuses(user, first))[0]["counts"]["ready"], 1)
        _, duplicate = await self.draft(702, [801])
        await self.start(702, duplicate)
        self.assertEqual([row["published"] for row in await imports.recent_activity()], [0, 1])
        with patch.object(beta_import, "BETA_LIMIT", 501):
            self.assertEqual((await beta_import.quota_remaining(user))[1], 500)
        async with db.get_db() as conn:
            await conn.executemany("INSERT INTO transactions(user_id, amount, reason, created_at) VALUES (?, ?, 'test', ?)",
                                   [(user, 100, '2040-01-01 18:59:59'), (user, 2, '2040-01-01 19:00:00'),
                                    (user, 3, '2040-01-02 18:59:59'), (user, 100, '2040-01-02 19:00:00')])
            await conn.commit()
        local_day = datetime(2040, 1, 2, tzinfo=beta_import.TIMEZONE)
        with patch.object(db, "datetime", wraps=datetime) as clock:
            clock.now.return_value = local_day
            self.assertEqual(await db.points_earned_today(user), 5)

    async def test_approval_after_cancelling_destination_still_records_catalog_publication(self):
        user, batch = await self.draft(700, [810])
        await self.start(700, batch)
        job = await beta_import.claim()
        await beta_import.complete(job, self.audio("cancelled-review"))
        self.assertEqual(await imports.recent_activity(), [])
        track, = await self.rows("SELECT track_id FROM beta_recording_jobs WHERE source_id='810'")
        self.assertTrue(await beta_import.cancel(user, batch))
        await db.update_track_status(track[0], "approved", None)
        self.assertEqual((await imports.statuses(user, batch))[0]["counts"]["ready"], 0)
        events = await imports.recent_activity()
        self.assertEqual([(row["title"], row["published"]) for row in events], [("Track 810", 1)])

    async def test_beta_tries_direct_yandex_after_hitmo_miss_but_respects_source_pause(self):
        state = SimpleNamespace(claim=lambda scope: "lease", release=lambda scope, token: None)
        path, url, _, _ = self.audio("direct-beta")
        for i, issue in enumerate(("hitmo_not_found", "negative_cache_hit", "rate_limited", "timeout"), 1):
            user, batch = await self.draft(700 + i, [100 + i])
            await self.start(700 + i, batch)
            job = await beta_import.claim()
            with (patch.object(bot, "UPLOADS_DIR", self.path),
                  patch.object(bot, "catalog_state", return_value=state),
                  patch.object(bot.fkcensor, "download_replacement", AsyncMock(return_value=(None, None, None))),
                  patch.object(bot, "download_track_smart", AsyncMock(return_value=(None, issue, None))),
                  patch.object(bot, "search_yandex_direct", AsyncMock(return_value={"path": path, "url": url})) as direct,
                  patch.object(bot, "get_audio_info", return_value=(320, 180)),
                  patch.object(bot, "fix_audio_tags")):
                await bot.process_beta_recording(job)
            status = (await imports.statuses(user, batch))[0]["counts"]
            if i <= 2:
                direct.assert_awaited_once()
                self.assertEqual(status["ready"], 1)
            else:
                direct.assert_not_awaited()
                self.assertEqual(status["waiting"], 1)

    async def test_future_retries_release_batch_and_global_search_slots(self):
        size = beta_import.PORTION
        self.enterContext(patch.dict("os.environ", {"BETA_UNIQUE_TASKS": str(size)}))
        account, batch = await self.draft(601, range(1, size + 2))
        await self.start(601, batch)
        first_jobs = [await beta_import.claim() for _ in range(size)]
        self.assertEqual([job["source_id"] for job in first_jobs], list(map(str, range(1, size + 1))))
        self.assertIsNone(await beta_import.claim())
        now = beta_import.time()
        delay = 86400
        with patch.object(beta_import, "time", return_value=now):
            for job in first_jobs:
                await beta_import.complete(job, retry=delay, retry_reason="source_cooldown")
            next_job = await beta_import.claim()
            self.assertEqual(next_job["source_id"], str(size + 1))
            self.assertIsNone(await beta_import.claim())
            command = SimpleNamespace(args=None)
            admin = SimpleNamespace(from_user=SimpleNamespace(id=999), answer=AsyncMock())
            with patch.object(bot, "ADMIN_ID", 999):
                await bot.cmd_import_queue(admin, command)
            self.assertIn(f"Ждут повтора — {size}", admin.answer.await_args.args[0])
            self.assertIn("В работе — 1", admin.answer.await_args.args[0])
            health = await beta_import.queue_health()
            self.assertEqual(health["retry_reasons"], {"source_cooldown": size})
            self.assertIsNotNone(health["oldest_active_seconds"])
            self.assertEqual(await self.rows(
                "SELECT COUNT(*) FROM beta_recording_jobs WHERE state='queued' AND attempts=1 AND retry_at=?",
                (now + delay,),
            ), [(size,)])
            self.assertEqual(await self.rows(
                "SELECT COUNT(*) FROM beta_quota WHERE user_id=? AND state='reserved'", (account,),
            ), [(size + 1,)])
            await beta_import.complete(next_job)
            self.assertEqual((await beta_import.queue_health())["failed"], 1)
        with patch.object(beta_import, "time", return_value=now + delay):
            retry = await beta_import.claim()
            health = await beta_import.queue_health()
            self.assertEqual((health["failed"], health["retry_reasons"]), (0, {}))
        self.assertEqual((retry["source_id"], retry["attempt"]), ("1", 2))

    async def test_timeout_retry_can_succeed(self):
        user, batch = await self.draft(711, [111])
        await self.start(711, batch)
        first = await beta_import.claim()
        await beta_import.complete(first, retry=1, retry_reason="timeout")
        await beta_import.complete(first, retry=1, retry_reason="timeout")
        self.assertEqual(await self.rows("SELECT timeouts FROM beta_recording_review"), [(1,)])
        self.assertEqual(await db.get_pending_tracks(), [])
        with patch.object(beta_import, "time", return_value=beta_import.time() + 2):
            retry = await beta_import.claim()
            self.assertEqual(retry["attempt"], 2)
            await beta_import.complete(retry, self.audio("retry"), approved=True)
        self.assertEqual((await imports.statuses(user, batch))[0]["counts"]["ready"], 1)
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [("spent",)])

    async def test_only_consecutive_timeouts_trigger_review(self):
        user, batch = await self.draft(716, [118])
        await self.start(716, batch)
        now = beta_import.time()
        for offset, reason in enumerate(("timeout", "job_busy", "source_limit", "timeout", "timeout")):
            with patch.object(beta_import, "time", return_value=now + 2 * offset):
                job = await beta_import.claim()
                await beta_import.complete(job, retry=1, retry_reason=reason)
                self.assertEqual(len(await db.get_pending_tracks()), int(offset == 4))
        self.assertEqual((await imports.statuses(user, batch))[0]["counts"]["moderation"], 1)

    async def test_review_uses_recording_id_and_other_tracks_keep_running(self):
        user, batch = await self.draft(714, [114, 115, 116])
        async with db.get_db() as conn:
            await conn.execute("""
                UPDATE mini_playlist_imports SET preview = (
                    SELECT json_group_array(json_set(value, '$.title', 'Same title')) FROM json_each(preview)
                ) WHERE id = ?
            """, (batch,))
            await conn.commit()
        await self.start(714, batch)
        first = await beta_import.claim()
        await beta_import.complete(first, retry_reason="not_found")
        second = await beta_import.claim()
        await beta_import.complete(second, retry_reason="not_found")
        third = await beta_import.claim()
        await beta_import.complete(third, self.audio("third-version"), approved=True)
        result = (await imports.statuses(user, batch))[0]["counts"]
        self.assertEqual((result["ready"], result["moderation"]), (1, 2))
        self.assertEqual(await self.rows("""
            SELECT s.source_id FROM yandex_import_submissions s JOIN tracks t ON t.id = s.track_id
            WHERE t.status = 'pending' ORDER BY s.source_id
        """), [("114",), ("115",)])

    async def test_removed_destination_keeps_reservation_for_other_playlist(self):
        user, first_batch = await self.draft(715, [117])
        first = await self.start(715, first_batch, {"new_title": "Removed"})
        await beta_import.complete(await beta_import.claim(), retry_reason="not_found")
        _, second_batch = await self.draft(715, [117])
        second = await self.start(715, second_batch, {"new_title": "Kept"})
        self.assertTrue(await db.delete_user_playlist(first["playlist_id"]))
        pending, = await db.get_pending_tracks()
        path, _, bitrate, duration = self.audio("kept")
        await db.replace_track_file(pending["id"], path, bitrate, duration)
        await db.update_track_status(pending["id"], "approved", None)
        self.assertEqual(await self.rows("SELECT batch_id, state FROM beta_quota"), [(second_batch, "spent")])
        self.assertEqual(await self.rows("SELECT playlist_id FROM playlist_tracks"), [(second["playlist_id"],)])
        self.assertEqual((await imports.statuses(user, first_batch))[0]["counts"]["cancelled"], 1)

    async def test_second_timeout_in_new_process_and_rejection(self):
        user, batch = await self.draft(712, [112])
        await self.start(712, batch)
        first = await beta_import.claim()
        await beta_import.complete(first, retry=60, retry_reason="timeout")
        script = """
import asyncio
import sys
from backend import beta_import as imports, database as db
db.DB_PATH = sys.argv[1]
now = imports.time() + 61
imports.time = lambda: now
async def run():
    await db.init_mini_app_schema()
    retry = await imports.claim()
    assert retry["attempt"] == 2, retry
    await imports.complete(retry, retry=60, retry_reason="timeout")
    assert await imports.claim() is None
asyncio.run(run())
"""
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, db.DB_PATH, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"},
        )
        try:
            stdout, stderr = await asyncio.wait_for(child.communicate(), timeout=90)
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
        self.assertEqual(child.returncode, 0, (stdout, stderr))
        pending, = await db.get_pending_tracks()
        self.assertEqual((await beta_import.manual_review_details(pending["id"]))["reason"], "two_timeouts")
        user2, batch2 = await self.draft(713, [112])
        await self.start(713, batch2, {"new_title": "Second"})
        for owner, imported in ((user, batch), (user2, batch2)):
            self.assertEqual((await imports.statuses(owner, imported))[0]["counts"]["moderation"], 1)
        self.assertTrue(await db.delete_track(pending["id"], pending_only=True))
        for owner, imported in ((user, batch), (user2, batch2)):
            self.assertEqual((await imports.statuses(owner, imported))[0]["counts"]["failed"], 1)
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [])

    async def test_definitive_miss_shared_by_three_playlists_and_ordinary_moderation(self):
        destinations = []
        for telegram_id in (721, 722, 723):
            user, batch = await self.draft(telegram_id, [121])
            await self.start(telegram_id, batch, {"new_title": "Destination"})
            destinations.append((telegram_id, user, batch))
        job = await beta_import.claim()
        state = SimpleNamespace(claim=lambda scope: "lease", release=lambda scope, token: None)
        with (patch.object(bot, "UPLOADS_DIR", self.path),
              patch.object(bot, "catalog_state", return_value=state),
              patch.object(bot.fkcensor, "download_replacement", AsyncMock(return_value=(None, None, None))),
              patch.object(bot, "download_track_smart", AsyncMock(return_value=(None, "hitmo_not_found", None))),
              patch.object(bot, "search_yandex_direct", AsyncMock(return_value=None))):
            await asyncio.gather(bot.process_beta_recording(job), bot.process_beta_recording(job))
        pending, = await db.get_pending_tracks()
        track_id = pending["id"]
        self.assertIsNone(await beta_import.claim())
        for telegram_id, user, batch in destinations:
            response = await self.request(telegram_id, "GET", f"/{batch}")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["counts"]["moderation"], 1)
            message = SimpleNamespace(answer=AsyncMock())
            await bot.send_beta_import_status(message, user, batch)
            self.assertIn("На модерации — 1", message.answer.await_args.args[0])

        admin_id = 999
        admin = SimpleNamespace(id=admin_id)
        prompt = SimpleNamespace(delete=AsyncMock())
        message = SimpleNamespace(from_user=admin, chat=SimpleNamespace(id=admin_id, type="private"),
                                  answer=AsyncMock(return_value=prompt), answer_audio=AsyncMock(),
                                  edit_text=AsyncMock(), delete=AsyncMock(), reply_to_message=None, message_id=42)
        callback = SimpleNamespace(from_user=admin, message=message, answer=AsyncMock(), data="admin_moderate")

        async def download(_audio, *, destination):
            destination.write_bytes(b"test mp3")

        telegram = SimpleNamespace(id=12345, download=AsyncMock(side_effect=download), send_message=AsyncMock())
        with (patch.object(bot, "ADMIN_ID", admin_id), patch.object(bot, "bot", telegram),
              patch.object(bot, "Message", SimpleNamespace),
              patch.object(bot, "UPLOADS_DIR", self.path), patch.object(bot, "MUTAGEN_AVAILABLE", False),
              patch.object(bot, "_ensure_user", AsyncMock(return_value=await db.get_user(admin_id))),
              patch.object(bot, "render_panel", AsyncMock()) as panel,
              patch.object(bot, "create_preview_audio", AsyncMock(return_value=None)),
              patch.object(bot, "get_audio_info", return_value=(320, 180)),
              patch.object(bot, "waiting_for_replacement", {}), patch.object(bot, "replacement_prompts", {})):
            await bot.cmd_admin_panel(message)
            admin_buttons = message.answer.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertTrue(any(button.callback_data == "admin_section:catalog" for row in admin_buttons for button in row))
            await bot.process_admin_panel(callback)
            self.assertEqual(panel.await_args.kwargs["markup"].inline_keyboard[0][0].callback_data, "admin_review")
            callback.data = "admin_review"
            await bot.process_admin_panel(callback)
            card = panel.await_args.args[1]
            for value in ("Track 121", "Artist", "Яндекс.Музыка", "https://music.yandex.ru/track/121", "Не найден"):
                self.assertIn(value, card)
            callback.data = f"mod_manual_{track_id}"
            await bot.process_moderation(callback)
            prompt_text = message.answer.await_args.args[0]
            message.reply_to_message = SimpleNamespace(from_user=SimpleNamespace(id=telegram.id), text=prompt_text)
            message.audio = SimpleNamespace(file_name="recording.mp3", file_unique_id="test-audio", title=None,
                                            performer=None)
            bot.waiting_for_replacement.clear()
            await bot.handle_audio(message)
            telegram.download.assert_awaited_once()
            message.answer_audio.assert_awaited_once()
            callback.data = f"mod_approve_{track_id}"
            await asyncio.gather(bot.process_moderation(callback), bot.process_moderation(callback))
            message.reply_to_message = None
            await bot.handle_audio(message)
            telegram.download.assert_awaited_once()
            callback.data = f"mod_reject_{track_id}"
            await bot.process_moderation(callback)

        self.assertEqual(await self.rows("SELECT id, status FROM tracks"), [(track_id, "approved")])
        self.assertEqual(await self.rows("SELECT track_id FROM playlist_tracks"), [(track_id,)] * 3)
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [("spent",)] * 3)
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM playlist_recording_rewards"), [(0,)])
        for telegram_id, user, batch in destinations:
            response = await self.request(telegram_id, "GET", f"/{batch}")
            self.assertEqual(response.json()["counts"]["ready"], 1)

    async def test_chat_repeat_then_miniapp_shares_one_reservation(self):
        listing = SimpleNamespace(title="Beta test", tracks=[source_track(101, "Track 101")],
                                  track_count=1, visibility="public")
        user = await db.get_user(501)
        chat = SimpleNamespace(type="private")
        message = SimpleNamespace(chat=chat, answer=AsyncMock())
        command = bot.CommandObject(prefix="/", command="import", args=URL)
        with patch.object(parser, "get_yandex_client",
                          return_value=SimpleNamespace(users_playlists=lambda **kwargs: listing)), patch.object(
            bot, "_ensure_user", AsyncMock(return_value=user)
        ), patch.object(imports, "parse_yandex_import", wraps=parser.parse_yandex_import) as fetch:
            await bot.cmd_import(message, command)
            callback_data = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
            callback = SimpleNamespace(message=bot.Message.model_construct(chat=chat), from_user=SimpleNamespace(id=501),
                                       data=callback_data, answer=AsyncMock())
            batch_id = callback_data.split(":")[1]
            with patch.object(bot.Message, "answer", AsyncMock()):
                await bot.start_beta_likes_import(callback)
                with patch.object(imports, "time", return_value=imports.time() + 5):
                    await bot.cmd_import(message, command)
                    preview = await self.request(501, "POST", "/preview", json={"url": URL})
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(preview.json()["id"], batch_id)
            self.assertEqual((await self.start(501, batch_id))["id"], batch_id)
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [("reserved",)])
        self.assertEqual(await self.rows("SELECT source_id FROM beta_recording_jobs"), [("101",)])

    async def test_shared_id_restart_cancel_and_late_join(self):
        a, b, late = await asyncio.gather(self.draft(601, [1]), self.draft(602, [1]), self.draft(603, [1]))
        await asyncio.gather(self.start(601, a[1]), self.start(602, b[1]))
        claims = [job for job in await asyncio.gather(beta_import.claim(), beta_import.claim()) if job]
        self.assertEqual(len(claims), 1)
        first = claims[0]
        self.assertEqual(len(await self.rows("SELECT 1 FROM beta_quota WHERE state = 'reserved'")), 2)
        forbidden = await self.request(601, "POST", f"/{b[1]}/cancel")
        self.assertEqual(forbidden.status_code, 404)
        await self.request(601, "POST", f"/{a[1]}/cancel")
        now = beta_import.time()
        with patch.object(beta_import, "time", return_value=now + beta_import.LEASE + 1):
            rejected = await beta_import.complete(first, self.audio("stale"), approved=True)
            self.assertFalse(rejected)
            await db.init_mini_app_schema()
            second = await beta_import.claim()
            await self.start(603, late[1], {"new_title": "Late join"})
            self.assertTrue(await beta_import.complete(second, self.audio("shared"), approved=True))
            self.assertFalse(await beta_import.complete(second, self.audio("repeated"), approved=True))
            self.assertEqual((await beta_import.queue_health())["ready"], 1)
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM tracks"), [(1,)])
        self.assertEqual(await self.rows("SELECT user_id, state FROM beta_quota ORDER BY user_id"),
                         sorted([(b[0], "spent"), (late[0], "spent")]))
        self.assertEqual(await self.rows("SELECT user_id FROM likes"), [(b[0],)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM playlist_tracks pt JOIN user_playlists p "
                                         "ON p.id=pt.playlist_id WHERE p.title='Late join'"), [(1,)])

    async def test_chat_playlist_destination_matches_miniapp(self):
        user, batch = await self.draft(671, [88])
        playlist = (await db.create_user_playlist(user, "My list"))["id"]
        stranger = (await db.get_user(672))["id"]
        foreign = (await db.create_user_playlist(stranger, "Other list"))["id"]
        chat = SimpleNamespace(type="private")
        message = SimpleNamespace(chat=chat, answer=AsyncMock())
        with patch.object(imports, "preview", AsyncMock(return_value={
            "id": batch, "title": "Beta test", "ready": 0, "total": 1, "beta_search": True, "search_order": "source",
        })):
            await bot.show_beta_import(message, user, URL)
        buttons = message.answer.await_args.kwargs["reply_markup"].inline_keyboard
        data = buttons[1][0].callback_data
        self.assertEqual(data, f"beta_import:{batch}:{playlist}")
        callback = SimpleNamespace(message=bot.Message.model_construct(chat=chat), from_user=SimpleNamespace(id=671),
                                   data=f"beta_import:{batch}:{foreign}", answer=AsyncMock())
        with patch.object(bot.Message, "answer", AsyncMock()):
            await bot.start_beta_likes_import(callback)
            self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
            callback.data = data
            await bot.start_beta_likes_import(callback)
        status = await self.start(671, batch, {"playlist_id": playlist})
        self.assertEqual((status["id"], status["playlist_id"]), (batch, playlist))
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_quota"), [(1,)])

    async def test_admission_limit_queue_pause_and_automatic_promotion(self):
        accounts = []
        for index in range(11):
            user, draft = await self.draft(700 + index, [100 + index])
            accounts.append((user, draft))
            status = await self.start(700 + index, draft)
            self.assertEqual(status["search_state"], "active" if index < 10 else "waiting")
        user, draft = accounts[-1]
        self.assertEqual(await self.rows("SELECT state FROM beta_quota WHERE user_id = ?", (user,)), [])
        self.assertEqual(await imports.queue_counts(), {"waiting": 11, "working": 0})
        marker = self.path / "pause-downloads"
        marker.touch()
        self.assertIsNone(await beta_import.claim(paused=beta.downloads_paused()))
        marker.unlink()
        with patch.dict("os.environ", {"BETA_ACTIVE_IMPORTERS": "9"}):
            await beta_import.cancel(*accounts[0])
            await beta_import.claim()
            self.assertEqual((await imports.statuses(user, draft))[0]["search_state"], "waiting")
        with patch.dict("os.environ", {"BETA_ACTIVE_IMPORTERS": "10"}):
            await beta_import.claim()
            self.assertEqual((await imports.statuses(user, draft))[0]["search_state"], "active")
            self.assertEqual(await self.rows("SELECT state FROM beta_quota WHERE user_id = ?", (user,)),
                             [("reserved",)])

    async def test_daily_total_rollover_failure_and_catalogue_at_limit(self):
        user_id, first = await self.draft(801, [301, 302])
        before = datetime(2026, 12, 6, 23, 58, tzinfo=beta_import.TIMEZONE)
        async with db.get_db() as conn:
            await conn.executemany("INSERT INTO beta_quota VALUES (?, ?, ?, NULL, 'spent')", (
                (user_id, f"historic-{index}", "2026-12-06" if index < 99 else "2026-12-05")
                for index in range(498)
            ))
            await conn.commit()
        with patch.object(beta_import, "time", return_value=before.timestamp()):
            result = await self.start(801, first)
            self.assertEqual(result["counts"]["limited"], 1)
            job = await beta_import.claim()
            self.assertEqual(job["source_id"], "301")
        with patch.object(beta_import, "time", return_value=before.timestamp() + 150):
            await beta_import.complete(job, self.audio("rollover"), approved=True)
            self.assertEqual(await self.rows("SELECT day,state FROM beta_quota WHERE source_id='301'"),
                             [("2026-12-06", "spent")])
            _, second = await self.draft(801, [302, 303])
            result = await self.start(801, second)
            self.assertEqual(result["counts"]["limited"], 1)
            await beta_import.complete(await beta_import.claim())
            self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_quota"), [(499,)])
            _, third = await self.draft(801, [304])
            await self.start(801, third)
            await beta_import.complete(await beta_import.claim(), self.audio("limit"), approved=True)
            _, fourth = await self.draft(801, [301, 305])
            status = await self.start(801, fourth, {"new_title": "Catalogue at limit"})
            self.assertEqual((status["counts"]["ready"], status["counts"]["limited"]), (1, 1))
            self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_quota"), [(500,)])

    async def test_existing_worker_searches_in_freshness_order_and_preserves_likes(self):
        user, batch = await self.draft(901, [401, 402], dates=[10, 20])
        await self.start(901, batch)
        paths = []

        async def replacement(source_id, title, duration, path):
            paths.append(source_id)
            if source_id == "401":
                return None, None, None
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"test audio")
            return str(path), None, f"https://music.yandex.ru/track/{source_id}"

        async def soundcloud(track, *, uploads_dir, candidate_match, **kwargs):
            candidate_match.confirmed = True
            uploads_dir.mkdir(parents=True, exist_ok=True)
            path = uploads_dir / "candidate.mp3"
            path.write_bytes(b"test audio")
            return str(path), None, "https://soundcloud.com/test/track"

        fake_state = SimpleNamespace(claim=lambda scope: "catalog-lease", release=lambda scope, token: None)
        queue = bot.ImportQueue(1)
        idle = asyncio.Event()
        queue_get = queue.get

        async def wait_for_tasks():
            idle.set()
            return await queue_get()

        queue.get = wait_for_tasks
        with patch.object(bot, "UPLOADS_DIR", self.path), patch.object(bot, "catalog_state", return_value=fake_state), (
            patch.object(bot.fkcensor, "download_replacement", side_effect=replacement)
        ), patch.object(bot, "download_track_smart", side_effect=soundcloud), patch.object(
            bot, "get_audio_info", return_value=(320, 180)
        ), patch.object(bot, "fix_audio_tags"):
            worker = asyncio.create_task(bot.download_worker(queue))
            try:
                await asyncio.wait_for(idle.wait(), timeout=12)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        self.assertEqual(paths, ["402", "401"])
        self.assertEqual(len(await self.rows("SELECT 1 FROM beta_quota WHERE state='spent'")), 2)
        self.assertEqual(await self.rows("""
            SELECT y.source_id FROM likes l JOIN yandex_recordings y ON y.track_id = l.track_id
            WHERE l.user_id = ? ORDER BY l.position
        """, (user,)), [("401",), ("402",)])

    async def test_review_holds_reservation_and_rejection_releases_it(self):
        user, draft = await self.draft(1201, [155])
        await self.start(1201, draft)
        first = await beta_import.claim()
        await beta_import.complete(first, self.audio("manual-review"))
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [("reserved",)])
        self.assertEqual((await imports.statuses(user, draft))[0]["counts"]["moderation"], 1)
        track_id = (await self.rows("SELECT track_id FROM beta_recording_jobs"))[0][0]
        await db.update_track_status(track_id, "rejected", user)
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [])
        self.assertEqual((await imports.statuses(user, draft))[0]["counts"]["failed"], 1)

    async def test_full_queue_pause_keeps_search_and_stream_available(self):
        user, catalogue = await self.draft(1501, [159])
        known = await db.save_yandex_import("159", user, "Artist", "Track 159", 180, None, 0, None,
                                            audio=self.audio("ready"), auto_approve=True)
        with patch.dict("os.environ", {"BETA_UNIQUE_TASKS": "2"}):
            _, draft = await self.draft(1501, [160, 161, 162])
            await self.start(1501, draft)
            self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_recording_jobs"), [(2,)])
            (self.path / "pause-downloads").touch()
            self.assertIsNone(await beta_import.claim(paused=beta.downloads_paused()))
            status = (await self.request(1501, "GET", f"/{draft}")).json()
            self.assertEqual(status["counts"]["admission"], 1)
            blocked = await self.start(1501, catalogue)
            self.assertEqual(blocked["id"], draft)
            self.assertTrue(blocked["existing"])
            headers = telegram_auth(1501)
            results = await self.http.get("/api/search", params={"q": "Track 159"}, headers=headers)
            self.assertEqual(results.status_code, 200)
            link = await self.http.get(f"/api/get_stream_url/{known['id']}", headers=headers)
            self.assertEqual((await self.http.get(link.json()["url"])).content, b"fake audio")

    async def test_review_only_releases_slot_without_replacing_current_import(self):
        user, first = await self.draft(1511, [4001])
        initial = await self.start(1511, first, {"new_title": "Original"})
        await beta_import.complete(await beta_import.claim(), self.audio("review-later"))
        self.assertEqual((await imports.statuses(user, first))[0]["counts"]["moderation"], 1)
        _, second = await self.draft(1511, [4002])
        await self.start(1511, second, {"new_title": "Current"})
        track_id = (await self.rows("SELECT track_id FROM beta_recording_jobs WHERE source_id='4001'"))[0][0]
        await db.update_track_status(track_id, "approved", user)
        current = (await self.request(1511, "GET", "/current")).json()["batch"]
        self.assertEqual(current["id"], second)
        self.assertEqual(await self.rows("SELECT playlist_id FROM playlist_tracks WHERE track_id=?", (track_id,)),
                         [(initial["playlist_id"],)])

    async def test_three_accounts_make_twenty_jobs_for_thirty_missing_requests(self):
        accounts = [1601, 1602, 1603]
        catalogue = list(range(5001, 5021))
        shared = list(range(6001, 6006))
        # Interleave existing and missing items so completion order cannot mask incorrect positions.
        unique = [list(range(7001 + i * 5, 7006 + i * 5)) for i in range(3)]
        orders = [[*catalogue[:10], *shared, *catalogue[10:], *items] for items in unique]
        user, _ = await self.draft(accounts[0], catalogue)
        async with db.get_db() as conn:
            for source_id in catalogue:
                audio, *_ = self.audio(str(source_id))
                cursor = await conn.execute("""
                    INSERT INTO tracks(title,artist,file_path,status) VALUES (?, 'Artist', ?, 'approved')
                """, (f"Track {source_id}", audio))
                await db._bind_import_recording(conn, str(source_id), cursor.lastrowid)
            await conn.commit()
        chats = SimpleNamespace(type="private")
        message = SimpleNamespace(chat=chats, answer=AsyncMock())
        urls = [URL.replace("/1", f"/{30 + i}") for i in range(3)]
        fixtures = {url: ([source_track(source, f"Track {source}") for source in ids], f"Set {i}")
                    for i, (url, ids) in enumerate(zip(urls, orders))}

        def find_playlist(kind, **kwargs):
            tracks, title = fixtures[URL.rsplit("/", 1)[0] + "/" + str(kind)]
            return SimpleNamespace(title=title, tracks=tracks, track_count=len(tracks), visibility="public")

        with patch.object(parser, "get_yandex_client", return_value=SimpleNamespace(users_playlists=find_playlist)):
            account = await db.get_user(accounts[0])
            destination = (await db.create_user_playlist(user, "Chat list"))["id"]
            command = bot.CommandObject(prefix="/", command="import", args=urls[0])
            with patch.object(bot, "_ensure_user", AsyncMock(return_value=account)):
                await bot.cmd_import(message, command)
            callback_data = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[1][0].callback_data
            batch_id = callback_data.split(":")[1]
            callback = SimpleNamespace(message=bot.Message.model_construct(chat=chats),
                                       from_user=SimpleNamespace(id=accounts[0]), data=callback_data, answer=AsyncMock())
            previews = await asyncio.gather(*(self.request(tg, "POST", "/preview", json={"url": url})
                                              for tg, url in zip(accounts[1:], urls[1:])))
            with patch.object(bot.Message, "answer", AsyncMock()) as notice:
                _, *batches = await asyncio.gather(bot.start_beta_likes_import(callback), *(
                    self.start(tg, preview.json()["id"], {"new_title": f"Mini {tg}"})
                    for tg, preview in zip(accounts[1:], previews)
                ))
                self.assertIn("Импорт начат", notice.await_args.args[0])
                self.assertIn(batch_id, notice.await_args.kwargs["reply_markup"].inline_keyboard[0][0].web_app.url)
            repeated = await self.request(accounts[0], "POST", "/preview", json={"url": urls[0]})
            self.assertEqual(repeated.json(), {"id": batch_id, "started": True, "blocked": True})
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_recording_jobs"), [(20,)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_quota"), [(30,)])
        track = (await self.rows("SELECT track_id FROM yandex_recordings WHERE source_id='5001'"))[0][0]
        link = await self.http.get(f"/api/get_stream_url/{track}", headers=telegram_auth(accounts[0]))
        self.assertEqual((await self.http.get(link.json()["url"])).content, b"fake audio")
        for _ in range(20):
            job = await beta_import.claim()
            self.assertIsNotNone(job)
            await beta_import.complete(job, self.audio(job["source_id"]), approved=True)
        for playlist_id, ids in zip([destination, *(b["playlist_id"] for b in batches)], orders):
            items = await self.rows("""
                SELECT y.source_id FROM playlist_tracks p JOIN yandex_recordings y ON y.track_id=p.track_id
                WHERE p.playlist_id=? ORDER BY p.position
            """, (playlist_id,))
            self.assertEqual(items, [(str(source),) for source in ids])

    async def test_release_uses_same_lock_and_regular_quota(self):
        with patch.dict("os.environ", {"PUBLIC_BETA": "0"}):
            user, first = await self.draft(1701, [8800])
            _, second = await self.draft(1701, [8801])
            batches = await asyncio.gather(self.start(1701, first), self.start(1701, second))
            self.assertEqual(batches[0]["id"], batches[1]["id"])
            self.assertCountEqual([row["existing"] for row in batches], [False, True])
            self.assertEqual((await db.check_download_limit(user))["used"], 1)
            await beta_import.cancel(user, batches[0]["id"])
            self.assertEqual((await db.check_download_limit(user))["used"], 0)
            _, third = await self.draft(1701, [8802])
            account = await db.get_user(1701)
            chat = SimpleNamespace(type="private")
            message = SimpleNamespace(chat=chat, answer=AsyncMock())
            command = bot.CommandObject(prefix="/", command="import", args=URL)
            preview = {"id": third, "title": "Release", "ready": 0, "total": 1,
                       "beta_search": True, "search_order": "source"}
            with patch.object(bot, "_ensure_user", AsyncMock(return_value=account)), patch.object(
                imports, "preview", AsyncMock(return_value=preview)
            ):
                await bot.cmd_import(message, command)
            data = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
            callback = SimpleNamespace(message=bot.Message.model_construct(chat=chat),
                                       from_user=SimpleNamespace(id=1701), data=data, answer=AsyncMock())
            with patch.object(bot.Message, "answer", AsyncMock()):
                await bot.start_beta_likes_import(callback)
            current = (await self.request(1701, "GET", "/current")).json()["batch"]
            self.assertEqual(current["id"], third)
            self.assertEqual((await db.check_download_limit(user))["used"], 1)

    async def test_chat_and_miniapp_confirm_different_drafts_concurrently(self):
        user, first = await self.draft(1801, [8810])
        _, second = await self.draft(1801, [8811])
        chat = SimpleNamespace(type="private")
        callback = SimpleNamespace(message=bot.Message.model_construct(chat=chat),
                                   from_user=SimpleNamespace(id=1801), data=f"beta_import:{first}", answer=AsyncMock())
        with patch.object(bot.Message, "answer", AsyncMock()) as notice:
            _, status = await asyncio.gather(bot.start_beta_likes_import(callback), self.start(1801, second))
        current = (await self.request(1801, "GET", "/current")).json()["batch"]
        self.assertEqual(current["id"], status["id"])
        self.assertIn(current["id"], notice.await_args.kwargs["reply_markup"].inline_keyboard[0][0].web_app.url)
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_recording_jobs"), [(1,)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_quota"), [(1,)])
        with patch.object(imports, "fetch_preview", AsyncMock()) as parser_call, patch.object(
            bot, "_ensure_user", AsyncMock(return_value=await db.get_user(1801))
        ):
            message = SimpleNamespace(chat=chat, answer=AsyncMock())
            command = bot.CommandObject(prefix="/", command="import", args=URL.replace("/1", "/99"))
            await bot.cmd_import(message, command)
            self.assertIn("Дождись завершения текущего импорта", message.answer.await_args.args[0])
            parser_call.assert_not_awaited()
