"""Measured 4:5 mobile typography, Visual Design V2 cover families, palettes, and uncropped layouts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.artwork_metadata import display_artist_name
from src.artwork_metadata import display_title as plaque_title

WIDTH, HEIGHT, MARGIN = 1080, 1350, 64
PAPER = (246, 241, 232)
INK = (38, 36, 32)
COVER_FIELD = (37, 33, 29)
ARTWORK_SCALES = ((64, 42, 36), (60, 40, 34), (56, 38, 32))
COVER_SCALE = (96, 42, 34)
COVER_MIN_SCALE = (76, 38, 32)

# Intersection of Instagram's 3:4 profile grid crop and 1:1 square center-crop with comfortable margins.
PROFILE_GRID_SAFE_BOX: tuple[int, int, int, int] = (MARGIN, 150, WIDTH - MARGIN, HEIGHT - 150)

Box = tuple[int, int, int, int]
RGB = tuple[int, int, int]

PaletteV2Name = Literal[
    "warm_ivory",
    "gallery_white",
    "charcoal",
    "ink_black",
    "deep_burgundy",
    "midnight_blue",
    "muted_olive",
    "cool_stone",
    "soft_sand",
]
PaletteMode = Literal[
    "light",
    "dark",
    "warm_ivory",
    "gallery_white",
    "charcoal",
    "ink_black",
    "deep_burgundy",
    "midnight_blue",
    "muted_olive",
    "cool_stone",
    "soft_sand",
]

CoverFamilyV2 = Literal[
    "full_bleed",
    "editorial_split",
    "diptych",
    "curated_collage",
    "typography_first",
    "horizontal_cover",
    "artist_feature",
    "timeline_cover",
    "question_cover",
    "minimal_gallery",
]
CoverTemplate = Literal[
    "hero_triptych",
    "single_editorial",
    "split_duo",
    "full_bleed",
    "editorial_split",
    "diptych",
    "curated_collage",
    "typography_first",
    "horizontal_cover",
    "artist_feature",
    "timeline_cover",
    "question_cover",
    "minimal_gallery",
    "hopper_editorial",
    "classic_dark",
    "warm_editorial",
    "bold_accent",
]

SlideStyle = Literal[
    "auto",
    "full_work",
    "editorial_context",
    "chronological",
    "detail_callout",
    "diptych_compare",
    "hopper_gallery",
    "artfolio_gallery",
]

FONT_DIRECTORY = Path(__file__).resolve().parents[1] / "assets/fonts"

_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")


@dataclass(frozen=True)
class Palette:
    background: RGB
    ink: RGB
    muted: RGB
    accent: RGB


PALETTES_V2: dict[PaletteV2Name, Palette] = {
    "warm_ivory": Palette(
        background=PAPER,
        ink=INK,
        muted=(108, 102, 94),
        accent=(206, 198, 186),
    ),
    "gallery_white": Palette(
        background=(250, 250, 248),
        ink=(24, 24, 24),
        muted=(96, 96, 94),
        accent=(214, 212, 206),
    ),
    "charcoal": Palette(
        background=(28, 25, 22),
        ink=(244, 239, 230),
        muted=(172, 164, 152),
        accent=(74, 68, 60),
    ),
    "ink_black": Palette(
        background=(14, 14, 16),
        ink=(245, 243, 238),
        muted=(168, 166, 160),
        accent=(64, 64, 70),
    ),
    "deep_burgundy": Palette(
        background=(58, 22, 28),
        ink=(248, 241, 234),
        muted=(206, 182, 178),
        accent=(142, 86, 92),
    ),
    "midnight_blue": Palette(
        background=(20, 31, 48),
        ink=(242, 245, 248),
        muted=(172, 184, 200),
        accent=(86, 108, 138),
    ),
    "muted_olive": Palette(
        background=(44, 52, 40),
        ink=(244, 243, 235),
        muted=(186, 190, 174),
        accent=(114, 124, 102),
    ),
    "cool_stone": Palette(
        background=(228, 230, 232),
        ink=(26, 30, 36),
        muted=(88, 94, 102),
        accent=(176, 182, 190),
    ),
    "soft_sand": Palette(
        background=(236, 226, 210),
        ink=(40, 33, 26),
        muted=(104, 92, 78),
        accent=(188, 172, 148),
    ),
}

PALETTES: dict[PaletteMode, Palette] = {
    "light": PALETTES_V2["warm_ivory"],
    "dark": PALETTES_V2["charcoal"],
    **PALETTES_V2,
}

ARTFOLIO_COVER_PALETTES = {
    "classic_dark": ("charcoal", "midnight_blue"),
    "warm_editorial": ("warm_ivory", "soft_sand"),
    "bold_accent": ("deep_burgundy", "muted_olive"),
}

COVER_FAMILIES_V2: tuple[CoverFamilyV2, ...] = (
    "full_bleed",
    "editorial_split",
    "diptych",
    "curated_collage",
    "typography_first",
    "horizontal_cover",
    "artist_feature",
    "timeline_cover",
    "question_cover",
    "minimal_gallery",
)

LEGACY_COVER_TEMPLATES: tuple[CoverTemplate, ...] = (
    "hero_triptych",
    "single_editorial",
    "split_duo",
)

VALID_COVER_TEMPLATES: tuple[CoverTemplate, ...] = (
    *LEGACY_COVER_TEMPLATES,
    *COVER_FAMILIES_V2,
    "hopper_editorial",
    *ARTFOLIO_COVER_PALETTES,
)

VALID_SLIDE_STYLES: tuple[SlideStyle, ...] = (
    "auto",
    "full_work",
    "editorial_context",
    "chronological",
    "detail_callout",
    "diptych_compare",
    "hopper_gallery",
    "artfolio_gallery",
)

MULTI_WORK_COVERS: frozenset[str] = frozenset({"hero_triptych", "split_duo", "diptych", "curated_collage"})


def _relative_luminance(rgb: RGB) -> float:
    def _channel(value: int) -> float:
        s = max(0.0, min(1.0, value / 255.0))
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(rgb1: RGB, rgb2: RGB) -> float:
    """Compute WCAG 2.1 contrast ratio between two RGB colors."""
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def is_dark_palette(palette: str) -> bool:
    """Return True if the named palette has a dark background."""
    pal = _get_palette(palette)  # type: ignore[arg-type]
    return _relative_luminance(pal.background) < 0.25


@dataclass(frozen=True)
class SafeZoneReport:
    is_valid: bool
    safe_box: Box
    violations: tuple[str, ...]

    def __bool__(self) -> bool:
        return self.is_valid


def validate_cover_safe_zone(
    text_boxes: Sequence[Box],
    *,
    safe_box: Box = PROFILE_GRID_SAFE_BOX,
) -> SafeZoneReport:
    """Verify all key cover typography boxes stay inside Instagram's profile grid safe zone."""
    sx0, sy0, sx1, sy1 = safe_box
    violations: list[str] = []
    for idx, box in enumerate(text_boxes):
        x0, y0, x1, y1 = box
        if x0 < sx0:
            violations.append(f"box[{idx}] left {x0} < safe_left {sx0}")
        if y0 < sy0:
            violations.append(f"box[{idx}] top {y0} < safe_top {sy0}")
        if x1 > sx1:
            violations.append(f"box[{idx}] right {x1} > safe_right {sx1}")
        if y1 > sy1:
            violations.append(f"box[{idx}] bottom {y1} > safe_bottom {sy1}")
    return SafeZoneReport(is_valid=not violations, safe_box=safe_box, violations=tuple(violations))


@lru_cache(maxsize=128)
def load_font(size: int, *, serif: bool = False, italic: bool = False, bold: bool = False) -> ImageFont.FreeTypeFont:
    if serif and italic:
        relative = "dejavu/DejaVuSerif-Italic.ttf"
    elif serif:
        relative = "source-serif/SourceSerif4-Regular.otf"
    elif bold:
        relative = "dejavu/DejaVuSans-Bold.ttf"
    else:
        relative = "source-sans/SourceSans3-Regular.otf"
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
    artist = _clean_viewer_text(display_artist_name(artwork.get("artist") or artwork.get("artist_name") or ""))
    year = _clean_viewer_text(
        str(
            artwork.get("year")
            or artwork.get("date")
            or artwork.get("creation_date")
            or artwork.get("date_text")
            or ""
        )
    )
    if artist and year:
        return f"{artist}, {year}"
    return artist or year


def _get_palette(palette: PaletteMode) -> Palette:
    if palette not in PALETTES:
        raise ValueError(f"Unsupported palette mode: {palette!r}")
    return PALETTES[palette]


