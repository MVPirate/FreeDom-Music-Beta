#!/usr/bin/env python3
"""Check a music SQLite database before deploying liked-playlist sync."""

import argparse
import sqlite3
import sys
from pathlib import Path

LIKED_TITLE = "❤️ Мне нравится"
OK, INFO, WARN, BLOCK = "✅ OK", "🟡 INFO", "⚠️ WARN", "🔴 BLOCK"
MB = 1_000_000
FAILED_APPROVED = "source = 'failed_download' AND status = 'approved'"
BROKEN_APPROVED = (
    FAILED_APPROVED
    + " AND (file_path IS NULL OR file_path = '')"
    + " AND (file_id IS NULL OR file_id = '')"
)
STALE_TOPIC = "state = 'syncing' AND datetime(updated_at) < datetime('now', '-10 minutes')"


def confirm():
    """Treat an empty answer or closed stdin as a decline."""
    try:
        return input("Apply? y/N: ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def apply_fix(db, sql, rows=None):
    """Commit one fix or roll it back in full before reporting the error."""
    try:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(sql) if rows is None else db.executemany(sql, rows)
        changed = cursor.rowcount
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    print(f"  Исправлено строк: {changed}")


def check_playlists(db, fix):
    """List duplicate titles with evidence for manual identification."""
    has_flag = any(col["name"] == "is_system" for col in db.execute("PRAGMA table_info(user_playlists)"))
    groups = db.execute(
        """SELECT user_id, GROUP_CONCAT(id) AS ids, COUNT(*) AS total
           FROM user_playlists WHERE title = ?
           GROUP BY user_id HAVING COUNT(*) > 1 ORDER BY user_id""",
        (LIKED_TITLE,),
    ).fetchall()
    if not groups:
        print(f"{OK} Одноимённых плейлистов у одного владельца нет.")
        return OK

    status = BLOCK if has_flag else WARN
    print(f"{status} Владельцев с одноимёнными плейлистами: {len(groups)}.")
    flag = "p.is_system" if has_flag else "NULL"
    for group in groups:
        print(f"  user_id={group['user_id']}, ids={group['ids']}, count={group['total']}")
        details = db.execute(
            f"""SELECT p.id, {flag} AS is_system,
                       EXISTS (
                           SELECT 1 FROM telegram_topics t
                           JOIN telegram_chats c ON c.id = t.chat_id
                           WHERE t.playlist_id = p.id AND c.user_id = p.user_id
                       ) AS has_topic,
                       (SELECT COUNT(*) FROM playlist_tracks pt WHERE pt.playlist_id = p.id) AS tracks,
                       (SELECT COUNT(*) FROM likes l WHERE l.user_id = p.user_id) AS likes
                FROM user_playlists p WHERE p.user_id IS ? AND p.title = ? ORDER BY p.id""",
            (group["user_id"], LIKED_TITLE),
        )
        for row in details:
            print(f"    id={row['id']}, is_system={row['is_system']}, topic={bool(row['has_topic'])}, "
                  f"playlist_tracks={row['tracks']}, likes={row['likes']}")
    print("  Сверьте ID с привязкой к теме и содержимым плейлиста перед деплоем.")
    if has_flag:
        print("  Частичный UNIQUE проверяет только строки с is_system=1.")
    return status


def check_topics(db, fix):
    """Reset only syncing topics whose updated_at proves they are stale."""
    has_timestamp = any(col["name"] == "updated_at" for col in db.execute("PRAGMA table_info(telegram_topics)"))
    age_fields = (
        f"updated_at, datetime(updated_at) AS parsed_at, ({STALE_TOPIC}) AS stale"
        if has_timestamp else "NULL AS updated_at, NULL AS parsed_at, NULL AS stale"
    )

    def syncing_topics():
        return db.execute(
            f"""SELECT id, chat_id, playlist_id, state, rev, synced_rev, {age_fields}
                FROM telegram_topics WHERE state = 'syncing' ORDER BY updated_at, id"""
        ).fetchall()

    topics = syncing_topics()
    stale = sum(row["stale"] == 1 for row in topics)
    unknown = sum(row["parsed_at"] is None for row in topics)
    status = WARN if stale or unknown else OK
    print(f"{status} Тем в syncing: {len(topics)}. Старше 10 минут: {stale}. Возраст неизвестен: {unknown}.")
    if not has_timestamp:
        print("  Колонки updated_at нет. Возраст тем определить нельзя, Q3 не исправляет их.")
    for row in topics:
        age = "возраст неизвестен" if row["parsed_at"] is None else "старше 10 минут" if row["stale"] else "до 10 минут"
        print(f"  id={row['id']}, chat_id={row['chat_id']}, playlist_id={row['playlist_id']}, "
              f"state={row['state']}, rev={row['rev']}, synced_rev={row['synced_rev']}, "
              f"updated_at={row['updated_at']!r} ({age})")
    if fix and stale:
        apply_fix(db, f"""UPDATE telegram_topics SET state = 'ready', run_after = datetime('now', '+1 minute')
                          WHERE {STALE_TOPIC}""")
        remains = any(row["stale"] or row["parsed_at"] is None for row in syncing_topics())
        status = WARN if remains else OK
        print(f"  {status} Проверка Q3 после исправления.")
    return status


def check_failed_downloads(db, fix):
    """Report approved failed downloads for inspection."""
    rows = db.execute(
        f"SELECT id, artist, title, status, file_id, file_path FROM tracks WHERE {FAILED_APPROVED} ORDER BY id"
    ).fetchall()
    status = INFO if rows else OK
    print(f"{status} Одобренных failed_download: {len(rows)}.")
    for row in rows:
        print(f"  id={row['id']}, {row['artist']!r} — {row['title']!r}, status={row['status']}, "
              f"file_id={row['file_id']!r}, file_path={row['file_path']!r}")
    return status


def check_broken_tracks(db, fix):
    """Demote confirmed broken tracks that still meet the blocker criteria."""
    rows = db.execute(
        f"SELECT id, artist, title FROM tracks WHERE {BROKEN_APPROVED} ORDER BY id"
    ).fetchall()
    status = BLOCK if rows else OK
    print(f"{status} Одобренных failed_download без file_id и file_path: {len(rows)}.")
    for row in rows:
        print(f"  id={row['id']}, {row['artist']!r} — {row['title']!r}")
    if fix and rows:
        print("  Перевести показанные треки в pending?")
        if confirm():
            apply_fix(db, f"UPDATE tracks SET status = 'pending' WHERE id = ? AND {BROKEN_APPROVED}",
                      ((row["id"],) for row in rows))
            remaining = db.execute(f"SELECT COUNT(*) FROM tracks WHERE {BROKEN_APPROVED}").fetchone()[0]
            status = BLOCK if remaining else OK
            print(f"  {status} Блокирующих треков осталось: {remaining}.")
        else:
            print("  Исправление отменено.")
    return status


def check_null_tracks(db, fix):
    """Remove only playlist entries without a track, after confirmation."""
    query = "SELECT COUNT(*) FROM playlist_tracks WHERE track_id IS NULL"
    count = db.execute(query).fetchone()[0]
    status = WARN if count else OK
    print(f"{status} Строк playlist_tracks с NULL track_id: {count}.")
    if fix and count:
        print("  Удалить строки playlist_tracks с NULL track_id?")
        if confirm():
            apply_fix(db, "DELETE FROM playlist_tracks WHERE track_id IS NULL")
            count = db.execute(query).fetchone()[0]
            status = WARN if count else OK
            print(f"  {status} Строк с NULL track_id осталось: {count}.")
        else:
            print("  Исправление отменено.")
    return status


def check_wal(path):
    """Report sidecar sizes without trying to checkpoint the database."""
    sizes = {}
    for suffix in ("-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        try:
            sizes[suffix] = sidecar.stat().st_size
        except FileNotFoundError:
            print(f"  {sidecar.name}: отсутствует")
        else:
            print(f"  {sidecar.name}: {sizes[suffix] / MB:.2f} MB")
    if sizes.get("-wal", 0) > 100 * MB:
        print(f"{WARN} WAL больше 100 MB. Проверьте checkpoint и долгие транзакции.")
        return WARN
    print(f"{OK} WAL не превышает 100 MB.")
    return OK


def main():
    """Open an existing database, run each block and report the deploy verdict."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="путь к SQLite-базе")
    parser.add_argument("--fix", action="store_true", help="разрешить безопасные исправления")
    args = parser.parse_args()
    mode = "rw" if args.fix else "ro"
    try:
        path = args.db.resolve()
        size = path.stat().st_size / MB
        db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, isolation_level=None)
    except (OSError, sqlite3.Error) as exc:
        print(f"{BLOCK} Не удалось открыть базу: {exc}", file=sys.stderr)
        return 2

    try:
        db.row_factory = sqlite3.Row
        journal = db.execute("PRAGMA journal_mode").fetchone()[0]
        print(f"Database: {path}, journal_mode: {journal}, size: {size:.2f} MB")
        blocks = (
            ("Q1: Дубликаты плейлистов «❤️ Мне нравится»", check_playlists, (db, args.fix)),
            ("Q3: Застрявшие темы в syncing", check_topics, (db, args.fix)),
            ("Q5a: Одобренные failed_download", check_failed_downloads, (db, args.fix)),
            ("Q5b: Битые approved failed_download", check_broken_tracks, (db, args.fix)),
            ("Q9: NULL track_id в playlist_tracks", check_null_tracks, (db, args.fix)),
            ("Q10: Зависшие транзакции / WAL", check_wal, (path,)),
        )
        results = []
        for title, check, parameters in blocks:
            print(f"\n=== {title} ===")
            try:
                results.append(check(*parameters))
            except (OSError, sqlite3.Error) as exc:
                print(f"{BLOCK} Проверка или исправление не завершено: {exc}")
                results.append(BLOCK)
    except sqlite3.Error as exc:
        print(f"{BLOCK} Не удалось прочитать базу: {exc}", file=sys.stderr)
        return 2
    finally:
        db.close()

    warnings, blockers = results.count(WARN), results.count(BLOCK)
    print(f"\nИТОГО: {len(results)} block, {warnings} warnings, {blockers} blockers")
    print("🔴 Fix before deploy" if blockers else "⚠️ Deploy with caution" if warnings else "✅ Can deploy")
    return int(bool(blockers))


if __name__ == "__main__":
    sys.exit(main())
