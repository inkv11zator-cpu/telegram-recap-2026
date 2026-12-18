"""Модуль ИИ-комментариев к итогам года (Gemini / OpenAI-compatible / локальный fallback)."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Optional

import aiohttp

from config import Settings
from stats_collector import (
    MONTHS_NOMINATIVE,
    WEEKDAYS_RU,
    YearStats,
    format_duration_ru,
    format_number,
    format_ru_date,
)

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "Ты — тёплый, остроумный редактор персональных итогов года в Telegram (в духе Spotify Wrapped). "
    "Пиши на естественном русском языке кратко, живо и по делу. "
    "Запрещено: любые эмодзи и смайлики, Markdown-разметка (звёздочки *, **, решётки #, списки с тире), "
    "канцелярит, технические слова вроде «метаданные» или «алгоритм», обезличенные ярлыки «Собеседник #1», "
    "а также вводные фразы вроде «Конечно!», «Вот твой разбор:» или «ИИ считает». "
    "Опирайся строго на переданные числа и не выдумывай новые имена."
)

_RE_EMOJI = re.compile(
    "[\U0001F1E0-\U0001F1FF\U0001F300-\U0001FAFF\U00002600-\U000027BF\uFE0F\u200D]+",
    flags=re.UNICODE,
)
_RE_CODE_FENCE = re.compile(r"```(?:html|markdown|md|text)?\s*([\s\S]*?)```", re.IGNORECASE)
_RE_MD_HEADING = re.compile(r"(?m)^\s{0,3}#{1,6}\s*")
_RE_MD_BOLD = re.compile(r"\*\*(.+?)\*\*")
_RE_MD_ITALIC = re.compile(r"(?<!\w)\*([^*\n]+?)\*(?!\w)")
_RE_SAFE_TAG_TOKEN = re.compile(r"(</?(?:b|i)>)", re.IGNORECASE)
_RE_LEAD_IN = re.compile(
    r"^\s*(?:(?:конечно[!.,:\s]*|вот\s+(?:краткий|короткий|ваш|твой)[^:\n]*:\s*|итог[^:\n]*:\s*)+)",
    re.IGNORECASE,
)


def _strip_all_tags(text: str) -> str:
    return re.sub(r"</?[a-zA-Z0-9]+>", "", text)


def _balance_basic_html(text: str) -> str:
    """Оставляет только корректно закрытые <b> и <i>, экранируя прочий <текст>."""
    parts = _RE_SAFE_TAG_TOKEN.split(text)
    stack: list[str] = []
    out: list[str] = []
    for part in parts:
        low = part.lower()
        if low in ("<b>", "<i>"):
            tag = low[1]
            stack.append(tag)
            out.append(f"<{tag}>")
        elif low in ("</b>", "</i>"):
            tag = low[2]
            if tag in stack:
                # Закрываем внутренние открытые теги при необходимости
                while stack:
                    top = stack.pop()
                    out.append(f"</{top}>")
                    if top == tag:
                        break
        else:
            out.append(html.escape(part, quote=False))
    while stack:
        out.append(f"</{stack.pop()}>")
    return "".join(out)


def _sanitize_ai_text(raw: str, max_chars: int = 0, allow_html: bool = True, single_paragraph: bool = False) -> str:
    """Очищает ответ LLM от эмодзи, Markdown-мусора, затяжных вступлений и лишней длины."""
    text = (raw or "").strip()
    if not text:
        return ""

    text = _RE_CODE_FENCE.sub(r"\1", text)
    text = _RE_EMOJI.sub("", text)
    text = _RE_MD_HEADING.sub("", text)
    text = _RE_LEAD_IN.sub("", text)

    if allow_html:
        text = _RE_MD_BOLD.sub(r"<b>\1</b>", text)
        text = _RE_MD_ITALIC.sub(r"<i>\1</i>", text)
        text = text.replace("*", "").replace("`", "")
    else:
        text = _strip_all_tags(text)
        text = _RE_MD_BOLD.sub(r"\1", text)
        text = _RE_MD_ITALIC.sub(r"\1", text)
        text = text.replace("*", "").replace("`", "")

    # Убираем сырые маркеры списков в начале строк для компактных блоков
    if single_paragraph:
        text = re.sub(r"(?m)^\s*(?:[-•*]|\d+[.)])\s+", "", text)
        text = " ".join(text.split())
    else:
        lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in text.splitlines()]
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if max_chars > 0:
        plain = _strip_all_tags(text)
        if len(plain) > max_chars:
            cut = plain[:max_chars]
            # Обрезаем строго по концу предложения или слова
            last_sent = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
            if last_sent >= max_chars // 2:
                text = cut[: last_sent + 1].strip()
            else:
                last_sp = cut.rfind(" ")
                text = (cut[:last_sp] if last_sp > 20 else cut).rstrip(" ,;:-") + "..."
            allow_html = False  # после аккуратного plain-обрезания теги больше не требуются

    if allow_html:
        return _balance_basic_html(text).strip()
    return _strip_all_tags(text).strip()


def _build_anonymized_digest(stats: YearStats, include_snippets: bool = True) -> str:
    """Собирает обезличенную сводку метрик (без реальных имён людей) для отправки в ИИ."""
    peak_m_idx = max(range(12), key=lambda i: stats.monthly_counts[i]) if any(stats.monthly_counts) else None
    peak_month_name = MONTHS_NOMINATIVE[peak_m_idx + 1] if peak_m_idx is not None else "нет"
    peak_month_val = stats.monthly_counts[peak_m_idx] if peak_m_idx is not None else 0

    lines = [
        f"Год: {stats.year}",
        f"Личных диалогов: {stats.dialogs_scanned} (с перепиской: {stats.dialogs_with_messages})",
        f"Всего сообщений: {stats.total_messages} (исходящих: {stats.outgoing_messages}, входящих: {stats.incoming_messages})",
        f"Макс. серия дней подряд: {stats.longest_streak_days}",
        f"Пиковый час: {stats.peak_hour:02d}:00-{stats.peak_hour:02d}:59 ({stats.peak_hour_count} сообщ.)"
        if stats.peak_hour is not None
        else "Пиковый час: нет данных",
        f"Доля ночных сообщений (00:00-05:59): {stats.night_owl_ratio:.1f}%",
        f"Самый активный день: {format_ru_date(stats.busiest_day, False)} ({stats.busiest_day_count} сообщ.)"
        if stats.busiest_day
        else "Самый активный день: нет данных",
        f"Самый активный месяц: {peak_month_name} ({peak_month_val} сообщ.)",
        f"Медиана ответа: {format_duration_ru(stats.median_reply_seconds)} "
        f"(среднее: {format_duration_ru(stats.mean_reply_seconds)})",
        f"Инициативность (пишет первым после паузы): "
        f"{stats.initiation_outgoing_pct:.0f}%" if stats.initiation_outgoing_pct is not None else "Инициативность: нет данных",
        f"Средняя длина сообщения: {stats.avg_message_length:.0f} символов",
        f"Медиа: голосовые={stats.media.voice}, кружки={stats.media.video_note}, "
        f"фото={stats.media.photo}, стикеры={stats.media.sticker}, гиф={stats.media.gif}",
        f"Стиль общения: {stats.archetype_title}",
        f"Главный день недели: {WEEKDAYS_RU[stats.peak_weekday]} (выходные Сб-Вс: {stats.weekend_ratio:.0f}%)"
        if stats.peak_weekday is not None
        else f"Доля выходных: {stats.weekend_ratio:.0f}%",
        "Сезоны (сообщения): " + ", ".join(f"{k}={v}" for k, v in stats.season_counts.items())
        if stats.season_counts
        else "Сезоны: нет данных",
    ]

    if stats.person_of_year is not None:
        lines.append(
            f"Главный человек года: {stats.person_of_year.total_messages} сообщ. "
            f"({stats.person_of_year.share_percent:.0f}% всех чатов, "
            f"исх/вх = {stats.person_of_year.outgoing_messages}/{stats.person_of_year.incoming_messages})"
        )

    if stats.forgotten_chat is not None:
        lines.append(
            f"Диалог на паузе: {stats.forgotten_chat.total_messages} сообщ. в первой половине года, "
            f"тишина уже {stats.forgotten_chat.days_silent} дн."
        )

    if include_snippets and stats.ai_snippets_enabled and stats.ai_snippets:
        lines.append("\nКороткие обезличенные отрывки для понимания настроения:")
        for idx, snip in enumerate(stats.ai_snippets[:8], start=1):
            lines.append(f"{idx}. [{snip.date_label}] «{snip.text}»")

    return "\n".join(lines)


def _extract_gemini_rest_text(payload: dict) -> str:
    """Извлекает финальный текст ответа модели из JSON ответа v1/interactions."""
    for step in reversed(payload.get("steps") or ()):
        if isinstance(step, dict) and step.get("type") == "model_output":
            parts = [
                str(part.get("text") or "")
                for part in (step.get("content") or ())
                if isinstance(part, dict) and part.get("text")
            ]
            joined = "".join(parts).strip()
            if joined:
                return joined
    for out in reversed(payload.get("outputs") or ()):
        if isinstance(out, dict) and out.get("text"):
            return str(out["text"]).strip()
    return str(payload.get("output_text") or "").strip()


async def _call_gemini_rest(prompt: str, settings: Settings, candidate_models: list[str]) -> Optional[str]:
    """Прямой async REST-вызов Gemini v1/interactions через aiohttp."""
    url = "https://generativelanguage.googleapis.com/v1/interactions"
    headers = {
        "x-goog-api-key": settings.gemini_api_key or "",
        "Content-Type": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for model_name in candidate_models:
            payload = {
                "model": model_name,
                "input": prompt,
                "system_instruction": _SYSTEM_PROMPT,
                "store": False,
            }
            try:
                async with session.post(url, headers=headers, json=payload) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        logger.warning("Ошибка Gemini REST (%s, HTTP %s): %s", model_name, resp.status, body[:180])
                        continue
                    data = await resp.json()
                    text = _extract_gemini_rest_text(data)
                    if text:
                        return text
            except Exception as exc:
                logger.warning("Ошибка Gemini REST (%s): %s: %s", model_name, type(exc).__name__, str(exc)[:180])
    return None


async def _call_gemini(prompt: str, settings: Settings) -> Optional[str]:
    """Асинхронный вызов Gemini API (google-genai SDK или aiohttp v1/interactions) с store=False."""
    if not settings.gemini_api_key:
        return None
    candidate_models = list(
        dict.fromkeys([settings.gemini_model, "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"])
    )
    try:
        from google import genai
    except ImportError:
        return await _call_gemini_rest(prompt, settings, candidate_models)

    try:
        client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options={"timeout": 25000, "retry_options": {"attempts": 1}},
        )
    except Exception:
        client = genai.Client(api_key=settings.gemini_api_key, http_options={"timeout": 25000})

    for model_name in candidate_models:
        try:
            interaction = await asyncio.wait_for(
                client.aio.interactions.create(
                    model=model_name,
                    input=prompt,
                    system_instruction=_SYSTEM_PROMPT,
                    store=False,
                ),
                timeout=25.0,
            )
            text = (getattr(interaction, "output_text", None) or "").strip()
            if text:
                return text
        except Exception as exc:
            logger.warning("Ошибка Gemini API (%s): %s: %s", model_name, type(exc).__name__, str(exc)[:200])
    return None


async def _call_openai_compatible(prompt: str, settings: Settings) -> Optional[str]:
    """Асинхронный вызов OpenAI-совместимого endpoint через aiohttp."""
    if not settings.openai_api_key:
        return None

    url = f"{settings.openai_base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.openai_model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.7,
        "max_tokens": 500,
    }

    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, headers=headers, json=payload) as resp:
                if resp.status >= 400:
                    err_body = await resp.text()
                    logger.warning("OpenAI-compatible API вернул %s: %s", resp.status, err_body[:240])
                    return None
                data = await resp.json()
                choices = data.get("choices") or []
                if not choices:
                    return None
                content = choices[0].get("message", {}).get("content", "")
                return content.strip() or None
    except Exception as exc:
        logger.warning("Ошибка OpenAI-compatible запроса: %s", exc)
        return None


async def _ask_llm(
    prompt: str,
    settings: Settings,
    *,
    max_chars: int = 0,
    allow_html: bool = True,
    single_paragraph: bool = False,
) -> Optional[str]:
    """Вызывает настроенный LLM-провайдер и гарантированно очищает ответ от мусора."""
    provider = settings.ai_provider.lower()
    raw_res: Optional[str] = None
    if provider == "gemini":
        raw_res = await _call_gemini(prompt, settings)
    elif provider == "openai":
        raw_res = await _call_openai_compatible(prompt, settings)
    elif provider != "none":
        if settings.gemini_api_key:
            raw_res = await _call_gemini(prompt, settings)
        if not raw_res and settings.openai_api_key:
            raw_res = await _call_openai_compatible(prompt, settings)

    if not raw_res:
        return None
    cleaned = _sanitize_ai_text(
        raw_res,
        max_chars=max_chars,
        allow_html=allow_html,
        single_paragraph=single_paragraph,
    )
    return cleaned or None


def _fallback_year_review(stats: YearStats) -> str:
    """Короткий локальный обзор года без эмодзи и технического шума."""
    if stats.total_messages == 0:
        return (
            "Личные чаты в этом году были максимально тихими — похоже, главное общение "
            "проходило вживую или в общих беседах."
        )

    balance_note = (
        "Ты чаще задаёшь тон и пишешь первым"
        if (stats.initiation_outgoing_pct or 50) >= 55
        else "К тебе часто приходят за разговором первыми"
        if (stats.initiation_outgoing_pct or 50) <= 45
        else "Разговоры начинаются примерно поровну с обеих сторон"
    )
    media_note = (
        "Голосовые и кружки заметно заменили длинные тексты"
        if (stats.media.voice + stats.media.video_note) >= 80
        else "У тебя ровный баланс коротких реплик, фото и стикеров"
    )
    peak_text = f"{stats.peak_hour:02d}:00" if stats.peak_hour is not None else "весь день"
    return (
        f"<b>Стиль года — {html.escape(stats.archetype_title)}.</b> "
        f"{balance_note}, пик активности приходится на <b>{peak_text}</b>, "
        f"а медианный ответ занимает <b>{format_duration_ru(stats.median_reply_seconds)}</b>. "
        f"{media_note}."
    )


def _fallback_snippets_analysis(stats: YearStats) -> str:
    """Короткий локальный вывод по настроению моментов года."""
    if stats.ai_snippets_enabled and stats.ai_snippets:
        return "Эти короткие отрывки лучше всего передают настроение года — в них живые планы, тёплая поддержка и яркие эмоции."
    return "В этом году переписки были короткими и деловыми — больше встреч, быстрых планов и реакций."


def _fallback_icebreakers(stats: YearStats) -> str:
    """Локальные идеи для возвращения диалога на паузе."""
    if stats.forgotten_chat is None:
        return "Похоже, в твоих диалогах не осталось потерянных связей — общение держалось стабильно весь год."
    name = html.escape(stats.forgotten_chat.name)
    return (
        f"<b>Как легко написать «{name}»:</b>\n"
        f"1. «Привет! Вспомнил наши переписки начала {stats.year} — как ты, что нового?»\n"
        f"2. «Давно не списывались с {format_ru_date(stats.forgotten_chat.last_message_dt, False)} — как насчёт кофе на неделе?»"
    )


async def generate_year_review(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Возвращает короткий обзор года (до 450 символов)."""
    digest = _build_anonymized_digest(stats, include_snippets=True)
    prompt = (
        "На основе этой статистики напиши живой и тёплый итог года для пользователя (3-4 коротких предложения, до 420 символов).\n"
        "Отрази стиль общения, главный пик по времени, скорость ответа и динамику по сезонам.\n"
        "Без эмодзи, без заголовков, без Markdown-звёздочек.\n\n"
        f"Данные:\n{digest}"
    )

    llm_text = await _ask_llm(prompt, settings, max_chars=450, allow_html=True)
    if llm_text:
        return llm_text, True
    return _fallback_year_review(stats), False


