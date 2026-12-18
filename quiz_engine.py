"""Интерактивный персонализированный квиз «Насколько хорошо ты знаешь свои чаты»."""

from __future__ import annotations

import html
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from stats_collector import (
    MONTHS_NOMINATIVE,
    YearStats,
    format_duration_ru,
    format_number,
    format_ru_date,
)


@dataclass(slots=True)
class QuizQuestion:
    """Один вопрос персонализированного квиза с 4 вариантами ответа."""

    key: str
    prompt: str
    options: list[str]
    correct_index: int
    explanation: str


@dataclass(slots=True)
class QuizSession:
    """Состояние прохождения квиза пользователем в RAM."""

    questions: list[QuizQuestion]
    current_index: int = 0
    score: int = 0
    history: list[tuple[str, bool]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.questions)

    @property
    def is_finished(self) -> bool:
        return self.current_index >= len(self.questions)

    @property
    def current_question(self) -> Optional[QuizQuestion]:
        if self.is_finished:
            return None
        return self.questions[self.current_index]


def _shuffled_question(key: str, prompt: str, correct: str, distractors: list[str], explanation: str) -> Optional[QuizQuestion]:
    """Формирует вопрос с перемешанными уникальными вариантами."""
    unique_distractors: list[str] = []
    seen = {correct}
    for item in distractors:
        if item and item not in seen:
            seen.add(item)
            unique_distractors.append(item)
        if len(unique_distractors) == 3:
            break

    if len(unique_distractors) < 3:
        return None

    options = [correct, *unique_distractors]
    random.shuffle(options)
    return QuizQuestion(
        key=key,
        prompt=prompt,
        options=options,
        correct_index=options.index(correct),
        explanation=explanation,
    )


def _unique_contact_distractors(all_names: list[str], exclude: str) -> list[str]:
    pool = [name for name in dict.fromkeys(all_names) if name != exclude]
    random.shuffle(pool)
    return pool[:3]


def _scaled_number_distractors(real_val: int, min_step: int = 15) -> list[str]:
    """Подбирает правдоподобные уникальные числовые варианты вокруг реального значения."""
    if real_val <= 10:
        candidates = [0, 3, 7, 14, 22, 35]
        return [format_number(c) for c in candidates if c != real_val][:3]

    multipliers = (0.42, 0.72, 1.38, 1.75, 2.25)
    vals: list[int] = []
    for mult in multipliers:
        cand = int(round(real_val * mult))
        if abs(cand - real_val) < min_step:
            cand = real_val + min_step if mult > 1 else max(0, real_val - min_step)
        if cand != real_val and cand not in vals and cand >= 0:
            vals.append(cand)

    step = max(1, min_step)
    k = 1
    while len(vals) < 3:
        for cand in (real_val + k * step, real_val - k * step):
            if cand >= 0 and cand != real_val and cand not in vals:
                vals.append(cand)
                if len(vals) >= 3:
                    break
        k += 1

    random.shuffle(vals)
    return [format_number(v) for v in vals[:3]]


