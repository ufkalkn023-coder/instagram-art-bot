"""Dual-layer Quality Gate for Artfolio Cover Lab.

Strictly separates:
1. Deterministic Technical QA (objective measurements verified directly on the rendered PNG,
   Playwright DOM telemetry, APCA contrast math, copy hygiene, and museum rights).
2. Aesthetic Review Checklist (explicitly marked `human_review_status="pending"` —
   never fabricates unmeasured subjective scores as verified human visual ratings).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from src.cover_lab.artwork_analysis import compute_dhash, dhash_similarity
from src.cover_lab.artwork_bridge import ArtworkRecord
from src.cover_lab.creative_director import CreativeBrief
from src.cover_lab.design_system import CoverDesignSystem, apca_contrast_lc
from src.cover_lab.face_guard import text_clear_of_faces
from src.phone_legibility import failure_codes as phone_failure_codes
from src.cover_lab.headline_visibility import (
    MIN_CONTENT_LETTER_VISIBLE_RATIO,
    MIN_CONTENT_WORD_VISIBLE_RATIO,
    MIN_HEADLINE_VISIBLE_RATIO,
    evaluate_brand_legibility,
    evaluate_headline_visibility,
)

_EM_DASH_OR_DECOR_RE = re.compile(r"(?:—|–|^\s*-\s|\s-\s)")
_SLOP_RE = re.compile(
    r"\b(?:timeless masterpiece|window into the past|closer look|hidden secrets|breathtaking beauty)\b",
    re.IGNORECASE,
)


@dataclass
class CoverQAReport:
    technical_passed: bool
    technical_checks: dict[str, bool]
    technical_metrics: dict[str, Any]
    blocking_failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    aesthetic_review: dict[str, Any] = field(default_factory=dict)
    rendered_dhash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "technical_passed": self.technical_passed,
            "technical_checks": dict(self.technical_checks),
            "technical_metrics": dict(self.technical_metrics),
            "blocking_failures": list(self.blocking_failures),
            "warnings": list(self.warnings),
            "aesthetic_review": dict(self.aesthetic_review),
            "rendered_dhash": self.rendered_dhash,
        }


def headline_single_word_last_lines(probe: Any) -> list[str]:
    """Last words that sit alone on the last line of a headline node of three or more words.

    A node where every line holds one word is a designed column stack, not a widow.
    """
    out: list[str] = []
    for node in (probe or {}).get("nodes") or []:
        lines = [ln for ln in node.get("lines") or [] if ln]
        total = sum(len(ln) for ln in lines)
        if len(lines) >= 2 and total >= 3 and len(lines[-1]) == 1 and total > len(lines):
            out.append(str(lines[-1][0].get("text", "")))
    return out


def audit_cover_render(
    *,
    png_path: Path,
    brief: CreativeBrief,
    artwork: ArtworkRecord,
    design_system: CoverDesignSystem,
    dom_metrics: dict[str, Any] | None = None,
    recent_covers: list[dict[str, Any]] | None = None,
    inner_slide_artwork_ids: set[str] | None = None,
) -> CoverQAReport:
    """Run deterministic Technical QA and emit transparent Aesthetic Review metadata."""
    dom = dom_metrics or {}
    checks: dict[str, bool] = {}
    metrics: dict[str, Any] = {}
    failures: list[str] = []
    warnings: list[str] = []

    expected_w = int(design_system.canvas["width"])
    expected_h = int(design_system.canvas["height"])
    qa_rules = design_system.qa_rules

    # 1 & 2. File integrity & exact 1080x1350 PNG verification
    file_ok = png_path.is_file() and png_path.stat().st_size > 15_000
    dims_ok = False
    mean_luma = 0.0
    std_luma = 0.0
    rendered_dhash = ""
    if file_ok:
        try:
            with Image.open(png_path) as im:
                im.load()
                w, h = im.size
                fmt = (im.format or "").upper()
                dims_ok = (w, h) == (expected_w, expected_h) and fmt == "PNG"
                metrics["width"] = w
                metrics["height"] = h
                metrics["format"] = fmt
                metrics["file_bytes"] = png_path.stat().st_size
                rgb = im.convert("RGB")
                rendered_dhash = compute_dhash(rgb)
                arr = np.asarray(rgb.resize((270, 338), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                luma = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
                mean_luma = round(float(luma.mean()), 4)
                std_luma = round(float(luma.std()), 4)
        except Exception as exc:
            file_ok = False
            failures.append(f"png_decode_error:{exc}")
    else:
        failures.append("missing_or_empty_png")

    checks["file_integrity_png"] = file_ok
    checks["exact_dimensions_1080x1350"] = dims_ok
    if file_ok and not dims_ok:
        failures.append(f"wrong_dimensions:{metrics.get('width')}x{metrics.get('height')}")

    # 3. Non-flat render guard
    min_std = float(qa_rules.get("min_luminance_std", 0.045))
    non_flat = std_luma >= min_std
    checks["non_flat_render"] = non_flat
    metrics["mean_luminance"] = mean_luma
    metrics["luminance_std"] = std_luma
    if not non_flat:
        failures.append(f"flat_or_blank_render:std={std_luma}")

    # 4. DOM overflow & text clipping verification from Playwright layout measurement
    overflow_px = float(dom.get("max_overflow_px", 0.0))
    clipped_nodes = list(dom.get("clipped_nodes", []))
    max_allowed_ov = float(qa_rules.get("max_dom_overflow_px", 2.0))
    dom_ok = overflow_px <= max_allowed_ov and len(clipped_nodes) == 0
    checks["zero_dom_overflow"] = dom_ok
    metrics["dom_max_overflow_px"] = round(overflow_px, 2)
    metrics["dom_clipped_nodes"] = clipped_nodes
    if not dom_ok:
        failures.append(f"dom_text_overflow:{overflow_px:.1f}px:{clipped_nodes}")

    # 5. APCA perceptual contrast verification
    pal = design_system.palettes[brief.palette_id]
    apca_headline = abs(apca_contrast_lc(pal.ink, pal.ground))
    apca_meta = abs(apca_contrast_lc(pal.muted_ink, pal.ground))
    min_hl_lc = float(qa_rules.get("apca_min_headline_lc", 55.0))
    min_meta_lc = float(qa_rules.get("apca_min_meta_lc", 38.0))
    apca_ok = apca_headline >= min_hl_lc and apca_meta >= min_meta_lc
    checks["apca_contrast_pass"] = apca_ok
    metrics["apca_headline_lc"] = apca_headline
    metrics["apca_meta_lc"] = apca_meta
    if not apca_ok:
        failures.append(f"apca_contrast_low:headline={apca_headline},meta={apca_meta}")

    # 6. Viewer copy hygiene (English, zero em-dashes, zero AI-slop)
    copy_fields = [brief.headline, brief.kicker, brief.subline]
    em_dash_bad = any(_EM_DASH_OR_DECOR_RE.search(t or "") for t in copy_fields)
    slop_bad = any(_SLOP_RE.search(t or "") for t in copy_fields)
    copy_ok = not em_dash_bad and not slop_bad
    checks["zero_em_dash_and_slop"] = copy_ok
    if not copy_ok:
        failures.append("viewer_copy_hygiene_violation")

    # 7. Mobile legibility floor (headline & metadata sizes + word count)
    hl_px = float(dom.get("headline_font_px", 96.0))
    meta_px = float(dom.get("meta_font_px", 18.0))
    words = len((brief.headline or "").split())
    min_hl_px = float(design_system.typography_rules.get("min_headline_font_px", 54))
    min_meta_px = float(design_system.typography_rules.get("min_meta_font_px", 17))
    mobile_ok = hl_px >= min_hl_px and meta_px >= min_meta_px and 1 <= words <= 9
    checks["headline_mobile_legibility"] = mobile_ok
    metrics["headline_font_px"] = round(hl_px, 1)
    metrics["meta_font_px"] = round(meta_px, 1)
    metrics["headline_word_count"] = words
    if not mobile_ok:
        failures.append(f"mobile_legibility_below_floor:hl={hl_px}px,meta={meta_px}px,words={words}")

    # 7b. Pixel-truth headline visibility: occluder layers (subject cutouts, art planes) must
    # not hide content words. Measured from four Chromium captures per render (renderer
    # ``_probe_headline_visibility``); DOM boxes and palette APCA cannot see z-order or alpha.
    visibility = dom.get("headline_visibility")
    min_word_ratio = float(qa_rules.get("min_content_word_visible_ratio", MIN_CONTENT_WORD_VISIBLE_RATIO))
    min_hl_ratio = float(qa_rules.get("min_headline_visible_ratio", MIN_HEADLINE_VISIBLE_RATIO))
    min_letter_ratio = float(
        qa_rules.get("min_content_letter_visible_ratio", MIN_CONTENT_LETTER_VISIBLE_RATIO)
    )
    vis_ok, occluded_words = evaluate_headline_visibility(
        visibility,
        min_word_ratio=min_word_ratio,
        min_headline_ratio=min_hl_ratio,
        min_letter_ratio=min_letter_ratio,
    )
    checks["headline_words_visible"] = vis_ok
    metrics["headline_visibility_status"] = (visibility or {}).get("status", "not_measured")
    if visibility and visibility.get("status") == "measured":
        metrics["headline_visible_ratio"] = visibility.get("headline_visible_ratio")
        metrics["min_content_word_visible_ratio"] = visibility.get("min_content_word_ratio")
        metrics["headline_word_visibility"] = [
            {
                "word": w.get("text"),
                "content_word": w.get("content_word"),
                "visible_ratio": w.get("visible_ratio"),
                "min_letter_ratio": w.get("min_letter_ratio"),
            }
            for w in visibility.get("words", [])
        ]
    if not vis_ok:
        failures.append("headline_words_occluded:" + ",".join(occluded_words))

    # 7b'. Brand mark legibility: every ARTFOLIO letter must stay >= 60% visible against what
    # is actually behind it (occluders and glare both count). Owner decision 2026-12-10.
    brand = dom.get("brand_legibility")
    brand_ok, brand_failures = evaluate_brand_legibility(brand)
    checks["brand_mark_legible"] = brand_ok
    metrics["brand_legibility_status"] = (brand or {}).get("status", "not_measured")
    if brand and brand.get("marks"):
        metrics["brand_marks"] = [
            {"text": m.get("text"), "visible_ratio": m.get("visible_ratio"), "min_letter_ratio": m.get("min_letter_ratio")}
            for m in brand["marks"]
        ]
    if not brand_ok:
        failures.append("brand_mark_illegible:" + ",".join(brand_failures))

    # 7b''. No text over a face in the artwork (owner decision 2026-12-15, #95): faces from
    # Apple Vision on a text-free capture against the measured text line boxes (face_guard).
    face_result = dom.get("face_guard")
    faces_ok, face_roles = text_clear_of_faces(face_result)
    checks["text_clear_of_faces"] = faces_ok
    metrics["face_guard_status"] = (face_result or {}).get("status", "not_measured")
    if face_result and face_result.get("status") == "measured":
        metrics["face_count"] = len(face_result.get("faces") or [])
    if face_result and face_result.get("status") == "unavailable":
        warnings.append("face_guard_unavailable")
    if not faces_ok:
        failures.append("text_covers_face:" + ",".join(face_roles))

    # 7b-3. Phone legibility (owner decision 2026-12-15, #25): Vision OCR on the cover shrunk to
    # 360 px must read the headline, and at 540 px every meta line (src/phone_legibility.py).
    phone = dom.get("phone_legibility")
    phone_codes = phone_failure_codes(phone)
    checks["phone_legible"] = not phone_codes
    metrics["phone_legibility_status"] = (phone or {}).get("status", "not_measured")
    if phone and phone.get("status") == "measured":
        metrics["phone_small_text_at_360"] = list(phone.get("small_at_360") or [])
    if phone and phone.get("status") == "unavailable":
        warnings.append("phone_legibility_unavailable")
    failures.extend(phone_codes)

    # 7c. Every CSS custom property used in a font declaration must resolve. An undefined
    # ``var()`` without fallback silently drops the declaration and the headline falls back
    # to the browser default serif; no box, contrast or pixel check can see that.
    font_probe = dom.get("font_probe") or {}
    unresolved_font_vars = list(font_probe.get("unresolved_vars") or [])
    font_vars_ok = not unresolved_font_vars and font_probe.get("status") != "probe_error"
    checks["font_vars_resolved"] = font_vars_ok
    metrics["font_probe_status"] = font_probe.get("status", "not_measured")
    metrics["unresolved_font_vars"] = unresolved_font_vars
    if font_probe.get("computed_families"):
        metrics["headline_computed_font_families"] = list(font_probe["computed_families"])
    if not font_vars_ok:
        failures.append(
            "font_var_unresolved:" + (",".join(unresolved_font_vars) or str(font_probe.get("error", "")))
        )

    # 7d. A wrapped headline never ends on a single word (owner rule 2026-12-10). Layouts bind
    # the last two words; this catches explicit breaks and layouts outside the shared script.
    widows = headline_single_word_last_lines(dom.get("headline_lines"))
    checks["headline_last_line_ok"] = not widows
    if widows:
        failures.append("headline_single_word_last_line:" + ",".join(widows))

    # 8. Rights & provenance verification
    rights_ok = artwork.rights_verified
    if brief.is_ai_generated_visual and "museum" in (brief.source_provenance or "").lower():
        rights_ok = False
    checks["rights_and_provenance_verified"] = rights_ok
    if not rights_ok:
        failures.append(f"rights_unverified:{artwork.canonical_id}:{artwork.rights_status}")

    # 9. No inner-slide artwork duplication
    inner_ids = inner_slide_artwork_ids or set()
    no_inner_dup = artwork.canonical_id not in inner_ids
    checks["no_inner_slide_duplicate"] = no_inner_dup
    if not no_inner_dup:
        failures.append(f"cover_artwork_duplicated_in_inner_slides:{artwork.canonical_id}")

    # 10. Perceptual novelty against recent covers
    max_sim = 0.0
    if rendered_dhash and recent_covers:
        max_sim = max(
            (
                dhash_similarity(rendered_dhash, str(c.get("rendered_dhash") or c.get("dhash") or ""))
                for c in recent_covers[-15:]
                if c.get("rendered_dhash") or c.get("dhash")
            ),
            default=0.0,
        )
    novelty_ok = max_sim < 0.92
    checks["visual_novelty_ok"] = novelty_ok
    metrics["max_recent_dhash_similarity"] = max_sim
    if max_sim >= 0.85:
        warnings.append(f"elevated_visual_similarity:{max_sim:.2f}")
    if not novelty_ok:
        failures.append(f"near_duplicate_rendered_cover:{max_sim:.2f}")

    # Profile grid safe-zone advisory (non-blocking if intentional bleed, surfaced transparently)
    hl_in_1x1 = bool(dom.get("headline_within_1x1_crop", True))
    metrics["headline_within_1x1_crop"] = hl_in_1x1
    if not hl_in_1x1:
        warnings.append("headline_touches_outer_4x5_edge_outside_1x1_center")

    technical_passed = len(failures) == 0

    # Transparently separated Aesthetic Review record (never fabricates human ratings)
    aesthetic_review = {
        "evaluation_mode": "separated_human_review_required",
        "human_review_status": "pending",
        "fabricated_score_policy": "strictly_prohibited",
        "review_dimensions": [
            "visual_craft_and_originality",
            "independent_magazine_presence",
            "typographic_rhythm_and_hierarchy",
            "story_and_visual_harmony",
            "instagram_grid_distinction",
        ],
        "automated_design_signals": {
            "family": brief.family_id,
            "composition": brief.composition_id,
            "palette": brief.palette_id,
            "apca_headline_lc": apca_headline,
            "negative_space_target_pct": int(
                design_system.compositions[brief.composition_id].negative_space_ratio * 100
            ),
            "layering_mode": brief.layering_mode,
        },
    }

    return CoverQAReport(
        technical_passed=technical_passed,
        technical_checks=checks,
        technical_metrics=metrics,
        blocking_failures=failures,
        warnings=warnings,
        aesthetic_review=aesthetic_review,
        rendered_dhash=rendered_dhash,
    )
