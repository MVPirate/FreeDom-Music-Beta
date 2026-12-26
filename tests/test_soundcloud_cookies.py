import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from backend import downloader
from backend import refresh_soundcloud_cookies as refresh


class SoundCloudCookiesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "soundcloud_cookies.txt"

    def write_cookies(self, expiry):
        self.path.write_text(
            f"{refresh.HEADER}\n"
            f"#HttpOnly_soundcloud.com\tFALSE\t/\tTRUE\t{expiry}\toauth_token\told-access\n"
            "soundcloud.com\tFALSE\t/\tTRUE\t0\toauth_refresh_token\told-refresh\n"
            "example.net\tFALSE\t/\tTRUE\t0\tunrelated\tother\n",
            encoding="utf-8",
        )

    def test_youtube_dl_uses_scoped_snapshot_without_rewriting_the_export(self):
        self.write_cookies(int(time.time()) + 3600)
        original = self.path.read_bytes()
        with patch.dict(os.environ, {"SOUNDCLOUD_COOKIES": str(self.path)}):
            with downloader._sc_ydl({"quiet": True}) as ydl:
                cookies = [(cookie.domain, cookie.name, cookie.secure) for cookie in ydl.cookiejar]
        self.assertEqual(cookies, [(".soundcloud.com", "oauth_token", True)])
        self.assertEqual(self.path.read_bytes(), original)

    def test_expired_cookie_is_replaced_and_rotated_once(self):
        self.write_cookies(1)
        with self.assertRaises(refresh.ExpiredSoundCloudCookie):
            refresh.soundcloud_cookie_snapshot(self.path)
        with patch.object(refresh, "_exchange", return_value={
            "access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600,
        }) as exchange:
            self.assertTrue(refresh.refresh_cookies(self.path, "app-id", "app-secret"))
            self.assertFalse(refresh.refresh_cookies(self.path, "app-id", "app-secret"))
        exchange.assert_called_once_with("app-id", "app-secret", "old-refresh")
        self.assertIn("new-access", refresh.soundcloud_cookie_snapshot(self.path))
        self.assertIn("new-refresh", self.path.read_text(encoding="utf-8"))

    def test_failed_exchange_preserves_file(self):
        self.write_cookies(1)
        original = self.path.read_bytes()
        with patch.object(refresh, "_exchange", return_value={"access_token": "incomplete"}):
            with self.assertRaises(ValueError):
                refresh.refresh_cookies(self.path, "app-id", "app-secret")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
