import asyncio
import os
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from test_artist_catalog import MetadataClient, credit, release, source_track

with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
    from backend import admin_report, complaints, track_duplicates
    from backend.display_title import display_title
    from backend import album_import, artist_catalog, artist_import, artist_import_bot, database, downloader, hitmo_parser, offline, parser
    from backend import measure_yandex_import, review_yandex_import


class ArtistSource(MetadataClient):
    def __init__(self, albums, tracks, artist=None):
        super().__init__(albums, artist=artist)
        self.tracks = tracks

    def artists_tracks(self, artist_id, *, page, page_size, timeout):
        return SimpleNamespace(tracks=self.tracks[page:page + 1],
                               pager=SimpleNamespace(page=page, per_page=1, total=len(self.tracks)))


class ArtistImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.enterContext(patch.object(database, "DB_PATH", str(self.path / "music.db")))
        self.enterContext(patch.object(artist_import, "STAGING_DIR", self.path / "staging"))
        self.enterContext(patch.object(artist_catalog.time, "sleep"))
        await database.init_db()
        self.admin = (await database.get_user(42))["id"]

    def test_yandex_direct_throttles_api_calls_across_client_instances(self):
        clock = SimpleNamespace(now=10.0)
        starts = []

        def wait(seconds):
            clock.now += seconds

        def request(*args, **kwargs):
            starts.append(clock.now)

        with (patch.object(downloader, "_yandex_direct_next_request", 0.0),
              patch.object(downloader, "monotonic", side_effect=lambda: clock.now),
              patch.object(downloader.time, "sleep", side_effect=wait),
              patch.object(downloader.YandexRequest, "_request_wrapper", side_effect=request)):
            for operation in ("tracks", "download-info", "search"):
                downloader._YandexDirectRequest()._request_wrapper(
                    "GET", f"https://api.music.yandex.net/{operation}",
                )
        self.assertEqual(starts, [10, 12, 14])

    async def test_yandex_direct_is_opt_in_and_rejects_preview_and_wrong_duration(self):
        def download(path, **options):
            Path(path).write_bytes(b"fixture")

        full = SimpleNamespace(codec="mp3", preview=False, bitrate_in_kbps=192, download=Mock(side_effect=download))
        preview = SimpleNamespace(codec="mp3", preview=True, bitrate_in_kbps=320, download=Mock())
        candidate = SimpleNamespace(id=101, available=True, duration_ms=180000,
                                    get_download_info=Mock(return_value=[preview, full]))
        client = MagicMock()
        client.tracks.return_value = [candidate]
        track = {"source_id": "101", "artist": "Artist", "title": "Song", "duration_ms": 180000}
        with (patch.dict(os.environ, {"YANDEX_DIRECT_ENABLED": "0", "YANDEX_MUSIC_TOKEN": "fixture"}),
              patch.object(downloader, "Client", return_value=client) as factory,
              patch.object(downloader.subprocess, "run") as probe,
              patch.object(downloader, "validate_audio", return_value=None)):
            self.assertIsNone(await downloader.search_yandex_direct(track, uploads_dir=self.path))
            factory.assert_not_called()
            os.environ["YANDEX_DIRECT_ENABLED"] = "1"
            for seconds in (30, 180):
                probe.return_value = SimpleNamespace(stdout=json.dumps({
                    "streams": [{"codec_name": "mp3"}], "format": {"duration": seconds},
                }))
                result = await downloader.search_yandex_direct(track, uploads_dir=self.path)
                self.assertEqual(bool(result), seconds == 180)
            self.assertEqual(result["source_provider"], "yandex_direct")
            self.assertTrue(Path(result["path"]).is_file())
            preview.download.assert_not_called()
            client.search.assert_not_called()
            candidate.title = "Song"
            candidate.artists = [SimpleNamespace(name="Artist")]
            client.search.return_value = SimpleNamespace(tracks=SimpleNamespace(results=[candidate]))
            self.assertEqual((await downloader.search_yandex_direct(
                dict(track, source_id=None), uploads_dir=self.path,
            ))["track_id"], "101")
            client.search.assert_called_once_with("Artist Song", type_="track", timeout=15)

    async def test_yandex_direct_reserve_runs_last_and_persists_provider(self):
        import bot as telegram

        source_id = "101"
        await database.save_yandex_metadata(
            [{"source_id": source_id, "recording": (source_id, "Song", 180000, "[]", None),
              "releases": []}], None,
        )
        task = {"source_id": source_id, "artist": "Artist", "title": "Song", "original_duration": 180,
                "duration_ms": 180000, "user_id": self.admin, "pending_playlist_id": None,
                "pending_position": 0, "liked_after": None, "reserved": 1,
                "progress": telegram.ImportProgress(1, 1, "Test", 1, yandex=True)}
        audio = self.path / "direct.mp3"
        audio.write_bytes(b"fixture")
        providers = []

        async def lookup(track, *, reward_for, **options):
            provider = next(name for name in ("fkcensor", "soundcloud", "hitmo", "yandex_direct")
                            if options.get(f"{name}_only"))
            providers.append(provider)
            if provider != "yandex_direct":
                return None
            approved = await database.approve_reviewed_yandex_import(
                track, replacement=(str(audio), "https://music.yandex.ru/track/101", 192, 180),
                reward_for=reward_for,
            )
            return "approved_with_yandex_direct", approved[1]

        with (patch.dict(os.environ, {"YANDEX_DIRECT_ENABLED": "1", "YANDEX_IMPORT_HITMO_RESERVE": "1"}),
              patch.object(review_yandex_import, "search_replacement", side_effect=lookup)):
            await telegram.process_yandex_import(task, AsyncMock())
        self.assertEqual(providers, ["fkcensor", "soundcloud", "hitmo", "yandex_direct"])
        self.assertEqual(task["progress"].yandex_direct_downloads, 1)
        self.assertEqual((await database.find_yandex_track(source_id))["source_provider"], "yandex_direct")

    def test_hitmo_retains_metadata_timeout_after_audio_mismatch(self):
        match = review_yandex_import.ArtistImportMatch("Artist", "Song", 180000, confirmed_only=True)

        def candidates(_session, _artist, _title, state, *_args, **_kwargs):
            yield "https://ru.hitmox.net/song/1", "<title>Artist - Song</title>"
            state["temporary_issue"] = "timeout"

        with (patch.object(hitmo_parser, "_iter_matches", side_effect=candidates),
              patch.object(hitmo_parser, "_download_candidate", return_value=(True, None)),
              patch.object(hitmo_parser, "validate_audio", return_value="duration_difference")):
            result = hitmo_parser._sync_download_from_hitmo(
                "Artist", "Song", self.path, candidate_match=match)
        self.assertEqual(result, (None, "timeout", None))

    def test_hitmo_body_allows_slow_transfer_up_to_ninety_seconds(self):
        for last_chunk_at, outcome in ((90, (True, None)), (91, (False, "timeout"))):
            with self.subTest(last_chunk_at=last_chunk_at):
                clock = SimpleNamespace(now=0)
                destination = self.path / "candidate.mp3"
                response = MagicMock()
                response.headers = {}

                def chunks(*, chunk_size):
                    for at in (20, 36, last_chunk_at):
                        clock.now = at
                        yield b"x" * 20_000

                response.iter_content.side_effect = chunks
                stream = MagicMock()
                stream.__enter__.return_value = response
                with (patch.object(hitmo_parser, "_mp3_from_page", return_value="https://example.com/1.mp3"),
                      patch.object(hitmo_parser, "_open_mp3", return_value=stream),
                      patch.object(hitmo_parser, "time", SimpleNamespace(monotonic=lambda: clock.now))):
                    self.assertEqual(hitmo_parser._download_candidate(
                        None, "https://example.com/song/1", "", destination, 0,
                        embed_provider_cover=False, bounded=True), outcome)
                self.assertEqual(destination.exists(), outcome[0])

    def test_matching_tolerates_initials_and_single_letter_quotes(self):
        matcher = review_yandex_import.ArtistImportMatch
        self.assertTrue(matcher("N.W.A", "Fuck Tha Police (Remastered 2000)", 343000)
                        .matches("Fuck Tha Police (Remastered 2000)", "N.W.A."))
        self.assertTrue(matcher("Coolio, LV, L.V.", "Gangsta's Paradise", 241000)
                        .matches("Gangsta's Paradise", "Coolio, L.V."))
        match = matcher("Snoop Dogg, Dr. Dre", "Nuthin' But A 'G' Thang", 238000)
        self.assertTrue(match.matches('Nuthin\' But A "G" Thang', "Dr. Dre, Snoop Dogg"))
        self.assertEqual(match.mismatch('Nuthin\' But A "G" Thang (Live)', "Dr. Dre, Snoop Dogg"),
                         "version_label_conflict")
        self.assertEqual(match.mismatch('Nuthin\' But A "G" Thang', "Snoop Dogg"), "missing_artists")

    def test_hitmo_planet_rock_distinguishes_lp_from_original_vocal(self):
        matcher = review_yandex_import.ArtistImportMatch
        artists = "Afrika Bambaataa, Soul Sonic Force"
        credits = ("Afrika Bambaataa, Afrika Bambaataa & The Soul Sonic Force, "
                   "Afrika Bambaataa & The Soulsonic Force, The Soulsonic Force")
        requested = matcher(artists, "Planet Rock (LP Version)", 180000)
        vocal = f"{credits} - Don't Stop...Planet Rock (Original Vocal Version)"
        self.assertIsNone(hitmo_parser._headline_mismatch(
            f"{credits} - Don't Stop...Planet Rock (LP Version)", requested))
        self.assertEqual(hitmo_parser._headline_mismatch(vocal, requested), "version_label_conflict")
        base = matcher(artists, "Planet Rock", 180000, accept_original_vocal=True)
        self.assertIsNone(hitmo_parser._headline_mismatch(vocal, base))
        self.assertFalse(base.matches("Afrika Bambaataa, Soul Sonic Force, Guest - Planet Rock"))

    def test_yandex_playlist_matches_main_artist_and_cosmetic_versions(self):
        matcher = review_yandex_import.ArtistImportMatch
        examples = (
            ("Run the Jewels, El-P, Killer Mike, BOOTS", "2100", "Run The Jewels - 2100 (feat. BOOTS)"),
            ("Gucci Mane, Young Jeezy, BOO", "Icy", "Gucci Mane - Icy"),
            ("Eric B., Marley Marl", "Paid In Full", "Eric B. & Rakim - Paid In Full"),
            ("Ghostface Killah, Jadakiss, GhostFace", "Run", "Ghostface Killah - Run"),
            ("Kid Cudi, MGMT, Ratatat", "Pursuit Of Happiness (nightmare) (clean)",
             "Kid Cudi, MGMT, Ratatat - Pursuit Of Happiness (nightmare)"),
            ("Artist", "Song (Radio Version)", "Artist - Song (Remastered 2019) (explicit)"),
        )
        for artist, title, observed in examples:
            with self.subTest(title=title):
                self.assertIsNone(hitmo_parser._headline_mismatch(
                    observed, matcher(artist, title, 180000, playlist_metadata=True),
                ))
        match = matcher("Gucci Mane, Young Jeezy", "Icy", 180000, playlist_metadata=True)
        self.assertFalse(match.matches("Young Jeezy - Icy"))
        self.assertFalse(match.matches("Gucci Mane - Icy (Live)"))

    def test_hitmo_log_titles_and_artist_credits(self):
        match = review_yandex_import.ArtistImportMatch
        cases = (
            ("Cam'Ron, Juelz Santana", "Oh Boy", "Camron feat. Juelz Santana - Oh Boy"),
            ("Cam’Ron, Juelz Santana", "Oh Boy", "Juelz Santana, Cam'Ron - Oh Boy (Album Version (Explicit))"),
            ("DJ Shadow, Run The Jewels", "Nobody Speak (из фильма «Тихоокеанский рубеж 2»)",
             "DJ Shadow feat. Run The Jewels - Nobody Speak"),
            ("DJ Shadow, Run The Jewels", "Nobody Speak (OST) (саундтрек)",
             "DJ Shadow, Run The Jewels - Nobody Speak"),
            ("Ghostface Killah, GhostFace, Jadakiss", "Run", "Ghostface Killah, Jadakiss - Run"),
        )
        for artists, title, headline in cases:
            with self.subTest(title=title):
                self.assertIsNone(hitmo_parser._headline_mismatch(headline, match(artists, title, 180000)))
        self.assertFalse(match("Ghostface Killah, Jadakiss", "Run", 180000).matches("Ghostface Killah - Run"))
        self.assertFalse(match("DJ Shadow, Run The Jewels", "Nobody Speak (Live)", 180000)
                         .matches("DJ Shadow, Run The Jewels - Nobody Speak"))

    async def test_hitmo_fallback_bypasses_both_old_negative_cache_buckets(self):
        match = review_yandex_import.ArtistImportMatch(
            "Artist", "Song", 180000, confirmed_only=True, allow_version_fallback=True,
        )
        artist = database.norm_key(database.normalize_artist(match.artist))
        title = database.norm_key(match.title)
        for source in ("hitmo", "hitmo_version_fallback"):
            await database.add_to_negative_cache(artist, title, source)
        with patch.object(downloader, "download_from_hitmo", AsyncMock(return_value=(None, "not_found", None))) as hitmo:
            self.assertEqual(await downloader.download_hitmo_for_import(
                match.artist, match.title, self.path, 180), (None, "negative_cache_hit", None))
            hitmo.assert_not_awaited()
            self.assertEqual(await downloader.download_hitmo_for_import(
                match.artist, match.title, self.path, 180, candidate_match=match), (None, "not_found", None))
            hitmo.assert_awaited_once()

    async def test_hitmo_metadata_conflicts_do_not_enter_negative_cache(self):
        host = "https://ru.hitmox.net"
        url = f"{host}/song/100"
        for title, headline, reason in (
            ("Song (Live)", "Artist - Song", "version_label_conflict"),
            ("Song", "Artist, Guest - Song", "extra_artists"),
        ):
            with self.subTest(reason=reason):
                def get(_session, request_url):
                    return SimpleNamespace(status_code=200, url=request_url, text=f"<h1>{headline}</h1>"), None

                match = review_yandex_import.ArtistImportMatch("Artist", title, 180000, confirmed_only=True)
                with (patch.object(hitmo_parser, "_alive_hosts", return_value=[host]),
                      patch.object(hitmo_parser, "build_search_queries", return_value=["fixture"]),
                      patch.object(hitmo_parser, "_extract_candidates", return_value={url: ""}),
                      patch.object(hitmo_parser, "_get", side_effect=get),
                      patch.object(hitmo_parser.time, "sleep"),
                      patch.object(hitmo_parser, "_download_candidate") as transfer):
                    result = await downloader.download_hitmo_for_import(
                        "Artist", title, self.path, 180, candidate_match=match,
                    )
                self.assertEqual(result, (None, reason, None))
                transfer.assert_not_called()
                self.assertFalse(await database.is_in_negative_cache(
                    database.norm_key(database.normalize_artist("Artist")), database.norm_key(title), "hitmo",
                ))

    async def test_yandex_fallback_review_rechecks_cached_hitmo_misses(self):
        from backend import import_runtime

        track = {"source_id": "100", "artist": "Artist", "title": "Song", "duration_ms": 180000,
                 "source_url": None, "allow_version_fallback": True}
        key = import_runtime.cache_key("search", "100", "Artist", "Song", 180000, None,
                                       False, True, False, "playlist_metadata_v2", "version_fallback")
        for reason in ("not_found", "deferred:hitmo_not_found", "deferred:negative_cache_hit"):
            import_runtime.catalog_state().write(key, reason, 120)
            with patch.object(review_yandex_import, "search_replacement",
                              AsyncMock(return_value="base_version_available")) as search:
                self.assertEqual(await review_yandex_import.search_once(track, apply=False),
                                 "base_version_available")
                search.assert_awaited_once()

    def test_hitmo_keeps_wrong_version_after_three_duration_failures(self):
        match = review_yandex_import.ArtistImportMatch(
            "Artist", "Song (Live)", 180000, confirmed_only=True, allow_version_fallback=True,
        )
        host = "https://ru.hitmox.net"

        def candidates(_session, _artist, _title, state, *_args, **_kwargs):
            state["base_version_url"] = f"{host}/song/2772"
            for number in (1, 2, 3):
                yield f"{host}/song/{number}", "<title>Artist - Song (Live)</title>"

        with (patch.object(hitmo_parser, "_iter_matches", side_effect=candidates),
              patch.object(hitmo_parser, "_download_candidate", return_value=(True, None)) as transfer,
              patch.object(hitmo_parser, "validate_audio", return_value="duration_difference")):
            result = hitmo_parser._sync_download_from_hitmo("Artist", match.title, self.path, candidate_match=match)
        self.assertEqual(result, (None, "wrong_version", None))
        self.assertEqual(transfer.call_count, 3)

    def test_soundcloud_drm_does_not_defer_the_provider(self):
        match = review_yandex_import.ArtistImportMatch("Artist", "Song", 180000, confirmed_only=True)
        urls = ["https://soundcloud.com/artist/first", "https://soundcloud.com/artist/second"]
        with (patch.object(downloader, "_iter_matches", return_value=iter(urls)),
              patch.object(downloader, "inspect_soundcloud_metadata", return_value="match"),
              patch.object(downloader, "_sc_in_cooldown", return_value=False),
              patch.object(downloader, "_download_candidate",
                           side_effect=downloader.SoundCloudCandidateUnavailable("drm")) as transfer):
            result = downloader._sync_download("Artist", "Song", "fixture", 180,
                                               uploads_dir=self.path, candidate_match=match)
        self.assertEqual(result, (None, "not_found", None))
        self.assertEqual(transfer.call_count, 2)

    def test_soundcloud_version_fallback_validates_native_duration(self):
        match = review_yandex_import.ArtistImportMatch(
            "Artist", "Song", 180000, confirmed_only=True, use_provider_duration=True,
        )
        url = "https://soundcloud.com/artist/song"
        audio = self.path / "download.mp3"
        audio.write_bytes(b"fixture")

        def inspect(_url, _match, *, details):
            details["source_duration"] = 225
            return "match"

        with (patch.object(downloader, "_iter_matches", return_value=iter([url])),
              patch.object(downloader, "inspect_soundcloud_metadata", side_effect=inspect),
              patch.object(downloader, "_sc_in_cooldown", return_value=False),
              patch.object(downloader, "_download_candidate", return_value=str(audio)),
              patch.object(downloader, "mp3_length", return_value=225),
              patch.object(downloader, "validate_audio", return_value=None) as validate):
            path, issue, selected = downloader._sync_download(
                "Artist", "Song", "fixture", 180, uploads_dir=self.path, candidate_match=match,
            )
        self.assertTrue(Path(path).is_file())
        self.assertEqual((issue, selected, match.confirmed), (None, url, True))
        validate.assert_called_once_with(audio, 225000)

    def test_hitmo_invalid_audio_does_not_stop_other_candidates(self):
        match = review_yandex_import.ArtistImportMatch("Artist", "Song", 180000, confirmed_only=True)
        first = "https://ru.hitmox.net/song/1"
        second = "https://ru.hitmox.net/song/2"
        candidates = [(url, "<title>Artist - Song</title>") for url in (first, second)]

        def download(_session, _url, _page, destination, *_args, **_kwargs):
            destination.write_bytes(b"fixture")
            return True, None

        with (patch.object(hitmo_parser, "_iter_matches", return_value=iter(candidates)),
              patch.object(hitmo_parser, "_download_candidate", side_effect=download) as transfer,
              patch.object(hitmo_parser, "validate_audio", side_effect=["duration_difference", None]),
              patch.object(hitmo_parser, "mp3_length", return_value=180)):
            path, issue, selected = hitmo_parser._sync_download_from_hitmo(
                "Artist", "Song", self.path, candidate_match=match)
        self.assertEqual((issue, selected, transfer.call_count), (None, second, 2))
        self.assertTrue(Path(path).is_file())

    def plan(self, source, name="", artist_id="11"):
        with patch.object(artist_import, "get_yandex_client", return_value=source):
            return artist_import.read_plan(artist_id, name)

    def batch(self):
        first = source_track(101, "Первая", explicit=True)
        second = source_track(102, "Вторая", version="Live")
        extra = source_track(104, "Только в списке")
        extra.artists = [credit(22, "Гость"), credit()]
        source = ArtistSource([release(10, [[first, second]]), release(20, [[first]])], [first, second, extra])
        return source, artist_import.enqueue_plan(self.plan(source))

    def create_audio(self, item, data=b"audio", source="SoundCloud"):
        path = artist_import.staged_path(item["id"])
        path.write_bytes(data)
        return artist_import.AudioCandidate(str(path), source, None, 320, 180)

    def collaboration_sources(self):
        first = credit(11, "Miyagi")
        second = credit(22, "SALUKI")
        track = source_track(101, "Лагерная", duration=169_000)
        track.artists = [first, second]
        return (ArtistSource([release(10, [[track]])], [track], first),
                ArtistSource([release(20, [[track]])], [track], second))

    async def add_library_track(self, artist, title="Лагерная", duration=174, source_url=None):
        file_path = self.path / f"local-{artist}.mp3"
        file_path.write_bytes(f"existing {artist} {title}".encode())
        track = await database.upload_track(
            self.admin, title, artist, str(file_path), "soundcloud", bitrate=320, duration=duration,
            source_url=source_url,
        )
        await database.update_track_status(track["id"], "approved", self.admin)
        return track

    async def test_artist_auto_review_replaces_in_place_and_keeps_likes_and_positions(self):
        track = source_track(101, "Песня", explicit=True, duration=180_000)
        source = ArtistSource([release(10, [[track]])], [track])
        old = await self.add_library_track("Miyagi", "Песня", duration=157)
        user = await database.get_user(100)
        playlist = await database.create_user_playlist(user["id"], "Плейлист")
        await database.add_track_to_playlist(playlist["id"], old["id"], 19)
        await database.add_import_like(user["id"], old["id"], [])

        async def soundcloud(song, *, uploads_dir, candidate_match, **kwargs):
            self.assertTrue(candidate_match.matches("Miyagi — Песня"))
            self.assertFalse(candidate_match.matches("Miyagi — Песня (Radio Edit)"))
            candidate_match.confirmed = True
            path = uploads_dir / "sc.mp3"
            path.write_bytes(b"new audio")
            return str(path), None, "https://soundcloud.com/artist/song"

        batch = artist_import.enqueue_plan(self.plan(source), auto_review=True)
        item = await artist_import.claim()
        with patch.object(artist_import, "ADMIN_ID", 42), \
                patch.object(artist_import, "download_track_smart", side_effect=soundcloud), \
                patch.object(artist_import, "MP3", return_value=SimpleNamespace(
                    info=SimpleNamespace(length=183, bitrate=320_000))), \
                patch.object(artist_import, "fix_audio_tags"):
            await artist_import.search_audio(item)
        published = await artist_import.get_item(item["id"])
        self.assertTrue(published["auto_approved"])
        self.assertEqual(published["track_id"], old["id"])
        self.assertEqual((await artist_import.status(batch))[0]["auto_approved"], 1)
        album = await database.get_artist_album("Miyagi", "10")
        self.assertEqual((album["tracks"][0]["id"], album["tracks"][0]["quality_status"]), (old["id"], "Verified+"))
        self.assertEqual(await database.get_user_liked_track_ids(user["id"]), [old["id"]])
        async with database.get_db() as conn, conn.execute(
            "SELECT position FROM playlist_tracks WHERE playlist_id = ? AND track_id = ?",
            (playlist["id"], old["id"]),
        ) as cursor:
            self.assertEqual((await cursor.fetchone())[0], 19)
        self.assertFalse(Path(old["file_path"]).exists())
        self.assertTrue(await complaints.submit(old["id"], user, "tester", "censored", "https://example.com/original"))

    async def test_long_soundcloud_difference_keeps_two_candidates_for_manual_choice(self):
        track = source_track(101, "Песня", version="Radio Edit", duration=180_000)
        source = ArtistSource([release(10, [[track]])], [track])
        artist_import.enqueue_plan(self.plan(source), auto_review=True)
        item = await artist_import.claim()

        async def soundcloud(song, *, uploads_dir, candidate_match, **kwargs):
            self.assertFalse(candidate_match.matches("Miyagi — Песня"))
            self.assertTrue(candidate_match.matches("Miyagi — Песня - Radio Edit"))
            candidate_match.confirmed = True
            path = uploads_dir / "sc.mp3"
            path.write_bytes(b"soundcloud")
            return str(path), None, "https://soundcloud.com/artist/song"

        async def hitmo(artist, title, folder, *args, **kwargs):
            path = folder / "hitmo.mp3"
            path.write_bytes(b"hitmo")
            return str(path), None, "https://hitmo.example/song"

        def audio(path):
            length = 149.999 if path.read_bytes() == b"soundcloud" else 180
            return SimpleNamespace(info=SimpleNamespace(length=length, bitrate=256_000))

        with patch.object(artist_import, "download_track_smart", side_effect=soundcloud), \
                patch.object(artist_import, "download_from_hitmo", side_effect=hitmo) as alternate, \
                patch.object(artist_import, "MP3", side_effect=audio), patch.object(artist_import, "fix_audio_tags"):
            await artist_import.search_audio(item)
        found = await artist_import.get_item(item["id"])
        self.assertEqual((found["state"], found["audio_duration_ms"]), ("found", 149999))
        alternate.assert_awaited_once()
        alternative = await artist_import.get_alternative(item["id"])
        self.assertEqual(alternative["duration_ms"], 180000)
        message = SimpleNamespace(answer_audio=AsyncMock())
        await artist_import_bot.review_card(message, found)
        self.assertEqual(message.answer_audio.await_count, 2)
        markup = message.answer_audio.await_args.kwargs["reply_markup"]
        actions = {button.callback_data.split(":")[1] for row in markup.inline_keyboard for button in row}
        self.assertTrue({"approve", "approve_hitmo", "manual", "reject"} <= actions)
        self.assertNotIn("hitmo", actions)
        chosen = await artist_import.review(item["id"], item["attempt"], True, self.admin, use_hitmo=True)
        self.assertEqual(Path(chosen["file_path"]).read_bytes(), b"hitmo")
        self.assertFalse(Path(found["file_path"]).exists())
        self.assertIsNone(await artist_import.get_alternative(item["id"]))

    async def test_artist_review_tolerances_and_unconfirmed_metadata(self):
        tracks = [source_track(i, f"Песня {i}", explicit=i in {102, 106, 108},
                               version="Live" if i in {107, 108} else None)
                  for i in range(101, 109)]
        source = ArtistSource([release(10, [tracks])], tracks)
        artist_import.enqueue_plan(self.plan(source), auto_review=True)
        for length, confirmed, expected in (
            (173, True, "approved"),
            (187, False, "approved"),
            (187.001, True, "found"),
            (172.999, True, "found"),
            (180, False, "approved"),
            (180, False, "approved"),
            (180, False, "found"),
            (180, False, "found"),
        ):
            item = await artist_import.claim()

            async def soundcloud(song, *, uploads_dir, candidate_match, **kwargs):
                candidate_match.confirmed = confirmed
                path = uploads_dir / "sc.mp3"
                path.write_bytes(song["title"].encode())
                return str(path), None, "https://soundcloud.com/artist/song"

            with patch.object(artist_import, "ADMIN_ID", 42), \
                    patch.object(artist_import, "download_track_smart", side_effect=soundcloud), \
                    patch.object(artist_import, "download_from_hitmo", new_callable=AsyncMock) as alternate, \
                    patch.object(artist_import, "MP3", return_value=SimpleNamespace(
                        info=SimpleNamespace(length=length, bitrate=320_000))), \
                    patch.object(artist_import, "fix_audio_tags"):
                await artist_import.search_audio(item)
            self.assertEqual((await artist_import.get_item(item["id"]))["state"], expected)
            alternate.assert_not_awaited()

    async def test_refilter_previews_saved_files_and_requires_confirmation(self):
        tracks = [
            source_track(101, "Обычная"),
            source_track(102, "С предупреждением", explicit=True),
            source_track(103, "Другая версия", version="Live"),
            source_track(104, "За границей"),
            source_track(105, "Запикано", explicit=True),
            source_track(106, "Слишком короткая"),
        ]
        source = ArtistSource([release(10, [tracks])], tracks)
        batch_id = artist_import.enqueue_plan(self.plan(source), auto_review=True)
        candidates = []
        for offset in (-7000, 7000, 4000, 7001, 4000, -7001):
            item = await artist_import.claim()
            path = artist_import.staged_path(item["id"])
            path.write_bytes(item["title"].encode())
            candidate = artist_import.AudioCandidate(
                str(path), "SoundCloud", f"https://soundcloud.com/artist/{item['source_id']}",
                192, 180, 180_000 + offset,
            )
            await artist_import.save_search_result(item, candidate, "duration_difference")
            candidates.append((item, path))

        with patch.object(artist_import, "check_soundcloud_metadata", return_value=False) as check, \
                patch.object(artist_import.asyncio, "sleep", new_callable=AsyncMock), \
                patch.object(artist_import, "download_track_smart", new_callable=AsyncMock) as download:
            ready, total, unavailable = await artist_import.preview_refilter(batch_id)
        self.assertEqual((total, unavailable, len(ready)), (4, 0, 3))
        self.assertEqual([pair[0] for pair in ready], [candidates[i][0]["id"] for i in (0, 1, 4)])
        check.assert_called_once()
        download.assert_not_awaited()
        self.assertTrue(all(path.is_file() for _, path in candidates))
        self.assertEqual((await artist_import.status(batch_id))[1], {"found": 6})

        from backend import moderation_menu
        message = SimpleNamespace(chat=SimpleNamespace(id=42), text="Партия", edit_text=AsyncMock())
        with (patch.dict(moderation_menu._panels, clear=True), patch.dict(artist_import_bot.REFILTER_DRAFT, clear=True),
              patch.object(artist_import, "preview_refilter", new_callable=AsyncMock,
                           return_value=(ready, total, unavailable))):
            await artist_import_bot.refilter_action(message, 42, "refilter", str(batch_id))
            confirm = message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertEqual(confirm.text, "Одобрить (3)")
            self.assertEqual((await artist_import.status(batch_id))[1], {"found": 6})

            stale = candidates[1][0]
            await artist_import.review(stale["id"], stale["attempt"], False, self.admin)
            await artist_import_bot.refilter_action(message, 42, "refilter_apply", confirm.callback_data.rsplit(":", 1)[-1])
            self.assertIn("Одобрено по новым правилам: 2 из 3.", message.edit_text.await_args.args[0])

        batch, counts = await artist_import.status(batch_id)
        self.assertEqual(counts, {"approved": 2, "found": 3, "rejected": 1})
        self.assertEqual(batch["auto_approved"], 2)
        item, path = candidates[0]
        self.assertEqual((await artist_import.get_item(item["id"]))["state"], "approved")
        self.assertTrue(path.is_file())

    async def test_regular_moderation_replaces_prompt_and_sends_next_card_in_chat(self):
        import bot as telegram
        from backend import moderation_menu

        chat = SimpleNamespace(id=42, type="private")
        admin = SimpleNamespace(id=42)
        prompt = SimpleNamespace(delete=AsyncMock(), text=None)
        progress = SimpleNamespace(delete=AsyncMock())
        old_panel = SimpleNamespace(edit_text=AsyncMock())
        card = SimpleNamespace(chat=chat, answer=AsyncMock(return_value=prompt), delete=AsyncMock())
        review = SimpleNamespace(chat=chat, answer=AsyncMock(), delete=AsyncMock())
        audio = SimpleNamespace(file_name="unlabelled.mp3", file_unique_id="test")
        message = SimpleNamespace(chat=chat, from_user=admin, document=audio, reply_to_message=prompt,
                                  answer=AsyncMock(return_value=progress), answer_audio=AsyncMock(return_value=review),
                                  message_id=1)
        current = {"id": 41, "status": "pending", "title": "Song", "artist": "Artist", "file_path": "",
                   "bitrate": 192, "duration": 180, "uploaded_by": self.admin, "original_duration": 180}
        following = dict(current, id=42, title="Next song")

        async def download(_media, *, destination):
            destination.write_bytes(b"fixture")

        async def replace(_track_id, path, bitrate, duration, *, message_key):
            current.update(file_path=path, bitrate=bitrate, duration=duration)

        with (patch.object(telegram, "ADMIN_ID", 42),
              patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.dict(telegram.waiting_for_replacement, clear=True),
              patch.dict(telegram.replacement_prompts, clear=True),
              patch.dict(moderation_menu._panels, {42: old_panel}, clear=True),
              patch.object(telegram, "_ensure_user", AsyncMock(return_value={"id": self.admin})),
              patch.object(telegram, "get_track_by_id", AsyncMock(return_value=current)),
              patch.object(telegram, "get_pending_tracks", AsyncMock(return_value=[following])),
              patch.object(telegram, "replace_track_file", side_effect=replace),
              patch.object(telegram, "update_track_status", AsyncMock(return_value=41)) as approve,
              patch.object(telegram, "get_audio_info", return_value=(192, 180)),
              patch.object(telegram, "update_track_metadata", AsyncMock()),
              patch.object(telegram, "create_preview_audio", AsyncMock(return_value=None)),
              patch.object(telegram.bot, "download", side_effect=download),
              patch.object(telegram, "MUTAGEN_AVAILABLE", False)):
            await telegram.process_moderation(SimpleNamespace(
                message=card, from_user=admin, data="mod_manual_41", answer=AsyncMock(),
            ))
            await telegram.handle_document(message)
            prompt.delete.assert_awaited_once()
            progress.delete.assert_awaited_once()
            self.assertEqual(message.answer_audio.await_args.kwargs["title"], "Song")
            await telegram.process_moderation(SimpleNamespace(
                message=review, from_user=admin, data="mod_approve_41", answer=AsyncMock(),
            ))
            approve.assert_awaited_once_with(41, "approved", self.admin, rare_upload=False)
            review.delete.assert_awaited_once()
            self.assertIn("Next song", review.answer.await_args.args[0])
            old_panel.edit_text.assert_not_awaited()

    async def test_moderation_opens_fresh_panel_and_advances_through_pending_audio(self):
        import bot as telegram
        from aiogram.types import ForceReply, Message
        from backend import moderation_menu

        tracks = [source_track(i, f"Песня {i}") for i in range(101, 104)]
        batch = artist_import.enqueue_plan(self.plan(ArtistSource([release(10, [tracks])], tracks)))
        items = []
        for track in tracks:
            item = await artist_import.claim()
            await artist_import.save_search_result(item, self.create_audio(item, track.title.encode()))
            items.append(item)

        chat = SimpleNamespace(id=42, type="private")
        admin = SimpleNamespace(id=42)
        command = SimpleNamespace(chat=chat, from_user=admin, text="/moderate", answer=AsyncMock())
        def telegram_message(*, text, audio=None):
            return MagicMock(spec=Message, chat=chat, text=text, audio=audio, edit_text=AsyncMock(),
                             edit_reply_markup=AsyncMock(), answer_audio=AsyncMock(),
                             answer=AsyncMock(), delete=AsyncMock())

        panels = [telegram_message(text="Модерация") for _ in range(2)]
        command.answer.side_effect = panels
        cards = [telegram_message(text=None, audio=True) for _ in items]
        panels[1].answer_audio.return_value = cards[0]
        cards[0].answer_audio.return_value = cards[1]
        cards[1].answer_audio.return_value = cards[2]

        async def click(message, data):
            callback = SimpleNamespace(message=message, from_user=admin, data=f"yaimp:{data}", answer=AsyncMock())
            await artist_import_bot.action_import(callback)

        with (patch.object(telegram, "ADMIN_ID", 42), patch.object(artist_import_bot, "ADMIN_ID", 42),
              patch.dict(moderation_menu._panels, clear=True)):
            await telegram.cmd_moderate(command)
            await telegram.cmd_moderate(command)
            self.assertEqual(command.answer.await_count, 2)
            panels[0].edit_text.assert_not_awaited()
            await click(panels[1], "list")
            await click(panels[1], f"status:{batch}")
            await click(panels[1], f"found:{batch}:0")
            self.assertEqual(panels[1].edit_text.await_count, 2)
            panels[1].answer_audio.assert_awaited_once()

            first_id, revision = items[0]["id"], items[0]["attempt"]
            await click(cards[0], f"manual:{first_id}:{revision}")
            prompt = cards[0].answer.await_args
            self.assertIn(f'https://music.yandex.ru/track/{items[0]["source_id"]}', prompt.args[0])
            self.assertTrue(prompt.args[0].endswith(f"\nЗаявка FM #{first_id}.{revision}"))
            self.assertIsInstance(prompt.kwargs["reply_markup"], ForceReply)

            await click(cards[0], f"approve:{items[0]['id']}:{items[0]['attempt']}")
            self.assertIn("Трек опубликован.", panels[1].edit_text.await_args.args[0])
            self.assertEqual(cards[0].answer_audio.await_args.kwargs["title"], tracks[1].title)
            await click(cards[1], f"reject:{items[1]['id']}:{items[1]['attempt']}")
            self.assertIn("Запись отклонена.", panels[1].edit_text.await_args.args[0])
            self.assertEqual(cards[1].answer_audio.await_args.kwargs["title"], tracks[2].title)
            cards[0].answer.assert_awaited_once()
            for message in [*panels, *cards[1:]]:
                message.answer.assert_not_awaited()
            for message in [*panels, *cards]:
                message.delete.assert_not_awaited()
        self.assertEqual((await artist_import.status(batch))[1], {"approved": 1, "rejected": 1, "found": 1})

    async def test_collection_modes_are_saved_and_mutually_exclusive(self):
        user = await database.get_user(87)
        self.assertEqual(user["play_next_collection"], 0)
        await database.update_user_settings(user["id"], loop_playlist=True)
        await database.update_user_settings(user["id"], play_next_collection=True)
        user = await database.get_user(87)
        self.assertEqual((user["loop_playlist"], user["play_next_collection"]), (0, 1))
        await database.update_user_settings(user["id"], loop_playlist=True)
        user = await database.get_user(87)
        self.assertEqual((user["loop_playlist"], user["play_next_collection"]), (1, 0))

    async def test_album_review_at_half_matches_uploaded_mp3s_and_keeps_them_pending(self):
        from zipfile import ZipFile
        from mutagen.id3 import ID3, TALB, TIT2, TPE1
        from backend import artist_album_review

        tracks = [
            source_track(101, "Моя игра", version="Acoustic Version", duration=180_000),
            source_track(102, "Чистый кайф", version="Acoustic Version", duration=179_000),
            source_track(103, "Третий", duration=180_000),
            source_track(104, "Четвёртый", duration=180_000),
        ]
        acoustic = release(10, [tracks])
        acoustic.title = "Акустика (Acoustic Version)"
        other = release(20, [[tracks[0], tracks[2], tracks[3]]])
        single = release(30, [[tracks[1]]], "single")
        batch = artist_import.enqueue_plan(self.plan(ArtistSource([acoustic, other, single], tracks)))
        items = {}
        for track in tracks:
            item = await artist_import.claim()
            items[item["source_id"]] = item
            if track.id in {103, 104}:
                await artist_import.save_search_result(item, self.create_audio(item, track.title.encode()))
                await artist_import.review(item["id"], item["attempt"], True, self.admin)
            else:
                await artist_import.save_search_result(item, None, "not_found")

        albums = await artist_album_review.flagged_albums(batch)
        self.assertEqual([(row["album_id"], row["pending"], row["total"]) for row in albums], [("10", 2, 4)])

        def make_mp3(stem, title, seconds=180, album_tag="Акустика"):
            file = self.path / stem
            frame = b"\xff\xfb\x90\x00" + bytes(413)
            file.write_bytes(frame * round(seconds * 44100 / 1152))
            tags = ID3()
            for tag, text in ((TIT2, title), (TPE1, "Miyagi"), (TALB, album_tag)):
                tags.add(tag(encoding=3, text=text))
            tags.save(file)
            return file

        first = make_mp3("first.mp3", "Моя игра Acoustic Version")
        wrong = make_mp3("wrong.mp3", "Чистый кайф (Live)")
        wrong_album = make_mp3("wrong-album.mp3", "Чистый кайф", seconds=179, album_tag="Акустика (Live)")
        short_audio = make_mp3("short.mp3", "Чистый кайф", seconds=30)
        already_approved = make_mp3("done.mp3", "Третий")
        archive = self.path / "upload"
        with ZipFile(archive, "w") as output:
            for file in (first, wrong, wrong_album, short_audio, already_approved):
                output.write(file, f"album/{file.name}")

        result = await artist_album_review.attach_files(archive, "album.zip", batch, "10")
        self.assertEqual(result.attached, ["Моя игра (Acoustic Version)"])
        self.assertEqual(result.ignored, ["done.mp3"])
        self.assertEqual([filename for filename, _ in result.uncertain], ["wrong.mp3", "wrong-album.mp3", "short.mp3"])
        self.assertEqual((await artist_import.status(batch))[1], {"approved": 2, "found": 1, "missing": 1})
        attached = await artist_import.get_item(items["101"]["id"])
        self.assertEqual((attached["audio_source"], attached["attempt"]), ("Telegram", items["101"]["attempt"] + 1))
        self.assertTrue(Path(attached["file_path"]).is_file())

        # Multiple plausible files in the same archive stay out of the queue.
        second = make_mp3("second.mp3", "Чистый кайф", seconds=179)
        with ZipFile(archive, "w") as output:
            output.write(second, "second.mp3")
            output.write(second, "copy.mp3")
        result = await artist_album_review.attach_files(archive, "album.zip", batch, "10")
        self.assertEqual(result.attached, [])
        self.assertEqual(len(result.uncertain), 2)

        from backend import moderation_menu
        chat = SimpleNamespace(id=42, type="private")
        admin = SimpleNamespace(id=42)
        panel = SimpleNamespace(chat=chat, text="Партия", edit_text=AsyncMock(),
                                answer=AsyncMock(), answer_audio=AsyncMock())

        async def download(file, *, destination):
            destination.write_bytes(file.path.read_bytes())

        fake_bot = SimpleNamespace(id=123, download=AsyncMock(side_effect=download))
        with (patch.dict(moderation_menu._panels, clear=True),
              patch.dict(artist_import_bot.album_media_groups, clear=True),
              patch.object(artist_import_bot, "album_upload", None),
              patch.object(artist_import_bot, "ADMIN_ID", 42)):
            await artist_import_bot.dashboard(panel, batch)
            album_button = panel.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertIn("2/4", album_button.text)
            self.assertEqual(album_button.callback_data, f"yaimp:album:{batch}:10")

            await artist_import_bot.show_next_album_track(panel, batch, "10", 0, uploaded_only=True)
            card = panel.answer_audio.await_args.kwargs
            self.assertIn("MP3 от модератора", card["caption"])
            callbacks = [btn.callback_data for row in card["reply_markup"].inline_keyboard for btn in row]
            self.assertIn(f"yaimp:album_review:{batch}:10:{items['101']['id']}:1", callbacks)
            await artist_import_bot.show_next_album_track(panel, batch, "10", items["101"]["id"], uploaded_only=True)
            panel.answer_audio.assert_awaited_once()
            self.assertIn("больше нет загруженных MP3", panel.edit_text.await_args.args[0])

            await artist_import_bot.start_album_upload(panel, batch, "10")
            prompt = panel.answer.await_args.args[0]
            self.assertIn("https://music.yandex.ru/album/10", prompt)
            reply = SimpleNamespace(text=prompt, from_user=SimpleNamespace(id=fake_bot.id))
            for file, reply_to in ((second, reply), (already_approved, None)):
                document = SimpleNamespace(path=file, file_name=file.name, file_size=file.stat().st_size)
                message = SimpleNamespace(from_user=admin, chat=chat, audio=None, document=document,
                                          bot=fake_bot, reply_to_message=reply_to, media_group_id="test-group")
                self.assertTrue(artist_import_bot.is_album_upload(message))
                await artist_import_bot.handle_album_upload(message)

            summary = panel.edit_text.await_args.args[0]
            self.assertIn("Прикреплено на прослушивание: 1", summary)
            self.assertIn("Чистый кайф (Acoustic Version)", summary)
            self.assertIn("Пропущено уже обработанных или ранее загруженных: 1", summary)
            await artist_import_bot.finish_album_upload(panel, batch, "10")
            self.assertIsNone(artist_import_bot.album_upload)
            self.assertIn("с MP3 от модератора: 2", panel.edit_text.await_args.args[0])
            await artist_import_bot.show_next_album_track(panel, batch, "10", items["101"]["id"])
            self.assertEqual(panel.answer_audio.await_args.kwargs["title"], "Чистый кайф (Acoustic Version)")
        self.assertEqual((await artist_import.status(batch))[1], {"approved": 2, "found": 2})

        repeated = await artist_album_review.attach_files(second, second.name, batch, "10")
        self.assertEqual(repeated.ignored, ["second.mp3"])
        await artist_import_bot.publish_uploaded_album(panel, batch, "10", self.admin)
        self.assertIn("Прикреплено и опубликовано: 2 из 2", panel.edit_text.await_args.args[0])
        self.assertEqual((await artist_import.status(batch))[1], {"approved": 4})
        await artist_import_bot.publish_uploaded_album(panel, batch, "10", self.admin)
        self.assertIn("Нет загруженных MP3", panel.edit_text.await_args.args[0])

    async def test_artist_review_reuses_legacy_copy_after_the_batch_was_created(self):
        user = await database.get_user(100)
        for number, artist in enumerate(("FRIENDLY THUG 52 NGG", "Баста"), 1):
            artist_id = 10 + number
            credited = credit(artist_id, artist)
            track = source_track(100 + number, "Песня", explicit=True, artist=credited)
            source = ArtistSource([release(20 + number, [[track]])], [track], artist=credited)
            artist_import.enqueue_plan(self.plan(source, name=artist, artist_id=str(artist_id)))
            item = await artist_import.claim()
            old = await self.add_library_track(artist, "Песня", duration=180)
            await database.add_import_like(user["id"], old["id"], [])
            await artist_import.save_search_result(item, self.create_audio(item, f"another encoding {number}".encode()))
            published = await artist_import.review(item["id"], item["attempt"], True, self.admin)
            self.assertTrue(published["reused"])
            self.assertEqual((await artist_import.get_item(item["id"]))["track_id"], old["id"])
            self.assertIn(old["id"], await database.get_user_liked_track_ids(user["id"]))

    async def test_duplicate_report_and_apply_on_database_backup(self):
        user = await database.get_user(100)
        playlist = await database.create_user_playlist(user["id"], "Порядок")
        pairs = []
        for artist in ("FRIENDLY THUG 52 NGG", "Баста"):
            duplicate = await self.add_library_track(artist, "Песня", duration=181)
            keep = await self.add_library_track(artist, "Песня (Explicit)", duration=180)
            pairs.append((duplicate["id"], keep["id"]))
            for suffix in ("Live", "Remix", "Acoustic", "Clean", "Clear"):
                await self.add_library_track(artist, f"Песня ({suffix}) (Explicit)", duration=180)
            await database.add_track_to_playlist(playlist["id"], duplicate["id"], 1 + len(pairs))
            await database.add_track_to_playlist(playlist["id"], keep["id"], 99)
            await database.add_import_like(user["id"], duplicate["id"], [])
            await database.add_import_like(user["id"], keep["id"], [duplicate["id"]])
            async with database.get_db() as conn:
                for track_id in (duplicate["id"], keep["id"]):
                    await conn.execute(
                        "INSERT INTO yandex_recordings (source_id, track_id) VALUES (?, ?)",
                        (str(track_id), track_id),
                    )
                    await conn.execute(
                        "INSERT INTO yandex_recording_releases (source_id, album_id, title) VALUES (?, ?, ?)",
                        (str(track_id), str(track_id), "Релиз"),
                    )
                await conn.commit()
        copy = self.path / "copy.db"
        with closing(sqlite3.connect(database.DB_PATH)) as original, closing(sqlite3.connect(copy)) as target:
            original.backup(target)
        output = io.StringIO()
        with redirect_stdout(output):
            track_duplicates.main(["--db", str(copy)])
        lines = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(lines[-1]["candidate_pairs"], 2)
        self.assertEqual([line["links_to_move"]["likes"] for line in lines[:-1]], [1, 1])

        args = ["--db", str(copy), "--apply"]
        for duplicate, keep in pairs:
            args.extend(("--pair", str(duplicate), str(keep)))
        with redirect_stdout(io.StringIO()):
            track_duplicates.main(args)
            track_duplicates.main(args)
        with closing(sqlite3.connect(copy)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tracks").fetchone()[0], 12)
            self.assertEqual(connection.execute(
                "SELECT track_id, position FROM playlist_tracks WHERE playlist_id = ? ORDER BY position",
                (playlist["id"],),
            ).fetchall(), [(keep, position) for position, (_, keep) in enumerate(pairs, 2)])
            self.assertEqual(connection.execute(
                "SELECT track_id, position FROM likes ORDER BY position",
            ).fetchall(), [(pairs[1][1], 0), (pairs[0][1], 2)])
            self.assertEqual(connection.execute("""
                SELECT r.track_id, COUNT(*) FROM yandex_recordings r
                JOIN yandex_recording_releases a USING (source_id)
                GROUP BY r.track_id ORDER BY r.track_id
            """).fetchall(), [(keep, 2) for _, keep in pairs])
        self.assertTrue(await database.get_track_by_id(pairs[0][0]))

    async def test_moderation_stats_keep_admin_queue_when_standard_queue_is_empty(self):
        _, batch = self.batch()
        async with database.get_db() as conn:
            await conn.execute("UPDATE artist_import_items SET state = 'found' WHERE batch_id = ? AND source_id = '101'", (batch,))
            await conn.execute("UPDATE artist_import_items SET state = 'missing' WHERE batch_id = ? AND source_id = '102'", (batch,))
            await conn.commit()
        _, counts = await artist_import.status(batch)
        stats = await database.get_admin_stats()
        self.assertEqual(stats["pending_tracks"], len(await database.get_pending_tracks()))
        self.assertEqual(stats["pending_tracks"], 0)
        self.assertEqual(stats["pending_artist_import_tracks"], counts["found"] + counts["missing"])
        self.assertEqual(stats["pending_artist_import_tracks"], 2)

    def test_display_title_preserves_recording_suffixes(self):
        self.assertEqual(display_title("Трек (Live) (Explicit)"), "Трек (Live)")
        self.assertEqual(display_title("Трек [Clean] (Acoustic) (Clear)"), "Трек (Acoustic)")
        self.assertEqual(display_title("Трек (Radio Edit)"), "Трек (Radio Edit)")
        self.assertEqual(display_title("Explicit Song"), "Explicit Song")

    async def test_artist_review_merges_legacy_likes_into_already_linked_recording(self):
        track = source_track(101, "Песня", explicit=True)
        source = ArtistSource([release(10, [[track]])], [track])
        artist_import.enqueue_plan(self.plan(source))
        item = await artist_import.claim()
        await artist_import.save_search_result(item, self.create_audio(item))
        await artist_import.review(item["id"], item["attempt"], True, self.admin)
        canonical = (await artist_import.get_item(item["id"]))["track_id"]
        duplicate = await self.add_library_track("Miyagi", "Песня")
        user = await database.get_user(100)
        playlist = await database.create_user_playlist(user["id"], "Очередь")
        await database.add_track_to_playlist(playlist["id"], duplicate["id"], 9)
        await database.add_track_to_playlist(playlist["id"], canonical, 20)
        await database.add_import_like(user["id"], duplicate["id"], [])
        await database.add_import_like(user["id"], canonical, [duplicate["id"]])
        artist_import.enqueue_plan(self.plan(source), auto_review=True)
        item = await artist_import.claim()
        await artist_import.save_search_result(item, self.create_audio(item, b"replaced"))
        with patch.object(artist_import, "MP3", return_value=SimpleNamespace(
                info=SimpleNamespace(length=180, bitrate=320_000))):
            await artist_import.review(item["id"], item["attempt"], True, self.admin)
        async with database.get_db() as conn:
            async with conn.execute("SELECT track_id, position FROM likes WHERE user_id = ?", (user["id"],)) as cursor:
                self.assertEqual([tuple(row) for row in await cursor.fetchall()], [(canonical, 0)])
            async with conn.execute(
                "SELECT track_id, position FROM playlist_tracks WHERE playlist_id = ?", (playlist["id"],),
            ) as cursor:
                self.assertEqual([tuple(row) for row in await cursor.fetchall()], [(canonical, 9)])
            async with conn.execute("SELECT id FROM tracks WHERE id = ?", (duplicate["id"],)) as cursor:
                self.assertIsNone(await cursor.fetchone())

    async def test_complaint_groups_reports_and_replaces_audio_only_after_confirmation(self):
        old = await self.add_library_track("Miyagi")
        track_id = old["id"]
        users = [await database.get_user(100), await database.get_user(101)]
        url = "https://soundcloud.com/artist/track"
        with self.assertRaises(ValueError):
            await complaints.submit(track_id, users[0], "listener", "censored", "javascript:alert(1)")
        self.assertTrue(await complaints.submit(track_id, users[0], "listener", "censored", url))
        self.assertFalse(await complaints.submit(track_id, users[0], "listener", "censored", url))
        self.assertTrue(await complaints.submit(track_id, users[1], None, "wrong_version", url))
        grouped, = await complaints.queue(0)
        self.assertEqual(grouped["total"], 2)
        first, second = await complaints.details(track_id)
        self.assertEqual((first["username"], second["telegram_id"]), ("listener", 101))
        candidate = self.create_audio(old, b"new audio for complaint")
        token = await complaints.stage(track_id, 0, candidate)
        self.assertTrue(Path(old["file_path"]).is_file())
        self.assertEqual((await database.get_track_by_id(track_id))["file_path"], old["file_path"])
        await complaints.resolve(track_id, self.admin, token=token)
        updated = await database.get_track_by_id(track_id, approved_only=True)
        self.assertEqual((updated["file_path"], updated["media_revision"]), (candidate.path, 1))
        self.assertFalse(Path(old["file_path"]).exists())
        self.assertEqual(await complaints.queue(0), [])
        with self.assertRaises(ValueError):
            await complaints.resolve(track_id, self.admin, token=token)

    async def test_complaint_api_uses_telegram_identity_and_updates_optional_reference(self):
        from httpx import ASGITransport, AsyncClient
        import api

        track = await self.add_library_track("Miyagi")
        route = f"/api/track/report/{track['id']}"
        payload = {"reason": "censored", "reference_url": "https://music.yandex.ru/track/123"}
        async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test") as client:
            self.assertEqual((await client.post(route, json=payload)).status_code, 401)
            telegram = SimpleNamespace(id=100, username="listener")
            with patch.object(api, "get_tg_user", return_value=telegram):
                self.assertEqual((await client.post(route, json={"reason": "censored", "reference_url": "invalid"})).status_code, 400)
                self.assertEqual((await client.post(route, json={"reason": "censored"})).status_code, 200)
                self.assertEqual((await client.post(route, json=payload)).status_code, 200)
        report, = await complaints.details(track["id"])
        self.assertEqual((report["telegram_id"], report["username"], report["reference_url"]),
                         (100, "listener", payload["reference_url"]))

    async def test_moderation_navigation_edits_one_message(self):
        from backend import moderation_menu
        from backend.complaints_bot import show_queue
        import bot

        chat = SimpleNamespace(id=42, type="private")
        panel = SimpleNamespace(chat=chat, text="Модерация треков", audio=None,
                                edit_text=AsyncMock(), answer=AsyncMock())
        command = SimpleNamespace(chat=chat, answer=AsyncMock(return_value=panel))
        with patch.object(moderation_menu, "_panels", {}):
            await bot.show_moderation_menu(command)
            await show_queue(panel)
            await bot.show_moderation_menu(panel, edit=True)
            await bot.show_moderation_menu(command)
        command.answer.assert_awaited_once()
        panel.answer.assert_not_awaited()
        self.assertEqual(panel.edit_text.await_count, 3)
        self.assertIn("Жалобы на треки", panel.edit_text.await_args_list[0].args[0])
        self.assertIn("Модерация треков", panel.edit_text.await_args.args[0])
        keyboard = panel.edit_text.await_args.kwargs["reply_markup"]
        back = keyboard.inline_keyboard[-1][0]
        self.assertEqual(back.text, "← Назад")
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=bot.ADMIN_ID), message=panel, data=back.callback_data, answer=AsyncMock(),
        )
        with patch.object(bot, "Message", SimpleNamespace):
            await bot.process_admin_panel(callback)
        callback.answer.assert_awaited_once()
        self.assertIn("Админ-панель", panel.edit_text.await_args.args[0])
        panel.answer.assert_not_awaited()

    async def test_report_counts_payment_once_and_uses_a_half_open_moscow_window(self):
        moscow = timezone(timedelta(hours=3))
        end = datetime(2026, 11, 24, 5, tzinfo=moscow)
        self.assertEqual(admin_report.period_end(end - timedelta(seconds=1)), end - timedelta(days=1))
        self.assertEqual(admin_report.period_end(end), end)
        old = await self.add_library_track("Miyagi")
        user = await database.get_user(100)
        payment = ("charge", 15, end - timedelta(seconds=1))
        expiry = await database.give_premium(user["id"], 30, payment=payment)
        self.assertEqual(await database.give_premium(user["id"], 30, payment=payment), expiry)
        await database.give_premium(self.admin, 30)
        await complaints.submit(old["id"], user, None, "quality", "https://example.com/track")
        async with database.get_db() as conn:
            await conn.execute("UPDATE admin_stats_start SET started_at = '2026-11-22 00:00:00'")
            await conn.execute("UPDATE users SET created_at = '2026-11-23 02:00:00' WHERE id = ?", (user["id"],))
            await conn.execute("UPDATE users SET created_at = '2026-11-24 02:00:00' WHERE id = ?", (self.admin,))
            await conn.execute("UPDATE track_publications SET published_at = '2026-11-23 10:00:00'")
            await conn.execute("UPDATE track_complaints SET created_at = '2026-11-23 02:00:00'")
            await conn.execute("INSERT INTO download_minutes VALUES ('2026-11-24 01:59:00', 2), ('2026-11-24 02:00:00', 5)")
            await conn.commit()
        bot = SimpleNamespace(send_message=AsyncMock())
        await admin_report.send_report(bot, 42, end)
        await admin_report.send_report(bot, 42, end)
        bot.send_message.assert_awaited_once()
        report = bot.send_message.await_args.args[1]
        for text in ("Новые пользователи: <b>1</b>", "Опубликовано треков: <b>1</b>",
                     "Покупки Premium: <b>1</b> · 15", "Скачивания: <b>2</b>",
                     "Жалобы: <b>1</b> · на 1"):
            self.assertIn(text, report)

    async def test_later_coartist_import_reuses_approved_recording_by_yandex_id(self):
        first, second = self.collaboration_sources()
        artist_import.enqueue_plan(self.plan(first))
        item = await artist_import.claim()
        await artist_import.save_search_result(item, self.create_audio(item))
        await artist_import.review(item["id"], item["attempt"], True, self.admin)
        shared = (await artist_import.get_item(item["id"]))["track_id"]

        second_batch = artist_import.enqueue_plan(self.plan(second, artist_id="22"))
        self.assertEqual((await artist_import.status(second_batch))[1], {"existing": 1})
        self.assertIsNone(await artist_import.claim())
        self.assertEqual((await database.get_artist_album("SALUKI", "20"))["tracks"][0]["id"], shared)
        self.assertEqual((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"], shared)

    async def test_regular_yandex_import_publishes_one_collaboration_and_reuses_it(self):
        source, collaborator = self.collaboration_sources()
        with patch.object(parser, "get_yandex_client", return_value=source):
            tracks, _, release_data = parser.parse_yandex_import("https://music.yandex.ru/album/10")
        self.assertEqual(tracks[0]["source_id"], "101")
        await database.save_yandex_metadata(tracks, release_data)
        user = await database.get_user(100)
        playlist = await database.create_user_playlist(user["id"], "Test")
        audio = self.path / "user.mp3"
        audio.write_bytes(b"user audio")
        staged = await database.save_yandex_import("101", user["id"], "Miyagi, SALUKI", "Лагерная", 169,
                                                   playlist["id"], 7, None,
                                                   audio=(str(audio), "https://soundcloud.com/a/b", 256, 169))
        track_id = staged["id"]
        self.assertIsNone((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"])
        other = await database.get_user(101)
        shared = await database.save_yandex_import("101", other["id"], "Miyagi, SALUKI", "Лагерная", 169,
                                                   "liked", 0, [])
        self.assertEqual(shared["id"], track_id)
        await database.update_track_status(track_id, "approved", self.admin)
        self.assertIn(track_id, await database.get_user_liked_track_ids(other["id"]))
        batch = artist_import.enqueue_plan(self.plan(collaborator, artist_id="22"))
        self.assertEqual((await artist_import.status(batch))[1], {"existing": 1})
        for name, album_id in (("Miyagi", "10"), ("SALUKI", "20")):
            self.assertEqual((await database.get_artist_album(name, album_id))["tracks"][0]["id"], track_id)
            self.assertEqual([t["id"] for t in (await database.get_artist_tracks(name))[0]], [track_id])
        existing = await database.save_yandex_import("101", user["id"], "SALUKI, Miyagi", "Лагерная", 169,
                                                     "liked", 0, [])
        self.assertEqual((existing["id"], existing["new_audio"]), (track_id, False))
        async with database.get_db() as conn, conn.execute(
            "SELECT track_id, position FROM playlist_tracks WHERE playlist_id = ?", (playlist["id"],),
        ) as cursor:
            self.assertEqual([tuple(row) for row in await cursor.fetchall()], [(track_id, 7)])

    async def test_replacement_rolls_back_then_preserves_track_and_offline_links(self):
        first, _ = self.collaboration_sources()
        old = await self.add_library_track("Miyagi", duration=169)
        user = await database.get_user(100)
        track_id = old["id"]
        playlist = await database.create_user_playlist(user["id"], "Offline")
        await database.add_track_to_playlist(playlist["id"], track_id, 19)
        await database.add_import_like(user["id"], track_id, [])
        await database.set_track_file_id(track_id, "old-file", file_path=old["file_path"])
        await database.increment_track_download(track_id)
        await database.give_premium(user["id"], 1)
        chat = await database.get_or_create_telegram_chat(user["id"], -10099)
        await database.create_telegram_topic(chat["id"], playlist["id"], "Offline")
        async with database.get_db() as conn:
            await conn.execute("""
                UPDATE telegram_topics SET state = 'ready', thread_id = 17, synced_rev = rev WHERE playlist_id = ?
            """, (playlist["id"],))
            await conn.execute("""
                INSERT INTO telegram_topic_tracks (topic_id, track_id, message_id, position)
                SELECT id, ?, 77, 19 FROM telegram_topics WHERE playlist_id = ?
            """, (track_id, playlist["id"]))
            await conn.commit()
        artist_import.enqueue_plan(self.plan(first))
        item = await artist_import.claim()
        audio = self.create_audio(item, b"new candidate")
        audio.duration = 173
        await artist_import.save_search_result(item, audio)
        message = SimpleNamespace(answer_audio=AsyncMock())
        await artist_import_bot.show_existing_track(message, item["id"], item["attempt"], track_id)
        caption = message.answer_audio.await_args_list[0].kwargs["caption"]
        self.assertIn("Яндекс: 2:49", caption)
        self.assertIn("Разница с Яндекс Музыкой — 4 с", caption)
        candidates = await artist_import.duplicate_candidates(item)
        self.assertEqual([track["id"] for track in candidates], [track_id])
        async with database.get_db() as conn:
            await conn.execute("""
                CREATE TRIGGER block_replace BEFORE UPDATE OF file_path ON tracks
                BEGIN SELECT RAISE(ABORT, 'rollback replacement'); END
            """)
            await conn.commit()
        kwargs = dict(existing_track_id=track_id, media_revision=0)
        with patch.object(artist_import, "MP3", return_value=SimpleNamespace(
            info=SimpleNamespace(length=173, bitrate=256_000),
        )):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "rollback replacement"):
                await artist_import.review(item["id"], item["attempt"], True, self.admin, **kwargs)
            self.assertTrue(Path(old["file_path"]).is_file())
            self.assertEqual((await database.get_track_by_id(track_id))["file_id"], "old-file")
            async with database.get_db() as conn:
                await conn.execute("DROP TRIGGER block_replace")
                await conn.commit()
            result = await artist_import.review(item["id"], item["attempt"], True, self.admin, **kwargs)
            self.assertTrue(result["replaced"])
            with self.assertRaises(ValueError):
                await artist_import.review(item["id"], item["attempt"], True, self.admin, **kwargs)
        self.assertFalse(Path(old["file_path"]).exists())
        saved = await database.get_track_by_id(track_id, approved_only=True)
        self.assertEqual((saved["file_path"], saved["media_revision"], saved["file_id"], saved["download_count"]),
                         (audio.path, 1, None, 1))
        self.assertEqual(saved["artist"], "Miyagi, SALUKI")
        self.assertEqual(saved["duration"], 173)
        self.assertTrue(Path(saved["file_path"]).is_file())
        self.assertIn(track_id, await database.get_user_liked_track_ids(user["id"]))
        async with database.get_db() as conn:
            async with conn.execute("SELECT track_id, position FROM playlist_tracks WHERE playlist_id = ?",
                                    (playlist["id"],)) as cursor:
                self.assertEqual(tuple(await cursor.fetchone()), (track_id, 19))
            async with conn.execute("SELECT rev, synced_rev FROM telegram_topics WHERE playlist_id = ?",
                                    (playlist["id"],)) as cursor:
                row = await cursor.fetchone()
                self.assertGreater(row["rev"], row["synced_rev"])
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import DeleteMessage

        topic, = await database.claim_topics()
        delete_error = TelegramBadRequest(DeleteMessage(chat_id=-10099, message_id=77),
                                          "Bad Request: message can't be deleted")
        bot = SimpleNamespace(delete_message=AsyncMock(side_effect=delete_error))
        with patch.object(offline, "send_track", new_callable=AsyncMock, return_value=(78, "new-file")) as send:
            await offline.sync_topic(bot, topic["id"], topic["sync_token"])
        send.assert_awaited_once()
        saved = await database.get_track_by_id(track_id)
        self.assertEqual(saved["file_id"], "new-file")
        async with database.get_db() as conn:
            async with conn.execute("SELECT message_id, media_revision FROM telegram_topic_tracks") as cursor:
                self.assertEqual(tuple(await cursor.fetchone()), (78, 1))
            async with conn.execute("SELECT state, last_error FROM telegram_topics") as cursor:
                row = await cursor.fetchone()
                self.assertEqual(row["state"], "ready")
                self.assertIn("48ч", row["last_error"])

    async def test_album_contribution_filters_ids_and_publishes_without_points(self):
        first, second = self.collaboration_sources()
        batch = artist_import.enqueue_plan(self.plan(first))
        artist_import.enqueue_plan(self.plan(second, artist_id="22"))
        users = [await database.get_user(100), await database.get_user(101)]
        queued = []
        for user, key, album_id in zip(users, ("Miyagi", "SALUKI"), ("10", "20")):
            code = await album_import.create_request(user["id"], key, album_id)
            self.assertIsNone(await album_import.open_request(self.admin, code))
            request = await album_import.open_request(user["id"], code)
            self.assertIsNone(await album_import.open_request(user["id"], code))
            revision, count = await album_import.prepare_request(user["id"], request["id"], ["102", "101", "101"])
            self.assertEqual(count, 1)
            self.assertEqual(await album_import.start_request(user["id"], request["id"], revision), 1)
            with self.assertRaises(ValueError):
                await album_import.start_request(user["id"], request["id"], revision)
            queued.append(request["id"])
        async with database.get_db() as conn:
            await conn.execute("UPDATE artist_import_items SET state = 'rejected' WHERE album_request_id IS NULL")
            await conn.commit()
        candidates = [await artist_import.claim(), await artist_import.claim()]
        self.assertEqual([item["album_request_id"] for item in candidates], queued)
        for item in candidates:
            await artist_import.save_search_result(item, self.create_audio(item, str(item["id"]).encode()))
        results = await asyncio.gather(*(
            artist_import.review(item["id"], item["attempt"], True, self.admin) for item in candidates
        ))
        self.assertEqual(sorted(result["reward"] for result in results), [0, 0])
        self.assertIsNone(await artist_import.next_review(batch, "rejected"))
        # Simulate an already published recording with an old rejected card left by a previous release.
        async with database.get_db() as conn:
            await conn.execute("UPDATE artist_import_items SET state = 'rejected', track_id = NULL "
                               "WHERE batch_id = ? AND album_request_id IS NULL", (batch,))
            await conn.commit()
        await database.init_mini_app_schema()
        self.assertIsNone(await artist_import.next_review(batch, "rejected"))
        notice = AsyncMock()
        await album_import.send_results(notice)
        await album_import.send_results(notice)
        self.assertEqual(notice.await_count, 2)
        self.assertEqual(sorted((call.args[0]["approved"], call.args[0]["points"])
                                for call in notice.await_args_list), [(0, 0), (1, 0)])
        async with database.get_db() as conn:
            async with conn.execute("SELECT amount FROM transactions") as cursor:
                self.assertEqual([row[0] for row in await cursor.fetchall()], [])
            async with conn.execute("SELECT points, xp FROM users WHERE telegram_id IN (100, 101)") as cursor:
                self.assertEqual(sorted(tuple(row) for row in await cursor.fetchall()), [(0, 0), (0, 0)])
        self.assertEqual((await artist_import.status(batch))[1].get("approved", 0)
                         + (await artist_import.status(batch))[1]["existing"], 2)
        for name, album_id in (("Miyagi", "10"), ("SALUKI", "20")):
            with self.assertRaisesRegex(ValueError, "уже доступны"):
                await album_import.create_request(self.admin, name, album_id)

    async def test_album_confirmation_rechecks_availability_after_preview(self):
        first, _ = self.collaboration_sources()
        artist_import.enqueue_plan(self.plan(first))
        user = await database.get_user(100)
        code = await album_import.create_request(user["id"], "Miyagi", "10")
        request = await album_import.open_request(user["id"], code)
        revision, count = await album_import.prepare_request(user["id"], request["id"], ["101"])
        self.assertEqual(count, 1)
        item = await artist_import.claim()
        await artist_import.save_search_result(item, self.create_audio(item))
        await artist_import.review(item["id"], item["attempt"], True, self.admin)
        with self.assertRaisesRegex(ValueError, "уже появились"):
            await album_import.start_request(user["id"], request["id"], revision)

    async def test_bot_regular_import_uses_metadata_link_and_queues_only_audio_search(self):
        import bot as telegram

        first, _ = self.collaboration_sources()
        message = SimpleNamespace(from_user=SimpleNamespace(id=100), answer=AsyncMock())
        chat = SimpleNamespace(id=100)
        message.answer.return_value = SimpleNamespace(chat=chat, message_id=11, edit_text=AsyncMock())
        url = "https://music.yandex.ru/album/10"
        with patch.object(parser, "get_yandex_client", return_value=first):
            await telegram.cmd_import(message, SimpleNamespace(args=url))
        message.answer.assert_awaited_once()
        message.answer.return_value.edit_text.assert_awaited_once()
        user = await database.get_user(100)
        data = telegram.pending_imports.pop(user["id"])
        self.assertEqual(data["source_type"], "yandex")
        self.assertIsNone(data["direct_url"])
        queue = telegram.ImportQueue(5)
        playlist = await database.create_user_playlist(user["id"], "From bot")
        with (patch.object(telegram, "download_queue", queue),
              patch.object(telegram.ImportProgress, "report", new_callable=AsyncMock)):
            await telegram.execute_import(data, user["id"], playlist["id"], playlist["title"])
        task = queue.get_nowait()
        self.assertIn("Позиция: 1", task["progress"].queue_notice)
        self.assertEqual(task["source_id"], "101")
        recorded_audio = self.path / "download.mp3"
        recorded_audio.write_bytes(b"soundcloud audio")
        with (patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.object(telegram, "get_audio_info", return_value=(256, 169)),
              patch.object(telegram, "fix_audio_tags"),
              patch.object(telegram, "download_track_smart", new_callable=AsyncMock,
                           return_value=(str(recorded_audio), None, "https://soundcloud.com/a/song")) as search):
            await telegram.process_task(task)
        search.assert_awaited_once()
        self.assertEqual(search.await_args.args[0]["artist"], "Miyagi, SALUKI")
        self.assertEqual(task["progress"].points, 0)
        starting_points = (await database.get_user(100))["points"]
        pending = (await database.get_pending_tracks())[0]
        await database.update_track_status(pending["id"], "approved", self.admin)
        await database.update_track_status(pending["id"], "approved", self.admin)
        self.assertEqual((await database.get_user(100))["points"], starting_points)
        self.assertEqual((await database.get_playlist_tracks(playlist["id"]))[0]["id"], pending["id"])

    async def test_regular_yandex_import_records_replacement_source_and_keeps_review(self):
        import bot as telegram

        user = await database.get_user(100)
        audio = self.path / "replacement.mp3"
        audio.write_bytes(b"replacement")
        url = "https://raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/101"
        await database.save_yandex_metadata(
            [{"source_id": "101", "recording": ("101", "Song", 180000, "[]", None), "releases": []}], None,
        )
        task = {"progress": SimpleNamespace(points=0, track_statuses={}), "user_id": user["id"],
                "liked_after": None, "pending_playlist_id": None, "pending_position": 0,
                "source_id": "101", "artist": "Miyagi", "title": "Song", "original_duration": 180,
                "duration_ms": 180000, "reserved": 1, "cover_url": None}
        with (patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.object(telegram.fkcensor, "download_replacement", AsyncMock(return_value=(str(audio), None, url))),
              patch.object(telegram, "get_audio_info", return_value=(256, 180)),
              patch.object(telegram, "fix_audio_tags"),
              patch.object(telegram, "download_track_smart", AsyncMock()) as fallback):
            await telegram.process_yandex_import(task, AsyncMock())
        fallback.assert_not_awaited()
        pending = (await database.get_pending_tracks())[0]
        self.assertEqual((pending["source"], pending["source_url"]), ("fkcensordata", url))

    async def test_enabled_replacement_publishes_without_points(self):
        import bot as telegram

        user = await database.get_user(100)
        audio = self.path / "replacement.mp3"
        audio.write_bytes(b"replacement")
        url = "https://raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/101"
        await database.save_yandex_metadata(
            [{"source_id": "101", "recording": ("101", "Song", 180000, "[]", None), "releases": []}], None,
        )
        task = {"progress": SimpleNamespace(points=0, track_statuses={}), "user_id": user["id"],
                "liked_after": [], "pending_playlist_id": None, "pending_position": 0,
                "source_id": "101", "artist": "Miyagi", "title": "Song", "original_duration": 180,
                "duration_ms": 180000, "reserved": 1, "cover_url": None}
        with (patch.dict(os.environ, {"FKCENSOR_IMPORT_ENABLED": "1"}),
              patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.object(telegram.fkcensor, "download_replacement", AsyncMock(return_value=(str(audio), None, url))),
              patch.object(telegram, "get_audio_info", return_value=(256, 180)),
              patch.object(telegram, "fix_audio_tags")):
            await telegram.process_yandex_import(task, AsyncMock())
            await telegram.process_yandex_import(task, AsyncMock())
        self.assertEqual(await database.get_pending_tracks(), [])
        approved = await database.find_yandex_track("101")
        self.assertEqual(task["progress"].track_statuses, {approved["id"]: "approved"})
        self.assertEqual(task["progress"].points, 0)
        self.assertEqual(await database.get_user_liked_track_ids(user["id"]), [approved["id"]])
        self.assertEqual((await database.get_user(100))["points"], user["points"])

    async def test_playlist_recovers_id_with_complete_replacement_metadata(self):
        client = SimpleNamespace(tracks=MagicMock(side_effect=parser.NotFoundError("removed")))
        playlist = SimpleNamespace(title="Test", tracks=[SimpleNamespace(id=101), SimpleNamespace(id=102),
                                                        source_track(103, "Published")])
        recording = artist_import.fkcensor.ReplacementRecording("Recovered", (("7", "Artist"),), 180000, "Live",
                                                               "avatars.yandex.net/get-music-content/example/%%")
        with (patch.object(parser, "get_yandex_client", return_value=client),
              patch.object(parser, "_fetch_yandex_sync_playlist", return_value=playlist),
              patch.object(artist_import.fkcensor, "lookup_recording",
                           side_effect={"101": recording, "102": None}.get) as lookup):
            rows, _, _ = parser.parse_yandex_import("https://music.yandex.ru/users/listener/playlists/1")
        self.assertEqual([row["source_id"] for row in rows], ["101", "103"])
        self.assertEqual((rows[0]["artist"], rows[0]["title"], rows[0]["recording"][2]),
                         ("Artist", "Recovered (Live)", 180000))
        self.assertTrue(rows[0]["recording"][4].endswith("/300x300"))
        self.assertEqual([call.args[0] for call in lookup.call_args_list], ["101", "102"])

    async def test_retry_liked_yandex_entry_without_audio_keeps_the_same_submission(self):
        user = await database.get_user(100)
        await database.save_yandex_metadata(
            [{"source_id": "101", "recording": ("101", "Song", 180000, "[]", None), "releases": []}], None,
        )
        args = ("101", user["id"], "Miyagi", "Song", 180, "liked", 0, [])
        pending = await database.save_yandex_import(*args, audio=("", None, 0, 0))
        self.assertNotIn(("yandex", "101"), await database.get_import_liked_tracks(user["id"]))
        path = self.path / "retry.mp3"
        path.write_bytes(b"retry")
        url = "https://soundcloud.com/artist/song"
        saved = await database.save_yandex_import(*args, audio=(str(path), url, 256, 180), auto_approve=True)
        self.assertEqual((saved["id"], saved["status"]), (pending["id"], "approved"))
        self.assertEqual(await database.get_user_liked_track_ids(user["id"]), [pending["id"]])
        self.assertEqual((await database.get_user(100))["points"], user["points"])

    async def test_playlist_coverage_counts_missing_and_duplicate_positions(self):
        user = await database.get_user(100)
        artwork = "https://avatars.yandex.net/get-music-content/1/2/300x300"
        tracks = [{"source_id": str(tid), "recording": (str(tid), str(tid), 180000, "[]", None),
                   "releases": [("1001", "Album", artwork)]} for tid in (101, 102)]
        await database.save_yandex_metadata(tracks, None)
        path = self.path / "audio.mp3"
        path.write_bytes(b"audio")
        published = await database.save_yandex_import("101", user["id"], "Artist", "101", 180, None, 0, None,
                                                      audio=(str(path), "https://soundcloud.com/artist/song", 256, 180),
                                                      auto_approve=True)
        self.assertEqual(await database.get_yandex_track_cover_url(published["id"]), artwork)
        await database.save_yandex_import("102", user["id"], "Artist", "102", 180, None, 0, None,
                                         audio=("", None, 0, 0))
        with closing(sqlite3.connect(database.DB_PATH)) as db:
            result = measure_yandex_import.measure(db, ["101", "102", "103", "101"], 5)
        self.assertEqual(result["results"], {"published": 1, "published_with_yandex_cover": 1,
                                             "pending_missing_audio": 1, "not_imported": 1})
        self.assertEqual((result["unresolved"], result["duplicate_positions"], result["positions_without_id"]),
                         (3, 1, 1))
        self.assertFalse(result["coverage_target_met"])

    def test_playlist_coverage_baseline_excludes_existing_catalog(self):
        tracks = [{"yandex_id": str(tid), "track_id": tid + 1, "status": "published" if tid < 980 else "pending_with_audio",
                   "yandex_cover_present": True} for tid in range(1000)]
        report = {"input_positions": 1000, "positions_without_id": 0, "duplicate_positions": 0,
                  "catalog_last_track_id": 0, "tracks": tracks}
        before = [{**track, "status": "published" if i < 980 else "not_imported"}
                  for i, track in enumerate(tracks)]
        comparison = measure_yandex_import.compare_baseline(report, {**report, "tracks": before})
        self.assertEqual((comparison["new_tracks"], comparison["new_unresolved"]), (20, 20))
        self.assertFalse(comparison["new_coverage_target_met"])
        comparison = measure_yandex_import.compare_baseline(
            report, {**report, "tracks": [{**track, "status": "not_imported"} for track in tracks]},
        )
        self.assertEqual((comparison["new_tracks"], comparison["new_unresolved"]), (1000, 20))
        self.assertTrue(comparison["new_coverage_target_met"])
        comparison = measure_yandex_import.compare_baseline(
            report, {**report, "catalog_last_track_id": 980,
                     "tracks": [{**track, "status": "not_imported"} for track in tracks]},
        )
        self.assertEqual(comparison["linked_to_existing_catalog"], 980)
        self.assertFalse(comparison["new_coverage_target_met"])
        with self.assertRaises(ValueError):
            measure_yandex_import.compare_baseline(report, {**report, "tracks": before[1:]})

    async def test_pending_replacement_keeps_id_and_old_file(self):
        user = await database.get_user(100)
        await database.save_yandex_metadata(
            [{"source_id": "101", "recording": ("101", "Song", 180000, "[]", None), "releases": []}], None,
        )
        original = self.path / "old.mp3"
        original.write_bytes(b"old")
        old = await database.save_yandex_import("101", user["id"], "Artist", "Song", 180, "liked", 0, [],
                                               audio=(str(original), "https://soundcloud.com/a/b", 256, 180))
        url = "https://raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/101"

        def download(source_id, title, duration_ms, path):
            path.write_bytes(b"replacement")
            return str(path), None, url

        with (patch.object(review_yandex_import, "UPLOADS_DIR", self.path),
              patch.object(review_yandex_import.fkcensor, "_lookup", return_value=((url, None), True)),
              patch.object(review_yandex_import.fkcensor, "_download", side_effect=download),
              patch.object(review_yandex_import, "fix_audio_tags"),
              patch.object(review_yandex_import, "MP3",
                           return_value=SimpleNamespace(info=SimpleNamespace(bitrate=256000, length=180))),
              redirect_stdout(io.StringIO())):
            await review_yandex_import.run(True, -1, 0, prefer_fkcensor=True)
        result = await database.find_yandex_track("101")
        self.assertEqual((result["id"], result["source"], result["media_revision"]),
                         (old["id"], "fkcensordata", 1))
        self.assertEqual(await database.get_user_liked_track_ids(user["id"]), [old["id"]])
        self.assertEqual(original.read_bytes(), b"old")
        self.assertEqual(Path(result["file_path"]).read_bytes(), b"replacement")

    async def test_rechecking_legacy_import_preserves_points_and_destinations(self):
        user = await database.get_user(100)
        playlist = await database.create_user_playlist(user["id"], "From bot")
        audio = self.path / "legacy.mp3"
        audio.write_bytes(b"legacy")
        url = "https://soundcloud.com/artist/song"
        await database.save_yandex_metadata(
            [{"source_id": "101", "recording": ("101", "Song", 180000, "[]", None), "releases": []}], None,
        )
        pending = await database.save_yandex_import("101", user["id"], "Miyagi", "Song", 180,
                                                    playlist["id"], 0, None, audio=(str(audio), url, 256, 180))
        async with database.get_db() as conn:
            await conn.execute("DELETE FROM yandex_import_reward_queue WHERE track_id = ?", (pending["id"],))
            await conn.commit()
        await database.add_points(user["id"], 5, "import_track")
        candidate = dict((await database.get_pending_tracks())[0], source_id="101")
        self.assertEqual(await database.approve_reviewed_yandex_import(candidate), pending["id"])
        self.assertIsNone(await database.approve_reviewed_yandex_import(candidate))
        self.assertEqual((await database.get_playlist_tracks(playlist["id"]))[0]["id"], pending["id"])
        self.assertEqual((await database.get_user(100))["points"], user["points"] + 5)

    async def test_bulk_review_resumes_soundcloud_after_cooldown_and_keeps_publishing_other_sources(self):
        ids = []
        for source_id, url in (("101", "https://soundcloud.com/artist/one"),
                               ("102", "https://soundcloud.com/artist/two"),
                               ("103", "https://hitmo.me/track/7")):
            name = f"Song {source_id}"
            path = self.path / f"{source_id}.mp3"
            path.write_bytes(source_id.encode())
            await database.save_yandex_metadata(
                [{"source_id": source_id, "recording": (source_id, name, 180000, "[]", None), "releases": []}],
                None,
            )
            saved = await database.save_yandex_import(source_id, self.admin, "Artist", name, 180, None, 0, None,
                                                      audio=(str(path), url, 256, 180))
            ids.append(saved["id"])

        from backend import import_runtime

        now = 100.0
        with (redirect_stdout(io.StringIO()),
              patch.object(downloader, "_sc_retry_at", 0),
              patch.object(downloader, "monotonic", side_effect=lambda: now),
              patch.object(import_runtime.time, "time", side_effect=lambda: now),
              patch.object(downloader, "SC_METADATA_FORBIDDEN_LIMIT", 1),
              patch.object(downloader, "_sc_metadata_forbidden_urls", set()),
              patch.object(downloader.yt_dlp, "YoutubeDL") as client,
              patch.object(review_yandex_import, "duration_issue", return_value=None),
              patch.object(review_yandex_import, "check_hitmo_metadata", return_value=True),
              patch.object(review_yandex_import.fkcensor, "validate_audio", return_value=None)):
            extract = client.return_value.__enter__.return_value.extract_info
            forbidden = downloader.yt_dlp.utils.DownloadError("HTTP Error 403: Forbidden")
            extract.side_effect = [forbidden, {"title": "Song 102", "artist": "Artist"},
                                   {"title": "Song 101", "artist": "Artist"}]
            first = await review_yandex_import.run(True, -1, 0, workers=1)
            self.assertEqual(first["checked"], 1)
            self.assertEqual(first["deferred"], 2)
            self.assertEqual(first["pending_yandex"], 2)
            self.assertEqual(first["results"]["approved"], 1)
            self.assertEqual(extract.call_count, 1)

            now += 121
            second = await review_yandex_import.run(True, -1, 0, workers=1)
            self.assertEqual(second["results"], {"deferred:soundcloud_http_403": 1, "approved": 1})
            self.assertEqual(second["pending_yandex"], 1)
            self.assertEqual(extract.call_count, 2)

            now += 780
            third = await review_yandex_import.run(True, -1, 0, workers=1)
            self.assertEqual(third["results"], {"approved": 1})
            self.assertEqual(third["pending_yandex"], 0)
            self.assertEqual(extract.call_count, 3)

    async def test_yandex_likes_reimport_inserts_gaps_and_can_repair_existing_order(self):
        import bot as telegram

        async def save(position, order=None):
            source_id = str(100 + position)
            title = f"Song {position}"
            await database.save_yandex_metadata(
                [{"source_id": source_id, "recording": (source_id, title, 180000, "[]", None), "releases": []}], None,
            )
            path = self.path / f"{position}.mp3"
            path.write_bytes(title.encode())
            args = (source_id, self.admin, "Artist", title, 180, "liked", position, [])
            options = {"audio": (str(path), "https://soundcloud.com/a/t", 256, 180), "auto_approve": True}
            result = await order.save(position, args, **options) if order else await database.save_yandex_import(
                *args, **options,
            )
            return result["id"]

        async def likes():
            return [row["id"] for row in await database.get_user_liked_tracks(self.admin)]

        tail = await save(5)
        head = await save(2)
        unrelated = await save(9)
        order = telegram.YandexLikeOrder((), inserted={2: head, 5: tail})
        gap_later = await save(4, order)
        before_head = await save(0, order)
        gap_earlier = await save(3, order)
        self.assertEqual(await likes(), [unrelated, before_head, head, gap_earlier, gap_later, tail])

        await database.move_likes_to_top(self.admin, [tail, gap_later])
        await database.reorder_imported_likes(self.admin, [before_head, head, gap_earlier, gap_later, tail])
        restored = await likes()
        self.assertEqual([track for track in restored if track != unrelated],
                         [before_head, head, gap_earlier, gap_later, tail])
        self.assertEqual(restored.index(unrelated), 2)

    async def test_parallel_yandex_likes_preserve_playlist_order(self):
        import bot as telegram

        order = telegram.YandexLikeOrder(())
        inserted = {}
        for position in (2, 0, 1):
            source_id = str(100 + position)
            title = f"Song {position}"
            await database.save_yandex_metadata(
                [{"source_id": source_id, "recording": (source_id, title, 180000, "[]", None), "releases": []}], None,
            )
            path = self.path / f"{position}.mp3"
            path.write_bytes(title.encode())
            args = (source_id, self.admin, "Artist", title, 180, "liked", position, [])
            saved = await order.save(position, args, audio=(str(path), "https://soundcloud.com/a/t", 256, 180),
                                     auto_approve=True)
            inserted[position] = saved["id"]
        async with database.get_db() as conn, conn.execute(
            "SELECT track_id FROM likes WHERE user_id=? ORDER BY position", (self.admin,),
        ) as cursor:
            self.assertEqual([row[0] for row in await cursor.fetchall()], [inserted[i] for i in range(3)])

    async def test_import_verification_cache_invalidates_when_file_changes(self):
        path = self.path / "cached.mp3"
        path.write_bytes(b"first")
        track = {"id": 1, "source_id": "101", "source": "soundcloud",
                 "source_url": "https://soundcloud.com/artist/one", "artist": "Artist", "title": "Song",
                 "file_path": str(path), "duration_ms": 180000, "media_revision": 0}
        with (patch.object(review_yandex_import, "duration_issue", return_value=None),
              patch.object(review_yandex_import, "review_candidate", return_value="eligible") as verify):
            self.assertEqual(await review_yandex_import.verify_stored(track, explain=False), "eligible")
            self.assertEqual(await review_yandex_import.verify_stored(track, explain=True), "eligible")
            verify.assert_called_once()
            path.write_bytes(b"replacement")
            self.assertEqual(await review_yandex_import.verify_stored(track), "eligible")
            self.assertEqual(verify.call_count, 2)

    async def test_import_replacement_deduplicates_and_caches_negative_result(self):
        track = {"id": 1, "source_id": "101", "source_url": None, "artist": "Artist", "title": "Song",
                 "duration_ms": 180000}
        started, finish = asyncio.Event(), asyncio.Event()

        async def search(*args, **kwargs):
            started.set()
            await finish.wait()
            return None

        with patch.object(review_yandex_import, "search_replacement", side_effect=search) as lookup:
            first = asyncio.create_task(review_yandex_import.search_once(track, apply=False))
            await started.wait()
            duplicate = await review_yandex_import.search_once(track, apply=True)
            self.assertEqual(duplicate, "deferred:recording_busy")
            finish.set()
            self.assertIsNone(await first)
            self.assertIsNone(await review_yandex_import.search_once(track, apply=True))
            lookup.assert_awaited_once()

    def test_yandex_review_distinguishes_upload_format_from_recording_conflicts(self):
        match = artist_import.ArtistImportMatch
        self.assertTrue(match("Eminem, Nate Dogg", "Shake That (explicit)", 180000).matches(
            "Eminem Ft. Nate Dogg- Shake That [Official Music]", "Eminem",
        ))
        cases = (
            ("Akon, Eminem", "Smack That (explicit)", "Smack That (Akon Feat. Stat Quo')", "Rom",
             "conflicting_artists"),
            ("Тимати, L'One, Сергей Мазаев", "GQ", "Тимати Ft L'one - GQ", "AndrewDads", "missing_artists"),
            ("2hug", "Радио Нева (explicit)", "Радио Нева 2", "2hug", "title_mismatch"),
        )
        for artist, title, source_title, source_artist, reason in cases:
            with self.subTest(title=title):
                self.assertEqual(match(artist, title, 180000).mismatch(source_title, source_artist), reason)
        for version in ("Radio Edit", "Live", "Slowed", "Remix", "DnB Bootleg"):
            with self.subTest(version=version):
                self.assertEqual(match("Artist", "Song", 180000).mismatch(
                    f"Artist - Song ({version}) [Official Music]", "Artist",
                ), "version_label_conflict")

    def test_replacement_search_skips_canonical_soundcloud_url_and_hitmo_mirrors(self):
        rejected = "https://soundcloud.com/artist/song"
        alternative = "https://soundcloud.com/artist/other-upload"
        match = artist_import.ArtistImportMatch("Artist", "Song", 180000, excluded_url=rejected, confirmed_only=True)
        entries = [
            {"url": rejected.replace("soundcloud.com", "www.soundcloud.com") + "/?utm_source=share",
             "title": "Song", "artist": "Artist"},
            {"url": alternative, "title": "Song", "artist": "Artist"},
        ]
        with (patch.object(downloader, "_sc_trusted_page", return_value=(None, "")),
              patch.object(downloader, "_sc_search", return_value=entries)):
            self.assertEqual(list(downloader._iter_matches(
                "Artist", "Song", 180, True, candidate_match=match, evidence={},
            )), [alternative])
        with patch.object(hitmo_parser, "HITMO_HOSTS", ["https://hitmo.me", "https://hitmo2.ru"]):
            self.assertEqual(hitmo_parser.candidate_url_key("https://hitmo.me/track/71/?ref=test"),
                             hitmo_parser.candidate_url_key("https://hitmo2.ru/song/71"))

    async def test_repeated_yandex_import_replaces_only_reviewed_audio_in_place(self):
        import bot as telegram

        cover = "avatars.yandex.net/get-music-content/example/%%"
        await database.save_yandex_metadata(
            [{"source_id": "101", "recording": ("101", "Song", 180000, "[]", cover), "releases": []}], None,
        )
        old = self.path / "old.mp3"
        old.write_bytes(b"old audio")
        old_url = "https://soundcloud.com/artist/wrong-song"
        new_url = "https://hitmo.me/track/7"
        playlist = await database.create_user_playlist(self.admin, "Проверка позиции")
        pending = await database.save_yandex_import(
            "101", self.admin, "Artist", "Song", 180, playlist["id"], 12, None,
            audio=(str(old), old_url, 256, 180),
        )
        task = {"progress": SimpleNamespace(points=0, track_statuses={}), "user_id": self.admin, "liked_after": [],
                "pending_playlist_id": None, "pending_position": 0, "source_id": "101", "artist": "Artist",
                "title": "Song", "original_duration": 180, "duration_ms": 180000, "reserved": 1, "cover_url": cover}

        async def download(_track, *, uploads_dir, candidate_match, **_options):
            self.assertEqual(candidate_match.excluded_url, old_url)
            self.assertTrue(candidate_match.confirmed_only)
            target = uploads_dir / "alternative.mp3"
            target.write_bytes(b"new audio")
            return str(target), None, new_url

        refund = AsyncMock()
        with (patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.object(review_yandex_import, "review_candidate", return_value="title_mismatch"),
              patch.object(review_yandex_import.fkcensor, "enabled", return_value=False),
              patch.object(review_yandex_import, "download_track_smart", side_effect=download),
              patch.object(review_yandex_import, "fix_audio_tags"),
              patch.object(artist_catalog, "fetch_cover", return_value=(b"image", "image/jpeg")) as fetch_cover,
              patch.object(artist_catalog, "apply_import_cover") as embed,
              patch.object(review_yandex_import, "MP3", return_value=SimpleNamespace(
                  info=SimpleNamespace(bitrate=256000, length=180),
              ))):
            await telegram.process_yandex_import(task, refund)

        track_id = pending["id"]
        track = await database.get_track_by_id(track_id, approved_only=True)
        self.assertEqual((track["source"], track["source_url"], track["media_revision"]), ("hitmo", new_url, 1))
        self.assertEqual(await database.get_user_liked_track_ids(self.admin), [track_id])
        self.assertEqual(task["progress"].track_statuses, {track_id: "approved"})
        self.assertEqual(await database.get_yandex_track_cover_url(track_id), cover)
        fetch_cover.assert_called_once_with("https://avatars.yandex.net/get-music-content/example/300x300")
        embed.assert_called_once_with(track["file_path"], (b"image", "image/jpeg"))
        async with database.get_db() as conn, conn.execute(
            "SELECT track_id, position FROM playlist_tracks WHERE playlist_id = ?", (playlist["id"],),
        ) as cursor:
            self.assertEqual([tuple(row) for row in await cursor.fetchall()], [(track_id, 12)])
        refund.assert_awaited_once()

    async def test_soundcloud_pause_allows_alternative_preparation_without_publication(self):
        from backend import import_runtime

        ids = []
        for source_id in ("101", "102"):
            mp3 = self.path / f"{source_id}.mp3"
            mp3.write_bytes(source_id.encode())
            title = f"Song {source_id}"
            await database.save_yandex_metadata(
                [{"source_id": source_id, "recording": (source_id, title, 180000, "[]", None), "releases": []}],
                None,
            )
            saved = await database.save_yandex_import(
                source_id, self.admin, "Artist", title, 180, None, 0, None,
                audio=(str(mp3), f"https://soundcloud.com/artist/{source_id}", 256, 180),
            )
            ids.append(saved["id"])
        import_runtime.catalog_state().extend_pause("soundcloud", "http_403", 20)
        index = {"101": ("https://example.test/audio", "Song 101")}
        with (redirect_stdout(io.StringIO()),
              patch.object(review_yandex_import, "duration_issue", return_value=None),
              patch.object(review_yandex_import.fkcensor, "_lookup", side_effect=lambda key: (index.get(key), True)),
              patch.object(review_yandex_import, "prepare_hitmo",
                           AsyncMock(return_value=(None, None, "https://hitmo.me/track/7"))) as prepare,
              patch.object(review_yandex_import, "review_candidate") as remote):
            report = await review_yandex_import.run(False, -1, 0, ids=tuple(ids), prepare_alternatives=True)
        self.assertEqual(report["waiting_source"], 2)
        self.assertEqual(report["confirmed"], 0)
        self.assertEqual(report["prepared_alternatives"], {"fkcensor_exact_index_entry": 1, "hitmo_exact_metadata": 1})
        self.assertEqual(report["pending_yandex"], 2)
        prepare.assert_awaited_once()
        remote.assert_not_called()

    async def test_yandex_default_flow_holds_hitmo_during_soundcloud_pause(self):
        with (patch.object(downloader, "download_track_from_youtube",
                           AsyncMock(return_value=(None, "http_403_cooldown", None))),
              patch.object(downloader, "download_from_hitmo", AsyncMock()) as hitmo):
            result = await downloader.download_track_smart(
                {"artist": "Artist", "title": "Song", "duration": 180}, hold_on_soundcloud=True,
            )
        self.assertEqual(result, (None, "SoundCloud: http_403_cooldown", None))
        hitmo.assert_not_awaited()

    async def test_bot_reserve_publishes_once_and_persists_source_wait(self):
        import bot as telegram
        from backend import import_runtime

        await database.save_yandex_metadata(
            [{"source_id": ident, "recording": (ident, f"Song {ident}", 180000, "[]", None), "releases": []}
             for ident in ("101", "102")], None,
        )
        playlist = await database.create_user_playlist(self.admin, "Reserve test")
        starting_points = (await database.get_user(42))["points"]
        before = {}
        downloads = []
        audio = self.path / "reserved-hitmo.mp3"
        audio.write_bytes(b"test fixture")

        async def search(track, *, apply, reward_for, **options):
            self.assertTrue(apply)
            if options.get("soundcloud_only"):
                before[track["source_id"]] = track
                if track["source_id"] == "102":
                    import_runtime.catalog_state().extend_pause("soundcloud", "http_403", 120)
                    return "deferred:http_403_cooldown"
                return "deferred:http_403"
            if options.get("hitmo_only"):
                downloads.append(track["source_id"])
                approved_id, reward = await database.approve_reviewed_yandex_import(
                    track, replacement=(str(audio), "https://hitmo.me/song/1", 192, 180), reward_for=reward_for,
                )
                self.assertEqual(approved_id, track["id"])
                return "approved_with_hitmo", reward
            return None

        def task(source_id, position):
            return {"source_id": source_id, "title": f"Song {source_id}", "artist": "Artist",
                    "original_duration": 180, "duration_ms": 180000, "cover_url": None,
                    "user_id": self.admin, "pending_playlist_id": playlist["id"], "pending_position": position,
                    "liked_after": None, "progress": telegram.ImportProgress(1, 1, "Reserve test", 1),
                    "import_deadline": telegram.time() + 899, "reserved": 1}

        with (patch.dict(os.environ, {"YANDEX_IMPORT_HITMO_RESERVE": "1"}),
              patch.object(review_yandex_import, "search_replacement", side_effect=search)):
            first, waiting, repeat = task("101", 0), task("102", 1), task("101", 0)
            await telegram.process_yandex_import(first, AsyncMock())
            await telegram.process_yandex_import(waiting, AsyncMock())
            await telegram.process_yandex_import(repeat, AsyncMock())
        self.assertEqual(downloads, ["101"])
        self.assertEqual(first["progress"].points, 0)
        self.assertEqual(repeat["progress"].points, 0)
        first_id = before["101"]["id"]
        waiting_id = before["102"]["id"]
        self.assertEqual(await database.yandex_import_statuses((first_id, waiting_id)),
                         {first_id: "approved", waiting_id: "waiting_source"})
        self.assertIsNone(await database.approve_reviewed_yandex_import(
            before["101"], replacement=(str(audio), "https://soundcloud.com/artist/late", 192, 180),
            reward_for=self.admin,
        ))
        row = await database.get_track_by_id(first_id, approved_only=True)
        self.assertEqual((row["source"], row["source_url"]), ("hitmo", "https://hitmo.me/song/1"))
        self.assertEqual((await database.get_user(42))["points"] - starting_points, 0)

    async def test_hitmo_playlist_with_two_base_versions_and_one_exact_track_has_no_reward(self):
        import bot as telegram

        cases = (
            ("2814", "Kid Cudi, MGMT, Ratatat", "Pursuit Of Happiness (nightmare) (Live)",
             "Kid Cudi, MGMT, Ratatat - Pursuit Of Happiness (nightmare)"),
            ("2798", "The Pharcyde, Hot Chip", "Passin' Me By (Hot Chip Remix)",
             "The Pharcyde, Hot Chip - Passin Me By"),
            ("2801", "Cam’Ron, Juelz Santana", "Oh Boy",
             "Juelz Santana, Cam'Ron - Oh Boy (Album Version (Explicit))"),
        )
        await database.save_yandex_metadata(
            [{"source_id": ident, "recording": (ident, title, 180000, "[]", None), "releases": []}
             for ident, _, title, _ in cases], None,
        )
        await database.give_premium(self.admin, 1)
        playlist = await database.create_user_playlist(self.admin, "Hitmo fixtures")
        points = (await database.get_user(42))["points"]
        host = "https://ru.hitmox.net"
        active = cases[0]
        transfers = []

        def get(_session, url, **options):
            page = "<html>search results</html>" if "/search?" in url else f"<h1>{active[3]}</h1>"
            return SimpleNamespace(status_code=200, url=url, text=page), None

        def download(_session, url, _page, destination, *_args, **_options):
            transfers.append(url)
            destination.write_bytes(url.encode())
            return True, None

        async def soundcloud(_artist, title, *_args, **_options):
            return None, "not_found" if title == "Oh Boy" else "rate_limited", None

        async def import_playlist():
            nonlocal active
            progress = telegram.ImportProgress(1, 1, "Hitmo fixtures", len(cases), yandex=True)
            for position, active in enumerate(cases):
                ident, artist, title, _ = active
                await telegram.process_yandex_import(
                    {"source_id": ident, "artist": artist, "title": title, "original_duration": 180,
                     "duration_ms": 180000, "user_id": self.admin, "pending_playlist_id": playlist["id"],
                     "pending_position": position, "liked_after": None, "reserved": 1,
                     "allow_version_fallback": True, "progress": progress},
                    AsyncMock(),
                )
            return progress

        with (patch.dict(os.environ, {"YANDEX_IMPORT_VERSION_FALLBACK": "1", "YANDEX_IMPORT_HITMO_RESERVE": "1"}),
              patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.object(telegram, "get_audio_info", return_value=(192, 180)),
              patch.object(telegram, "fix_audio_tags"),
              patch.object(review_yandex_import, "fix_audio_tags"),
              patch.object(review_yandex_import, "MP3", return_value=SimpleNamespace(
                  info=SimpleNamespace(bitrate=192000, length=180))),
              patch.object(review_yandex_import.fkcensor, "_lookup", return_value=(None, True)),
              patch.object(downloader, "download_track_from_youtube", side_effect=soundcloud),
              patch.object(hitmo_parser, "_alive_hosts", return_value=[host]),
              patch.object(hitmo_parser, "build_search_queries", return_value=["fixture"]),
              patch.object(hitmo_parser, "_extract_candidates",
                           side_effect=lambda *_: {f"{host}/song/{active[0]}": ""}),
              patch.object(hitmo_parser, "_get", side_effect=get),
              patch.object(hitmo_parser, "_download_candidate", side_effect=download),
              patch.object(hitmo_parser, "validate_audio", return_value=None),
              patch.object(hitmo_parser, "mp3_length", return_value=180),
              patch.object(hitmo_parser.time, "sleep")):
            ident, artist, title, _ = active
            probe = review_yandex_import.ArtistImportMatch(
                artist, title, 180000, confirmed_only=True, allow_version_fallback=True,
            )
            self.assertEqual(await downloader.download_hitmo_for_import(
                artist, title, self.path, 180, candidate_match=probe,
            ), (None, "base_version_available", f"{host}/song/{ident}"))
            self.assertEqual(transfers, [])
            first = await import_playlist()
            second = await import_playlist()

        self.assertEqual((first.points, second.points), (0, 0))
        self.assertEqual((await database.get_user(42))["points"] - points, 0)
        self.assertEqual(len(first.version_warnings), 2)
        self.assertEqual([row["title"] for row in await database.get_playlist_tracks(playlist["id"])],
                         ["Pursuit Of Happiness (nightmare)", "Passin' Me By", "Oh Boy"])
        self.assertIsNone(await database.find_yandex_track("2814"))
        self.assertIsNotNone(await database.find_yandex_track("2801"))

    async def test_premium_version_fallback_keeps_recordings_separate_without_points(self):
        import bot as telegram

        source_id = "191"
        title = "Retry song (Live 2019) (explicit)"
        await database.save_yandex_metadata(
            [{"source_id": source_id, "recording": (source_id, title, 180000, "[]", None),
              "releases": []}], None,
        )
        free = (await database.get_user(43))["id"]
        await database.give_premium(self.admin, 1)
        playlist = await database.create_user_playlist(self.admin, "Fallback versions")
        points = (await database.get_user(42))["points"]

        async def download(track, *, uploads_dir, candidate_match=None, **options):
            if track["title"] != "Retry song":
                return None, "version_label_conflict", None
            self.assertIsNotNone(candidate_match)
            candidate_match.confirmed = True
            uploads_dir.mkdir(parents=True, exist_ok=True)
            audio = uploads_dir / "fallback.mp3"
            audio.write_bytes(b"fallback audio fixture")
            return str(audio), None, "https://soundcloud.com/artist/retry"

        def task(user, destination=None):
            return {"source_id": source_id, "title": title, "artist": "Artist",
                    "original_duration": 180, "duration_ms": 180000, "user_id": user,
                    "pending_playlist_id": destination, "pending_position": 0, "liked_after": None,
                    "progress": telegram.ImportProgress(1, 1, "Fallback", 1),
                    "reserved": 1, "allow_version_fallback": True}

        with (patch.dict(os.environ, {"YANDEX_IMPORT_VERSION_FALLBACK": "1", "YANDEX_IMPORT_HITMO_RESERVE": "0"}),
              patch.object(telegram, "UPLOADS_DIR", self.path),
              patch.object(telegram.fkcensor, "download_replacement", AsyncMock(return_value=(None, None, None))),
              patch.object(telegram, "download_track_smart", side_effect=download) as provider,
              patch.object(telegram, "get_audio_info", return_value=(192, 180)),
              patch.object(telegram, "fix_audio_tags")):
            await telegram.process_yandex_import(task(free), AsyncMock())
            self.assertEqual([call.args[0]["title"] for call in provider.await_args_list], [title])
            first, repeat = task(self.admin, playlist["id"]), task(self.admin, playlist["id"])
            await telegram.process_yandex_import(first, AsyncMock())
            await telegram.process_yandex_import(repeat, AsyncMock())

        tracks = await database.get_playlist_tracks(playlist["id"])
        self.assertEqual([track["title"] for track in tracks], ["Retry song"])
        fallback = await database.get_track_by_id(tracks[0]["id"])
        self.assertEqual(fallback["version_note"], "Original")
        self.assertIsNone(await database.find_yandex_track(source_id))
        self.assertIn("Live 2019", first["progress"].version_warnings[0])
        self.assertEqual((first["progress"].points, repeat["progress"].points), (0, 0))
        self.assertEqual((await database.get_user(42))["points"] - points, 0)

    async def test_yandex_sweeper_preserves_destination_without_points(self):
        import bot as telegram

        source_id = "201"
        await database.save_yandex_metadata(
            [{"source_id": source_id, "recording": (source_id, "Retry song", 180000, "[]", None),
              "releases": []}], None,
        )
        playlist = await database.create_user_playlist(self.admin, "Retry destination")
        saved = await database.save_yandex_import(
            source_id, self.admin, "Artist", "Retry song", 180, playlist["id"], 3, None,
            audio=("", None, 0, 0),
        )
        await database.save_yandex_import_wait(saved["id"], "timeout", telegram.time() - 1)
        points = (await database.get_user(42))["points"]
        audio = self.path / "retry.mp3"
        audio.write_bytes(b"retry audio fixture")
        queue = asyncio.Queue()

        async def search(track, *, reward_for, **options):
            if not options.get("soundcloud_only"):
                return None
            published_id, reward = await database.approve_reviewed_yandex_import(
                track, replacement=(str(audio), "https://soundcloud.com/artist/retry", 192, 180),
                reward_for=reward_for,
            )
            self.assertEqual(published_id, saved["id"])
            return "approved_with_soundcloud", reward

        with (patch.dict(os.environ, {"YANDEX_IMPORT_HITMO_RESERVE": "1"}),
              patch.object(telegram, "download_queue", queue),
              patch.object(review_yandex_import, "search_replacement", side_effect=search) as replacement):
            sweeper = asyncio.create_task(telegram.yandex_import_sweeper())
            try:
                task = await asyncio.wait_for(queue.get(), timeout=5)
            finally:
                sweeper.cancel()
                await asyncio.gather(sweeper, return_exceptions=True)
            self.assertIsNone(task["pending_playlist_id"])
            await telegram.process_swept_yandex_import(task)
            await telegram.process_swept_yandex_import(task)
            self.assertEqual(replacement.await_count, 2)

        self.assertEqual((await database.get_track_by_id(saved["id"]))["status"], "approved")
        self.assertEqual([track["id"] for track in await database.get_playlist_tracks(playlist["id"])],
                         [saved["id"]])
        self.assertEqual((await database.get_user(42))["points"] - points, 0)

    async def test_hitmo_reserve_needs_validated_audio_and_expired_soundcloud_window(self):
        from backend import import_runtime

        ids = []
        for source_id in ("101", "102"):
            mp3 = self.path / f"{source_id}.mp3"
            mp3.write_bytes(source_id.encode())
            title = f"Song {source_id}"
            await database.save_yandex_metadata(
                [{"source_id": source_id, "recording": (source_id, title, 180000, "[]", None), "releases": []}], None,
            )
            saved = await database.save_yandex_import(
                source_id, self.admin, "Artist", title, 180, None, 0, None,
                audio=(str(mp3), f"https://soundcloud.com/artist/{source_id}", 256, 180),
            )
            ids.append(saved["id"])

        async def search(track, *, apply, fkcensor_only=False, hitmo_only=False, **options):
            self.assertFalse(apply)
            if hitmo_only and track["id"] == ids[0]:
                return "eligible_with_hitmo"
            return None

        import_runtime.catalog_state().extend_pause("soundcloud", "http_403", 120)
        with (redirect_stdout(io.StringIO()),
              patch.object(review_yandex_import, "duration_issue", return_value=None),
              patch.object(review_yandex_import.fkcensor, "_lookup", return_value=(None, True)),
              patch.object(review_yandex_import, "prepare_hitmo",
                           AsyncMock(return_value=(None, None, "https://hitmo.me/track/7"))),
              patch.object(review_yandex_import, "search_replacement", side_effect=search)):
            report = await review_yandex_import.run(False, -1, 0, ids=tuple(ids), reserve_hitmo=True,
                                                    wall_limit=2, retry_window=2)
            with patch.object(review_yandex_import, "soundcloud_retry_at", return_value=0):
                within_window = await review_yandex_import.run(
                    False, -1, 0, ids=tuple(ids), reserve_hitmo=True, wall_limit=2, retry_window=2,
                )
        self.assertEqual(report["reserve_decisions"], {ids[0]: "eligible_with_hitmo"})
        self.assertEqual(report["waiting_source"], 1)
        self.assertEqual(report["confirmed"], 1)
        self.assertEqual(report["pending_yandex"], 2)
        self.assertEqual(within_window["reserve_decisions"], {})
        self.assertEqual(within_window["waiting_source"], 2)

    def test_soundcloud_429_uses_retry_after_from_wrapped_http_response(self):
        from backend import import_runtime

        match = artist_import.ArtistImportMatch("Artist", "Song", 180000)
        response = SimpleNamespace(status=429, url="https://api-v2.soundcloud.com/secret-path?client_id=secret",
                                   headers={"Retry-After": "73"})
        cause = RuntimeError("provider response")
        cause.response = response
        error = downloader.yt_dlp.utils.DownloadError("HTTP Error 429: Too Many Requests")
        error.__cause__ = cause
        with (patch.object(downloader, "_sc_retry_at", 0),
              patch.object(downloader, "_sc_pause_status", 0),
              patch.object(downloader, "_sc_429_log_at", 0),
              patch.object(downloader, "monotonic", return_value=100),
              patch.object(import_runtime.time, "time", return_value=1000),
              patch.object(downloader.yt_dlp, "YoutubeDL") as client,
              self.assertLogs(downloader.logger, level="WARNING") as logged):
            client.return_value.__enter__.return_value.extract_info.side_effect = error
            result = downloader.inspect_soundcloud_metadata("https://soundcloud.com/artist/song", match)
            self.assertEqual(result, "rate_limited")
            self.assertEqual(downloader.soundcloud_cooldown_remaining(), 73)
            self.assertEqual(import_runtime.catalog_state().read("source-pause:soundcloud"), ("rate_limited", 1073))
        self.assertIn("SoundCloud rate_limited status=429 count=", logged.output[0])
        self.assertNotIn("secret", "\n".join(logged.output))

    def test_soundcloud_api_backoff_and_request_spacing_use_the_same_clock(self):
        from yt_dlp.networking.exceptions import HTTPError

        url = "https://api-v2.soundcloud.com/resolve?client_id=secret"
        response = MagicMock(status=429, reason="Too Many Requests", headers={})
        clock = SimpleNamespace(now=0)
        starts = []

        def pause_for(seconds):
            clock.now += seconds

        def request(_url):
            starts.append(clock.now)
            if len(starts) <= 3:
                raise HTTPError(response)
            return "ok"

        with (patch.dict(os.environ, {"SOUNDCLOUD_API_RPS": "1"}),
              patch.object(downloader, "monotonic", side_effect=lambda: clock.now),
              patch.object(downloader.time, "sleep", side_effect=pause_for),
              patch.object(downloader, "_sc_retry_at", 0),
              patch.object(downloader, "_sc_api_next_request", 0),
              patch.object(downloader, "_sc_api_resume_at", 0),
              patch.object(downloader, "_sc_429_log_at", 0),
              patch.object(downloader, "_sc_429_count", 0),
              patch.object(downloader.yt_dlp, "YoutubeDL") as client,
              self.assertLogs(downloader.logger, level="WARNING") as logs):
            first, second = MagicMock(), MagicMock()
            first.__enter__.return_value = first
            second.__enter__.return_value = second
            first.urlopen.side_effect = second.urlopen.side_effect = request
            client.side_effect = [first, second]
            for _ in range(2):
                with downloader._sc_ydl({}) as ydl:
                    self.assertEqual(ydl.urlopen(url), "ok")
        self.assertEqual(starts, [0, 2, 6, 14, 15])
        self.assertEqual(response.close.call_count, 3)
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("secret", logs.output[0])

    async def test_soundcloud_rate_limit_never_creates_a_hitmo_cache_entry_without_a_probe(self):
        track = {"artist": "Artist", "title": "Song", "duration": 180}
        key = (database.norm_key("Artist"), database.norm_key("Song"), "hitmo")
        with (patch.object(downloader, "download_track_from_youtube",
                           AsyncMock(return_value=(None, "rate_limited", None))) as soundcloud,
              patch.object(downloader, "download_from_hitmo", AsyncMock(return_value=(None, "not_found", None))) as hitmo):
            self.assertEqual(await downloader.download_track_smart(track, hold_on_soundcloud=True),
                             (None, "rate_limited", None))
            hitmo.assert_not_awaited()
            self.assertFalse(await database.is_in_negative_cache(*key))
            self.assertEqual(await downloader.download_track_smart(track), (None, "rate_limited", None))
            hitmo.assert_awaited_once()
            self.assertTrue(await database.is_in_negative_cache(*key))
            self.assertEqual(await downloader.download_track_smart(track), (None, "rate_limited", None))
            hitmo.assert_awaited_once()
            soundcloud.return_value = (None, "not_found", None)
            self.assertEqual(await downloader.download_track_smart(track), (None, "negative_cache_hit", None))
            self.assertEqual(await downloader.download_track_smart(dict(track, title="Another Song")),
                             (None, "hitmo_not_found", None))

    async def test_yandex_reserve_prioritizes_rate_limit_over_cached_hitmo_miss(self):
        import bot as telegram

        source_id = "193"
        await database.save_yandex_metadata(
            [{"source_id": source_id, "recording": (source_id, "Song", 180000, "[]", None), "releases": []}], None,
        )
        task = {"source_id": source_id, "title": "Song", "artist": "Artist", "original_duration": 180,
                "duration_ms": 180000, "user_id": self.admin, "pending_playlist_id": None,
                "pending_position": 0, "liked_after": None, "reserved": 1, "import_deadline": 990,
                "progress": telegram.ImportProgress(1, 1, "Test", 1, yandex=True)}
        with (patch.dict(os.environ, {"YANDEX_IMPORT_HITMO_RESERVE": "1"}),
              patch.object(telegram, "time", return_value=1000),
              patch.object(review_yandex_import, "soundcloud_retry_at", side_effect=[0, 1100]),
              patch.object(review_yandex_import, "search_replacement",
                           AsyncMock(side_effect=[None, "deferred:rate_limited", "deferred:negative_cache_hit"])) as source):
            await telegram.process_yandex_import(task, AsyncMock())
        self.assertTrue(source.await_args.kwargs["hitmo_only"])
        track_id, = task["progress"].track_statuses
        self.assertEqual(await database.get_yandex_import_wait(track_id),
                         {"reason": "soundcloud:rate_limited", "retry_at": 1300})
        progress = task["progress"]
        progress.processed = progress.total
        with patch.object(progress, "edit", AsyncMock()) as edit:
            await progress.update()
        self.assertIn("Лимит SoundCloud: 1", edit.await_args.args[0])
        self.assertNotIn("Не найдены на Hitmo", edit.await_args.args[0])

    def test_soundcloud_metadata_pauses_only_after_three_distinct_forbidden_links(self):
        match = artist_import.ArtistImportMatch("Artist", "Song", 180000)
        def inspect(number):
            return downloader.inspect_soundcloud_metadata(f"https://soundcloud.com/artist/{number}", match)

        with (patch.object(downloader, "_sc_retry_at", 0),
              patch.object(downloader, "_sc_metadata_forbidden_urls", set()),
              patch.object(downloader.yt_dlp, "YoutubeDL") as client):
            extract = client.return_value.__enter__.return_value.extract_info
            forbidden = downloader.yt_dlp.utils.DownloadError("HTTP Error 403: Forbidden")
            extract.side_effect = [forbidden, forbidden, {"title": "Song", "artist": "Artist"},
                                   forbidden, forbidden, forbidden, forbidden]
            self.assertEqual([inspect(n) for n in (1, 2, 3)], ["http_403", "http_403", "match"])
            self.assertEqual([inspect(n) for n in (4, 4, 5, 6, 7)],
                             ["http_403", "http_403", "http_403", "http_403", "cooldown"])
            self.assertEqual(extract.call_count, 7)

    async def test_soundcloud_metadata_retries_after_cooldown_and_reports_true_mismatch(self):
        url = "https://soundcloud.com/artist/track"
        match = artist_import.ArtistImportMatch("Artist", "Song", 180000)
        now = 100
        with (patch.object(downloader, "monotonic", side_effect=lambda: now),
              patch.object(downloader, "_sc_retry_at", 0),
              patch.object(downloader.yt_dlp, "YoutubeDL") as client):
            extract = client.return_value.__enter__.return_value.extract_info
            extract.side_effect = [
                downloader.yt_dlp.utils.DownloadError("HTTP Error 429: Too Many Requests"),
                {"title": "Different Song", "artist": "Artist"},
                {"title": "Song", "artist": "Artist"},
            ]
            self.assertEqual(downloader.inspect_soundcloud_metadata(url, match), "rate_limited")
            self.assertIsNone(downloader.check_soundcloud_metadata(url, match))
            extract.assert_called_once()
            now += downloader.SC_COOLDOWN_SECONDS
            self.assertFalse(downloader.check_soundcloud_metadata(url, match))
            self.assertTrue(downloader.check_soundcloud_metadata(url, match))

    async def test_artist_import_retains_old_metadata_review_when_replacement_is_missing(self):
        self.batch()
        item = await artist_import.claim()

        async def soundcloud(song, *, uploads_dir, **options):
            self.assertNotIn("validate_match", options)
            path = uploads_dir / "sc.mp3"
            path.write_bytes(b"recording")
            return str(path), None, "https://soundcloud.com/artist/song"

        with (patch.dict(os.environ, {"FKCENSOR_IMPORT_ENABLED": "1"}),
              patch.object(artist_import.fkcensor, "download_replacement", AsyncMock(
                  return_value=(None, "not_listed", None))),
              patch.object(artist_import, "download_track_smart", side_effect=soundcloud),
              patch.object(artist_import, "prepare_audio",
                           side_effect=lambda path, item, source, url: artist_import.AudioCandidate(
                               str(path), source, url, 256, 171, 171000))):
            await artist_import.search_audio(item)
        candidate = await artist_import.get_item(item["id"])
        self.assertEqual((candidate["state"], candidate["audio_source"]), ("found", "SoundCloud"))

    async def test_artist_import_stages_exact_yandex_audio_after_other_sources_miss(self):
        self.batch()
        item = await artist_import.claim()
        url = f"https://music.yandex.ru/track/{item['source_id']}"

        async def direct(track, *, uploads_dir):
            self.assertEqual(track["source_id"], item["source_id"])
            path = uploads_dir / "yandex.mp3"
            path.write_bytes(b"recording")
            return {"path": str(path), "url": url, "source_provider": "yandex_direct"}

        with (patch.object(artist_import.fkcensor, "download_replacement", AsyncMock(
                  return_value=(None, "not_listed", None))),
              patch.object(artist_import, "download_track_smart", AsyncMock(
                  return_value=(None, "SoundCloud: not_found; Hitmo: not_found", None))),
              patch.object(artist_import, "search_yandex_direct", side_effect=direct) as fallback,
              patch.object(artist_import, "prepare_audio",
                           side_effect=lambda path, item, source, url: artist_import.AudioCandidate(
                               str(path), source, url, 256, 180, 180000))):
            await artist_import.search_audio(item)
        fallback.assert_awaited_once()
        staged = await artist_import.get_item(item["id"])
        self.assertEqual((staged["state"], staged["audio_source"], staged["source_url"]),
                         ("found", "yandex_direct", url))

    async def test_artist_import_stages_replacement_in_existing_review_queue(self):
        self.batch()
        item = await artist_import.claim()
        url = "https://raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/101"

        async def download(track_id, title, duration_ms, destination):
            destination.write_bytes(b"replacement")
            return str(destination), None, url

        with (patch.object(artist_import.fkcensor, "download_replacement", side_effect=download),
              patch.object(artist_import, "prepare_audio",
                           side_effect=lambda path, item, source, url: artist_import.AudioCandidate(
                               str(path), source, url, 256, 180, 180000)),
              patch.object(artist_import, "download_track_smart", AsyncMock()) as fallback):
            await artist_import.search_audio(item)
        fallback.assert_not_awaited()
        staged = await artist_import.get_item(item["id"])
        self.assertEqual((staged["state"], staged["audio_source"], staged["source_url"]),
                         ("found", "FkCensorData", url))

    async def test_different_versions_use_distinct_recordings(self):
        studio = source_track(101, "Песня")
        live = source_track(102, "Песня", version="Live")
        source = ArtistSource([release(10, [[studio, live]])], [studio, live])
        old = await self.add_library_track("Miyagi", title="Песня", duration=180)
        artist_import.enqueue_plan(self.plan(source))
        candidate = await artist_import.claim()
        self.assertEqual(candidate["source_id"], "102")
        await artist_import.save_search_result(candidate, self.create_audio(candidate, b"live recording"))
        await artist_import.review(candidate["id"], candidate["attempt"], True, self.admin)
        album = await database.get_artist_album("Miyagi", "10")
        self.assertEqual(album["tracks"][0]["id"], old["id"])
        self.assertNotEqual(album["tracks"][1]["id"], old["id"])
        self.assertEqual(album["tracks"][1]["local_title"], "Песня (Live)")
        batch_id = (await artist_import.get_item(candidate["id"]))["batch_id"]
        original = await artist_import.next_review(batch_id, "existing")
        await artist_import.queue_comparison(original["id"], original["attempt"])
        remix = await artist_import.claim()
        await artist_import.save_search_result(remix, self.create_audio(remix, b"remix recording"))
        await artist_import.review(remix["id"], remix["attempt"], True, self.admin, version_label="Remix")
        standalone = await artist_import.get_item(remix["id"])
        self.assertEqual(standalone["state"], "separate")
        self.assertEqual((await database.get_track_by_id(standalone["track_id"]))["title"], "Песня (Remix)")
        self.assertEqual((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"], old["id"])

    async def test_queue_migration_keeps_old_rows_and_can_restart(self):
        _, batch = self.batch()
        old_table = database.ARTIST_IMPORT_ITEMS_TABLE.split("        album_request_id", 1)[0] + """
            UNIQUE(batch_id, source_id)
        )
        """
        async with database.get_db() as conn:
            await conn.execute("ALTER TABLE artist_import_items RENAME TO test_current_items")
            await conn.execute(old_table)
            await conn.execute("""
                INSERT INTO artist_import_items(id, batch_id, source_id, artist, title, state, attempt, file_path)
                VALUES (51, ?, '101', 'Miyagi', 'Песня', 'found', 3, 'old/file.mp3')
            """, (batch,))
            await conn.execute("DROP TABLE test_current_items")
            await conn.commit()
        await database.init_mini_app_schema()
        await database.init_mini_app_schema()
        item = await artist_import.get_item(51)
        self.assertEqual((item["state"], item["attempt"], item["file_path"], item["album_request_id"]),
                         ("found", 3, "old/file.mp3", None))
        async with database.get_db() as conn, conn.execute("PRAGMA foreign_key_check") as cursor:
            self.assertEqual(await cursor.fetchall(), [])

    async def test_album_api_requires_signed_telegram_user(self):
        import hmac
        import time
        from urllib.parse import urlencode

        from httpx import ASGITransport, AsyncClient
        import api

        self.batch()
        auth_date = int(time.time())
        user_data = '{"id":100,"first_name":"Test"}'
        check_string = f"auth_date={auth_date}\nuser={user_data}"
        key = hmac.digest(b"WebAppData", api.TELEGRAM_BOT_TOKEN.encode(), "sha256")
        signature = hmac.digest(key, check_string.encode(), "sha256").hex()
        signed = urlencode(dict(auth_date=auth_date, user=user_data, hash=signature))
        route = "/api/artist_albums/10/contributions?artist=Miyagi"
        async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test") as client:
            self.assertEqual((await client.post(route)).status_code, 401)
            invalid = signed.replace("100", "101")
            self.assertEqual((await client.post(route, headers={"Authorization": f"TWA {invalid}"})).status_code, 401)
            response = await client.post(route, headers={"Authorization": f"TWA {signed}"})
            self.assertEqual(response.status_code, 201, response.text)
        code = response.json()["start"].removeprefix("album_")
        user = await database.get_user(100)
        self.assertIsNone(await album_import.open_request(self.admin, code))
        request = await album_import.open_request(user["id"], code)
        self.assertEqual(request["album_title"], "Релиз 10")

    async def test_existing_recording_with_reordered_credits_skips_download(self):
        first, second = self.collaboration_sources()
        old = await self.add_library_track("SALUKI feat. Miyagi", duration=169)
        first_batch = artist_import.enqueue_plan(self.plan(first))
        self.assertEqual((await artist_import.status(first_batch))[1], {"existing": 1})
        second_batch = artist_import.enqueue_plan(self.plan(second, artist_id="22"))
        self.assertEqual((await artist_import.status(second_batch))[1], {"existing": 1})
        self.assertIsNone(await artist_import.claim())
        self.assertEqual((await database.get_artist_album("SALUKI", "20"))["tracks"][0]["id"], old["id"])

    async def test_coartist_import_does_not_download_another_copy_while_under_review(self):
        first, second = self.collaboration_sources()
        artist_import.enqueue_plan(self.plan(first))
        item = await artist_import.claim()
        await artist_import.save_search_result(item, self.create_audio(item))
        other_batch = artist_import.enqueue_plan(self.plan(second, artist_id="22"))
        batch, counts = await artist_import.status(other_batch)
        self.assertEqual((batch["waiting_for_review"], counts), (1, {"queued": 1}))
        self.assertIsNone(await artist_import.claim())
        await artist_import.review(item["id"], item["attempt"], True, self.admin)
        self.assertEqual((await artist_import.status(other_batch))[1], {"existing": 1})

    async def test_linking_existing_solo_credit_reuses_audio_in_both_imports(self):
        first, second = self.collaboration_sources()
        old = await self.add_library_track("Miyagi")
        unrelated = await self.add_library_track("Другой артист")
        first_batch = artist_import.enqueue_plan(self.plan(first))
        second_batch = artist_import.enqueue_plan(self.plan(second, artist_id="22"))
        self.assertIsNone((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"])

        rejected = await artist_import.claim()
        await artist_import.save_search_result(rejected, None, "not_found")
        await artist_import.review(rejected["id"], rejected["attempt"], False, self.admin)
        rejected = await artist_import.get_item(rejected["id"])
        staged = await artist_import.claim()
        candidate = self.create_audio(staged, b"duplicate candidate")
        await artist_import.save_search_result(staged, candidate)
        self.assertEqual([t["id"] for t in await artist_import.duplicate_candidates(rejected)], [old["id"]])
        message = SimpleNamespace(chat=SimpleNamespace(id=42), text="Панель",
                                  edit_text=AsyncMock(), answer_audio=AsyncMock())
        await artist_import_bot.review_card(message, rejected)
        self.assertEqual(message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text,
                         "Проверить трек из базы")
        await artist_import_bot.show_existing_track(message, rejected["id"], rejected["attempt"])
        self.assertEqual(message.answer_audio.await_args.args[0].path, Path(old["file_path"]))
        with self.assertRaisesRegex(ValueError, "не подходит"):
            await artist_import.review(rejected["id"], rejected["attempt"], True, self.admin,
                                       existing_track_id=unrelated["id"])
        result = await artist_import.review(rejected["id"], rejected["attempt"], True, self.admin,
                                            existing_track_id=old["id"])
        self.assertTrue(result["reused"])
        for batch_id, name, album_id in ((first_batch, "Miyagi", "10"), (second_batch, "SALUKI", "20")):
            self.assertEqual((await artist_import.status(batch_id))[1], {"existing": 1})
            self.assertEqual((await database.get_artist_album(name, album_id))["tracks"][0]["id"], old["id"])
        self.assertFalse(Path(candidate.path).exists())
        self.assertTrue(Path(old["file_path"]).exists())
        self.assertEqual([t["id"] for t in (await database.get_artist_tracks("SALUKI"))[0]], [old["id"]])
        self.assertFalse(await artist_import.save_search_result(staged, None, "error"))
        async with database.get_db() as conn, conn.execute("SELECT COUNT(*) FROM tracks") as cursor:
            self.assertEqual((await cursor.fetchone())[0], 2)

    async def test_approval_reuses_matching_audio_url_when_tags_and_credits_differ(self):
        first, _ = self.collaboration_sources()
        url = "https://soundcloud.com/artist/lagernaya"
        old = await self.add_library_track("Miyagi", source_url=url)
        batch_id = artist_import.enqueue_plan(self.plan(first))
        item = await artist_import.claim()
        audio = self.create_audio(item, b"same source with fresh tags")
        audio.url, audio.duration = url, 174
        await artist_import.save_search_result(item, audio)
        result = await artist_import.review(item["id"], item["attempt"], True, self.admin)
        self.assertTrue(result["reused"])
        self.assertEqual((await artist_import.status(batch_id))[1], {"existing": 1})
        self.assertEqual((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"], old["id"])
        self.assertFalse(Path(audio.path).exists())

    async def test_job_merge_search_review_and_catalog_refresh(self):
        source, batch_id = self.batch()
        self.assertEqual(await database.get_artist_albums("Miyagi"), [
            {"album_id": "10", "title": "Релиз 10", "year": 2024, "release_type": "album",
             "has_cover": 0, "track_count": 2, "available_count": 0, "source": "yandex"},
            {"album_id": "20", "title": "Релиз 20", "year": 2024, "release_type": "album",
             "has_cover": 0, "track_count": 1, "available_count": 0, "source": "yandex"},
        ])
        self.assertEqual((await artist_import.status(batch_id))[1], {"queued": 3})
        self.assertEqual(artist_import.enqueue_plan(self.plan(source)), batch_id)
        self.assertEqual((await artist_import.status(batch_id))[1], {"queued": 3})
        first = await artist_import.claim()
        self.assertEqual(first["title"], "Первая (Explicit)")
        self.assertEqual(await database.get_pending_tracks(), [])
        with self.assertRaises(ValueError):
            await artist_import.review(first["id"], first["attempt"], True, self.admin)

        async def search(data, *, uploads_dir, prefer_uncensored, add_fallback_cover):
            self.assertTrue(prefer_uncensored)
            self.assertFalse(add_fallback_cover)
            self.assertEqual(data, {"title": "Первая (Explicit)", "artist": "Miyagi", "duration": 180})
            audio = uploads_dir / "downloaded.mp3"
            audio.write_bytes(b"first audio")
            return str(audio), None, "https://soundcloud.com/artist/track"

        with patch.object(artist_import, "download_track_smart", side_effect=search), \
                patch.object(artist_import, "prepare_audio",
                             side_effect=lambda path, item, provider, url:
                             artist_import.AudioCandidate(str(path), provider, url, 320, 180)):
            await artist_import.search_audio(first)
        found = await artist_import.next_review(batch_id, "found")
        self.assertEqual(found["audio_source"], "SoundCloud")
        self.assertTrue(Path(found["file_path"]).is_file())
        self.assertEqual((await database.get_artist_tracks("Miyagi"))[1]["track_count"], 0)
        self.assertEqual((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"], None)

        await artist_import.review(found["id"], found["attempt"], True, self.admin)
        with self.assertRaises(ValueError):
            await artist_import.review(found["id"], found["attempt"], True, self.admin)
        published = await artist_import.get_item(found["id"])
        track = await database.get_track_by_id(published["track_id"], approved_only=True)
        self.assertTrue(Path(track["file_path"]).is_file())
        self.assertEqual(track["source_url"], "https://soundcloud.com/artist/track")
        self.assertEqual(track["import_source"], "yandex_artist")
        for album_id in ("10", "20"):
            self.assertEqual((await database.get_artist_album("Miyagi", album_id))["tracks"][0]["id"], track["id"])

        second = await artist_import.claim()
        self.assertEqual(second["title"], "Вторая (Live)")
        await artist_import.save_search_result(second, None, "wrong_version")
        with self.assertRaises(ValueError):
            await artist_import.review(second["id"], second["attempt"], True, self.admin)
        manual = self.create_audio(second, b"manual audio", "Telegram")
        await artist_import.replace_candidate(second, manual)
        with self.assertRaises(ValueError):
            await artist_import.review(second["id"], second["attempt"], True, self.admin)
        replacement = await artist_import.get_item(second["id"])
        await artist_import.review(replacement["id"], replacement["attempt"], False, self.admin)
        self.assertFalse(Path(manual.path).exists())

        extra = await artist_import.claim()
        self.assertEqual(extra["artist"], "Гость, Miyagi")
        await artist_import.save_search_result(extra, self.create_audio(extra, b"guest audio"))
        await artist_import.review(extra["id"], extra["attempt"], True, self.admin)
        self.assertEqual((await database.get_artist_tracks("Miyagi"))[1]["track_count"], 2)

        refreshed = artist_import.enqueue_plan(self.plan(source))
        self.assertEqual(refreshed, batch_id)
        self.assertEqual((await artist_import.status(batch_id))[1], {"approved": 2, "rejected": 1})
        # The original metadata CLI also retains the manually reviewed link.
        with redirect_stdout(io.StringIO()):
            code = artist_catalog.main(
                ["--db", database.DB_PATH, "--local-artist", "Miyagi", "--delay", "0", "--apply"],
                client_factory=lambda: source,
            )
        self.assertEqual(code, 0)
        self.assertEqual((await database.get_artist_album("Miyagi", "20"))["tracks"][0]["id"], track["id"])

    async def test_pause_missing_retry_and_stale_worker(self):
        _, batch_id = self.batch()
        await artist_import.control_batch(batch_id, "pause")
        self.assertIsNone(await artist_import.claim())
        await artist_import.control_batch(batch_id, "resume")
        first = await artist_import.claim()
        await artist_import.save_search_result(first, None, "not_found")
        self.assertEqual((await artist_import.next_review(batch_id, "missing"))["id"], first["id"])
        await artist_import.control_batch(batch_id, "retry")
        second_attempt = await artist_import.claim()
        self.assertEqual(second_attempt["id"], first["id"])
        self.assertNotEqual(second_attempt["attempt"], first["attempt"])
        self.assertFalse(await artist_import.save_search_result(first, None, "error"))
        async with database.get_db() as conn:
            await conn.execute("UPDATE artist_import_items SET lease_until = 0 WHERE id = ?", (first["id"],))
            await conn.commit()
        resumed = await artist_import.claim()
        self.assertEqual(resumed["id"], first["id"])
        self.assertFalse(await artist_import.save_search_result(second_attempt, None, "error"))
        self.assertTrue(await artist_import.save_search_result(resumed, None, "not_found"))

    async def test_moderator_can_try_hitmo_instead_of_soundcloud(self):
        _, batch_id = self.batch()
        first = await artist_import.claim()
        audio = self.create_audio(first)
        await artist_import.save_search_result(first, audio)
        self.assertEqual(await artist_import.search_hitmo_instead(first["id"], first["attempt"]), batch_id)
        self.assertFalse(Path(audio.path).exists())
        with self.assertRaises(ValueError):
            await artist_import.review(first["id"], first["attempt"], True, self.admin)
        job = await artist_import.claim()
        with patch.object(artist_import, "download_track_smart", new_callable=AsyncMock) as automatic, \
                patch.object(artist_import, "download_from_hitmo", new_callable=AsyncMock,
                             return_value=(None, "not_found", None)) as hitmo:
            await artist_import.search_audio(job)
            automatic.assert_not_awaited()
            hitmo.assert_awaited_once()
        self.assertEqual((await artist_import.get_item(first["id"]))["state"], "missing")

    async def test_sources_are_ordered_for_catalog_import(self):
        expected = {"artist": "Miyagi", "title": "Песня", "duration": 180}
        with patch.object(downloader, "download_track_from_youtube", new_callable=AsyncMock) as soundcloud, \
                patch.object(downloader, "download_from_hitmo", new_callable=AsyncMock) as hitmo, \
                patch.object(downloader, "ensure_track_has_cover"):
            soundcloud.return_value = ("sc.mp3", None, "https://soundcloud.com/a/b")
            self.assertEqual((await downloader.download_track_smart(expected, prefer_uncensored=True))[0], "sc.mp3")
            hitmo.assert_not_awaited()
            soundcloud.return_value = (None, "not_found", None)
            hitmo.return_value = ("hitmo.mp3", None, "https://hitmo.me/track/7")
            self.assertEqual((await downloader.download_track_smart(expected, prefer_uncensored=True))[0], "hitmo.mp3")
            self.assertTrue(soundcloud.await_args.kwargs["prefer_uncensored"])
            self.assertTrue(hitmo.await_args.kwargs["prefer_uncensored"])

        self.assertTrue(hitmo_parser.has_censored_label("Песня (clean edit)", "Песня"))
        self.assertFalse(hitmo_parser.has_censored_label("Песня (Clean)", "Песня (Clean)"))
        self.assertFalse(hitmo_parser.has_censored_label("Песня (Radio Edit)", "Песня (Radio Edit)"))
        self.assertTrue(hitmo_parser.has_censored_label("Песня с запиками", "Песня"))
        self.assertFalse(hitmo_parser.has_censored_label("Песня без запиков", "Песня"))
        entries = [{"url": "https://music.yandex.ru/track/5", "title": "Песня", "duration": 180},
                   {"url": "https://soundcloud.com/a/clean", "title": "Песня (Clean)", "duration": 180},
                   {"url": "https://soundcloud.com/a/explicit", "title": "Песня без цензуры", "duration": 180}]
        with patch.object(downloader, "build_search_queries", return_value=["search"]), \
                patch.object(downloader, "_sc_search", return_value=entries), \
                patch.object(downloader, "_sc_candidate_ok", return_value=True), \
                patch.object(downloader, "TRUSTED_FILE", self.path / "no-trusted-file"):
            self.assertEqual(list(downloader._iter_matches("Miyagi", "Песня", 180, True)),
                             ["https://soundcloud.com/a/explicit"])
        session = MagicMock()
        redirect = session.get.return_value.__enter__.return_value
        redirect.is_redirect = True
        redirect.headers = {"Location": "https://audio.music.yandex.net/song.mp3"}
        with self.assertRaises(ValueError), hitmo_parser._open_mp3(session, "https://hitmo.me/audio.mp3", True):
            self.fail("The Yandex URL should have been rejected before requesting it")
        self.assertEqual(session.get.call_count, 1)

    async def test_soundcloud_uses_public_track_url_when_available(self):
        entry = {
            "url": "https://api.soundcloud.com/tracks/soundcloud%3Atracks%3A1350366934",
            "webpage_url": "https://soundcloud.com/thugnamedfriendly/loyalty-above-money",
            "title": "Loyalty Above Money", "duration": 180,
        }
        with patch.object(downloader, "build_search_queries", return_value=["search"]), \
                patch.object(downloader, "_sc_search", return_value=[entry]), \
                patch.object(downloader, "_sc_candidate_ok", return_value=True), \
                patch.object(downloader, "TRUSTED_FILE", self.path / "no-trusted-file"):
            urls = list(downloader._iter_matches("FRIENDLY THUG 52 NGG", entry["title"], 180, True))
        self.assertEqual(urls, [entry["webpage_url"]])

    async def test_soundcloud_403_uses_hitmo_during_cooldown_then_retries(self):
        from backend import import_runtime

        urls = [f"https://soundcloud.com/artist/track-{i}" for i in range(3)]
        song = {"artist": "Артист", "title": "Песня", "duration": 180}
        now = 100
        with patch.object(downloader, "monotonic", side_effect=lambda: now), \
                patch.object(import_runtime.time, "time", side_effect=lambda: now), \
                patch.object(downloader, "_sc_retry_at", 0), \
                patch.object(downloader, "_iter_matches", side_effect=lambda *args: iter(urls)) as match, \
                patch.object(downloader, "_download_candidate") as download, \
                patch.object(downloader, "download_from_hitmo", new_callable=AsyncMock,
                             return_value=("hitmo.mp3", None, "https://hitmo.me/track/7")) as hitmo, \
                patch.object(downloader, "ensure_track_has_cover"):
            download.side_effect = downloader.SoundCloudForbidden("HTTP Error 403: Forbidden")
            self.assertEqual((await downloader.download_track_smart(song, uploads_dir=self.path))[0], "hitmo.mp3")
            self.assertEqual(download.call_count, 2)

            self.assertEqual((await downloader.download_track_smart(song, uploads_dir=self.path))[0], "hitmo.mp3")
            match.assert_called_once()
            self.assertEqual(download.call_count, 2)
            self.assertEqual(hitmo.await_count, 2)

            now += downloader.SC_COOLDOWN_SECONDS
            download.side_effect = [downloader.SoundCloudForbidden("HTTP Error 403"), "soundcloud.mp3"]
            result = await downloader.download_track_smart(song, uploads_dir=self.path)
            self.assertEqual(result, ("soundcloud.mp3", None, urls[1]))
            self.assertFalse(downloader._sc_in_cooldown())
            self.assertEqual(hitmo.await_count, 2)

    async def test_soundcloud_search_403_skips_repeated_queries(self):
        with patch.object(downloader, "_sc_retry_at", 0), \
                patch.object(downloader, "TRUSTED_FILE", self.path / "no-trusted-file"), \
                patch.object(downloader, "build_search_queries", return_value=["first", "second"]), \
                patch.object(downloader.yt_dlp, "YoutubeDL") as client:
            extract = client.return_value.__enter__.return_value.extract_info
            extract.side_effect = RuntimeError("Unable to download JSON metadata: HTTP Error 403: Forbidden")
            result = await downloader.download_track_from_youtube("Artist", "Song", uploads_dir=self.path)
            self.assertEqual(result, (None, "forbidden", None))
            extract.assert_called_once()
            self.assertTrue(downloader._sc_in_cooldown())

    async def test_command_is_admin_only_and_preview_does_not_enqueue(self):
        source, _ = self.batch()
        plan = self.plan(source)
        message = SimpleNamespace(from_user=SimpleNamespace(id=42), chat=SimpleNamespace(type="private"),
                                  answer=AsyncMock())
        progress = SimpleNamespace(edit_text=AsyncMock())
        message.answer.return_value = progress
        command = SimpleNamespace(args="https://music.yandex.ru/artist/11")
        with patch.object(artist_import_bot, "ADMIN_ID", 99), patch.object(artist_import, "read_plan") as read:
            await artist_import_bot.command_import(message, command)
            read.assert_not_called()
        self.addCleanup(artist_import_bot.DRAFT.clear)
        with patch.object(artist_import_bot, "ADMIN_ID", 42), \
                patch.object(artist_import, "read_plan", return_value=plan), \
                patch.object(artist_import, "enqueue_plan") as enqueue:
            await artist_import_bot.command_import(message, command)
            enqueue.assert_not_called()
        self.assertIn("Релизов: 2 · записей: 3", progress.edit_text.await_args.args[0])
        buttons = progress.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0]
        self.assertTrue(buttons[0].callback_data.startswith("yaimp:confirm:"))
