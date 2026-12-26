import asyncio
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import artist_catalog


def credit(artist_id=11, name="Miyagi"):
    return SimpleNamespace(id=artist_id, name=name)


def source_track(track_id, title, *, duration=180_000, version=None, explicit=False, artist=None, isrc=None):
    return SimpleNamespace(
        id=track_id, title=title, duration_ms=duration, version=version,
        explicit=explicit, artists=[artist or credit()], isrc=isrc,
    )


def release(album_id, volumes, kind="album", cover=None):
    return SimpleNamespace(
        id=album_id, title=f"Релиз {album_id}", year=2024, type=kind,
        cover_uri=cover, track_count=sum(map(len, volumes)), volumes=volumes,
    )


class MetadataClient:
    def __init__(self, albums, artist=None):
        self.artist = artist or credit()
        self.albums = albums
        self.pages = []
        self.partial_page = False
        self.incomplete_release = False
        self.unavailable = False

    def artists(self, artist_id, *, timeout):
        if self.unavailable:
            raise ConnectionError("Яндекс недоступен")
        if str(self.artist.id) != artist_id:
            raise AssertionError("Неверный ID артиста")
        return [self.artist]

    def artists_discography_albums(self, artist_id, *, page, page_size, timeout):
        self.pages.append(page)
        items = [] if self.partial_page and page == 1 else self.albums[page:page + 1]
        return SimpleNamespace(albums=items, pager=SimpleNamespace(page=page, per_page=1, total=len(self.albums)))

    def albums_with_tracks(self, album_id, *, timeout):
        album = next(album for album in self.albums if str(album.id) == album_id)
        if self.incomplete_release:
            return SimpleNamespace(**dict(vars(album), volumes=[]))
        return album


class ArtistCatalogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "old.db"
        self.conn = sqlite3.connect(self.path)
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE tracks (
                id INTEGER PRIMARY KEY, artist TEXT, title TEXT, status TEXT, duration INTEGER,
                source_url TEXT, download_count INTEGER, created_at TEXT DEFAULT '2020-01-01',
                quality_status TEXT DEFAULT 'none', file_path TEXT
            );
            CREATE TABLE likes (user_id INTEGER, track_id INTEGER);
            CREATE TABLE user_playlists (id INTEGER PRIMARY KEY, user_id INTEGER, is_system INTEGER);
            CREATE TABLE playlist_tracks (playlist_id INTEGER, track_id INTEGER);
        """)

    def add_track(self, track_id, title, duration=180, *, artist="Miyagi", status="approved", url=None, downloads=0):
        self.conn.execute(
            """INSERT INTO tracks(id, artist, title, status, duration, source_url, download_count)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (track_id, artist, title, status, duration, url, downloads),
        )
        self.conn.commit()

    def run_cli(self, source, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = artist_catalog.main(["--db", str(self.path), "--delay", "0", *args],
                                       client_factory=lambda: source)
        return code, out.getvalue(), err.getvalue()

    def catalog_rows(self):
        return self.conn.execute("""
            SELECT album_id, disc, position, yandex_track_id, track_id
            FROM artist_catalog_tracks ORDER BY album_id, disc, position
        """).fetchall()

    def test_first_dry_run_migration_idempotence_and_metadata_only(self):
        self.add_track(1, "Песня")
        first = source_track(101, "Песня")
        source = MetadataClient([
            release(10, [[first, source_track(102, "Пропущен")], [source_track(103, "Финал")]]),
            release(20, [[first]], "single"),
        ])
        args = ["--local-artist", "Miyagi", "--yandex-artist", "https://music.yandex.ru/artist/11/albums"]
        original_file = self.path.read_bytes()
        original_tracks = self.conn.execute("SELECT * FROM tracks").fetchall()
        code, report, err = self.run_cli(source, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.path.read_bytes(), original_file)
        self.assertIn("нет в базе", report)
        self.assertIn("#1", report)
        self.assertEqual(source.pages, [0, 1])
        # Exercise the CLI's default parser entry point while blocking the audio and bot modules.
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules, {"backend.downloader": None, "backend.playlist_sync": None,
                                      "bot": None, "yt_dlp": None}), \
                patch("backend.parser.get_yandex_client", return_value=source) as get_client, \
                redirect_stdout(out), redirect_stderr(err):
            code = artist_catalog.main(["--db", str(self.path), "--delay", "0", *args, "--apply"])
        self.assertEqual(code, 0, err.getvalue())
        get_client.assert_called_once()
        expected = [("10", 1, 1, "101", 1), ("10", 1, 2, "102", None),
                    ("10", 2, 1, "103", None), ("20", 1, 1, "101", 1)]
        self.assertEqual(self.catalog_rows(), expected)
        code, _, err = self.run_cli(source, "--local-artist", "miyagi", "--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.catalog_rows(), expected)
        self.assertEqual(self.conn.execute("SELECT * FROM tracks").fetchall(), original_tracks)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        with closing(artist_catalog.connect(self.path, False)) as readonly, self.assertRaises(sqlite3.OperationalError):
            readonly.execute("DELETE FROM artist_catalog_bindings")

    def test_source_failures_keep_the_last_successful_catalog(self):
        self.add_track(1, "Песня")
        source = MetadataClient([release(10, [[source_track(101, "Песня")]]),
                                 release(20, [[source_track(102, "Финал")]])])
        code, _, err = self.run_cli(source, "--local-artist", "Miyagi", "--yandex-artist", "11", "--apply")
        self.assertEqual(code, 0, err)
        rows = self.catalog_rows()
        updated = self.conn.execute("SELECT updated_at FROM artist_catalog_bindings").fetchone()
        for flag in ("unavailable", "partial_page", "incomplete_release"):
            with self.subTest(flag=flag):
                setattr(source, flag, True)
                code, _, err = self.run_cli(source, "--refresh-confirmed", "--limit", "1", "--apply")
                setattr(source, flag, False)
                self.assertEqual(code, 1, err)
                self.assertEqual(self.catalog_rows(), rows)
                self.assertEqual(self.conn.execute("SELECT updated_at FROM artist_catalog_bindings").fetchone(), updated)
        source.albums = []
        code, _, err = self.run_cli(source, "--refresh-confirmed", "--apply")
        self.assertEqual(code, 1, err)
        self.assertEqual(self.catalog_rows(), rows)

    def test_empty_discography_checks_direct_albums_and_rejects_incomplete_fallback(self):
        self.add_track(1, "Песня")

        class Source(MetadataClient):
            def artists_discography_albums(self, artist_id, *, page, page_size, timeout):
                return SimpleNamespace(albums=[], pager=SimpleNamespace(page=0, per_page=0, total=0))

            def artists_direct_albums(self, artist_id, *, page, page_size, timeout):
                rows = self.albums[page:page + 1] if not self.partial_page or page == 0 else []
                return SimpleNamespace(albums=rows, pager=SimpleNamespace(page=page, per_page=1, total=2))

        source = Source([release(10, [[source_track(101, "Песня")]]),
                         release(20, [[source_track(102, "Финал")]])])
        code, _, err = self.run_cli(source, "--local-artist", "Miyagi", "--yandex-artist", "11", "--apply")
        self.assertEqual(code, 0, err)
        rows = [("10", 1, 1, "101", 1), ("20", 1, 1, "102", None)]
        self.assertEqual(self.catalog_rows(), rows)

        source.partial_page = True
        code, _, err = self.run_cli(source, "--local-artist", "Miyagi", "--apply")
        self.assertEqual(code, 1, err)
        self.assertIn("не полностью", err)
        self.assertEqual(self.catalog_rows(), rows)

    def test_confirmed_refresh_respects_batch_limit_and_uses_saved_ids(self):
        artist = "Tyler, The Creator"
        self.add_track(1, "Песня")
        self.add_track(2, "Другой трек", artist=artist)
        miyagi = MetadataClient([release(10, [[source_track(101, "Песня")]])])
        tyler = MetadataClient([release(20, [[source_track(201, "Другой трек", artist=credit(22, artist))]])],
                               artist=credit(22, artist))
        for name, source_id, source in [("Miyagi", "11", miyagi), (artist, "22", tyler)]:
            code, _, err = self.run_cli(source, "--local-artist", name, "--yandex-artist", source_id, "--apply")
            self.assertEqual(code, 0, err)
        code, _, err = self.run_cli(miyagi, "--refresh-confirmed", "--limit", "1", "--apply")
        self.assertEqual(code, 0, err)
        code, report, err = self.run_cli(tyler, "--refresh-confirmed", "--limit", "1")
        self.assertEqual(code, 0, err)
        self.assertIn(artist, report)
        self.assertNotIn("Miyagi", report)

    def test_matching_versions_homonyms_durations_and_moderation(self):
        self.add_track(1, "Песня")
        self.add_track(2, "Песня (Live)")
        self.add_track(3, "Песня [Instrumental]")
        self.add_track(4, "Другая (Clean)")
        self.add_track(5, "Без времени", None)
        self.add_track(6, "Дубль")
        self.add_track(7, "Дубль")
        self.add_track(8, "Совпадение по ID", None, url="https://music.yandex.ru/album/25/track/108")
        self.add_track(9, "Модерация", status="pending",
                       url="https://music.yandex.ru/track/109")
        self.add_track(10, "Отклонённый", status="rejected")
        self.add_track(11, "Отдельный артист", artist="Andy Panda")
        self.add_track(12, "Одинаковое имя")
        self.add_track(13, "Разные ID")
        self.add_track(14, "Переиздание")
        tracks = [
            source_track(101, "Песня"), source_track(102, "Песня", version="Live"),
            source_track(103, "Песня", version="Remix"), source_track(104, "Другая", explicit=True),
            source_track(105, "Без времени"), source_track(106, "Дубль"),
            source_track(108, "Другое название"), source_track(109, "Модерация"),
            source_track(110, "Отклонённый"), source_track(111, "Отдельный артист"),
            source_track(112, "Одинаковое имя", artist=credit(22, "Miyagi")),
            source_track(113, "Разные ID"), source_track(114, "Переиздание", isrc="USABC2420000"),
        ]
        source = MetadataClient([
            release(10, [tracks]),
            release(20, [[source_track(123, "Разные ID"),
                          source_track(124, "Переиздание", isrc="USABC2420000")]]),
        ])
        code, report, err = self.run_cli(source, "--local-artist", "Miyagi", "--yandex-artist", "11", "--apply")
        self.assertEqual(code, 0, err)
        matches = {source_id: local_id for _, _, _, source_id, local_id in self.catalog_rows()}
        self.assertEqual({k: v for k, v in matches.items() if v is not None},
                         {"101": 1, "102": 2, "108": 8, "114": 14, "124": 14})
        for text in ("нет длительности", "проверить исполнителя", "pending", "rejected", "нескольким ID"):
            self.assertIn(text, report)
        code, _, err = self.run_cli(source, "--local-artist", "Andy Panda", "--yandex-artist", "11", "--apply")
        self.assertEqual(code, 1, err)
        self.assertIn("уже связан", err)

    def test_webapp_sql_pagination_ranking_disc_order_and_current_moderation(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
            from backend import database
        for track_id in range(1, 26):
            self.add_track(track_id, f"Песня {track_id}", downloads=1 if track_id <= 3 else 0)
        self.add_track(26, "Другой артист", artist="Andy Panda", downloads=1000)
        self.add_track(27, "Модерация", status="pending", downloads=5000)
        self.add_track(28, "Отклонённый", status="rejected", downloads=5000)
        self.conn.executescript("""
            INSERT INTO likes VALUES (10, 1), (10, 1), (11, 2);
            INSERT INTO user_playlists VALUES (1, 10, 0), (2, 10, 0), (3, 11, 0), (4, 12, 1), (5, 13, 1);
            INSERT INTO playlist_tracks VALUES (1, 1), (2, 1), (3, 2), (4, 3), (5, 3);
        """)
        cover = b"\xff\xd8\xfftest"
        source = MetadataClient([
            release(10, [[source_track(101, "Песня 1"), source_track(102, "Отсутствует")],
                         [source_track(103, "Песня 3")]], cover="avatars.yandex.net/get-music-content/test/%%"),
            release(20, [[source_track(104, "Модерация"), source_track(105, "Отклонённый")]], "single"),
            release(30, [[source_track(101, "Песня 1")]]),
        ])

        async def checks():
            await database.init_mini_app_schema()
            first, profile = await database.get_artist_tracks("Miyagi")
            second, _ = await database.get_artist_tracks("Miyagi", offset=20)
            self.assertEqual(profile["track_count"], 25)
            self.assertEqual([t["id"] for t in first[:4]], [2, 1, 3, 25])
            self.assertEqual(len(first), 20)
            self.assertEqual(len(second), 5)
            self.assertEqual(len({t["id"] for t in first + second}), 25)
            ranking = await database.get_trending_artists()
            self.assertEqual([(p["artist"], p["interactions"]) for p in ranking],
                             [("Andy Panda", 1000), ("Miyagi", 7)])
            self.assertEqual(await database.get_artist_albums("Miyagi"), [])
            with patch.object(artist_catalog, "fetch_cover", return_value=(cover, "image/jpeg")):
                code, _, err = self.run_cli(source, "--local-artist", "Miyagi", "--yandex-artist", "11", "--apply")
            self.assertEqual(code, 0, err)
            albums = {a["album_id"]: a for a in await database.get_artist_albums("Miyagi")}
            self.assertEqual((albums["10"]["track_count"], albums["10"]["available_count"]), (3, 2))
            self.assertEqual(albums["20"]["available_count"], 0)
            self.assertEqual(albums["20"]["release_type"], "single")
            self.assertEqual(await database.get_artist_album_cover("Miyagi", "10"), (cover, "image/jpeg"))
            self.assertEqual(await database.get_artist_albums("Andy Panda"), [])
            self.assertIsNone(await database.get_artist_album("Andy Panda", "10"))
            album = await database.get_artist_album("Miyagi", "10")
            self.assertEqual([(t["disc"], t["position"], t["id"]) for t in album["tracks"]],
                             [(1, 1, 1), (1, 2, None), (2, 1, 3)])
            zero = await database.get_artist_album("Miyagi", "20")
            self.assertEqual([t["id"] for t in zero["tracks"]], [None, None])
            self.conn.execute("UPDATE tracks SET status = 'pending' WHERE id = 1")
            self.conn.commit()
            self.assertIsNone((await database.get_artist_album("Miyagi", "10"))["tracks"][0]["id"])
            self.assertEqual((await database.get_artist_tracks("Miyagi"))[1]["track_count"], 24)

        with patch.object(database, "DB_PATH", str(self.path)):
            asyncio.run(checks())

    def test_public_api_uses_local_catalog_and_signs_available_tracks(self):
        from urllib.parse import parse_qs, urlsplit

        from fastapi.testclient import TestClient

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
            import api
            from backend import database

        artist = "Tyler, The Creator"
        self.add_track(1, "Песня 1", artist=artist)
        self.add_track(2, "Песня 2", artist=artist, status="pending")
        audio = self.path.parent / "track.mp3"
        audio.write_bytes(b"test audio")
        self.conn.execute("UPDATE tracks SET file_path = ? WHERE id = 1", (str(audio),))
        self.conn.commit()
        credited = credit(11, artist)
        source = MetadataClient([release(10, [[source_track(101, "Песня 1", artist=credited),
                                               source_track(102, "Песня 2", artist=credited)]],
                                         cover="avatars.yandex.net/get-music-content/test/%%")], artist=credited)
        cover_bytes = b"\xff\xd8\xfftest"
        with patch.object(artist_catalog, "fetch_cover", return_value=(cover_bytes, "image/jpeg")):
            code, _, err = self.run_cli(source, "--local-artist", artist, "--yandex-artist", "11", "--apply")
        self.assertEqual(code, 0, err)
        with (patch.object(database, "DB_PATH", str(self.path)),
              patch.object(api, "get_tg_user_id", return_value=100),
              patch.object(api, "get_user", return_value={"id": 7}),
              patch.object(api, "get_user_liked_track_ids", return_value=[1]),
              patch.object(api, "search_tracks",
                           return_value=[{"id": 1, "artist": artist, "title": "Песня 1", "quality_status": "none"}]),
              patch("backend.parser.get_yandex_client", side_effect=AssertionError("API contacted Yandex")),
              TestClient(api.app) as client):
            search = client.get("/api/search", params={"q": artist}).json()
            self.assertEqual(search["tracks"][0]["page_artist"], artist)
            self.assertEqual(search["tracks"][0]["page_artists"], [artist])
            page = client.get("/api/artist_tracks", params={"artist": artist, "limit": 1})
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.headers["Cache-Control"], "private, no-store")
            body = page.json()
            self.assertEqual((body["total"], body["local_total"], body["next_offset"]), (None, 1, None))
            track = body["tracks"][0]
            self.assertTrue(track["is_liked"])
            signed = urlsplit(track["stream_url"])
            self.assertEqual(signed.path, "/api/stream/1")
            params = parse_qs(signed.query)
            self.assertEqual(params["sig"], [api.stream_signature(1, 7, int(params["expires"][0]))])
            lookup = client.get("/api/get_stream_url/1")
            self.assertEqual(lookup.status_code, 200)
            self.assertEqual(lookup.headers["Cache-Control"], "private, no-store")
            self.assertEqual(lookup.json()["track"], {"id": 1, "artist": artist, "title": "Песня 1", "duration": 180})
            self.assertEqual(urlsplit(lookup.json()["url"]).path, "/api/stream/1")
            self.assertEqual(client.get("/api/get_stream_url/2").status_code, 404)
            self.assertEqual(client.get("/api/get_stream_url/999").status_code, 404)
            listed = client.get("/api/artist_albums", params={"artist": artist}).json()["albums"]
            self.assertEqual((listed[0]["track_count"], listed[0]["available_count"]), (2, 1))
            detail = client.get("/api/artist_albums/10", params={"artist": artist}).json()["album"]
            self.assertEqual(detail["tracks"][0]["track"]["id"], 1)
            self.assertIn("stream_url", detail["tracks"][0]["track"])
            self.assertIsNone(detail["tracks"][1]["track"])
            audio.unlink()
            detail = client.get("/api/artist_albums/10", params={"artist": artist}).json()["album"]
            self.assertIsNone(detail["tracks"][0]["track"])
            cover = client.get("/api/artist_albums/10/cover", params={"artist": artist})
            self.assertEqual((cover.headers["Content-Type"], cover.content), ("image/jpeg", cover_bytes))
            self.assertEqual(client.get("/api/artist_albums/10", params={"artist": "Tyler"}).status_code, 404)
            self.assertEqual(client.get("/api/artist_tracks", params={"artist": "Tyler"}).json()["local_total"], 0)
            self.assertEqual(client.get("/api/artist_tracks", params={"artist": artist, "offset": -1}).status_code, 422)
            self.assertEqual(client.get("/api/artist_catalog?artist_id=11").status_code, 403)
            external = api.external_catalog
            recording = external._yandex_recording(source_track(101, "Песня 1", artist=credited))
            profile = {"id": "11", "artist": artist, "track_count": 40,
                       "cover_url": "https://avatars.yandex.net/profile/300x300"}
            with (patch.object(api.beta, "search_enabled", return_value=True),
                  patch.object(external, "enabled", return_value=True),
                  patch.object(external, "artist_profile", return_value=(profile, [recording])) as upstream,
                  patch.object(external, "artist_page", return_value=([], False, 0)) as upstream_page):
                direct = client.get("/api/artist_tracks?artist_id=11").json()
                upstream.assert_awaited_once_with("11", "")
                self.assertEqual((direct["total"], direct["local_total"], direct["catalog_status"]), (40, 1, "ok"))
                self.assertEqual(direct["profile"]["cover_url"], profile["cover_url"])
                popular = client.get("/api/artist_catalog?artist_id=11&section=popular").json()
                self.assertEqual(popular["popular_source"], "yandex_artist_popular_tracks")
                item, = popular["items"]
                self.assertEqual((item["local_track_id"], item["yandex_track_id"]), (1, "101"))
                self.assertFalse(item["local_playable"])
                audio.write_bytes(b"fixture")
                try:
                    with_file, = client.get("/api/artist_catalog?artist_id=11&section=popular").json()["items"]
                    self.assertEqual(with_file["local_track_id"], 1)
                    self.assertTrue(with_file["local_playable"])
                finally:
                    audio.unlink()
                ticket = external.unpack(item["playback_ticket"], 7, api.STREAM_SECRET_KEY, scope="external-playback")
                self.assertEqual(ticket["source_id"], "101")
                self.assertEqual(client.get("/api/artist_catalog?artist_id=11").json(),
                                 {"items": [], "total": 0, "next_page": None})
                upstream_page.side_effect = TimeoutError
                outage = client.get("/api/artist_catalog?artist_id=11&page=1")
                self.assertEqual((outage.status_code, outage.json()["detail"]["code"]),
                                 (503, "catalog_unavailable"))
                upstream.side_effect = TimeoutError
                fallback = client.get("/api/artist_tracks?artist_id=11").json()
                self.assertEqual((fallback["catalog_status"], fallback["total"], fallback["local_total"]),
                                 ("unavailable", None, 1))

    def test_collaborations_share_track_ids_across_artist_pages(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
            from backend import database

        main = "FRIENDLY THUG 52 NGG"
        collab = f"{main}, SALUKI feat. Saluki"
        self.add_track(1, "Лагерная", artist=collab, downloads=5)
        self.add_track(2, "Старый трек", artist=main, downloads=1)
        self.add_track(3, "На модерации", artist=collab, status="pending", downloads=100)
        self.add_track(4, "Отклонённый", artist=collab, status="rejected", downloads=200)
        self.add_track(5, "Другой артист", artist="SALUKI2")
        self.add_track(6, "Collab", artist="Kali Uchis & Tyler, The Creator")
        self.conn.executescript("INSERT INTO likes VALUES (10, 1);")

        async def checks():
            await database.init_mini_app_schema()
            self.conn.executescript("""
                INSERT INTO artist_catalog_bindings VALUES
                    ('friendly thug 52 ngg', 'FRIENDLY THUG 52 NGG', '11', 'FRIENDLY THUG 52 NGG', 1, 1),
                    ('tyler, the creator', 'Tyler, The Creator', '22', 'Tyler, The Creator', 1, 1);
                INSERT INTO artist_import_batches(id, artist_key) VALUES (1, 'friendly thug 52 ngg');
                INSERT INTO artist_import_items(batch_id, source_id, artist, title, credited, state, track_id) VALUES
                    (1, '101', 'FRIENDLY THUG 52 NGG, SALUKI', 'Лагерная', 1, 'existing', 1),
                    (1, '102', 'FRIENDLY THUG 52 NGG, SALUKI', 'Старый трек', 1, 'existing', 2);
            """)
            for artist in (main, "SALUKI"):
                tracks, profile = await database.get_artist_tracks(artist, limit=1)
                second, _ = await database.get_artist_tracks(artist, limit=1, offset=1)
                self.assertEqual([track["id"] for track in tracks + second], [1, 2])
                self.assertEqual(profile["track_count"], 2)
            self.assertEqual([t["id"] for t in (await database.get_artist_tracks("Tyler, The Creator"))[0]], [6])
            self.assertEqual([t["id"] for t in (await database.get_artist_tracks("Kali Uchis"))[0]], [6])
            self.assertEqual((await database.get_artist_tracks("Tyler"))[1]["track_count"], 0)
            self.assertTrue(await database.set_artist_cover("SALUKI", b"jpeg"))
            ranking = {row["artist"]: row for row in await database.get_trending_artists(None)}
            for artist in (main, "SALUKI"):
                self.assertEqual((ranking[artist]["track_count"], ranking[artist]["interactions"]), (2, 7))
            self.assertTrue(ranking["SALUKI"]["has_custom_cover"])
            artist_pages = await database.get_track_artist_pages([
                {"id": 1, "artist": collab}, {"id": 2, "artist": main},
                {"id": 6, "artist": "Kali Uchis & Tyler, The Creator"},
            ])
            self.assertEqual(artist_pages, {1: [main, "SALUKI"], 2: [main, "SALUKI"],
                                            6: ["Kali Uchis", "Tyler, The Creator"]})

        with patch.object(database, "DB_PATH", str(self.path)):
            asyncio.run(checks())


if __name__ == "__main__":
    unittest.main()