def _canonical_palette_name(palette: str) -> str:
    if palette == "light":
        return "warm_ivory"
    if palette == "dark":
        return "charcoal"
    return palette


def _sample_artwork_tone(artworks: Sequence[dict]) -> tuple[float, float, float, float]:
    """Return average (r, g, b, luminance) in 0..255 across available artwork images."""
    samples: list[np.ndarray] = []
    for item in artworks[:3]:
        img: Image.Image | None = None
        raw = item.get("image")
        if isinstance(raw, Image.Image):
            img = raw.convert("RGB")
        else:
            path_candidate = raw if isinstance(raw, (str, Path)) else (item.get("image_path") or item.get("path"))
            if path_candidate and Path(path_candidate).exists():
                with Image.open(path_candidate) as opened:
                    img = opened.convert("RGB")
        if img is not None:
            small = img.resize((48, 48), Image.Resampling.BILINEAR)
            samples.append(np.asarray(small, dtype=np.float32).reshape(-1, 3))
    if not samples:
        return (128.0, 124.0, 118.0, 125.0)
    stacked = np.concatenate(samples, axis=0)
    r, g, b = (float(stacked[:, 0].mean()), float(stacked[:, 1].mean()), float(stacked[:, 2].mean()))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return (r, g, b, lum)


def choose_palette_for_artworks(
    artworks: Sequence[dict],
    *,
    recent_palettes: Sequence[str] = (),
    allowed_palettes: Sequence[str] = tuple(PALETTES_V2),
) -> str:
    """Choose a V2 palette harmonizing with the artworks' dominant tone while avoiding consecutive repeats."""
    r, g, b, lum = _sample_artwork_tone(artworks)
    warmth = r - b
    green_bias = g - max(r, b) * 0.88
    red_bias = r - g

    if lum < 95.0:
        if b - r > 14.0:
            ranked: list[str] = ["midnight_blue", "charcoal", "cool_stone", "ink_black", "warm_ivory"]
        elif red_bias > 18.0:
            ranked = ["deep_burgundy", "charcoal", "warm_ivory", "soft_sand", "ink_black"]
        elif green_bias > 6.0:
            ranked = ["muted_olive", "charcoal", "warm_ivory", "soft_sand", "ink_black"]
        else:
            ranked = ["charcoal", "ink_black", "warm_ivory", "midnight_blue", "cool_stone"]
    elif lum > 170.0:
        if warmth > 14.0:
            ranked = ["soft_sand", "warm_ivory", "charcoal", "gallery_white", "deep_burgundy"]
        elif b - r > 10.0:
            ranked = ["cool_stone", "gallery_white", "midnight_blue", "charcoal", "warm_ivory"]
        else:
            ranked = ["gallery_white", "warm_ivory", "cool_stone", "charcoal", "ink_black"]
    else:
        if green_bias > 8.0:
            ranked = ["muted_olive", "warm_ivory", "soft_sand", "charcoal", "gallery_white"]
        elif b - r > 14.0:
            ranked = ["midnight_blue", "cool_stone", "gallery_white", "charcoal", "warm_ivory"]
        elif red_bias > 20.0 and warmth > 18.0:
            ranked = ["deep_burgundy", "soft_sand", "warm_ivory", "charcoal", "ink_black"]
        elif warmth > 12.0:
            ranked = ["warm_ivory", "soft_sand", "charcoal", "deep_burgundy", "muted_olive"]
        else:
            ranked = ["cool_stone", "warm_ivory", "charcoal", "gallery_white", "midnight_blue"]

    # Append any remaining V2 palettes as fallbacks.
    for name in PALETTES_V2:
        if name not in ranked:
            ranked.append(name)

    recent_canon = [_canonical_palette_name(p) for p in recent_palettes if p]
    last_palette = recent_canon[-1] if recent_canon else None
    recent_window = set(recent_canon[-2:])

    # Encourage light/dark alternation if the last two palettes had the same polarity.
    prefer_dark: bool | None = None
    if len(recent_canon) >= 2:
        last_two_valid = [p for p in recent_canon[-2:] if p in PALETTES]
        if len(last_two_valid) == 2:
            if all(is_dark_palette(p) for p in last_two_valid):
                prefer_dark = False
            elif all(not is_dark_palette(p) for p in last_two_valid):
                prefer_dark = True

    def _score(candidate: str, rank_idx: int) -> tuple[int, int, int, int]:
        is_last = 1 if candidate == last_palette else 0
        in_window = 1 if candidate in recent_window else 0
        polarity_penalty = 0
        if prefer_dark is not None and is_dark_palette(candidate) != prefer_dark:
            polarity_penalty = 1
        return (is_last, polarity_penalty, in_window, rank_idx)

    return min(
        (name for name in ranked if name in allowed_palettes),
        key=lambda name: _score(name, ranked.index(name)),
    )


def _artwork_aspect_ratio(artwork: dict) -> float | None:
    w = artwork.get("width")
    h = artwork.get("height")
    if isinstance(w, (int, float)) and isinstance(h, (int, float)) and w > 0 and h > 0:
        return float(w) / float(h)
    raw = artwork.get("image")
    if isinstance(raw, Image.Image) and raw.height > 0:
        return raw.width / raw.height
    path_candidate = raw if isinstance(raw, (str, Path)) else (artwork.get("image_path") or artwork.get("path"))
    if path_candidate and Path(path_candidate).exists():
        with Image.open(path_candidate) as opened:
            if opened.height > 0:
                return opened.width / opened.height
    return None


def choose_cover_family(
    topic: dict,
    artworks: Sequence[dict],
    *,
    recent_covers: Sequence[str] = (),
) -> str:
    """Select the best V2 cover family based on topic category, artwork geometry, headline, and anti-repetition."""
    category = str(
        topic.get("category")
        or topic.get("family_id")
        or topic.get("family")
        or topic.get("editorial_family")
        or ""
    ).lower()
    fmt = str(topic.get("format") or "").lower()
    headline = _clean_viewer_text(str(topic.get("title") or topic.get("headline") or ""))
    artwork_count = len(artworks)
    hero_aspect = _artwork_aspect_ratio(artworks[0]) if artworks else None

    candidates: list[str] = []

    # 1. Strong geometry signal: wide/panoramic hero artwork
    if hero_aspect is not None and hero_aspect >= 1.55:
        candidates.append("horizontal_cover")

    # 2. Topic & headline signals
    if headline.endswith("?") or fmt in ("e", "visual_question") or "question" in category:
        candidates.extend(["question_cover", "typography_first", "editorial_split"])
    if (
        "year" in category
        or "timeline" in category
        or "evolution" in category
        or fmt in ("c", "chronological_evolution")
        or bool(_YEAR_RE.search(headline))
    ):
        candidates.extend(["timeline_cover", "editorial_split", "minimal_gallery"])
    if "artist" in category or fmt in ("b", "artist_discovery"):
        candidates.extend(["artist_feature", "full_bleed", "minimal_gallery"])
    if "comparison" in category or "versus" in category or fmt in ("d", "comparison"):
        if artwork_count >= 2:
            candidates.extend(["diptych", "editorial_split"])
    if "detail" in category or fmt in ("g", "detail_discovery"):
        candidates.extend(["full_bleed", "minimal_gallery", "editorial_split"])

    # 3. Topic's own recommended covers if present
    for rec in topic.get("recommended_covers") or ():
        if rec in COVER_FAMILIES_V2:
            candidates.append(str(rec))

    # 4. Headline length & artwork count signals
    if len(headline) >= 48:
        candidates.extend(["typography_first", "editorial_split"])
    if artwork_count >= 3:
        candidates.append("curated_collage")
    elif artwork_count == 2:
        candidates.append("diptych")

    # 5. Default editorial order fallback
    candidates.extend(
        [
            "full_bleed",
            "minimal_gallery",
            "editorial_split",
            "typography_first",
            "curated_collage",
            "diptych",
            "artist_feature",
            "timeline_cover",
            "question_cover",
            "horizontal_cover",
        ]
    )

    # Deduplicate while preserving priority order and filtering impossible multi-work covers.
    ordered: list[str] = []
    for name in candidates:
        if name not in COVER_FAMILIES_V2 or name in ordered:
            continue
        if name == "curated_collage" and artwork_count < 3:
            continue
        if name == "diptych" and artwork_count < 2:
            continue
        ordered.append(name)
    if not ordered:
        ordered = list(COVER_FAMILIES_V2)

    recent_list = [str(c) for c in recent_covers if c]
    last_cover = recent_list[-1] if recent_list else None
    recent_window = set(recent_list[-3:])

    def _rank(name: str, idx: int) -> tuple[int, int, int]:
        is_last = 1 if name == last_cover else 0
        in_window = 1 if name in recent_window else 0
        return (is_last, in_window, idx)

    return min(ordered, key=lambda name: _rank(name, ordered.index(name)))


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


