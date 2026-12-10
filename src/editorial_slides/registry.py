"""The owner-approved slide library: 30 designs with their suitability rules.

Source of truth for the selection: owner review of the Carousel Design Lab on 2026-12-08
(output/design_lab_v1/delivery/owner_selection_2026-12-08.json). Excluded as redundant:
A09, B07, C05, C06 and N2-01/02/03/04/07/09. Adding or removing a design needs owner approval.

Rule vocabulary (evaluated in suitability.py):
  requires  - hard conditions; a failing one blocks the design for that work
  avoid_on  - work traits that block the design
  prefers   - work traits that raise the design's rank
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from src.editorial_slides import family_a, family_b, family_c, family_n

OWNER_DECISION_DATE = "2026-12-08"
EXCLUDED_BY_OWNER = ("A09", "B07", "C05", "C06", "N2-01", "N2-02", "N2-03", "N2-04", "N2-07", "N2-09")


@dataclass(frozen=True)
class DesignSpec:
    id: str
    name: str
    family: str
    builder: Callable
    owner_note: str
    requires: tuple[str, ...] = ()
    avoid_on: tuple[str, ...] = ()
    prefers: tuple[str, ...] = ()
    roles: tuple[str, ...] = ("inner",)
    tags: tuple[str, ...] = field(default_factory=tuple)


def _d(id_, name, family, builders, note, **kw) -> DesignSpec:
    return DesignSpec(id=id_, name=name, family=family, builder=builders[id_], owner_note=note, **kw)


A, B, C, N = family_a.BUILDERS, family_b.BUILDERS, family_c.BUILDERS, family_n.BUILDERS
ART_BOOK, EDITORIAL, CATALOGUE, ADAPTIVE = "art_book", "contemporary_editorial", "museum_catalogue", "adaptive"

_SPECS = (
    _d("A01", "Plate Page", ART_BOOK, A, "kept"),
    _d("A02", "Facing Page Field", ART_BOOK, A, "loved; must stay", avoid_on=("very_wide",), prefers=("portrait",)),
    _d("A03", "Surname Masthead", ART_BOOK, A, "must stay", requires=("identified_artist", "surname_fits")),
    _d("A04", "Index Numeral", ART_BOOK, A, "must stay"),
    _d("A05", "Bleed with Editorial Tab", ART_BOOK, A, "kept", prefers=("portrait",)),
    _d("A06", "Loupe Detail", ART_BOOK, A, "only when the detail is good", requires=("meaningful_detail_loupe",), roles=("detail",)),
    _d("A07", "Tombstone Mat", ART_BOOK, A, "liked a lot; must stay"),
    _d("A08", "Cinematic Letterbox", ART_BOOK, A, "for sombre, dark paintings", avoid_on=("bright", "extreme_title"), prefers=("dark",)),
    _d("A10", "Marginalia", ART_BOOK, A, "must stay", avoid_on=("extreme_title",)),
    _d("B01", "Layered Knockout", EDITORIAL, B, "must stay", requires=("identified_artist", "surname_fits")),
    _d("B02", "Year Monument", EDITORIAL, B, "a different design, liked", requires=("year",), avoid_on=("extreme_title",)),
    _d("B03", "Swiss Data Grid", EDITORIAL, B, "among the most loved"),
    _d("B04", "Vertical Spine", EDITORIAL, B, "very beautiful", requires=("identified_artist", "surname_fits")),
    _d("B05", "Colour Field Aperture", EDITORIAL, B, "great colour harmony and backgrounds", prefers=("colourful",)),
    _d("B06", "Contact Strip", EDITORIAL, B, "better than A06 because it shows the whole work", roles=("inner", "detail")),
    _d("B08", "Brutalist Stack", EDITORIAL, B, "very sharp", avoid_on=("very_long_title",), prefers=("short_title",)),
    _d("B09", "Echo Split", EDITORIAL, B, "good when the detail shows something", requires=("meaningful_detail_strip",), roles=("detail",)),
    _d("B10", "Exhibition Poster", EDITORIAL, B, "sharp look", requires=("identified_artist", "surname_fits")),
    _d("C01", "Wall Label", CATALOGUE, C, "nice"),
    _d("C02", "Numbered Catalogue Entry", CATALOGUE, C, "very nice, gives the record"),
    _d("C03", "Specimen Sheet", CATALOGUE, C, "elegant"),
    _d("C04", "Collection Record", CATALOGUE, C, "giving the record is good"),
    _d("C07", "Chromatic Swatches", CATALOGUE, C, "seeing the palette is great; definitely stays", avoid_on=("monochrome",), prefers=("colourful",)),
    _d("C08", "Horizon Banner", CATALOGUE, C, "must stay", avoid_on=("extreme_title",), prefers=("wide",)),
    _d("C09", "Two-Up Comparison", CATALOGUE, C, "very good for comparisons", requires=("companion",), roles=("comparison",)),
    _d("C10", "Chapter Strip", CATALOGUE, C, "must stay", avoid_on=("extreme_title",), roles=("inner", "chapter")),
    _d("N2-05", "Swiss Spine and Plate", ADAPTIVE, N, "must stay"),
    _d("N2-06", "Chromatic Field Aperture", ADAPTIVE, N, "definitely stays"),
    _d("N2-08", "Layered Typographic Bridge", ADAPTIVE, N, "definitely stays"),
    _d("N2-10", "Quiet Gallery Stage", ADAPTIVE, N, "definitely stays", roles=("inner", "closer")),
)

DESIGNS: dict[str, DesignSpec] = {s.id: s for s in _SPECS}


def get_design(design_id: str) -> DesignSpec:
    try:
        return DESIGNS[design_id]
    except KeyError:
        raise KeyError(f"unknown or owner-excluded design: {design_id}") from None


def owner_library_ids() -> list[str]:
    return list(DESIGNS)
