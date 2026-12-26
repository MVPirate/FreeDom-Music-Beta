import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import requests
from httpx import ASGITransport, AsyncClient

from test_mini_playlist_import import api, db, telegram_auth
from backend import downloader, external_playback as playback


PAGE = "https://soundcloud.com/artist/track"
MEDIA = "https://media.sndcdn.com/test.mp3"
TRACK = dict(provider="yandex", source_id="42", artist="Artist, Partner", title="Track", duration=180,
             url="https://music.yandex.ru/track/42", cover_url=None)
ROUTE = "/api/track/report-censored"


class UncensoredSuggestionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB_PATH", Path(root) / "suggestions.sqlite"))
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1", "BETA_AUDIO_SEARCH": "1"}))
        self.enterContext(patch.object(api.beta, "stream_admitted", return_value=True))
        self.enterContext(patch.object(api.external_catalog, "enabled", return_value=True))
        await db.init_db()
        self.user = await db.get_user(555)
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test", headers=telegram_auth(555),
        ))
        self.request = dict(url=PAGE, ticket=api.external_catalog.pack(
            TRACK, self.user["id"], api.STREAM_SECRET_KEY, scope="external-playback"))
        self.title = TRACK["title"]
        self.artist = TRACK["artist"]
        self.metadata = self.enterContext(patch.object(
            downloader, "inspect_soundcloud_metadata", side_effect=self.soundcloud))
        self.stream = self.enterContext(patch.object(playback.streams, "verify_mp3_duration", return_value=True))

    def soundcloud(self, page, match, *, details, include_streams):
        details.update(source_id="42", source_page=page, source_artist=self.artist,
                       source_title=self.title, source_duration=180,
                       progressive_urls=[MEDIA], hls_urls=[], artwork=None)
        return "match" if match.matches(self.title, self.artist) else "mismatch"

    async def suggest(self, **overrides):
        return await self.client.post(ROUTE, json={**self.request, **overrides})

    async def test_exact_concurrent_repeat_support_and_manual_confirmation(self):
        first, second = await asyncio.gather(self.suggest(), self.suggest(url=PAGE + "/"))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(first.json()["status"], "review")
        self.assertEqual(first.json()["reason"], playback.SUGGESTION_REASONS["uncensored"])
        self.assertEqual((await self.suggest()).json(), first.json())
        self.metadata.assert_called_once()
        row, = await playback.pending()
        key = playback.recording_key(TRACK)
        self.assertEqual(row["id"], key)
        self.assertEqual(len(row["suggestions"]), 1)
        self.assertIsNone((await playback.saved(key))["page_url"])
        with (patch.object(api.beta, "support_id", return_value=774),
              patch.object(api.bot, "send_message", new_callable=AsyncMock) as send):
            self.assertEqual((await self.suggest(contact_support=True)).json(), {"status": "sent"})
            target, message = send.await_args.args
            self.assertEqual(target, 774)
            for value in (key, PAGE, first.json()["reason"]):
                self.assertIn(value, message)
            self.assertNotIn(self.request["ticket"], message)
        app = api.app
        app.dependency_overrides[api.require_admin] = lambda: None
        self.addCleanup(app.dependency_overrides.pop, api.require_admin, None)
        approved = await self.client.put(f"/api/admin/external-playback/{key}",
                                         json={"provider": "soundcloud", "url": PAGE})
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(await playback.pending(), [])
        self.metadata.reset_mock()
        self.assertEqual((await self.suggest(url=PAGE + "-alternate")).json(), {"status": "approved"})
        self.metadata.assert_not_called()
        self.assertEqual((await playback.saved(key))["page_url"], PAGE)
        result = await self.client.post("/api/playback/external", json={"ticket": self.request["ticket"]})
        self.assertEqual(result.json()["status"], "ready")

    async def test_different_versions_and_missing_collaborator(self):
        for label in ("Live", "Remix", "Clean", "Explicit", "Skit"):
            self.title = f"Track ({label})"
            result = await self.suggest(url=f"{PAGE}-{label.lower()}")
            self.assertEqual(result.json()["reason"], playback.SUGGESTION_REASONS["version"])
        self.title = TRACK["title"]
        self.artist = "Artist"
        result = await self.suggest()
        self.assertEqual(result.json()["reason"], playback.SUGGESTION_REASONS["credits"])
        self.stream.assert_not_called()

    async def test_network_failure_can_retry_and_invalid_urls_never_probe(self):
        for url in ("https://soundcloud.com.evil.example/a/b", "https://soundcloud.com/a/sets/b",
                    "https://soundcloud.com/a/tracks", PAGE + "?secret_token=example",
                    "https://ru.hitmox.net/download/42", TRACK["url"]):
            self.assertEqual((await self.suggest(url=url)).status_code, 400)
        self.metadata.assert_not_called()
        with patch.object(downloader, "inspect_soundcloud_metadata", side_effect=requests.Timeout):
            self.assertEqual((await self.suggest()).json(), {"status": "retry"})
        self.assertEqual(await playback.pending(), [])
        self.assertEqual((await self.suggest()).json()["status"], "review")

    async def test_local_card_approval_is_used_in_library_and_old_revision_is_rejected(self):
        async with db.get_db() as conn:
            row = await conn.execute("""
                INSERT INTO tracks(title, artist, duration, status) VALUES (?, ?, ?, 'approved')
            """, (TRACK["title"], TRACK["artist"], TRACK["duration"]))
            track_id = row.lastrowid
            await conn.commit()
        await db.toggle_like(self.user["id"], track_id)
        suggested = await self.suggest(ticket=None, track_id=track_id)
        self.assertEqual(suggested.json()["status"], "review")
        row, = await playback.pending()
        self.assertTrue(await playback.approve(row["id"], "soundcloud", PAGE))
        card, = (await self.client.get("/api/likes")).json()["tracks"]
        self.assertEqual(card["playback_id"], row["id"])
        play = {"ticket": card["playback_ticket"]}
        self.assertEqual((await self.client.post("/api/playback/external", json=play)).json()["status"], "ready")
        async with db.get_db() as conn:
            await conn.execute("UPDATE tracks SET media_revision=media_revision+1 WHERE id=?", (track_id,))
            await conn.commit()
        self.assertEqual((await self.client.post("/api/playback/external", json=play)).status_code, 409)

    async def test_hitmo_checks_the_bound_audio_and_telegram_access(self):
        page = "https://ru.hitmox.net/song/42"
        media = "https://ru.hitmox.net/get/music/42.mp3"
        markup = f'''<div class="track" data-url="{media}">
          <a class="track__info-l" href="/song/42"><span class="track__title">Track</span>
          <span class="track__desc">Artist, Partner</span></a>
          <span class="track__fulltime">3:00</span></div>
          <div class="track" data-url="https://ru.hitmox.net/get/music/43.mp3"></div>'''
        with patch.object(api, "require_stream_subscription", side_effect=api.HTTPException(403)):
            self.assertEqual((await self.suggest(url=page)).status_code, 403)
        with patch.object(api.beta, "stream_admitted", return_value=False):
            self.assertEqual((await self.suggest(url=page)).status_code, 403)
        self.assertIn((await self.client.post(ROUTE, json={
            **self.request, "url": page,
        }, headers=telegram_auth(556))).status_code, (400, 403))
        response = MagicMock(status_code=200, text=markup)
        response.__enter__.return_value = response
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        with (patch.object(playback.streams.hitmo_parser, "_make_session", return_value=session),
              patch.object(playback.streams, "_hitmo_media", return_value=media) as resolve):
            result = await self.suggest(url=page)
            self.assertEqual(result.json()["reason"], playback.SUGGESTION_REASONS["uncensored"])
            resolve.assert_called_once_with(session, media)
            self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
