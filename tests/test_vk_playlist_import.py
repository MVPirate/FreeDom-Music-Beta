import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import test_beta_import
from test_mini_playlist_import import URL, bot, db, imports, parser
from backend import beta_import


VK_URL = "https://vk.ru/music/album/-71_12_publicTestKey"


def item(track_id, title, *, subtitle=""):
    return dict(id=track_id, owner_id=-4, artist="Example Artist", title=title, duration=180, subtitle=subtitle)


class VkParserTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"VK_PLAYLIST_IMPORT_ENABLED": "1"}))

    def test_order_keys_and_second_page(self):
        tracks = [item(1, "First"), item(1, "First"), item(2, "Second", subtitle="Live")]
        with patch.object(parser, "vk_playlist_page", side_effect=[
            dict(items=tracks[:2], count=3, playlist={"title": "VK example"}),
            dict(items=tracks[2:], count=3),
        ]) as page:
            rows, title, total = parser.parse_vk_playlist(VK_URL, service=object(), include_total=True)
        self.assertEqual((title, total), ("VK example", 3))
        self.assertEqual([row["source_id"] for row in rows], ["vk:-4:1", "vk:-4:1", "vk:-4:2"])
        self.assertEqual([row["title"] for row in rows], ["First", "First", "Second (Live)"])
        self.assertEqual([call.args[2:6] for call in page.call_args_list],
                         [(-71, 12, "publicTestKey", 0), (-71, 12, "publicTestKey", 2)])
        self.assertTrue(parser.is_vk_import_url("https://vk.com/music/playlist/5_89"))
        self.assertTrue(parser.is_vk_import_url("https://vk.com/music?z=audio_playlist-71_12%2Fexample"))
        self.assertFalse(parser.is_vk_import_url("https://example.com/music/playlist/5_89"))

    def test_unkeyed_vk_com_playlist(self):
        from vkpymusic import Service

        response = SimpleNamespace(status_code=200, json=lambda: {
            "response": {"count": 1, "items": [item(7, "Title")]},
        })
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        with patch("curl_cffi.requests.Session", return_value=session):
            tracks, _ = parser.parse_vk_playlist("https://vk.com/music/playlist/5_89",
                                                 service=Service("Fixture", "test-token"))
        self.assertEqual([row["source_id"] for row in tracks], ["vk:-4:7"])
        self.assertEqual(session.get.call_args.kwargs["params"]["album_id"], 89)
        self.assertNotIn("access_key", session.get.call_args.kwargs["params"])

    def test_only_complete_official_album_includes_catalog_metadata(self):
        tracks = []
        for number in (1, 2):
            tracks.append(dict(item(number, f"Song {number}"), is_official=True, is_explicit=False,
                               album=dict(owner_id=-71, id=12, title="unnamed" if number == 1 else "New album",
                                          thumb={"photo_600": "https://sun9-9.userapi.com/fixture.jpg"}),
                               main_artists=[{"name": "Example Artist", "id": "456"}]))
        parsed, title = self.parse([dict(items=tracks, count=2)])
        self.assertEqual(title, "New album")
        self.assertEqual(parsed[0]["vk_album"]["album_id"], "vk:-71:12")
        self.assertEqual(parsed[0]["vk_album"]["artist"], "Example Artist")
        self.assertTrue(parsed[0]["vk_album"]["cover_url"])
        tracks[1]["album"] = dict(tracks[1]["album"], id=15)
        parsed, _ = self.parse([dict(items=tracks, count=2)])
        self.assertNotIn("vk_album", parsed[0])

    def test_closed_empty_timeout_and_incomplete_pages(self):
        self.assertEqual(self.parse([dict(items=[], count=0)])[0], [])
        with self.assertRaises(parser.VkPlaylistUnavailable):
            self.parse([parser.VkPlaylistUnavailable("Sensitive upstream details")])
        for failure in (TimeoutError(), dict(items=[], count=2), ConnectionError("Sensitive upstream details")):
            with self.subTest(failure=type(failure)), self.assertRaisesRegex(ConnectionError, "полностью"):
                self.parse([dict(items=[item(1, "First")], count=2), failure])

    def parse(self, result):
        with patch.object(parser, "vk_playlist_page", side_effect=result):
            return parser.parse_vk_playlist(VK_URL, service=object())


class VkImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await test_beta_import.SharedBetaImportTest.asyncSetUp(self, legacy=False)

    request = test_beta_import.SharedBetaImportTest.request
    rows = test_beta_import.SharedBetaImportTest.rows
    audio = test_beta_import.SharedBetaImportTest.audio

    async def test_vk_release_created_once_then_merged_with_yandex(self):
        from backend import vk_releases

        artist = "Example Artist"
        album = dict(album_id="vk:-71:12", title="New album", artist=artist, year=2025,
                     cover_url="https://sun9-9.userapi.com/vk-album-test.jpg")
        first = dict(source_id="vk:-4:1", artist=artist, title="First", duration=180,
                     vk_explicit=False, vk_album=album)
        second = dict(source_id="vk:-4:2", artist=artist, title="Second", duration=180, vk_explicit=False)
        owner = (await db.get_user(7001))["id"]
        ready_path, _, _, _ = self.audio("ready-vk")
        available = await db.upload_track(owner, "First", artist, ready_path, "telegram", duration=180)
        await db.update_track_status(available["id"], "approved", None)
        with (patch.dict(os.environ, {"VK_PLAYLIST_IMPORT_ENABLED": "1"}),
              patch.object(imports, "parse_vk_playlist", return_value=([first, second], "New album", 2))):
            preview = await self.request(7002, "POST", "/preview", json={"url": VK_URL})
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertEqual(await db.get_artist_albums(artist), [])
            batch = preview.json()["id"]
            start = await self.request(7002, "POST", f"/{batch}/start", json={"new_title": "Imported VK"})
            self.assertEqual(start.status_code, 200, start.text)
            self.assertTrue(await imports.process_metadata_portion())
            albums = await db.get_artist_albums(artist)
            self.assertEqual([(a["album_id"], a["available_count"]) for a in albums], [("vk:-71:12", 2)])
            self.assertEqual(await db.get_vk_album_cover_url(artist, album["album_id"]), album["cover_url"])
            self.assertEqual(await db.get_vk_catalog_artist("example artist"), artist)
            vk_album = await db.get_artist_album(artist, album["album_id"])
            self.assertEqual([x["title"] for x in vk_album["tracks"]], ["First", "Second"])
            self.assertIsNone(vk_album["tracks"][1]["file_path"])
            self.assertEqual(await self.rows(
                "SELECT s.source_id, s.page_url FROM imported_track_sources s JOIN tracks t ON t.id=s.track_id "
                "WHERE t.file_path IS NULL"
            ), [("vk:-4:2", "https://vk.com/audio-4_2")])
            for table in ("beta_recording_jobs", "beta_quota", "beta_offline_quota", "playlist_recording_rewards"):
                self.assertEqual(await self.rows(f"SELECT COUNT(*) FROM {table}"), [(0,)])

            async with db.get_db() as conn:
                await vk_releases.register(conn, [first, second])
                self.assertEqual(await db.get_confirmed_track_release(available["id"]),
                                 {"artist": artist, "album_id": album["album_id"]})
                await conn.execute("INSERT INTO artist_catalog_bindings VALUES (?,?,?,?,?,?)",
                                   ("example artist", artist, "456", artist, 0, 0))
                await conn.execute("INSERT INTO artist_catalog_albums(artist_key,album_id,title,year) VALUES (?,?,?,?)",
                                   ("example artist", "123", "New album", 2025))
                for position, title in enumerate(("First", "Second"), 1):
                    await conn.execute("INSERT INTO yandex_recordings(source_id,title) VALUES (?,?)",
                                       (str(position), title))
                    await conn.execute("INSERT INTO artist_catalog_tracks VALUES (?,?,?,?,?,?,?,?,?)",
                                       ("example artist", "123", 1, position, str(position), title, artist, 180000, None))
                await conn.commit()

            albums = await db.get_artist_albums(artist)
            self.assertEqual([(a["album_id"], a["available_count"]) for a in albums], [("123", 2)])
            merged = await db.get_artist_album(artist, "123")
            self.assertEqual([x["title"] for x in merged["tracks"]], ["First", "Second"])
            self.assertEqual([x["id"] for x in merged["tracks"]], [x["id"] for x in vk_album["tracks"]])
            self.assertTrue(merged["tracks"][0]["file_path"])
            self.assertIsNone(merged["tracks"][1]["file_path"])

            async with db.get_db() as conn:
                other_album = dict(album, title="Different album", album_id="vk:-71:15")
                await vk_releases.register(conn, [dict(first, vk_album=other_album), second])
                await conn.commit()
            self.assertEqual({a["album_id"] for a in await db.get_artist_albums(artist)}, {"123", "vk:-71:15"})
            self.assertEqual(await self.rows("SELECT COUNT(*) FROM vk_catalog_albums"), [(2,)])

    async def test_bot_and_mini_app_share_legacy_catalog_queue_and_recovered_job(self):
        test_beta_import.use_legacy_import_queue(self)
        self.enterContext(patch.dict(os.environ, {"VK_PLAYLIST_IMPORT_ENABLED": "1"}))
        owner = (await db.get_user(7001))["id"]
        for index, title in enumerate(("First", "Second (Live)", "Second (Clean)", "Second (Remix)")):
            ready_path = str(self.path / f"catalog-{index}.mp3")
            Path(ready_path).write_bytes(title.encode())
            track = await db.upload_track(owner, title, "Example Artist", ready_path, "telegram", duration=180)
            await db.update_track_status(track["id"], "approved", None)
        first = dict(source_id="vk:-4:1", artist="Example Artist", title="First", duration=180)
        second = dict(source_id="vk:-4:2", artist="Example Artist", title="Second", duration=180)
        self.enterContext(patch.object(imports, "parse_vk_playlist", return_value=([first, second, first.copy()], "VK test", 3)))
        account = (await db.get_user(7002))["id"]
        message = SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock())
        await bot.show_beta_import(message, account, VK_URL)
        text = message.answer.call_args.args[0]
        self.assertIn("VK Музыка", text)
        self.assertIn("1 из 3", text)
        bot_button = message.answer.call_args.kwargs["reply_markup"].inline_keyboard[0][0]
        callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=7002),
                                   data=bot_button.callback_data, answer=AsyncMock())
        with patch.object(bot, "Message", SimpleNamespace):
            await bot.start_beta_likes_import(callback)
        callback.answer.assert_awaited_once_with()
        self.assertIn("Можно слушать — 1", message.answer.call_args.args[0])
        same_account = await self.request(7002, "POST", "/preview", json={"url": VK_URL})
        self.assertTrue(same_account.json()["blocked"])

        response = await self.request(7003, "POST", "/preview", json={"url": VK_URL})
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual([preview[k] for k in ("source", "ready", "search", "duplicates")], ["vk", 1, 1, 1])
        result = await self.request(7003, "POST", f"/{preview['id']}/start", json={"new_title": "VK destination"})
        self.assertEqual(result.status_code, 200, result.text)

        self.assertEqual(await self.rows("SELECT source_id FROM beta_recording_jobs"), [("vk:-4:2",)])
        first_attempt = await beta_import.claim()
        async with db.get_db() as conn:
            await conn.execute("UPDATE beta_recording_jobs SET lease_until = 0")
            await conn.commit()
        job = await beta_import.claim()
        self.assertEqual(job["source_id"], first_attempt["source_id"])
        self.assertNotEqual(job["token"], first_attempt["token"])
        self.assertFalse(await beta_import.complete(first_attempt, self.audio("stale-vk")))
        path, url, _, _ = self.audio("new-vk")
        state = SimpleNamespace(claim=lambda scope: "lease", release=lambda scope, token: None)
        with (patch.object(bot, "UPLOADS_DIR", self.path),
              patch.object(bot, "catalog_state", return_value=state),
              patch.object(bot.fkcensor, "download_replacement", AsyncMock()) as censor,
              patch.object(bot, "download_track_smart", AsyncMock(return_value=(path, "review", url))) as search,
              patch.object(bot, "get_audio_info", return_value=(320, 180)),
              patch.object(bot, "fix_audio_tags")):
            await bot.process_beta_recording(job)
        censor.assert_not_awaited()
        self.assertEqual(search.await_args.args[0]["duration_ms"], 180000)
        pending, = await self.rows("SELECT track_id FROM beta_recording_jobs WHERE state = 'review'")
        rewards = "SELECT user_id, amount FROM transactions WHERE reason = 'import_track'"
        self.assertEqual(await self.rows(rewards), [])
        self.assertTrue(all(not row["published"] for row in await imports.recent_activity()))
        await db.update_track_status(pending[0], "approved", None)
        published = [row for row in await imports.recent_activity() if row["published"]]
        self.assertEqual([(row["title"], row["source"]) for row in published], [("Second", "vk")])
        self.assertEqual(await self.rows(rewards), [])
        self.assertEqual(await self.rows("SELECT state, COUNT(*) FROM mini_playlist_import_items GROUP BY state"), [("done", 4)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM likes"), [(2,)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM playlist_tracks WHERE playlist_id IN (SELECT id FROM user_playlists WHERE title = 'VK destination')"), [(2,)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM yandex_recordings"), [(0,)])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM yandex_import_submissions"), [(0,)])
        self.assertEqual(await self.rows("SELECT state, COUNT(*) FROM beta_quota GROUP BY state"), [("spent", 2)])
        repeat = await self.request(7003, "POST", f"/{preview['id']}/start", json={"new_title": "VK destination"})
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(await self.rows(rewards), [])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM beta_recording_jobs"), [(1,)])

    async def test_yandex_preview_after_vk_failures(self):
        tracks = [{"source_id": "71", "artist": "Artist", "title": "Song", "duration": 180,
                   "recording": ["71", "Song", 180000, "[]", None], "releases": []}]
        self.enterContext(patch.object(imports, "parse_yandex_import", return_value=(tracks, "Yandex", None, 1)))
        self.enterContext(patch.dict(os.environ, {"VK_TOKEN": "fixture-invalid", "VK_USER_AGENT": "Fixture"}))
        for index, (enabled, failure, expected) in enumerate((
            ("0", None, 503),
            ("1", None, 503),
            ("1", TimeoutError(), 503),
            ("1", parser.VkPlaylistUnavailable(), 400),
        )):
            with self.subTest(enabled=enabled, failure=type(failure)), patch.dict(os.environ, {"VK_PLAYLIST_IMPORT_ENABLED": enabled}):
                with patch.object(parser, "vk_playlist_page", side_effect=failure or ConnectionError("invalid token")):
                    vk = await self.request(7200 + index, "POST", "/preview", json={"url": VK_URL})
                self.assertEqual(vk.status_code, expected, vk.text)
                yandex = await self.request(7200 + index, "POST", "/preview", json={"url": URL})
                self.assertEqual(yandex.status_code, 200, yandex.text)
                self.assertEqual(yandex.json()["source"], "yandex")
                self.assertTrue(yandex.json()["metadata_only"])
                self.assertEqual((yandex.json()["ready"], yandex.json()["search"]), (1, 0))
