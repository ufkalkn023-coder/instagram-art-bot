#!/usr/bin/env python3
"""Seed groups for work-first topics from the publish_ready library (read-only).

Prints (or writes) ``count`` groups of works sharing one museum record fact; see
src/work_first.py. ``--used`` takes a JSON list of [field, value] pairs already used.

    .venv/bin/python scripts/work_first_groups.py --count 10 --seed 20261217 --out groups.json
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from collections.abc import Container
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autonomous_gate import rights_failures  # noqa: E402
from src.work_first import FIELDS, choose_groups, eligible_groups, group_works  # noqa: E402


def library_groups(db: Path, *, count: int, seed: int, max_per_field: int,
                   used: set[tuple[str, str]] = frozenset(), blocked: set[str] = frozenset(),
                   protected: Container[str] = frozenset()) -> dict:
    """Groups from the spec writer's library view (publish_ready, rights confirmed), leaving
    out ``blocked`` works (queued or pinned by a pending spec) and the publisher's ``protected``."""
    from scripts.spec_writer import _library

    _, records = _library(db)
    records = {k: r for k, r in records.items() if k not in blocked and k not in protected
               and not rights_failures([r])}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    marks = ",".join("?" for _ in FIELDS)
    rows = con.execute(f"SELECT canonical_id, field, value FROM artwork_facts WHERE field IN ({marks}) "
                       "AND verification_status NOT IN ('rejected', 'disputed')", FIELDS)
    eligible = eligible_groups(records, rows)
    rng = random.Random(seed)
    chosen = choose_groups(eligible, count=count, rng=rng, max_per_field=max_per_field, used=used)
    groups = [{"group_id": f"wf{n:02d}", "seed_field": field, "seed_value": value,
               "library_works": len(eligible[(field, value)]),
               "works": group_works(eligible[(field, value)], records, rng=rng)}
              for n, (field, value) in enumerate(chosen, start=1)]
    return {"seed": seed, "eligible_groups": len(eligible), "groups": groups}


def main(argv: list[str] | None = None) -> int:
    from scripts.spec_writer import _paths

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--max-per-field", type=int, default=4)
    parser.add_argument("--used", type=Path, help="JSON list of [field, value] pairs to skip")
    parser.add_argument("--data-root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    used = {tuple(pair) for pair in json.loads(args.used.read_text())} if args.used else set()
    result = library_groups(_paths(args.data_root)["db"], count=args.count, seed=args.seed,
                            max_per_field=args.max_per_field, used=used)
    text = json.dumps(result, indent=1, ensure_ascii=False)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(json.dumps({"eligible_groups": result["eligible_groups"],
                      "groups": [(g["group_id"], g["seed_field"], g["seed_value"], len(g["works"]))
                                 for g in result["groups"]]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
