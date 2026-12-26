import asyncio
import json
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import requests
from httpx import ASGITransport, AsyncClient

from test_artist_catalog import credit, source_track
from test_mini_playlist_import import URL, api, db, imports, parser, telegram_auth
from backend import beta_import, external_playback, playback_diagnostics


class BetaMetadataImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(db, "DB_PATH", str(Path(directory.name) / "test.db")))
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1", "BETA_AUDIO_SEARCH": "0"}))
        await db.init_db()
        self.user_id = (await db.get_user(555))["id"]
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test", headers=telegram_auth(555),
        ))

    @staticmethod
    def track(source_id):
        return {
            "source_id": str(source_id), "title": f"Track {source_id}", "artist": "Artist", "duration": 180,
            "recording": [str(source_id), f"Track {source_id}", 180000, "[]", "https://avatars.yandex.net/example"],
            "releases": [],
        }

    async def counts(self):
        async with db.get_db() as conn:
            row = await beta_import.one(conn, """
                SELECT (SELECT COUNT(*) FROM beta_quota), (SELECT COUNT(*) FROM beta_recording_jobs),
                       (SELECT COUNT(*) FROM playlist_recording_rewards), (SELECT COUNT(*) FROM beta_offline_quota),
                       (SELECT downloads_today FROM users WHERE id=?), (SELECT points FROM users WHERE id=?)
            """, (self.user_id, self.user_id))
        return tuple(row)

    async def test_external_card_actions_keep_versions_and_do_not_obtain_audio(self):
        playlist_id = (await db.create_user_playlist(self.user_id, "Cards"))["id"]
        recordings = [
            dict(provider="hitmo", source_id="hitmo:42", artist="Artist", title="Track", duration=180,
                 url="https://ru.hitmox.net/song/42", cover_url=None),
            dict(provider="hitmo", source_id="hitmo:43", artist="Artist", title="Track", duration=171,
                 url="https://ru.hitmox.net/song/43", cover_url=None),
        ]
        async with db.get_db() as conn:
            local = await conn.execute("""
                INSERT INTO tracks(title, artist, status, file_id)
                VALUES ('Track', 'Artist', 'approved', 'fixture')
            """)
            local_id = local.lastrowid
            await conn.commit()
        await db.toggle_like(self.user_id, local_id)
        before = await self.counts()
        with (patch.dict("os.environ", {"BETA_AUDIO_SEARCH": "1"}),
              patch.object(api.external_catalog, "enabled", return_value=True),
              patch.object(api.external_catalog, "search_page", return_value=(recordings, False)),
              patch.object(external_playback, "_resolve", side_effect=AssertionError("Audio lookup")),
              patch.object(api.external_streams, "delivery_file", side_effect=AssertionError("Download"))):
            search_url = "/api/search/external?q=Track&provider=hitmo"
            original, live = (await self.client.get(search_url)).json()["items"]

            async def save(card):
                result = await self.client.post("/api/tracks/external-card", json={"ticket": card["playback_ticket"]})
                self.assertEqual(result.status_code, 200)
                return result.json()["track_id"]

            first, second = await asyncio.gather(save(original), save(original))
            self.assertEqual(first, second)
            self.assertNotEqual(first, await save(live))
            self.assertNotEqual(first, local_id)
            refreshed = (await self.client.get(search_url)).json()["items"][0]
            self.assertEqual(refreshed["saved_track_id"], first)
            for attempt in range(2):
                response = await self.client.put(f"/api/like/{first}", json={"liked": True})
                self.assertEqual(response.json(), {"ok": True, "is_liked": True})
                added = await self.client.post(f"/api/playlists/{playlist_id}/add", json={"track_id": first})
                self.assertTrue(added.json()["ok"])
                if attempt == 0:
                    await db.add_track_to_playlist(playlist_id, first, position=17)
            async with db.get_db() as conn:
                membership = await beta_import.one(conn, """
                    SELECT position FROM playlist_tracks WHERE playlist_id=? AND track_id=?
                """, (playlist_id, first))
            self.assertEqual(membership["position"], 17)

            async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test",
                                   headers=telegram_auth(555)) as reopened:
                liked = (await reopened.get("/api/likes")).json()["tracks"]
                self.assertEqual([track["id"] for track in liked], [first, local_id])
                self.assertTrue(liked[0]["imported_card"])
                self.assertFalse(liked[0]["download_available"])
                self.assertEqual(liked[0]["playback_id"], original["playback_id"])
                with patch.object(api.external_streams, "playback_url", side_effect=AssertionError("Unverified audio")):
                    self.assertEqual((await reopened.get(f"/api/get_stream_url/{first}")).status_code, 404)
                playlist = (await reopened.get(f"/api/playlists/{playlist_id}")).json()["tracks"]
                self.assertEqual([track["id"] for track in playlist], [first])
                report = await reopened.post(f"/api/track/report/{first}", json={"reason": "censored"})
                self.assertTrue(report.json()["ok"])
                unliked = await reopened.put(f"/api/like/{first}", json={"liked": False})
                self.assertFalse(unliked.json()["is_liked"])
                self.assertEqual([track["id"] for track in (await reopened.get("/api/likes")).json()["tracks"]],
                                 [local_id])
            with patch.object(api, "require_stream_subscription", side_effect=api.HTTPException(403)):
                denied = await self.client.post("/api/tracks/external-card", json={"ticket": original["playback_ticket"]})
                self.assertEqual(denied.status_code, 403)
        self.assertEqual(await self.counts(), before)

    async def test_native_hls_play_and_refresh_use_authenticated_endpoint(self):
        track = dict(provider="soundcloud", source_id="42", artist="Artist", title="Track 42",
                     duration=180, url="https://soundcloud.com/artist/track", cover_url=None)
        ticket = api.external_catalog.pack(track, self.user_id, api.STREAM_SECRET_KEY, scope="external-playback")
        route = "/api/playback/external"
        request = {"ticket": ticket, "native_hls": True}

        async def resolve(_, failed, *, rejected, refresh, user_id):
            self.assertTrue(external_playback.client_native_hls.get())
            self.assertEqual(user_id, self.user_id)
            if refresh:
                self.assertEqual(failed, ["soundcloud"])
                self.assertEqual(rejected, ([], "initial"))
            return {"status": "ready", "provider": "soundcloud", "format": "hls", "duration": 180,
                    "url": "https://media.sndcdn.com/test.m3u8", "generation": "new" if refresh else "initial"}

        with (patch.object(api.external_catalog, "enabled", return_value=True),
              patch.object(api.beta, "stream_admitted", return_value=True),
              patch.object(api, "require_stream_subscription") as subscription,
              patch.object(external_playback, "resolve", side_effect=resolve) as probe):
            subscription.side_effect = api.HTTPException(403)
            self.assertEqual((await self.client.post(route, json=request)).status_code, 403)
            self.assertEqual((await self.client.post(route + "/prepare", json=request)).status_code, 403)
            probe.assert_not_called()
            subscription.side_effect = None
            response = await self.client.post(route, json=request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            first = response.json()
            self.assertEqual(first["format"], "hls")
            self.assertTrue(first["can_refresh"])
            second = (await self.client.post(
                route, json={**request, "retry": first["retry"], "refresh": True})).json()
            self.assertFalse(second["can_refresh"])
            self.assertEqual(probe.await_count, 2)

    async def test_hitmo_search_card_plays_without_rescanning_catalogs(self):
        page = "https://ru.hitmox.net/song/42"
        stream = "https://cdn1.deliciousoranges.com/test.mp3"
        item = dict(provider="hitmo", source_id="42", artist="Artist", title="Track 42",
                    duration=180, url=page, cover_url=None)
        trace = "a" * 32 + ".1"
        hitmo_response = MagicMock(status_code=200, text="fixture")
        hitmo_response.__enter__.return_value = hitmo_response
        probe = MagicMock(return_value=SimpleNamespace(
            stdout='{"streams":[{"codec_name":"mp3"}],"format":{"duration":"180"}}',
        ))
        stream_subprocess = SimpleNamespace(**vars(external_playback.streams.subprocess))
        stream_subprocess.run = probe
        with (patch.dict("os.environ", {"BETA_AUDIO_SEARCH": "1"}),
              patch.object(api.external_catalog, "enabled", return_value=True),
              patch.object(api.external_catalog, "search_page", return_value=([item], False)),
              patch.object(api.external_catalog, "_hitmo") as hitmo_search,
              patch.object(api.external_catalog, "_soundcloud") as soundcloud_search,
              patch.object(external_playback.streams.hitmo_parser, "_get", return_value=(hitmo_response, None)) as media,
              patch.object(external_playback.streams.hitmo_parser, "_mp3_from_page", return_value="fixture"),
              patch.object(external_playback.streams, "_hitmo_media", return_value=stream),
              patch.object(external_playback.streams, "subprocess", stream_subprocess)):
            search = await self.client.get("/api/search/external", params={"q": "Track 42", "provider": "hitmo"})
            self.assertEqual(search.status_code, 200)
            card, = search.json()["items"]
            media.assert_not_called()
            with self.assertLogs("api", level="INFO") as logs:
                play = await self.client.post("/api/playback/external", json={"ticket": card["playback_ticket"]},
                                              headers={"X-Playback-Diagnostics": trace})
                warm = await self.client.post("/api/playback/external", json={"ticket": card["playback_ticket"]},
                                              headers={"X-Playback-Diagnostics": "a" * 32 + ".2"})
                with patch.object(api, "require_stream_subscription", side_effect=api.HTTPException(403)):
                    denied = await self.client.post("/api/playback/external", json={"ticket": card["playback_ticket"]})
                self.assertEqual(denied.status_code, 403)
            self.assertEqual(play.status_code, 200)
            self.assertEqual(play.headers["Cache-Control"], "private, no-store")
            result = play.json()
            self.assertEqual((result["status"], result["provider"], result["duration"]), ("ready", "hitmo", 180))
            media.assert_called_once()
            self.assertEqual(media.call_args.args[1], page)
            probe.assert_called_once()
            hitmo_search.assert_not_called()
            soundcloud_search.assert_not_called()
            self.assertTrue(warm.json()["can_refresh"])
            expired = {"ticket": card["playback_ticket"], "retry": warm.json()["retry"], "refresh": True}
            refreshed = await self.client.post("/api/playback/external", json=expired)
            self.assertEqual(refreshed.json()["provider"], "hitmo")
            self.assertFalse(refreshed.json()["can_refresh"])
            late_refresh = await self.client.post("/api/playback/external", json=expired)
            self.assertEqual(late_refresh.json()["provider"], "hitmo")
            self.assertEqual(probe.call_count, 2)
            expired["retry"] = refreshed.json()["retry"]
            with patch.object(external_playback, "_resolve", return_value=None) as fallback:
                rejected = await self.client.post("/api/playback/external", json=expired)
            self.assertEqual(rejected.json()["status"], "unavailable")
            self.assertEqual([call.args[1] for call in fallback.call_args_list], ["soundcloud"])
            self.assertEqual(await external_playback.pending(), [])
            external_playback._streams.clear()
            with patch.object(external_playback, "_probe_provider", return_value=(None, True, False)):
                pending = await self.client.post("/api/playback/external", json={"ticket": card["playback_ticket"]})
            self.assertEqual(pending.json()["status"], "review")
            approved_page = "https://soundcloud.com/artist/approved"
            self.enterContext(patch.dict(api.app.dependency_overrides, {api.require_admin: lambda: None}))
            with patch.object(external_playback, "_resolve", return_value=(
                "43", approved_page, "https://cdn.example/approved.mp3", None,
            )) as approved_probe:
                approval = await self.client.put(
                    "/api/admin/external-playback/" + card["playback_id"],
                    json={"provider": "soundcloud", "url": approved_page},
                )
                self.assertEqual(approval.status_code, 200)
                moderated = await self.client.post("/api/playback/external",
                                                   json={"ticket": card["playback_ticket"]})
                self.assertEqual(moderated.json()["provider"], "soundcloud")
                self.assertEqual(approved_probe.call_args.args[1:], ("soundcloud", approved_page))
        line, warm_line = [line for line in logs.output if "playback_diag " in line]
        self.assertNotIn(card["playback_ticket"], line)
        self.assertNotIn(stream, line)
        record = json.loads(line.split("playback_diag ", 1)[1])
        self.assertEqual((record["id"], record["route"], record["status"]), (trace, "external", 200))
        timings = {name: ms for name, ms, *_ in record["stages"] if isinstance(ms, int)}
        self.assertTrue({"beta_gate", "telegram_user", "external_access", "resolve_hitmo",
                         "hitmo_url", "ffprobe"} <= timings.keys())
        self.assertNotIn("search_hitmo", timings)
        stages = json.loads(warm_line.split("playback_diag ", 1)[1])["stages"]
        self.assertIn(["stream_cache", "hit"], stages)
        self.assertTrue({"telegram_user", "external_access", "saved_source"} <= {stage[0] for stage in stages})
        self.assertFalse({"resolve_hitmo", "hitmo_url", "ffprobe", "search_hitmo"} & {stage[0] for stage in stages})
        self.assertEqual(await self.counts(), (0, 0, 0, 0, 0, 0))

    def test_native_stream_access_log_excludes_query(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s "%s %s HTTP/%s" %d',
                                   ("local", "GET", "/api/stream/42/equalized?sig=example", "1.1", 206), None)
        self.assertTrue(playback_diagnostics.RedactStreamQuery().filter(record))
        self.assertEqual(record.args[2], "/api/stream/42/equalized")

    async def test_native_eq_response_correlates_without_logging_signature(self):
        audio = Path(db.DB_PATH).with_name("fixture.mp3")
        audio.write_bytes(b"fixture")
        trace = "b" * 32 + ".1"
        signed = api.generate_stream_token(42, self.user_id)
        with (patch.object(api, "get_track_by_id", return_value={"file_path": str(audio)}),
              patch.object(api, "equalized_stream_file", return_value=audio),
              self.assertLogs("api", level="INFO") as logs,
              self.assertLogs("httpx", level="INFO")):
            response = await self.client.get(f"/api/stream/42/equalized?{signed}&eq=1&playback_diag={trace}")
        self.assertEqual(response.status_code, 200)
        line, = [line for line in logs.output if "playback_diag " in line]
        self.assertNotIn(signed, line)
        record = json.loads(line.split("playback_diag ", 1)[1])
        self.assertEqual((record["id"], record["route"], record["status"]), (trace, "ios_eq", 200))
        self.assertTrue({"stream_access", "server_eq"} <= {stage[0] for stage in record["stages"]})

    async def test_single_link_play_failure_first_resolution_and_ordinary_download(self):
        recording = source_track(27, "Track 27", artist=credit(name="Artist"))
        recording.cover_uri = "avatars.yandex.net/example"
        recording.albums = [SimpleNamespace(
            id=105, title="Release", type="single", track_position=SimpleNamespace(volume=1, index=1),
        )]
        with patch.object(parser, "get_yandex_client", return_value=SimpleNamespace(tracks=lambda *a, **k: [recording])):
            response = await self.client.post("/api/playlist-import/preview",
                                              json={"url": "https://music.yandex.ru/track/27"})
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertTrue(preview["metadata_only"])
        response = await self.client.post(f"/api/playlist-import/{preview['id']}/start", json={})
        self.assertEqual(response.status_code, 200, response.text)
        batch = response.json()["id"]
        self.assertFalse(response.json()["existing"])
        self.assertTrue(await imports.process_metadata_portion())
        self.assertEqual(await imports.start(self.user_id, preview["id"], None, None, report_existing=True), (batch, True))
        response = await self.client.get("/api/likes")
        self.assertEqual(response.status_code, 200, response.text)
        card, = response.json()["tracks"]
        self.assertEqual((card["source_id"], card["url"], card["cover_url"]),
                         ("27", "https://music.yandex.ru/track/27", "https://avatars.yandex.net/example"))
        ticket = {"ticket": card["playback_ticket"]}
        with patch.object(external_playback, "_resolve", side_effect=requests.ConnectionError):
            response = await self.client.post("/api/playback/external", json=ticket)
        self.assertEqual(response.json(), {
            "status": "unavailable", "yandex_url": "https://music.yandex.ru/track/27",
        })
        self.assertEqual(await external_playback.pending(), [])
        denied = await self.client.post("/api/playback/external", json=ticket,
                                        headers={"Authorization": "TWA invalid"})
        self.assertEqual(denied.status_code, 401)
        with patch.object(external_playback, "_resolve", return_value=(
            "42", "https://soundcloud.com/artist/song", "https://example.test/test.mp3", None,
        )):
            response = await self.client.post("/api/playback/external", json=ticket)
        self.assertEqual(response.json()["status"], "ready", response.text)
        self.assertEqual(await self.counts(), (0, 0, 0, 0, 0, 0))
        self.assertEqual((await db.get_user_stats(self.user_id))["uploaded"], 0)
        download_url = f"/api/download/{card['id']}"
        sent = SimpleNamespace(audio=SimpleNamespace(file_id="telegram-file"))
        await db.set_track_file_id(card["id"], "old-yandex-cache", file_path=None)
        with (patch("backend.downloader.download_track_smart", new=AsyncMock(return_value=(None, None, None))),
              patch("backend.downloader.search_yandex_direct", new=AsyncMock()) as direct):
            response = await self.client.post(download_url)
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(await self.counts(), (0, 0, 0, 0, 0, 0))
        direct.assert_not_awaited()

        async def fetch_audio(track, *, uploads_dir, candidate_match, **kwargs):
            self.assertEqual(track["duration_ms"], 180000)
            audio = uploads_dir / "audio.mp3"
            audio.write_bytes(b"fixture")
            candidate_match.confirmed = True
            return str(audio), None, "https://soundcloud.com/artist/song"

        with (patch("backend.downloader.download_track_smart", new=AsyncMock(side_effect=fetch_audio)) as fetch,
              patch.object(api, "extract_telegram_thumbnail", return_value=None),
              patch.object(api.bot, "send_audio", new=AsyncMock(return_value=sent)) as send):
            response = await self.client.post(download_url)
            self.assertEqual(response.json(), {"ok": True})
            self.assertEqual(send.await_args.kwargs["audio"].filename, "audio.mp3")
            fetch.assert_awaited_once()
        self.assertEqual(await self.counts(), (0, 0, 0, 0, 1, 0))

    async def test_large_import_order_and_resume_after_transaction_failure(self):
        tracks = [self.track(i) for i in range(1, 506)]
        with patch.object(imports, "parse_yandex_import", return_value=(tracks, "Large playlist", None, len(tracks))):
            preview = await imports.preview(self.user_id, URL)
        batch = await imports.start(self.user_id, preview["id"], None, "Large playlist")
        self.assertTrue(await imports.process_metadata_portion())
        status, = await imports.statuses(self.user_id, batch)
        self.assertEqual(status["counts"]["ready"], beta_import.PORTION)
        import_card = imports.import_card
        attempted = 0

        async def fail_second(*args):
            nonlocal attempted
            attempted += 1
            if attempted == 2:
                raise OSError("Temporary SQLite failure")
            return await import_card(*args)

        with patch.object(imports, "import_card", side_effect=fail_second), self.assertRaises(OSError):
            await imports.process_metadata_portion()
        status, = await imports.statuses(self.user_id, batch)
        self.assertEqual(status["counts"]["ready"], beta_import.PORTION)
        while await imports.process_metadata_portion():
            await asyncio.sleep(0)
        status, = await imports.statuses(self.user_id, batch)
        self.assertEqual(status["counts"]["ready"], len(tracks))
        self.assertFalse(status["in_progress"])
        playlist = await db.get_playlist_tracks(status["playlist_id"])
        self.assertEqual([item["title"] for item in playlist], [item["title"] for item in tracks])
        self.assertTrue(all(not item["file_path"] and not item["file_id"] for item in playlist))
        self.assertEqual(await self.counts(), (0, 0, 0, 0, 0, 0))

    async def test_source_error_can_retry_preview(self):
        with patch.object(imports, "parse_yandex_import", side_effect=ConnectionError):
            with self.assertRaises(imports.ImportErrorMessage) as error:
                await imports.preview(self.user_id, URL)
        self.assertEqual(error.exception.status, 503)
        with patch.object(imports, "parse_yandex_import", return_value=([self.track(7)], "Retry", None, 1)):
            self.assertTrue((await imports.preview(self.user_id, URL))["metadata_only"])

    async def test_vk_likes_preserve_order_and_reuse_card_on_another_import(self):
        tracks = [
            {"source_id": f"vk:-12:{i}", "title": f"VK {i}", "artist": "Artist", "duration": 180,
             "vk_cover_url": f"https://example.test/{i}.jpg"}
            for i in range(1, 4)
        ]
        async with db.get_db() as conn:
            await conn.execute("""
                INSERT INTO tracks(id, title, artist, status, file_id)
                VALUES (1000, 'Existing', 'Artist', 'approved', 'older-file')
            """)
            await conn.commit()
        await db.toggle_like(self.user_id, 1000)
        preview = await imports.save_preview(self.user_id, tracks, "VK", len(tracks), vk=True)
        await imports.start(self.user_id, preview["id"], None, None)
        with patch.object(beta_import, "PORTION", 2):
            self.assertTrue(await imports.process_metadata_portion())
            self.assertTrue(await imports.process_metadata_portion())
        liked = await db.get_user_liked_tracks(self.user_id)
        self.assertEqual([item["title"] for item in liked], ["VK 1", "VK 2", "VK 3", "Existing"])
        repeat = await imports.save_preview(self.user_id, tracks, "VK", len(tracks), vk=True)
        batch = await imports.start(self.user_id, repeat["id"], None, "Copy")
        self.assertTrue(await imports.process_metadata_portion())
        status, = await imports.statuses(self.user_id, batch)
        cards = await db.get_playlist_tracks(status["playlist_id"])
        self.assertEqual([item["id"] for item in cards], [item["id"] for item in liked[:3]])
        source = (await imports.card_sources([cards[0]["id"]]))[cards[0]["id"]]
        self.assertEqual((source["source_id"], source["url"], source["cover_url"]),
                         ("vk:-12:1", "https://vk.com/audio-12_1", "https://example.test/1.jpg"))
        self.assertEqual(await self.counts(), (0, 0, 0, 0, 0, 0))
