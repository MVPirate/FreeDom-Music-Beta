import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

from test_mini_playlist_import import api, db, telegram_auth
from backend import offline


class BetaOfflineTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_theme_and_track_99_to_101(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(db, "DB_PATH", str(Path(directory.name) / "offline.db")))
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1", "BETA_OFFLINE_PILOT_IDS": "555"}))
        await db.init_db()
        user = (await db.get_user(555))["id"]
        stranger = (await db.get_user(556))["id"]
        playlist = (await db.create_user_playlist(user, "Pilot"))["id"]
        other = (await db.create_user_playlist(user, "Other"))["id"]
        foreign = (await db.create_user_playlist(stranger, "Foreign"))["id"]
        async with db.get_db() as conn:
            await conn.execute("UPDATE users SET is_premium=1, premium_expires_at='2099-01-01T00:00:00+00:00'")
            await conn.executemany("INSERT INTO tracks(title,artist,status,file_id) VALUES (?, 'Artist', 'approved', 'stub')",
                                   [(f"Song {i}",) for i in range(1, 102)])
            await conn.executemany("""
                INSERT INTO playlist_tracks(playlist_id,track_id,position,added_at) VALUES (?, ?, ?, ?)
            """, [(playlist, i, 101-i, f"2026-01-01 10:{i//60:02d}:{i%60:02d}") for i in range(1, 100)])
            await conn.commit()
        chat = (await db.get_or_create_telegram_chat(user, 555))["id"]
        self.assertFalse(await db.create_telegram_topic(chat, foreign, "Foreign"))
        self.assertTrue(await db.create_telegram_topic(chat, playlist, "Pilot"))
        self.assertTrue(await db.create_telegram_topic(chat, playlist, "Pilot"))
        self.assertFalse(await db.create_telegram_topic(chat, other, "Other"))
        telegram = SimpleNamespace(edit_message_media=AsyncMock(), delete_message=AsyncMock())
        sent = []

        async def send(bot, chat_id, thread, track, check_claim):
            sent.append(track["id"])
            return 500 + track["id"], "telegram-audio"

        async def run_claim(*, mark_dirty=False):
            if mark_dirty:
                async with db.get_db() as conn:
                    await conn.execute("UPDATE telegram_topics SET rev=rev+1, run_after=NULL")
                    await conn.commit()
            claims = await db.claim_topics()
            self.assertEqual(len(claims), 1)
            claim = claims[0]
            try:
                await offline.sync_topic(telegram, claim["id"], claim["sync_token"])
            except ValueError as exc:
                await db.retry_topic(claim["id"], claim["sync_token"], str(exc))
                raise

        async def add(track_id):
            async with db.get_db() as conn:
                await conn.execute("INSERT INTO playlist_tracks(playlist_id,track_id,position) VALUES (?, ?, ?)",
                                   (playlist, track_id, 0))
                await conn.commit()

        with patch.object(offline, "create_topic", AsyncMock(return_value=4)), patch.object(
            offline, "send_track", side_effect=send
        ):
            async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test",
                                   headers=telegram_auth(555)) as client:
                preview = await client.get("/api/offline/beta-preview", params={"playlist_id": playlist})
                self.assertEqual(preview.json(), {"remaining_today": 100, "remaining_total": 500, "new_tracks": 99})
            await run_claim(mark_dirty=True)
            self.assertEqual(sent, list(range(1, 100)))
            await add(100)
            await run_claim(mark_dirty=True)
            await add(101)
            await run_claim(mark_dirty=True)
            await run_claim(mark_dirty=True)
        self.assertEqual(sent, list(range(1, 101)))
        telegram.delete_message.assert_not_awaited()
        async with db.get_db() as conn, conn.execute(
            "SELECT COUNT(*), MIN(message_id), MAX(message_id) FROM telegram_topic_tracks"
        ) as cursor:
            self.assertEqual(tuple(await cursor.fetchone()), (100, 501, 600))

        async with db.get_db() as conn:
            async with conn.execute("SELECT id FROM telegram_topics WHERE playlist_id=?", (playlist,)) as cursor:
                topic_id = (await cursor.fetchone())[0]
            await conn.executemany("INSERT INTO beta_offline_quota VALUES (?, ?, 'past')",
                                   [(user, i) for i in range(1000, 1399)])
            await conn.commit()
        with patch.object(offline, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.now(offline.beta_import.TIMEZONE) + timedelta(days=1)
            self.assertEqual(await offline.offline_capacity(topic_id), 1)
            contenders = [101, 102]
            reservations = await asyncio.gather(*(offline.reserve_offline_send(topic_id, tid) for tid in contenders))
            winner, = [tid for tid, reserved in zip(contenders, reservations) if reserved]
            self.assertEqual(await offline.offline_capacity(topic_id), 0)
            self.assertIsNone(await offline.reserve_offline_send(topic_id, winner))
            async with db.get_db() as conn:
                self.assertEqual((await offline.beta_import.one(conn, "SELECT COUNT(*) FROM beta_offline_quota"))[0], 499)
            await offline.refund_offline_send(topic_id, winner)
            self.assertEqual(await offline.offline_capacity(topic_id), 1)
            with patch.object(offline, "send_track", side_effect=ValueError("Source unavailable")):
                with self.assertRaises(ValueError):
                    await run_claim(mark_dirty=True)
            self.assertEqual(await offline.offline_capacity(topic_id), 1)
            with patch.object(offline, "send_track", side_effect=send):
                await run_claim(mark_dirty=True)
                await run_claim(mark_dirty=True)
            self.assertEqual(sent, list(range(1, 102)))
            self.assertEqual(await offline.offline_capacity(topic_id), 0)
            async with db.get_db() as conn:
                self.assertEqual((await offline.beta_import.one(conn, "SELECT COUNT(*) FROM beta_offline_quota"))[0], 500)
