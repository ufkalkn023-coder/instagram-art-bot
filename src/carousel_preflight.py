"""Strict publish preflight gate for Artfolio 4:5 editorial carousels."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from src.carousel_caption import MAX_CAPTION_CHARS
from src.carousel_copy import find_em_dash_or_slop_violations

EXPECTED_SLIDE_WIDTH = 1080
EXPECTED_SLIDE_HEIGHT = 1350
MIN_CAROUSEL_ARTWORKS = 3
MAX_CAROUSEL_ARTWORKS = 7
MIN_CAROUSEL_SLIDES = MIN_CAROUSEL_ARTWORKS + 1
MAX_CAROUSEL_SLIDES = MAX_CAROUSEL_ARTWORKS + 1


@dataclass(frozen=True)
class PreflightResult:
    """Result of the strict carousel preflight validation gate."""

    passed: bool
    errors: tuple[str, ...] = ()
    slide_count: int = 0
    artwork_count: int = 0
    caption_length: int = 0


def _norm(value: object) -> str:
    return " ".join(str(value or "").replace("\u2014", "-").split()).casefold()


def _extract_artwork_id(artwork: Mapping[str, object]) -> str:
    for key in ("artwork_id", "canonical_id", "id"):
        val = artwork.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _validate_slide_image(path: Path, index: int) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        errors.append(f"slide_missing:{index}:{path.name}")
        return errors
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
            width, height = img.size
    except Exception:
        errors.append(f"slide_corrupt:{index}:{path.name}")
        return errors

    if (width, height) != (EXPECTED_SLIDE_WIDTH, EXPECTED_SLIDE_HEIGHT):
        errors.append(
            f"slide_wrong_dimensions:{index}:{width}x{height}!=1080x1350"
        )
    return errors


def _validate_ordered_credits(
    caption: str, artworks: Sequence[Mapping[str, object]]
) -> list[str]:
    errors: list[str] = []
    lines = [_norm(line) for line in caption.splitlines() if line.strip()]
    match_indices: list[int | None] = []
    search_from = 0

    extracted_fields: list[dict[str, str]] = []
    for idx, artwork in enumerate(artworks, start=1):
        fields = {
            "artist": _norm(artwork.get("artist")),
            "title": _norm(artwork.get("title")),
            "year": _norm(artwork.get("year") or artwork.get("date")),
            "medium": _norm(artwork.get("medium")),
            "museum": _norm(
                artwork.get("museum")
                or artwork.get("institution")
                or artwork.get("source")
            ),
        }
        extracted_fields.append(fields)

        missing_meta = [name for name, value in fields.items() if not value]
        for field_name in missing_meta:
            errors.append(f"missing_credit_metadata:{idx}:{field_name}")

        title = fields["title"]
        artist = fields["artist"]
        if not title:
            match_indices.append(None)
            continue

        found_idx: int | None = None
        if artist:
            for line_idx in range(search_from, len(lines)):
                if title in lines[line_idx] and artist in lines[line_idx]:
                    found_idx = line_idx
                    break
        if found_idx is None:
            for line_idx in range(search_from, len(lines)):
                if title in lines[line_idx]:
                    found_idx = line_idx
                    break

        if found_idx is None:
            errors.append(f"missing_or_out_of_order_credit:{idx}:title")
            match_indices.append(None)
        else:
            match_indices.append(found_idx)
            search_from = found_idx + 1

    for i, start_idx in enumerate(match_indices):
        if start_idx is None:
            continue
        next_start = next(
            (m for m in match_indices[i + 1 :] if m is not None),
            min(len(lines), start_idx + 2),
        )
        end_idx = max(start_idx + 1, next_start)
        credit_block = " ".join(lines[start_idx:end_idx])
        for field_name, expected in extracted_fields[i].items():
            if expected and expected not in credit_block:
                errors.append(f"missing_credit_field:{i + 1}:{field_name}")

    return errors


def run_carousel_preflight(
    slide_paths: Sequence[Path],
    caption: str,
    artworks: Sequence[dict],
    published_ids: set[str],
) -> PreflightResult:
    """Validate rendered carousel slides, caption copy, credits, and publication history."""
    errors: list[str] = []
    artwork_count = len(artworks)
    slide_count = len(slide_paths)
    caption_text = str(caption or "")

    # 1. Slide & artwork count bounds (4-8 total slides: 1 cover + 3-7 artworks)
    if not (MIN_CAROUSEL_ARTWORKS <= artwork_count <= MAX_CAROUSEL_ARTWORKS):
        errors.append(
            f"artwork_count_out_of_range:{artwork_count} "
            f"(expected {MIN_CAROUSEL_ARTWORKS}-{MAX_CAROUSEL_ARTWORKS})"
        )
    if not (MIN_CAROUSEL_SLIDES <= slide_count <= MAX_CAROUSEL_SLIDES):
        errors.append(
            f"slide_count_out_of_range:{slide_count} "
            f"(expected {MIN_CAROUSEL_SLIDES}-{MAX_CAROUSEL_SLIDES})"
        )
    if slide_count != artwork_count + 1:
        errors.append(
            f"slide_count_mismatch:slides={slide_count},expected={artwork_count + 1}"
        )

    # 2. Image integrity & exact 1080x1350 (4:5) dimensions
    for idx, slide_path in enumerate(slide_paths, start=1):
        errors.extend(_validate_slide_image(Path(slide_path), idx))

    # 3. Zero em-dash & zero AI-slop violations (reusing src/carousel_copy.py)
    errors.extend(find_em_dash_or_slop_violations(caption_text))

    # 4. Zero previously published artwork IDs & zero duplicates within the carousel
    normalized_published = {str(pid).strip() for pid in published_ids if str(pid).strip()}
    seen_ids: set[str] = set()
    for idx, artwork in enumerate(artworks, start=1):
        aid = _extract_artwork_id(artwork)
        if not aid:
            errors.append(f"missing_artwork_id:{idx}")
            continue
        if aid in normalized_published:
            errors.append(f"already_published_artwork:{aid}")
        if aid in seen_ids:
            errors.append(f"duplicate_artwork_in_carousel:{aid}")
        seen_ids.add(aid)

    # 5. Caption length <= 2200 & complete museum credits in exact slide order
    if not caption_text.strip():
        errors.append("caption_empty")
    if len(caption_text) > MAX_CAPTION_CHARS:
        errors.append(f"caption_too_long:{len(caption_text)}>{MAX_CAPTION_CHARS}")
    if artworks and caption_text.strip():
        errors.extend(_validate_ordered_credits(caption_text, artworks))

    return PreflightResult(
        passed=not errors,
        errors=tuple(errors),
        slide_count=slide_count,
        artwork_count=artwork_count,
        caption_length=len(caption_text),
    )
