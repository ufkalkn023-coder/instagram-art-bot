"""Independent Editorial Quality Gate (12-check rubric) orthogonal to Technical Preflight."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from src.carousel_caption import MAX_CAPTION_CHARS
from src.carousel_copy import (
    find_em_dash_or_slop_violations,
    find_surface_safety_violations,
    is_mechanical_catalogue_caption,
)
from src.carousel_design import ARTFOLIO_COVER_PALETTES
from src.cover_headline_editor import is_portable_generic_headline
from src.carousel_preflight import (
    EXPECTED_SLIDE_HEIGHT,
    EXPECTED_SLIDE_WIDTH,
    _extract_non_credit_caption,
)
from src.curatorial_selector import (
    MIN_HIGH_RES_SHORT_EDGE,
    is_public_domain_candidate,
    matches_artist_criteria,
    matches_exact_year,
    matches_year_range,
    parse_exact_year,
)
from src.curatorial_topics import (
    V2_COVER_FAMILIES,
    V2_PALETTES,
    is_generic_catalogue_title,
    score_topic_candidate,
)
from src.editorial_memory import check_repetition
from src.museum_pool import VERIFIED_RIGHTS_STATUSES

MIN_CURATORIAL_ARTWORKS = 3
MAX_HEADLINE_WORDS = 10
MAX_HEADLINE_CHARS = 72
TOPIC_SCORE_THRESHOLD = 80

KNOWN_COVER_FAMILIES: frozenset[str] = frozenset(
    {
        *V2_COVER_FAMILIES,
        *ARTFOLIO_COVER_PALETTES,
        "hero_triptych",
        "single_editorial",
        "split_duo",
    }
)
KNOWN_PALETTES: frozenset[str] = frozenset(
    {
        *V2_PALETTES,
        "light",
        "dark",
    }
)

CRITICAL_CHECKS: tuple[str, ...] = (
    "topic_interest",
    "headline_specificity",
    "artwork_topic_relevance",
    "curatorial_cohesion",
    "historical_grounding",
    "caption_originality",
    "repetition_clear",
    "rights_verified",
)

CHECK_WEIGHTS: dict[str, int] = {
    "topic_interest": 10,
    "headline_specificity": 8,
    "artwork_topic_relevance": 12,
    "curatorial_cohesion": 8,
    "visual_quality": 8,
    "mobile_legibility": 6,
    "non_random_collection": 8,
    "historical_grounding": 10,
    "caption_originality": 10,
    "repetition_clear": 8,
    "rights_verified": 8,
    "viewer_value": 4,
}

_SPECULATIVE_CAUSALITY_RE = re.compile(
    r"\b(?:"
    r"proves\s+(?:that\s+)?the\s+artist\s+(?:felt|was|had|wanted)|"
    r"secretly\s+symboli[sz]es?|"
    r"secretly\s+encodes?|"
    r"undoubtedly\s+felt|"
    r"the\s+artist\s+intended\s+to\s+(?:show|prove|express)|"
    r"was\s+definitely\s+(?:depressed|heartbroken|grieving|in\s+love)"
    r")\b",
    re.IGNORECASE,
)

_APPROX_OR_RANGE_DATE_RE = re.compile(
    r"(?:\bca\.?\b|\bc\.?\s*\d|\bcirca\b|\babout\b|\bapprox\.?\b|\bprobably\b|"
    r"\bbefore\b|\bafter\b|\bearly\b|\bmid\b|\blate\b|\bcentury\b|\bcenturies\b|\?|"
    r"\b\d{4}\s*[-–—/]\s*\d{2,4}\b|\b\d{4}s\b)",
    re.IGNORECASE,
)

_RESTRICTED_RIGHTS_RE = re.compile(
    r"(?:in\s+copyright|all\s+rights\s+reserved|copyright\s+protected|permission\s+required|©|\brestricted\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EditorialQualityReport:
    """Result of the 12-check Editorial Quality Gate."""

    passed: bool
    ready_for_publish: bool
    score: int
    checks: dict[str, bool] = field(default_factory=dict)
    blocking_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "ready_for_publish": self.ready_for_publish,
            "score": self.score,
            "checks": dict(self.checks),
            "blocking_reasons": list(self.blocking_reasons),
            "warnings": list(self.warnings),
        }


def _extract_artwork_id(artwork: Mapping[str, Any]) -> str:
    for key in ("canonical_id", "artwork_id", "id"):
        val = artwork.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    src = str(artwork.get("source") or "").strip()
    sid = str(artwork.get("source_id") or "").strip()
    if src and sid:
        return f"{src}_{sid}"
    return ""


def _inclusion_reason_text(artwork: Mapping[str, Any]) -> str:
    return str(
        artwork.get("inclusion_reason_en") or artwork.get("inclusion_reason") or ""
    ).strip()


_CONFIRMED_RIGHTS_STATUSES: frozenset[str] = VERIFIED_RIGHTS_STATUSES | frozenset(
    {"CC0", "PUBLIC_DOMAIN", "OPEN_ACCESS", "PDM"}
)


def _is_rights_verified(artwork: Mapping[str, Any]) -> bool:
    if artwork.get("public_domain") is False or artwork.get("is_public_domain") is False:
        return False

    rights_status = str(artwork.get("rights_status") or "").strip().upper()
    if rights_status and rights_status not in _CONFIRMED_RIGHTS_STATUSES:
        return False

    for field_name in ("copyright_notice", "rights_text", "license"):
        text = str(artwork.get(field_name) or "").strip()
        if text and _RESTRICTED_RIGHTS_RE.search(text):
            return False

    if rights_status in _CONFIRMED_RIGHTS_STATUSES:
        return True
    if is_public_domain_candidate(artwork):
        return True
    if artwork.get("public_domain") is True:
        return True
    return False


def _validate_rendered_slide(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
            w, h = img.size
        return (w, h) == (EXPECTED_SLIDE_WIDTH, EXPECTED_SLIDE_HEIGHT)
    except Exception:
        return False


def _has_valid_artwork_visual(artwork: Mapping[str, Any]) -> bool:
    local_path = artwork.get("local_path") or artwork.get("image_path")
    image_url = str(artwork.get("image_url") or "").strip()
    w = artwork.get("image_width")
    h = artwork.get("image_height")

    if not local_path and not image_url and (w is None or h is None):
        return False

    if w is not None and h is not None:
        try:
            wi, hi = int(w), int(h)
        except (TypeError, ValueError):
            return False
        if min(wi, hi) < MIN_HIGH_RES_SHORT_EDGE:
            return False
        ratio = wi / max(1, hi)
        if ratio < 0.35 or ratio > 2.85:
            return False
    return True


def evaluate_editorial_quality(
    topic: Mapping[str, Any],
    artworks: Sequence[Mapping[str, Any]],
    caption_en: str,
    *,
    cover_family: str,
    palette: str,
    cover_headline: str | None = None,
    cover_artwork: Mapping[str, Any] | None = None,
    memory_entries: Sequence[Mapping[str, Any]] = (),
    slide_paths: Sequence[Path] = (),
    technical_preflight_passed: bool = True,
) -> EditorialQualityReport:
    """Evaluate a carousel against the 12-criterion Editorial Quality Gate.

    `ready_for_publish` is True ONLY when both `passed` and `technical_preflight_passed` are True.
    """
    title_en = str(topic.get("title_en") or "").strip()
    description_en = str(topic.get("description_en") or topic.get("description") or "").strip()
    category = str(topic.get("category") or "").strip()
    format_type = str(topic.get("format_type") or "").strip()
    criteria = topic.get("selection_criteria") or {}
    req_artist = criteria.get("artist") or topic.get("artist")
    req_exact_year = (
        criteria.get("exact_year")
        if criteria.get("exact_year") is not None
        else topic.get("exact_year")
    )
    req_year_range = criteria.get("year_range") or topic.get("year_range")

    caption_text = str(caption_en or "")
    blocking_reasons: list[str] = []
    warnings: list[str] = []

    # 1. topic_interest
    generic_title = is_generic_catalogue_title(title_en)
    topic_score = score_topic_candidate(topic, threshold=TOPIC_SCORE_THRESHOLD)
    topic_interest = bool(
        topic_score.accepted
        and topic_score.total >= TOPIC_SCORE_THRESHOLD
        and not generic_title
    )
    if not topic_interest:
        if generic_title:
            blocking_reasons.append(
                f"topic_interest: Generic catalogue title rejected ('{title_en}') / "
                "Jenerik katalog basligi reddedildi."
            )
        else:
            blocking_reasons.append(
                f"topic_interest: Topic editorial score {topic_score.total}/100 below "
                f"{TOPIC_SCORE_THRESHOLD} (vetoes: {', '.join(topic_score.veto_reasons) or 'none'}) / "
                "Konu editoryal puani esik degerinin altinda."
            )

    # 2. headline_specificity (evaluates the actual text printed on the cover)
    rendered_headline = str(cover_headline or "").strip() or title_en
    headline_words = re.findall(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*", rendered_headline)
    headline_violations = (
        find_em_dash_or_slop_violations(rendered_headline) if rendered_headline else ["empty"]
    )
    headline_portable_generic = is_portable_generic_headline(rendered_headline)
    headline_specificity = bool(
        rendered_headline
        and 1 <= len(headline_words) <= MAX_HEADLINE_WORDS
        and len(rendered_headline) <= MAX_HEADLINE_CHARS
        and not headline_portable_generic
        and "\u2014" not in rendered_headline
        and "\u2013" not in rendered_headline
        and not headline_violations
    )
    if not headline_specificity:
        blocking_reasons.append(
            f"headline_specificity: Cover headline must be work-specific, <= {MAX_HEADLINE_WORDS} words, "
            f"<= {MAX_HEADLINE_CHARS} chars, non-generic, and em-dash free / "
            "Kapak basligi esere ozgu, kisa ve em-dash icermeyen yapida olmali."
        )

    # 3. artwork_topic_relevance
    relevance_issues: list[str] = []
    if not artworks:
        relevance_issues.append("no_artworks")
    for idx, art in enumerate(artworks, start=1):
        if not _inclusion_reason_text(art):
            relevance_issues.append(f"missing_inclusion_reason:{idx}")
        if req_artist and not matches_artist_criteria(
            art.get("artist_name") or art.get("artist"), str(req_artist)
        ):
            relevance_issues.append(f"artist_mismatch:{idx}")
        if req_exact_year is not None and not matches_exact_year(art, int(req_exact_year)):
            relevance_issues.append(f"exact_year_mismatch:{idx}")
        if req_year_range and not matches_year_range(art, req_year_range):
            relevance_issues.append(f"year_range_mismatch:{idx}")
    artwork_topic_relevance = not relevance_issues
    if not artwork_topic_relevance:
        blocking_reasons.append(
            f"artwork_topic_relevance: Artworks fail topic criteria ({', '.join(relevance_issues[:5])}) / "
            "Eserler konu kriterleri veya dahil edilme gerekcesi ile tam ortusmuyor."
        )

    # 4. curatorial_cohesion
    extracted_ids = [_extract_artwork_id(art) for art in artworks]
    non_empty_ids = [aid for aid in extracted_ids if aid]
    distinct_ids_ok = len(non_empty_ids) == len(artworks) and len(set(non_empty_ids)) == len(artworks)
    all_have_reason = bool(artworks) and all(bool(_inclusion_reason_text(art)) for art in artworks)
    curatorial_cohesion = bool(
        len(artworks) >= MIN_CURATORIAL_ARTWORKS
        and distinct_ids_ok
        and all_have_reason
        and not generic_title
    )
    if not curatorial_cohesion:
        blocking_reasons.append(
            f"curatorial_cohesion: Requires >= {MIN_CURATORIAL_ARTWORKS} distinct artworks with "
            "coherent topic links / En az 3 benzersiz ve konuyla baglantili eser gerekli."
        )

    # 5. visual_quality
    slides_ok = True
    if slide_paths:
        slides_ok = all(_validate_rendered_slide(Path(p)) for p in slide_paths)
    artworks_visual_ok = bool(artworks) and all(_has_valid_artwork_visual(art) for art in artworks)
    visual_quality = bool(slides_ok and (artworks_visual_ok or bool(slide_paths)))
    if not visual_quality:
        warnings.append(
            "visual_quality: One or more artworks/slides failed resolution or 1080x1350 integrity check / "
            "Gorsel cozunurluk veya 1080x1350 slayt kontrolu basarisiz."
        )

    # 6. mobile_legibility
    cover_norm = str(cover_family or "").strip().lower()
    palette_norm = str(palette or "").strip().lower()
    cover_slide_ok = True
    if slide_paths:
        cover_slide_ok = _validate_rendered_slide(Path(slide_paths[0]))
    mobile_headline = rendered_headline
    mobile_legibility = bool(
        cover_norm in KNOWN_COVER_FAMILIES
        and palette_norm in KNOWN_PALETTES
        and cover_slide_ok
        and (
            palette_norm in ARTFOLIO_COVER_PALETTES[cover_norm] and 4 <= len(mobile_headline.split()) <= 8
            if cover_norm in ARTFOLIO_COVER_PALETTES
            else bool(mobile_headline) and len(headline_words) <= MAX_HEADLINE_WORDS and len(mobile_headline) <= MAX_HEADLINE_CHARS
        )
    )
    if not mobile_legibility:
        warnings.append(
            "mobile_legibility: Cover family, palette, safe-zone dimensions, or headline length "
            "is not mobile-ready / Kapak ailesi, palet veya baslik mobil okunabilirlik sinirinda degil."
        )

    # 7. non_random_collection
    non_random_collection = bool(
        not generic_title
        and len(artworks) >= MIN_CURATORIAL_ARTWORKS
        and all_have_reason
    )
    if not non_random_collection:
        warnings.append(
            "non_random_collection: Carousel resembles an unlinked museum assortment / "
            "Secki rastgele muze derlemesi gibi gorunuyor."
        )

    # 8. historical_grounding
    grounding_issues: list[str] = []
    if req_exact_year is not None:
        target_year = int(req_exact_year)
        for idx, art in enumerate(artworks, start=1):
            raw_date = str(
                art.get("creation_date") or art.get("date") or art.get("year") or ""
            ).strip()
            if _APPROX_OR_RANGE_DATE_RE.search(raw_date):
                grounding_issues.append(f"approximate_date_on_exact_year:{idx}:{raw_date}")
            elif parse_exact_year(raw_date) != target_year:
                grounding_issues.append(f"date_mismatch_exact_year:{idx}:{raw_date}")

    texts_to_scan = [caption_text, description_en]
    for art in artworks:
        reason = _inclusion_reason_text(art)
        if reason:
            texts_to_scan.append(reason)
    for text_block in texts_to_scan:
        if text_block and _SPECULATIVE_CAUSALITY_RE.search(text_block):
            grounding_issues.append("speculative_causality_claim")
            break

    historical_grounding = not grounding_issues
    if not historical_grounding:
        blocking_reasons.append(
            f"historical_grounding: Historical date precision or factual grounding failed "
            f"({', '.join(grounding_issues[:4])}) / Tarihsel tarih kesinligi veya olgusal dayanak ihlali."
        )

    # 9. caption_originality
    non_credit_prose = _extract_non_credit_caption(
        caption_text, len(artworks), cover_artwork=cover_artwork
    )
    if cover_artwork is None:
        filtered_lines: list[str] = []
        removed_cover = False
        for line in non_credit_prose.splitlines():
            if not removed_cover:
                cover_match = re.match(r"^\s*Cover:\s*(.+)$", line, re.IGNORECASE)
                if cover_match:
                    body = cover_match.group(1).strip()
                    parts = [p.strip() for p in body.split(",") if p.strip()]
                    has_year_field = len(parts) >= 3 and any(
                        re.search(r"\b(?:1[0-9]{3}|20[0-2][0-9])\b", p) for p in parts[1:-1]
                    )
                    if (
                        has_year_field
                        and find_em_dash_or_slop_violations(body)
                        == ["ai_slop:mentioned on object"]
                    ):
                        removed_cover = True
                        continue
            filtered_lines.append(line)
        non_credit_prose = "\n".join(filtered_lines)
    caption_surface_violations = find_surface_safety_violations(caption_text)
    caption_prose_violations = find_em_dash_or_slop_violations(non_credit_prose)
    mechanical_caption = is_mechanical_catalogue_caption(caption_text)
    caption_originality = bool(
        caption_text.strip()
        and len(caption_text) <= MAX_CAPTION_CHARS
        and "\u2014" not in caption_text
        and not caption_surface_violations
        and not caption_prose_violations
        and not mechanical_caption
    )
    if not caption_originality:
        detail_parts: list[str] = []
        if not caption_text.strip():
            detail_parts.append("empty_caption")
        if len(caption_text) > MAX_CAPTION_CHARS:
            detail_parts.append(f"length>{MAX_CAPTION_CHARS}")
        if "\u2014" in caption_text:
            detail_parts.append("em_dash")
        if mechanical_caption:
            detail_parts.append("mechanical_catalogue_opener")
        detail_parts.extend(caption_surface_violations)
        detail_parts.extend(caption_prose_violations)
        unique_details = list(dict.fromkeys(detail_parts))
        blocking_reasons.append(
            f"caption_originality: Caption failed originality/safety checks "
            f"({', '.join(unique_details[:5])}) / Aciklama metni ozgunluk veya guvenlik kontrolunden gecemedi."
        )

    # 10. repetition_clear
    topic_for_memory = dict(topic)
    topic_for_memory.setdefault("cover_family", cover_family)
    topic_for_memory.setdefault("palette", palette)
    rep_report = check_repetition(topic_for_memory, non_empty_ids, memory_entries)
    repetition_clear = not (
        rep_report.exact_duplicate or rep_report.semantic_duplicate or rep_report.blocked
    )
    if rep_report.visual_warnings:
        warnings.extend(list(rep_report.visual_warnings))
    if not repetition_clear:
        blocking_reasons.append(
            f"repetition_clear: Duplicate or semantically repeated topic/artwork detected "
            f"({', '.join(rep_report.reasons)}) / Tekrar eden konu veya yakin anlamsal kopya tespit edildi."
        )

    # 11. rights_verified
    unverified_indices = [
        idx for idx, art in enumerate(artworks, start=1) if not _is_rights_verified(art)
    ]
    rights_verified = bool(artworks) and not unverified_indices
    if not rights_verified:
        blocking_reasons.append(
            f"rights_verified: Public-domain/CC0 status not confirmed for artwork(s) "
            f"{unverified_indices} / Kamu mali (CC0/PD) hak durumu dogrulanamayan eser var."
        )

    # 12. viewer_value
    viewer_value = bool(description_en and (category or format_type))
    if not viewer_value:
        warnings.append(
            "viewer_value: Missing editorial description or category/format assignment / "
            "Editoryal aciklama veya kategori/format bilgisi eksik."
        )

    checks: dict[str, bool] = {
        "topic_interest": topic_interest,
        "headline_specificity": headline_specificity,
        "artwork_topic_relevance": artwork_topic_relevance,
        "curatorial_cohesion": curatorial_cohesion,
        "visual_quality": visual_quality,
        "mobile_legibility": mobile_legibility,
        "non_random_collection": non_random_collection,
        "historical_grounding": historical_grounding,
        "caption_originality": caption_originality,
        "repetition_clear": repetition_clear,
        "rights_verified": rights_verified,
        "viewer_value": viewer_value,
    }

    score = sum(weight for name, weight in CHECK_WEIGHTS.items() if checks.get(name, False))
    passed = all(checks[name] for name in CRITICAL_CHECKS)

    if not technical_preflight_passed:
        blocking_reasons.append(
            "technical_preflight_failed: Technical preflight gate did not pass / "
            "Teknik on kontrol (preflight) gecemedi."
        )

    ready_for_publish = bool(passed and technical_preflight_passed)

    return EditorialQualityReport(
        passed=passed,
        ready_for_publish=ready_for_publish,
        score=score,
        checks=checks,
        blocking_reasons=blocking_reasons,
        warnings=warnings,
    )
