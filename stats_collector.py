"""Работа с Telethon: QR-авторизация в памяти, сбор метрик за год и выход через log_out()."""

from __future__ import annotations

import asyncio
import heapq
import inspect
import io
import logging
import re
import statistics
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

import qrcode
from PIL import Image, ImageDraw
from telethon import TelegramClient, errors, types
from telethon.sessions import StringSession

from config import Settings

logger = logging.getLogger(__name__)

# Служебные чаты Telegram (у них bot=False, но это не живые собеседники)
TELEGRAM_SERVICE_IDS = frozenset({777000, 42777, 333000})

MONTHS_GENITIVE = (
    "",
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)

MONTHS_NOMINATIVE = (
    "",
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
)

WEEKDAYS_RU = (
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
)

_RE_URL = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
_RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_RE_USERNAME = re.compile(r"(?<!\w)@[A-Za-z0-9_]{3,}")
_RE_PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d\s\-()]{7,}\d)(?!\d)")
_RE_SECRET_NUM = re.compile(r"\b\d{4,19}\b")


@dataclass(slots=True)
class MediaStats:
    voice: int = 0
    video_note: int = 0
    photo: int = 0
    sticker: int = 0
    video: int = 0
    gif: int = 0
    voice_duration_sec: int = 0
    video_note_duration_sec: int = 0


@dataclass(slots=True)
class DialogSummary:
    name: str
    total_messages: int
    outgoing_messages: int
    incoming_messages: int
    first_half_messages: int
    last_message_dt: Optional[datetime]
    median_reply_seconds: Optional[float]
    voice_circle_count: int
    avg_text_length: float
    night_messages: int = 0
    sticker_count: int = 0
    symmetry_pct: float = 0.0
    share_percent: float = 0.0


@dataclass(slots=True)
class ForgottenChatInfo:
    name: str
    total_messages: int
    first_half_messages: int
    last_message_dt: datetime
    days_silent: int


@dataclass(slots=True)
class HighlightSnippet:
    speaker_alias: str
    chat_alias: str
    date_label: str
    reason: str
    text: str
    reactions_count: int = 0
    score: float = 0.0


@dataclass(slots=True)
class YearStats:
    """Агрегированная статистика за год; хранится только в оперативной памяти."""

    year: int
    owner_name: str
    owner_username: Optional[str]
    timezone_offset_hours: int
    dialogs_scanned: int
    dialogs_with_messages: int
    total_messages: int
    outgoing_messages: int
    incoming_messages: int
    person_of_year: Optional[DialogSummary]
    top_contacts: list[DialogSummary]
    all_contact_names: list[str]
    forgotten_chat: Optional[ForgottenChatInfo]
    busiest_day: Optional[date]
    busiest_day_count: int
    peak_hour: Optional[int]
    peak_hour_count: int
    hourly_distribution: list[int]
    monthly_counts: list[int]
    media: MediaStats
    median_reply_seconds: Optional[float]
    mean_reply_seconds: Optional[float]
    reply_samples_count: int
    fastest_reply_contact: Optional[tuple[str, float]]
    voice_partner: Optional[tuple[str, int]]
    longest_streak_days: int
    night_owl_ratio: float
    avg_message_length: float
    initiation_outgoing_pct: Optional[float]
    archetype_title: str
    archetype_desc: str
    weekday_counts: list[int] = field(default_factory=lambda: [0] * 7)
    peak_weekday: Optional[int] = None
    weekend_ratio: float = 0.0
    season_counts: dict[str, int] = field(default_factory=dict)
    night_partner: Optional[tuple[str, int]] = None
    sticker_partner: Optional[tuple[str, int]] = None
    longread_partner: Optional[tuple[str, float]] = None
    most_balanced_partner: Optional[tuple[str, float]] = None
    ai_snippets_enabled: bool = True
    ai_snippets: list[HighlightSnippet] = field(default_factory=list)


def format_ru_date(dt: date | datetime, include_year: bool = True) -> str:
    # Не завязываемся на locale.setlocale, т.к. на минимальных VPS часто нет ru_RU.UTF-8
    d = dt.date() if isinstance(dt, datetime) else dt
    base = f"{d.day} {MONTHS_GENITIVE[d.month]}"
    return f"{base} {d.year}" if include_year else base


def format_duration_ru(seconds: Optional[float]) -> str:
    if seconds is None:
        return "нет данных"
    total = max(1, int(round(seconds)))
    if total < 60:
        return f"{total} сек"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        if sec >= 10 and minutes < 10:
            return f"{minutes} мин {sec} сек"
        return f"{minutes} мин"
    hours, rem_min = divmod(minutes, 60)
    if rem_min == 0:
        return f"{hours} ч"
    return f"{hours} ч {rem_min} мин"


