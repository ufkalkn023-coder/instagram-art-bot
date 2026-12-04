"""Measured 4:5 mobile typography, cover templates, and uncropped layout for editorial carousels."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT, MARGIN = 1080, 1350, 64
PAPER = (246, 241, 232)
INK = (38, 36, 32)
COVER_FIELD = (37, 33, 29)
ARTWORK_SCALES = ((64, 42, 36), (60, 40, 34), (56, 38, 32))
COVER_SCALE = (96, 42, 34)
COVER_MIN_SCALE = (76, 38, 32)

Box = tuple[int, int, int, int]
RGB = tuple[int, int, int]
PaletteMode = Literal["light", "dark"]
CoverTemplate = Literal["hero_triptych", "single_editorial", "split_duo"]

FONT_DIRECTORY = Path(__file__).resolve().parents[1] / "assets/fonts"


@dataclass(frozen=True)
class Palette:
    background: RGB
    ink: RGB
    muted: RGB
    accent: RGB


PALETTES: dict[PaletteMode, Palette] = {
    "light": Palette(
        background=PAPER,
        ink=INK,
        muted=(108, 102, 94),
        accent=(206, 198, 186),
    ),
    "dark": Palette(
        background=(28, 25, 22),
        ink=(244, 239, 230),
        muted=(172, 164, 152),
        accent=(74, 68, 60),
    ),
}

VALID_COVER_TEMPLATES: tuple[CoverTemplate, ...] = (
    "hero_triptych",
    "single_editorial",
    "split_duo",
)


@lru_cache(maxsize=128)
def load_font(size: int, *, serif: bool = False) -> ImageFont.FreeTypeFont:
    relative = "source-serif/SourceSerif4-Regular.otf" if serif else "source-sans/SourceSans3-Regular.otf"
    return ImageFont.truetype(str(FONT_DIRECTORY / relative), size)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    words = cleaned.split(" ")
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


def fit_copy(
    draw: ImageDraw.ImageDraw,
    text: str,
    *,
    size: int,
    minimum_size: int,
    max_width: int,
    max_height: int,
    serif: bool = False,
):
    """Fit wrapped text cleanly inside max_width x max_height without clipping."""
    for point_size in range(size, minimum_size - 1, -2):
        font = load_font(point_size, serif=serif)
        lines = wrap_text(draw, text, font, max_width)
        line_height = round(point_size * 1.2)
        if len(lines) * line_height <= max_height:
            return font, lines, line_height
    raise ValueError("Editorial copy exceeds the readable layout capacity")


@dataclass(frozen=True)
class TextBlock:
    box: Box
    lines: tuple[str, ...]
    font: ImageFont.FreeTypeFont
    line_height: int


@dataclass(frozen=True)
class ArtworkPageLayout:
    artwork_box: Box
    text: tuple[TextBlock, ...]
    mode: str


@dataclass(frozen=True)
class CoverPageLayout:
    preview_boxes: tuple[Box, ...]
    text: tuple[TextBlock, ...]


def contain_box(size: tuple[int, int], bounds: Box) -> Box:
    width, height = size
    x, y, right, bottom = bounds
    if min(width, height, right - x, bottom - y) <= 0:
        raise ValueError("Artwork and layout dimensions must be positive")
    scale = min((right - x) / width, (bottom - y) / height)
    w = min(right - x, max(1, round(width * scale)))
    h = min(bottom - y, max(1, round(height * scale)))
    x += (right - x - w) // 2
    y += (bottom - y - h) // 2
    return x, y, x + w, y + h


def _text_stack(copy: tuple[str, ...], width: int, sizes: tuple[int, ...]) -> tuple[TextBlock, ...]:
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    blocks, y = [], 0
    for index, (text, size) in enumerate(zip(copy, sizes)):
        font = load_font(size, serif=index == 0)
        lines = tuple(wrap_text(draw, text, font, width))
        line_height = round(size * (1.18 if index == 0 else 1.24))
        height = len(lines) * line_height
        if height:
            blocks.append(TextBlock((0, y, width, y + height), lines, font, line_height))
            y += height + (20 if index == 0 else 24)
    return tuple(blocks)


def _move(blocks: tuple[TextBlock, ...], x: int, y: int) -> tuple[TextBlock, ...]:
    return tuple(
        TextBlock(
            (x + b.box[0], y + b.box[1], x + b.box[2], y + b.box[3]),
            b.lines,
            b.font,
            b.line_height,
        )
        for b in blocks
    )


def _area(box: Box) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])


def _clean_viewer_text(text: str) -> str:
    """Normalize viewer-facing text and guarantee zero em-dashes."""
    normalized = text.replace("—", "-").replace("\u2014", "-")
    return " ".join(normalized.split())


def _format_short_credit(artwork: dict) -> str:
    artist = _clean_viewer_text(str(artwork.get("artist") or ""))
    year = _clean_viewer_text(str(artwork.get("year") or ""))
    if artist and year:
        return f"{artist}, {year}"
    return artist or year


def _get_palette(palette: PaletteMode) -> Palette:
    if palette not in PALETTES:
        raise ValueError(f"Unsupported palette mode: {palette!r}")
    return PALETTES[palette]


def _is_bright_scanner_margin(line_px: np.ndarray) -> bool:
    chroma = line_px.max(axis=1) - line_px.min(axis=1)
    lum = line_px.mean(axis=1)
    return (
        float(chroma.mean()) < 6.0
        and float(np.percentile(chroma, 90)) < 12.0
        and float(lum.mean()) > 234.0
        and float(lum.std()) < 9.0
    )


def _is_calibration_strip_line(line_px: np.ndarray, *, interior_is_color: bool) -> bool:
    chroma = line_px.max(axis=1) - line_px.min(axis=1)
    if float(chroma.mean()) >= 7.0 or float(np.percentile(chroma, 90)) >= 14.0:
        return False
    lum = line_px.mean(axis=1)
    lum_std = float(lum.std())
    lum_span = float(np.percentile(lum, 95) - np.percentile(lum, 5))
    if lum_std <= 22.0 and lum_span <= 70.0:
        return False
    if interior_is_color:
        return True
    # For monochrome artworks, require step-wedge flatness along the strip axis.
    diffs = np.abs(np.diff(lum))
    return float(np.mean(diffs <= 2.5)) > 0.72


def _scan_edge_trim(lines: list[np.ndarray], *, max_trim: int, interior_is_color: bool) -> int:
    """Count outer edge lines belonging to bright scanner margins or grayscale calibration bars."""
    limit = min(max_trim, len(lines))
    idx = 0
    while idx < limit:
        line = lines[idx]
        if _is_bright_scanner_margin(line) or _is_calibration_strip_line(
            line, interior_is_color=interior_is_color
        ):
            idx += 1
            continue
        # Allow a narrow neutral separator (<=4px) immediately preceding a calibration bar (>=6px).
        if idx + 10 <= limit:
            cal_start = None
            for offset in range(1, 5):
                if _is_calibration_strip_line(lines[idx + offset], interior_is_color=interior_is_color):
                    cal_start = idx + offset
                    break
            if cal_start is not None:
                run = 0
                while cal_start + run < limit and _is_calibration_strip_line(
                    lines[cal_start + run], interior_is_color=interior_is_color
                ):
                    run += 1
                if run >= 6:
                    idx = cal_start + run
                    continue
        break
    return idx


def trim_scanner_borders(image: Image.Image) -> Image.Image:
    """Strip grayscale calibration bars and bright digital scanner borders while preserving real museum frames."""
    rgb = image.convert("RGB")
    w, h = rgb.size
    if min(w, h) < 120:
        return rgb

    arr = np.asarray(rgb, dtype=np.float32)
    interior = arr[h // 5 : (4 * h) // 5, w // 5 : (4 * w) // 5]
    interior_chroma = float((interior.max(axis=2) - interior.min(axis=2)).mean())
    interior_is_color = interior_chroma >= 12.0

    max_x = max(0, min(int(w * 0.16), w // 5))
    max_y = max(0, min(int(h * 0.16), h // 5))

    left_lines = [arr[:, x, :] for x in range(max_x)]
    right_lines = [arr[:, w - 1 - x, :] for x in range(max_x)]
    top_lines = [arr[y, :, :] for y in range(max_y)]
    bottom_lines = [arr[h - 1 - y, :, :] for y in range(max_y)]

    left = _scan_edge_trim(left_lines, max_trim=max_x, interior_is_color=interior_is_color)
    right = w - _scan_edge_trim(right_lines, max_trim=max_x, interior_is_color=interior_is_color)
    top = _scan_edge_trim(top_lines, max_trim=max_y, interior_is_color=interior_is_color)
    bottom = h - _scan_edge_trim(bottom_lines, max_trim=max_y, interior_is_color=interior_is_color)

    if right - left < int(w * 0.6) or bottom - top < int(h * 0.6):
        return rgb
    if (left, top, right, bottom) == (0, 0, w, h):
        return rgb
    return rgb.crop((left, top, right, bottom))


def _resolve_artwork_image(artwork: dict) -> Image.Image:
    raw = artwork.get("image")
    if isinstance(raw, Image.Image):
        return trim_scanner_borders(raw)
    path_candidate = raw if isinstance(raw, (str, Path)) else (artwork.get("image_path") or artwork.get("path"))
    if path_candidate:
        with Image.open(path_candidate) as opened:
            return trim_scanner_borders(opened.convert("RGB"))
    raise ValueError("Artwork dictionary must include an 'image' (PIL.Image) or 'image_path'")


def _paste_contained(canvas: Image.Image, image: Image.Image, bounds: Box) -> Box:
    box = contain_box(image.size, bounds)
    resized = image.resize((box[2] - box[0], box[3] - box[1]), Image.Resampling.LANCZOS)
    canvas.paste(resized, (box[0], box[1]))
    return box


def draw_blocks(canvas: Image.Image, blocks: tuple[TextBlock, ...], *, fill: RGB) -> None:
    draw = ImageDraw.Draw(canvas)
    for block in blocks:
        for index, line in enumerate(block.lines):
            draw.text(
                (block.box[0], block.box[1] + index * block.line_height),
                line,
                font=block.font,
                fill=fill,
                anchor="lt",
            )


def _draw_centered_lines(
    draw: ImageDraw.ImageDraw,
    lines: Sequence[str],
    *,
    font: ImageFont.FreeTypeFont,
    line_height: int,
    center_x: int,
    top_y: int,
    fill: RGB,
) -> None:
    for index, line in enumerate(lines):
        draw.text((center_x, top_y + index * line_height), line, font=font, fill=fill, anchor="mt")


def render_cover_slide(
    artworks: Sequence[dict],
    headline: str,
    *,
    template: CoverTemplate,
    palette: PaletteMode,
    handle: str = "@artfolio.db",
) -> Image.Image:
    """Render an exact 4:5 (1080x1350) editorial cover slide with uncropped artworks and cover-only signature."""
    if template not in VALID_COVER_TEMPLATES:
        raise ValueError(f"Unsupported cover template: {template!r}")
    pal = _get_palette(palette)
    clean_headline = _clean_viewer_text(headline)
    clean_handle = _clean_viewer_text(handle)
    if not artworks:
        raise ValueError("Cover slide requires at least one artwork")
    if not clean_headline:
        raise ValueError("Cover slide requires a non-empty headline")

    canvas = Image.new("RGB", (WIDTH, HEIGHT), pal.background)
    draw = ImageDraw.Draw(canvas)
    handle_font = load_font(24, serif=False)
    usable_width = WIDTH - 2 * MARGIN

    if template == "hero_triptych":
        images = [_resolve_artwork_image(item) for item in artworks[:3]]
        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=76, minimum_size=42, max_width=usable_width, max_height=250, serif=True
        )
        text_height = len(h_lines) * h_lh
        text_y = HEIGHT - MARGIN - text_height

        if clean_handle:
            draw.text((MARGIN, 42), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        top, bottom = 104, text_y - 40
        bounds = (MARGIN, top, WIDTH - MARGIN, bottom)
        if len(images) == 1:
            _paste_contained(canvas, images[0], bounds)
        else:
            gap = 20
            hero_width = round((usable_width - gap) * 0.62)
            right_x = MARGIN + hero_width + gap
            right_slots = len(images) - 1
            row_height = (bottom - top - gap * (right_slots - 1)) // right_slots
            hero_boxes = [contain_box(images[0].size, (MARGIN, top, MARGIN + hero_width, bottom))]
            for idx, img in enumerate(images[1:]):
                slot_y = top + idx * (row_height + gap)
                hero_boxes.append(contain_box(img.size, (right_x, slot_y, WIDTH - MARGIN, slot_y + row_height)))

            col_width = (usable_width - gap * (len(images) - 1)) // len(images)
            row_boxes = tuple(
                contain_box(
                    img.size,
                    (MARGIN + idx * (col_width + gap), top, MARGIN + idx * (col_width + gap) + col_width, bottom),
                )
                for idx, img in enumerate(images)
            )
            chosen_boxes = max(
                (tuple(hero_boxes), row_boxes),
                key=lambda candidate: (min(map(_area, candidate)), sum(map(_area, candidate))),
            )
            for img, box in zip(images, chosen_boxes):
                resized = img.resize((box[2] - box[0], box[3] - box[1]), Image.Resampling.LANCZOS)
                canvas.paste(resized, (box[0], box[1]))

        for idx, line in enumerate(h_lines):
            draw.text((MARGIN, text_y + idx * h_lh), line, font=h_font, fill=pal.ink, anchor="lt")

    elif template == "single_editorial":
        hero = _resolve_artwork_image(artworks[0])
        is_dark = palette == "dark"
        # Full-canvas stage with uncropped contain geometry so no artwork edge is ever cropped.
        _paste_contained(canvas, hero, (MARGIN // 2, 92, WIDTH - MARGIN // 2, HEIGHT - 280))

        # Soft editorial gradient scrim at the bottom third for magazine cover legibility.
        scrim_top = HEIGHT - 540
        scrim_rgba = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        scrim_draw = ImageDraw.Draw(scrim_rgba)
        base_rgb = (22, 19, 16) if is_dark else pal.background
        max_alpha = 235 if is_dark else 242
        span = max(1, HEIGHT - scrim_top)
        for y in range(scrim_top, HEIGHT):
            t = (y - scrim_top) / span
            alpha = round(max_alpha * (t ** 1.45))
            scrim_draw.line((0, y, WIDTH, y), fill=(*base_rgb, alpha))
        canvas = Image.alpha_composite(canvas.convert("RGBA"), scrim_rgba).convert("RGB")
        draw = ImageDraw.Draw(canvas)

        if clean_handle:
            draw.text((MARGIN, 38), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        gold_accent = (197, 155, 86) if is_dark else (168, 128, 62)
        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=82, minimum_size=44, max_width=usable_width - 32, max_height=280, serif=True
        )
        museums = {
            _clean_viewer_text(str(item.get("museum") or "")).strip()
            for item in artworks
            if _clean_viewer_text(str(item.get("museum") or "")).strip()
        }
        work_word = "WORK" if len(artworks) == 1 else "WORKS"
        if museums:
            mus_word = "MUSEUM" if len(museums) == 1 else "MUSEUMS"
            subline = f"{len(artworks)} {work_word} ACROSS {len(museums)} {mus_word}"
        else:
            subline = f"{len(artworks)} CURATED {work_word}"
        sub_font = load_font(22, serif=False)

        sub_y = HEIGHT - MARGIN - 28
        rule_y = sub_y - 26
        text_height = len(h_lines) * h_lh
        text_y = rule_y - 26 - text_height

        _draw_centered_lines(
            draw,
            h_lines,
            font=h_font,
            line_height=h_lh,
            center_x=WIDTH // 2,
            top_y=text_y,
            fill=pal.ink,
        )
        draw.line((WIDTH // 2 - 72, rule_y, WIDTH // 2 + 72, rule_y), fill=gold_accent, width=3)
        draw.text((WIDTH // 2, sub_y), subline, font=sub_font, fill=pal.muted, anchor="mt")

    else:  # split_duo
        images = [_resolve_artwork_image(item) for item in artworks[:2]]
        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=70, minimum_size=40, max_width=usable_width, max_height=220, serif=True
        )
        head_top = 56
        for idx, line in enumerate(h_lines):
            draw.text((MARGIN, head_top + idx * h_lh), line, font=h_font, fill=pal.ink, anchor="lt")

        rule_y = head_top + len(h_lines) * h_lh + 22
        draw.line((MARGIN, rule_y, WIDTH - MARGIN, rule_y), fill=pal.accent, width=2)

        stage_top = rule_y + 32
        stage_bottom = HEIGHT - MARGIN - 44
        if len(images) == 1:
            _paste_contained(canvas, images[0], (MARGIN, stage_top, WIDTH - MARGIN, stage_bottom))
        else:
            gap = 28
            col_w = (usable_width - gap) // 2
            stagger = 48
            left_bounds = (MARGIN, stage_top, MARGIN + col_w, stage_bottom - stagger)
            right_bounds = (MARGIN + col_w + gap, stage_top + stagger, WIDTH - MARGIN, stage_bottom)
            _paste_contained(canvas, images[0], left_bounds)
            _paste_contained(canvas, images[1], right_bounds)

        if clean_handle:
            draw.text((WIDTH - MARGIN, HEIGHT - 42), clean_handle, font=handle_font, fill=pal.muted, anchor="rb")

    return canvas


def render_artwork_slide(
    artwork: dict,
    image: Image.Image,
    *,
    palette: PaletteMode,
) -> Image.Image:
    """Render an exact 4:5 (1080x1350) inner artwork slide with uncropped artwork, title, and short credit only."""
    pal = _get_palette(palette)
    cleaned_image = trim_scanner_borders(image)

    title = _clean_viewer_text(str(artwork.get("title") or ""))
    credit = _format_short_credit(artwork)
    if not title and not credit:
        raise ValueError("Inner artwork slide requires at least a title or short credit")

    canvas = Image.new("RGB", (WIDTH, HEIGHT), pal.background)
    draw = ImageDraw.Draw(canvas)
    usable_width = WIDTH - 2 * MARGIN

    title_font = load_font(44, serif=True)
    title_lines: list[str] = []
    title_lh = round(44 * 1.18)
    if title:
        title_font, title_lines, title_lh = fit_copy(
            draw, title, size=48, minimum_size=30, max_width=usable_width, max_height=160, serif=True
        )

    credit_font = load_font(28, serif=False)
    credit_lines: list[str] = []
    credit_lh = round(28 * 1.24)
    if credit:
        credit_font, credit_lines, credit_lh = fit_copy(
            draw, credit, size=28, minimum_size=22, max_width=usable_width, max_height=80, serif=False
        )

    title_height = len(title_lines) * title_lh
    credit_height = len(credit_lines) * credit_lh
    gap_between_text = 12 if (title_lines and credit_lines) else 0
    caption_height = title_height + gap_between_text + credit_height
    art_to_caption_gap = 36

    available_art_height = HEIGHT - 2 * MARGIN - caption_height - art_to_caption_gap
    art_box = contain_box(cleaned_image.size, (MARGIN, 0, WIDTH - MARGIN, available_art_height))
    art_w = art_box[2] - art_box[0]
    art_h = art_box[3] - art_box[1]

    total_height = art_h + art_to_caption_gap + caption_height
    top_y = (HEIGHT - total_height) // 2
    art_x = (WIDTH - art_w) // 2

    resized = cleaned_image.resize((art_w, art_h), Image.Resampling.LANCZOS)
    canvas.paste(resized, (art_x, top_y))

    cursor_y = top_y + art_h + art_to_caption_gap
    for idx, line in enumerate(title_lines):
        draw.text((MARGIN, cursor_y + idx * title_lh), line, font=title_font, fill=pal.ink, anchor="lt")
    if title_lines:
        cursor_y += title_height + gap_between_text
    for idx, line in enumerate(credit_lines):
        draw.text((MARGIN, cursor_y + idx * credit_lh), line, font=credit_font, fill=pal.muted, anchor="lt")

    return canvas


def _readable_sidebar(blocks: tuple[TextBlock, ...]) -> bool:
    """Reject a heading turned into a narrow vertical list, without a word cap."""
    heading = blocks[0]
    if heading.box[2] - heading.box[0] < 360 or len(heading.lines) > 3:
        return False
    return len(heading.lines) < 3 or sum(len(line.split()) == 1 for line in heading.lines) <= 1


def plan_artwork_page(width: int, height: int, *, title: str, body: str, credit: str) -> ArtworkPageLayout:
    """Choose the largest full-artwork presentation with readable, complete text."""
    if (
        any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in (width, height))
        or not all(isinstance(text, str) and text.strip() for text in (title, body, credit))
    ):
        raise ValueError("Editorial pages require an artwork and complete source copy")
    copy = (title, body, credit)
    usable_width, usable_height = WIDTH - 2 * MARGIN, HEIGHT - 2 * MARGIN
    candidates = []
    for sizes in ARTWORK_SCALES:
        blocks = _text_stack(copy, usable_width, sizes)
        text_height = blocks[-1].box[3]
        available_height = usable_height - text_height - 36
        if available_height >= 260:
            image = contain_box((width, height), (MARGIN, 0, WIDTH - MARGIN, available_height))
            actual_height = image[3] - image[1]
            top = (HEIGHT - actual_height - text_height - 36) // 2
            image = (image[0], top, image[2], top + actual_height)
            candidates.append(ArtworkPageLayout(image, _move(blocks, MARGIN, image[3] + 36), "stacked"))
    if width / height < 0.85:
        for image_width in (556, 520, 480):
            text_x = MARGIN + image_width + 36
            blocks = _text_stack(copy, WIDTH - MARGIN - text_x, ARTWORK_SCALES[-1])
            text_height = blocks[-1].box[3]
            if text_height <= usable_height and _readable_sidebar(blocks):
                image = contain_box((width, height), (MARGIN, MARGIN, MARGIN + image_width, HEIGHT - MARGIN))
                candidates.append(ArtworkPageLayout(image, _move(blocks, text_x, (HEIGHT - text_height) // 2), "beside"))
        heading = _text_stack((title,), usable_width, (56,))
        content_top = MARGIN + heading[0].box[3] + 36
        available = HEIGHT - MARGIN - content_top
        if available >= 260:
            for image_width in (556, 520, 480):
                text_x = MARGIN + image_width + 36
                annotations = _text_stack(("", body, credit), WIDTH - MARGIN - text_x, ARTWORK_SCALES[-1])
                text_height = annotations[-1].box[3]
                if text_height <= available:
                    image = contain_box(
                        (width, height),
                        (MARGIN, content_top, MARGIN + image_width, HEIGHT - MARGIN),
                    )
                    text = (
                        *_move(heading, MARGIN, MARGIN),
                        *_move(annotations, text_x, content_top + (available - text_height) // 2),
                    )
                    candidates.append(ArtworkPageLayout(image, text, "headline_above"))
    if not candidates:
        raise ValueError(
            "Editorial copy exceeds mobile-readable layout capacity; shorten editorial copy without altering source credits"
        )
    return max(candidates, key=lambda layout: _area(layout.artwork_box))


def plan_cover_page(sizes: list[tuple[int, int]], *, title: str, subtitle: str, facts: str) -> CoverPageLayout:
    if not 1 <= len(sizes) <= 3:
        raise ValueError("Cover requires one to three selected artwork previews")
    if (
        not isinstance(title, str)
        or not title.strip()
        or not all(isinstance(text, str) for text in (subtitle, facts))
        or any(
            not isinstance(size, (tuple, list))
            or len(size) != 2
            or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in size)
            for size in sizes
        )
    ):
        raise ValueError("Cover requires valid source dimensions and readable theme copy")
    blocks = _text_stack((title, subtitle, facts), WIDTH - 2 * MARGIN, COVER_SCALE)
    text_height = blocks[-1].box[3]
    text_y = HEIGHT - MARGIN - text_height
    top, bottom = 142, text_y - 40
    if bottom - top < 240:
        blocks = _text_stack((title, subtitle, facts), WIDTH - 2 * MARGIN, COVER_MIN_SCALE)
        text_height = blocks[-1].box[3]
        text_y = HEIGHT - MARGIN - text_height
        bottom = text_y - 40
    if bottom - top < 200:
        raise ValueError("Cover copy exceeds mobile-readable layout capacity")
    bounds = (MARGIN, top, WIDTH - MARGIN, bottom)
    if len(sizes) == 1:
        boxes: tuple[Box, ...] = (contain_box(sizes[0], bounds),)
    else:
        gap = 24
        hero_width = round((WIDTH - 2 * MARGIN - gap) * 0.62)
        right_x = MARGIN + hero_width + gap
        hero_list = [contain_box(sizes[0], (MARGIN, top, MARGIN + hero_width, bottom))]
        row_height = (bottom - top - gap * (len(sizes) - 2)) // (len(sizes) - 1)
        for index, size in enumerate(sizes[1:]):
            y = top + index * (row_height + gap)
            hero_list.append(contain_box(size, (right_x, y, WIDTH - MARGIN, y + row_height)))
        cell_width = (WIDTH - 2 * MARGIN - gap * (len(sizes) - 1)) // len(sizes)
        row = tuple(
            contain_box(
                size,
                (
                    MARGIN + index * (cell_width + gap),
                    top,
                    MARGIN + index * (cell_width + gap) + cell_width,
                    bottom,
                ),
            )
            for index, size in enumerate(sizes)
        )
        boxes = max(
            (tuple(hero_list), row),
            key=lambda candidate: (min(map(_area, candidate)), sum(map(_area, candidate))),
        )
    return CoverPageLayout(boxes, _move(blocks, MARGIN, text_y))
