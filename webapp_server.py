"""Встроенный HTTP-сервер Telegram Mini App (aiohttp.web) поверх общей памяти бота."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import logging
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import parse_qsl

from aiogram.types import BufferedInputFile
from aiohttp import web

from ai_analyzer import (
    analyze_interesting_messages,
    answer_custom_question,
    generate_2027_prediction,
    generate_awards_ceremony,
    generate_card_intro_fact,
    generate_forgotten_chat_icebreakers,
    generate_interesting_fact,
    generate_quiz_commentary,
    generate_year_movie_pitch,
    generate_year_review,
)
from card_generator import CARD_KINDS, generate_card_by_kind
from quiz_engine import build_quiz, get_quiz_verdict
from stats_collector import (
    MONTHS_NOMINATIVE,
    WEEKDAYS_RU,
    DialogSummary,
    ForgottenChatInfo,
    HighlightSnippet,
    MediaStats,
    YearStats,
    format_duration_ru,
    format_number,
    format_ru_date,
)
from video_generator import generate_recap_video

if TYPE_CHECKING:
    from bot import AppRuntime, CachedRecap

logger = logging.getLogger(__name__)
WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"
VALID_CARD_KINDS = {kind for kind, _, _ in CARD_KINDS}


def verify_telegram_init_user(init_data: str, bot_token: str, max_age_sec: int = 86400) -> Optional[dict[str, Any]]:
    """Проверяет HMAC-SHA256 подпись initData и возвращает словарь пользователя {id, full_name, username}."""
    if not init_data or not bot_token:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None

    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    auth_date_raw = parsed.get("auth_date")
    if auth_date_raw:
        try:
            auth_ts = int(auth_date_raw)
            if (time.time() - auth_ts) > max_age_sec:
                return None
        except ValueError:
            return None

    data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(received_hash, expected_hash):
        return None

    user_raw = parsed.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
        uid = int(user_obj.get("id") or 0)
        if uid <= 0:
            return None
        first = str(user_obj.get("first_name") or "").strip()
        last = str(user_obj.get("last_name") or "").strip()
        full_name = " ".join(p for p in (first, last) if p) or "Пользователь"
        username = str(user_obj.get("username") or "").strip() or None
        return {"id": uid, "full_name": full_name, "username": username}
    except Exception:
        return None


def verify_telegram_init_data(init_data: str, bot_token: str, max_age_sec: int = 86400) -> Optional[int]:
    """Проверяет подпись HMAC-SHA256 Telegram WebApp initData и возвращает user_id."""
    user_info = verify_telegram_init_user(init_data, bot_token, max_age_sec=max_age_sec)
    return int(user_info["id"]) if user_info else None


def _build_demo_stats(year: int) -> YearStats:
    """Демо-профиль для локального предпросмотра Mini App (?demo=1)."""
    tz = timezone(timedelta(hours=3))
    return YearStats(
        year=year,
        owner_name="Алексей Морозов",
        owner_username="amorozov",
        timezone_offset_hours=3,
        dialogs_scanned=40,
        dialogs_with_messages=36,
        total_messages=24810,
        outgoing_messages=13120,
        incoming_messages=11690,
        person_of_year=DialogSummary(
            name="Алина Ковалёва",
            total_messages=5430,
            outgoing_messages=2740,
            incoming_messages=2690,
            first_half_messages=2410,
            last_message_dt=datetime(year, 12, 16, 22, 15, tzinfo=tz),
            median_reply_seconds=195.0,
            voice_circle_count=184,
            avg_text_length=42.0,
            night_messages=910,
            sticker_count=310,
            symmetry_pct=98.2,
            share_percent=21.9,
        ),
        top_contacts=[
            DialogSummary("Алина Ковалёва", 5430, 2740, 2690, 2410, None, 195.0, 184, 42.0, 910, 310, 98.2, 21.9),
            DialogSummary("Дмитрий Волков", 3210, 1600, 1610, 1500, None, 310.0, 95, 38.0, 420, 180, 99.7, 12.9),
            DialogSummary("Екатерина Орлова", 2180, 1100, 1080, 900, None, 440.0, 62, 51.0, 260, 140, 99.1, 8.8),
            DialogSummary("Илья Смирнов", 1640, 890, 750, 740, None, 520.0, 44, 68.0, 150, 95, 91.5, 6.6),
            DialogSummary("Максим Соколов", 312, 150, 162, 290, None, 620.0, 14, 49.0, 40, 28, 96.2, 1.3),
        ],
        all_contact_names=["Алина Ковалёва", "Дмитрий Волков", "Екатерина Орлова", "Илья Смирнов", "Максим Соколов"],
        forgotten_chat=ForgottenChatInfo(
            name="Максим Соколов",
            total_messages=312,
            first_half_messages=290,
            last_message_dt=datetime(year, 5, 18, 19, 40, tzinfo=tz),
            days_silent=213,
        ),
        busiest_day=date(year, 2, 14),
        busiest_day_count=418,
        peak_hour=22,
        peak_hour_count=3120,
        hourly_distribution=[400] * 24,
        monthly_counts=[1850, 2640, 2100, 1920, 2340, 1780, 1490, 1650, 2280, 2980, 2110, 1670],
        media=MediaStats(voice=412, video_note=96, photo=1204, sticker=875, video=64, gif=118, voice_duration_sec=14820, video_note_duration_sec=4260),
        median_reply_seconds=252.0,
        mean_reply_seconds=940.0,
        reply_samples_count=2890,
        fastest_reply_contact=("Алина Ковалёва", 195.0),
        voice_partner=("Алина Ковалёва", 184),
        longest_streak_days=42,
        night_owl_ratio=18.4,
        avg_message_length=44.5,
        initiation_outgoing_pct=54.0,
        archetype_title="Сова полуночи",
        archetype_desc="Главные диалоги и откровения начинаются после полуночи.",
        weekday_counts=[3100, 3250, 3400, 3550, 4120, 3890, 3500],
        peak_weekday=4,
        weekend_ratio=29.8,
        season_counts={"Зима": 6160, "Весна": 6360, "Лето": 4920, "Осень": 7370},
        night_partner=("Алина Ковалёва", 910),
        sticker_partner=("Алина Ковалёва", 310),
        longread_partner=("Илья Смирнов", 68.0),
        most_balanced_partner=("Дмитрий Волков", 99.7),
        ai_snippets_enabled=True,
        ai_snippets=[
            HighlightSnippet(
                speaker_alias="Собеседник #1",
                chat_alias="Собеседник #1",
                date_label="14 февраля",
                reason="реакций: 4, эмоциональный момент",
                text="Не верю, что мы реально успели на последний поезд за три минуты до отправления!!",
                reactions_count=4,
                score=9.5,
            )
        ],
    )


class _DemoRecapHolder:
    """Лёгкий контейнер для ?demo=1, совместимый с CachedRecap."""

    def __init__(self, stats: YearStats) -> None:
        self.stats = stats
        self.quiz = build_quiz(stats, max_questions=5)
        self.seen_facts: list[str] = []
        self.extra_cards: dict[str, bytes] = {}
        self.video_mp4: Optional[bytes] = None
        self.is_demo = True


def _resolve_context(request: web.Request) -> tuple[Optional[int], Any, Optional[str]]:
    """Определяет (user_id, recap_obj, token) по initData или одноразовому токену из RAM."""
    runtime: AppRuntime = request.app["runtime"]
    token = (request.query.get("token") or request.headers.get("X-Recap-Token") or "").strip()
    init_data = (request.headers.get("X-Telegram-Init-Data") or "").strip()

    if request.query.get("demo") == "1" and not token and not init_data:
        if runtime.demo_cache is None:
            runtime.demo_cache = _DemoRecapHolder(_build_demo_stats(runtime.settings.year))
        return 0, runtime.demo_cache, "demo"

    init_uid = verify_telegram_init_data(init_data, runtime.settings.bot_token) if init_data else None
    token_uid = runtime.resolve_webapp_token(token) if token else None

    # Если переданы и initData, и токен — проверяем совпадение владельца
    if init_uid is not None and token_uid is not None and init_uid != token_uid:
        return None, None, None

    uid = init_uid or token_uid
    if uid is None:
        return None, None, None

    cached = runtime.get_cached_recap(uid)
    if cached is None:
        return uid, None, token
    return uid, cached, token


def _serialize_stats(stats: YearStats) -> dict[str, Any]:
    peak_month_idx = max(range(12), key=lambda i: stats.monthly_counts[i]) if any(stats.monthly_counts) else None
    poy = stats.person_of_year
    fg = stats.forgotten_chat

    awards: list[dict[str, str]] = []
    if poy:
        awards.append({"icon": "crown", "title": "Человек года", "winner": poy.name, "meta": f"{poy.total_messages:,} сообщ. • {poy.share_percent:.0f}% года".replace(",", " ")})
    if stats.fastest_reply_contact:
        awards.append({"icon": "bolt", "title": "Быстрый отклик", "winner": stats.fastest_reply_contact[0], "meta": f"медиана ~{format_duration_ru(stats.fastest_reply_contact[1])}"})
    if stats.voice_partner:
        awards.append({"icon": "mic", "title": "Голос года", "winner": stats.voice_partner[0], "meta": f"{stats.voice_partner[1]} голосовых и кружков"})
    if stats.night_partner:
        awards.append({"icon": "moon", "title": "Полуночник года", "winner": stats.night_partner[0], "meta": f"{stats.night_partner[1]} ночных сообщений"})
    if stats.sticker_partner:
        awards.append({"icon": "sparkles", "title": "Стикер-дуэт", "winner": stats.sticker_partner[0], "meta": f"{stats.sticker_partner[1]} стикеров вместе"})
    if stats.most_balanced_partner:
        awards.append({"icon": "scale", "title": "Идеальный баланс", "winner": stats.most_balanced_partner[0], "meta": f"взаимность {stats.most_balanced_partner[1]:.0f}%"})
    if stats.longread_partner:
        awards.append({"icon": "pen", "title": "Длинные истории", "winner": stats.longread_partner[0], "meta": f"ср. длина {stats.longread_partner[1]:.0f} симв."})

    return {
        "year": stats.year,
        "owner_name": stats.owner_name,
        "timezone_offset_hours": stats.timezone_offset_hours,
        "dialogs_scanned": stats.dialogs_scanned,
        "dialogs_with_messages": stats.dialogs_with_messages,
        "total_messages": stats.total_messages,
        "outgoing_messages": stats.outgoing_messages,
        "incoming_messages": stats.incoming_messages,
        "longest_streak_days": stats.longest_streak_days,
        "night_owl_ratio": round(stats.night_owl_ratio, 1),
        "avg_message_length": round(stats.avg_message_length, 1),
        "archetype_title": stats.archetype_title,
        "archetype_desc": stats.archetype_desc,
        "peak_hour": stats.peak_hour,
        "peak_hour_label": f"{stats.peak_hour:02d}:00 – {stats.peak_hour:02d}:59" if stats.peak_hour is not None else "—",
        "peak_hour_count": stats.peak_hour_count,
        "busiest_day_label": format_ru_date(stats.busiest_day, include_year=False) if stats.busiest_day else "—",
        "busiest_day_full": format_ru_date(stats.busiest_day, include_year=True) if stats.busiest_day else "—",
        "busiest_day_count": stats.busiest_day_count,
        "median_reply_label": format_duration_ru(stats.median_reply_seconds),
        "mean_reply_label": format_duration_ru(stats.mean_reply_seconds),
        "peak_month_name": MONTHS_NOMINATIVE[peak_month_idx + 1] if peak_month_idx is not None else "—",
        "peak_weekday_name": WEEKDAYS_RU[stats.peak_weekday] if stats.peak_weekday is not None else "—",
        "weekend_ratio": round(stats.weekend_ratio, 1),
        "hourly_distribution": stats.hourly_distribution,
        "monthly_counts": stats.monthly_counts,
        "season_counts": stats.season_counts,
        "media": {
            "voice": stats.media.voice,
            "video_note": stats.media.video_note,
            "photo": stats.media.photo,
            "sticker": stats.media.sticker,
            "video": stats.media.video,
            "gif": stats.media.gif,
            "audio_duration_label": format_duration_ru(stats.media.voice_duration_sec + stats.media.video_note_duration_sec),
        },
        "person_of_year": (
            {
                "name": poy.name,
                "total_messages": poy.total_messages,
                "outgoing_messages": poy.outgoing_messages,
                "incoming_messages": poy.incoming_messages,
                "share_percent": round(poy.share_percent, 1),
                "symmetry_pct": round(poy.symmetry_pct, 1),
                "voice_circle_count": poy.voice_circle_count,
                "sticker_count": poy.sticker_count,
                "reply_label": format_duration_ru(poy.median_reply_seconds),
            }
            if poy
            else None
        ),
        "top_contacts": [
            {
                "name": c.name,
                "total_messages": c.total_messages,
                "share_percent": round(c.share_percent, 1),
                "symmetry_pct": round(c.symmetry_pct, 1),
            }
            for c in stats.top_contacts
        ],
        "forgotten_chat": (
            {
                "name": fg.name,
                "total_messages": fg.total_messages,
                "first_half_messages": fg.first_half_messages,
                "last_date_label": format_ru_date(fg.last_message_dt, include_year=True),
                "days_silent": fg.days_silent,
            }
            if fg
            else None
        ),
        "awards": awards,
        "ai_snippets_enabled": stats.ai_snippets_enabled,
        "ai_snippets_count": len(stats.ai_snippets),
        "highlights": [
            {
                "speaker_alias": snip.speaker_alias,
                "chat_alias": snip.chat_alias,
                "date_label": snip.date_label,
                "reason": snip.reason,
                "text": snip.text,
                "reactions_count": snip.reactions_count,
            }
            for snip in stats.ai_snippets[:12]
        ],
    }


def _build_plain_share_text(stats: YearStats) -> str:
    poy = stats.person_of_year.name if stats.person_of_year else "секрет"
    peak_h = f"{stats.peak_hour:02d}:00–{stats.peak_hour:02d}:59" if stats.peak_hour is not None else "весь день"
    bday = format_ru_date(stats.busiest_day, False) if stats.busiest_day else "—"
    fg_line = (
        f"Пауза года: {stats.forgotten_chat.name} (тишина с {format_ru_date(stats.forgotten_chat.last_message_dt, False)})\n"
        if stats.forgotten_chat
        else ""
    )
    return (
        f"Мои итоги {stats.year} года в Telegram:\n\n"
        f"— {format_number(stats.total_messages)} сообщений в личных чатах\n"
        f"— Человек года: {poy}\n"
        f"— Стиль общения: {stats.archetype_title}\n"
        f"— Самый активный день: {bday} ({format_number(stats.busiest_day_count)} сообщ.)\n"
        f"— Пиковый час: {peak_h}\n"
        f"— Голосовых и кружков: {format_number(stats.media.voice + stats.media.video_note)}\n"
        f"{fg_line}"
        f"— Медиана ответа: {format_duration_ru(stats.median_reply_seconds)}"
    )


def _get_or_render_card(recap: Any, kind: str, custom_font_path: Optional[str]) -> bytes:
    if kind == "summary" and hasattr(recap, "card_png") and recap.card_png:
        return recap.card_png
    extra: dict[str, bytes] = getattr(recap, "extra_cards", None) or {}
    if kind in extra:
        return extra[kind]
    png_bytes = generate_card_by_kind(kind, recap.stats, custom_font_path=custom_font_path)
    if hasattr(recap, "extra_cards"):
        recap.extra_cards[kind] = png_bytes
    return png_bytes


async def _handle_index(request: web.Request) -> web.Response:
    index_path = WEBAPP_DIR / "index.html"
    if not index_path.is_file():
        return web.Response(text="Mini App index.html not found", status=404)
    return web.FileResponse(index_path, headers={"Cache-Control": "no-store"})


def _resolve_identity(request: web.Request) -> tuple[Optional[int], Optional[dict[str, Any]], Optional[str], bool]:
    """Определяет (user_id, user_info, token, is_demo) даже до появления итогов (для онбординга/QR/выгрузки)."""
    runtime: AppRuntime = request.app["runtime"]
    token = (request.query.get("token") or request.headers.get("X-Recap-Token") or "").strip()
    init_data = (request.headers.get("X-Telegram-Init-Data") or "").strip()

    if request.query.get("demo") == "1" and not token and not init_data:
        return 0, {"id": 0, "full_name": "Алексей Морозов", "username": None}, "demo", True

    user_info = verify_telegram_init_user(init_data, runtime.settings.bot_token) if init_data else None
    init_uid = int(user_info["id"]) if user_info else None
    token_uid = runtime.resolve_webapp_token(token) if token else None

    if init_uid is not None and token_uid is not None and init_uid != token_uid:
        return None, None, None, False

    uid = init_uid or token_uid
    if uid is None:
        return None, None, None, False

    if user_info is None:
        user_info = {"id": uid, "full_name": "Пользователь", "username": None}
    return uid, user_info, token, False


async def _build_recap_payload(runtime: AppRuntime, uid: int, recap: Any, token: Optional[str]) -> dict[str, Any]:
    if getattr(recap, "quiz", None) is None:
        recap.quiz = build_quiz(recap.stats, max_questions=5)

    intro_fact = recap.seen_facts[0] if recap.seen_facts else None
    if not intro_fact:
        intro_fact, _ = await generate_card_intro_fact(recap.stats, runtime.settings)
        recap.seen_facts.append(intro_fact)

    effective_token = token or getattr(recap, "webapp_token", "")
    is_demo = bool(getattr(recap, "is_demo", False))
    token_q = "demo=1" if is_demo else f"token={effective_token}" if effective_token else ""
    qs_suffix = f"?{token_q}" if token_q else ""

    cards_meta = [
        {
            "kind": kind,
            "title": title,
            "subtitle": subtitle,
            "filename": f"telegram_recap_{recap.stats.year}_{kind}.png",
            "preview_url": f"api/card/{kind}.png{qs_suffix}",
            "download_url": f"api/card/{kind}.png?download=1{('&' + token_q) if token_q else ''}",
        }
        for kind, title, subtitle in CARD_KINDS
    ]

    quiz_questions = [
        {"index": i, "prompt": q.prompt, "options": q.options}
        for i, q in enumerate(recap.quiz.questions)
    ]

    return {
        "is_demo": is_demo,
        "can_send_to_chat": (not is_demo) and uid is not None and uid > 0,
        "webapp_token": effective_token if not is_demo else "",
        "stats": _serialize_stats(recap.stats),
        "intro_fact": intro_fact,
        "share_text": _build_plain_share_text(recap.stats),
        "cards": cards_meta,
        "all_zip_url": f"api/cards/all.zip{qs_suffix}",
        "video_url": f"api/video.mp4{qs_suffix}",
        "quiz": {
            "questions": quiz_questions,
            "current_index": recap.quiz.current_index,
            "score": recap.quiz.score,
            "total": recap.quiz.total,
        },
    }


MAX_EXPORT_UPLOAD_BYTES = 250 * 1024 * 1024


def _pending_auth_payload(pending: Any) -> dict[str, Any]:
    if pending.needs_2fa or pending.mode == "2fa":
        return {
            "phase": "2fa",
            "attempts": pending.password_attempts,
            "error": pending.error,
        }
    if pending.mode == "phone_code":
        left = max(0, int(25 - (time.monotonic() - getattr(pending, "last_code_sent_at", 0.0))))
        return {
            "phase": "phone_code",
            "phone_masked": getattr(pending, "phone_masked", ""),
            "delivery_hint": getattr(pending, "code_delivery", ""),
            "attempts": getattr(pending, "code_attempts", 0),
            "resend_wait": left,
            "error": pending.error,
        }
    qr_b64 = base64.b64encode(pending.qr_png).decode("ascii") if pending.qr_png else None
    return {
        "phase": "qr",
        "attempt": pending.qr_attempt,
        "max_attempts": pending.qr_max_attempts,
        "qr_data_url": f"data:image/png;base64,{qr_b64}" if qr_b64 else None,
        "qr_png_url": f"api/auth/qr.png?download=1&t={int(pending.created_at * 10)}" if qr_b64 else None,
    }


async def _handle_state(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, user_info, token, is_demo = _resolve_identity(request)
    if uid is None:
        return web.json_response(
            {"error": "Откройте Mini App через кнопку внутри Telegram-бота."},
            status=401,
        )

    if is_demo:
        if runtime.demo_cache is None:
            runtime.demo_cache = _DemoRecapHolder(_build_demo_stats(runtime.settings.year))
        return web.json_response({"phase": "ready", "recap": await _build_recap_payload(runtime, 0, runtime.demo_cache, "demo")})

    cached = runtime.get_cached_recap(uid)
    if cached is not None:
        return web.json_response({"phase": "ready", "recap": await _build_recap_payload(runtime, uid, cached, token)})

    prog = runtime.job_progress.get(uid)
    if uid in runtime.active_jobs or (prog is not None and prog.phase != "error"):
        done = prog.done if prog else 0
        total = prog.total if prog else 0
        pct = int(done / total * 100) if total > 0 else 0
        return web.json_response(
            {
                "phase": "processing",
                "progress": {
                    "subphase": prog.phase if prog else "queued",
                    "done": done,
                    "total": total,
                    "messages": prog.messages if prog else 0,
                    "percent": pct,
                    "status_text": prog.status_text if prog else "Запуск анализа...",
                },
            }
        )

    pending = runtime.pending_auth.get(uid)
    if pending is not None:
        return web.json_response(_pending_auth_payload(pending))

    if prog is not None and prog.phase == "error":
        return web.json_response(
            {
                "phase": "error",
                "error": prog.error or "Произошла ошибка. Попробуйте ещё раз.",
                "qr_ready": runtime.settings.has_mtproto_credentials,
                "year": runtime.settings.year,
            }
        )

    prefs = runtime.get_prefs(uid)
    return web.json_response(
        {
            "phase": "onboarding",
            "qr_ready": runtime.settings.has_mtproto_credentials,
            "year": runtime.settings.year,
            "user_name": (user_info or {}).get("full_name") or "Пользователь",
            "timezone_offset_hours": prefs.timezone_offset_hours,
        }
    )


async def _handle_auth_qr_start(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, is_demo = _resolve_identity(request)
    if uid is None or uid <= 0 or is_demo:
        return web.json_response({"error": "QR-вход доступен только внутри Telegram."}, status=401)

    if not runtime.settings.has_mtproto_credentials:
        return web.json_response({"error": "На сервере не настроены API_ID / API_HASH."}, status=400)

    if uid in runtime.active_jobs:
        return await _handle_state(request)

    try:
        body = await request.json()
    except Exception:
        body = {}
    if "tz" in body:
        try:
            tz_val = int(body["tz"])
            if -12 <= tz_val <= 14:
                runtime.get_prefs(uid).timezone_offset_hours = tz_val
        except (TypeError, ValueError):
            pass

    await runtime.start_qr_miniapp(uid)
    for _ in range(25):
        pending = runtime.pending_auth.get(uid)
        if pending is None or pending.qr_png is not None or pending.needs_2fa:
            break
        await asyncio.sleep(0.15)
    return await _handle_state(request)


async def _handle_auth_qr_png(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, _demo = _resolve_identity(request)
    if uid is None and request.query.get("init"):
        uid = verify_telegram_init_data(request.query["init"], runtime.settings.bot_token)
    if uid is None or uid <= 0:
        return web.Response(text="Unauthorized", status=401)
    pending = runtime.pending_auth.get(uid)
    if pending is None or not pending.qr_png:
        return web.Response(text="QR not ready", status=404)
    headers = {"Cache-Control": "no-store"}
    if request.query.get("download") == "1":
        headers["Content-Disposition"] = 'attachment; filename="telegram_login_qr.png"'
    return web.Response(body=pending.qr_png, content_type="image/png", headers=headers)


async def _handle_auth_qr_cancel(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, _demo = _resolve_identity(request)
    if uid is None or uid <= 0:
        return web.json_response({"ok": True})
    await runtime.cancel_pending_auth(uid, "miniapp_user_cancel")
    runtime.job_progress.pop(uid, None)
    return web.json_response({"ok": True, "phase": "onboarding"})


async def _handle_auth_phone_start(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, is_demo = _resolve_identity(request)
    if uid is None or uid <= 0 or is_demo:
        return web.json_response({"error": "Вход по номеру доступен только внутри Telegram."}, status=401)

    if not runtime.settings.has_mtproto_credentials:
        return web.json_response({"error": "На сервере не настроены API_ID / API_HASH."}, status=400)

    if uid in runtime.active_jobs:
        return await _handle_state(request)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Неверный формат запроса."}, status=400)

    if "tz" in body:
        try:
            tz_val = int(body["tz"])
            if -12 <= tz_val <= 14:
                runtime.get_prefs(uid).timezone_offset_hours = tz_val
        except (TypeError, ValueError):
            pass

    phone_raw = str(body.get("phone") or "")
    try:
        await runtime.start_phone_miniapp(uid, phone_raw)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        return web.json_response({"error": f"Ошибка отправки кода: {str(exc)[:160]}"}, status=400)

    return await _handle_state(request)


async def _handle_auth_phone_code(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, is_demo = _resolve_identity(request)
    if uid is None or uid <= 0 or is_demo:
        return web.json_response({"error": "Доступно только внутри Telegram."}, status=401)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Неверный формат запроса."}, status=400)

    code_raw = str(body.get("code") or "")
    ok, msg, needs_2fa, closed = await runtime.submit_phone_code_miniapp(uid, code_raw)
    if not ok:
        return web.json_response(
            {"ok": False, "error": msg, "closed": closed, "phase": "onboarding" if closed else "phone_code"},
            status=400,
        )
    if needs_2fa:
        return web.json_response({"ok": True, "message": msg, "phase": "2fa"})
    return web.json_response({"ok": True, "message": msg, "phase": "processing"})


async def _handle_auth_phone_resend(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, is_demo = _resolve_identity(request)
    if uid is None or uid <= 0 or is_demo:
        return web.json_response({"error": "Доступно только внутри Telegram."}, status=401)

    ok, msg, closed = await runtime.resend_phone_code_miniapp(uid)
    if not ok:
        return web.json_response(
            {"ok": False, "error": msg, "closed": closed, "phase": "onboarding" if closed else "phone_code"},
            status=400,
        )
    return await _handle_state(request)


async def _handle_auth_2fa(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, is_demo = _resolve_identity(request)
    if uid is None or uid <= 0 or is_demo:
        return web.json_response({"error": "Доступно только внутри Telegram."}, status=401)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Неверный формат запроса."}, status=400)

    pwd = str(body.get("password") or "")
    ok, msg, closed = await runtime.submit_2fa_miniapp(uid, pwd)
    pwd = ""
    if not ok:
        return web.json_response(
            {"ok": False, "error": msg, "closed": closed, "phase": "onboarding" if closed else "2fa"},
            status=400,
        )
    return web.json_response({"ok": True, "message": msg, "phase": "processing"})


async def _handle_upload_export(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, user_info, _tok, is_demo = _resolve_identity(request)
    if uid is None or uid <= 0 or is_demo:
        return web.json_response({"error": "Загрузка файла доступна при открытии Mini App в Telegram."}, status=401)

    if uid in runtime.active_jobs:
        return web.json_response({"ok": True, "phase": "processing"})

    try:
        reader = await request.multipart()
    except Exception:
        return web.json_response({"error": "Ожидался файл формата multipart/form-data."}, status=400)

    filename = ""
    file_buf: Optional[io.BytesIO] = None
    tz_hint: Optional[int] = None

    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "tz":
            try:
                tz_val = int((await part.text()).strip())
                if -12 <= tz_val <= 14:
                    tz_hint = tz_val
            except ValueError:
                pass
        elif part.name == "file":
            filename = (part.filename or "export.json").strip()
            if not filename.lower().endswith((".json", ".zip")):
                return web.json_response({"error": "Поддерживаются только файлы .json (result.json) и .zip."}, status=400)
            file_buf = io.BytesIO()
            total_len = 0
            while True:
                chunk = await part.read_chunk(65536)
                if not chunk:
                    break
                total_len += len(chunk)
                if total_len > MAX_EXPORT_UPLOAD_BYTES:
                    file_buf.close()
                    return web.json_response(
                        {"error": "Файл превышает 250 МБ. Сожмите result.json в .zip — размер уменьшится в 8–10 раз."},
                        status=413,
                    )
                file_buf.write(chunk)
            file_buf.seek(0)

    if file_buf is None or file_buf.getbuffer().nbytes == 0:
        if file_buf is not None:
            file_buf.close()
        return web.json_response({"error": "Файл пуст или не выбран."}, status=400)

    if tz_hint is not None:
        runtime.get_prefs(uid).timezone_offset_hours = tz_hint

    await runtime.cancel_pending_auth(uid, "switch_to_miniapp_export")
    runtime.start_export_miniapp(
        uid,
        file_buf,
        filename or "result.json",
        (user_info or {}).get("full_name") or "Пользователь",
        (user_info or {}).get("username"),
    )
    return web.json_response({"ok": True, "phase": "processing"})


async def _handle_restart(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, _uinfo, _tok, is_demo = _resolve_identity(request)
    if uid is not None and uid > 0 and not is_demo:
        await runtime.cancel_pending_auth(uid, "miniapp_restart")
        runtime.clear_user_recap(uid)
    return web.json_response({"ok": True, "phase": "onboarding"})


async def _handle_recap_data(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, recap, token = _resolve_context(request)
    if recap is None:
        return web.json_response(
            {"error": "Итоги не найдены или были удалены из памяти. Запустите /start в боте."},
            status=401 if uid is None else 404,
        )
    return web.json_response(await _build_recap_payload(runtime, uid or 0, recap, token))


async def _handle_card_png(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    kind = request.match_info.get("kind", "")
    if kind not in VALID_CARD_KINDS:
        return web.Response(text="Unknown card kind", status=404)

    _uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.Response(text="Session expired", status=404)

    png_bytes = await asyncio.to_thread(_get_or_render_card, recap, kind, runtime.settings.custom_font_path)
    headers = {"Cache-Control": "no-store"}
    if request.query.get("download") == "1":
        fname = f"telegram_recap_{recap.stats.year}_{kind}.png"
        headers["Content-Disposition"] = f'attachment; filename="{fname}"'
    return web.Response(body=png_bytes, content_type="image/png", headers=headers)


async def _handle_all_cards_zip(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    _uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.Response(text="Session expired", status=404)

    def _build_zip() -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            for idx, (kind, _title, _sub) in enumerate(CARD_KINDS, start=1):
                png = _get_or_render_card(recap, kind, runtime.settings.custom_font_path)
                zf.writestr(f"{idx:02d}_recap_{recap.stats.year}_{kind}.png", png)
        return buf.getvalue()

    zip_bytes = await asyncio.to_thread(_build_zip)
    fname = f"telegram_recap_{recap.stats.year}_cards.zip"
    return web.Response(
        body=zip_bytes,
        content_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


async def _get_or_render_video(runtime: AppRuntime, recap: Any) -> bytes:
    cached_video: Optional[bytes] = getattr(recap, "video_mp4", None)
    if cached_video:
        return cached_video
    lock = getattr(runtime, "video_render_lock", None)
    if lock is not None:
        async with lock:
            if getattr(recap, "video_mp4", None):
                return recap.video_mp4
            video_bytes = await asyncio.to_thread(
                generate_recap_video,
                recap.stats,
                runtime.settings.custom_font_path,
            )
            if hasattr(recap, "video_mp4"):
                recap.video_mp4 = video_bytes
            return video_bytes
    video_bytes = await asyncio.to_thread(generate_recap_video, recap.stats, runtime.settings.custom_font_path)
    if hasattr(recap, "video_mp4"):
        recap.video_mp4 = video_bytes
    return video_bytes


async def _handle_video_mp4(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    _uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.Response(text="Session expired", status=404)

    video_bytes = await _get_or_render_video(runtime, recap)
    fname = f"telegram_recap_{recap.stats.year}.mp4"
    return web.Response(
        body=video_bytes,
        content_type="video/mp4",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


async def _handle_send_card_to_chat(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, recap, _token = _resolve_context(request)
    if recap is None or uid is None or uid <= 0 or getattr(recap, "is_demo", False):
        return web.json_response({"error": "Доступно только после анализа вашего аккаунта в боте."}, status=400)

    try:
        body = await request.json()
    except Exception:
        body = {}
    kind = str(body.get("kind") or "summary")

    if kind == "video":
        video_bytes = await _get_or_render_video(runtime, recap)
        await runtime.bot.send_video(
            chat_id=uid,
            video=BufferedInputFile(video_bytes, filename=f"telegram_recap_{recap.stats.year}.mp4"),
            width=1080,
            height=1920,
            supports_streaming=True,
            caption=f"🎬 <b>Видео-история твоих итогов {recap.stats.year} года (60 FPS)</b>",
        )
        return web.json_response({"ok": True, "sent": 1})

    kinds_to_send = [k for k, _, _ in CARD_KINDS] if kind == "all" else [kind]
    for k in kinds_to_send:
        if k not in VALID_CARD_KINDS:
            return web.json_response({"error": "Неизвестный тип карточки."}, status=400)

    titles = {k: title for k, title, _ in CARD_KINDS}
    for k in kinds_to_send:
        png_bytes = await asyncio.to_thread(_get_or_render_card, recap, k, runtime.settings.custom_font_path)
        await runtime.bot.send_document(
            chat_id=uid,
            document=BufferedInputFile(png_bytes, filename=f"telegram_recap_{recap.stats.year}_{k}.png"),
            caption=f"<b>{html.escape(titles[k])}</b> · Итоги {recap.stats.year}",
        )

    return web.json_response({"ok": True, "sent": len(kinds_to_send)})


async def _handle_quiz_answer(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    _uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.json_response({"error": "Session expired"}, status=404)

    if getattr(recap, "quiz", None) is None:
        recap.quiz = build_quiz(recap.stats, max_questions=5)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    q_idx = int(body.get("question_index", -1))
    opt_idx = int(body.get("option_index", -1))
    session = recap.quiz

    if q_idx < 0 or q_idx >= session.total or q_idx != session.current_index:
        return web.json_response({"error": "Вопрос уже пройден или не найден."}, status=409)

    q = session.questions[q_idx]
    is_correct = opt_idx == q.correct_index
    if is_correct:
        session.score += 1
    session.history.append((q.key, is_correct))
    session.current_index += 1

    payload: dict[str, Any] = {
        "correct": is_correct,
        "correct_index": q.correct_index,
        "explanation": q.explanation,
        "score": session.score,
        "total": session.total,
        "is_finished": session.is_finished,
    }
    if session.is_finished:
        v_title, v_text = get_quiz_verdict(session.score, session.total)
        ai_comment, _ = await generate_quiz_commentary(
            recap.stats,
            session.score,
            session.total,
            session.history,
            runtime.settings,
        )
        payload.update(
            {
                "verdict_title": v_title,
                "verdict_text": v_text,
                "ai_comment": ai_comment,
            }
        )
    return web.json_response(payload)


async def _handle_quiz_reset(request: web.Request) -> web.Response:
    _uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.json_response({"error": "Session expired"}, status=404)
    recap.quiz = build_quiz(recap.stats, max_questions=5)
    return web.json_response(
        {
            "questions": [
                {"index": i, "prompt": q.prompt, "options": q.options}
                for i, q in enumerate(recap.quiz.questions)
            ],
            "current_index": 0,
            "score": 0,
            "total": recap.quiz.total,
        }
    )


async def _handle_ai_action(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    _uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.json_response({"error": "Session expired"}, status=404)

    try:
        body = await request.json()
    except Exception:
        body = {}

    action = str(body.get("action") or "fact").strip().lower()
    stats = recap.stats

    if action == "review":
        text, used_llm = await generate_year_review(stats, runtime.settings)
    elif action == "awards":
        text, used_llm = await generate_awards_ceremony(stats, runtime.settings)
    elif action == "movie":
        text, used_llm = await generate_year_movie_pitch(stats, runtime.settings)
    elif action == "predict":
        text, used_llm = await generate_2027_prediction(stats, runtime.settings)
    elif action == "snippets":
        text, used_llm = await analyze_interesting_messages(stats, runtime.settings)
    elif action == "icebreaker":
        text, used_llm = await generate_forgotten_chat_icebreakers(stats, runtime.settings)
    elif action == "ask":
        q = str(body.get("question") or "").strip()
        if not q:
            return web.json_response({"error": "Введите вопрос для ИИ."}, status=400)
        text, used_llm = await answer_custom_question(stats, q, runtime.settings)
    else:
        text, used_llm = await generate_interesting_fact(
            stats,
            runtime.settings,
            context_topic="random_fact",
            seen_facts=recap.seen_facts,
        )
        recap.seen_facts.append(text)

    return web.json_response({"html": text, "used_llm": used_llm})


async def _handle_wipe(request: web.Request) -> web.Response:
    runtime: AppRuntime = request.app["runtime"]
    uid, recap, _token = _resolve_context(request)
    if recap is None:
        return web.json_response({"ok": True})
    if uid is not None and uid > 0:
        runtime.clear_user_recap(uid)
    return web.json_response({"ok": True})


def create_webapp_application(runtime: AppRuntime) -> web.Application:
    """Создаёт aiohttp.web.Application для Telegram Mini App."""
    app = web.Application(client_max_size=260 * 1024 * 1024)
    app["runtime"] = runtime

    app.router.add_get("/", _handle_index)
    app.router.add_get("/api/state", _handle_state)
    app.router.add_post("/api/auth/qr/start", _handle_auth_qr_start)
    app.router.add_get("/api/auth/qr.png", _handle_auth_qr_png)
    app.router.add_post("/api/auth/qr/cancel", _handle_auth_qr_cancel)
    app.router.add_post("/api/auth/cancel", _handle_auth_qr_cancel)
    app.router.add_post("/api/auth/phone/start", _handle_auth_phone_start)
    app.router.add_post("/api/auth/phone/code", _handle_auth_phone_code)
    app.router.add_post("/api/auth/phone/resend", _handle_auth_phone_resend)
    app.router.add_post("/api/auth/2fa", _handle_auth_2fa)
    app.router.add_post("/api/upload-export", _handle_upload_export)
    app.router.add_post("/api/restart", _handle_restart)
    app.router.add_get("/api/recap", _handle_recap_data)
    app.router.add_get("/api/card/{kind}.png", _handle_card_png)
    app.router.add_get("/api/cards/all.zip", _handle_all_cards_zip)
    app.router.add_get("/api/video.mp4", _handle_video_mp4)
    app.router.add_post("/api/send-card", _handle_send_card_to_chat)
    app.router.add_post("/api/quiz/answer", _handle_quiz_answer)
    app.router.add_post("/api/quiz/reset", _handle_quiz_reset)
    app.router.add_post("/api/ai", _handle_ai_action)
    app.router.add_post("/api/wipe", _handle_wipe)

    if WEBAPP_DIR.is_dir():
        app.router.add_static("/assets", WEBAPP_DIR)

    return app
