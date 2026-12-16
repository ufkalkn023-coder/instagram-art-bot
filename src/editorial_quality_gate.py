"""Editorial Quality Gate, orthogonal to Technical Preflight.

Editorial checks ask whether the carousel tells one accurate, sourced story: is
every work (cover included) verifiably on topic, is the selection mostly made of
works that depict the subject, do the headline and works agree, was any random
filler used. Technical checks (render integrity, legibility, rights) are grouped
separately. A failed critical check caps the score so a high number can never
hide an off-topic carousel.
"""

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
from src.curatorial_relevance import (
    PRIMARY,
    build_topic_profile,
    headline_alignment_terms,
    cover_credit_text,
    cover_names_topic,
    required_primary_count,
)
from src.curatorial_selector import (
    MIN_HIGH_RES_SHORT_EDGE,
    evaluate_topic_evidence,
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
    "title_content_alignment",
    "cover_topic_relevance",
    "artwork_topic_relevance",
    "narrative_coherence",
    "curatorial_cohesion",
    "no_duplicate_artworks",
    "no_random_fallback",
    "metadata_integrity",
    "source_sufficiency",
    "historical_grounding",
    "caption_originality",
    "repetition_clear",
    "rights_verified",
)

EDITORIAL_CHECKS: tuple[str, ...] = (
    "topic_interest",
    "headline_specificity",
    "title_content_alignment",
    "cover_topic_relevance",
    "artwork_topic_relevance",
    "narrative_coherence",
    "curatorial_cohesion",
    "non_random_collection",
    "no_duplicate_artworks",
    "no_random_fallback",
    "metadata_integrity",
    "source_sufficiency",
    "historical_grounding",
    "caption_originality",
    "repetition_clear",
    "viewer_value",
)
TECHNICAL_CHECKS: tuple[str, ...] = ("visual_quality", "mobile_legibility", "rights_verified")

CHECK_WEIGHTS: dict[str, int] = {
    "topic_interest": 6,
    "headline_specificity": 5,
    "title_content_alignment": 6,
    "cover_topic_relevance": 10,
    "artwork_topic_relevance": 12,
    "narrative_coherence": 9,
    "curatorial_cohesion": 4,
    "no_duplicate_artworks": 4,
    "no_random_fallback": 6,
    "metadata_integrity": 5,
    "source_sufficiency": 4,
    "visual_quality": 5,
    "mobile_legibility": 3,
    "non_random_collection": 3,
    "historical_grounding": 5,
    "caption_originality": 5,
    "repetition_clear": 3,
    "rights_verified": 3,
    "viewer_value": 2,
}
# A package that fails any critical check can never score above this.
FAILED_SCORE_CAP = 49

# Catalogue annotations museums append to maker names; they are provenance notes,
# not part of the artist's name, and must not reach viewer-facing credits.
_CATALOGUE_NOTE_RE = re.compile(
    r"\((?:signed by artist|mentioned on object|attributed to|workshop of|circle of|"
    r"follower of|manner of|school of|copy after|possibly|probably)[^)]*\)",
    re.IGNORECASE,
)
_GENERIC_COLLECTION_TITLES: frozenset[str] = frozenset(
    {
        "works from museum collections",
        "historic paintings",
        "museum highlights",
        "selected works",
        "paintings from the collection",
    }
)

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
    editorial_score: int = 0
    technical_score: int = 0
    artwork_relevance: list[dict[str, Any]] = field(default_factory=list)
    # "pass", "needs_human_review", or "fail". Binary checks decide "fail"; graded
    # editorial dimensions decide whether a passing package still needs a human look.
    verdict: str = "fail"
    dimension_scores: dict[str, float] = field(default_factory=dict)
    review_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "ready_for_publish": self.ready_for_publish,
            "score": self.score,
            "editorial_score": self.editorial_score,
            "technical_score": self.technical_score,
            "checks": dict(self.checks),
            "check_groups": {
                "editorial": {k: self.checks.get(k, False) for k in EDITORIAL_CHECKS},
                "technical": {k: self.checks.get(k, False) for k in TECHNICAL_CHECKS},
            },
            "blocking_reasons": list(self.blocking_reasons),
            "warnings": list(self.warnings),
            "artwork_relevance": [dict(item) for item in self.artwork_relevance],
            "verdict": self.verdict,
            "dimension_scores": dict(self.dimension_scores),
            "review_reasons": list(self.review_reasons),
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


