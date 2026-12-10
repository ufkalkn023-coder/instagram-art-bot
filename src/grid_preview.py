"""Instagram 3x3 / 3x6 profile grid preview renderer and feed diversity evaluator."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from src.carousel_design import MULTI_WORK_COVERS, PALETTES, is_dark_palette

_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")


def _load_rgb(source: Image.Image | Path | str) -> Image.Image:
    if isinstance(source, Image.Image):
        return source.convert("RGB")
    with Image.open(source) as opened:
        return opened.convert("RGB")


def _center_crop_3_4(image: Image.Image, *, cell_w: int, cell_h: int) -> Image.Image:
    """Apply realistic Instagram 3:4 profile grid center-crop and resize cleanly."""
    w, h = image.size
    if w <= 0 or h <= 0:
        raise ValueError("Cover image dimensions must be positive")
    target_ratio = cell_w / cell_h
    src_ratio = w / h
    if src_ratio > target_ratio:
        crop_w = max(1, round(h * target_ratio))
        x0 = max(0, (w - crop_w) // 2)
        cropped = image.crop((x0, 0, min(w, x0 + crop_w), h))
    elif src_ratio < target_ratio:
        crop_h = max(1, round(w / target_ratio))
        y0 = max(0, (h - crop_h) // 2)
        cropped = image.crop((0, y0, w, min(h, y0 + crop_h)))
    else:
        cropped = image
    return cropped.resize((cell_w, cell_h), Image.Resampling.LANCZOS)


def render_instagram_grid(
    cover_images: Sequence[Image.Image | Path],
    *,
    cols: int = 3,
    rows: int = 3,
    cell_size: int = 360,
    gap: int = 6,
    background: tuple[int, int, int] = (255, 255, 255),
) -> Image.Image:
    """Render an Instagram 3:4 profile grid preview (e.g. 3x3 or 3x6) from 4:5 cover slides."""
    if cols <= 0 or rows <= 0 or cell_size <= 0 or gap < 0:
        raise ValueError("Grid dimensions must be positive and gap must be non-negative")

    cell_w = cell_size
    cell_h = round(cell_size * 4 / 3)
    total_w = cols * cell_w + (cols - 1) * gap
    total_h = rows * cell_h + (rows - 1) * gap

    grid = Image.new("RGB", (total_w, total_h), background)
    max_slots = cols * rows
    for idx, item in enumerate(cover_images[:max_slots]):
        r, c = divmod(idx, cols)
        x = c * (cell_w + gap)
        y = r * (cell_h + gap)
        tile = _center_crop_3_4(_load_rgb(item), cell_w=cell_w, cell_h=cell_h)
        grid.paste(tile, (x, y))
    return grid


@dataclass(frozen=True)
class GridDiversityReport:
    post_count: int
    is_diverse: bool
    score: float
    adjacent_cover_repeats: int
    vertical_cover_repeats: int
    max_cover_streak: int
    max_palette_streak: int
    light_count: int
    dark_count: int
    light_dark_ratio: float
    single_work_covers: int
    multi_work_covers: int
    unique_cover_families: int
    unique_palettes: int
    unique_categories: int
    unique_artists: int
    unique_periods: int
    warnings: tuple[str, ...]


def _extract_cover(post: dict) -> str:
    return str(post.get("cover_family") or post.get("cover_template") or post.get("template") or "unknown").strip()


def _extract_palette(post: dict) -> str:
    raw = str(post.get("palette") or "warm_ivory").strip()
    if raw == "light":
        return "warm_ivory"
    if raw == "dark":
        return "charcoal"
    return raw


def _extract_category(post: dict) -> str:
    return str(
        post.get("category")
        or post.get("family_id")
        or post.get("editorial_family")
        or post.get("family")
        or ""
    ).strip()


def _extract_artists(post: dict) -> set[str]:
    found: set[str] = set()
    if isinstance(post.get("artist"), str) and post["artist"].strip():
        found.add(post["artist"].strip().lower())
    for item in post.get("artists") or ():
        if isinstance(item, str) and item.strip():
            found.add(item.strip().lower())
    for work in post.get("artworks") or ():
        if isinstance(work, dict) and isinstance(work.get("artist"), str) and work["artist"].strip():
            found.add(work["artist"].strip().lower())
    return found


def _extract_periods(post: dict) -> set[str]:
    found: set[str] = set()
    for key in ("period", "century", "era"):
        val = post.get(key)
        if isinstance(val, str) and val.strip():
            found.add(val.strip().lower())
    year_val = post.get("year")
    if year_val is not None:
        for match in _YEAR_RE.findall(str(year_val)):
            found.add(f"{int(match) // 100 + 1}c")
    for work in post.get("artworks") or ():
        if isinstance(work, dict) and work.get("year") is not None:
            for match in _YEAR_RE.findall(str(work["year"])):
                found.add(f"{int(match) // 100 + 1}c")
    return found


def _max_streak(values: Sequence[str]) -> int:
    if not values:
        return 0
    best = 1
    current = 1
    for prev, curr in zip(values, values[1:]):
        if curr == prev:
            current += 1
            best = max(best, current)
        else:
            current = 1
    return best


def evaluate_grid_diversity(posts: Sequence[dict]) -> GridDiversityReport:
    """Evaluate visual and curatorial diversity across a sequence of carousel posts in grid order."""
    count = len(posts)
    if count == 0:
        return GridDiversityReport(
            post_count=0,
            is_diverse=True,
            score=100.0,
            adjacent_cover_repeats=0,
            vertical_cover_repeats=0,
            max_cover_streak=0,
            max_palette_streak=0,
            light_count=0,
            dark_count=0,
            light_dark_ratio=0.5,
            single_work_covers=0,
            multi_work_covers=0,
            unique_cover_families=0,
            unique_palettes=0,
            unique_categories=0,
            unique_artists=0,
            unique_periods=0,
            warnings=(),
        )

    covers = [_extract_cover(p) for p in posts]
    palettes = [_extract_palette(p) for p in posts]
    categories = [c for c in (_extract_category(p) for p in posts) if c]

    adjacent_cover_repeats = sum(1 for a, b in zip(covers, covers[1:]) if a == b)
    vertical_cover_repeats = sum(1 for idx in range(3, count) if covers[idx] == covers[idx - 3])
    max_cover_streak = _max_streak(covers)
    max_palette_streak = _max_streak(palettes)

    dark_count = sum(1 for p in palettes if p in PALETTES and is_dark_palette(p))
    light_count = count - dark_count
    light_dark_ratio = round(light_count / count, 3)

    multi_work_covers = sum(1 for c in covers if c in MULTI_WORK_COVERS)
    single_work_covers = count - multi_work_covers

    all_artists: set[str] = set()
    all_periods: set[str] = set()
    for p in posts:
        all_artists.update(_extract_artists(p))
        all_periods.update(_extract_periods(p))

    warnings: list[str] = []
    score = 100.0

    if adjacent_cover_repeats > 0:
        warnings.append(f"Adjacent cover family repeat detected ({adjacent_cover_repeats}x).")
        score -= min(40.0, adjacent_cover_repeats * 15.0)
    if vertical_cover_repeats > 0:
        warnings.append(f"Vertical grid neighbor cover repeat detected ({vertical_cover_repeats}x).")
        score -= min(15.0, vertical_cover_repeats * 5.0)
    if max_palette_streak >= 3:
        warnings.append(f"Consecutive palette streak of {max_palette_streak} posts.")
        score -= min(20.0, (max_palette_streak - 2) * 10.0)
    if count >= 5 and (light_dark_ratio > 0.85 or light_dark_ratio < 0.15):
        warnings.append(
            f"Imbalanced light/dark palette mix ({light_count} light vs {dark_count} dark)."
        )
        score -= 12.0
    if count >= 5 and (single_work_covers == 0 or multi_work_covers == 0):
        warnings.append(
            f"Cover composition mix lacks variety ({single_work_covers} single vs {multi_work_covers} multi-work)."
        )
        score -= 10.0
    if count >= 4 and categories and len(set(categories)) < min(3, count):
        warnings.append(f"Low category diversity ({len(set(categories))} unique across {count} posts).")
        score -= 10.0

    score = max(0.0, round(score, 1))
    is_diverse = count <= 1 or (adjacent_cover_repeats == 0 and max_palette_streak <= 2 and score >= 70.0)

    return GridDiversityReport(
        post_count=count,
        is_diverse=is_diverse,
        score=score,
        adjacent_cover_repeats=adjacent_cover_repeats,
        vertical_cover_repeats=vertical_cover_repeats,
        max_cover_streak=max_cover_streak,
        max_palette_streak=max_palette_streak,
        light_count=light_count,
        dark_count=dark_count,
        light_dark_ratio=light_dark_ratio,
        single_work_covers=single_work_covers,
        multi_work_covers=multi_work_covers,
        unique_cover_families=len(set(covers)),
        unique_palettes=len(set(palettes)),
        unique_categories=len(set(categories)),
        unique_artists=len(all_artists),
        unique_periods=len(all_periods),
        warnings=tuple(warnings),
    )
