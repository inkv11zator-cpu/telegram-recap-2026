"""Потоковый парсер выгрузки истории чатов Telegram Desktop (result.json / .zip) в оперативной памяти."""

from __future__ import annotations

import array
import io
import statistics
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, BinaryIO, Optional, Union

import ijson

from config import Settings
from stats_collector import (
    DialogSummary,
    HighlightSnippet,
    MediaStats,
    YearStats,
    _sanitize_snippet_text,
    analyze_dialog_timeline,
    finalize_year_stats,
    format_ru_date,
    score_highlight_candidate,
)

# Потоковый парсер читает несжатые JSON-блоки без загрузки целиком в RAM,
# поэтому безопасный потолок установлен с большим запасом для многолетних архивов.
MAX_ZIP_JSON_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB суммарного распакованного JSON
MAX_ZIP_FILES = 10_000


class ExportParseError(ValueError):
    """Ошибка формата или чтения выгрузки Telegram Desktop."""


@dataclass(slots=True)
class _SenderBucket:
    count: int = 0
    first_half: int = 0
    night: int = 0
    chars: int = 0
    text_cnt: int = 0
    latest_ts: float = 0.0
    voice: int = 0
    video_note: int = 0
    sticker: int = 0
    photo: int = 0
    video: int = 0
    gif: int = 0
    voice_duration_sec: int = 0
    video_note_duration_sec: int = 0
    daily: dict[date, int] = field(default_factory=dict)
    hourly: list[int] = field(default_factory=lambda: [0] * 24)
    monthly: list[int] = field(default_factory=lambda: [0] * 12)


@dataclass(slots=True)
class _CompactExportMsg:
    ts: float
    sender_idx: int
    local_dt: datetime
    text_len: int
    media_kind: Optional[str]
    duration_sec: int


@dataclass(slots=True)
class _ChatAccumulator:
    chat_id: Optional[int]
    chat_name: str
    senders: list[tuple[str, str]] = field(default_factory=list)
    sender_to_idx: dict[tuple[str, str], int] = field(default_factory=dict)
    buckets: list[_SenderBucket] = field(default_factory=list)
    timeline_ts: array.array = field(default_factory=lambda: array.array("d"))
    timeline_sender: array.array = field(default_factory=lambda: array.array("H"))
    latest_ts: float = 0.0
    best_snippet: Optional[tuple[float, int, str, str, str, int]] = None  # (score, sender_idx, date_label, reason, safe_txt, reactions)
    # Используется только если вручную задан MAX_MESSAGES_PER_DIALOG > 0
    capped_msgs: Optional[list[_CompactExportMsg]] = None

    def get_sender_idx(self, from_id: str, from_name: str) -> int:
        key = (from_id, from_name)
        idx = self.sender_to_idx.get(key)
        if idx is None:
            idx = len(self.senders)
            self.senders.append(key)
            self.sender_to_idx[key] = idx
            self.buckets.append(_SenderBucket())
        return idx

    def record_message(
        self,
        *,
        dt_utc: datetime,
        local_dt: datetime,
        from_id: str,
        from_name: str,
        text: str,
        media_kind: Optional[str],
        duration_sec: int,
        reactions_count: int,
        collect_ai_snippets: bool,
        ai_snippets_limit: int,
        keep_raw_for_cap: bool,
    ) -> None:
        ts = dt_utc.timestamp()
        s_idx = self.get_sender_idx(from_id, from_name)

        if ts > self.latest_ts:
            self.latest_ts = ts

        if keep_raw_for_cap:
            if self.capped_msgs is None:
                self.capped_msgs = []
            self.capped_msgs.append(
                _CompactExportMsg(
                    ts=ts,
                    sender_idx=s_idx,
                    local_dt=local_dt,
                    text_len=len(text),
                    media_kind=media_kind,
                    duration_sec=duration_sec,
                )
            )
        else:
            b = self.buckets[s_idx]
            b.count += 1
            if ts > b.latest_ts:
                b.latest_ts = ts
            if 1 <= local_dt.month <= 6:
                b.first_half += 1
            if 0 <= local_dt.hour < 6:
                b.night += 1
            if text:
                b.chars += len(text)
                b.text_cnt += 1
            msg_day = local_dt.date()
            b.daily[msg_day] = b.daily.get(msg_day, 0) + 1
            b.hourly[local_dt.hour] += 1
            b.monthly[local_dt.month - 1] += 1

            if media_kind == "voice":
                b.voice += 1
                b.voice_duration_sec += duration_sec
            elif media_kind == "video_note":
                b.video_note += 1
                b.video_note_duration_sec += duration_sec
            elif media_kind == "sticker":
                b.sticker += 1
            elif media_kind == "photo":
                b.photo += 1
            elif media_kind == "gif":
                b.gif += 1
            elif media_kind == "video":
                b.video += 1

            self.timeline_ts.append(ts)
            self.timeline_sender.append(s_idx)

        if collect_ai_snippets and ai_snippets_limit > 0 and text:
            score, reason = score_highlight_candidate(text, local_dt, reactions_count)
            if score > 0 and (self.best_snippet is None or score > self.best_snippet[0]):
                safe_txt = _sanitize_snippet_text(text)
                if safe_txt:
                    self.best_snippet = (
                        score,
                        s_idx,
                        format_ru_date(local_dt, include_year=False),
                        reason,
                        safe_txt,
                        reactions_count,
                    )


