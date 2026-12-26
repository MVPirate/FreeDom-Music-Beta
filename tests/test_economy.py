import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from test_mini_playlist_import import api, imports, telegram_auth

with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
    from backend import beta_import, complaints, database as db, economy


class EconomyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {"PUBLIC_BETA": "0", "BETA_INVITE_ONLY": "0"}))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.enterContext(patch.object(db, "DB_PATH", str(self.directory / "economy.sqlite3")))
        await db.init_db()
        self.seller = (await db.get_user(101))["id"]
        self.buyer = (await db.get_user(102))["id"]

    async def execute(self, sql, args=()):
        async with db.get_db() as conn:
            await conn.execute(sql, args)
            await conn.commit()

    async def rows(self, sql, args=()):
        async with db.get_db() as conn, conn.execute(sql, args) as rows:
            return [tuple(row) for row in await rows.fetchall()]

    async def playlist(self, user_id, title, *, price=0, count=0):
        async with db.get_db() as conn:
            row = await conn.execute(
                "INSERT INTO user_playlists(user_id,title,is_public,price) VALUES (?,?,1,?)",
                (user_id, title, price),
            )
            for index in range(count):
                track = await conn.execute(
                    "INSERT INTO tracks(title,artist,status) VALUES (?,'Artist','approved')",
                    (f"{title} {index}",),
                )
                await conn.execute("INSERT INTO playlist_tracks(playlist_id,track_id) VALUES (?,?)",
                                   (row.lastrowid, track.lastrowid))
            await conn.commit()
        return row.lastrowid

    async def test_migration_preserves_balances_purchases_and_history(self):
        await self.execute("DROP VIEW economy_journal")
        await self.execute("DROP TABLE economy_manual_uploads")
        await self.execute("UPDATE users SET points=185, unlocked_themes='[\"dark\",\"blue\"]' WHERE id=?",
                           (self.buyer,))
        await self.execute("INSERT INTO profile_decorations(user_id,decoration_id,slot) VALUES (?,'vinyl','frame')",
                           (self.buyer,))
        original = await self.playlist(self.seller, "Legacy", price=23)
        await self.execute("INSERT INTO user_playlists(user_id,title,original_playlist_id) VALUES (?,'Bought',?)",
                           (self.buyer, original))
        await self.execute(db.POINTS_TRANSACTION_SQL, (self.buyer, -23, f"buy_playlist_{original}"))
        before = {table: await self.rows(f"SELECT * FROM {table}") for table in
                  ("users", "transactions", "user_playlists", "profile_decorations")}
        await db.init_db()
        await db.init_db()
        for table, rows in before.items():
            self.assertEqual(await self.rows(f"SELECT * FROM {table}"), rows)
        self.assertFalse((await db.buy_playlist(self.buyer, original))["ok"])
        await self.execute("DELETE FROM user_playlists WHERE original_playlist_id=?", (original,))
        self.assertTrue((await db.buy_playlist(self.buyer, original))["ok"])
        self.assertEqual(await self.rows("SELECT amount FROM transactions"), [(-23,)])

    async def test_sale_and_fee_and_free_publication(self):
        await self.execute("UPDATE users SET points=100 WHERE id=?", (self.buyer,))
        playlist_id = await self.playlist(self.seller, "Legacy price", price=23, count=2)
        for price in (-1, 15, 21, 155, True, 20.0):
            with self.assertRaises(ValueError):
                await db.set_playlist_price(playlist_id, price)
        result = await asyncio.gather(*(db.buy_playlist(self.buyer, playlist_id, 23) for _ in range(2)))
        self.assertEqual(sum(row["ok"] for row in result), 1)
        self.assertEqual(await self.rows("SELECT amount,kind FROM economy_journal ORDER BY id"),
                         [(-18, "transfer"), (18, "transfer"), (-5, "burn")])
        self.assertEqual(await self.rows("SELECT points FROM users ORDER BY id"), [(18,), (77,)])
        free = await self.playlist(self.seller, "Free")
        self.assertTrue(await db.set_playlist_price(free, 0))
        self.assertTrue(any(row["id"] == free for row in await db.get_market_playlists()))
        self.assertTrue((await db.buy_playlist(self.buyer, free, 0))["ok"])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM transactions"), [(3,)])

    async def test_legacy_vk_publication_spends_quota_without_minting_points(self):
        import json
        from time import time

        source = "vk:-4:2"
        track = {"source_id": source, "title": "VK track", "artist": "Artist", "duration": 180}
        await self.execute("""
            INSERT INTO mini_playlist_imports(id,user_id,title,total,duplicates,unavailable,preview,created)
            VALUES ('vk-batch',?,'VK',1,0,0,?,?)
            """, (self.buyer, json.dumps([track]), time()))
        with patch("backend.beta.downloads_paused", return_value=False):
            await imports.start(self.buyer, "vk-batch", None, None)
        job = await beta_import.claim()
        self.assertEqual(job["source_id"], source)
        audio = self.directory / "vk.mp3"
        audio.write_bytes(b"fixture")
        await beta_import.complete(job, (str(audio), None, 320, 180), approved=True)
        self.assertEqual(await self.rows("SELECT state FROM beta_quota"), [("release_spent",)])
        self.assertEqual(await self.rows("SELECT amount FROM transactions"), [])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM likes WHERE user_id=?", (self.buyer,)), [(1,)])

    async def test_cosmetics_switch_and_duplicate_purchases(self):
        await self.execute("UPDATE users SET points=500 WHERE id=?", (self.buyer,))
        with patch.dict(os.environ, {"BETA_COSMETICS_TRANSITION_AT": ""}):
            self.assertEqual(economy.decoration_catalog()["vinyl"]["price"], 60)
            await db.change_profile_decoration(self.buyer, "vinyl", "buy")
        with patch.dict(os.environ, {"BETA_COSMETICS_TRANSITION_AT": "2099-12-21T12:00:00+05:00"}):
            self.assertEqual(economy.decoration_catalog()["cassette"]["price"], 240)
        with patch.dict(os.environ, {"BETA_COSMETICS_TRANSITION_AT": "2000-12-21T12:00:00+05:00"}):
            self.assertEqual([item["price"] for item in economy.decoration_catalog().values()],
                             [80, 150, 280, 450])
            await db.change_profile_decoration(self.buyer, "vinyl", "buy")
            await db.change_profile_decoration(self.buyer, "neon", "buy")
        with self.assertRaises(ValueError):
            await db.update_user_settings(self.buyer, "blue")
        results = await asyncio.gather(*(db.buy_theme(self.buyer, "blue") for _ in range(2)))
        await db.update_user_settings(self.buyer, "blue")
        self.assertEqual(sum(bool(result.get("ok")) for result in results), 1)
        self.assertEqual(await self.rows("SELECT amount,kind FROM economy_journal ORDER BY id"),
                         [(-60, "burn"), (-150, "burn"), (-50, "burn")])

    async def test_referral_activates_after_tenth_distinct_listen_and_third_bonus(self):
        self.assertTrue(await economy.enroll_referral(103, 101))
        self.assertFalse(await economy.enroll_referral(103, 102))
        user_id = (await db.get_user(103))["id"]
        now = datetime.now(timezone.utc)
        await self.execute("UPDATE economy_referrals SET started_at=? WHERE user_id=?",
                           (economy.stamp(now - timedelta(days=4)), user_id))
        for days in (3, 2):
            await self.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES (?,30,'daily_bonus',?)",
                               (user_id, economy.stamp(now - timedelta(days=days))))
        async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test",
                               headers=telegram_auth(103)) as client:
            for index in range(10):
                await self.execute("""
                    INSERT INTO tracks(id,artist,title,duration,status) VALUES (?,'Artist',?,45,'approved')
                    """, (index + 1, f"Title {index}"))
            for index in [*range(9), 8, 9]:
                start = await client.post("/api/economy/listen/start", json={"track_id": index + 1})
                self.assertEqual(start.status_code, 200, start.text)
                token = start.json()["token"]
                finish = "/api/economy/listen/finish"
                self.assertFalse((await client.post(finish, json={"token": token})).json()["accepted"])
                await self.execute("UPDATE economy_listen_sessions SET started_at=datetime('now','-31 seconds')")
                self.assertFalse(await economy.finish_listen(self.buyer, token))
                self.assertTrue((await client.post(finish, json={"token": token})).json()["accepted"])
                self.assertFalse((await client.post(finish, json={"token": token})).json()["accepted"])
            result = await client.get("/api/profile")
            self.assertTrue(result.json()["referral_listening"])
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM economy_referral_listens"), [(10,)])
        self.assertEqual(await self.rows("SELECT points FROM users WHERE id=?", (self.seller,)), [(0,)])
        results = await asyncio.gather(*(db.claim_daily(user_id) for _ in range(2)))
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual(await self.rows("SELECT points FROM users WHERE id IN (?,?) ORDER BY id", (self.seller, user_id)),
                         [(60,), (30,)])
        self.assertFalse(await economy.referral_listening(user_id))

    async def test_referral_limits_include_historical_payouts(self):
        now = datetime.now(timezone.utc)
        self.assertTrue(await economy.enroll_referral(103, 101))
        user_id = (await db.get_user(103))["id"]
        await self.execute("UPDATE economy_referrals SET started_at=datetime('now','-20 days')")
        self.assertIsNone(await economy.start_listen(user_id, "expired"))
        await self.execute("UPDATE economy_referrals SET started_at=datetime('now','-4 days')")
        for index in range(10):
            await self.execute("INSERT INTO economy_referral_listens VALUES (?,?)", (user_id, str(index)))
        for days in (3, 2, 1):
            await self.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES (?,30,'daily_bonus',?)",
                               (user_id, economy.stamp(now - timedelta(days=days))))
        for index in range(5):
            await self.execute(db.POINTS_TRANSACTION_SQL, (self.seller, 100, f"referral_from_{900 + index}"))
        async with db.get_db() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            await economy.activate_referral(conn, user_id, now)
            await conn.commit()
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM economy_awards"), [(0,)])
        for index in range(5, 20):
            await self.execute(db.POINTS_TRANSACTION_SQL, (self.seller, 100, f"referral_from_{900 + index}"))
        await self.execute("UPDATE transactions SET created_at=datetime('now','-31 days') WHERE user_id=?",
                           (self.seller,))
        async with db.get_db() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            await economy.activate_referral(conn, user_id, now)
            await conn.commit()
        self.assertEqual(await self.rows("SELECT COUNT(*) FROM economy_awards"), [(0,)])

    async def test_manual_approval_uses_submission_and_daily_limit(self):
        for index, amount in enumerate((None, 5, 15, 5, 15)):
            audio = self.directory / f"manual-{index}.mp3"
            audio.write_bytes(str(index).encode())
            saved = await db.upload_track(self.buyer, f"Rare {index}", "Artist", str(audio),
                                          "telegram", import_source="telegram", manual_award=amount)
            if amount is None:
                await self.execute(db.POINTS_TRANSACTION_SQL, (self.buyer, 5, "upload_track"))
                with self.assertRaises(ValueError):
                    await db.update_track_status(saved["id"], "approved", self.seller, rare_upload=True)
                await db.update_track_status(saved["id"], "approved", self.seller)
            else:
                self.assertEqual(await db.update_track_status(saved["id"], "approved", self.seller,
                                                             rare_upload=True), saved["id"])
                self.assertIsNone(await db.update_track_status(saved["id"], "approved", self.seller,
                                                               rare_upload=True))
        self.assertEqual(await self.rows("SELECT amount FROM transactions ORDER BY id"),
                         [(5,), (5,), (15,), (5,)])

    async def test_complaint_dedupe_confirmation_and_limit(self):
        reporter = await db.get_user(102)
        second = await db.get_user(104)
        for index in range(4):
            path = self.directory / f"old-{index}.mp3"
            path.write_bytes(b"old")
            await self.execute("INSERT INTO tracks(id,title,artist,status,file_path) VALUES (?,?,'Artist','approved',?)",
                               (100 + index, f"Wrong {index}", str(path)))
            track_id = 100 + index
            self.assertTrue(await complaints.submit(track_id, reporter, None, "quality", ""))
            self.assertFalse(await complaints.submit(track_id, reporter, None, "quality", "https://example.com/song"))
            if index == 0:
                await complaints.submit(track_id, second, None, "quality", "https://example.com/duplicate")
            report_id = (await complaints.details(track_id))[0]["id"]
            self.assertEqual(await self.rows("SELECT COUNT(*) FROM economy_awards WHERE kind='correction'"),
                             [(min(index, 3),)])
            replacement = self.directory / f"new-{index}.mp3"
            replacement.write_bytes(f"new-{index}".encode())
            from backend.artist_import import AudioCandidate

            token = await complaints.stage(track_id, 0, AudioCandidate(str(replacement), "Telegram", None, 320, 180))
            await complaints.resolve(track_id, self.seller, token=token,
                                     exact_report_id=report_id if index == 0 else None)
            with self.assertRaises(ValueError):
                await complaints.resolve(track_id, self.seller, token=token)
        self.assertEqual(await self.rows("SELECT user_id,amount FROM transactions ORDER BY id"),
                         [(self.buyer, 20), (self.buyer, 10), (self.buyer, 10)])

    async def test_weekly_playlist_and_beta_help(self):
        small = await self.playlist(self.seller, "Small", count=14)
        with self.assertRaises(ValueError):
            await economy.weekly_playlist(small, self.seller)
        entries = []
        for index in range(4):
            user = await db.get_user(110 + index)
            entries.append(await self.playlist(user["id"], f"Winner {index}", count=15))
        self.assertTrue(await economy.weekly_playlist(entries[0], self.seller))
        self.assertFalse(await economy.weekly_playlist(entries[0], self.seller))
        other = await self.playlist((await db.get_user(110))["id"], "Same author", count=15)
        with self.assertRaises(ValueError):
            await economy.weekly_playlist(other, self.seller)
        for entry in entries[1:3]:
            self.assertTrue(await economy.weekly_playlist(entry, self.seller))
        with self.assertRaises(ValueError):
            await economy.weekly_playlist(entries[3], self.seller)
        for index, kind in enumerate(("bug", "suggestion", "suggestion")):
            self.assertTrue(await economy.beta_help(102, f"task-{index}", kind, "verified details", 101))
        self.assertFalse(await economy.beta_help(101, "task-0", "bug", "same ticket", 101))
        with self.assertRaises(ValueError):
            await economy.beta_help(102, "task-3", "bug", "verified details", 101)