def format_number(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def generate_qr_png(login_url: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=12,
        border=2,
    )
    qr.add_data(login_url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="#0B1120", back_color="#FFFFFF").convert("RGBA")

    qr_w, qr_h = qr_img.size
    pad_outer, pad_card = 44, 26
    canvas_w = qr_w + (pad_outer + pad_card) * 2
    canvas_h = qr_h + (pad_outer + pad_card) * 2

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (12, 17, 32, 255))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        [pad_outer, pad_outer, canvas_w - pad_outer, canvas_h - pad_outer],
        radius=28,
        fill=(255, 255, 255, 255),
        outline=(99, 102, 241, 255),
        width=4,
    )
    canvas.paste(qr_img, (pad_outer + pad_card, pad_outer + pad_card))

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def create_memory_client(settings: Settings) -> TelegramClient:
    """Создаёт клиент Telethon исключительно с StringSession() в RAM."""
    return TelegramClient(
        StringSession(),
        settings.api_id,
        settings.api_hash,
        device_model="Telegram Recap Bot",
        system_version="Linux x64",
        app_version="2026.1",
        flood_sleep_threshold=45,
    )


async def safe_logout(client: Optional[TelegramClient]) -> bool:
    """Завершает сессию (auth.logOut), чтобы устройство исчезло из «Активных устройств»."""
    if client is None:
        return False
    logged_out = False
    try:
        if not client.is_connected():
            await client.connect()
        if await client.is_user_authorized():
            logged_out = bool(await client.log_out())
            logger.info("Сессия Telethon завершена (log_out=%s).", logged_out)
    except Exception as exc:
        logger.warning("Ошибка при вызове log_out(): %s", exc)
    finally:
        try:
            if client.is_connected():
                await client.disconnect()
        except Exception:
            pass
    return logged_out


async def safe_disconnect(client: Optional[TelegramClient]) -> None:
    if client is None:
        return
    try:
        if client.is_connected():
            await client.disconnect()
    except Exception:
        pass


def _format_user_name(entity: types.User) -> str:
    if getattr(entity, "deleted", False):
        return "Удалённый аккаунт"
    first = (getattr(entity, "first_name", None) or "").strip()
    last = (getattr(entity, "last_name", None) or "").strip()
    full = " ".join(part for part in (first, last) if part)
    if full:
        return full
    username = (getattr(entity, "username", None) or "").strip()
    return f"@{username}" if username else f"Пользователь {entity.id}"


def _is_human_private_user(entity: object, self_id: int) -> bool:
    if not isinstance(entity, types.User):
        return False
    if entity.id == self_id or getattr(entity, "is_self", False):
        return False
    if getattr(entity, "bot", False):
        return False
    if getattr(entity, "support", False) or entity.id in TELEGRAM_SERVICE_IDS:
        return False
    return True


def _extract_media_duration(doc: object) -> int:
    if doc is None:
        return 0
    for attr in getattr(doc, "attributes", None) or ():
        duration = getattr(attr, "duration", None)
        if isinstance(duration, (int, float)) and duration > 0:
            return int(duration)
    return 0


def _count_reactions(msg: types.Message) -> int:
    reactions = getattr(msg, "reactions", None)
    results = getattr(reactions, "results", None) if reactions else None
    if not results:
        return 0
    return sum(getattr(item, "count", 0) or 0 for item in results)


def _sanitize_snippet_text(raw_text: str) -> str:
    """Маскирует ссылки, телефоны, email, @username и длинные числа (коды/карты)."""
    cleaned = " ".join(raw_text.split())
    cleaned = _RE_URL.sub("[ссылка]", cleaned)
    cleaned = _RE_EMAIL.sub("[email]", cleaned)
    cleaned = _RE_USERNAME.sub("@[пользователь]", cleaned)
    cleaned = _RE_PHONE.sub("[телефон]", cleaned)
    cleaned = _RE_SECRET_NUM.sub(lambda m: "[код]" if len(m.group(0)) >= 5 else m.group(0), cleaned)
    if len(cleaned) > 190:
        cleaned = cleaned[:187].rstrip() + "..."
    return cleaned


def score_highlight_candidate(text: str, local_dt: datetime, reactions_count: int) -> tuple[float, str]:
    """Эвристически оценивает, насколько сообщение интересно для автоматического AI-разбора."""
    stripped = text.strip()
    if len(stripped) < 18 or len(stripped) > 450:
        return 0.0, ""
    if stripped.startswith(("http://", "https://", "/")):
        return 0.0, ""
    lowered = stripped.lower()
    if any(w in lowered for w in ("пароль", "password", "cvv", "pin-код", "пин-код", "код подтверждения")):
        return 0.0, ""

    score = 0.0
    reasons: list[str] = []

    if reactions_count > 0:
        score += 4.5 + min(reactions_count, 5) * 1.2
        reasons.append(f"реакций: {reactions_count}")
    if 75 <= len(stripped) <= 220:
        score += 2.2
        reasons.append("развёрнутая мысль")
    if stripped.count("!") >= 2:
        score += 2.0
        reasons.append("эмоциональный момент")
    elif stripped.count("?") >= 1 and len(stripped) >= 35:
        score += 1.4
        reasons.append("важный вопрос")
    if 0 <= local_dt.hour < 5:
        score += 1.6
        reasons.append("ночной разговор")
    if local_dt.month == 1 and local_dt.day <= 3:
        score += 1.8
        reasons.append("новогодний вайб")

    if not reasons:
        reasons.append("яркий фрагмент")
    return score, ", ".join(reasons[:2])


