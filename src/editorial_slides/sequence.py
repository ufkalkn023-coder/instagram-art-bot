"""Plan a carousel's inner slides: slide roles, one creative direction and a design per slide.

The planner is pure and deterministic. It takes the suitability traits of each inner work
(``suitability.traits``) in carousel order and returns, per slide, a role and a ranked list
of owner-approved designs. Nothing here renders or reads images.

Rhythm (decided by the works, not a fixed template):
  opener   first inner slide: a strong, image-led design
  detail   at most one middle slide, only when a work has a genuinely meaningful detail
  editorial the other middle slides
  closer   last inner slide: a memorable, quieter design (tombstone, record, gallery stage)

Coherence: one family (art book, contemporary editorial or museum catalogue) carries the
carousel; the adaptive N designs may bridge. Another family is used only when neither the
chosen family nor the adaptive designs fit a work. No design repeats within a carousel.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from src.editorial_slides.registry import ADAPTIVE, ART_BOOK, CATALOGUE, DESIGNS, EDITORIAL
from src.editorial_slides.suitability import assess

FAMILIES = (ART_BOOK, EDITORIAL, CATALOGUE)

ROLE_OPENER = "opener"
ROLE_MIDDLE = "editorial"
ROLE_DETAIL = "detail"
ROLE_CLOSER = "closer"

# image-led designs that open a carousel well
OPENER_PREFERRED = frozenset({"A05", "A01", "A02", "A08", "A03", "B01", "B05", "B10", "C08", "C01", "N2-06", "N2-08"})
# quieter, memorable designs for the last slide
CLOSER_PREFERRED = frozenset({"N2-10", "A07", "C04", "C02", "A04", "B04", "C07"})
# designs that show a detail; A06 and B09 carry the owner's "only when the detail is good" rule
DETAIL_DESIGNS = frozenset({"A06", "B09", "B06", "C10"})
# designs that cover-crop the whole work (A05 trims up to ~12% of a portrait); never on multi-panel works
CROPS_WHOLE_WORK = frozenset({"A05"})
# needs a second work on the same slide; a Studio carousel shows each work once, so never planned
NEEDS_COMPANION = frozenset({"C09"})
# designs that set the maker's surname as monumental type; callers block them for works whose
# maker's name order is unknown to the surname rule (East Asian names put the family name first)
SURNAME_DESIGNS = frozenset({"A03", "B01", "B04", "B10", "N2-08"})
# layout guards found in integration renders (2026-12-09): N2-08 leaves the lower half empty
# under a very wide work, because its plate is capped at 780 px wide
LAYOUT_GUARDS = {"N2-08": ("very_wide",)}

PRIMARY_BONUS = 1.0
ADAPTIVE_BONUS = 0.8
ROLE_BONUS = 1.0
JITTER = 0.6
# a design used in recent carousels gives way to a fresh one (per recent use, at most 3)
FRESHNESS_PENALTY = 0.6
MODERN_YEAR = 1860

_CATALOGUE_KINDS = re.compile(
    r"print|woodcut|woodblock|etching|engraving|lithograph|drawing|photograph|albumen|gelatin|daguerreotype|"
    r"sculpture|bronze|marble|terracotta|ceramic|porcelain|earthenware|stoneware|textile|tapestry|silk|"
    r"vessel|coin|medal|manuscript|miniature|ivory|armor|armour|furniture|jewel|enamel|glass|lacquer|object"
)
_PAINTING_KINDS = re.compile(r"painting|oil|tempera|panel|canvas|fresco|gouache|watercolou?r|pastel")


@dataclass(frozen=True)
class SlotInput:
    """One inner work: its id, suitability traits and light metadata for the direction choice."""

    cid: str
    traits: Mapping
    kind: str = ""
    year: int | None = None
    multi_panel: bool = False
    blocked: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SlotPlan:
    index: int
    cid: str
    role: str
    candidates: tuple[str, ...]  # ranked; [0] is the planned design, the rest are fallbacks
    pinned: bool = False

    @property
    def design_id(self) -> str | None:
        return self.candidates[0] if self.candidates else None


@dataclass(frozen=True)
class CarouselPlan:
    family: str
    slots: tuple[SlotPlan, ...]
    family_scores: Mapping[str, float] = field(default_factory=dict)


def _jitter(*parts: object) -> float:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / 2**32


def _assign_roles(slots: Sequence[SlotInput]) -> list[str]:
    n = len(slots)
    if n == 0:
        return []
    if n == 1:
        return [ROLE_OPENER]
    roles = [ROLE_OPENER, *[ROLE_MIDDLE] * (n - 2), ROLE_CLOSER]
    best, best_ratio = None, 0.0
    for i in range(1, n - 1):
        t = slots[i].traits
        if not (t.get("meaningful_detail_loupe") or t.get("meaningful_detail_strip")):
            continue
        ratio = max(float((t.get("_detail") or {}).get(k, {}).get("energy_ratio") or 0) for k in ("loupe", "strip"))
        if ratio > best_ratio:
            best, best_ratio = i, ratio
    if best is not None:
        roles[best] = ROLE_DETAIL
    return roles


def _role_fits(design_id: str, role: str, traits: Mapping) -> bool:
    spec = DESIGNS[design_id]
    if design_id in NEEDS_COMPANION:
        return False
    if role == ROLE_DETAIL and design_id in DETAIL_DESIGNS:
        return True
    return "inner" in spec.roles or (role == ROLE_CLOSER and "closer" in spec.roles)


def _suitable(slot: SlotInput, role: str, allowed: frozenset[str]) -> dict[str, float]:
    """Suitability score of every design the rules allow for this work in this role."""
    out: dict[str, float] = {}
    for design_id in sorted(allowed):
        if design_id in CROPS_WHOLE_WORK and slot.multi_panel:
            continue
        if design_id in slot.blocked or any(slot.traits.get(t) for t in LAYOUT_GUARDS.get(design_id, ())):
            continue
        if not _role_fits(design_id, role, slot.traits):
            continue
        verdict = assess(DESIGNS[design_id], None, dict(slot.traits))  # type: ignore[arg-type]
        if verdict.ok:
            out[design_id] = verdict.score
    return out


def _affinity(slot: SlotInput) -> dict[str, float]:
    kind = (slot.kind or "").lower()
    aff = dict.fromkeys(FAMILIES, 0.0)
    if _CATALOGUE_KINDS.search(kind):
        aff[CATALOGUE] += 1.0
    if slot.year is not None and slot.year >= MODERN_YEAR:
        aff[EDITORIAL] += 1.0
    elif _PAINTING_KINDS.search(kind) and not _CATALOGUE_KINDS.search(kind):
        aff[ART_BOOK] += 1.0
    return aff


def _choose_family(slots, roles, allowed, seed) -> tuple[str, dict[str, float]]:
    scores: dict[str, float] = {}
    n = max(1, len(slots))
    for fam in FAMILIES:
        coverage, fit, affinity = 0, 0.0, 0.0
        for slot, role in zip(slots, roles):
            fam_scores = [s for d, s in _suitable(slot, role, allowed).items() if DESIGNS[d].family == fam]
            if fam_scores:
                coverage += 1
                fit += max(fam_scores)
            affinity += _affinity(slot)[fam]
        scores[fam] = round(3.0 * coverage / n + fit / n + 1.5 * affinity / n + 0.5 * _jitter(seed, "family", fam), 4)
    return max(FAMILIES, key=lambda f: (scores[f], f)), scores


def _ranked(slot, role, index, family, allowed, seed, recent) -> list[str]:
    suitable = _suitable(slot, role, allowed)
    ranked: list[tuple[int, float, str]] = []
    for design_id, base in suitable.items():
        fam = DESIGNS[design_id].family
        tier = 0 if fam in (family, ADAPTIVE) else 1
        score = base + (PRIMARY_BONUS if fam == family else ADAPTIVE_BONUS if fam == ADAPTIVE else 0.0)
        if role == ROLE_OPENER and design_id in OPENER_PREFERRED:
            score += ROLE_BONUS
        elif role == ROLE_CLOSER and design_id in CLOSER_PREFERRED:
            score += ROLE_BONUS
        elif role == ROLE_DETAIL and design_id in DETAIL_DESIGNS:
            score += 2 * ROLE_BONUS
        elif role != ROLE_DETAIL and design_id in DETAIL_DESIGNS - {"B06", "C10"}:
            continue  # A06 and B09 only ever appear as the planned detail slide
        score += JITTER * _jitter(seed, index, design_id)
        score -= FRESHNESS_PENALTY * min(int(recent.get(design_id, 0)), 3)
        ranked.append((tier, -score, design_id))
    return [d for _, _, d in sorted(ranked)]


def plan_carousel(
    slots: Sequence[SlotInput],
    *,
    seed: str = "",
    pinned: Mapping[int, str] | None = None,
    allowed: frozenset[str] | None = None,
    recent: Mapping[str, int] | None = None,
) -> CarouselPlan:
    """Plan roles and designs for the inner slides (cover excluded) in carousel order.

    ``recent`` counts design use in the latest carousels; it lowers a design's rank inside
    the chosen direction but never changes the direction itself.
    """
    recent = dict(recent or {})
    allowed = frozenset(DESIGNS) if allowed is None else frozenset(allowed) & frozenset(DESIGNS)
    pinned = {i: d for i, d in (pinned or {}).items() if 0 <= i < len(slots) and d in DESIGNS}
    roles = _assign_roles(slots)
    family, family_scores = _choose_family(slots, roles, allowed, seed)

    ranked = {i: _ranked(slot, roles[i], i, family, allowed, seed, recent) for i, slot in enumerate(slots)}
    chosen: dict[int, str] = dict(pinned)
    order = [0, len(slots) - 1, *[i for i, r in enumerate(roles) if r == ROLE_DETAIL], *range(1, len(slots) - 1)]
    for i in order:
        if i not in ranked or i in chosen:
            continue
        free = [d for d in ranked[i] if d not in chosen.values()]
        if free:
            chosen[i] = free[0]

    plans = []
    for i, slot in enumerate(slots):
        others = {d for j, d in chosen.items() if j != i}
        if i in pinned:
            cands: tuple[str, ...] = (pinned[i],)
        else:
            first = chosen.get(i)
            rest = [d for d in ranked[i] if d != first and d not in others]
            cands = tuple(([first] if first else []) + rest)
        plans.append(SlotPlan(index=i, cid=slot.cid, role=roles[i], candidates=cands, pinned=i in pinned))
    return CarouselPlan(family=family, slots=tuple(plans), family_scores=family_scores)
