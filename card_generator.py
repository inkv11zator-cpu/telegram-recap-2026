"""Генерация 6 стильных вертикальных карточек «Telegram Wrapped 2026» (1080x1920) через Pillow."""

from __future__ import annotations

import io
import logging
import math
import re
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from stats_collector import (
    MONTHS_NOMINATIVE,
    WEEKDAYS_RU,
    YearStats,
    format_duration_ru,
    format_number,
    format_ru_date,
)

logger = logging.getLogger(__name__)

CARD_WIDTH = 1080
CARD_HEIGHT = 1920
FONTS_DIR = Path(__file__).resolve().parent / "fonts"

SHORT_MONTHS = ("Я", "Ф", "М", "А", "М", "И", "И", "А", "С", "О", "Н", "Д")
_RE_UNSUPPORTED_GLYPHS = re.compile(r"[\U00010000-\U0010FFFF]")


class FontManager:
    """Подбирает кириллические шрифты из ./fonts/, системы или fallback."""

    def __init__(self, custom_font_path: Optional[str] = None) -> None:
        self.bold_path, self.regular_path = self._resolve_fonts(custom_font_path)
        self._cache: dict[tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

    @staticmethod
    def _supports_cyrillic(font_path: Path) -> bool:
        try:
            font = ImageFont.truetype(str(font_path), size=24)
            bbox = font.getbbox("ИТОГИ ГОДА АБВГД абвгд 0123")
            return bbox is not None and (bbox[2] - bbox[0]) > 40
        except Exception:
            return False

    def _resolve_fonts(self, custom_font_path: Optional[str]) -> tuple[Optional[Path], Optional[Path]]:
        bold_candidates: list[Path] = []
        regular_candidates: list[Path] = []

        if custom_font_path:
            p = Path(custom_font_path)
            if p.is_file():
                bold_candidates.append(p)
                regular_candidates.append(p)

        if FONTS_DIR.is_dir():
            preferred_bold = [
                "Inter-Bold.ttf",
                "Inter-SemiBold.ttf",
                "Montserrat-Bold.ttf",
                "Montserrat-SemiBold.ttf",
                "Roboto-Bold.ttf",
            ]
            preferred_regular = [
                "Inter-Regular.ttf",
                "Inter-Medium.ttf",
                "Montserrat-Regular.ttf",
                "Montserrat-Medium.ttf",
                "Roboto-Regular.ttf",
            ]
            for name in preferred_bold:
                bold_candidates.append(FONTS_DIR / name)
            for name in preferred_regular:
                regular_candidates.append(FONTS_DIR / name)
            for path in sorted(FONTS_DIR.glob("*.[to]tf")):
                if "bold" in path.stem.lower():
                    bold_candidates.append(path)
                else:
                    regular_candidates.append(path)

        system_bold = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/tahomabd.ttf",
        ]
        system_regular = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/tahoma.ttf",
        ]
        bold_candidates.extend(Path(p) for p in system_bold)
        regular_candidates.extend(Path(p) for p in system_regular)

        bold_path = next((p for p in bold_candidates if p.is_file() and self._supports_cyrillic(p)), None)
        regular_path = next((p for p in regular_candidates if p.is_file() and self._supports_cyrillic(p)), None)

        if bold_path is None and regular_path is not None:
            bold_path = regular_path
        if regular_path is None and bold_path is not None:
            regular_path = bold_path

        if bold_path is None or regular_path is None:
            logger.warning(
                "Кириллический TTF-шрифт не найден! Поместите Inter-Regular.ttf и Inter-Bold.ttf в %s.",
                FONTS_DIR,
            )

        return bold_path, regular_path

    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        key = ("bold" if bold else "regular", size)
        if key in self._cache:
            return self._cache[key]

        path = self.bold_path if bold else self.regular_path
        if path is not None:
            font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.truetype(str(path), size=size)
        else:
            try:
                font = ImageFont.load_default(size=size)
            except TypeError:
                font = ImageFont.load_default()
        self._cache[key] = font
        return font


def _clean_text(text: str, fallback: str = "Без имени") -> str:
    cleaned = _RE_UNSUPPORTED_GLYPHS.sub("", text)
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned or fallback


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _fit_text(
    draw: ImageDraw.ImageDraw,
    fonts: FontManager,
    text: str,
    max_width: int,
    start_size: int,
    min_size: int,
    bold: bool = True,
) -> tuple[str, ImageFont.ImageFont]:
    for size in range(start_size, min_size - 1, -2):
        font = fonts.get(size, bold=bold)
        w, _ = _measure_text(draw, text, font)
        if w <= max_width:
            return text, font

    font = fonts.get(min_size, bold=bold)
    trimmed = text
    while len(trimmed) > 3:
        candidate = trimmed.rstrip() + "..."
        w, _ = _measure_text(draw, candidate, font)
        if w <= max_width:
            return candidate, font
        trimmed = trimmed[:-1]
    return "...", font