def analyze_dialog_timeline(timeline_asc: list[tuple[float, bool]]) -> tuple[list[float], int, int]:
    """Считает задержки ответов (в рамках 12ч) и кто чаще пишет первым после паузы 6ч+."""
    reply_deltas: list[float] = []
    init_total = 0
    init_outgoing = 0
    pending_incoming_ts: Optional[float] = None
    prev_ts: Optional[float] = None

    for ts, is_out in timeline_asc:
        if prev_ts is None or (ts - prev_ts) >= 6 * 3600:
            init_total += 1
            if is_out:
                init_outgoing += 1
        prev_ts = ts

        if not is_out:
            pending_incoming_ts = ts
        elif pending_incoming_ts is not None:
            diff = ts - pending_incoming_ts
            if 0 < diff <= 12 * 3600:
                reply_deltas.append(diff)
            pending_incoming_ts = None

    return reply_deltas, init_total, init_outgoing


def _compute_longest_streak(active_days: set[date]) -> int:
    if not active_days:
        return 0
    ordered = sorted(active_days)
    best = 1
    current = 1
    for prev_day, curr_day in zip(ordered, ordered[1:]):
        if (curr_day - prev_day).days == 1:
            current += 1
            best = max(best, current)
        else:
            current = 1
    return best


def _determine_archetype(
    total_messages: int,
    media: MediaStats,
    peak_hour: Optional[int],
    night_owl_ratio: float,
    median_reply_sec: Optional[float],
    avg_msg_len: float,
    longest_streak: int,
    busiest_day_count: int,
) -> tuple[str, str]:
    if total_messages == 0:
        return "Тихий наблюдатель", "В этом году личные чаты отдыхали, но впереди свежий старт."

    audio_total = media.voice + media.video_note
    audio_share = audio_total / total_messages
    sticker_share = media.sticker / total_messages

    if audio_total >= 200 or audio_share >= 0.14:
        return "Подкастер личных чатов", "Вы предпочитаете живой голос и кружки сухому тексту."
    if night_owl_ratio >= 20.0 or (peak_hour is not None and 0 <= peak_hour <= 4):
        return "Сова полуночи", "Главные диалоги и откровения у вас начинаются после полуночи."
    if median_reply_sec is not None and median_reply_sec <= 120:
        return "Молниеносный ответчик", "Вашей реакции можно позавидовать — сообщения не ждут ни минуты."
    if sticker_share >= 0.15:
        return "Повелитель стикеров", "Один точный стикер заменяет вам целый абзац текста."
    if peak_hour is not None and 6 <= peak_hour <= 10:
        return "Ранняя пташка", "Вы заряжаете чаты энергией с самого утра."
    if avg_msg_len >= 68:
        return "Мастер лонгридов", "Пишете обстоятельно, красиво и не мельчите по пустякам."
    if longest_streak >= 30 or busiest_day_count >= 350:
        return "Марафонец диалогов", "Стабильный ритм каждый день и мощные всплески общения."
    return "Душа переписок", "Гармоничный баланс текста, медиа и живого присутствия в чатах."


