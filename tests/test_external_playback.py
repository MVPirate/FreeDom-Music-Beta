import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from time import perf_counter, sleep
from unittest.mock import AsyncMock, MagicMock, patch

import requests

from backend import downloader, external_playback as playback


TRACK = dict(artist="Example Artist", title="Example Song", duration=180, provider="yandex",
             source_id="42", url="https://music.yandex.ru/track/42", cover_url=None)
SOURCE_PAGE = "https://ru.hitmox.net/song/42"
STREAM = "https://cdn1.deliciousoranges.com/current.mp3"
HLS_PAGE = "https://soundcloud.com/example-artist/example-song"
HLS_URL = "https://playback.media-streaming.soundcloud.cloud/song/main.m3u8"
HLS_MANIFEST = ("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:30\n"
                "#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-MAP:URI=\"init.mp4\"\n"
                + "".join(f"#EXTINF:30,\npart{i}.m4s\n" for i in range(6))
                + "#EXT-X-ENDLIST\n")


class ExternalPlaybackTest(unittest.IsolatedAsyncioTestCase):
    def test_mp3_frame_count_requires_matching_size_and_mpeg_frames(self):
        prefix = bytearray(1024)
        header = bytes.fromhex("fffb9000")
        prefix[:4] = header
        prefix[417:421] = header
        frames, size = 1000, 417960
        prefix[36:52] = b"Info" + b"".join(value.to_bytes(4, "big") for value in (3, frames, size))
        parse = playback.streams._declared_mp3_duration
        self.assertAlmostEqual(parse(prefix, size), frames * 1152 / 44100)
        self.assertIsNone(parse(prefix, size + 100))
        self.assertIsNone(parse(prefix[:128], size))
        prefix[417] = 0
        self.assertIsNone(parse(prefix, size))

    async def asyncSetUp(self):
        admission = playback.playback_admission
        self.enterContext(patch.object(admission, "_provider_until", {}))
        self.enterContext(patch.object(admission, "_pressure_until", 0))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(playback.db, "DB_PATH", Path(directory) / "test.sqlite"))
        self.enterContext(patch.dict(os.environ, {"BETA_SOUNDCLOUD_RELEASE_BINDINGS": "{}"}))
        self.enterContext(patch.object(downloader, "_sc_trusted_page", return_value=(None, "")))
        self.enterContext(patch.object(playback, "soundcloud_cooldown_remaining", return_value=0))
        self.enterContext(patch.object(playback, "_yandex_token", return_value=""))
        playback._streams.clear()
        playback._negative.clear()
        self.addAsyncCleanup(self.cancel_refreshes)
        playback.catalog._search_provider.cache_clear()
        playback.catalog._soundcloud_listing.cache_clear()
        async with playback.db.get_db() as conn:
            await conn.executescript(playback.SCHEMA)

    async def cancel_refreshes(self):
        tasks = list(playback._refreshes.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        playback._refreshes.clear()

    async def test_metadata_only_beta_never_probes_saved_yandex_audio(self):
        known = dict(provider="yandex", page_url=TRACK["url"], source_id="42",
                     format="mp3", duration=180, plays=2, last_probe_status=None)
        with (patch.dict(os.environ, {"PUBLIC_BETA": "1", "BETA_YANDEX_METADATA_ONLY": "1",
                                      "YANDEX_DIRECT_ENABLED": "1", "BETA_PLAYBACK_ROLLOUT": "all"}),
              patch.object(playback, "_yandex_token", return_value="fixture"),
              patch.object(playback.memory, "known", new=AsyncMock(return_value=[known])),
              patch.object(playback, "_yandex_stream") as direct,
              patch.object(playback, "_probe_provider", return_value=(None, False, False)) as probe):
            self.assertEqual(playback.catalog.yandex_track_id(TRACK), "42")
            self.assertFalse(downloader.yandex_direct_enabled())
            self.assertTrue(playback.rollout.blocked_yandex_file({"source": "yandex_direct"}))
            self.assertEqual((await playback.resolve(TRACK, []))["status"], "not_found")
            self.assertEqual({call.args[1] for call in probe.call_args_list}, {"soundcloud", "hitmo"})
            direct.assert_not_called()
        with patch.dict(os.environ, {"PUBLIC_BETA": "0", "BETA_YANDEX_METADATA_ONLY": "1"}):
            self.assertFalse(playback.rollout.blocked_yandex_file({"source": "yandex"}))

    async def test_metadata_only_tries_verified_hitmo_without_search(self):
        known = dict(provider="hitmo", page_url=SOURCE_PAGE, source_id="42",
                     format="mp3", duration=180, plays=1, last_probe_status=None)
        with (patch.dict(os.environ, {"PUBLIC_BETA": "1", "BETA_YANDEX_METADATA_ONLY": "1",
                                      "BETA_ORDERED_SOURCES": "1", "BETA_PLAYBACK_ROLLOUT": "all"}),
              patch.object(playback.memory, "known", new=AsyncMock(return_value=[known])),
              patch.object(playback, "_probe_provider", return_value=(("42", SOURCE_PAGE, STREAM, None), False, False)) as probe):
            result = await playback.resolve(TRACK, [])
            self.assertEqual(result["status"], "ready")
            self.assertEqual(result["provider"], "hitmo")
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1:3], ("hitmo", SOURCE_PAGE))
            self.assertTrue(probe.call_args.kwargs["direct_only"])

    async def test_beta_order_overrides_remembered_yandex_and_fast_hitmo(self):
        known = dict(provider="yandex", page_url=TRACK["url"], source_id="42",
                     format="mp3", duration=180, plays=2, last_probe_status=None)
        available = {"soundcloud", "hitmo"}
        def probe(track, provider, page, *args, **kwargs):
            if provider == "soundcloud":
                sleep(.08)
            if provider not in available:
                return None, False, False
            url = HLS_PAGE if provider == "soundcloud" else SOURCE_PAGE
            return ("42", url, STREAM, None), False, False

        with (patch.dict(os.environ, {"PUBLIC_BETA": "1", "BETA_ORDERED_SOURCES": "1"}),
              patch.object(playback, "_yandex_token", return_value="configured"),
              patch.object(playback.memory, "known", return_value=[known]),
              patch.object(playback, "_probe_provider", side_effect=probe),
              patch.object(playback, "_yandex_stream", return_value={
                  "status": "ready", "provider": "yandex", "url": STREAM, "duration": 180}),
              patch.object(playback, "FALLBACK_DELAY", .01),
              patch.object(playback, "YANDEX_HEDGE_DELAY", .02)):
            for expected in ("soundcloud", "hitmo", "yandex"):
                playback._streams.clear()
                result = await playback.resolve(TRACK, [])
                self.assertEqual(result["provider"], expected)
                playback._streams.clear()
                self.assertTrue(await playback.prepare(TRACK, kind="wave"))
                self.assertEqual((await playback.resolve(TRACK, []))["provider"], expected)
                available.discard(expected)

    async def test_expanded_preview_is_short_lived_and_scoped_to_compatible_generation(self):
        track = {**TRACK, "artist": "Yanix, FLESH", "title": "Что ты с собой сделал (Explicit)"}
        url = STREAM + "?Expires=1600"
        with (patch.dict(os.environ, {"PUBLIC_BETA": "1", "BETA_PLAYBACK_ROLLOUT": "selected",
                                      "BETA_PLAYBACK_ROLLOUT_RECORDINGS": "yandex:42"}),
              patch.object(playback, "monotonic", return_value=100),
              patch.object(playback, "time", return_value=1000)):
            key = playback._stream_key(track, frozenset(), None)
            result = dict(url=url, provider="hitmo", generation="fixture")
            self.assertTrue(playback._cache_stream(key, result, track=track))
            self.assertEqual(await playback.prepared_preview(track, "fixture"),
                             dict(url=url, format="mp3", ready_for_ms=60000, duration_ms=180000))
            self.assertIsNone(await playback.prepared_preview({**track, "title": "Другая версия"}, "fixture"))
            self.assertIsNone(await playback.prepared_preview(track, "superseded"))
            self.assertFalse(playback._cache_stream(key, {**result, "url": url + "&session_id=private"}, track=track))
            playback.invalidate(playback.recording_key(track), generation="fixture")
            self.assertIsNone(await playback.prepared_preview(track, "fixture"))

    def test_yandex_limiting_does_not_hold_lock_while_waiting(self):
        now = 100

        def wait(seconds):
            nonlocal now
            self.assertFalse(downloader._yandex_direct_lock.locked())
            now += seconds

        with (patch.object(downloader, "_yandex_direct_next_request", 102),
              patch.object(downloader, "monotonic", side_effect=lambda: now),
              patch.object(downloader.time, "sleep", side_effect=wait),
              patch.object(downloader.YandexRequest, "_request_wrapper", return_value="ready") as send):
            request = downloader._YandexDirectRequest()
            request.playback_timeout = lambda: 105 - now
            url = "https://api.music.yandex.net/tracks/42"
            self.assertEqual(request._request_wrapper("GET", url), "ready")
            send.assert_called_once_with("GET", url, timeout=3)
            self.assertEqual(downloader._yandex_direct_next_request, 104)
            request.playback_timeout = lambda: 1
            with self.assertRaises(TimeoutError):
                request._request_wrapper("GET", url)

    async def test_expanded_catalog_page_precedes_global_search(self):
        track = {**TRACK, "provider": "hitmo", "source_id": "hitmo:/song/42", "url": SOURCE_PAGE}
        calls = []

        def probe(_, provider, page, *args, **kwargs):
            calls.append((provider, page))
            return (("42", page, STREAM, None), False, False) if page == SOURCE_PAGE else (None, False, False)

        with (patch.dict(os.environ, {"PUBLIC_BETA": "1", "BETA_PLAYBACK_ROLLOUT": "all"}),
              patch.object(playback, "_soundcloud_scopes", return_value=[]),
              patch.object(playback, "_probe_provider", side_effect=probe)):
            self.assertEqual((await playback.resolve(track, ()))["provider"], "hitmo")
            self.assertEqual(calls, [("hitmo", SOURCE_PAGE)])

    async def test_signed_mp3_replay_at_30_seconds_and_four_minutes_then_expires(self):
        elapsed = 0
        url = STREAM + "?Expires=1300"
        with (patch.object(playback, "monotonic", side_effect=lambda: elapsed),
              patch.object(playback, "time", side_effect=lambda: 1000 + elapsed),
              patch.object(playback, "_schedule_refresh"),
              patch.object(playback, "_resolve", return_value=("42", SOURCE_PAGE, url, None)) as probe):
            first = await playback.resolve(TRACK, [])
            for elapsed in (30, 240):
                replay = await playback.resolve(TRACK, [])
                self.assertEqual(replay["generation"], first["generation"])
                self.assertTrue(replay["reused"])
            probe.assert_called_once()
            elapsed = 291
            probe.return_value = ("42", SOURCE_PAGE, STREAM + "?Expires=1900", None)
            new = await playback.resolve(TRACK, [])
            self.assertNotEqual(new["generation"], first["generation"])
            replay = await playback.resolve(TRACK, ["hitmo"], rejected=([], first["generation"]), refresh=True)
            self.assertEqual(replay["generation"], new["generation"])
            self.assertEqual(probe.call_count, 2)

    async def test_refresh_updates_same_source_before_expiry(self):
        old_url = STREAM + "?Expires=1012"
        new_url = STREAM + "?Expires=1600"
        await playback._store(TRACK, ("hitmo", "42", SOURCE_PAGE, old_url, None), duration=180)
        with (patch.object(playback, "time", return_value=1000),
              patch.object(playback, "_resolve", return_value=("42", SOURCE_PAGE, old_url, None)) as probe):
            first = await playback.resolve(TRACK, [])
            key = next(iter(playback._streams))
            playback._streams[key] = (playback.monotonic() + 5, playback._streams[key][1])
            self.assertEqual((await playback.resolve(TRACK, []))["generation"], first["generation"])
            probe.return_value = ("42", SOURCE_PAGE, new_url, None)
            await playback._refreshes[key]
            replay = await playback.resolve(TRACK, [])
            self.assertEqual(replay["url"], new_url)
            self.assertNotEqual(replay["generation"], first["generation"])
            self.assertTrue(replay["reused"])
            self.assertEqual(probe.call_count, 2)

    async def test_durable_alternative_and_revision_isolation(self):
        signed = STREAM + "?Expires=1600"
        alternative = ("hitmo", "42", SOURCE_PAGE, signed, None)
        primary = ("soundcloud", "43", HLS_PAGE, None, None)
        await playback._store(TRACK, primary, duration=180)
        await playback._store(TRACK, alternative, duration=180, keep_primary=True)
        playback._streams.clear()
        with (patch.object(playback, "time", return_value=1000),
              patch.object(playback, "_probe_provider", side_effect=[
                  (None, False, False), (alternative[1:], False, False),
              ]) as probe):
            chosen = await playback.resolve(TRACK, [])
            self.assertEqual(chosen["provider"], "hitmo")
            self.assertEqual([call.args[2] for call in probe.call_args_list], [HLS_PAGE, SOURCE_PAGE])
        changed = {**TRACK, "title": TRACK["title"] + " (Live)"}
        self.assertEqual(playback.recording_key(changed), playback.recording_key(TRACK))
        with patch.object(playback, "_probe_provider", return_value=(None, False, False)) as probe:
            result = await playback.resolve(changed, [])
            self.assertNotEqual(result["status"], "ready")
            self.assertTrue(all(call.args[2] is None for call in probe.call_args_list))
        async with playback.db.get_db() as conn, conn.execute(
            "SELECT page_url, successes FROM external_playback_verified_sources"
        ) as cursor:
            self.assertEqual({tuple(row) for row in await cursor.fetchall()}, {(HLS_PAGE, 1), (SOURCE_PAGE, 2)})

    async def test_cache_bounds_and_short_negative(self):
        with patch.object(playback, "STREAM_CACHE_LIMIT", 4):
            for number in range(10):
                playback._cache_stream((number,), {"provider": "hitmo", "url": STREAM})
            self.assertEqual(list(playback._streams), [(6,), (7,), (8,), (9,)])
        with patch.object(playback, "_resolve_uncached", AsyncMock(return_value={"status": "not_found"})) as resolve:
            await playback.resolve(TRACK, [])
            await playback.resolve(TRACK, [])
            self.assertEqual(resolve.await_count, 1)
            key = next(iter(playback._negative))
            playback._negative[key] = 0
            resolve.return_value = {"status": "unavailable"}
            await playback.resolve(TRACK, [])
            await playback.resolve(TRACK, [])
            self.assertEqual(resolve.await_count, 3)
        with patch.object(playback, "SOURCE_HISTORY_LIMIT", 2):
            for source_id in ("10", "20", "30"):
                track = {**TRACK, "source_id": source_id, "url": f"https://music.yandex.ru/track/{source_id}"}
                await playback._store(track, ("hitmo", "42", SOURCE_PAGE, STREAM, None), duration=180)
        async with playback.db.get_db() as conn, conn.execute(
            "SELECT recording_id FROM external_playback_verified_sources"
        ) as cursor:
            ids = {row["recording_id"] for row in await cursor.fetchall()}
            self.assertEqual(len(ids), 2)
            self.assertIn(playback.recording_key(track), ids)

    async def test_new_process_reads_verified_page_without_reusing_old_url(self):
        old_url = STREAM + "?Expires=1600"
        with (patch.object(playback, "time", return_value=1000),
              patch.object(playback, "_resolve", return_value=("42", SOURCE_PAGE, old_url, None))):
            old = await playback.resolve(TRACK, [])
        script = """
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch
from backend import external_playback as playback

async def main():
    database, track, page, url = sys.argv[1:]
    playback.db.DB_PATH = Path(database)
    assert not playback._streams
    with (patch.object(playback, "_resolve", return_value=("42", page, url, None)) as probe,
          patch.object(playback, "_yandex_token", return_value="")):
        result = await playback.resolve(json.loads(track), [])
        assert probe.call_count == 1 and probe.call_args.args[2] == page
        print(json.dumps(result))

asyncio.run(main())
"""
        command = [sys.executable, "-B", "-c", script, str(playback.db.DB_PATH), json.dumps(TRACK),
                   SOURCE_PAGE, STREAM]
        child_env = {**os.environ, "TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}
        child = await asyncio.to_thread(subprocess.run, command, env=child_env, capture_output=True, timeout=60)
        self.assertEqual(child.returncode, 0, child.stderr.decode(errors="replace"))
        new = json.loads(child.stdout.splitlines()[-1])
        self.assertEqual(new["url"], STREAM)
        self.assertNotEqual(new["generation"], old["generation"])

    def test_hls_cache_bound_uses_shortest_resource_signature(self):
        signed = HLS_MANIFEST.replace(".m4s", ".m4s?Expires=1500").replace(
            "part4.m4s?Expires=1500", "part4.m4s?Expires=1060").replace("init.mp4", "init.mp4?Expires=1040")
        with (patch.object(playback, "time", return_value=1000),
              patch.object(playback.streams, "get", return_value=self.hls_response(signed))):
            lifetime = playback.streams.verify_soundcloud_hls(
                HLS_URL + "?Expires=1500", 180,
                lambda url: playback._stream_cache_lifetime(url, "soundcloud", hls=True),
            )
        self.assertEqual(lifetime, 30)

    async def test_yandex_is_last_and_never_used_for_a_ready_primary(self):
        called = []

        def primary(track, provider, *_args, **_kwargs):
            called.append(provider)
            return None, False, False

        def yandex(track, deadline, *, stop=None):
            called.append("yandex")
            return {"status": "ready", "provider": "yandex", "url": STREAM, "duration": track["duration"]}

        with (patch.object(playback, "_yandex_token", return_value="configured"),
              patch.object(playback, "_probe_provider", side_effect=primary) as probe,
              patch.object(playback, "_yandex_stream", side_effect=yandex)):
            initial = await playback.resolve(TRACK, [])
            self.assertEqual(called, ["soundcloud", "hitmo", "yandex"])
            self.assertEqual(initial["provider"], "yandex")
            self.assertTrue((await playback.resolve(TRACK, []))["reused"])
            self.assertEqual(len(called), 3)
            playback._streams.clear()
            probe.side_effect = None
            probe.return_value = (("42", HLS_PAGE, STREAM, None), False, False)
            self.assertEqual((await playback.resolve(TRACK, []))["provider"], "soundcloud")
            self.assertEqual(len(called), 3)

    def test_yandex_uses_exact_id_and_full_mp3_without_downloading(self):
        track = MagicMock(id=42, available=True, duration_ms=180000)
        preview = MagicMock(codec="mp3", preview=True, bitrate_in_kbps=320)
        full = MagicMock(codec="mp3", preview=False, bitrate_in_kbps=192)
        full.get_direct_link.return_value = "https://audio.music.yandex.net/get-mp3/fixture"
        track.get_download_info.return_value = [preview, full]
        with patch("yandex_music.Client") as client:
            client.return_value.tracks.return_value = [track]
            result = playback._yandex_stream(TRACK, playback.monotonic() + 2)
            self.assertEqual(result["url"], full.get_direct_link.return_value)
            self.assertEqual(client.return_value.tracks.call_args.args, (["42"],))
            preview.get_direct_link.assert_not_called()
            full.download.assert_not_called()

            track.duration_ms = 90000
            track.get_download_info.reset_mock()
            self.assertIsNone(playback._yandex_stream(TRACK, playback.monotonic() + 2))
            track.get_download_info.assert_not_called()

    @staticmethod
    def hls_response(manifest):
        response = MagicMock(status_code=200)
        response.iter_content.return_value = [manifest.encode()]
        return MagicMock(__enter__=MagicMock(return_value=response), __exit__=MagicMock())

    def test_soundcloud_manifest_requires_a_complete_clear_recording(self):
        for manifest, valid in (
            (HLS_MANIFEST, True),
            (HLS_MANIFEST.replace("#EXTINF:30,", "#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://key\"\n#EXTINF:30,", 1), False),
            (HLS_MANIFEST.replace("part1.m4s", "/preview/part1.m4s"), False),
            (HLS_MANIFEST.replace("#EXTINF:30,\npart1.m4s\n", ""), False),
            (HLS_MANIFEST.replace("#EXT-X-ENDLIST", ""), False),
            (HLS_MANIFEST.replace("part1.m4s", "https://example.com/part1.m4s"), False),
            (HLS_MANIFEST.replace("part1.m4s", "part1.m4s?Expires=100"), False),
        ):
            with self.subTest(valid=valid, manifest=manifest):
                with patch.object(playback.streams, "get", return_value=self.hls_response(manifest)) as get:
                    lifetime = playback.streams.verify_soundcloud_hls(
                        HLS_URL, 180, playback._stream_cache_lifetime)
                    self.assertEqual(bool(lifetime), valid)
                    self.assertFalse(get.call_args.kwargs["allow_redirects"])

    async def test_hls_preparation_cache_isolated_and_refresh_falls_back_to_hitmo(self):
        track = {**TRACK, "provider": "soundcloud", "url": HLS_PAGE}

        def metadata(*_, details, **__):
            details.update(source_id="42", source_duration=180, source_title=track["title"],
                           progressive_urls=[], hls_urls=[HLS_URL], artwork=None)
            return "match"

        with (patch.dict(os.environ, {"BETA_SOUNDCLOUD_HLS": "1"}),
              patch.object(downloader, "inspect_soundcloud_metadata", side_effect=metadata),
              patch.object(playback.catalog, "search_page_sync", return_value=([], False)),
              patch.object(playback.streams, "get", return_value=self.hls_response(HLS_MANIFEST)) as get):
            self.assertIsNone(await playback.prepare(track))
            get.assert_not_called()
            token = playback.client_native_hls.set(True)
            try:
                with patch.dict(os.environ, {"BETA_SOUNDCLOUD_HLS": "0"}):
                    self.assertIsNone(await playback.prepare(track))
                    get.assert_not_called()
                with patch.object(downloader, "inspect_soundcloud_metadata",
                                  side_effect=lambda *a, details, **k: details.update(
                                      source_duration=191, source_title="Для неё",
                                      progressive_urls=[], hls_urls=[HLS_URL],
                                  ) or "match"):
                    self.assertIsNone(await playback.prepare({**track, "title": "Для неё"}))
                    get.assert_not_called()
                generation = await playback.prepare(track)
                self.assertTrue(generation)
                self.assertEqual(await playback.prepare(track), generation)
                result = await playback.resolve(track, [])
                self.assertEqual((result["format"], result["generation"], result["reused"]),
                                 ("hls", generation, True))
                get.assert_called_once()
                get.side_effect = requests.HTTPError()
                fallback = ("42", SOURCE_PAGE, STREAM, None)
                with patch.object(playback.catalog, "search_page_sync",
                                  side_effect=lambda provider, *_: (
                                      ([{**track, "url": SOURCE_PAGE}] if provider == "hitmo" else []), False)):
                    with patch.object(playback, "_hitmo", return_value=fallback):
                        result = await playback.resolve(track, ["soundcloud"],
                                                        rejected=([], generation), refresh=True)
                self.assertEqual((result["provider"], result["url"]), ("hitmo", STREAM))
            finally:
                playback.client_native_hls.reset(token)

    async def test_next_preparation_persists_only_when_used_for_play(self):
        match = ("42", SOURCE_PAGE, STREAM, None)
        with patch.object(playback, "_probe_provider", return_value=(match, False, False)) as probe:
            generation = await playback.prepare(TRACK)
            self.assertTrue(generation)
            self.assertGreater(playback.prepared_lifetime_ms(generation), 0)
            self.assertEqual(playback.prepared_lifetime_ms("foreign"), 0)
            self.assertTrue(probe.call_args.kwargs["prepare"])
            self.assertEqual(await playback.prepare(TRACK), generation)
            self.assertIsNone(await playback.saved(playback.recording_key(TRACK)))
            result = await playback.resolve(TRACK, [])
            self.assertTrue(result["reused"])
            self.assertEqual(result["generation"], generation)
            self.assertEqual(probe.call_count, 1)
        self.assertEqual((await playback.saved(playback.recording_key(TRACK)))["page_url"], SOURCE_PAGE)

        key, (_, cached) = next(iter(playback._streams.items()))
        playback._streams[key] = (0, cached)
        self.assertEqual(playback.prepared_lifetime_ms(generation), 0)
        with patch.object(playback, "_probe_provider", return_value=(None, True, False)):
            self.assertIsNone(await playback.prepare(TRACK))
            self.assertEqual(await playback.pending(), [])
            self.assertEqual((await playback.resolve(TRACK, []))["status"], "review")

    async def test_play_joins_inflight_preparation(self):
        started = asyncio.Event()
        joined = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        match = ("42", SOURCE_PAGE, STREAM, None)
        measure = playback.diag.measure

        def probe(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            if not release.wait(2):
                raise TimeoutError
            return match, False, False

        def observe(label):
            if label == "preparation_join":
                joined.set()
            return measure(label)

        with (patch.object(playback, "_probe_provider", side_effect=probe) as worker,
              patch.object(playback, "FALLBACK_DELAY", 1.5),
              patch.object(playback.diag, "measure", side_effect=observe)):
            preparation = asyncio.create_task(playback.prepare(TRACK))
            await asyncio.wait_for(started.wait(), 1)
            play = asyncio.create_task(playback.resolve(TRACK, []))
            try:
                await asyncio.wait_for(joined.wait(), 1)
                preparation.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await preparation
            finally:
                release.set()
            result = await play
            self.assertEqual((result["status"], result["url"]), ("ready", STREAM))
            self.assertTrue(result["reused"])
            self.assertEqual(worker.call_count, 1)

    async def test_failed_preparation_does_not_fail_joined_play(self):
        started = asyncio.Event()
        joined = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        measure = playback.diag.measure

        def probe(*args, **kwargs):
            if kwargs.get("prepare"):
                loop.call_soon_threadsafe(started.set)
                release.wait(2)
                raise OSError("synthetic preparation failure")
            return ("42", SOURCE_PAGE, STREAM, None), False, False

        def observe(label):
            if label == "preparation_join":
                joined.set()
            return measure(label)

        with (patch.object(playback, "_probe_provider", side_effect=probe),
              patch.object(playback.diag, "measure", side_effect=observe)):
            preparation = asyncio.create_task(playback.prepare(TRACK))
            await asyncio.wait_for(started.wait(), 1)
            play = asyncio.create_task(playback.resolve(TRACK, []))
            try:
                await asyncio.wait_for(joined.wait(), 1)
            finally:
                release.set()
            self.assertIsNone(await preparation)
            result = await play
            self.assertEqual((result["status"], result["url"]), ("ready", STREAM))
            self.assertFalse(result.get("reused"))

    async def test_slow_queue_preparation_yields_to_foreground_resolution(self):
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        match = ("42", SOURCE_PAGE, STREAM, None)

        def probe(*args, **kwargs):
            if kwargs.get("prepare"):
                loop.call_soon_threadsafe(started.set)
                release.wait(8)
            return match, False, False

        with (patch.object(playback, "_probe_provider", side_effect=probe) as worker,
              patch.object(playback, "FALLBACK_DELAY", 0.03),
              patch.object(playback, "_yandex_token", return_value="")):
            preparation = asyncio.create_task(playback.prepare(TRACK))
            try:
                await asyncio.wait_for(started.wait(), 5)
                result = await asyncio.wait_for(playback.resolve(TRACK, []), 6)
                self.assertEqual((result["status"], result["url"]), ("ready", STREAM))
                self.assertFalse(result.get("reused"))
                self.assertGreaterEqual(worker.call_count, 2)
            finally:
                release.set()
                await preparation

    async def test_foreground_slot_wait_respects_deadline_and_preparation_never_waits(self):
        slot = MagicMock()
        slot.acquire.return_value = False
        stop = threading.Event()
        with (patch.dict(playback._provider_slots, hitmo=slot),
              patch.object(playback, "monotonic", return_value=100.0)):
            self.assertEqual(playback._probe_provider(TRACK, "hitmo", None, stop, 100.125),
                             (None, False, True))
            slot.acquire.assert_called_once_with(timeout=0.125)
            slot.reset_mock()
            self.assertEqual(playback._probe_provider(TRACK, "hitmo", None, stop, 101.0, prepare=True),
                             (None, False, True))
            slot.acquire.assert_called_once_with(blocking=False)
            slot.release.assert_not_called()

    async def test_different_recordings_resolve_independently_on_two_slots(self):
        tracks = [{**TRACK, "title": title, "provider": "hitmo", "source_id": f"hitmo:/song/{index}",
                   "url": ""} for index, title in ((42, "First"), (43, "Second"))]
        overlap = threading.Barrier(2)
        calls = []

        def media(track, page, *_):
            track_id = track["source_id"].rsplit("/", 1)[-1]
            self.assertEqual(page, f"https://ru.hitmox.net/song/{track_id}")
            calls.append(track_id)
            overlap.wait(2)
            return track_id, page, f"https://example.test/{track_id}.mp3", None

        with patch.object(playback, "_hitmo", side_effect=media):
            results = await asyncio.gather(*(playback.resolve(track, ["soundcloud"]) for track in tracks))
        self.assertCountEqual(calls, ["42", "43"])
        self.assertEqual([result["url"] for result in results],
                         ["https://example.test/42.mp3", "https://example.test/43.mp3"])

    async def test_controlled_cold_selection_against_sequential_calls(self):
        for leading, slow, fast, available in (
            ("soundcloud", 1.65, .08, True),
            ("hitmo", 1.65, .08, True),
            ("soundcloud", .95, .85, False),
        ):
            with self.subTest(leading=leading, available=available):
                second = next(provider for provider in playback.PROVIDERS if provider != leading)
                track = {**TRACK, "provider": leading, "url": "", "source_id": str(available)}
                calls = []
                stopped = threading.Event()

                def search(provider, *_):
                    calls.append((provider, "search"))
                    sleep(slow if provider == leading else fast)
                    if provider == leading or not available:
                        if provider == leading:
                            stopped.set()
                        raise requests.Timeout()
                    return ([{**TRACK, "url": SOURCE_PAGE}], False)

                def media(*_):
                    calls.append((second, "probe"))
                    return "42", SOURCE_PAGE, STREAM, None

                with (patch.object(playback.catalog, "search_page_sync", side_effect=search),
                      patch.object(playback, f"_{second}", side_effect=media),
                      patch.object(playback, "PLAY_BUDGET", 1.0 if not available else 5.0),
                      patch.object(playback, "_saved_recording", AsyncMock(return_value=None)),
                      patch.object(playback, "saved", AsyncMock(return_value=None)),
                      patch.object(playback, "_store", AsyncMock())):
                    started = perf_counter()
                    # Model the previous sequential order with the same search/probe delays.
                    for provider in (leading, second):
                        try:
                            result = await asyncio.to_thread(playback._resolve, track, provider)
                        except requests.Timeout:
                            continue
                        if result:
                            break
                    before = perf_counter() - started, len(calls)
                    calls.clear()
                    stopped.clear()
                    started = perf_counter()
                    result = await playback.resolve(track, [])
                    after = perf_counter() - started, len(calls)
                    print(f"{leading} first, available={available}: "
                          f"{before[0]:.3f}s/{before[1]} -> {after[0]:.3f}s/{after[1]}")
                    self.assertLess(after[0], before[0] - .12)
                    self.assertEqual(after[1], 3 if available else 2)
                    if available:
                        self.assertEqual((result["status"], result["provider"]), ("ready", second))
                        self.assertFalse(stopped.is_set())
                    else:
                        self.assertEqual(result["status"], "unavailable")
                        self.assertEqual(await playback.pending(), [])
                    self.assertTrue(await asyncio.to_thread(stopped.wait, 3))
                    await asyncio.sleep(.02)

    async def test_rank_before_media_probe_and_reject_same_length_version(self):
        remix = {**TRACK, "title": "Example Song (Remix)", "url": SOURCE_PAGE + "0"}
        approximate = {**TRACK, "duration": 182, "url": SOURCE_PAGE + "1"}
        best = {**TRACK, "isrc": "EXAMPLE", "url": SOURCE_PAGE + "2"}
        result = ("42", best["url"], STREAM, None)
        with (patch.object(playback.catalog, "search_page_sync", side_effect=
                      lambda provider, *_: ([remix, approximate, best] if provider == "hitmo" else [], False)),
              patch.object(playback, "_hitmo", return_value=result) as probe):
            found = await playback.resolve({**TRACK, "isrc": "EXAMPLE", "provider": "yandex"}, [])
            self.assertEqual(found["status"], "ready")
            self.assertEqual([call.args[1] for call in probe.call_args_list], [best["url"]])
        self.assertFalse(playback.exact(TRACK, remix))

    async def test_bound_release_uses_one_cached_listing_and_no_general_search(self):
        release = "https://soundcloud.com/guf-539121153/sets/doma"
        tracks = [{**TRACK, "artist": "Гуф", "title": title, "source_id": str(index),
                   "url": f"https://music.yandex.ru/track/{index}",
                   "release": {"source": "yandex_live", "id": "9001"}}
                  for index, title in enumerate(("Для неё", "Провода", "Сверху видно всё"), 91)]
        pages = [f"https://soundcloud.com/guf-539121153/test-{i}" for i in range(3)]
        rows = [dict(title=track["title"], artist=track["artist"], duration=180, webpage_url=page)
                for track, page in zip(tracks, pages)]

        def metadata(page, match, *, details, include_streams):
            details.update(source_id=page.rsplit("-", 1)[1], source_duration=180,
                           progressive_urls=["https://media.sndcdn.com/test.mp3"], artwork=None)
            return "match"

        with (patch.dict(os.environ, {"BETA_SOUNDCLOUD_RELEASE_BINDINGS": json.dumps({"9001": release})}),
              patch.object(playback.catalog, "time", return_value=6000),
              patch.object(downloader, "_sc_candidate_listing", return_value=rows) as listing,
              patch.object(downloader, "inspect_soundcloud_metadata", side_effect=metadata),
              patch.object(playback.streams, "verify_mp3_duration", return_value=True),
              patch.object(downloader, "_sc_search", return_value=rows) as general,
              patch.dict(playback.catalog.PROVIDERS, {"hitmo": MagicMock(return_value=([], False))})):
            for track in tracks:
                self.assertEqual((await playback.resolve(track, []))["status"], "ready")
            listing.assert_called_once_with(release)
            general.assert_not_called()
            playback.catalog.PROVIDERS["hitmo"].assert_not_called()

            with patch.dict(os.environ, {"BETA_SOUNDCLOUD_RELEASE_BINDINGS": "{}"}):
                for track in tracks:
                    cold = {**track, "source_id": str(int(track["source_id"]) + 100)}
                    self.assertEqual((await playback.resolve(cold, []))["status"], "ready")
            self.assertEqual(general.call_count, 3)

    async def test_bound_release_rejects_duration_and_hls_before_profile_and_general(self):
        release = "https://soundcloud.com/guf-539121153/sets/doma"
        profile = "https://soundcloud.com/guf-539121153"
        track = {**TRACK, "artist": "Гуф", "title": "Для неё",
                 "release": {"source": "yandex", "id": "9001"}}
        wrong = f"{profile}/wrong-duration"
        hls = f"{profile}/hls"
        rows = [dict(title=track["title"], artist=track["artist"], duration=duration, webpage_url=page)
                for page, duration in [(wrong, 191), (hls, 180)]]
        events = []
        token = playback.diag.stages.set(events)
        self.addCleanup(playback.diag.stages.reset, token)
        with (patch.dict(os.environ, {"BETA_SOUNDCLOUD_RELEASE_BINDINGS": json.dumps({"9001": release})}),
              patch.object(downloader, "_sc_trusted_page", return_value=(profile, "Гуф")),
              patch.object(downloader, "_sc_candidate_listing", side_effect=[rows, rows]) as listing,
              patch.object(downloader, "inspect_soundcloud_metadata", return_value="match") as inspect,
              patch.object(playback.catalog, "search_page_sync", return_value=([], False)) as search):
            inspect.side_effect = lambda *a, details, **k: details.update(
                source_duration=180, source_has_full_format=True, progressive_urls=[]
            ) or "match"
            self.assertEqual((await playback.resolve(track, []))["status"], "not_found")
        self.assertEqual([call.args[0] for call in listing.call_args_list], [release, profile + "/tracks"])
        self.assertEqual([call.args[0] for call in inspect.call_args_list], [hls])
        self.assertEqual([call.args[0] for call in search.call_args_list], ["soundcloud", "hitmo"])
        for reason in ("duration_mismatch", "no_supported_full_format", "no_candidates"):
            self.assertIn(["soundcloud", reason], events)

    def test_release_listing_fills_flat_entries_without_resolving_streams(self):
        page = "https://soundcloud.com/guf-539121153/sets/doma"
        row = {"id": 42, "title": "Провода", "permalink_url": "https://soundcloud.com/guf-539121153/test"}
        extractor = MagicMock(_API_V2_BASE="https://api-v2.soundcloud.com/")
        extractor._call_api.side_effect = [{"id": 10, "tracks": [{"id": 42}]}, [row]]
        extractor._extract_info_dict.return_value = {"title": row["title"], "duration": 180}
        ydl = MagicMock()
        ydl.get_info_extractor.return_value = extractor
        with patch.object(downloader, "_sc_ydl", return_value=nullcontext(ydl)):
            self.assertEqual(downloader._sc_candidate_listing(page), [extractor._extract_info_dict.return_value])
        self.assertEqual(extractor._call_api.call_args.kwargs["query"], {"ids": "42", "playlistId": 10})
        extractor._extract_info_dict.assert_called_once_with(row, extract_flat=True)
        ydl.extract_info.assert_not_called()

    def test_profile_album_pagination_reads_tracks_from_the_next_page(self):
        page = "https://soundcloud.com/ogbudek/albums"
        next_page = "https://api-v2.soundcloud.com/users/1/albums?offset=50"
        track = {"id": 1491863929, "permalink_url": "https://soundcloud.com/ogbudek/6am-v-budapeshte"}
        extractor = MagicMock(_API_V2_BASE="https://api-v2.soundcloud.com/")
        extractor._call_api.side_effect = [
            {"id": 1},
            {"collection": [], "next_href": next_page},
            {"collection": [{"id": 2, "tracks": [{"id": track["id"]}]}]},
            [track],
        ]
        extractor._extract_info_dict.return_value = track
        ydl = MagicMock()
        ydl.get_info_extractor.return_value = extractor
        with patch.object(downloader, "_sc_ydl", return_value=nullcontext(ydl)):
            self.assertEqual(downloader._sc_candidate_listing(page), [track])
        self.assertEqual(extractor._call_api.call_args_list[2].args[0], next_page)

    async def test_rate_limit_allows_a_new_play_without_moderation(self):
        events = []
        token = playback.diag.stages.set(events)
        self.addCleanup(playback.diag.stages.reset, token)
        with (patch.object(playback, "_soundcloud_scopes", return_value=()),
              patch.object(playback.catalog, "search_page_sync", side_effect=[
                  playback.SoundCloudUnavailable("rate_limited"), ([{**TRACK, "duration": None}], False),
                  ([], False), ([{**TRACK, "url": SOURCE_PAGE}], False),
              ]),
              patch.object(playback, "_hitmo", return_value=("42", SOURCE_PAGE, STREAM, None))):
            self.assertEqual((await playback.resolve(TRACK, []))["status"], "unavailable")
            self.assertEqual(await playback.pending(), [])
            self.assertEqual((await playback.resolve(TRACK, []))["status"], "ready")
        self.assertIn(["soundcloud", "http_429"], events)

    async def test_rare_live_identity_and_popularity_after_strict_match(self):
        for index, title in enumerate(("Аванс", "Вечеринка"), 1):
            with self.subTest(title=title):
                track = {**TRACK, "artist": "Скриптонит", "title": f"{title} (Live)", "source_id": str(index)}
                rare = dict(track, url=SOURCE_PAGE + "1", popularity=1)
                common = dict(track, url=SOURCE_PAGE + "2", popularity=10)
                studio = dict(track, title=title, url=SOURCE_PAGE + "3", popularity=1_000_000)
                wrong_artist = dict(common, artist="Другой артист", url=SOURCE_PAGE + "4", popularity=1_000_000)
                with (patch.object(playback.catalog, "search_page_sync",
                                   return_value=([studio, wrong_artist, rare, common], False)),
                      patch.object(playback, "_hitmo", return_value=("42", common["url"], STREAM, None)) as probe):
                    self.assertEqual((await playback.resolve(track, ["soundcloud"]))["status"], "ready")
                    probe.assert_called_once_with(track, common["url"], None)
                cold = {**track, "source_id": str(index + 10)}
                with (patch.object(playback.catalog, "search_page_sync", return_value=([studio], False)),
                      patch.object(playback, "_hitmo") as hitmo,
                      patch.object(playback, "_soundcloud") as soundcloud):
                    self.assertEqual((await playback.resolve(cold, []))["status"], "not_found")
                    hitmo.assert_not_called()
                    soundcloud.assert_not_called()

    async def test_reject_long_preview_accept_short_full_skit(self):
        for expected, observed, status in ((180, 90, "not_found"), (12, 12, "ready"), (12, 10, "not_found")):
            with self.subTest(expected=expected, observed=observed):
                track = {**TRACK, "title": "Skit" if expected == 12 else TRACK["title"],
                         "provider": "hitmo", "duration": expected, "source_id": str(observed), "url": SOURCE_PAGE}
                probe_result = MagicMock(stdout=json.dumps(
                    {"streams": [{"codec_name": "mp3"}], "format": {"duration": observed}}))
                download = MagicMock(status_code=200, headers={"Content-Length": "3"})
                download.iter_content.return_value = iter([b"ID3"])
                response = MagicMock()
                response.__enter__.return_value = download
                with (patch.object(playback.catalog, "search_page_sync", side_effect=
                                   lambda provider, *_: ([track] if provider == "hitmo" else [], False)),
                      patch.object(playback.streams, "_resolve_hitmo", return_value=STREAM) as media,
                      patch.object(playback.streams, "get", return_value=response) as get,
                      patch.object(playback.streams.subprocess, "run", return_value=probe_result) as ffprobe):
                    result = await playback.resolve(track, ["soundcloud"] if status == "ready" else [])
                self.assertEqual(result["status"], status)
                media.assert_called_once()
                get.assert_called_once()
                ffprobe.assert_called_once()
                self.assertEqual(await playback.pending(), [])

    async def test_soundcloud_cooldown_skips_network_and_falls_back(self):
        track = {**TRACK, "provider": "soundcloud"}
        with (patch.object(playback, "soundcloud_cooldown_remaining", return_value=120),
              patch.object(playback.catalog, "search_page_sync", return_value=([{**TRACK, "url": SOURCE_PAGE}], False)) as search,
              patch.object(playback, "_hitmo", return_value=("42", SOURCE_PAGE, STREAM, None))):
            self.assertEqual((await playback.resolve(track, []))["provider"], "hitmo")
        search.assert_called_once_with("hitmo", "example artist example song", 0)

    async def test_source_order_repeat_and_expiry(self):
        def resolver(track, provider, page):
            if provider == "hitmo":
                return "42", SOURCE_PAGE, STREAM if not page else STREAM + "?fresh", None

        with patch.object(playback, "_resolve", side_effect=resolver) as mocked:
            self.assertEqual((await playback.resolve(TRACK, []))["url"], STREAM)
            self.assertEqual([call.args[1] for call in mocked.call_args_list], ["soundcloud", "hitmo"])
            mocked.reset_mock()
            warm = await playback.resolve(TRACK, [])
            self.assertEqual(warm["url"], STREAM)
            self.assertTrue(warm["reused"])
            mocked.assert_not_called()
            with patch.object(playback, "monotonic", return_value=playback.monotonic() + 26):
                self.assertEqual((await playback.resolve(TRACK, []))["url"], STREAM + "?fresh")
            self.assertEqual([(call.args[1], call.args[2]) for call in mocked.call_args_list],
                             [("hitmo", SOURCE_PAGE)])
            mocked.reset_mock()
            await playback.resolve(TRACK, ["hitmo"])
            self.assertEqual([call.args[1] for call in mocked.call_args_list], ["soundcloud"])
        row = await playback.saved(playback.recording_key(TRACK))
        self.assertNotIn(STREAM, str(dict(row)))

    async def test_legacy_yandex_page_is_used_only_as_metadata(self):
        track = {**TRACK, "legacy_source": True}
        with patch.object(playback, "_resolve", return_value=("sc", "page", STREAM, None)) as mocked:
            self.assertEqual((await playback.resolve(track, []))["provider"], "soundcloud")
            self.assertEqual([(call.args[1], call.args[2]) for call in mocked.call_args_list],
                             [("soundcloud", None)])

    async def test_selected_hitmo_preview_falls_back_to_soundcloud(self):
        track = {**TRACK, "provider": "hitmo", "url": SOURCE_PAGE}
        fallback_page = "https://soundcloud.com/artist/song"
        with (patch.dict(playback.catalog.PROVIDERS, {
                  "hitmo": lambda *_: ([track], False),
                  "soundcloud": lambda *_: ([{**TRACK, "url": fallback_page}], False),
              }),
              patch.object(playback.streams, "_resolve_hitmo", return_value=STREAM) as media,
              patch.object(playback.streams, "verify_mp3_duration", return_value=False),
              patch.object(playback, "_soundcloud", return_value=("sc", fallback_page, STREAM, None))):
            result = await playback.resolve(track, [])
            self.assertEqual((result["status"], result["provider"]), ("ready", "soundcloud"))
            media.assert_called_once_with(SOURCE_PAGE)

    async def test_previously_approved_yandex_stream_is_replaced(self):
        track_id = playback.recording_key(TRACK)
        await playback._store(TRACK, ("yandex", "42", TRACK["url"], STREAM, None),
                              moderated=True, duration=176)
        with patch.object(playback, "_resolve", return_value=("sc", "page", STREAM, None)) as mocked:
            self.assertEqual((await playback.resolve(TRACK, []))["provider"], "soundcloud")
            self.assertEqual(mocked.call_args.args[0]["duration"], TRACK["duration"])
            self.assertEqual(mocked.call_args.args[1:], ("soundcloud", None))
        row = await playback.saved(track_id)
        self.assertEqual((row["provider"], row["moderated"]), ("soundcloud", 0))

    def test_explicit_recording_rejects_labelled_clean_candidate(self):
        self.assertFalse(playback.exact({**TRACK, "title": "Example Song (Explicit)"},
                                        {**TRACK, "title": "Example Song (Clean)"}))

    def test_hitmo_recording_media_ignores_first_unrelated_audio_link(self):
        page = "https://ru.hitmox.net/song/42"
        first = '<div class="track"><a href="/song/77">Other</a><a href="/get/music/other.mp3"></a></div>'
        exact = '<div class="track"><a href="/song/42">Requested</a><a href="/get/music/exact.mp3"></a></div>'
        self.assertIsNone(playback.streams._hitmo_recording_media(first + exact, page + "1"))
        if playback.streams.hitmo_parser.BS4_AVAILABLE:
            self.assertEqual(playback.streams._hitmo_recording_media(first + exact, page),
                             "https://ru.hitmox.net/get/music/exact.mp3")

    def test_hitmo_connections_reuse_only_within_one_probe(self):
        parser = playback.streams.hitmo_parser
        with patch.object(parser, "_make_session", side_effect=lambda: MagicMock()) as create:
            with parser.playback_connections():
                with parser.playback_session() as first, parser.playback_session() as second:
                    self.assertIs(first, second)
            with parser.playback_connections(), parser.playback_session() as third:
                self.assertIsNot(first, third)
            self.assertEqual(create.call_count, 2)

    def test_hitmo_accepts_new_cdn_only_for_the_same_audio_path(self):
        path = "/get/music/20250819/track.mp3"
        origin = "https://ru.hitmox.net" + path
        session = MagicMock()
        response = session.head.return_value.__enter__.return_value
        response.status_code = 302
        for target, expected in (
            ("https://s4.deliciouspeaches.com" + path, True),
            ("https://cdn1.deliciousoranges.com/current.mp3", True),
            ("https://s4.deliciouspeaches.com/get/music/other.mp3", False),
            ("http://s4.deliciouspeaches.com" + path, False),
            ("https://s4.deliciouspeaches.com.example.org" + path, False),
        ):
            with self.subTest(target=target):
                response.headers = {"Location": target}
                self.assertEqual(playback.streams._hitmo_media(session, origin), target if expected else None)

    def test_explicit_tag_is_removed_from_search_but_candidates_are_still_checked(self):
        track = {**TRACK, "title": "Example Song (Live) (Explicit)"}
        candidate = {**TRACK, "title": "Example Song (Live)", "url": SOURCE_PAGE}
        candidates = [
            {**candidate, "title": "Example Song"},
            {**candidate, "duration": 190},
            candidate,
        ]
        result = ("42", SOURCE_PAGE, STREAM, None)
        for provider in playback.PROVIDERS:
            with (self.subTest(provider=provider),
                  patch.object(playback.catalog, "search_page_sync", return_value=(candidates, False)) as search,
                  patch.object(playback, f"_{provider}", return_value=result) as probe):
                self.assertEqual(playback._resolve(track, provider), result)
                search.assert_called_once_with(provider, "example artist example song (live)", 0)
                probe.assert_called_once()
                self.assertEqual(probe.call_args.args[0]["title"], "Example Song (Live) (Explicit)")

    async def test_review_is_deduplicated_and_approval_is_reused(self):
        track_id = playback.recording_key(TRACK)
        candidate = {**TRACK, "duration": None, "url": SOURCE_PAGE}
        with patch.object(playback.catalog, "search_page_sync", return_value=([candidate], False)):
            self.assertEqual((await playback.resolve(TRACK, []))["status"], "review")
            await playback.resolve(TRACK, [])
        self.assertEqual([entry["id"] for entry in await playback.pending()], [track_id])
        page = "https://soundcloud.com/artist/song"
        with patch.object(playback, "_resolve", return_value=("42", page, STREAM, None)) as mocked:
            self.assertFalse(await playback.approve(track_id, "yandex", TRACK["url"]))
            mocked.assert_not_called()
            self.assertTrue(await playback.approve(track_id, "soundcloud", page))
            self.assertEqual(await playback.pending(), [])
            await playback.resolve(TRACK, [])
            self.assertEqual([(call.args[1], call.args[2]) for call in mocked.call_args_list],
                             [("soundcloud", page), ("soundcloud", page)])

    async def test_catalog_page_reused_and_failed_saved_page_probed_once(self):
        track = {**TRACK, "provider": "hitmo", "url": SOURCE_PAGE}
        search = MagicMock(return_value=([track, {**track, "url": SOURCE_PAGE + "1"}], False))
        await playback._store(track, ("hitmo", "42", SOURCE_PAGE, STREAM, None), duration=180)
        with (patch.dict(playback.catalog.PROVIDERS, {"hitmo": search, "soundcloud": lambda *_: ([], False)}),
              patch.object(playback, "_hitmo", return_value=None) as probe):
            await playback.catalog.search_page("hitmo", " Example  Artist Example Song ", 0)
            await playback.resolve(track, [])
        search.assert_called_once_with("example artist example song", 0)
        self.assertEqual([call.args[1] for call in probe.call_args_list], [SOURCE_PAGE, SOURCE_PAGE + "1"])

    async def test_cancelled_waiter_does_not_cancel_shared_probe(self):
        entered = threading.Event()
        release = threading.Event()

        def resolver(*args):
            entered.set()
            release.wait(5)
            return "42", SOURCE_PAGE, STREAM, None

        events = []
        token = playback.diag.stages.set(events)
        try:
            with patch.object(playback, "_resolve", side_effect=resolver) as probe:
                first = asyncio.create_task(playback.resolve(TRACK, ["soundcloud"]))
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                second = asyncio.create_task(playback.resolve(TRACK, ["soundcloud", "soundcloud"]))
                async with asyncio.timeout(5):
                    while ["stream_cache", "joined"] not in events:
                        await asyncio.sleep(.01)
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                release.set()
                self.assertEqual((await second)["provider"], "hitmo")
                probe.assert_called_once()
                self.assertEqual((await playback.resolve(TRACK, []))["provider"], "hitmo")
                self.assertEqual(probe.call_count, 2)
        finally:
            release.set()
            playback.diag.stages.reset(token)

    async def test_distinct_origins_and_moderator_change_bypass_warm_stream(self):
        other_track = {**TRACK, "source_id": "43", "url": "https://music.yandex.ru/track/43"}
        first_page = "https://soundcloud.com/artist/first"
        other_page = "https://soundcloud.com/artist/other"
        approved_page = "https://soundcloud.com/artist/approved"

        def resolver(track, provider, page):
            page = page or (first_page if track["source_id"] == "42" else other_page)
            return "42", page, STREAM + "?take=" + page.rsplit("/", 1)[-1], None

        with patch.object(playback, "_resolve", side_effect=resolver):
            first = await playback.resolve(TRACK, [])
            other = await playback.resolve(other_track, [])
            self.assertNotEqual(first["url"], other["url"])
            await playback._store(TRACK, ("soundcloud", "42", first_page, None, None),
                                  moderated=True, duration=180)
            await playback.resolve(TRACK, [])
            await playback._store(TRACK, ("soundcloud", "42", approved_page, None, None),
                                  moderated=True, duration=180)
            approved = await playback.resolve(TRACK, [])
            self.assertTrue(approved["url"].endswith("=approved"))
            self.assertEqual((await playback.resolve(other_track, []))["generation"], other["generation"])

    async def test_pinned_page_with_changed_provider_id_keeps_moderator_choice(self):
        await playback._store(TRACK, ("soundcloud", "42", HLS_PAGE, None, None),
                              moderated=True, duration=180)

        def probe(_, provider, page, *args, direct_only=False, **kwargs):
            if direct_only:
                return ("new-provider-id", HLS_PAGE, STREAM, None), False, False
            return None, False, False

        with patch.object(playback, "_probe_provider", side_effect=probe):
            result = await playback.resolve(TRACK, [])
        self.assertNotEqual(result["status"], "ready")
        row = await playback.saved(playback.recording_key(TRACK))
        self.assertEqual((row["source_id"], row["moderated"]), ("42", 1))

    async def test_legacy_moderator_choice_only_migrates_for_matching_origin(self):
        key = playback._legacy_recording_key(TRACK)
        page = "https://soundcloud.com/artist/approved"
        with patch.object(playback, "recording_key", return_value=key):
            await playback._store(TRACK, ("soundcloud", "42", page, None, None), moderated=True, duration=180)
        with (patch.object(playback, "PLAY_BUDGET", 30),
              patch.object(playback, "_resolve", return_value=("42", page, STREAM, None)) as probe):
            other = await playback.resolve({**TRACK, "source_id": "43"}, [])
            self.assertEqual(other["status"], "ready")
            self.assertIsNone(probe.call_args.args[2])
            probe.reset_mock()
            approved = await playback.resolve(TRACK, [])
            self.assertEqual(approved["status"], "ready")
            self.assertEqual(probe.call_args.args[2], page)

    async def test_yandex_binding_migrates_across_cards_with_existing_suggestion(self):
        old_track = {**TRACK, "url": "https://music.yandex.ru/album/11/track/42", "isrc": "EXAMPLE"}
        old_key = playback._catalog_recording_key(old_track)
        with patch.object(playback, "recording_key", return_value=old_key):
            await playback._store(old_track, ("hitmo", "42", SOURCE_PAGE, STREAM, None), duration=180)
        async with playback.db.get_db() as conn:
            await conn.execute("INSERT INTO external_recording_suggestions VALUES (?, 'hitmo', ?, 'uncensored')",
                               (old_key, SOURCE_PAGE))
            await conn.commit()
        with patch.object(playback, "_resolve", return_value=("42", SOURCE_PAGE, STREAM, None)) as probe:
            self.assertEqual((await playback.resolve(TRACK, []))["status"], "ready")
            probe.assert_called_once_with(TRACK, "hitmo", SOURCE_PAGE)
        async with playback.db.get_db() as conn, conn.execute(
            "SELECT recording_id FROM external_recording_suggestions"
        ) as cursor:
            self.assertEqual((await cursor.fetchone())[0], playback.recording_key(TRACK))

    def test_signed_url_expiry_caps_cache_lifetime(self):
        with patch.object(playback, "time", return_value=1000):
            self.assertEqual(playback._stream_cache_lifetime(STREAM + "?Expires=1010"), 7)
            self.assertEqual(playback._stream_cache_lifetime(STREAM + "?Expires=1002"), 0)
            self.assertEqual(playback._stream_cache_lifetime(STREAM + "?exp=2000", "yandex"), 60)
            self.assertEqual(playback._stream_cache_lifetime(STREAM, "yandex"), 15)
            self.assertEqual(playback._stream_cache_lifetime(STREAM, "soundcloud", hls=True), 20)
            aws = STREAM + "?X-Amz-Date=19700101T001640Z&X-Amz-Expires=100"
            self.assertEqual(playback._stream_cache_lifetime(aws, "soundcloud"), 90)
            self.assertEqual(playback._stream_cache_lifetime(STREAM + "?X-Amz-Expires=100"), 0)

    async def test_two_releases_reuse_the_same_recording_and_keep_its_cover(self):
        recording_cover = "https://avatars.yandex.net/recording"
        first, second = [
            {**TRACK, "release": dict(id=album_id, source="yandex_live",
                                     cover_url=f"https://avatars.yandex.net/album-{album_id}")}
            for album_id in ("100", "200")
        ]
        metadata = {**TRACK, "artists": [], "recording_cover_url": recording_cover,
                    "release": first["release"]}
        with patch.object(playback.catalog, "track_by_id", return_value=metadata):
            for entry in (first, second):
                details = await playback.card_details(entry)
                self.assertEqual(details["recording_cover_url"], recording_cover)
                self.assertEqual(details["release"], entry["release"])

        with patch.object(playback, "_resolve", return_value=("42", SOURCE_PAGE, STREAM, recording_cover)) as probe:
            initial = await playback.resolve(first, [])
            replay = await playback.resolve(second, [])
            self.assertEqual(replay["generation"], initial["generation"])
            self.assertTrue(replay["reused"])
            probe.assert_called_once()
        row = await playback.saved(playback.recording_key(first))
        self.assertEqual(row["cover_url"], recording_cover)

    async def test_exact_cover_survives_resolution(self):
        track = {**TRACK, "provider": "hitmo", "url": SOURCE_PAGE}
        image = "https://avatars.yandex.net/exact"
        with patch.object(playback.catalog, "search_page", return_value=([
            {**TRACK, "title": "Example Song (Live)", "cover_url": "https://avatars.yandex.net/live"},
            {**TRACK, "cover_url": image},
        ], False)):
            self.assertEqual(await playback.artwork(track), (image, True))
        with patch.object(playback, "_resolve", return_value=("42", SOURCE_PAGE, STREAM, "https://cdn.example/cover")):
            await playback.resolve(track, [])
        self.assertEqual((await playback.saved(playback.recording_key(track)))["cover_url"], image)
