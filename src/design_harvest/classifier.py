"""Automated local classification, movement detection, family mapping, and visual feature extraction.

Runs 100% locally via deterministic rules + Pillow/NumPy (zero paid AI calls required).
Strictly follows Artfolio's zero-fabrication rule: visual fields (dominant colors, contrast,
dhash, texture variance) are ONLY populated when computed from real image bytes or structured
template JSON—never guessed or fabricated.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from src.cover_lab.artwork_analysis import compute_dhash, extract_pigment_swatches

# Spam / low-quality / irrelevant title filter
_JUNK_TITLE_RE = re.compile(
    r"(?:^[0-9a-f]{24,}|^dsc_?\d+|^img_?\d+|^pxl_\d+|^screenshot|whatsapp\s+image|watermark|shutterstock|gettyimages|istockphoto|dreamstime|123rf|alamy|depositphotos)",
    re.IGNORECASE,
)

_MOVEMENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("bauhaus", re.compile(r"\b(?:bauhaus|weimar|dessau|moholy|kandinsky|bayer|albers)\b", re.I)),
    ("swiss_international", re.compile(r"\b(?:swiss|international\s+typographic|helvetic|brockmann|grid\s+poster|basel)\b", re.I)),
    ("constructivism", re.compile(r"\b(?:constructivis|rodchenko|lissitzky|agitprop|avant[- ]?garde|suprematis)\b", re.I)),
    ("art_deco", re.compile(r"\b(?:art\s+deco|cassandre|streamline|1920s|1930s\s+poster|jazz\s+age)\b", re.I)),
    ("art_nouveau", re.compile(r"\b(?:art\s+nouveau|jugendstil|secession|mucha|toulouse[- ]?lautrec|cheret|belle\s+epoque)\b", re.I)),
    ("ukiyo_e", re.compile(r"\b(?:ukiyo[- ]?e|woodblock|hiroshige|hokusai|utamaro|japanese\s+print|edo\s+period|meiji)\b", re.I)),
    ("botanical_engraving", re.compile(r"\b(?:botanical|flora|herbarium|natural\s+history|engraving|etching|copperplate|woodcut|audubon|redoute)\b", re.I)),
    ("brutalist", re.compile(r"\b(?:brutalis|punk|xerox|acid|rave|zine|risograph|riso)\b", re.I)),
    ("mid_century", re.compile(r"\b(?:mid[- ]?century|atomic|1950s|1960s|modernis|paul\s+rand|saul\s+bass)\b", re.I)),
    ("editorial_vintage", re.compile(r"\b(?:vintage|antique|historical\s+advertising|trade\s+card|chromolithograph|lithograph|wpa|travel\s+poster|exhibition\s+poster)\b", re.I)),
    ("minimalist", re.compile(r"\b(?:minimal|nordic|quiet\s+luxury|japanese\s+minimal|monograph|clean)\b", re.I)),
]

# Category inference patterns when source does not hard-assign a category
_CATEGORY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("texture_effect", re.compile(r"\b(?:texture|paper\s+grain|halftone|linen|fabric|plaster|concrete|stone|wood\s+grain|parchment|canvas\s+texture|metal\s+surface|marble)\b", re.I)),
    ("book_magazine_cover", re.compile(r"\b(?:book\s+cover|bookbinding|title\s+page|magazine\s+cover|dust\s+jacket|frontispiece|journal\s+cover|periodical|almanac|pamphlet\s+cover|folio|bookplate)\b", re.I)),
    ("pattern_motif", re.compile(r"\b(?:pattern|wallpaper|textile|tile|motif|arabesque|damask|geometric\s+pattern|repeat\s+design|border\s+design|endpaper|frieze)\b", re.I)),
    ("graphic_component", re.compile(r"\b(?:ornament|vignette|fleuron|emblem|crest|seal|stamp|badge|icon|arrow|divider|frame|cartouche|initial\s+letter|drop\s+cap|svg|clipart|symbol|geometric\s+shape|collage\s+element)\b", re.I)),
    ("graphic_design_poster", re.compile(r"\b(?:poster|affiche|plakat|placard|broadside|billboard|exhibition|advertising|advertisement|typography|type\s+specimen|letterpress|flyer|playbill|program|menu|ticket|label)\b", re.I)),
    ("illustration", re.compile(r"\b(?:illustration|engraving|etching|woodcut|woodblock|lithograph|botanical|drawing|print|plate|sketch|watercolor|gouache|diagram|chart|map)\b", re.I)),
]


def is_junk_title(title: str) -> bool:
    t = str(title or "").strip()
    if len(t) < 3:
        return True
    return bool(_JUNK_TITLE_RE.search(t))


def classify_design_category(
    *,
    title: str,
    tags: list[str] | None = None,
    object_types: list[str] | None = None,
    hint_category: str = "",
    mime: str = "",
) -> str:
    if hint_category in (
        "font_family",
        "editable_template",
        "texture_effect",
        "graphic_design_poster",
        "illustration",
        "book_magazine_cover",
        "graphic_component",
        "pattern_motif",
    ):
        return hint_category
    if "svg" in (mime or "").lower():
        return "graphic_component"
    blob = " ".join([title or "", " ".join(tags or []), " ".join(object_types or [])])
    for cat, pat in _CATEGORY_PATTERNS:
        if pat.search(blob):
            return cat
    return "graphic_design_poster"


def classify_design_movement(title: str, tags: list[str] | None = None, extra_text: str = "") -> str:
    blob = " ".join([title or "", " ".join(tags or []), extra_text or ""])
    for movement, pat in _MOVEMENT_PATTERNS:
        if pat.search(blob):
            return movement
    return "general_editorial"


def map_compatible_families(
    *,
    design_category: str,
    design_movement: str,
    title: str = "",
    tags: list[str] | None = None,
    typography_character: str = "",
    contrast_score: float | None = None,
    custom_family_rules: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Map any harvested design asset to Artfolio's 9 Cover Lab families (+ extensible custom families)."""
    blob = " ".join([title or "", " ".join(tags or []), typography_character or "", design_movement or ""]).lower()
    fams: list[str] = []

    def _add(*names: str) -> None:
        for n in names:
            if n not in fams:
                fams.append(n)

    # Category-driven baseline affinities
    if design_category == "graphic_design_poster":
        _add("bold_statement", "layered_typography", "color_block")
        if any(k in blob for k in ("cinema", "film", "theatre", "theater", "travel", "night")):
            _add("cinematic_editorial")
        if any(k in blob for k in ("exhibition", "museum", "catalog", "archive", "swiss")):
            _add("archival_spine", "quiet_editorial")
    elif design_category == "book_magazine_cover":
        _add("quiet_editorial", "archival_spine", "layered_typography")
        if any(k in blob for k in ("bold", "modern", "avant", "deco")):
            _add("bold_statement", "color_block")
    elif design_category == "illustration":
        _add("quiet_editorial", "fragment_detail", "conceptual_editorial")
        if any(k in blob for k in ("botanical", "engraving", "woodblock", "ukiyo", "natural")):
            _add("archival_spine", "color_block")
        if any(k in blob for k in ("dramatic", "landscape", "night", "sea", "sky")):
            _add("cinematic_editorial")
    elif design_category == "graphic_component":
        _add("conceptual_editorial", "archival_spine", "experimental_graphic", "layered_typography")
    elif design_category == "pattern_motif":
        _add("color_block", "fragment_detail", "experimental_graphic")
    elif design_category == "texture_effect":
        _add("quiet_editorial", "archival_spine", "cinematic_editorial", "experimental_graphic")
        if any(k in blob for k in ("halftone", "riso", "metal", "concrete")):
            _add("bold_statement", "layered_typography")
        if any(k in blob for k in ("paper", "parchment", "linen", "fabric", "plaster")):
            _add("color_block", "conceptual_editorial")
    elif design_category == "font_family":
        if any(k in blob for k in ("condensed", "compressed", "narrow", "display", "heavy", "black")):
            _add("layered_typography", "bold_statement", "cinematic_editorial")
        if any(k in blob for k in ("serif", "editorial", "garamond", "bodoni", "didone", "book")):
            _add("quiet_editorial", "cinematic_editorial", "archival_spine")
        if any(k in blob for k in ("grotesk", "grotesque", "geometric", "sans", "swiss", "neo")):
            _add("color_block", "conceptual_editorial", "bold_statement")
        if any(k in blob for k in ("mono", "monospace", "code", "technical", "typewriter")):
            _add("archival_spine", "conceptual_editorial", "fragment_detail")
        if any(k in blob for k in ("experimental", "variable", "display", "brutalist", "hand", "pixel")):
            _add("experimental_graphic", "layered_typography")
    elif design_category == "editable_template":
        if any(k in blob for k in ("swiss", "grid", "bauhaus", "mid-century", "color")):
            _add("color_block", "conceptual_editorial")
        if any(k in blob for k in ("brutalist", "sports", "bold", "punk", "maximal")):
            _add("bold_statement", "layered_typography")
        if any(k in blob for k in ("riso", "acid", "collage", "pixel", "experimental", "hand")):
            _add("experimental_graphic", "fragment_detail")
        if any(k in blob for k in ("magazine", "photo", "poster", "asia")):
            _add("cinematic_editorial", "layered_typography")
        if any(k in blob for k in ("quiet", "nordic", "japanese", "stationery", "editorial", "botanical")):
            _add("quiet_editorial", "archival_spine")
        if any(k in blob for k in ("receipt", "academic", "utility")):
            _add("archival_spine", "conceptual_editorial")

    # Movement-driven enrichments
    movement_map = {
        "bauhaus": ("color_block", "conceptual_editorial", "bold_statement"),
        "swiss_international": ("color_block", "bold_statement", "archival_spine"),
        "constructivism": ("bold_statement", "layered_typography", "experimental_graphic"),
        "art_deco": ("cinematic_editorial", "layered_typography", "bold_statement"),
        "art_nouveau": ("quiet_editorial", "fragment_detail", "archival_spine"),
        "ukiyo_e": ("fragment_detail", "quiet_editorial", "color_block"),
        "botanical_engraving": ("quiet_editorial", "fragment_detail", "archival_spine"),
        "brutalist": ("bold_statement", "experimental_graphic", "layered_typography"),
        "mid_century": ("color_block", "cinematic_editorial", "conceptual_editorial"),
        "minimalist": ("quiet_editorial", "conceptual_editorial"),
    }
    for mfam in movement_map.get(design_movement, ()):
        _add(mfam)

    if contrast_score is not None and contrast_score >= 0.28:
        _add("bold_statement", "experimental_graphic")

    # Extensible custom family rules from DB registry
    for rule_entry in custom_family_rules or []:
        fid = str(rule_entry.get("family_id") or "")
        keywords = rule_entry.get("rules", {}).get("keywords", [])
        if fid and any(str(k).lower() in blob for k in keywords):
            _add(fid)

    if not fams:
        _add("quiet_editorial", "layered_typography")
    return fams[:5]


