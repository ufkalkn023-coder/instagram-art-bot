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
    }


def headline_font_verdict(record: dict[str, Any]) -> tuple[bool, str]:
    """Return (eligible, reason) for one design-library font record."""
    category = font_category(record).lower()
    if category in {"serif", "monospace"}:
        return False, category
    if category != "sans serif":
        return False, "not_sans_serif"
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
    return True, "ok"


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
