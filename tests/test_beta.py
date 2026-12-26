import asyncio
import sqlite3
import tempfile
import unittest
from collections import deque
from contextlib import closing, nullcontext
from pathlib import Path
from time import monotonic, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from test_artist_catalog import source_track
from test_mini_playlist_import import URL, api, bot, db, imports, parser, telegram_auth
from backend import beta


class BetaTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.enterContext(patch.object(db, "DB_PATH", str(self.path / "music.db")))
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1"}))
        self.enterContext(patch("logging.Logger.info"))
        self.enterContext(patch.object(beta, "admission_write_lock", asyncio.Lock()))
        await db.init_db()
        self.http = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test", headers=telegram_auth(502),
        ))

    async def test_server_health_requires_admin_and_reports_cpu_memory_and_disk(self):
        (self.path / "stat").write_text("cpu 130 0 60 905 5 0 0 0 0 0\n", encoding="utf-8")
        (self.path / "meminfo").write_text(
            "MemTotal: 4096 kB\nMemAvailable: 1024 kB\nSwapTotal: 512 kB\nSwapFree: 256 kB\n",
            encoding="utf-8",
        )
        health = api.server_health
        snapshot = health.snapshot
        with (patch.object(api, "ADMIN_ID", 700),
              patch.object(health, "_last_cpu_sample", (monotonic() - 5, 1000, 850, 0)),
              patch.object(health, "_last_cpu_percent", None),
              patch.object(health, "snapshot", side_effect=lambda path: snapshot(path, proc=self.path)) as sample):
            unauthorized = await self.http.get("/api/admin/server-health")
            self.assertEqual(unauthorized.status_code, 403)
            sample.assert_not_called()
            response = await self.http.get("/api/admin/server-health", headers=telegram_auth(700))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        data = response.json()
        self.assertEqual(data["cpu"]["used_percent"], 40)
        self.assertEqual(data["cpu"]["io_wait_percent"], 5)
        self.assertEqual(data["memory"]["used_bytes"], 3072 * 1024)
        self.assertEqual(data["memory"]["used_percent"], 75)
        self.assertEqual(data["swap"]["used_percent"], 50)
        self.assertGreater(data["disk"]["total_bytes"], 0)
        self.assertEqual(data["import_queue"]["working"], 0)

    async def test_health_probe_is_public_and_metrics_exclude_monitoring_traffic(self):
        health = api.server_health
        self.enterContext(patch.dict("os.environ", {"BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": "502"}))

        async def upstream(scope, receive, send):
            await send({"type": "http.response.start", "status": 503})

        async def send(message):
            pass

        with patch.object(health, "_api_samples", deque(maxlen=50_000)), patch.object(api, "ADMIN_ID", 502):
            probe = await self.http.get("/api/healthz", headers={"Authorization": ""})
            self.assertEqual((probe.status_code, probe.json()), (200, {"status": "ok"}))
            self.assertEqual(probe.headers["cache-control"], "no-store")
            await self.http.get("/api/search?q=Song")
            measure = health.ApiResponseMetrics(upstream)
            for path in ("/api/test", "/api/healthz", "/api/stream/2"):
                await measure({"type": "http", "path": path}, None, send)
            response = await self.http.get("/api/admin/server-health")
            self.assertEqual(response.status_code, 200)
            sample = response.json()["api"]
            self.assertEqual((sample["requests"], sample["errors_5xx"], sample["error_percent"]), (2, 1, 50))
            self.assertGreaterEqual(sample["p95_ms"], 0)

    async def test_mini_app_subscription_gates_direct_access_and_existing_signed_stream(self):
        channel = "@FM_bot_channel"
        self.enterContext(patch.dict("os.environ", {
            "BOT_REQUIRED_CHANNEL": channel, "BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": "502",
        }))
        account = await db.get_user(502)
        audio = self.path / "registered.mp3"
        audio.write_bytes(b"fixture")
        track = await db.upload_track(account["id"], "Test", "Artist", str(audio), "telegram", duration=180)
        await db.update_track_status(track["id"], "approved", None)
        signed = f"/api/stream/{track['id']}?" + api.generate_stream_token(track["id"], account["id"])
        with patch.object(api.channel_subscription, "has_required_channel_membership", AsyncMock(return_value=False)) as check:
            guest = await self.http.get("/api/beta", headers={"Authorization": ""})
            self.assertEqual(guest.json()["admission"], "open_telegram")
            check.assert_not_awaited()
            status = await self.http.get("/api/beta")
            self.assertEqual(status.json()["admission"], "subscribe_channel")
            self.assertEqual(status.json()["channel_url"], "https://t.me/FM_bot_channel")
            for path in ("/api/profile", "/api/playlist-import/current", signed):
                response = await self.http.get(path)
                self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual((await self.http.post("/api/beta/admission")).status_code, 403)
            check.assert_awaited_with(api.bot, channel, 502, refresh=False)
            check.return_value = None
            self.assertEqual((await self.http.get("/api/beta")).json()["admission"], "subscription_unavailable")
            self.assertEqual((await self.http.get("/api/profile")).status_code, 503)
            check.return_value = True
            response = await self.http.get(signed)
            self.assertEqual((response.status_code, response.content), (200, b"fixture"))
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            self.assertEqual((await self.http.get("/api/profile")).status_code, 200)
            await beta.request_admission(503)
            status = await self.http.get("/api/beta?check_subscription=true", headers=telegram_auth(503))
            self.assertEqual(status.json()["admission"], "waiting")
            self.assertTrue(status.json()["auto_admission"])
            check.assert_awaited_with(api.bot, channel, 503, refresh=True)
            result = await self.http.post("/api/beta/admission", headers=telegram_auth(503))
            self.assertEqual(result.json()["admission"], "admitted")
            self.assertEqual(await beta.next_auto_admission_notice(), 503)

    async def test_last_auto_admission_place_and_notification_are_unique(self):
        self.enterContext(patch.dict("os.environ", {"BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": "501"}))
        await beta.request_admission(502)
        await beta.request_admission(504)
        await beta.admit_wave(502, 1)
        with (patch.object(beta, "AUTO_ADMISSION_LIMIT", 3),
              patch.object(beta, "admission_write_lock", nullcontext())):
            results = await asyncio.gather(
                beta.request_admission(504, subscription_confirmed=True),
                beta.request_admission(505, subscription_confirmed=True),
            )
            self.assertCountEqual(results, ["admitted", "waiting"])
            winner = (504, 505)[results.index("admitted")]
            self.assertEqual(await beta.request_admission(winner, subscription_confirmed=True), "admitted")
            self.assertEqual(await beta.next_auto_admission_notice(), winner)
            with patch.object(bot.bot, "send_message", AsyncMock(
                side_effect=bot.TelegramForbiddenError(method=None, message="test blocked"),
            )) as send:
                self.assertTrue(await bot.send_next_beta_admission_notice())
                send.assert_awaited_once()
            self.assertEqual(await beta.admission_status(winner), "admitted")
            self.assertIsNone(await beta.next_auto_admission_notice())

    async def test_closed_beta_waitlist_gates_direct_import_catalog_and_audio(self):
        self.enterContext(patch.dict("os.environ", {"BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": "506"}))
        account = await db.get_user(502)
        status = (await self.http.get("/api/beta")).json()
        self.assertEqual(status, {"enabled": True, "admission": "not_requested"})
        self.assertEqual((await self.http.get("/api/search?q=Song")).status_code, 403)
        self.assertEqual((await self.http.post("/api/playlist-import/preview", json={"url": URL})).status_code, 403)
        audio = self.path / "stream.mp3"
        audio.write_bytes(b"0123456789")
        await db.save_yandex_metadata([{
            "source_id": "2", "recording": ("2", "Song", 180000, "[]", None), "releases": [],
        }], None)
        track = await db.save_yandex_import("2", account["id"], "Artist", "Song", 180, None, 0, None,
                                            audio=(str(audio), None, 320, 180), auto_approve=True)
        track_id = track["id"]
        legacy = f"/api/stream/{track_id}?{api.generate_stream_token(track_id, account['id'])}"
        self.assertEqual((await self.http.get(legacy)).status_code, 403)
        self.assertEqual((await self.http.get("/api/search", headers=telegram_auth(506))).status_code, 200)
        responses = await asyncio.gather(*[self.http.post("/api/beta/admission") for _ in range(3)])
        self.assertEqual([res.json() for res in responses], [{"admission": "waiting"}] * 3)
        self.assertEqual(await beta.pending_admission(), ([502], 1))

        message = bot.Message.model_construct(chat=SimpleNamespace(type="private"), message_id=10)
        callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=777),
                                   data="admin_beta_waitlist:5:502", answer=AsyncMock())
        with (patch.object(bot, "ADMIN_ID", 700), patch.object(bot.Message, "edit_text", AsyncMock()) as edit,
              patch.object(bot.bot, "send_message", AsyncMock()) as notify):
            await bot.process_admin_panel(callback)
            self.assertEqual(await beta.admission_status(502), "waiting")
            callback.from_user.id = 700
            await bot.process_admin_panel(callback)
            await bot.process_admin_panel(callback)
            notify.assert_awaited_once()
            self.assertEqual(notify.await_args.args[0], 502)
            callback.data = "admin_beta_waitlist:pause"
            await bot.process_admin_panel(callback)
            self.assertFalse(beta.pause_marker().exists())
            buttons = edit.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertEqual(edit.await_args.args[0], "Точно приостановить скачивания?")
            stale = buttons[0][0].callback_data
            callback.data = buttons[1][0].callback_data
            await bot.process_admin_panel(callback)
            self.assertIn("Лист ожидания", edit.await_args.args[0])
            callback.data = stale
            await bot.process_admin_panel(callback)
            self.assertFalse(beta.pause_marker().exists())
            callback.data = "admin_beta_waitlist:pause"
            await bot.process_admin_panel(callback)
            callback.data = edit.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
            await bot.process_admin_panel(callback)
            self.assertTrue(beta.pause_marker().exists())
            callback.data = "admin_beta_waitlist:resume"
            await bot.process_admin_panel(callback)
            self.assertFalse(beta.pause_marker().exists())
        self.assertEqual(await beta.admission_status(502), "admitted")
        self.assertEqual((await self.http.get("/api/search?q=Song")).status_code, 200)
        stream = await self.http.get(legacy, headers={"Range": "bytes=0-3"})
        self.assertEqual((stream.status_code, stream.content), (206, b"0123"))
        self.assertEqual((await self.http.get("/api/beta", headers={"Authorization": "TWA invalid"})).json(),
                         {"enabled": True, "admission": "open_telegram"})

    async def test_start_adds_pending_account_once_without_creating_catalog_user(self):
        self.enterContext(patch.dict("os.environ", {"BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": ""}))
        message = SimpleNamespace(chat=SimpleNamespace(type="private"), from_user=SimpleNamespace(id=507, username=None, first_name="Test", last_name=None),
                                  answer=AsyncMock())
        with patch.object(bot, "_ensure_user", AsyncMock()) as ensure:
            await bot.cmd_start(message, SimpleNamespace(args=None))
            await bot.cmd_start(message, SimpleNamespace(args=None))
            ensure.assert_not_awaited()
        self.assertEqual(await beta.pending_admission(), ([507], 1))
        self.assertIn("в списке ожидания", message.answer.await_args.args[0])
        self.assertIn('<a href="https://t.me/FM_bot_channel">наш канал</a>', message.answer.await_args.args[0])
        self.assertIn("Одобряем доступ к боту волнами", message.answer.await_args.args[0])
        self.assertTrue(message.answer.await_args.kwargs["reply_markup"].remove_keyboard)

    async def test_new_waitlist_entries_notify_admin_once_across_bot_and_miniapp(self):
        self.enterContext(patch.dict("os.environ", {"BETA_INVITE_ONLY": "1", "BETA_INVITE_IDS": ""}))
        async with db.get_db() as conn:
            await conn.executescript("""
                DROP TRIGGER beta_admission_queue_notification;
                DROP TABLE beta_admission_notifications;
                INSERT INTO beta_admission(telegram_id, requested_at) VALUES (500, 1);
            """)
        await db.init_mini_app_schema()
        self.assertIsNone(await beta.next_admission_notice())

        message = SimpleNamespace(chat=SimpleNamespace(type="private"), from_user=SimpleNamespace(id=507, username=None, first_name="Test", last_name=None),
                                  answer=AsyncMock())
        await bot.cmd_start(message, SimpleNamespace(args=None))
        for telegram_id in (507, 502, 502):
            res = await self.http.post("/api/beta/admission", headers=telegram_auth(telegram_id))
            self.assertEqual(res.json(), {"admission": "waiting"})

        with patch.object(bot, "ADMIN_ID", 700), patch.object(bot.bot, "send_message", AsyncMock()) as send:
            send.side_effect = bot.TelegramNetworkError(method=None, message="test disconnect")
            with self.assertRaises(bot.TelegramNetworkError):
                await bot.send_next_beta_admission_notice()
            self.assertEqual(await beta.next_admission_notice(), 507)
            send.reset_mock(side_effect=True)
            self.assertTrue(await bot.send_next_beta_admission_notice())
            self.assertTrue(await bot.send_next_beta_admission_notice())
            self.assertFalse(await bot.send_next_beta_admission_notice())
            self.assertEqual([call.args[0] for call in send.await_args_list], [700, 700])
            self.assertIn("507", send.await_args_list[0].args[1])
            self.assertIn("502", send.await_args_list[1].args[1])
        self.assertEqual(await beta.pending_admission(), ([500, 507, 502], 3))

    async def test_support_assignment_delivery_failure_and_reply(self):
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"), from_user=SimpleNamespace(id=502),
            text="550", answer=AsyncMock(),
        )
        await bot.cmd_support(message)
        self.assertIn("пока не назначена", message.answer.await_args.args[0])
        with patch.object(bot, "ADMIN_ID", 700), patch.object(bot, "prompt_support_id", AsyncMock()) as prompt:
            await bot.cmd_setsupport(message)
            prompt.assert_not_awaited()
            message.from_user.id = 700
            await bot.cmd_setsupport(message)
            prompt.assert_awaited_once()
        with patch.object(bot.bot, "send_message", AsyncMock(
            side_effect=bot.TelegramForbiddenError(method=None, message="chat blocked"),
        )) as send:
            await bot.accept_support_id(message)
            self.assertEqual(await beta.support_id(), 550)
            self.assertIn("chat blocked", message.answer.await_args.args[0])
            self.assertEqual(send.await_args.args[0], 550)
            send.reset_mock(side_effect=True)
            message.from_user.id = 502
            await bot.cmd_support(message)
            self.assertEqual(message.answer.await_args.args[0], bot.SUPPORT_PROMPT)
            message.text, message.reply_to_message = "Помогите с импортом", SimpleNamespace(text=bot.SUPPORT_PROMPT)
            await bot.relay_support_message(message)
            forwarded = send.await_args.args[1]
            self.assertIn("Помогите с импортом", forwarded)
            self.assertEqual(send.await_args.args[0], 550)
            message.from_user.id = 550
            message.text, message.reply_to_message.text = "Ответ", forwarded
            await bot.relay_support_message(message)
            self.assertEqual(send.await_args.args[0], 502)
            with patch.object(api, "ADMIN_ID", 700):
                self.assertEqual((await self.http.get("/api/admin/playlist-import-activity",
                                                    headers=telegram_auth(550))).status_code, 403)

    async def test_search_exact_artist_and_joint_release_with_year(self):
        owner = await db.get_user(502)
        async with db.get_db() as conn:
            await conn.execute("""
                INSERT INTO tracks(title, artist, status, uploaded_by) VALUES ('Тестовая песня', 'Баста', 'approved', ?)
            """, (owner["id"],))
            await conn.execute("INSERT INTO artist_catalog_bindings VALUES ('гуф','Гуф','173','Гуф',0,0)")
            await conn.executemany("""
                INSERT INTO artist_catalog_albums(artist_key,album_id,title,year,release_type)
                VALUES ('гуф',?,?,?,'album')
            """, [("41", "Баста / Гуф", 2010), ("42", "Другой альбом", 2010), ("43", "Баста / Гуф", 2021)])
            await conn.execute("""
                INSERT INTO artist_catalog_tracks VALUES
                    ('гуф','41',1,1,'81','Тестовая песня','Баста, Гуф',180000,NULL)
            """)
            await conn.commit()
        exact = await self.http.get("/api/search", params={"q": "БАСТА!"})
        self.assertEqual(exact.json()["artist_page"], "Баста")
        self.assertEqual(exact.json()["tracks"][0]["title"], "Тестовая песня")
        response = await self.http.get("/api/search", params={"q": "бАстА — ГуФ, 2010"})
        album = response.json()["albums"][0]
        self.assertEqual((album["album_id"], album["year"], album["artist"]), ("41", 2010, "Гуф"))
        opened = await self.http.get("/api/artist_albums/41", params={"artist": album["artist"]})
        self.assertEqual(opened.json()["album"]["tracks"][0]["artist"], "Баста, Гуф")
        by_title = await self.http.get("/api/search", params={"q": "Другой альбом"})
        self.assertEqual(by_title.json()["albums"][0]["album_id"], "42")

    async def test_feedback_duplicate_rate_limit_and_admin_export(self):
        path = "/api/beta/feedback"
        message = {"request_id": str(uuid4()), "text": "Первая строка\nВторая строка"}
        invalid = await self.http.post(path, json=message, headers={"Authorization": "TWA invalid"})
        self.assertEqual(invalid.status_code, 401)
        replies = await asyncio.gather(*(self.http.post(path, json=message) for _ in range(2)))
        self.assertEqual([reply.status_code for reply in replies], [200, 200])
        conflict = await self.http.post(path, json={**message, "text": "Изменённый текст обращения"})
        self.assertEqual(conflict.status_code, 409)
        for _ in range(4):
            added = await self.http.post(path, json={**message, "request_id": str(uuid4())})
            self.assertEqual(added.status_code, 200)
        blocked = await self.http.post(path, json={**message, "request_id": str(uuid4())})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual((await self.http.post(path, json=message)).status_code, 200)

        chat = SimpleNamespace(type="private")
        document = AsyncMock()
        message_obj = bot.Message.model_construct(chat=chat)
        callback = SimpleNamespace(data="admin_feedback", from_user=SimpleNamespace(id=502),
                                   answer=AsyncMock(), message=message_obj)
        with (patch.object(bot, "ADMIN_ID", 700), patch.object(bot.Message, "answer_document", document),
              patch.object(bot.Message, "edit_text", AsyncMock())):
            await bot.process_admin_panel(callback)
            document.assert_not_awaited()
            callback.from_user.id = 700
            await bot.process_admin_panel(callback)
            document.assert_awaited_once()
            export = document.await_args.args[0]
            self.assertEqual(export.filename, "beta-feedback.txt")
            self.assertEqual(export.data.decode("utf-8").count("502 — Первая строка\n    Вторая строка"), 5)

    async def test_chat_and_miniapp_share_catalogue_import_and_pause(self):
        playlist = SimpleNamespace(title="Тест", tracks=[source_track(i, f"Song {i}") for i in (1, 2)],
                                   track_count=2, visibility="public")
        user = await db.get_user(502)
        with patch.object(parser, "get_yandex_client",
                          return_value=SimpleNamespace(users_playlists=lambda **kwargs: playlist)):
            tracks, _, _ = parser.parse_yandex_import(URL)
            await db.save_yandex_metadata(tracks, None)
            audio = self.path / "catalog.mp3"
            audio.write_bytes(b"catalog")
            saved = await db.save_yandex_import(
                "1", user["id"], tracks[0]["artist"], tracks[0]["title"], 180, None, 0, None,
                audio=(str(audio), "https://music.yandex.ru/track/1", 320, 180), auto_approve=True,
            )
            chat = SimpleNamespace(type="private")
            message = SimpleNamespace(chat=chat, answer=AsyncMock())
            command = bot.CommandObject(prefix="/", command="import", args=URL)
            with patch.object(bot, "_ensure_user", AsyncMock(return_value=user)), patch.object(
                imports, "parse_yandex_import", wraps=parser.parse_yandex_import
            ) as source:
                await bot.cmd_import(message, command)
                markup = message.answer.await_args.kwargs["reply_markup"]
                data = markup.inline_keyboard[0][0].callback_data
                batch_id = data.removeprefix("beta_import:")
                callback = SimpleNamespace(message=bot.Message.model_construct(chat=chat), from_user=SimpleNamespace(id=502),
                                           data=data, answer=AsyncMock())
                with patch.object(bot.Message, "answer", AsyncMock()):
                    await bot.start_beta_likes_import(callback)
                    await bot.cmd_import(message, command)
                preview_response = await self.http.post("/api/playlist-import/preview", json={"url": URL})
                self.assertEqual(preview_response.json()["id"], batch_id)
                self.assertEqual(source.call_count, 1)

            marker = self.path / "pause-downloads"
            marker.touch()
            self.assertTrue(beta.downloads_paused(self.path))
            start_url = f"/api/playlist-import/{batch_id}/start"
            first, second = await asyncio.gather(self.http.post(start_url, json={}), self.http.post(start_url, json={}))
            self.assertEqual(first.json(), second.json())
            self.assertEqual(first.json()["counts"]["queued"], 2)
            self.assertTrue(await imports.process_metadata_portion())
            current = await self.http.get(f"/api/playlist-import/{batch_id}")
            self.assertEqual(current.json()["counts"]["ready"], 2)
            other = await self.http.post(start_url, json={"new_title": "Дубликат назначения"})
            self.assertNotEqual(other.json()["id"], batch_id)
            self.assertEqual((await self.http.get(f"/api/playlist-import/{batch_id}", headers=telegram_auth(503))).status_code, 404)
            self.assertEqual((await db.check_download_limit(user["id"]))["used"], 0)
            self.assertFalse(await imports.pending_items())
            stream = await self.http.get(f"/api/get_stream_url/{saved['id']}")
            self.assertEqual((await self.http.get(stream.json()["url"])).content, b"catalog")
            self.assertEqual((await self.http.get(f"/api/stream/{saved['id']}")).status_code, 403)
            marker.unlink()
            with patch.object(beta.shutil, "disk_usage", return_value=SimpleNamespace(free=3 * 1024**3)):
                self.assertFalse(beta.downloads_paused(self.path))

    async def test_migration_on_copy_and_repeat(self):
        await db.get_user(502)
        with closing(sqlite3.connect(db.DB_PATH)) as conn:
            conn.executescript("DROP TABLE beta_feedback; DROP TABLE beta_link_checks; DROP TABLE beta_import_destinations;")
            copy = self.path / "pre-beta-copy.db"
            with closing(sqlite3.connect(copy)) as target:
                conn.backup(target)
        with patch.object(db, "DB_PATH", str(copy)):
            await db.init_mini_app_schema()
            user = await db.get_user(502)
            await beta.submit_feedback(user["id"], str(uuid4()), "Сообщение на старой базе")
            await db.init_mini_app_schema()
            self.assertIn("502 — Сообщение", (await beta.feedback_export()).decode())
            async with db.get_db() as conn, conn.execute("PRAGMA integrity_check") as cursor:
                self.assertEqual((await cursor.fetchone())[0], "ok")

    async def test_preview_allows_only_five_per_user_and_two_server_wide(self):
        playlist = SimpleNamespace(title="Большой", tracks=[], track_count=501, visibility="public")
        endpoint = "/api/playlist-import/preview"
        with patch.object(parser, "get_yandex_client",
                          return_value=SimpleNamespace(users_playlists=lambda **kwargs: playlist)):
            for attempt in range(5):
                result = await self.http.post(endpoint, json={"url": URL})
                self.assertEqual(result.status_code, 400, attempt)
                self.assertIn("Не удалось прочитать треки", result.json()["detail"])
            self.assertEqual((await self.http.post(endpoint, json={"url": URL})).status_code, 429)
        now = time()
        async with db.get_db() as conn:
            await conn.executemany("INSERT INTO beta_link_checks VALUES (?, ?, ?, ?, NULL)",
                                   [(user_id, URL, now, now + 60) for user_id in (100, 101)])
            await conn.commit()
        with patch.object(imports, "fetch_preview", AsyncMock()) as fetch:
            result = await self.http.post(endpoint, json={"url": URL}, headers=telegram_auth(503))
            self.assertEqual(result.status_code, 429)
            fetch.assert_not_awaited()
