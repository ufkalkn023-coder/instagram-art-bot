#!/usr/bin/env python3
"""Phase 6.1 review tooling: inventory, blind review packs and delivery sheets.

    .venv/bin/python scripts/phase61_review.py inventory
    .venv/bin/python scripts/phase61_review.py blind            # numbered, studio-free review pack
    .venv/bin/python scripts/phase61_review.py deliver          # delivery sheets from review_record.json

The blind pack copies every render to ``review/blind/Pnnn_<key>.png`` and numbers the
prototypes in a seeded shuffle, so the reviewer sees neither the studio nor the model nor the
composition id. ``review/blind_map.json`` (number -> studio, composition) is for the lead only.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FRAGMENTS = ROOT / "data" / "cover_lab" / "phase61"
LAB_OUT = ROOT / "output" / "cover_lab" / "phase61"
REVIEW = LAB_OUT / "review"
STUDIOS = ("studio_a", "studio_b", "studio_c", "studio_d", "studio_e", "studio_f")
KEYS = ("P", "L", "T", "D", "S")


def inventory() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for studio in STUDIOS:
        frag = json.loads((FRAGMENTS / f"{studio}.json").read_text())
        res_path = LAB_OUT / studio / "results.json"
        results = json.loads(res_path.read_text()) if res_path.is_file() else []
        by_comp: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in results:
            by_comp[r["composition_id"]].append(r)
        for c in frag.get("compositions", []):
            renders = {r["key"]: r for r in by_comp.get(c["id"], []) if "error" not in r}
            rows.append({
                "studio": studio, "id": c["id"], "name": c["name"], "family_id": c["family_id"],
                "hero": (c.get("lab") or {}).get("hero", "P"), "description": c.get("description", ""),
                "renders": {k: renders[k]["png_path"] for k in KEYS if k in renders},
                "qa_failed": sorted(k for k, r in renders.items() if not r.get("qa_passed")),
                "errors": sorted(r["key"] for r in by_comp.get(c["id"], []) if "error" in r),
                "render_ms": [renders[k]["render_ms"] for k in renders],
            })
    return rows


def cmd_inventory(_: argparse.Namespace) -> int:
    rows = inventory()
    per = Counter(r["studio"] for r in rows)
    incomplete = [(r["id"], sorted(set(KEYS) - set(r["renders"]))) for r in rows if set(r["renders"]) != set(KEYS)]
    print(json.dumps({
        "total": len(rows), "per_studio": per,
        "incomplete_renders": incomplete,
        "qa_failed": [(r["id"], r["qa_failed"]) for r in rows if r["qa_failed"]],
        "duplicate_ids": [k for k, v in Counter(r["id"] for r in rows).items() if v > 1],
    }, indent=1, default=dict))
    return 0


def _sheet(items: list[dict[str, Any]], out: Path, *, columns: int, tile: tuple[int, int], title: str, subtitle: str) -> None:
    from src.cover_lab.sheets import build_contact_sheet

    build_contact_sheet(items, out, columns=columns, tile_w=tile[0], tile_h=tile[1], title=title, subtitle=subtitle)


def cmd_blind(args: argparse.Namespace) -> int:
    rows = inventory()
    rng = random.Random(args.seed)
    order = list(rows)
    rng.shuffle(order)
    blind_dir = REVIEW / "blind"
    if blind_dir.exists():
        shutil.rmtree(blind_dir)
    blind_dir.mkdir(parents=True)
    mapping = []
    for n, r in enumerate(order, start=1):
        num = f"P{n:03d}"
        for key, src in r["renders"].items():
            shutil.copyfile(src, blind_dir / f"{num}_{key}.png")
        mapping.append({"number": num, "studio": r["studio"], "id": r["id"], "name": r["name"],
                        "family_id": r["family_id"], "hero": r["hero"]})
    (REVIEW / "blind_map.json").write_text(json.dumps(mapping, indent=1) + "\n")
    # Hero sheets: 20 prototypes each, on the artwork the designer chose as most representative.
    heroes = [{"png_path": str(blind_dir / f"{m['number']}_{m['hero']}.png"), "label": m["number"], "sublabel": ""}
              for m in mapping]
    for i in range(0, len(heroes), 20):
        _sheet(heroes[i:i + 20], REVIEW / f"blind_hero_{i // 20 + 1:02d}.png", columns=5, tile=(400, 500),
               title=f"Phase 6.1 blind review  |  prototypes {heroes[i]['label']} to {heroes[min(i + 19, len(heroes) - 1)]['label']}",
               subtitle="Each prototype on its most representative artwork")
    # Matrix sheets: 4 prototypes x 5 artworks, to judge adaptivity and reuse.
    keyname = {"P": "portrait", "L": "wide landscape", "T": "tall scroll", "D": "dense + long headline", "S": "short headline"}
    for i in range(0, len(mapping), 4):
        items = [{"png_path": str(blind_dir / f"{m['number']}_{k}.png"), "label": f"{m['number']} {k}", "sublabel": keyname[k]}
                 for m in mapping[i:i + 4] for k in KEYS if (blind_dir / f"{m['number']}_{k}.png").is_file()]
        _sheet(items, REVIEW / f"blind_matrix_{i // 4 + 1:02d}.png", columns=5, tile=(320, 400),
               title=f"Phase 6.1 blind review  |  reuse matrix {mapping[i]['number']} to {mapping[min(i + 3, len(mapping) - 1)]['number']}",
               subtitle="Rows: one prototype on portrait, wide landscape, tall scroll, dense square + long headline, short headline")
    print(json.dumps({"prototypes": len(mapping), "hero_sheets": (len(mapping) + 19) // 20,
                      "matrix_sheets": (len(mapping) + 3) // 4, "dir": str(REVIEW)}, indent=1))
    return 0


def captioned_sheet(items: list[dict[str, Any]], out: Path, *, columns: int, tile: tuple[int, int], title: str,
                    subtitle: str, caption_lines: int = 3, quality: int = 90) -> Path:
    """Contact sheet with wrapped multi-line captions (reasons, family, studio) saved as JPEG."""
    import textwrap

    from PIL import Image, ImageDraw

    from src.cover_lab.paths import resolve_cover_lab_paths
    from src.cover_lab.sheets import _load_ui_font

    paths = resolve_cover_lab_paths()
    tw, th = tile
    pad, gap_x, head = 48, 28, 130
    line_h = 21
    cap_h = 30 + caption_lines * line_h + 14
    cols = max(1, min(columns, len(items)))
    rows = (len(items) + cols - 1) // cols
    W_ = pad * 2 + cols * tw + (cols - 1) * gap_x
    H_ = head + rows * (th + cap_h) + pad
    sheet = Image.new("RGB", (W_, H_), "#F2EFE9")
    d = ImageDraw.Draw(sheet)
    h1, h2 = _load_ui_font(paths, 34, bold=True), _load_ui_font(paths, 19)
    lbl, sub = _load_ui_font(paths, 18, bold=True), _load_ui_font(paths, 15)
    d.text((pad, 34), title, fill="#141416", font=h1)
    d.text((pad, 84), subtitle, fill="#57534C", font=h2)
    chars = max(20, int(tw / 9.4))
    for i, it in enumerate(items):
        r, c = divmod(i, cols)
        x, y = pad + c * (tw + gap_x), head + r * (th + cap_h)
        with Image.open(it["png_path"]) as im:
            sheet.paste(im.convert("RGB").resize((tw, th), Image.Resampling.LANCZOS), (x, y))
        d.rectangle([x, y, x + tw - 1, y + th - 1], outline="#CFCAC0", width=1)
        d.text((x, y + th + 8), str(it.get("label", ""))[: chars], fill=it.get("label_color", "#19191B"), font=lbl)
        lines = textwrap.wrap(str(it.get("caption", "")), chars)[:caption_lines]
        for j, ln in enumerate(lines):
            d.text((x, y + th + 32 + j * line_h), ln, fill="#5E5A53", font=sub)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, format="JPEG", quality=quality)
    return out


RECORD = FRAGMENTS / "review_record.json"
DELIVERY = LAB_OUT / "delivery"
STATUS_COLOR = {"accepted": "#1F5C3A", "rejected": "#9A2B1F"}
MODEL_LABEL = {"claude-opus-5-5": "Opus 5.5", "claude-fable-5-2": "Fable 5.2", "claude-sonnet-5-5": "Sonnet 5.5"}


def _final_png(p: dict[str, Any], key: str) -> Path:
    """Final render of a prototype: production re-render when accepted, the round-2 fix when it
    was improved, otherwise the round-1 render the reviewer judged."""
    if p["status"] == "accepted":
        return LAB_OUT / "production_check" / f"{p['id']}__{key}.png"
    after = REVIEW / "round2" / "after" / f"{p['number']}_{key}.png"
    return after if after.exists() else REVIEW / "round1_before" / f"{p['number']}_{key}.png"


def _chunks(items: list[Any], n: int = 20) -> list[list[Any]]:
    return [items[i:i + n] for i in range(0, len(items), n)]


def cmd_deliver(_: argparse.Namespace) -> int:
    """Delivery sheets (JPEG, max 20 designs per sheet) and the model attribution list."""
    rec = json.loads(RECORD.read_text(encoding="utf-8"))
    protos = rec["prototypes"]
    hero = {m["number"]: m["hero"] for m in json.loads((REVIEW / "blind_map.json").read_text())}
    out = DELIVERY
    out.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    def tile(p: dict[str, Any], caption: str, key: str | None = None) -> dict[str, Any]:
        return {"png_path": _final_png(p, key or hero[p["number"]]), "label": f"{p['number']}  {p['name']}",
                "label_color": STATUS_COLOR[p["status"]], "caption": caption}

    # 1. All 100, numbered, final versions, status labels.
    for i, chunk in enumerate(_chunks(protos), 1):
        items = [tile(p, f"{p['status'].upper()}  |  {p['family_id']}  |  mean {p['final_mean_score']}") for p in chunk]
        written.append(str(captioned_sheet(
            items, out / f"01_all100_{i:02d}.jpg", columns=5, tile=(400, 500), caption_lines=1,
            title=f"Phase 6.1  |  all prototypes {chunk[0]['number']} to {chunk[-1]['number']}",
            subtitle="Final version of each design on its hero artwork  |  green = in library, red = rejected")))
    # 2. Top 20.
    top = sorted((p for p in protos if p.get("top20_rank")), key=lambda p: p["top20_rank"])
    items = [tile(p, f"#{p['top20_rank']}  {p['family_id']}  |  best for: {p['best_for']}") for p in top]
    written.append(str(captioned_sheet(items, out / "02_top20.jpg", columns=5, tile=(400, 500), caption_lines=3,
                                       title="Phase 6.1  |  top 20 (independent reviewer ranking)",
                                       subtitle="Ranked by the blind reviewer after round 2")))
    # 3. Accepted, grouped by family; two artworks per design to show reuse.
    acc = sorted((p for p in protos if p["status"] == "accepted"), key=lambda p: (p["family_id"], p["number"]))
    keys = "PLTDS"
    for i, chunk in enumerate(_chunks(acc, 10), 1):
        items = []
        for p in chunk:
            alt = next(k for k in keys if k != hero[p["number"]])
            items.append(tile(p, f"{p['family_id']}  |  {hero[p['number']]}"))
            items.append(tile(p, f"{p['family_id']}  |  {alt}", key=alt))
        written.append(str(captioned_sheet(
            items, out / f"03_accepted_by_family_{i:02d}.jpg", columns=4, tile=(400, 500), caption_lines=1,
            title=f"Phase 6.1  |  accepted designs by family ({i})",
            subtitle="Each design on two different artworks, production render")))
    # 4. Rejected with reasons.
    rej = [p for p in protos if p["status"] == "rejected"]
    for i, chunk in enumerate(_chunks(rej), 1):
        items = [tile(p, f"{'HOLDOUT' if p['decided_in_round'] == 'holdout' else 'R' + str(p['decided_in_round'])}: {p['reason']}") for p in chunk]
        written.append(str(captioned_sheet(
            items, out / f"04_rejected_{i:02d}.jpg", columns=5, tile=(360, 450), caption_lines=4,
            title=f"Phase 6.1  |  rejected designs ({i})", subtitle="Reason from the blind reviewer (R1, R2) or the holdout check")))
    # 5. Before / after for every improved design.
    imp = [p for p in protos if p.get("improved")]
    for i, chunk in enumerate(_chunks(imp, 10), 1):
        items = []
        for p in chunk:
            k = hero[p["number"]]
            items.append({"png_path": REVIEW / "round1_before" / f"{p['number']}_{k}.png", "label": f"{p['number']} BEFORE",
                          "label_color": "#57534C", "caption": (p.get("round1") or {}).get("summary", "")})
            items.append(tile(p, f"AFTER, {p['status']}: {p['reason']}"))
        written.append(str(captioned_sheet(
            items, out / f"05_before_after_{i:02d}.jpg", columns=4, tile=(360, 450), caption_lines=3,
            title=f"Phase 6.1  |  before and after the round-2 fixes ({i})",
            subtitle="Left: round-1 render the reviewer judged  |  right: final version")))
    # 6. Model comparison: every accepted design per model.
    for model, label in MODEL_LABEL.items():
        mine = [p for p in protos if p["model"] == model]
        ok = [p for p in mine if p["status"] == "accepted"]
        mean = round(sum(p["final_mean_score"] for p in mine) / len(mine), 2)
        items = [tile(p, f"{p['studio']}  |  {p['family_id']}  |  mean {p['final_mean_score']}") for p in ok]
        slug = label.split()[0].lower()
        written.append(str(captioned_sheet(
            items, out / f"06_model_{slug}.jpg", columns=5, tile=(360, 450), caption_lines=1,
            title=f"Phase 6.1  |  {label}: {len(ok)} of {len(mine)} accepted",
            subtitle=f"Mean reviewer score across all its prototypes {mean} / 10  |  studios "
                     + ", ".join(sorted({p['studio'] for p in mine})))))
    # 7. Attribution list.
    lines = ["# Phase 6.1 model attribution", "",
             "Studio and model per prototype. The reviewer saw only the P-number (blind review).", "",
             "| # | Composition | Name | Family | Studio | Model | Status | Mean score | Top 20 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for p in protos:
        lines.append(f"| {p['number']} | `{p['id']}` | {p['name']} | {p['family_id']} | {p['studio']} | "
                     f"{MODEL_LABEL[p['model']]} | {p['status']} | {p['final_mean_score']} | {p.get('top20_rank') or ''} |")
    lines += ["", "## Accepted: suitability notes", ""]
    lines += [f"- **{p['number']} {p['name']}** (`{p['id']}`): best for {p['best_for']}; avoid {p['avoid_for']}."
              for p in protos if p["status"] == "accepted"]
    lines += ["", "## Rejected: full reasons", ""]
    lines += [f"- **{p['number']} {p['name']}** ({p['decided_in_round']}): {p['reason']}"
              for p in protos if p["status"] == "rejected"]
    (out / "MODEL_ATTRIBUTION.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    written.append(str(out / "MODEL_ATTRIBUTION.md"))
    print(json.dumps(written, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inventory").set_defaults(fn=cmd_inventory)
    b = sub.add_parser("blind")
    b.add_argument("--seed", type=int, default=61)
    b.set_defaults(fn=cmd_blind)
    sub.add_parser("deliver").set_defaults(fn=cmd_deliver)
    args = ap.parse_args()
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
