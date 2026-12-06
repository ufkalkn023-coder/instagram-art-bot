"""OpenTempl (MIT) Template Intelligence & Composition Extractor.

Inspects `https://github.com/noah-thing/opentempl` (MIT License) specifically under
`apps/editor/templates/` to extract reusable design templates, composition structures,
typographic hierarchies, z-layering, color palettes, SVG graphic components, spacing
rules, masking techniques, and external font/asset license audits.

Does NOT copy the OpenTempl editor application into Artfolio—only extracts structured,
MIT-licensed design data adapted to Artfolio Cover Lab's rendering architecture.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from src.design_harvest.classifier import (
    classify_design_movement,
    compute_quality_score,
    map_compatible_families,
)
from src.design_harvest.database import DesignAssetRecord
from src.design_harvest.dedup import compute_dedup_signature, normalize_url
from src.design_harvest.license_guard import evaluate_license
from src.design_harvest.sources.base import BaseHarvester, SourceHarvestResult

OPENTEMPL_OWNER = "noah-thing"
OPENTEMPL_REPO = "opentempl"
RAW_BASE = f"https://raw.githubusercontent.com/{OPENTEMPL_OWNER}/{OPENTEMPL_REPO}/main"
API_TREE = f"https://api.github.com/repos/{OPENTEMPL_OWNER}/{OPENTEMPL_REPO}/git/trees/main?recursive=1"

# Well-known SIL OFL / Apache-2.0 fonts commonly used in OpenTempl templates (also cross-checked against our font library)
VERIFIED_OFL_FONT_NAMES = frozenset(
    {
        "inter", "space grotesk", "space mono", "dm sans", "dm serif display", "dm mono",
        "playfair display", "cormorant garamond", "instrument serif", "fraunces", "bodoni moda",
        "syne", "anton", "bebas neue", "archivo", "archivo black", "barlow", "barlow condensed",
        "oswald", "ibm plex sans", "ibm plex serif", "ibm plex mono", "jetbrains mono",
        "source serif 4", "source sans 3", "libre baskerville", "libre franklin", "lora",
        "merriweather", "montserrat", "poppins", "work sans", "plus jakarta sans", "outfit",
        "bricolage grotesque", "unbounded", "cabinet grotesk", "newsreader", "eb garamond",
        "crimson pro", "bitter", "abril fatface", "alfa slab one", "righteous", "rubik",
        "karla", "manrope", "sora", "figtree", "albert sans", "red hat display", "jost",
        "raleway", "nunito", "fira sans", "fira code", "roboto", "roboto mono", "roboto condensed",
        "open sans", "lato", "pt serif", "pt sans", "noto sans", "noto serif", "noto sans jp",
        "noto serif jp", "shippori mincho", "zen kaku gothic new", "delagothic one", "dela gothic one",
        "bungee", "silkscreen", "vt323", "press start 2p", "caveat", "patrick hand", "kalam",
        "special elite", "courier prime", "inconsolata", "share tech mono", "chakra petch",
        "cinzel", "prata", "yeseva one", "italiana", "poiret one", "marcellus", "tenor sans",
        "young serif", "gloock", "big shoulders display", "league gothic", "stint ultra condensed",
        "cutive mono", "major mono display", "audiowide", "orbitron", "oxanium", "archivo narrow",
        "antonio", "fjalla one", "staatliches", "titan one", "bowlby one sc", "modak",
        "shrikhand", "climate crisis", "bagel fat one", "bangers", "fredoka", "quicksand",
        "comfortaa", "josefin sans", "spectral", "cardo", "alegreya", "vollkorn", "domine",
    }
)

_HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}\b")

NODE_EXTRACTOR_SCRIPT = r"""
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const root = process.argv[2];
const vibesDir = path.join(root, 'vibes');
const files = fs.readdirSync(vibesDir).filter(f => f.endsWith('.mjs')).sort();
const allTemplates = [];

