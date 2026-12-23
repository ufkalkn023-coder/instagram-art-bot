"""Contain-only image policy for autonomous carousels (owner decision 2026-12-11).

Autonomous packages are approved without a human looking at them, so every slide must show
the whole artwork (no crop, no detail loupe) and nothing may be drawn over the work. This
module names the cover compositions and inner-slide designs that satisfy that rule.

``ARTFOLIO_CONTAIN_ONLY=1`` narrows Cover Lab selection and the inner-slide planner to
those designs. The flag can only narrow choices; it never re-enables a disabled family or
an owner-excluded slide design. The autonomous gate re-checks the stored manifest, so the
flag is a way to avoid wasted renders, not the safety boundary.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

CONTAIN_ONLY_ENV = "ARTFOLIO_CONTAIN_ONLY"

# Cover Lab crop modes that place the whole artwork on the canvas.
WHOLE_PLATE_CROPS = frozenset({"uncropped_plate", "balanced_plate", "vertical_plate", "landscape_plate"})
# Layering modes that leave the artwork untouched (no mask, seam, knockout or shape over it).
CLEAN_LAYERING_MODES = frozenset({"clean_plane"})
# Graphic components drawn across the plate rather than in the margin.
OVERLAY_COMPONENTS = frozenset({"registration_crosshairs"})
# Compositions whose headline strips lie over the lower edge of the work (owner decision
# 2026-12-23). Their labels say "clean_plane", so they are named here.
STRIP_OVER_WORK_COMPOSITIONS = frozenset({"ac_label_strips", "ac_taped_print"})

# Inner-slide designs that crop the work: bleed crops and detail loupes or strips.
CROPPING_INNER_DESIGNS = frozenset({"A05", "A06", "B06", "B09", "C10"})

# Design Library V2 covers (the cover experiment) that show the whole cover work with nothing
# over it. An allowlist: a new design stays out until it is checked. The others crop the work
# (V02, V05, V08, V09, V14), cover part of it (V06 tissue, V13 tape) or can render without it (V12).
V2_COVER_ENGINE = "design_library_v2"
WHOLE_WORK_V2_COVERS = frozenset({"V01", "V03", "V04", "V07", "V10", "V11", "V15"})


def contain_only_enabled() -> bool:
    return os.environ.get(CONTAIN_ONLY_ENV, "").strip().lower() in {"1", "true", "yes"}


def composition_is_contain_safe(composition: Any) -> bool:
    """True for a Cover Lab composition that shows the whole work with nothing over it.

    These are labels; ``tests/cover_lab/test_whole_work_covers.py`` measures the layouts behind them.
    """
    if getattr(composition, "id", None) in STRIP_OVER_WORK_COMPOSITIONS:
        return False
    crop = getattr(composition, "crop_mode", None)
    layering = getattr(composition, "layering_mode", None)
    components = set(getattr(composition, "graphic_components", ()) or ())
    return crop in WHOLE_PLATE_CROPS and layering in CLEAN_LAYERING_MODES and not components & OVERLAY_COMPONENTS


def allowed_inner_designs(all_designs: frozenset[str] | set[str]) -> frozenset[str]:
    return frozenset(all_designs) - CROPPING_INNER_DESIGNS


def manifest_contain_violations(manifest: Mapping[str, Any], *, safe_composition_ids: set[str] | None = None) -> list[str]:
    """Contain-only violations recorded in a Studio manifest (cover and inner slides).

    ``safe_composition_ids`` is the set of contain-safe Cover Lab composition ids; when it
    is ``None`` the stored crop mode is checked instead (used where the Cover Lab design
    system is not available, e.g. in CI).
    """
    issues: list[str] = []
    cover = manifest.get("cover_design") if isinstance(manifest.get("cover_design"), Mapping) else None
    if cover and cover.get("engine") == V2_COVER_ENGINE:
        design = str(cover.get("design_id") or "")
        if design not in WHOLE_WORK_V2_COVERS:
            issues.append(f"cover_design_not_contain_safe:{design or 'unknown'}")
        if cover.get("qa_passed") is not True:
            issues.append("cover_v2_qa_not_passed")
    elif not cover or cover.get("engine") != "cover_lab":
        # The legacy Pillow cover fills the canvas with ImageOps.fit, which crops the work.
        issues.append("cover_not_contain_engine")
    else:
        composition = str(cover.get("composition_id") or "")
        if safe_composition_ids is not None:
            if composition not in safe_composition_ids:
                issues.append(f"cover_composition_not_contain_safe:{composition or 'unknown'}")
        elif composition in STRIP_OVER_WORK_COMPOSITIONS:
            issues.append(f"cover_composition_not_contain_safe:{composition}")
        elif cover.get("crop_mode") not in WHOLE_PLATE_CROPS:
            issues.append(f"cover_crop_mode:{cover.get('crop_mode') or 'unknown'}")
        if cover.get("qa_passed") is not True:
            issues.append("cover_lab_qa_not_passed")
    inner = manifest.get("inner_slides") if isinstance(manifest.get("inner_slides"), Mapping) else None
    slides = inner.get("slides") if inner else None
    expected = len(manifest.get("artworks") or [])
    if not isinstance(slides, list) or len(slides) != expected:
        issues.append("inner_slide_designs_unrecorded")
    else:
        for slide in slides:
            design = str((slide or {}).get("design_id") or "")
            if not design:
                issues.append(f"inner_slide_legacy_render:{(slide or {}).get('slide')}")
            elif design in CROPPING_INNER_DESIGNS:
                issues.append(f"inner_slide_crops:{design}")
    return issues
