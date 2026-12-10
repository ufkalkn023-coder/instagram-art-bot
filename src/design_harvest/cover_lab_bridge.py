"""Runtime integration bridge connecting Design Library V1 directly to Artfolio Cover Lab.

Preserves Cover Lab V1's 9 design families, 36 compositions, and 36 prototypes untouched
while enabling Cover Lab to genuinely utilize harvested open-licensed:
1. Verified SIL OFL / Apache-2.0 fonts (`assets/design_library/fonts/`)
2. Verified CC0 2D surface textures (`assets/design_library/textures/`)
3. Verified MIT / CC0 / PD SVG graphic components (`assets/design_library/components/`)
4. Verified MIT OpenTempl composition techniques & color relationships (`assets/design_library/templates/`)

Records exact asset provenance in both the rendered cover's metadata JSON AND
`design_assets.usage_history_json` inside `design_library.sqlite3`.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.cover_lab.design_system import apca_contrast_lc, relative_luminance
from src.design_harvest.database import DesignLibraryDB
from src.design_harvest.headline_fonts import headline_font_verdict
from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths

_SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)
_ON_EVENT_RE = re.compile(r"\bon[a-z]+\s*=\s*(['\"]).*?\1", re.IGNORECASE)
_SVG_TAG_RE = re.compile(r"<svg\b([^>]*)>", re.IGNORECASE)


# Curated museum/magazine-grade OFL fonts harvested into the Design Library, per Cover Lab family.
# Headline picks keep only the sans-serif members (headline_fonts.headline_font_verdict).
FAMILY_EDITORIAL_FONT_POOLS: dict[str, set[str]] = {
        "layered_typography": {
            "big shoulders display", "league gothic", "staatliches", "antonio", "fjalla one",
            "archivo narrow", "ibm plex sans condensed", "saira condensed", "bricolage grotesque",
            "unbounded", "six caps", "pathway gothic one", "teko", "encode sans condensed",
        },
        "cinematic_editorial": {
            "dm serif display", "gloock", "prata", "italiana", "yeseva one", "cinzel",
            "marcellus", "vidaloka", "abril fatface", "newsreader", "big shoulders display",
            "league gothic", "oranienbaum", "gilda display", "rozha one",
        },
        "color_block": {
            "hanken grotesk", "schibsted grotesk", "bricolage grotesque", "plus jakarta sans",
            "dm sans", "jost", "epilogue", "outfit", "sora", "work sans", "manrope",
            "archivo", "red hat display", "albert sans", "figtree", "league spartan",
        },
        "quiet_editorial": {
            "newsreader", "eb garamond", "libre baskerville", "spectral", "crimson pro",
            "cardo", "lora", "cormorant", "cormorant sc", "castoro", "literata",
            "bona nova", "young serif", "brygada 1918", "old standard tt", "sorts mill goudy",
        },
        "fragment_detail": {
            "ibm plex sans", "hanken grotesk", "libre franklin", "newsreader", "spectral",
            "dm serif display", "bricolage grotesque", "karla", "tenor sans", "marcellus",
            "martian mono", "jetbrains mono", "dm mono",
        },
        "bold_statement": {
            "unbounded", "staatliches", "big shoulders display", "league gothic", "alfa slab one",
            "archivo", "bricolage grotesque", "antonio", "fjalla one", "russo one",
            "passion one", "ultra", "abril fatface", "saira condensed", "ibm plex sans condensed",
        },
        "conceptual_editorial": {
            "schibsted grotesk", "hanken grotesk", "jost", "epilogue", "dm sans", "dm mono",
            "jetbrains mono", "martian mono", "azeret mono", "newsreader", "tenor sans",
            "libre franklin", "ibm plex sans", "commissioner",
        },
        "experimental_graphic": {
            "unbounded", "chakra petch", "bungee", "oxanium", "krona one", "syncopate",
            "monoton", "tilt warp", "audiowide", "major mono display", "syne mono",
            "bricolage grotesque", "big shoulders stencil display",
        },
        "archival_spine": {
            "jetbrains mono", "martian mono", "dm mono", "courier prime", "cutive mono",
            "inconsolata", "source code pro", "ibm plex sans", "libre baskerville",
            "newsreader", "eb garamond", "cardo", "fragment mono", "azeret mono",
        },
    }
# Techno display faces curated only for experimental_graphic never stand in for other families.
_EXPERIMENTAL_FONT_FAMILY = "experimental_graphic"


@dataclass
class DesignLibraryEnrichment:
    """Verified, commercial-safe Design Library assets selected for a single Cover Lab render."""

    font_asset: dict[str, Any] | None = None
    texture_asset: dict[str, Any] | None = None
    component_asset: dict[str, Any] | None = None
    template_blueprint: dict[str, Any] | None = None
    blend_mode: str = "multiply"
    texture_opacity: float = 0.12
    component_placement: str = "top_right_seal"
    techniques_applied: list[str] = field(default_factory=list)

    def used_records_provenance(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for role, asset in (
            ("font_family", self.font_asset),
            ("texture_2d", self.texture_asset),
            ("graphic_component_svg", self.component_asset),
            ("composition_blueprint", self.template_blueprint),
        ):
            if asset:
                out.append(
                    {
                        "role": role,
                        "record_id": asset["record_id"],
                        "source_platform": asset["source_platform"],
                        "title": asset["title"],
                        "designer": asset.get("designer", ""),
                        "license_type": asset["license_type"],
                        "license_url": asset.get("license_url", ""),
                        "local_file_path": asset.get("local_file_path", ""),
                        "source_url": asset.get("source_url", ""),
                    }
                )
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "assets_used": self.used_records_provenance(),
            "blend_mode": self.blend_mode,
            "texture_opacity": self.texture_opacity,
            "component_placement": self.component_placement,
            "techniques_applied": list(self.techniques_applied),
        }


_ASSETS_ANCHOR = "assets/design_library/"


def rebase_local_asset_path(raw: str, assets_root: Path) -> str:
    """Return a usable path for a stored asset path, re-rooting it under ``assets_root``.

    The library stores absolute paths from the checkout that harvested it. When the library
    is read from another checkout (or after the home moves), re-root the path at the
    ``assets/design_library/`` anchor so the same SQLite rows stay usable.
    """
    if not raw:
        return raw
    if Path(raw).is_file():
        return raw
    normalized = raw.replace("\\", "/")
    idx = normalized.rfind(_ASSETS_ANCHOR)
    if idx < 0:
        return raw
    candidate = assets_root / normalized[idx + len(_ASSETS_ANCHOR):]
    return str(candidate) if candidate.is_file() else raw


def _stable_pick(items: list[dict[str, Any]], seed: str, offset: int = 0) -> dict[str, Any] | None:
    if not items:
        return None
    h = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    return items[(h + offset) % len(items)]


def _sanitize_svg_markup(raw_svg: str) -> str:
    cleaned = _SCRIPT_TAG_RE.sub("", raw_svg)
    cleaned = _ON_EVENT_RE.sub("", cleaned)
    # Strip XML declaration / doctype
    cleaned = re.sub(r"<\?xml[^>]*\?>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<!DOCTYPE[^>]*>", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


class DesignLibraryCoverBridge:
    """Queries commercial-verified Design Library assets and applies them cleanly into Cover Lab renders."""

    def __init__(
        self,
        *,
        db: DesignLibraryDB | None = None,
        paths: DesignLibraryPaths | None = None,
    ):
        self.paths = paths or resolve_design_library_paths()
        self.db = db or DesignLibraryDB(paths=self.paths)

    def _rebase_rows(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            if row.get("local_file_path"):
                row["local_file_path"] = rebase_local_asset_path(
                    str(row["local_file_path"]), self.paths.assets_root
                )

    @staticmethod
    def _tier_headline_fonts(family_id: str, fonts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """First non-empty tier: the family's curated sans, other families' curated sans
        (experimental faces excluded), fonts tagged compatible with the family, then all."""
        def title(f: dict[str, Any]) -> str:
            return str(f.get("title") or "").lower()

        own = FAMILY_EDITORIAL_FONT_POOLS.get(family_id, set())
        editorial = set().union(*(v for k, v in FAMILY_EDITORIAL_FONT_POOLS.items() if k != _EXPERIMENTAL_FONT_FAMILY))
        for tier in (
            [f for f in fonts if title(f) in own],
            [f for f in fonts if title(f) in editorial],
            [f for f in fonts if family_id in (f.get("compatible_families") or [])],
        ):
            if tier:
                return tier
        return list(fonts)

    def headline_font_candidates(self, family_id: str) -> list[dict[str, Any]]:
        """Eligible headline fonts for ``family_id`` in pick priority (see ``_tier_headline_fonts``)."""
        fonts = [f for f in self._query_ready(category="font_family", family_id="", limit=5000)
                 if headline_font_verdict(f)[0]]
        return self._tier_headline_fonts(family_id, fonts)

    def find_headline_font(self, title: str) -> dict[str, Any]:
        """Return the ready library font called ``title``; refuse one the headline pool excludes."""
        match = next(
            (f for f in self._query_ready(category="font_family", family_id="", limit=5000) if f.get("title") == title),
            None,
        )
        if match is None:
            raise ValueError(f"Headline font not in the design library: {title}")
        ok, reason = headline_font_verdict(match)
        if not ok:
            raise ValueError(f"Headline font {title} is not allowed for headlines: {reason}")
        return match

    def _query_ready(self, *, category: str, family_id: str, limit: int = 40) -> list[dict[str, Any]]:
        rows = self.db.search_assets(
            design_category=category,
            family_id=family_id,
            license_status="accepted",
            local_only=True,
            limit=limit,
        )["items"]
        self._rebase_rows(rows)
        valid = [
            r for r in rows
            if r.get("commercial_use")
            and r.get("modifications_allowed")
            and not r.get("is_rejected_by_user")
            and r.get("local_file_path")
            and Path(str(r["local_file_path"])).is_file()
        ]
        if valid:
            return valid
        # Fallback to any commercial-safe local asset in that category
        rows_all = self.db.search_assets(
            design_category=category,
            license_status="accepted",
            local_only=True,
            limit=limit,
        )["items"]
        self._rebase_rows(rows_all)
        return [
            r for r in rows_all
            if r.get("commercial_use")
            and r.get("modifications_allowed")
            and not r.get("is_rejected_by_user")
            and r.get("local_file_path")
            and Path(str(r["local_file_path"])).is_file()
        ]

    def pick_enrichment(
        self,
        *,
        family_id: str,
        composition_id: str,
        ground_hex: str = "#F3EFE7",
        seed: str = "",
        variation_index: int = 0,
        exclude_record_ids: set[str] | None = None,
        pinned_font_title: str | None = None,
    ) -> DesignLibraryEnrichment:
        excl = exclude_record_ids or set()
        seed_base = f"{family_id}|{composition_id}|{seed}|{variation_index}"

        # 1. Pick newly harvested SIL OFL font with strict editorial taste per Cover Lab family
        v1_core = {
            "anton", "archivo black", "barlow condensed", "bebas neue", "bodoni moda",
            "cormorant garamond", "fraunces", "ibm plex mono", "instrument serif",
            "inter", "oswald", "playfair display", "source sans 3", "source serif 4",
            "space grotesk", "space mono", "syne",
        }
        non_editorial_blocklist = (
            "telugu", "devanagari", "bengali", "tamil", "arabic", "hebrew", "thai", "kannada",
            "malayalam", "gujarati", "gurmukhi", "oriya", "sinhala", "khmer", "myanmar",
            "reenie beanie", "modak", "italianno", "smooch", "jersey", "dotgothic",
            "vt323", "tiny5", "coral pixels", "bytesized", "jacquard", "moirai", "kablammo",
            "bagel fat", "gasoek", "pinyon", "caveat", "patrick hand", "kalam",
        )
        all_local_fonts = [
            f for f in self._query_ready(category="font_family", family_id="", limit=320)
            if f["record_id"] not in excl
            and Path(str(f["local_file_path"])).suffix.lower() in (".ttf", ".otf")
            and str(f.get("title") or "").lower() not in v1_core
            and not any(bad in str(f.get("title") or "").lower() for bad in non_editorial_blocklist)
            # Headline pool is sans-serif only, proportional and above the stem floor (2026-12-10).
            and headline_font_verdict(f)[0]
        ]
        curated_fonts = self._tier_headline_fonts(family_id, all_local_fonts)
        chosen_font = _stable_pick(curated_fonts, f"{seed_base}|font", variation_index)
        if pinned_font_title:
            chosen_font = self.find_headline_font(pinned_font_title)

        # 2. Pick real CC0 2D surface texture (ambientCG Color 1K JPG)
        textures = [
            t for t in self._query_ready(category="texture_effect", family_id=family_id, limit=60)
            if t["record_id"] not in excl and Path(str(t["local_file_path"])).suffix.lower() in (".jpg", ".jpeg", ".png")
        ]
        chosen_tex = _stable_pick(textures, f"{seed_base}|tex", variation_index)

        # 3. Pick clean verified editorial SVG graphic component (exclude playful/mascot/emoji SVGs)
        svg_blocklist = ("cute-mascot", "kids-play", "food-menu", "mascot", "smiley", "emoji", "cartoon", "avatar")
        components = [
            c for c in self._query_ready(category="graphic_component", family_id=family_id, limit=80)
            if c["record_id"] not in excl
            and Path(str(c["local_file_path"])).suffix.lower() == ".svg"
            and not any(
                bad in f"{c.get('record_id','')} {c.get('title','')} {' '.join(c.get('tags') or [])}".lower()
                for bad in svg_blocklist
            )
        ]
        chosen_comp = _stable_pick(components, f"{seed_base}|comp", variation_index)

        # 4. Pick MIT OpenTempl composition blueprint compatible with this family
        templates = [
            t for t in self._query_ready(category="editable_template", family_id=family_id, limit=60)
            if t["record_id"] not in excl and Path(str(t["local_file_path"])).suffix.lower() == ".json"
        ]
        chosen_tpl = _stable_pick(templates, f"{seed_base}|tpl", variation_index)

        # Choose safe editorial blend mode & subtle opacity based on ground luminance so APCA stays pristine
        luma = relative_luminance(ground_hex)
        if luma >= 0.35:
            blend_mode = "multiply"
            tex_opacity = 0.13
        else:
            blend_mode = "soft-light"
            tex_opacity = 0.18

        placements = ("bottom_right_micro_seal", "margin_rail_right", "margin_rail_left", "bottom_center_mark")
        placement = placements[variation_index % len(placements)]

        techniques: list[str] = []
        if chosen_font:
            techniques.append(f"harvested_ofl_font:{chosen_font['title']}")
        if chosen_tex:
            techniques.append(f"ambientcg_2d_surface:{chosen_tex['title']}:{blend_mode}")
        if chosen_comp:
            techniques.append(f"vector_component:{chosen_comp['title']}:{placement}")
        if chosen_tpl:
            tpl_techs = (chosen_tpl.get("composition_features") or {}).get("reusable_techniques") or []
            techniques.extend([f"opentempl:{t}" for t in tpl_techs[:2]])

        return DesignLibraryEnrichment(
            font_asset=chosen_font,
            texture_asset=chosen_tex,
            component_asset=chosen_comp,
            template_blueprint=chosen_tpl,
            blend_mode=blend_mode,
            texture_opacity=tex_opacity,
            component_placement=placement,
            techniques_applied=techniques,
        )

    def record_cover_usage(
        self,
        *,
        cover_id: str,
        headline: str,
        family_id: str,
        enrichment: DesignLibraryEnrichment,
    ) -> None:
        for item in enrichment.used_records_provenance():
            self.db.record_asset_usage(
                item["record_id"],
                {
                    "cover_id": cover_id,
                    "role": item["role"],
                    "headline": headline,
                    "family_id": family_id,
                },
            )


def apply_design_library_enrichment_to_html(
    html_doc: str,
    enrichment: DesignLibraryEnrichment,
    *,
    accent_hex: str = "#7B1926",
    ink_hex: str = "#151517",
    ground_hex: str = "#F3EFE7",
) -> str:
    """Enhance Cover Lab HTML non-destructively with real Design Library assets.

    - Injects verified SIL OFL `@font-face` and applies it to display headlines (with autofit preserved).
    - Adds real CC0 2D surface texture plane (subtle blend mode that preserves APCA text contrast).
    - Embeds a sanitized MIT/CC0 SVG graphic component in a non-colliding editorial margin zone.
    - Adds an OpenTempl-derived structural rule / chromatic index marker when a template blueprint is attached.
    """
    extra_css_parts: list[str] = []
    extra_dom_parts: list[str] = []

    # 1. Verified SIL OFL font injection
    if enrichment.font_asset and enrichment.font_asset.get("local_file_path"):
        fpath = Path(str(enrichment.font_asset["local_file_path"]))
        if fpath.is_file():
            fam_name = str(enrichment.font_asset["title"]).replace('"', "")
            fmt = "opentype" if fpath.suffix.lower() == ".otf" else "truetype"
            extra_css_parts.append(
                f'@font-face {{ font-family: "DL_{fam_name}"; font-weight: 100 900; font-style: normal; '
                f'src: url("{fpath.resolve().as_uri()}") format("{fmt}"); font-display: block; }}'
            )
            # Apply harvested display font to BOTH primary headlines AND dual-plane knockout mirrors for exact
            # sub-pixel registration. The fallback must be a plain generic family: an undefined var() here
            # invalidates the whole declaration and the headline drops to the browser default serif.
            extra_css_parts.append(
                f'[data-role="headline"], [data-sync-mirror], .hl-front, .hl-back, .knockout-front, .knockout-back, '
                f'[data-role="headline"] em, .hl-italic, .conn-italic, .front-title '
                f'{{ font-family: "DL_{fam_name}", sans-serif !important; }}'
            )

    # 2. Real CC0 2D surface texture overlay (ambientCG Color 1K JPG)
    if enrichment.texture_asset and enrichment.texture_asset.get("local_file_path"):
        tpath = Path(str(enrichment.texture_asset["local_file_path"]))
        if tpath.is_file():
            extra_css_parts.append(
                f"""
                .dl-surface-texture {{
                  position: absolute;
                  inset: 0;
                  z-index: 92;
                  pointer-events: none;
                  background-image: url("{tpath.resolve().as_uri()}");
                  background-size: 540px 540px;
                  background-repeat: repeat;
                  opacity: {enrichment.texture_opacity};
                  mix-blend-mode: {enrichment.blend_mode};
                }}
                """
            )
            extra_dom_parts.append('<div class="dl-surface-texture" aria-hidden="true"></div>')

    # 3. Verified SVG graphic component placed in clean editorial margin zone (never overlaps text!)
    if enrichment.component_asset and enrichment.component_asset.get("local_file_path"):
        spath = Path(str(enrichment.component_asset["local_file_path"]))
        if spath.is_file() and spath.stat().st_size <= 250_000:
            raw_svg = spath.read_text(encoding="utf-8", errors="ignore")
            clean_svg = _sanitize_svg_markup(raw_svg)
            if clean_svg.lower().startswith("<svg"):
                # Never inline harvested SVG markup into the render page. The file is only used
                # as a CSS mask image: SVG loaded as an image cannot run script or fetch
                # resources, while the mask keeps the accent-colour tint of the inline version.
                mask_url = spath.resolve().as_uri().replace('"', "%22")
                pos_css = {
                    "bottom_right_micro_seal": "bottom: 36px; right: 26px; width: 28px; height: 28px;",
                    "margin_rail_right": "top: 50%; right: 16px; transform: translateY(-50%); width: 26px; height: 26px;",
                    "margin_rail_left": "top: 50%; left: 16px; transform: translateY(-50%); width: 26px; height: 26px;",
                    "bottom_center_mark": "bottom: 24px; left: 50%; transform: translateX(-50%); width: 26px; height: 26px;",
                }.get(enrichment.component_placement, "bottom: 36px; right: 26px; width: 28px; height: 28px;")

                # Ensure good perceptual visibility without ever colliding with ARTFOLIO masthead or body text
                mark_color = accent_hex if abs(apca_contrast_lc(accent_hex, ground_hex)) >= 35 else ink_hex
                extra_css_parts.append(
                    f"""
                    .dl-svg-component {{
                      position: absolute;
                      {pos_css}
                      z-index: 88;
                      pointer-events: none;
                      opacity: 0.52;
                      background-color: {mark_color};
                      -webkit-mask-image: url("{mask_url}");
                      mask-image: url("{mask_url}");
                      -webkit-mask-repeat: no-repeat;
                      mask-repeat: no-repeat;
                      -webkit-mask-position: center;
                      mask-position: center;
                      -webkit-mask-size: contain;
                      mask-size: contain;
                    }}
                    """
                )
                extra_dom_parts.append('<div class="dl-svg-component" aria-hidden="true"></div>')

    # 4. OpenTempl MIT blueprint structural micro-accent (subtle chromatic registration rule / corner ticks)
    if enrichment.template_blueprint and enrichment.template_blueprint.get("local_file_path"):
        bpath = Path(str(enrichment.template_blueprint["local_file_path"]))
        if bpath.is_file():
            try:
                bp = json.loads(bpath.read_text(encoding="utf-8"))
                bp_colors = [c for c in (bp.get("color_combinations") or []) if isinstance(c, str) and c.startswith("#")]
                swatch_color = next(
                    (c for c in bp_colors if abs(apca_contrast_lc(c, ground_hex)) >= 35),
                    accent_hex,
                )
                extra_css_parts.append(
                    f"""
                    .dl-blueprint-frame {{
                      position: absolute;
                      inset: 18px;
                      z-index: 86;
                      pointer-events: none;
                      border: 1.5px solid {swatch_color};
                      opacity: 0.34;
                    }}
                    .dl-blueprint-tick {{
                      position: absolute;
                      bottom: 26px;
                      right: 34px;
                      width: 34px;
                      height: 4px;
                      background: {swatch_color};
                      z-index: 89;
                      pointer-events: none;
                      opacity: 0.85;
                    }}
                    """
                )
                extra_dom_parts.append('<div class="dl-blueprint-frame" aria-hidden="true"></div>')
                extra_dom_parts.append('<div class="dl-blueprint-tick" aria-hidden="true"></div>')
            except (OSError, ValueError):
                pass

    if not extra_css_parts and not extra_dom_parts:
        return html_doc

    injected_style = "<style>\n" + "\n".join(extra_css_parts) + "\n</style>\n</head>"
    out = html_doc.replace("</head>", injected_style, 1) if "</head>" in html_doc else html_doc
    if extra_dom_parts:
        # Inject right inside the canvas before its closing tag. Cover Lab pages close the
        # canvas with </main>; "the last </div> before <script>" can sit inside a nested
        # block, which turned a full-canvas texture into a panel over that block only.
        dom_block = "\n".join(extra_dom_parts) + "\n"
        if "</main>" in out:
            idx = out.rfind("</main>")
            out = out[:idx] + dom_block + out[idx:]
        elif "<script>" in out:
            idx = out.rfind("</div>", 0, out.find("<script>"))
            if idx != -1:
                out = out[:idx] + dom_block + out[idx:]
        elif "</body>" in out:
            out = out.replace("</body>", dom_block + "</body>", 1)
    return out
