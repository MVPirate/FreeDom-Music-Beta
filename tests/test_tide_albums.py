import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import database, tide_albums, external_catalog


class TideFavorites(unittest.IsolatedAsyncioTestCase):
    async def test_isolation_and_idempotence(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(database, "DB_PATH", str(Path(tmp) / "copy.db")):
            item = SimpleNamespace(artist="Artist", title="Album", id="17", source="yandex_live", external=True, liked=True)
            self.assertEqual(await tide_albums.favorites(1), [])
            await tide_albums.favorites(1, item)
            item.source = "yandex"
            self.assertEqual(len(await tide_albums.favorites(1, item)), 1)
            self.assertEqual(await tide_albums.favorites(2), [])
            item.source = "vk"
            self.assertEqual(len(await tide_albums.favorites(1, item)), 2)
            item.liked = False
            await tide_albums.favorites(1, item)
            self.assertEqual((await tide_albums.favorites(1))[0]["source"], "yandex_live")

    def test_related_uses_artist_identity(self):
        external_catalog._related_artists.cache_clear()
        with patch("requests.get") as get:
            get.return_value.json.return_value = {"result":{"artist":{"id":12},"similarArtists":[
                {"id":12,"name":"Self"},{"id":13,"name":"Peer"},{"id":13,"name":"Other"}]}}
            artists = external_catalog._related_artists("12", 0)
            self.assertEqual([a["artist"] for a in artists], ["Peer"])
            self.assertEqual(external_catalog._related_artists("14", 0), ())
        external_catalog._related_artists.cache_clear()

