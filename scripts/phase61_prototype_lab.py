#!/usr/bin/env python3
"""Phase 6.1 prototype lab: validate and render one design studio's prototypes.

A studio is a pair of files developed in isolation from the other studios:

* ``src/cover_lab/layouts_lab/<studio>.py``   engines (``LAYOUTS``)
* ``data/cover_lab/phase61/<studio>.json``    families, compositions, palettes, pairings

The lab merges the studio fragment into the production design system in memory and renders
through the production path (``CoverLabService.render_cover_for_artwork``, Playwright, QA,
repairs) with ``record_history=False``, on a fixed five-artwork set that covers portrait,
wide landscape, very tall, dense square with a long headline and a short headline.

    .venv/bin/python scripts/phase61_prototype_lab.py validate --studio studio_a
    .venv/bin/python scripts/phase61_prototype_lab.py render --studio studio_a [--only id1,id2] [--artworks P,L]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FRAGMENTS = ROOT / "data" / "cover_lab" / "phase61"
OUT = ROOT / "output" / "cover_lab" / "phase61"

# key -> (artwork_id, headline, character)
LAB_SET: dict[str, tuple[str, str, str]] = {
    "P": ("rijksmuseum_SK-C-1477", "A Portrait Built on Restraint", "portrait 0.78, chiaroscuro"),
    "L": ("rijksmuseum_SK-A-3957", "Cuyp's Golden River Light", "wide landscape 1.69"),
    "T": ("met_49132", "Ink Mountains in Winter", "very tall 0.38, high key, sparse"),
    "D": ("rijksmuseum_SK-A-780", "Why Painters Imagined Paradise as a Walled Garden", "dense square 1.01, long headline"),
    "S": ("met_57196", "Fuji in Snow", "landscape 1.33, high key, short headline"),
}

BUNDLED_FAMILIES = {
    "Barlow Condensed", "Anton", "Bebas Neue", "Archivo Black", "Bodoni Moda", "Cormorant Garamond",
    "Instrument Serif", "Playfair Display", "Syne", "Space Grotesk", "Space Mono", "Oswald", "Fraunces",
    "IBM Plex Mono", "Inter", "Source Serif 4", "Source Sans 3", "Newsreader", "EB Garamond",
    "Libre Baskerville", "Gloock", "DM Serif Display", "Gilda Display", "Young Serif", "Noto Serif Display",
    "Spectral", "Hanken Grotesk", "Schibsted Grotesk", "Instrument Sans", "Familjen Grotesk", "Unbounded",
    "Archivo", "IBM Plex Sans",
}
COMP_REQUIRED = (
    "id", "family_id", "name", "layout_engine", "description", "generation_method", "crop_mode",
    "layering_mode", "texture_default", "graphic_components", "negative_space_ratio", "preferred_aspect",
    "requires_high_res_zoom", "preferred_headline_words", "emotional_affinities", "brand_placement",
    "default_palette_ids", "default_typography_ids", "suitability", "use_case",
)
FAMILY_REQUIRED = (
    "id", "name", "tagline", "editorial_spirit", "pinterest_lineage", "visual_generation_methods",
    "preferred_moods", "preferred_word_range", "signature_traits",
)
PALETTE_REQUIRED = (
    "id", "name", "ground", "surface", "ink", "muted_ink", "accent", "knockout_ink", "temperature",
    "luminance_mode", "color_family", "moods",
)
TYPO_REQUIRED = (
    "id", "name", "display_family", "display_weight", "display_style", "display_uppercase",
    "display_tracking_em", "accent_family", "accent_weight", "accent_style", "meta_family", "meta_weight",
    "moods", "recommended_families",
)


def _setup_env(studios: list[str]) -> None:
    os.environ["ARTFOLIO_LAB_STUDIOS"] = ",".join(studios)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))


def load_fragment(studio: str) -> dict[str, Any]:
    return json.loads((FRAGMENTS / f"{studio}.json").read_text(encoding="utf-8"))


def merged_raw(studios: list[str], base_path: Path | None = None) -> dict[str, Any]:
    """Production design system plus the given studio fragments (palettes get APCA fields)."""
    from src.cover_lab.design_system import apca_contrast_lc
    from src.cover_lab.paths import resolve_cover_lab_paths

    path = base_path or resolve_cover_lab_paths().design_system_path
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    for studio in studios:
        frag = load_fragment(studio)
        for key in ("families", "compositions", "palettes", "typography_pairings"):
            for item in frag.get(key, []):
                item = dict(item)
                if key == "palettes":
                    item.setdefault("apca_ink_on_ground", round(abs(apca_contrast_lc(item["ink"], item["ground"])), 2))
                    item.setdefault("apca_muted_on_ground", round(abs(apca_contrast_lc(item["muted_ink"], item["ground"])), 2))
                if key == "typography_pairings":
                    item.setdefault("license", "SIL OFL 1.1")
                raw[key].append(item)
    return raw


def _strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return []


def validate(studio: str) -> list[str]:
    _setup_env([studio])
    from src.cover_lab.design_system import CoverDesignSystem, apca_contrast_lc
    from src.cover_lab.layouts_editorial import EDITORIAL_LAYOUTS
    from src.cover_lab.paths import resolve_cover_lab_paths

    errors: list[str] = []
    frag = load_fragment(studio)
    base = json.loads(resolve_cover_lab_paths().design_system_path.read_text(encoding="utf-8"))
    base_ids = {k: {x["id"] for x in base[k]} for k in ("families", "compositions", "palettes", "typography_pairings")}
    for key, req in (("families", FAMILY_REQUIRED), ("compositions", COMP_REQUIRED),
                     ("palettes", PALETTE_REQUIRED), ("typography_pairings", TYPO_REQUIRED)):
        for item in frag.get(key, []):
            missing = [f for f in req if f not in item]
            if missing:
                errors.append(f"{key}:{item.get('id')}: missing {missing}")
            if item.get("id") in base_ids[key]:
                errors.append(f"{key}:{item['id']}: id already exists in the production design system")
    for s in _strings(frag):
        if "—" in s or "–" in s:
            errors.append(f"em/en dash in fragment text: {s[:60]!r}")
    try:
        ds = CoverDesignSystem(merged_raw([studio]))
    except Exception as error:  # noqa: BLE001 - report every loader failure
        return errors + [f"design system does not load: {type(error).__name__}: {error}"]
    for c in frag.get("compositions", []):
        if c.get("family_id") not in ds.families:
            errors.append(f"composition {c['id']}: unknown family {c.get('family_id')}")
        if c.get("layout_engine") not in EDITORIAL_LAYOUTS:
            errors.append(f"composition {c['id']}: engine {c.get('layout_engine')} not in LAYOUTS")
        for pid in c.get("default_palette_ids", []):
            if pid not in ds.palettes:
                errors.append(f"composition {c['id']}: unknown palette {pid}")
        for tid in c.get("default_typography_ids", []):
            if tid not in ds.typography_pairings:
                errors.append(f"composition {c['id']}: unknown typography {tid}")
        if c.get("library_phase") != "phase6_1":
            errors.append(f"composition {c['id']}: library_phase must be 'phase6_1'")
        hero = (c.get("lab") or {}).get("hero")
        if hero not in LAB_SET:
            errors.append(f"composition {c['id']}: lab.hero must be one of {sorted(LAB_SET)}")
    for t in frag.get("typography_pairings", []):
        for fam_key in ("display_family", "accent_family", "meta_family"):
            if t.get(fam_key) not in BUNDLED_FAMILIES:
                errors.append(f"typography {t['id']}: {fam_key} {t.get(fam_key)!r} is not a bundled font")
    for p in frag.get("palettes", []):
        try:
            lc_ink = abs(apca_contrast_lc(p["ink"], p["ground"]))
            lc_muted = abs(apca_contrast_lc(p["muted_ink"], p["ground"]))
        except Exception as error:  # noqa: BLE001
            errors.append(f"palette {p.get('id')}: {error}")
            continue
        if lc_ink < 75 or lc_muted < 45:
            errors.append(f"palette {p['id']}: APCA ink {lc_ink:.0f} (>=75) / muted {lc_muted:.0f} (>=45)")
    engines_used = {c.get("layout_engine") for c in frag.get("compositions", [])}
    module = __import__(f"src.cover_lab.layouts_lab.{studio}", fromlist=["LAYOUTS"])
    orphans = set(module.LAYOUTS) - engines_used
    if orphans:
        errors.append(f"engines without a composition entry: {sorted(orphans)}")
    return errors


def cmd_validate(args: argparse.Namespace) -> int:
    errors = validate(args.studio)
    frag = load_fragment(args.studio)
    print(json.dumps({"studio": args.studio, "compositions": len(frag.get("compositions", [])),
                      "errors": errors}, indent=2))
    return 1 if errors else 0


def cmd_render(args: argparse.Namespace) -> int:
    _setup_env([args.studio])
    from src.cover_lab.design_system import CoverDesignSystem
    from src.cover_lab.sheets import build_contact_sheet
    from src.cover_lab.studio_service import CoverLabService

    errors = validate(args.studio)
    if errors:
        print(json.dumps({"validation_errors": errors}, indent=2))
        return 1
    ds = CoverDesignSystem(merged_raw([args.studio]))
    frag = load_fragment(args.studio)
    only = [x for x in (args.only or "").split(",") if x]
    comps = [c for c in frag["compositions"] if not only or c["id"] in only]
    keys = [k for k in (args.artworks or ",".join(LAB_SET)).split(",") if k in LAB_SET]
    out = OUT / args.studio
    out.mkdir(parents=True, exist_ok=True)
    service = CoverLabService(design_system=ds)
    rows: list[dict[str, Any]] = []
    try:
        for comp in comps:
            for key in keys:
                art_id, headline, _character = LAB_SET[key]
                art = service.bridge.get_by_id(art_id)
                png = out / f"{comp['id']}__{key}.png"
                t0 = time.perf_counter()
                try:
                    rec = service.render_cover_for_artwork(
                        artwork=art, topic_title=headline, headline=headline, composition_id=comp["id"],
                        output_png=png, record_history=False, recent=[],
                    )
                except Exception as error:  # noqa: BLE001 - keep rendering the rest
                    row = {"composition_id": comp["id"], "key": key, "error": f"{type(error).__name__}: {error}"[:300]}
                    rows.append(row)
                    print(json.dumps(row))
                    continue
                qa = rec.get("qa_report") or {}
                row = {
                    "composition_id": comp["id"], "key": key, "artwork_id": art_id, "png_path": str(png),
                    "palette_id": rec["palette_id"], "typography_id": rec["typography_id"],
                    "qa_passed": rec["qa_passed"],
                    "failed_checks": [k for k, v in (qa.get("technical_checks") or {}).items() if not v],
                    "render_ms": rec["render_ms"], "wall_ms": int((time.perf_counter() - t0) * 1000),
                    "repair_attempts": rec.get("repair_attempts"),
                    "label": f"{comp['id'][:28]} [{key}]", "sublabel": headline[:40],
                }
                rows.append(row)
                print(json.dumps({k: row[k] for k in ("composition_id", "key", "qa_passed", "failed_checks", "render_ms")}))
    finally:
        service.close()
    # Merge into the studio's running results so partial re-renders keep earlier rows.
    res_path = out / "results.json"
    previous = json.loads(res_path.read_text()) if res_path.is_file() else []
    fresh = {(r["composition_id"], r["key"]) for r in rows}
    current_ids = {c["id"] for c in frag["compositions"]}
    merged = [r for r in previous if (r["composition_id"], r["key"]) not in fresh and r["composition_id"] in current_ids] + rows
    res_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
    ok = [r for r in rows if "error" not in r]
    # One sheet per 4 compositions (5 artworks per row) keeps tiles legible when viewed.
    per = max(1, 20 // max(1, len(keys)))
    comp_ids = list(dict.fromkeys(r["composition_id"] for r in ok))
    for i in range(0, len(comp_ids), per):
        chunk = [r for r in ok if r["composition_id"] in comp_ids[i:i + per]]
        sheet = OUT / f"{args.studio}_sheet_{args.tag or 'run'}_{i // per + 1:02d}.png"
        build_contact_sheet(chunk, sheet, columns=len(keys), tile_w=300, tile_h=375,
                            title=f"Phase 6.1 {args.studio} prototypes", subtitle=" | ".join(f"{k}: {LAB_SET[k][2]}" for k in keys))
        print(f"SHEET {sheet}")
    failed = [r for r in rows if "error" in r or not r.get("qa_passed")]
    print(json.dumps({"rendered": len(ok), "errors": sum(1 for r in rows if "error" in r),
                      "qa_failed": [(r["composition_id"], r["key"], r.get("failed_checks") or r.get("error")) for r in failed]}, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("--studio", required=True)
    v.set_defaults(fn=cmd_validate)
    r = sub.add_parser("render")
    r.add_argument("--studio", required=True)
    r.add_argument("--only", default="")
    r.add_argument("--artworks", default="", help="comma-separated LAB_SET keys, default all five")
    r.add_argument("--tag", default="")
    r.set_defaults(fn=cmd_render)
    args = ap.parse_args()
    if not re.fullmatch(r"studio_[a-f]", args.studio):
        ap.error("--studio must be studio_a .. studio_f")
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