function walkItems(items, acc) {
  if (!Array.isArray(items)) return;
  for (const el of items) {
    if (!el || typeof el !== 'object') continue;
    acc.layers += 1;
    const t = el.type || el.kind || 'unknown';
    acc.layerTypes[t] = (acc.layerTypes[t] || 0) + 1;
    if (el.fontFamily) acc.fonts.add(String(el.fontFamily));
    if (el.fontSize) acc.fontSizes.push(Number(el.fontSize));
    if (el.fontWeight) acc.fontWeights.add(String(el.fontWeight));
    if (el.letterSpacing !== undefined) acc.letterSpacings.push(Number(el.letterSpacing));
    if (el.fill) {
      const f = typeof el.fill === 'string' ? el.fill : JSON.stringify(el.fill);
      const m = f.match(/#[0-9a-fA-F]{6}/g);
      if (m) m.forEach(c => acc.colors.add(c.toUpperCase()));
    }
    if (el.color && typeof el.color === 'string') {
      const m = el.color.match(/#[0-9a-fA-F]{6}/g);
      if (m) m.forEach(c => acc.colors.add(c.toUpperCase()));
    }
    if (el.stroke) {
      const s = typeof el.stroke === 'string' ? el.stroke : JSON.stringify(el.stroke);
      const m = s.match(/#[0-9a-fA-F]{6}/g);
      if (m) m.forEach(c => acc.colors.add(c.toUpperCase()));
    }
    if (el.blendMode || el.mixBlendMode) acc.blendModes.add(String(el.blendMode || el.mixBlendMode));
    if (el.clipPath || el.mask || el.borderRadius || t === 'frame' || t === 'mask') {
      acc.masking.add(el.clipPath ? 'clip_path' : (el.borderRadius ? `radius_${el.borderRadius}` : t));
    }
    if (el.src && typeof el.src === 'string') acc.externalAssets.add(el.src);
    if (el.url && typeof el.url === 'string') acc.externalAssets.add(el.url);
    if (el.svg && typeof el.svg === 'string') {
      acc.svgCount += 1;
      if (acc.svgSamples.length < 3 && el.svg.length <= 16000) acc.svgSamples.push(el.svg);
    }
    if (typeof el.x === 'number' && typeof el.y === 'number') {
      acc.positions.push({ type: t, x: Math.round(el.x), y: Math.round(el.y), w: Math.round(el.w || el.width || 0), h: Math.round(el.h || el.height || 0) });
    }
    if (Array.isArray(el.children)) walkItems(el.children, acc);
    if (Array.isArray(el.elements)) walkItems(el.elements, acc);
    if (Array.isArray(el.layers)) walkItems(el.layers, acc);
  }
}

for (const file of files) {
  const full = path.join(vibesDir, file);
  try {
    const mod = await import(pathToFileURL(full).href);
    const list = [];
    for (const [k, v] of Object.entries(mod)) {
      if (Array.isArray(v)) {
        for (const item of v) {
          if (item && typeof item === 'object' && (item.id || item.name || item.pages || item.elements)) {
            list.push(item);
          }
        }
      } else if (v && typeof v === 'object' && (v.pages || v.elements)) {
        list.push(v);
      }
    }
    for (let idx = 0; idx < list.length; idx++) {
      const tpl = list[idx];
      const pages = Array.isArray(tpl.pages) ? tpl.pages : [{ width: tpl.width || tpl.w || 1080, height: tpl.height || tpl.h || 1350, background: tpl.background, elements: tpl.elements || tpl.layers || [] }];
      const p0 = pages[0] || {};
      const w = Number(p0.width || p0.w || tpl.width || tpl.w || 1080);
      const h = Number(p0.height || p0.h || tpl.height || tpl.h || 1350);
      const acc = {
        layers: 0, layerTypes: {}, fonts: new Set(), fontSizes: [], fontWeights: new Set(),
        letterSpacings: [], colors: new Set(), blendModes: new Set(), masking: new Set(),
        externalAssets: new Set(), svgCount: 0, svgSamples: [], positions: [],
      };
      if (p0.background) {
        const bg = typeof p0.background === 'string' ? p0.background : JSON.stringify(p0.background);
        const m = bg.match(/#[0-9a-fA-F]{6}/g);
        if (m) m.forEach(c => acc.colors.add(c.toUpperCase()));
      }
      for (const pg of pages) {
        walkItems(pg.elements || pg.layers || pg.nodes || [], acc);
      }
      allTemplates.push({
        file,
        vibe: file.replace(/\.decks?\.mjs$/, '').replace(/\.mjs$/, ''),
        index: idx,
        id: String(tpl.id || `${file.replace(/\.mjs$/, '')}_${idx}`),
        name: String(tpl.name || tpl.title || tpl.id || `${file} #${idx + 1}`),
        category: String(tpl.category || tpl.format || (file.includes('.decks.') ? 'deck' : 'poster')),
        width: w,
        height: h,
        page_count: pages.length,
        background: p0.background || null,
        layers_count: acc.layers,
        layer_types: acc.layerTypes,
        fonts: Array.from(acc.fonts),
        font_sizes: acc.fontSizes.filter(n => !Number.isNaN(n)).sort((a, b) => b - a).slice(0, 10),
        font_weights: Array.from(acc.fontWeights),
        letter_spacings: acc.letterSpacings.filter(n => !Number.isNaN(n)).slice(0, 8),
        colors: Array.from(acc.colors).slice(0, 12),
        blend_modes: Array.from(acc.blendModes),
        masking: Array.from(acc.masking),
        external_assets: Array.from(acc.externalAssets),
        svg_count: acc.svgCount,
        svg_samples: acc.svgSamples,
        positions_sample: acc.positions.slice(0, 20),
      });
    }
  } catch (err) {
    allTemplates.push({ file, error: String(err && err.message ? err.message : err) });
  }
}
process.stdout.write(JSON.stringify(allTemplates));
"""


def _derive_reusable_techniques(raw_tpl: dict[str, Any]) -> list[str]:
    techs: list[str] = []
    if raw_tpl.get("svg_count", 0) > 0:
        techs.append("procedural_svg_geometry")
    if raw_tpl.get("blend_modes"):
        techs.append(f"blend_overlay:{','.join(sorted(raw_tpl['blend_modes'])[:3])}")
    if raw_tpl.get("masking"):
        techs.append(f"visual_masking:{','.join(sorted(raw_tpl['masking'])[:3])}")
    sizes = raw_tpl.get("font_sizes") or []
    if len(sizes) >= 2 and sizes[-1] > 0 and (sizes[0] / max(1, sizes[-1])) >= 2.5:
        techs.append("high_contrast_typographic_scale")
    if raw_tpl.get("layers_count", 0) >= 8:
        techs.append("multi_plane_layer_stack")
    vibe = str(raw_tpl.get("vibe") or "")
    if "swiss" in vibe or "grid" in vibe:
        techs.append("modular_swiss_grid")
    if "bauhaus" in vibe:
        techs.append("geometric_primary_composition")
    if "riso" in vibe or "zine" in vibe:
        techs.append("risograph_overprint_grain")
    if "brutalist" in vibe:
        techs.append("brutalist_rule_boxes")
    if "magazine" in vibe or "poster" in vibe:
        techs.append("editorial_masthead_hierarchy")
    if "quiet" in vibe or "nordic" in vibe or "japanese" in vibe:
        techs.append("generous_negative_space_margins")
    if not techs:
        techs.append("structured_editorial_layout")
    return techs


def _audit_external_dependencies(raw_tpl: dict[str, Any]) -> dict[str, Any]:
    fonts = [str(f).strip() for f in (raw_tpl.get("fonts") or []) if str(f).strip()]
    verified_fonts = [f for f in fonts if f.lower() in VERIFIED_OFL_FONT_NAMES]
    unverified_fonts = [f for f in fonts if f.lower() not in VERIFIED_OFL_FONT_NAMES]
    external_assets = [str(a) for a in (raw_tpl.get("external_assets") or [])]
    # External textures/photos in OpenTempl are NOT copied blindly; replaced with Artfolio verified assets
    return {
        "fonts_declared": fonts,
        "fonts_verified_ofl": verified_fonts,
        "fonts_requiring_substitution": unverified_fonts,
        "external_assets_referenced": external_assets,
        "external_assets_copied": False,
        "adaptation_policy": "Replace any external OpenTempl raster assets/unverified fonts with Artfolio CC0/OFL Design Library assets.",
    }


class OpenTemplHarvester(BaseHarvester):
    source_platform = "opentempl"
    display_name = "OpenTempl (MIT Templates)"
    api_requirements = "No API key required (public GitHub MIT repo)"

    def harvest(self, *, limit: int = 300, resume: bool = True) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        try:
            # 1. Verify MIT LICENSE directly from upstream repo
            lic_resp = self.get_with_retry(f"{RAW_BASE}/LICENSE", timeout=15)
            lic_resp.raise_for_status()
            lic_text = lic_resp.text
            if "MIT License" not in lic_text:
                result.connection_status = "error"
                result.last_error = "Upstream LICENSE is not MIT; aborting OpenTempl extraction."
                self.db.upsert_source_status(result.to_status_dict())
                return result

            out_dir = self.paths.templates_dir / "opentempl"
            out_dir.mkdir(parents=True, exist_ok=True)
            _, lic_bytes, _ = self.storage.write_bytes_atomic(out_dir / "LICENSE.MIT.txt", lic_text.encode("utf-8"))
            result.downloaded_files_count += 1
            result.downloaded_bytes += lic_bytes

            # 2. Fetch repo tree to discover all files in apps/editor/templates/
            tree_resp = self.get_with_retry(API_TREE, timeout=20)
            tree_resp.raise_for_status()
            tree_items = tree_resp.json().get("tree", [])
            tpl_paths = [
                item["path"]
                for item in tree_items
                if item.get("type") == "blob" and str(item.get("path", "")).startswith("apps/editor/templates/")
            ]

            # 3. Download template modules into a temporary scratch dir ONLY for Node AST/object extraction
            #    (we NEVER copy OpenTempl's editor app into Artfolio!)
            with tempfile.TemporaryDirectory(prefix="opentempl_extract_") as tmp:
                tmp_root = Path(tmp)
                (tmp_root / "vibes").mkdir(parents=True, exist_ok=True)
                vibes_meta: dict[str, Any] = {}

                for rel in tpl_paths:
                    if self.should_stop():
                        result.connection_status = "stopped"
                        break
                    sub = rel[len("apps/editor/templates/") :]
                    if not (sub.endswith(".mjs") or sub.endswith(".json")):
                        continue
                    r = self.get_with_retry(f"{RAW_BASE}/{rel}", timeout=15)
                    if r.status_code != 200:
                        continue
                    target = tmp_root / sub
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(r.content)
                    if sub == "vibes.json":
                        try:
                            vibes_meta = r.json()
                        except ValueError:
                            vibes_meta = {}

                extractor_file = tmp_root / "_extract.mjs"
                extractor_file.write_text(NODE_EXTRACTOR_SCRIPT, encoding="utf-8")
                proc = subprocess.run(
                    ["node", str(extractor_file), str(tmp_root)],
                    capture_output=True,
                    text=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"Node OpenTempl extractor failed: {proc.stderr[:400]}")
                extracted: list[dict[str, Any]] = json.loads(proc.stdout or "[]")

            # Also harvest reusable geometric SVG snippets extracted from OpenTempl MIT templates
            batch: list[DesignAssetRecord] = []
            saved_svg_count = 0
            for raw_tpl in extracted:
                if self.should_stop():
                    result.connection_status = "stopped"
                    break
                if raw_tpl.get("error"):
                    result.rejected_count += 1
                    result.rejection_reasons["module_parse_error"] += 1
                    continue
                if result.accepted_count >= limit:
                    break

                result.found_count += 1
                tpl_id = str(raw_tpl["id"]).strip()
                record_id = f"opentempl:{tpl_id}"
                source_url = f"https://github.com/{OPENTEMPL_OWNER}/{OPENTEMPL_REPO}/blob/main/apps/editor/templates/vibes/{raw_tpl['file']}"
                title = f"{raw_tpl['name']} ({raw_tpl['vibe'].replace('-', ' ').title()})"
                dedup_sig = compute_dedup_signature(title, "OpenTempl")

                dup = self.dedup.check_duplicate(
                    record_id=record_id,
                    source_url=source_url,
                    dedup_signature=dedup_sig,
                )
                if dup:
                    result.duplicate_count += 1
                    continue

                decision = evaluate_license(
                    media_license_raw="MIT License",
                    license_url="https://opensource.org/licenses/MIT",
                    metadata_license_raw="MIT License",
                    designer="Noah / OpenTempl Contributors",
                    source_url=source_url,
                    source_page_verified=True,
                    asset_kind="template_code",
                    evidence_extra={"license_file": f"{RAW_BASE}/LICENSE", "file": raw_tpl["file"]},
                )
                if not decision.is_production_usable:
                    result.rejected_count += 1
                    result.rejection_reasons[decision.rejection_reason or "license_rejected"] += 1
                    continue

                dep_audit = _audit_external_dependencies(raw_tpl)
                techniques = _derive_reusable_techniques(raw_tpl)
                vibe_key = str(raw_tpl.get("vibe") or "")
                vibe_info = vibes_meta.get(vibe_key, {}) if isinstance(vibes_meta, dict) else {}

                # Build clean Artfolio-adapted Cover Lab blueprint JSON (1080x1350 scaling ratios + rules)
                w = max(1, int(raw_tpl.get("width") or 1080))
                h = max(1, int(raw_tpl.get("height") or 1350))
                positions = raw_tpl.get("positions_sample") or []
                normalized_boxes = [
                    {
                        "type": p["type"],
                        "x_pct": round(p["x"] / w, 3),
                        "y_pct": round(p["y"] / h, 3),
                        "w_pct": round(p["w"] / w, 3),
                        "h_pct": round(p["h"] / h, 3),
                    }
                    for p in positions[:12]
                ]
                blueprint = {
                    "schema": "artfolio_cover_blueprint_v1",
                    "source": "opentempl",
                    "source_id": tpl_id,
                    "license": "MIT",
                    "license_file": str(out_dir / "LICENSE.MIT.txt"),
                    "name": raw_tpl["name"],
                    "vibe": vibe_key,
                    "vibe_description": vibe_info.get("description", "") if isinstance(vibe_info, dict) else "",
                    "original_canvas": {"width": w, "height": h, "aspect_ratio": round(w / h, 3)},
                    "artfolio_target_canvas": {"width": 1080, "height": 1350},
                    "layers_count": raw_tpl.get("layers_count", 0),
                    "layer_types": raw_tpl.get("layer_types", {}),
                    "typography_hierarchy": {
                        "fonts": raw_tpl.get("fonts", []),
                        "font_sizes_desc": raw_tpl.get("font_sizes", []),
                        "font_weights": raw_tpl.get("font_weights", []),
                        "letter_spacings": raw_tpl.get("letter_spacings", []),
                    },
                    "color_combinations": raw_tpl.get("colors", []),
                    "blend_modes": raw_tpl.get("blend_modes", []),
                    "masking_techniques": raw_tpl.get("masking", []),
                    "normalized_layout_boxes": normalized_boxes,
                    "reusable_techniques": techniques,
                    "svg_primitives_count": raw_tpl.get("svg_count", 0),
                    "external_dependency_audit": dep_audit,
                }

                safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", tpl_id)[:80]
                bp_path = out_dir / f"{safe_name}.json"
                bp_bytes = (json.dumps(blueprint, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                saved_path, size_b, sha = self.storage.write_bytes_atomic(bp_path, bp_bytes)
                result.downloaded_files_count += 1
                result.downloaded_bytes += size_b

                tags = [vibe_key, raw_tpl.get("category", "poster"), *techniques]
                movement = classify_design_movement(title, tags)
                typo_char = ", ".join(raw_tpl.get("fonts", [])[:4])
                compat = map_compatible_families(
                    design_category="editable_template",
                    design_movement=movement,
                    title=title,
                    tags=tags,
                    typography_character=typo_char,
                    custom_family_rules=self.custom_families,
                )
                quality = compute_quality_score(
                    width=w,
                    height=h,
                    license_type=decision.normalized_license,
                    has_designer=True,
                    has_preview=False,
                    has_local=True,
                    title=title,
                    design_category="editable_template",
                )
                rec = DesignAssetRecord(
                    record_id=record_id,
                    source_platform=self.source_platform,
                    source_record_id=tpl_id,
                    title=title,
                    designer="OpenTempl (MIT)",
                    source_url=source_url,
                    local_file_path=str(saved_path),
                    license_type=decision.normalized_license,
                    license_url=decision.license_url,
                    metadata_license="MIT",
                    license_verified_at=decision.verified_at,
                    license_evidence=decision.evidence,
                    commercial_use=True,
                    modifications_allowed=True,
                    attribution_required=True,
                    attribution_text=decision.attribution_text,
                    license_status=decision.license_status,
                    design_category="editable_template",
                    design_movement=movement,
                    dominant_colors=list(raw_tpl.get("colors", [])[:6]),
                    typography_character=typo_char,
                    composition_features={
                        "layers_count": raw_tpl.get("layers_count", 0),
                        "layer_types": raw_tpl.get("layer_types", {}),
                        "masking": raw_tpl.get("masking", []),
                        "blend_modes": raw_tpl.get("blend_modes", []),
                        "reusable_techniques": techniques,
                        "normalized_layout_boxes": normalized_boxes[:6],
                    },
                    graphic_component_type="procedural_svg" if raw_tpl.get("svg_count", 0) > 0 else "layout_blueprint",
                    width=w,
                    height=h,
                    file_size_bytes=size_b,
                    content_hash=sha,
                    normalized_url=normalize_url(source_url),
                    dedup_signature=dedup_sig,
                    quality_score=quality,
                    usability_status="ready",
                    compatible_families=compat,
                    tags=tags,
                    extra_metadata={"vibe": vibe_key, "external_dependency_audit": dep_audit},
                )
                batch.append(rec)
                self.dedup.register(
                    record_id=record_id,
                    image_url=source_url,
                    content_hash=sha,
                    dedup_signature=dedup_sig,
                )
                result.accepted_count += 1

                # Also extract up to 1 reusable clean MIT SVG primitive per template into components/
                svg_samples = raw_tpl.get("svg_samples") or []
                if svg_samples and saved_svg_count < 80:
                    svg_str = str(svg_samples[0]).strip()
                    if svg_str.startswith("<svg") and "<script" not in svg_str.lower() and "http://" not in svg_str.lower():
                        svg_sha = hashlib.sha256(svg_str.encode("utf-8")).hexdigest()
                        svg_rec_id = f"opentempl_svg:{safe_name}"
                        if not self.dedup.check_duplicate(record_id=svg_rec_id, content_hash=svg_sha):
                            svg_dir = self.paths.components_dir / "opentempl_svg"
                            svg_path, svg_b, _ = self.storage.write_bytes_atomic(
                                svg_dir / f"{safe_name}.svg", svg_str.encode("utf-8")
                            )
                            result.downloaded_files_count += 1
                            result.downloaded_bytes += svg_b
                            saved_svg_count += 1
                            svg_rec = DesignAssetRecord(
                                record_id=svg_rec_id,
                                source_platform=self.source_platform,
                                source_record_id=f"{tpl_id}_svg0",
                                title=f"{raw_tpl['name']} Geometric SVG Component",
                                designer="OpenTempl (MIT)",
                                source_url=source_url,
                                local_file_path=str(svg_path),
                                license_type="MIT",
                                license_url=decision.license_url,
                                metadata_license="MIT",
                                license_verified_at=decision.verified_at,
                                license_evidence=decision.evidence,
                                commercial_use=True,
                                modifications_allowed=True,
                                attribution_required=True,
                                attribution_text=decision.attribution_text,
                                license_status="accepted",
                                design_category="graphic_component",
                                design_movement=movement,
                                dominant_colors=list(raw_tpl.get("colors", [])[:5]),
                                graphic_component_type="svg_vector_primitive",
                                file_size_bytes=svg_b,
                                content_hash=svg_sha,
                                normalized_url=normalize_url(f"{source_url}#svg0"),
                                dedup_signature=compute_dedup_signature(f"{raw_tpl['name']} svg", "OpenTempl"),
                                quality_score=86.0,
                                usability_status="ready",
                                compatible_families=compat,
                                tags=[vibe_key, "svg", "graphic_component", "mit"],
                            )
                            batch.append(svg_rec)
                            self.dedup.register(record_id=svg_rec_id, content_hash=svg_sha)
                            result.found_count += 1
                            result.accepted_count += 1

            self._flush_batch(batch)
            result.notes = (
                f"MIT verified. Extracted structured composition blueprints & {saved_svg_count} clean SVG primitives "
                f"from apps/editor/templates/ without copying the OpenTempl editor app."
            )
            result.resume_cursor = {"completed": True, "extracted_total": len(extracted)}
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
