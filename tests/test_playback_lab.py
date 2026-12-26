import os
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock, patch

from backend import playback_lab as lab


class PlaybackLabTest(unittest.TestCase):
    def test_requires_flag_beta_and_admin(self):
        with patch.dict(os.environ, {"BETA_PLAYBACK_LAB": "1"}):
            self.assertTrue(lab.enabled(True, 7, 7))
            for beta, actor, admin in [(False, 7, 7), (True, 8, 7), (True, None, 7), (True, 0, 0)]:
                self.assertFalse(lab.enabled(beta, actor, admin))
        with patch.dict(os.environ, {"BETA_PLAYBACK_LAB": "0"}):
            self.assertFalse(lab.enabled(True, 7, 7))

    def test_exact_card_and_disputed_recording(self):
        self.assertTrue(lab.eligible({"artist": "ГУФ, A. V. G", "title": "Спонсор твоих проблем"}, 1))
        self.assertFalse(lab.eligible({"artist": "ГУФ", "title": "Спонсор твоих проблем"}, 1))
        self.assertFalse(lab.eligible({"artist": "ГУФ, A.V.G", "title": "Спонсор твоих проблем (Live)"}, 1))
        self.assertFalse(lab.eligible({"artist": "GUF", "title": "Ice Baby"}, 2))

    def test_explicit_and_version_guards(self):
        for slot, (title, artists) in enumerate(lab.TRACKS):
            if slot == 2:
                continue
            source, duration = lab.RECORDINGS[slot]
            card = dict(title=title + " (explicit)", artist=" & ".join(reversed(artists)),
                        duration=duration, provider="yandex", source_id=source)
            with self.subTest(slot=slot):
                self.assertTrue(lab.eligible(card, slot))
                for suffix in ("Clean", "Remix", "Cover", "Live", "Radio Edit"):
                    self.assertFalse(lab.eligible(dict(card, title=f"{title} ({suffix}) [Explicit]"), slot))
                for change in (dict(duration=duration+10), dict(source_id="999"),
                               dict(artist=card["artist"] + ", DJ"), dict(artist="Fake" + card["artist"]),
                               dict(provider="hitmo", source_id="hitmo:/song/28554623")):
                    self.assertFalse(lab.eligible({**card, **change}, slot))
        self.assertTrue(lab.eligible(dict(title="Чекист (feat. Гуф) [Explicit]", artist="ICEGERGERT"), 0))
        self.assertTrue(lab.eligible(dict(title="Космос", artist="Чаруша x Scriptonite"), 6))

    def test_vps_requires_explicit_id(self):
        with patch.dict(os.environ, {"BETA_PLAYBACK_LAB_VPS_IDS": "15, 23"}):
            self.assertTrue(lab.vps_allowed(15))
            self.assertFalse(lab.vps_allowed(5))

    def test_api_gates_lab_and_limits_signed_file_to_its_scope(self):
        from fastapi.testclient import TestClient
        import api

        with TemporaryDirectory() as root:
            path = Path(root) / "fixture.mp3"
            path.write_bytes(bytes(range(128)))
            context = self.enterContext
            context(patch.object(logging.getLogger("httpx"), "disabled", True))
            context(patch.dict(os.environ, {"BETA_PLAYBACK_LAB": "1", "BETA_PLAYBACK_LAB_VPS_IDS": "15"}))
            context(patch.object(api, "ADMIN_ID", 7))
            context(patch.object(api.beta, "enabled", return_value=True))
            context(patch.object(api.beta, "admission_required", return_value=False))
            context(patch.object(api.channel_subscription, "required_channel", return_value=None))
            context(patch.object(api.beta, "stream_admitted", new_callable=AsyncMock, return_value=True))
            context(patch.object(api, "get_track_by_id", new_callable=AsyncMock, return_value={"file_path": str(path)}))
            actor = context(patch.object(api, "get_tg_user_id", new_callable=AsyncMock, return_value=7))
            client = TestClient(api.app)
            route = "/api/admin/playback-lab"
            auth = {"Authorization": "TWA fixture"}
            self.assertEqual(client.get(route + "?admin=7").status_code, 404)
            self.assertEqual(client.get(route, headers=auth).status_code, 200)
            actor.return_value = 8
            self.assertEqual(client.get(route, headers=auth).status_code, 404)
            expires = int(time.time()) + 120
            params = {"user_id": 1, "expires": expires,
                      "sig": api.stream_signature(15, 1, expires, scope="playback-lab:")}
            file_route = "/api/stream/15/lab"
            ranged = client.get(file_route, params=params, headers={"Range": "bytes=10-19"})
            self.assertEqual(ranged.status_code, 206)
            self.assertEqual(ranged.headers["Content-Range"], "bytes 10-19/128")
            self.assertEqual(ranged.headers["Content-Length"], "10")
            self.assertEqual(ranged.content, bytes(range(10, 20)))
            self.assertEqual(client.get("/api/stream/15", params=params).status_code, 403)
            self.assertEqual(client.get("/api/stream/23/lab", params=params).status_code, 404)
            with patch.dict(os.environ, {"BETA_PLAYBACK_LAB": "0"}):
                self.assertEqual(client.get(file_route, params=params).status_code, 404)


class PlaybackCardsTest(unittest.IsolatedAsyncioTestCase):
    async def test_bound_and_external_ticket(self):
        import api
        user = {"id": 7}
        source = "158143495"
        row = dict(id=45, title="Чекист (explicit)", artist="ICEGERGERT, GUF", duration=165)
        context = self.enterContext
        context(patch.object(api, "current_user", AsyncMock(return_value=user)))
        context(patch.object(api, "get_catalog_local_recording_ids", AsyncMock(return_value={source: 45})))
        context(patch.object(api, "get_local_yandex_recording_ids", AsyncMock(return_value={45: source})))
        context(patch.object(api, "get_track_by_id", AsyncMock(return_value=row)))
        context(patch.object(api, "catalog_playback_tracks", AsyncMock(return_value=[row])))
        search = context(patch.object(api, "search_tracks", AsyncMock()))
        result = await api.api_playback_lab_cards(0, api.Response(), None, 7, "bound")
        self.assertEqual(result["cards"][0]["id"], 45)
        search.assert_not_awaited()
        context(patch.object(api.external_catalog, "enabled", return_value=True))
        context(patch.object(api.beta, "search_enabled", return_value=True))
        context(patch.object(api.external_playback, "saved_choices", AsyncMock(return_value={})))
        context(patch.object(api.mini_playlist_import, "saved_card_ids", AsyncMock(return_value={})))
        external = dict(row, id=None, provider="yandex", source_id=source, url="https://music.yandex.ru/track/" + source)
        lookup = context(patch.object(api.external_catalog, "track_by_id", AsyncMock(return_value=external)))
        result = await api.api_playback_lab_cards(0, api.Response(), None, 7, "yandex")
        lookup.assert_awaited_once_with(source)
        ticket = result["cards"][0]["playback_ticket"]
        track = api.external_catalog.unpack(ticket, 7, api.STREAM_SECRET_KEY, scope="external-playback")
        self.assertTrue(lab.eligible(track, 0))
        self.assertIsNone(api.external_catalog.unpack(ticket, 8, api.STREAM_SECRET_KEY, scope="external-playback"))