class _JsonStreamAdapter:
    """Стримит байты напрямую в ijson, убирает UTF-8 BOM и контролирует лимит байт."""

    def __init__(self, inner: BinaryIO, budget: list[int]) -> None:
        self._inner = inner
        self._budget = budget
        self._first = True

    def read(self, n: int = -1) -> bytes:
        chunk = self._inner.read(n)
        if not chunk:
            return chunk
        if self._first:
            self._first = False
            if chunk.startswith(b"\xef\xbb\xbf"):
                chunk = chunk[3:]
        if chunk:
            self._budget[0] -= len(chunk)
            if self._budget[0] < 0:
                raise ExportParseError("Слишком большой суммарный объём распакованных JSON-файлов (лимит 2 ГБ).")
        return chunk


@dataclass(slots=True)
class _OwnerAccumulator:
    owner_id: Optional[int] = None
    first_name: str = ""
    last_name: str = ""
    username: Optional[str] = None
    personal_chats_seen: int = 0

    @property
    def full_name(self) -> Optional[str]:
        full = " ".join(p for p in (self.first_name, self.last_name) if p)
        return full or None


def _parse_dt_fields(
    unix_raw: Any,
    date_str: Optional[str],
    local_tz: timezone,
) -> Optional[datetime]:
    if unix_raw is not None:
        try:
            return datetime.fromtimestamp(int(unix_raw), tz=timezone.utc)
        except (ValueError, TypeError, OSError):
            pass

    if date_str:
        try:
            dt = datetime.fromisoformat(date_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=local_tz)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def _stream_single_json(
    stream: BinaryIO,
    budget: list[int],
    owner: _OwnerAccumulator,
    merged_chats: dict[str, _ChatAccumulator],
    year_start_utc: datetime,
    year_end_utc: datetime,
    local_tz: timezone,
    collect_ai_snippets: bool,
    ai_snippets_limit: int,
    keep_raw_for_cap: bool,
) -> None:
    year_start_ts = year_start_utc.timestamp()
    year_end_ts = year_end_utc.timestamp()

    adapted = _JsonStreamAdapter(stream, budget)

    # Состояние текущего чата (либо внутри chats.list.item, либо корневой single-chat)
    in_list_chat = False
    list_chat_skip = False
    chat_type: Optional[str] = None
    chat_id: Optional[int] = None
    chat_name: str = ""
    chat_msgs_pending: Optional[list[tuple[Any, ...]]] = None

    # Для корневого single-chat экспорта
    root_has_chats_list = False
    root_type: Optional[str] = None
    root_id: Optional[int] = None
    root_name: str = ""
    root_msgs_pending: list[tuple[Any, ...]] = []

    # Состояние текущего сообщения
    in_msg = False
    msg_prefix = ""
    m_skip = False
    m_type: Optional[str] = None
    m_unix: Any = None
    m_date_str: Optional[str] = None
    m_from_id: str = ""
    m_from_name: str = ""
    m_media_type: Optional[str] = None
    m_duration: int = 0
    m_has_photo = False
    m_reactions = 0
    m_text_parts: list[str] = []

    def _get_or_create_chat(cid: Optional[int], cname: str) -> _ChatAccumulator:
        clean_name = (cname or "").strip() or f"Собеседник {len(merged_chats) + 1}"
        key = str(cid) if cid is not None else f"name:{clean_name}"
        acc = merged_chats.get(key)
        if acc is None:
            acc = _ChatAccumulator(chat_id=cid, chat_name=clean_name)
            merged_chats[key] = acc
        elif acc.chat_name.startswith("Собеседник ") and clean_name and not clean_name.startswith("Собеседник "):
            acc.chat_name = clean_name
        return acc

    def _flush_pending_to_acc(acc: _ChatAccumulator, items: list[tuple[Any, ...]]) -> None:
        for dt_utc, ldt, fid, fname, txt, mkind, dur, rcnt in items:
            acc.record_message(
                dt_utc=dt_utc,
                local_dt=ldt,
                from_id=fid,
                from_name=fname,
                text=txt,
                media_kind=mkind,
                duration_sec=dur,
                reactions_count=rcnt,
                collect_ai_snippets=collect_ai_snippets,
                ai_snippets_limit=ai_snippets_limit,
                keep_raw_for_cap=keep_raw_for_cap,
            )

    def _finalize_message(is_list_mode: bool) -> None:
        nonlocal in_msg
        in_msg = False
        if m_skip or m_type != "message":
            return
        dt_utc = _parse_dt_fields(m_unix, m_date_str, local_tz)
        if dt_utc is None or dt_utc < year_start_utc or dt_utc >= year_end_utc:
            return
        local_dt = dt_utc.astimezone(local_tz)
        text_str = "".join(m_text_parts) if m_text_parts else ""
        mkind: Optional[str] = None
        dur = 0
        if m_media_type == "voice_message":
            mkind = "voice"
            dur = max(0, m_duration)
        elif m_media_type == "video_message":
            mkind = "video_note"
            dur = max(0, m_duration)
        elif m_media_type == "sticker":
            mkind = "sticker"
        elif m_media_type == "animation":
            mkind = "gif"
        elif m_media_type == "video_file":
            mkind = "video"
        elif m_has_photo:
            mkind = "photo"

        if is_list_mode:
            if chat_type == "personal_chat" and chat_id is not None:
                acc = _get_or_create_chat(chat_id, chat_name)
                if chat_msgs_pending:
                    _flush_pending_to_acc(acc, chat_msgs_pending)
                    chat_msgs_pending.clear()
                acc.record_message(
                    dt_utc=dt_utc,
                    local_dt=local_dt,
                    from_id=m_from_id,
                    from_name=m_from_name,
                    text=text_str,
                    media_kind=mkind,
                    duration_sec=dur,
                    reactions_count=m_reactions,
                    collect_ai_snippets=collect_ai_snippets,
                    ai_snippets_limit=ai_snippets_limit,
                    keep_raw_for_cap=keep_raw_for_cap,
                )
            elif (chat_type is None or chat_type == "personal_chat") and chat_msgs_pending is not None:
                chat_msgs_pending.append((dt_utc, local_dt, m_from_id, m_from_name, text_str, mkind, dur, m_reactions))
        else:
            if root_type == "personal_chat" and root_id is not None:
                acc = _get_or_create_chat(root_id, root_name)
                if root_msgs_pending:
                    _flush_pending_to_acc(acc, root_msgs_pending)
                    root_msgs_pending.clear()
                acc.record_message(
                    dt_utc=dt_utc,
                    local_dt=local_dt,
                    from_id=m_from_id,
                    from_name=m_from_name,
                    text=text_str,
                    media_kind=mkind,
                    duration_sec=dur,
                    reactions_count=m_reactions,
                    collect_ai_snippets=collect_ai_snippets,
                    ai_snippets_limit=ai_snippets_limit,
                    keep_raw_for_cap=keep_raw_for_cap,
                )
            elif root_type is None or root_type == "personal_chat":
                root_msgs_pending.append((dt_utc, local_dt, m_from_id, m_from_name, text_str, mkind, dur, m_reactions))

    root_started = False
    try:
        parser = ijson.parse(adapted, buf_size=131072)
        for prefix, event, value in parser:
            if not root_started:
                root_started = True
                if prefix == "" and event != "start_map":
                    raise ExportParseError("Неожиданная структура JSON: ожидался корневой объект экспорта Telegram Desktop.")

            # Закрытие или обработка текущего сообщения
            if in_msg:
                if prefix == msg_prefix and event == "end_map":
                    _finalize_message(is_list_mode=in_list_chat)
                    continue
                if m_skip:
                    continue

                if prefix == f"{msg_prefix}.type":
                    m_type = value if isinstance(value, str) else None
                    if m_type != "message":
                        m_skip = True
                elif prefix == f"{msg_prefix}.date_unixtime":
                    m_unix = value
                    try:
                        ts_val = int(value)
                        if ts_val < year_start_ts or ts_val >= year_end_ts:
                            m_skip = True
                    except (ValueError, TypeError):
                        pass
                elif prefix == f"{msg_prefix}.date":
                    m_date_str = value if isinstance(value, str) else None
                elif prefix == f"{msg_prefix}.from_id":
                    m_from_id = str(value or "")
                elif prefix == f"{msg_prefix}.from":
                    m_from_name = str(value or "").strip()
                elif prefix == f"{msg_prefix}.media_type":
                    m_media_type = value if isinstance(value, str) else None
                elif prefix == f"{msg_prefix}.duration_seconds":
                    if isinstance(value, (int, float)):
                        m_duration = int(value)
                elif prefix == f"{msg_prefix}.photo":
                    m_has_photo = bool(value)
                elif prefix == f"{msg_prefix}.reactions.item.count":
                    if isinstance(value, int) and value > 0:
                        m_reactions += value
                elif prefix in (f"{msg_prefix}.text", f"{msg_prefix}.text.item", f"{msg_prefix}.text.item.text") and event == "string":
                    if value:
                        m_text_parts.append(value)
                continue

            # Закрытие / чтение метаданных чата в chats.list.item
            if in_list_chat:
                if prefix == "chats.list.item" and event == "end_map":
                    if chat_type == "personal_chat":
                        owner.personal_chats_seen += 1
                        acc = _get_or_create_chat(chat_id, chat_name)
                        if chat_msgs_pending:
                            _flush_pending_to_acc(acc, chat_msgs_pending)
                    in_list_chat = False
                    chat_msgs_pending = None
                    continue

                if list_chat_skip:
                    continue

                if prefix == "chats.list.item.type":
                    chat_type = value if isinstance(value, str) else None
                    if chat_type != "personal_chat":
                        list_chat_skip = True
                        chat_msgs_pending = None
                elif prefix == "chats.list.item.id" and isinstance(value, int):
                    chat_id = value
                elif prefix == "chats.list.item.name":
                    chat_name = str(value or "").strip()
                elif prefix == "chats.list.item.messages.item" and event == "start_map":
                    in_msg = True
                    msg_prefix = "chats.list.item.messages.item"
                    m_skip = False
                    m_type = None
                    m_unix = None
                    m_date_str = None
                    m_from_id = ""
                    m_from_name = ""
                    m_media_type = None
                    m_duration = 0
                    m_has_photo = False
                    m_reactions = 0
                    m_text_parts = []
                continue

            # Начало нового чата в chats.list
            if prefix == "chats.list.item" and event == "start_map":
                root_has_chats_list = True
                in_list_chat = True
                list_chat_skip = False
                chat_type = None
                chat_id = None
                chat_name = ""
                chat_msgs_pending = []
                continue

            # Информация о владельце аккаунта
            if prefix == "personal_information.user_id" and isinstance(value, int) and value > 0:
                owner.owner_id = value
            elif prefix == "personal_information.first_name":
                owner.first_name = str(value or "").strip()
            elif prefix == "personal_information.last_name":
                owner.last_name = str(value or "").strip()
            elif prefix == "personal_information.username":
                uname = str(value or "").strip().lstrip("@")
                if uname:
                    owner.username = uname
            # Корневой single-chat экспорт
            elif prefix == "type" and not root_has_chats_list:
                root_type = value if isinstance(value, str) else None
                if root_type != "personal_chat":
                    root_msgs_pending.clear()
            elif prefix == "id" and isinstance(value, int) and not root_has_chats_list:
                root_id = value
            elif prefix == "name" and not root_has_chats_list:
                root_name = str(value or "").strip()
            elif prefix == "messages.item" and event == "start_map" and not root_has_chats_list:
                if root_type is None or root_type == "personal_chat":
                    in_msg = True
                    msg_prefix = "messages.item"
                    m_skip = False
                    m_type = None
                    m_unix = None
                    m_date_str = None
                    m_from_id = ""
                    m_from_name = ""
                    m_media_type = None
                    m_duration = 0
                    m_has_photo = False
                    m_reactions = 0
                    m_text_parts = []

    except (ijson.JSONError, UnicodeDecodeError) as exc:
        raise ExportParseError("Файл не является корректным JSON в кодировке UTF-8.") from exc

    if not root_started:
        raise ExportParseError("Файл пуст или не содержит JSON-данных экспорта.")

    if not root_has_chats_list and root_type == "personal_chat":
        owner.personal_chats_seen += 1
        acc = _get_or_create_chat(root_id, root_name)
        if root_msgs_pending:
            _flush_pending_to_acc(acc, root_msgs_pending)


