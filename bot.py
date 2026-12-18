"""Точка входа Telegram-бота «Итоги 2026 года»: aiogram 3.x, FSM (QR + 2FA), очередь задач."""

from __future__ import annotations

import asyncio
import contextlib
import html
import io
import logging
import re
import secrets
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)
from aiohttp import web
from telethon import TelegramClient, errors
from telethon.tl import types as tl_types
from telethon.tl.functions.auth import ResendCodeRequest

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
from card_generator import generate_poy_gift_card, generate_recap_card
from config import Settings, load_settings
from export_parser import ExportParseError, parse_telegram_export
from quiz_engine import QuizSession, build_quiz, get_quiz_verdict
from webapp_server import create_webapp_application
from stats_collector import (
    MONTHS_NOMINATIVE,
    YearStats,
    collect_year_stats,
    complete_phone_code_auth,
    create_memory_client,
    describe_sent_code_type,
    format_duration_ru,
    format_number,
    format_ru_date,
    mask_phone_display,
    normalize_phone_number,
    run_qr_auth,
    safe_disconnect,
    safe_logout,
    start_phone_auth,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("recap_bot")

TIMEZONE_CHOICES = (-5, 0, 2, 3, 4, 5, 6, 7, 8, 9)
_RE_HTML_TAGS = re.compile(r"<[^>]+>")


class RecapStates(StatesGroup):
    """FSM-состояния процесса авторизации, загрузки экспорта и диалога с ИИ."""

    waiting_qr_scan = State()
    waiting_2fa_password = State()
    waiting_export_file = State()
    waiting_ai_question = State()


@dataclass(slots=True)
class UserPreferences:
    """Настройки анализа до входа (только в оперативной памяти)."""

    timezone_offset_hours: int
    ai_snippets_enabled: bool = True


@dataclass(slots=True)
class PendingAuth:
    """Активная незавершённая сессия QR / телефона / 2FA до постановки в очередь."""

    user_id: int
    chat_id: int
    client: TelegramClient
    status_message_id: Optional[int] = None
    auth_task: Optional[asyncio.Task[None]] = None
    mode: str = "qr"  # qr | phone_code | 2fa
    needs_2fa: bool = False
    password_attempts: int = 0
    qr_png: Optional[bytes] = None
    qr_attempt: int = 0
    qr_max_attempts: int = 5
    phone: str = ""
    phone_masked: str = ""
    phone_code_hash: str = ""
    code_delivery: str = ""
    code_attempts: int = 0
    last_code_sent_at: float = 0.0
    error: Optional[str] = None
    source: str = "bot"
    created_at: float = field(default_factory=time.monotonic)


@dataclass(slots=True)
class JobProgress:
    """Живой прогресс фонового сбора/разбора для отображения в Mini App."""

    phase: str = "queued"  # queued | scanning | finalizing | error
    done: int = 0
    total: int = 0
    messages: int = 0
    status_text: str = "Подготавливаю список личных чатов..."
    error: Optional[str] = None
    updated_at: float = field(default_factory=time.monotonic)


@dataclass(slots=True)
class AnalysisJob:
    """Задание на сбор статистики для уже авторизованного клиента."""

    user_id: int
    chat_id: int
    client: TelegramClient
    prefs: UserPreferences
    status_message_id: Optional[int] = None


@dataclass(slots=True)
class CachedRecap:
    stats: YearStats
    card_png: bytes
    video_mp4: Optional[bytes] = None
    quiz: Optional[QuizSession] = None
    seen_facts: list[str] = field(default_factory=list)
    extra_cards: dict[str, bytes] = field(default_factory=dict)
    webapp_token: str = ""
    created_at: float = field(default_factory=time.monotonic)


class AppRuntime:
    """Хранилище состояния приложения в оперативной памяти и очередь воркеров."""

    def __init__(self, settings: Settings, bot: Bot, storage: MemoryStorage) -> None:
        self.settings = settings
        self.bot = bot
        self.storage = storage
        self.user_prefs: dict[int, UserPreferences] = {}
        self.pending_auth: dict[int, PendingAuth] = {}
        self.job_progress: dict[int, JobProgress] = {}
        self.active_jobs: set[int] = set()
        self.waiting_order: list[int] = []
        self.recap_cache: dict[int, CachedRecap] = {}
        self.webapp_tokens: dict[str, int] = {}
        self.demo_cache: Any = None
        self.webapp_runner: Optional[web.AppRunner] = None
        self.video_render_lock = asyncio.Lock()
        self.job_queue: asyncio.Queue[AnalysisJob] = asyncio.Queue()
        self.workers: list[asyncio.Task[None]] = []
        self.reaper_task: Optional[asyncio.Task[None]] = None

    def get_prefs(self, user_id: int) -> UserPreferences:
        if user_id not in self.user_prefs:
            self.user_prefs[user_id] = UserPreferences(
                timezone_offset_hours=self.settings.timezone_offset_hours,
                ai_snippets_enabled=self.settings.ai_snippets_limit > 0,
            )
        return self.user_prefs[user_id]

    def store_recap(self, user_id: int, cached: CachedRecap) -> str:
        """Сохраняет итоги пользователя в RAM и выдаёт одноразовый токен для Mini App."""
        self.clear_user_recap(user_id)
        token = secrets.token_urlsafe(24)
        cached.webapp_token = token
        self.recap_cache[user_id] = cached
        self.webapp_tokens[token] = user_id
        return token

    def resolve_webapp_token(self, token: str) -> Optional[int]:
        if not token:
            return None
        uid = self.webapp_tokens.get(token)
        if uid is None:
            return None
        if self.get_cached_recap(uid) is None:
            return None
        return uid

    def get_cached_recap(self, user_id: int) -> Optional[CachedRecap]:
        item = self.recap_cache.get(user_id)
        if item is None:
            return None
        if (time.monotonic() - item.created_at) > self.settings.recap_ttl_seconds:
            self.clear_user_recap(user_id)
            return None
        return item

    def clear_user_recap(self, user_id: int) -> None:
        self.job_progress.pop(user_id, None)
        cached = self.recap_cache.pop(user_id, None)
        if cached is not None:
            if cached.webapp_token:
                self.webapp_tokens.pop(cached.webapp_token, None)
            cached.extra_cards.clear()
            cached.stats.ai_snippets.clear()

    async def enqueue_miniapp_job(self, user_id: int, client: TelegramClient) -> None:
        """Ставит авторизованного через Mini App клиента в фоновую очередь анализа."""
        prefs = self.get_prefs(user_id)
        self.active_jobs.add(user_id)
        self.waiting_order.append(user_id)
        pos = len(self.waiting_order)
        self.job_progress[user_id] = JobProgress(
            phase="queued",
            status_text=(
                f"Вы в очереди (позиция #{pos}). Можно закрыть Mini App — по окончании придёт уведомление!"
                if pos > self.settings.max_concurrent_jobs
                else "Вход подтверждён! Подготавливаю список личных чатов..."
            ),
        )
        await self.job_queue.put(
            AnalysisJob(
                user_id=user_id,
                chat_id=user_id,
                client=client,
                prefs=prefs,
                status_message_id=None,
            )
        )

    async def start_qr_miniapp(self, user_id: int) -> None:
        """Запускает QR-авторизацию для Mini App без отправки лишних сообщений в чат."""
        if not self.settings.has_mtproto_credentials:
            raise RuntimeError("На сервере не настроены API_ID / API_HASH.")
        if user_id in self.active_jobs:
            return

        await self.cancel_pending_auth(user_id, "miniapp_new_qr")
        self.job_progress.pop(user_id, None)

        client = create_memory_client(self.settings)
        pending = PendingAuth(user_id=user_id, chat_id=user_id, client=client, source="miniapp")
        self.pending_auth[user_id] = pending

        async def _qr_worker() -> None:
            try:
                async def on_qr_image(qr_bytes: bytes, attempt: int, max_attempts: int) -> None:
                    if self.pending_auth.get(user_id) is not pending:
                        return
                    pending.qr_png = qr_bytes
                    pending.qr_attempt = attempt
                    pending.qr_max_attempts = max_attempts
                    pending.created_at = time.monotonic()

                needs_2fa, _user = await run_qr_auth(client, on_qr_image=on_qr_image, max_attempts=5)

                if self.pending_auth.get(user_id) is not pending:
                    await safe_logout(client)
                    return

                if needs_2fa:
                    pending.needs_2fa = True
                    pending.mode = "2fa"
                    pending.error = None
                    pending.created_at = time.monotonic()
                    return

                self.pending_auth.pop(user_id, None)
                await self.enqueue_miniapp_job(user_id, client)
            except asyncio.CancelledError:
                await safe_disconnect(client)
                raise
            except asyncio.TimeoutError:
                self.pending_auth.pop(user_id, None)
                await safe_disconnect(client)
                self.job_progress[user_id] = JobProgress(
                    phase="error",
                    error="Время действия QR-кода истекло. Нажмите «Начать заново».",
                )
            except Exception as exc:
                logger.exception("Ошибка Mini App QR для user_id=%s", user_id)
                self.pending_auth.pop(user_id, None)
                await safe_disconnect(client)
                self.job_progress[user_id] = JobProgress(
                    phase="error",
                    error=f"Ошибка входа: {str(exc)[:180]}",
                )

        pending.auth_task = asyncio.create_task(_qr_worker(), name=f"miniapp-qr-{user_id}")

    async def start_phone_miniapp(self, user_id: int, phone_raw: str) -> tuple[str, str]:
        """Запускает вход по номеру телефона и отправляет код подтверждения в Telegram/SMS."""
        if not self.settings.has_mtproto_credentials:
            raise RuntimeError("На сервере не настроены ключи Telegram для быстрого входа.")
        if user_id in self.active_jobs:
            return "", "Обработка уже идёт."

        phone = normalize_phone_number(phone_raw)
        await self.cancel_pending_auth(user_id, "miniapp_new_phone")
        self.job_progress.pop(user_id, None)

        client = create_memory_client(self.settings)
        try:
            sent = await start_phone_auth(client, phone)
        except errors.PhoneNumberInvalidError as exc:
            await safe_disconnect(client)
            raise ValueError("Такой номер телефона не найден. Проверьте код страны и цифры.") from exc
        except errors.PhoneNumberBannedError as exc:
            await safe_disconnect(client)
            raise ValueError("Этот номер телефона временно ограничен Telegram.") from exc
        except errors.FloodWaitError as exc:
            await safe_disconnect(client)
            raise ValueError(f"Слишком много попыток входа. Подождите {exc.seconds} сек.") from exc
        except Exception as exc:
            await safe_disconnect(client)
            raise ValueError(f"Не удалось отправить код: {str(exc)[:160]}") from exc

        masked = mask_phone_display(phone)
        delivery = describe_sent_code_type(sent)
        self.pending_auth[user_id] = PendingAuth(
            user_id=user_id,
            chat_id=user_id,
            client=client,
            mode="phone_code",
            phone=phone,
            phone_masked=masked,
            phone_code_hash=sent.phone_code_hash,
            code_delivery=delivery,
            last_code_sent_at=time.monotonic(),
            source="miniapp",
        )
        return masked, delivery

    async def resend_phone_code_miniapp(self, user_id: int) -> tuple[bool, str, bool]:
        """Повторно отправляет код входа (в Telegram или SMS). Возвращает (ok, сообщение, closed)."""
        pending = self.pending_auth.get(user_id)
        if pending is None or pending.mode != "phone_code" or not pending.phone:
            return False, "Сессия входа устарела. Введите номер заново.", True

        elapsed = time.monotonic() - pending.last_code_sent_at
        if elapsed < 25:
            left = int(25 - elapsed) + 1
            return False, f"Повторная отправка доступна через {left} сек.", False

        try:
            try:
                sent = await pending.client(
                    ResendCodeRequest(phone_number=pending.phone, phone_code_hash=pending.phone_code_hash)
                )
            except errors.RPCError:
                sent = await pending.client.send_code_request(pending.phone)

            if isinstance(sent, tl_types.auth.SentCodeSuccess):
                pending.phone = ""
                pending.phone_code_hash = ""
                self.pending_auth.pop(user_id, None)
                await self.enqueue_miniapp_job(user_id, pending.client)
                return True, "Вход подтверждён!", False

            pending.phone_code_hash = getattr(sent, "phone_code_hash", pending.phone_code_hash)
            pending.code_delivery = describe_sent_code_type(sent)
            pending.last_code_sent_at = time.monotonic()
            pending.created_at = time.monotonic()
            pending.error = None
            return True, pending.code_delivery, False
        except errors.FloodWaitError as exc:
            await self.cancel_pending_auth(user_id, "miniapp_resend_flood")
            return False, f"Слишком много запросов. Подождите {exc.seconds} сек.", True
        except Exception as exc:
            logger.exception("Ошибка resend_phone_code для user_id=%s", user_id)
            return False, f"Не удалось отправить код повторно: {str(exc)[:140]}", False

    async def submit_phone_code_miniapp(self, user_id: int, code_raw: str) -> tuple[bool, str, bool, bool]:
        """Проверяет код входа по номеру телефона. Возвращает (успех, сообщение, нужен_2fa, сессия_закрыта)."""
        pending = self.pending_auth.get(user_id)
        if pending is None or pending.mode != "phone_code" or not pending.phone:
            return False, "Сессия входа устарела. Введите номер заново.", False, True

        clean_code = "".join(ch for ch in (code_raw or "") if ch.isdigit())
        if len(clean_code) < 3 or len(clean_code) > 8:
            return False, "Введите цифровой код подтверждения из Telegram.", False, False

        try:
            needs_2fa, _user = await complete_phone_code_auth(
                pending.client,
                pending.phone,
                clean_code,
                pending.phone_code_hash,
            )
        except errors.PhoneCodeInvalidError:
            pending.code_attempts += 1
            if pending.code_attempts >= 3:
                await self.cancel_pending_auth(user_id, "miniapp_phone_code_limit")
                return False, "Неверный код 3 раза подряд. Попробуйте ввести номер заново.", False, True
            return False, f"Неверный код (попытка {pending.code_attempts}/3).", False, False
        except errors.PhoneCodeExpiredError:
            return False, "Код устарел. Нажмите «Отправить ещё раз» или введите номер заново.", False, False
        except errors.FloodWaitError as exc:
            await self.cancel_pending_auth(user_id, "miniapp_phone_code_flood")
            return False, f"Слишком много попыток. Подождите {exc.seconds} сек.", False, True
        except Exception as exc:
            logger.exception("Ошибка проверки кода по номеру для user_id=%s", user_id)
            await self.cancel_pending_auth(user_id, "miniapp_phone_code_error")
            return False, f"Ошибка входа: {str(exc)[:160]}", False, True

        # Очищаем номер и hash сразу после sign_in
        pending.phone = ""
        pending.phone_code_hash = ""
        if needs_2fa:
            pending.needs_2fa = True
            pending.mode = "2fa"
            pending.error = None
            pending.created_at = time.monotonic()
            return True, "Требуется облачный пароль.", True, False

        self.pending_auth.pop(user_id, None)
        await self.enqueue_miniapp_job(user_id, pending.client)
        return True, "Вход подтверждён!", False, False

    async def submit_2fa_miniapp(self, user_id: int, password: str) -> tuple[bool, str, bool]:
        """Проверяет облачный пароль 2FA из Mini App. Возвращает (успех, сообщение, сессия_закрыта)."""
        pending = self.pending_auth.get(user_id)
        if pending is None or not pending.needs_2fa:
            return False, "Сессия 2FA устарела. Начните вход заново.", True

        clean_pwd = password.strip()
        if not clean_pwd:
            return False, "Введите облачный пароль.", False

        try:
            await pending.client.sign_in(password=clean_pwd)
        except errors.PasswordHashInvalidError:
            pending.password_attempts += 1
            if pending.password_attempts >= 3:
                await self.cancel_pending_auth(user_id, "miniapp_2fa_limit")
                return False, "Неверный пароль 3 раза подряд. Начните вход заново.", True
            return False, f"Неверный пароль (попытка {pending.password_attempts}/3).", False
        except errors.FloodWaitError as exc:
            await self.cancel_pending_auth(user_id, "miniapp_2fa_flood")
            return False, f"Слишком много попыток входа. Подождите {exc.seconds} сек.", True
        except Exception as exc:
            logger.exception("Ошибка Mini App 2FA для user_id=%s", user_id)
            await self.cancel_pending_auth(user_id, "miniapp_2fa_error")
            return False, f"Ошибка 2FA: {str(exc)[:180]}", True
        finally:
            clean_pwd = ""

        self.pending_auth.pop(user_id, None)
        await self.enqueue_miniapp_job(user_id, pending.client)
        return True, "Пароль принят!", False

    def start_export_miniapp(
        self,
        user_id: int,
        raw_data: bytes | bytearray | io.BytesIO,
        filename: str,
        full_name: str,
        username: Optional[str],
    ) -> None:
        """Запускает фоновый разбор .json/.zip из Mini App с уведомлением в Telegram по завершении."""
        prefs = self.get_prefs(user_id)
        self.active_jobs.add(user_id)
        self.job_progress[user_id] = JobProgress(
            phase="finalizing",
            status_text=f"Разбираю все переписки за {self.settings.year} год...",
        )
        data_ref: list[Any] = [raw_data]

        async def _export_task() -> None:
            try:
                source = data_ref[0] if data_ref else b""
                stats = await asyncio.to_thread(
                    parse_telegram_export,
                    source,
                    filename,
                    self.settings,
                    user_id,
                    full_name,
                    username,
                    prefs.timezone_offset_hours,
                    prefs.ai_snippets_enabled,
                )
            except ExportParseError as exc:
                self.job_progress[user_id] = JobProgress(phase="error", error=str(exc))
                await self._send_error_notice(user_id, str(exc))
                return
            except Exception as exc:
                logger.exception("Ошибка Mini App экспорта для user_id=%s", user_id)
                err_txt = f"Не удалось обработать файл: {str(exc)[:180]}"
                self.job_progress[user_id] = JobProgress(phase="error", error=err_txt)
                await self._send_error_notice(user_id, err_txt)
                return
            finally:
                if data_ref:
                    item = data_ref[0]
                    data_ref.clear()
                    if hasattr(item, "close"):
                        with contextlib.suppress(Exception):
                            item.close()

            try:
                self.job_progress[user_id] = JobProgress(
                    phase="finalizing",
                    done=stats.dialogs_scanned,
                    total=stats.dialogs_scanned,
                    messages=stats.total_messages,
                    status_text=f"Оформляю карточки ({format_number(stats.total_messages)} сообщ.)...",
                )
                card_png, (intro_fact, _) = await asyncio.gather(
                    asyncio.to_thread(generate_recap_card, stats, self.settings.custom_font_path),
                    generate_card_intro_fact(stats, self.settings),
                )
                webapp_token = self.store_recap(
                    user_id,
                    CachedRecap(stats=stats, card_png=card_png, video_mp4=None, seen_facts=[intro_fact]),
                )
                self.job_progress.pop(user_id, None)
                await self._send_completion_notice(user_id, stats, card_png, intro_fact, webapp_token, logged_out=False)
            except Exception as exc:
                logger.exception("Ошибка оформления Mini App карточек для user_id=%s", user_id)
                err_txt = f"Не удалось собрать карточки: {str(exc)[:180]}"
                self.job_progress[user_id] = JobProgress(phase="error", error=err_txt)
                await self._send_error_notice(user_id, err_txt)
            finally:
                self.active_jobs.discard(user_id)

        asyncio.create_task(_export_task(), name=f"miniapp-export-{user_id}")

    async def _send_completion_notice(
        self,
        chat_id: int,
        stats: YearStats,
        card_png: bytes,
        intro_fact: str,
        webapp_token: str,
        logged_out: bool = True,
    ) -> None:
        session_note = " Временная сессия удалена из устройств." if logged_out else ""
        caption = (
            f"<b>Итоги {stats.year} года готовы</b>\n\n"
            f"Собрано сообщений за год: <b>{format_number(stats.total_messages)}</b>.{session_note}\n"
            f"Открой карточки, чтобы посмотреть свой Wrapped."
        )
        with contextlib.suppress(Exception):
            await self.bot.send_photo(
                chat_id=chat_id,
                photo=BufferedInputFile(card_png, filename=f"telegram_recap_{stats.year}.png"),
                caption=caption,
                reply_markup=_build_result_keyboard(stats, self.settings, webapp_token),
            )

    async def _send_error_notice(self, chat_id: int, err_text: str) -> None:
        rows: list[list[InlineKeyboardButton]] = []
        if self.settings.has_public_webapp and self.settings.webapp_url:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="Попробовать снова",
                        web_app=WebAppInfo(url=f"{self.settings.webapp_url}/"),
                    )
                ]
            )
        with contextlib.suppress(Exception):
            await self.bot.send_message(
                chat_id=chat_id,
                text=f"<b>Не удалось завершить анализ</b>\n<code>{html.escape(err_text[:200])}</code>",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
            )

    async def cancel_pending_auth(self, user_id: int, reason_log: str = "") -> None:
        pending = self.pending_auth.pop(user_id, None)
        if pending is None:
            return
        if pending.auth_task and not pending.auth_task.done() and pending.auth_task is not asyncio.current_task():
            pending.auth_task.cancel()
        await safe_disconnect(pending.client)
        if reason_log:
            logger.info("Очищена незавершённая авторизация user_id=%s (%s).", user_id, reason_log)

    def start_background_tasks(self) -> None:
        for idx in range(self.settings.max_concurrent_jobs):
            task = asyncio.create_task(self._worker_loop(idx + 1), name=f"recap-worker-{idx + 1}")
            self.workers.append(task)
        self.reaper_task = asyncio.create_task(self._cleanup_loop(), name="recap-ttl-reaper")

    async def start_webapp(self) -> None:
        if not self.settings.webapp_enabled or self.webapp_runner is not None:
            return
        app = create_webapp_application(self)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(
                runner,
                host=self.settings.webapp_host,
                port=self.settings.webapp_port,
            )
            await site.start()
        except OSError:
            logger.exception(
                "Не удалось запустить Mini App сервер на %s:%s",
                self.settings.webapp_host,
                self.settings.webapp_port,
            )
            with contextlib.suppress(Exception):
                await runner.cleanup()
            return
        self.webapp_runner = runner
        logger.info(
            "Mini App сервер запущен: http://%s:%s (локальный предпросмотр: http://127.0.0.1:%s/?demo=1)",
            self.settings.webapp_host,
            self.settings.webapp_port,
            self.settings.webapp_port,
        )

    async def shutdown(self) -> None:
        if self.reaper_task:
            self.reaper_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.reaper_task

        for task in self.workers:
            task.cancel()
        for task in self.workers:
            with contextlib.suppress(asyncio.CancelledError):
                await task

        # Завершаем все ожидающие auth-клиенты
        for uid in list(self.pending_auth):
            await self.cancel_pending_auth(uid, "shutdown")

        # Обязательно делаем log_out() всем авторизованным клиентам, которые остались в очереди
        while not self.job_queue.empty():
            try:
                job = self.job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            await safe_logout(job.client)
            self.job_queue.task_done()

        if self.webapp_runner is not None:
            with contextlib.suppress(Exception):
                await self.webapp_runner.cleanup()
            self.webapp_runner = None

        self.recap_cache.clear()
        self.webapp_tokens.clear()
        self.job_progress.clear()
        self.demo_cache = None
        self.active_jobs.clear()
        self.waiting_order.clear()

    async def _cleanup_loop(self) -> None:
        """Периодически удаляет устаревшие данные из оперативной памяти."""
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()

            expired_recaps = [
                uid
                for uid, item in self.recap_cache.items()
                if (now - item.created_at) > self.settings.recap_ttl_seconds
            ]
            for uid in expired_recaps:
                self.clear_user_recap(uid)

            expired_prog = [
                uid
                for uid, p in self.job_progress.items()
                if uid not in self.active_jobs and (now - p.updated_at) > 600
            ]
            for uid in expired_prog:
                self.job_progress.pop(uid, None)

            expired_auths = [
                uid
                for uid, p in self.pending_auth.items()
                if (now - p.created_at) > 300
            ]
            for uid in expired_auths:
                await self.cancel_pending_auth(uid, "expired_timeout")

    async def _worker_loop(self, worker_num: int) -> None:
        logger.info("Запущен воркер очереди #%d", worker_num)
        while True:
            job = await self.job_queue.get()
            if job.user_id in self.waiting_order:
                self.waiting_order.remove(job.user_id)
            try:
                await self._process_job(job)
            except asyncio.CancelledError:
                await safe_logout(job.client)
                raise
            except Exception:
                logger.exception("Непредвиденная ошибка воркера #%d для user_id=%s", worker_num, job.user_id)
            finally:
                self.active_jobs.discard(job.user_id)
                self.job_queue.task_done()

    async def _process_job(self, job: AnalysisJob) -> None:
        last_edit_ts = 0.0
        stats: Optional[YearStats] = None
        logged_out = False

        async def on_progress(done: int, total: int, msg_count: int) -> None:
            nonlocal last_edit_ts
            self.job_progress[job.user_id] = JobProgress(
                phase="scanning",
                done=done,
                total=total,
                messages=msg_count,
                status_text=f"Читаю личные диалоги: {done} из {total} ({format_number(msg_count)} сообщ.)",
            )
            if job.status_message_id is None:
                return
            now = time.monotonic()
            if done < total and (now - last_edit_ts) < 1.1 and done > 0:
                return
            last_edit_ts = now
            pct = int(done / total * 100) if total > 0 else 100
            bar_filled = max(0, min(10, pct // 10))
            bar = "▓" * bar_filled + "░" * (10 - bar_filled)
            text = (
                f"🔍 <b>Анализирую личные диалоги за {self.settings.year} год...</b>\n\n"
                f"<code>[{bar}] {pct}%</code>\n"
                f"• Проверено чатов: <b>{done}/{total}</b>\n"
                f"• Учтено сообщений: <b>{format_number(msg_count)}</b>\n\n"
                f"<i>Обработка идёт только в оперативной памяти.</i>"
            )
            await _safe_edit_text(
                self.bot,
                chat_id=job.chat_id,
                message_id=job.status_message_id,
                text=text,
            )

        async def on_status(status_text: str) -> None:
            cur = self.job_progress.get(job.user_id)
            if cur is not None:
                cur.status_text = status_text
                cur.updated_at = time.monotonic()
            else:
                self.job_progress[job.user_id] = JobProgress(
                    phase="scanning",
                    status_text=status_text,
                )

        try:
            self.job_progress[job.user_id] = JobProgress(
                phase="scanning",
                status_text=f"Собираю все личные диалоги за {self.settings.year} год...",
            )
            if job.status_message_id is not None:
                await _safe_edit_text(
                    self.bot,
                    chat_id=job.chat_id,
                    message_id=job.status_message_id,
                    text=f"Начинаю сбор статистики за {self.settings.year} год...\nПодготавливаю список личных чатов.",
                )
            stats = await collect_year_stats(
                client=job.client,
                settings=self.settings,
                timezone_offset_hours=job.prefs.timezone_offset_hours,
                collect_ai_snippets=job.prefs.ai_snippets_enabled,
                progress_callback=on_progress,
                status_callback=on_status,
            )
        except errors.FloodWaitError as exc:
            err_msg = f"Telegram временно ограничил запросы (FloodWait на {exc.seconds} сек). Повторите попытку чуть позже."
            self.job_progress[job.user_id] = JobProgress(phase="error", error=err_msg)
            if job.status_message_id is not None:
                await _safe_edit_text(self.bot, chat_id=job.chat_id, message_id=job.status_message_id, text=f"⚠️ {err_msg}")
            else:
                await self._send_error_notice(job.chat_id, err_msg)
            return
        except Exception as exc:
            logger.exception("Ошибка сбора статистики для user_id=%s", job.user_id)
            err_msg = f"Не удалось собрать статистику: {str(exc)[:180]}"
            self.job_progress[job.user_id] = JobProgress(phase="error", error=err_msg)
            if job.status_message_id is not None:
                await _safe_edit_text(
                    self.bot,
                    chat_id=job.chat_id,
                    message_id=job.status_message_id,
                    text=f"❌ <code>{html.escape(err_msg)}</code>",
                )
            else:
                await self._send_error_notice(job.chat_id, err_msg)
            return
        finally:
            # Сразу после сбора (или ошибки) обязательно завершаем сессию, чтобы устройство исчезло из «Активных устройств»
            logged_out = await safe_logout(job.client)

        if stats is None:
            return

        self.job_progress[job.user_id] = JobProgress(
            phase="finalizing",
            done=stats.dialogs_scanned,
            total=stats.dialogs_scanned,
            messages=stats.total_messages,
            status_text="Оформляем карточки итогов...",
        )
        if job.status_message_id is not None:
            await _safe_edit_text(
                self.bot,
                chat_id=job.chat_id,
                message_id=job.status_message_id,
                text=(
                    f"🔐 Временная сессия удалена из «Активных устройств».\n"
                    f"✨ Собираю карточки и интерактивный Mini App {self.settings.year} года..."
                    if logged_out
                    else f"✨ Собираю карточки и интерактивный Mini App {self.settings.year} года..."
                ),
            )

        card_png, (intro_fact, _) = await asyncio.gather(
            asyncio.to_thread(generate_recap_card, stats, self.settings.custom_font_path),
            generate_card_intro_fact(stats, self.settings),
        )

        webapp_token = self.store_recap(
            job.user_id,
            CachedRecap(
                stats=stats,
                card_png=card_png,
                video_mp4=None,
                seen_facts=[intro_fact],
            ),
        )
        self.job_progress.pop(job.user_id, None)

        await self._send_completion_notice(job.chat_id, stats, card_png, intro_fact, webapp_token, logged_out=logged_out)
        if job.status_message_id is not None:
            with contextlib.suppress(TelegramBadRequest):
                await self.bot.delete_message(chat_id=job.chat_id, message_id=job.status_message_id)


def _format_tz(offset: int) -> str:
    sign = "+" if offset >= 0 else ""
    return f"UTC{sign}{offset}"


def _build_start_text(settings: Settings, prefs: UserPreferences) -> str:
    return (
        f"<b>Твои итоги {settings.year} года</b>\n\n"
        "Вспомним главных людей, яркие переписки и ритм твоего года.\n\n"
        "Безопасно и конфиденциально: вход временный, личные сообщения нигде не сохраняются, "
        "а доступ закрывается сразу после подсчёта."
    )


def _build_start_keyboard(prefs: UserPreferences, settings: Optional[Settings] = None) -> InlineKeyboardMarkup:
    if settings and settings.has_public_webapp and settings.webapp_url:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"Открыть Итоги {settings.year}",
                        web_app=WebAppInfo(url=f"{settings.webapp_url}/"),
                    )
                ]
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Войти по QR-коду", callback_data="recap:start_qr")],
            [InlineKeyboardButton(text="Загрузить историю чатов", callback_data="recap:start_export")],
            [InlineKeyboardButton(text="Как это работает", callback_data="guide:auth")],
        ]
    )


