"""Генерация плавной видео-истории итогов года (1080x1920, 60 FPS, MP4) с переходами."""

from __future__ import annotations

import logging
import math
import os
import shutil
import subprocess
import tempfile
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw

from card_generator import (
    CARD_HEIGHT,
    CARD_WIDTH,
    SHORT_MONTHS,
    FontManager,
    _clean_text,
    _draw_glass_card,
    _draw_icon_calendar,
    _draw_icon_circle,
    _draw_icon_clock,
    _draw_icon_photo,
    _draw_icon_sticker,
    _draw_icon_voice,
    _fit_text,
    _initials,
    _measure_text,
    render_recap_card_image,
)
from stats_collector import YearStats, format_duration_ru, format_number, format_ru_date

logger = logging.getLogger(__name__)

VIDEO_FPS = 60
VIDEO_DURATION_SEC = 12.5
TOTAL_FRAMES = int(VIDEO_FPS * VIDEO_DURATION_SEC)  # 750 кадров при 60 FPS


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def _ease_out_cubic(t: float) -> float:
    t = _clamp01(t)
    return 1.0 - (1.0 - t) ** 3


def _ease_out_quint(t: float) -> float:
    t = _clamp01(t)
    return 1.0 - (1.0 - t) ** 5


def _ease_in_out_cubic(t: float) -> float:
    t = _clamp01(t)
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def _ease_out_back(t: float) -> float:
    t = _clamp01(t)
    c1 = 1.25
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def _segment_progress(sec: float, start: float, dur: float) -> float:
    if dur <= 0:
        return 1.0
    return _clamp01((sec - start) / dur)


def _scene_window(sec: float, enter_s: float, exit_s: float, fade_in: float = 0.5, fade_out: float = 0.55) -> tuple[float, float]:
    """Возвращает (alpha, y_shift) для плавного появления и ухода сцены."""
    if sec < enter_s or sec > exit_s + fade_out:
        return 0.0, 0
    if sec < enter_s + fade_in:
        p = _ease_out_cubic((sec - enter_s) / fade_in)
        return p, (1.0 - p) * 70.0
    if sec > exit_s:
        p = _ease_in_out_cubic((sec - exit_s) / fade_out)
        return 1.0 - p, -p * 80.0
    return 1.0, 0.0


def _make_base_gradient_np() -> np.ndarray:
    top = np.array([7, 10, 20], dtype=np.float32)
    mid = np.array([15, 22, 42], dtype=np.float32)
    bot = np.array([8, 12, 24], dtype=np.float32)
    y = np.arange(CARD_HEIGHT, dtype=np.float32)[:, None]
    mid_y = CARD_HEIGHT * 0.45

    grad = np.empty((CARD_HEIGHT, 1, 3), dtype=np.uint8)
    upper = y <= mid_y
    t_up = y[upper] / mid_y
    t_lo = (y[~upper] - mid_y) / (CARD_HEIGHT - mid_y)
    grad[upper[:, 0], 0] = (top + (mid - top) * t_up[:, None]).astype(np.uint8)
    grad[~upper[:, 0], 0] = (mid + (bot - mid) * t_lo[:, None]).astype(np.uint8)
    return np.repeat(grad, CARD_WIDTH, axis=1)


def _make_glow_blob(size: int, color_rgb: tuple[int, int, int]) -> np.ndarray:
    """Предварительно строит мягкое радиальное свечение без размытия в каждом кадре."""
    coords = np.linspace(-1.0, 1.0, size, dtype=np.float32)
    xx, yy = np.meshgrid(coords, coords)
    falloff = np.exp(-(xx * xx + yy * yy) * 4.2)[..., None]
    rgb = np.array(color_rgb, dtype=np.float32)[None, None, :]
    return np.clip(falloff * rgb, 0, 255).astype(np.uint8)


def _add_glow_blob(frame_rgb: np.ndarray, blob_rgb: np.ndarray, cx: int, cy: int) -> None:
    bh, bw = blob_rgb.shape[:2]
    x = cx - bw // 2
    y = cy - bh // 2
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(CARD_WIDTH, x + bw), min(CARD_HEIGHT, y + bh)
    if x0 >= x1 or y0 >= y1:
        return
    bx0, by0 = x0 - x, y0 - y
    bx1, by1 = bx0 + (x1 - x0), by0 + (y1 - y0)
    frame_rgb[y0:y1, x0:x1] = cv2.add(frame_rgb[y0:y1, x0:x1], blob_rgb[by0:by1, bx0:bx1])


