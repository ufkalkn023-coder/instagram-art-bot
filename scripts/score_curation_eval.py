#!/usr/bin/env python3
"""Score eval_curation_batch runs against independent reviewer labels.

Labels are keyed by (topic_id, canonical_id) and merged in the order given
(later files win), so earlier phases' reviews are reused and only new or changed
works need fresh labels. Nothing here decides correctness itself.

    .venv/bin/python scripts/score_curation_eval.py --before before.json --after after.json \
        --labels output/curation/phase4_review/review_a.json output/curation/phase4_review/review_b.json \
        --out scores.json --unlabelled-out todo.json
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

LABELS = ("correct", "incorrect", "uncertain")


def load_labels(paths: list[Path]) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for path in paths:
        data = json.loads(path.read_text())
        for car in data.get("carousels", []):
            for w in car.get("works", []):
                if w.get("label") in LABELS:
                    out[(car["topic_id"], w["id"])] = w["label"]
        for w in data.get("works", []):
            if w.get("label") in LABELS:
                out[(w["topic_id"], w["id"])] = w["label"]
    return out


def selected(run: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {r["topic_id"]: [w["canonical_id"] for w in r.get("works", [])]
            for r in run if r.get("status") == "produced"}


def score_run(run: list[dict[str, Any]], labels: dict[tuple[str, str], str]) -> dict[str, Any]:
    works = Counter()
    gate = Counter()
    false_accept: list[str] = []
    clean_pass: list[str] = []
    for r in run:
        if r.get("status") != "produced":
            gate["not_produced"] += 1
            continue
        verdict = (r.get("editorial_quality") or {}).get("verdict") or "unknown"
        gate[verdict] += 1
        topic_labels = [labels.get((r["topic_id"], w["canonical_id"]), "unlabelled") for w in r["works"]]
        works.update(topic_labels)
        if verdict == "pass":
            (false_accept if "incorrect" in topic_labels else clean_pass).append(r["topic_id"])
    total = sum(works.values())
    labelled = total - works["unlabelled"]
    return {
        "topics": len(run),
        "produced": sum(1 for r in run if r.get("status") == "produced"),
        "works_total": total,
        "works": dict(works),
        "rates_over_labelled": {k: round(100 * works[k] / labelled, 1) for k in LABELS} if labelled else {},
        # Phase 5 reported this denominator: an unlabelled work counts as not correct.
        "rates_over_total": {k: round(100 * works[k] / total, 1) for k in (*LABELS, "unlabelled")} if total else {},
        "gate_verdicts": dict(gate),
        # A package the gate passes although it holds at least one work the reviewer marked incorrect.
        "false_accept_packages": sorted(false_accept),
        "pass_packages_without_incorrect": sorted(clean_pass),
    }


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]],
            labels: dict[tuple[str, str], str]) -> dict[str, Any]:
    """Work-level change between runs: what the new selector dropped or added, by label."""
    b, a = selected(before), selected(after)
    dropped, added = Counter(), Counter()
    details: list[dict[str, str]] = []
    for tid in sorted(set(b) | set(a)):
        for cid in b.get(tid, []):
            if cid not in a.get(tid, []):
                lab = labels.get((tid, cid), "unlabelled")
                dropped[lab] += 1
                details.append({"topic_id": tid, "id": cid, "change": "dropped", "label": lab})
        for cid in a.get(tid, []):
            if cid not in b.get(tid, []):
                lab = labels.get((tid, cid), "unlabelled")
                added[lab] += 1
                details.append({"topic_id": tid, "id": cid, "change": "added", "label": lab})
    return {
        # Dropping an incorrect work is a true reject; dropping a correct one is a false reject.
        "true_rejects": dropped["incorrect"],
        "false_rejects": dropped["correct"],
        "dropped": dict(dropped),
        "added": dict(added),
        "topics_lost": sorted(set(b) - set(a)),
        "topics_gained": sorted(set(a) - set(b)),
        "details": details,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--before", type=Path, required=True)
    p.add_argument("--after", type=Path)
    p.add_argument("--labels", type=Path, nargs="+", required=True)
    p.add_argument("--out", type=Path)
    p.add_argument("--unlabelled-out", type=Path)
    args = p.parse_args(argv)
    labels = load_labels(args.labels)
    before = json.loads(args.before.read_text())
    report: dict[str, Any] = {"label_count": len(labels), "before": score_run(before, labels)}
    runs = [before]
    if args.after:
        after = json.loads(args.after.read_text())
        runs.append(after)
        report["after"] = score_run(after, labels)
        report["change"] = compare(before, after, labels)
    if args.unlabelled_out:
        todo = sorted({(r["topic_id"], w["canonical_id"]) for run in runs for r in run
                       if r.get("status") == "produced" for w in r["works"]
                       if (r["topic_id"], w["canonical_id"]) not in labels})
        args.unlabelled_out.write_text(json.dumps([{"topic_id": t, "id": i} for t, i in todo], indent=1))
        report["unlabelled_pairs"] = len(todo)
    text = json.dumps(report, indent=1)
    if args.out:
        args.out.write_text(text)
    print(text if len(text) < 6000 else json.dumps({k: v for k, v in report.items() if k != "change"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