def _build_auth_guide_text(year: int) -> str:
    return (
        f"<b>Как войти и собрать Итоги {year} года</b>\n\n"
        f"<b>Способ 1 — По номеру телефона (удобнее всего с одного телефона):</b>\n"
        f"Откройте Mini App, выберите «Войти по номеру», введите номер и затем код подтверждения прямо в окне "
        f"(код придёт в сервисные уведомления Telegram). Если включён облачный пароль — введите его на следующем шаге.\n\n"
        f"<b>Способ 2 — По QR-коду (с компьютера или второго устройства):</b>\n"
        f"Нажмите «Войти по QR-коду», откройте Telegram → Настройки → Устройства → Подключить устройство и наведите камеру.\n\n"
        f"<b>После входа:</b>\n"
        f"• Обрабатываются все личные диалоги и все сообщения за {year} год без ограничений.\n"
        f"• Можно свернуть приложение — бот пришлёт уведомление, когда карточки будут готовы.\n"
        f"• Временная сессия сразу завершается после подсчёта, а переписки нигде не сохраняются."
    )


def _build_export_guide_text(year: int) -> str:
    return (
        f"<b>Выгрузка истории чатов (без входа в аккаунт)</b>\n\n"
        f"Этот способ позволяет проанализировать весь {year} год вообще без авторизации — по файлу из <b>Telegram Desktop</b>:\n\n"
        f"<b>Шаг 1.</b> Откройте Telegram Desktop на компьютере.\n"
        f"<b>Шаг 2.</b> Перейдите: <b>Меню → Настройки → Продвинутые настройки → Экспорт данных Telegram</b>.\n"
        f"<b>Шаг 3.</b> Выберите <b>Личные чаты</b> (остальные галочки и медиа лучше снять) и формат <b>Машиночитаемый JSON</b> (<code>result.json</code>).\n"
        f"<b>Шаг 4.</b> После экспорта загрузите <code>result.json</code> или <code>.zip</code> с ним прямо в Mini App (до 250 МБ — сжимайте JSON в .zip, он уменьшается в 8–10 раз) "
        f"или отправьте файл до 20 МБ прямо в этот чат."
    )


