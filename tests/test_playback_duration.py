import os
import unittest
from unittest.mock import patch

from backend.playback_duration import durations_match


class PlaybackDurationTests(unittest.TestCase):
    def test_beta_uses_inclusive_millisecond_boundaries(self):
        with patch.dict(os.environ, {"PUBLIC_BETA": "1"}):
            self.assertTrue(durations_match(180810, 173810))
            self.assertTrue(durations_match(180810, 187810))
            self.assertFalse(durations_match(180810, 173809))
            self.assertFalse(durations_match(180810, 187811))
            self.assertTrue(durations_match(186810, 183224))
            self.assertFalse(durations_match(186810, 0))

    def test_other_environments_keep_their_existing_tolerance(self):
        with patch.dict(os.environ, {"PUBLIC_BETA": "0"}):
            self.assertTrue(durations_match(180000, 182000, 2000))
            self.assertFalse(durations_match(180000, 182001, 2000))