def finalize_year_stats(
    *,
    year: int,
    owner_name: str,
    owner_username: Optional[str],
    timezone_offset_hours: int,
    dialogs_scanned: int,
    dialog_summaries: list[DialogSummary],
    total_messages: int,
    outgoing_messages: int,
    incoming_messages: int,
    daily_counts: dict[date, int],
    hourly_distribution: list[int],
    monthly_counts: list[int],
    active_days: set[date],
    night_messages: int,
    total_text_chars: int,
    text_messages_count: int,
    media: MediaStats,
    all_reply_deltas: list[float],
    initiation_total: int,
    initiation_outgoing: int,
    ai_snippets_enabled: bool,
    ai_snippets: list[HighlightSnippet],
) -> YearStats:
    """Общая финальная агрегация метрик (используется и в Telethon-сборщике, и в парсере экспорта)."""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    september_cutoff = datetime(year, 9, 1, 0, 0, 0, tzinfo=tz)
    year_end_local = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz)

    for ds in dialog_summaries:
        ds.share_percent = (ds.total_messages / total_messages * 100.0) if total_messages > 0 else 0.0
        if ds.total_messages > 0:
            out_pct = ds.outgoing_messages / ds.total_messages * 100.0
            ds.symmetry_pct = max(0.0, 100.0 - abs(out_pct - 50.0) * 2.0)

    dialog_summaries.sort(key=lambda item: item.total_messages, reverse=True)
    top_contacts = dialog_summaries[:5]
    person_of_year = dialog_summaries[0] if dialog_summaries else None
    all_contact_names = [ds.name for ds in dialog_summaries]

    # Забытый чат: заметная активность в январе-июне, последнее сообщение до сентября
    forgotten_candidates = [
        ds for ds in dialog_summaries if ds.last_message_dt is not None and ds.last_message_dt < september_cutoff
    ]
    forgotten_chat: Optional[ForgottenChatInfo] = None
    if forgotten_candidates:
        strong = [ds for ds in forgotten_candidates if ds.first_half_messages >= 15]
        medium = [ds for ds in forgotten_candidates if ds.first_half_messages >= 5]
        weak = [ds for ds in forgotten_candidates if ds.first_half_messages >= 1]
        pool = strong or medium or weak
        if pool:
            chosen = max(pool, key=lambda item: (item.first_half_messages, item.total_messages))
            ref_date = datetime.now(tz)
            if ref_date.year != year:
                ref_date = year_end_local - timedelta(days=1)
            days_silent = max(1, (ref_date.date() - chosen.last_message_dt.date()).days)
            forgotten_chat = ForgottenChatInfo(
                name=chosen.name,
                total_messages=chosen.total_messages,
                first_half_messages=chosen.first_half_messages,
                last_message_dt=chosen.last_message_dt,
                days_silent=days_silent,
            )

    busiest_day, busiest_day_count = (
        max(daily_counts.items(), key=lambda kv: kv[1]) if daily_counts else (None, 0)
    )
    peak_hour = max(range(24), key=lambda h: hourly_distribution[h]) if any(hourly_distribution) else None
    peak_hour_count = hourly_distribution[peak_hour] if peak_hour is not None else 0

    median_reply_seconds = statistics.median(all_reply_deltas) if all_reply_deltas else None
    mean_reply_seconds = (sum(all_reply_deltas) / len(all_reply_deltas)) if all_reply_deltas else None

    fastest_reply_contact: Optional[tuple[str, float]] = None
    reply_candidates = [
        ds for ds in dialog_summaries if ds.median_reply_seconds is not None and ds.total_messages >= 20
    ]
    if reply_candidates:
        fastest = min(reply_candidates, key=lambda item: item.median_reply_seconds or float("inf"))
        if fastest.median_reply_seconds is not None:
            fastest_reply_contact = (fastest.name, fastest.median_reply_seconds)

    voice_partner: Optional[tuple[str, int]] = None
    voice_candidates = [ds for ds in dialog_summaries if ds.voice_circle_count > 0]
    if voice_candidates:
        best_voice = max(voice_candidates, key=lambda item: item.voice_circle_count)
        voice_partner = (best_voice.name, best_voice.voice_circle_count)

    night_partner: Optional[tuple[str, int]] = None
    night_cands = [ds for ds in dialog_summaries if ds.night_messages > 0]
    if night_cands:
        best_night = max(night_cands, key=lambda item: item.night_messages)
        night_partner = (best_night.name, best_night.night_messages)

    sticker_partner: Optional[tuple[str, int]] = None
    stk_cands = [ds for ds in dialog_summaries if ds.sticker_count > 0]
    if stk_cands:
        best_stk = max(stk_cands, key=lambda item: item.sticker_count)
        sticker_partner = (best_stk.name, best_stk.sticker_count)

    longread_partner: Optional[tuple[str, float]] = None
    lr_cands = [ds for ds in dialog_summaries if ds.total_messages >= 20 and ds.avg_text_length > 0] or [
        ds for ds in dialog_summaries if ds.total_messages >= 5 and ds.avg_text_length > 0
    ]
    if lr_cands:
        best_lr = max(lr_cands, key=lambda item: item.avg_text_length)
        longread_partner = (best_lr.name, best_lr.avg_text_length)

    most_balanced_partner: Optional[tuple[str, float]] = None
    bal_cands = [ds for ds in dialog_summaries if ds.total_messages >= 30] or [
        ds for ds in dialog_summaries if ds.total_messages >= 5
    ]
    if bal_cands:
        best_bal = max(bal_cands, key=lambda item: item.symmetry_pct)
        most_balanced_partner = (best_bal.name, best_bal.symmetry_pct)

    weekday_counts = [0] * 7
    for day, cnt in daily_counts.items():
        weekday_counts[day.weekday()] += cnt
    peak_weekday = max(range(7), key=lambda d: weekday_counts[d]) if any(weekday_counts) else None
    weekend_total = weekday_counts[5] + weekday_counts[6]
    weekend_ratio = (weekend_total / total_messages * 100.0) if total_messages > 0 else 0.0

    season_counts = {
        "Зима": monthly_counts[11] + monthly_counts[0] + monthly_counts[1],
        "Весна": monthly_counts[2] + monthly_counts[3] + monthly_counts[4],
        "Лето": monthly_counts[5] + monthly_counts[6] + monthly_counts[7],
        "Осень": monthly_counts[8] + monthly_counts[9] + monthly_counts[10],
    }

    longest_streak = _compute_longest_streak(active_days)
    night_owl_ratio = (night_messages / total_messages * 100.0) if total_messages > 0 else 0.0
    avg_message_length = (total_text_chars / text_messages_count) if text_messages_count > 0 else 0.0
    initiation_outgoing_pct = (
        (initiation_outgoing / initiation_total * 100.0) if initiation_total > 0 else None
    )

    archetype_title, archetype_desc = _determine_archetype(
        total_messages=total_messages,
        media=media,
        peak_hour=peak_hour,
        night_owl_ratio=night_owl_ratio,
        median_reply_sec=median_reply_seconds,
        avg_msg_len=avg_message_length,
        longest_streak=longest_streak,
        busiest_day_count=busiest_day_count,
    )

    return YearStats(
        year=year,
        owner_name=owner_name,
        owner_username=owner_username,
        timezone_offset_hours=timezone_offset_hours,
        dialogs_scanned=dialogs_scanned,
        dialogs_with_messages=len(dialog_summaries),
        total_messages=total_messages,
        outgoing_messages=outgoing_messages,
        incoming_messages=incoming_messages,
        person_of_year=person_of_year,
        top_contacts=top_contacts,
        all_contact_names=all_contact_names,
        forgotten_chat=forgotten_chat,
        busiest_day=busiest_day,
        busiest_day_count=busiest_day_count,
        peak_hour=peak_hour,
        peak_hour_count=peak_hour_count,
        hourly_distribution=hourly_distribution,
        monthly_counts=monthly_counts,
        media=media,
        median_reply_seconds=median_reply_seconds,
        mean_reply_seconds=mean_reply_seconds,
        reply_samples_count=len(all_reply_deltas),
        fastest_reply_contact=fastest_reply_contact,
        voice_partner=voice_partner,
        longest_streak_days=longest_streak,
        night_owl_ratio=night_owl_ratio,
        avg_message_length=avg_message_length,
        initiation_outgoing_pct=initiation_outgoing_pct,
        archetype_title=archetype_title,
        archetype_desc=archetype_desc,
        weekday_counts=weekday_counts,
        peak_weekday=peak_weekday,
        weekend_ratio=weekend_ratio,
        season_counts=season_counts,
        night_partner=night_partner,
        sticker_partner=sticker_partner,
        longread_partner=longread_partner,
        most_balanced_partner=most_balanced_partner,
        ai_snippets_enabled=ai_snippets_enabled,
        ai_snippets=ai_snippets,
    )


