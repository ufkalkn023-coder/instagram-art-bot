"""Slide rendering helpers used by the Carousel Studio service."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

from src.image_cache_policy import load_working_rgb
from PIL import Image

from src.carousel_design import (
    ARTFOLIO_COVER_PALETTES,
    CoverTemplate,
    PaletteMode,
    SlideStyle,
    render_artwork_slide,
    render_cover_slide,
)
from src.studio.common import (
    StudioError,
)
from src.studio.editorial_inner import editorial_slides_enabled, render_inner_slides


def _validate_cover_image_file(path: Path) -> None:
    if not path.is_file():
        raise StudioError(409, "Önceki kapak görseli bulunamadı. Mevcut kapak korundu.")
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
    except Exception as error:
        raise StudioError(
            422,
            "Önceki kapak görseli geçersiz veya bozuk. Mevcut kapak korundu.",
        ) from error



def _cover_kwargs_from_topic(topic: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(topic, dict) or not topic:
        return {}
    kwargs: dict[str, Any] = {}
    criteria = topic.get("selection_criteria") or {}
    if isinstance(criteria, dict):
        exact_year = criteria.get("exact_year")
        year_range = criteria.get("year_range")
        if exact_year is not None:
            kwargs["year_label"] = str(exact_year)
        elif isinstance(year_range, (list, tuple)) and len(year_range) == 2:
            kwargs["year_label"] = f"{year_range[0]} - {year_range[1]}"
    return kwargs


def _review_cover_style(package: dict[str, Any]) -> tuple[str, str] | None:
    if package.get("status") != "draft" or not package.get("cover_artwork"):
        return None
    current = package.get("cover_template")
    if current not in ARTFOLIO_COVER_PALETTES:
        return None
    alternative = "classic_dark" if current == "bold_accent" else "bold_accent"
    return alternative, ARTFOLIO_COVER_PALETTES[alternative][0]


def _render_slides_into(
    artworks: list[dict[str, Any]],
    *,
    headline: str,
    cover_template: CoverTemplate,
    palette: PaletteMode,
    handle: str,
    target_dir: Path,
    slide_style: SlideStyle = "auto",
    topic: dict[str, Any] | None = None,
    cover_artwork: dict[str, Any] | None = None,
    cover_palette: PaletteMode | None = None,
    existing_slides_dir: Path | None = None,
    render_cover: bool = True,
    render_inner_indices: set[int] | None = None,
    per_slide_styles: dict[int, SlideStyle] | None = None,
    editorial_slides: bool | None = None,
    inner_slides_out: dict[str, Any] | None = None,
    previous_inner_slides: dict[str, Any] | None = None,
    recent_inner_designs: dict[str, int] | None = None,
) -> list[str]:
    """Render the cover and inner slides into ``target_dir`` and return the slide file names.

    Inner slides come from the editorial slide library unless the flag is off
    (``editorial_slides`` > ``ARTFOLIO_EDITORIAL_SLIDES`` > config); the per-slide record
    (designs, roles, QA, fallbacks) is written into ``inner_slides_out``. With the flag off
    the legacy Pillow inner slides are drawn exactly as before and nothing is recorded.
    """
    if cover_template in ARTFOLIO_COVER_PALETTES:
        if cover_artwork is None:
            raise StudioError(400, "Artfolio cover modes require a separate cover artwork.")
        cover_image_path = cover_artwork.get("image_path") or cover_artwork.get("path")
        if not cover_image_path:
            raise StudioError(400, "Cover artwork is missing image_path.")
        cover_path = Path(cover_image_path).resolve()
        for artwork in artworks:
            image_path = artwork.get("image_path") or artwork.get("path")
            if not image_path:
                raise StudioError(400, "Inner artwork is missing image_path.")
            inner_path = Path(image_path).resolve()
            if cover_path == inner_path or (
                cover_path.stat().st_size == inner_path.stat().st_size
                and cover_path.read_bytes() == inner_path.read_bytes()
            ):
                raise StudioError(400, "The cover image cannot appear on an inner slide.")
    target_dir.mkdir(parents=True, exist_ok=True)
    slide_names: list[str] = []

    cover_name = "slide_01_cover.jpg"
    existing_cover = (existing_slides_dir / cover_name) if existing_slides_dir else None
    if not render_cover and existing_cover is not None and existing_cover.is_file():
        shutil.copy2(existing_cover, target_dir / cover_name)
    else:
        cover_kwargs = _cover_kwargs_from_topic(topic)
        if cover_artwork is not None:
            cover_kwargs["subtitle"] = f"{len(artworks) + 1} works in this selection"
        cover_image = render_cover_slide(
            [cover_artwork] if cover_artwork is not None else artworks,
            headline,
            template=cover_template,
            palette=cover_palette or palette,
            handle=handle,
            **cover_kwargs,
        )
        cover_image.save(target_dir / cover_name, format="JPEG", quality=92, optimize=True)
    slide_names.append(cover_name)

    total_artworks = len(artworks)

    def render_legacy(art_idx: int) -> None:
        artwork = artworks[art_idx - 1]
        image_path = artwork.get("image_path") or artwork.get("path")
        if not image_path:
            raise StudioError(400, f"Artwork {art_idx} is missing image_path.")
        rgb_image = load_working_rgb(image_path)
        effective_style: SlideStyle = (
            per_slide_styles[art_idx]
            if per_slide_styles and art_idx in per_slide_styles
            else slide_style
        )
        context_note = str(artwork.get("inclusion_reason_en") or "").strip() or None
        rendered = render_artwork_slide(
            artwork,
            rgb_image,
            palette=palette,
            slide_style=effective_style,
            context_note=context_note if cover_artwork is None else None,
            slide_number_label=f"{art_idx}/{total_artworks}" if cover_artwork is None else None,
        )
        rendered.save(target_dir / f"slide_{art_idx + 1:02d}.jpg", format="JPEG", quality=92, optimize=True)

    to_render: list[int] = []
    for art_idx, artwork in enumerate(artworks, start=1):
        slide_name = f"slide_{art_idx + 1:02d}.jpg"
        existing_slide = (existing_slides_dir / slide_name) if existing_slides_dir else None
        should_render = render_inner_indices is None or art_idx in render_inner_indices
        if not should_render and existing_slide is not None and existing_slide.is_file():
            shutil.copy2(existing_slide, target_dir / slide_name)
        else:
            if not (artwork.get("image_path") or artwork.get("path")):
                raise StudioError(400, f"Artwork {art_idx} is missing image_path.")
            to_render.append(art_idx)
        slide_names.append(slide_name)

    if not editorial_slides_enabled(editorial_slides):
        for art_idx in to_render:
            render_legacy(art_idx)
        return slide_names
    if not to_render:  # cover-only change: inner slides were copied, their record stays
        if inner_slides_out is not None and previous_inner_slides:
            inner_slides_out.clear()
            inner_slides_out.update(copy.deepcopy(previous_inner_slides))
        return slide_names

    report = render_inner_slides(
        artworks,
        slide_names=slide_names[1:],
        target_dir=target_dir,
        render_indices=set(to_render),
        legacy_indices={i for i in to_render if per_slide_styles and i in per_slide_styles},
        legacy_render=render_legacy,
        cover_artwork=cover_artwork,
        topic=topic,
        headline=headline,
        previous=previous_inner_slides,
        recent=recent_inner_designs,
    )
    if inner_slides_out is not None:
        inner_slides_out.clear()
        inner_slides_out.update(report)
    return slide_names
