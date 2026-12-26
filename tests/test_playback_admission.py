import asyncio
import unittest
from collections import OrderedDict
from threading import Event
from unittest.mock import AsyncMock, patch

from backend import external_playback as playback


def track(index):
    return {"provider": "yandex", "source_id": str(index), "duration": 180,
            "artist": "Fixture", "title": f"Track {index}"}


class PlaybackAdmissionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(playback, "_queued_playback", return_value=True))
        self.enterContext(patch.object(playback, "_yandex_token", return_value=""))
        self.enterContext(patch.object(playback, "_saved_recording", new_callable=AsyncMock, return_value=None))
        self.enterContext(patch.object(playback, "saved", new_callable=AsyncMock, return_value=None))
        self.enterContext(patch.object(playback, "ACTIVE_RESOLUTIONS", 1))
        self.enterContext(patch.object(playback, "QUEUED_RESOLUTIONS", 2))
        self.enterContext(patch.object(playback, "_negative", OrderedDict()))
        self.addAsyncCleanup(playback.stop_pending_playback)

    async def wait_for_queue(self, size):
        async with asyncio.timeout(2):
            while playback.resolution_load()["queued"] != size:
                await asyncio.sleep(.001)

    async def test_fifo_coalescing_overflow_and_abandoned_queue_entry(self):
        calls = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def resolve(item, *_args, **_kwargs):
            calls.append(item["source_id"])
            started.set()
            await release.wait()
            return {"status": "not_found"}

        with patch.object(playback, "_resolve_uncached", side_effect=resolve):
            first = asyncio.create_task(playback.resolve(track(1), [], user_id=1))
            await asyncio.wait_for(started.wait(), 2)
            shared = asyncio.create_task(playback.resolve(track(1), [], user_id=2))
            abandoned = asyncio.create_task(playback.resolve(track(2), [], user_id=3))
            await self.wait_for_queue(1)
            self.assertEqual(sum(playback._resolution_waiters.values()), 3)
            next_play = asyncio.create_task(playback.resolve(track(3), [], user_id=4))
            await self.wait_for_queue(2)
            self.assertEqual(await playback.resolve(track(4), [], user_id=5), {"status": "unavailable"})
            abandoned.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await abandoned
            await self.wait_for_queue(1)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await shared, {"status": "not_found", "memory_moderation": None})
            self.assertEqual((await next_play)["status"], "not_found")
        self.assertEqual(calls, ["1", "3"])
        self.assertEqual(playback.resolution_load(), {"active": 0, "queued": 0, "clients": 0})

    async def test_cancelled_thread_keeps_its_provider_slot(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = Event()
        slot = playback._provider_slots["hitmo"]

        def blocking():
            loop.call_soon_threadsafe(started.set)
            release.wait(5)

        task = asyncio.create_task(playback._provider_work("hitmo", playback.monotonic() + 3, blocking))
        try:
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(slot.acquire(blocking=False))
            try:
                self.assertFalse(slot.acquire(blocking=False))
            finally:
                slot.release()
        finally:
            release.set()
            async with asyncio.timeout(5):
                gate = playback._admission_state().providers["hitmo"]
                await gate.acquire()
                await gate.acquire()
                gate.release()
                gate.release()

    async def test_user_limit_and_admission_deadline_leave_no_pending_operations(self):
        release = asyncio.Event()
        started = asyncio.Event()

        async def hold(*_args, **_kwargs):
            started.set()
            await release.wait()
            return {"status": "not_found"}

        with (patch.object(playback, "_resolve_uncached", side_effect=hold) as worker,
              patch.object(playback, "REQUESTS_PER_USER", 1),
              patch.object(playback, "QUEUE_BUDGET", .15)):
            active = asyncio.create_task(playback.resolve(track(1), [], user_id=1))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertEqual((await playback.resolve(track(2), [], user_id=1))["status"], "unavailable")
                self.assertEqual((await playback.resolve(track(2), [], user_id=2))["status"], "unavailable")
                self.assertEqual(worker.await_count, 1)
            finally:
                release.set()
                await active
        self.assertEqual(playback.resolution_load(), {"active": 0, "queued": 0, "clients": 0})
