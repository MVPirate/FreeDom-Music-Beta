import json
import unittest

from backend.playback_monitor import PlaybackMonitor, add_resource_alerts, distribution, public_recording


def run(number=1, ms=50, outcome="started", **kwargs):
    return {
        "id": format(number, "032x"), "action": "play", "source": "local", "selection": "first",
        "platform": "ios", "outcome": outcome, "ms": ms + 100,
        "events": [["intent", 0], ["link_received", 1, "local_file"], ["playing", ms],
                   ["position_advanced", ms + 100]], **kwargs,
    }


class PlaybackMonitorTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.monitor = PlaybackMonitor(capacity=140, clock=lambda: self.now, wall_clock=lambda: 42)

    def test_wave_position_and_buffer_adoption_are_separate_from_failures(self):
        attempt = run(1, 200, action="wave")
        attempt["events"].insert(2, ["buffer_adoption", 5, ["buffer_used", 900]])
        self.monitor.add(attempt)
        self.monitor.add(run(2, 20, "superseded"))
        report = self.monitor.snapshot(300)
        self.assertEqual(report["totals"]["failure_reasons"], {})
        self.assertEqual(report["totals"]["buffer_adoption"], {"buffer_used": 1})
        self.assertEqual(report["timings"]["adopted_buffer_ms"]["median"], 900)
        self.assertEqual(report["timings"]["wave_position_ms"]["median"], 300)

    def test_windows_empty_and_capacity(self):
        self.assertIsNone(self.monitor.snapshot(300)["totals"]["duration"])
        self.assertFalse(self.monitor.snapshot(300)["alerts"])
        self.monitor.add(run())
        self.now = 301
        self.monitor.add(run(2))
        self.assertEqual(self.monitor.snapshot(300)["totals"]["attempts"], 1)
        self.assertEqual(self.monitor.snapshot(900)["totals"]["attempts"], 2)
        self.now = 86399
        self.assertEqual(self.monitor.snapshot(86400)["totals"]["attempts"], 2)
        self.now = 86400
        self.assertEqual(self.monitor.snapshot(86400)["totals"]["attempts"], 1)
        compact = PlaybackMonitor(capacity=1, clock=lambda: self.now)
        compact.add(run(3, 4000))
        compact.add(run(4))
        payload = compact.snapshot(900)
        self.assertEqual(payload["totals"]["attempts"], 1)
        self.assertTrue(payload["truncated"])

    def test_summary_excludes_cancelled_unknown_and_rebuffering_from_rates(self):
        for number, ms in enumerate([500, 1000, 2000, 3000, 5000, 5001], 1):
            self.monitor.add(run(number, ms))
        self.monitor.add(run(6, 50))  # Duplicate must not change the result.
        self.monitor.add(run(7, 100, "paused"))
        self.monitor.add(run(8, 100, "superseded"))
        self.monitor.add(run(9, 100, "metadata_timeout"))
        self.monitor.add(run(10, 100, "observation_timeout"))
        self.monitor.add(run(11, 150, "buffered", action="buffer"))
        self.monitor.add(run(12, 210, "interrupted", action="buffer"))
        payload = self.monitor.snapshot(300)
        stats = payload["totals"]
        self.assertEqual(stats["attempts"], 10)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["cancelled"], 2)
        self.assertEqual(stats["incomplete"], 1)
        self.assertEqual(stats["success_percent"], 85.7)
        self.assertEqual(stats["duration"], {"n": 6, "mean": 2750.2, "median": 2500, "p95": 5001, "p99": None})
        self.assertEqual(list(stats["threshold_percent"].values()), [16.7, 33.3, 50, 33.3, 16.7])
        self.assertEqual(payload["buffer_count"], 2)
        self.assertEqual(payload["timings"]["rebuffer_ms"]["n"], 1)

    def test_p99_and_alerts_need_enough_observations(self):
        self.assertIsNone(distribution(list(range(99)))["p99"])
        self.assertEqual(distribution(list(range(100)))["p99"], 98)
        for number in range(1, 21):
            self.monitor.add(run(number, 6000, events=[["link_received", 0, "hitmo"], ["playing", 6000]]))
            if number == 19:
                self.assertEqual(self.monitor.snapshot(900)["alerts"], [])
        self.assertEqual(self.monitor.snapshot(900)["alerts"], [{"kind": "latency"}, {"kind": "provider", "provider": "hitmo"}])

    def test_provider_outage_with_no_successful_streams(self):
        for number in range(1, 21):
            report = run(number, 100, "unavailable", source="external", events=[["intent", 0]])
            self.monitor.request({
                "run": report["id"], "part": 1, "route": "external", "ms": 100,
                "stages": [["provider_attempt_soundcloud", "unavailable"]],
            }, None)
            self.monitor.add(report)
        payload = self.monitor.snapshot(300)
        self.assertEqual(payload["provider_probes"]["soundcloud"], {"unavailable": 20})
        self.assertIn({"kind": "provider_probe", "provider": "soundcloud"}, payload["alerts"])

    def test_slow_errors_keep_elapsed_time_out_of_start_distribution(self):
        self.monitor.add(run(1, 4200, "metadata_timeout"))
        self.monitor.add(run(2, 4400, "superseded"))
        payload = self.monitor.snapshot(300)
        self.assertIsNone(payload["totals"]["duration"])
        slow, = payload["slow"]
        self.assertEqual((slow["state"], slow["elapsed_ms"], slow["start_ms"]), ("error", 4300, None))

    def test_slow_breakdown_keeps_parallel_segments_and_ignores_private_fields(self):
        report = run(
            1, 5000, action="next", source="external",
            events=[["intent", 0], ["trigger", 0, "ended"], ["select", 1], ["external_api_request", 20, 1],
                    ["external_api_headers", 1020, 1], ["external_api_response", 1120, 1],
                    ["preparation_result", 1120, "used"], ["link_received", 1121, "soundcloud_hls"],
                    ["source_assigned", 1125], ["waiting", 3000], ["playing", 5000], ["position_advanced", 5100]],
        )
        self.monitor.request({
            "run": report["id"], "part": 1, "route": "external", "ms": 900,
            "stages": [["resolve_soundcloud", 600], ["resolve_hitmo", 500], ["resolution_wait", 660],
                       ["resolution_queue_wait", 80], ["slot_soundcloud", 110], ["slot_hitmo", 40],
                       ["playback_memory", "known"], ["hitmo", "http_429"],
                       ["stream_cache", "hit"], ["delivery", "cached_url"], ["private", "signed-secret"]],
        }, public_recording({"title": "Example track", "artist": "Artist", "url": "signed-secret"}))
        self.monitor.add(report)
        payload = self.monitor.snapshot(300)
        self.assertEqual(payload["groups"]["source"]["cached_url"]["attempts"], 1)
        self.assertEqual(payload["groups"]["provider"]["soundcloud_hls"]["attempts"], 1)
        self.assertEqual(payload["groups"]["mode"]["automatic"]["attempts"], 1)
        self.assertEqual(payload["groups"]["preparation"]["prepared"]["attempts"], 1)
        self.assertEqual(payload["groups"]["client"]["ios"]["attempts"], 1)
        self.assertEqual(payload["cache"]["hit"], 1)
        self.assertEqual(payload["cache"]["memory_known"], 1)
        self.assertEqual(payload["cache"]["provider_429"], 1)
        self.assertEqual(payload["timings"]["admission_ms"]["median"], 80)
        self.assertEqual(payload["timings"]["provider_slot_ms"]["n"], 2)
        self.assertEqual(payload["timings"]["search_ms"]["median"], 660)
        self.assertEqual(payload["timings"]["soundcloud_ms"]["median"], 600)
        self.assertIsNone(payload["timings"]["yandex_ms"])
        slow, = payload["slow"]
        self.assertEqual(slow["recording"]["title"], "Example track")
        self.assertEqual(slow["client_steps"]["startup_buffer"], 2000)
        self.assertEqual(slow["client_steps"]["position_advanced"], 5100)
        self.assertEqual(dict(slow["requests"][0]["steps"]), {
            "api_client": 1100, "api_server": 900, "network_overhead": 100,
            "resolve_soundcloud": 600, "resolve_hitmo": 500, "resolution_wait": 660,
            "resolution_queue_wait": 80, "slot_soundcloud": 110, "slot_hitmo": 40,
        })
        self.assertNotIn("signed-secret", json.dumps(payload))
        self.assertEqual(public_recording({"title": "https://example.test?sig=private"})["title"], "")

    def test_resource_alerts_use_sample_and_capacity_thresholds(self):
        payload = {
            "alerts": [],
            "preparation": {"visible": {"prepared": 50, "used": 2, "ready_unused": 40},
                            "background": {"queued": 1, "running_ms": 100}},
            "audio_cache": {"enabled": True, "bytes": 96, "limit_bytes": 100,
                            "free_bytes": 100, "reserve_bytes": 100},
        }
        add_resource_alerts(payload)
        self.assertEqual(payload["alerts"], [{"kind": "cache_full"}, {"kind": "disk"}])
        payload["alerts"] = []
        payload["preparation"]["visible"]["ready_unused"] = 0
        payload["preparation"]["background"]["running_ms"] = 5000
        add_resource_alerts(payload)
        self.assertEqual(payload["alerts"][:2], [{"kind": "preparation"}, {"kind": "backlog"}])