def build_quiz(stats: YearStats, max_questions: int = 5) -> QuizSession:
    """Генерирует персональный квиз до 5 вопросов по реальной статистике пользователя."""
    candidates: list[QuizQuestion] = []

    # 1. Человек года
    if stats.person_of_year is not None and len(stats.all_contact_names) >= 4:
        correct_name = stats.person_of_year.name
        q = _shuffled_question(
            key="person_of_year",
            prompt=f"👤 Кто стал твоим главным собеседником в {stats.year} году?",
            correct=correct_name,
            distractors=_unique_contact_distractors(stats.all_contact_names, correct_name),
            explanation=(
                f"Это <b>{html.escape(correct_name)}</b> — с этим человеком накопилось "
                f"<b>{format_number(stats.person_of_year.total_messages)}</b> сообщений "
                f"({stats.person_of_year.share_percent:.0f}% всех личек)!"
            ),
        )
        if q:
            candidates.append(q)

    # 2. Забытый чат
    if stats.forgotten_chat is not None and len(stats.all_contact_names) >= 4:
        fg_name = stats.forgotten_chat.name
        q = _shuffled_question(
            key="forgotten_chat",
            prompt="🕰 Какой чат активно жил в начале года, но затих до осени?",
            correct=fg_name,
            distractors=_unique_contact_distractors(stats.all_contact_names, fg_name),
            explanation=(
                f"Диалог с <b>{html.escape(fg_name)}</b> набрал <b>{format_number(stats.forgotten_chat.total_messages)}</b> "
                f"сообщений, но затих после {format_ru_date(stats.forgotten_chat.last_message_dt)}."
            ),
        )
        if q:
            candidates.append(q)

    # 3. Пиковый час
    if stats.peak_hour is not None:
        h = stats.peak_hour
        correct_hour = f"{h:02d}:00 – {h:02d}:59"
        offsets = [3, 7, 11, 16, 20]
        random.shuffle(offsets)
        hour_decoys = [f"{(h + off) % 24:02d}:00 – {(h + off) % 24:02d}:59" for off in offsets[:3]]
        q = _shuffled_question(
            key="peak_hour",
            prompt=f"⏰ В какой час в {stats.year} году ты переписывался активнее всего?",
            correct=correct_hour,
            distractors=hour_decoys,
            explanation=(
                f"Твой прайм-тайм — <b>{correct_hour}</b> "
                f"(<b>{format_number(stats.peak_hour_count)}</b> сообщений за этот час суток!)."
            ),
        )
        if q:
            candidates.append(q)

    # 4. Самый активный месяц
    if any(stats.monthly_counts):
        peak_m_idx = max(range(12), key=lambda i: stats.monthly_counts[i])
        correct_month = MONTHS_NOMINATIVE[peak_m_idx + 1]
        other_months = [MONTHS_NOMINATIVE[i + 1] for i in range(12) if i != peak_m_idx]
        random.shuffle(other_months)
        q = _shuffled_question(
            key="peak_month",
            prompt=f"📅 Какой месяц {stats.year} года стал самым болтливым?",
            correct=correct_month,
            distractors=other_months[:3],
            explanation=(
                f"Рекордный месяц — <b>{correct_month}</b>: "
                f"<b>{format_number(stats.monthly_counts[peak_m_idx])}</b> сообщений!"
            ),
        )
        if q:
            candidates.append(q)

    # 5. Голосовые + кружки
    audio_total = stats.media.voice + stats.media.video_note
    if audio_total > 0:
        correct_audio = format_number(audio_total)
        q = _shuffled_question(
            key="audio_count",
            prompt=f"🎙 Сколько голосовых сообщений и кружков было в твоих личных чатах?",
            correct=correct_audio,
            distractors=_scaled_number_distractors(audio_total, min_step=5),
            explanation=(
                f"Насчиталось <b>{correct_audio}</b> аудио/видео-заметок "
                f"(голосовых: {format_number(stats.media.voice)}, кружков: {format_number(stats.media.video_note)})."
            ),
        )
        if q:
            candidates.append(q)

    # 6. Самый активный день
    if stats.busiest_day is not None:
        real_day = stats.busiest_day
        correct_day = format_ru_date(real_day, include_year=False)
        day_decoys: list[str] = []
        for shift in (-41, -17, 19, 53, 88, -75):
            cand_date = real_day + timedelta(days=shift)
            if cand_date.year != stats.year:
                cand_date = date(stats.year, max(1, (real_day.month + 4) % 12 or 12), min(28, real_day.day))
            lbl = format_ru_date(cand_date, include_year=False)
            if lbl != correct_day and lbl not in day_decoys:
                day_decoys.append(lbl)
        q = _shuffled_question(
            key="busiest_day",
            prompt="🔥 Какой день стал абсолютным рекордом активности за год?",
            correct=correct_day,
            distractors=day_decoys[:3],
            explanation=(
                f"Самый жаркий день — <b>{correct_day}</b>: "
                f"целых <b>{format_number(stats.busiest_day_count)}</b> сообщений за сутки!"
            ),
        )
        if q:
            candidates.append(q)

    # 7. Медиана времени ответа
    if stats.median_reply_seconds is not None:
        correct_reply = format_duration_ru(stats.median_reply_seconds)
        sample_buckets = [35, 180, 720, 2100, 5400, 12600]
        reply_decoys = [
            format_duration_ru(sec)
            for sec in sample_buckets
            if abs(sec - stats.median_reply_seconds) > max(60.0, stats.median_reply_seconds * 0.45)
        ]
        random.shuffle(reply_decoys)
        q = _shuffled_question(
            key="reply_speed",
            prompt="⚡ Как быстро ты обычно отвечаешь собеседникам (по медиане)?",
            correct=correct_reply,
            distractors=reply_decoys[:3],
            explanation=f"Твоё медианное время ответа — <b>{correct_reply}</b>!",
        )
        if q:
            candidates.append(q)

    # 8. Общее число сообщений (надежный запасной вопрос)
    if stats.total_messages > 0:
        correct_total = format_number(stats.total_messages)
        q = _shuffled_question(
            key="total_messages",
            prompt=f"💬 Сколько всего сообщений собралось в твоих топ-диалогах за {stats.year}?",
            correct=correct_total,
            distractors=_scaled_number_distractors(stats.total_messages, min_step=25),
            explanation=f"За {stats.year} год вышло ровно <b>{correct_total}</b> сообщений!",
        )
        if q:
            candidates.append(q)

    selected = candidates[:max_questions]
    return QuizSession(questions=selected)


def get_quiz_verdict(score: int, total: int) -> tuple[str, str]:
    """Возвращает игровой титул и комментарий по результатам квиза."""
    if total == 0:
        return "Наблюдатель", "Для квиза пока слишком мало данных в чатах."
    ratio = score / total
    if ratio >= 0.99:
        return "🔮 Телепат переписок", "Абсолютный рекорд! Ты помнишь свои чаты до каждого кружка и даты."
    if ratio >= 0.75:
        return "🧠 Архивариус Telegram", "Отличная память! У тебя всё под контролем и интуиция не подводит."
    if ratio >= 0.5:
        return "📱 Человек момента", "Неплохо! Главные события помнишь, а мелочи пусть хранит история."
    if ratio > 0:
        return "🌊 Живёшь в потоке", "Общения было так много, что удержать все цифры в голове просто невозможно!"
    return "🐠 Золотая рыбка 2026", "Зато каждый новый диалог для тебя — как в первый раз!"