def _draw_soft_sphere(layer: Image.Image, cx: int, cy: int, r: int, col_light: tuple[int, int, int], col_base: tuple[int, int, int], alpha: int = 165) -> None:
    """Рисует глянцевую 3D-сферу с бликом в стиле Telegram Wrapped."""
    box = (cx - r, cy - r, cx + r, cy + r)
    draw = ImageDraw.Draw(layer)
    draw.ellipse(box, fill=(*col_base, alpha))
    hl_r = int(r * 0.55)
    hl_layer = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    hdraw = ImageDraw.Draw(hl_layer)
    hdraw.ellipse((cx - r + int(r * 0.2), cy - r + int(r * 0.16), cx - r + int(r * 0.2) + hl_r, cy - r + int(r * 0.16) + hl_r), fill=(*col_light, int(alpha * 0.9)))
    hl_layer = hl_layer.filter(ImageFilter.GaussianBlur(radius=max(6, r // 6)))
    layer.alpha_composite(hl_layer)


def _draw_3d_torus(layer: Image.Image, cx: int, cy: int, r: int, thick: int, col: tuple[int, int, int], alpha: int = 145) -> None:
    """Рисует объёмный 3D-тор (кольцо) с мягкой подсветкой по контуру."""
    tmp = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    td.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(*col, alpha), width=thick)
    # Светлый блик по верхней дуге
    td.arc((cx - r + 4, cy - r + 4, cx + r - 4, cy + r - 4), start=200, end=330, fill=(255, 255, 255, min(200, alpha)), width=max(4, thick // 4))
    tmp = tmp.filter(ImageFilter.GaussianBlur(radius=2))
    layer.alpha_composite(tmp)


def _draw_3d_star(layer: Image.Image, cx: int, cy: int, size: int, col: tuple[int, int, int, int]) -> None:
    """Рисует мягкую четырёхконечную 3D-звезду Wrapped."""
    s = size
    inner = int(s * 0.34)
    pts = [
        (cx, cy - s),
        (cx + inner, cy - inner),
        (cx + s, cy),
        (cx + inner, cy + inner),
        (cx, cy + s),
        (cx - inner, cy + inner),
        (cx - s, cy),
        (cx - inner, cy - inner),
    ]
    tmp = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    ImageDraw.Draw(tmp).polygon(pts, fill=col)
    tmp = tmp.filter(ImageFilter.GaussianBlur(radius=1.5))
    layer.alpha_composite(tmp)


def _draw_3d_capsule(layer: Image.Image, cx: int, cy: int, w: int, h: int, angle: float, col: tuple[int, int, int, int]) -> None:
    """Рисует наклонённую глянцевую 3D-капсулу."""
    cap = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    cd = ImageDraw.Draw(cap)
    x0, y0 = w // 2, h // 2
    cd.rounded_rectangle((x0, y0, x0 + w, y0 + h), radius=w // 2, fill=col)
    cd.rounded_rectangle((x0 + 8, y0 + 10, x0 + w - 8, y0 + h // 2), radius=(w - 16) // 2, fill=(255, 255, 255, 80))
    rot = cap.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    layer.alpha_composite(rot, (cx - rot.width // 2, cy - rot.height // 2))


def _make_background(variant: int = 0) -> Image.Image:
    """Яркий кобальтово-индиговый фон Telegram Wrapped с объёмными 3D-фигурами."""
    palettes = [
        ((37, 99, 235), (67, 56, 202), (46, 27, 105)),     # Классический Cobalt-Indigo Wrapped
        ((32, 108, 240), (79, 70, 229), (49, 28, 112)),    # Sky-Electric Indigo
        ((46, 86, 230), (109, 40, 217), (46, 22, 92)),     # Royal Indigo-Violet
        ((34, 112, 235), (67, 56, 202), (38, 25, 98)),     # Midnight Sky Blue
        ((38, 104, 226), (59, 73, 223), (55, 30, 118)),    # Cyan-Violet Glow
        ((42, 90, 228), (91, 56, 214), (44, 24, 96)),      # Royal Award Violet
    ]
    top_rgb, mid_rgb, bot_rgb = palettes[variant % len(palettes)]

    grad_strip = Image.new("RGB", (1, CARD_HEIGHT))
    pixels = grad_strip.load()
    mid_y = int(CARD_HEIGHT * 0.44)
    for y in range(CARD_HEIGHT):
        if y <= mid_y:
            t = y / max(1, mid_y)
            c0, c1 = top_rgb, mid_rgb
        else:
            t = (y - mid_y) / max(1, CARD_HEIGHT - mid_y)
            c0, c1 = mid_rgb, bot_rgb
        r = int(c0[0] + (c1[0] - c0[0]) * t)
        g = int(c0[1] + (c1[1] - c0[1]) * t)
        b = int(c0[2] + (c1[2] - c0[2]) * t)
        pixels[0, y] = (r, g, b)

    bg = grad_strip.resize((CARD_WIDTH, CARD_HEIGHT), Image.Resampling.BICUBIC).convert("RGBA")

    # Мягкие световые пятна (Sky & Violet Glow)
    glow = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-180, -180, 620, 620), fill=(56, 189, 248, 130))
    gdraw.ellipse((480, 460, 1320, 1320), fill=(129, 140, 248, 95))
    gdraw.ellipse((340, 1260, 1280, 2120), fill=(168, 85, 247, 132))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=140))
    bg = Image.alpha_composite(bg, glow)

    # Объёмные 3D-фигуры по углам и полям (как на экране Mini App)
    shapes = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    _draw_3d_star(shapes, 65, 210, 90, (147, 197, 253, 120))
    _draw_3d_torus(shapes, 1020, 220, 145, 48, (167, 139, 250), alpha=130)
    _draw_3d_capsule(shapes, 155, 310, 88, 170, 36, (147, 197, 253, 105))
    _draw_soft_sphere(shapes, 940, 1180, 110, (186, 230, 253), (96, 165, 250), alpha=110)
    _draw_3d_capsule(shapes, 125, 1540, 96, 185, 42, (167, 139, 250, 115))
    _draw_3d_torus(shapes, 985, 1740, 165, 52, (192, 132, 252), alpha=135)
    shapes = shapes.filter(ImageFilter.GaussianBlur(radius=1.2))
    bg = Image.alpha_composite(bg, shapes)
    return bg


def _draw_glass_card(
    canvas: Image.Image,
    rect: tuple[int, int, int, int],
    fill: tuple[int, int, int, int] = (24, 34, 96, 98),
    outline: tuple[int, int, int, int] = (255, 255, 255, 102),
    radius: int = 36,
    inner_frost: tuple[int, int, int, int] = (255, 255, 255, 34),
) -> None:
    """Рисует настоящее матовое стекло Wrapped с размытием фона, светлой кромкой и верхним бликом."""
    x0, y0, x1, y1 = rect
    w, h = max(1, x1 - x0), max(1, y1 - y0)

    # 1. Мягкая тень под карточкой
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((x0 + 4, y0 + 12, x1 + 4, y1 + 20), radius=radius, fill=(10, 16, 56, 72))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=18))
    canvas.alpha_composite(shadow)

    # 2. Размываем участок фона под карточкой для реального backdrop-filter эффекта
    pad = 16
    cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
    cx1, cy1 = min(canvas.width, x1 + pad), min(canvas.height, y1 + pad)
    blurred_crop = canvas.crop((cx0, cy0, cx1, cy1)).filter(ImageFilter.GaussianBlur(radius=16))
    inner_x0, inner_y0 = x0 - cx0, y0 - cy0
    blurred_tile = blurred_crop.crop((inner_x0, inner_y0, inner_x0 + w, inner_y0 + h))

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    canvas.paste(blurred_tile, (x0, y0), mask)

    # 3. Полупрозрачный белый + глубокий индиго тонер и светлая рамка
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rounded_rectangle(rect, radius=radius, fill=fill)
    odraw.rounded_rectangle(rect, radius=radius, fill=inner_frost, outline=outline, width=2)
    if w > 90:
        odraw.line((x0 + radius, y0 + 2, x1 - radius, y0 + 2), fill=(255, 255, 255, 138), width=2)
    canvas.alpha_composite(overlay)


def _draw_pill(
    canvas: Image.Image,
    x: int,
    y: int,
    text: str,
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int, int] = (15, 23, 62, 110),
    outline: tuple[int, int, int, int] = (255, 255, 255, 90),
    text_color: tuple[int, int, int, int] = (255, 255, 255, 245),
    pad_x: int = 22,
    pad_y: int = 11,
) -> int:
    probe = ImageDraw.Draw(canvas)
    bbox = probe.textbbox((0, 0), text, font=font)
    tw = int(bbox[2] - bbox[0])
    th = int(bbox[3] - bbox[1])
    w = tw + pad_x * 2
    h = th + pad_y * 2
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=fill, outline=outline, width=2)
    canvas.alpha_composite(overlay)
    draw = ImageDraw.Draw(canvas)
    draw.text((x + pad_x - bbox[0], y + pad_y - bbox[1]), text, font=font, fill=text_color)
    return w


def _alpha_shapes(canvas: Image.Image, draw_fn) -> None:
    """Рисует полупрозрачные фигуры через отдельный RGBA-слой с честным alpha_composite."""
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(layer))
    canvas.alpha_composite(layer)


def _draw_wrapped_topbar(
    canvas: Image.Image,
    fonts: FontManager,
    owner_name: str,
    year: int,
    right_pill: Optional[str] = None,
) -> None:
    """Единая шапка всех карточек: алмазная эмблема Telegram Wrapped + имя пользователя."""
    margin_x = 60
    y = 66
    draw = ImageDraw.Draw(canvas)

    # Круглый бейдж с белым алмазом (точно как в Mini App)
    r = 26
    cx, cy = margin_x + r, y + r
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(56, 189, 248, 255), outline=(255, 255, 255, 200), width=2)
    diamond = [(cx, cy - 13), (cx + 12, cy - 1), (cx, cy + 14), (cx - 12, cy - 1)]
    draw.polygon(diamond, fill=(255, 255, 255, 248))

    draw.text((cx + r + 16, y + 3), "Telegram Wrapped", font=fonts.get(23, bold=True), fill=(255, 255, 255, 255))
    sub = f"{_clean_text(owner_name, 'Пользователь')}  •  {year}"
    sub_fit, sub_font = _fit_text(draw, fonts, sub, max_width=520, start_size=19, min_size=15, bold=False)
    draw.text((cx + r + 16, y + 30), sub_fit, font=sub_font, fill=(226, 236, 255, 230))

    if right_pill:
        rfont = fonts.get(18, bold=True)
        rw, _ = _measure_text(draw, right_pill, rfont)
        _draw_pill(
            canvas,
            CARD_WIDTH - margin_x - rw - 38,
            y + 6,
            right_pill,
            rfont,
            fill=(255, 255, 255, 36),
            outline=(255, 255, 255, 110),
            text_color=(255, 255, 255, 245),
            pad_x=19,
            pad_y=10,
        )