async def run_qr_auth(
    client: TelegramClient,
    on_qr_image: Callable[[bytes, int, int], Awaitable[None]],
    max_attempts: int = 4,
) -> tuple[bool, Optional[types.User]]:
    """Выполняет QR-авторизацию с автообновлением кода. Возвращает (needs_2fa, user)."""
    await client.connect()
    qr_login = await client.qr_login()

    for attempt in range(1, max_attempts + 1):
        resp = getattr(qr_login, "_resp", None)
        if isinstance(resp, types.auth.LoginTokenSuccess):
            user = resp.authorization.user
            await client._on_login(user)
            return False, user

        qr_bytes = generate_qr_png(qr_login.url)
        await on_qr_image(qr_bytes, attempt, max_attempts)

        now_utc = datetime.now(timezone.utc)
        expires = qr_login.expires
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        wait_seconds = max(15.0, min(32.0, (expires - now_utc).total_seconds()))

        try:
            user = await qr_login.wait(timeout=wait_seconds)
            return False, user
        except errors.SessionPasswordNeededError:
            return True, None
        except asyncio.TimeoutError:
            if attempt >= max_attempts:
                raise
            try:
                await qr_login.recreate()
            except errors.SessionPasswordNeededError:
                return True, None

    raise asyncio.TimeoutError("Время ожидания сканирования QR-кода истекло.")


def normalize_phone_number(raw_phone: str) -> str:
    """Нормализует введённый номер телефона к формату E.164 (+...)."""
    stripped = (raw_phone or "").strip()
    has_plus = stripped.startswith("+")
    digits = "".join(ch for ch in stripped if ch.isdigit())
    if not digits or len(digits) < 7 or len(digits) > 15:
        raise ValueError("Введите корректный номер телефона с кодом страны (например, +79991234567).")
    if not has_plus and len(digits) == 11 and digits.startswith("89"):
        digits = "7" + digits[1:]
    return f"+{digits}"


