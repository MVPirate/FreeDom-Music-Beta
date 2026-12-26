import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.types import Update

with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:test", "YANDEX_TOKEN": "test"}):
    import bot
    from backend import admin_users, beta, config, database as db


class AdminUsersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(db, "DB_PATH", str(Path(directory.name) / "test.db")))
        self.enterContext(patch.dict(os.environ, {
            "PUBLIC_BETA": "1", "BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": "300",
            "ADMIN_REGISTRATION_TEST_IDS": "100, 200", "BOT_REQUIRED_CHANNEL": "",
        }))
        for module in (bot, admin_users, beta, config):
            self.enterContext(patch.object(module, "ADMIN_ID", 100))
        self.enterContext(patch.object(admin_users, "pending_confirmation", None))
        self.request = self.enterContext(patch.object(bot.bot.session, "make_request", new_callable=AsyncMock))
        await db.init_db()
        self.admin = await db.get_user(100)
        self.owner = await db.get_user(200)
        self.other = await db.get_user(300)
        await beta.request_admission(200)
        await beta.admit_wave(200, 1)
        await beta.request_admission(400)
        playlist = await db.create_user_playlist(self.owner["id"], "Мой плейлист")
        self.playlist_id = playlist["id"]
        async with db.get_db() as conn:
            track = await conn.execute("""
                INSERT INTO tracks(title, artist, status, uploaded_by) VALUES ('Song', 'Artist', 'approved', ?)
            """, (self.other["id"],))
            self.track_id = track.lastrowid
            await db.add_track_to_playlist(self.playlist_id, self.track_id, conn=conn)
            await conn.commit()

    async def update(self, user_id, value, *, command=False, username=None, last_name=None):
        self.request.reset_mock()
        sender = {"id": user_id, "is_bot": False, "first_name": "<Тест>",
                  "username": username, "last_name": last_name}
        message = {"message_id": 10, "date": 1770000000, "chat": {"id": user_id, "type": "private"}}
        if command:
            event = {"message": dict(message, from_user=sender, text=value)}
        else:
            event = {"callback_query": {"id": "click", "from": sender, "chat_instance": "chat",
                                        "message": message, "data": value}}
        await bot.dp.feed_update(bot.bot, Update.model_validate(dict(event, update_id=1)))
        return [call.args[1] for call in self.request.await_args_list]

    def button(self, calls, caption):
        for call in calls:
            for row in getattr(getattr(call, "reply_markup", None), "inline_keyboard", []):
                for button in row:
                    if button.text == caption:
                        return button.callback_data
        self.fail(f"Кнопка не найдена: {caption}")

    async def open_confirmation(self):
        menu = await self.update(100, "/admin", command=True)
        group = await self.update(100, self.button(menu, "Пользователи и доступ"))
        page = await self.update(100, self.button(group, "Список пользователей"))
        self.button(page, "Нет данных · 200")
        card = await self.update(100, self.button(page, "Нет данных · 200"))
        return await self.update(100, self.button(card, "Сбросить регистрацию для теста"))

    async def test_cancel_then_reset_and_repeat_start(self):
        confirmation = await self.open_confirmation()
        old_confirm = self.button(confirmation, "Подтвердить сброс")
        await self.update(100, self.button(confirmation, "Отмена"))
        await self.update(100, old_confirm)
        self.assertEqual(await beta.admission_status(200), "admitted")

        await self.update(200, "/start", command=True, username="tester", last_name="Фамилия")
        card = await self.update(100, "admin_users:card:0:200")
        self.assertIn("<b>&lt;Тест&gt; Фамилия</b>\nTelegram ID: <code>200</code>\n@tester", card[-1].text)
        ask = await self.update(100, self.button(card, "Сбросить регистрацию для теста"))
        self.assertIn("&lt;Тест&gt; Фамилия", ask[-1].text)
        self.assertIn("<code>200</code>", ask[-1].text)
        confirm = self.button(ask, "Подтвердить сброс")
        await self.update(100, confirm)
        self.assertEqual(await beta.admission_status(200), "not_requested")
        self.assertEqual(await beta.next_admission_notice(), 400)

        with patch.dict(os.environ, {"BOT_REQUIRED_CHANNEL": "@test"}), patch.object(
            bot, "has_required_channel_membership", new_callable=AsyncMock, return_value=False
        ) as membership, patch.object(
            bot.bot, "me", new_callable=AsyncMock, return_value=SimpleNamespace(username="test_bot")
        ):
            blocked = await self.update(200, "/start", command=True)
            self.assertIn("Подпишитесь", blocked[-1].text)
            self.assertTrue(membership.await_args.kwargs["refresh"])
        self.assertEqual(await beta.admission_status(200), "not_requested")

        waiting = await self.update(200, "/start", command=True)
        self.assertIn("в списке ожидания", waiting[-1].text)
        await self.update(100, confirm)
        self.assertEqual(await beta.admission_status(200), "waiting")
        await beta.admit_wave(400, 2)
        welcome = await self.update(200, "/start", command=True)
        self.assertIn("Привет! Я FreeDom Music Bot", welcome[-1].text)
        owner = await db.get_user(200)
        self.assertEqual(owner["id"], self.owner["id"])
        self.assertIsNone(owner["telegram_username"])
        self.assertIsNone(owner["telegram_last_name"])
        self.assertEqual((await db.get_user_playlists(owner["id"]))[0]["id"], self.playlist_id)
        self.assertEqual((await db.get_playlist_by_id(self.playlist_id))["user_id"], owner["id"])
        self.assertEqual([row["id"] for row in await db.get_playlist_tracks(self.playlist_id)], [self.track_id])
        self.assertEqual(await db.get_user(300), self.other)

    async def test_permissions_and_pagination(self):
        for user_id in range(500, 508):
            await db.get_user(user_id)
        page = await self.update(100, "admin_users:page:0")
        second = await self.update(100, self.button(page, "→"))
        self.assertIn("2/2", second[-1].text)
        ask = await self.open_confirmation()
        confirm = self.button(ask, "Подтвердить сброс")
        cancel = self.button(ask, "Отмена")
        self.assertEqual(await self.update(300, "/admin", command=True), [])
        for action in ("admin_users:page:0", "admin_users:card:0:200",
                       "admin_users:reset:0:200", confirm, cancel, "admin_back"):
            denied = await self.update(300, action)
            self.assertEqual(len(denied), 1)
            self.assertIn("Нет прав", denied[0].text)
        for protected in (100, 300):
            denied = await self.update(100, f"admin_users:reset:0:{protected}")
            self.assertIn("запрещён", denied[0].text)
        with patch.dict(os.environ, {"ADMIN_REGISTRATION_TEST_IDS": "100"}):
            denied = await self.update(100, confirm)
            self.assertIn("запрещён", denied[0].text)
        self.assertEqual(await beta.admission_status(200), "admitted")

    async def test_preinvited_user_follows_current_beta_settings(self):
        confirmation = await self.open_confirmation()
        await self.update(100, self.button(confirmation, "Подтвердить сброс"))
        with patch.dict(os.environ, {"BETA_INVITE_IDS": "200,300"}):
            welcome = await self.update(200, "/start", command=True)
        self.assertIn("Привет! Я FreeDom Music Bot", welcome[-1].text)
        self.assertEqual(await beta.admission_status(200), "not_requested")

    async def test_legacy_username_and_names_update_without_start(self):
        async with db.get_db() as conn:
            await conn.execute("UPDATE users SET username='old_handle' WHERE telegram_id=200")
            await conn.commit()
        page = await self.update(100, "admin_users:page:0")
        self.button(page, "@old_handle · 200")
        await self.update(200, "/help", command=True)
        page = await self.update(100, "admin_users:page:0")
        self.button(page, "<Тест> · 200")
        row = await db.get_user(200)
        self.assertIsNone(row["username"])
        self.assertIsNone(row["telegram_username"])

    async def test_migrates_existing_user_rows(self):
        async with db.get_db() as conn:
            for column in ("telegram_username", "telegram_first_name", "telegram_last_name"):
                await conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
            await conn.commit()
        await db.init_db()
        old_user = await db.get_user(200)
        self.assertEqual(old_user["id"], self.owner["id"])
        self.assertIsNone(old_user["telegram_first_name"])
        await self.update(200, "/start", command=True, username="tester")
        updated = await db.get_user(200)
        self.assertEqual(updated["telegram_first_name"], "<Тест>")
        self.assertEqual(updated["telegram_username"], "tester")
        self.assertEqual((await db.get_playlist_by_id(self.playlist_id))["user_id"], old_user["id"])
