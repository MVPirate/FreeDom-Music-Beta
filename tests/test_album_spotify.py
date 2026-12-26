import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend import album_soundcloud, album_spotify, database, playback_source_policy


ALBUM = "A" * 22
TRACK = "B" * 22


def fixture():
    original = dict(provider="yandex", source_id="123", artist="Гуф", title="Intro", duration_ms=180000)
    yandex = dict(title="Album", artist="Гуф", tracks=[{"external": original}])
    spotify = dict(name="Album", artists=[{"name": "GUF"}])
    candidate = dict(id=TRACK, name="Intro", artists=spotify["artists"], duration_ms=181000)
    return original, yandex, spotify, candidate


class AlbumSpotifyTests(unittest.IsolatedAsyncioTestCase):
    def test_only_direct_spotify_albums(self):
        prefix = "https://open.spotify.com/"
        self.assertEqual(album_spotify.album_id_from_url(prefix + f"intl-de/album/{ALBUM}?si=share"), ALBUM)
        for value in (prefix + "track/" + ALBUM, prefix + "album/short",
                      "https://open.spotify.com@evil.example/album/" + ALBUM,
                      "https://open.spotify.com.evil.example/album/" + ALBUM):
            self.assertIsNone(album_spotify.album_id_from_url(value))

    def test_only_unambiguous_full_recording_matches(self):
        original, yandex, spotify, candidate = fixture()
        self.assertEqual(album_spotify.match_tracks(yandex, spotify, [candidate]),
                         {album_spotify.track_key(original): TRACK})
        for change in ({"duration_ms": 200000}, {"name": "Intro (Live)"},
                       {"artists": [{"name": "Someone Else"}]}, {"is_playable": False}):
            self.assertEqual(album_spotify.match_tracks(yandex, spotify, [{**candidate, **change}]), {})
        self.assertEqual(album_spotify.match_tracks(yandex, spotify, [candidate, {**candidate, "id": ALBUM}]), {})
        with self.assertRaises(album_spotify.AlbumMismatch):
            album_spotify.match_tracks(yandex, {**spotify, "name": "Different album"}, [candidate])

    def test_pagination_uses_only_spotify_api_and_server_credentials(self):
        _, _, spotify, candidate = fixture()
        token = Mock()
        token.json.return_value = {"access_token": "fixture-token"}
        first, second = Mock(), Mock()
        first.json.return_value = {
            **spotify, "id": ALBUM, "total_tracks": 2,
            "tracks": {"items": [candidate], "next": "https://untrusted.example/"},
        }
        other_track = {**candidate, "id": "C" * 22}
        second.json.return_value = {"items": [other_track], "next": None}
        with patch.object(album_spotify.requests, "post", return_value=token) as post, \
                patch.object(album_spotify.requests, "get", side_effect=[first, second]) as get:
            _, tracks = album_spotify.fetch_album(ALBUM, "fixture-id", "fixture-secret", "DE")
        self.assertEqual(tracks, [candidate, other_track])
        self.assertEqual(post.call_args.kwargs["auth"], ("fixture-id", "fixture-secret"))
        self.assertEqual(get.call_args.args[0], f"https://api.spotify.com/v1/albums/{ALBUM}/tracks")
        self.assertEqual(get.call_args.kwargs["params"], {"market": "DE", "offset": 1, "limit": 50})
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    async def test_links_remain_separate_from_soundcloud_and_playback_memory(self):
        original, yandex, spotify, candidate = fixture()
        soundcloud = dict(album_id="17", state="done", page="https://soundcloud.com/guf/sets/album",
                          verified_set={"base": 1, "order": {"intro": 0}, "extras": {}})
        with tempfile.TemporaryDirectory() as tmp, patch.object(database, "DB_PATH", str(Path(tmp) / "copy.db")):
            await album_soundcloud.save_status(soundcloud)
            await album_spotify.store("17", album_spotify.match_tracks(yandex, spotify, [candidate]))
            with patch.dict(os.environ, {"BETA_SPOTIFY_ALBUM_LINKS": "1"}):
                self.assertTrue(playback_source_policy.hitmo_disabled())
                entries = yandex["tracks"]
                signed = {"external": {**original, "playback_ticket": "existing"}}
                local = {"external": original, "track": {"id": 2}}
                changed = {"external": {**original, "title": "Changed"}}
                result = await album_spotify.decorate("17", [local, signed, changed])
                self.assertEqual(result[0], local)
                self.assertEqual(result[2], changed)
                self.assertEqual(result[1]["external"], {
                    **signed["external"], "spotify_url": f"https://open.spotify.com/track/{TRACK}",
                })
                self.assertEqual(await album_spotify.decorate("18", entries), entries)
                self.assertEqual(await album_soundcloud.saved_status("17"), soundcloud)
                self.assertEqual(await album_soundcloud.supplement("17", [
                    {"title": "Intro", "disc": 1, "position": 1, "external": original},
                ], "Гуф"), [{"title": "Intro", "disc": 1, "position": 1, "external": original}])
                async with database.get_db(read_only=True) as conn:
                    async with conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'playback_memory%'") as cursor:
                        self.assertEqual(await cursor.fetchall(), [])
            with patch.dict(os.environ, {"BETA_SPOTIFY_ALBUM_LINKS": "0"}):
                self.assertEqual(await album_spotify.decorate("17", entries), entries)