def _apply_bottom_scrim(
    canvas: Image.Image,
    *,
    scrim_top: int,
    base_rgb: RGB,
    max_alpha: int = 238,
    power: float = 1.45,
) -> Image.Image:
    scrim_rgba = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    scrim_draw = ImageDraw.Draw(scrim_rgba)
    span = max(1, HEIGHT - scrim_top)
    for y in range(scrim_top, HEIGHT):
        t = (y - scrim_top) / span
        alpha = round(max_alpha * (t**power))
        scrim_draw.line((0, y, WIDTH, y), fill=(*base_rgb, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), scrim_rgba).convert("RGB")


def _default_collection_subline(artworks: Sequence[dict]) -> str:
    museums = {
        _clean_viewer_text(str(item.get("museum") or "")).strip()
        for item in artworks
        if _clean_viewer_text(str(item.get("museum") or "")).strip()
    }
    work_word = "WORK" if len(artworks) == 1 else "WORKS"
    if museums:
        mus_word = "MUSEUM" if len(museums) == 1 else "MUSEUMS"
        return f"{len(artworks)} {work_word} ACROSS {len(museums)} {mus_word}"
    return f"{len(artworks)} CURATED {work_word}"


def _derive_year_label(artworks: Sequence[dict], headline: str, year_label: str | None) -> str:
    if year_label and _clean_viewer_text(year_label):
        return _clean_viewer_text(year_label)
    years: list[int] = []
    for item in artworks:
        raw_year = str(item.get("year") or "")
        for match in _YEAR_RE.findall(raw_year):
            years.append(int(match))
    if years:
        lo, hi = min(years), max(years)
        return str(lo) if lo == hi else f"{lo}-{hi}"
    found = _YEAR_RE.findall(headline)
    if found:
        return found[0] if len(found) == 1 else f"{found[0]}-{found[-1]}"
    return "ARCHIVE"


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


def _draw_left_lines(
    draw: ImageDraw.ImageDraw,
    lines: Sequence[str],
    *,
    font: ImageFont.FreeTypeFont,
    line_height: int,
    left_x: int,
    top_y: int,
    fill: RGB,
) -> None:
    for index, line in enumerate(lines):
        draw.text((left_x, top_y + index * line_height), line, font=font, fill=fill, anchor="lt")


def _render_artfolio_cover(artwork: dict, headline: str, template: str, palette: str) -> Image.Image:
    if palette not in ARTFOLIO_COVER_PALETTES[template]:
        raise ValueError(f"Unsupported palette {palette!r} for {template!r}")
    # Owner decision 2026-12-15: the three-line fit below decides, not a word count.
    if len(headline.split()) < 2:
        raise ValueError("Artfolio cover headlines need at least 2 words")

    hero = _resolve_artwork_image(artwork)
    canvas = ImageOps.fit(hero, (WIDTH, HEIGHT), Image.Resampling.LANCZOS, centering=(0.5, 0.42))
    pal = _get_palette(palette)
    tint = {
        "classic_dark": pal.background,
        "warm_editorial": tuple(round(channel * 0.17) for channel in pal.background),
        "bold_accent": pal.background,
    }[template]
    # Keep the central artwork clear and give each text block its own dark field.
    opacity = np.interp(np.arange(HEIGHT), [0, 328, 490, 635, 760, 1350], [188, 172, 58, 95, 176, 219])
    mask = Image.fromarray(opacity.astype(np.uint8).reshape(HEIGHT, 1)).resize((WIDTH, HEIGHT))
    canvas = Image.composite(Image.new("RGB", canvas.size, tint), canvas, mask)
    draw = ImageDraw.Draw(canvas)
    left, _, right, bottom = PROFILE_GRID_SAFE_BOX
    left += 12
    white = (255, 255, 255)

    max_width = right - left - 12
    words = headline.split()
    pairs = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
    for size in range(106, 81, -2):
        font = load_font(size, serif=True)
        lines = min(pairs, key=lambda pair: max(draw.textlength(line, font=font) for line in pair))
        if all(draw.textbbox((0, 0), line, font=font)[2] <= max_width for line in lines):
            break
    else:
        size = 82
        font = load_font(size, serif=True)
        lines = wrap_text(draw, headline, font, max_width)
        if len(lines) > 3:
            raise ValueError("Artfolio headline cannot fit in three readable lines")
    line_height = round(size * 1.05)
    title_y = 1060 - (len(lines) - 1) * line_height - size
    _draw_left_lines(draw, lines, font=font, left_x=left, top_y=title_y, line_height=line_height, fill=white)
    if template == "bold_accent":
        draw.rectangle((left, bottom - 48, left + 44, bottom - 44), fill=pal.accent)
    draw.text((left, bottom - 30), "ARTFOLIO", font=load_font(30, bold=True), fill=white, anchor="lt")
    return canvas


