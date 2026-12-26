import asyncio
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_artist_catalog import MetadataClient, credit, release, source_track
from test_mini_playlist_import import URL, bot, db, imports
from backend import admin_artist_update, album_import, artist_catalog, artist_import, beta_import, playlist_sync


class AdminUpdateAndSyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(db, "DB_PATH", str(self.root / "test.db")))
        await db.init_db()

    def recording(self, source_id, title):
        return artist_catalog.CatalogTrack(
            1, int(source_id), str(source_id), title, "", "", (("77", "Artist"),), 180000, None,
        )

    def plan(self, tracks):
        album = artist_catalog.Release("940", "Album", 2026, "album", None, tracks)
        return artist_import.ImportPlan("77", "Artist", "Artist", [album],
                                        {item.id: (item, "Album") for item in tracks}, {}, None)

    async def ready(self, user_id, item):
        path = self.root / f"{item.id}.mp3"
        path.write_bytes(item.id.encode())
        await db.save_yandex_metadata([{"source_id": item.id, "recording": artist_catalog.recording_values(item),
                                       "releases": []}], None)
        row = await db.save_yandex_import(item.id, user_id, item.artist, item.title, 180,
                                         None, 0, None, audio=(str(path), None, 320, 180), auto_approve=True)
        return row["id"], path

    async def rows(self, sql, args=()):
        async with db.get_db() as conn, conn.execute(sql, args) as cursor:
            return [tuple(row) for row in await cursor.fetchall()]

    def stub_catalog(self, albums, extra_tracks):
        client = MetadataClient(albums, artist=credit(77, "Artist"))
        client.artists_tracks = Mock(return_value=SimpleNamespace(
            tracks=extra_tracks, pager=SimpleNamespace(page=0, per_page=20, total=len(extra_tracks)),
        ))
        client.albums_with_tracks = Mock(wraps=client.albums_with_tracks)
        self.enterContext(patch.object(artist_import, "get_yandex_client", return_value=client))
        self.enterContext(patch.object(artist_catalog.time, "sleep"))
        return client

    async def queue_bound_artist(self):
        async with db.get_db() as conn:
            await conn.execute("""
                INSERT INTO admin_artist_updates(artist_key,artist_name,artist_id,state)
                VALUES ('artist','Artist','77','queued')
            """)
            await conn.commit()

    async def test_admin_saves_valid_release_and_reports_skipped_extra_tracks(self):
        track = source_track(101, "First", artist=credit(77, "Artist"))
        extras = [SimpleNamespace(id=101, error="unavailable"), None]
        self.stub_catalog([release(941, [[track]])], extras)
        artist_import.enqueue_plan(self.plan([self.recording("102", "Existing")]), metadata_only=True)
        await self.queue_bound_artist()
        with self.assertRaises(ValueError):
            artist_import.read_plan("77")
        self.assertTrue(await admin_artist_update.run_next())
        self.assertEqual(await admin_artist_update.status(), {"done": 1})
        self.assertCountEqual(await self.rows("SELECT album_id,yandex_track_id FROM artist_catalog_tracks"),
                              [("940", "102"), ("941", "101")])
        self.assertEqual(await self.rows("SELECT id FROM artist_import_items"), [])
        self.assertEqual(await admin_artist_update.problems(), [])
        report = SimpleNamespace(text="/admin_update report", from_user=SimpleNamespace(id=3210),
                                 chat=SimpleNamespace(type="private"), answer_document=AsyncMock())
        with patch.object(bot, "ADMIN_ID", 3210):
            await bot.cmd_admin_update(report)
        document = report.answer_document.await_args.args[0]
        self.assertIn("Обновлено. Пропущено неполных записей в дополнительном списке треков: 2.",
                      document.data.decode("utf-8"))
        self.assertEqual(await admin_artist_update.enqueue(retry_problematic=True), (0, True))

    async def test_admin_reports_empty_catalog(self):
        client = self.stub_catalog([], [])
        await self.queue_bound_artist()
        await admin_artist_update.run_next()
        self.assertEqual(await admin_artist_update.status(), {"error": 1})
        self.assertEqual((await admin_artist_update.problems())[0]["reason"],
                         "Яндекс вернул пустые списки релизов и треков.")
        self.assertEqual(await admin_artist_update.enqueue(retry_problematic=True), (1, True))
        client.artists_tracks.return_value = SimpleNamespace(
            tracks=[None], pager=SimpleNamespace(page=0, per_page=20, total=1),
        )
        await admin_artist_update.run_next()
        self.assertEqual((await admin_artist_update.problems())[0]["reason"],
                         "В каталоге нет пригодных треков. Пропущено неполных записей: 1.")
        self.assertEqual(await self.rows("SELECT * FROM artist_catalog_bindings"), [])

    async def test_admin_retries_three_failed_releases_and_keeps_other_albums(self):
        failed = (4128478, 4141682, 2011241)
        track = source_track(102, "Refreshed", artist=credit(77, "Artist"))
        client = self.stub_catalog([release(item, [[track]]) for item in (940, *failed)], [])
        artist_import.enqueue_plan(self.plan([self.recording("101", "Existing")]), metadata_only=True)
        await self.queue_bound_artist()
        async with db.get_db() as conn:
            await conn.execute("UPDATE admin_artist_updates SET state='error'")
            await conn.execute("""
                INSERT INTO admin_artist_update_details(artist_key,failed_releases)
                VALUES ('artist','["4128478","4141682","2011241"]')
            """)
            await conn.commit()
        self.assertEqual(await admin_artist_update.enqueue(retry_problematic=True), (1, True))
        await admin_artist_update.run_next()
        self.assertCountEqual([call.args[0] for call in client.albums_with_tracks.call_args_list], map(str, failed))
        client.artists_tracks.assert_not_called()
        self.assertEqual(await admin_artist_update.status(), {"done": 1})
        self.assertCountEqual(await self.rows("SELECT album_id,yandex_track_id FROM artist_catalog_tracks"),
                              [("940", "101"), *((str(item), "102") for item in failed)])

    async def test_admin_keeps_catalog_on_empty_and_not_found_responses(self):
        artist_import.enqueue_plan(self.plan([self.recording("101", "Existing")]), metadata_only=True)
        albums = await self.rows("SELECT * FROM artist_catalog_albums")
        tracks = await self.rows("SELECT * FROM artist_catalog_tracks")
        client = self.stub_catalog([], [])
        await self.queue_bound_artist()
        await admin_artist_update.run_next()
        self.assertEqual(await admin_artist_update.status(), {"error": 1})
        self.assertEqual(await admin_artist_update.enqueue(retry_problematic=True), (1, True))
        client.artists_discography_albums = Mock(side_effect=admin_artist_update.NotFoundError("private-url"))
        await admin_artist_update.run_next()
        self.assertEqual((await admin_artist_update.problems())[0]["reason"],
                         "Список релизов: Яндекс не нашёл запрошенный ресурс (NotFoundError).")
        self.assertEqual(await self.rows("SELECT * FROM artist_catalog_albums"), albums)
        self.assertEqual(await self.rows("SELECT * FROM artist_catalog_tracks"), tracks)

    async def test_admin_command_is_private_and_refresh_only_imports_metadata(self):
        user = (await db.get_user(3200))["id"]
        first = self.recording("101", "Available")
        missing = self.recording("102", "Missing")
        second = self.recording("103", "Also available")
        track_id, path = await self.ready(user, first)
        second_id, second_path = await self.ready(user, second)
        message = SimpleNamespace(from_user=SimpleNamespace(id=3200), chat=SimpleNamespace(type="private"),
                                  answer=AsyncMock())
        with patch.object(bot, "ADMIN_ID", 3210):
            await bot.cmd_admin_update(message)
            message.answer.assert_not_awaited()
            message.from_user.id = 3210
            await bot.cmd_admin_update(message)
            self.assertIn("1 страниц", message.answer.await_args.args[0])
        self.assertEqual(await admin_artist_update.enqueue(), (1, False))
        client = SimpleNamespace(search=lambda *args, **kwargs: SimpleNamespace(
            artists=SimpleNamespace(results=[SimpleNamespace(id=77, name="Artist")])
        ))
        with patch.object(admin_artist_update, "get_yandex_client", return_value=client), patch.object(
            artist_import, "read_plan", return_value=self.plan([first, missing, second])
        ):
            self.assertTrue(await admin_artist_update.run_next())
        self.assertEqual(await self.rows("SELECT state FROM admin_artist_updates"), [("done",)])
        self.assertEqual(await self.rows("SELECT yandex_track_id,track_id FROM artist_catalog_tracks ORDER BY position"),
                         [("101", track_id), ("102", None), ("103", second_id)])
        self.assertEqual(await self.rows("SELECT id,file_path FROM tracks ORDER BY id"),
                         [(track_id, str(path)), (second_id, str(second_path))])
        self.assertEqual(await self.rows("SELECT id FROM artist_import_items"), [])

    async def test_admin_retry_preserves_completed_rows_and_uses_new_binding(self):
        async with db.get_db() as conn:
            await conn.executemany("""
                INSERT INTO admin_artist_updates(artist_key,artist_name,state) VALUES (?, ?, ?)
            """, [("done", "Done", "done"), ("error", "Error", "error"), ("manual", "Manual", "manual")])
            await conn.execute("INSERT INTO artist_catalog_bindings VALUES ('manual','Manual','77','Manual',0,0)")
            await conn.commit()
        message = SimpleNamespace(text="Admin Update errore", from_user=SimpleNamespace(id=3200),
                                  chat=SimpleNamespace(type="private"), answer=AsyncMock())
        with patch.object(bot, "ADMIN_ID", 3210):
            await bot.cmd_admin_update(message)
            message.answer.assert_not_awaited()
            message.from_user.id = 3210
            await bot.cmd_admin_update(message)
            self.assertIn("задач на повтор: 2", message.answer.await_args.args[0])
        self.assertEqual(await admin_artist_update.enqueue(retry_problematic=True), (2, False))
        self.assertEqual(await self.rows("SELECT artist_key,state,artist_id FROM admin_artist_updates ORDER BY artist_key"),
                         [("done", "done", None), ("error", "queued", None), ("manual", "queued", "77")])

    async def test_admin_update_uses_one_confirmed_recording_without_name_search(self):
        user = (await db.get_user(3200))["id"]
        tracks = [self.recording("101", "First")]
        for track in tracks:
            await self.ready(user, track)
        await admin_artist_update.enqueue()
        with patch.object(admin_artist_update, "get_yandex_client", side_effect=AssertionError("Name search")), (
            patch.object(artist_import, "read_plan", return_value=self.plan(tracks))
        ) as plan:
            self.assertTrue(await admin_artist_update.run_next())
            self.assertEqual(plan.call_args.args[0], "77")
        self.assertEqual(await admin_artist_update.status(), {"done": 1})

    async def test_conflicting_recordings_require_confirmation_in_existing_menu_message(self):
        user = (await db.get_user(3200))["id"]
        await self.ready(user, self.recording("101", "First"))
        await admin_artist_update.enqueue()
        with patch.object(
            admin_artist_update, "confirmed_candidates", return_value={"77": ["101"], "88": ["102"]},
        ), patch.object(
            artist_import, "read_plan",
        ) as plan:
            await admin_artist_update.run_next()
            plan.assert_not_called()
        self.assertEqual(await admin_artist_update.status(), {"manual": 1})
        message = SimpleNamespace(edit_text=AsyncMock())
        await bot.review_artist_bindings(message, "review:0")
        text = message.edit_text.await_args.args[0]
        self.assertIn("https://music.yandex.ru/track/101", text)
        keyboard = message.edit_text.await_args.kwargs["reply_markup"]
        action = keyboard.inline_keyboard[0][0].callback_data.partition(":")[2]
        await bot.review_artist_bindings(message, action)
        self.assertIn("поставлено в очередь", message.edit_text.await_args.args[0])
        self.assertEqual(await self.rows("SELECT state,artist_id FROM admin_artist_updates"), [("queued", "77")])
        await bot.review_artist_bindings(message, action)
        self.assertIn("Выбор больше недоступен", message.edit_text.await_args.args[0])

    def test_invalid_source_id_reason_does_not_expose_raw_value(self):
        reason, delay = admin_artist_update.failure_details(
            {"stage": "Чтение дискографии"},
            ValueError("Некорректный ID в ответе источника: private-token"),
        )
        self.assertEqual((reason, delay), ("Источник вернул некорректный ID.", 0))

    async def test_admin_update_stores_safe_network_reason_and_delays_retry(self):
        user = (await db.get_user(3200))["id"]
        await self.ready(user, self.recording("101", "First"))
        await admin_artist_update.enqueue()
        with patch.object(admin_artist_update, "refresh_artist",
                          side_effect=admin_artist_update.NetworkError("HTTP 429 private-token")):
            self.assertTrue(await admin_artist_update.run_next())
        self.assertIsNone(await admin_artist_update.claim())
        self.assertEqual(await self.rows("SELECT reason,retries,cooldown FROM admin_artist_update_details"),
                         [("Яндекс ограничил частоту (HTTP 429).", 1, 1)])

    async def test_admin_update_partial_release_refresh_preserves_other_albums(self):
        from dataclasses import replace

        track = self.recording("101", "First")
        initial = self.plan([track])
        await asyncio.to_thread(artist_import.enqueue_plan, initial, metadata_only=True)
        revision = (await self.rows("SELECT updated_at FROM artist_catalog_bindings"))[0][0]
        second = artist_catalog.Release("941", "Second album", 2026, "album", None, [track])
        partial = replace(initial, revision=revision, releases=[second], incomplete=("942",), partial=True)
        await admin_artist_update.enqueue()
        with patch.object(artist_import, "read_plan", return_value=partial):
            self.assertTrue(await admin_artist_update.run_next())
        self.assertEqual(await self.rows("SELECT album_id FROM artist_catalog_albums ORDER BY album_id"),
                         [("940",), ("941",)])
        self.assertEqual((await admin_artist_update.problems())[0]["reason"],
                         "Не удалось получить состав релизов. ID: 942")
        self.assertEqual(await admin_artist_update.enqueue(retry_problematic=True), (1, True))
        job = await admin_artist_update.claim()
        self.assertEqual(job["failed_releases"], ["942"])

    def test_discography_retry_fetches_only_failed_release_details(self):
        requested = []
        client = SimpleNamespace(artists=lambda *a, **k: [SimpleNamespace(id=77, name="Artist")],
                                 artists_discography_albums=lambda *a, **k: None,
                                 albums_with_tracks=lambda album_id, **kwargs: requested.append(album_id))
        source = artist_catalog.CatalogSource(client, delay=0)
        incomplete = []
        with patch.object(source, "pages", return_value={"945": object(), "946": object()}), (
            patch.object(source, "release", side_effect=ValueError("Incomplete"))
        ):
            _, releases = source.discography("77", incomplete=incomplete, only_releases={"946"})
        self.assertEqual((requested, incomplete, releases), (["946"], ["946"], []))

    async def test_admin_artist_menu_edits_one_message_and_checks_access(self):
        message = bot.Message.model_construct(chat=SimpleNamespace(type="private"))
        callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=3200), answer=AsyncMock(),
                                   data="admin_artists:all")
        with patch.object(bot, "ADMIN_ID", 3210), patch.object(bot.Message, "edit_text", AsyncMock()) as edit, (
            patch.object(bot.Message, "answer", AsyncMock())
        ) as send, patch.object(admin_artist_update, "enqueue", AsyncMock(return_value=(2, True))) as enqueue:
            await bot.process_admin_panel(callback)
            enqueue.assert_not_awaited()
            edit.assert_not_awaited()
            callback.from_user.id = 3210
            for action in ("", ":status", ":all", ":retry", ":back"):
                callback.data = "admin_artists" + action
                await bot.process_admin_panel(callback)
            self.assertEqual(edit.await_count, 5)
            self.assertIn("Админ-панель", edit.await_args.args[0])
            self.assertEqual(enqueue.await_args_list[0].kwargs, {"retry_problematic": False})
            self.assertEqual(enqueue.await_args_list[1].kwargs, {"retry_problematic": True})
            send.assert_not_awaited()
            keyboard = edit.await_args_list[0].kwargs["reply_markup"]
            report_button = next(button for row in keyboard.inline_keyboard for button in row
                                 if button.text == "ошибки.txt")
            callback.data = report_button.callback_data
            with patch.object(admin_artist_update, "problems", AsyncMock(return_value=[
                {"artist_name": "Artist", "state": "error", "reason": "Пустой каталог.", "candidates": "{}"},
            ])) as problems, patch.object(bot.Message, "answer_document", AsyncMock()) as send_report:
                callback.from_user.id = 3200
                await bot.process_admin_panel(callback)
                problems.assert_not_awaited()
                callback.from_user.id = 3210
                await bot.process_admin_panel(callback)
                problems.assert_awaited_once_with(include_warnings=True)
                document = send_report.await_args.args[0]
                self.assertEqual(document.filename, "artist-update-report.txt")
                self.assertIn("Пустой каталог.", document.data.decode("utf-8"))
            self.assertEqual(enqueue.await_count, 2)

    async def test_sync_appends_exact_new_tracks_without_touching_existing_audio(self):
        self.enterContext(patch.object(playlist_sync, "ZoneInfo", return_value=timezone(timedelta(hours=3))))
        user = (await db.get_user(3300))["id"]
        await db.give_premium(user, 3)
        playlist = (await db.create_user_playlist(user, "Keep"))["id"]
        original, original_path = await self.ready(user, self.recording("103", "Same title"))
        match, _ = await self.ready(user, self.recording("104", "Next"))
        await db.add_track_to_playlist(playlist, original, 0)
        sync_id = await playlist_sync.save_source(user, None, {
            "source_url": URL, "source_title": "Source", "source_count": 1,
        }, playlist, None)
        job = await playlist_sync.claim_job(int(time()))
        self.assertEqual(job["id"], sync_id)
        download = AsyncMock(return_value=None)
        original_entry = {"source_id": "103", "artist": "Artist", "title": "Same title", "duration": 180}
        await playlist_sync._record_scan(job, [original_entry], "Source", [])
        await playlist_sync._work_items(job, download)
        await playlist_sync._record_scan(job, [
            {"source_id": "104", "artist": "Artist", "title": "Next", "duration": 180},
            {**original_entry, "source_id": "105"},
        ], "Source", [])
        await playlist_sync._work_items(job, download)
        self.assertEqual(await self.rows("SELECT track_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position",
                                         (playlist,)), [(original,), (match,)])
        self.assertEqual(original_path.read_bytes(), b"103")
        self.assertEqual([call.args[1]["source_track_id"] for call in download.await_args_list], ["105"])

    async def test_playlist_first_publishes_without_rewards(self):
        await self.check_race(album_first=False)

    async def test_album_first_publishes_without_rewards(self):
        await self.check_race(album_first=True)

    async def check_race(self, *, album_first):
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1", "BETA_AUDIO_SEARCH": "1"}))
        admin, buyer, helper = [(await db.get_user(tg))["id"] for tg in (3410, 3401, 3402)]
        track = self.recording("106", "Racing")
        await asyncio.to_thread(artist_import.enqueue_plan, self.plan([track]), metadata_only=True)
        code = await album_import.create_request(helper, "Artist", "940")
        request = await album_import.open_request(helper, code)
        revision, _ = await album_import.prepare_request(helper, request["id"], ["106"])
        await album_import.start_request(helper, request["id"], revision)
        item = await artist_import.claim()
        path = self.root / "helper.mp3"
        path.write_bytes(b"candidate")
        await artist_import.save_search_result(item, artist_import.AudioCandidate(str(path), "SoundCloud", None, 320, 180, 180000))
        async with db.get_db() as conn:
            import json
            await conn.execute("""
                INSERT INTO mini_playlist_imports(id,user_id,title,total,duplicates,unavailable,preview,created)
                VALUES ('playlist',?,'Example',1,0,0,?,?)
            """, (buyer, json.dumps([{"source_id": "106", "artist": "Artist", "title": "Racing",
                                      "duration": 180, "recording": artist_catalog.recording_values(track)}]), time()))
            await conn.commit()
        # Stage a legacy audio job that was already queued before metadata-only imports.
        with (patch.dict("os.environ", {"PUBLIC_BETA": "0"}),
              patch("backend.beta.downloads_paused", return_value=False)):
            await imports.start(buyer, "playlist", None, None)
        job = await beta_import.claim()
        file = self.root / "import.mp3"
        file.write_bytes(b"independent candidate")
        if album_first:
            await beta_import.complete(job, (str(file), None, 320, 180))
            result = await artist_import.review(item["id"], item["attempt"], True, admin)
            self.assertIsNone(await beta_import.claim())
        else:
            await beta_import.complete(job, (str(file), None, 320, 180), approved=True)
            result = await artist_import.review(item["id"], item["attempt"], True, admin)
            self.assertTrue(result["reused"])
        self.assertEqual(result["reward"], 0)
        self.assertEqual(await self.rows("SELECT count(*) FROM tracks WHERE status='approved'"), [(1,)])
        self.assertEqual(await self.rows("SELECT id,points FROM users WHERE id IN (?,?) ORDER BY id", (buyer, helper)),
                         [(buyer, 0), (helper, 0)])
        self.assertEqual((await imports.statuses(buyer, "playlist"))[0]["counts"]["ready"], 1)

    async def test_beta_quota_counts_tracks_across_requests(self):
        self.enterContext(patch.dict("os.environ", {"PUBLIC_BETA": "1"}))
        helper = (await db.get_user(3500))["id"]
        tracks = [self.recording(str(i), f"Track {i}") for i in range(1, 52)]
        await asyncio.to_thread(artist_import.enqueue_plan, self.plan(tracks), metadata_only=True)
        code = await album_import.create_request(helper, "Artist", "940")
        request = await album_import.open_request(helper, code)
        revision, count = await album_import.prepare_request(helper, request["id"], [track.id for track in tracks])
        self.assertEqual(count, 50)
        self.assertEqual(await album_import.start_request(helper, request["id"], revision), 50)
        code = await album_import.create_request(helper, "Artist", "940")
        request = await album_import.open_request(helper, code)
        with self.assertRaisesRegex(ValueError, "50 треков"):
            await album_import.prepare_request(helper, request["id"], ["51"])

    async def test_playlist_track_populates_confirmed_release_and_links_on_publication(self):
        user = (await db.get_user(3600))["id"]
        await asyncio.to_thread(artist_import.enqueue_plan, self.plan([self.recording("101", "Original")]),
                                metadata_only=True)
        added = self.recording("109", "New single")
        entry = {
            "source_id": added.id, "title": added.title, "artist": added.artist,
            "recording": artist_catalog.recording_values(added),
            "releases": [("945", "Single", None)],
            "album_placements": [("945", "Single", 2026, "single", None, 1, 1)],
        }
        await db.save_yandex_metadata([entry], None)
        self.assertEqual(await self.rows("SELECT release_type FROM artist_catalog_albums WHERE album_id='945'"),
                         [("single",)])
        self.assertEqual(await self.rows("SELECT track_id FROM artist_catalog_tracks WHERE album_id='945'"), [(None,)])
        track_id, _ = await self.ready(user, added)
        self.assertEqual(await self.rows("SELECT track_id FROM artist_catalog_tracks WHERE album_id='945'"),
                         [(track_id,)])