def mask_phone_display(phone: str) -> str:
    """Возвращает частично скрытый номер для отображения в интерфейсе."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) <= 4:
        return phone
    return f"+{digits[:2]} ••• •• {digits[-4:-2]} {digits[-2:]}"


def describe_sent_code_type(sent: types.auth.SentCode) -> str:
    """Понятная подсказка, куда Telegram отправил код входа."""
    sent_type = getattr(sent, "type", None)
    if isinstance(sent_type, types.auth.SentCodeTypeApp):
        return "Код отправлен в чат «Telegram» (служебные уведомления)."
    if isinstance(sent_type, types.auth.SentCodeTypeSms):
        return "Код отправлен по SMS на ваш номер."
    if isinstance(sent_type, (types.auth.SentCodeTypeCall, types.auth.SentCodeTypeFlashCall)):
        return "Вам поступит звонок от Telegram — введите продиктованные цифры."
    if isinstance(sent_type, types.auth.SentCodeTypeMissedCall):
        return "Вам позвонит Telegram — введите последние цифры номера."
    return "Код подтверждения отправлен в Telegram."


async def start_phone_auth(client: TelegramClient, phone: str) -> types.auth.SentCode:
    """Запрашивает код подтверждения входа в Telegram по номеру телефона."""
    if not client.is_connected():
        await client.connect()
    return await client.send_code_request(phone)


async def complete_phone_code_auth(
    client: TelegramClient,
    phone: str,
    code: str,
    phone_code_hash: str,
) -> tuple[bool, Optional[types.User]]:
    """Подтверждает код входа по номеру. Возвращает (needs_2fa, user)."""
    try:
        user = await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        return False, user
    except errors.SessionPasswordNeededError:
        return True, None


async def collect_year_stats(
    client: TelegramClient,
    settings: Settings,
    timezone_offset_hours: Optional[int] = None,
    collect_ai_snippets: bool = True,
    progress_callback: Optional[Callable[[int, int, int], Awaitable[None]]] = None,
    status_callback: Optional[Callable[[str], Awaitable[None]]] = None,
) -> YearStats:
    """Собирает статистику за целевой год по всем живым личным чатам."""
    tz_hours = settings.timezone_offset_hours if timezone_offset_hours is None else timezone_offset_hours
    tz = timezone(timedelta(hours=tz_hours))
    year = settings.year

    year_start_utc = datetime(year, 1, 1, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    year_end_utc = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)

    me = await client.get_me()
    if me is None:
        raise RuntimeError("Не удалось получить профиль авторизованного пользователя.")

    owner_name = _format_user_name(me)
    owner_username = getattr(me, "username", None)

    target_dialogs: list[types.User] = []
    seen_ids: set[int] = set()

    iter_dialogs_fn = client.iter_dialogs
    supports_folder = "folder" in inspect.signature(iter_dialogs_fn).parameters
    folders_to_scan: tuple[Optional[int], ...] = (0, 1) if supports_folder else (None,)

    for folder_id in folders_to_scan:
        dialog_retries = 0
        while True:
            try:
                async_iter = iter_dialogs_fn(folder=folder_id) if folder_id is not None else iter_dialogs_fn()
                async for dialog in async_iter:
                    dialog_dt = getattr(dialog, "date", None)
                    if dialog_dt is not None:
                        dialog_dt_utc = dialog_dt if dialog_dt.tzinfo else dialog_dt.replace(tzinfo=timezone.utc)
                        if dialog_dt_utc < year_start_utc:
                            # Закреплённые старые чаты пропускаем, на первом незакреплённом старше года выходим
                            if not getattr(dialog, "pinned", False):
                                break
                            continue

                    entity = getattr(dialog, "entity", None)
                    if not _is_human_private_user(entity, me.id) or entity.id in seen_ids:
                        continue

                    seen_ids.add(entity.id)
                    target_dialogs.append(entity)
                    if status_callback and len(target_dialogs) % 25 == 0:
                        await status_callback(f"Найдено личных диалогов за {year}: {len(target_dialogs)}...")
                    if settings.max_dialogs > 0 and len(target_dialogs) >= settings.max_dialogs:
                        break
                break
            except errors.FloodWaitError as flood:
                dialog_retries += 1
                wait_sec = min(flood.seconds + 1, 600)
                if flood.seconds > 600 or dialog_retries > 20:
                    raise
                if status_callback:
                    await status_callback(f"Пауза Telegram ({wait_sec} сек) при чтении списка диалогов...")
                await asyncio.sleep(wait_sec)
        if settings.max_dialogs > 0 and len(target_dialogs) >= settings.max_dialogs:
            break

    total_dialogs = len(target_dialogs)
    if progress_callback:
        await progress_callback(0, total_dialogs, 0)

    total_messages = 0
    outgoing_messages = 0
    incoming_messages = 0
    daily_counts: dict[date, int] = {}
    hourly_distribution = [0] * 24
    monthly_counts = [0] * 12
    active_days: set[date] = set()
    night_messages = 0
    total_text_chars = 0
    text_messages_count = 0
    media = MediaStats()
    all_reply_deltas: list[float] = []
    initiation_total = 0
    initiation_outgoing = 0

    dialog_summaries: list[DialogSummary] = []
    snippet_heap: list[tuple[float, int, HighlightSnippet]] = []
    snippet_seq = 0
    flood_lock = asyncio.Lock()
    flood_waves = 0
    flood_cooldown_until = 0.0
    adaptive_wait_time = 0.12 if total_dialogs > 60 else 0.08
    abort_scan = False
    fatal_flood: Optional[errors.FloodWaitError] = None

    done_dialogs = 0
    live_messages = 0
    last_progress_ts = 0.0
    sem = asyncio.Semaphore(2)

    async def _maybe_progress(force: bool = False) -> None:
        nonlocal last_progress_ts
        if not progress_callback:
            return
        now = time.monotonic()
        if not force and (now - last_progress_ts) < 1.0:
            return
        last_progress_ts = now
        await progress_callback(done_dialogs, total_dialogs, live_messages)

    async def _scan_dialog(idx: int, entity: types.User):
        nonlocal flood_waves, flood_cooldown_until, adaptive_wait_time, abort_scan, fatal_flood, done_dialogs, live_messages
        async with sem:
            if abort_scan:
                return None

            now = time.monotonic()
            if now < flood_cooldown_until:
                await asyncio.sleep(flood_cooldown_until - now)
            if abort_scan:
                return None

            chat_name = _format_user_name(entity)
            chat_alias = f"Собеседник #{idx}"

            d_total = 0
            d_out = 0
            d_in = 0
            d_first_half = 0
            d_latest_dt: Optional[datetime] = None
            d_voice_circle = 0
            d_stickers = 0
            d_night = 0
            d_chars = 0
            d_text_cnt = 0
            d_timeline: list[tuple[float, bool]] = []
            d_best_snippet: Optional[tuple[float, HighlightSnippet]] = None

            d_daily: dict[date, int] = {}
            d_hourly = [0] * 24
            d_monthly = [0] * 12
            d_active_days: set[date] = set()
            d_media = MediaStats()

            msg_limit = settings.max_messages_per_dialog if settings.max_messages_per_dialog > 0 else None
            msg_iter = client.iter_messages(
                entity,
                offset_date=year_end_utc,
                limit=msg_limit,
                wait_time=adaptive_wait_time,
            )

            processed_in_chat = 0
            last_seen_id = 0
            dialog_retries = 0
            retry_chat = True
            while retry_chat and not abort_scan:
                retry_chat = False
                try:
                    async for msg in msg_iter:
                        if msg.date is None:
                            continue
                        msg_dt_utc = msg.date if msg.date.tzinfo else msg.date.replace(tzinfo=timezone.utc)
                        if msg_dt_utc < year_start_utc:
                            break
                        if msg_dt_utc >= year_end_utc:
                            continue
                        if isinstance(msg, types.MessageService) or getattr(msg, "action", None) is not None:
                            continue

                        last_seen_id = msg.id
                        local_dt = msg_dt_utc.astimezone(tz)
                        is_out = bool(getattr(msg, "out", False))

                        if d_latest_dt is None:
                            d_latest_dt = local_dt

                        d_total += 1
                        live_messages += 1
                        if is_out:
                            d_out += 1
                        else:
                            d_in += 1

                        if 1 <= local_dt.month <= 6:
                            d_first_half += 1

                        msg_day = local_dt.date()
                        d_daily[msg_day] = d_daily.get(msg_day, 0) + 1
                        d_active_days.add(msg_day)
                        d_hourly[local_dt.hour] += 1
                        d_monthly[local_dt.month - 1] += 1
                        if 0 <= local_dt.hour < 6:
                            d_night += 1

                        raw_text = getattr(msg, "raw_text", None) or ""
                        if raw_text:
                            tlen = len(raw_text)
                            d_chars += tlen
                            d_text_cnt += 1

                        # Проверка web_preview исключена через MessageMediaPhoto, чтобы ссылки с превью не считались фото
                        if msg.voice:
                            d_media.voice += 1
                            d_voice_circle += 1
                            d_media.voice_duration_sec += _extract_media_duration(msg.voice)
                        elif msg.video_note:
                            d_media.video_note += 1
                            d_voice_circle += 1
                            d_media.video_note_duration_sec += _extract_media_duration(msg.video_note)
                        elif msg.sticker:
                            d_media.sticker += 1
                            d_stickers += 1
                        elif isinstance(getattr(msg, "media", None), types.MessageMediaPhoto):
                            d_media.photo += 1
                        elif msg.gif:
                            d_media.gif += 1
                        elif msg.video:
                            d_media.video += 1

                        d_timeline.append((msg_dt_utc.timestamp(), is_out))

                        if collect_ai_snippets and settings.ai_snippets_limit > 0 and raw_text:
                            reactions_cnt = _count_reactions(msg)
                            score, reason = score_highlight_candidate(raw_text, local_dt, reactions_cnt)
                            if score > 0:
                                safe_text = _sanitize_snippet_text(raw_text)
                                if safe_text:
                                    snippet = HighlightSnippet(
                                        speaker_alias="Вы" if is_out else chat_alias,
                                        chat_alias=chat_alias,
                                        date_label=format_ru_date(local_dt, include_year=False),
                                        reason=reason,
                                        text=safe_text,
                                        reactions_count=reactions_cnt,
                                        score=score,
                                    )
                                    if d_best_snippet is None or score > d_best_snippet[0]:
                                        d_best_snippet = (score, snippet)

                        processed_in_chat += 1
                        if processed_in_chat % 250 == 0:
                            await _maybe_progress()

                except errors.FloodWaitError as flood:
                    wait_sec = flood.seconds + 1
                    async with flood_lock:
                        now_m = time.monotonic()
                        if now_m >= flood_cooldown_until:
                            flood_waves += 1
                            flood_cooldown_until = now_m + min(wait_sec, 600)
                        adaptive_wait_time = min(0.45, max(adaptive_wait_time + 0.06, 0.22))
                        wave = flood_waves
                    dialog_retries += 1
                    logger.warning("FloodWaitError (%d/%d, волна %d): ждём %s сек.", idx, total_dialogs, wave, wait_sec)
                    if flood.seconds > 600 or wave > 40 or dialog_retries > 20:
                        fatal_flood = flood
                        abort_scan = True
                        break
                    if status_callback:
                        await status_callback(
                            f"Пауза Telegram ({min(wait_sec, 600)} сек), затем продолжу: {done_dialogs} из {total_dialogs} ({format_number(live_messages)} сообщ.)"
                        )
                    sleep_for = max(0.1, flood_cooldown_until - time.monotonic())
                    await asyncio.sleep(sleep_for)
                    remaining = (
                        max(0, settings.max_messages_per_dialog - processed_in_chat)
                        if settings.max_messages_per_dialog > 0
                        else None
                    )
                    if (remaining is None or remaining > 0) and not abort_scan:
                        if last_seen_id > 0:
                            msg_iter = client.iter_messages(entity, offset_id=last_seen_id, limit=remaining, wait_time=adaptive_wait_time)
                        else:
                            msg_iter = client.iter_messages(entity, offset_date=year_end_utc, limit=remaining, wait_time=adaptive_wait_time)
                        retry_chat = True
                except (asyncio.TimeoutError, errors.TimedOutError, errors.ServerError) as net_err:
                    dialog_retries += 1
                    if dialog_retries <= 4 and not abort_scan:
                        logger.warning("Временный таймаут в диалоге %d (%s), повтор #%d...", idx, net_err, dialog_retries)
                        await asyncio.sleep(min(1.5 * dialog_retries, 6.0))
                        remaining = (
                            max(0, settings.max_messages_per_dialog - processed_in_chat)
                            if settings.max_messages_per_dialog > 0
                            else None
                        )
                        if remaining is None or remaining > 0:
                            if last_seen_id > 0:
                                msg_iter = client.iter_messages(entity, offset_id=last_seen_id, limit=remaining, wait_time=adaptive_wait_time)
                            else:
                                msg_iter = client.iter_messages(entity, offset_date=year_end_utc, limit=remaining, wait_time=adaptive_wait_time)
                            retry_chat = True
                    else:
                        logger.warning("Превышено число повторов в диалоге %d: %s", idx, net_err)
                except errors.RPCError as rpc_err:
                    logger.warning("RPCError в диалоге %d: %s", idx, rpc_err)

            d_reply_deltas: list[float] = []
            init_t = 0
            init_o = 0
            if d_timeline:
                d_timeline.reverse()
                d_reply_deltas, init_t, init_o = analyze_dialog_timeline(d_timeline)

            done_dialogs += 1
            await _maybe_progress(force=(done_dialogs == total_dialogs))
            if settings.request_pause_sec > 0 and not abort_scan:
                await asyncio.sleep(settings.request_pause_sec)

            summary = (
                DialogSummary(
                    name=chat_name,
                    total_messages=d_total,
                    outgoing_messages=d_out,
                    incoming_messages=d_in,
                    first_half_messages=d_first_half,
                    last_message_dt=d_latest_dt,
                    median_reply_seconds=statistics.median(d_reply_deltas) if len(d_reply_deltas) >= 3 else None,
                    voice_circle_count=d_voice_circle,
                    avg_text_length=(d_chars / d_text_cnt) if d_text_cnt > 0 else 0.0,
                    night_messages=d_night,
                    sticker_count=d_stickers,
                )
                if d_total > 0
                else None
            )
            return (
                d_total,
                d_out,
                d_in,
                d_daily,
                d_hourly,
                d_monthly,
                d_active_days,
                d_night,
                d_chars,
                d_text_cnt,
                d_media,
                d_reply_deltas,
                init_t,
                init_o,
                summary,
                d_best_snippet,
            )

    dialog_results = await asyncio.gather(*(_scan_dialog(idx, ent) for idx, ent in enumerate(target_dialogs, start=1)))

    for res in dialog_results:
        if res is None:
            continue
        (
            d_total,
            d_out,
            d_in,
            d_daily,
            d_hourly,
            d_monthly,
            d_active_days,
            d_night,
            d_chars,
            d_text_cnt,
            d_media,
            d_reply_deltas,
            init_t,
            init_o,
            summary,
            d_best_snippet,
        ) = res
        total_messages += d_total
        outgoing_messages += d_out
        incoming_messages += d_in
        for day_k, day_v in d_daily.items():
            daily_counts[day_k] = daily_counts.get(day_k, 0) + day_v
        active_days.update(d_active_days)
        for h in range(24):
            hourly_distribution[h] += d_hourly[h]
        for m_i in range(12):
            monthly_counts[m_i] += d_monthly[m_i]
        night_messages += d_night
        total_text_chars += d_chars
        text_messages_count += d_text_cnt
        media.voice += d_media.voice
        media.video_note += d_media.video_note
        media.photo += d_media.photo
        media.sticker += d_media.sticker
        media.video += d_media.video
        media.gif += d_media.gif
        media.voice_duration_sec += d_media.voice_duration_sec
        media.video_note_duration_sec += d_media.video_note_duration_sec
        all_reply_deltas.extend(d_reply_deltas)
        initiation_total += init_t
        initiation_outgoing += init_o
        if summary is not None:
            dialog_summaries.append(summary)
        if d_best_snippet is not None and collect_ai_snippets:
            score, snippet = d_best_snippet
            snippet_seq += 1
            if len(snippet_heap) < settings.ai_snippets_limit:
                heapq.heappush(snippet_heap, (score, snippet_seq, snippet))
            elif score > snippet_heap[0][0]:
                heapq.heapreplace(snippet_heap, (score, snippet_seq, snippet))

    if fatal_flood is not None:
        raise fatal_flood

    sorted_snippets = [item[2] for item in sorted(snippet_heap, key=lambda x: x[0], reverse=True)]
    return finalize_year_stats(
        year=year,
        owner_name=owner_name,
        owner_username=owner_username,
        timezone_offset_hours=tz_hours,
        dialogs_scanned=total_dialogs,
        dialog_summaries=dialog_summaries,
        total_messages=total_messages,
        outgoing_messages=outgoing_messages,
        incoming_messages=incoming_messages,
        daily_counts=daily_counts,
        hourly_distribution=hourly_distribution,
        monthly_counts=monthly_counts,
        active_days=active_days,
        night_messages=night_messages,
        total_text_chars=total_text_chars,
        text_messages_count=text_messages_count,
        media=media,
        all_reply_deltas=all_reply_deltas,
        initiation_total=initiation_total,
        initiation_outgoing=initiation_outgoing,
        ai_snippets_enabled=collect_ai_snippets,
        ai_snippets=sorted_snippets,
    )