def render_cover_slide(
    artworks: Sequence[dict],
    headline: str,
    *,
    template: CoverTemplate,
    palette: PaletteMode,
    handle: str = "@artfolio.db",
    subtitle: str | None = None,
    kicker: str | None = None,
    year_label: str | None = None,
) -> Image.Image:
    """Render an exact 4:5 (1080x1350) editorial cover slide with uncropped artworks and cover-only signature."""
    if template not in VALID_COVER_TEMPLATES:
        raise ValueError(f"Unsupported cover template: {template!r}")
    pal = _get_palette(palette)
    dark = is_dark_palette(palette)
    clean_headline = _clean_viewer_text(headline)
    clean_handle = _clean_viewer_text(handle)
    clean_subtitle = _clean_viewer_text(subtitle) if subtitle else ""
    clean_kicker = _clean_viewer_text(kicker) if kicker else ""
    if not artworks:
        raise ValueError("Cover slide requires at least one artwork")
    if not clean_headline:
        raise ValueError("Cover slide requires a non-empty headline")
    if template in ARTFOLIO_COVER_PALETTES:
        return _render_artfolio_cover(artworks[0], clean_headline, template, palette)

    canvas = Image.new("RGB", (WIDTH, HEIGHT), pal.background)
    draw = ImageDraw.Draw(canvas)
    handle_font = load_font(24, serif=False)
    kicker_font = load_font(24, serif=False)
    sub_font = load_font(26, serif=False)
    usable_width = WIDTH - 2 * MARGIN
    safe_left, safe_top, safe_right, safe_bottom = PROFILE_GRID_SAFE_BOX

    # ── Hopper editorial dark-field cover (reference: ARTFOLIO-TRIAL-002-HOPPER) ──
    if template == "hopper_editorial":
        bg_rgb = (12, 13, 15) if dark else pal.background
        ink_rgb = (244, 239, 230) if dark else pal.ink
        muted_rgb = (165, 158, 148) if dark else pal.muted
        rule_rgb = (56, 54, 52) if dark else pal.accent
        accent_warm = (218, 166, 98) if dark else (164, 96, 48)
        brand_red = (182, 58, 46)

        canvas = Image.new("RGB", (WIDTH, HEIGHT), bg_rgb)
        hero = trim_scanner_borders(_resolve_artwork_image(artworks[0]))
        # Place hero uncropped in upper-middle band, safe inside 1:1 & 3:4 profile crops
        art_bounds = (40, 108, WIDTH - 40, HEIGHT - 375)
        art_box = contain_box(hero.size, art_bounds)
        aw, ah = art_box[2] - art_box[0], art_box[3] - art_box[1]
        resized_hero = hero.resize((aw, ah), Image.Resampling.LANCZOS)
        canvas.paste(resized_hero, (art_box[0], art_box[1]))

        # Subtle bottom atmospheric gradient so typography breathes seamlessly
        canvas = _apply_bottom_scrim(canvas, scrim_top=HEIGHT - 490, base_rgb=bg_rgb, max_alpha=246)
        draw = ImageDraw.Draw(canvas)

        # Top whisper bar: ■ ARTFOLIO | era/year | @artfolio.db
        top_y = 44
        brand_font = load_font(17, serif=False, bold=True)
        meta_font = load_font(17, serif=False)
        draw.rectangle((MARGIN, top_y + 4, MARGIN + 10, top_y + 14), fill=brand_red)
        draw.text((MARGIN + 20, top_y), "ARTFOLIO", font=brand_font, fill=ink_rgb, anchor="lt")
        center_meta = _clean_viewer_text(year_label or "").upper()
        if center_meta:
            draw.text((WIDTH // 2, top_y), center_meta, font=meta_font, fill=muted_rgb, anchor="mt")
        if clean_handle:
            draw.text((WIDTH - MARGIN, top_y), clean_handle, font=meta_font, fill=muted_rgb, anchor="rt")

        # Bottom editorial typography block (inside PROFILE_GRID_SAFE_BOX horizontal bounds)
        footer_y = HEIGHT - 76
        rule_y = footer_y - 30
        draw.line((MARGIN, rule_y, WIDTH - MARGIN, rule_y), fill=rule_rgb, width=1)

        sub_text = clean_subtitle or f"{len(artworks)} museum-verified works"
        sub_small = load_font(20, serif=False)
        draw.text((MARGIN, footer_y - 4), sub_text, font=sub_small, fill=muted_rgb, anchor="lt")
        works_badge = f"{len(artworks):02d} WORKS ->"
        draw.text((WIDTH - MARGIN, footer_y - 4), works_badge, font=load_font(18, serif=False, bold=True), fill=muted_rgb, anchor="rt")

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=72, minimum_size=40, max_width=usable_width - 20, max_height=210, serif=True
        )
        headline_h = len(h_lines) * h_lh
        headline_y = rule_y - 26 - headline_h

        if clean_kicker:
            draw.text(
                (MARGIN, headline_y - 34),
                clean_kicker.upper(),
                font=load_font(18, serif=False, bold=True),
                fill=muted_rgb,
                anchor="lt",
            )

        # Render headline lines; accent last word of final line in warm italic like Hopper
        for idx, line in enumerate(h_lines):
            ly = headline_y + idx * h_lh
            if idx == len(h_lines) - 1 and " " in line:
                prefix, last_word = line.rsplit(" ", 1)
                prefix_with_space = prefix + " "
                draw.text((MARGIN, ly), prefix_with_space, font=h_font, fill=ink_rgb, anchor="lt")
                px_w = draw.textlength(prefix_with_space, font=h_font)
                it_font = load_font(max(28, round(h_font.size * 0.92)), serif=True, italic=True)
                draw.text((MARGIN + px_w, ly + 2), last_word, font=it_font, fill=accent_warm, anchor="lt")
            else:
                draw.text((MARGIN, ly), line, font=h_font, fill=ink_rgb, anchor="lt")
        return canvas

    # ── Legacy templates (exact backward-compatible behavior) ──────────────────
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

        _draw_left_lines(draw, h_lines, font=h_font, line_height=h_lh, left_x=MARGIN, top_y=text_y, fill=pal.ink)
        return canvas

    if template == "single_editorial":
        hero = _resolve_artwork_image(artworks[0])
        _paste_contained(canvas, hero, (MARGIN // 2, 92, WIDTH - MARGIN // 2, HEIGHT - 280))
        base_rgb = (22, 19, 16) if dark else pal.background
        canvas = _apply_bottom_scrim(canvas, scrim_top=HEIGHT - 540, base_rgb=base_rgb, max_alpha=235 if dark else 242)
        draw = ImageDraw.Draw(canvas)

        if clean_handle:
            draw.text((MARGIN, 38), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        gold_accent = (197, 155, 86) if dark else (168, 128, 62)
        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=82, minimum_size=44, max_width=usable_width - 32, max_height=280, serif=True
        )
        subline = clean_subtitle.upper() if clean_subtitle else _default_collection_subline(artworks)
        legacy_sub_font = load_font(22, serif=False)

        sub_y = HEIGHT - MARGIN - 28
        rule_y = sub_y - 26
        text_height = len(h_lines) * h_lh
        text_y = rule_y - 26 - text_height

        _draw_centered_lines(
            draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=text_y, fill=pal.ink
        )
        draw.line((WIDTH // 2 - 72, rule_y, WIDTH // 2 + 72, rule_y), fill=gold_accent, width=3)
        draw.text((WIDTH // 2, sub_y), subline, font=legacy_sub_font, fill=pal.muted, anchor="mt")
        return canvas

    if template == "split_duo":
        images = [_resolve_artwork_image(item) for item in artworks[:2]]
        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=70, minimum_size=40, max_width=usable_width, max_height=220, serif=True
        )
        head_top = 56
        _draw_left_lines(draw, h_lines, font=h_font, line_height=h_lh, left_x=MARGIN, top_y=head_top, fill=pal.ink)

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
            _paste_contained(canvas, images[0], (MARGIN, stage_top, MARGIN + col_w, stage_bottom - stagger))
            _paste_contained(canvas, images[1], (MARGIN + col_w + gap, stage_top + stagger, WIDTH - MARGIN, stage_bottom))

        if clean_handle:
            draw.text((WIDTH - MARGIN, HEIGHT - 42), clean_handle, font=handle_font, fill=pal.muted, anchor="rb")
        return canvas

    # ── V2 Cover Families (10 distinct editorial compositions, safe-zone aware) ─
    if template == "full_bleed":
        hero = _resolve_artwork_image(artworks[0])
        _paste_contained(canvas, hero, (16, 48, WIDTH - 16, HEIGHT - 120))
        base_rgb = pal.background
        canvas = _apply_bottom_scrim(
            canvas, scrim_top=HEIGHT - 640, base_rgb=base_rgb, max_alpha=245, power=1.25
        )
        draw = ImageDraw.Draw(canvas)
        if clean_handle:
            draw.text((MARGIN, 42), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=84, minimum_size=42, max_width=usable_width - 24, max_height=280, serif=True
        )
        subline = clean_subtitle or _default_collection_subline(artworks)
        text_height = len(h_lines) * h_lh
        sub_y = safe_bottom - 36
        rule_y = sub_y - 24
        text_y = max(safe_top, rule_y - 24 - text_height)
        if clean_kicker:
            draw.text((WIDTH // 2, text_y - 36), clean_kicker.upper(), font=kicker_font, fill=pal.muted, anchor="mt")
        _draw_centered_lines(
            draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=text_y, fill=pal.ink
        )
        draw.line((WIDTH // 2 - 84, rule_y, WIDTH // 2 + 84, rule_y), fill=pal.accent, width=3)
        draw.text((WIDTH // 2, sub_y), subline, font=load_font(22, serif=False), fill=pal.muted, anchor="mt")
        return canvas

    if template == "editorial_split":
        hero = _resolve_artwork_image(artworks[0])
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        left_col_w = 430
        divider_x = safe_left + left_col_w + 26
        art_left = divider_x + 26
        draw.line((divider_x, safe_top, divider_x, safe_bottom), fill=pal.accent, width=2)

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=62, minimum_size=32, max_width=left_col_w, max_height=460, serif=True
        )
        kicker_text = clean_kicker.upper() if clean_kicker else "CURATORIAL EDITION"
        sub_text = clean_subtitle or _default_collection_subline(artworks)
        s_font, s_lines, s_lh = fit_copy(
            draw, sub_text, size=24, minimum_size=18, max_width=left_col_w, max_height=120, serif=False
        )

        block_h = 44 + len(h_lines) * h_lh + 34 + len(s_lines) * s_lh
        start_y = max(safe_top, (safe_top + safe_bottom - block_h) // 2)
        draw.text((safe_left, start_y), kicker_text, font=kicker_font, fill=pal.muted, anchor="lt")
        head_y = start_y + 44
        _draw_left_lines(draw, h_lines, font=h_font, line_height=h_lh, left_x=safe_left, top_y=head_y, fill=pal.ink)
        rule_y = head_y + len(h_lines) * h_lh + 16
        draw.line((safe_left, rule_y, safe_left + 88, rule_y), fill=pal.accent, width=3)
        _draw_left_lines(
            draw, s_lines, font=s_font, line_height=s_lh, left_x=safe_left, top_y=rule_y + 18, fill=pal.muted
        )

        _paste_contained(canvas, hero, (art_left, safe_top, safe_right, safe_bottom))
        return canvas

    if template == "diptych":
        images = [_resolve_artwork_image(item) for item in artworks[:2]]
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=68, minimum_size=38, max_width=usable_width, max_height=220, serif=True
        )
        head_y = safe_top
        if clean_kicker:
            draw.text((WIDTH // 2, safe_top), clean_kicker.upper(), font=kicker_font, fill=pal.muted, anchor="mt")
            head_y = safe_top + 38
        _draw_centered_lines(
            draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=head_y, fill=pal.ink
        )
        rule_y = head_y + len(h_lines) * h_lh + 22
        draw.line((safe_left, rule_y, safe_right, rule_y), fill=pal.accent, width=2)

        stage_top = rule_y + 30
        stage_bottom = safe_bottom - (44 if clean_subtitle else 0)
        if len(images) == 1:
            _paste_contained(canvas, images[0], (safe_left, stage_top, safe_right, stage_bottom))
        else:
            gap = 36
            col_w = (usable_width - gap) // 2
            mid_x = safe_left + col_w + gap // 2
            draw.line((mid_x, stage_top + 16, mid_x, stage_bottom - 16), fill=pal.accent, width=2)
            _paste_contained(canvas, images[0], (safe_left, stage_top, safe_left + col_w, stage_bottom))
            _paste_contained(canvas, images[1], (safe_left + col_w + gap, stage_top, safe_right, stage_bottom))

        if clean_subtitle:
            draw.text((WIDTH // 2, safe_bottom - 28), clean_subtitle, font=sub_font, fill=pal.muted, anchor="mt")
        return canvas

    if template == "curated_collage":
        images = [_resolve_artwork_image(item) for item in artworks[:3]]
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=72, minimum_size=38, max_width=usable_width, max_height=220, serif=True
        )
        text_height = len(h_lines) * h_lh
        sub_extra = 38 if clean_subtitle else 0
        text_y = safe_bottom - text_height - sub_extra
        collage_top = 112
        collage_bottom = text_y - 34

        if len(images) == 1:
            _paste_contained(canvas, images[0], (safe_left, collage_top, safe_right, collage_bottom))
        else:
            gap = 20
            hero_w = round((usable_width - gap) * 0.60)
            right_x = safe_left + hero_w + gap
            right_slots = len(images) - 1
            row_h = (collage_bottom - collage_top - gap * (right_slots - 1)) // right_slots
            _paste_contained(canvas, images[0], (safe_left, collage_top, safe_left + hero_w, collage_bottom))
            for idx, img in enumerate(images[1:]):
                slot_y = collage_top + idx * (row_h + gap)
                _paste_contained(canvas, img, (right_x, slot_y, safe_right, slot_y + row_h))

        _draw_left_lines(draw, h_lines, font=h_font, line_height=h_lh, left_x=safe_left, top_y=text_y, fill=pal.ink)
        if clean_subtitle:
            draw.text(
                (safe_left, text_y + text_height + 10), clean_subtitle, font=sub_font, fill=pal.muted, anchor="lt"
            )
        return canvas

    if template == "typography_first":
        hero = _resolve_artwork_image(artworks[0])
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        cursor_y = safe_top
        if clean_kicker:
            draw.text((safe_left, cursor_y), clean_kicker.upper(), font=kicker_font, fill=pal.muted, anchor="lt")
            cursor_y += 40

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=94, minimum_size=46, max_width=usable_width, max_height=380, serif=True
        )
        _draw_left_lines(draw, h_lines, font=h_font, line_height=h_lh, left_x=safe_left, top_y=cursor_y, fill=pal.ink)
        cursor_y += len(h_lines) * h_lh + 22
        draw.line((safe_left, cursor_y, safe_right, cursor_y), fill=pal.accent, width=3)
        cursor_y += 24
        if clean_subtitle:
            s_font, s_lines, s_lh = fit_copy(
                draw, clean_subtitle, size=26, minimum_size=20, max_width=usable_width, max_height=72, serif=False
            )
            _draw_left_lines(
                draw, s_lines, font=s_font, line_height=s_lh, left_x=safe_left, top_y=cursor_y, fill=pal.muted
            )
            cursor_y += len(s_lines) * s_lh + 20

        art_bounds = (safe_left + 40, cursor_y + 10, safe_right - 40, HEIGHT - MARGIN)
        _paste_contained(canvas, hero, art_bounds)
        return canvas

    if template == "horizontal_cover":
        hero = _resolve_artwork_image(artworks[0])
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        cursor_y = safe_top
        if clean_kicker:
            draw.text((WIDTH // 2, cursor_y), clean_kicker.upper(), font=kicker_font, fill=pal.muted, anchor="mt")
            cursor_y += 38

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=72, minimum_size=38, max_width=usable_width, max_height=220, serif=True
        )
        _draw_centered_lines(
            draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=cursor_y, fill=pal.ink
        )
        band_top = cursor_y + len(h_lines) * h_lh + 32
        band_bottom = safe_bottom - 90
        draw.line((safe_left, band_top - 14, safe_right, band_top - 14), fill=pal.accent, width=2)
        art_box = _paste_contained(canvas, hero, (safe_left, band_top, safe_right, band_bottom))
        rule_below = art_box[3] + 22
        draw.line((safe_left, rule_below, safe_right, rule_below), fill=pal.accent, width=2)

        meta_line = clean_subtitle or _format_short_credit(artworks[0]) or _default_collection_subline(artworks)
        draw.text((WIDTH // 2, rule_below + 20), meta_line, font=sub_font, fill=pal.muted, anchor="mt")
        return canvas

    if template == "artist_feature":
        hero = _resolve_artwork_image(artworks[0])
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        artist_kicker = (
            clean_kicker
            or _clean_viewer_text(display_artist_name(artworks[0].get("artist") or ""))
            or "ARTIST MONOGRAPH"
        ).upper()
        draw.text((WIDTH // 2, safe_top), artist_kicker, font=load_font(26, serif=False), fill=pal.muted, anchor="mt")
        draw.line((WIDTH // 2 - 48, safe_top + 40, WIDTH // 2 + 48, safe_top + 40), fill=pal.accent, width=2)

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=68, minimum_size=36, max_width=usable_width - 32, max_height=200, serif=True
        )
        subline = clean_subtitle or _default_collection_subline(artworks)
        sub_y = safe_bottom - 30
        head_y = sub_y - 16 - len(h_lines) * h_lh

        art_bounds = (safe_left + 44, safe_top + 64, safe_right - 44, head_y - 36)
        art_box = _paste_contained(canvas, hero, art_bounds)
        draw.rectangle(
            (art_box[0] - 8, art_box[1] - 8, art_box[2] + 8, art_box[3] + 8),
            outline=pal.accent,
            width=2,
        )

        _draw_centered_lines(
            draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=head_y, fill=pal.ink
        )
        draw.text((WIDTH // 2, sub_y), subline, font=load_font(24, serif=False), fill=pal.muted, anchor="mt")
        return canvas

    if template == "timeline_cover":
        hero = _resolve_artwork_image(artworks[0])
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        year_text = _derive_year_label(artworks, clean_headline, year_label)
        year_font, year_lines, year_lh = fit_copy(
            draw, year_text, size=104, minimum_size=56, max_width=usable_width, max_height=140, serif=True
        )
        _draw_left_lines(
            draw, year_lines, font=year_font, line_height=year_lh, left_x=safe_left, top_y=safe_top, fill=pal.ink
        )
        rule_y = safe_top + len(year_lines) * year_lh + 14
        draw.line((safe_left, rule_y, safe_right, rule_y), fill=pal.accent, width=3)
        # Subtle timeline tick marks
        for tick_x in (safe_left, WIDTH // 2, safe_right):
            draw.line((tick_x, rule_y - 8, tick_x, rule_y + 8), fill=pal.accent, width=3)

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=62, minimum_size=36, max_width=usable_width, max_height=200, serif=True
        )
        sub_extra = 38 if clean_subtitle else 0
        head_y = safe_bottom - len(h_lines) * h_lh - sub_extra
        _paste_contained(canvas, hero, (safe_left, rule_y + 28, safe_right, head_y - 32))
        _draw_left_lines(draw, h_lines, font=h_font, line_height=h_lh, left_x=safe_left, top_y=head_y, fill=pal.ink)
        if clean_subtitle:
            draw.text(
                (safe_left, head_y + len(h_lines) * h_lh + 10),
                clean_subtitle,
                font=sub_font,
                fill=pal.muted,
                anchor="lt",
            )
        return canvas

    if template == "question_cover":
        hero = _resolve_artwork_image(artworks[0])
        if clean_handle:
            draw.text((MARGIN, 44), clean_handle, font=handle_font, fill=pal.muted, anchor="lt")

        # Editorial outer hairline frame inside safe margins
        draw.rectangle((safe_left - 16, safe_top - 16, safe_right + 16, safe_bottom + 16), outline=pal.accent, width=2)
        tag = (clean_kicker or "CURATORIAL QUESTION").upper()
        draw.text((WIDTH // 2, safe_top + 12), tag, font=kicker_font, fill=pal.muted, anchor="mt")

        h_font, h_lines, h_lh = fit_copy(
            draw, clean_headline, size=76, minimum_size=40, max_width=usable_width - 48, max_height=280, serif=True
        )
        head_y = safe_top + 56
        _draw_centered_lines(
            draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=head_y, fill=pal.ink
        )
        rule_y = head_y + len(h_lines) * h_lh + 22
        draw.line((WIDTH // 2 - 64, rule_y, WIDTH // 2 + 64, rule_y), fill=pal.accent, width=3)

        art_bottom = safe_bottom - (46 if clean_subtitle else 16)
        _paste_contained(canvas, hero, (safe_left + 24, rule_y + 28, safe_right - 24, art_bottom))
        if clean_subtitle:
            draw.text((WIDTH // 2, safe_bottom - 30), clean_subtitle, font=sub_font, fill=pal.muted, anchor="mt")
        return canvas

    # minimal_gallery
    hero = _resolve_artwork_image(artworks[0])
    if clean_handle:
        draw.text((WIDTH // 2, 46), clean_handle, font=handle_font, fill=pal.muted, anchor="mt")

    h_font, h_lines, h_lh = fit_copy(
        draw, clean_headline, size=56, minimum_size=34, max_width=usable_width - 80, max_height=180, serif=True
    )
    subline = clean_subtitle or _default_collection_subline(artworks)
    sub_y = safe_bottom - 26
    head_y = sub_y - 18 - len(h_lines) * h_lh

    # Generous exhibition mat around single uncropped artwork
    mat_bounds = (safe_left + 72, safe_top + 12, safe_right - 72, head_y - 54)
    art_box = _paste_contained(canvas, hero, mat_bounds)
    draw.rectangle((art_box[0] - 1, art_box[1] - 1, art_box[2] + 1, art_box[3] + 1), outline=pal.accent, width=1)

    _draw_centered_lines(
        draw, h_lines, font=h_font, line_height=h_lh, center_x=WIDTH // 2, top_y=head_y, fill=pal.ink
    )
    draw.text((WIDTH // 2, sub_y), subline, font=load_font(22, serif=False), fill=pal.muted, anchor="mt")
    return canvas


def _extract_detail_crop(image: Image.Image, crop_box: tuple[float, float, float, float] | None) -> Image.Image:
    w, h = image.size
    if crop_box is None:
        rx0, ry0, rx1, ry1 = (0.30, 0.25, 0.70, 0.65)
    else:
        rx0, ry0, rx1, ry1 = crop_box
        rx0 = max(0.0, min(0.95, float(rx0)))
        ry0 = max(0.0, min(0.95, float(ry0)))
        rx1 = max(rx0 + 0.05, min(1.0, float(rx1)))
        ry1 = max(ry0 + 0.05, min(1.0, float(ry1)))
    x0 = max(0, min(w - 2, round(rx0 * w)))
    y0 = max(0, min(h - 2, round(ry0 * h)))
    x1 = max(x0 + 1, min(w, round(rx1 * w)))
    y1 = max(y0 + 1, min(h, round(ry1 * h)))
    return image.crop((x0, y0, x1, y1))


def render_artwork_slide(
    artwork: dict,
    image: Image.Image,
    *,
    palette: PaletteMode,
    slide_style: SlideStyle = "auto",
    context_note: str | None = None,
    companion_artwork: dict | None = None,
    companion_image: Image.Image | None = None,
    detail_crop_box: tuple[float, float, float, float] | None = None,
    slide_number_label: str | None = None,
) -> Image.Image:
    """Render an exact 4:5 (1080x1350) inner artwork slide with uncropped artwork and clean mobile typography."""
    if slide_style not in VALID_SLIDE_STYLES:
        raise ValueError(f"Unsupported slide style: {slide_style!r}")
    pal = _get_palette(palette)
    cleaned_image = trim_scanner_borders(image)

    title = _clean_viewer_text(plaque_title(str(artwork.get("title") or "")))  # K7: museum dashes -> ", "
    credit = _format_short_credit(artwork)
    if not title and not credit:
        raise ValueError("Inner artwork slide requires at least a title or short credit")
    if slide_style == "artfolio_gallery":
        canvas = Image.new("RGB", (WIDTH, HEIGHT), pal.background)
        draw = ImageDraw.Draw(canvas)
        inset = 36
        font, lines, line_height = fit_copy(
            draw, title, size=60, minimum_size=46,
            max_width=WIDTH - 2 * inset, max_height=222, serif=True,
        )
        credit_font, credit_lines, credit_height = fit_copy(
            draw, credit, size=42, minimum_size=36,
            max_width=WIDTH - 2 * inset, max_height=102,
        )
        copy_height = len(lines) * line_height + 6 + len(credit_lines) * credit_height
        image_width = WIDTH - 2 * inset
        image_height = min(round(image_width * cleaned_image.height / cleaned_image.width),
                           HEIGHT - 2 * inset - copy_height - 30)
        top = (HEIGHT - image_height - copy_height - 30) // 2
        box = _paste_contained(canvas, cleaned_image, (inset, top, WIDTH - inset, top + image_height))
        copy_y = box[3] + 30
        copy_left = min(box[0], WIDTH - inset - max(
            draw.textbbox((0, 0), line, font=face)[2]
            for face, text_lines in ((font, lines), (credit_font, credit_lines))
            for line in text_lines
        ))
        _draw_left_lines(draw, lines, font=font, left_x=copy_left, top_y=copy_y,
                         line_height=line_height, fill=pal.ink)
        _draw_left_lines(draw, credit_lines, font=credit_font, left_x=copy_left,
                         top_y=copy_y + len(lines) * line_height + 6, line_height=credit_height, fill=pal.ink)
        return canvas

    clean_context = _clean_viewer_text(context_note) if context_note else ""
    clean_slide_num = _clean_viewer_text(slide_number_label) if slide_number_label else ""

    resolved_style: str = slide_style
    if slide_style == "auto":
        if companion_artwork is not None and companion_image is not None:
            resolved_style = "diptych_compare"
        elif detail_crop_box is not None:
            resolved_style = "detail_callout"
        elif clean_context:
            resolved_style = "editorial_context"
        elif cleaned_image.width / max(1, cleaned_image.height) >= 1.6:
            resolved_style = "panoramic"
        else:
            resolved_style = "full_work"

    canvas = Image.new("RGB", (WIDTH, HEIGHT), pal.background)
    draw = ImageDraw.Draw(canvas)
    usable_width = WIDTH - 2 * MARGIN

    if clean_slide_num:
        draw.text((WIDTH - MARGIN, 38), clean_slide_num, font=load_font(22, serif=False), fill=pal.muted, anchor="rt")

    if resolved_style == "hopper_gallery":
        from PIL import ImageFilter

        dark = is_dark_palette(palette)
        bg_rgb = (16, 18, 21) if dark else (244, 239, 230)
        ink_rgb = (242, 237, 228) if dark else (30, 28, 25)
        muted_rgb = (156, 150, 140) if dark else (112, 106, 98)
        rule_rgb = (52, 54, 58) if dark else (214, 207, 196)
        brand_red = (182, 58, 46)

        canvas = Image.new("RGB", (WIDTH, HEIGHT), bg_rgb)
        draw = ImageDraw.Draw(canvas)
        side_margin = 48

        # Whisper top gallery bar: ■ ARTFOLIO | 01 / 06
        top_bar_y = 38
        draw.rectangle((side_margin, top_bar_y + 4, side_margin + 9, top_bar_y + 13), fill=brand_red)
        draw.text(
            (side_margin + 18, top_bar_y),
            "ARTFOLIO",
            font=load_font(16, serif=False, bold=True),
            fill=muted_rgb,
            anchor="lt",
        )
        if clean_slide_num:
            draw.text(
                (WIDTH - side_margin, top_bar_y),
                clean_slide_num,
                font=load_font(16, serif=False),
                fill=muted_rgb,
                anchor="rt",
            )

        # Footer reserved at bottom: hairline + ONLY title (left, italic serif), artist (right, bold sans), date (right, muted)
        rule_y = HEIGHT - 128
        draw.line((side_margin, rule_y, WIDTH - side_margin, rule_y), fill=rule_rgb, width=1)

        artist_text = _clean_viewer_text(display_artist_name(artwork.get("artist") or artwork.get("artist_name") or ""))
        year_text = _clean_viewer_text(
            str(
                artwork.get("year")
                or artwork.get("date")
                or artwork.get("creation_date")
                or artwork.get("date_text")
                or ""
            )
        )
        artist_font = load_font(22, serif=False, bold=True)
        year_font = load_font(19, serif=False)
        right_col_w = max(
            int(draw.textlength(artist_text, font=artist_font)) if artist_text else 0,
            int(draw.textlength(year_text, font=year_font)) if year_text else 0,
            180,
        )
        right_col_w = min(right_col_w + 16, 360)
        title_max_w = WIDTH - 2 * side_margin - right_col_w - 28

        # Fit title cleanly on up to 2 lines in italic serif
        title_font = load_font(26, serif=True, italic=True)
        title_lines = wrap_text(draw, title or artist_text, title_font, title_max_w)
        if len(title_lines) > 2:
            title_font = load_font(21, serif=True, italic=True)
            title_lines = wrap_text(draw, title or artist_text, title_font, title_max_w)[:2]

        text_top = rule_y + 20
        title_lh = round(title_font.size * 1.25)
        for idx, line in enumerate(title_lines):
            draw.text((side_margin, text_top + idx * title_lh), line, font=title_font, fill=ink_rgb, anchor="lt")

        if artist_text:
            draw.text((WIDTH - side_margin, text_top + 2), artist_text, font=artist_font, fill=ink_rgb, anchor="rt")
        if year_text:
            draw.text((WIDTH - side_margin, text_top + 32), year_text, font=year_font, fill=muted_rgb, anchor="rt")

        # Artwork stage: uncropped, large (~91% canvas width) with subtle drop shadow
        art_bounds = (side_margin, 88, WIDTH - side_margin, rule_y - 34)
        art_box = contain_box(cleaned_image.size, art_bounds)
        aw, ah = art_box[2] - art_box[0], art_box[3] - art_box[1]
        resized = cleaned_image.resize((aw, ah), Image.Resampling.LANCZOS)

        shadow_pad = 22
        shadow = Image.new("RGBA", (aw + shadow_pad * 2, ah + shadow_pad * 2), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow)
        shadow_alpha = 110 if dark else 48
        shadow_draw.rectangle(
            (shadow_pad, shadow_pad + 6, shadow_pad + aw, shadow_pad + ah + 6),
            fill=(0, 0, 0, shadow_alpha),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=12))
        canvas_rgba = canvas.convert("RGBA")
        canvas_rgba.alpha_composite(shadow, (art_box[0] - shadow_pad, art_box[1] - shadow_pad))
        canvas = canvas_rgba.convert("RGB")
        canvas.paste(resized, (art_box[0], art_box[1]))
        return canvas

    if resolved_style == "diptych_compare" and companion_artwork is not None and companion_image is not None:
        cleaned_companion = trim_scanner_borders(companion_image)
        t1 = title or credit
        c1 = credit if title else ""
        t2 = _clean_viewer_text(plaque_title(str(companion_artwork.get("title") or "")))
        c2 = _format_short_credit(companion_artwork)
        if not t2:
            t2, c2 = c2, ""

        both_wide = (
            cleaned_image.width / max(1, cleaned_image.height) > 1.35
            and cleaned_companion.width / max(1, cleaned_companion.height) > 1.35
        )
        top_y = MARGIN + (24 if clean_slide_num else 0)
        bottom_y = HEIGHT - MARGIN

        if both_wide:
            # Stacked horizontal comparison so neither wide work becomes tiny
            slot_h = (bottom_y - top_y - 44) // 2
            for slot_idx, (img_item, t_item, c_item) in enumerate(
                ((cleaned_image, t1, c1), (cleaned_companion, t2, c2))
            ):
                sy0 = top_y + slot_idx * (slot_h + 44)
                sy1 = sy0 + slot_h
                tf, t_lines, t_lh = fit_copy(
                    draw, t_item, size=34, minimum_size=24, max_width=usable_width, max_height=86, serif=True
                )
                cf = load_font(22, serif=False)
                cap_h = len(t_lines) * t_lh + (28 if c_item else 0)
                _paste_contained(canvas, img_item, (MARGIN, sy0, WIDTH - MARGIN, sy1 - cap_h - 16))
                cy = sy1 - cap_h
                _draw_left_lines(draw, t_lines, font=tf, line_height=t_lh, left_x=MARGIN, top_y=cy, fill=pal.ink)
                if c_item:
                    draw.text((MARGIN, cy + len(t_lines) * t_lh + 4), c_item, font=cf, fill=pal.muted, anchor="lt")
            mid_y = top_y + slot_h + 22
            draw.line((MARGIN, mid_y, WIDTH - MARGIN, mid_y), fill=pal.accent, width=2)
        else:
            gap = 32
            col_w = (usable_width - gap) // 2
            mid_x = MARGIN + col_w + gap // 2
            draw.line((mid_x, top_y + 12, mid_x, bottom_y - 12), fill=pal.accent, width=2)
            for col_idx, (img_item, t_item, c_item) in enumerate(
                ((cleaned_image, t1, c1), (cleaned_companion, t2, c2))
            ):
                cx0 = MARGIN + col_idx * (col_w + gap)
                cx1 = cx0 + col_w
                tf, t_lines, t_lh = fit_copy(
                    draw, t_item, size=34, minimum_size=22, max_width=col_w, max_height=120, serif=True
                )
                cf, c_lines, c_lh = (
                    fit_copy(draw, c_item, size=22, minimum_size=18, max_width=col_w, max_height=64, serif=False)
                    if c_item
                    else (load_font(22, serif=False), [], 26)
                )
                cap_h = len(t_lines) * t_lh + (8 + len(c_lines) * c_lh if c_lines else 0)
                _paste_contained(canvas, img_item, (cx0, top_y, cx1, bottom_y - cap_h - 24))
                cy = bottom_y - cap_h
                _draw_left_lines(draw, t_lines, font=tf, line_height=t_lh, left_x=cx0, top_y=cy, fill=pal.ink)
                if c_lines:
                    _draw_left_lines(
                        draw,
                        c_lines,
                        font=cf,
                        line_height=c_lh,
                        left_x=cx0,
                        top_y=cy + len(t_lines) * t_lh + 8,
                        fill=pal.muted,
                    )
        return canvas

    if resolved_style == "detail_callout":
        detail_img = _extract_detail_crop(cleaned_image, detail_crop_box)
        top_y = MARGIN + (20 if clean_slide_num else 0)
        # Upper zone: full uncropped artwork
        full_bottom = 690
        _paste_contained(canvas, cleaned_image, (MARGIN, top_y, WIDTH - MARGIN, full_bottom))

        # Divider + explicit DETAIL callout zone
        div_y = full_bottom + 24
        draw.line((MARGIN, div_y, WIDTH - MARGIN, div_y), fill=pal.accent, width=2)
        detail_top = div_y + 22
        detail_bottom = HEIGHT - MARGIN

        # Left side: inset detail crop with explicit DETAIL badge
        detail_w = 430
        label_font = load_font(22, serif=False)
        draw.text((MARGIN, detail_top), "DETAIL", font=label_font, fill=pal.muted, anchor="lt")
        detail_box = _paste_contained(canvas, detail_img, (MARGIN, detail_top + 32, MARGIN + detail_w, detail_bottom))
        draw.rectangle(
            (detail_box[0] - 2, detail_box[1] - 2, detail_box[2] + 2, detail_box[3] + 2),
            outline=pal.accent,
            width=2,
        )

        # Right side: title, short credit, and optional context note
        text_x = MARGIN + detail_w + 36
        text_w = WIDTH - MARGIN - text_x
        cursor_y = detail_top + 32
        if title:
            tf, t_lines, t_lh = fit_copy(
                draw, title, size=40, minimum_size=26, max_width=text_w, max_height=170, serif=True
            )
            _draw_left_lines(draw, t_lines, font=tf, line_height=t_lh, left_x=text_x, top_y=cursor_y, fill=pal.ink)
            cursor_y += len(t_lines) * t_lh + 12
        if credit:
            cf, c_lines, c_lh = fit_copy(
                draw, credit, size=24, minimum_size=20, max_width=text_w, max_height=80, serif=False
            )
            _draw_left_lines(draw, c_lines, font=cf, line_height=c_lh, left_x=text_x, top_y=cursor_y, fill=pal.muted)
            cursor_y += len(c_lines) * c_lh + 16
        if clean_context and cursor_y < detail_bottom - 40:
            nf, n_lines, n_lh = fit_copy(
                draw,
                clean_context,
                size=24,
                minimum_size=18,
                max_width=text_w,
                max_height=max(48, detail_bottom - cursor_y),
                serif=False,
            )
            _draw_left_lines(draw, n_lines, font=nf, line_height=n_lh, left_x=text_x, top_y=cursor_y, fill=pal.ink)
        return canvas

    if resolved_style == "chronological":
        year_str = _clean_viewer_text(str(artwork.get("year") or "")) or "ARCHIVE"
        year_top = MARGIN
        year_font, year_lines, year_lh = fit_copy(
            draw, year_str, size=72, minimum_size=44, max_width=usable_width, max_height=100, serif=True
        )
        _draw_left_lines(draw, year_lines, font=year_font, line_height=year_lh, left_x=MARGIN, top_y=year_top, fill=pal.ink)
        rule_y = year_top + len(year_lines) * year_lh + 14
        draw.line((MARGIN, rule_y, WIDTH - MARGIN, rule_y), fill=pal.accent, width=2)

        t_lines: list[str] = []
        t_font = load_font(42, serif=True)
        t_lh = round(42 * 1.18)
        if title:
            t_font, t_lines, t_lh = fit_copy(
                draw, title, size=44, minimum_size=28, max_width=usable_width, max_height=130, serif=True
            )
        c_lines: list[str] = []
        c_font = load_font(26, serif=False)
        c_lh = round(26 * 1.24)
        if credit:
            c_font, c_lines, c_lh = fit_copy(
                draw, credit, size=26, minimum_size=20, max_width=usable_width, max_height=70, serif=False
            )

        cap_h = len(t_lines) * t_lh + (10 if t_lines and c_lines else 0) + len(c_lines) * c_lh
        art_bottom = HEIGHT - MARGIN - cap_h - 32
        _paste_contained(canvas, cleaned_image, (MARGIN, rule_y + 28, WIDTH - MARGIN, art_bottom))

        cursor_y = HEIGHT - MARGIN - cap_h
        if t_lines:
            _draw_left_lines(draw, t_lines, font=t_font, line_height=t_lh, left_x=MARGIN, top_y=cursor_y, fill=pal.ink)
            cursor_y += len(t_lines) * t_lh + 10
        if c_lines:
            _draw_left_lines(draw, c_lines, font=c_font, line_height=c_lh, left_x=MARGIN, top_y=cursor_y, fill=pal.muted)
        return canvas

    if resolved_style == "editorial_context":
        t_lines = []
        t_font = load_font(44, serif=True)
        t_lh = round(44 * 1.18)
        if title:
            t_font, t_lines, t_lh = fit_copy(
                draw, title, size=44, minimum_size=28, max_width=usable_width, max_height=130, serif=True
            )
        c_lines = []
        c_font = load_font(26, serif=False)
        c_lh = round(26 * 1.24)
        if credit:
            c_font, c_lines, c_lh = fit_copy(
                draw, credit, size=26, minimum_size=20, max_width=usable_width, max_height=68, serif=False
            )
        n_lines: list[str] = []
        n_font = load_font(26, serif=False)
        n_lh = round(26 * 1.26)
        if clean_context:
            n_font, n_lines, n_lh = fit_copy(
                draw, clean_context, size=26, minimum_size=20, max_width=usable_width, max_height=180, serif=False
            )

        text_h = (
            len(t_lines) * t_lh
            + (10 if t_lines and c_lines else 0)
            + len(c_lines) * c_lh
            + (28 + len(n_lines) * n_lh if n_lines else 0)
        )
        art_gap = 32
        avail_art_h = HEIGHT - 2 * MARGIN - text_h - art_gap
        art_box = contain_box(cleaned_image.size, (MARGIN, 0, WIDTH - MARGIN, max(240, avail_art_h)))
        art_w, art_h = art_box[2] - art_box[0], art_box[3] - art_box[1]
        total_h = art_h + art_gap + text_h
        top_y = max(MARGIN, (HEIGHT - total_h) // 2)
        art_x = (WIDTH - art_w) // 2
        canvas.paste(cleaned_image.resize((art_w, art_h), Image.Resampling.LANCZOS), (art_x, top_y))

        cursor_y = top_y + art_h + art_gap
        if t_lines:
            _draw_left_lines(draw, t_lines, font=t_font, line_height=t_lh, left_x=MARGIN, top_y=cursor_y, fill=pal.ink)
            cursor_y += len(t_lines) * t_lh + 10
        if c_lines:
            _draw_left_lines(draw, c_lines, font=c_font, line_height=c_lh, left_x=MARGIN, top_y=cursor_y, fill=pal.muted)
            cursor_y += len(c_lines) * c_lh
        if n_lines:
            draw.line((MARGIN, cursor_y + 12, MARGIN + 96, cursor_y + 12), fill=pal.accent, width=2)
            _draw_left_lines(
                draw, n_lines, font=n_font, line_height=n_lh, left_x=MARGIN, top_y=cursor_y + 28, fill=pal.ink
            )
        return canvas

    if resolved_style == "panoramic":
        t_lines = []
        t_font = load_font(46, serif=True)
        t_lh = round(46 * 1.18)
        if title:
            t_font, t_lines, t_lh = fit_copy(
                draw, title, size=48, minimum_size=30, max_width=usable_width, max_height=160, serif=True
            )
        c_lines = []
        c_font = load_font(28, serif=False)
        c_lh = round(28 * 1.24)
        if credit:
            c_font, c_lines, c_lh = fit_copy(
                draw, credit, size=28, minimum_size=22, max_width=usable_width, max_height=80, serif=False
            )

        cap_h = len(t_lines) * t_lh + (12 if t_lines and c_lines else 0) + len(c_lines) * c_lh
        # Generous full-width panoramic gallery stage with subtle museum rules above and below
        art_box = contain_box(cleaned_image.size, (MARGIN // 2, 0, WIDTH - MARGIN // 2, HEIGHT - 2 * MARGIN - cap_h - 96))
        art_w, art_h = art_box[2] - art_box[0], art_box[3] - art_box[1]
        total_h = art_h + 72 + cap_h
        top_y = (HEIGHT - total_h) // 2
        art_x = (WIDTH - art_w) // 2

        draw.line((MARGIN, top_y - 24, WIDTH - MARGIN, top_y - 24), fill=pal.accent, width=2)
        canvas.paste(cleaned_image.resize((art_w, art_h), Image.Resampling.LANCZOS), (art_x, top_y))
        draw.line((MARGIN, top_y + art_h + 24, WIDTH - MARGIN, top_y + art_h + 24), fill=pal.accent, width=2)

        cursor_y = top_y + art_h + 52
        if t_lines:
            _draw_left_lines(draw, t_lines, font=t_font, line_height=t_lh, left_x=MARGIN, top_y=cursor_y, fill=pal.ink)
            cursor_y += len(t_lines) * t_lh + 12
        if c_lines:
            _draw_left_lines(draw, c_lines, font=c_font, line_height=c_lh, left_x=MARGIN, top_y=cursor_y, fill=pal.muted)
        return canvas

    # full_work (default clean uncropped presentation)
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


def render_phone_preview(slide_images: Sequence[Image.Image], *, title: str = "") -> Image.Image:
    """Render a clean phone-scale contact sheet preview of carousel slides for review/ZIP packaging."""
    if not slide_images:
        raise ValueError("Phone preview requires at least one slide image")

    count = len(slide_images)
    cols = min(4, max(1, count))
    rows = (count + cols - 1) // cols
    thumb_w, thumb_h = 270, 338
    gap = 24
    pad = 36
    label_h = 28
    clean_title = _clean_viewer_text(title)
    header_h = 64 if clean_title else 0

    sheet_w = pad * 2 + cols * thumb_w + (cols - 1) * gap
    sheet_h = pad * 2 + header_h + rows * (thumb_h + label_h) + (rows - 1) * gap

    bg = (244, 241, 236)
    ink = (34, 32, 28)
    muted = (112, 106, 98)
    border = (204, 198, 188)

    sheet = Image.new("RGB", (sheet_w, sheet_h), bg)
    draw = ImageDraw.Draw(sheet)

    if clean_title:
        t_font = load_font(28, serif=True)
        draw.text((pad, pad + 6), clean_title, font=t_font, fill=ink, anchor="lt")
        draw.line((pad, pad + header_h - 14, sheet_w - pad, pad + header_h - 14), fill=border, width=2)

    idx_font = load_font(18, serif=False)
    for idx, slide in enumerate(slide_images):
        r, c = divmod(idx, cols)
        x = pad + c * (thumb_w + gap)
        y = pad + header_h + r * (thumb_h + label_h + gap)
        thumb = slide.convert("RGB").resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x, y))
        draw.rectangle((x - 1, y - 1, x + thumb_w, y + thumb_h), outline=border, width=1)
        label = "01 COVER" if idx == 0 else f"{idx + 1:02d}"
        draw.text((x, y + thumb_h + 6), label, font=idx_font, fill=muted, anchor="lt")

    return sheet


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
