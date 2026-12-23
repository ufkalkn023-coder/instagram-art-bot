"""Rendering of Artfolio editorial covers."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from enum import Enum
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

import config
from src.carousel_plan import CoverAsset, CoverMode

logger = logging.getLogger(__name__)


class CoverVariant(str, Enum):
    """Current cover treatment plus a stable seam for future visual variants."""

    EDITORIAL = "editorial"
    EDITORIAL_PANEL = "editorial_panel"


COVER_WIDTH = 1080
COVER_HEIGHT = 1350
FONT_DIRECTORY = Path(__file__).resolve().parents[1] / "assets" / "fonts"


def _load_font(size: int, *, serif: bool = False) -> ImageFont.FreeTypeFont:
    # Bundled fonts keep production runners and local previews visually consistent.
    relative = ("source-serif/SourceSerif4-Regular.otf" if serif
                else "source-sans/SourceSans3-Regular.otf")
    return ImageFont.truetype(str(FONT_DIRECTORY / relative), size)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = " ".join(text.split()).split(" ")
    lines: list[str] = []
    current = ""
    for word in words:
        if draw.textlength(word, font=font) > max_width:
            if current:
                lines.append(current)
                current = ""
            for character in word:
                if current and draw.textlength(current + character, font=font) > max_width:
                    lines.append(current)
                    current = ""
                current += character
            continue
        proposed = word if not current else f"{current} {word}"
        if current and draw.textbbox((0, 0), proposed, font=font)[2] > max_width:
            lines.append(current)
            current = word
        else:
            current = proposed
    if current:
        lines.append(current)
    return lines


def _fit_cover_copy(draw, text: str, *, size: int, minimum_size: int,
                    max_width: int, max_height: int, serif: bool = False):
    """Fit complete copy in a bounded block instead of silently cutting lines."""
    for point_size in range(size, minimum_size - 1, -2):
        font = _load_font(point_size, serif=serif)
        lines = _wrap_text(draw, text, font, max_width)
        line_height = round(point_size * 1.2)
        if len(lines) * line_height <= max_height:
            return font, lines, line_height
    raise ValueError("Editorial cover copy exceeds the readable layout capacity")


def _cover_background(source: Image.Image, mode: CoverMode) -> Image.Image:
    source = ImageOps.exif_transpose(source).convert("RGB")
    if mode == CoverMode.DETAIL_CROP:
        return ImageOps.fit(
            source,
            (COVER_WIDTH, COVER_HEIGHT),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )

    blurred_fill = ImageOps.fit(
        source,
        (COVER_WIDTH, COVER_HEIGHT),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    ).filter(ImageFilter.GaussianBlur(radius=24))
    contained = ImageOps.contain(source, (COVER_WIDTH, COVER_HEIGHT), Image.Resampling.LANCZOS)
    paste_x = (COVER_WIDTH - contained.width) // 2
    paste_y = (COVER_HEIGHT - contained.height) // 2
    blurred_fill.paste(contained, (paste_x, paste_y))
    return blurred_fill


def create_carousel_editorial_cover(
    *,
    cover: CoverAsset,
    editorial_title: str,
    editorial_subtitle: str,
    micro_facts: Sequence[str] = (),
    output_path: str | None = None,
    cover_variant: str = "editorial",
) -> str:
    """Render a dedicated 1080x1350 editorial opener without artwork identity text."""
    variant = CoverVariant(cover_variant)
    output_path = output_path or os.path.join(config.DATA_DIR, "carousel_cover.jpg")
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    with Image.open(cover.local_image_path) as source:
        canvas = _cover_background(source, cover.mode)

    margin = 84
    text_width = COVER_WIDTH - margin * 2
    layout_draw = ImageDraw.Draw(canvas)
    title = _fit_cover_copy(
        layout_draw, editorial_title, size=100, minimum_size=60,
        max_width=text_width, max_height=360, serif=True,
    )
    subtitle = _fit_cover_copy(
        layout_draw, editorial_subtitle, size=32, minimum_size=26,
        max_width=text_width, max_height=116,
    )
    facts_text = "  ·  ".join(" ".join(str(fact).split()) for fact in micro_facts[:3] if str(fact).strip())
    facts = _fit_cover_copy(
        layout_draw, facts_text, size=26, minimum_size=22,
        max_width=text_width, max_height=64,
    )
    blocks = [block for block in (title, subtitle, facts) if block[1]]
    block_height = sum(len(lines) * line_height for _, lines, line_height in blocks)
    block_height += max(0, len(blocks) - 1) * 24
    title_y = COVER_HEIGHT - 96 - block_height

    # Fade only behind the bottom copy; leave the central artwork untouched.
    # A separate shallow header fade keeps the small brand legible on light art.
    gradient_start = max(400, title_y - 180)
    overlay = Image.new("RGBA", (COVER_WIDTH, COVER_HEIGHT), (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay)
    for y in range(COVER_HEIGHT):
        bottom = max(0.0, (y - gradient_start) / (COVER_HEIGHT - 1 - gradient_start))
        header = max(0.0, 1 - y / 190)
        bottom_alpha = (232 if y >= title_y - 36 else 0) if variant is CoverVariant.EDITORIAL_PANEL else 220 * bottom ** 0.8
        alpha = round(max(bottom_alpha, 80 * header ** 2))
        overlay_draw.line((0, y, COVER_WIDTH, y), fill=(0, 0, 0, alpha))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(canvas)

    paper = (246, 241, 232)
    brand_luminance = ImageStat.Stat(ImageOps.grayscale(canvas.crop((margin, 74, margin + 160, 104)))).mean[0]
    brand_color = (38, 36, 32) if brand_luminance > 145 else paper
    draw.text((margin, 74), "ARTFOLIO", font=_load_font(25), fill=brand_color, anchor="lt")
    draw.line((margin, 120, margin + 48, 120), fill=brand_color, width=1)

    for font, lines, line_height in blocks:
        for line in lines:
            draw.text((margin, title_y), line, font=font, fill=paper, anchor="lt")
            title_y += line_height
        title_y += 24

    canvas.convert("RGB").save(output_path, "JPEG", quality=95, optimize=True)
    logger.info(
        "editorial_cover_rendered path=%s dimensions=%sx%s mode=%s",
        output_path,
        COVER_WIDTH,
        COVER_HEIGHT,
        cover.mode.value,
    )
    return output_path