def _composite_rgba(
    frame_rgb: np.ndarray,
    sprite_rgba: np.ndarray,
    x: int,
    y: int,
    opacity: float = 1.0,
    scale: float = 1.0,
) -> None:
    """Быстрое векторное наложение RGBA-спрайта с обрезкой по границам кадра."""
    if opacity <= 0.01:
        return
    src = sprite_rgba
    if abs(scale - 1.0) > 0.002:
        sh, sw = sprite_rgba.shape[:2]
        nw = max(2, int(round(sw * scale)))
        nh = max(2, int(round(sh * scale)))
        src = cv2.resize(sprite_rgba, (nw, nh), interpolation=cv2.INTER_LINEAR)
        x = x + (sw - nw) // 2
        y = y + (sh - nh) // 2

    sh, sw = src.shape[:2]
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(CARD_WIDTH, x + sw)
    y1 = min(CARD_HEIGHT, y + sh)
    if x0 >= x1 or y0 >= y1:
        return

    sx0, sy0 = x0 - x, y0 - y
    sx1, sy1 = sx0 + (x1 - x0), sy0 + (y1 - y0)

    patch = src[sy0:sy1, sx0:sx1]
    alpha_u16 = (patch[:, :, 3:4].astype(np.uint16) * int(round(_clamp01(opacity) * 255))) // 255
    if not np.any(alpha_u16):
        return

    inv_u16 = 255 - alpha_u16
    dst_slice = frame_rgb[y0:y1, x0:x1]
    blended = (patch[:, :, :3].astype(np.uint16) * alpha_u16 + dst_slice.astype(np.uint16) * inv_u16) // 255
    frame_rgb[y0:y1, x0:x1] = blended.astype(np.uint8)


def _new_sprite(w: int, h: int) -> Image.Image:
    return Image.new("RGBA", (w, h), (0, 0, 0, 0))


def _draw_pill_sprite(
    text: str,
    font,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int],
    text_color: tuple[int, int, int, int],
    pad_x: int = 24,
    pad_y: int = 12,
) -> np.ndarray:
    probe = ImageDraw.Draw(_new_sprite(10, 10))
    bbox = probe.textbbox((0, 0), text, font=font)
    tw, th = int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])
    w, h = tw + pad_x * 2, th + pad_y * 2
    img = _new_sprite(w, h)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=fill, outline=outline, width=2)
    draw.text((pad_x - bbox[0], pad_y - bbox[1]), text, font=font, fill=text_color)
    return np.asarray(img)


