"""Which harvested design-library fonts may set a cover headline (owner decision 2026-12-10).

A headline font must be:
  * sans-serif by its Google Fonts category ("Sans Serif"; Serif, Display, Handwriting and
    Monospace are out; künye and small labels keep their own mono faces elsewhere),
  * proportional, checked on the font file because a few "Sans Serif" entries ship
    monospaced glyphs (Rubik Mono One),
  * heavy enough: at the smallest allowed headline size the vertical stem must be at least
    ``MIN_HEADLINE_STEM_PX``. Hairline display faces (Six Caps, Wire One, Quicksand) fall
    below it and read as scratches on a phone-size grid.

Metrics come from rasterising the default instance with Pillow, so they are deterministic and
need no browser.
"""

from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# Matches CoverDesignSystem typography_rules.min_headline_font_px.
MIN_HEADLINE_FONT_PX = 54
# Measured on the 133 harvested sans fonts at 54 px: regular grotesks sit at 3.75-5 px,
# Six Caps and Quicksand at 3.25, Wire One at 1.25.
MIN_HEADLINE_STEM_PX = 3.5
# Thin/thick stroke ratio of "o" (top hairline over side stem). Measured over the eligible pool:
# Italiana 0.14, Federo 0.39, Tenor Sans 0.43, then a gap to Chivo 0.65 and the grotesks at
# 0.7-0.95. High-contrast display faces below the gap read as fashion type, not headline sans.
MIN_STROKE_CONTRAST_RATIO = 0.55

# Hand-picked headline faces (owner decision 2026-12-10). The pool never grows from measurement;
# the stem, monospace and contrast checks stay as safety checks on top of this list.
HEADLINE_FONT_ALLOWLIST = frozenset({
    "IBM Plex Sans", "DM Sans", "Hanken Grotesk", "Commissioner", "Libre Franklin", "Jost",
    "Bricolage Grotesque", "Inter", "Work Sans", "Instrument Sans", "Archivo", "Schibsted Grotesk",
})
_RASTER_PX = 216  # rasterise at 4x and scale back for sub-pixel stem precision
_STEM_GLYPHS = "lIH"


# Most typography pairings set headlines at 400; variable fonts are measured at that weight
# instead of their default instance (Space Grotesk defaults to Light).
HEADLINE_MEASURE_WEIGHT = 400


def _set_weight(font: ImageFont.FreeTypeFont, weight: int) -> None:
    try:
        axes = font.get_variation_axes()
    except (OSError, AttributeError):
        return  # static font
    values = []
    for axis in axes:
        name = axis.get("name")
        name = name.decode() if isinstance(name, bytes) else str(name)
        if name.lower() in {"weight", "wght"}:
            values.append(max(axis["minimum"], min(axis["maximum"], weight)))
        else:
            values.append(axis["default"])
    if values:
        font.set_variation_by_axes(values)


def font_category(record: dict[str, Any]) -> str:
    raw = record.get("composition_features")
    if isinstance(raw, str):
        try:
            raw = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            raw = {}
    return str((raw or {}).get("category") or "")


def _first_run(row: np.ndarray) -> int:
    xs = np.flatnonzero(row)
    if xs.size == 0:
        return 0
    run = 1
    for a, b in zip(xs[:-1], xs[1:]):
        if b != a + 1:
            break
        run += 1
    return run