def _build_guide_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Войти по QR", callback_data="recap:start_qr"),
                InlineKeyboardButton(text="Загрузить файл", callback_data="recap:start_export"),
            ],
            [
                InlineKeyboardButton(text="О входе", callback_data="guide:auth"),
                InlineKeyboardButton(text="О выгрузке", callback_data="guide:export"),
            ],
            [InlineKeyboardButton(text="В главное меню", callback_data="recap:back_start")],
        ]
    )


def _build_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отменить", callback_data="recap:cancel")]]
    )


def _build_result_caption(
    stats: YearStats,
    intro_fact: Optional[str] = None,
    has_webapp: bool = True,
) -> str:
    poy = (
        f"{html.escape(stats.person_of_year.name)} ({format_number(stats.person_of_year.total_messages)})"
        if stats.person_of_year
        else "нет данных"
    )
    fact_block = f"\n\n{html.escape(intro_fact)}" if intro_fact else ""
    cta = (
        "Откройте карточки, чтобы посмотреть свой Wrapped."
        if has_webapp
        else "Используйте кнопки ниже для просмотра деталей и скачивания карточки."
    )
    return (
        f"<b>Итоги {stats.year} года готовы</b>\n\n"
        f"Сообщений за год: <b>{format_number(stats.total_messages)}</b>\n"
        f"Человек года: <b>{poy}</b>\n"
        f"Стиль общения: <b>{html.escape(stats.archetype_title)}</b>"
        f"{fact_block}\n\n"
        f"<i>{cta}</i>"
    )