def _build_intro_sprites(stats: YearStats, fonts: FontManager) -> dict[str, np.ndarray]:
    # Большой бейдж года
    yr_img = _new_sprite(560, 260)
    yd = ImageDraw.Draw(yr_img)
    yr_str = str(stats.year)
    yr_font = fonts.get(164, bold=True)
    yb = yd.textbbox((0, 0), yr_str, font=yr_font)
    yw, yh = yb[2] - yb[0], yb[3] - yb[1]
    yd.text(((560 - yw) // 2 - yb[0], (260 - yh) // 2 - yb[1]), yr_str, font=yr_font, fill=(103, 232, 249, 255))

    # Заголовок
    title_img = _new_sprite(920, 120)
    td = ImageDraw.Draw(title_img)
    title = "ТВОИ ИТОГИ ГОДА"
    t_font = fonts.get(58, bold=True)
    tb = td.textbbox((0, 0), title, font=t_font)
    td.text(((920 - (tb[2] - tb[0])) // 2 - tb[0], 18 - tb[1]), title, font=t_font, fill=(248, 250, 252, 255))

    # Карточка профиля и архетипа
    prof_img = _new_sprite(860, 280)
    _draw_glass_card(prof_img, (0, 0, 860, 280), fill=(17, 25, 48, 225), outline=(99, 102, 241, 180), radius=34)
    pd = ImageDraw.Draw(prof_img)
    owner = _clean_text(stats.owner_name, "Пользователь")
    owner_fit, o_font = _fit_text(pd, fonts, owner, max_width=760, start_size=44, min_size=26, bold=True)
    ob = pd.textbbox((0, 0), owner_fit, font=o_font)
    pd.text(((860 - (ob[2] - ob[0])) // 2 - ob[0], 46 - ob[1]), owner_fit, font=o_font, fill=(255, 255, 255, 255))

    arch = _clean_text(stats.archetype_title, "Душа переписок")
    a_font = fonts.get(26, bold=True)
    ab = pd.textbbox((0, 0), arch, font=a_font)
    pd.text(((860 - (ab[2] - ab[0])) // 2 - ab[0], 124 - ab[1]), arch, font=a_font, fill=(192, 132, 252, 255))

    desc = _clean_text(stats.archetype_desc, "")
    d_fit, d_font = _fit_text(pd, fonts, desc, max_width=760, start_size=22, min_size=16, bold=False)
    db = pd.textbbox((0, 0), d_fit, font=d_font)
    pd.text(((860 - (db[2] - db[0])) // 2 - db[0], 184 - db[1]), d_fit, font=d_font, fill=(203, 213, 225, 255))

    return {
        "pill": _draw_pill_sprite(
            f"TELEGRAM  •  {stats.year}",
            fonts.get(22, bold=True),
            fill=(30, 41, 78, 215),
            outline=(99, 102, 241, 185),
            text_color=(165, 180, 252, 255),
        ),
        "year": np.asarray(yr_img),
        "title": np.asarray(title_img),
        "profile": np.asarray(prof_img),
    }


def _build_hero_card_shell(stats: YearStats, fonts: FontManager) -> np.ndarray:
    img = _new_sprite(960, 420)
    _draw_glass_card(img, (0, 0, 960, 420), fill=(17, 25, 46, 224), outline=(56, 189, 248, 175), radius=34)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((28, 38, 36, 382), radius=4, fill=(34, 211, 238, 255))
    draw.text((62, 40), f"ВСЕГО СООБЩЕНИЙ ЗА {stats.year} ГОД", font=fonts.get(22, bold=True), fill=(148, 163, 184, 255))

    split_text = (
        f"Исходящих: {format_number(stats.outgoing_messages)}   •   "
        f"Входящих: {format_number(stats.incoming_messages)}   •   "
        f"Серия: {stats.longest_streak_days} дн."
    )
    sf, sfont = _fit_text(draw, fonts, split_text, max_width=840, start_size=24, min_size=18, bold=False)
    draw.text((62, 336), sf, font=sfont, fill=(203, 213, 225, 255))
    # Подложка полосы баланса
    draw.rounded_rectangle((62, 286, 898, 304), radius=9, fill=(30, 41, 68, 255))
    return np.asarray(img)


def _render_counter_sprite(val: int, fonts: FontManager) -> np.ndarray:
    img = _new_sprite(840, 140)
    draw = ImageDraw.Draw(img)
    txt = format_number(val)
    tf, font = _fit_text(draw, fonts, txt, max_width=820, start_size=112, min_size=64, bold=True)
    draw.text((0, 6), tf, font=font, fill=(255, 255, 255, 255))
    return np.asarray(img)


def _build_poy_card(stats: YearStats, fonts: FontManager) -> np.ndarray:
    img = _new_sprite(960, 350)
    _draw_glass_card(img, (0, 0, 960, 350), fill=(18, 29, 54, 226), outline=(56, 189, 248, 175), radius=34)
    draw = ImageDraw.Draw(img)

    cx, cy, r = 112, 175, 68
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(67, 56, 202, 255), outline=(56, 189, 248, 255), width=4)

    if stats.person_of_year is not None:
        poy_name = _clean_text(stats.person_of_year.name, "Собеседник")
        ini = _initials(poy_name)
        ifont = fonts.get(44, bold=True)
        ib = draw.textbbox((0, 0), ini, font=ifont)
        draw.text((cx - (ib[2] - ib[0]) // 2 - ib[0], cy - (ib[3] - ib[1]) // 2 - ib[1]), ini, font=ifont, fill=(255, 255, 255, 255))

        draw.text((220, 52), "ЧЕЛОВЕК ГОДА", font=fonts.get(22, bold=True), fill=(56, 189, 248, 255))
        nf, nfont = _fit_text(draw, fonts, poy_name, max_width=690, start_size=50, min_size=30, bold=True)
        draw.text((220, 96), nf, font=nfont, fill=(248, 250, 252, 255))

        sub = f"{format_number(stats.person_of_year.total_messages)} сообщений  •  {stats.person_of_year.share_percent:.0f}% всех личных чатов"
        sf, sfont = _fit_text(draw, fonts, sub, max_width=690, start_size=25, min_size=18, bold=False)
        draw.text((220, 182), sf, font=sfont, fill=(203, 213, 225, 255))

        # Полоса доли общения
        draw.rounded_rectangle((220, 248, 896, 266), radius=9, fill=(30, 41, 68, 255))
        fill_w = max(18, int(676 * min(1.0, stats.person_of_year.share_percent / 100.0)))
        draw.rounded_rectangle((220, 248, 220 + fill_w, 266), radius=9, fill=(56, 189, 248, 255))
    else:
        draw.text((220, 120), "ЧЕЛОВЕК ГОДА: недостаточно данных", font=fonts.get(32, bold=True), fill=(226, 232, 240, 255))
    return np.asarray(img)


def _build_scene3_sprites(stats: YearStats, fonts: FontManager) -> dict[str, np.ndarray]:
    col_w = 468

    # Левая карточка: Самый активный день
    day_img = _new_sprite(col_w, 270)
    _draw_glass_card(day_img, (0, 0, col_w, 270), radius=30)
    dd = ImageDraw.Draw(day_img)
    _draw_icon_calendar(dd, 32, 34, (99, 102, 241, 255))
    dd.text((76, 38), "САМЫЙ АКТИВНЫЙ ДЕНЬ", font=fonts.get(19, bold=True), fill=(148, 163, 184, 255))
    if stats.busiest_day is not None:
        df, dfont = _fit_text(dd, fonts, format_ru_date(stats.busiest_day, False), max_width=400, start_size=42, min_size=26, bold=True)
        dd.text((32, 104), df, font=dfont, fill=(248, 250, 252, 255))
        dd.text((32, 198), f"{format_number(stats.busiest_day_count)} сообщений", font=fonts.get(24, bold=False), fill=(203, 213, 225, 255))
    else:
        dd.text((32, 112), "Нет данных", font=fonts.get(34, bold=True), fill=(148, 163, 184, 255))

    # Правая карточка: Пиковый час
    hr_img = _new_sprite(col_w, 270)
    _draw_glass_card(hr_img, (0, 0, col_w, 270), radius=30)
    hd = ImageDraw.Draw(hr_img)
    _draw_icon_clock(hd, 32, 34, (34, 211, 238, 255))
    hd.text((76, 38), "ПИКОВЫЙ ЧАС", font=fonts.get(19, bold=True), fill=(148, 163, 184, 255))
    if stats.peak_hour is not None:
        hf, hfont = _fit_text(hd, fonts, f"{stats.peak_hour:02d}:00 – {stats.peak_hour:02d}:59", max_width=400, start_size=42, min_size=28, bold=True)
        hd.text((32, 104), hf, font=hfont, fill=(248, 250, 252, 255))
    else:
        hd.text((32, 112), "Нет данных", font=fonts.get(34, bold=True), fill=(148, 163, 184, 255))
    rf, rfont = _fit_text(hd, fonts, f"Ответ: {format_duration_ru(stats.median_reply_seconds)}", max_width=400, start_size=23, min_size=17, bold=False)
    hd.text((32, 198), rf, font=rfont, fill=(203, 213, 225, 255))

    # Забытый чат
    fg_img = _new_sprite(960, 240)
    _draw_glass_card(fg_img, (0, 0, 960, 240), fill=(24, 23, 42, 222), outline=(245, 158, 11, 155), radius=30)
    fd = ImageDraw.Draw(fg_img)
    fd.text((36, 32), "ЗАБЫТЫЙ ЧАТ ПЕРВОГО ПОЛУГОДИЯ", font=fonts.get(21, bold=True), fill=(251, 191, 36, 255))
    if stats.forgotten_chat is not None:
        fg_f, fg_font = _fit_text(fd, fonts, _clean_text(stats.forgotten_chat.name, "Собеседник"), max_width=880, start_size=42, min_size=26, bold=True)
        fd.text((36, 82), fg_f, font=fg_font, fill=(248, 250, 252, 255))
        fg_sub = f"{format_number(stats.forgotten_chat.total_messages)} сообщ.  •  тишина с {format_ru_date(stats.forgotten_chat.last_message_dt)}"
        fsf, fsfont = _fit_text(fd, fonts, fg_sub, max_width=880, start_size=24, min_size=18, bold=False)
        fd.text((36, 166), fsf, font=fsfont, fill=(203, 213, 225, 255))
    else:
        fd.text((36, 88), "Никого не потеряли!", font=fonts.get(38, bold=True), fill=(248, 250, 252, 255))
        fd.text((36, 164), "Диалоги начала года продолжились и осенью", font=fonts.get(23, bold=False), fill=(203, 213, 225, 255))

    # 4 медиа-плитки
    media_defs = [
        ("Голосовые", stats.media.voice, (34, 211, 238, 255), _draw_icon_voice),
        ("Кружки", stats.media.video_note, (167, 139, 250, 255), _draw_icon_circle),
        ("Фото", stats.media.photo, (52, 211, 153, 255), _draw_icon_photo),
        ("Стикеры", stats.media.sticker, (244, 114, 182, 255), _draw_icon_sticker),
    ]
    tiles: list[np.ndarray] = []
    for label, count_val, accent_col, icon_fn in media_defs:
        t_img = _new_sprite(468, 124)
        _draw_glass_card(t_img, (0, 0, 468, 124), fill=(22, 32, 58, 215), outline=(56, 70, 105, 175), radius=24)
        td = ImageDraw.Draw(t_img)
        icon_fn(td, 26, 48, accent_col)
        td.text((78, 46), label, font=fonts.get(26, bold=False), fill=(203, 213, 225, 255))
        vstr = format_number(count_val)
        vfont = fonts.get(36, bold=True)
        vw, _ = _measure_text(td, vstr, vfont)
        td.text((438 - vw, 40), vstr, font=vfont, fill=(248, 250, 252, 255))
        tiles.append(np.asarray(t_img))

    return {
        "pill": _draw_pill_sprite(
            "ЯРКИЕ МОМЕНТЫ И МЕДИА",
            fonts.get(21, bold=True),
            fill=(38, 26, 68, 215),
            outline=(168, 85, 247, 185),
            text_color=(216, 180, 254, 255),
        ),
        "day": np.asarray(day_img),
        "hour": np.asarray(hr_img),
        "forgotten": np.asarray(fg_img),
        "tile_0": tiles[0],
        "tile_1": tiles[1],
        "tile_2": tiles[2],
        "tile_3": tiles[3],
    }


def _build_monthly_wave_shell(stats: YearStats, fonts: FontManager) -> np.ndarray:
    """Рисует статическую подложку графика месяцев один раз, а столбцы рисуются поверх в кадре."""
    w, h = 960, 560
    img = _new_sprite(w, h)
    _draw_glass_card(img, (0, 0, w, h), fill=(17, 25, 46, 226), outline=(99, 102, 241, 175), radius=34)
    draw = ImageDraw.Draw(img)

    draw.text((42, 36), f"РИТМ {stats.year} ГОДА ПО МЕСЯЦАМ", font=fonts.get(24, bold=True), fill=(148, 163, 184, 255))
    night_txt = f"Ночные (00–06): {stats.night_owl_ratio:.0f}%"
    nfont = fonts.get(22, bold=False)
    nw, _ = _measure_text(draw, night_txt, nfont)
    draw.text((w - 42 - nw, 36), night_txt, font=nfont, fill=(125, 211, 252, 255))

    max_val = max(stats.monthly_counts) if any(stats.monthly_counts) else 1
    peak_idx = stats.monthly_counts.index(max_val) if any(stats.monthly_counts) else -1
    chart_x0, chart_w, base_y = 52, w - 104, 434
    slot_w = chart_w / 12
    bar_w = int(slot_w * 0.56)
    mfont = fonts.get(22, bold=True)

    for idx in range(12):
        val = stats.monthly_counts[idx]
        if idx == peak_idx and val > 0:
            lcol = (103, 232, 249, 255)
        elif val > 0:
            lcol = (148, 163, 184, 255)
        else:
            lcol = (100, 116, 139, 255)
        bx0 = int(chart_x0 + idx * slot_w + (slot_w - bar_w) / 2)
        lbl = SHORT_MONTHS[idx]
        lw, _ = _measure_text(draw, lbl, mfont)
        draw.text((bx0 + (bar_w - lw) // 2, base_y + 16), lbl, font=mfont, fill=lcol)

    sub = f"Топ-{stats.dialogs_scanned} личных диалогов  •  Средняя длина сообщения: {stats.avg_message_length:.0f} симв."
    sf, sfont = _fit_text(draw, fonts, sub, max_width=860, start_size=22, min_size=17, bold=False)
    draw.text((42, 496), sf, font=sfont, fill=(148, 163, 184, 255))
    return np.asarray(img)


def _draw_monthly_bars_on_frame(
    frame: np.ndarray,
    stats: YearStats,
    card_x: int,
    card_y: int,
    opacity: float,
    sec_in_scene: float,
) -> None:
    if opacity <= 0.05:
        return
    max_val = max(stats.monthly_counts) if any(stats.monthly_counts) else 1
    peak_idx = stats.monthly_counts.index(max_val) if any(stats.monthly_counts) else -1
    chart_x0 = card_x + 52
    slot_w = (960 - 104) / 12
    bar_w = int(slot_w * 0.56)
    base_y = card_y + 434
    max_h = 286

    for idx in range(12):
        val = stats.monthly_counts[idx]
        target_ratio = (val / max_val) if max_val > 0 else 0.0
        target_h = max(12, int(round(target_ratio * max_h))) if val > 0 else 8
        grow_p = _ease_out_back(_segment_progress(sec_in_scene, 0.10 + idx * 0.05, 0.5))
        bh = max(6, int(round(target_h * grow_p)))
        bx0 = int(chart_x0 + idx * slot_w + (slot_w - bar_w) / 2)
        by0 = max(0, base_y - bh)
        by1 = min(CARD_HEIGHT, base_y)
        if by0 >= by1:
            continue

        if idx == peak_idx and val > 0:
            col = (34, 211, 238)
        elif val > 0:
            col = (99, 102, 241)
        else:
            col = (51, 65, 85)

        r = min(8, bar_w // 2, bh // 2)
        if opacity >= 0.98:
            target = frame
        else:
            target = frame.copy()

        # Рисуем столбец со скруглённым верхом
        cv2.rectangle(target, (bx0, by0 + r), (bx0 + bar_w - 1, by1 - 1), col, -1)
        if r > 0:
            cv2.rectangle(target, (bx0 + r, by0), (bx0 + bar_w - 1 - r, by0 + r), col, -1)
            cv2.circle(target, (bx0 + r, by0 + r), r, col, -1, lineType=cv2.LINE_AA)
            cv2.circle(target, (bx0 + bar_w - 1 - r, by0 + r), r, col, -1, lineType=cv2.LINE_AA)

        if opacity < 0.98:
            frame[by0:by1, bx0 : bx0 + bar_w] = cv2.addWeighted(
                frame[by0:by1, bx0 : bx0 + bar_w],
                1.0 - opacity,
                target[by0:by1, bx0 : bx0 + bar_w],
                opacity,
                0.0,
            )


def _encode_frames_ffmpeg(frames_iter, fps: int) -> Optional[bytes]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None

    fd, tmp_path = tempfile.mkstemp(suffix=".mp4", prefix="recap_")
    os.close(fd)
    try:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{CARD_WIDTH}x{CARD_HEIGHT}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            tmp_path,
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        try:
            for frame_rgb in frames_iter:
                proc.stdin.write(frame_rgb.tobytes())
        finally:
            proc.stdin.close()

        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            logger.warning("ffmpeg завершился с кодом %s: %s", ret, stderr_bytes.decode("utf-8", errors="ignore")[:240])
            return None

        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _encode_frames_opencv(frames_iter, fps: int) -> bytes:
    fd, tmp_path = tempfile.mkstemp(suffix=".mp4", prefix="recap_cv_")
    os.close(fd)
    writer = cv2.VideoWriter(tmp_path, cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (CARD_WIDTH, CARD_HEIGHT))
    try:
        for frame_rgb in frames_iter:
            writer.write(cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR))
    finally:
        writer.release()

    try:
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def generate_recap_video(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    """Рендерит плавное Stories-видео (1080x1920, 60 FPS, MP4) с переходами."""
    fonts = FontManager(custom_font_path=custom_font_path)
    bg_base = _make_base_gradient_np()

    # Предварительно готовим спрайты всех сцен и финальную карточку
    s1 = _build_intro_sprites(stats, fonts)
    s2_pill = _draw_pill_sprite(
        "ГЛАВНЫЕ ЦИФРЫ ГОДА",
        fonts.get(21, bold=True),
        fill=(24, 44, 72, 215),
        outline=(34, 211, 238, 185),
        text_color=(165, 243, 252, 255),
    )
    s2_hero_shell = _build_hero_card_shell(stats, fonts)
    s2_poy = _build_poy_card(stats, fonts)
    s3 = _build_scene3_sprites(stats, fonts)
    s4_wave_shell = _build_monthly_wave_shell(stats, fonts)
    final_card_rgb = np.asarray(render_recap_card_image(stats, custom_font_path=custom_font_path))

    blob_indigo = _make_glow_blob(760, (66, 68, 160))
    blob_cyan = _make_glow_blob(680, (20, 125, 148))
    blob_rose = _make_glow_blob(720, (124, 28, 144))

    # Кэшируем одинаковые числа счётчика, чтобы не перерисовывать при достижении финала
    counter_cache: dict[int, np.ndarray] = {}

    def get_counter(v: int) -> np.ndarray:
        if v not in counter_cache:
            if len(counter_cache) > 120:
                counter_cache.clear()
            counter_cache[v] = _render_counter_sprite(v, fonts)
        return counter_cache[v]

    # Параметры лёгких частиц боке
    rng = np.random.default_rng(2026)
    bokeh_x = rng.integers(60, CARD_WIDTH - 60, size=18)
    bokeh_y0 = rng.integers(0, CARD_HEIGHT, size=18)
    bokeh_speed = rng.uniform(28.0, 68.0, size=18)
    bokeh_rad = rng.integers(2, 5, size=18)

    out_ratio = (stats.outgoing_messages / stats.total_messages) if stats.total_messages > 0 else 0.5

    def iter_frames():
        # Сценовые окна (с плавным перехлёстом 0.5с)
        for frame_idx in range(TOTAL_FRAMES):
            sec = frame_idx / VIDEO_FPS
            t_norm = frame_idx / max(1, TOTAL_FRAMES - 1)
            ang = t_norm * 2.0 * math.pi

            frame = bg_base.copy()
            _add_glow_blob(frame, blob_indigo, int(820 + 130 * math.sin(ang)), int(280 + 120 * math.cos(ang)))
            _add_glow_blob(frame, blob_cyan, int(220 + 130 * math.cos(ang * 1.2)), int(980 + 140 * math.sin(ang)))
            _add_glow_blob(frame, blob_rose, int(800 + 140 * math.sin(ang + 1.4)), int(1620 + 120 * math.cos(ang * 0.9)))

            # Мягкие частицы боке на заднем плане (затухают к финальной статичной карточке)
            bokeh_vis = 1.0 - _ease_in_out_cubic(_segment_progress(sec, 10.2, 0.9))
            if bokeh_vis > 0.02:
                for bi in range(len(bokeh_x)):
                    by = int((bokeh_y0[bi] - sec * bokeh_speed[bi]) % CARD_HEIGHT)
                    bx = int(bokeh_x[bi] + 14 * math.sin(sec * 1.1 + bi))
                    cv2.circle(frame, (bx, by), int(bokeh_rad[bi]), (72, 115, 165), -1, lineType=cv2.LINE_AA)

            # Сцена 1: Интро (0.0 .. 2.85)
            a1, y1 = _scene_window(sec, enter_s=0.0, exit_s=2.25, fade_in=0.55, fade_out=0.6)
            if a1 > 0.01:
                p_yr = _ease_out_back(_segment_progress(sec, 0.0, 0.75))
                p_ttl = _ease_out_cubic(_segment_progress(sec, 0.25, 0.65))
                p_prof = _ease_out_cubic(_segment_progress(sec, 0.55, 0.75))

                _composite_rgba(frame, s1["pill"], (CARD_WIDTH - s1["pill"].shape[1]) // 2, int(440 + y1), opacity=a1 * p_yr)
                _composite_rgba(frame, s1["year"], (CARD_WIDTH - 560) // 2, int(520 + y1 + (1 - p_yr) * 30), opacity=a1 * p_yr, scale=0.88 + 0.12 * p_yr)
                _composite_rgba(frame, s1["title"], (CARD_WIDTH - 920) // 2, int(790 + y1 + (1 - p_ttl) * 45), opacity=a1 * p_ttl)
                _composite_rgba(frame, s1["profile"], (CARD_WIDTH - 860) // 2, int(970 + y1 + (1 - p_prof) * 65), opacity=a1 * p_prof, scale=0.95 + 0.05 * p_prof)

            # Сцена 2: Всего сообщений + Человек года (2.30 .. 6.00)
            a2, y2 = _scene_window(sec, enter_s=2.30, exit_s=5.40, fade_in=0.6, fade_out=0.6)
            if a2 > 0.01:
                p_hero = _ease_out_cubic(_segment_progress(sec, 2.35, 0.7))
                p_cnt = _ease_out_quint(_segment_progress(sec, 2.55, 1.45))
                p_poy = _ease_out_cubic(_segment_progress(sec, 2.95, 0.75))

                _composite_rgba(frame, s2_pill, (CARD_WIDTH - s2_pill.shape[1]) // 2, int(310 + y2), opacity=a2 * p_hero)

                hero_y = int(420 + y2 + (1 - p_hero) * 55)
                _composite_rgba(frame, s2_hero_shell, 60, hero_y, opacity=a2 * p_hero, scale=0.96 + 0.04 * p_hero)

                cur_val = int(round(stats.total_messages * p_cnt))
                cnt_sprite = get_counter(cur_val)
                _composite_rgba(frame, cnt_sprite, 122, hero_y + 102, opacity=a2 * p_hero)

                # Анимированная полоса исходящие / входящие со скруглёнными краями
                bar_full_w = 836
                filled_w = max(18, int(round(bar_full_w * out_ratio * p_cnt)))
                if a2 * p_hero > 0.2:
                    bx0, by0, by1 = 122, hero_y + 286, hero_y + 304
                    if 0 <= by0 and by1 < CARD_HEIGHT:
                        rad = 9
                        col = (34, 211, 238)
                        alpha_b = a2 * p_hero
                        bar_layer = frame[by0:by1, bx0 : bx0 + filled_w].copy()
                        cv2.rectangle(bar_layer, (rad, 0), (max(rad, filled_w - rad - 1), 17), col, -1)
                        cv2.circle(bar_layer, (rad, rad), rad, col, -1, lineType=cv2.LINE_AA)
                        cv2.circle(bar_layer, (max(rad, filled_w - rad - 1), rad), rad, col, -1, lineType=cv2.LINE_AA)
                        frame[by0:by1, bx0 : bx0 + filled_w] = cv2.addWeighted(
                            frame[by0:by1, bx0 : bx0 + filled_w],
                            1.0 - alpha_b,
                            bar_layer,
                            alpha_b,
                            0.0,
                        )

                poy_y = int(900 + y2 + (1 - p_poy) * 70)
                _composite_rgba(frame, s2_poy, 60, poy_y, opacity=a2 * p_poy, scale=0.96 + 0.04 * p_poy)

            # Сцена 3: День / Час / Забытый чат / Медиа (5.45 .. 9.20)
            a3, y3 = _scene_window(sec, enter_s=5.45, exit_s=8.60, fade_in=0.6, fade_out=0.6)
            if a3 > 0.01:
                p_row = _ease_out_cubic(_segment_progress(sec, 5.55, 0.7))
                p_fg = _ease_out_cubic(_segment_progress(sec, 5.85, 0.7))

                _composite_rgba(frame, s3["pill"], (CARD_WIDTH - s3["pill"].shape[1]) // 2, int(250 + y3), opacity=a3 * p_row)
                dx_shift = int((1.0 - p_row) * 44)
                _composite_rgba(frame, s3["day"], 60 - dx_shift, int(360 + y3), opacity=a3 * p_row)
                _composite_rgba(frame, s3["hour"], 552 + dx_shift, int(360 + y3), opacity=a3 * p_row)
                _composite_rgba(frame, s3["forgotten"], 60, int(666 + y3 + (1 - p_fg) * 55), opacity=a3 * p_fg)

                tile_coords = [(60, 944), (552, 944), (60, 1090), (552, 1090)]
                for ti, (tx, ty) in enumerate(tile_coords):
                    pt = _ease_out_back(_segment_progress(sec, 6.10 + ti * 0.11, 0.55))
                    _composite_rgba(
                        frame,
                        s3[f"tile_{ti}"],
                        tx,
                        int(ty + y3 + (1 - pt) * 40),
                        opacity=a3 * _clamp01(pt),
                        scale=0.93 + 0.07 * min(1.0, pt),
                    )

            # Сцена 4: Месячный ритм -> Плавный переход в итоговую карточку (8.65 .. 12.5)
            if sec >= 8.65:
                p_wave_in = _ease_out_cubic(_segment_progress(sec, 8.65, 0.6))
                p_card_morph = _ease_in_out_cubic(_segment_progress(sec, 10.35, 0.85))

                if p_card_morph < 0.99:
                    wave_alpha = p_wave_in * (1.0 - p_card_morph)
                    wave_y = int(660 + (1.0 - p_wave_in) * 65 - p_card_morph * 45)
                    _composite_rgba(frame, s4_wave_shell, 60, wave_y, opacity=wave_alpha, scale=0.96 + 0.04 * p_wave_in)
                    _draw_monthly_bars_on_frame(frame, stats, 60, wave_y, wave_alpha, max(0.0, sec - 8.65))

                if p_card_morph > 0.01:
                    if p_card_morph >= 0.999:
                        frame = final_card_rgb.copy()
                    else:
                        # Плавный cross-dissolve + лёгкий zoom-in на финальной карточке
                        sc = 0.965 + 0.035 * p_card_morph
                        nw, nh = int(round(CARD_WIDTH * sc)), int(round(CARD_HEIGHT * sc))
                        zoomed = cv2.resize(final_card_rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
                        ox = (CARD_WIDTH - nw) // 2
                        oy = (CARD_HEIGHT - nh) // 2
                        canvas_card = frame.copy()
                        canvas_card[oy : oy + nh, ox : ox + nw] = zoomed
                        frame = cv2.addWeighted(frame, 1.0 - p_card_morph, canvas_card, p_card_morph, 0.0)

            yield frame

    # Сначала пробуем H.264 через ffmpeg (идеально для Telegram iOS/Android), иначе fallback на OpenCV
    encoded = _encode_frames_ffmpeg(iter_frames(), VIDEO_FPS)
    if encoded:
        return encoded
    logger.info("ffmpeg не найден, кодируем MP4 через OpenCV (mp4v).")
    return _encode_frames_opencv(iter_frames(), VIDEO_FPS)