def parse_telegram_export(
    raw_bytes: Union[bytes, bytearray, memoryview, BinaryIO],
    filename: str,
    settings: Settings,
    owner_id_hint: Optional[int] = None,
    owner_name_hint: Optional[str] = None,
    owner_username_hint: Optional[str] = None,
    timezone_offset_hours: Optional[int] = None,
    collect_ai_snippets: bool = True,
) -> YearStats:
    """Потоково разбирает экспорт истории Telegram Desktop (.json / .zip) в оперативной памяти."""
    tz_hours = settings.timezone_offset_hours if timezone_offset_hours is None else timezone_offset_hours
    tz = timezone(timedelta(hours=tz_hours))
    year = settings.year

    year_start_utc = datetime(year, 1, 1, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    year_end_utc = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)

    lower_name = (filename or "export.json").lower()
    if not lower_name.endswith((".json", ".zip")):
        raise ExportParseError("Поддерживаются только файлы .json (result.json) или .zip-архив с экспортом.")

    if isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        source_stream: BinaryIO = io.BytesIO(raw_bytes)
        close_stream = True
    else:
        source_stream = raw_bytes
        if hasattr(source_stream, "seek"):
            source_stream.seek(0)
        close_stream = False

    owner = _OwnerAccumulator()
    merged_chats: dict[str, _ChatAccumulator] = {}
    budget = [MAX_ZIP_JSON_BYTES]
    keep_raw_for_cap = settings.max_messages_per_dialog > 0

    try:
        if lower_name.endswith(".zip"):
            try:
                with zipfile.ZipFile(source_stream) as zf:
                    json_infos = [
                        info
                        for info in zf.infolist()
                        if not info.is_dir() and info.filename.lower().endswith(".json")
                    ]
                    if not json_infos:
                        raise ExportParseError("В ZIP-архиве не найдено ни одного .json файла (например, result.json).")

                    for info in json_infos[:MAX_ZIP_FILES]:
                        if info.file_size <= 0:
                            continue
                        with zf.open(info, "r") as fh:
                            _stream_single_json(
                                fh,
                                budget=budget,
                                owner=owner,
                                merged_chats=merged_chats,
                                year_start_utc=year_start_utc,
                                year_end_utc=year_end_utc,
                                local_tz=tz,
                                collect_ai_snippets=collect_ai_snippets,
                                ai_snippets_limit=settings.ai_snippets_limit,
                                keep_raw_for_cap=keep_raw_for_cap,
                            )
            except zipfile.BadZipFile as exc:
                raise ExportParseError("Файл повреждён или не является корректным ZIP-архивом.") from exc
        else:
            _stream_single_json(
                source_stream,
                budget=budget,
                owner=owner,
                merged_chats=merged_chats,
                year_start_utc=year_start_utc,
                year_end_utc=year_end_utc,
                local_tz=tz,
                collect_ai_snippets=collect_ai_snippets,
                ai_snippets_limit=settings.ai_snippets_limit,
                keep_raw_for_cap=keep_raw_for_cap,
            )
    finally:
        if close_stream:
            source_stream.close()

    if owner.personal_chats_seen == 0:
        raise ExportParseError(
            "В файле не найдено личных диалогов (type: personal_chat). "
            "Проверьте, что в Telegram Desktop отмечены «Личные чаты» и формат «JSON»."
        )

    owner_id = owner.owner_id or owner_id_hint
    owner_name = owner.full_name or owner_name_hint or "Пользователь"
    owner_username = owner.username or owner_username_hint
    owner_from_id = f"user{owner_id}" if owner_id else None

    active_chats: list[_ChatAccumulator] = []
    for acc in merged_chats.values():
        if owner_id and acc.chat_id == owner_id:
            continue
        if keep_raw_for_cap:
            if acc.capped_msgs:
                active_chats.append(acc)
        elif acc.timeline_ts:
            active_chats.append(acc)

    active_chats.sort(key=lambda item: item.latest_ts, reverse=True)
    if settings.max_dialogs > 0:
        active_chats = active_chats[: settings.max_dialogs]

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
    snippet_candidates: list[tuple[float, HighlightSnippet]] = []

    def _sender_is_out(fid: str, fname: str) -> bool:
        if owner_from_id is not None:
            return fid == owner_from_id
        return bool(owner_name and fname == owner_name)

    for idx, acc in enumerate(active_chats, start=1):
        chat_alias = f"Собеседник #{idx}"
        out_flags = [_sender_is_out(fid, fname) for fid, fname in acc.senders]

        d_total = 0
        d_out = 0
        d_in = 0
        d_first_half = 0
        d_voice_circle = 0
        d_stickers = 0
        d_night = 0
        d_chars = 0
        d_text_cnt = 0
        d_timeline: list[tuple[float, bool]] = []
        latest_ts = acc.latest_ts

        if keep_raw_for_cap and acc.capped_msgs is not None:
            acc.capped_msgs.sort(key=lambda m: m.ts, reverse=True)
            sliced = acc.capped_msgs[: settings.max_messages_per_dialog]
            latest_ts = sliced[0].ts
            for m in reversed(sliced):
                is_out = out_flags[m.sender_idx]
                d_timeline.append((m.ts, is_out))
                d_total += 1
                total_messages += 1
                if is_out:
                    d_out += 1
                    outgoing_messages += 1
                else:
                    d_in += 1
                    incoming_messages += 1
                ldt = m.local_dt
                if 1 <= ldt.month <= 6:
                    d_first_half += 1
                msg_day = ldt.date()
                daily_counts[msg_day] = daily_counts.get(msg_day, 0) + 1
                active_days.add(msg_day)
                hourly_distribution[ldt.hour] += 1
                monthly_counts[ldt.month - 1] += 1
                if 0 <= ldt.hour < 6:
                    night_messages += 1
                    d_night += 1
                if m.text_len:
                    d_chars += m.text_len
                    d_text_cnt += 1
                    total_text_chars += m.text_len
                    text_messages_count += 1
                if m.media_kind == "voice":
                    media.voice += 1
                    d_voice_circle += 1
                    media.voice_duration_sec += m.duration_sec
                elif m.media_kind == "video_note":
                    media.video_note += 1
                    d_voice_circle += 1
                    media.video_note_duration_sec += m.duration_sec
                elif m.media_kind == "sticker":
                    media.sticker += 1
                    d_stickers += 1
                elif m.media_kind == "photo":
                    media.photo += 1
                elif m.media_kind == "gif":
                    media.gif += 1
                elif m.media_kind == "video":
                    media.video += 1
            acc.capped_msgs.clear()
        else:
            for s_idx, b in enumerate(acc.buckets):
                if b.count == 0:
                    continue
                is_out = out_flags[s_idx]
                d_total += b.count
                total_messages += b.count
                if is_out:
                    d_out += b.count
                    outgoing_messages += b.count
                else:
                    d_in += b.count
                    incoming_messages += b.count
                d_first_half += b.first_half
                d_voice_circle += b.voice + b.video_note
                d_stickers += b.sticker
                d_night += b.night
                night_messages += b.night
                d_chars += b.chars
                d_text_cnt += b.text_cnt
                total_text_chars += b.chars
                text_messages_count += b.text_cnt

                media.voice += b.voice
                media.video_note += b.video_note
                media.sticker += b.sticker
                media.photo += b.photo
                media.gif += b.gif
                media.video += b.video
                media.voice_duration_sec += b.voice_duration_sec
                media.video_note_duration_sec += b.video_note_duration_sec

                for day_k, day_v in b.daily.items():
                    daily_counts[day_k] = daily_counts.get(day_k, 0) + day_v
                    active_days.add(day_k)
                for h in range(24):
                    hourly_distribution[h] += b.hourly[h]
                for m_i in range(12):
                    monthly_counts[m_i] += b.monthly[m_i]

            d_timeline = [
                (ts, out_flags[s_idx])
                for ts, s_idx in zip(acc.timeline_ts, acc.timeline_sender)
            ]
            d_timeline.sort(key=lambda pair: pair[0])
            del acc.timeline_ts[:]
            del acc.timeline_sender[:]

        d_reply_deltas, init_t, init_o = analyze_dialog_timeline(d_timeline)
        all_reply_deltas.extend(d_reply_deltas)
        initiation_total += init_t
        initiation_outgoing += init_o

        d_latest_dt = datetime.fromtimestamp(latest_ts, tz=timezone.utc).astimezone(tz)
        dialog_summaries.append(
            DialogSummary(
                name=acc.chat_name,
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
        )

        if acc.best_snippet is not None:
            sc, snip_s_idx, date_lbl, reason, safe_txt, r_cnt = acc.best_snippet
            snip_is_out = out_flags[snip_s_idx]
            snippet_candidates.append(
                (
                    sc,
                    HighlightSnippet(
                        speaker_alias="Вы" if snip_is_out else chat_alias,
                        chat_alias=chat_alias,
                        date_label=date_lbl,
                        reason=reason,
                        text=safe_txt,
                        reactions_count=r_cnt,
                        score=sc,
                    ),
                )
            )

    snippet_candidates.sort(key=lambda pair: pair[0], reverse=True)
    top_snippets = [pair[1] for pair in snippet_candidates[: settings.ai_snippets_limit]]

    return finalize_year_stats(
        year=year,
        owner_name=owner_name,
        owner_username=owner_username,
        timezone_offset_hours=tz_hours,
        dialogs_scanned=len(active_chats),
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
        ai_snippets=top_snippets,
    )
