from urllib.parse import urlsplit
from backend import touch_diagnostics
from fastapi import Body, FastAPI, Request, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, FileResponse, Response, RedirectResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import uvicorn
import logging
from html import escape as esc
from pathlib import Path
from mutagen import File as MutagenFile
import hmac
import hashlib
import time
import json
import re
from contextlib import asynccontextmanager, nullcontext, suppress
from io import BytesIO
from sqlite3 import OperationalError
from typing import Literal

# --- НОВЫЕ ИМПОРТЫ ДЛЯ АДМИН-ПРЕВЬЮ ---
import subprocess
import asyncio
import os
from shutil import disk_usage
# --------------------------------------

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import FSInputFile, LabeledPrice, BufferedInputFile
from aiogram.utils.web_app import WebAppUser, safe_parse_webapp_init_data

from dotenv import load_dotenv
from backend import beta, beta_import, external_catalog, external_playback, external_streams, channel_subscription, mini_playlist_import, server_health, vk_artwork, yandex_trends
from backend import playback_rollout, source_moderation
from backend.playback_duration import durations_match
from backend import audio_cache, visible_preparation, tide_demand, tide_demand_api
from backend.stream_equalizer import stream_file as equalized_stream_file
from backend import playback_diagnostics as playback_diag
from backend import playback_admission, playback_journal, playback_monitor, wave
from backend.preparation_lifecycle import PreparationDisconnected, wait_for_preparation
from backend import playback_lab
from backend import playback_memory
from uuid import uuid4
from backend.refresh_soundcloud_cookies import soundcloud_cookie_status

# Загружаем переменные из .env
load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
STREAM_SECRET_KEY = os.getenv("STREAM_SECRET_KEY", "super_secret_fallback_key") 
ADMIN_ID = int(os.getenv("ADMIN_ID", 0))

from backend.database import (
    get_user, claim_daily, daily_bonus_available_at, search_tracks, check_download_limit,
    reserve_track_delivery, get_track_by_id, increment_track_download,
    get_user_by_internal_id, delete_track,
    create_user_playlist, rename_user_playlist, get_user_playlists, add_track_to_playlist, get_playlist_tracks,
    get_level_progress, set_playlist_price, get_market_playlists, buy_playlist,
    clear_user_likes, clear_user_playlist, delete_user_playlist, remove_playlist_from_market,
    toggle_like, get_user_liked_tracks, get_user_liked_track_ids, get_user_stats,
    remove_track_from_playlist, get_playlist_by_id,
    set_playlist_custom_cover, get_similar_artists, get_trending_tracks,
    get_trending_artists, get_artist_tracks, get_artist_albums, get_artist_album, get_artist_album_cover, get_vk_album_cover_url,
    get_track_artist_pages, get_yandex_track_cover_url,
    set_track_file_id,
    update_user_settings, buy_theme,
    get_wave_recommendations, record_track_listen, record_external_track_listen,
    is_premium_active, parse_premium_expiry, get_pending_tracks, update_track_status, delete_track, get_admin_stats,
    get_or_create_telegram_chat, create_telegram_topic, LIKED_PLAYLIST_TITLE, sync_liked_playlist
)
from backend.database import (
    PROFILE_DECORATIONS, change_profile_decoration, get_profile_decorations,
    get_artist_cover, set_artist_cover, get_playlist_market_preview, set_playlist_preview_tracks,
    init_mini_app_schema, save_telegram_profile, points_earned_today,
    PREMIUM_MONTH_DAYS, PREMIUM_PLANS, premium_invoice_payload, premium_quote,
)
from backend.display_title import display_title
from backend.artist_catalog import cover_url as yandex_cover_url
from backend.import_messages import PLAYLIST_IMPORT_INSTRUCTIONS
from backend import operations, playlist_sync
from backend.database import (
    catalog_search_tokens, find_artist_page, get_catalog_artist_id, get_catalog_artist_name, get_confirmed_track_release,
    get_catalog_local_recording_ids, get_catalog_local_recording_matches, get_local_yandex_recording_ids,
    resolve_guf_page, search_catalog_albums,
)
from backend import album_import
from backend import complaints, economy, playback_source_policy
from backend.wave import refresh_artist_links
from backend.playlist_media import TRAILER_MAX_BYTES, upload_playlist_trailer

# --- НОВЫЙ ИМПОРТ ДЛЯ FFMPEG/SOUNDCLOUD ---
from backend.downloader import (
    fix_audio_tags, FFMPEG_PATH, find_soundcloud_link, extract_telegram_thumbnail
)
# -----------------------------------------

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(_app: FastAPI):
    if beta.enabled() and (len(STREAM_SECRET_KEY) < 32 or STREAM_SECRET_KEY == TELEGRAM_BOT_TOKEN):
        raise RuntimeError("Для PUBLIC_BETA задайте отдельный STREAM_SECRET_KEY длиной не менее 32 символов.")
    await init_mini_app_schema()
    wave_refresh = asyncio.create_task(refresh_artist_links())

    async def warm_trending_artists():
        while beta.search_enabled():
            try:
                await external_catalog.warm_artist_pages(await get_trending_artists(limit=6))
            except Exception:
                logger.exception("Could not warm trending artist pages")
            await asyncio.sleep(900)

    artist_refresh = asyncio.create_task(warm_trending_artists())
    cache = audio_cache.configured() if beta.enabled() else None
    cache_cleanup = asyncio.create_task(cache.maintenance_loop()) if cache else None
    demand_worker = asyncio.create_task(tide_demand_api.worker()) if beta.enabled() else None
    try:
        yield
    finally:
        if demand_worker:
            demand_worker.cancel()
            with suppress(asyncio.CancelledError):
                await demand_worker
        await external_playback.stop_pending_playback()
        if cache_cleanup:
            cache_cleanup.cancel()
            with suppress(asyncio.CancelledError):
                await cache_cleanup
        wave_refresh.cancel()
        with suppress(asyncio.CancelledError):
            await wave_refresh
        artist_refresh.cancel()
        with suppress(asyncio.CancelledError):
            await artist_refresh


async def channel_admission(telegram_id: int | None, *, refresh=False):
    channel = channel_subscription.required_channel()
    if not channel or telegram_id == ADMIN_ID:
        return None
    if telegram_id is None:
        return "open_telegram"
    allowed = await channel_subscription.has_required_channel_membership(bot, channel, telegram_id, refresh=refresh)
    if allowed is True:
        return None
    return "subscribe_channel" if allowed is False else "subscription_unavailable"


async def require_subscription(telegram_id: int):
    admission = await channel_admission(telegram_id)
    if admission:
        playback_diag.mark("channel", admission)
    if admission == "open_telegram":
        raise HTTPException(401, "Откройте Mini App в Telegram.")
    if admission == "subscribe_channel":
        raise HTTPException(403, channel_subscription.CHANNEL_REQUIRED, headers={"Cache-Control": "private, no-store"})
    if admission == "subscription_unavailable":
        raise HTTPException(503, channel_subscription.CHANNEL_UNAVAILABLE, headers={"Cache-Control": "private, no-store"})


async def check_beta_access(request: Request):
    with playback_diag.measure("beta_gate"):
        await enforce_beta_access(request)


async def enforce_beta_access(request: Request):
    path = request.scope["route"].path
    if beta.admin_only():
        # Native media requests cannot send Telegram initData. The mirror handler
        # checks its scoped, expiring media grant, admin identity and subscription.
        if not path.startswith("/api/") or path in {
            "/api/healthz", "/api/beta", "/api/stream/{track_id}",
            "/api/stream/{track_id}/equalized", "/api/stream/{track_id}/lab",
            "/api/stream_trailer/{playlist_id}", "/api/playback/audio-cache",
            "/api/playback/hitmo-mirror",
        }:
            return
        user = get_tg_user(request)
        request.state.beta_telegram_user = user
        if ADMIN_ID and user and user.id == ADMIN_ID:
            return
        if ADMIN_ID and user is None and path in {
            "/api/cover/{track_id}", "/api/artist_cover", "/api/artist_albums/{album_id}/cover",
            "/api/stream_playlist_cover/{playlist_id}",
        }:
            ticket = request.cookies.get("fm_admin_preview", "")
            if external_catalog.unpack(ticket, ADMIN_ID, STREAM_SECRET_KEY, scope="admin-preview"):
                return
        raise HTTPException(403, "Сервис временно доступен только администратору.",
                            headers={"Cache-Control": "private, no-store"})
    if not beta.admission_required() and not channel_subscription.required_channel():
        return
    if not path.startswith("/api/") or path in {
        "/api/beta", "/api/beta/admission", "/api/healthz", "/api/stream/{track_id}", "/api/stream_trailer/{playlist_id}",
        "/api/stream/{track_id}/equalized", "/api/stream/{track_id}/lab", "/api/cover/{track_id}", "/api/artist_cover",
        "/api/artist_albums/{album_id}/cover",
        "/api/stream_playlist_cover/{playlist_id}", "/api/playback/audio-cache",
    }:
        return
    user = get_tg_user(request)
    request.state.beta_telegram_user = user
    if user is None:
        raise HTTPException(401, "Откройте Mini App в Telegram.")
    await require_subscription(user.id)
    if beta.admission_required() and await beta.admission_status(user.id) != "admitted":
        raise HTTPException(403, beta.ADMISSION_MESSAGE, headers={"Cache-Control": "private, no-store"})


async def require_stream_subscription(user_id: int):
    if channel_subscription.required_channel():
        account = await get_user_by_internal_id(user_id)
        if account is None:
            raise HTTPException(403, channel_subscription.CHANNEL_REQUIRED)
        await require_subscription(account["telegram_id"])


