#!/usr/bin/env python3
"""Phase 6 Cover Lab library review: pilot, cross-artwork matrix and automatic-cover stress runs.

Renders through the production path (CoverLabService.render_cover_for_artwork) without
writing to the Second Brain history, so review runs never bias later selection.

    .venv/bin/python scripts/phase6_cover_library_review.py pilot
    .venv/bin/python scripts/phase6_cover_library_review.py matrix --compositions sg_bleed_module,...
    .venv/bin/python scripts/phase6_cover_library_review.py auto --count 30
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.cover_lab.design_system import CoverDesignSystem  # noqa: E402
from src.cover_lab.sheets import build_contact_sheet  # noqa: E402
from src.cover_lab.studio_service import CoverLabService  # noqa: E402

OUT = ROOT / "output" / "cover_lab" / "phase6_review"

# (composition, artwork, headline, artwork character)
PILOT: list[tuple[str, str, str, str]] = [
    ("sg_hanging_columns", "rijksmuseum_SK-C-1477", "A Portrait Built on Restraint", "portrait"),
    ("sg_bleed_module", "met_436528", "Irises Against the Wall", "still life, vivid"),
    ("sg_vertical_axis", "aic_35229", "Saints in Gold Leaf", "religious, tall"),
    
    ("ql_horizon_low", "aic_56905", "Nocturne in Blue and Gold", "negative space"),
    ("mc_gallery_wall", "met_435914", "The Scholar of Francis I", "portrait"),
    ("mc_opening_spread", "rijksmuseum_SK-A-780", "Paradise Painted Inch by Inch", "dense, mythological"),
    ("mc_plate_label", "met_437180", "The First Reproach", "religious, mythological"),
    ("cf_two_fields", "aic_65937", "Mountains Turned Into Color", "abstracted modernism"),
    ("cf_pigment_bands", "met_57196", "Fuji in Winter White", "light, high key"),
    ("cf_soft_glow", "aic_16499", "Mockery in Half Light", "dark, religious"),
    
    ("bs_table_cover", "rijksmuseum_SK-A-1392", "Four Days of Smoke at Sea", "history painting"),
    ("bs_spec_sheet", "rijksmuseum_SK-C-5", "Who Paid to Be in the Picture", "dark group portrait"),
    ("ac_taped_print", "aic_13487", "Degas Rewrites Ancient Sparta", "mythological, history"),
    ("ac_loupe_evidence", "rijksmuseum_SK-A-1281", "Read the Vanitas Closely", "still life, detail"),
    ("ac_label_strips", "met_437606", "A Massacre Told in Gold and Blue", "dense religious narrative"),
    ("ac_mounted_proof", "met_49132", "Ink Mountains in Winter", "light, sparse, tall"),
    ("lt_word_mosaic", "smk_KMSsp324", "Ice, Skates and Crowds", "dense winter crowd"),
    ("lt_dual_knockout_bridge", "met_436005", "Sea as a Mirror", "control: existing V1 design"),
    ("ce_widescreen_letterbox", "smk_KMS719", "Winter Night in the Forest", "control: existing V1 design"),
]


def _render(service: CoverLabService, *, artwork_id: str, headline: str, out_png: Path,
            composition_id: str | None = None, recent: list[dict[str, Any]] | None = None,
            variation_index: int = 0) -> dict[str, Any]:
    art = service.bridge.get_by_id(artwork_id)
    if art is None or art.local_path is None or not art.local_path.is_file():
        raise FileNotFoundError(artwork_id)
    t0 = time.perf_counter()
    rec = service.render_cover_for_artwork(
        artwork=art,
        topic_title=headline,
        headline=headline,
        composition_id=composition_id,
        output_png=out_png,
        record_history=False,
        recent=recent if recent is not None else [],
        variation_index=variation_index,
    )
    rec["wall_ms"] = int((time.perf_counter() - t0) * 1000)
    return rec


def _summary(rec: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    qa = rec.get("qa_report") or {}
    return {
        **extra,
        "png_path": rec["output_png"],
        "family_id": rec["family_id"],
        "composition_id": rec["composition_id"],
        "palette_id": rec["palette_id"],
        "typography_id": rec["typography_id"],
        "headline": rec["headline"],
        "artist": rec["artist"],
        "artwork_id": rec["artwork_id"],
        "qa_passed": rec["qa_passed"],
        "failed_checks": [k for k, v in (qa.get("technical_checks") or {}).items() if not v],
        "render_ms": rec["render_ms"],
        "wall_ms": rec.get("wall_ms"),
        "repair_attempts": rec.get("repair_attempts"),
        "occlusion_repairs": (rec.get("dom_metrics") or {}).get("occlusion_repairs"),
    }


def cmd_pilot(args: argparse.Namespace) -> int:
    out = OUT / "pilot"
    out.mkdir(parents=True, exist_ok=True)
    only = set(filter(None, (args.only or "").split(",")))
    service = CoverLabService()
    rows: list[dict[str, Any]] = []
    try:
        for idx, (comp, art_id, headline, character) in enumerate(PILOT, start=1):
            if only and comp not in only:
                continue
            png = out / f"{idx:02d}_{comp}.png"
            rec = _render(service, artwork_id=art_id, headline=headline, out_png=png, composition_id=comp)
            row = _summary(rec, {"index": idx, "character": character, "label": f"{idx:02d} {comp}",
                                 "sublabel": f"{headline} · {rec['artist']}"[:40]})
            rows.append(row)
            print(json.dumps({k: row[k] for k in ("index", "composition_id", "qa_passed", "failed_checks", "render_ms")}))
    finally:
        service.close()
    if not only:
        (out / "pilot_results.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
        build_contact_sheet(rows, OUT / "pilot_contact_sheet.png", columns=6,
                            title="Artfolio Phase 6  |  Final pilot: 17 kept compositions + 2 V1 controls",
                            subtitle="Forced composition per artwork character  |  production render path, no history writes")
    return 0


def cmd_matrix(args: argparse.Namespace) -> int:
    """Render each composition on several different artworks to test reuse, not one hero image."""
    comps = [c for c in args.compositions.split(",") if c]
    arts = [a for a in args.artworks.split(",") if a]
    heads = [h for h in args.headlines.split("|") if h]
    out = OUT / "matrix"
    out.mkdir(parents=True, exist_ok=True)
    service = CoverLabService()
    rows: list[dict[str, Any]] = []
    try:
        for comp in comps:
            for j, art_id in enumerate(arts):
                headline = heads[j % len(heads)]
                png = out / f"{comp}__{art_id}.png"
                rec = _render(service, artwork_id=art_id, headline=headline, out_png=png, composition_id=comp)
                rows.append(_summary(rec, {"label": comp[:30], "sublabel": f"{headline} · {rec['artist']}"[:40]}))
                print(json.dumps({k: rows[-1][k] for k in ("composition_id", "artwork_id", "qa_passed", "failed_checks", "render_ms")}))
    finally:
        service.close()
    tag = args.tag or "matrix"
    (out / f"{tag}_results.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
    build_contact_sheet(rows, OUT / f"{tag}_contact_sheet.png", columns=len(arts),
                        title=f"Artfolio Phase 6  |  Reuse matrix ({tag})",
                        subtitle="Each row: one composition on different artworks and headline lengths")
    return 0


def cmd_auto(args: argparse.Namespace) -> int:
    """Automatic covers: the Creative Director chooses freely with a rolling design history."""
    plan = json.loads(Path(args.plan).read_text()) if args.plan else []
    out = OUT / (args.tag or "auto")
    out.mkdir(parents=True, exist_ok=True)
    ds = CoverDesignSystem.load(Path(args.design_system)) if args.design_system else None
    service = CoverLabService(design_system=ds)
    rows: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    try:
        for idx, item in enumerate(plan[: args.count], start=1):
            png = out / f"{idx:02d}_{item['artwork_id']}.png"
            try:
                rec = _render(service, artwork_id=item["artwork_id"], headline=item["headline"], out_png=png,
                              recent=list(history[-20:]))
            except Exception as error:  # report, keep going
                rows.append({"index": idx, "artwork_id": item["artwork_id"], "error": f"{type(error).__name__}: {error}"[:200]})
                print(json.dumps(rows[-1]))
                continue
            history.append({k: rec[k] for k in ("family_id", "composition_id", "palette_id", "typography_id",
                                                 "crop_mode", "headline_pattern", "artwork_id", "dhash")})
            row = _summary(rec, {"index": idx, "label": f"{idx:02d} {rec['family_id']}",
                                 "sublabel": f"{rec['composition_id']} · {item['headline']}"[:40]})
            rows.append(row)
            print(json.dumps({k: row[k] for k in ("index", "family_id", "composition_id", "qa_passed", "failed_checks", "render_ms")}))
    finally:
        service.close()
    ok = [r for r in rows if "error" not in r]
    stats = {
        "count": len(rows),
        "errors": len(rows) - len(ok),
        "qa_failed": sum(1 for r in ok if not r["qa_passed"]),
        "repaired": sum(1 for r in ok if r.get("occlusion_repairs")),
        "family_distribution": Counter(r["family_id"] for r in ok),
        "composition_distribution": Counter(r["composition_id"] for r in ok),
        "render_ms_mean": round(sum(r["render_ms"] for r in ok) / max(1, len(ok))),
        "render_ms_max": max((r["render_ms"] for r in ok), default=0),
        "consecutive_same_family": sum(1 for a, b in zip(ok, ok[1:]) if a["family_id"] == b["family_id"]),
    }
    tag = args.tag or "auto"
    (out / f"{tag}_results.json").write_text(json.dumps({"stats": stats, "rows": rows}, indent=2, ensure_ascii=False, default=dict) + "\n")
    build_contact_sheet(ok, OUT / f"{tag}_contact_sheet.png", columns=6,
                        title=f"Artfolio Phase 6  |  {len(ok)} automatic covers (Creative Director choice)",
                        subtitle="No forced design  |  rolling 20-cover history for diversity  |  production render path")
    print(json.dumps(stats, indent=2, default=dict))
    return 0


def cmd_carousels(args: argparse.Namespace) -> int:
    """Copy produced Studio packages and draw one mobile-width strip per carousel."""
    import shutil

    from PIL import Image, ImageDraw, ImageFont

    out = OUT / "carousels"
    out.mkdir(parents=True, exist_ok=True)
    manifests = sorted(Path(args.studio_dir).glob("*/packages/*/manifest.json"))
    tile_w, tile_h, gap, pad, head = 300, 375, 14, 36, 70
    rows = []
    for mf in manifests:
        manifest = json.loads(mf.read_text())
        slides = sorted((mf.parent / "slides").glob("*.jpg"))
        if not slides:
            continue
        topic = mf.parents[2].name
        dest = out / topic
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(mf.parent / "slides", dest / "slides")
        shutil.copyfile(mf, dest / "manifest.json")
        design = manifest.get("cover_design") or {}
        rows.append((topic, design, slides))
    font_path = ROOT / "assets" / "cover_lab" / "fonts" / "SpaceMono-Regular.ttf"
    f1 = ImageFont.truetype(str(font_path), 20)
    for topic, design, slides in rows:
        w = pad * 2 + len(slides) * tile_w + (len(slides) - 1) * gap
        sheet = Image.new("RGB", (w, head + tile_h + pad), "#F2EFE9")
        d = ImageDraw.Draw(sheet)
        label = (f"{topic}  |  cover: {design.get('engine')} / {design.get('family_id')} / "
                 f"{design.get('composition_id')} / {design.get('selection_mode', 'auto')}  |  {len(slides)} slides at phone width")
        d.text((pad, 24), label, fill="#141416", font=f1)
        for i, sp in enumerate(slides):
            with Image.open(sp) as im:
                sheet.paste(im.convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS), (pad + i * (tile_w + gap), head))
        sheet.save(out / f"{topic}_mobile.jpg", quality=88)
        print(out / f"{topic}_mobile.jpg")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pilot")
    p.add_argument("--only", default="")
    p.set_defaults(fn=cmd_pilot)
    m = sub.add_parser("matrix")
    m.add_argument("--compositions", required=True)
    m.add_argument("--artworks", required=True)
    m.add_argument("--headlines", required=True, help="'|'-separated, cycled over artworks")
    m.add_argument("--tag", default="")
    m.set_defaults(fn=cmd_matrix)
    a = sub.add_parser("auto")
    a.add_argument("--plan", required=True, help="JSON list of {artwork_id, headline}")
    a.add_argument("--count", type=int, default=30)
    a.add_argument("--tag", default="")
    a.add_argument("--design-system", default="", help="Alternative design-system JSON (e.g. the V1 baseline)")
    a.set_defaults(fn=cmd_auto)
    c = sub.add_parser("carousels")
    c.add_argument("--studio-dir", required=True)
    c.set_defaults(fn=cmd_carousels)
    args = ap.parse_args()
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