async def analyze_interesting_messages(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Возвращает 1-2 коротких предложения об общем настроении ярких отрывков (без дублирования цитат)."""
    if not stats.ai_snippets_enabled or not stats.ai_snippets:
        return _fallback_snippets_analysis(stats), False

    digest = _build_anonymized_digest(stats, include_snippets=True)
    prompt = (
        "Перед тобой короткие отрывки сообщений, которые уже показаны пользователю на карточке прямо под этим текстом.\n"
        "Напиши строго 2 коротких предложения (максимум 180 символов суммарно) про общее настроение и атмосферу этих моментов.\n"
        "НЕ цитируй сами сообщения, НЕ делай нумерованный список, НЕ пиши «Собеседник #1», без эмодзи и без звёздочек.\n\n"
        f"Отрывки и статистика:\n{digest}"
    )

    llm_text = await _ask_llm(prompt, settings, max_chars=210, allow_html=False, single_paragraph=True)
    if llm_text:
        return llm_text, True
    return _fallback_snippets_analysis(stats), False


async def generate_forgotten_chat_icebreakers(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Генерирует короткие варианты сообщения для возобновления общения."""
    if stats.forgotten_chat is None:
        return _fallback_icebreakers(stats), False

    digest = _build_anonymized_digest(stats, include_snippets=False)
    prompt = (
        f"С человеком было {stats.forgotten_chat.total_messages} сообщений, но пауза длится "
        f"{stats.forgotten_chat.days_silent} дн.\n"
        "Предложи 2 коротких естественных варианта первого сообщения без обращения по имени и без эмодзи.\n\n"
        f"Контекст:\n{digest}"
    )

    llm_text = await _ask_llm(prompt, settings, max_chars=420, allow_html=False)
    if llm_text:
        return llm_text, True
    return _fallback_icebreakers(stats), False


async def answer_custom_question(stats: YearStats, question: str, settings: Settings) -> tuple[str, bool]:
    """Краткий ответ по статистике без технического мусора."""
    clean_q = " ".join(question.split())[:400]
    digest = _build_anonymized_digest(stats, include_snippets=True)
    prompt = (
        f"Вопрос пользователя о его итогах года: «{clean_q}».\n"
        "Ответь в 2-3 коротких предложениях по существу, без эмодзи и без Markdown.\n\n"
        f"Данные:\n{digest}"
    )

    llm_text = await _ask_llm(prompt, settings, max_chars=380, allow_html=True, single_paragraph=True)
    if llm_text:
        return llm_text, True

    peak_txt = f"{stats.peak_hour:02d}:00" if stats.peak_hour is not None else "разное время"
    return (
        f"За {stats.year} год собрано <b>{format_number(stats.total_messages)}</b> сообщений, "
        f"твой стиль — <b>{html.escape(stats.archetype_title)}</b>, а главный пик общения — около <b>{peak_txt}</b>."
    ), False


def _fallback_fact(stats: YearStats, index: int = 0) -> str:
    """Короткие чистые факты по цифрам года."""
    facts: list[str] = []
    if stats.total_messages > 0:
        approx_chars = int(stats.outgoing_messages * stats.avg_message_length)
        pages = max(1, approx_chars // 1800)
        facts.append(
            f"За год ты написал на {format_number(pages)} книжных страниц текста — хватило бы на целую повесть."
        )
    audio_sec = stats.media.voice_duration_sec + stats.media.video_note_duration_sec
    if audio_sec >= 60:
        facts.append(
            f"Общая длина голосовых и кружков (~{format_duration_ru(audio_sec)}) сопоставима с небольшим сезоном подкаста."
        )
    if stats.peak_hour is not None:
        facts.append(
            f"Пик общения приходится на {stats.peak_hour:02d}:00, а доля ночных сообщений составляет {stats.night_owl_ratio:.0f}%."
        )
    if not facts:
        return "В следующем году личные диалоги принесут ещё больше ярких историй."
    return facts[index % len(facts)]


async def generate_card_intro_fact(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Короткое лаконичное наблюдение о стиле общения (1-2 предложения, до 165 символов)."""
    digest = _build_anonymized_digest(stats, include_snippets=True)
    prompt = (
        "Напиши ровно 1-2 очень коротких предложения (строго до 155 символов) о стиле общения этого человека за год: "
        "живое наблюдение или наглядное сравнение по его цифрам. "
        "Без заголовков, без эмодзи, без кавычек и без слов «Собеседник #1».\n\n"
        f"Данные:\n{digest}"
    )
    llm_text = await _ask_llm(prompt, settings, max_chars=175, allow_html=False, single_paragraph=True)
    if llm_text:
        return llm_text, True
    return _fallback_fact(stats, 0), False


async def generate_interesting_fact(
    stats: YearStats,
    settings: Settings,
    context_topic: str = "general",
    seen_facts: Optional[list[str]] = None,
) -> tuple[str, bool]:
    """Короткий интересный факт по статистике (без эмодзи и воды)."""
    topic_hints = {
        "details": "прокомментируй скорость ответа, серию дней или инициативность в одном ярком сравнении.",
        "share": "придумай 1 короткую живую фразу о том, чем запомнился год в переписках.",
        "random_fact": "переведи цифры года в неожиданное бытовое сравнение.",
    }
    instruction = topic_hints.get(context_topic, topic_hints["random_fact"])
    avoid_block = ""
    if seen_facts:
        joined = "\n".join(f"- {_strip_all_tags(f)[:120]}" for f in seen_facts[-4:])
        avoid_block = f"\nНе повторяй эти мысли:\n{joined}\n"

    digest = _build_anonymized_digest(stats, include_snippets=True)
    prompt = (
        f"Задача: {instruction}\n"
        "Ответь в 1-2 коротких предложениях (до 180 символов), без эмодзи и без Markdown.\n"
        f"{avoid_block}\nДанные:\n{digest}"
    )
    llm_text = await _ask_llm(prompt, settings, max_chars=210, allow_html=False, single_paragraph=True)
    if llm_text:
        return llm_text, True
    idx = len(seen_facts) if seen_facts else 1
    return _fallback_fact(stats, idx), False


async def generate_quiz_commentary(
    stats: YearStats,
    score: int,
    total: int,
    history: list[tuple[str, bool]],
    settings: Settings,
) -> tuple[str, bool]:
    """Короткий комментарий по статистике (сохранён для обратной совместимости API)."""
    digest = _build_anonymized_digest(stats, include_snippets=False)
    prompt = (
        f"Напиши короткое наблюдение по чатам за {stats.year} год (2 предложения, до 180 символов), без эмодзи.\n\n"
        f"Статистика:\n{digest}"
    )
    llm_text = await _ask_llm(prompt, settings, max_chars=200, allow_html=False, single_paragraph=True)
    if llm_text:
        return llm_text, True
    return _fallback_fact(stats, score), False


def build_awards_block(stats: YearStats) -> str:
    """Формирует чистый список номинаций года с реальными собеседниками."""
    lines = [f"<b>Номинации {stats.year} года</b>\n"]
    if stats.person_of_year is not None:
        poy = stats.person_of_year
        lines.append(
            f"<b>Человек года:</b> {html.escape(poy.name)} "
            f"({format_number(poy.total_messages)} сообщ., взаимность {poy.symmetry_pct:.0f}%)"
        )
    if stats.fastest_reply_contact is not None:
        name, sec = stats.fastest_reply_contact
        lines.append(f"<b>Быстрый отклик:</b> {html.escape(name)} (~{format_duration_ru(sec)})")
    if stats.voice_partner is not None:
        name, cnt = stats.voice_partner
        lines.append(f"<b>Голос года:</b> {html.escape(name)} ({format_number(cnt)} аудио и кружков)")
    if stats.night_partner is not None:
        name, cnt = stats.night_partner
        lines.append(f"<b>Полуночник года:</b> {html.escape(name)} ({format_number(cnt)} ночных сообщ.)")
    if stats.sticker_partner is not None:
        name, cnt = stats.sticker_partner
        lines.append(f"<b>Стикер-дуэт:</b> {html.escape(name)} ({format_number(cnt)} стикеров)")
    if stats.most_balanced_partner is not None:
        name, sym = stats.most_balanced_partner
        lines.append(f"<b>Идеальный баланс:</b> {html.escape(name)} (взаимность {sym:.0f}%)")
    if stats.longread_partner is not None:
        name, avg_len = stats.longread_partner
        lines.append(f"<b>Длинные истории:</b> {html.escape(name)} (в среднем {avg_len:.0f} симв.)")
    return "\n".join(lines)


async def generate_awards_ceremony(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Номинации года + 1-2 коротких предложения без лишнего шума."""
    awards_text = build_awards_block(stats)
    digest = _build_anonymized_digest(stats, include_snippets=False)
    prompt = (
        "Напиши 2 коротких предложения о характере общения по этим цифрам. Без эмодзи и без звёздочек.\n\n"
        f"Статистика:\n{digest}"
    )
    speech = await _ask_llm(prompt, settings, max_chars=220, allow_html=False, single_paragraph=True)
    if speech:
        return f"{awards_text}\n\n{html.escape(speech)}", True
    return awards_text, False


async def generate_year_movie_pitch(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Краткое описание года для обратной совместимости эндпоинта."""
    digest = _build_anonymized_digest(stats, include_snippets=False)
    prompt = (
        f"Коротко опиши {stats.year} год пользователя в 2-3 предложениях (до 240 символов), без эмодзи и без списков.\n\n"
        f"Данные:\n{digest}"
    )
    llm_text = await _ask_llm(prompt, settings, max_chars=260, allow_html=False, single_paragraph=True)
    if llm_text:
        return llm_text, True

    top_season = max(stats.season_counts.items(), key=lambda kv: kv[1])[0] if stats.season_counts else "Осень"
    return (
        f"Главный сезон года — {top_season}, стиль общения — «{stats.archetype_title}», "
        f"а лучшая серия без пауз длилась {stats.longest_streak_days} дн."
    ), False


async def generate_2027_prediction(stats: YearStats, settings: Settings) -> tuple[str, bool]:
    """Краткий прогноз на следующий год без эмодзи и бинго-шума."""
    next_year = stats.year + 1
    digest = _build_anonymized_digest(stats, include_snippets=False)
    prompt = (
        f"Напиши короткое доброе пожелание на {next_year} год (2 предложения, до 200 символов) на основе ритма общения, без эмодзи.\n\n"
        f"Данные:\n{digest}"
    )
    llm_text = await _ask_llm(prompt, settings, max_chars=220, allow_html=False, single_paragraph=True)
    if llm_text:
        return llm_text, True

    return f"Пусть в {next_year} году будет ещё больше тёплых диалогов и быстрых встреч вживую.", False