WORK_FIRST_CATEGORY = "work_first"
WORK_FIRST_REVIEW_JUDGED: tuple[str, ...] = (
    "topic_interest", "cover_topic_relevance", "narrative_coherence", "artwork_topic_relevance")


def work_first_review_judged(category: str, checks: Mapping[str, bool], relevance_issues: Sequence[str]) -> set[str]:
    """Failed topic-fit checks that the review judges for a work-first topic (else empty).

    ``artwork_topic_relevance`` moves only when every issue is ``off_topic`` (a metadata
    match failure); an artist or date mismatch stays hard.
    """
    if category != WORK_FIRST_CATEGORY:
        return set()
    judged = {name for name in WORK_FIRST_REVIEW_JUDGED if not checks.get(name, True)}
    if "artwork_topic_relevance" in judged and not all(i.startswith("off_topic:") for i in relevance_issues):
        judged.discard("artwork_topic_relevance")
    return judged


def evaluate_editorial_quality(
    topic: Mapping[str, Any],
    artworks: Sequence[Mapping[str, Any]],
    caption_en: str,
    *,
    cover_family: str,
    palette: str,
    cover_headline: str | None = None,
    cover_subtitle: str | None = None,
    cover_artwork: Mapping[str, Any] | None = None,
    memory_entries: Sequence[Mapping[str, Any]] = (),
    slide_paths: Sequence[Path] = (),
    technical_preflight_passed: bool = True,
    selection_audit: Mapping[str, Any] | None = None,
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
    headline_portable_generic = is_portable_generic_headline(rendered_headline) or (
        rendered_headline.strip().lower() in _GENERIC_COLLECTION_TITLES
    )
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

    # 3. artwork_topic_relevance: re-derived from museum metadata, never trusted from
    # stored labels or boilerplate inclusion text.
    profile = build_topic_profile(topic)
    relevance_rows: list[dict[str, Any]] = []
    relevance_issues: list[str] = []

    def _assess(art: Mapping[str, Any], slot: str) -> str:
        ev = evaluate_topic_evidence(art, topic)
        tier = ev.tier if ev.qualified else "rejected"
        rel = ev.relevance or {}
        fields_used = sorted({f for fs in (rel.get("anchor_hits") or {}).values() for f in fs}
                             | {f for fs in (rel.get("related_hits") or {}).values() for f in fs})
        relevance_rows.append({
            "slot": slot,
            "canonical_id": _extract_artwork_id(art),
            "title": str(art.get("title") or "")[:120],
            "tier": tier,
            "strength": float(rel.get("strength") or ev.strength or 0.0),
            "evidence_fields": fields_used,
            "structural": bool(rel.get("structural_hits")),
            "semantic": rel.get("semantic"),
            "reason_en": ev.justification_en or rel.get("reason_en") or "",
            "rejection_reason": ev.rejection_reason,
        })
        return tier

    cover_source = cover_artwork if cover_artwork is not None else (artworks[0] if artworks else None)
    cover_tier = _assess(cover_source, "cover") if cover_source is not None else "rejected"
    inner_tiers: list[str] = []
    for idx, art in enumerate(artworks, start=1):
        if cover_artwork is None and idx == 1:
            inner_tiers.append(cover_tier)
            continue
        inner_tiers.append(_assess(art, f"inner_{idx}"))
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
        if inner_tiers[idx - 1] == "rejected":
            row = next((r for r in relevance_rows if r["slot"] == f"inner_{idx}"), None)
            title_hint = (row or {}).get("title", "")[:40]
            relevance_issues.append(f"off_topic:{idx}:{title_hint}")
    artwork_topic_relevance = not relevance_issues
    if not artwork_topic_relevance:
        blocking_reasons.append(
            f"artwork_topic_relevance: Artworks fail topic criteria ({', '.join(relevance_issues[:5])}) / "
            "Eserler konu kriterleri veya dahil edilme gerekcesi ile tam ortusmuyor."
        )

    # 3b. cover_topic_relevance: the cover must depict the topic's subject.
    cover_topic_relevance = cover_tier == PRIMARY
    if not cover_topic_relevance:
        blocking_reasons.append(
            f"cover_topic_relevance: Cover artwork is '{cover_tier}' for this topic, not a primary depiction "
            f"('{str((cover_source or {}).get('title') or '')[:60]}') / "
            "Kapak eseri konunun birincil oznesini tasvir etmiyor."
        )

    # 3c. narrative_coherence: most of the carousel must be primary works.
    all_tiers = ([cover_tier] if cover_artwork is not None else []) + inner_tiers
    n_primary = sum(1 for t in all_tiers if t == PRIMARY)
    need_primary = required_primary_count(len(all_tiers))
    narrative_coherence = bool(all_tiers) and n_primary >= need_primary and "rejected" not in all_tiers
    if not narrative_coherence:
        blocking_reasons.append(
            f"narrative_coherence: {n_primary}/{len(all_tiers)} works are primary depictions of the topic "
            f"(minimum {need_primary}) / Carousel'in en az yarisi konunun birincil eserlerinden olusmali."
        )

    # 3d. title_content_alignment (owner decision K4, PREF-020): the cover headline, subtitle
    # OR credit line names what the works show; blocked only when none of them does.
    alignment_terms = headline_alignment_terms(profile)
    cover_credit = cover_credit_text(cover_source)
    title_content_alignment = cover_names_topic(
        rendered_headline, profile, subtitle=str(cover_subtitle or ""), credit_line=cover_credit
    )
    if not title_content_alignment:
        blocking_reasons.append(
            f"title_content_alignment: Cover headline '{rendered_headline}', subtitle "
            f"'{str(cover_subtitle or '')}' and credit '{cover_credit}' name none of the topic subjects "
            f"({', '.join(alignment_terms[:4]) or 'none derivable'}) / "
            "Kapak basligi, alt basligi ve kunyesi konuyu adlandirmiyor."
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

    # 4b. no_duplicate_artworks: the cover never repeats inside the carousel.
    cover_id = _extract_artwork_id(cover_artwork) if cover_artwork is not None else ""
    no_duplicate_artworks = distinct_ids_ok and not (cover_id and cover_id in set(non_empty_ids))
    if not no_duplicate_artworks:
        blocking_reasons.append(
            "no_duplicate_artworks: Cover or inner artwork repeats within the package / "
            "Kapak veya ic eser paket icinde tekrar ediyor."
        )

    # 4c. no_random_fallback: no topic-free filler, no synthetic fallback topics.
    audit = selection_audit or {}
    curatorial_audit = audit.get("curatorial") if isinstance(audit.get("curatorial"), Mapping) else {}
    topic_id = str(topic.get("topic_id") or "")
    random_markers = [
        bool(curatorial_audit.get("random_fallback_used")),
        str(audit.get("source") or "") in {"balanced_random", "random_fill"},
        topic_id.startswith(("local_span_", "local_surface_")),
    ]
    no_random_fallback = not any(random_markers)
    if not no_random_fallback:
        blocking_reasons.append(
            "no_random_fallback: Package was completed with topic-free fallback works / "
            "Paket konudan bagimsiz rastgele yedek eserlerle tamamlanmis."
        )

    # 4d. metadata_integrity and source_sufficiency
    metadata_issues: list[str] = []
    source_issues: list[str] = []
    for slot, art in ([("cover", cover_artwork)] if cover_artwork is not None else []) + [
        (f"inner_{i}", a) for i, a in enumerate(artworks, start=1)
    ]:
        title_val = str(art.get("title") or "").strip()
        artist_val = str(art.get("artist") or art.get("artist_name") or "").strip()
        if not title_val or title_val.lower() in {"untitled work", "unknown"}:
            metadata_issues.append(f"missing_title:{slot}")
        if not artist_val:
            metadata_issues.append(f"missing_artist:{slot}")
        display_artist = str(art.get("artist_display") or art.get("artist") or "")
        if _CATALOGUE_NOTE_RE.search(display_artist) and not art.get("artist_display"):
            warnings.append(
                f"metadata_display: catalogue note in artist credit for {slot} ('{display_artist[:50]}') / "
                "Kunyede katalog notu var."
            )
        museum_val = str(art.get("museum") or art.get("museum_name") or "").strip()
        if not museum_val:
            source_issues.append(f"missing_museum:{slot}")
        if not str(art.get("source_url") or art.get("artwork_url") or art.get("museum_record_url") or "").strip():
            warnings.append(f"source_sufficiency: no museum record URL for {slot} / Muze kayit baglantisi yok.")
    metadata_integrity = not metadata_issues
    if not metadata_integrity:
        blocking_reasons.append(
            f"metadata_integrity: Missing core metadata ({', '.join(metadata_issues[:5])}) / "
            "Eser kunyesinde temel bilgi eksik."
        )
    source_sufficiency = not source_issues
    if not source_sufficiency:
        blocking_reasons.append(
            f"source_sufficiency: Source institution missing ({', '.join(source_issues[:5])}) / "
            "Kaynak kurum bilgisi eksik."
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
        and narrative_coherence
        and no_random_fallback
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
        "title_content_alignment": title_content_alignment,
        "cover_topic_relevance": cover_topic_relevance,
        "artwork_topic_relevance": artwork_topic_relevance,
        "narrative_coherence": narrative_coherence,
        "no_duplicate_artworks": no_duplicate_artworks,
        "no_random_fallback": no_random_fallback,
        "metadata_integrity": metadata_integrity,
        "source_sufficiency": source_sufficiency,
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

    # Owner decision 2026-12-16 (backlog #298): a work-first topic is written after the writer
    # looked at the works, so whether the works show it is judged on the images by the spec
    # writer's Opus review (56 of 56 promoted works fit when measured), not by matching title
    # words in records, which a visual observation ("nobody looks at the dog") never meets.
    # Only those fit checks move to the review; rights, text, dates, metadata and repetition
    # stay hard. The autonomous gate refuses a work-first package without a promote verdict.
    review_judged = work_first_review_judged(category, checks, relevance_issues)
    if review_judged:
        moved = [r for r in blocking_reasons if r.split(":", 1)[0] in review_judged]
        blocking_reasons = [r for r in blocking_reasons if r not in moved]
        warnings.extend(f"review_judged:{r}" for r in moved)

    score = sum(weight for name, weight in CHECK_WEIGHTS.items() if checks.get(name, False))
    passed = all(checks[name] or name in review_judged for name in CRITICAL_CHECKS)
    if not passed:
        score = min(score, FAILED_SCORE_CAP)

    def _group_score(names: Sequence[str]) -> int:
        total = sum(CHECK_WEIGHTS[n] for n in names)
        got = sum(CHECK_WEIGHTS[n] for n in names if checks.get(n, False))
        return round(100 * got / total) if total else 0

    editorial_score = _group_score(EDITORIAL_CHECKS)
    if not all(checks[n] for n in CRITICAL_CHECKS if n in EDITORIAL_CHECKS):
        editorial_score = min(editorial_score, FAILED_SCORE_CAP)
    technical_score = _group_score(TECHNICAL_CHECKS)

    if not technical_preflight_passed:
        blocking_reasons.append(
            "technical_preflight_failed: Technical preflight gate did not pass / "
            "Teknik on kontrol (preflight) gecemedi."
        )

    dimensions, review_reasons = calibrate_editorial_dimensions(profile, relevance_rows, artworks)
    quality_index = sum(DIMENSION_WEIGHTS[k] * v for k, v in dimensions.items()) / sum(DIMENSION_WEIGHTS.values())
    if passed:
        # A package that clears every binary check is scored by how well it actually
        # fits its title, not awarded a flat 100.
        score = round(score * quality_index)
        editorial_score = round(editorial_score * quality_index)
    if review_judged and review_reasons:
        # The fit-based reasons to ask a human are the review's call here as well.
        warnings.extend(f"review_judged:{r}" for r in review_reasons)
        review_reasons = []
    if not passed:
        verdict = "fail"
    elif review_reasons or (quality_index < REVIEW_QUALITY_INDEX and not review_judged):
        verdict = "needs_human_review"
        if not review_reasons:
            review_reasons.append(f"quality_index {quality_index:.2f} below {REVIEW_QUALITY_INDEX}")
    else:
        verdict = "pass"

    # Automatic readiness needs an unambiguous pass; a human approval in Studio
    # is the review that "needs_human_review" asks for.
    ready_for_publish = bool(passed and technical_preflight_passed and verdict == "pass")

    return EditorialQualityReport(
        passed=passed,
        ready_for_publish=ready_for_publish,
        score=score,
        checks=checks,
        blocking_reasons=blocking_reasons,
        warnings=list(dict.fromkeys(warnings)),
        editorial_score=editorial_score,
        technical_score=technical_score,
        artwork_relevance=relevance_rows,
        verdict=verdict,
        dimension_scores={k: round(v, 3) for k, v in dimensions.items()},
        review_reasons=review_reasons,
    )


# Graded editorial dimensions. Each is in [0, 1]; unknowns count as half, never as a pass.
DIMENSION_WEIGHTS: dict[str, float] = {
    "subject_fit": 3.0,
    "attribute_fit": 2.5,
    "cover_fit": 2.0,
    "historical_accuracy": 2.0,
    "work_type_accuracy": 1.0,
    "evidence_sufficiency": 1.5,
    "curatorial_sequencing": 0.5,
    "narrative_integrity": 1.5,
    "title_representation": 2.0,
}
REVIEW_QUALITY_INDEX = 0.85
REVIEW_DIMENSION_FLOOR = 0.6
_TIER_VALUE = {PRIMARY: 1.0, "secondary": 0.5}


def _work_attribute_value(semantic: Mapping[str, Any] | None, facets: Sequence[str] | None = None) -> float:
    checks = [c for c in (semantic or {}).get("checks", []) if facets is None or c["facet"] in facets]
    if not checks:
        return 1.0
    if any(c["status"] == "contradicted" for c in checks):
        return 0.0
    return 0.5 if any(c["status"] == "unknown" for c in checks) else 1.0


def calibrate_editorial_dimensions(
    profile: Any,
    rows: Sequence[Mapping[str, Any]],
    artworks: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, float], list[str]]:
    """Score how well the selected works fit every commitment of the title.

    Returns graded dimensions and the reasons a human should look before publishing.
    """
    sem = getattr(profile, "semantics", None)
    reasons: list[str] = []
    if not rows:
        return {k: 0.0 for k in DIMENSION_WEIGHTS}, ["no_artworks_to_assess"]
    n = len(rows)

    subject_fit = sum(_TIER_VALUE.get(r["tier"], 0.0) * min(1.0, max(0.5, r.get("strength") or 0.0)) for r in rows) / n
    attribute_fit = sum(_work_attribute_value(r.get("semantic")) for r in rows) / n
    work_type = sum(_work_attribute_value(r.get("semantic"), ("work_type",)) for r in rows) / n

    def _historical(r: Mapping[str, Any]) -> float:
        sem_r = r.get("semantic") or {}
        if r["tier"] == "rejected":
            return 0.0
        val = _work_attribute_value(sem_r, ("period",))
        sense = sem_r.get("sense") or {}
        if sense.get("status") == "unknown":
            val = min(val, 0.5)
        if sem_r.get("qualified_variant"):
            val = min(val, 0.5)
        return val

    historical = sum(_historical(r) for r in rows) / n

    def _evidence(r: Mapping[str, Any]) -> float:
        f = set(r.get("evidence_fields") or ())
        if f & {"title", "subjects"}:
            return 1.0
        if r.get("structural"):
            return 0.75 if not f else 0.85
        if f:
            return 0.6
        return 0.0

    evidence = sum(_evidence(r) for r in rows) / n

    cover = next((r for r in rows if r["slot"] == "cover"), rows[0])
    cover_fit = (1.0 if cover["tier"] == PRIMARY else 0.0) * _work_attribute_value(cover.get("semantic"))
    promises = tuple(getattr(sem, "promises", ()) or ())
    if promises and cover_fit:
        cover_fit *= 1.0 if (cover.get("semantic") or {}).get("promise_hits") else 0.7

    strengths = [r.get("strength") or 0.0 for r in rows if r["tier"] == PRIMARY and r is not cover]
    sequencing = 1.0
    if strengths and (cover.get("strength") or 0.0) < 0.9 * max(strengths):
        sequencing = 0.7
    order = [r["tier"] for r in rows if r is not cover]
    if PRIMARY in order and "secondary" in order and order.index("secondary") < max(
        i for i, t in enumerate(order) if t == PRIMARY
    ):
        sequencing -= 0.2

    narrative = sum(1 for r in rows if r["tier"] == PRIMARY) / n
    if sem is not None and getattr(sem, "lead_enforced", False):
        lead_share = sum(1 for r in rows if (r.get("semantic") or {}).get("lead_subject_hit")) / n
        narrative = min(narrative, lead_share + 0.25)
    sides = tuple(getattr(sem, "comparison_sides", ()) or ())
    if sides:
        from src.curatorial_semantics import comparison_side

        counts = {s: 0 for s in sides}
        primary_ids = {r["canonical_id"] for r in rows if r["tier"] == PRIMARY}
        for art in artworks:
            # Only works that are on topic count toward a side of the comparison.
            if _extract_artwork_id(art) not in primary_ids:
                continue
            side = comparison_side(art, sides)
            if side:
                counts[side] += 1
        missing = [s for s, c in counts.items() if c < 2]
        if missing:
            narrative = min(narrative, 0.4)
            reasons.append("comparison_unbalanced: too few works from " + ", ".join(missing))

    title_repr = 1.0
    if promises:
        hit_share = sum(1 for r in rows if (r.get("semantic") or {}).get("promise_hits")) / n
        title_repr = min(1.0, hit_share / 0.5)
        if hit_share < 0.5:
            reasons.append(
                f"title_promise_unmet: only {round(hit_share * n)}/{n} works show {', '.join(promises)}"
            )

    unknown_works = [r for r in rows if (r.get("semantic") or {}).get("unknowns")]
    if len(unknown_works) * 3 >= n:
        facets = sorted({u for r in unknown_works for u in r["semantic"]["unknowns"]})
        reasons.append(
            f"unverified_attributes: {len(unknown_works)}/{n} works lack metadata for {', '.join(facets)}"
        )
    variants = [r["semantic"]["qualified_variant"] for r in rows if (r.get("semantic") or {}).get("qualified_variant")]
    if variants:
        reasons.append("possible_different_subject: " + "; ".join(variants[:3]))

    dims = {
        "subject_fit": subject_fit,
        "attribute_fit": attribute_fit,
        "cover_fit": cover_fit,
        "historical_accuracy": historical,
        "work_type_accuracy": work_type,
        "evidence_sufficiency": evidence,
        "curatorial_sequencing": max(0.0, sequencing),
        "narrative_integrity": narrative,
        "title_representation": title_repr,
    }
    low = [k for k, v in dims.items() if v < REVIEW_DIMENSION_FLOOR]
    if low:
        reasons.append("weak_dimensions: " + ", ".join(f"{k}={dims[k]:.2f}" for k in low))
    return dims, reasons


# Checks that depend only on the topic and the selected works, never on caption or
# headline text. If one fails, the package is editorially blocked whatever the model
# writes, so a paid copy call for it is wasted (Artfolio 1.0 closure, 2026-12-07).
CAPTION_INDEPENDENT_CHECKS: tuple[str, ...] = (
    "topic_interest",
    "artwork_topic_relevance",
    "cover_topic_relevance",
    "narrative_coherence",
    "curatorial_cohesion",
    "no_duplicate_artworks",
    "metadata_integrity",
    "source_sufficiency",
)


def caption_independent_blockers(
    topic: Mapping[str, Any],
    artworks: Sequence[Mapping[str, Any]],
    *,
    cover_artwork: Mapping[str, Any] | None = None,
) -> list[str]:
    """Names of failed checks that no caption or headline can fix (deterministic, offline)."""
    report = evaluate_editorial_quality(
        topic=topic,
        artworks=artworks,
        caption_en="",
        cover_family="hero_triptych",
        palette="light",
        cover_headline=None,
        cover_artwork=cover_artwork,
    )
    return [name for name in CAPTION_INDEPENDENT_CHECKS if report.checks.get(name) is False]
