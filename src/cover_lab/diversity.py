"""Multi-axis diversity and anti-repetition engine for Artfolio Cover Lab.

Evaluates candidate cover specifications against recent cover history across 8 axes:
1. Composition ID
2. Design family
3. Color palette & chromatic family
4. Typography pairing
5. Crop mode
6. Headline structural pattern
7. Artwork ID reuse (including inner-slide exclusion)
8. Visual perceptual similarity (64-bit dHash)

Encourages organic, non-mechanical evolution across families while maintaining
editorial coherence.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from src.cover_lab.artwork_analysis import dhash_similarity
from src.cover_lab.design_system import CoverDesignSystem


def classify_headline_pattern(headline: str) -> str:
    text = (headline or "").strip()
    words = re.findall(r"[A-Za-z0-9']+", text)
    if text.endswith("?"):
        return "question"
    if len(words) <= 2:
        return "two_word_punch"
    low = text.lower()
    if any(sep in low for sep in (" vs ", " versus ", " and ", " without ", " before ", " after ")):
        return "contrast_pair"
    if any(low.startswith(p) for p in ("how ", "why ", "when ", "what ", "where ")):
        return "inquiry_thesis"
    if len(words) <= 4:
        return "concise_poetic"
    return "editorial_statement"


@dataclass(frozen=True)
class DiversityEvaluation:
    penalty: float
    novelty_bonus: float
    net_adjustment: float
    warnings: tuple[str, ...] = ()
    blocked_reasons: tuple[str, ...] = ()
    differentiation_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "penalty": round(self.penalty, 3),
            "novelty_bonus": round(self.novelty_bonus, 3),
            "net_adjustment": round(self.net_adjustment, 3),
            "warnings": list(self.warnings),
            "blocked_reasons": list(self.blocked_reasons),
            "differentiation_note": self.differentiation_note,
        }


def evaluate_candidate_diversity(
    *,
    design_system: CoverDesignSystem,
    recent_covers: list[dict[str, Any]],
    family_id: str,
    composition_id: str,
    palette_id: str,
    typography_id: str,
    crop_mode: str,
    headline_pattern: str,
    artwork_id: str = "",
    artwork_dhash: str = "",
    inner_slide_artwork_ids: set[str] | None = None,
    window: int = 12,
) -> DiversityEvaluation:
    """Score candidate repetition penalties and under-represented novelty bonuses."""
    history = recent_covers[-window:] if recent_covers else []
    penalty = 0.0
    bonus = 0.0
    warnings: list[str] = []
    blocked: list[str] = []

    if inner_slide_artwork_ids and artwork_id and artwork_id in inner_slide_artwork_ids:
        blocked.append(f"artwork_already_in_inner_slides:{artwork_id}")
        penalty += 5.0

    if not history:
        return DiversityEvaluation(
            penalty=penalty,
            novelty_bonus=0.25,
            net_adjustment=round(0.25 - penalty, 3),
            warnings=tuple(warnings),
            blocked_reasons=tuple(blocked),
            differentiation_note="Initial cover in session; establishes clean baseline.",
        )

    last_1 = history[-1]
    last_3 = history[-3:]
    last_6 = history[-6:]

    # 1. Composition repetition
    if last_1.get("composition_id") == composition_id:
        penalty += 1.35
        warnings.append(f"consecutive_composition:{composition_id}")
    elif any(c.get("composition_id") == composition_id for c in last_6):
        penalty += 0.65
        warnings.append(f"recent_composition:{composition_id}")
    else:
        bonus += 0.22

    # 2. Family balance (strong anti-consecutive + gentle under-representation boost, never rigid cycle)
    if last_1.get("family_id") == family_id:
        penalty += 0.95
        warnings.append(f"consecutive_family:{family_id}")
    else:
        # Two rows of the 3x3 Instagram grid: each earlier use of this family in the last six
        # covers costs a little more, so learned preferences cannot stack one family on the
        # grid while a strong story/visual fit can still win.
        grid_repeats = sum(1 for c in last_6 if c.get("family_id") == family_id)
        if grid_repeats:
            penalty += 0.4 * grid_repeats
            warnings.append(f"grid_family_repeat:{family_id}x{grid_repeats}")

    fam_counts = Counter(c.get("family_id") for c in history if c.get("family_id"))
    avg_fam = len(history) / max(1, len(design_system.families))
    if fam_counts.get(family_id, 0) < avg_fam:
        bonus += 0.18
    elif fam_counts.get(family_id, 0) >= avg_fam + 2:
        penalty += 0.32
        warnings.append(f"overused_family_window:{family_id}")

    # 3. Palette & color family repetition
    pal_obj = design_system.palettes.get(palette_id)
    last_pal = design_system.palettes.get(str(last_1.get("palette_id") or ""))
    if last_1.get("palette_id") == palette_id:
        penalty += 0.85
        warnings.append(f"consecutive_palette:{palette_id}")
    elif any(c.get("palette_id") == palette_id for c in last_3):
        penalty += 0.40
    if pal_obj and last_pal and pal_obj.color_family == last_pal.color_family:
        penalty += 0.30
        warnings.append(f"consecutive_color_family:{pal_obj.color_family}")
    # Prevent consecutive dark-ground fatigue
    if pal_obj and pal_obj.luminance_mode == "dark":
        recent_darks = sum(
            1
            for c in last_3
            if (design_system.palettes.get(str(c.get("palette_id") or "")) or pal_obj).luminance_mode == "dark"
        )
        if recent_darks >= 2:
            penalty += 0.42
            warnings.append("dark_ground_streak")

    # 4. Typography pairing repetition
    if last_1.get("typography_id") == typography_id:
        penalty += 0.45
        warnings.append(f"consecutive_typography:{typography_id}")
    elif sum(1 for c in last_3 if c.get("typography_id") == typography_id) >= 2:
        penalty += 0.25

    # 5. Crop mode repetition
    if last_1.get("crop_mode") == crop_mode:
        penalty += 0.30
    elif sum(1 for c in last_3 if c.get("crop_mode") == crop_mode) >= 2:
        penalty += 0.18

    # 6. Headline structural pattern repetition
    if sum(1 for c in last_3 if c.get("headline_pattern") == headline_pattern) >= 2:
        penalty += 0.15
        warnings.append(f"repeated_headline_pattern:{headline_pattern}")

    # 7. Artwork ID repetition
    if artwork_id and any(c.get("artwork_id") == artwork_id for c in history):
        penalty += 2.2
        warnings.append(f"recent_artwork_reuse:{artwork_id}")

    # 8. Visual dHash perceptual similarity
    if artwork_dhash:
        max_sim = max(
            (dhash_similarity(artwork_dhash, str(c.get("dhash") or "")) for c in history if c.get("dhash")),
            default=0.0,
        )
        if max_sim >= 0.90:
            penalty += 1.6
            warnings.append(f"high_visual_similarity:{max_sim:.2f}")
        elif max_sim >= 0.82:
            penalty += 0.55

    # Build human-readable differentiation summary
    diffs: list[str] = []
    prev_fam = str(last_1.get("family_id") or "")
    prev_pal = str(last_1.get("palette_id") or "")
    if prev_fam and prev_fam != family_id:
        diffs.append(f"shifts family from {prev_fam} to {family_id}")
    if prev_pal and prev_pal != palette_id:
        diffs.append(f"pivots palette from {prev_pal} to {palette_id}")
    if last_1.get("crop_mode") and last_1.get("crop_mode") != crop_mode:
        diffs.append(f"changes crop grammar to {crop_mode}")
    note = (
        "Differentiates from previous cover: " + "; ".join(diffs) + "."
        if diffs
        else "Refreshes visual rhythm within recent feed window."
    )

    return DiversityEvaluation(
        penalty=round(penalty, 3),
        novelty_bonus=round(bonus, 3),
        net_adjustment=round(bonus - penalty, 3),
        warnings=tuple(warnings),
        blocked_reasons=tuple(blocked),
        differentiation_note=note,
    )


def summarize_portfolio_diversity(
    covers: list[dict[str, Any]],
    design_system: CoverDesignSystem,
) -> dict[str, Any]:
    """Compute portfolio-wide diversity diagnostics across a set of generated covers."""
    total = len(covers)
    if total == 0:
        return {"total": 0, "unique_families": 0, "unique_compositions": 0, "unique_palettes": 0}
    fams = Counter(c.get("family_id") for c in covers if c.get("family_id"))
    comps = Counter(c.get("composition_id") for c in covers if c.get("composition_id"))
    pals = Counter(c.get("palette_id") for c in covers if c.get("palette_id"))
    typos = Counter(c.get("typography_id") for c in covers if c.get("typography_id"))
    artworks = Counter(c.get("artwork_id") for c in covers if c.get("artwork_id"))
    consecutive_same_family = sum(
        1 for i in range(1, total) if covers[i].get("family_id") == covers[i - 1].get("family_id")
    )
    return {
        "total": total,
        "unique_families": len(fams),
        "available_families": len(design_system.families),
        "unique_compositions": len(comps),
        "unique_palettes": len(pals),
        "unique_typography_pairings": len(typos),
        "unique_artworks": len(artworks),
        "consecutive_same_family_pairs": consecutive_same_family,
        "family_distribution": dict(fams.most_common()),
        "palette_distribution": dict(pals.most_common(12)),
    }