def _build_result_keyboard(
    stats: YearStats,
    settings: Settings,
    webapp_token: str = "",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if settings.has_public_webapp and settings.webapp_url and webapp_token:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"Открыть Итоги {stats.year}",
                    web_app=WebAppInfo(url=f"{settings.webapp_url}/?token={webapp_token}"),
                )
            ]
        )
        rows.append([InlineKeyboardButton(text="Удалить данные", callback_data="recap:wipe")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    rows.extend(
        [
            [InlineKeyboardButton(text="Подробности", callback_data="recap:details")],
            [InlineKeyboardButton(text="Карточка файлом", callback_data="recap:send_doc")],
            [InlineKeyboardButton(text="Удалить данные", callback_data="recap:wipe")],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _build_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Назад к итогам", callback_data="recap:menu")]]
    )


async def _safe_edit_text(
    bot: Bot,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> None:
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML,
        )
    except TelegramBadRequest as exc:
        err_str = str(exc).lower()
        if "message is not modified" in err_str:
            return
        if "can't parse entities" in err_str:
            plain = _RE_HTML_TAGS.sub("", text)
            with contextlib.suppress(TelegramBadRequest):
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=plain,
                    reply_markup=reply_markup,
                    parse_mode=None,
                )


async def _safe_reply_html(
    target: Message,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> Message:
    try:
        return await target.answer(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
    except TelegramBadRequest as exc:
        if "can't parse entities" in str(exc).lower():
            plain = _RE_HTML_TAGS.sub("", text)
            return await target.answer(plain, reply_markup=reply_markup, parse_mode=None)
        raise


def _build_details_text(stats: YearStats) -> str:
    lines = [f"📊 <b>Подробная сводка за {stats.year} год</b>\n"]
    lines.append(f"• Проверено личных диалогов: <b>{stats.dialogs_scanned}</b> (с перепиской в {stats.year}: <b>{stats.dialogs_with_messages}</b>)")
    lines.append(
        f"• Сообщений всего: <b>{format_number(stats.total_messages)}</b> "
        f"(исходящих <b>{format_number(stats.outgoing_messages)}</b> / входящих <b>{format_number(stats.incoming_messages)}</b>)"
    )
    if stats.initiation_outgoing_pct is not None:
        lines.append(f"• Инициативность: ты начинаешь диалог первым в <b>{stats.initiation_outgoing_pct:.0f}%</b> случаев")
    lines.append(f"• Максимальная серия дней подряд: <b>{stats.longest_streak_days}</b>")
    lines.append(f"• Ночной режим (00:00–05:59): <b>{stats.night_owl_ratio:.1f}%</b> сообщений")
    lines.append(f"• Средняя длина текста: <b>{stats.avg_message_length:.0f}</b> символов")
    lines.append(
        f"• Ответы: медиана <b>{format_duration_ru(stats.median_reply_seconds)}</b>, "
        f"среднее <b>{format_duration_ru(stats.mean_reply_seconds)}</b>"
    )
    if stats.fastest_reply_contact is not None:
        lines.append(
            f"• Молниеноснее всего отвечаешь: <b>{html.escape(stats.fastest_reply_contact[0])}</b> "
            f"(~{format_duration_ru(stats.fastest_reply_contact[1])})"
        )
    if stats.voice_partner is not None:
        lines.append(
            f"• Главный подкаст-чат (войсы + кружки): <b>{html.escape(stats.voice_partner[0])}</b> "
            f"({format_number(stats.voice_partner[1])})"
        )
    lines.append(
        f"• Медиа: голосовые <b>{format_number(stats.media.voice)}</b>, "
        f"кружки <b>{format_number(stats.media.video_note)}</b>, "
        f"фото <b>{format_number(stats.media.photo)}</b>, "
        f"стикеры <b>{format_number(stats.media.sticker)}</b>, "
        f"GIF <b>{format_number(stats.media.gif)}</b>"
    )

    if stats.top_contacts:
        lines.append("\n🏆 <b>Топ-5 собеседников года:</b>")
        for idx, ds in enumerate(stats.top_contacts, start=1):
            lines.append(
                f"{idx}. <b>{html.escape(ds.name)}</b> — {format_number(ds.total_messages)} сообщ. "
                f"({ds.share_percent:.0f}%)"
            )

    if any(stats.monthly_counts):
        peak_m_idx = max(range(12), key=lambda i: stats.monthly_counts[i])
        lines.append(
            f"\n📅 Самый активный месяц: <b>{MONTHS_NOMINATIVE[peak_m_idx + 1]}</b> "
            f"({format_number(stats.monthly_counts[peak_m_idx])} сообщ.)"
        )

    return "\n".join(lines)


def _build_share_text(stats: YearStats) -> str:
    poy = html.escape(stats.person_of_year.name) if stats.person_of_year else "секрет"
    peak_h = f"{stats.peak_hour:02d}:00–{stats.peak_hour:02d}:59" if stats.peak_hour is not None else "весь день"
    bday = format_ru_date(stats.busiest_day, False) if stats.busiest_day else "—"
    fg_line = (
        f"🕰 Забытый чат: {html.escape(stats.forgotten_chat.name)} (тишина с {format_ru_date(stats.forgotten_chat.last_message_dt, False)})\n"
        if stats.forgotten_chat
        else ""
    )
    return (
        f"📋 <b>Готовый текст для Stories или канала (нажми, чтобы скопировать):</b>\n\n"
        f"<code>Мои итоги {stats.year} года в Telegram ✨\n"
        f"💬 Сообщений: {format_number(stats.total_messages)}\n"
        f"👑 Человек года: {poy}\n"
        f"🔥 Самый жаркий день: {bday} ({format_number(stats.busiest_day_count)})\n"
        f"⏰ Пиковый час: {peak_h}\n"
        f"🎙 Голосовых и кружков: {format_number(stats.media.voice + stats.media.video_note)}\n"
        f"⚡ Медиана ответа: {format_duration_ru(stats.median_reply_seconds)}\n"
        f"{fg_line}"
        f"🎭 Мой вайб: {html.escape(stats.archetype_title)}</code>"
    )


def create_router(runtime: AppRuntime) -> Router:
    """Регистрирует все хэндлеры бота."""
    router = Router()

    async def _enqueue_authorized_client(
        user_id: int,
        chat_id: int,
        status_message_id: int,
        client: TelegramClient,
        prefs: UserPreferences,
    ) -> None:
        runtime.active_jobs.add(user_id)
        runtime.waiting_order.append(user_id)
        pos = len(runtime.waiting_order)
        job = AnalysisJob(
            user_id=user_id,
            chat_id=chat_id,
            status_message_id=status_message_id,
            client=client,
            prefs=prefs,
        )
        await runtime.job_queue.put(job)
        if pos > runtime.settings.max_concurrent_jobs:
            await _safe_edit_text(
                runtime.bot,
                chat_id=chat_id,
                message_id=status_message_id,
                text=(
                    f"✅ <b>Вход выполнен!</b>\n\n"
                    f"⏳ Вы поставлены в очередь (позиция <b>#{pos}</b>). "
                    f"Одновременно обрабатывается не более {runtime.settings.max_concurrent_jobs} пользователей, "
                    f"чтобы не срабатывал антифлуд Telegram.\n"
                    f"Скоро начнём анализ!"
                ),
            )

    @router.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        uid = message.from_user.id
        await state.clear()
        await runtime.cancel_pending_auth(uid, "restart_cmd")
        prefs = runtime.get_prefs(uid)
        await _safe_reply_html(
            message,
            _build_start_text(runtime.settings, prefs),
            reply_markup=_build_start_keyboard(prefs, runtime.settings),
        )

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        uid = message.from_user.id
        await state.clear()
        await runtime.cancel_pending_auth(uid, "cancel_cmd")
        await message.answer("🛑 Текущее действие отменено. Нажми /start, чтобы начать заново.")

    @router.message(Command("guide", "help"))
    async def cmd_guide(message: Message) -> None:
        await _safe_reply_html(
            message,
            _build_auth_guide_text(runtime.settings.year),
            reply_markup=_build_guide_keyboard(),
        )

    @router.message(Command("export"))
    async def cmd_export(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        await runtime.cancel_pending_auth(message.from_user.id, "export_cmd")
        await state.set_state(RecapStates.waiting_export_file)
        export_rows: list[list[InlineKeyboardButton]] = []
        if runtime.settings.has_public_webapp and runtime.settings.webapp_url:
            export_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"Открыть Mini App (до 250 МБ)",
                        web_app=WebAppInfo(url=f"{runtime.settings.webapp_url}/"),
                    )
                ]
            )
        export_rows.append([InlineKeyboardButton(text="Инструкция по выгрузке", callback_data="guide:export")])
        export_rows.append([InlineKeyboardButton(text="Отменить", callback_data="recap:cancel")])
        await _safe_reply_html(
            message,
            f"<b>Загрузка истории чатов за {runtime.settings.year} год</b>\n\n"
            "Пришлите сюда файл <code>result.json</code> или <code>.zip</code> с ним (до 20 МБ прямо в чат).\n"
            "Если файл больше 20 МБ — загрузите его через Mini App (поддерживается до 250 МБ без ограничений по числу чатов и сообщений).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=export_rows),
        )

    @router.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        qr_ready = "доступен" if runtime.settings.has_mtproto_credentials else "не настроен"
        ai_ready = (
            f"включён ({runtime.settings.gemini_model})"
            if runtime.settings.gemini_api_key
            else ("включён" if runtime.settings.openai_api_key else "локальный режим")
        )
        if runtime.settings.has_public_webapp:
            webapp_status = f"{html.escape(runtime.settings.webapp_url or '')}"
        elif runtime.settings.webapp_enabled:
            webapp_status = f"порт {runtime.settings.webapp_port}"
        else:
            webapp_status = "отключён"

        await _safe_reply_html(
            message,
            f"<b>Статус «Итогов {runtime.settings.year}»</b>\n\n"
            f"• Вход по телефону и QR: {qr_ready}\n"
            f"• Загрузка JSON/ZIP: до 250 МБ в Mini App\n"
            f"• ИИ-наблюдения: {ai_ready}\n"
            f"• Mini App: {webapp_status}\n"
            f"• Активных задач: <b>{len(runtime.active_jobs)}</b> (в очереди: <b>{runtime.job_queue.qsize()}</b>)",
        )

    @router.callback_query(F.data == "guide:auth")
    async def cb_guide_auth(call: CallbackQuery) -> None:
        if call.message:
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=_build_auth_guide_text(runtime.settings.year),
                reply_markup=_build_guide_keyboard(),
            )
        await call.answer()

    @router.callback_query(F.data == "guide:export")
    async def cb_guide_export(call: CallbackQuery) -> None:
        if call.message:
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=_build_export_guide_text(runtime.settings.year),
                reply_markup=_build_guide_keyboard(),
            )
        await call.answer()

    @router.callback_query(F.data == "recap:start_export")
    async def cb_start_export(call: CallbackQuery, state: FSMContext) -> None:
        uid = call.from_user.id
        await runtime.cancel_pending_auth(uid, "switch_to_export")
        await state.set_state(RecapStates.waiting_export_file)
        if call.message:
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=(
                    "📦 <b>Загрузка выгрузки истории чатов</b>\n\n"
                    "Пришли сюда файл <code>result.json</code> из Telegram Desktop или <code>.zip</code>-архив с ним (до 20 МБ).\n\n"
                    "• Всё парсится в оперативной памяти, без записи на диск.\n"
                    "• Учитываются только личные диалоги за "
                    f"<b>{runtime.settings.year}</b> год.\n\n"
                    "<i>Нужна пошаговая инструкция, как сделать такой файл? Нажми кнопку ниже.</i>"
                ),
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="📤 Инструкция: как выгрузить чаты", callback_data="guide:export")],
                        [InlineKeyboardButton(text="❌ Отмена / Назад", callback_data="recap:back_start")],
                    ]
                ),
            )
        await call.answer()

    @router.callback_query(F.data == "recap:toggle_mode")
    async def cb_toggle_mode(call: CallbackQuery) -> None:
        uid = call.from_user.id
        prefs = runtime.get_prefs(uid)
        prefs.ai_snippets_enabled = not prefs.ai_snippets_enabled
        if call.message:
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=_build_start_text(runtime.settings, prefs),
                reply_markup=_build_start_keyboard(prefs, runtime.settings),
            )
        await call.answer(
            "Включён автоматический AI-разбор ярких фрагментов"
            if prefs.ai_snippets_enabled
            else "Включён строгий режим: только метаданные",
        )

    @router.callback_query(F.data == "recap:cycle_tz")
    async def cb_cycle_tz(call: CallbackQuery) -> None:
        uid = call.from_user.id
        prefs = runtime.get_prefs(uid)
        try:
            idx = TIMEZONE_CHOICES.index(prefs.timezone_offset_hours)
            prefs.timezone_offset_hours = TIMEZONE_CHOICES[(idx + 1) % len(TIMEZONE_CHOICES)]
        except ValueError:
            prefs.timezone_offset_hours = runtime.settings.timezone_offset_hours
        if call.message:
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=_build_start_text(runtime.settings, prefs),
                reply_markup=_build_start_keyboard(prefs, runtime.settings),
            )
        await call.answer(f"Часовой пояс: {_format_tz(prefs.timezone_offset_hours)}")

    @router.callback_query(F.data == "recap:privacy_info")
    async def cb_privacy_info(call: CallbackQuery) -> None:
        if call.message:
            text = (
                "🛡 <b>Подробно о безопасности и приватности</b>\n\n"
                "1. <b>Только оперативная память:</b> Telethon запускается с <code>StringSession()</code> в RAM. "
                "На диске сервера не создаётся ни одного <code>.session</code> файла или базы данных.\n"
                "2. <b>Никаких логов переписок:</b> счётчики, даты и типы медиа агрегируются на лету в памяти. "
                "При переключении на «Только метаданные» тексты сообщений вообще не считываются.\n"
                "3. <b>Автоматический обезличенный AI-режим:</b> без лишних запросов в RAM отбираются до 12 "
                "коротких фрагментов; ссылки, номера телефонов, email, коды и @username маскируются, а имена заменяются на "
                "<code>Собеседник #N</code>.\n"
                "4. <b>Мгновенный выход:</b> сразу после подсчёта бот вызывает <code>await client.log_out()</code>, "
                "и временная сессия удаляется из вашего списка активных устройств.\n"
                "5. <b>Облачный пароль 2FA:</b> если включена двухфакторная защита, сообщение с паролем удаляется из чата "
                "в ту же секунду после чтения."
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ Вернуться к старту", callback_data="recap:back_start")]]
            )
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=text,
                reply_markup=kb,
            )
        await call.answer()

    @router.callback_query(F.data == "recap:back_start")
    async def cb_back_start(call: CallbackQuery) -> None:
        prefs = runtime.get_prefs(call.from_user.id)
        if call.message:
            await _safe_edit_text(
                runtime.bot,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=_build_start_text(runtime.settings, prefs),
                reply_markup=_build_start_keyboard(prefs, runtime.settings),
            )
        await call.answer()

    @router.callback_query(F.data == "recap:cancel")
    async def cb_cancel(call: CallbackQuery, state: FSMContext) -> None:
        uid = call.from_user.id
        await state.clear()
        await runtime.cancel_pending_auth(uid, "user_clicked_cancel")
        if call.message:
            with contextlib.suppress(TelegramBadRequest):
                await call.message.delete()
            prefs = runtime.get_prefs(uid)
            await call.message.answer(
                "🛑 Вход отменён, временное соединение закрыто.\n\n" + _build_start_text(runtime.settings, prefs),
                reply_markup=_build_start_keyboard(prefs, runtime.settings),
            )
        await call.answer("Отменено")

    @router.callback_query(F.data == "recap:start_qr")
    async def cb_start_qr(call: CallbackQuery, state: FSMContext) -> None:
        if call.message is None:
            return
        uid = call.from_user.id
        chat_id = call.message.chat.id

        if uid in runtime.active_jobs:
            await call.answer("⏳ Ваш отчёт уже в очереди или обрабатывается!", show_alert=True)
            return

        if not runtime.settings.has_mtproto_credentials:
            await call.answer("Для QR-входа нужны API_ID и API_HASH в .env", show_alert=True)
            await _safe_edit_text(
                runtime.bot,
                chat_id=chat_id,
                message_id=call.message.message_id,
                text=(
                    "⚠️ <b>QR-авторизация временно не настроена на сервере</b>\n\n"
                    "В файле <code>.env</code> не заполнены <code>API_ID</code> и <code>API_HASH</code> "
                    "(их нужно получить владельцу бота на <code>my.telegram.org/apps</code>).\n\n"
                    "💡 Зато уже сейчас можно получить итоги через <b>выгрузку истории чатов (.json / .zip)</b> — "
                    "она работает без <code>API_ID</code> и без входа в аккаунт!"
                ),
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="📦 Загрузить экспорт (.json / .zip)", callback_data="recap:start_export")],
                        [InlineKeyboardButton(text="📤 Инструкция по выгрузке", callback_data="guide:export")],
                        [InlineKeyboardButton(text="⬅️ Назад", callback_data="recap:back_start")],
                    ]
                ),
            )
            return

        await call.answer()
        await runtime.cancel_pending_auth(uid, "new_qr_requested")
        await state.set_state(RecapStates.waiting_qr_scan)

        prefs = runtime.get_prefs(uid)
        client = create_memory_client(runtime.settings)
        pending = PendingAuth(user_id=uid, chat_id=chat_id, client=client)
        runtime.pending_auth[uid] = pending

        async def _qr_flow() -> None:
            qr_message: Optional[Message] = None
            try:
                async def on_qr_image(qr_bytes: bytes, attempt: int, max_attempts: int) -> None:
                    nonlocal qr_message
                    caption = (
                        f"📱 <b>Отсканируй QR-код в Telegram</b> (обновление {attempt}/{max_attempts})\n\n"
                        f"1. Открой Telegram на телефоне → <b>Настройки</b> → <b>Устройства</b> → <b>Подключить устройство</b>.\n"
                        f"2. Наведи камеру на QR-код (или сохрани картинку и выбери её из галереи).\n\n"
                        f"<i>Сессия временная: сразу после сбора статистики бот выполнит автоматический выход.</i>"
                    )
                    photo = BufferedInputFile(qr_bytes, filename="tg_login_qr.png")
                    if qr_message is None:
                        qr_message = await runtime.bot.send_photo(
                            chat_id=chat_id,
                            photo=photo,
                            caption=caption,
                            reply_markup=_build_cancel_keyboard(),
                        )
                        pending.status_message_id = qr_message.message_id
                    else:
                        with contextlib.suppress(TelegramBadRequest):
                            await runtime.bot.edit_message_media(
                                chat_id=chat_id,
                                message_id=qr_message.message_id,
                                media=InputMediaPhoto(media=photo, caption=caption, parse_mode=ParseMode.HTML),
                                reply_markup=_build_cancel_keyboard(),
                            )

                needs_2fa, _user = await run_qr_auth(client, on_qr_image=on_qr_image, max_attempts=4)

                # Если пользователь успел отменить — завершаем сессию (включая log_out, если вход уже прошёл)
                if runtime.pending_auth.get(uid) is not pending:
                    await safe_logout(client)
                    return

                if needs_2fa:
                    pending.needs_2fa = True
                    pending.created_at = time.monotonic()
                    await state.set_state(RecapStates.waiting_2fa_password)
                    if qr_message is not None:
                        with contextlib.suppress(TelegramBadRequest):
                            await qr_message.delete()
                    ask_msg = await runtime.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            "🔐 <b>Включена двухфакторная аутентификация (2FA)</b>\n\n"
                            "Введи свой облачный пароль Telegram ответным сообщением.\n"
                            "<i>Бот удалит твоё сообщение с паролем сразу после прочтения и нигде его не сохранит.</i>"
                        ),
                        reply_markup=_build_cancel_keyboard(),
                    )
                    pending.status_message_id = ask_msg.message_id
                    return

                # Вход без 2FA успешен — отправляем задачу в очередь
                runtime.pending_auth.pop(uid, None)
                await state.clear()

                if qr_message is not None:
                    with contextlib.suppress(TelegramBadRequest):
                        await qr_message.delete()
                status_msg = await runtime.bot.send_message(
                    chat_id=chat_id,
                    text="✅ <b>Авторизация прошла успешно!</b> Подготавливаю анализ...",
                )
                await _enqueue_authorized_client(uid, chat_id, status_msg.message_id, client, prefs)

            except asyncio.CancelledError:
                await safe_disconnect(client)
                raise
            except asyncio.TimeoutError:
                runtime.pending_auth.pop(uid, None)
                await state.clear()
                await safe_disconnect(client)
                if qr_message is not None:
                    with contextlib.suppress(TelegramBadRequest):
                        await qr_message.delete()
                await runtime.bot.send_message(
                    chat_id=chat_id,
                    text="⌛ Время действия QR-кода истекло. Нажми /start, чтобы сгенерировать новый код.",
                )
            except Exception as exc:
                logger.exception("Ошибка QR-авторизации для user_id=%s", uid)
                runtime.pending_auth.pop(uid, None)
                await state.clear()
                await safe_disconnect(client)
                if qr_message is not None:
                    with contextlib.suppress(TelegramBadRequest):
                        await qr_message.delete()
                await runtime.bot.send_message(
                    chat_id=chat_id,
                    text=f"❌ Ошибка при входе: <code>{html.escape(str(exc)[:180])}</code>\nПопробуй снова через /start.",
                )

        pending.auth_task = asyncio.create_task(_qr_flow(), name=f"qr-auth-{uid}")

    @router.message(RecapStates.waiting_2fa_password)
    async def handle_2fa_password(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        uid = message.from_user.id
        password = (message.text or "").strip()

        # Немедленно удаляем сообщение пользователя с облачным паролем из переписки
        with contextlib.suppress(TelegramBadRequest):
            await message.delete()

        pending = runtime.pending_auth.get(uid)
        if pending is None or not pending.needs_2fa:
            await state.clear()
            await message.answer("⚠️ Сессия ожидания 2FA устарела. Начни заново командой /start.")
            return

        if not password:
            await message.answer("⚠️ Пожалуйста, отправь облачный пароль текстом (или нажми «Отменить»).")
            return

        try:
            await pending.client.sign_in(password=password)
        except errors.PasswordHashInvalidError:
            pending.password_attempts += 1
            if pending.password_attempts >= 3:
                await state.clear()
                await runtime.cancel_pending_auth(uid, "too_many_2fa_attempts")
                await message.answer(
                    "❌ Неверный пароль 3 раза подряд. Временная сессия закрыта. Нажми /start, чтобы попробовать снова."
                )
                return
            await message.answer(
                f"❌ Неверный облачный пароль (попытка {pending.password_attempts}/3). "
                f"Попробуй ещё раз — я снова сразу удалю сообщение.",
                reply_markup=_build_cancel_keyboard(),
            )
            return
        except errors.FloodWaitError as exc:
            await state.clear()
            await runtime.cancel_pending_auth(uid, "2fa_floodwait")
            await message.answer(f"⚠️ Слишком много попыток входа. Подожди {exc.seconds} сек и нажми /start.")
            return
        except Exception as exc:
            logger.exception("Ошибка 2FA sign_in для user_id=%s", uid)
            await state.clear()
            await runtime.cancel_pending_auth(uid, "2fa_error")
            await message.answer(f"❌ Не удалось войти по 2FA: <code>{html.escape(str(exc)[:180])}</code>")
            return
        finally:
            # Явно затираем локальную ссылку на пароль
            password = ""

        # Успешный 2FA вход!
        runtime.pending_auth.pop(uid, None)
        await state.clear()
        if pending.status_message_id:
            with contextlib.suppress(TelegramBadRequest):
                await runtime.bot.delete_message(chat_id=pending.chat_id, message_id=pending.status_message_id)

        status_msg = await message.answer("✅ <b>Облачный пароль принят!</b> Ставлю анализ в очередь...")
        prefs = runtime.get_prefs(uid)
        await _enqueue_authorized_client(uid, message.chat.id, status_msg.message_id, pending.client, prefs)

    @router.message(F.document)
    async def handle_export_document(message: Message, state: FSMContext) -> None:
        """Принимает .json или .zip экспорт истории Telegram Desktop в памяти."""
        if message.from_user is None or message.document is None:
            return
        cur_state = await state.get_state()
        if cur_state in (RecapStates.waiting_qr_scan.state, RecapStates.waiting_2fa_password.state):
            return

        doc = message.document
        filename = doc.file_name or "export.json"
        if not filename.lower().endswith((".json", ".zip")):
            await message.answer(
                "⚠️ Поддерживаются только файлы <code>.json</code> (например, <code>result.json</code>) "
                "или <code>.zip</code>-архивы с экспортом из Telegram Desktop.\n"
                "Нажми /guide, чтобы посмотреть пошаговую инструкцию.",
            )
            return

        if doc.file_size and doc.file_size > 20 * 1024 * 1024:
            await message.answer(
                "⚠️ Файл больше 20 МБ (ограничение Telegram Bot API на скачивание).\n"
                "Сожми <code>result.json</code> в <b>.zip</b> архив — текстовый JSON сжимается в ~8–10 раз — и отправь снова!"
            )
            return

        uid = message.from_user.id
        if uid in runtime.active_jobs:
            await message.answer("⏳ Ваш отчёт уже в обработке. Дождитесь завершения!")
            return

        runtime.active_jobs.add(uid)
        status_msg = await message.answer("Обрабатываю выгрузку истории за весь год...")
        buf = io.BytesIO()
        try:
            await runtime.bot.download(doc, destination=buf)
            buf.seek(0)

            prefs = runtime.get_prefs(uid)
            stats = await asyncio.to_thread(
                parse_telegram_export,
                buf,
                filename,
                runtime.settings,
                uid,
                message.from_user.full_name,
                message.from_user.username,
                prefs.timezone_offset_hours,
                prefs.ai_snippets_enabled,
            )
            buf.close()

            await _safe_edit_text(
                runtime.bot,
                chat_id=message.chat.id,
                message_id=status_msg.message_id,
                text=f"✨ Экспорт обработан! Собираю карточки и интерактивный Mini App {runtime.settings.year} года...",
            )
            card_png, (intro_fact, _) = await asyncio.gather(
                asyncio.to_thread(generate_recap_card, stats, runtime.settings.custom_font_path),
                generate_card_intro_fact(stats, runtime.settings),
            )
            webapp_token = runtime.store_recap(
                uid,
                CachedRecap(
                    stats=stats,
                    card_png=card_png,
                    video_mp4=None,
                    seen_facts=[intro_fact],
                ),
            )
            await state.clear()

            caption = _build_result_caption(stats, intro_fact, has_webapp=runtime.settings.has_public_webapp)
            await runtime.bot.send_photo(
                chat_id=message.chat.id,
                photo=BufferedInputFile(card_png, filename=f"telegram_recap_{stats.year}.png"),
                caption=caption,
                reply_markup=_build_result_keyboard(stats, runtime.settings, webapp_token),
            )
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.delete()
        except ExportParseError as exc:
            await _safe_edit_text(
                runtime.bot,
                chat_id=message.chat.id,
                message_id=status_msg.message_id,
                text=f"❌ {html.escape(str(exc))}\n\nПосмотри инструкцию: /guide",
            )
        except Exception as exc:
            logger.exception("Ошибка обработки экспорта для user_id=%s", uid)
            await _safe_edit_text(
                runtime.bot,
                chat_id=message.chat.id,
                message_id=status_msg.message_id,
                text=f"Не удалось обработать файл: <code>{html.escape(str(exc)[:180])}</code>",
            )
        finally:
            if not buf.closed:
                buf.close()
            runtime.active_jobs.discard(uid)

    # Интерактивное меню после получения карточки итогов

    @router.callback_query(F.data == "recap:menu")
    async def cb_recap_menu(call: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Данные уже удалены из памяти. Запусти /start заново!", show_alert=True)
            return
        if call.message:
            intro = cached.seen_facts[0] if cached.seen_facts else None
            await _safe_reply_html(
                call.message,
                _build_result_caption(cached.stats, intro, has_webapp=runtime.settings.has_public_webapp),
                reply_markup=_build_result_keyboard(cached.stats, runtime.settings, cached.webapp_token),
            )
        await call.answer()

    @router.callback_query(F.data == "recap:details")
    async def cb_details(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги очищены по таймауту. Нажми /start для нового расчёта.", show_alert=True)
            return
        await call.answer("Считаю детали и факт ИИ...")
        if call.message:
            wait_msg = await call.message.answer("📊 Собираю детали и комментарий от ИИ...")
            fact, _ = await generate_interesting_fact(
                cached.stats,
                runtime.settings,
                context_topic="details",
                seen_facts=cached.seen_facts,
            )
            cached.seen_facts.append(fact)
            full_text = f"{_build_details_text(cached.stats)}\n\n💡 <b>Интересный факт от ИИ:</b>\n{fact}"
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, full_text, _build_back_keyboard())

    @router.callback_query(F.data == "recap:share_text")
    async def cb_share_text(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start заново!", show_alert=True)
            return
        await call.answer("Готовлю текст и подводку ИИ...")
        if call.message:
            wait_msg = await call.message.answer("📋 Подбираю авторскую подводку от ИИ...")
            hook, _ = await generate_interesting_fact(
                cached.stats,
                runtime.settings,
                context_topic="share",
                seen_facts=cached.seen_facts,
            )
            cached.seen_facts.append(hook)
            full_text = f"{_build_share_text(cached.stats)}\n\n🤖 <b>Идея подводки от ИИ:</b> {hook}"
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, full_text, _build_back_keyboard())

    @router.callback_query(F.data == "recap:send_doc")
    async def cb_send_doc(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start заново!", show_alert=True)
            return
        if call.message:
            await call.message.answer_document(
                document=BufferedInputFile(cached.card_png, filename=f"telegram_recap_{cached.stats.year}_stories.png"),
                caption="🖼 Карточка в оригинальном качестве 1080×1920 для Stories.",
            )
        await call.answer("Файл отправлен!")

    @router.callback_query(F.data == "recap:wipe")
    async def cb_wipe(call: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        runtime.clear_user_recap(call.from_user.id)
        if call.message:
            await call.message.answer("🧹 Все твои итоги, статистика и кэш квиза мгновенно удалены из оперативной памяти!")
        await call.answer("Очищено")

    # Квиз по чатам
    async def _send_quiz_question(
        target_msg: Message,
        session: QuizSession,
        cached: Optional[CachedRecap] = None,
        edit: bool = False,
    ) -> None:
        q = session.current_question
        if q is None:
            title, verdict = get_quiz_verdict(session.score, session.total)
            ai_comment_block = ""
            if cached is not None:
                comment, _ = await generate_quiz_commentary(
                    cached.stats,
                    session.score,
                    session.total,
                    session.history,
                    runtime.settings,
                )
                ai_comment_block = f"\n\n🤖 <b>Мнение ИИ по твоей игре:</b>\n{comment}"
            text = (
                f"🏁 <b>Квиз завершён!</b>\n\n"
                f"Результат: <b>{session.score} из {session.total}</b>\n"
                f"Твой титул: <b>{title}</b>\n"
                f"{verdict}"
                f"{ai_comment_block}"
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🔄 Пройти ещё раз", callback_data="quiz:start")],
                    [InlineKeyboardButton(text="🎲 Ещё факт от ИИ", callback_data="ai:fact")],
                    [InlineKeyboardButton(text="⬅️ Назад к меню итогов", callback_data="recap:menu")],
                ]
            )
            if edit:
                await _safe_edit_text(runtime.bot, target_msg.chat.id, target_msg.message_id, text, kb)
            else:
                await _safe_reply_html(target_msg, text, kb)
            return

        text = (
            f"🎮 <b>Квиз по твоим чатам</b>  •  Вопрос {session.current_index + 1}/{session.total}\n"
            f"Текущий счёт: <b>{session.score}</b>\n\n"
            f"{q.prompt}"
        )
        rows = [
            [InlineKeyboardButton(text=opt, callback_data=f"quiz:ans:{idx}")]
            for idx, opt in enumerate(q.options)
        ]
        rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="recap:menu")])
        kb = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit:
            await _safe_edit_text(runtime.bot, target_msg.chat.id, target_msg.message_id, text, kb)
        else:
            await _safe_reply_html(target_msg, text, kb)

    @router.callback_query(F.data == "quiz:start")
    async def cb_quiz_start(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        session = build_quiz(cached.stats, max_questions=5)
        if session.total == 0:
            await call.answer("Слишком мало данных в чатах для квиза.", show_alert=True)
            return
        cached.quiz = session
        if call.message:
            await _send_quiz_question(call.message, session, cached=cached, edit=False)
        await call.answer()

    @router.callback_query(F.data.startswith("quiz:ans:"))
    async def cb_quiz_answer(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None or cached.quiz is None:
            await call.answer("Квиз устарел, начни заново!", show_alert=True)
            return
        session = cached.quiz
        q = session.current_question
        if q is None:
            await call.answer("Квиз уже завершён!")
            return

        try:
            chosen = int((call.data or "").split(":")[-1])
        except ValueError:
            await call.answer()
            return
        if chosen < 0 or chosen >= len(q.options):
            await call.answer()
            return

        is_correct = chosen == q.correct_index
        if is_correct:
            session.score += 1
            verdict_head = "✅ <b>В точку!</b>"
        else:
            verdict_head = f"❌ <b>Мимо!</b> Правильный ответ: <b>{html.escape(q.options[q.correct_index])}</b>"

        session.history.append((q.key, is_correct))
        session.current_index += 1

        if call.message:
            feedback_text = (
                f"{verdict_head}\n{q.explanation}\n\n"
                f"Счёт: <b>{session.score}/{session.total}</b>"
            )
            next_label = "🏁 Показать результат" if session.is_finished else "➡️ Следующий вопрос"
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text=next_label, callback_data="quiz:next")],
                    [InlineKeyboardButton(text="⬅️ В меню итогов", callback_data="recap:menu")],
                ]
            )
            await _safe_edit_text(runtime.bot, call.message.chat.id, call.message.message_id, feedback_text, kb)
        await call.answer("Верно! 🎯" if is_correct else "Не угадал 😅")

    @router.callback_query(F.data == "quiz:next")
    async def cb_quiz_next(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None or cached.quiz is None:
            await call.answer("Квиз устарел!", show_alert=True)
            return
        if call.message:
            await _send_quiz_question(call.message, cached.quiz, cached=cached, edit=True)
        await call.answer()

    @router.callback_query(F.data == "ai:fact")
    async def cb_ai_fact(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("Ищу свежий факт...")
        if call.message:
            wait_msg = await call.message.answer("🎲 Ищу неожиданный факт в твоих данных...")
            fact, _ = await generate_interesting_fact(
                cached.stats,
                runtime.settings,
                context_topic="random_fact",
                seen_facts=cached.seen_facts,
            )
            cached.seen_facts.append(fact)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🎲 Ещё интересный факт", callback_data="ai:fact")],
                    [InlineKeyboardButton(text="⬅️ Назад к меню итогов", callback_data="recap:menu")],
                ]
            )
            await _safe_edit_text(
                runtime.bot,
                wait_msg.chat.id,
                wait_msg.message_id,
                f"💡 <b>Интересный факт от ИИ</b>\n\n{fact}",
                kb,
            )

    # --- AI-функции ---
    @router.callback_query(F.data == "ai:review")
    async def cb_ai_review(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("ИИ изучает твой год...")
        if call.message:
            wait_msg = await call.message.answer("🤖 Формирую мнение ИИ по твоим итогам...")
            text, _used_llm = await generate_year_review(cached.stats, runtime.settings)
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, text, _build_back_keyboard())

    @router.callback_query(F.data == "ai:snippets")
    async def cb_ai_snippets(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("Изучаю яркие моменты...")
        if call.message:
            wait_msg = await call.message.answer("🔎 Анализирую интересные сообщения...")
            text, _used_llm = await analyze_interesting_messages(cached.stats, runtime.settings)
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, text, _build_back_keyboard())

    @router.callback_query(F.data == "ai:icebreaker")
    async def cb_ai_icebreaker(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("Придумываю идеи...")
        if call.message:
            wait_msg = await call.message.answer("💌 Подбираю естественные фразы для забытого чата...")
            text, _used_llm = await generate_forgotten_chat_icebreakers(cached.stats, runtime.settings)
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, text, _build_back_keyboard())

    @router.callback_query(F.data == "ai:awards")
    async def cb_ai_awards(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("Открываю премию чатов...")
        if call.message:
            wait_msg = await call.message.answer("🏆 Подвожу итоги премии Telegram Awards...")
            text, _ = await generate_awards_ceremony(cached.stats, runtime.settings)
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, text, _build_back_keyboard())

    @router.callback_query(F.data == "ai:movie")
    async def cb_ai_movie(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("Пишу сценарий сериала...")
        if call.message:
            wait_msg = await call.message.answer("🎬 Превращаю твой год в сериал...")
            text, _ = await generate_year_movie_pitch(cached.stats, runtime.settings)
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, text, _build_back_keyboard())

    @router.callback_query(F.data == "ai:predict")
    async def cb_ai_predict(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await call.answer("Составляю прогноз и бинго...")
        if call.message:
            wait_msg = await call.message.answer(f"🔮 Собираю прогноз и бинго на {cached.stats.year + 1} год...")
            text, _ = await generate_2027_prediction(cached.stats, runtime.settings)
            await _safe_edit_text(runtime.bot, wait_msg.chat.id, wait_msg.message_id, text, _build_back_keyboard())

    @router.callback_query(F.data == "card:poy_gift")
    async def cb_poy_gift(call: CallbackQuery) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        if cached.stats.person_of_year is None:
            await call.answer("Недостаточно данных по собеседнику года.", show_alert=True)
            return
        await call.answer("Рисую открытку...")
        if call.message:
            gift_png = await asyncio.to_thread(
                generate_poy_gift_card,
                cached.stats,
                runtime.settings.custom_font_path,
            )
            poy_name = html.escape(cached.stats.person_of_year.name)
            await call.message.answer_photo(
                photo=BufferedInputFile(gift_png, filename=f"person_of_{cached.stats.year}.png"),
                caption=(
                    f"🎁 <b>Открытка для твоего Человека года — {poy_name}</b>\n\n"
                    f"Можешь просто переслать её в личку или выложить в Stories!"
                ),
            )

    @router.callback_query(F.data == "ai:ask")
    async def cb_ai_ask(call: CallbackQuery, state: FSMContext) -> None:
        cached = runtime.get_cached_recap(call.from_user.id)
        if cached is None:
            await call.answer("Итоги уже удалены из памяти. Запусти /start!", show_alert=True)
            return
        await state.set_state(RecapStates.waiting_ai_question)
        if call.message:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ Отмена", callback_data="recap:menu")]]
            )
            await call.message.answer(
                "💬 <b>Задай любой вопрос ИИ о твоих итогах!</b>\n\n"
                "Например: <i>«Какой мой главный ред флаг в общении?»</i> или "
                "<i>«Придумай короткий новогодний тост по моей статистике»</i>.",
                reply_markup=kb,
            )
        await call.answer()

    @router.message(RecapStates.waiting_ai_question)
    async def handle_ai_question(message: Message, state: FSMContext) -> None:
        if message.from_user is None or not message.text:
            return
        cached = runtime.get_cached_recap(message.from_user.id)
        if cached is None:
            await state.clear()
            await message.answer("⚠️ Итоги уже очищены из памяти. Нажми /start для нового сканирования.")
            return

        wait_msg = await message.answer("🤖 Думаю над ответом...")
        reply_text, _used_llm = await answer_custom_question(cached.stats, message.text, runtime.settings)
        await state.clear()
        await _safe_edit_text(
            runtime.bot,
            wait_msg.chat.id,
            wait_msg.message_id,
            reply_text,
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🎲 Ещё факт от ИИ", callback_data="ai:fact")],
                    [InlineKeyboardButton(text="⬅️ Назад к меню итогов", callback_data="recap:menu")],
                ]
            ),
        )

    @router.message(F.text & ~F.text.startswith("/"))
    async def handle_any_followup_text(message: Message, state: FSMContext) -> None:
        """Мягко направляет пользователя обратно в Mini App без лишнего ИИ-шума в чате."""
        if message.from_user is None or not message.text:
            return
        cur_state = await state.get_state()
        if cur_state in (
            RecapStates.waiting_qr_scan.state,
            RecapStates.waiting_2fa_password.state,
        ):
            return
        if cur_state == RecapStates.waiting_export_file.state:
            await message.answer(
                "Сейчас я жду файл экспорта (<code>result.json</code> или <code>.zip</code>).\n"
                "Отправьте его документом в этот чат или используйте /cancel для отмены."
            )
            return
        cached = runtime.get_cached_recap(message.from_user.id)
        if cached is None:
            return
        if runtime.settings.has_public_webapp and runtime.settings.webapp_url and cached.webapp_token:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=f"Открыть Итоги {cached.stats.year}",
                            web_app=WebAppInfo(url=f"{runtime.settings.webapp_url}/?token={cached.webapp_token}"),
                        )
                    ]
                ]
            )
            await message.answer("Все карточки итогов ждут внутри приложения:", reply_markup=kb)

    return router


