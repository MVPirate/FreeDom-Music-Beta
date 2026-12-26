import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from backend import playback_admission as admission


class BackgroundAdmissionTest(unittest.TestCase):
    def test_parser_observes_another_process_and_recovers(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "BETA_PLAYBACK_ADMISSION_DIR": root, "BETA_PLAYBACK_BACKGROUND": "1",
        }):
            parser_check = (
                "from backend.playback_admission import snapshot;"
                "print(snapshot()['parser_deferred'])"
            )
            with admission.foreground():
                with admission.foreground():
                    self.assertFalse(admission.allow_background(kind="parser"))
                self.assertEqual(len(list(Path(root).iterdir())), 1)
                self.assertEqual(subprocess.check_output([sys.executable, "-c", parser_check]).strip(), b"True")
            self.assertEqual(subprocess.check_output([sys.executable, "-c", parser_check]).strip(), b"False")

    def test_expired_signal_and_background_switch(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "BETA_PLAYBACK_ADMISSION_DIR": root, "BETA_PLAYBACK_BACKGROUND": "0",
        }):
            marker = Path(root) / "play-123"
            marker.touch()
            os.utime(marker, (1, 1))
            self.assertFalse(admission.snapshot()["parser_deferred"])
            self.assertFalse(admission.allow_background(kind="next"))