def analyze_local_image_features(image_path: Path) -> dict[str, Any]:
    """Extract real local visual features (palette, luminance, contrast, aspect, dHash, texture stats)."""
    with Image.open(image_path) as im:
        im.load()
        width, height = im.size
        rgb = im.convert("RGB")
        dhash = compute_dhash(rgb)
        swatches = list(extract_pigment_swatches(rgb, count=5))
        small = rgb.resize((160, 160), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32) / 255.0
        luma = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
        mean_luma = round(float(luma.mean()), 4)
        contrast_std = round(float(luma.std()), 4)
        gx = np.abs(np.diff(luma, axis=1)).mean()
        gy = np.abs(np.diff(luma, axis=0)).mean()
        edge_energy = round(float(gx + gy), 4)
        sat = float((arr.max(axis=2) - arr.min(axis=2)).mean())
        aspect = round(width / max(1, height), 3)
        orientation = "portrait" if aspect < 0.92 else ("landscape" if aspect > 1.08 else "square")
        return {
            "width": width,
            "height": height,
            "aspect_ratio": aspect,
            "orientation": orientation,
            "dominant_colors": swatches,
            "mean_luminance": mean_luma,
            "contrast_score": contrast_std,
            "saturation_mean": round(sat, 4),
            "edge_energy": edge_energy,
            "perceptual_hash": dhash,
        }


def compute_quality_score(
    *,
    width: int = 0,
    height: int = 0,
    license_type: str = "",
    has_designer: bool = False,
    has_preview: bool = False,
    has_local: bool = False,
    title: str = "",
    design_category: str = "",
) -> float:
    """Deterministic 0..100 usability & editorial quality score (never fabricated aesthetics)."""
    score = 45.0
    if license_type in ("CC0-1.0", "PDM-1.0", "PUBLIC-DOMAIN", "OFL-1.1", "MIT"):
        score += 20.0
    elif license_type.startswith("CC-BY"):
        score += 12.0
    if has_designer:
        score += 8.0
    if has_preview or has_local:
        score += 8.0
    if has_local:
        score += 6.0
    min_dim = min(width, height) if width and height else 0
    if min_dim >= 1200:
        score += 13.0
    elif min_dim >= 700:
        score += 9.0
    elif min_dim >= 400:
        score += 4.0
    elif min_dim > 0 and min_dim < 250 and design_category not in ("graphic_component", "font_family", "editable_template"):
        score -= 25.0
    if design_category in ("font_family", "editable_template") and has_local:
        score += 10.0
    if is_junk_title(title):
        score -= 35.0
    return round(max(0.0, min(100.0, score)), 1)
