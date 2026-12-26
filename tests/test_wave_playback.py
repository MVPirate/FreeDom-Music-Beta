import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from test_mini_playlist_import import api, db, telegram_auth


playback = api.external_playback
SOUNDCLOUD = "https://soundcloud.com/example/recording"
HITMO = "https://ru.hitmox.net/song/12"
STREAM = "https://cdn1.deliciousoranges.com/current.mp3"
ORIGINAL = api.external_catalog._recording(
    "yandex", "101", "Example Artist", "Example Song", duration_ms=180000,
    url="https://music.yandex.ru/track/101",
)


class WavePlaybackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", root / "wave.sqlite"))
        self.enterContext(patch.dict(os.environ, {
            "PUBLIC_BETA": "1", "BETA_SOUNDCLOUD_RELEASE_BINDINGS": "{}",
        }))
        self.enterContext(patch.object(api.external_catalog, "enabled", return_value=True))
        self.enterContext(patch.object(api.beta, "search_enabled", return_value=True))
        self.enterContext(patch.object(api.beta, "stream_admitted", return_value=True))
        self.enterContext(patch.object(api, "require_stream_subscription", return_value=None))
        self.enterContext(patch.object(playback, "_soundcloud_scopes", return_value=()))
        self.enterContext(patch.object(playback, "_streams", playback.OrderedDict()))
        await db.init_db()
        self.user = (await db.get_user(555))["id"]
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test",
            headers=telegram_auth(555),
        ))
        audio = root / "local.mp3"
        audio.touch()
        self.playlist = (await db.create_user_playlist(self.user, "Test"))["id"]
        async with db.get_db() as conn:
            await conn.execute("""
                INSERT INTO tracks(id, title, artist, duration, status, file_path) VALUES
                (1, 'Local song', 'Local artist', 180, 'approved', ?),
                (2, 'Example Song', 'Example Artist', 180, 'approved', NULL)
            """, (str(audio),))
            await conn.execute("""
                INSERT INTO imported_track_sources VALUES ('101', 2, 'yandex',
                    'https://music.yandex.ru/album/11/track/101', NULL)
            """)
            await conn.execute("INSERT INTO likes (user_id, track_id) VALUES (?, 2)", (self.user,))
            await conn.execute("INSERT INTO playlist_tracks (playlist_id, track_id) VALUES (?, 2)", (self.playlist,))
            await conn.execute("""
                INSERT INTO artist_catalog_bindings VALUES
                ('example artist', 'Example Artist', '10', 'Example Artist', 1, 1)
            """)
            await conn.execute("""
                INSERT INTO artist_catalog_albums (artist_key, album_id, title)
                VALUES ('example artist', '11', 'Release')
            """)
            await conn.executemany("""
                INSERT INTO artist_catalog_tracks VALUES
                ('example artist', '11', 1, ?, ?, ?, 'Example Artist', 180000, ?)
            """, ((1, '101', 'Example Song', 2), (2, '102', 'Example Song (Remix)', None),
                  (3, '103', 'Example Song (Live)', None)))
            await conn.commit()

    async def get(self, path, **params):
        response = await self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def play(self, track):
        response = await self.client.post("/api/playback/external", json={"ticket": track["playback_ticket"]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_starter_and_refill_exclude_played_cards_without_writing_history(self):
        starter = (await self.get("/api/wave", limit=3))["tracks"]
        self.assertEqual(len(starter), 3)
        keys = {str(track["wave_id"]) for track in starter}
        refill = (await self.get("/api/wave", exclude=",".join(keys)))["tracks"]
        self.assertTrue(refill)
        self.assertTrue(keys.isdisjoint(str(track["wave_id"]) for track in refill))
        async with db.get_db() as conn:
            for table in ("track_listen_history", "external_track_listen_history"):
                async with conn.execute(f"SELECT count(*) FROM {table}") as cursor:
                    self.assertEqual((await cursor.fetchone())[0], 0)

    async def test_wave_starter_does_not_share_likes_or_tickets_between_users(self):
        first = (await self.get("/api/wave"))["tracks"]
        second_user = await db.get_user(556)
        self.assertNotEqual(second_user["id"], self.user)
        second = (await self.client.get("/api/wave", headers=telegram_auth(556))).json()["tracks"]
        first_track = next(track for track in first if track["is_liked"])
        second_track = next(track for track in second if track["wave_id"] == first_track["wave_id"])
        self.assertFalse(second_track["is_liked"])
        response = await self.client.post("/api/playback/external", headers=telegram_auth(556),
                                          json={"ticket": first_track["playback_ticket"]})
        self.assertGreaterEqual(response.status_code, 400)

    async def test_search_artist_playlist_wave_share_source_and_history(self):
        catalog = api.external_catalog
        profile = {"id": "10", "artist": ORIGINAL["artist"]}
        with (patch.object(catalog, "search_page", return_value=([ORIGINAL], False)),
              patch.object(catalog, "artist_profile", return_value=(profile, [ORIGINAL]))):
            search, = (await self.get("/api/search/external", q="example", provider="yandex"))["items"]
            artist, = (await self.get("/api/artist_catalog", artist_id="10", section="popular"))["items"]
        self.assertEqual(artist["local_track_id"], 2)
        self.assertFalse(artist["local_playable"])
        playlist, = (await self.get(f"/api/playlists/{self.playlist}"))["tracks"]
        wave = (await self.get("/api/wave"))["tracks"]
        local, = [entry for entry in wave if not entry.get("playback_ticket")]
        self.assertTrue(local["stream_url"].startswith("/api/stream/1?"))
        recording, = [entry for entry in wave if entry.get("yandex_track_id") == "101"]
        self.assertTrue(recording["is_liked"])
        self.assertEqual({entry["playback_id"] for entry in (search, artist, playlist, recording)},
                         {recording["wave_id"]})
        self.assertEqual(len({entry["wave_id"] for entry in wave}), 4)
        remaining = (await self.get("/api/wave", exclude=f'1,{recording["wave_id"]}'))["tracks"]
        self.assertEqual({entry["yandex_track_id"] for entry in remaining}, {"102", "103"})

        calls = []
        providers = {"soundcloud": True, "hitmo": True}

        def probe(track, provider, page, *args, direct_only=False, **kwargs):
            calls.append((provider, page, direct_only))
            if providers[provider]:
                return ("12", HITMO if provider == "hitmo" else SOUNDCLOUD, STREAM, None), False, False
            return None, False, True

        with patch.object(playback, "_probe_provider", side_effect=probe):
            self.assertEqual((await self.play(search))["provider"], "soundcloud")
            self.assertEqual(calls, [("soundcloud", None, False)])
            for entry in (artist, recording):
                self.assertEqual((await self.play(entry))["url"], STREAM)
            self.assertEqual(len(calls), 1)

            playback._streams.clear()
            self.assertEqual((await self.play(artist))["url"], STREAM)
            self.assertEqual(calls.pop(), ("soundcloud", SOUNDCLOUD, True))
            for key, (_, stream) in list(playback._streams.items()):
                playback._streams[key] = (0, stream)
            self.assertEqual((await self.play(recording))["url"], STREAM)
            self.assertEqual(calls.pop(), ("soundcloud", SOUNDCLOUD, True))
            self.assertEqual(len(calls), 1)

            playback._streams.clear()
            providers["soundcloud"] = False
            self.assertEqual((await self.play(recording))["provider"], "hitmo")
            self.assertEqual(calls[1:], [("soundcloud", SOUNDCLOUD, True), ("soundcloud", None, False),
                                        ("hitmo", None, False)])
            self.assertEqual((await playback.saved(recording["wave_id"]))["page_url"], HITMO)
            playback._streams.clear()
            calls.clear()
            providers["hitmo"] = False
            self.assertEqual((await self.play(recording))["status"], "unavailable")
            self.assertEqual(calls, [("hitmo", HITMO, True), ("soundcloud", SOUNDCLOUD, True),
                                     ("hitmo", None, False),
                                     ("soundcloud", None, False)])

        async with db.get_db() as conn, conn.execute("SELECT COUNT(*) FROM external_track_listen_history") as cursor:
            self.assertEqual((await cursor.fetchone())[0], 0)
        for payload in ({"ticket": artist["playback_ticket"]}, {"track_id": 1}):
            response = await self.client.post("/api/wave/listened", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
        async with db.get_db() as conn, conn.execute("SELECT recording_key FROM external_track_listen_history") as cursor:
            self.assertEqual([row[0] for row in await cursor.fetchall()], [recording["wave_id"]])

    async def test_prepared_preview_requires_the_selected_users_ticket_and_fresh_play(self):
        with patch.object(api.external_catalog, "search_page", return_value=([ORIGINAL], False)):
            card, = (await self.get("/api/search/external", q="example", provider="yandex"))["items"]
        ticket = card["playback_ticket"]
        await db.get_user(556)
        endpoint = "/api/playback/external/prepare"
        payload = {"ticket": ticket, "purpose": "wave", "native_hls": True}
        with (patch.dict(os.environ, {"BETA_PLAYBACK_ROLLOUT": "all",
                                     "BETA_PLAYBACK_AUDIO_BUFFER": "1",
                                     "BETA_PLAYBACK_BACKGROUND": "1",
                                     "BETA_PLAYBACK_MEMORY": "1"}),
              patch.object(playback, "_probe_provider",
                           return_value=(("12", SOUNDCLOUD, STREAM, None), False, False))):
            self.assertEqual((await self.play(card))["url"], STREAM)
            rejected = await self.client.post(endpoint, json=payload, headers=telegram_auth(556))
            self.assertEqual(rejected.status_code, 400)
            self.assertNotIn("preview", rejected.json())
            prepared = await self.client.post(endpoint, json=payload)
            self.assertEqual(prepared.headers["Cache-Control"], "private, no-store")
            plan = prepared.json()
            self.assertEqual(plan["preview"]["url"], STREAM)
            self.assertNotIn("confirmation", plan)
            result = await self.client.post("/api/playback/external", json={
                "ticket": ticket, "prepared": plan["generation"], "native_hls": True,
            })
            self.assertTrue(result.json()["used_prepared"])
            self.assertTrue(result.json().get("confirmation"))
            with patch.dict(os.environ, {"BETA_PLAYBACK_AUDIO_BUFFER": "0"}):
                self.assertNotIn("preview", (await self.client.post(endpoint, json=payload)).json())
