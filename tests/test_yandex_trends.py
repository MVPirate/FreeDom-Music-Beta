from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import database, mini_playlist_import, yandex_trends


class YandexTrendsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(database, "DB_PATH", str(Path(temp.name) / "trends.db")))
        await database.init_db()

    async def test_daily_refresh_keeps_unchanged_snapshot_and_applies_new_order(self):
        first = {"source_id": "1", "artist": "Artist", "title": "First"}
        second = {"source_id": "2", "artist": "Artist", "title": "Second"}
        timezone = yandex_trends.TIMEZONE
        url = "https://music.yandex.ru/chart"
        with patch.object(yandex_trends, "fetch_entries", side_effect=[[first, second], [first, second],
                                                                         [second, first]]) as fetch:
            await yandex_trends.set_source(url)
            self.assertFalse(await yandex_trends.refresh_due(datetime(2026, 12, 2, 2, 59, tzinfo=timezone)))
            self.assertFalse(await yandex_trends.refresh_due(datetime(2026, 12, 2, 3, 0, tzinfo=timezone)))
            self.assertFalse(await yandex_trends.refresh_due(datetime(2026, 12, 2, 3, 1, tzinfo=timezone)))
            self.assertTrue(await yandex_trends.refresh_due(datetime(2026, 12, 3, 3, 0, tzinfo=timezone)))
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual((await yandex_trends.get_snapshot())["entries"], [second, first])

    async def test_failed_refresh_leaves_last_successful_chart_available(self):
        entries = [{"source_id": "1", "artist": "Artist", "title": "Song"}]
        with patch.object(yandex_trends, "fetch_entries", side_effect=[entries, ValueError("empty")]):
            await yandex_trends.set_source("https://music.yandex.ru/chart")
            with self.assertRaises(ValueError):
                await yandex_trends.refresh_due(datetime(2026, 12, 2, 3, tzinfo=yandex_trends.TIMEZONE))
        self.assertEqual((await yandex_trends.get_snapshot())["entries"], entries)

    async def test_manual_and_nightly_import_queue_only_missing_tracks(self):
        async with database.get_db() as conn:
            await conn.execute("INSERT INTO users (id, telegram_id) VALUES (11, 111)")
            await conn.commit()
        entries = [
            {"source_id": ident, "artist": "Artist", "title": title}
            for ident, title in (("1", "First"), ("2", "Second"))
        ]
        metadata = [
            dict(entry, duration=180, recording=(entry["source_id"], entry["title"], 180000, "[]", None),
                 releases=[])
            for entry in entries
        ]
        url = "https://music.yandex.ru/chart"
        with patch.object(yandex_trends, "fetch_entries", return_value=entries):
            await yandex_trends.set_source(url)
        tz = yandex_trends.TIMEZONE
        audio = str(Path(database.DB_PATH).with_name("first.mp3"))
        Path(audio).write_bytes(b"fixture")
        await database.save_yandex_metadata(metadata, None)
        saved = await database.save_yandex_import(
            "1", 11, "Artist", "First", 180, None, 0, None,
            audio=(audio, url, 192, 180), auto_approve=True,
        )
        self.assertEqual(saved["status"], "approved")
        with patch.object(yandex_trends, "fetch_entries", return_value=metadata) as fetch:
            await yandex_trends.request_download()
            await yandex_trends.request_download()
            self.assertTrue(await yandex_trends.refresh_due(datetime(2026, 12, 2, 1, tzinfo=tz), 11))
            queued, = await mini_playlist_import.pending_items()
            self.assertTrue(queued["trends_import"])
            self.assertEqual(mini_playlist_import.read_item_metadata(queued)["source_id"], "2")
            self.assertFalse(await yandex_trends.refresh_due(datetime(2026, 12, 2, 3, tzinfo=tz), 11))
            self.assertEqual(fetch.call_count, 1)
            await mini_playlist_import.finish_item((queued["batch_id"], queued["position"]))
            self.assertTrue(await yandex_trends.refresh_due(datetime(2026, 12, 2, 3, 5, tzinfo=tz), 11))
            self.assertFalse(await yandex_trends.refresh_due(datetime(2026, 12, 2, 3, 6, tzinfo=tz), 11))
        self.assertFalse((await yandex_trends.download_status())["requested"])
        self.assertEqual(await mini_playlist_import.statuses(11), [])

    def test_playlist_url_is_normalized_and_external_host_is_rejected(self):
        self.assertEqual(yandex_trends.canonical_url("https://music.yandex.ru/users/test/playlists/1?share=1"),
                         "https://music.yandex.ru/users/test/playlists/1")
        with self.assertRaises(ValueError):
            yandex_trends.canonical_url("https://example.net/chart")

    def test_playlist_keeps_first_hundred_unique_entries_in_provider_order(self):
        source = [{"source_id": str(i), "artist": "Artist", "title": f"Track {i}"} for i in range(110, 0, -1)]
        with patch.object(yandex_trends, "parse_yandex_import",
                          return_value=([source[0], *source], "Title", None, len(source) + 1)):
            entries = yandex_trends.fetch_entries("https://music.yandex.ru/users/test/playlists/1")
        self.assertEqual(entries, source[:100])

    async def test_empty_playlist_can_replace_snapshot_but_missing_metadata_cannot(self):
        url = "https://music.yandex.ru/users/test/playlists/1"
        with patch.object(yandex_trends, "parse_yandex_import", return_value=([], "Empty", None, 0)):
            self.assertEqual((await yandex_trends.set_source(url))["count"], 0)
        with patch.object(yandex_trends, "parse_yandex_import", return_value=([], "Incomplete", None, 1)):
            with self.assertRaises(ValueError):
                await yandex_trends.set_source(url)
        self.assertEqual((await yandex_trends.get_snapshot())["entries"], [])