def _draw_thematic_header(
    canvas: Image.Image,
    fonts: FontManager,
    badge: str,
    title: str,
    subtitle: str,
    owner_name: str,
    year: int,
) -> None:
    _draw_wrapped_topbar(canvas, fonts, owner_name, year)
    draw = ImageDraw.Draw(canvas)

    bfont = fonts.get(20, bold=True)
    bw, _ = _measure_text(draw, badge, bfont)
    _draw_pill(
        canvas,
        (CARD_WIDTH - bw - 44) // 2,
        152,
        badge,
        bfont,
        fill=(15, 23, 62, 105),
        outline=(255, 255, 255, 105),
        text_color=(255, 255, 255, 245),
        pad_x=22,
        pad_y=10,
    )
    draw = ImageDraw.Draw(canvas)
    tf, tfont = _fit_text(draw, fonts, title, max_width=940, start_size=56, min_size=34, bold=True)
    tw, _ = _measure_text(draw, tf, tfont)
    draw.text(((CARD_WIDTH - tw) // 2, 214), tf, font=tfont, fill=(255, 255, 255, 255))

    if subtitle:
        sf, sfont = _fit_text(draw, fonts, subtitle, max_width=920, start_size=26, min_size=18, bold=False)
        sw, _ = _measure_text(draw, sf, sfont)
        draw.text(((CARD_WIDTH - sw) // 2, 286), sf, font=sfont, fill=(219, 234, 254, 238))


def _draw_mascot_badge(canvas: Image.Image, cx: int, cy: int, scale: float = 1.0) -> None:
    """Рисует глянцевый маскот Wrapped (в едином стиле с Mini App SVG)."""
    w, h = int(140 * scale), int(120 * scale)
    m = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(m)
    # Искры вокруг маскота
    _draw_3d_star(m, int(20 * scale), int(26 * scale), int(12 * scale), (103, 232, 249, 245))
    _draw_3d_star(m, int(118 * scale), int(22 * scale), int(10 * scale), (244, 114, 182, 245))
    _draw_3d_star(m, int(70 * scale), int(12 * scale), int(9 * scale), (254, 240, 138, 255))

    # Гладкое тело маскота
    bx0, by0, bx1, by1 = int(28 * scale), int(26 * scale), int(112 * scale), int(112 * scale)
    d.chord((bx0, by0, bx1, by1 + int(24 * scale)), start=180, end=360, fill=(250, 204, 21, 255))
    d.rounded_rectangle((bx0, int(68 * scale), bx1, by1), radius=int(14 * scale), fill=(250, 204, 21, 255))
    # Блик
    d.ellipse((int(42 * scale), int(38 * scale), int(64 * scale), int(54 * scale)), fill=(254, 249, 195, 165))
    # Улыбающиеся глаза
    d.arc((int(44 * scale), int(54 * scale), int(60 * scale), int(68 * scale)), start=190, end=350, fill=(15, 23, 42, 255), width=max(2, int(4 * scale)))
    d.arc((int(80 * scale), int(54 * scale), int(96 * scale), int(68 * scale)), start=190, end=350, fill=(15, 23, 42, 255), width=max(2, int(4 * scale)))
    # Клюв
    d.ellipse((int(55 * scale), int(68 * scale), int(85 * scale), int(85 * scale)), fill=(249, 115, 22, 255))

    canvas.alpha_composite(m, (cx - w // 2, cy - h // 2))


def _draw_icon_calendar(draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int, int]) -> None:
    draw.rounded_rectangle((x, y + 4, x + 30, y + 32), radius=6, outline=color, width=3)
    draw.line((x + 2, y + 13, x + 28, y + 13), fill=color, width=2)
    draw.line((x + 9, y, x + 9, y + 7), fill=color, width=3)
    draw.line((x + 21, y, x + 21, y + 7), fill=color, width=3)


def _draw_icon_clock(draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int, int]) -> None:
    draw.ellipse((x, y, x + 30, y + 30), outline=color, width=3)
    draw.line((x + 15, y + 7, x + 15, y + 16), fill=color, width=3)
    draw.line((x + 15, y + 16, x + 22, y + 19), fill=color, width=3)


def _draw_icon_voice(draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int, int]) -> None:
    heights = (10, 20, 28, 16, 24, 12)
    for idx, h in enumerate(heights):
        bx = x + idx * 6
        by0 = y + (28 - h) // 2
        draw.rounded_rectangle((bx, by0, bx + 3, by0 + h), radius=1, fill=color)


def _draw_icon_circle(draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int, int]) -> None:
    draw.ellipse((x, y, x + 28, y + 28), outline=color, width=3)
    draw.ellipse((x + 8, y + 8, x + 20, y + 20), outline=color, width=2)


def _draw_icon_photo(draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int, int]) -> None:
    draw.rounded_rectangle((x, y + 2, x + 30, y + 26), radius=5, outline=color, width=3)
    draw.ellipse((x + 6, y + 7, x + 12, y + 13), fill=color)
    draw.polygon([(x + 5, y + 23), (x + 14, y + 14), (x + 20, y + 19), (x + 24, y + 15), (x + 27, y + 23)], fill=color)


def _draw_icon_sticker(draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int, int]) -> None:
    draw.rounded_rectangle((x, y, x + 28, y + 28), radius=8, outline=color, width=3)
    draw.arc((x + 7, y + 12, x + 21, y + 22), start=15, end=165, fill=color, width=2)
    draw.ellipse((x + 8, y + 8, x + 11, y + 11), fill=color)
    draw.ellipse((x + 17, y + 8, x + 20, y + 11), fill=color)