@lru_cache(maxsize=512)
def font_metrics(path: str) -> dict[str, float | bool]:
    """Stem width at the minimum headline size, monospacing, and shape ratios for matching."""
    font = ImageFont.truetype(path, _RASTER_PX)
    _set_weight(font, HEADLINE_MEASURE_WEIGHT)
    stems: list[int] = []
    for ch in _STEM_GLYPHS:
        im = Image.new("L", (_RASTER_PX * 2, _RASTER_PX * 2), 0)
        ImageDraw.Draw(im).text((_RASTER_PX // 2, _RASTER_PX // 4), ch, font=font, fill=255)
        ink = np.asarray(im) > 127
        rows = np.flatnonzero(ink.any(axis=1))
        if rows.size:
            run = _first_run(ink[(rows[0] + rows[-1]) // 2])
            if run:
                stems.append(run)
    contrast = _stroke_contrast(font)
    scale = MIN_HEADLINE_FONT_PX / _RASTER_PX
    em = float(_RASTER_PX)
    x_box = font.getbbox("x")
    cap_box = font.getbbox("H")
    return {
        "stem_px": round(min(stems) * scale, 2) if stems else 0.0,
        "monospace": abs(font.getlength("i") - font.getlength("m")) < 0.5,
        "width_ratio": round(font.getlength("abcdefghijklmnopqrstuvwxyz") / 26 / em, 4),
        "x_height_ratio": round((x_box[3] - x_box[1]) / em, 4),
        "cap_height_ratio": round((cap_box[3] - cap_box[1]) / em, 4),
        "stem_ratio": round(min(stems) / em, 4) if stems else 0.0,
        "stroke_contrast": contrast,
    }


def _runs(line: np.ndarray) -> list[int]:
    xs = np.flatnonzero(line)
    if xs.size == 0:
        return []
    out, start, prev = [], xs[0], xs[0]
    for x in xs[1:]:
        if x != prev + 1:
            out.append(int(prev - start + 1))
            start = x
        prev = x
    out.append(int(prev - start + 1))
    return out


def _stroke_contrast(font: ImageFont.FreeTypeFont) -> float:
    """Thinnest horizontal stroke of "o" (top/bottom) over its thickest vertical side."""
    im = Image.new("L", (_RASTER_PX * 2, _RASTER_PX * 2), 0)
    ImageDraw.Draw(im).text((_RASTER_PX // 2, _RASTER_PX // 4), "o", font=font, fill=255)
    ink = np.asarray(im) > 127
    rows, cols = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    if rows.size == 0 or cols.size == 0:
        return 0.0
    sides = _runs(ink[(rows[0] + rows[-1]) // 2])
    caps = _runs(ink[:, (cols[0] + cols[-1]) // 2])
    if len(sides) < 2 or len(caps) < 2:
        return 0.0  # unmeasurable glyph never passes
    return round(min(caps[0], caps[-1]) / max(sides[0], sides[-1]), 3)


def headline_font_verdict(record: dict[str, Any]) -> tuple[bool, str]:
    """Return (eligible, reason) for one design-library font record."""
    category = font_category(record).lower()
    if category in {"serif", "monospace"}:
        return False, category
    if category != "sans serif":
        return False, "not_sans_serif"
    if str(record.get("title") or "").strip() not in HEADLINE_FONT_ALLOWLIST:
        return False, "not_allowlisted"
    path = str(record.get("local_file_path") or "")
    if not path or not Path(path).is_file():
        return False, "missing_file"
    try:
        metrics = font_metrics(path)
    except OSError:
        return False, "unreadable_file"
    if metrics["monospace"]:
        return False, "monospace"
    if float(metrics["stem_px"]) < MIN_HEADLINE_STEM_PX:
        return False, "too_thin"
    if float(metrics["stroke_contrast"]) < MIN_STROKE_CONTRAST_RATIO:
        return False, "high_contrast"
    return True, "ok"


# Display families of the bundled typography pairings. Typography-locked compositions keep their
# own headline voice only when it is sans; a serif or mono display family takes the pooled
# sans headline font instead (owner decision 2026-12-10). Unclassified families raise KeyError
# so a new pairing cannot slip through.
BUNDLED_SANS_DISPLAY_FAMILIES = frozenset({
    "Anton", "Archivo Black", "Barlow Condensed", "Bebas Neue", "Familjen Grotesk", "Hanken Grotesk",
    "IBM Plex Sans", "Instrument Sans", "Oswald", "Schibsted Grotesk", "Space Grotesk", "Syne", "Unbounded",
})
BUNDLED_NON_SANS_DISPLAY_FAMILIES = frozenset({
    "Bodoni Moda", "Cormorant Garamond", "DM Serif Display", "EB Garamond", "Fraunces", "Gilda Display",
    "Gloock", "Instrument Serif", "Libre Baskerville", "Newsreader", "Noto Serif Display", "Playfair Display",
    "Source Serif 4", "Spectral", "Young Serif", "Space Mono",
})


def display_family_is_sans(family: str) -> bool:
    if family in BUNDLED_SANS_DISPLAY_FAMILIES:
        return True
    if family in BUNDLED_NON_SANS_DISPLAY_FAMILIES:
        return False
    raise KeyError(f"Unclassified display family: {family}")


def locked_typography_keeps_headline(composition: Any, typography: Any) -> bool:
    """True when a typography-locked composition keeps its own (sans) headline face."""
    return bool((composition.params or {}).get("typography_lock")) and display_family_is_sans(
        typography.display_family
    )


def nearest_headline_font(
    source: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    prefer_family: str | None = None,
) -> dict[str, Any]:
    """Closest eligible font to ``source`` by width, x-height, cap height and stem weight.

    Fonts compatible with ``prefer_family`` are tried first so the replacement keeps the
    Cover Lab family's voice; ties break on title for a stable pick.
    """
    src = font_metrics(str(source["local_file_path"]))
    eligible = [c for c in candidates if c.get("title") != source.get("title") and headline_font_verdict(c)[0]]
    if not eligible:
        raise ValueError("no eligible headline font in the pool")
    if prefer_family:
        preferred = [c for c in eligible if prefer_family in str(c.get("compatible_families") or "")]
        eligible = preferred or eligible

    def distance(rec: dict[str, Any]) -> tuple[float, str]:
        m = font_metrics(str(rec["local_file_path"]))
        d = (
            ((m["width_ratio"] - src["width_ratio"]) / 0.05) ** 2
            + ((m["x_height_ratio"] - src["x_height_ratio"]) / 0.05) ** 2
            + ((m["cap_height_ratio"] - src["cap_height_ratio"]) / 0.05) ** 2
            + ((m["stem_ratio"] - src["stem_ratio"]) / 0.02) ** 2
        )
        return d, str(rec.get("title") or "")

    return min(eligible, key=distance)
