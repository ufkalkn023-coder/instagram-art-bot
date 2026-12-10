#!/usr/bin/env python3
"""Compare alternative-cover choices with and without the exploration bonus on the same works.

Read-only: uses the live preference profile but never writes the Second Brain and renders
nothing. For each local pool artwork it asks the Creative Director for 4 alternatives
(the Studio "cover options" flow) twice: exploration off, then on.

    .venv/bin/python scripts/phase7_exploration_compare.py --limit 20 --out output/cover_lab/phase7/exploration.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.studio import ROOT as STUDIO_ROOT, _load_local_pool_candidates  # noqa: E402
from src.cover_lab.artwork_analysis import analyze_artwork  # noqa: E402
from src.cover_lab.creative_director import CreativeDirector  # noqa: E402
from src.cover_lab.design_system import CoverDesignSystem  # noqa: E402
from src.cover_lab.second_brain import CoverLabSecondBrain  # noqa: E402
from src.studio.cover_lab_adapter import studio_artwork_to_record  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--bonus", type=float, default=0.20)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    ds = CoverDesignSystem.load()
    raw = json.loads((ROOT / "data/cover_lab/design_system_v1.json").read_text())
    phase = {c["id"]: c.get("library_phase", "v1") for c in raw["compositions"]}
    prefs = CoverLabSecondBrain().compute_preference_profile()
    director = CreativeDirector(ds)
    rows, totals = [], {"off": Counter(), "on": Counter()}
    for art in _load_local_pool_candidates(STUDIO_ROOT / "data" / "pool")[: args.limit * 3]:
        if len(rows) >= args.limit:
            break
        try:
            record = studio_artwork_to_record(art)
            _, profile = analyze_artwork(record.local_path)
        except Exception:
            continue
        row = {"artwork_id": record.canonical_id}
        for mode, bonus in (("off", 0.0), ("on", args.bonus)):
            briefs = director.direct_multiple_options(
                topic_title=str(art.get("title") or ""), artwork=record, visual_profile=profile,
                count=4, preference_profile=prefs, exploration_bonus=bonus,
            )
            row[mode] = [(b.composition_id, phase.get(b.composition_id, "v1"),
                          b.scoring_rationale["composition_scores"].get("exploration_bonus", 0.0)) for b in briefs]
            totals[mode].update(phase.get(b.composition_id, "v1") for b in briefs[1:])
        row["opt1_same"] = row["off"][0][0] == row["on"][0][0]
        row["changed_options"] = sum(a[0] != b[0] for a, b in zip(row["off"], row["on"]))
        rows.append(row)
    summary = {
        "artworks": len(rows),
        "bonus": args.bonus,
        "alternatives_by_phase_off": dict(totals["off"]),
        "alternatives_by_phase_on": dict(totals["on"]),
        "opt1_unchanged": sum(r["opt1_same"] for r in rows),
        "artworks_with_changed_alternatives": sum(r["changed_options"] > 0 for r in rows),
        "unseen_compositions_in_alternatives_off": sum(
            c not in prefs.composition_weights for r in rows for c, _, _ in r["off"][1:]),
        "unseen_compositions_in_alternatives_on": sum(
            c not in prefs.composition_weights for r in rows for c, _, _ in r["on"][1:]),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
