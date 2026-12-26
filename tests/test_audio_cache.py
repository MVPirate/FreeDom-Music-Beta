import asyncio
import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient
from starlette.requests import ClientDisconnect

import api
from backend import audio_cache, external_playback as playback
from test_external_playback import TRACK


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for the owned audio fixture")
class AudioCacheTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        temp = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.fixture = Path(temp) / "fixture.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=30",
                        "-c:a", "libmp3lame", str(cls.fixture)], check=True)
        cls.audio = cls.fixture.read_bytes()

    async def asyncSetUp(self):
        self.enterContext(patch.object(logging.getLogger("httpx"), "disabled", True))
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = audio_cache.AudioCache(temp / "cache", temp / "masters", 10**7, 1)
        self.cache.masters.mkdir()
        self.track = dict(TRACK, duration=30)
        self.revision = playback._recording_revision(self.track)
        self.master = self.publish(self.audio)
        self.enterContext(patch.object(audio_cache, "configured", return_value=self.cache))
        self.enterContext(patch.object(api.beta, "enabled", return_value=True))
        self.admission = self.enterContext(patch.object(api.beta, "stream_admitted", AsyncMock(return_value=True)))
        self.enterContext(patch.object(api.beta, "admission_required", return_value=False))
        self.enterContext(patch.object(api.channel_subscription, "required_channel", return_value=None))
        self.subscription = self.enterContext(patch.object(api, "require_stream_subscription", AsyncMock()))
        self.enterContext(patch.object(api.external_catalog, "enabled", return_value=True))
        self.enterContext(patch.object(api, "STREAM_SECRET_KEY", "synthetic-test-secret"))
        self.saved = self.enterContext(patch.object(playback, "_saved_recording", AsyncMock(return_value=None)))
        api.app.dependency_overrides[api.current_user] = lambda: {"id": 17}
        self.addCleanup(api.app.dependency_overrides.pop, api.current_user)
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test"
        ))
        self.ticket = api.external_catalog.pack(
            self.track, 17, api.STREAM_SECRET_KEY, scope="external-playback"
        )

    def publish(self, data, revision=None, expires=None):
        revision = revision or self.revision
        digest = hashlib.sha256(data).hexdigest()
        manifest = {"sha256": digest, "format": "mp3", "bytes": len(data), "seconds": 30,
                    "expires": expires if expires is not None else int(time.time()) + 600}
        (self.cache.masters / (digest + ".mp3")).write_bytes(data)
        (self.cache.masters / (revision + ".json")).write_text(json.dumps(manifest), encoding="utf-8")
        return self.cache.master(revision)

    async def play(self, **body):
        response = await self.client.post("/api/playback/external", json={"ticket": self.ticket, **body})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_ranges_reassemble_and_decode(self):
        self.cache.maintain(self.revision)
        url = (await self.play())["url"]
        middle = len(self.audio) // 2
        ranges = [("bytes=0-1", self.audio[:2]), (f"bytes={middle}-", self.audio[middle:]),
                  (f"bytes=0-{middle-1}", self.audio[:middle]), ("bytes=-16", self.audio[-16:])]
        responses = await asyncio.gather(*(self.client.get(url, headers={"Range": header}) for header, _ in ranges))
        for response, (_, expected) in zip(responses, ranges):
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, expected)
            self.assertEqual(int(response.headers["Content-Length"]), len(expected))
        self.assertEqual(responses[0].headers["Content-Range"], f"bytes 0-1/{len(self.audio)}")
        head = await self.client.head(url)
        self.assertEqual(int(head.headers["Content-Length"]), len(self.audio))
        self.assertEqual(head.content, b"")
        mismatch = await self.client.get(url, headers={"Range": "bytes=0-1", "If-Range": '"old"'})
        self.assertEqual(mismatch.content, self.audio)
        unsatisfied = await self.client.get(url, headers={"Range": "bytes=99999999-"})
        self.assertEqual(unsatisfied.status_code, 416)
        self.assertEqual(unsatisfied.headers["Content-Range"], f"bytes */{len(self.audio)}")
        joined = responses[2].content + responses[1].content
        self.assertEqual(joined, self.audio)
        duration = audio_cache.MP3(self.fixture).info.length
        self.assertAlmostEqual(duration, 30, delta=0.1)
        decoded = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "null", "-"],
                                 input=joined, capture_output=True)
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        stats = self.cache.snapshot()
        print(f"\nASGI first body mean: {stats['first_body_total_us']/stats['first_body_samples']/1000:.3f} ms "
              f"({stats['first_body_samples']} responses)")

    async def test_access_revocation_moderation_and_retry(self):
        self.cache.maintain(self.revision)
        result = await self.play()
        url = result["url"]
        self.assertEqual((await self.client.get(url.replace("uid=17", "uid=18"))).status_code, 403)
        self.assertEqual((await self.client.get("/api/playback/audio-cache")).status_code, 403)
        self.admission.return_value = False
        self.assertEqual((await self.client.get(url)).status_code, 403)
        self.admission.return_value = True
        self.saved.return_value = {"moderated": 1}
        self.assertEqual((await self.client.get(url)).status_code, 404)
        self.saved.return_value = None
        self.cache.path(self.revision, self.master).unlink()
        self.assertEqual((await self.client.get(url)).status_code, 404)
        with patch.object(playback, "resolve", AsyncMock(return_value={"status": "unavailable"})) as resolve:
            await self.play(retry=result["retry"])
            self.assertEqual(resolve.await_args.args[1], [])
            with patch.object(audio_cache, "configured", return_value=None):
                self.assertEqual((await self.client.get(url)).status_code, 404)
                self.assertEqual((await self.play())["status"], "unavailable")
        self.subscription.assert_awaited_with(17)

    async def test_first_miss_and_listen_admission_fill_once(self):
        with patch.object(playback, "resolve", AsyncMock(return_value={"status": "unavailable"})):
            self.assertEqual((await self.play())["status"], "unavailable")
        with patch.object(api, "record_external_track_listen", AsyncMock()) as listened, \
                patch.object(playback, "viewport_busy", return_value=False), \
                patch.object(api.economy, "finish_listen", AsyncMock()) as quota:
            for _ in range(2):
                response = await self.client.post("/api/wave/listened", json={"ticket": self.ticket})
                self.assertEqual(response.status_code, 200)
            await self.cache.filling
            self.assertEqual(listened.await_count, 2)
            quota.assert_not_awaited()
        other_worker = audio_cache.AudioCache(self.cache.root, self.cache.masters, self.cache.limit, 1)
        await asyncio.gather(*(asyncio.to_thread(worker.maintain, self.revision)
                               for worker in (self.cache, other_worker, other_worker)))
        self.assertEqual(self.cache.snapshot()["fills"], 1)
        self.assertEqual(other_worker.snapshot().get("fills", 0), 0)
        self.assertEqual((await self.play())["provider"], "audio_cache")

    async def test_disconnect_releases_file_and_records_incomplete(self):
        self.cache.maintain(self.revision)
        entry = self.cache.ready(self.revision, self.master)
        response = audio_cache.AudioResponse(self.cache, entry, self.master, time.monotonic())

        async def send(message):
            if message.get("body"):
                raise OSError("fake disconnect")

        with self.assertRaises((ClientDisconnect, OSError)):
            await response({"type": "http", "method": "GET", "headers": [],
                            "asgi": {"spec_version": "2.4"}}, AsyncMock(), send)
        self.assertEqual(self.cache.snapshot()["incomplete_responses"], 1)
        entry[0].unlink()

    async def test_concurrent_cold_fills_and_eviction(self):
        workers = [audio_cache.AudioCache(self.cache.root, self.cache.masters, self.cache.limit, 1)
                   for _ in range(6)]
        await asyncio.gather(*(asyncio.to_thread(worker.maintain, self.revision) for worker in workers))
        self.assertEqual(sum(worker.snapshot().get("fills", 0) for worker in workers), 1)
        second = "a" * 64
        self.publish(self.audio, revision=second)
        self.cache.limit = len(self.audio)
        self.cache.maintain(second)
        self.assertIsNone(self.cache.lookup(self.revision, 30))
        self.assertIsNotNone(self.cache.lookup(second, 30))
        self.assertEqual(self.cache.snapshot()["bytes"], len(self.audio))

    async def test_version_corruption_cleanup_and_limits(self):
        self.cache.maintain(self.revision)
        old_url = (await self.play())["url"]
        old_path = self.cache.path(self.revision, self.master)
        self.master = self.publish(self.audio + b"\0")
        self.assertEqual((await self.client.get(old_url)).status_code, 404)
        self.cache.maintain(self.revision)
        self.assertFalse(old_path.exists())
        current = self.cache.path(self.revision, self.master)
        current.write_bytes(b"x" + current.read_bytes()[1:])
        self.assertIsNone(self.cache.lookup(self.revision, 30))
        stale_part = current.with_suffix(".part")
        stale_part.write_bytes(b"partial")
        self.cache.maintain()
        self.assertFalse(current.exists())
        self.assertFalse(stale_part.exists())
        self.cache.reserve = 10**18
        self.cache.maintain(self.revision)
        self.assertEqual(self.cache.snapshot()["entries"], 0)

    async def test_truncated_master_and_interrupted_fill(self):
        path = self.cache.masters / (self.master.digest + ".mp3")
        path.write_bytes(self.audio[:1000])
        self.cache.maintain(self.revision)
        self.assertEqual(self.cache.snapshot()["invalid_masters"], 1)
        self.assertFalse(list(self.cache.root.glob("*.part")))
        path.write_bytes(self.audio)
        busy = iter((False, False, True))
        self.cache.maintain(self.revision, lambda: next(busy))
        self.assertEqual(self.cache.snapshot()["yielded_to_play"], 1)
        self.assertFalse(list(self.cache.root.glob("*.part")))
        self.assertEqual(self.cache.snapshot()["entries"], 0)
