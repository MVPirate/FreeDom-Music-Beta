import asyncio
import json
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

from test_mini_playlist_import import api, telegram_auth
from backend import external_playback as playback, playback_diagnostics as diag
from backend import playback_monitor
from backend import database as db


RUN = "a" * 32
OTHER = "b" * 32
SECRET = "https://cdn.example/track.mp3?sig=private-token"


def report(run=RUN):
    return {"id": run, "action": "play", "source": "local", "selection": "first",
            "outcome": "started", "ms": 104,
            "events": [["intent", 0], ["media_request", 3, 1], ["playing", 52],
                       ["position_advanced", 104]]}


class RecentPlaybackTest(unittest.TestCase):
    def test_capacity_expiry_and_rate_window(self):
        now = 0
        store = diag.RecentPlayback(capacity=2, ttl=90, per_minute=2, clock=lambda: now)
        self.assertTrue(store.admit())
        self.assertTrue(store.admit())
        self.assertFalse(store.admit())
        store.add(1)
        now = 10
        store.add(2)
        store.add(3)
        self.assertEqual(store.recent(), [2, 3])
        now = 60
        self.assertTrue(store.admit())
        now = 100
        self.assertEqual(store.recent(), [])

    def test_validation_rejects_unknown_secrets_and_invalid_timings(self):
        self.assertTrue(diag.valid_client(report()))
        for update in ({"source": SECRET}, {"track": 42}, {"initData": SECRET},
                       {"events": [["playing", 50, ["hitmo", SECRET]]]},
                       {"events": [["playing", 50], ["loadedmetadata", 1]]},
                       {"events": [["playing", True]]}, {"events": [["position_advanced", 105]]},
                       {"events": [["playing", 50]] * 49}):
            with self.subTest(update=update):
                self.assertFalse(diag.valid_client(report() | update))


class PlaybackDiagnosticsAPITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "0", "BOT_REQUIRED_CHANNEL": ""}))
        self.enterContext(patch.object(api, "ADMIN_ID", 83))
        self.enterContext(patch.object(diag, "client_reports", diag.RecentPlayback()))
        self.enterContext(patch.object(diag, "server_reports", diag.RecentPlayback()))
        self.enterContext(patch.object(playback_monitor, "monitor", playback_monitor.PlaybackMonitor()))
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test",
        ))

    async def test_authenticated_upload_and_admin_view_correlate_local_media(self):
        upload = "/api/playback/diagnostics"
        download = "/api/admin/playback-diagnostics"
        auth = telegram_auth(84)
        admin = telegram_auth(83)
        self.assertEqual((await self.client.post(upload, json=report())).status_code, 401)
        self.assertEqual((await self.client.get(download, headers=auth)).status_code, 403)
        invalid = await self.client.post(upload, headers=auth, json=report() | {"outcome": SECRET})
        self.assertEqual(invalid.status_code, 400)
        self.assertNotIn(SECRET, invalid.text)
        oversized = await self.client.post(upload, headers=auth, content=b" " * (diag.MAX_BODY + 1))
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual((await self.client.post(upload, headers=auth, json=report())).status_code, 204)
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.mp3"
            fixture.write_bytes(b"fixture")
            with (patch.object(api, "get_track_by_id", AsyncMock(return_value={"file_path": str(fixture)})),
                  patch.object(api, "require_stream_subscription", AsyncMock()),
                  self.assertLogs("api", logging.INFO) as logs,
                  self.assertLogs("httpx", logging.INFO)):
                signed = api.generate_stream_token(42, 84)
                response = await self.client.get(f"/api/stream/42?{signed}&playback_diag={RUN}.1")
                self.assertEqual(response.status_code, 200)
            self.assertNotIn(signed, json.dumps(logs.output))
        response = await self.client.get(download, headers=admin, params={"run": RUN})
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        payload = response.json()
        self.assertEqual(payload["client"], [report()])
        row, = payload["server"]
        self.assertEqual((row["run"], row["part"], row["route"]), (RUN, 1, "local_media"))
        self.assertIn(["delivery", "local_file"], row["stages"])
        self.assertNotIn(signed, response.text)
        self.assertNotIn(auth["Authorization"], response.text)
        self.assertEqual(payload["aggregates"]["client"][0]["position_ms"]["p95"], 104)
        self.assertEqual(payload["aggregates"]["server_paths"], {"local_file": 1})
        self.assertEqual((await self.client.get(download, headers=admin, params={"run": OTHER})).json()["server"], [])
        print(f"Fixture local ASGI response headers: {row['ms']} ms")

    async def test_api_drops_over_limit_reports_without_disrupting_playback(self):
        with patch.object(diag, "client_reports", diag.RecentPlayback(per_minute=1)):
            self.assertEqual((await self.client.post("/api/playback/diagnostics", headers=telegram_auth(83),
                                                     json=report())).status_code, 204)
            self.assertEqual((await self.client.post("/api/playback/diagnostics", headers=telegram_auth(83),
                                                     json=report(OTHER))).status_code, 429)
            self.assertEqual(len(diag.client_reports.recent()), 1)

    async def test_playback_speed_is_admin_only_and_correlates_sanitized_requests(self):
        endpoint = "/api/admin/playback-speed"
        upload = "/api/playback/diagnostics"
        self.assertEqual((await self.client.get(endpoint)).status_code, 403)
        self.assertEqual((await self.client.get(endpoint, headers=telegram_auth(84))).status_code, 403)
        admin = telegram_auth(83)
        self.assertEqual((await self.client.get(endpoint, headers=admin, params={"period": 600})).status_code, 422)
        for period in playback_monitor.PERIODS:
            response = await self.client.get(endpoint, headers=admin, params={"period": period})
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            self.assertEqual(response.json()["period"], period)
            self.assertEqual(response.json()["slow"], [])
        row = report() | {
            "platform": "ios", "ms": 4200, "source": "external",
            "events": [["intent", 0], ["external_api_request", 20, 1], ["external_api_headers", 240, 1],
                       ["external_api_response", 250, 1], ["link_received", 260, "hitmo"],
                       ["playing", 4000], ["position_advanced", 4200]],
        }
        account = {"id": 84}
        track = {"title": "Каталожная запись", "artist": "Исполнитель", "provider": "hitmo",
                 "source_id": "track:42", "duration": 120, "url": SECRET}
        with (patch.object(api, "get_user", AsyncMock(return_value=account)),
              patch.object(api, "external_playback_recording", AsyncMock(return_value=track)),
              patch.object(playback, "resolve", AsyncMock(return_value={
                  "status": "ready", "provider": "hitmo", "generation": "fixture",
                  "url": SECRET, "duration": 120,
              }))):
            user = telegram_auth(84)
            resolved = await self.client.post("/api/playback/external", json={"ticket": "fixture"}, headers={
                **user, "X-Playback-Diagnostics": f"{RUN}.1", "X-Playback-Monitor": "1",
            })
            self.assertEqual(resolved.status_code, 200, resolved.text)
            response = await self.client.post(upload, json=row, headers=user)
            self.assertEqual(response.status_code, 204, response.text)
        response = await self.client.get(endpoint, headers=admin)
        self.assertNotIn(SECRET, response.text)
        self.assertNotIn(admin["Authorization"], response.text)
        payload = response.json()
        self.assertEqual(payload["totals"]["attempts"], 1)
        self.assertEqual(payload["groups"]["provider"]["hitmo"]["duration"]["median"], 4000)
        slow, = payload["slow"]
        self.assertEqual(slow["recording"]["title"], track["title"])
        self.assertIn("external_access", dict(slow["requests"][0]["steps"]))

    async def test_slow_local_names_only_use_approved_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "monitor.db"
            connection = sqlite3.connect(path)
            try:
                connection.execute("CREATE TABLE tracks (id INTEGER PRIMARY KEY, title TEXT, artist TEXT, status TEXT)")
                connection.executemany("INSERT INTO tracks VALUES (?, ?, ?, ?)", [
                    (1, "Local title", "Artist", "approved"), (2, "Unapproved title", "Artist", "pending"),
                ])
                connection.commit()
            finally:
                connection.close()
            with patch.object(db, "DB_PATH", str(path)):
                for track_id, key in [(1, RUN), (2, OTHER)]:
                    row = report(key) | {"track_id": track_id, "ms": 4200, "events": [
                        ["intent", 0], ["link_received", 2, "local_route"], ["playing", 4000], ["position_advanced", 4200],
                    ]}
                    response = await self.client.post("/api/playback/diagnostics", headers=telegram_auth(84), json=row)
                    self.assertEqual(response.status_code, 204, response.text)
                response = await self.client.get("/api/admin/playback-speed", headers=telegram_auth(83))
            self.assertEqual(response.status_code, 200, response.text)
            pending, approved = response.json()["slow"]
            self.assertIsNone(pending["recording"])
            self.assertEqual(approved["recording"]["title"], "Local title")
            self.assertNotIn("Unapproved title", response.text)
            self.assertNotIn("track_id", response.text)


class SharedPlaybackDiagnosticsTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_requests_measure_shared_work_once(self):
        track = {"provider": "hitmo", "source_id": "diag:1", "artist": "Artist",
                 "title": "Track", "duration": 120, "url": ""}
        entered = Event()
        release = Event()

        def resolver(*args, **kwargs):
            with diag.measure("fixture_search"):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Fixture was not released")
            return "42", "https://ru.hitmox.net/song/42", SECRET, None

        async def traced(events):
            token = diag.stages.set(events)
            try:
                return await playback.resolve(track, ["soundcloud", "yandex"])
            finally:
                diag.stages.reset(token)

        first, second = [], []
        with (patch.object(playback, "_streams", playback.OrderedDict()),
              patch.object(playback, "_pending_resolutions", {}),
              patch.object(playback, "_saved_recording", AsyncMock(return_value=None)),
              patch.object(playback, "saved", AsyncMock(return_value=None)),
              patch.object(playback.memory, "known", AsyncMock(return_value=[])),
              patch.object(playback, "_store", AsyncMock()),
              patch.object(playback, "_resolve", side_effect=resolver) as probe):
            async with asyncio.TaskGroup() as tasks:
                owner = tasks.create_task(traced(first))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    waiter = tasks.create_task(traced(second))
                    async with asyncio.timeout(2):
                        while ["stream_cache", "joined"] not in second:
                            await asyncio.sleep(.005)
                    await asyncio.sleep(.075)
                finally:
                    release.set()
            self.assertEqual(owner.result()["status"], "ready")
            self.assertEqual(waiter.result()["status"], "ready")
            warm = []
            self.assertTrue((await traced(warm))["reused"])
        probe.assert_called_once()
        first_timings = {name: ms for name, ms, *_ in first if type(ms) is int}
        second_timings = {name: ms for name, ms, *_ in second if type(ms) is int}
        self.assertIn("fixture_search", first_timings)
        self.assertNotIn("fixture_search", second_timings)
        self.assertIn("shared_wait", second_timings)
        self.assertIn(["stream_cache", "hit"], warm)
        self.assertNotIn(SECRET, json.dumps([first, second, warm]))
        print(f"Fixture cold resolver: {first_timings['resolution_wait']} ms, "
              f"concurrent join: {second_timings['shared_wait']} ms (includes 75 ms fixture pause)")
