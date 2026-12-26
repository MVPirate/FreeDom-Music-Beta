import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import database, external_playback, playback_source_policy as policy


class PlaybackSourcePolicyTest(unittest.IsolatedAsyncioTestCase):
    async def test_exclude_and_restore_survive_schema_initialization(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            database, "DB_PATH", str(Path(directory) / "policy.sqlite")
        ), patch.dict(os.environ, {"PUBLIC_BETA": "1"}):
            await database.init_db()
            self.assertTrue(all(policy.excluded(*source) for source in policy.SEEDS))
            initial_revision = policy.cache_revision()
            self.assertTrue(await policy.set_excluded("hitmo", "28554623", False))
            page = "https://soundcloud.com/ogbudek/6am-v-budapeshte"
            self.assertTrue(await policy.set_excluded("soundcloud", "1491863929", True, page))
            await database.init_mini_app_schema()
            policy.invalidate()
            self.assertFalse(policy.excluded("hitmo", page="https://ru.hitmox.net/song/28554623"))
            self.assertNotEqual(initial_revision, policy.cache_revision())
            self.assertTrue(policy.excluded("soundcloud", "1491863929"))
            self.assertTrue(policy.excluded("soundcloud", page=page + "/"))
            result = {"status": "ready", "provider": "soundcloud", "memory_source": (
                "soundcloud", "1491863929", "https://soundcloud.com/ogbudek/6am-v-budapeshte",
            )}
            self.assertFalse(external_playback._result_allowed({}, result))
            self.assertFalse(await policy.set_excluded("soundcloud", "../123", True))

    def test_explicit_pilot_blocks_yandex_by_name_or_catalog_credit(self):
        yandex = dict(provider="yandex", source_id="123", title="Трек (explicit)", artist="Yanix, OG Buda")
        different_credit = {**yandex, "artist": "Another", "artists": [{"id": "7194299"}]}
        with patch.dict(os.environ, {"PUBLIC_BETA": "1"}):
            self.assertIsNone(external_playback._playable_yandex_id(yandex))
            self.assertIsNone(external_playback._playable_yandex_id(different_credit))
            self.assertEqual(external_playback._playable_yandex_id({**yandex, "title": "Трек"}), "123")
