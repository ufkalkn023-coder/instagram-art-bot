"""Which library designs fit a given artwork, and why.

Rules are deterministic and explainable: each decision carries the failing condition so a
reviewer can see why a design was skipped (for example A06 when the detail is not meaningful).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from src.editorial_slides.analysis import analyze, pick_detail
from src.editorial_slides.registry import DESIGNS, DesignSpec
from src.editorial_slides.work import SlideWork

SURNAME_MAX = 12
VERY_LONG_TITLE = 90
EXTREME_TITLE = 120  # fixed-height title boxes clip beyond this; shorten the display title instead
SHORT_TITLE = 60
DARK_LUM = 0.35
BRIGHT_LUM = 0.62
MONOCHROME_SAT = 0.12
COLOURFUL_SAT = 0.25

# detail windows exactly as the detail-led designs cut them
DETAIL_PROBES = {
    "loupe": (0.34, 1080 / 840, (1080, 840)),  # A06
    "strip": (0.30, 540 / 1350, (540, 1350)),  # B09
}


@dataclass(frozen=True)
class Suitability:
    design_id: str
    ok: bool
    score: float
    blocked_by: tuple[str, ...] = ()
    matched_prefs: tuple[str, ...] = ()
    detail: dict = field(default_factory=dict)


def traits(work: SlideWork, has_companion: bool = False) -> dict:
    an = analyze(work.path)
    c = work.credits
    details = {k: pick_detail(work.path, frac=f, aspect=a, display=d) for k, (f, a, d) in DETAIL_PROBES.items()}
    return {
        "identified_artist": c.artist_identified,
        "surname_fits": 0 < len(c.surname) <= SURNAME_MAX,
        "year": bool(c.year),
        "companion": has_companion,
        "meaningful_detail_loupe": details["loupe"].meaningful,
        "meaningful_detail_strip": details["strip"].meaningful,
        "very_wide": an["aspect"] > 1.7,
        "wide": an["aspect"] >= 1.2,
        "portrait": an["aspect"] < 0.95,
        "dark": an["lum"] <= DARK_LUM,
        "bright": an["lum"] > BRIGHT_LUM,
        "monochrome": an["saturation"] < MONOCHROME_SAT,
        "colourful": an["saturation"] >= COLOURFUL_SAT,
        "short_title": len(c.title) <= SHORT_TITLE,
        "very_long_title": len(c.title) > VERY_LONG_TITLE,
        "extreme_title": len(c.title) > EXTREME_TITLE,
        "_detail": {k: {"box": d.box, "meaningful": d.meaningful, "reasons": list(d.reasons),
                     "energy_ratio": d.energy_ratio, "lum_std": d.lum_std, "flat_share": d.flat_share,
                     "source_px": d.source_px, "upscale": d.upscale} for k, d in details.items()},
    }


def assess(spec: DesignSpec, work: SlideWork, t: dict | None = None, has_companion: bool = False) -> Suitability:
    t = t or traits(work, has_companion)
    blocked = tuple(f"requires:{r}" for r in spec.requires if not t[r]) + tuple(
        f"avoid:{a}" for a in spec.avoid_on if t[a]
    )
    prefs = tuple(p for p in spec.prefers if t[p])
    detail = {k: v for k, v in t["_detail"].items() if f"meaningful_detail_{k}" in spec.requires}
    return Suitability(
        design_id=spec.id,
        ok=not blocked,
        score=0.0 if blocked else 1.0 + 0.5 * len(prefs),
        blocked_by=blocked,
        matched_prefs=prefs,
        detail=detail,
    )


def suitable_designs(work: SlideWork, has_companion: bool = False, role: str | None = None) -> list[Suitability]:
    """All library designs assessed for one work, suitable ones first (highest score first)."""
    t = traits(work, has_companion)
    specs = [s for s in DESIGNS.values() if role is None or role in s.roles]
    out = [assess(s, work, t, has_companion) for s in specs]
    return sorted(out, key=lambda s: (-s.score, s.design_id))
