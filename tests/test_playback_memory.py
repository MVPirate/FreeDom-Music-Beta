import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter, time, time_ns
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from backend import external_playback as playback, playback_memory as memory


TRACK = dict(provider="yandex", source_id="42", artist="Artist", title="Song", duration=180,
             url="https://music.yandex.ru/track/42", cover_url=None)
PAGES = {"hitmo": "https://ru.hitmox.net/song/42", "soundcloud": "https://soundcloud.com/artist/song",
         "yandex": TRACK["url"]}


class PlaybackMemoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(root) / "memory.sqlite"
        self.enterContext(patch.object(playback.db, "DB_PATH", self.path))
        self.enterContext(patch.dict(os.environ, {"BETA_PLAYBACK_MEMORY": "1"}))
        self.enterContext(patch.object(playback, "_soundcloud_scopes", return_value=[]))
        self.enterContext(patch.object(playback, "_yandex_token", return_value=""))
        playback._streams.clear()
        playback._negative.clear()
        # Simulate a database from before this migration, with a cover-only card.
        async with playback.db.get_db() as conn:
            await conn.executescript(playback.SCHEMA.removesuffix(memory.SCHEMA))
            await conn.execute("""
                INSERT INTO external_playback (id, recording, cover_url) VALUES (?, ?, ?)
            """, (playback.recording_key(TRACK), json.dumps(TRACK), "https://example.test/cover.jpg"))
            await conn.commit()
        await self.migrate()

    async def migrate(self):
        async with playback.db.get_db() as conn:
            await conn.executescript(playback.SCHEMA)
            await memory.migrate(conn)

    def receipt(self, result, track=TRACK):
        return dict(id=playback.recording_key(track), identity=memory.identity(track),
                    source=result["memory_source"], generation=result["generation"],
                    attempt=f"{time_ns():020d}", expires=int(time()) + 600,
                    checked=result["memory_checked"], probe_ms=result["memory_probe_ms"],
                    format=result.get("format", "mp3"), duration=result["duration"],
                    title=track["title"], moderation=result["memory_moderation"])

    async def confirm(self, receipt, event="playing"):
        return await memory.confirm(receipt, event, playback.moderation_stamp)

    @staticmethod
    def candidate(provider, version="first"):
        return "42", PAGES[provider], f"https://stream.example/{version}?signature=secret", None

    def yandex(self, track, deadline, *, stop=None):
        provider, source_id = "yandex", playback.catalog.yandex_track_id(track)
        return {"status": "ready", "provider": provider, "duration": track["duration"],
                "url": self.candidate(provider)[2],
                **playback._memory_source(provider, source_id, PAGES[provider], playback.monotonic())}

    async def test_server_verification_is_separate_and_probe_failure_preserves_a_play(self):
        source = dict(provider="soundcloud", source_id="42", page_url=PAGES["soundcloud"],
                      format="hls", duration=180)
        self.assertTrue(await memory.remember_verified(TRACK, source))
        [verified] = await memory.known(TRACK)
        self.assertEqual((verified["plays"], verified["last_status"]), (0, "verified"))
        await memory.failed_probes(TRACK, [(verified, "timeout")])
        [unavailable] = await memory.known(TRACK)
        self.assertEqual((unavailable["plays"], unavailable["last_status"]), (0, "timeout"))
        receipt = self.receipt(dict(memory_source=("soundcloud", "42", PAGES["soundcloud"]),
                                    generation="fixture", memory_checked=int(time()), memory_probe_ms=30,
                                    duration=180, format="hls", memory_moderation=None))
        self.assertTrue(await self.confirm(receipt, "stable"))
        await memory.failed_probes(TRACK, [(unavailable, "timeout")])
        [confirmed] = await memory.known(TRACK)
        self.assertEqual((confirmed["plays"], confirmed["last_status"], confirmed["errors"]), (1, "stable", 1))
        await memory.failed_probes(TRACK, [(confirmed, "timeout")])
        [confirmed] = await memory.known(TRACK)
        self.assertEqual((confirmed["plays"], confirmed["last_status"], confirmed["errors"]), (1, "stable", 2))
        self.assertEqual(confirmed["last_probe_status"], "timeout")
        self.assertFalse(await memory.remember_verified(TRACK, {**source, "page_url": PAGES["soundcloud"] + "?secret=1"}))
        self.assertFalse(await memory.remember_verified(TRACK, {**source, "provider": "hitmo", "source_id": "28554623",
                                                               "page_url": "https://ru.hitmox.net/song/28554623",
                                                               "format": "mp3"}))

    async def test_canonical_hitmo_slug_is_remembered_for_renewal(self):
        page = "https://hitmo.co/track/artist-song-123"
        source_id = "artist-song-123"
        data = playback._memory_source("hitmo", source_id, page, playback.monotonic())
        self.assertEqual(data["memory_source"], ("hitmo", source_id, page))
        source = dict(provider="hitmo", source_id=source_id, page_url=page, format="mp3", duration=180)
        self.assertTrue(await memory.remember_verified(TRACK, source))
        [verified] = await memory.known(TRACK)
        self.assertEqual((verified["source_id"], verified["page_url"]), (source_id, page))
        self.assertFalse(await memory.remember_verified(TRACK, {**source, "source_id": "unrelated-slug"}))

    async def test_repair_uses_matching_successful_receipt_and_is_idempotent(self):
        receipt = self.receipt(dict(memory_source=("hitmo", "42", PAGES["hitmo"]),
                                    generation="fixture", memory_checked=int(time()), memory_probe_ms=20,
                                    duration=180, memory_moderation=None))
        self.assertTrue(await self.confirm(receipt, "stable"))
        async with playback.db.get_db() as conn:
            await conn.execute("UPDATE playback_memory_sources SET last_status='timeout'")
            await conn.execute("ALTER TABLE playback_memory_sources DROP COLUMN last_probe_status")
            await conn.commit()
            await memory.migrate(conn)
            await memory.migrate(conn)
        [source] = await memory.known(TRACK)
        self.assertEqual((source["plays"], source["last_status"]), (1, "stable"))
        self.assertTrue(await self.confirm(receipt, "media_error"))
        async with playback.db.get_db() as conn:
            await memory.repair_probe_status(conn)
            await conn.commit()
        [source] = await memory.known(TRACK)
        self.assertEqual(source["last_status"], "media_error")

    async def test_first_play_and_known_page_reissue_for_hitmo_and_soundcloud(self):
        for provider in ("hitmo", "soundcloud"):
            with self.subTest(provider=provider):
                track = {**TRACK, "source_id": "42" if provider == "hitmo" else "43", "url": None}
                calls = []

                def probe(track, requested, page, *args, **kwargs):
                    calls.append((requested, page))
                    return (self.candidate(provider), False, False) if requested == provider else (None, False, False)

                with patch.object(playback, "_probe_provider", side_effect=probe):
                    first = await playback.resolve(track, [])
                    self.assertGreaterEqual(sum(page is None for _, page in calls), 1)
                    self.assertEqual(await memory.known(track), [])
                    receipt = self.receipt(first, track)
                    self.assertTrue(await self.confirm(receipt))
                    self.assertTrue(await self.confirm(receipt, "stable"))
                    self.assertFalse(await self.confirm(receipt))
                    playback._streams.clear()
                    calls.clear()
                    started = perf_counter()
                    second = await playback.resolve({**track, "cover_url": "https://example.test/alternate"}, [])
                    self.assertEqual(calls, [(provider, PAGES[provider])])
                    self.assertNotEqual(first["generation"], second["generation"])
                    self.assertEqual((await memory.known(track))[0]["plays"], 1)
                    print(f"{provider} durable reissue: {(perf_counter() - started)*1000:.1f} ms, 0 searches, 1 probe")

    async def test_yandex_survives_migration_and_new_process_and_preserves_cover(self):
        with (patch.object(playback, "_yandex_token", return_value="test"),
              patch.object(playback, "_probe_provider", return_value=(None, False, False)) as search,
              patch.object(playback, "_yandex_stream", side_effect=self.yandex) as exact):
            first = await playback.resolve(TRACK, [])
            self.assertEqual(search.call_count, 2)
            self.assertEqual(exact.call_count, 1)
            self.assertTrue(await self.confirm(self.receipt(first)))
            entry = (await memory.known(TRACK))[0]
            self.assertEqual(entry["source_id"], "42")
            self.assertNotIn("signature", repr(dict(entry)))
        await self.migrate()
        await self.migrate()
        async with playback.db.get_db() as conn:
            await conn.execute("UPDATE external_playback SET cover_url=?", ("https://example.test/new.jpg",))
            await conn.commit()
        self.assertEqual((await playback.saved(playback.recording_key(TRACK)))["cover_url"], "https://example.test/new.jpg")
        # An independently started process receives the same recording through a bound VK card.
        code = """
import asyncio, json, sys
from time import perf_counter
from unittest.mock import Mock, patch
from backend import external_playback as p
p.db.DB_PATH = sys.argv[1]
track = json.loads(sys.argv[2])
async def run():
    exact = Mock(return_value=dict(status='ready', provider='yandex', duration=180,
                                   url='https://stream.example/new', cover_url=None))
    with patch.object(p, '_yandex_token', return_value='test'), patch.object(p, '_yandex_stream', exact):
        with patch.object(p, '_probe_provider', side_effect=AssertionError('unexpected global search')):
            started = perf_counter()
            result = await p.resolve(track, [])
            assert result['status'] == 'ready' and result['url'].endswith('/new') and exact.call_count == 1
            print(f'Yandex durable reissue: {(perf_counter()-started)*1000:.1f} ms, 0 searches, 1 exact lookup')
asyncio.run(run())
"""
        track = {**TRACK, "provider": "vk", "source_id": "vk:1", "yandex_track_id": "42", "url": None}
        result = await asyncio.to_thread(subprocess.run, [sys.executable, "-B", "-c", code, str(self.path),
                                         json.dumps(track)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        print(result.stdout.strip())

    async def test_expiry_delayed_failure_and_distinct_versions(self):
        with (patch.object(playback, "_yandex_token", return_value="test"),
              patch.object(playback, "_probe_provider", return_value=(None, False, False)) as search,
              patch.object(playback, "_yandex_stream", side_effect=self.yandex) as exact):
            first = await playback.resolve(TRACK, [])
            earlier = self.receipt(first)
            await self.confirm(earlier)
            key = next(iter(playback._streams))
            playback._streams[key] = (0, playback._streams[key][1])
            search.reset_mock()
            exact.reset_mock()
            second = await playback.resolve(TRACK, [])
            latest = self.receipt(second)
            await self.confirm(latest, "stable")
            self.assertTrue(await self.confirm(earlier, "network_error"))
            self.assertFalse(await self.confirm(earlier, "network_error"))
            self.assertEqual(search.call_count, 0)
            self.assertEqual(exact.call_count, 1)
            entry = (await memory.known(TRACK))[0]
            self.assertEqual((entry["last_status"], entry["plays"], entry["errors"]), ("stable", 2, 1))
            for change in ({"title": "Song (Remix)"}, {"title": "Song (Live)"}, {"title": "Song (Clean)"},
                           {"artist": "Different"}, {"duration": 177}, {"source_id": "43", "url": None}):
                self.assertEqual(await memory.known({**TRACK, **change}), [])

    async def test_yandex_refresh_reissues_same_provider_before_global_search(self):
        with (patch.object(playback, "_yandex_token", return_value="test"),
              patch.object(playback, "_probe_provider", return_value=(None, False, False)) as search,
              patch.object(playback, "_yandex_stream", side_effect=self.yandex) as exact):
            first = await playback.resolve(TRACK, [])
            search.reset_mock()
            exact.reset_mock()
            result = await playback.resolve(TRACK, ["yandex"], rejected=([], first["generation"]), refresh=True)
            self.assertEqual(result["provider"], "yandex")
            self.assertNotEqual(first["generation"], result["generation"])
            search.assert_not_called()
            exact.assert_called_once()

    async def test_moderation_precedes_memory_and_obsoletes_receipt(self):
        def probe(track, provider, page, *args, **kwargs):
            return self.candidate(provider), False, False

        with patch.object(playback, "_probe_provider", side_effect=probe) as request:
            first = await playback.resolve(TRACK, ["hitmo"])
            receipt = self.receipt(first)
            await self.confirm(receipt)
            await playback._store(TRACK, ("hitmo", *self.candidate("hitmo")), duration=180, moderated=True)
            self.assertFalse(await self.confirm(receipt, "stable"))
            request.reset_mock()
            result = await playback.resolve(TRACK, [])
            self.assertEqual(result["provider"], "hitmo")
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[2], PAGES["hitmo"])

    async def test_user_tickets_and_admission_are_independent_of_shared_source(self):
        import api
        from fastapi import HTTPException, Response

        one, two = {"id": 101}, {"id": 202}
        def ticket(user):
            return api.external_catalog.pack(TRACK, user["id"], api.STREAM_SECRET_KEY, scope="external-playback")

        admitted = AsyncMock(return_value=True)
        subscription = AsyncMock()
        with (patch.object(api.beta, "enabled", return_value=True),
              patch.object(api.beta, "stream_admitted", admitted),
              patch.object(api.external_catalog, "enabled", return_value=True),
              patch.object(api, "require_stream_subscription", subscription),
              patch.object(api.audio_cache, "configured", return_value=None),
              patch.object(playback, "_yandex_token", return_value="test"),
              patch.object(playback, "_probe_provider", return_value=(None, False, False)) as search,
              patch.object(playback, "_yandex_stream", side_effect=self.yandex) as exact):
            first = await api.api_external_playback(api.ExternalPlaybackRequest(ticket=ticket(one)), Response(), one)
            self.assertNotIn("memory_source", first)
            report = api.PlaybackMemoryReport(receipt=first["confirmation"], event="playing")
            forged = report.model_copy(update={"receipt": "forged.signature"})
            self.assertFalse((await api.api_confirm_external_playback(forged, Response(), one))["recorded"])
            self.assertFalse((await api.api_confirm_external_playback(report, Response(), two))["recorded"])
            self.assertTrue((await api.api_confirm_external_playback(report, Response(), one))["recorded"])
            self.assertFalse((await api.api_confirm_external_playback(report, Response(), one))["recorded"])
            playback._streams.clear()
            search.reset_mock()
            exact.reset_mock()
            admitted.return_value = False
            with self.assertRaises(HTTPException) as denied:
                await api.api_external_playback(api.ExternalPlaybackRequest(ticket=ticket(two)), Response(), two)
            self.assertEqual(denied.exception.status_code, 403)
            self.assertEqual(exact.call_count, 0)
            admitted.return_value = True
            second = await api.api_external_playback(api.ExternalPlaybackRequest(ticket=ticket(two)), Response(), two)
            self.assertEqual(second["provider"], "yandex")
            self.assertEqual(search.call_count, 0)
            self.assertEqual(exact.call_count, 1)
            self.assertEqual([call.args for call in subscription.await_args_list], [(101,), (202,)])

    async def test_failed_known_variant_uses_known_reserve_without_search(self):
        def probe(track, provider, page, *args, **kwargs):
            if page is None:
                raise AssertionError("unexpected global search")
            if provider == "hitmo":
                return None, False, True
            return self.candidate(provider), False, False

        for provider in ("hitmo", "soundcloud"):
            result = {"generation": provider, "duration": 180, "memory_moderation": None,
                      **playback._memory_source(provider, "42", PAGES[provider], playback.monotonic())}
            receipt = self.receipt(result)
            if provider == "hitmo":
                receipt["probe_ms"] = 1
            else:
                receipt["probe_ms"] = 100
            await self.confirm(receipt, "stable")
        with patch.object(playback, "_probe_provider", side_effect=probe) as request:
            result = await playback.resolve(TRACK, [])
        self.assertEqual(result["provider"], "soundcloud")
        self.assertEqual([(call.args[1], call.args[2]) for call in request.call_args_list],
                         [("hitmo", PAGES["hitmo"]), ("soundcloud", PAGES["soundcloud"])])
        with patch.dict(os.environ, {"BETA_PLAYBACK_MEMORY": "0"}):
            self.assertEqual(await memory.known(TRACK), [])
        key = memory.identity(TRACK)
        other = memory.identity({**TRACK, "title": "Another"})
        entries = (await memory.known_many((key, key, other)))[key]
        self.assertEqual(len(entries), 2)
        self.assertEqual([(row["provider"], row["errors"]) for row in entries], [("soundcloud", 0), ("hitmo", 1)])

    def test_exact_yandex_id_with_changed_version_is_rejected_before_stream_lookup(self):
        downloads = Mock()
        item = SimpleNamespace(id=42, available=True, duration_ms=180000, title="Song", version="Live",
                               artists=[SimpleNamespace(id=1, name="Artist")], get_download_info=downloads)
        with patch("yandex_music.Client") as client:
            client.return_value.tracks.return_value = [item]
            self.assertIsNone(playback._yandex_stream(TRACK, playback.monotonic() + 1))
            downloads.assert_not_called()