app = FastAPI(lifespan=lifespan, dependencies=[Depends(check_beta_access)])
bot = Bot(token=TELEGRAM_BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


app.add_middleware(playback_diag.Middleware, logger=logger)
logging.getLogger("uvicorn.access").addFilter(playback_diag.RedactStreamQuery())

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(server_health.ApiResponseMetrics)


@app.get("/healthz", include_in_schema=False)
@app.get("/api/healthz", include_in_schema=False)
async def api_healthcheck(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok"}

@app.get("/", response_class=HTMLResponse)
async def read_index():
    with open("frontend/index.html", "r", encoding="utf-8") as f:
        config = json.dumps(playback_rollout.configuration(beta_enabled=beta.enabled())).replace("<", "\\u003c")
        html = f.read().replace('{"mode":"yanix"}<!--playback-rollout-->', config, 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

@app.get("/assets/cassette.webp", include_in_schema=False)
async def cassette_artwork():
    return FileResponse(
        Path(__file__).resolve().parent / "frontend" / "cassette.webp",
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=86400"},
    )

def get_tg_user(request: Request) -> WebAppUser | None:
    if hasattr(request.state, "beta_telegram_user"):
        return request.state.beta_telegram_user
    auth_header = request.headers.get("Authorization", "")
    init_data = ""
    
    if auth_header.startswith("TWA "):
        init_data = auth_header[4:]
    else:
        init_data = request.query_params.get("tgWebAppData", "")
    
    if not init_data:
        return None
        
    try:
        parsed = safe_parse_webapp_init_data(token=TELEGRAM_BOT_TOKEN, init_data=init_data)
        return parsed.user
    except Exception:
        logger.warning("Не удалось проверить данные авторизации Telegram")
        return None


async def get_tg_user_id(request: Request) -> int | None:
    user = get_tg_user(request)
    return user.id if user else None

# --- ЗАВИСИМОСТИ БЕЗОПАСНОСТИ ---
async def current_user(request: Request) -> dict:
    with playback_diag.measure("telegram_user"):
        tg_id = await get_tg_user_id(request)
        if not tg_id: raise HTTPException(401, "Нет данных от Telegram")
        with playback_diag.measure("account_db"):
            user = await get_user(tg_id)
        if not user: raise HTTPException(401, "Пользователь не найден")
    return user


async def can_review_source(user):
    telegram_id = user.get("telegram_id")
    return bool(beta.enabled() and telegram_id and (
        telegram_id == ADMIN_ID or await beta_import.trusted_importer(telegram_id) is not None
    ))


async def require_source_reviewer(user: dict = Depends(current_user)):
    if not await can_review_source(user):
        raise HTTPException(403, "Недостаточно прав")
    return user


def owner_source_details(user):
    return bool(beta.enabled() and ADMIN_ID and user.get("telegram_id") == ADMIN_ID)


def playback_public_result(user, result):
    if beta.enabled() and not owner_source_details(user):
        result.pop("provider", None)
        result.pop("playback_source", None)
    return result


async def source_details(user, details):
    """Technical data is never serialized for a delegated reviewer."""
    if not owner_source_details(user):
        return None
    provider = details["provider"]
    source_id = str(details.get("id") or "")
    details["page"] = source_moderation.public_page(provider, details.get("page"))
    if source_id:
        async with external_playback.db.get_db(read_only=True) as conn:
            details["confirmed"] = bool(await beta_import.one(conn,
                "SELECT 1 FROM playback_quality_confirmations WHERE provider=? AND source_id=?",
                (provider, source_id)))
    return details


async def attach_source_review(result, user, track, source):
    provider, source_id, page = source
    page = source_moderation.public_page(provider, page)
    if not page or not await can_review_source(user) or not source_id:
        return
    try:
        key = external_playback.recording_key(track)
        if external_playback.recording_key(source_moderation.label(track)) != key:
            return
        result["playback_review"] = await source_moderation.issue(
            user["id"], key, track, provider, str(source_id), page)
    except Exception:
        # A moderation receipt must not make an otherwise playable recording fail.
        logger.warning("Playback moderation receipt unavailable")


async def owned_playlist(playlist_id: int, user: dict = Depends(current_user)) -> dict:
    pl = await get_playlist_by_id(playlist_id)
    if not pl or pl["user_id"] != user["id"] or pl["is_system"]:
        raise HTTPException(404, "Плейлист не найден или нет прав")
    return pl
# ----------------------------------

def stream_signature(resource_id: int, user_id: int, expires: int, *, scope: str = "") -> str:
    secret = TELEGRAM_BOT_TOKEN if scope == "trailer:" else STREAM_SECRET_KEY
    message = f"{scope}{resource_id}:{user_id}:{expires}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def generate_stream_token(track_id: int, user_id: int, *, scope: str = "") -> str:
    expires = int(time.time()) + 3600
    sig = stream_signature(track_id, user_id, expires, scope=scope)
    return f"user_id={user_id}&expires={expires}&sig={sig}"

def add_stream_links(tracks: list[dict], user: dict | None, response: Response) -> list[dict]:
    response.headers["Cache-Control"] = "private, no-store"
    if not user:
        return tracks
    user_id = int(user["id"])
    return [dict(track, stream_url=f'/api/stream/{track["id"]}?{generate_stream_token(track["id"], user_id)}')
            for track in tracks]

@app.get("/api/get_stream_url/{track_id}")
async def api_get_stream_url(track_id: int, request: Request, response: Response, prepare: bool = False,
                             purpose: Literal["next", "visible", "wave", "page"] = "next"):
    response.headers["Cache-Control"] = "private, no-store"
    with playback_diag.measure("telegram_user"):
        tg_id = await get_tg_user_id(request)
        if not tg_id:
            playback_diag.mark("access", "no_telegram_user")
            return {"error": "Нет данных от Telegram"}
        with playback_diag.measure("account_db"):
            user = await get_user(tg_id)
        if not user:
            playback_diag.mark("access", "no_account")
            return {"error": "Пользователь не найден"}
    with playback_diag.measure("local_url"):
        if prepare:
            await require_stream_subscription(user["id"])
            if not await beta.stream_admitted(user["id"]):
                raise HTTPException(403, "Воспроизведение недоступно.")
            if not playback_admission.allow_background(kind=purpose):
                return {"status": "busy"}
            playback_monitor.queue_preparations["active_local"] += 1
            try:
                result = await lookup_stream_url(track_id, user, prepare=True)
            except asyncio.CancelledError:
                playback_monitor.queue_preparations["cancelled"] += 1
                raise
            finally:
                playback_monitor.queue_preparations["active_local"] -= 1
            if result.get("url"):
                playback_monitor.queue_preparations["ready"] += 1
            return playback_public_result(user, result)
        return playback_public_result(user, await lookup_stream_url(track_id, user))


async def check_library_audio(track):
    if blocked_library_audio(track) or (
        playback_source_policy.enabled() and track.get("source") in {"yandex", "yandex_direct"} and blocked_library_audio(
            track, (await get_local_yandex_recording_ids([track["id"]])).get(track["id"])
        )
    ):
        raise HTTPException(404, "Откройте карточку трека для выбора доступной версии.")


def blocked_library_audio(track, yandex_id=None):
    if external_playback.rollout.blocked_yandex_file(track):
        return True
    if not playback_source_policy.enabled():
        return False
    source = track.get("source")
    page = track.get("source_url") or ""
    if source in {"yandex", "yandex_direct"}:
        metadata = {**track, "provider": "yandex", "url": page, "yandex_track_id": yandex_id}
        return external_playback._explicit_pilot(metadata) or playback_source_policy.excluded(
            "yandex", external_catalog.yandex_track_id(metadata))
    return source in {"hitmo", "soundcloud"} and playback_source_policy.excluded(source, page=page)


async def lookup_stream_url(track_id, user, *, prepare=False):
    with playback_diag.measure("track_db"):
        track = await get_track_by_id(track_id, approved_only=True)
    if not track:
        raise HTTPException(404, "Трек не найден или на модерации", headers={"Cache-Control": "private, no-store"})
    playback_diag.describe_recording(track)
    await check_library_audio(track)

    with playback_diag.measure("local_file_check"):
        file_found = track["file_path"] and Path(track["file_path"]).is_file()
    if file_found:
        playback_diag.mark("delivery", "local_file")
        token = generate_stream_token(track_id, int(user["id"]))
        url = f"/api/stream/{track_id}?{token}"
    elif prepare:
        return {"status": "unavailable"}
    elif track.get("import_source") == "link_metadata":
        raise HTTPException(404, "Откройте карточку трека для воспроизведения.")
    else:
        with playback_diag.measure("legacy_widget"):
            widget = await external_streams.widget_page(track_id)
            widget_source = await external_streams.verified_widget_source(widget) if widget and beta.enabled() else None
            if beta.enabled() and not widget_source:
                widget = None
        if widget:
            playback_diag.mark("delivery", "widget")
            result = {"soundcloud_widget": widget, "provider": "soundcloud",
                      "track": {key: track[key] for key in ("id", "artist", "title", "duration")}}
            if widget_source:
                result["duration_ms"] = track["duration"] * 1000
                if owner_source_details(user):
                    result["playback_source"] = {
                        "provider": "soundcloud", "id": widget_source[0], "account": widget_source[1],
                        "page": widget, "official": bool(playback_source_policy.official_profile(widget)),
                    }
            if "playback_source" in result:
                await source_details(user, result["playback_source"])
            return result
        with playback_diag.measure("legacy_url"):
            url = await external_streams.playback_url(track_id)
        if url is None:
            raise HTTPException(404, "Аудио недоступно.")
        playback_diag.mark("delivery", "external_redirect")
    result = {"url": url, "provider": "local" if file_found else "hitmo",
              "track": {key: track[key] for key in ("id", "artist", "title", "duration")}}
    if owner_source_details(user):
        if file_found:
            result["playback_source"] = {"provider": "local", "id": str(track_id)}
        elif source := await external_streams.saved_source(track_id):
            page = source["page_url"]
            result["playback_source"] = {"provider": source["provider"], "page": page,
                                         "id": page.rsplit("/", 1)[-1]}
    if "playback_source" in result:
        await source_details(user, result["playback_source"])
    return result

@app.get("/api/stream/{track_id}")
@app.get("/api/stream/{track_id}/equalized")
async def api_stream(track_id: int, request: Request):
    with playback_diag.measure("stream_access"):
        denial = await check_signed_stream_access(track_id, request)
    if denial is not None:
        playback_diag.mark("stream_access", "denied")
        return denial
    with playback_diag.measure("stream_file"):
        return await stream_track_file(track_id, request)


async def check_signed_stream_access(track_id, request, *, scope=""):
    user_id_str = request.query_params.get("user_id")
    expires_str = request.query_params.get("expires")
    sig = request.query_params.get("sig")
    
    if not user_id_str or not expires_str or not sig:
        playback_diag.mark("signature", "missing")
        return Response(content="Missing signature", status_code=403)
        
    try:
        expires = int(expires_str)
        user_id = int(user_id_str)
    except ValueError:
        playback_diag.mark("signature", "invalid_parameters")
        return Response(content="Invalid parameters", status_code=403)
        
    if expires < int(time.time()):
        playback_diag.mark("signature", "expired")
        return Response(content="Link expired", status_code=403)
        
    expected_sig = stream_signature(track_id, user_id, expires, scope=scope)
    
    if not hmac.compare_digest(expected_sig, sig):
        playback_diag.mark("signature", "invalid")
        return Response(content="Invalid signature", status_code=403)
    await require_stream_subscription(user_id)
    if not await beta.stream_admitted(user_id):
        playback_diag.mark("stream_access", "beta_denied")
        return Response(content="Beta access required", status_code=403)


async def stream_track_file(track_id, request):
    with playback_diag.measure("track_db"):
        track = await get_track_by_id(track_id, approved_only=True)
    if not track: return {"error": "Трек не найден"}
    playback_diag.describe_recording(track)
    await check_library_audio(track)
    
    with playback_diag.measure("local_file_check"):
        file_found = track["file_path"] and Path(track["file_path"]).is_file()
    if not file_found:
        if track.get("import_source") == "link_metadata":
            raise HTTPException(404, "Откройте карточку трека для воспроизведения.")
        if request.scope["route"].path.endswith("/equalized"):
            raise HTTPException(422, "Для внешнего потока эквалайзер недоступен.")
        with playback_diag.measure("legacy_url"):
            url = await external_streams.playback_url(track_id)
        if url is None:
            raise HTTPException(404, "Аудио недоступно.")
        playback_diag.mark("delivery", "external_redirect")
        return RedirectResponse(url, status_code=307, headers={"Cache-Control": "private, no-store"})
    file_path = Path(track["file_path"])

    headers = {"Cache-Control": "private, no-store"} if channel_subscription.required_channel() else None
    settings = request.query_params.get("eq")
    if request.scope["route"].path.endswith("/equalized") and not settings:
        raise HTTPException(422, "Передайте настройки эквалайзера.")
    with playback_diag.measure("server_eq" if settings else "plain_file"):
        file_path = await equalized_stream_file(file_path, settings)
    playback_diag.mark("delivery", "local_file")
    return FileResponse(file_path, media_type="audio/mpeg", headers=headers)

@app.get("/api/profile")
async def get_profile(request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    telegram_user = get_tg_user(request)
    if not telegram_user: return {"error": "Нет данных от Telegram"}
    
    user = await save_telegram_profile(
        telegram_user.id, telegram_user.username, telegram_user.first_name, telegram_user.last_name, create=True,
    )
    level_info = get_level_progress(user["xp"])
    premium_expiry = parse_premium_expiry(user.get("premium_expires_at"))
    
    unlocked = []
    try:
        unlocked = json.loads(user.get("unlocked_themes", '["dark"]'))
    except:
        unlocked = ["dark"]
        
    _, decorations = await get_profile_decorations(user["id"])
    return {
        "referral_listening": await economy.referral_listening(user["id"]),
        "visible_preparation": beta.enabled() and visible_preparation.enabled(),
        "playback_rollout": playback_rollout.configuration(beta_enabled=beta.enabled()),
        "wave_preparation": beta.enabled() and os.getenv("BETA_WAVE_PREPARATION", "1") == "1",
        "wave_settings": wave.preparation_settings() if beta.enabled() else None,
        "id": user["telegram_id"],
        "points": user["points"],
        "points_earned_today": await points_earned_today(user["id"]),
        "daily_bonus_available_at": daily_bonus_available_at(user.get("last_daily_reward")),
        "xp": user["xp"],
        "level": user["level"],
        "premium_purchase_enabled": not beta.enabled(),
        "is_premium": is_premium_active(user),
        "premium_expires_at": int(premium_expiry.timestamp()) if premium_expiry else None,
        "level_progress": level_info,
        "active_theme": user.get("active_theme", "dark"),
        "unlocked_themes": unlocked,
        "loop_playlist": bool(user.get("loop_playlist", 0)),
        "play_next_collection": bool(user.get("play_next_collection", 0)),
        "decorations": decorations,
        "can_review_source": await can_review_source(user),
        "tide_enabled": beta.enabled(),
        "is_admin": user["telegram_id"] == ADMIN_ID
    }

@app.post("/api/claim_daily")
async def api_claim_daily(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных от Telegram"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
        
    result = await claim_daily(int(user["id"]))
    return result

@app.get("/api/premium/plans")
async def api_premium_plans(response: Response, months: int | None = None, user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if months is None:
        return {"plans": [{"months": term, **plan} for term, plan in PREMIUM_PLANS.items()]}
    if months not in PREMIUM_PLANS:
        raise HTTPException(400, "Тариф не найден")
    return premium_quote(user, months)


@app.post("/api/buy_premium")
async def api_buy_premium(months: int = Body(1, embed=True), user: dict = Depends(current_user)):
    if beta.enabled():
        raise HTTPException(403, "Покупка Premium временно закрыта на время беты.")
    plan = PREMIUM_PLANS.get(months)
    if plan is None:
        raise HTTPException(400, "Тариф не найден")
    days = months * PREMIUM_MONTH_DAYS
    try:
        invoice_link = await bot.create_invoice_link(
            title="FreeDom Music Premium",
            description=f"Premium на {days} дн. Разовая оплата.",
            payload=premium_invoice_payload(months, user["telegram_id"]),
            currency="XTR",
            prices=[LabeledPrice(label=f"Premium · {days} дн.", amount=plan["stars"])],
        )
        return {"link": invoice_link}
    except Exception as e:
        logger.error("Ошибка создания счёта Premium: %s", e)
        raise HTTPException(502, "Не удалось создать счёт Premium. Попробуйте позже.") from e

@app.get("/api/search")
async def api_search(request: Request, response: Response, offset: int = Query(0, ge=0, le=10000)):
    query = request.query_params.get("q", "").strip()
    if not query: return {"error": "Пустой запрос"}
        
    if offset:
        tracks, albums = await search_tracks(query, limit=11, offset=offset), []
    else:
        tracks, albums = await asyncio.gather(search_tracks(query, limit=11), search_catalog_albums(query))
    next_offset = offset + 10 if len(tracks) > 10 else None
    tracks = tracks[:10]
    artist_pages = await get_track_artist_pages(tracks)
    alias_page = await resolve_guf_page(query) if not offset else None
    artist_page = (alias_page or await find_artist_page(query, artist_pages)) if not offset else None
    artist_profile = None
    if artist_page:
        artist_tracks, artist_profile = await get_artist_tracks(artist_page, limit=10)
        ordered_tracks = artist_tracks + tracks if alias_page else tracks + artist_tracks
        by_id = {}
        for track in ordered_tracks:
            by_id.setdefault(track["id"], track)
        # Keep all FTS matches at this offset even when the artist page adds tracks.
        tracks = list(by_id.values())
        artist_pages = await get_track_artist_pages(tracks)
    
    tg_id = await get_tg_user_id(request)
    liked_ids = []
    user = None
    if tg_id:
        user = await get_user(tg_id)
        if user:
            liked_ids = await get_user_liked_track_ids(int(user["id"]))

    result = []
    for t in tracks:
        quality = t["quality_status"] if t["quality_status"] != 'none' else 'Verified'
        pages = artist_pages[t["id"]]
        result.append({
            "id": t["id"], "artist": t["artist"], "title": t["title"], "quality": quality, "duration": t.get("duration"),
            "is_liked": t["id"] in liked_ids, "page_artists": pages, "page_artist": pages[0] if pages else "",
        })
        
    similar_artists = []
    if not offset and result and result[0]["page_artist"]:
        main_artist = result[0]["page_artist"]
        similar_artists = await get_similar_artists(main_artist, limit=5)
        
    words = catalog_search_tokens(query)
    matching_artists = []
    for name in dict.fromkeys(name for pages in artist_pages.values() for name in pages):
        names = catalog_search_tokens(name)
        if words and all(any(part.startswith(word) for part in names) for word in words):
            matching_artists.append(name)
    result = await catalog_playback_tracks(add_stream_links(result, user, response), user)
    return {"tracks": result, "similar_artists": similar_artists,
            "artist_page": artist_page, "artist_profile": artist_profile, "albums": albums,
            "artists": matching_artists, "next_offset": next_offset}

async def catalog_playback_tracks(tracks, user):
    if not user or not beta.enabled() or not tracks:
        return tracks
    items = await external_playback_items(await catalog_playback_recordings(tracks), user)
    if ADMIN_ID and user.get("telegram_id") == ADMIN_ID:
        await tide_bind_recordings(items)
    return items


async def catalog_playback_recordings(tracks, *, yandex_ids=None):
    if not tracks:
        return []
    ids = [track["id"] for track in tracks]
    cards = await mini_playlist_import.card_sources(ids)
    sources = await external_playback.legacy_sources(ids) if external_catalog.enabled() else {}
    corrections = await external_playback.library_choices(ids)
    policy_ids = [track["id"] for track in tracks if blocked_library_audio(track)
                  or playback_source_policy.enabled() and track.get("source") in {"yandex", "yandex_direct"}]
    if yandex_ids is None:
        yandex_ids = await get_local_yandex_recording_ids(cards.keys() | sources.keys() | set(policy_ids))
    elif policy_ids:
        missing = [key for key in policy_ids if key not in yandex_ids]
        yandex_ids = {**yandex_ids, **await get_local_yandex_recording_ids(missing)}
    recordings = []
    for track in tracks:
        card = cards.get(track["id"])
        source = sources.get(track["id"])
        has_file = track.get("has_file")
        yandex_id = yandex_ids.get(track["id"])
        if blocked_library_audio(track, yandex_id):
            local = (await get_track_by_id(track["id"], approved_only=True)
                     if not yandex_id and "media_revision" not in track else track)
            if not local:
                recordings.append(track)
                continue
            alternative = ({"provider": "yandex", "source_id": yandex_id,
                            "url": f"https://music.yandex.ru/track/{yandex_id}"}
                           if yandex_id else external_playback.library_recording(local))
            track = {**track, **alternative, "legacy_source": True, "download_available": False}
        elif card and (not has_file if has_file is not None else
                     not card["file_path"] or not Path(card["file_path"]).is_file()):
            track = {**track, **card, "imported_card": True, "download_available": False}
        elif source and source["provider"] in (*external_playback.PROVIDERS, "yandex") and (
                not has_file if has_file is not None else
                not source["file_path"] or not Path(source["file_path"]).is_file()):
            page = source["page_url"]
            track = {**track, "provider": source["provider"], "source_id": page.rstrip("/").rsplit("/", 1)[-1],
                     "url": page, "legacy_source": True, "download_available": True}
        elif correction := corrections.get(track["id"]):
            track = {**track, **correction, "download_available": True}
        if track.get("provider") in external_playback.CATALOG_PROVIDERS and (
                not external_catalog.yandex_track_id(track) and track["id"] in yandex_ids):
            track = {**track, "yandex_track_id": yandex_ids[track["id"]]}
        recordings.append(track)
    return recordings


async def external_playback_items(items, user):
    recordings = []
    enabled = external_catalog.enabled()
    for item in items:
        library = item.get("provider") == "library"
        if not library and (not item.get("imported_card") and not enabled
                            or item.get("provider") not in external_playback.CATALOG_PROVIDERS):
            recordings.append((item, None, None))
            continue
        track = {key: item.get(key) for key in
                 ("provider", "source_id", "artist", "title", "duration", "duration_ms", "explicit", "url", "cover_url", "isrc",
                  "legacy_source", "imported_card", "artists", "release", "recording_cover_url", "yandex_track_id")}
        track["yandex_track_id"] = external_catalog.yandex_track_id(track)
        if not track["release"] and item.get("id") and (item.get("imported_card") or item.get("legacy_source")):
            confirmed = await get_confirmed_track_release(item["id"])
            if confirmed:
                album_id = confirmed["album_id"]
                track["release"] = dict(id=album_id, artist=confirmed["artist"],
                                        source="vk" if album_id.startswith("vk:") else "yandex")
        recordings.append((item, track, external_playback.recording_key(track)))
    choices = await external_playback.saved_choices(list({key for _, _, key in recordings if key}))
    card_ids = await mini_playlist_import.saved_card_ids({
        track["source_id"] for item, track, _ in recordings if track and not item.get("id")
    })
    playable = []
    for item, track, key in recordings:
        if key is None:
            playable.append(item)
            continue
        saved = choices.get(key)
        exact_id = track["yandex_track_id"]
        verified = bool(not exact_id and saved and saved["cover_priority"] == 3)
        playable.append({**item, "playback_id": key, "release": track["release"], "yandex_track_id": exact_id,
                         "saved_track_id": item.get("id") or card_ids.get(track["source_id"]),
                         "cover_url": (saved["cover_url"] if verified else item.get("cover_url"))
                                      or (saved and not exact_id and saved["cover_url"]) or None,
                         "cover_verified": verified,
                         "playback_ticket": external_catalog.pack(
                             track, user["id"], STREAM_SECRET_KEY, scope="external-playback", ttl=86400),
                         })
    return playable


@app.get("/api/search/external")
async def api_external_search(response: Response, q: str = Query(min_length=2, max_length=160),
                              provider: Literal["soundcloud", "hitmo", "yandex", "artists", "albums"] | None = None,
                              page: int = Query(0, ge=0, le=99),
                              user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    query = " ".join(q.split()).casefold()
    if provider:
        if not beta.search_enabled() or len(query) < 2:
            return {"items": [], "next_page": None}
        try:
            items, more = await external_catalog.search_page(provider, query, page)
        except Exception as error:
            logger.warning("Catalog search (%s): %s", provider, type(error).__name__)
            raise HTTPException(503, "Источник поиска временно недоступен.") from error
        last_page = 7 if provider == "soundcloud" else 99
        results = await external_playback_items(items, user)
        if beta.enabled() and ADMIN_ID and user.get("telegram_id") == ADMIN_ID:
            await tide_bind_recordings(results)
        return {"items": results,
                "next_page": page + 1 if more and page < last_page else None}
    if not external_catalog.enabled() or len(query) < 2:
        return {"tracks": []}
    tracks = await external_catalog.search(query)
    return {"tracks": [
        {"artist": track["artist"], "title": track["title"], "duration": track["duration"],
         "provider": beta_import.recording_provider(track["source_id"]),
         "ticket": external_catalog.pack(track, user["id"], STREAM_SECRET_KEY)}
        for track in tracks
    ]}


class ExternalSearchSelection(BaseModel):
    ticket: str = Field(max_length=8192)


@app.post("/api/search/external")
async def api_select_external_track(body: ExternalSearchSelection, user: dict = Depends(current_user)):
    if not external_catalog.enabled():
        raise HTTPException(404, "Внешний поиск недоступен.")
    track = external_catalog.unpack(body.ticket, user["id"], STREAM_SECRET_KEY)
    if track is None:
        raise HTTPException(400, "Результат устарел. Повторите поиск.")
    try:
        preview = await mini_playlist_import.save_preview(user["id"], [track], track["title"], 1)
        if preview.get("blocked"):
            raise HTTPException(409, "Дождитесь завершения текущего импорта.")
        batch_id, existing = await mini_playlist_import.start(
            user["id"], preview["id"], None, None, report_existing=True,
        )
        if existing and batch_id != preview["id"]:
            raise HTTPException(409, "Дождитесь завершения текущего импорта.")
    except mini_playlist_import.ImportErrorMessage as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return (await mini_playlist_import.statuses(user["id"], batch_id))[0]


class ExternalPlaybackTicket(BaseModel):
    ticket: str = Field(max_length=8192)


class ExternalPlaybackRequest(ExternalPlaybackTicket):
    retry: str | None = Field(default=None, max_length=1024)
    refresh: bool = False
    prepared: str | None = Field(default=None, max_length=32)
    native_hls: bool = False
    local_failed: bool = False


class ExternalPreparationRequest(ExternalPlaybackRequest):
    purpose: Literal["next", "visible", "wave", "page"] = "next"


class PlaybackMemoryReport(BaseModel):
    receipt: str = Field(max_length=4096)
    event: Literal["playing", "stable", "network_error", "media_error", "duration_mismatch", "timeout"]


def playback_memory_secret():
    return hmac.new(STREAM_SECRET_KEY.encode(), (TELEGRAM_BOT_TOKEN or "").encode(), hashlib.sha256).hexdigest()


@app.post("/api/playback/external/confirm")
async def api_confirm_external_playback(body: PlaybackMemoryReport, response: Response,
                                        user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if not (beta.enabled() and playback_memory.enabled() and TELEGRAM_BOT_TOKEN):
        return {"recorded": False}
    attempt = external_catalog.unpack(body.receipt, user["id"], playback_memory_secret(),
                                      scope="playback-confirm")
    if not attempt or attempt["expires"] < time.time():
        return {"recorded": False}
    try:
        recorded = await playback_memory.confirm(attempt, body.event, external_playback.moderation_stamp)
    except OperationalError:
        playback_diag.mark("playback_memory", "storage_unavailable")
        recorded = False
    return {"recorded": recorded}


class VisiblePreparationRequest(BaseModel):
    tracks: list[ExternalPlaybackTicket] = Field(min_length=1, max_length=visible_preparation.BATCH_SIZE)
    native_hls: bool = False


async def external_playback_recording(body, user, response, *, admitted=False):
    response.headers["Cache-Control"] = "private, no-store"
    track = external_catalog.unpack(body.ticket, user["id"], STREAM_SECRET_KEY, scope="external-playback")
    if track is None:
        playback_diag.mark("external_access", "invalid_ticket")
        raise HTTPException(400, "Результат устарел. Откройте список заново.")
    library = track["provider"] == "library"
    if (not (external_catalog.enabled() or beta.enabled() and (track.get("imported_card") or library))
            or not admitted and not await beta.stream_admitted(user["id"])):
        playback_diag.mark("external_access", "beta_or_catalog_denied")
        raise HTTPException(403, "Внешнее воспроизведение недоступно.")
    if not admitted:
        await require_stream_subscription(user["id"])
    if library and not await external_playback.library_recording_is_current(track):
        raise HTTPException(409, "Карточка изменилась. Откройте список заново.")
    return track


class CensoredTrackSuggestion(BaseModel):
    ticket: str | None = Field(default=None, max_length=8192)
    track_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    url: str = Field(max_length=500)
    contact_support: bool = False


@app.post("/api/track/report-censored")
async def api_suggest_uncensored(body: CensoredTrackSuggestion, response: Response,
                                 user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if not beta.enabled() or not await beta.stream_admitted(user["id"]):
        raise HTTPException(403, "Действие доступно участникам беты.")
    await require_stream_subscription(user["id"])
    if (body.ticket is None) == (body.track_id is None):
        raise HTTPException(400, "Укажите одну карточку трека.")
    if body.ticket is not None:
        track = await external_playback_recording(body, user, response)
    else:
        local = await get_track_by_id(body.track_id, approved_only=True)
        if not local:
            raise HTTPException(404, "Трек не найден.")
        playable, = await catalog_playback_tracks([local], user)
        ticket = playable.get("playback_ticket")
        track = (external_catalog.unpack(ticket, user["id"], STREAM_SECRET_KEY, scope="external-playback")
                 if ticket else external_playback.library_recording(local))
    try:
        provider, page = external_playback.suggestion_page(body.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    result = await external_playback.suggest(track, provider, page)
    if not body.contact_support or result["status"] != "review":
        return result
    target = await beta.support_id()
    if target is None:
        raise HTTPException(503, "Поддержка пока недоступна. Попробуйте позже.")
    key = external_playback.recording_key(track)
    context = (f'{track["artist"]} — {track["title"]}\nКарточка: {key}\n'
               f'Предложенная запись: {page}\nПричина проверки: {result["reason"]}')
    try:
        await bot.send_message(target, f'Обращение FreeDom Music от {user["telegram_id"]}\n{esc(context)}',
                               request_timeout=10)
    except TelegramAPIError:
        raise HTTPException(503, "Не удалось связаться с поддержкой. Попробуйте ещё раз.") from None
    return {"status": "sent"}


@app.post("/api/tracks/external-card")
async def api_save_external_card(body: ExternalSearchSelection, response: Response,
                                 user: dict = Depends(current_user)):
    track = await external_playback_recording(body, user, response)
    if track["provider"] not in external_playback.CATALOG_PROVIDERS or not track.get("source_id"):
        raise HTTPException(400, "Нет данных для сохранения карточки.")
    return {"track_id": await mini_playlist_import.save_external_card(track)}


@app.post("/api/playback/external/prepare")
async def api_prepare_external_playback(body: ExternalPreparationRequest, response: Response,
                                        user: dict = Depends(current_user), request: Request = None):
    track = await external_playback_recording(body, user, response)
    mode = external_playback.client_native_hls.set(body.native_hls)
    try:
        generation = await wait_for_preparation(
            external_playback.prepare(track, kind=body.purpose),
            request.is_disconnected if request is not None else None,
        )
        if generation:
            playback_monitor.queue_preparations["ready"] += 1
        result = {"generation": generation, "ready_for_ms": external_playback.prepared_lifetime_ms(generation)}
        if playback_rollout.audio_buffer_enabled():
            preview = await external_playback.prepared_preview(track, generation, queued=body.purpose == "next")
            if preview and not hitmo_relay_target(preview["url"]):
                result["preview"] = preview
        return result
    except PreparationDisconnected:
        playback_monitor.queue_preparations["cancelled"] += 1
        playback_diag.mark("queue_preparation", "client_disconnected")
        raise HTTPException(499, "Client closed request.") from None
    except asyncio.CancelledError:
        playback_monitor.queue_preparations["cancelled"] += 1
        raise
    finally:
        external_playback.client_native_hls.reset(mode)


@app.post("/api/playback/external/prepare-visible")
async def api_prepare_visible(body: VisiblePreparationRequest, request: Request, response: Response,
                              user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    lab_visible = request.headers.get("X-Playback-Lab") == "1"
    if lab_visible:
        await require_playback_lab(request, response)
        if len(body.tracks) > 3:
            raise HTTPException(400, "До трёх карточек за запрос.")
    elif not (beta.enabled() and visible_preparation.enabled()):
        return {"status": "disabled"}
    if external_playback.viewport_busy() or visible_preparation.overloaded():
        visible_preparation.increment("batches_throttled")
        return {"status": "busy"}
    if not visible_preparation.admit(user["id"]):
        return {"status": "busy"}

    async def run():
        if not await beta.stream_admitted(user["id"]):
            raise HTTPException(403, "Внешнее воспроизведение недоступно.")
        await require_stream_subscription(user["id"])
        remaining = len(body.tracks)
        seen = set()
        visible_preparation.increment("scheduled", remaining)
        mode = external_playback.client_native_hls.set(body.native_hls)
        try:
            for candidate in body.tracks:
                if external_playback.viewport_busy() or visible_preparation.overloaded():
                    break
                try:
                    track = await external_playback_recording(candidate, user, response, admitted=True)
                except HTTPException as error:
                    if error.status_code not in (400, 403, 409):
                        raise
                    remaining -= 1
                    continue
                if lab_visible and not any(playback_lab.eligible(track, index) for index in range(len(playback_lab.TRACKS))):
                    remaining -= 1
                    continue
                if candidate.ticket not in seen:
                    seen.add(candidate.ticket)
                    attempt = visible_preparation.Attempt()
                    with visible_preparation.observe(attempt):
                        await external_playback.prepare(track, visible=attempt)
                    if attempt.cancelled or external_playback.viewport_busy():
                        break
                remaining -= 1
        finally:
            visible_preparation.increment("cancelled", remaining)
            external_playback.client_native_hls.reset(mode)
        return {"status": "partial" if remaining else "done", "processed": len(body.tracks) - remaining}

    task = asyncio.create_task(run())
    deadline = time.monotonic() + 10
    try:
        while not task.done():
            if await request.is_disconnected() or time.monotonic() >= deadline:
                return {"status": "partial", "processed": 0}
            await asyncio.wait((task,), timeout=.15)
        return task.result()
    finally:
        try:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            visible_preparation.release()


async def exact_local_external_version(track, user, key):
    """Prefer a readable approved file only on an unambiguous exact catalog binding."""
    catalog_id = external_catalog.yandex_track_id(track)
    if not catalog_id:
        return None
    with playback_diag.measure("local_file_check"):
        try:
            matches = await get_catalog_local_recording_matches([catalog_id], check_files=True)
        except OperationalError:
            # Local catalog is an optional preference, not an access grant.
            # The existing provider resolver still applies its moderation policy.
            playback_diag.mark("local_fallback", "error")
            return None
        binding = matches.get(catalog_id)
        if not binding or not binding[1]:
            playback_diag.mark("local_fallback", "unavailable")
            return None
        if not await cache_source_allowed(track, key):
            return None
        track_id = binding[0]
        local = await get_track_by_id(track_id, approved_only=True)
        if not local or not local.get("file_path") or not os.access(local["file_path"], os.R_OK):
            playback_diag.mark("local_fallback", "unavailable")
            return None
        expected_ms = track.get("duration_ms") or (track.get("duration") or 0) * 1000
        local_seconds = local.get("duration") or 0
        if not durations_match(expected_ms, local_seconds * 1000):
            playback_diag.mark("local_fallback", "duration_mismatch")
            return None
        try:
            result = await lookup_stream_url(track_id, user, prepare=True)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            playback_diag.mark("local_fallback", "unavailable")
            return None
        if result.get("provider") != "local" or not result.get("url"):
            playback_diag.mark("local_fallback", "unavailable")
            return None
    return {**result, "status": "ready", "duration": local_seconds,
            "duration_ms": expected_ms, "format": "mp3"}


@app.post("/api/playback/external")
async def api_external_playback(body: ExternalPlaybackRequest, response: Response,
                                user: dict = Depends(current_user), request: Request = None):
    with playback_diag.measure("external_access"):
        track = await external_playback_recording(body, user, response)
    playback_diag.describe_recording(track)
    key = external_playback.recording_key(track)
    if beta.enabled() and not body.retry and not body.local_failed:
        local = await exact_local_external_version(track, user, key)
        if local:
            return playback_public_result(user, local)
    if not body.retry and not body.local_failed and (cache := audio_cache.configured()) and beta.enabled():
        with playback_diag.measure("audio_cache_lookup"):
            licensed = tide_demand.durable_cache()
            cached = await cached_audio_result(licensed, track, user["id"], key, licensed=True) if licensed else None
            if not cached:
                cached = await cached_audio_result(cache, track, user["id"], key)
        if cached:
            if owner_source_details(user):
                cached["playback_source"] = await source_details(user, {"provider": "audio_cache", "id": key})
            return playback_public_result(user, cached)
    failed = []
    rejected = None
    refreshed = False
    if body.retry:
        attempt = external_catalog.unpack(body.retry, user["id"], STREAM_SECRET_KEY, scope="playback-retry")
        if not attempt or attempt["id"] != key:
            playback_diag.mark("retry", "invalid")
            raise HTTPException(400, "Попытка воспроизведения устарела. Нажмите Play снова.")
        failed = attempt["failed"]
        if attempt.get("generation"):
            rejected = (failed[:-1], attempt["generation"])
        refreshed = bool(attempt.get("refreshed"))
    refresh = bool(body.refresh and rejected and (attempt.get("reused") or attempt.get("hls")
                   or attempt.get("renewable")) and not refreshed)
    if body.retry:
        playback_diag.mark("retry", "client_refresh" if refresh else "client_fallback")
    mode = external_playback.client_native_hls.set(body.native_hls)
    try:
        operation = external_playback.resolve(track, failed, rejected=rejected, refresh=refresh,
                                              user_id=user["id"])
        if request is None:
            result = await operation
        else:
            task = asyncio.create_task(operation)
            try:
                while not task.done():
                    await asyncio.wait((task,), timeout=.2)
                    if not task.done() and await request.is_disconnected():
                        playback_diag.mark("resolution_queue", "client_disconnected")
                        raise HTTPException(499, "Запрос отменён.")
                result = task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    finally:
        external_playback.client_native_hls.reset(mode)
    moderation = result.pop("memory_moderation", None)
    source_pinned = result.pop("source_pinned", False)
    if result["status"] != "ready" and (original_id := external_catalog.yandex_track_id(track)):
        result["yandex_url"] = f"https://music.yandex.ru/track/{original_id}"
    if result["status"] == "ready":
        if refresh:
            failed = failed[:-1]
        reused = result.pop("reused", False)
        if body.prepared:
            result["used_prepared"] = reused and body.prepared == result["generation"]
            if result["used_prepared"]:
                playback_monitor.queue_preparations["used"] += 1
        playback_diag.mark("preparation", "used" if result.get("used_prepared") else "miss" if body.prepared else "none")
        playback_diag.mark("delivery", "cached_url" if reused else "resolved_url")
        hls = result.get("format") == "hls"
        generation = result.pop("generation")
        source = result.pop("memory_source", None)
        if beta.enabled():
            result["duration_ms"] = track.get("duration_ms") or result["duration"] * 1000
            if source:
                await attach_source_review(result, user, track, source)
            if source and owner_source_details(user):
                provider, source_id, page = source
                profile = playback_source_policy.official_profile(page) if provider == "soundcloud" else None
                details = {"provider": provider, "id": source_id, "page": page,
                           "account": (profile[1] if profile else urlsplit(page).path.split("/")[1])
                           if provider == "soundcloud" else None,
                           "official": bool(profile),
                           "pinned": bool(moderation and source_pinned)}
                result["playback_source"] = await source_details(user, details)
        checked = result.pop("memory_checked", None)
        verified_duration = result.pop("memory_duration", None)
        probe_ms = result.pop("memory_probe_ms", None)
        identity = playback_memory.identity(track) if source else None
        known_path = result.pop("memory_renewable", False)
        confirmation_enabled = bool(identity and beta.enabled() and playback_memory.enabled() and TELEGRAM_BOT_TOKEN)
        search_cache_path = result.pop("search_cache_renewable", False)
        renewable = (confirmation_enabled and known_path) or search_cache_path
        if confirmation_enabled:
            receipt = {"id": key, "identity": identity, "source": source, "generation": generation,
                       "attempt": f"{time.time_ns():020d}:{uuid4().hex}", "expires": int(time.time()) + 600,
                       "checked": checked, "probe_ms": probe_ms, "format": "hls" if hls else "mp3",
                       "duration": verified_duration or result["duration"], "moderation": moderation,
                       "title": track["title"]}
            result["confirmation"] = external_catalog.pack(
                receipt, user["id"], playback_memory_secret(), scope="playback-confirm", ttl=600)
        result["can_refresh"] = (reused or hls or renewable) and not (refreshed or refresh)
        result["retry"] = external_catalog.pack(
            {"id": key, "failed": [*failed, result["provider"]], "generation": generation,
             "reused": reused, "refreshed": refreshed or refresh, "hls": hls, "renewable": renewable},
            user["id"], STREAM_SECRET_KEY,
            scope="playback-retry", ttl=3600,
        )
    if result["status"] == "ready" and result["provider"] == "hitmo" and hitmo_relay_target(result["url"]):
        ticket = external_catalog.pack(result["url"], user["id"], STREAM_SECRET_KEY,
                                       scope="hitmo-mirror-relay", ttl=900)
        result["url"] = f"/api/playback/hitmo-mirror?uid={user['id']}&ticket={ticket}"
    playback_diag.mark("external_result", result["status"])
    return playback_public_result(user, result)


def hitmo_relay_target(url):
    from backend import hitmo_parser
    return (beta.enabled() and hitmo_parser._MIRROR_RELAY_CONFIG.is_file()
            and hitmo_parser.relay_target(url))


@app.api_route("/api/playback/hitmo-mirror", methods=["GET", "HEAD"], include_in_schema=False)
async def hitmo_mirror_audio(request: Request, uid: int, ticket: str):
    from fastapi.responses import StreamingResponse
    from starlette.concurrency import run_in_threadpool
    from backend import hitmo_parser
    import requests as http

    if len(ticket) > 4096:
        raise HTTPException(403)
    url = external_catalog.unpack(ticket, uid, STREAM_SECRET_KEY, scope="hitmo-mirror-relay")
    if not isinstance(url, str) or not hitmo_relay_target(url) or not await beta.stream_admitted(uid):
        raise HTTPException(403)
    await require_stream_subscription(uid)
    range_header = request.headers.get("Range")
    if range_header and not re.fullmatch(r"bytes=(?:[0-9]{1,12}-[0-9]{0,12}|-[0-9]{1,12})", range_header):
        raise HTTPException(416)
    headers = {"Accept-Encoding": "identity"}
    if range_header:
        headers["Range"] = range_header
    session = hitmo_parser._make_session()
    try:
        upstream = await run_in_threadpool(
            session.request, request.method, url, headers=headers,
            timeout=(5, 12), stream=True, allow_redirects=False,
        )
    except http.RequestException:
        session.close()
        raise HTTPException(502) from None
    status = upstream.status_code
    if status not in {200, 206, 416} or (status != 416 and
            not upstream.headers.get("Content-Type", "").startswith("audio/")):
        upstream.close()
        session.close()
        raise HTTPException(502)
    reply = {key: upstream.headers[key] for key in ("Content-Range", "Accept-Ranges", "Content-Length")
             if key in upstream.headers}
    reply["Cache-Control"] = "private, no-store"
    if request.method == "HEAD" or status == 416:
        upstream.close()
        session.close()
        if status == 416:
            reply.pop("Content-Length", None)
        return Response(status_code=status, headers=reply, media_type="audio/mpeg")

    def chunks():
        try:
            yield from upstream.iter_content(chunk_size=32768)
        finally:
            upstream.close()
            session.close()

    from starlette.background import BackgroundTask

    def close():
        upstream.close()
        session.close()

    return StreamingResponse(chunks(), status_code=status, media_type="audio/mpeg",
                             headers=reply, background=BackgroundTask(close))


async def cache_source_allowed(track, key):
    # A curated provider choice always takes precedence over a licensed master.
    row = await external_playback._saved_recording(track, key)
    return not (row and row["moderated"])


async def cached_audio_result(cache, track, user_id, key, *, licensed=False):
    revision = external_playback._recording_revision(track)
    if licensed:
        ready = await asyncio.to_thread(tide_demand.durable_ready, cache, revision, track["duration"])
        master = ready[0] if ready else None
    else:
        master = await asyncio.to_thread(cache.lookup, revision, track["duration"])
    if not master or not await cache_source_allowed(track, key):
        cache.count("misses")
        playback_diag.mark("audio_cache", "miss")
        return None
    cache.count("hits")
    playback_diag.mark("audio_cache", "hit")
    playback_diag.mark("delivery", "audio_cache")
    ticket = external_catalog.pack(
        {"track": track, "digest": master.digest, "licensed": licensed}, user_id, STREAM_SECRET_KEY,
        scope="audio-cache", ttl=3600,
    )
    retry = external_catalog.pack(
        {"id": key, "failed": []}, user_id, STREAM_SECRET_KEY, scope="playback-retry", ttl=3600,
    )
    return {"status": "ready", "provider": "audio_cache", "format": "mp3", "duration": track["duration"],
            "url": f"/api/playback/audio-cache?uid={user_id}&ticket={ticket}",
            "retry": retry, "can_refresh": False, "used_prepared": False}


@app.api_route("/api/playback/audio-cache", methods=["GET", "HEAD"], include_in_schema=False)
async def api_cached_audio(request: Request):
    started = time.monotonic()
    cache = audio_cache.configured() if beta.enabled() else None
    if not cache:
        return Response(status_code=404, headers=audio_cache.HEADERS)
    uid = request.query_params.get("uid", "")
    ticket = request.query_params.get("ticket", "")
    if not re.fullmatch(r"[0-9]{1,19}", uid) or not re.fullmatch(r"[A-Za-z0-9_=.-]{1,12288}", ticket):
        return Response(status_code=403, headers=audio_cache.HEADERS)
    uid = int(uid)
    payload = external_catalog.unpack(ticket, uid, STREAM_SECRET_KEY, scope="audio-cache")
    if not payload or not await beta.stream_admitted(uid):
        return Response(status_code=403, headers=audio_cache.HEADERS)
    await require_stream_subscription(uid)
    track = payload["track"]
    library = track["provider"] == "library"
    if (not (external_catalog.enabled() or track.get("imported_card") or library)
            or library and not await external_playback.library_recording_is_current(track)
            or not await cache_source_allowed(track, external_playback.recording_key(track))):
        return Response(status_code=404, headers=audio_cache.HEADERS)
    revision = external_playback._recording_revision(track)
    if payload.get("licensed") is True:
        licensed = tide_demand.durable_cache()
        ready = await asyncio.to_thread(tide_demand.durable_ready, licensed, revision, track["duration"])
        if ready and ready[0].digest == payload["digest"]:
            return audio_cache.AudioResponse(licensed, ready[1], ready[0], started)
        return Response(status_code=404, headers=audio_cache.HEADERS)
    master = await asyncio.to_thread(cache.master, revision)
    if master and master.digest == payload["digest"]:
        entry = await asyncio.to_thread(cache.ready, revision, master)
        if entry:
            return audio_cache.AudioResponse(cache, entry, master, started)
    cache.count("delivery_misses")
    return Response(status_code=404, headers=audio_cache.HEADERS)


@app.post("/api/playback/external/cover")
async def api_external_playback_cover(body: ExternalPlaybackRequest, response: Response,
                                      user: dict = Depends(current_user)):
    track = await external_playback_recording(body, user, response)
    return await external_playback.card_details(track)


@app.get("/api/trending_artists")
async def api_get_trending_artists(all_artists: bool = False):
    artists = await get_trending_artists(limit=None if all_artists else 7)
    await external_catalog.trending_artist_covers(artists if all_artists else artists[:6])
    if not all_artists:
        return {"artists": artists[:6], "has_more": len(artists) > 6}
    return {"artists": artists}


@app.get("/api/yandex-trends")
async def api_yandex_trends(request: Request, response: Response):
    try:
        snapshot = await yandex_trends.get_snapshot()
        entries = snapshot["entries"]
        catalog = await yandex_trends.catalog_tracks([entry["source_id"] for entry in entries])
        playable = await artist_stream_tracks(list(catalog.values()), request, response)
    except Exception as error:
        logger.exception("Could not read the configured Yandex Trends playlist")
        raise HTTPException(503, "Не удалось загрузить тренды. Попробуйте ещё раз.") from error
    by_id = {track["id"]: track for track in playable}
    return {"entries": [
        dict(entry, position=index, track=by_id.get(catalog.get(entry["source_id"], {}).get("id")))
        for index, entry in enumerate(entries, start=1)
    ]}


class YandexTrendsSource(BaseModel):
    source_url: str = Field(min_length=1, max_length=2048)


@app.get("/api/admin/playlist-import-activity")
async def api_admin_playlist_import_activity(request: Request, response: Response,
                                             before: int | None = None, after: int | None = None):
    if not ADMIN_ID or await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(403, "Нет прав")
    cursor = before if before is not None else after
    if (before is not None and after is not None) or (cursor is not None and not 0 <= cursor < 2**63):
        raise HTTPException(422, "Некорректная позиция в истории.")
    response.headers["Cache-Control"] = "private, no-store"
    entries = await mini_playlist_import.recent_activity(before=before, after=after, limit=31)
    return {"entries": entries[:30], "has_more": len(entries) > 30}


@app.get("/api/admin/yandex-trends")
async def api_admin_get_yandex_trends(request: Request):
    if not ADMIN_ID or await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Нет прав")
    snapshot = await yandex_trends.get_snapshot()
    catalog = await yandex_trends.catalog_tracks([entry["source_id"] for entry in snapshot["entries"]])
    return {"source_url": snapshot["source_url"], "count": len(snapshot["entries"]),
            "ready": len(catalog), **await yandex_trends.download_status()}


@app.post("/api/admin/yandex-trends/download", status_code=202)
async def api_admin_download_yandex_trends(request: Request):
    if not ADMIN_ID or await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Нет прав")
    try:
        await yandex_trends.request_download()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True}


@app.put("/api/admin/yandex-trends")
async def api_admin_set_yandex_trends(body: YandexTrendsSource, request: Request):
    if not ADMIN_ID or await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Нет прав")
    try:
        return await yandex_trends.set_source(body.source_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Не удалось загрузить тренды Яндекс.Музыки: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Яндекс.Музыка не ответила. Попробуйте позже.") from exc


async def read_upload(request: Request, max_bytes: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > max_bytes:
            raise HTTPException(413, f"Максимальный размер файла — {max_bytes // (1024 * 1024)} МБ.")
        data.extend(chunk)
    if not data:
        raise HTTPException(400, "Выберите файл.")
    return bytes(data)


def make_artist_cover(content: bytes) -> bytes:
    from PIL import Image, ImageOps

    with Image.open(BytesIO(content), formats=["JPEG", "PNG", "WEBP"]) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("Выберите изображение размером до 16 мегапикселей.")
        image = ImageOps.exif_transpose(image)
        output = BytesIO()
        ImageOps.fit(image.convert("RGB"), (512, 512)).save(output, format="JPEG", quality=88)
        return output.getvalue()


@app.get("/api/artist_cover")
async def api_get_artist_cover(artist: str):
    jpeg = await get_artist_cover(artist)
    if jpeg is None:
        jpeg = external_catalog.cached_artist_portrait(artist)
        if jpeg is None:
            raise HTTPException(404, "Обложка артиста не найдена.")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@app.put("/api/admin/artist_cover")
async def api_set_artist_cover(artist: str, request: Request):
    if await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(403, "Обложку может менять только администратор.")
    if not artist.strip() or len(artist) > 300:
        raise HTTPException(400, "Некорректное имя артиста.")
    content = await read_upload(request, 5 * 1024 * 1024)
    try:
        jpeg = await asyncio.to_thread(make_artist_cover, content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, "Выберите изображение JPG, PNG или WebP.") from exc
    if not await set_artist_cover(artist, jpeg):
        raise HTTPException(404, "Артист не найден.")
    return {"ok": True}

async def wave_playback_candidates(tracks, catalog, verified):
    recordings = {}
    verified_keys = external_playback.cached_recording_ids()
    verified_keys.update(external_playback.recording_key(track) for track in verified)
    for row in catalog:
        source_id = row["yandex_track_id"]
        if source_id in recordings or not row["duration_ms"]:
            continue
        recordings[source_id] = external_catalog._recording(
            "yandex", source_id, row["artist"], row["title"], duration_ms=row["duration_ms"],
            url=f"https://music.yandex.ru/track/{source_id}", image=row["cover_url"],
            release=dict(id=row["album_id"], artist=row["artist_name"], source="yandex",
                         cover_url=row["cover_url"]),
        )
    for track in verified:
        if track["provider"] not in external_playback.CATALOG_PROVIDERS or not track["duration"]:
            continue
        key = external_catalog.yandex_track_id(track) or external_playback.recording_key(track)
        recordings.setdefault(key, track)
    local_ids = await get_catalog_local_recording_ids(
        {track_id for track in recordings.values() if (track_id := external_catalog.yandex_track_id(track))})
    yandex_ids = await get_local_yandex_recording_ids(track["id"] for track in tracks)
    tracks = await catalog_playback_recordings(tracks, yandex_ids=yandex_ids)
    result = []
    for track in tracks:
        is_external = track.get("provider") in (*external_playback.CATALOG_PROVIDERS, "library")
        key = external_playback.recording_key(track) if is_external else None
        wave_id = key or track["id"]
        if (not key or track.get("provider") == "library") and (source_id := yandex_ids.get(track["id"])):
            wave_id = external_playback.recording_key({"provider": "yandex", "source_id": source_id})
        if track["has_file"] or is_external:
            result.append({**track, "wave_id": wave_id, "playback_id": key,
                           "verified_source": track["has_file"] or key in verified_keys})
    for track in recordings.values():
        key = external_playback.recording_key(track)
        local_id = local_ids.get(external_catalog.yandex_track_id(track))
        result.append({**track, "id": key, "wave_id": key, "local_track_id": local_id,
                       "verified_source": key in verified_keys,
                       "download_count": 0, "quality_status": "none"})
    identities = [(track, playback_memory.identity(track)) for track in result if track.get("provider")]
    known = await playback_memory.known_many(key for _, key in identities if key)
    for track, key in identities:
        if known.get(key):
            track["verified_source"] = True
    return result


_wave_metadata_inflight = 0


@app.get("/api/wave")
async def api_get_wave(request: Request, response: Response, exclude: str = Query("", max_length=6500),
                       limit: int = Query(30, ge=1, le=30),
                       purpose: Literal["wave_start", "wave"] = "wave_start"):
    with playback_diag.measure("telegram_user"):
        tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных от Telegram"}
    
    with playback_diag.measure("account_db"):
        user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    identifiers = exclude.split(",") if exclude else []
    if len(identifiers) > 100 or any(not re.fullmatch(r"[0-9]{1,19}|[0-9a-f]{64}", item) for item in identifiers):
        raise HTTPException(422, "Некорректный список треков.")
    user_id = int(user["id"])
    excluded = frozenset(int(item) if len(item) <= 19 else item for item in identifiers)

    response.headers["Cache-Control"] = "private, no-store"
    # Recommendation metadata only. Foreground starts bypass these background
    # slots, but existing provider-specific admission still gates actual preparation.
    global _wave_metadata_inflight
    background = purpose == "wave"
    if background:
        if _wave_metadata_inflight >= 2 or not playback_admission.allow_background(kind=purpose):
            return {"tracks": [], "status": "busy"}
        _wave_metadata_inflight += 1
    try:
        admission = playback_admission.foreground() if not background else nullcontext()
        with admission, playback_diag.measure("wave_recommendations"):
            tracks = await get_wave_recommendations(
                user_id, limit=min(limit, 15) if background else limit, exclude=excluded,
                prepare_external=wave_playback_candidates if external_catalog.enabled() else None,
            )
    finally:
        if background:
            _wave_metadata_inflight -= 1
    liked_ids = await get_user_liked_track_ids(int(user["id"]))
    
    result = []
    response.headers["Cache-Control"] = "private, no-store"
    with playback_diag.measure("wave_playback_cards"):
        signed = await external_playback_items([
            {k: v for k, v in t.items() if k != "file_path" and (k != "id" or isinstance(v, int))}
            for t in tracks
        ], user)
    for t, entry in zip(tracks, signed):
        quality = t["quality_status"] if t["quality_status"] != 'none' else 'Verified'
        if not entry.get("playback_ticket"):
            entry, = add_stream_links([{k: t[k] for k in ("id", "artist", "title", "duration")}], user, response)
        like_id = entry.get("local_track_id") or entry.get("saved_track_id") or entry.get("id")
        if entry.get("local_track_id") and not entry.get("saved_track_id"):
            entry["saved_track_id"] = entry["local_track_id"]
        result.append({**entry, "wave_id": t.get("wave_id", t["id"]), "quality": quality,
                       "is_liked": like_id in liked_ids})
    return {"tracks": result}


class WaveListen(BaseModel):
    attempt_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    track_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    ticket: str | None = Field(default=None, max_length=8192)


class ReferralListenStart(BaseModel):
    track_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    ticket: str | None = Field(default=None, max_length=8192)


class ReferralListenFinish(BaseModel):
    token: str = Field(min_length=20, max_length=64)


@app.post("/api/economy/listen/start")
async def api_start_referral_listen(body: ReferralListenStart, response: Response,
                                    user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if bool(body.track_id) == bool(body.ticket):
        raise HTTPException(400, "Укажите один трек.")
    if body.ticket:
        track = await external_playback_recording(body, user, response)
    else:
        track = await get_track_by_id(body.track_id, approved_only=True)
    if not track:
        raise HTTPException(404, "Трек недоступен.")
    if 0 < (track.get("duration") or 0) < 30:
        return {"token": None}
    recording = economy.recording_identity(track["artist"], track["title"])
    return {"token": await economy.start_listen(user["id"], recording)}


@app.post("/api/economy/listen/finish")
async def api_finish_referral_listen(body: ReferralListenFinish, user: dict = Depends(current_user)):
    return {"accepted": await economy.finish_listen(user["id"], body.token)}


@app.post("/api/wave/listened")
async def api_wave_listened(payload: WaveListen, response: Response, user: dict = Depends(current_user)):
    if bool(payload.ticket) == bool(payload.track_id):
        raise HTTPException(422, "Укажите одну запись.")
    if payload.ticket:
        track = await external_playback_recording(payload, user, response)
        await record_external_track_listen(int(user["id"]), external_playback.recording_key(track))
        if beta.enabled() and (cache := audio_cache.configured()) and not external_playback.viewport_busy():
            cache.listened(external_playback._recording_revision(track), external_playback.viewport_busy)
    elif not await record_track_listen(int(user["id"]), payload.track_id):
        raise HTTPException(404, "Трек недоступен.")
    return {"ok": True}

async def artist_stream_tracks(tracks: list[dict], request: Request, response: Response,
                               *, catalog_playback=False) -> list[dict]:
    tg_id = await get_tg_user_id(request)
    user = await get_user(tg_id) if tg_id else None
    liked_ids = set(await get_user_liked_track_ids(int(user["id"]))) if user else set()
    result = add_stream_links([
        {
            "id": track["id"], "artist": track["artist"], "title": track["title"],
            "duration": track.get("duration"),
            "quality": track["quality_status"] if track["quality_status"] not in (None, "none") else "Verified",
            "is_liked": track["id"] in liked_ids,
        }
        for track in tracks
    ], user, response)
    return await catalog_playback_tracks(result, user) if catalog_playback else result


@app.get("/api/tracks/{track_id}/page")
async def api_track_page(track_id: int, release: bool = False):
    track = await get_track_by_id(track_id, approved_only=True)
    if not track:
        raise HTTPException(404, "Трек не найден.")
    if release:
        page = await get_confirmed_track_release(track_id)
        if not page:
            raise HTTPException(404, "Для этой записи пока нет подтверждённого релиза.")
        return page
    pages = (await get_track_artist_pages([track]))[track_id] or [track["artist"]]
    artists = list(dict.fromkeys([await resolve_guf_page(name) or name for name in pages]))
    return {"artist": artists[0], "artists": artists}


@app.get("/api/artist_tracks")
async def api_get_artist_tracks(
    request: Request, response: Response, artist: str = "",
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=2**63 - 1),
    artist_id: str = Query("", pattern=r"^[0-9]{0,20}$"), external: bool = False,
    local_only: bool = False,
):
    if not (artist_id or artist.strip()):
        return {"error": "Пустой запрос"}
    if not (artist_id or external):
        artist = await resolve_guf_page(artist) or artist

    yandex_id = artist_id or await get_catalog_artist_id(artist)
    if yandex_id:
        yandex_id = str(int(yandex_id))
    local_name = await get_catalog_artist_name(yandex_id) if artist_id else artist
    tracks, local = await get_artist_tracks(
        local_name, limit=limit, offset=offset, legacy_aliases=not (yandex_id or external),
    ) if local_name else ([], {})
    local_total = local.get("track_count", 0)
    profile = {
        "id": yandex_id or None, "artist": local.get("artist") or artist.strip() or None,
        "cover_url": external_catalog.known_artist_cover(local.get("artist") or artist.strip()),
        "track_count": None, "latest_track_id": local.get("latest_track_id"),
        "has_custom_cover": local.get("has_custom_cover", False),
    }
    catalog_status = "disabled"
    if local_only and beta.search_enabled():
        catalog_status = "deferred"
    elif beta.search_enabled():
        try:
            upstream, _ = await external_catalog.artist_profile(yandex_id, artist)
            profile.update(upstream)
            catalog_status = "ok"
        except external_catalog.ArtistNotFound:
            catalog_status = "not_found"
        except external_catalog.AmbiguousArtist:
            catalog_status = "ambiguous"
        except Exception as error:
            logger.warning("Yandex artist profile: %s", type(error).__name__)
            catalog_status = "unavailable"

    next_offset = offset + len(tracks)
    return {
        "tracks": await artist_stream_tracks(tracks, request, response, catalog_playback=True),
        "profile": profile,
        "total": profile["track_count"],
        "local_total": local_total,
        "next_offset": next_offset if tracks and next_offset < local_total else None,
        "catalog_status": catalog_status,
    }


@app.get("/api/artist_albums")
async def api_get_artist_albums(artist: str = Query(min_length=1),
                                artist_id: str = Query("", pattern=r"^[0-9]{0,20}$"),
                                external: bool = False, preview: bool = False):
    if artist_id:
        artist = await get_catalog_artist_name(artist_id)
    elif not external:
        artist = await resolve_guf_page(artist) or artist
    from backend.album_soundcloud import counts
    if not artist:
        return {"albums": []}
    albums = await get_artist_albums(artist, limit=3 if preview else None)
    return {"albums": await counts(albums)}


@app.get("/api/artist_catalog")
async def api_artist_catalog(response: Response, artist: str = Query("", max_length=160),
                             artist_id: str = Query("", pattern=r"^[0-9]{0,20}$"),
                             section: Literal["tracks", "albums", "popular", "profile"] = "tracks",
                             page: int = Query(0, ge=0, le=2**31 - 1), preview: bool = False,
                             user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if (not (artist_id or artist.strip()) or (section in ("popular", "profile") and page)
            or (preview and (section != "albums" or page))):
        raise HTTPException(422, {"code": "invalid_artist_catalog_request"})
    if not beta.search_enabled():
        raise HTTPException(403, {"code": "catalog_disabled"})
    artist_id = artist_id or await get_catalog_artist_id(artist)
    try:
        if section == "profile":
            profile, _ = await external_catalog.artist_profile(artist_id, artist)
            return {"profile": profile}
        if section == "popular":
            profile, items = await external_catalog.artist_profile(artist_id, artist)
            more, total = False, None if items is None else len(items)
        else:
            if preview:
                items, more, total = await external_catalog.artist_page(artist_id, artist, section, page, preview=True)
            else:
                items, more, total = await external_catalog.artist_page(artist_id, artist, section, page)
    except external_catalog.ArtistNotFound as error:
        raise HTTPException(404, {"code": "artist_not_found"}) from error
    except external_catalog.AmbiguousArtist as error:
        raise HTTPException(409, {"code": "artist_id_required"}) from error
    except Exception as error:
        logger.warning("Yandex artist catalog: %s", type(error).__name__)
        raise HTTPException(503, {"code": "catalog_unavailable"}) from error

    if section == "albums":
        from backend.album_soundcloud import counts
        items = await counts(items)
    result = {"items": items, "total": total, "next_page": page + 1 if more and not preview else None}
    if section == "popular":
        result.update(
            profile=profile, popular_status="unavailable" if items is None else "ok",
            popular_source=None if items is None else "yandex_artist_popular_tracks",
        )
    if section != "albums" and items is not None:
        playable = await external_playback_items(items, user)
        source_ids = {item["source_id"] for item in playable}
        matches = await get_catalog_local_recording_matches(source_ids, check_files=True)
        result["items"] = []
        for item in playable:
            track_id, local_playable = matches.get(item["source_id"], (None, False))
            result["items"].append({**item, "local_track_id": track_id,
                                    "local_playable": local_playable,
                                    "saved_track_id": item.get("saved_track_id") or track_id})
    return result


@app.get("/api/artist_albums/{album_id}")
async def api_get_artist_album(album_id: str, request: Request, response: Response,
                               artist: str = Query(min_length=1), catalog: Literal["yandex_live"] | None = None,
                               external: bool = False):
    artist = artist if external else await resolve_guf_page(artist) or artist
    album = await get_artist_album(artist, album_id)
    if catalog and (album is None or album["source"] != "yandex"):
        if not beta.search_enabled() or not album_id.isascii() or not album_id.isdecimal():
            raise HTTPException(404, "Релиз не найден.")
        user = await current_user(request)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            from backend.album_soundcloud import supplement
            album = dict(await external_catalog.album(album_id))
            album["tracks"] = await supplement(album_id, album["tracks"], artist)
            album["track_count"] = len(album["tracks"])
            playable = await external_playback_items([entry["external"] for entry in album["tracks"]], user)
            return {"album": {**album, "tracks": [{**entry, "external": track}
                            for entry, track in zip(album["tracks"], playable)]}}
        except Exception as error:
            logger.warning("Yandex album catalog: %s", type(error).__name__)
            raise HTTPException(503, "Не удалось подтвердить состав релиза.") from error
    if album is None:
        raise HTTPException(404, "Релиз не найден.")
    if (catalog and album["source"] == "yandex" and beta.search_enabled()
            and album_id.isascii() and album_id.isdecimal() and await get_tg_user_id(request)):
        user = await current_user(request)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            from backend.catalog_release_merge import merge_verified_release
            live_release = await external_catalog.album(album_id)
            album = merge_verified_release(album, live_release)
        except Exception as error:
            logger.warning("Yandex album roster fallback: %s", type(error).__name__)
            album["catalog_status"] = "local_fallback"
    rows = album["tracks"]
    available = await artist_stream_tracks([
        {"id": row["id"], "title": row["local_title"], "artist": row["local_artist"],
         "quality_status": row["quality_status"]}
        for row in rows if row["id"] is not None and row["file_path"] and Path(row["file_path"]).is_file()
    ], request, response)
    by_id = {track["id"]: track for track in available}
    entries = [
        dict(disc=row["disc"], position=row["position"], title=row["title"], artist=row["artist"],
             duration_ms=row["duration_ms"], track=by_id.get(row["id"]))
        for row in rows
    ]
    if external_catalog.enabled() and await get_tg_user_id(request):
        user = await current_user(request)
        missing = [(entry, row) for entry, row in zip(entries, rows) if not entry["track"]]
        legacy = await catalog_playback_tracks([
            {"id": row["id"], "artist": row["local_artist"], "title": row["local_title"],
             "duration": round(entry["duration_ms"] / 1000) if entry["duration_ms"] else None}
            for entry, row in missing if row["id"] is not None
        ], user)
        by_id = {track["id"]: track for track in legacy if track.get("playback_ticket")}
        release = dict(id=album_id, artist=artist, source=album["source"], cover_url=album.get("cover_url"))
        for entry, row in missing:
            if row["id"] in by_id:
                # Sign the album context as part of this queue entry.
                (entry["external"],) = await external_playback_items(
                    [{**by_id[row["id"]], "release": release,
                      "yandex_track_id": row["yandex_track_id"] if album["source"] == "yandex" else None}], user,
                )
            elif album["source"] == "yandex":
                source_id = row["yandex_track_id"]
                recording = external_catalog._recording(
                    "yandex", source_id, entry["artist"], entry["title"],
                    duration_ms=entry["duration_ms"], url=f"https://music.yandex.ru/track/{source_id}",
                    release=release,
                )
                (entry["external"],) = await external_playback_items([recording], user)
            elif album["source"] == "vk":
                recording = external_catalog._recording(
                    "vk", f"{album_id}:{entry['position']}", entry["artist"], entry["title"],
                    duration_ms=entry["duration_ms"], release=release,
                )
                (entry["external"],) = await external_playback_items([recording], user)
        if album["source"] == "yandex":
            from backend.album_soundcloud import supplement
            entries = await supplement(album_id, entries, artist, user, external_playback_items)
            album["track_count"] = len(entries)
    if not album.get("cover_url") and not album["has_cover"]:
        album["has_cover"] = bool(await get_vk_album_cover_url(artist, album_id))
    album["tracks"] = entries
    album["track_count"] = len(entries)
    return {"album": album}


@app.get("/api/artist_albums/{album_id}/cover")
async def api_get_artist_album_cover(album_id: str, artist: str = Query(min_length=1)):
    artist = await resolve_guf_page(artist) or artist
    headers = {"Cache-Control": "public, max-age=3600"}
    if not album_id.startswith("vk:"):
        if image := await get_artist_album_cover(artist, album_id):
            data, mime = image
            return Response(content=data, media_type=mime, headers=headers)
    if url := await get_vk_album_cover_url(artist, album_id):
        key = hashlib.sha256(url.encode()).hexdigest()
        cache = Path("uploads/covers") / f"vk_album_{key}.jpg"
        async with vk_cover_slots:
            if cache.is_file():
                return FileResponse(cache, media_type="image/jpeg", headers=headers)
            if artwork := await asyncio.to_thread(vk_artwork.download_artwork, url):
                with suppress(OSError):
                    await asyncio.to_thread(vk_artwork.cache_jpeg, cache, artwork)
                return Response(artwork, media_type="image/jpeg", headers=headers)
    raise HTTPException(404, "Обложка не найдена.")


@app.post("/api/artist_albums/{album_id}/contributions", status_code=201)
async def api_create_album_contribution(album_id: str, request: Request, artist: str = Query(min_length=1),
                                        user: dict = Depends(current_user)):
    init_data = request.headers.get("Authorization", "")
    if not init_data.startswith("TWA "):
        raise HTTPException(401, "Откройте альбом в Telegram.")
    session = safe_parse_webapp_init_data(token=TELEGRAM_BOT_TOKEN, init_data=init_data[4:])
    if not 0 <= time.time() - session.auth_date.timestamp() < 86400:
        raise HTTPException(401, "Откройте Mini App заново.")
    try:
        code = await album_import.create_request(user["id"], artist, album_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"start": f"album_{code}"}

@app.post("/api/download/{track_id}")
async def api_download(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных от Telegram"}
        
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
            
    limit_info = await check_download_limit(int(user["id"]))
    if not limit_info["allowed"]: return {"error": limit_info["msg"]}
            
    track = await get_track_by_id(track_id, approved_only=True)
    if not track:
        return {"error": "Трек не найден или на модерации"}
    if external_playback.rollout.blocked_yandex_file(track):
        return {"error": "Скачивание из этого источника временно недоступно."}
    quality = track["quality_status"] if track["quality_status"] != 'none' else 'Verified'
    caption = f"🎵 {esc(track['artist'])} — {esc(display_title(track['title']))}\n⭐ Качество: {esc(str(quality))}"
    
    cache_delivery = track.get("import_source") != "link_metadata"
    cached_file_id = track.get("file_id") if cache_delivery else None
    async with reserve_track_delivery(int(user["id"])) as granted:
        if not granted:
            return {"error": "Дневной лимит скачиваний исчерпан"}
        if cached_file_id:
            msg = await bot.send_audio(chat_id=tg_id, audio=cached_file_id, caption=caption,
                                       title=display_title(track["title"]), performer=track["artist"])
        else:
            async with external_streams.delivery_file(track) as file_path:
                if file_path is None:
                    raise HTTPException(404, "Аудио для скачивания сейчас недоступно.")
                cover = await asyncio.to_thread(extract_telegram_thumbnail, file_path)
                thumbnail = BufferedInputFile(cover, filename="cover.jpg") if cover else None
                msg = await bot.send_audio(
                    chat_id=tg_id, audio=FSInputFile(file_path), thumbnail=thumbnail,
                    caption=caption, title=display_title(track["title"]), performer=track["artist"],
                )

    if cache_delivery and not cached_file_id and msg.audio and msg.audio.file_id:
        await set_track_file_id(track["id"], msg.audio.file_id, file_path=track["file_path"])
    await increment_track_download(track_id)
        
    return {"ok": True}

vk_cover_slots = asyncio.Semaphore(4)


@app.get("/api/cover/{track_id}")
async def api_cover(track_id: int):
    fallback_url = "https://cdn-icons-png.flaticon.com/512/3844/3844724.png"
    
    track = await get_track_by_id(track_id, approved_only=True)
    if not track: return RedirectResponse(url=fallback_url)
    if beta.enabled():
        card = (await mini_playlist_import.card_sources([track_id])).get(track_id)
        if card and (cover := external_catalog._cover(card["cover_url"])):
            return RedirectResponse(cover, headers={"Cache-Control": "no-store"})
    official_cover = yandex_cover_url(await get_yandex_track_cover_url(track_id))
    if official_cover and track.get("import_source") != "vk":
        return RedirectResponse(url=official_cover, headers={"Cache-Control": "no-store"})

    cache_dir = Path("uploads/covers")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = hashlib.sha256((track["file_path"] or "").encode()).hexdigest()[:20]
    cached_jpg = cache_dir / f"track_{track_id}_{cache_key}.jpg"
    cached_png = cache_dir / f"track_{track_id}_{cache_key}.png"
    headers = {"Cache-Control": "no-store"}
    
    if cached_jpg.exists():
        return FileResponse(cached_jpg, media_type="image/jpeg", headers=headers)
    if cached_png.exists():
        return FileResponse(cached_png, media_type="image/png", headers=headers)
    
    file_path = Path(track["file_path"] or "")
    
    try:
        audio = await asyncio.to_thread(MutagenFile, file_path) if file_path.is_file() else None
        tags = audio.tags if audio and audio.tags else {}

        cover_data = None
        mime_type = "image/jpeg"
        
        if hasattr(tags, 'getall'):
            apic_frames = tags.getall('APIC')
            if apic_frames:
                cover_data = apic_frames[0].data
                mime_type = apic_frames[0].mime
        elif 'covr' in tags:
            cover_data = bytes(tags['covr'][0])
            mime_type = "image/png"
        elif hasattr(audio, 'pictures') and audio.pictures:
            cover_data = audio.pictures[0].data
            mime_type = audio.pictures[0].mime
            
        if cover_data:
            if "png" in mime_type.lower():
                cached_png.write_bytes(cover_data)
            else:
                cached_jpg.write_bytes(cover_data)
                
            return Response(content=cover_data, media_type=mime_type, headers=headers)
            
    except Exception as e:
        logger.error(f"Ошибка получения обложки: {e}")
        
    if metadata := await mini_playlist_import.vk_artwork_metadata(track_id):
        async with vk_cover_slots:
            if not cached_jpg.exists():
                artwork = await asyncio.to_thread(vk_artwork.resolve_artwork, metadata)
                if artwork:
                    try:
                        await asyncio.to_thread(vk_artwork.cache_jpeg, cached_jpg, artwork)
                    except OSError:
                        return Response(content=artwork, media_type="image/jpeg", headers=headers)
        if cached_jpg.exists():
            return FileResponse(cached_jpg, media_type="image/jpeg", headers=headers)
    return RedirectResponse(url=official_cover or fallback_url, headers=headers)

@app.post("/api/playlists/import-instructions")
async def api_send_playlist_import_instructions(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id:
        raise HTTPException(401, "Нет данных от Telegram")

    try:
        await bot.send_message(chat_id=tg_id, text=PLAYLIST_IMPORT_INSTRUCTIONS, request_timeout=15)
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить инструкцию по импорту плейлиста: %s", type(exc).__name__)
        raise HTTPException(502, "Не удалось отправить инструкцию в Telegram") from exc

    return {"ok": True}


class BetaFeedback(BaseModel):
    request_id: str = Field(max_length=36)
    text: str = Field(max_length=beta.FEEDBACK_MAX_LENGTH)


@app.get("/api/beta")
async def api_beta_settings(request: Request, response: Response, check_subscription: bool = False):
    response.headers["Cache-Control"] = "private, no-store"
    telegram_user = get_tg_user(request)
    telegram_id = telegram_user.id if telegram_user else None
    if beta.admin_only():
        if not ADMIN_ID or telegram_id != ADMIN_ID:
            return {"enabled": True, "admission": "maintenance"}
        response.set_cookie("fm_admin_preview", external_catalog.pack(
            {"admin": ADMIN_ID}, ADMIN_ID, STREAM_SECRET_KEY, scope="admin-preview", ttl=43200),
            max_age=43200, secure=True, httponly=True, samesite="lax")
    if telegram_user:
        await save_telegram_profile(
            telegram_id, telegram_user.username, telegram_user.first_name, telegram_user.last_name,
            create=beta.admin_only(),
        )
    if admission := await channel_admission(telegram_id, refresh=check_subscription):
        return {"enabled": beta.enabled(), "admission": admission,
                "channel_url": channel_subscription.channel_url(channel_subscription.required_channel())}
    if not beta.enabled():
        return {"enabled": False}
    admission = await beta.admission_status(telegram_id)
    if admission != "admitted":
        result = {"enabled": True, "admission": admission}
        if telegram_user and channel_subscription.required_channel():
            result["auto_admission"] = True
        return result
    return {"enabled": True, "search": beta.search_enabled(),
            "external_search": beta.search_enabled(),
            "offline": "pilot" if beta.offline_pilot_ids() else "closed",
            "queue": await mini_playlist_import.queue_counts()}


@app.post("/api/beta/admission")
async def api_beta_admission(request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    user = get_tg_user(request)
    if user is None:
        raise HTTPException(401, "Откройте Mini App в Telegram.")
    await require_subscription(user.id)
    admission = await beta.request_admission(
        user.id, subscription_confirmed=bool(channel_subscription.required_channel()),
    )
    await save_telegram_profile(user.id, user.username, user.first_name, user.last_name,
                                create=admission == "admitted")
    return {"admission": admission}


@app.post("/api/beta/feedback")
async def api_beta_feedback(body: BetaFeedback, user: dict = Depends(current_user)):
    if not beta.enabled():
        raise HTTPException(404, "Обратная связь беты пока закрыта.")
    try:
        await beta.submit_feedback(user["id"], body.request_id, body.text)
    except beta.FeedbackError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"ok": True}


class MiniImportLink(BaseModel):
    url: str = Field(max_length=2048)


class MiniImportDestination(BaseModel):
    playlist_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    new_title: str | None = Field(default=None, max_length=120)


@app.post("/api/playlist-import/preview")
async def api_preview_mini_import(body: MiniImportLink, user: dict = Depends(current_user)):
    try:
        return await mini_playlist_import.preview(user["id"], body.url)
    except mini_playlist_import.ImportErrorMessage as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.get("/api/playlist-import")
async def api_mini_imports(response: Response, user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"batches": await mini_playlist_import.statuses(user["id"])}


@app.get("/api/playlist-import/current")
async def api_current_mini_import(response: Response, user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"batch": await mini_playlist_import.current(user["id"])}


@app.get("/api/playlist-import/{batch_id}")
async def api_mini_import_status(batch_id: str, response: Response, user: dict = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    batches = await mini_playlist_import.statuses(user["id"], batch_id)
    if not batches:
        raise HTTPException(404, "Импорт не найден.")
    return batches[0]


@app.post("/api/playlist-import/{batch_id}/start")
async def api_start_mini_import(batch_id: str, body: MiniImportDestination, user: dict = Depends(current_user)):
    title = body.new_title.strip() if body.new_title is not None else None
    if body.new_title is not None and (not title or body.playlist_id is not None):
        raise HTTPException(400, "Введите название нового плейлиста или выберите существующий.")
    try:
        batch_id, existing = await mini_playlist_import.start(
            user["id"], batch_id, body.playlist_id, title, report_existing=True,
        )
    except mini_playlist_import.ImportErrorMessage as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {**(await mini_playlist_import.statuses(user["id"], batch_id))[0], "existing": existing}


@app.post("/api/playlist-import/{batch_id}/cancel")
async def api_cancel_beta_import(batch_id: str, user: dict = Depends(current_user)):
    if not await beta_import.cancel(user["id"], batch_id):
        raise HTTPException(404, "Партия недоступна.")
    return (await mini_playlist_import.statuses(user["id"], batch_id))[0]


class SyncLink(BaseModel):
    url: str = Field(max_length=2048)


class SyncSettings(SyncLink):
    destination_id: int | None = Field(default=None, gt=0)
    new_title: str | None = Field(default=None, max_length=120)


class SyncAction(BaseModel):
    action: Literal["pause", "resume", "disconnect"]


sync_preview_slots = asyncio.Semaphore(2)


@app.exception_handler(playlist_sync.SyncError)
async def sync_error_response(_request: Request, exc: playlist_sync.SyncError):
    return JSONResponse(status_code=exc.status, content={"detail": str(exc)})


async def sync_premium_user(user: dict = Depends(current_user)) -> dict:
    if beta.enabled():
        raise HTTPException(403, "Автосинхронизация пока закрыта на время беты.")
    if not is_premium_active(user):
        raise HTTPException(403, "Для автосинхронизации нужен активный Premium.")
    return user


@app.get("/api/playlist-sync")
async def api_playlist_sync(user: dict = Depends(current_user)):
    return {"is_premium": is_premium_active(user), "available": not beta.enabled(),
            "source": await playlist_sync.get_user_source(user["id"])}


@app.post("/api/playlist-sync/preview")
async def api_preview_playlist_sync(link: SyncLink, _user: dict = Depends(sync_premium_user)):
    async with sync_preview_slots:
        return await playlist_sync.preview_source(link.url)


async def save_playlist_sync(user_id: int, sync_id: int | None, settings: SyncSettings):
    if settings.destination_id is not None and settings.new_title is not None:
        raise HTTPException(400, "Выберите одно место для добавления треков.")
    current = await playlist_sync.get_user_source(user_id, sync_id)
    if sync_id is not None and not current:
        raise HTTPException(404, "Автосинхронизация не найдена.")
    if sync_id is None and current:
        raise HTTPException(409, "Автосинхронизация уже подключена. Откройте её настройки.")
    if current and current["source_url"] == settings.url:
        preview = current
    else:
        async with sync_preview_slots:
            preview = await playlist_sync.preview_source(settings.url)
    sync_id = await playlist_sync.save_source(user_id, sync_id, preview, settings.destination_id, settings.new_title)
    return {"source": await playlist_sync.get_user_source(user_id, sync_id)}


@app.post("/api/playlist-sync")
async def api_create_playlist_sync(settings: SyncSettings, user: dict = Depends(sync_premium_user)):
    return await save_playlist_sync(user["id"], None, settings)


@app.put("/api/playlist-sync/{sync_id}")
async def api_update_playlist_sync(sync_id: int, settings: SyncSettings, user: dict = Depends(sync_premium_user)):
    return await save_playlist_sync(user["id"], sync_id, settings)


@app.patch("/api/playlist-sync/{sync_id}")
async def api_manage_playlist_sync(sync_id: int, action: SyncAction, user: dict = Depends(current_user)):
    if beta.enabled() and action.action not in {"pause", "disconnect"}:
        raise HTTPException(403, "Автосинхронизация пока закрыта на время беты.")
    await playlist_sync.manage_source(user["id"], sync_id, action.action)
    return {"ok": True}


@app.post("/api/playlists/create")
async def api_create_playlist(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    data = await request.json()
    title = data.get("title", "").strip()
    if not title: return {"error": "Название не может быть пустым"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
        
    result = await create_user_playlist(int(user["id"]), title)
    return result

@app.get("/api/playlists")
async def api_get_playlists(request: Request, exclude_track_id: int = None):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
        
    playlists = await get_user_playlists(int(user["id"]), exclude_track_id)
    return {"playlists": playlists}

class PlaylistTitle(BaseModel):
    title: str = Field(max_length=120)


@app.patch("/api/playlists/{playlist_id}/title")
async def api_rename_playlist(update: PlaylistTitle, pl: dict = Depends(owned_playlist)):
    title = update.title.strip()
    if not title:
        raise HTTPException(422, "Введите название плейлиста.")
    if not await rename_user_playlist(pl["id"], pl["user_id"], title):
        raise HTTPException(404, "Плейлист не найден или нет прав")
    return {"ok": True, "title": title}


@app.post("/api/playlists/{playlist_id}/add")
async def api_add_to_playlist(playlist_id: int, request: Request, pl: dict = Depends(owned_playlist)):
    data = await request.json()
    track_id = data.get("track_id")
    if not track_id: return {"error": "Нет ID трека"}
    
    success = await add_track_to_playlist(pl["id"], track_id, position=None)
    if success:
        return {"ok": True, "msg": "Трек добавлен"}
    else:
        return {"error": "Трек уже есть в этом плейлисте"}

@app.get("/api/playlists/{playlist_id}")
async def api_get_playlist_tracks(playlist_id: int, response: Response, pl: dict = Depends(owned_playlist)):
    user = {"id": pl["user_id"]}
    tracks = await catalog_playback_tracks(
        add_stream_links(await get_playlist_tracks(pl["id"]), user, response), user,
    )
    tracks = [track for track in tracks if track.get("imported_card") or track.get("playback_ticket")
              or track["file_path"] and Path(track["file_path"]).is_file()]
    preview = await playlist_trailer_source(await get_playlist_market_preview(playlist_id))
    mode = market_preview_mode(preview)
    selected = json.loads(preview["preview_ids"] or "[]") if preview else []
    available = {
        track["id"] for track in tracks if track["id"] in selected
    }
    return {
        "tracks": tracks,
        "playlist": pl,
        "preview_mode": mode,
        "preview_ids": [track_id for track_id in selected if track_id in available],
        "trailer_url": trailer_url(playlist_id, pl["user_id"]) if mode == "trailer" else None,
    }

@app.delete("/api/playlists/{playlist_id}/track/{track_id}")
async def api_remove_track_from_playlist(playlist_id: int, track_id: int, pl: dict = Depends(owned_playlist)):
    await remove_track_from_playlist(pl["id"], track_id)
    return {"ok": True, "msg": "Трек удален из плейлиста"}

class TrackComplaint(BaseModel):
    reason: str = Field(max_length=24)
    reference_url: str = Field(default="", max_length=500)


@app.post("/api/track/report/{track_id}")
async def api_report_track(track_id: int, body: TrackComplaint, request: Request):
    telegram = get_tg_user(request)
    if telegram is None:
        raise HTTPException(401, "Откройте Mini App через Telegram.")
    user = await get_user(telegram.id)
    try:
        created = await complaints.submit(track_id, user, telegram.username, body.reason, body.reference_url)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "msg": "Жалоба отправлена." if created else "Ваша жалоба на этот трек уже на проверке."}

@app.post("/api/playlists/{playlist_id}/request_trailer")
async def api_request_trailer(playlist_id: int, request: Request, pl: dict = Depends(owned_playlist)):
    if pl["original_playlist_id"] is not None:
        raise HTTPException(403, "Трейлер может менять только автор плейлиста.")
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    playlist = pl

    try:
        await bot.send_message(
            chat_id=tg_id,
            text=f"🎵 Отправь мне аудиофайл для трейлера плейлиста <b>{esc(playlist['title'])}</b> (ID: {playlist['id']})\n\n"
                 f"⚠️ <b>В ответ на это сообщение!</b> (нажми на него и выбери 'Ответить', затем прикрепи MP3 или файл).\n"
                 f"Размер файла: до 3 МБ. Длительность: до 30 секунд."
        )
        return {"ok": True}
    except Exception as e:
        logger.error(f"Ошибка запроса трейлера: {e}")
        return {"error": "Не удалось отправить сообщение в Telegram"}

def market_preview_mode(playlist: dict | None) -> str | None:
    if not playlist:
        return None
    if playlist["preview_mode"] == "tracks":
        return "tracks"
    path = playlist["trailer_path"]
    return "trailer" if path and Path(path).is_file() else None


async def playlist_trailer_source(playlist: dict | None) -> dict | None:
    if playlist and playlist["original_playlist_id"] and not market_preview_mode(playlist):
        return await get_playlist_market_preview(playlist["original_playlist_id"])
    return playlist


def trailer_url(playlist_id: int, user_id: int) -> str:
    return f"/api/stream_trailer/{playlist_id}?{generate_stream_token(playlist_id, user_id, scope='trailer:')}"


@app.get("/api/stream_trailer/{playlist_id}")
async def api_stream_trailer(
    playlist_id: int, user_id: int | None = None, expires: int | None = None, sig: str = "",
):
    playlist = await get_playlist_market_preview(playlist_id)
    if not playlist:
        raise HTTPException(404, "Трейлер не найден.")
    private = not playlist["is_public"] or playlist["price"] <= 0 or playlist["original_playlist_id"]
    if private or beta.admin_only() or beta.admission_required() or channel_subscription.required_channel():
        if user_id is None or (private and user_id != playlist["user_id"]) or expires is None or expires < time.time():
            raise HTTPException(404, "Трейлер не найден.")
        expected = stream_signature(playlist_id, user_id, expires, scope="trailer:")
        if not hmac.compare_digest(expected, sig):
            raise HTTPException(404, "Трейлер не найден.")
        await require_stream_subscription(user_id)
        if not await beta.stream_admitted(user_id):
            raise HTTPException(404, "Трейлер не найден.")
    playlist = await playlist_trailer_source(playlist)
    if market_preview_mode(playlist) != "trailer":
        raise HTTPException(404, "Трейлер не найден.")
    headers = {"Cache-Control": "private, no-store"} if channel_subscription.required_channel() else None
    return FileResponse(playlist["trailer_path"], headers=headers)


@app.put("/api/playlists/{playlist_id}/preview/trailer")
async def api_upload_playlist_trailer(playlist_id: int, request: Request, pl: dict = Depends(owned_playlist)):
    if pl["original_playlist_id"] is not None:
        raise HTTPException(403, "Трейлер может менять только автор плейлиста.")
    content = await read_upload(request, TRAILER_MAX_BYTES)
    try:
        await upload_playlist_trailer(playlist_id, pl["user_id"], content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"ok": True}


@app.put("/api/playlists/{playlist_id}/preview/tracks")
async def api_set_preview_tracks(
    playlist_id: int, track_ids: list[int] = Body(embed=True), pl: dict = Depends(owned_playlist),
):
    try:
        await set_playlist_preview_tracks(playlist_id, pl["user_id"], track_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"ok": True}

@app.post("/api/playlists/{playlist_id}/request_cover")
async def api_request_cover(playlist_id: int, request: Request, pl: dict = Depends(owned_playlist)):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    playlist = pl

    try:
        await bot.send_message(
            chat_id=tg_id,
            text=f"🖼 Отправь мне картинку для обложки плейлиста <b>{esc(playlist['title'])}</b> (ID: {playlist['id']})\n\n"
                 f"⚠️ <b>В ответ на это сообщение!</b> (нажми на него и выбери 'Ответить', затем прикрепи фото).\n"
                 f"Размер файла: до 5 МБ."
        )
        return {"ok": True}
    except Exception as e:
        logger.error(f"Ошибка запроса обложки: {e}")
        return {"error": "Не удалось отправить сообщение в Telegram"}

@app.get("/api/stream_playlist_cover/{playlist_id}")
async def api_stream_playlist_cover(playlist_id: int):
    playlist = await get_playlist_by_id(playlist_id)
    if playlist and playlist.get("custom_cover"):
        file_path = Path(playlist["custom_cover"])
        if file_path.exists():
            return FileResponse(file_path)
    
    if playlist and playlist.get("original_playlist_id"):
        orig_playlist = await get_playlist_by_id(playlist["original_playlist_id"])
        if orig_playlist and orig_playlist.get("custom_cover"):
            orig_path = Path(orig_playlist["custom_cover"])
            if orig_path.exists():
                return FileResponse(orig_path)

    tracks = await get_playlist_tracks(playlist_id)
    if tracks:
        return RedirectResponse(url=f"/api/cover/{tracks[0]['id']}")
    
    return RedirectResponse(url="https://cdn-icons-png.flaticon.com/512/3844/3844724.png")

@app.delete("/api/admin/delete_track/{track_id}")
async def api_admin_delete_track(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: 
        return {"error": "Нет прав"}
    success = await delete_track(track_id)
    if success:
        return {"ok": True, "msg": "Трек удален"}
    return {"error": "Не удалось удалить"}

@app.post("/api/market/sell/{playlist_id}")
async def api_sell_playlist(playlist_id: int, request: Request, pl: dict = Depends(owned_playlist)):
    data = await request.json()
    price = data.get("price", 0)
    
    try:
        await set_playlist_price(pl["id"], price)
        return {"ok": True, "msg": "Плейлист опубликован"}
    except ValueError as e:
        return {"error": str(e)}

@app.get("/api/market")
async def api_get_market():
    tracks = await get_market_playlists()
    return {"playlists": tracks}


@app.get("/api/market/playlists/{playlist_id}")
async def api_get_market_playlist(playlist_id: int, user: dict = Depends(current_user)):
    playlist = await get_playlist_market_preview(playlist_id, user["id"])
    if not playlist or not playlist["is_public"]:
        raise HTTPException(404, "Плейлист больше не продаётся.")
    tracks = await get_playlist_tracks(playlist_id)
    mode = market_preview_mode(playlist)
    entries = [{"id": track["id"], "title": track["title"], "artist": track["artist"]} for track in tracks]
    playable = {
        track["id"]: entry for track, entry in zip(tracks, entries)
        if track["file_path"] and Path(track["file_path"]).is_file()
    }
    preview_ids = json.loads(playlist["preview_ids"] or "[]") if mode == "tracks" else []
    preview_tracks = [playable[track_id] for track_id in preview_ids if track_id in playable]
    return {
        "id": playlist_id, "title": playlist["title"], "price": playlist["price"],
        "username": playlist["username"], "is_owner": playlist["user_id"] == user["id"],
        "owned_id": playlist["bought_id"], "tracks": entries,
        "preview_tracks": preview_tracks if len(preview_tracks) == 3 else [],
        "preview_incomplete": mode == "tracks" and len(preview_tracks) != 3,
        "trailer_url": trailer_url(playlist_id, user["id"]) if mode == "trailer" else None,
    }


@app.get("/api/market/decorations")
async def api_get_decorations(user: dict = Depends(current_user)):
    owned, equipped = await get_profile_decorations(user["id"])
    items = [
        {"id": key, **item, "owned": key in owned}
        for key, item in economy.decoration_catalog().items()
    ]
    return {"items": items, "equipped": equipped}


@app.post("/api/market/decorations/{decoration_id}")
async def api_change_decoration(
    decoration_id: str, action: Literal["buy", "equip", "unequip"] = Body(embed=True),
    expected_price: int | None = Body(default=None, embed=True),
    user: dict = Depends(current_user),
):
    if decoration_id not in PROFILE_DECORATIONS:
        raise HTTPException(404, "Украшение не найдено.")
    try:
        await change_profile_decoration(user["id"], decoration_id, action, expected_price)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}

@app.post("/api/market/buy/{playlist_id}")
async def api_buy_playlist(playlist_id: int, request: Request, expected_price: int | None = Body(None, embed=True)):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    result = await buy_playlist(int(user["id"]), playlist_id, expected_price)
    
    if result.get("ok") and result.get("seller_cut"):
        try:
            seller_tg = result.get("seller_tg")
            if seller_tg:
                await bot.send_message(
                    seller_tg, 
                    f"💰 Твой плейлист купили!\nТебе начислено {result['seller_cut']} поинтов."
                )
        except Exception as e:
            logger.error(f"Не удалось отправить уведомление: {e}")
            
    return result

@app.post("/api/playlists/{playlist_id}/clear")
async def api_clear_playlist(playlist_id: int, user: dict = Depends(current_user)):
    if not await clear_user_playlist(playlist_id, user["id"]):
        raise HTTPException(404, "Плейлист не найден или нет прав")
    return {"ok": True}


@app.post("/api/likes/clear")
async def api_clear_likes(user: dict = Depends(current_user)):
    await clear_user_likes(user["id"])
    return {"ok": True}


@app.delete("/api/playlists/{playlist_id}")
async def api_delete_playlist(playlist_id: int, pl: dict = Depends(owned_playlist)):
    await delete_user_playlist(pl["id"])
    return {"ok": True, "msg": "Плейлист удален"}

@app.post("/api/market/remove/{playlist_id}")
async def api_remove_from_market(playlist_id: int, pl: dict = Depends(owned_playlist)):
    await remove_playlist_from_market(pl["id"])
    return {"ok": True, "msg": "Плейлист снят с продажи"}

@app.post("/api/like/{track_id}")
async def api_toggle_like(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    is_liked = await toggle_like(int(user["id"]), track_id)
    return {"ok": True, "is_liked": is_liked}


@app.put("/api/like/{track_id}")
async def api_set_like(track_id: int, liked: bool = Body(embed=True), user: dict = Depends(current_user)):
    if not await get_track_by_id(track_id, approved_only=True):
        raise HTTPException(404, "Трек недоступен.")
    return {"ok": True, "is_liked": await toggle_like(user["id"], track_id, liked=liked)}

@app.get("/api/likes")
async def api_get_likes(request: Request, response: Response):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    tracks = await get_user_liked_tracks(int(user["id"]))
    return {"tracks": await catalog_playback_tracks(add_stream_links(tracks, user, response), user)}

@app.get("/api/stats")
async def api_get_stats(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    stats = await get_user_stats(int(user["id"]))
    return stats

@app.post("/api/settings")
async def api_update_settings(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    data = await request.json()
    active_theme = data.get("active_theme")
    loop_playlist = data.get("loop_playlist")
    play_next_collection = data.get("play_next_collection")
    if any(value is not None and not isinstance(value, bool) for value in (loop_playlist, play_next_collection)):
        raise HTTPException(422, "Настройки воспроизведения должны быть логическими значениями.")
    try:
        await update_user_settings(int(user["id"]), active_theme, loop_playlist, play_next_collection)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}

@app.post("/api/themes/buy")
async def api_buy_theme(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    data = await request.json()
    theme_name = data.get("theme_name")
    
    result = await buy_theme(int(user["id"]), theme_name)
    return result

# ==========================================
# АДМИН-ПАНЕЛЬ (API)
# ==========================================
@app.get("/api/admin/pending")
async def api_admin_pending(request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: return {"error": "Нет прав"}
    
    tracks = await get_pending_tracks(limit=20)
    return {"tracks": tracks}

@app.post("/api/admin/approve/{track_id}")
async def api_admin_approve(track_id: int, request: Request, rare_upload: bool = Body(False, embed=True)):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: return {"error": "Нет прав"}
    
    user = await get_user(tg_id)
    try:
        published = await update_track_status(track_id, "approved", int(user["id"]), rare_upload=rare_upload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if published is None:
        raise HTTPException(409, "Трек уже обработан или недоступен.")
    return {"ok": True, "msg": "Трек одобрен"}

@app.post("/api/admin/reject/{track_id}")
async def api_admin_reject(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: return {"error": "Нет прав"}
    
    await delete_track(track_id)
    return {"ok": True, "msg": "Трек отклонен и удален"}


@app.get("/api/admin/stats")
async def api_admin_stats(request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: return {"error": "Нет прав"}
    
    stats = await get_admin_stats()
    return {**stats, **await operations.daily_active()}


@app.post("/api/presence", status_code=204)
async def api_presence(user: dict = Depends(current_user)):
    await operations.mark_activity(user["telegram_id"], visible=True)


async def require_admin(request: Request):
    if not ADMIN_ID or await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(403, "Нет прав")


async def require_tide_admin(request: Request):
    if not beta.enabled():
        raise HTTPException(404)
    await require_admin(request)


tide_demand_api.install(app, current_user=current_user, require_tide_admin=require_tide_admin,
                        verify_external=external_playback_recording, check_local=blocked_library_audio)


@app.get("/api/admin/touch-diagnostics", dependencies=[Depends(require_tide_admin)], include_in_schema=False)
async def touch_diagnostics_module(build: str | None = None):
    if build is not None and build != touch_diagnostics.BUILD:
        raise HTTPException(409, "Версия диагностики обновилась. Откройте приложение заново.")
    return FileResponse(Path(__file__).with_name("frontend") / "touch-diagnostics.js",
                        media_type="text/javascript", headers={"Cache-Control": "private, no-store",
                                                                 "X-FreeDom-Build": touch_diagnostics.BUILD})


@app.post("/api/admin/touch-diagnostics", dependencies=[Depends(require_tide_admin)], include_in_schema=False)
async def submit_touch_diagnostics(request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Ожидается отчёт диагностики.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > touch_diagnostics.MAX_BYTES:
            raise HTTPException(413, "Отчёт слишком большой.")
        raw.extend(chunk)
    try:
        report = touch_diagnostics.decode(raw)
    except touch_diagnostics.InvalidReport:
        raise HTTPException(400, "Отчёт диагностики не принят. Откройте свежую сборку.") from None
    try:
        report_id = await asyncio.to_thread(touch_diagnostics.save, report)
    except touch_diagnostics.TooSoon:
        raise HTTPException(429, "Подождите несколько секунд и повторите отправку.") from None
    except OSError:
        raise HTTPException(503, "Не удалось сохранить отчёт. Повторите позже.") from None
    return {"report_id": report_id}


class LyricsRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    artist: str = Field(min_length=1, max_length=300)
    yandex_id: str = Field(default="", max_length=40)
    duration: float = Field(default=0, ge=0, le=86400)
    isrc: str = Field(default="", max_length=32)
    album: str = Field(default="", max_length=300)


@app.post("/api/tide/lyrics", dependencies=[Depends(current_user)], include_in_schema=False)
async def tide_lyrics(query: LyricsRequest):
    # The app-level gate still enforces the deployment access policy.
    if not beta.enabled():
        raise HTTPException(404)
    from backend import tide_lyrics as lyrics
    no_store = {"Cache-Control": "private, no-store"}
    try:
        data = await lyrics.service.lookup(lyrics.Query(**query.model_dump()))
    except lyrics.LyricsBusy:
        raise HTTPException(503, "Lyrics service is busy", headers={**no_store, "Retry-After": "2"}) from None
    except TimeoutError:
        raise HTTPException(504, "Lyrics request timed out", headers=no_store) from None
    except Exception as exc:
        # Keep provider URLs, response content and credentials out of errors/logs.
        logging.getLogger(__name__).warning("Lyrics provider unavailable: %s", type(exc).__name__)
        raise HTTPException(502, "Lyrics temporarily unavailable", headers=no_store) from None
    return JSONResponse(data, headers=no_store)


@app.get("/api/admin/tide", dependencies=[Depends(require_tide_admin)])
@app.get("/api/tide", dependencies=[Depends(current_user)])
async def tide_live(build: str | None = None):
    # The HTML and mounted module must belong to the same release. The legacy
    # unversioned route remains available to authenticated clients.
    revision = touch_diagnostics.BUILD
    if build is not None and build != revision:
        raise HTTPException(409, "Версия приложения обновилась. Откройте его заново.",
                            headers={"Cache-Control": "private, no-store"})
    return FileResponse(Path(__file__).with_name("frontend") / "tide-live.js",
                        media_type="text/javascript", headers={"Cache-Control": "private, no-store",
                                                                 "X-FreeDom-Build": revision})


class TideListen(WaveListen):
    started_ms: int | None = Field(default=None, gt=0, le=9_999_999_999_999)


def _tide_history_start_ns(now_ns: int, started_ms: int | None) -> int:
    # Only use a plausible client timestamp for history ordering. No Wave,
    # points or auth path trusts this value.
    if started_ms is not None and abs(now_ns - started_ms * 1_000_000) <= 60_000_000_000:
        return started_ms * 1_000_000
    return now_ns


@app.post("/api/tide/listened")
async def tide_listened(payload: TideListen, response: Response, user: dict = Depends(current_user)):
    # Short starts belong to Tide history, not Wave taste or economy qualification.
    from backend.database import get_db
    response.headers["Cache-Control"] = "private, no-store"
    started_ns = _tide_history_start_ns(time.time_ns(), payload.started_ms)
    if bool(payload.ticket) == bool(payload.track_id):
        raise HTTPException(422, "Укажите одну запись.")
    if payload.ticket:
        track = await external_playback_recording(payload, user, response)
        kind, key = "external", external_playback.recording_key(track)
    else:
        await require_stream_subscription(user["id"])
        track = await get_track_by_id(payload.track_id, approved_only=True)
        if not track:
            raise HTTPException(404, "Трек недоступен.")
        kind, key = "local", str(payload.track_id)
    async with get_db() as db:
        await db.execute(
            "INSERT INTO tide_playback_starts(user_id, kind, recording_key, started_ns) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, kind, recording_key) DO UPDATE "
            "SET started_ns = MAX(tide_playback_starts.started_ns, excluded.started_ns)",
            (user["id"], kind, key, started_ns),
        )
        await db.commit()
    if payload.attempt_id:
        await tide_demand_api.write_event(user["id"], payload.attempt_id, "play", track, local=kind == "local")
    return {"ok": True}


@app.get("/api/admin/tide/recent", dependencies=[Depends(require_tide_admin)])
@app.get("/api/tide/recent", dependencies=[Depends(current_user)])
async def tide_recent(response: Response, user: dict = Depends(current_user)):
    from backend.database import get_db
    response.headers["Cache-Control"] = "private, no-store"
    async with get_db(read_only=True) as conn:
        async with conn.execute("""
            WITH candidates AS (
                SELECT CAST(track_id AS TEXT) AS k, last_listened_at * 1000000000 AS stamp
                  FROM track_listen_history WHERE user_id = :user_id
                UNION ALL
                SELECT recording_key, started_ns
                  FROM tide_playback_starts WHERE user_id = :user_id AND kind = 'local'
            ), events AS (
                SELECT k, MAX(stamp) AS stamp
                  FROM candidates GROUP BY k
            )
            SELECT t.id, t.title, t.artist, t.duration, t.quality_status, t.source, t.media_revision,
                   t.file_path, events.stamp AS last_listened_at
              FROM events JOIN tracks t ON t.id=CAST(events.k AS INTEGER)
             WHERE t.status='approved'
             ORDER BY events.stamp DESC, t.id DESC LIMIT 30
        """, {"user_id": user["id"]}) as cursor:
            local = [dict(row) for row in await cursor.fetchall()]
        async with conn.execute("""
            WITH candidates AS (
                SELECT recording_key AS k, last_listened_at * 1000000000 AS stamp
                  FROM external_track_listen_history WHERE user_id = :user_id
                UNION ALL
                SELECT recording_key, started_ns
                  FROM tide_playback_starts WHERE user_id = :user_id AND kind = 'external'
            ), events AS (
                SELECT k, MAX(stamp) AS stamp
                  FROM candidates GROUP BY k
            )
            SELECT events.k AS recording_key, p.recording, events.stamp AS last_listened_at
              FROM events JOIN external_playback p ON p.id=events.k
             WHERE p.recording IS NOT NULL
             ORDER BY events.stamp DESC, events.k LIMIT 30
        """, {"user_id": user["id"]}) as cursor:
            external = await cursor.fetchall()
    for row in local:
        path = row.pop("file_path")
        row["has_file"] = bool(path and Path(path).is_file())
        row["quality"] = row["quality_status"] if row["quality_status"] not in (None, "none") else "Verified"
    items = await catalog_playback_tracks(add_stream_links(local, user, response), user)
    ordered = [(row["last_listened_at"], item) for row, item in zip(local, items)]
    recordings = []
    times = []
    for row in external:
        try:
            track = json.loads(row["recording"])
            if (not isinstance(track, dict) or track.get("provider") not in external_playback.CATALOG_PROVIDERS
                    or not track.get("artist") or not track.get("title") or not track.get("source_id")
                    or external_playback.recording_key(track) != row["recording_key"]):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        recordings.append(track)
        times.append(row["last_listened_at"])
    resolved = await external_playback_items(recordings, user)
    await tide_bind_recordings(resolved)
    ordered.extend(zip(times, resolved))
    unique = {}
    for _, item in sorted(ordered, key=lambda pair: pair[0], reverse=True):
        item.pop("file_path", None)
        if item.get("playback_ticket") or (item.get("has_file") and item.get("stream_url")):
            local_id = item.get("local_track_id") or item.get("saved_track_id") or (
                item.get("id") if not item.get("provider") else None)
            identity = ("local", local_id) if local_id else ("external", item.get("playback_id"))
            unique.setdefault(identity, item)
    return {"tracks": list(unique.values())[:30]}


async def tide_bind_recordings(items):
    ids = {x["yandex_track_id"] for x in items if x.get("yandex_track_id") and x.get("playback_ticket")}
    if not ids:
        return
    matches = await get_catalog_local_recording_matches(ids, check_files=True)
    for item in items:
        match = matches.get(item.get("yandex_track_id"))
        if match:
            item["local_track_id"], item["local_playable"] = match


@app.get("/api/admin/tide/terms", dependencies=[Depends(require_tide_admin)])
@app.get("/api/tide/terms", dependencies=[Depends(current_user)])
async def tide_search_terms():
    from backend.database import get_db
    async with get_db(read_only=True) as db:
        async with db.execute("""SELECT title, artist FROM tracks WHERE status='approved'
                                 ORDER BY id DESC LIMIT 1200""") as rows:
            terms = dict.fromkeys(term.split(' (')[0][:75] for row in await rows.fetchall()
                                  for term in (row["title"], row["artist"]) if term)
    return {"terms": list(terms)}


@app.get("/api/admin/tide/related", dependencies=[Depends(require_tide_admin)])
@app.get("/api/tide/related", dependencies=[Depends(current_user)])
async def tide_related(artist: str = Query(min_length=1, max_length=160),
                       artist_id: str = Query("", max_length=32)):
    if not external_catalog.enabled():
        return {"artists": []}
    try:
        return {"artists": await external_catalog.related_artists(artist_id, artist)}
    except Exception:
        return {"artists": []}


class TideAlbum(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    source: Literal["vk", "yandex", "yandex_live"]
    artist: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=400)
    external: bool = False
    liked: bool


@app.get("/api/admin/tide/albums", dependencies=[Depends(require_tide_admin)])
@app.get("/api/tide/albums", dependencies=[Depends(current_user)])
async def tide_albums(response: Response, user: dict = Depends(current_user)):
    from backend.tide_albums import favorites
    response.headers["Cache-Control"] = "private, no-store"
    return {"albums": await favorites(user["id"])}


@app.put("/api/admin/tide/albums", dependencies=[Depends(require_tide_admin)])
@app.put("/api/tide/albums", dependencies=[Depends(current_user)])
async def tide_save_album(body: TideAlbum, user: dict = Depends(current_user)):
    from backend.tide_albums import favorites
    return {"albums": await favorites(user["id"], body)}


class TideContribution(BaseModel):
    stars: int = Field(strict=True, ge=1, le=2147483647)


@app.post("/api/admin/tide/support", dependencies=[Depends(require_tide_admin)])
async def tide_contribution(body: TideContribution, response: Response):
    from backend import tide_support
    response.headers["Cache-Control"] = "private, no-store"
    try:
        link = await bot.create_invoice_link(
            title="Поддержать FreeDom Music",
            description="Добровольная разовая поддержка проекта без подписки и бонусов.",
            payload=tide_support.invoice(ADMIN_ID, body.stars), currency="XTR",
            prices=[LabeledPrice(label="Поддержка проекта", amount=body.stars)],
        )
    except Exception as exc:
        raise HTTPException(502, "Telegram не создал счёт. Проверьте сумму и попробуйте ещё раз.") from exc
    return {"link": link}


class AlbumSoundCloudLink(BaseModel):
    page: str = Field(max_length=250)
    confirmed_uncensored: bool = False


@app.post("/api/admin/albums/{album_id}/soundcloud", dependencies=[Depends(require_admin)])
async def start_album_soundcloud(album_id: str, body: AlbumSoundCloudLink):
    from backend import album_soundcloud

    if not beta.enabled() or not external_catalog.enabled() or not playback_memory.enabled():
        raise HTTPException(404, "Привязка альбомов недоступна.")
    source = album_soundcloud.source_page(body.page)
    if not re.fullmatch(r"[0-9]{1,20}", album_id) or not source:
        raise HTTPException(422, "Вставьте прямую ссылку на публичный альбом Hitmo или альбом/плейлист SoundCloud.")
    provider, page = source
    if provider == "hitmo" and not body.confirmed_uncensored:
        raise HTTPException(422, "Подтвердите, что прослушали версии на Hitmo и они без запиков.")
    if album_soundcloud.task and not album_soundcloud.task.done():
        if (album_soundcloud.job["album_id"], album_soundcloud.job["page"]) == (album_id, page):
            return album_soundcloud.job
        raise HTTPException(409, "Дождитесь окончания обработки текущего альбома.")
    status = dict(album_id=album_id, page=page, provider=provider, state="running", total=0, matched=0, unmatched=0)
    album_soundcloud.job = status
    album_soundcloud.task = asyncio.create_task(album_soundcloud.match_album(album_id, page, status))
    return status


@app.get("/api/admin/albums/{album_id}/soundcloud", dependencies=[Depends(require_admin)])
async def album_soundcloud_status(album_id: str, response: Response):
    from backend import album_soundcloud

    if not beta.enabled():
        raise HTTPException(404)
    response.headers["Cache-Control"] = "private, no-store"
    status = album_soundcloud.job
    return status if status.get("album_id") == album_id else await album_soundcloud.saved_status(album_id)


async def require_playback_lab(request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    telegram_id = await get_tg_user_id(request) if request.headers.get(
        "Authorization", "").startswith("TWA ") else None
    if not playback_lab.enabled(beta.enabled(), telegram_id, ADMIN_ID):
        raise HTTPException(404, "Лаборатория недоступна.")
    return telegram_id


@app.get("/assets/playback-lab.js", include_in_schema=False)
async def playback_lab_script():
    return FileResponse(Path(__file__).parent / "frontend" / "playback-lab.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/assets/playback-preparation.js", include_in_schema=False)
async def playback_preparation_script():
    return FileResponse(Path(__file__).parent / "frontend" / "playback-preparation.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/assets/hls-1.7.5.min.js", include_in_schema=False)
async def playback_hls_script():
    if not beta.enabled():
        raise HTTPException(404)
    return FileResponse(Path(__file__).parent / "frontend" / "vendor" / "hls-1.7.5.min.js",
                        media_type="text/javascript", headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/playback-{component}.js", include_in_schema=False)
async def playback_component_script(component: Literal["card-preparation", "audio-buffer", "wave-preparation"]):
    return FileResponse(Path(__file__).parent / "frontend" / f"playback-{component}.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/api/admin/playback-lab")
async def api_playback_lab(response: Response, access: int = Depends(require_playback_lab)):
    return {"tracks": playback_lab.TRACKS, "blocked": [2]}


@app.get("/api/admin/playback-lab/cards/{slot}")
async def api_playback_lab_cards(slot: int, response: Response, request: Request,
                                 access: int = Depends(require_playback_lab),
                                 provider: Literal["bound", "local", "yandex", "soundcloud", "hitmo"] = "local"):
    if not 0 <= slot < len(playback_lab.TRACKS) or slot == 2:
        raise HTTPException(404, "Запись исключена из эксперимента.")
    title, artists = playback_lab.TRACKS[slot]
    user = await current_user(request)
    source_id, _ = playback_lab.RECORDINGS[slot]
    if provider in ("bound", "local"):
        local_id = (await get_catalog_local_recording_ids([source_id])).get(source_id)
        track = await get_track_by_id(local_id, approved_only=True) if local_id else None
        rows = [track] if track and playback_lab.eligible(track, slot) else []
        if not rows and provider == "local":
            rows = await search_tracks(title, limit=100)
        bindings = await get_local_yandex_recording_ids(row["id"] for row in rows)
        cards = await catalog_playback_tracks(
            [row for row in rows if playback_lab.eligible(row, slot)
             and str(bindings.get(row["id"], source_id)) == source_id], user)
    else:
        if not beta.search_enabled() or not external_catalog.enabled():
            return {"cards": [], "reason": "Внешний каталог или воспроизведение отключены."}
        if provider == "yandex":
            try:
                row = await external_catalog.track_by_id(source_id)
            except Exception as exc:
                raise HTTPException(503, "Ошибка получения карточки Яндекс Музыки.") from exc
            rows = [row] if row else []
            cards = await external_playback_items(rows, user)
        else:
            result = await api_external_search(response, f"{artists[0]} {title}", provider, 0, user)
            rows = cards = result["items"]
    reason = "Метаданные или версия записи не совпали." if rows else "Запись не найдена."
    output = []
    for card in cards:
        if not playback_lab.eligible(card, slot):
            continue
        if not card.get("playback_ticket") and (provider not in ("bound", "local") or not card.get("id")
                                               or card.get("imported_card") or card.get("legacy_source")):
            reason = "Нет доступа к воспроизведению карточки."
            continue
        output.append({key: card.get(key) for key in
                       ("id", "artist", "title", "duration", "provider", "source_id", "playback_ticket")})
    return {"cards": output, "reason": None if output else reason}


class PlaybackLabResolve(BaseModel):
    slot: int = Field(ge=0, lt=len(playback_lab.TRACKS))
    track_id: int | None = Field(default=None, gt=0)
    ticket: str | None = Field(default=None, max_length=8192)
    retry: str | None = Field(default=None, max_length=1024)
    refresh: bool = False
    native_hls: bool = False
    vps: bool = False


_lab_file_connections = asyncio.Semaphore(2)


class PlaybackLabFile(FileResponse):
    async def __call__(self, scope, receive, send):
        if _lab_file_connections.locked():
            return await Response(status_code=429)(scope, receive, send)
        async with _lab_file_connections:
            async with asyncio.timeout(90):
                await super().__call__(scope, receive, send)


@app.get("/api/stream/{track_id}/lab", include_in_schema=False)
async def api_playback_lab_file(track_id: int, request: Request):
    if not playback_lab.enabled(beta.enabled(), ADMIN_ID, ADMIN_ID) or not playback_lab.vps_allowed(track_id):
        raise HTTPException(404, "Файл недоступен.")
    denial = await check_signed_stream_access(track_id, request, scope="playback-lab:")
    if denial is not None:
        return denial
    track = await get_track_by_id(track_id, approved_only=True)
    if not track or not track["file_path"] or not Path(track["file_path"]).is_file():
        raise HTTPException(404, "Файл недоступен.")
    return PlaybackLabFile(track["file_path"], media_type="audio/mpeg",
                           headers={"Cache-Control": "private, no-store"})


@app.post("/api/admin/playback-lab/resolve")
async def api_playback_lab_resolve(body: PlaybackLabResolve, request: Request, response: Response,
                                   access: int = Depends(require_playback_lab)):
    user = await current_user(request)
    if body.slot == 2 or bool(body.ticket) == bool(body.track_id):
        raise HTTPException(400, "Выберите допустимую карточку.")
    await require_stream_subscription(user["id"])
    if not await beta.stream_admitted(user["id"]):
        raise HTTPException(403, "Воспроизведение недоступно.")
    stages = []
    token = playback_diag.stages.set(stages)
    started = time.perf_counter()
    try:
        if body.ticket:
            if body.vps:
                return {"status": "vps_not_allowed"}
            args = ExternalPlaybackRequest(ticket=body.ticket, retry=body.retry, refresh=body.refresh,
                                           native_hls=body.native_hls)
            track = await external_playback_recording(args, user, response, admitted=True)
            if not playback_lab.eligible(track, body.slot):
                raise HTTPException(403, "Карточка не входит в эту серию.")
            result = await api_external_playback(args, response, user, request)
            data = {key: result[key] for key in ("status", "url", "duration", "provider",
                                                "format", "retry", "can_refresh") if key in result}
            data["route"] = "vps_cache" if result.get("provider") == "audio_cache" else "direct"
        else:
            track = await get_track_by_id(body.track_id, approved_only=True)
            if not track or not playback_lab.eligible(track, body.slot):
                raise HTTPException(403, "Карточка не входит в эту серию.")
            if body.vps and not playback_lab.vps_allowed(body.track_id):
                return {"status": "vps_not_allowed"}
            result = await lookup_stream_url(body.track_id, user, prepare=body.vps)
            url = result.get("url")
            # A local signed URL may only be issued for an existing file in VPS mode.
            local = bool(url and url.startswith(f"/api/stream/{body.track_id}?"))
            if body.vps and local:
                expires = int(time.time()) + 120
                signature = stream_signature(body.track_id, user["id"], expires, scope="playback-lab:")
                url = f"/api/stream/{body.track_id}/lab?user_id={user['id']}&expires={expires}&sig={signature}"
            data = {"status": "ready" if url and (local or not body.vps) else "unavailable",
                    "url": url, "duration": track["duration"], "route": "vps_file" if local else "direct",
                    "provider": "local" if local else "legacy", "format": "mp3"}
        metrics = {}
        for stage, value, *_ in stages:
            if stage in {"yandex_rate_wait", "yandex_lock_wait", "yandex_network"} and isinstance(value, int):
                metrics[stage] = metrics.get(stage, 0) + value
        memory = [event[1] for event in stages if event[0] == "playback_memory"]
        delivery = next((event[1] for event in reversed(stages) if event[0] == "delivery"), None)
        data.update(server_ms=round((time.perf_counter() - started) * 1000), timing=metrics,
                    memory=True if "known" in memory or "url_reissued" in memory else False if "unknown" in memory else None,
                    cache=delivery if delivery in {"cached_url", "resolved_url", "audio_cache", "local_file"} else None)
        return data
    finally:
        playback_diag.stages.reset(token)


@app.post("/api/playback/diagnostics", status_code=204)
async def api_submit_playback_diagnostics(request: Request):
    if not request.headers.get("Authorization", "").startswith("TWA ") or not get_tg_user(request):
        raise HTTPException(401, "Откройте Mini App в Telegram.")
    if not playback_diag.client_reports.admit():
        playback_monitor.monitor.rate_limited += 1
        raise HTTPException(429, "Лимит диагностических отчётов.")
    data = bytearray()
    try:
        async with asyncio.timeout(3):
            async for chunk in request.stream():
                if len(data) + len(chunk) > playback_diag.MAX_BODY:
                    raise HTTPException(413, "Отчёт слишком большой.")
                data.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "Истекло время приёма отчёта.") from None
    try:
        row = json.loads(data)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Некорректный отчёт.") from None
    if not playback_diag.valid_client(row):
        raise HTTPException(400, "Некорректный отчёт.")
    # Checkpoints persist even if the WebView closes before sending the outcome. They are
    # not finished attempts in the existing in-memory timings.
    if beta.enabled() and row["action"] != "buffer":
        requests = [item for item in playback_diag.server_reports.recent() if item["run"] == row["id"]]
        try:
            await playback_journal.record(row, requests)
        except Exception:
            logger.warning("Playback journal write failed", exc_info=True)
            raise HTTPException(503, "Журнал временно недоступен.") from None
    if row["outcome"] != "loading":
        # Persistent catalog labels need not enter the RAM reports.
        safe_row = {key: value for key, value in row.items()
                    if key not in {"artist", "title", "screen", "recording_key"}}
        playback_diag.client_reports.add(safe_row)
        playback_monitor.monitor.add(safe_row)
    # Best-effort aggregate. The already validated attempt is globally unique; no
    # raw Telegram identifier or extra account lookup is needed for error totals.
    if beta.enabled() and row["action"] != "buffer":
        tide_demand_api.observe_failure(row)
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


@app.get("/api/admin/playback-journal", dependencies=[Depends(require_tide_admin)])
async def api_playback_journal(response: Response, period: str = "300", day: str | None = None,
                               screen: str | None = None, source: str | None = None,
                               track: str = Query("", max_length=160), group: str | None = None,
                               offset: int = Query(0, ge=0, le=5000)):
    from datetime import date, datetime, timedelta

    response.headers["Cache-Control"] = "private, no-store"
    now = int(time.time())
    if period == "preview":
        lo, hi, next_at = playback_journal.preview_window(now)
        return {**await playback_journal.daily(lo, hi), "next_at": next_at, "timezone": "Europe/Moscow"}
    if ((screen and screen not in playback_journal.SCREENS) or
        (source and source not in playback_journal.SOURCES) or
        (group and group not in playback_journal._GROUPS)):
        raise HTTPException(422, "Неизвестный фильтр.")
    if period in {"300", "900", "3600", "86400"}:
        lo, hi = now - int(period), now + 1
    elif period in {"today", "day"}:
        try:
            if period == "day" and (not day or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)):
                raise ValueError
            local_day = date.fromisoformat(day) if period == "day" else datetime.fromtimestamp(now, playback_journal.MOSCOW).date()
            start = datetime.combine(local_day, datetime.min.time(), playback_journal.MOSCOW)
            lo, hi = int(start.timestamp()), int((start + timedelta(days=1)).timestamp())
        except (ValueError, OverflowError, OSError):
            raise HTTPException(422, "Некорректная дата.") from None
    else:
        raise HTTPException(422, "Неизвестный период.")
    return {**await playback_journal.query(lo, hi, screen=screen, source=source,
                                            track=track.strip(), group=group, offset=offset, now=now),
            "timezone": "Europe/Moscow"}


@app.get("/api/admin/playback-diagnostics", dependencies=[Depends(require_admin)])
async def api_read_playback_diagnostics(response: Response, run: str | None = None,
                                       limit: int = Query(20, ge=1, le=50)):
    if run is not None and not playback_diag.RUN_ID.fullmatch(run):
        raise HTTPException(400, "Некорректный идентификатор запуска.")
    response.headers["Cache-Control"] = "private, no-store"
    return playback_diag.snapshot(run, limit)


@app.get("/api/admin/playback-diagnostics/visible-preparation", dependencies=[Depends(require_admin)])
async def api_visible_preparation_diagnostics(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return visible_preparation.snapshot()


@app.get("/api/admin/playback-speed", dependencies=[Depends(require_admin)])
async def api_playback_speed(response: Response, period: int = 900):
    if period not in playback_monitor.PERIODS:
        raise HTTPException(422, "Недопустимый период.")
    response.headers["Cache-Control"] = "private, no-store"
    sample = playback_monitor.monitor.capture(period)
    report = await asyncio.to_thread(playback_monitor.PlaybackMonitor.aggregate, sample)
    cache = audio_cache.configured() if beta.enabled() else None
    preparation = visible_preparation.snapshot()
    report["preparation"] = {
        "visible": preparation, "queue": dict(playback_monitor.queue_preparations),
        "background": external_playback.preparation_load(),
        "resolution_queue": external_playback.resolution_load(),
        "admission": await asyncio.to_thread(playback_admission.snapshot),
    }
    report["preparation"]["active_streams"] = external_playback.active_stream_count()
    report["preparation"]["source_counts"] = await playback_memory.source_counts() if beta.enabled() else None
    report["audio_cache"] = await asyncio.to_thread(cache.snapshot) if cache else {"enabled": False}
    if not cache:
        storage = Path(__file__).resolve().parent
        try:
            report["audio_cache"]["free_bytes"] = (await asyncio.to_thread(disk_usage, storage)).free
        except OSError:
            pass
    # Local list playback uses an existing signed URL without a new lookup.
    ids = {item["track_id"] for item in report["slow"] if item["recording"] is None and item["track_id"] is not None}
    names = {}
    if ids:
        from backend.database import get_db

        placeholders = ", ".join("?" for _ in ids)
        async with get_db() as conn, conn.execute(
            f"SELECT id, title, artist FROM tracks WHERE status = 'approved' AND id IN ({placeholders})",
            tuple(ids),
        ) as results:
            names = {row["id"]: playback_monitor.public_recording(dict(row)) for row in await results.fetchall()}
    for item in report["slow"]:
        track_id = item.pop("track_id")
        if item["recording"] is None:
            item["recording"] = names.get(track_id)
    playback_monitor.add_resource_alerts(report)
    return report


@app.get("/api/admin/soundcloud-auth", dependencies=[Depends(require_admin)])
async def api_soundcloud_auth(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return await asyncio.to_thread(soundcloud_cookie_status, os.getenv("SOUNDCLOUD_COOKIES", "").strip())


class BetaHelpAward(BaseModel):
    telegram_id: int = Field(gt=0, le=2**63 - 1)
    task: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9/_-]{0,119}$")
    kind: Literal["bug", "suggestion"]
    evidence: str = Field(min_length=10, max_length=4000)


@app.post("/api/admin/economy/weekly-playlist/{playlist_id}", dependencies=[Depends(require_admin)])
async def api_award_weekly_playlist(playlist_id: int):
    try:
        return {"paid": await economy.weekly_playlist(playlist_id, ADMIN_ID)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/admin/economy/beta-help", dependencies=[Depends(require_admin)])
async def api_award_beta_help(body: BetaHelpAward):
    evidence = body.evidence.strip()
    if len(evidence) < 10:
        raise HTTPException(400, "Укажите шаги воспроизведения или результат реализации.")
    try:
        return {"paid": await economy.beta_help(body.telegram_id, body.task.lower(), body.kind, evidence, ADMIN_ID)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class ExternalPlaybackChoice(BaseModel):
    provider: Literal["soundcloud", "hitmo"]
    url: str = Field(min_length=8, max_length=500)
    duration: int | None = Field(default=None, gt=0, le=86400)


class SourceExclusion(BaseModel):
    excluded: bool
    page: str | None = Field(default=None, max_length=500)


class SourceReview(BaseModel):
    ticket: str = Field(min_length=30, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    verdict: Literal["quality_good", "no_bleeps", "has_bleeps", "review"]


@app.get("/api/admin/playback-source-exclusions", dependencies=[Depends(require_admin)])
async def api_list_playback_exclusions(response: Response):
    if not beta.enabled():
        raise HTTPException(404)
    response.headers["Cache-Control"] = "private, no-store"
    async with external_playback.db.get_db(read_only=True) as conn, conn.execute(
        """SELECT e.provider, e.source_id, e.updated_at, r.recording AS recording_json
           FROM playback_source_exclusions e LEFT JOIN source_moderation_labels r
           USING(provider, source_id) WHERE e.excluded=1 ORDER BY e.updated_at DESC, e.provider, e.source_id"""
    ) as cursor:
        return {"items": [source_moderation.exclusion_label(dict(row)) for row in await cursor.fetchall()]}


@app.put("/api/admin/playback-source-exclusions/{provider}/{source_id}", dependencies=[Depends(require_admin)])
async def api_set_playback_exclusion(provider: str, source_id: str, body: SourceExclusion):
    if not await playback_source_policy.set_excluded(provider, source_id, body.excluded, body.page):
        raise HTTPException(422, "Недопустимый источник.")
    return {"ok": True}


@app.post("/api/playback/source-review")
async def api_review_playback_source(body: SourceReview, response: Response,
                                     user: dict = Depends(require_source_reviewer)):
    response.headers["Cache-Control"] = "private, no-store"
    await require_stream_subscription(user["id"])
    try:
        await source_moderation.record(user["id"], body.ticket, body.verdict)
    except source_moderation.StaleReview:
        raise HTTPException(409, "Версия устарела или исключена. Откройте запись заново.") from None
    return {"ok": True}


@app.get("/api/admin/external-playback", dependencies=[Depends(require_admin)])
async def api_pending_external_playback(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": await external_playback.pending()}


@app.put("/api/admin/external-playback/{track_id}", dependencies=[Depends(require_admin)])
async def api_approve_external_playback(track_id: str, body: ExternalPlaybackChoice):
    if not beta.enabled() or not await external_playback.approve(track_id, body.provider, body.url, body.duration):
        raise HTTPException(422, "Не удалось подтвердить точную полную запись по этой ссылке.")
    return {"ok": True}


@app.get("/api/admin/online", dependencies=[Depends(require_admin)])
async def api_admin_online(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return {"online": await operations.online_count()}


@app.get("/api/admin/proxies", dependencies=[Depends(require_admin)])
async def api_admin_proxies():
    return {"proxies": await operations.proxy_statuses()}


@app.put("/api/admin/proxies/{key}", dependencies=[Depends(require_admin)])
async def api_proxy_deadline(key: str, renewal_at: int | None = Body(..., embed=True)):
    if renewal_at is not None and not 0 < renewal_at <= 253402300799:
        raise HTTPException(422, "Некорректный срок обновления.")
    if key not in operations.configured_proxies():
        raise HTTPException(404, "Прокси не найден.")
    await operations.set_deadline(key, renewal_at)
    return {"ok": True}


@app.get("/api/admin/server-health")
async def api_admin_server_health(request: Request, response: Response):
    if not ADMIN_ID or await get_tg_user_id(request) != ADMIN_ID:
        raise HTTPException(403, "Нет прав", headers={"Cache-Control": "private, no-store"})
    response.headers["Cache-Control"] = "private, no-store"
    storage = Path(__file__).resolve().parent
    uploads = storage / "uploads"
    resources = await asyncio.to_thread(server_health.snapshot, uploads if uploads.is_dir() else storage)
    resources["api"] = server_health.api_snapshot()
    cache = audio_cache.configured() if beta.enabled() else None
    resources["audio_cache"] = await asyncio.to_thread(cache.snapshot) if cache else {"enabled": False}
    if beta.enabled():
        try:
            resources["import_queue"], resources["import_queue_health"] = await asyncio.wait_for(
                asyncio.gather(mini_playlist_import.queue_counts(detailed=True), beta_import.queue_health()), 1.5,
            )
        except Exception as exc:
            logger.warning("Не удалось прочитать очередь для мониторинга: %s", type(exc).__name__)
            resources["import_queue"] = None
            resources["import_queue_health"] = None
    return resources


# ==========================================
# АДМИН-ПАНЕЛЬ: ПРЕВЬЮ, ПОЛНЫЙ ТРЕК И SOUNDCLOUD
# ==========================================

@app.get("/api/admin/preview/{track_id}")
async def api_admin_preview(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: raise HTTPException(403, "Нет прав")
    
    track = await get_track_by_id(track_id)
    if not track or not track["file_path"]: raise HTTPException(404, "Файл не найден")
    if external_playback.rollout.blocked_yandex_file(track):
        raise HTTPException(404, "Аудио временно недоступно.")
    
    file_path = Path(track["file_path"])
    if not file_path.exists(): raise HTTPException(404, "Файл физически отсутствует")
    
    duration = track["duration"]
    if duration < 30:
        return FileResponse(file_path, media_type="audio/mpeg")
        
    preview_path = file_path.with_name(f"preview_{file_path.name}")
    if preview_path.exists():
        return FileResponse(preview_path, media_type="audio/mpeg")
        
    # Генерируем превью на лету
    mid_start, mid_end, end_start = (duration // 2) - 5, (duration // 2) + 5, duration - 10
    cmd = [
        str(FFMPEG_PATH), "-y", "-i", str(file_path),
        "-filter_complex",
        f"[0:a]atrim=start=0:end=10,asetpts=PTS-STARTPTS[a1]; [0:a]atrim=start={mid_start}:end={mid_end},asetpts=PTS-STARTPTS[a2]; [0:a]atrim=start={end_start}:end={duration},asetpts=PTS-STARTPTS[a3]; [a1][a2][a3]concat=n=3:v=0:a=1[outa]",
        "-map", "[outa]", "-c:a", "libmp3lame", str(preview_path)
    ]
    
    try:
        await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
        if preview_path.exists():
            return FileResponse(preview_path, media_type="audio/mpeg")
        return FileResponse(file_path, media_type="audio/mpeg")
    except Exception:
        return FileResponse(file_path, media_type="audio/mpeg")

@app.get("/api/admin/full/{track_id}")
async def api_admin_full(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: raise HTTPException(403, "Нет прав")
    
    track = await get_track_by_id(track_id)
    if not track or not track["file_path"]: raise HTTPException(404, "Файл не найден")
    if external_playback.rollout.blocked_yandex_file(track):
        raise HTTPException(404, "Аудио временно недоступно.")
    
    file_path = Path(track["file_path"])
    if not file_path.exists(): raise HTTPException(404, "Файл отсутствует")
    return FileResponse(file_path, media_type="audio/mpeg")

@app.post("/api/admin/soundcloud/{track_id}")
async def api_admin_soundcloud(track_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if tg_id != ADMIN_ID: return {"error": "Нет прав"}
    
    track = await get_track_by_id(track_id)
    if not track: return {"error": "Трек не найден"}
    
    query = f"{track['artist']} - {track['title']}"
    link = await asyncio.to_thread(find_soundcloud_link, query)
    
    if link:
        return {"ok": True, "link": link}
    return {"error": "Не удалось найти трек на SoundCloud"}

@app.post("/api/offline/liked")
async def api_create_offline_liked(request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных от Telegram"}
    if not beta.offline_allowed(tg_id):
        return {"error": "Офлайн-темы временно отключены на время беты", "code": "offline_beta_disabled"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    if not is_premium_active(user):
        return {"error": "Оффлайн-плейлисты доступны только с Premium!"}

    playlist_id = await sync_liked_playlist(int(user["id"]))

    # Отправляем заявку воркеру на создание оффлайн-темы
    chat = await get_or_create_telegram_chat(int(user["id"]), tg_id)
    if chat is None or not await create_telegram_topic(chat["id"], playlist_id, LIKED_PLAYLIST_TITLE):
        if beta.enabled():
            return {"error": "В бете доступна одна офлайн-тема на аккаунт."}
        return {"error": "Оффлайн-плейлисты доступны только с Premium!"}
    
    return {"ok": True, "msg": "Тема для Лайков создается! Зайдите в чат с ботом через минуту."}

@app.post("/api/offline/{playlist_id}")
async def api_create_offline_playlist(playlist_id: int, request: Request):
    tg_id = await get_tg_user_id(request)
    if not tg_id: return {"error": "Нет данных от Telegram"}
    if not beta.offline_allowed(tg_id):
        return {"error": "Офлайн-темы временно отключены на время беты", "code": "offline_beta_disabled"}
    
    user = await get_user(tg_id)
    if not user: return {"error": "Пользователь не найден"}
    
    if not is_premium_active(user):
        return {"error": "Оффлайн-плейлисты доступны только с Premium!"}
        
    playlist = await get_playlist_by_id(playlist_id)
    if not playlist or playlist["user_id"] != user["id"]:
        return {"error": "Плейлист не найден"}
        
    chat = await get_or_create_telegram_chat(int(user["id"]), tg_id)
    if chat is None or not await create_telegram_topic(chat["id"], playlist_id, playlist["title"]):
        if beta.enabled():
            return {"error": "В бете доступна одна офлайн-тема на аккаунт."}
        return {"error": "Оффлайн-плейлисты доступны только с Premium!"}
    
    return {"ok": True, "msg": "Тема создается! Зайдите в чат с ботом через минуту."}


@app.get("/api/offline/{playlist_id}/beta-status")
async def api_beta_offline_status(playlist_id: int, user: dict = Depends(current_user)):
    if not beta.enabled() or not beta.offline_allowed(user["telegram_id"]):
        raise HTTPException(404, "Офлайн-тема недоступна.")
    from backend.database import get_db

    async with get_db() as conn:
        row = await beta_import.one(conn, """
            SELECT t.id, t.state, t.last_error, (SELECT COUNT(*) FROM telegram_topic_tracks WHERE topic_id = t.id),
                   (SELECT COUNT(*) FROM beta_offline_sends WHERE topic_id = t.id)
            FROM telegram_topics t JOIN telegram_chats c ON c.id = t.chat_id
            WHERE c.user_id = ? AND t.playlist_id = ? AND t.state <> 'purge'
        """, (user["id"], playlist_id))
    if not row:
        raise HTTPException(404, "Офлайн-тема недоступна.")
    from backend.offline import offline_remaining

    async with get_db() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        today, total = await offline_remaining(conn, user["id"])
        await conn.commit()
    return {"sent": row[3], "unconfirmed": row[4], "capacity": beta.OFFLINE_BETA_LIMIT,
            "remaining_today": today, "remaining_total": total}


@app.get("/api/offline/beta-preview")
async def api_offline_preview(playlist_id: int | None = None, user: dict = Depends(current_user)):
    if not beta.enabled() or not beta.offline_allowed(user["telegram_id"]) or not is_premium_active(user):
        raise HTTPException(404, "Офлайн-тема недоступна.")
    from backend.database import get_db
    from backend.offline import offline_remaining

    async with get_db() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        if playlist_id is not None and not await beta_import.one(
            conn, "SELECT 1 FROM user_playlists WHERE id=? AND user_id=?", (playlist_id, user["id"])
        ):
            raise HTTPException(404, "Плейлист не найден.")
        today, total = await offline_remaining(conn, user["id"])
        tracks = await beta_import.one(conn, """
            SELECT COUNT(DISTINCT t.id) FROM tracks t WHERE t.status='approved'
            AND ((? IS NULL AND EXISTS (SELECT 1 FROM likes l WHERE l.user_id=? AND l.track_id=t.id))
                 OR EXISTS (SELECT 1 FROM playlist_tracks p WHERE p.playlist_id=? AND p.track_id=t.id))
            AND NOT EXISTS (SELECT 1 FROM beta_offline_quota q WHERE q.user_id=? AND q.track_id=t.id)
        """, (playlist_id, user["id"], playlist_id, user["id"]))
        await conn.commit()
    return {"remaining_today": today, "remaining_total": total, "new_tracks": tracks[0]}
# ==========================================




_verified_stand_root = Path('/var/tmp/fdm-verified-playback-0edf7925')
if beta.enabled() and (_verified_stand_root / 'curated.sqlite3').is_file():
    import importlib.util as _stand_import
    _stand_spec = _stand_import.spec_from_file_location(
        'fdm_beta_verified_stand', _verified_stand_root / 'server.py')
    _stand_module = _stand_import.module_from_spec(_stand_spec)
    _stand_spec.loader.exec_module(_stand_module)

    async def _verified_stand_admin(request: Request):
        if (not ADMIN_ID or not request.headers.get('Authorization', '').startswith('TWA ')
                or await get_tg_user_id(request) != ADMIN_ID):
            raise HTTPException(403)

    app.mount('/api/admin/verified-playback', _stand_module.create_app(
        _verified_stand_root / 'curated.sqlite3', _verified_stand_root / 'masters',
        _verified_stand_root, authorize=_verified_stand_admin, use_snapshot=True,
        frontend=Path(__file__).parent / 'frontend',
    ))

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