async def main() -> None:
    """Точка входа: инициализация настроек, бота, очереди воркеров и polling."""
    settings = load_settings()
    storage = MemoryStorage()
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=storage)
    runtime = AppRuntime(settings=settings, bot=bot, storage=storage)
    dp.include_router(create_router(runtime))

    @dp.startup()
    async def on_startup() -> None:
        runtime.start_background_tasks()
        await runtime.start_webapp()
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Открыть Итоги 2026"),
                BotCommand(command="guide", description="Как войти или загрузить историю"),
                BotCommand(command="export", description="Загрузить историю чатов"),
                BotCommand(command="status", description="Статус сервиса"),
                BotCommand(command="cancel", description="Отменить текущее действие"),
            ]
        )
        if settings.has_public_webapp and settings.webapp_url:
            with contextlib.suppress(TelegramBadRequest):
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text=f"Итоги {settings.year}",
                        web_app=WebAppInfo(url=f"{settings.webapp_url}/"),
                    )
                )
        logger.info(
            "Бот запущен (YEAR=%s, QR_READY=%s, WEBAPP=%s, MAX_CONCURRENT_JOBS=%s, AI_ENABLED=%s).",
            settings.year,
            settings.has_mtproto_credentials,
            settings.webapp_url
            or (f"http://{settings.webapp_host}:{settings.webapp_port}/?demo=1" if settings.webapp_enabled else "off"),
            settings.max_concurrent_jobs,
            settings.ai_enabled,
        )

    @dp.shutdown()
    async def on_shutdown() -> None:
        logger.info("Остановка бота и завершение активных/ожидающих сессий...")
        await runtime.shutdown()

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    except TelegramUnauthorizedError:
        logger.error(
            "BOT_TOKEN отклонён Telegram (401 Unauthorized). "
            "Замените BOT_TOKEN в .env на действующий токен от @BotFather и перезапустите бота."
        )
        sys.exit(2)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Работа бота остановлена.")
