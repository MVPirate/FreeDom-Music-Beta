import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, patch

from backend import playback_background_parser as parser


TRACK = dict(provider="yandex", source_id="39049415", artist="Yanix, FLESH",
             title="Что ты с собой сделал", duration=223, url=None, cover_url=None)
SOURCE = dict(provider="soundcloud", source_id="123", page_url="https://soundcloud.com/artist/song",
              duration=223, format="hls")


class BackgroundParserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(parser.db, "DB_PATH", self.temp / "catalog.sqlite"))
        self.enterContext(patch.object(parser, "wait", AsyncMock()))
        self.enterContext(patch.object(parser.playback, "_yandex_token", return_value=""))
        self.stop = Event()
        self.path = self.temp / "state.sqlite"
        async with parser.db.get_db() as db:
            await db.executescript(parser.playback.SCHEMA)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE parser_state (id, revision, outcome, checked_at, PRIMARY KEY(id, revision))")

    async def run_records(self, records, **kwargs):
        with closing(sqlite3.connect(self.path)) as conn:
            return await parser.run_batch(records, limit=20, stop=self.stop, state=conn,
                                          allow=lambda: True, **kwargs)

    async def test_dry_run_and_reopen(self):
        with patch.object(parser, "probe", return_value=(SOURCE, False, False)) as probe:
            dry = await self.run_records([TRACK, TRACK])
            self.assertEqual(dry.counts["would_probe"], 1)
            self.assertEqual(dry.counts["duplicate"], 1)
            probe.assert_not_called()
            self.assertFalse(await parser.memory.known(TRACK))
            applied = await self.run_records([TRACK], dry_run=False)
            self.assertEqual(applied.counts["verified_soundcloud"], 1)
            result = (await parser.memory.known(TRACK))[0]
            self.assertEqual((result["last_status"], result["plays"], result["page_url"]),
                             ("verified", 0, SOURCE["page_url"]))
            again = await self.run_records([TRACK], dry_run=False)
            self.assertEqual(again.counts["checkpointed"], 1)
            probe.assert_called_once()

    async def test_transient_retry_and_stop(self):
        def stop_probe(*args):
            self.stop.set()
            return SOURCE, False, False

        with patch.object(parser, "probe", return_value=(None, False, True)):
            error = await self.run_records([TRACK], dry_run=False)
        self.assertEqual(error.counts["error"], 1)
        with patch.object(parser, "probe", side_effect=stop_probe):
            stopped = await self.run_records([TRACK], dry_run=False, retry_failed=True)
        self.assertEqual(stopped.counts["stopped"], 1)
        self.assertFalse(await parser.memory.known(TRACK))
        self.stop.clear()
        with patch.object(parser, "probe", return_value=(SOURCE, False, False)):
            recovered = await self.run_records([TRACK], dry_run=False, retry_failed=True)
        self.assertEqual(recovered.counts["soundcloud"], 1)

    async def test_moderation_and_local_file(self):
        async with parser.db.get_db() as conn:
            import json
            await conn.execute("""
                INSERT INTO external_playback
                    (id, recording, provider, source_id, page_url, moderated, verified_duration)
                VALUES (?, ?, 'hitmo', '28554623', 'https://ru.hitmox.net/song/28554623', 1, 223)
            """, (parser.playback.recording_key(TRACK), json.dumps(TRACK)))
            await conn.commit()
        with patch.object(parser, "probe", return_value=(None, False, False)) as probe:
            self.assertEqual((await self.run_records([TRACK], dry_run=False)).counts["not_found"], 1)
        self.assertTrue(probe.called)
        self.assertTrue(all(call.args[2] != "https://ru.hitmox.net/song/28554623"
                            for call in probe.call_args_list))
        local = self.temp / "existing.mp3"
        local.touch()
        result = await self.run_records([{**TRACK, "file_path": str(local)}], dry_run=False, stale_days=0)
        self.assertEqual(result.counts["local"], 1)
        self.assertFalse(await parser.memory.known(TRACK))

    async def test_catalog_selection_and_popularity(self):
        playlist_db = self.temp / "popularity.sqlite"
        with closing(sqlite3.connect(playlist_db)) as conn:
            conn.executescript("""
                CREATE TABLE artist_catalog_bindings (artist_key TEXT, yandex_artist_id TEXT);
                CREATE TABLE artist_catalog_tracks (
                    artist_key TEXT, yandex_track_id TEXT, artist TEXT, title TEXT,
                    duration_ms INT, track_id INT);
                CREATE TABLE tracks (id INT, artist TEXT, title TEXT, duration INT, file_path TEXT, status TEXT);
                CREATE TABLE yandex_recordings (
                    source_id TEXT, credits TEXT, title TEXT, duration_ms INT, track_id INT);
                CREATE TABLE track_listen_history (track_id INT);
                CREATE TABLE likes (track_id INT);
                CREATE TABLE playlist_tracks (track_id INT, playlist_id INT);
                INSERT INTO artist_catalog_bindings VALUES ('yanix', '70');
                INSERT INTO artist_catalog_tracks VALUES ('yanix', '100', 'Yanix, FLESH', 'Track', 223000, 1);
                INSERT INTO tracks VALUES (1, 'Yanix, FLESH', 'Track', 223, NULL, 'approved');
                INSERT INTO yandex_recordings VALUES ('99', '[{"name":"Thomas Mraz"}]', 'Track', 212000, NULL);
                INSERT INTO likes VALUES (1);
            """)
            popular = parser.select_records(conn, None, [])
            self.assertEqual([row["source_id"] for row in popular], ["100", "99"])
            self.assertEqual([row["source_id"] for row in parser.select_records(conn, "70", [])], ["100"])
            self.assertEqual(parser.select_records(conn, None, ["99"])[0]["artist"], "Thomas Mraz")

