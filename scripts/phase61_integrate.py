#!/usr/bin/env python3
"""Promote reviewed Phase 6.1 prototypes into the production design system.

    .venv/bin/python scripts/phase61_integrate.py --decisions data/cover_lab/phase61/review_record.json [--dry-run]

``review_record.json`` holds one entry per prototype (``id``, ``status`` = accepted|rejected,
``reason``). Accepted compositions (minus their ``lab`` block) and the families, palettes and
typography pairings they reference are appended to ``design_system_v1.json``; rejected ones
are listed in ``rejected_prototypes`` and their engines are removed from the studio modules,
so production never carries code for a design it cannot select. The studio fragments are
deleted afterwards: the production design system is the single source again.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FRAGMENTS = ROOT / "data" / "cover_lab" / "phase61"
LAB_DIR = ROOT / "src" / "cover_lab" / "layouts_lab"
DS_PATH = ROOT / "data" / "cover_lab" / "design_system_v1.json"
STUDIOS = ("studio_a", "studio_b", "studio_c", "studio_d", "studio_e", "studio_f")


def _apca(raw_palette: dict[str, Any]) -> dict[str, Any]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from src.cover_lab.design_system import apca_contrast_lc

    p = dict(raw_palette)
    p.setdefault("apca_ink_on_ground", round(abs(apca_contrast_lc(p["ink"], p["ground"])), 2))
    p.setdefault("apca_muted_on_ground", round(abs(apca_contrast_lc(p["muted_ink"], p["ground"])), 2))
    return p


def remove_engines(module_path: Path, engine_ids: set[str]) -> list[str]:
    """Drop ``LAYOUTS`` entries and their engine functions (when nothing else uses them)."""
    src = module_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    layouts = next(
        n for n in tree.body
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        and any(isinstance(t, ast.Name) and t.id == "LAYOUTS" for t in (n.targets if isinstance(n, ast.Assign) else [n.target]))
    )
    assert isinstance(layouts.value, ast.Dict)
    drop_lines: set[int] = set()
    fn_names: set[str] = set()
    for k, v in zip(layouts.value.keys, layouts.value.values):
        if isinstance(k, ast.Constant) and k.value in engine_ids:
            drop_lines.update(range(k.lineno, v.end_lineno + 1))
            if isinstance(v, ast.Name):
                fn_names.add(v.id)
    # A function is removed only when its sole reference is the LAYOUTS entry.
    uses: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in fn_names:
            uses[node.id] = uses.get(node.id, 0) + 1
    removed = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in fn_names and uses.get(node.name, 0) <= 1:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            drop_lines.update(range(start, node.end_lineno + 1))
            removed.append(node.name)
    lines = src.splitlines(keepends=True)
    kept = [ln for i, ln in enumerate(lines, start=1) if i not in drop_lines]
    text = "".join(kept)
    while "\n\n\n\n" in text:
        text = text.replace("\n\n\n\n", "\n\n\n")
    module_path.write_text(text, encoding="utf-8")
    return removed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--decisions", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    record = json.loads(Path(args.decisions).read_text(encoding="utf-8"))
    status = {r["id"]: r for r in record["prototypes"]}
    ds = json.loads(DS_PATH.read_text(encoding="utf-8"))
    frags = {s: json.loads((FRAGMENTS / f"{s}.json").read_text(encoding="utf-8")) for s in STUDIOS}

    all_comps = [c for f in frags.values() for c in f["compositions"]]
    missing = [c["id"] for c in all_comps if c["id"] not in status]
    if missing:
        raise SystemExit(f"no decision for: {missing}")
    accepted = [c for c in all_comps if status[c["id"]]["status"] == "accepted"]
    rejected = [c for c in all_comps if status[c["id"]]["status"] == "rejected"]

    fam_pool = {x["id"]: x for f in frags.values() for x in f.get("families", [])}
    pal_pool = {x["id"]: x for f in frags.values() for x in f.get("palettes", [])}
    typo_pool = {x["id"]: x for f in frags.values() for x in f.get("typography_pairings", [])}
    need_fam = {c["family_id"] for c in accepted} & set(fam_pool)
    need_pal = {p for c in accepted for p in c["default_palette_ids"]} & set(pal_pool)
    need_typo = {t for c in accepted for t in c["default_typography_ids"]} & set(typo_pool)

    for c in accepted:
        entry = {k: v for k, v in c.items() if k != "lab"}
        entry["library_phase"] = "phase6_1"
        ds["compositions"].append(entry)
    for fid in sorted(need_fam):
        ds["families"].append({**fam_pool[fid], "library_phase": "phase6_1"})
    for pid in sorted(need_pal):
        ds["palettes"].append(_apca(pal_pool[pid]))
    for tid in sorted(need_typo):
        ds["typography_pairings"].append({"license": "SIL OFL 1.1", **typo_pool[tid]})
    known_modes = {m["id"] for m in ds["masking_modes"]}
    for c in accepted:
        if c["layering_mode"] not in known_modes:
            users = [x["name"] for x in accepted if x["layering_mode"] == c["layering_mode"]]
            ds["masking_modes"].append({
                "id": c["layering_mode"], "name": c["layering_mode"].replace("_", " ").title(),
                "description": f"Phase 6.1 layering technique used by: {', '.join(users)}. See the composition description for how it adapts to the artwork.",
                "library_phase": "phase6_1",
            })
            known_modes.add(c["layering_mode"])
    for c in rejected:
        ds["rejected_prototypes"].append({"id": c["id"], "phase": "phase6_1", "reason": status[c["id"]]["reason"]})
    ds["library_notes"]["phase6_1"] = (
        f"Phase 6.1 multi-studio expansion: {len(all_comps)} new prototypes from six parallel design studios, "
        f"reviewed blind; {len(accepted)} accepted into the library, {len(rejected)} rejected (see rejected_prototypes). "
        "Engines live in src/cover_lab/layouts_lab/; compositions opt into derived assets via params.assets. "
        "Per-prototype scores, verdicts and studio/model attribution: data/cover_lab/phase61/review_record.json."
    )
    ds["version"] = "6"

    summary = {"accepted": len(accepted), "rejected": len(rejected), "families_added": sorted(need_fam),
               "palettes_added": sorted(need_pal), "pairings_added": sorted(need_typo),
               "compositions_total": len(ds["compositions"]), "families_total": len(ds["families"]),
               "palettes_total": len(ds["palettes"]), "pairings_total": len(ds["typography_pairings"])}
    if args.dry_run:
        print(json.dumps(summary, indent=1))
        return 0

    DS_PATH.write_text(json.dumps(ds, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    removed: dict[str, list[str]] = {}
    for studio, frag in frags.items():
        drop = {c["layout_engine"] for c in frag["compositions"] if status[c["id"]]["status"] == "rejected"}
        if drop:
            removed[studio] = remove_engines(LAB_DIR / f"{studio}.py", drop)
        (FRAGMENTS / f"{studio}.json").unlink()
    summary["engine_functions_removed"] = removed
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
