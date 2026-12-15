"""Strict publish preflight gate for Artfolio 4:5 editorial carousels."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from src.artwork_metadata import display_artist_name, display_medium, display_title
from src.carousel_caption import MAX_CAPTION_CHARS, format_ordered_museum_credits
from src.carousel_policy import INSTAGRAM_API_MAX_CAROUSEL_ITEMS, MAX_FEATURED_WORKS
from src.info_slides import count_info_slides
from src.carousel_copy import find_em_dash_or_slop_violations, find_surface_safety_violations

EXPECTED_SLIDE_WIDTH = 1080
EXPECTED_SLIDE_HEIGHT = 1350
MIN_CAROUSEL_ARTWORKS = 3
MAX_CAROUSEL_ARTWORKS = MAX_FEATURED_WORKS  # cover slide + up to 9 works (src/carousel_policy.py)
MIN_CAROUSEL_SLIDES = MIN_CAROUSEL_ARTWORKS + 1
MAX_CAROUSEL_SLIDES = INSTAGRAM_API_MAX_CAROUSEL_ITEMS  # cover + works + info slides
_CREDIT_LINE_RE = re.compile(r"^\s*(\d+)\.\s+")
_COVER_CREDIT_LINE_RE = re.compile(r"^\s*Cover:\s*(.+)$", re.IGNORECASE)


@dataclass(frozen=True)
class PreflightResult:
    """Result of the strict carousel preflight validation gate."""

    passed: bool
    errors: tuple[str, ...] = ()
    slide_count: int = 0
    artwork_count: int = 0
    caption_length: int = 0


# Commas too: K7 shows a museum title's em-dash as ", " while older captions printed " - ".
_DASH_RUN_RE = re.compile(r"\s*[-\u2013\u2014,]\s*")


def _norm(value: object) -> str:
    # Viewer copy turns "Gold\u2014Southampton" into "Gold - Southampton" (zero em-dashes),
    # so every dash with its surrounding spaces compares as one hyphen.
    text = " ".join(str(value or "").split())
    return _DASH_RUN_RE.sub("-", text).casefold()


def _extract_artwork_ids(artwork: Mapping[str, object]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for key in ("artwork_id", "canonical_id", "id"):
        val = artwork.get(key)
        if val is not None:
            cleaned = str(val).strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                ids.append(cleaned)
    return ids


def _extract_artwork_id(artwork: Mapping[str, object]) -> str:
    ids = _extract_artwork_ids(artwork)
    return ids[0] if ids else ""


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


def _locate_credits_lines(
    raw_lines: Sequence[str], artwork_count: int
) -> tuple[int, int] | None:
    """Locate the numbered 1..N museum credits block inside caption lines."""
    if artwork_count <= 0 or not raw_lines:
        return None

    starts: list[int] = []
    for idx, line in enumerate(raw_lines):
        match = _CREDIT_LINE_RE.match(line)
        if match and int(match.group(1)) == 1:
            starts.append(idx)
    if not starts:
        return None

    best_span: tuple[int, int] | None = None
    best_score = -1

    for start_idx in starts:
        matched_nums: set[int] = {1}
        highest_num = 1
        last_idx = start_idx
        for j in range(start_idx + 1, len(raw_lines)):
            line = raw_lines[j]
            stripped = line.strip()
            if not stripped:
                # Continue only if the next non-blank line continues the numbered credit sequence.
                next_line = next(
                    (raw_lines[k] for k in range(j + 1, len(raw_lines)) if raw_lines[k].strip()),
                    None,
                )
                next_match = _CREDIT_LINE_RE.match(next_line) if next_line is not None else None
                if next_match and highest_num < int(next_match.group(1)) <= artwork_count:
                    continue
                break

            match = _CREDIT_LINE_RE.match(line)
            if match:
                num = int(match.group(1))
                if num == 1:
                    break
                if 1 < num <= artwork_count:
                    matched_nums.add(num)
                    highest_num = max(highest_num, num)
                    last_idx = j
                else:
                    break
            else:
                if stripped.lstrip().startswith("#"):
                    break
                if highest_num >= artwork_count:
                    # Allow at most an indented museum continuation line after the final credit.
                    if line.startswith((" ", "\t")):
                        last_idx = j
                    break
                last_idx = j

        score = len(matched_nums)
        if score >= best_score:
            best_score = score
            best_span = (start_idx, last_idx + 1)

    return best_span


def _expected_cover_credit_norms(cover_artwork: Mapping[str, object]) -> set[str]:
    candidates: set[str] = set()
    primary = format_ordered_museum_credits([cover_artwork]).removeprefix("1. ").strip()
    if primary:
        candidates.add(_norm(primary))
    institution = str(cover_artwork.get("institution") or "").strip()
    if institution and not str(cover_artwork.get("museum") or "").strip():
        with_institution = (
            format_ordered_museum_credits([{**cover_artwork, "museum": institution}])
            .removeprefix("1. ")
            .strip()
        )
        if with_institution:
            candidates.add(_norm(with_institution))
    return candidates


def _extract_non_credit_caption(
    caption: str,
    artwork_count: int,
    *,
    cover_artwork: Mapping[str, object] | None = None,
) -> str:
    raw_lines = caption.splitlines()
    span = _locate_credits_lines(raw_lines, artwork_count)
    if span is None:
        remaining = list(raw_lines)
    else:
        start_idx, end_idx = span
        remaining = [*raw_lines[:start_idx], *raw_lines[end_idx:]]

    if cover_artwork is not None:
        expected_cover = _expected_cover_credit_norms(cover_artwork)
        if expected_cover:
            filtered: list[str] = []
            removed_cover = False
            for line in remaining:
                if not removed_cover:
                    match = _COVER_CREDIT_LINE_RE.match(line)
                    if match and _norm(match.group(1)) in expected_cover:
                        removed_cover = True
                        continue
                filtered.append(line)
            remaining = filtered

    return "\n".join(remaining)


def _validate_ordered_credits(
    caption: str, artworks: Sequence[Mapping[str, object]]
) -> list[str]:
    errors: list[str] = []
    raw_lines = caption.splitlines()
    span = _locate_credits_lines(raw_lines, len(artworks))
    credit_raw_lines = raw_lines[span[0] : span[1]] if span is not None else []
    lines = [_norm(line) for line in credit_raw_lines if line.strip()]
    match_indices: list[int | None] = []
    search_from = 0

    extracted_fields: list[dict[str, str]] = []
    for idx, artwork in enumerate(artworks, start=1):
        fields = {
            # Credits print the viewer-facing forms (catalogue notes removed, Dutch media
            # translated); the raw museum record is compared through the same cleaners.
            "artist": _norm(display_artist_name(artwork.get("artist"))),
            "title": _norm(display_title(artwork.get("title"))),
            "year": _norm(artwork.get("year") or artwork.get("date")),
            "medium": _norm(display_medium(artwork.get("medium"))),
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

        if span is None:
            errors.append(f"missing_or_out_of_order_credit:{idx}:title")
            match_indices.append(None)
            continue

        title = fields["title"]
        artist = fields["artist"]
        if not title:
            match_indices.append(None)
            continue
        # Packages written before Phase 10 credit the full museum title; newer ones the
        # shortened viewer title (display_title). Either names the work.
        titles = tuple(dict.fromkeys((title, _norm(artwork.get("title")))))

        found_idx: int | None = None
        if artist:
            for line_idx in range(search_from, len(lines)):
                if any(t in lines[line_idx] for t in titles) and artist in lines[line_idx]:
                    found_idx = line_idx
                    break
        if found_idx is None:
            for line_idx in range(search_from, len(lines)):
                if any(t in lines[line_idx] for t in titles):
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
        raw = artworks[i]
        legacy = {  # credit forms written before Phase 10 (raw title / artist record)
            "title": _norm(raw.get("title")),
            "artist": _norm(raw.get("artist")),
        }
        for field_name, expected in extracted_fields[i].items():
            if expected and expected not in credit_block and not (
                legacy.get(field_name) and legacy[field_name] in credit_block
            ):
                errors.append(f"missing_credit_field:{i + 1}:{field_name}")

    return errors


def run_carousel_preflight(
    slide_paths: Sequence[Path],
    caption: str,
    artworks: Sequence[dict],
    published_ids: set[str],
    *,
    cover_artwork: Mapping[str, object] | None = None,
    info_slide_count: int | None = None,
) -> PreflightResult:
    """Validate rendered carousel slides, caption copy, credits, and publication history.

    ``info_slide_count``: slides that show no artwork (src/info_slides.py); by default they are
    counted from the slide file names, which is how Studio names them.
    """
    errors: list[str] = []
    artwork_count = len(artworks)
    slide_count = len(slide_paths)
    info_count = count_info_slides(slide_paths) if info_slide_count is None else int(info_slide_count)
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
    if slide_count != artwork_count + 1 + info_count:
        errors.append(
            f"slide_count_mismatch:slides={slide_count},expected={artwork_count + 1 + info_count}"
        )

    # 2. Image integrity & exact 1080x1350 (4:5) dimensions
    for idx, slide_path in enumerate(slide_paths, start=1):
        errors.extend(_validate_slide_image(Path(slide_path), idx))

    # 3. Full-caption surface checks (em-dash/watermarks/URLs) + scoped editorial AI-slop check
    editorial_caption_text = _extract_non_credit_caption(
        caption_text, artwork_count, cover_artwork=cover_artwork
    )
    for violation in (
        *find_surface_safety_violations(caption_text),
        *find_em_dash_or_slop_violations(editorial_caption_text),
    ):
        if violation not in errors:
            errors.append(violation)

    # 4. Zero previously published artwork IDs & zero duplicates within the carousel
    normalized_published = {str(pid).strip() for pid in published_ids if str(pid).strip()}
    seen_ids: set[str] = set()
    id_check_artworks: list[Mapping[str, object]] = (
        [cover_artwork, *artworks] if cover_artwork is not None else list(artworks)
    )
    for idx, artwork in enumerate(id_check_artworks, start=1):
        artwork_ids = _extract_artwork_ids(artwork)
        if not artwork_ids:
            errors.append(f"missing_artwork_id:{idx}")
            continue
        for aid in artwork_ids:
            if aid in normalized_published:
                errors.append(f"already_published_artwork:{aid}")
            if aid in seen_ids:
                errors.append(f"duplicate_artwork_in_carousel:{aid}")
        seen_ids.update(artwork_ids)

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