def _initials(name: str) -> str:
    cleaned = _clean_text(name, "?")
    parts = [p for p in cleaned.split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    if parts:
        return parts[0][:2].upper()
    return "?"


def render_recap_card_image(stats: YearStats, custom_font_path: Optional[str] = None) -> Image.Image:
    """Главная итоговая карточка «Общие итоги 2026» (1080x1920) в стиле Telegram Wrapped."""
    fonts = FontManager(custom_font_path=custom_font_path)
    canvas = _make_background(variant=0)

    margin_x = 60
    content_w = CARD_WIDTH - margin_x * 2  # 960 px
    tz_sign = "+" if stats.timezone_offset_hours >= 0 else ""

    _draw_wrapped_topbar(canvas, fonts, stats.owner_name, stats.year, right_pill=f"UTC{tz_sign}{stats.timezone_offset_hours}")

    draw = ImageDraw.Draw(canvas)
    _draw_pill(
        canvas,
        margin_x,
        154,
        f"ОБЩИЕ ИТОГИ  •  {stats.year}",
        fonts.get(19, bold=True),
        fill=(15, 23, 62, 110),
        outline=(255, 255, 255, 115),
    )
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x, 214), f"ТВОЙ {stats.year} ГОД", font=fonts.get(64, bold=True), fill=(255, 255, 255, 255))

    # 1. Главный блок сообщений с полосой баланса
    hero_y0, hero_y1 = 304, 548
    _draw_glass_card(canvas, (margin_x, hero_y0, CARD_WIDTH - margin_x, hero_y1), radius=38)
    _draw_mascot_badge(canvas, CARD_WIDTH - 160, hero_y0 - 20, scale=0.95)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 42, hero_y0 + 30), f"ВСЕГО СООБЩЕНИЙ ЗА {stats.year} ГОД", font=fonts.get(20, bold=True), fill=(219, 234, 254, 220))

    total_str = format_number(stats.total_messages)
    total_fit, total_font = _fit_text(draw, fonts, total_str, max_width=620, start_size=90, min_size=56, bold=True)
    draw.text((margin_x + 42, hero_y0 + 62), total_fit, font=total_font, fill=(255, 255, 255, 255))

    arch_text = _clean_text(stats.archetype_title, "Душа переписок")
    arch_font = fonts.get(18, bold=True)
    arch_w, _ = _measure_text(draw, arch_text, arch_font)
    _draw_pill(
        canvas,
        CARD_WIDTH - margin_x - arch_w - 76,
        hero_y0 + 92,
        arch_text,
        arch_font,
        fill=(255, 255, 255, 42),
        outline=(255, 255, 255, 130),
        pad_x=18,
        pad_y=10,
    )

    out_pct = (stats.outgoing_messages / stats.total_messages * 100.0) if stats.total_messages > 0 else 50.0
    bar_x0, bar_y0, bar_w = margin_x + 42, hero_y0 + 168, content_w - 84
    fill_w = max(14, int(bar_w * min(1.0, out_pct / 100.0)))
    _alpha_shapes(
        canvas,
        lambda d: (
            d.rounded_rectangle((bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + 12), radius=6, fill=(255, 255, 255, 58)),
            d.rounded_rectangle((bar_x0, bar_y0, bar_x0 + fill_w, bar_y0 + 12), radius=6, fill=(255, 255, 255, 248)),
        ),
    )
    draw = ImageDraw.Draw(canvas)

    sub_hero = (
        f"От тебя: {format_number(stats.outgoing_messages)} ({out_pct:.0f}%)   •   "
        f"Тебе: {format_number(stats.incoming_messages)}   •   "
        f"Серия: {stats.longest_streak_days} дн."
    )
    sub_fit, sub_font = _fit_text(draw, fonts, sub_hero, max_width=870, start_size=21, min_size=16, bold=False)
    draw.text((margin_x + 42, hero_y1 - 46), sub_fit, font=sub_font, fill=(235, 243, 255, 240))

    # 2. Человек года
    poy_y0, poy_y1 = 572, 774
    _draw_glass_card(canvas, (margin_x, poy_y0, CARD_WIDTH - margin_x, poy_y1), radius=36)

    avatar_cx, avatar_cy, avatar_r = margin_x + 86, (poy_y0 + poy_y1) // 2, 54
    _alpha_shapes(
        canvas,
        lambda d: (
            d.ellipse((avatar_cx - avatar_r - 7, avatar_cy - avatar_r - 7, avatar_cx + avatar_r + 7, avatar_cy + avatar_r + 7), outline=(255, 255, 255, 115), width=2),
            d.ellipse((avatar_cx - avatar_r, avatar_cy - avatar_r, avatar_cx + avatar_r, avatar_cy + avatar_r), fill=(255, 255, 255, 52), outline=(255, 255, 255, 230), width=3),
        ),
    )
    draw = ImageDraw.Draw(canvas)

    if stats.person_of_year is not None:
        poy_name = _clean_text(stats.person_of_year.name, "Собеседник")
        ini = _initials(poy_name)
        ini_font = fonts.get(34, bold=True)
        ibbox = draw.textbbox((0, 0), ini, font=ini_font)
        draw.text((avatar_cx - (ibbox[2] - ibbox[0]) // 2 - ibbox[0], avatar_cy - (ibbox[3] - ibbox[1]) // 2 - ibbox[1]), ini, font=ini_font, fill=(255, 255, 255, 255))

        draw.text((margin_x + 170, poy_y0 + 30), "ЧЕЛОВЕК ГОДА", font=fonts.get(19, bold=True), fill=(186, 230, 253, 255))
        poy_fit, poy_font = _fit_text(draw, fonts, poy_name, max_width=720, start_size=44, min_size=28, bold=True)
        draw.text((margin_x + 170, poy_y0 + 62), poy_fit, font=poy_font, fill=(255, 255, 255, 255))

        poy_sub = f"{format_number(stats.person_of_year.total_messages)} сообщ.  •  {stats.person_of_year.share_percent:.0f}% всех личных чатов"
        poy_sub_fit, poy_sub_font = _fit_text(draw, fonts, poy_sub, max_width=720, start_size=22, min_size=17, bold=False)
        draw.text((margin_x + 170, poy_y1 - 52), poy_sub_fit, font=poy_sub_font, fill=(226, 236, 255, 240))
    else:
        draw.text((avatar_cx - 10, avatar_cy - 20), "?", font=fonts.get(38, bold=True), fill=(255, 255, 255, 255))
        draw.text((margin_x + 170, poy_y0 + 36), "ЧЕЛОВЕК ГОДА", font=fonts.get(19, bold=True), fill=(186, 230, 253, 255))
        draw.text((margin_x + 170, poy_y0 + 78), "Пока секрет", font=fonts.get(38, bold=True), fill=(255, 255, 255, 255))

    # 3. Активный день + Пиковый час
    row_y0, row_y1 = 798, 1024
    col_gap = 22
    col_w = (content_w - col_gap) // 2
    left_x0, left_x1 = margin_x, margin_x + col_w
    right_x0, right_x1 = left_x1 + col_gap, CARD_WIDTH - margin_x

    _draw_glass_card(canvas, (left_x0, row_y0, left_x1, row_y1), radius=32)
    _draw_glass_card(canvas, (right_x0, row_y0, right_x1, row_y1), radius=32)
    draw = ImageDraw.Draw(canvas)

    _draw_icon_calendar(draw, left_x0 + 30, row_y0 + 28, (255, 255, 255, 235))
    draw.text((left_x0 + 72, row_y0 + 33), "САМЫЙ ЖАРКИЙ ДЕНЬ", font=fonts.get(18, bold=True), fill=(219, 234, 254, 220))

    if stats.busiest_day is not None:
        day_label = format_ru_date(stats.busiest_day, include_year=False)
        day_fit, day_font = _fit_text(draw, fonts, day_label, max_width=col_w - 60, start_size=40, min_size=26, bold=True)
        draw.text((left_x0 + 30, row_y0 + 88), day_fit, font=day_font, fill=(255, 255, 255, 255))
        draw.text((left_x0 + 30, row_y1 - 52), f"{format_number(stats.busiest_day_count)} сообщений за сутки", font=fonts.get(21, bold=False), fill=(226, 236, 255, 240))
    else:
        draw.text((left_x0 + 30, row_y0 + 90), "Нет данных", font=fonts.get(34, bold=True), fill=(219, 234, 254, 220))

    _draw_icon_clock(draw, right_x0 + 30, row_y0 + 28, (186, 230, 253, 255))
    draw.text((right_x0 + 72, row_y0 + 33), "ПИКОВЫЙ ЧАС", font=fonts.get(18, bold=True), fill=(219, 234, 254, 220))

    if stats.peak_hour is not None:
        hour_label = f"{stats.peak_hour:02d}:00 – {stats.peak_hour:02d}:59"
        hour_fit, hour_font = _fit_text(draw, fonts, hour_label, max_width=col_w - 60, start_size=40, min_size=28, bold=True)
        draw.text((right_x0 + 30, row_y0 + 88), hour_fit, font=hour_font, fill=(255, 255, 255, 255))
    else:
        draw.text((right_x0 + 30, row_y0 + 90), "Нет данных", font=fonts.get(34, bold=True), fill=(219, 234, 254, 220))

    rep_fit, rep_font = _fit_text(draw, fonts, f"Ответ (медиана): {format_duration_ru(stats.median_reply_seconds)}", max_width=col_w - 60, start_size=21, min_size=16, bold=False)
    draw.text((right_x0 + 30, row_y1 - 52), rep_fit, font=rep_font, fill=(226, 236, 255, 240))

    # 4. Пауза года (Забытый чат)
    fg_y0, fg_y1 = 1048, 1236
    _draw_glass_card(canvas, (margin_x, fg_y0, CARD_WIDTH - margin_x, fg_y1), fill=(48, 32, 92, 96), outline=(253, 224, 71, 145), radius=32)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 36, fg_y0 + 26), "ПАУЗА ГОДА", font=fonts.get(19, bold=True), fill=(254, 240, 138, 255))

    if stats.forgotten_chat is not None:
        fg_name = _clean_text(stats.forgotten_chat.name, "Собеседник")
        fg_fit, fg_font = _fit_text(draw, fonts, fg_name, max_width=880, start_size=38, min_size=24, bold=True)
        draw.text((margin_x + 36, fg_y0 + 64), fg_fit, font=fg_font, fill=(255, 255, 255, 255))
        fg_sub = (
            f"{format_number(stats.forgotten_chat.total_messages)} сообщ.  •  "
            f"последнее сообщение {format_ru_date(stats.forgotten_chat.last_message_dt, include_year=True)}"
        )
        fg_sub_fit, fg_sub_font = _fit_text(draw, fonts, fg_sub, max_width=880, start_size=21, min_size=17, bold=False)
        draw.text((margin_x + 36, fg_y1 - 46), fg_sub_fit, font=fg_sub_font, fill=(235, 243, 255, 235))
    else:
        draw.text((margin_x + 36, fg_y0 + 66), "Все важные связи остались рядом", font=fonts.get(32, bold=True), fill=(255, 255, 255, 255))
        draw.text((margin_x + 36, fg_y1 - 46), "Диалоги начала года продолжились и осенью", font=fonts.get(21, bold=False), fill=(226, 236, 255, 235))

    # 5. Медиа-сетка
    med_y0, med_y1 = 1260, 1546
    _draw_glass_card(canvas, (margin_x, med_y0, CARD_WIDTH - margin_x, med_y1), radius=34)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 36, med_y0 + 26), "МЕДИА И ФОРМАТЫ", font=fonts.get(19, bold=True), fill=(219, 234, 254, 225))

    audio_dur_total = stats.media.voice_duration_sec + stats.media.video_note_duration_sec
    if audio_dur_total > 0:
        dur_hint = f"Аудио и кружков: ~{format_duration_ru(audio_dur_total)}"
        dh_font = fonts.get(19, bold=False)
        dh_w, _ = _measure_text(draw, dur_hint, dh_font)
        draw.text((CARD_WIDTH - margin_x - 36 - dh_w, med_y0 + 26), dur_hint, font=dh_font, fill=(226, 236, 255, 220))

    tile_gap_x, tile_gap_y = 18, 16
    tile_w = (content_w - 72 - tile_gap_x) // 2
    tile_h = 86
    tiles_start_x = margin_x + 36
    tiles_start_y = med_y0 + 68

    media_items = [
        ("Голосовые", stats.media.voice, (186, 230, 253, 255), _draw_icon_voice),
        ("Кружки", stats.media.video_note, (233, 213, 255, 255), _draw_icon_circle),
        ("Фото", stats.media.photo, (167, 243, 208, 255), _draw_icon_photo),
        ("Стикеры", stats.media.sticker, (251, 207, 232, 255), _draw_icon_sticker),
    ]
    for idx, (label, count_val, accent_col, icon_fn) in enumerate(media_items):
        row, col = divmod(idx, 2)
        tx0 = tiles_start_x + col * (tile_w + tile_gap_x)
        ty0 = tiles_start_y + row * (tile_h + tile_gap_y)
        _draw_glass_card(canvas, (tx0, ty0, tx0 + tile_w, ty0 + tile_h), fill=(15, 23, 62, 85), outline=(255, 255, 255, 70), radius=20)
        draw = ImageDraw.Draw(canvas)
        icon_fn(draw, tx0 + 20, ty0 + 29, accent_col)
        draw.text((tx0 + 68, ty0 + 29), label, font=fonts.get(22, bold=False), fill=(235, 243, 255, 240))
        val_str = format_number(count_val)
        val_font = fonts.get(30, bold=True)
        vw, _ = _measure_text(draw, val_str, val_font)
        draw.text((tx0 + tile_w - 22 - vw, ty0 + 25), val_str, font=val_font, fill=(255, 255, 255, 255))

    # 6. Бар-чарт активности по месяцам
    ch_y0, ch_y1 = 1570, 1854
    _draw_glass_card(canvas, (margin_x, ch_y0, CARD_WIDTH - margin_x, ch_y1), radius=34)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 36, ch_y0 + 26), f"ПУЛЬС ПО МЕСЯЦАМ {stats.year}", font=fonts.get(19, bold=True), fill=(219, 234, 254, 225))

    night_label = f"Ночные (00–06): {stats.night_owl_ratio:.0f}%"
    nl_font = fonts.get(19, bold=False)
    nl_w, _ = _measure_text(draw, night_label, nl_font)
    draw.text((CARD_WIDTH - margin_x - 36 - nl_w, ch_y0 + 26), night_label, font=nl_font, fill=(186, 230, 253, 245))

    max_month_val = max(stats.monthly_counts) if any(stats.monthly_counts) else 1
    peak_month_idx = stats.monthly_counts.index(max_month_val) if any(stats.monthly_counts) else -1

    chart_x0 = margin_x + 44
    chart_w = content_w - 88
    bar_slot_w = chart_w / 12
    bar_w = int(bar_slot_w * 0.54)
    bar_base_y = ch_y0 + 196
    bar_max_h = 112

    m_font = fonts.get(18, bold=True)
    bar_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(bar_layer)
    for m_idx in range(12):
        val = stats.monthly_counts[m_idx]
        ratio = (val / max_month_val) if max_month_val > 0 else 0.0
        bh = max(8, int(round(ratio * bar_max_h))) if val > 0 else 6
        bx0 = int(chart_x0 + m_idx * bar_slot_w + (bar_slot_w - bar_w) / 2)
        by0 = bar_base_y - bh

        if m_idx == peak_month_idx and val > 0:
            bar_col = (255, 255, 255, 250)
            lbl_col = (255, 255, 255, 255)
        elif val > 0:
            bar_col = (255, 255, 255, 108)
            lbl_col = (219, 234, 254, 210)
        else:
            bar_col = (255, 255, 255, 42)
            lbl_col = (191, 219, 254, 150)

        bdraw.rounded_rectangle((bx0, by0, bx0 + bar_w, bar_base_y), radius=9, fill=bar_col)
        lbl = SHORT_MONTHS[m_idx]
        lw, _ = _measure_text(draw, lbl, m_font)
        draw.text((bx0 + (bar_w - lw) // 2, bar_base_y + 10), lbl, font=m_font, fill=lbl_col)
    canvas.alpha_composite(bar_layer)
    draw = ImageDraw.Draw(canvas)

    insight_line = f"Личных диалогов: {stats.dialogs_scanned}  •  Средняя длина сообщения: {stats.avg_message_length:.0f} симв."
    in_fit, in_font = _fit_text(draw, fonts, insight_line, max_width=880, start_size=19, min_size=15, bold=False)
    draw.text((margin_x + 36, ch_y1 - 40), in_fit, font=in_font, fill=(219, 234, 254, 220))

    return canvas.convert("RGB")


def generate_recap_card(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    out = io.BytesIO()
    render_recap_card_image(stats, custom_font_path=custom_font_path).save(out, format="PNG", optimize=True)
    return out.getvalue()


def generate_poy_gift_card(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    """Карточка «Человек года» (1080x1920) в стиле Telegram Wrapped."""
    fonts = FontManager(custom_font_path=custom_font_path)
    canvas = _make_background(variant=2)
    margin_x = 60
    content_w = CARD_WIDTH - margin_x * 2

    _draw_thematic_header(
        canvas,
        fonts,
        f"ЧЕЛОВЕК ГОДА  •  {stats.year}",
        "ГЛАВНЫЙ ДИАЛОГ",
        "Тот, с кем этот год прошёл ближе всех",
        stats.owner_name,
        stats.year,
    )

    poy = stats.person_of_year
    poy_name = _clean_text(poy.name, "Тайный герой") if poy else "Тайный герой"

    card_y0, card_y1 = 368, 1148
    _draw_glass_card(canvas, (margin_x, card_y0, CARD_WIDTH - margin_x, card_y1), radius=40)
    _draw_mascot_badge(canvas, CARD_WIDTH // 2, card_y0 - 20, scale=0.88)

    cx, cy, r = CARD_WIDTH // 2, 540, 106
    _alpha_shapes(
        canvas,
        lambda d: (
            d.ellipse((cx - r - 14, cy - r - 14, cx + r + 14, cy + r + 14), outline=(255, 255, 255, 100), width=4),
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255, 56), outline=(255, 255, 255, 235), width=4),
        ),
    )
    draw = ImageDraw.Draw(canvas)

    ini = _initials(poy_name)
    ini_font = fonts.get(74, bold=True)
    ib = draw.textbbox((0, 0), ini, font=ini_font)
    draw.text((cx - (ib[2] - ib[0]) // 2 - ib[0], cy - (ib[3] - ib[1]) // 2 - ib[1]), ini, font=ini_font, fill=(255, 255, 255, 255))

    poy_fit, poy_font = _fit_text(draw, fonts, poy_name, max_width=860, start_size=56, min_size=32, bold=True)
    pw, _ = _measure_text(draw, poy_fit, poy_font)
    draw.text(((CARD_WIDTH - pw) // 2, 686), poy_fit, font=poy_font, fill=(255, 255, 255, 255))

    tag_text = "#1 В ЛИЧНЫХ ПЕРЕПИСКАХ"
    tag_font = fonts.get(19, bold=True)
    tgw, _ = _measure_text(draw, tag_text, tag_font)
    _draw_pill(
        canvas,
        (CARD_WIDTH - tgw - 40) // 2,
        768,
        tag_text,
        tag_font,
        fill=(255, 255, 255, 38),
        outline=(255, 255, 255, 130),
        text_color=(255, 255, 255, 248),
    )

    draw = ImageDraw.Draw(canvas)
    total_cnt = format_number(poy.total_messages) if poy else "0"
    cnt_fit, cnt_font = _fit_text(draw, fonts, total_cnt, max_width=820, start_size=102, min_size=56, bold=True)
    cw, _ = _measure_text(draw, cnt_fit, cnt_font)
    draw.text(((CARD_WIDTH - cw) // 2, 840), cnt_fit, font=cnt_font, fill=(255, 255, 255, 255))

    sub_lbl = f"СООБЩЕНИЙ ВМЕСТЕ ЗА {stats.year} ГОД"
    sl_font = fonts.get(20, bold=True)
    slw, _ = _measure_text(draw, sub_lbl, sl_font)
    draw.text(((CARD_WIDTH - slw) // 2, 964), sub_lbl, font=sl_font, fill=(219, 234, 254, 225))

    if poy:
        bal_text = f"Доля года: {poy.share_percent:.0f}%   •   Индекс взаимности: {poy.symmetry_pct:.0f}%"
        bf, bfont = _fit_text(draw, fonts, bal_text, max_width=840, start_size=23, min_size=18, bold=False)
        bw2, _ = _measure_text(draw, bf, bfont)
        draw.text(((CARD_WIDTH - bw2) // 2, 1024), bf, font=bfont, fill=(235, 243, 255, 245))

        bar_x0, bar_y0, bar_w = margin_x + 90, 1076, content_w - 180
        fill_w = max(14, int(bar_w * min(1.0, poy.symmetry_pct / 100.0)))
        _alpha_shapes(
            canvas,
            lambda d: (
                d.rounded_rectangle((bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + 14), radius=7, fill=(255, 255, 255, 58)),
                d.rounded_rectangle((bar_x0, bar_y0, bar_x0 + fill_w, bar_y0 + 14), radius=7, fill=(255, 255, 255, 248)),
            ),
        )
        draw = ImageDraw.Draw(canvas)

    tile_gap = 22
    tile_w = (content_w - tile_gap) // 2
    tile_h = 240
    start_y = 1196

    if poy:
        tiles = [
            ("В ОБЕ СТОРОНЫ", f"{format_number(poy.outgoing_messages)} / {format_number(poy.incoming_messages)}", "От тебя / тебе", (186, 230, 253, 255)),
            ("ГОЛОС И КРУЖКИ", format_number(poy.voice_circle_count), "Живых аудио и видео", (233, 213, 255, 255)),
            ("СТИКЕРЫ В ЧАТЕ", format_number(poy.sticker_count), "Реакций и эмоций", (251, 207, 232, 255)),
            ("СКОРОСТЬ ОТВЕТА", format_duration_ru(poy.median_reply_seconds), "Медиана времени ответа", (167, 243, 208, 255)),
        ]
    else:
        tiles = [
            ("ДИАЛОГИ ГОДА", str(stats.dialogs_with_messages), "Живых переписок", (186, 230, 253, 255)),
            ("ВСЕГО СООБЩЕНИЙ", format_number(stats.total_messages), "За весь год", (233, 213, 255, 255)),
            ("СТИКЕРЫ", format_number(stats.media.sticker), "Отправлено и получено", (251, 207, 232, 255)),
            ("СЕРИЯ ДНЕЙ", str(stats.longest_streak_days), "Максимум подряд", (167, 243, 208, 255)),
        ]

    for idx, (label, big_val, hint, col) in enumerate(tiles):
        row, col_i = divmod(idx, 2)
        tx0 = margin_x + col_i * (tile_w + tile_gap)
        ty0 = start_y + row * (tile_h + tile_gap)
        _draw_glass_card(canvas, (tx0, ty0, tx0 + tile_w, ty0 + tile_h), radius=30)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((tx0 + 28, ty0 + 28, tx0 + 66, ty0 + 34), radius=3, fill=col)
        draw.text((tx0 + 28, ty0 + 50), label, font=fonts.get(18, bold=True), fill=(219, 234, 254, 225))
        vf, vfont = _fit_text(draw, fonts, big_val, max_width=tile_w - 56, start_size=46, min_size=26, bold=True)
        draw.text((tx0 + 28, ty0 + 96), vf, font=vfont, fill=(255, 255, 255, 255))
        hf, hfont = _fit_text(draw, fonts, hint, max_width=tile_w - 56, start_size=20, min_size=15, bold=False)
        draw.text((tx0 + 28, ty0 + tile_h - 52), hf, font=hfont, fill=(226, 236, 255, 230))

    foot = f"TELEGRAM WRAPPED  •  {stats.year}"
    ffont = fonts.get(19, bold=True)
    fw, _ = _measure_text(draw, foot, ffont)
    draw.text(((CARD_WIDTH - fw) // 2, 1802), foot, font=ffont, fill=(219, 234, 254, 200))

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


CARD_KINDS: tuple[tuple[str, str, str], ...] = (
    ("summary", "Общие итоги 2026", "Полный дайджест всего года на одном экране"),
    ("overview", "Масштаб года", "Объём сообщений, баланс, сезоны и стиль"),
    ("person", "Человек года", "Персональная карточка главного диалога"),
    ("moments", "Пики и тишина", "Самый активный день, пиковый час и пауза года"),
    ("media", "Медиа и пульс", "Голосовые, кружки, стикеры и график по месяцам"),
    ("awards", "Особые роли", "Номинации года среди твоих собеседников"),
)


def _render_overview_card(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    fonts = FontManager(custom_font_path=custom_font_path)
    canvas = _make_background(variant=1)
    _draw_thematic_header(
        canvas,
        fonts,
        f"МАСШТАБ ГОДА  •  {stats.year}",
        "СКОЛЬКО БЫЛО СЛОВ",
        _clean_text(stats.archetype_title),
        stats.owner_name,
        stats.year,
    )

    margin_x = 60
    content_w = CARD_WIDTH - margin_x * 2

    _draw_glass_card(canvas, (margin_x, 354, CARD_WIDTH - margin_x, 766), radius=38)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 44, 390), f"СООБЩЕНИЙ ЗА {stats.year} ГОД", font=fonts.get(21, bold=True), fill=(219, 234, 254, 225))

    tot_fit, tot_font = _fit_text(draw, fonts, format_number(stats.total_messages), 860, 118, 60, bold=True)
    draw.text((margin_x + 44, 430), tot_fit, font=tot_font, fill=(255, 255, 255, 255))

    out_pct = (stats.outgoing_messages / stats.total_messages * 100.0) if stats.total_messages > 0 else 50.0
    bar_x0, bar_y0, bar_w = margin_x + 44, 594, content_w - 88
    fill_w = max(18, int(bar_w * min(1.0, out_pct / 100.0)))
    _alpha_shapes(
        canvas,
        lambda d: (
            d.rounded_rectangle((bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + 18), radius=9, fill=(255, 255, 255, 58)),
            d.rounded_rectangle((bar_x0, bar_y0, bar_x0 + fill_w, bar_y0 + 18), radius=9, fill=(255, 255, 255, 248)),
        ),
    )
    draw = ImageDraw.Draw(canvas)

    split_txt = (
        f"От тебя: {format_number(stats.outgoing_messages)} ({out_pct:.0f}%)   •   "
        f"Тебе: {format_number(stats.incoming_messages)} ({100 - out_pct:.0f}%)"
    )
    sf, sfont = _fit_text(draw, fonts, split_txt, 860, 24, 17, bold=False)
    draw.text((margin_x + 44, 636), sf, font=sfont, fill=(235, 243, 255, 245))

    desc_fit, desc_font = _fit_text(draw, fonts, _clean_text(stats.archetype_desc), 860, 23, 17, bold=False)
    draw.text((margin_x + 44, 696), desc_fit, font=desc_font, fill=(219, 234, 254, 230))

    gap = 22
    tw = (content_w - gap) // 2
    th = 240
    top_y = 802
    peak_wd = WEEKDAYS_RU[stats.peak_weekday] if stats.peak_weekday is not None else "—"
    cards = [
        ("МАКС. СЕРИЯ ДНЕЙ", f"{stats.longest_streak_days} дн.", "Без единого пропуска", (186, 230, 253, 255)),
        ("ГЛАВНЫЙ ДЕНЬ", peak_wd, f"Выходные: {stats.weekend_ratio:.0f}% чатов", (219, 234, 254, 255)),
        ("НОЧНОЙ РЕЖИМ", f"{stats.night_owl_ratio:.1f}%", "С 00:00 до 05:59", (233, 213, 255, 255)),
        ("СРЕДНЯЯ ДЛИНА", f"{stats.avg_message_length:.0f} симв.", f"Диалогов: {stats.dialogs_scanned}", (167, 243, 208, 255)),
    ]
    for idx, (lbl, val, hint, col) in enumerate(cards):
        row, col_i = divmod(idx, 2)
        x0 = margin_x + col_i * (tw + gap)
        y0 = top_y + row * (th + gap)
        _draw_glass_card(canvas, (x0, y0, x0 + tw, y0 + th), radius=30)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((x0 + 28, y0 + 28, x0 + 66, y0 + 34), radius=3, fill=col)
        draw.text((x0 + 28, y0 + 50), lbl, font=fonts.get(18, bold=True), fill=(219, 234, 254, 225))
        vf, vfont = _fit_text(draw, fonts, val, tw - 56, 48, 28, bold=True)
        draw.text((x0 + 28, y0 + 96), vf, font=vfont, fill=(255, 255, 255, 255))
        hf, hfont = _fit_text(draw, fonts, hint, tw - 56, 20, 15, bold=False)
        draw.text((x0 + 28, y0 + th - 52), hf, font=hfont, fill=(226, 236, 255, 230))

    sy0, sy1 = 1344, 1824
    _draw_glass_card(canvas, (margin_x, sy0, CARD_WIDTH - margin_x, sy1), radius=34)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 40, sy0 + 32), "АКТИВНОСТЬ ПО СЕЗОНАМ", font=fonts.get(21, bold=True), fill=(219, 234, 254, 225))

    seasons = [
        ("Зима", stats.season_counts.get("Зима", 0), (125, 211, 252, 255)),
        ("Весна", stats.season_counts.get("Весна", 0), (110, 231, 183, 255)),
        ("Лето", stats.season_counts.get("Лето", 0), (253, 224, 71, 255)),
        ("Осень", stats.season_counts.get("Осень", 0), (216, 180, 254, 255)),
    ]
    max_s = max((v for _, v, _ in seasons), default=1) or 1
    bar_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(bar_layer)
    for s_idx, (sname, sval, scol) in enumerate(seasons):
        ry = sy0 + 96 + s_idx * 90
        draw.text((margin_x + 40, ry + 6), sname, font=fonts.get(26, bold=True), fill=(255, 255, 255, 255))
        bx0 = margin_x + 190
        bw_max = content_w - 370
        bdraw.rounded_rectangle((bx0, ry + 10, bx0 + bw_max, ry + 34), radius=12, fill=(255, 255, 255, 52))
        bw_val = max(16, int(bw_max * (sval / max_s))) if sval > 0 else 12
        bdraw.rounded_rectangle((bx0, ry + 10, bx0 + bw_val, ry + 34), radius=12, fill=scol)
        cnt_s = format_number(sval)
        cfont = fonts.get(24, bold=True)
        cw, _ = _measure_text(draw, cnt_s, cfont)
        draw.text((CARD_WIDTH - margin_x - 40 - cw, ry + 6), cnt_s, font=cfont, fill=(255, 255, 255, 255))
    canvas.alpha_composite(bar_layer)

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _render_moments_card(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    fonts = FontManager(custom_font_path=custom_font_path)
    canvas = _make_background(variant=3)
    _draw_thematic_header(
        canvas,
        fonts,
        f"ПИКИ И ТИШИНА  •  {stats.year}",
        "ТВОЙ РИТМ",
        "Дни рекордов, скорость ответов и паузы",
        stats.owner_name,
        stats.year,
    )
    margin_x = 60

    _draw_glass_card(canvas, (margin_x, 356, CARD_WIDTH - margin_x, 716), radius=36)
    draw = ImageDraw.Draw(canvas)
    _draw_icon_calendar(draw, margin_x + 42, 398, (255, 255, 255, 240))
    draw.text((margin_x + 88, 403), "САМЫЙ ЖАРКИЙ ДЕНЬ ГОДА", font=fonts.get(20, bold=True), fill=(219, 234, 254, 225))
    if stats.busiest_day:
        df, dfont = _fit_text(draw, fonts, format_ru_date(stats.busiest_day, include_year=True), 860, 60, 34, bold=True)
        draw.text((margin_x + 42, 478), df, font=dfont, fill=(255, 255, 255, 255))
        draw.text((margin_x + 42, 590), f"Рекорд: {format_number(stats.busiest_day_count)} сообщений за сутки", font=fonts.get(27, bold=False), fill=(235, 243, 255, 245))
    else:
        draw.text((margin_x + 42, 492), "Недостаточно данных", font=fonts.get(42, bold=True), fill=(219, 234, 254, 225))

    _draw_glass_card(canvas, (margin_x, 748, CARD_WIDTH - margin_x, 1148), radius=36)
    draw = ImageDraw.Draw(canvas)
    _draw_icon_clock(draw, margin_x + 42, 790, (186, 230, 253, 255))
    draw.text((margin_x + 88, 795), "ПИКОВЫЙ ЧАС И СКОРОСТЬ", font=fonts.get(20, bold=True), fill=(219, 234, 254, 225))
    hr_str = f"{stats.peak_hour:02d}:00 – {stats.peak_hour:02d}:59" if stats.peak_hour is not None else "—"
    draw.text((margin_x + 42, 868), hr_str, font=fonts.get(64, bold=True), fill=(255, 255, 255, 255))
    draw.text(
        (margin_x + 42, 972),
        f"Медианный ответ: {format_duration_ru(stats.median_reply_seconds)}  •  Среднее: {format_duration_ru(stats.mean_reply_seconds)}",
        font=fonts.get(23, bold=False),
        fill=(235, 243, 255, 240),
    )
    if stats.fastest_reply_contact:
        fast_txt = f"Быстрее всех отвечаешь: {_clean_text(stats.fastest_reply_contact[0])} (~{format_duration_ru(stats.fastest_reply_contact[1])})"
        ff, ffont = _fit_text(draw, fonts, fast_txt, 860, 23, 17, bold=False)
        draw.text((margin_x + 42, 1044), ff, font=ffont, fill=(186, 230, 253, 255))

    _draw_glass_card(
        canvas,
        (margin_x, 1180, CARD_WIDTH - margin_x, 1690),
        fill=(48, 32, 92, 102),
        outline=(253, 224, 71, 155),
        radius=36,
    )
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 42, 1224), "ПАУЗА ГОДА  •  ЗАБЫТЫЙ ДИАЛОГ", font=fonts.get(21, bold=True), fill=(254, 240, 138, 255))
    if stats.forgotten_chat:
        fg = stats.forgotten_chat
        fg_f, fg_font = _fit_text(draw, fonts, _clean_text(fg.name, "Собеседник"), 860, 56, 30, bold=True)
        draw.text((margin_x + 42, 1298), fg_f, font=fg_font, fill=(255, 255, 255, 255))
        draw.text(
            (margin_x + 42, 1408),
            f"{format_number(fg.total_messages)} сообщений всего ({format_number(fg.first_half_messages)} в январе–июне)",
            font=fonts.get(24, bold=False),
            fill=(235, 243, 255, 240),
        )
        draw.text(
            (margin_x + 42, 1470),
            f"Последнее сообщение: {format_ru_date(fg.last_message_dt, include_year=True)}",
            font=fonts.get(24, bold=False),
            fill=(254, 240, 138, 255),
        )
        draw.text(
            (margin_x + 42, 1568),
            f"Тишина длится {fg.days_silent} дн.",
            font=fonts.get(28, bold=True),
            fill=(254, 240, 138, 255),
        )
    else:
        draw.text((margin_x + 42, 1334), "Все важные связи сохранились", font=fonts.get(44, bold=True), fill=(255, 255, 255, 255))
        draw.text((margin_x + 42, 1424), "Активные переписки начала года дошли до конца года.", font=fonts.get(24, bold=False), fill=(235, 243, 255, 240))

    foot_font = fonts.get(19, bold=True)
    foot_txt = f"TELEGRAM WRAPPED  •  {stats.year}"
    fw, _ = _measure_text(draw, foot_txt, foot_font)
    draw.text(((CARD_WIDTH - fw) // 2, 1790), foot_txt, font=foot_font, fill=(219, 234, 254, 200))

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _render_media_card(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    fonts = FontManager(custom_font_path=custom_font_path)
    canvas = _make_background(variant=4)
    _draw_thematic_header(
        canvas,
        fonts,
        f"МЕДИА И ПУЛЬС  •  {stats.year}",
        "ГОЛОС И МЕСЯЦЫ",
        "Форматы общения и динамика по месяцам",
        stats.owner_name,
        stats.year,
    )

    margin_x = 60
    content_w = CARD_WIDTH - margin_x * 2
    gap = 22
    tw = (content_w - gap) // 2
    th = 230
    top_y = 356

    items = [
        ("ГОЛОСОВЫЕ", stats.media.voice, f"~{format_duration_ru(stats.media.voice_duration_sec)}" if stats.media.voice_duration_sec else "Аудиосообщения", (186, 230, 253, 255), _draw_icon_voice),
        ("КРУЖКИ", stats.media.video_note, f"~{format_duration_ru(stats.media.video_note_duration_sec)}" if stats.media.video_note_duration_sec else "Видеосообщения", (233, 213, 255, 255), _draw_icon_circle),
        ("ФОТОГРАФИИ", stats.media.photo, "Отправлено и получено", (167, 243, 208, 255), _draw_icon_photo),
        ("СТИКЕРЫ", stats.media.sticker, f"И ещё {format_number(stats.media.gif)} GIF", (251, 207, 232, 255), _draw_icon_sticker),
    ]
    for idx, (lbl, cnt, sub, col, icon_fn) in enumerate(items):
        row, col_i = divmod(idx, 2)
        x0 = margin_x + col_i * (tw + gap)
        y0 = top_y + row * (th + gap)
        _draw_glass_card(canvas, (x0, y0, x0 + tw, y0 + th), radius=30)
        draw = ImageDraw.Draw(canvas)
        icon_fn(draw, x0 + 30, y0 + 32, col)
        draw.text((x0 + 82, y0 + 35), lbl, font=fonts.get(19, bold=True), fill=(219, 234, 254, 225))
        draw.text((x0 + 30, y0 + 92), format_number(cnt), font=fonts.get(54, bold=True), fill=(255, 255, 255, 255))
        sf, sfont = _fit_text(draw, fonts, sub, tw - 60, 21, 15, bold=False)
        draw.text((x0 + 30, y0 + th - 48), sf, font=sfont, fill=(226, 236, 255, 230))

    ch_y0, ch_y1 = 884, 1806
    _draw_glass_card(canvas, (margin_x, ch_y0, CARD_WIDTH - margin_x, ch_y1), radius=36)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin_x + 40, ch_y0 + 36), f"ПУЛЬС ПО МЕСЯЦАМ {stats.year}", font=fonts.get(22, bold=True), fill=(219, 234, 254, 225))

    max_val = max(stats.monthly_counts) if any(stats.monthly_counts) else 1
    peak_idx = stats.monthly_counts.index(max_val) if any(stats.monthly_counts) else -1
    if peak_idx >= 0:
        p_txt = f"Пик: {MONTHS_NOMINATIVE[peak_idx + 1]} ({format_number(max_val)})"
        pf = fonts.get(22, bold=True)
        pw, _ = _measure_text(draw, p_txt, pf)
        draw.text((CARD_WIDTH - margin_x - 40 - pw, ch_y0 + 36), p_txt, font=pf, fill=(255, 255, 255, 255))

    chart_x0 = margin_x + 44
    chart_w = content_w - 88
    slot_w = chart_w / 12
    bar_w = int(slot_w * 0.56)
    base_y = ch_y0 + 700
    max_h = 540
    mfont = fonts.get(22, bold=True)
    vfont = fonts.get(17, bold=True)

    bar_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(bar_layer)
    for idx in range(12):
        val = stats.monthly_counts[idx]
        ratio = (val / max_val) if max_val > 0 else 0.0
        bh = max(14, int(round(ratio * max_h))) if val > 0 else 8
        bx0 = int(chart_x0 + idx * slot_w + (slot_w - bar_w) / 2)
        by0 = base_y - bh
        if idx == peak_idx and val > 0:
            bcol, lcol = (255, 255, 255, 252), (255, 255, 255, 255)
        elif val > 0:
            bcol, lcol = (255, 255, 255, 108), (219, 234, 254, 210)
        else:
            bcol, lcol = (255, 255, 255, 42), (191, 219, 254, 150)

        bdraw.rounded_rectangle((bx0, by0, bx0 + bar_w, base_y), radius=10, fill=bcol)
        if val > 0 and idx == peak_idx:
            vstr = format_number(val)
            vw, _ = _measure_text(draw, vstr, vfont)
            draw.text((bx0 + (bar_w - vw) // 2, by0 - 30), vstr, font=vfont, fill=(255, 255, 255, 255))
        lbl = SHORT_MONTHS[idx]
        lw, _ = _measure_text(draw, lbl, mfont)
        draw.text((bx0 + (bar_w - lw) // 2, base_y + 18), lbl, font=mfont, fill=lcol)
    canvas.alpha_composite(bar_layer)
    draw = ImageDraw.Draw(canvas)

    draw.text(
        (margin_x + 40, ch_y1 - 68),
        f"Личных диалогов: {stats.dialogs_scanned}  •  Видео: {format_number(stats.media.video)}  •  GIF: {format_number(stats.media.gif)}",
        font=fonts.get(21, bold=False),
        fill=(226, 236, 255, 225),
    )

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _render_awards_card(stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    fonts = FontManager(custom_font_path=custom_font_path)
    canvas = _make_background(variant=5)
    _draw_thematic_header(
        canvas,
        fonts,
        f"ОСОБЫЕ РОЛИ  •  {stats.year}",
        "ТВОИ ЛЮДИ ГОДА",
        _clean_text(stats.archetype_title),
        stats.owner_name,
        stats.year,
    )

    margin_x = 60
    awards: list[tuple[str, str, str, tuple[int, int, int, int]]] = []
    if stats.person_of_year:
        poy = stats.person_of_year
        awards.append(("ЧЕЛОВЕК ГОДА", _clean_text(poy.name), f"{format_number(poy.total_messages)} сообщ. • {poy.share_percent:.0f}% года", (255, 255, 255, 255)))
    if stats.fastest_reply_contact:
        awards.append(("БЫСТРЫЙ ОТКЛИК", _clean_text(stats.fastest_reply_contact[0]), f"Медиана ответа ~{format_duration_ru(stats.fastest_reply_contact[1])}", (186, 230, 253, 255)))
    if stats.voice_partner:
        awards.append(("ГОЛОС ГОДА", _clean_text(stats.voice_partner[0]), f"{format_number(stats.voice_partner[1])} голосовых и кружков", (233, 213, 255, 255)))
    if stats.night_partner:
        awards.append(("ПОЛУНОЧНИК ГОДА", _clean_text(stats.night_partner[0]), f"{format_number(stats.night_partner[1])} ночных сообщений", (199, 210, 254, 255)))
    if stats.sticker_partner:
        awards.append(("СТИКЕР-ДУЭТ", _clean_text(stats.sticker_partner[0]), f"{format_number(stats.sticker_partner[1])} стикеров вместе", (251, 207, 232, 255)))
    if stats.most_balanced_partner:
        awards.append(("ИДЕАЛЬНЫЙ БАЛАНС", _clean_text(stats.most_balanced_partner[0]), f"Взаимность {stats.most_balanced_partner[1]:.0f}%", (167, 243, 208, 255)))
    if stats.longread_partner:
        awards.append(("ДЛИННЫЕ ИСТОРИИ", _clean_text(stats.longread_partner[0]), f"Средняя длина {stats.longread_partner[1]:.0f} символов", (254, 240, 138, 255)))

    if not awards:
        awards.append(("СТИЛЬ ГОДА", _clean_text(stats.archetype_title), _clean_text(stats.archetype_desc), (255, 255, 255, 255)))

    awards = awards[:7]
    start_y = 354
    gap = 18
    max_h = 1466
    card_h = min(192, (max_h - gap * (len(awards) - 1)) // len(awards))

    for idx, (nomination, winner, sub, accent) in enumerate(awards):
        y0 = start_y + idx * (card_h + gap)
        _draw_glass_card(canvas, (margin_x, y0, CARD_WIDTH - margin_x, y0 + card_h), radius=28)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((margin_x + 22, y0 + 24, margin_x + 30, y0 + card_h - 24), radius=4, fill=accent)
        draw.text((margin_x + 52, y0 + 22), nomination, font=fonts.get(18, bold=True), fill=accent)

        wf, wfont = _fit_text(draw, fonts, winner, 850, 38, 24, bold=True)
        draw.text((margin_x + 52, y0 + 54), wf, font=wfont, fill=(255, 255, 255, 255))

        sf, sfont = _fit_text(draw, fonts, sub, 850, 22, 16, bold=False)
        draw.text((margin_x + 52, y0 + card_h - 46), sf, font=sfont, fill=(226, 236, 255, 235))

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def generate_card_by_kind(kind: str, stats: YearStats, custom_font_path: Optional[str] = None) -> bytes:
    """Рендерит любую из 6 карточек итогов 1080x1920 по строковому идентификатору."""
    dispatch = {
        "summary": generate_recap_card,
        "overview": _render_overview_card,
        "person": generate_poy_gift_card,
        "moments": _render_moments_card,
        "media": _render_media_card,
        "awards": _render_awards_card,
    }
    renderer = dispatch.get(kind)
    if renderer is None:
        raise ValueError(f"Неизвестный тип карточки: {kind!r}")
    return renderer(stats, custom_font_path=custom_font_path)
