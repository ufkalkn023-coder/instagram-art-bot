"""Cover Design System V1 — strongly-typed loader, APCA contrast math, and query layer.

Loads `data/cover_lab/design_system_v1.json` as the single machine-readable source
of truth used directly by the Creative Director, Renderer, Diversity Engine, and QA.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.contain_policy import composition_is_contain_safe, contain_only_enabled
from src.cover_lab.paths import resolve_cover_lab_paths


def disabled_cover_families() -> frozenset[str]:
    """Families Cover Lab selection never uses (config.COVER_DISABLED_FAMILIES, owner decision K2).

    The environment variable ``ARTFOLIO_COVER_DISABLED_FAMILIES`` can add families, never
    re-enable one.
    """
    try:
        import config

        base = set(getattr(config, "COVER_DISABLED_FAMILIES", ()) or ())
    except ImportError:  # pragma: no cover - config is always importable in the repo
        base = set()
    extra = os.environ.get("ARTFOLIO_COVER_DISABLED_FAMILIES", "")
    base.update(x.strip() for x in extra.split(",") if x.strip())
    return frozenset(base)


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(c * 2 for c in cleaned)
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {hex_color}")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(round(c)))) for c in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def apca_contrast_lc(text_hex: str, bg_hex: str) -> float:
    """Compute signed APCA-W3 0.0.98G perceptual lightness contrast Lc in [-108, +106].

    Positive Lc = dark text on light background; negative Lc = light text on dark background.
    Absolute value |Lc| >= 60 is strong editorial headline readability; >= 45 for large display/credits.
    """
    tr, tg, tb = hex_to_rgb(text_hex)
    br, bg, bb = hex_to_rgb(bg_hex)

    def _y(r: int, g: int, b: int) -> float:
        ys = (
            0.2126729 * ((r / 255.0) ** 2.4)
            + 0.7151522 * ((g / 255.0) ** 2.4)
            + 0.0721750 * ((b / 255.0) ** 2.4)
        )
        if ys < 0.022:
            ys += (0.022 - ys) ** 1.414
        return ys

    yt = _y(tr, tg, tb)
    yb = _y(br, bg, bb)
    if abs(yb - yt) < 0.0005:
        return 0.0
    if yb > yt:
        sapc = ((yb**0.56) - (yt**0.57)) * 1.14
        lc = 0.0 if sapc < 0.1 else (sapc - 0.027) * 100.0
    else:
        sapc = ((yb**0.65) - (yt**0.62)) * 1.14
        lc = 0.0 if sapc > -0.1 else (sapc + 0.027) * 100.0
    return round(lc, 2)


def relative_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb(hex_color)
    def _lin(c: int) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def wcag_contrast_ratio(hex_a: str, hex_b: str) -> float:
    la = relative_luminance(hex_a)
    lb = relative_luminance(hex_b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


def color_distance_lab_approx(hex_a: str, hex_b: str) -> float:
    """Fast perceptual RGB-weighted distance normalized to [0, 1]."""
    r1, g1, b1 = hex_to_rgb(hex_a)
    r2, g2, b2 = hex_to_rgb(hex_b)
    rmean = (r1 + r2) / 2.0
    dr, dg, db = r1 - r2, g1 - g2, b1 - b2
    dist = math.sqrt(
        (2.0 + rmean / 256.0) * dr * dr
        + 4.0 * dg * dg
        + (2.0 + (255.0 - rmean) / 256.0) * db * db
    )
    return min(1.0, dist / 765.0)


@dataclass(frozen=True)
class DesignFamily:
    id: str
    name: str
    tagline: str
    editorial_spirit: str
    pinterest_lineage: str
    visual_generation_methods: tuple[str, ...]
    preferred_moods: tuple[str, ...]
    preferred_word_range: tuple[int, int]
    signature_traits: tuple[str, ...]


@dataclass(frozen=True)
class CompositionSpec:
    id: str
    family_id: str
    name: str
    layout_engine: str
    description: str
    generation_method: str
    crop_mode: str
    layering_mode: str
    texture_default: str
    graphic_components: tuple[str, ...]
    negative_space_ratio: float
    preferred_aspect: str  # "portrait" | "landscape" | "square" | "any"
    requires_high_res_zoom: bool
    preferred_headline_words: tuple[int, int]
    emotional_affinities: tuple[str, ...]
    brand_placement: str
    default_palette_ids: tuple[str, ...]
    default_typography_ids: tuple[str, ...]
    # Optional layout parameters (grid, placement, locks) read by parametric layout engines.
    params: dict[str, Any] = field(default_factory=dict)
    # Optional artwork/story suitability rules scored by the Creative Director.
    suitability: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PaletteSpec:
    id: str
    name: str
    ground: str
    surface: str
    ink: str
    muted_ink: str
    accent: str
    knockout_ink: str
    temperature: str  # "warm" | "cool" | "neutral"
    luminance_mode: str  # "light" | "dark" | "vivid"
    color_family: str  # "paper" | "red" | "blue" | "green" | "yellow" | "dark" | "earth" | "rose" | "slate"
    moods: tuple[str, ...]
    apca_ink_on_ground: float
    apca_muted_on_ground: float


@dataclass(frozen=True)
class TypographyPairing:
    id: str
    name: str
    display_family: str
    display_weight: int
    display_style: str
    display_uppercase: bool
    display_tracking_em: float
    accent_family: str
    accent_weight: int
    accent_style: str
    meta_family: str
    meta_weight: int
    moods: tuple[str, ...]
    recommended_families: tuple[str, ...]
    license: str


class CoverDesignSystem:
    """Machine-readable Cover Design System V1 runtime registry."""

    def __init__(self, raw: dict[str, Any], source_path: Path | None = None):
        self.raw = raw
        self.source_path = source_path
        self.version: str = str(raw["version"])
        self.canvas: dict[str, Any] = dict(raw["canvas"])
        self.typography_rules: dict[str, Any] = dict(raw["typography_rules"])
        self.qa_rules: dict[str, Any] = dict(raw["qa_rules"])
        self.graphic_components: dict[str, dict[str, Any]] = {
            c["id"]: dict(c) for c in raw["graphic_components"]
        }
        self.textures: dict[str, dict[str, Any]] = {
            t["id"]: dict(t) for t in raw["textures"]
        }
        self.masking_modes: dict[str, dict[str, Any]] = {
            m["id"]: dict(m) for m in raw["masking_modes"]
        }

        self.families: dict[str, DesignFamily] = {
            f["id"]: DesignFamily(
                id=f["id"],
                name=f["name"],
                tagline=f["tagline"],
                editorial_spirit=f["editorial_spirit"],
                pinterest_lineage=f["pinterest_lineage"],
                visual_generation_methods=tuple(f["visual_generation_methods"]),
                preferred_moods=tuple(f["preferred_moods"]),
                preferred_word_range=(int(f["preferred_word_range"][0]), int(f["preferred_word_range"][1])),
                signature_traits=tuple(f["signature_traits"]),
            )
            for f in raw["families"]
        }

        self.compositions: dict[str, CompositionSpec] = {
            c["id"]: CompositionSpec(
                id=c["id"],
                family_id=c["family_id"],
                name=c["name"],
                layout_engine=c["layout_engine"],
                description=c["description"],
                generation_method=c["generation_method"],
                crop_mode=c["crop_mode"],
                layering_mode=c["layering_mode"],
                texture_default=c["texture_default"],
                graphic_components=tuple(c["graphic_components"]),
                negative_space_ratio=float(c["negative_space_ratio"]),
                preferred_aspect=c["preferred_aspect"],
                requires_high_res_zoom=bool(c["requires_high_res_zoom"]),
                preferred_headline_words=(
                    int(c["preferred_headline_words"][0]),
                    int(c["preferred_headline_words"][1]),
                ),
                emotional_affinities=tuple(c["emotional_affinities"]),
                brand_placement=c["brand_placement"],
                default_palette_ids=tuple(c["default_palette_ids"]),
                default_typography_ids=tuple(c["default_typography_ids"]),
                params=dict(c.get("params") or {}),
                suitability=dict(c.get("suitability") or {}),
            )
            for c in raw["compositions"]
        }

        self.palettes: dict[str, PaletteSpec] = {
            p["id"]: PaletteSpec(
                id=p["id"],
                name=p["name"],
                ground=p["ground"],
                surface=p["surface"],
                ink=p["ink"],
                muted_ink=p["muted_ink"],
                accent=p["accent"],
                knockout_ink=p["knockout_ink"],
                temperature=p["temperature"],
                luminance_mode=p["luminance_mode"],
                color_family=p["color_family"],
                moods=tuple(p["moods"]),
                apca_ink_on_ground=float(p["apca_ink_on_ground"]),
                apca_muted_on_ground=float(p["apca_muted_on_ground"]),
            )
            for p in raw["palettes"]
        }

        self.typography_pairings: dict[str, TypographyPairing] = {
            t["id"]: TypographyPairing(
                id=t["id"],
                name=t["name"],
                display_family=t["display_family"],
                display_weight=int(t["display_weight"]),
                display_style=t["display_style"],
                display_uppercase=bool(t["display_uppercase"]),
                display_tracking_em=float(t["display_tracking_em"]),
                accent_family=t["accent_family"],
                accent_weight=int(t["accent_weight"]),
                accent_style=t["accent_style"],
                meta_family=t["meta_family"],
                meta_weight=int(t["meta_weight"]),
                moods=tuple(t["moods"]),
                recommended_families=tuple(t["recommended_families"]),
                license=t["license"],
            )
            for t in raw["typography_pairings"]
        }

    @classmethod
    def load(cls, path: Path | None = None) -> "CoverDesignSystem":
        target = path or resolve_cover_lab_paths().design_system_path
        raw = json.loads(Path(target).read_text(encoding="utf-8"))
        return cls(raw, source_path=Path(target))

    def compositions_for_family(self, family_id: str) -> list[CompositionSpec]:
        comps = [c for c in self.compositions.values() if c.family_id == family_id]
        if contain_only_enabled():
            comps = [c for c in comps if composition_is_contain_safe(c)]
        return comps

    def is_selectable(self, family_or_composition_id: str) -> bool:
        """False for a disabled family (owner decision K2) or a composition in one.

        With ``ARTFOLIO_CONTAIN_ONLY`` set, a composition that crops the work or draws over
        it, or a family without any contain-safe composition, is not selectable either.
        """
        comp = self.compositions.get(family_or_composition_id)
        family_id = comp.family_id if comp is not None else family_or_composition_id
        if family_id in disabled_cover_families():
            return False
        if contain_only_enabled():
            if comp is not None:
                return composition_is_contain_safe(comp)
            return any(composition_is_contain_safe(c) for c in self.compositions.values()
                       if c.family_id == family_id)
        return True

    def selectable_compositions(self) -> list[CompositionSpec]:
        disabled = disabled_cover_families()
        comps = [c for c in self.compositions.values() if c.family_id not in disabled]
        if contain_only_enabled():
            comps = [c for c in comps if composition_is_contain_safe(c)]
        return comps

    def contain_safe_composition_ids(self) -> set[str]:
        disabled = disabled_cover_families()
        return {c.id for c in self.compositions.values()
                if c.family_id not in disabled and composition_is_contain_safe(c)}

    def summary(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "families_count": len(self.families),
            "compositions_count": len(self.compositions),
            "palettes_count": len(self.palettes),
            "typography_pairings_count": len(self.typography_pairings),
            "graphic_components_count": len(self.graphic_components),
            "textures_count": len(self.textures),
            "masking_modes_count": len(self.masking_modes),
            "families": list(self.families.keys()),
        }
