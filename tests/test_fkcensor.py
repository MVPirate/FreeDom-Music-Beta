import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mutagen.id3 import APIC, ID3
from PIL import Image

from backend import artist_catalog, database, downloader, fkcensor
from backend.artist_catalog_store import ArtistImportMatch, requires_exact_metadata


TEMPLATE = "raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/%%"


class ReplacementTests(unittest.TestCase):
    def test_yandex_cover_replaces_audio_provider_cover(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audio.mp3"
            tags = ID3()
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="third-party", data=b"wrong cover"))
            tags.save(path)
            image = io.BytesIO()
            Image.new("RGB", (8, 8), "red").save(image, format="PNG")
            artist_catalog.apply_import_cover(str(path), (image.getvalue(), "image/png"))
            self.assertEqual([cover.desc for cover in ID3(path).getall("APIC")], ["Cover"])
            artist_catalog.apply_import_cover(str(path), None)
            self.assertEqual(ID3(path).getall("APIC"), [])

    def test_index_keeps_exact_ids_and_explicit_storage_precedence(self):
        index = {"sources": [{"tracksStorages": [{
            "urlTemplate": TEMPLATE,
            "trackIds": [101, {"id": 102, "v": 42}, 103],
            "tracks": {"101": 301, "103": "https://example.com/audio.mp3"},
        }]}]}
        result = fkcensor._parse_index(index)
        self.assertEqual(result["101"][0], "https://" + TEMPLATE.replace("%%", "301"))
        self.assertTrue(result["102"][0].endswith("/102?v=42"))
        self.assertTrue(result["103"][0].endswith("/103"))
        self.assertNotIn("301", result)

    def test_recordings_require_metadata_and_a_supported_audio_entry(self):
        metadata = {"title": "Song", "version": "Live", "artists": [{"id": 7, "name": "Artist"}]}
        index = {"sources": [{"tracks": {"101": metadata, "102": metadata, "103": metadata},
                              "albums": {"20": {"coverUri": "avatars.yandex.net/get-music-content/example/%%",
                                                "volumes": [[{"id": 101}, 102]]}},
                              "tracksStorages": [{"urlTemplate": TEMPLATE, "trackIds": [
                                  {"id": 101, "durationMs": 180000}, 102,
                              ]}]}]}
        recordings = {}
        entries = fkcensor._parse_index(index, recordings)
        self.assertEqual(entries["101"][1], "Song (Live)")
        self.assertEqual(recordings, {
            "101": fkcensor.ReplacementRecording("Song", (("7", "Artist"),), 180000, "Live",
                                                 "https://avatars.yandex.net/get-music-content/example/300x300"),
        })

    def test_missing_or_unconfirmed_version_is_not_downloaded(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "candidate.mp3"
            with patch.object(fkcensor, "_lookup", return_value=(None, True)):
                self.assertEqual(fkcensor._download("101", "Song", 180000, target)[1], "not_listed")
            url = "https://" + TEMPLATE.replace("%%", "101")
            with (patch.object(fkcensor, "_lookup", return_value=((url, "Song (Clean)"), True)),
                  patch.object(fkcensor._opener, "open") as fetch):
                self.assertEqual(fkcensor._download("101", "Song", 180000, target)[1], "unconfirmed_version")
            fetch.assert_not_called()

    def test_only_decodable_audio_within_duration_tolerance_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "candidate.mp3"
            url = "https://" + TEMPLATE.replace("%%", "101")
            lookup = ((url, None), True)
            with (patch.object(fkcensor, "_lookup", return_value=lookup),
                  patch.object(fkcensor._opener, "open", side_effect=lambda *a, **k: io.BytesIO(b"audio")),
                  patch.object(fkcensor, "MP3") as probe,
                  patch.object(fkcensor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as decode):
                probe.return_value.info.length = 187.001
                self.assertEqual(fkcensor._download("101", "Song", 180000, target)[1], "duration_difference")
                self.assertFalse(target.exists())
                decode.assert_not_called()
                probe.return_value.info.length = 187
                self.assertEqual(fkcensor._download("101", "Song", 180000, target), (str(target), None, url))
                self.assertTrue(target.is_file())
                decode.return_value = subprocess.CompletedProcess([], 1)
                self.assertEqual(fkcensor._download("101", "Song", 180000, target)[1], "invalid_audio")
                self.assertFalse(target.exists())


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(database, "DB_PATH", str(Path(directory.name) / "music.db")))
        await database.init_db()

    async def test_invalid_soundcloud_candidate_falls_through_to_hitmo(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = Path(directory) / "sc.mp3", Path(directory) / "hitmo.mp3"
            first.touch()
            second.touch()
            with (patch.object(downloader, "download_track_from_youtube", AsyncMock(
                      return_value=(str(first), None, "https://soundcloud.com/artist/track"))),
                  patch.object(downloader, "download_from_hitmo", AsyncMock(
                      return_value=(str(second), None, "https://hitmo.example/track"))) as hitmo,
                  patch.object(downloader, "mp3_length", side_effect=[200, 180]),
                  patch.object(downloader, "ensure_track_has_cover")):
                path, issue, _ = await downloader.download_track_smart(
                    {"artist": "Artist", "title": "Song", "duration": 180}, uploads_dir=Path(directory),
                    candidate_match=ArtistImportMatch("Artist", "Song", 180000), validate_match=True,
                )
            hitmo.assert_awaited_once()
            self.assertEqual((path, issue), (str(second), None))
            self.assertFalse(first.exists())

    async def test_ambiguous_audio_is_preserved_when_hitmo_has_no_better_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sc.mp3"
            path.touch()
            url = "https://soundcloud.com/artist/track"
            with (patch.object(downloader, "download_track_from_youtube", AsyncMock(
                      return_value=(str(path), None, url))),
                  patch.object(downloader, "download_from_hitmo", AsyncMock(
                      return_value=(None, "not_found", None))) as hitmo,
                  patch.object(downloader, "mp3_length", return_value=180)):
                result = await downloader.download_track_smart(
                    {"artist": "Artist", "title": "Song", "duration": 180}, uploads_dir=Path(directory),
                    candidate_match=ArtistImportMatch("Artist", "Song", 180000), validate_match=True,
                    keep_review_candidate=True,
                )
            self.assertEqual(result, (str(path), "unconfirmed_metadata", url))
            self.assertTrue(path.is_file())
            hitmo.assert_awaited_once()

    def test_uncensored_upload_label_is_not_a_distinct_version(self):
        match = ArtistImportMatch("Artist", "Song (Explicit)", 180000)
        self.assertTrue(match.matches("Song (без цензуры)", "Artist"))
        self.assertFalse(match.matches("Song (Live) (без цензуры)", "Artist"))
        self.assertFalse(match.matches("Song (Clean)", "Artist"))

    def test_metadata_ignores_producer_credit_and_repeated_confirmed_artists(self):
        match = ArtistImportMatch("Jah Khalib", "Давай улетим далеко", 180000)
        self.assertTrue(match.matches("Jah Khalib - Давай Улетим Далеко (Prod. By Eldar Q)", "Jah Khalib"))
        self.assertFalse(match.matches("Давай Улетим Далеко (Live) (Prod. By Eldar Q)", "Jah Khalib"))
        collab = ArtistImportMatch("Кот Балу, Словетский", "Akellah (feat. Словетский) (explicit)", 180000)
        self.assertTrue(collab.matches("Akellah (Кот Балу & Словетский)", "Кот Балу & Словетский"))
        self.assertFalse(collab.matches("Akellah (Кот Балу & Другой)", "Кот Балу & Словетский"))

    def test_metadata_accepts_only_punctuation_equivalence(self):
        artist = "FRIENDLY THUG 52 NGG"
        match = ArtistImportMatch(artist, "Record Me / 4 Humble (Explicit)", 180000)
        self.assertTrue(match.matches("Record Me  4 Humble", artist))
        self.assertFalse(match.matches("Record Me / 4 Humble (Live)", artist))
        self.assertFalse(match.matches("Record Me", artist))
        self.assertFalse(match.matches("Record / Me 4 Humble", artist))
        self.assertFalse(ArtistImportMatch("2hug", "Радио Нева", 180000).matches("Радио Нева 2", "2hug"))

    def test_metadata_accepts_title_before_exact_artist_credits(self):
        match = ArtistImportMatch("David Arutti", "Казино", 180000)
        self.assertTrue(match.matches("Казино - David Arutti", "yasoloya"))
        self.assertFalse(match.matches("Казино (Live) - David Arutti", "yasoloya"))
        self.assertFalse(match.matches("Казино - David Arutti & Stranger", "yasoloya"))
        self.assertFalse(match.matches("Другая песня - David Arutti", "yasoloya"))

    def test_featured_credits_can_move_between_title_and_artist_fields(self):
        match = ArtistImportMatch("Artist, Guest", "Song", 180000)
        self.assertTrue(match.matches("Song (feat. Guest)", "Artist"))
        self.assertTrue(match.matches("Artist — Song [ft. Guest]"))
        self.assertTrue(ArtistImportMatch("Artist", "Song (feat. Guest)", 180000).matches("Song", "Guest, Artist"))
        self.assertFalse(match.matches("Song (feat. Stranger)", "Artist"))
        self.assertFalse(match.matches("Song", "Artist"))
        self.assertFalse(match.matches("Song (feat. Guest)", ""))
        self.assertFalse(match.matches("Song (feat. Guest) (Live)", "Artist"))
        self.assertTrue(requires_exact_metadata("Song (Live) (feat. Guest)"))
