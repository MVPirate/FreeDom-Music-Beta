import asyncio
import os
import tempfile
import threading
import unittest
from collections import Counter, OrderedDict
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import Request, Response
from httpx import ASGITransport, AsyncClient

import api
from backend import external_playback as playback, visible_preparation as viewport
from test_external_playback import SOURCE_PAGE, STREAM, TRACK


class VisiblePreparationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        admission = playback.playback_admission
        self.enterContext(patch.object(admission, "_provider_until", {}))
        self.enterContext(patch.object(admission, "_pressure_until", 0))
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(playback.db, "DB_PATH", Path(temp) / "fixture.sqlite"))
        for field in ("_streams", "_negative", "_visible_misses"):
            self.enterContext(patch.object(playback, field, OrderedDict()))
        self.enterContext(patch.object(playback, "_visible_provider_until", {}))
        for field, value in (("_ready", OrderedDict()), ("_counts", Counter()), ("_active", False),
                             ("_user_until", OrderedDict()), ("_next_batch", 0)):
            self.enterContext(patch.object(viewport, field, value))
        self.enterContext(patch.object(viewport, "overloaded", return_value=False))
        self.enterContext(patch.dict(os.environ, {"BETA_VISIBLE_PREPARATION": "1"}))
        self.enterContext(patch.object(playback, "_schedule_refresh"))
        self.enterContext(patch.object(playback, "soundcloud_cooldown_remaining", return_value=0))
        self.enterContext(patch.object(playback, "_yandex_token", return_value=""))
        self.enterContext(patch.object(playback.catalog, "enabled", return_value=True))
        self.enterContext(patch.object(api.beta, "enabled", return_value=True))
        self.admission = self.enterContext(patch.object(api.beta, "stream_admitted", AsyncMock(return_value=True)))
        self.subscription = self.enterContext(patch.object(api, "require_stream_subscription", AsyncMock()))

        def fixture_user(request: Request):
            return {"id": int(request.headers.get("x-test-user", "17"))}

        self.enterContext(patch.dict(api.app.dependency_overrides, {
            api.check_beta_access: lambda: None,
            api.current_user: fixture_user,
        }))
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test",
        ))
        async with playback.db.get_db() as conn:
            await conn.executescript(playback.SCHEMA)

    def candidate(self, track=TRACK, owner=17):
        return {"ticket": playback.catalog.pack(track, owner, api.STREAM_SECRET_KEY, scope="external-playback")}

    async def batch(self, candidates, user=17):
        return await self.client.post("/api/playback/external/prepare-visible", json={"tracks": candidates},
                                      headers={"x-test-user": str(user)})

    def probe(self, *args, **kwargs):
        viewport.count_io("provider_http_calls")
        return ("42", SOURCE_PAGE, STREAM, None), False, False

    async def test_batch_checks_access_caps_size_deduplicates_and_accounts_for_play(self):
        cand = self.candidate()
        foreign = self.candidate({**TRACK, "title": "Foreign"}, owner=99)
        with patch.object(playback, "_probe_provider", side_effect=self.probe) as provider:
            self.assertEqual((await self.batch([cand] * 5)).status_code, 422)
            self.admission.return_value = False
            self.assertEqual((await self.batch([cand])).status_code, 403)
            provider.assert_not_called()
            self.admission.return_value = True
            viewport._next_batch = 0
            viewport._user_until.clear()
            result = await self.batch([foreign, cand, cand])
            self.assertEqual(result.json(), {"status": "done", "processed": 3})
            provider.assert_called_once()
            self.subscription.assert_awaited_once_with(17)
            self.assertIsNone(await playback.saved(playback.recording_key(TRACK)))
            self.assertEqual((await self.batch([cand])).json()["status"], "busy")
            play = await self.client.post("/api/playback/external", json=cand)
            self.assertEqual(play.json()["status"], "ready")
            provider.assert_called_once()
        metrics = viewport.snapshot()
        self.assertEqual(
            [metrics[key] for key in ("scheduled", "prepared", "used", "provider_http_calls",
                                       "unused_provider_http_calls")], [3, 1, 1, 1, 0],
        )

    async def test_join_survives_viewport_disconnect_and_reuses_one_probe(self):
        started = asyncio.Event()
        joined = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def blocked(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            if not release.wait(1.7):
                raise TimeoutError
            return self.probe(*args, **kwargs)

        def measure(stage):
            if stage == "preparation_join":
                joined.set()
            return nullcontext()

        with (patch.object(playback, "_probe_provider", side_effect=blocked) as provider,
              patch.object(playback, "FALLBACK_DELAY", 1.5),
              patch.object(playback.diag, "measure", side_effect=measure)):
            batch = asyncio.create_task(self.batch([self.candidate()]))
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual((await self.batch([self.candidate(owner=18)], user=18)).json()["status"], "busy")
            play = asyncio.create_task(playback.resolve(TRACK, []))
            try:
                await asyncio.wait_for(joined.wait(), 1)
                batch.cancel()
                await asyncio.gather(batch, return_exceptions=True)
            finally:
                release.set()
            self.assertTrue((await play)["reused"])
            provider.assert_called_once()
        self.assertEqual(viewport.snapshot()["play_during_preparation"], 1)
        self.assertEqual(viewport.snapshot()["used"], 1)
        self.assertFalse(viewport._active)

    async def test_queue_preempts_unrelated_viewport_track(self):
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        queue_track = {**TRACK, "title": "Next", "source_id": "43"}

        def blocked(track, provider, page, stop, deadline, **kwargs):
            if track["source_id"] == TRACK["source_id"]:
                loop.call_soon_threadsafe(started.set)
                if not stop.wait(1.5):
                    raise TimeoutError
                return None, False, False
            return self.probe()

        with patch.object(playback, "_probe_provider", side_effect=blocked) as worker:
            preparation = asyncio.create_task(playback.prepare(TRACK, visible=viewport.Attempt()))
            await asyncio.wait_for(started.wait(), 1)
            self.assertTrue(await playback.prepare(queue_track))
            self.assertIsNone(await preparation)
            self.assertEqual(worker.call_count, 2)

    async def test_disconnected_viewport_cancels_active_and_remaining_candidates(self):
        started = asyncio.Event()
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()
        other = self.candidate({**TRACK, "title": "Next", "source_id": "43"})
        body = api.VisiblePreparationRequest(tracks=[self.candidate(), other])

        def blocked(track, provider, page, stop, deadline, **kwargs):
            loop.call_soon_threadsafe(started.set)
            if stop.wait(1.7):
                loop.call_soon_threadsafe(stopped.set)
            return self.probe()

        async def disconnected():
            return started.is_set()

        with patch.object(playback, "_probe_provider", side_effect=blocked) as provider:
            response = await api.api_prepare_visible(body, SimpleNamespace(is_disconnected=disconnected, headers={}),
                                                     Response(), {"id": 17})
            self.assertEqual(response["status"], "partial")
            await asyncio.wait_for(stopped.wait(), 1)
            if playback._preparing:
                await playback._preparing.task
            provider.assert_called_once()
        self.assertEqual(viewport.snapshot()["cancelled"], 2)
        self.assertEqual(viewport.snapshot()["prepared"], 0)
        self.assertEqual(viewport.snapshot()["unused_provider_http_calls"], 1)

    async def test_slow_visible_probe_yields_to_foreground_resolution(self):
        started = asyncio.Event()
        stopped = threading.Event()
        loop = asyncio.get_running_loop()

        def blocked(track, provider, page, stop, deadline, *, prepare=False, **kwargs):
            if prepare:
                loop.call_soon_threadsafe(started.set)
                if stop.wait(1.7):
                    stopped.set()
                return None, False, False
            return self.probe()

        with patch.object(playback, "_probe_provider", side_effect=blocked):
            preparation = asyncio.create_task(playback.prepare(TRACK, visible=viewport.Attempt()))
            await asyncio.wait_for(started.wait(), 1)
            result = await playback.resolve(TRACK, [])
            self.assertEqual(result["status"], "ready")
            self.assertNotEqual(result.get("reused"), True)
            self.assertIsNone(await preparation)
            self.assertTrue(stopped.is_set())
        self.assertEqual(viewport.snapshot()["join_fallback"], 1)

    async def test_known_yandex_preparation_is_shared_and_reused_until_expiry(self):
        started = threading.Event()
        release = threading.Event()
        calls = Counter()

        def yandex(track, deadline, *, stop=None):
            calls["yandex"] += 1
            started.set()
            if not release.wait(3):
                return None
            return {"status": "ready", "provider": "yandex", "url": STREAM,
                    "duration": track["duration"]}

        known = {"provider": "yandex", "source_id": "42", "page_url": TRACK["url"],
                 "duration": TRACK["duration"], "format": "mp3", "plays": 1, "last_probe_status": None}
        alternate_card = {**TRACK, "url": "https://music.yandex.ru/album/11/track/42"}
        with (patch.object(playback, "_yandex_token", return_value="configured"),
              patch.object(playback.memory, "known", AsyncMock(return_value=[known])),
              patch.object(playback, "_yandex_stream", side_effect=yandex),
              patch.object(playback, "_probe_provider") as global_probe):
            attempt = viewport.Attempt()
            preparation = asyncio.create_task(playback.prepare(TRACK, visible=attempt))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                queue = asyncio.create_task(playback.prepare(alternate_card))
                play = asyncio.create_task(playback.resolve(alternate_card, []))
                await asyncio.sleep(.4)
                self.assertFalse(play.done())
                self.assertEqual(calls["yandex"], 1)
            finally:
                release.set()
            generation = await preparation
            self.assertTrue(generation)
            self.assertEqual(await queue, generation)
            result = await play
            self.assertEqual(result["generation"], generation)
            self.assertTrue(result["reused"])
            self.assertEqual(viewport.snapshot()["used"], 1)
            self.assertEqual((await playback.resolve(TRACK, []))["generation"], generation)
            key, (_, cached) = next(iter(playback._streams.items()))
            playback._streams[key] = (playback.monotonic() - 1, cached)
            renewed = await playback.resolve(TRACK, [])
            self.assertNotEqual(renewed["generation"], generation)
            self.assertEqual(calls["yandex"], 2)
            global_probe.assert_not_called()

    async def test_yandex_hedge_starts_before_slow_unknown_providers_finish(self):
        def slow_provider(track, provider, page, stop, deadline, **kwargs):
            stop.wait(.65)
            return None, False, False

        def yandex(track, deadline, *, stop=None):
            return {"status": "ready", "provider": "yandex", "url": STREAM,
                    "duration": track["duration"]}

        measurements = []
        for enabled in ("0", "1"):
            playback._streams.clear()
            with (patch.dict(os.environ, {"BETA_YANDEX_HEDGE": enabled}),
                  patch.object(playback, "_yandex_token", return_value="configured"),
                  patch.object(playback, "YANDEX_HEDGE_DELAY", .1),
                  patch.object(playback, "_probe_provider", side_effect=slow_provider) as probe,
                  patch.object(playback, "_yandex_stream", side_effect=yandex) as exact):
                before = playback.monotonic()
                result = await playback.resolve(TRACK, [])
                measurements.append(playback.monotonic() - before)
                self.assertEqual(result["provider"], "yandex")
                self.assertEqual(exact.call_count, 1)
                self.assertEqual(probe.call_count, 2 if enabled == "0" else 1)
        self.assertLess(measurements[1], measurements[0])
        print(f"Yandex hedge fixture: {measurements[0]:.3f}s -> {measurements[1]:.3f}s")

    async def test_backoff_unused_calls_disabling_and_expiry(self):
        def unavailable(*args, **kwargs):
            viewport.count_io("provider_http_calls")
            return None, False, True

        with patch.object(playback, "_probe_provider", side_effect=unavailable) as provider:
            await self.batch([self.candidate(), self.candidate({**TRACK, "title": "Other", "source_id": "43"})])
            provider.assert_called_once()
        self.assertEqual(viewport.snapshot()["unused_provider_http_calls"], 1)
        viewport._user_until.clear()
        viewport._next_batch = 0
        playback._visible_provider_until.clear()
        track = {**TRACK, "title": "Third", "source_id": "44"}
        with patch.object(playback, "_probe_provider", side_effect=self.probe):
            await self.batch([self.candidate(track)])
        self.assertEqual(viewport.snapshot()["pending_provider_http_calls"], 1)
        with patch.object(viewport, "monotonic", return_value=viewport.monotonic() + 1000):
            self.assertEqual(viewport.snapshot()["unused_provider_http_calls"], 2)
        with patch.dict(os.environ, {"BETA_VISIBLE_PREPARATION": "0"}):
            self.assertEqual((await self.batch([self.candidate(track)])).json()["status"], "disabled")
