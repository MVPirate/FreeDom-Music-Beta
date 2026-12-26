import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import external_catalog
from backend import hitmo_parser


def track(track_id, title, version=None):
    return SimpleNamespace(
        id=track_id, title=title, version=version, duration_ms=220000,
        artists=[SimpleNamespace(id=42, name="Example Artist")],
    )


class ExternalCatalogTest(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        external_catalog._search_provider.cache_clear()
        external_catalog._artist_page.cache_clear()
        external_catalog._artist_profile.cache_clear()
        external_catalog._album.cache_clear()
        external_catalog._track_by_id.cache_clear()

    async def test_track_by_id_preserves_distinct_credits_and_release_art(self):
        from backend.external_playback import card_details, recording_key

        duet = track(101, "Одинаковое название")
        other = track(102, duet.title)
        duet.artists = [SimpleNamespace(id=1, name="Баста"), SimpleNamespace(id=2, name="Гуф"),
                        SimpleNamespace(id=2, name="GUF")]
        other.artists = [SimpleNamespace(id=3, name="Скриптонит")]
        third = track(103, "Без обложки")
        third.artists = [SimpleNamespace(id=2, name="Гуф"), SimpleNamespace(id=4, name="GUF")]
        duet.albums = [SimpleNamespace(id=11, cover_uri="avatars.yandex.net/first/%%")]
        other.albums = [SimpleNamespace(id=22, cover_uri="avatars.yandex.net/second/%%")]
        calls = []

        def tracks(ids, *, timeout):
            calls.extend(ids)
            # Ignore a different recording even when its title and duration match.
            return [other, duet] if ids == ["101"] else [duet, other, third]

        with patch.object(external_catalog, "_yandex_client", return_value=SimpleNamespace(tracks=tracks)), \
                patch.object(external_catalog, "search_page", side_effect=AssertionError("text search")):
            first, second = map(external_catalog._yandex_recording, (duet, other))
            first_details = await card_details(first)
            second_details = await card_details(second)
            third_details = await card_details(external_catalog._yandex_recording(third))
            self.assertEqual(await card_details(first), first_details)

        self.assertEqual(calls, ["101", "102", "103"])
        self.assertNotEqual(recording_key(first), recording_key(second))
        self.assertEqual(first_details["artists"], [{"id": "1", "artist": "Баста"}, {"id": "2", "artist": "Гуф"}])
        self.assertEqual(second_details["artists"], [{"id": "3", "artist": "Скриптонит"}])
        self.assertEqual(first_details["release"]["id"], "11")
        self.assertEqual(first_details["cover_url"], "https://avatars.yandex.net/first/300x300")
        self.assertEqual(third_details["artists"], [{"id": "2", "artist": "Гуф"}, {"id": "4", "artist": "GUF"}])
        self.assertIsNone(third_details["cover_url"])
        self.assertEqual(second_details["release"]["id"], "22")
        self.assertEqual(second_details["cover_url"], "https://avatars.yandex.net/second/300x300")

    async def test_source_pages_finish_independently(self):
        def unavailable(query, page):
            raise RuntimeError("unavailable")

        def found(query, page):
            self.assertEqual(query, "example artist example track")
            return [{"source_id": str(page)}], page == 0

        with patch.dict(external_catalog.PROVIDERS, {"soundcloud": unavailable, "hitmo": found}):
            hitmo, soundcloud = await asyncio.gather(
                external_catalog.search_page("hitmo", "example artist example track", 0),
                external_catalog.search_page("soundcloud", "example artist example track", 0),
                return_exceptions=True,
            )
            self.assertEqual(hitmo, ([{"source_id": "0"}], True))
            self.assertIsInstance(soundcloud, RuntimeError)
            self.assertEqual(
                await external_catalog.search_page("hitmo", "example artist example track", 1),
                ([{"source_id": "1"}], False),
            )

    async def test_yandex_search_and_artist_requests_use_selected_entity(self):
        name = "Example Artist"
        artist = SimpleNamespace(id=42, name=name)
        album = SimpleNamespace(id=21, title="Example Album", year=2025, cover_uri=None,
                                artists=[artist], track_count=1)
        pager = SimpleNamespace(per_page=12, total=1)

        class Client:
            def search(self, query, *, type_, page, timeout):
                expected_query = {"track": "Example Track", "artist": name, "album": "Example Album Example Artist"}
                if query != expected_query[type_] or page != 0:
                    raise AssertionError((query, type_, page))
                rows = {"track": [track(1, "Example Track"), track(2, "Example Track", "Live")],
                        "artist": [artist], "album": [album]}
                return SimpleNamespace(**{
                    type_ + "s": SimpleNamespace(results=rows[type_], total=12, per_page=12),
                })

            def artists_tracks(self, artist_id, *, page, page_size, timeout):
                if artist_id != "42":
                    raise AssertionError(artist_id)
                return SimpleNamespace(tracks=[track(1, "Example Track")], pager=pager)

            def artists_direct_albums(self, artist_id, *, page, page_size, timeout):
                if artist_id != "42":
                    raise AssertionError(artist_id)
                return SimpleNamespace(albums=[album], pager=pager)

        with patch.object(external_catalog, "_yandex_client", return_value=Client()):
            recordings, _ = await external_catalog.search_page("yandex", "Example Track", 0)
            artists, _ = await external_catalog.search_page("artists", name, 0)
            albums, _ = await external_catalog.search_page("albums", "Example Album Example Artist", 0)
            self.assertEqual([row["title"] for row in recordings], ["Example Track", "Example Track (Live)"])
            self.assertEqual(artists[0]["id"], "42")
            self.assertEqual(albums[0]["album_id"], "21")
            self.assertEqual((await external_catalog.artist_page("", name, "tracks", 0))[0][0]["source_id"], "1")
            self.assertEqual((await external_catalog.artist_page("42", name, "albums", 0))[0][0]["album_id"], "21")

    async def test_profile_popularity_and_paginated_tracks_keep_source_order(self):
        artist = SimpleNamespace(id=42, name="Canonical", counts=SimpleNamespace(tracks=24),
                                 cover=SimpleNamespace(uri="avatars.yandex.net/profile/%%"))
        duet = track(101, "Song")
        duet.artists.append(SimpleNamespace(id=7, name="Guest"))
        live = track(102, "Song", "Live")

        def tracks(artist_id, *, page, page_size, timeout):
            self.assertEqual((artist_id, page_size), ("42", 12))
            return SimpleNamespace(
                tracks=([live, duet] if page == 0 else [track(201, "Second page")]),
                pager=SimpleNamespace(per_page=12, total=13),
            )

        with patch.object(external_catalog, "_yandex_client", return_value=SimpleNamespace(artists_tracks=tracks)), \
                patch.object(external_catalog, "_artist_overview", return_value=(artist, [duet, live, duet])), \
                patch.object(external_catalog, "_search_provider", side_effect=AssertionError("name lookup")):
            profile, popular = await external_catalog.artist_profile("42", "")
            first = await external_catalog.artist_page("42", "", "tracks", 0)
            second = await external_catalog.artist_page("42", "", "tracks", 1)

        self.assertEqual(profile, {"id": "42", "artist": "Canonical", "track_count": 24,
                                   "cover_url": "https://avatars.yandex.net/profile/300x300"})
        self.assertEqual([row["source_id"] for row in popular], ["101", "102"])
        self.assertEqual([credit["id"] for credit in popular[0]["artists"]], ["42", "7"])
        self.assertEqual(popular[1]["title"], "Song (Live)")
        self.assertEqual([row["source_id"] for row in first[0]], ["102", "101"])
        self.assertEqual(first[1:], (True, 13))
        self.assertEqual(([row["source_id"] for row in second[0]], *second[1:]), (["201"], False, 13))

    async def test_unavailable_popularity_differs_from_empty_popularity(self):
        artist = SimpleNamespace(id=42, name="Canonical", counts=SimpleNamespace(tracks=0))
        client = SimpleNamespace(artists=lambda ids, timeout: [artist])
        with patch.object(external_catalog, "_yandex_client", return_value=client), \
                patch.object(external_catalog, "_artist_overview", side_effect=TimeoutError):
            profile, popular = await external_catalog.artist_profile("42", "")
        self.assertIsNone(popular)
        self.assertIsNone(profile["cover_url"])
        self.assertEqual(profile["track_count"], 0)
        external_catalog._artist_profile.cache_clear()
        with patch.object(external_catalog, "_yandex_client", return_value=client), \
                patch.object(external_catalog, "_artist_overview", return_value=(artist, [])):
            self.assertEqual((await external_catalog.artist_profile("42", ""))[1], [])

    async def test_album_uses_only_validated_volumes_in_source_order(self):
        album = SimpleNamespace(
            id=21, title="Example Album", year=2025, cover_uri=None, track_count=3,
            volumes=[[track(8, "Intro"), track(3, "Single")], [track(5, "Encore", "Live")]],
        )
        client = SimpleNamespace(albums_with_tracks=lambda album_id, timeout: album)
        with patch.object(external_catalog, "_yandex_client", return_value=client):
            result = await external_catalog.album("21")
            self.assertEqual(
                [(row["disc"], row["position"], row["external"]["source_id"]) for row in result["tracks"]],
                [(1, 1, "8"), (1, 2, "3"), (2, 1, "5")],
            )
            album.track_count = 4
            external_catalog._album.cache_clear()
            with self.assertRaises(ValueError):
                await external_catalog.album("21")

    @unittest.skipUnless(hitmo_parser.BS4_AVAILABLE, "BeautifulSoup is unavailable")
    def test_hitmo_preserves_artist_version_duration_and_artwork(self):
        host = hitmo_parser.HITMO_HOSTS[0]
        rows = external_catalog._hitmo_rows("""
          <div class="track">
            <div class="track__img" style="background-image: url('/cover.jpg');"></div>
            <a class="track__info-l" href="/song/402">
              <div class="track__title">Example Track (Cover)</div>
              <div class="track__desc">Example Artist</div>
            </a>
            <div class="track__fulltime">3:20</div>
          </div>
        """, host)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Example Track (Cover)")
        self.assertEqual(rows[0]["artist"], "Example Artist")
        self.assertEqual(rows[0]["duration_ms"], 200000)
        self.assertEqual(rows[0]["cover_url"], host + "/cover.jpg")
        self.assertEqual(rows[0]["url"], host + "/song/402")


def test_hitmo_co_search_and_recording_markup():
    from backend import external_catalog, external_streams, hitmo_parser

    host = "https://hitmo.co"
    path = "/track/velours-angel-skachat-example"
    assert hitmo_parser.search_url(host, "velours angel") == host + "/muzyka/velours%20angel"
    listing = f"""<div class="muzmo-track track-item">
      <span class="muzmo-track__artist">Velours</span>
      <a class="muzmo-track__title" href="{path}">Angel</a>
      <span class="short-track__time">03:24</span>
    </div>"""
    page = host + path
    rows = external_catalog._hitmo_rows(listing, host)
    assert len(rows) == 1
    assert rows[0]["url"] == page
    assert rows[0]["duration"] == 204
    assert external_streams.hitmo_track_page(page)
    markup = """
       <div class="muzmo-track track-item" data-file="/stream/mym/unrelated"></div>
       <span>Длительность: </span><span class="full-track__info-item-content">03:24</span>
       <div class="full-track__action track-item" data-file="/stream/mym/requested"></div>
    """
    assert hitmo_parser.track_duration_seconds(markup) == 204
    media = host + "/stream/mym/requested"
    assert external_streams._hitmo_recording_media(markup, page) == media
    assert external_streams._hitmo_recording_media(
        markup.replace('/stream/mym/requested', 'https://other.example/stream/mym/requested'), page
    ) is None

    job = dict(artist="Velours", title="Angel", duration=204)
    with patch.object(hitmo_parser, "_iter_matches", return_value=iter([(page, markup)])), (
        patch.object(external_streams, "_hitmo_media", return_value=media)
    ) as verify:
        assert external_streams._find_exact_hitmo(job) == ("hitmo", page)
        assert verify.call_args.args[1] == media
