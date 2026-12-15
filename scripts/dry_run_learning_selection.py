#!/usr/bin/env python3
"""Dry run: how learning selection would have reordered the last N days of autopilot runs.

Read-only. Replays each autopilot run in the gate log: the packages it approved, in the order it
approved them (= queue order), against the order the planner would have chosen with the model
as it stood at that run (later publications and snapshots are hidden). Also lists the model's
strongest features today. No model call, no publication, no state write.

    python scripts/dry_run_learning_selection.py --history H.json --snapshots S.json \
        --output reports/learning_dry_run.md
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autopilot import load_curated_specs  # noqa: E402
from src.insights_storage import parse_aware_timestamp  # noqa: E402
from src.learning_selection import (  # noqa: E402
    MIN_PROVEN_CONFIDENCE,
    library_works,
    model_from_archive,
    spec_planner,
)

DEFAULT_GATE_LOG = ROOT / "data" / "autopilot" / "state" / "gate_log.jsonl"
DEFAULT_CURATED = ROOT / "data" / "autopilot" / "curated"


def _runs(gate_log: Path, start: datetime, end: datetime) -> list[dict]:
    runs = []
    for line in gate_log.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        run = row.get("run") if isinstance(row, dict) else None
        at = parse_aware_timestamp((run or {}).get("started_at"))
        if run and run.get("approved") and at is not None and start <= at < end:
            runs.append(run)
    return runs


def replay(history: dict, snapshots: list, runs: list[dict], *, pool_by_id: dict, specs_by_topic: dict,
           works) -> list[dict]:
    results = []
    for run in runs:
        at = parse_aware_timestamp(run["started_at"])
        model = model_from_archive(history, snapshots, now=at)
        items = [specs_by_topic.get(a["topic_id"]) or {"topic_id": a["topic_id"]} for a in run["approved"]]
        planner = spec_planner(model, topics_by_id=pool_by_id, works=works, context="dry_run")
        planned = planner.order(items, label="replay")
        carousel = model.for_format("carousel")
        results.append({
            "started_at": run["started_at"],
            "model": {"carousel_publications": carousel.useful_publications,
                      "carousel_confidence": carousel.confidence, "baseline": carousel.global_score},
            "actual": [a["topic_id"] for a in run["approved"]],
            "with_learning": [str(i.get("topic_id")) for i in planned],
            "decisions": planner.decisions,
        })
    return results


def strongest_features(model, limit: int = 12) -> list[dict]:
    carousel = model.for_format("carousel")
    rows = [{"key": key, "score": e.score, "observed": e.observed_score, "confidence": e.confidence,
             "observations": e.observations} for key, e in carousel.feature_estimates.items() if e.observations >= 2]
    return sorted(rows, key=lambda r: (-r["confidence"], -abs(r["observed"] - carousel.global_score)))[:limit]


def render(results: list[dict], features: list[dict], today_model, days: int) -> str:
    carousel = today_model.for_format("carousel")
    changed = [r for r in results if r["actual"] != r["with_learning"]]
    kinds: dict[str, int] = {}
    for r in results:
        for d in r["decisions"]:
            kinds[d["kind"]] = kinds.get(d["kind"], 0) + 1
    lines = [f"# Öğrenme seçimi kuru çalıştırma · son {days} gün", "",
             f"Autopilot çalıştırması (onaylı paketli): {len(results)} · Sırası değişecek olan: {len(changed)}",
             "Karar türleri: " + (", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) or "yok"),
             f"Bugünkü carousel modeli: {carousel.useful_publications} yayın, güven {carousel.confidence:.4f}, "
             f"baseline {carousel.global_score:.2f}. Kanıtlı sayılma eşiği: tahmin güveni ≥ {MIN_PROVEN_CONFIDENCE}.",
             ""]
    if not changed:
        lines += ["Flag açık olsaydı son dönemdeki hiçbir çalıştırmanın paket sırası değişmezdi: hiçbir konu "
                  "kanıtlı eşiği geçmiyor, bu yüzden planlayıcı bugünkü sırayı aynen koruyor.", ""]
    lines += ["## Çalıştırmalar", "", "| Zaman (UTC) | Model yayın / güven | Gerçek sıra | Öğrenmeyle sıra |",
              "| --- | --- | --- | --- |"]
    for r in results:
        same = "aynı" if r["actual"] == r["with_learning"] else " → ".join(r["with_learning"])
        lines.append(f"| {r['started_at'][:16]} | {r['model']['carousel_publications']} / "
                     f"{r['model']['carousel_confidence']:.4f} | {' → '.join(r['actual'])} | {same} |")
    lines += ["", "## Bugün modelin en güçlü özellikleri (en az 2 gözlem)", "",
              "| Özellik | Gözlem | Gözlenen puan | Shrink sonrası | Güven |", "| --- | --- | --- | --- | --- |"]
    for f in features:
        lines.append(f"| {f['key']} | {f['observations']} | {f['observed']:.1f} | {f['score']:.1f} | {f['confidence']:.4f} |")
    if not features:
        lines.append("| (yok) | | | | |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--history", type=Path, required=True, help="posted history JSON (read-only copy)")
    parser.add_argument("--snapshots", type=Path, required=True, help="Insights snapshots JSON (read-only copy)")
    parser.add_argument("--gate-log", type=Path, default=DEFAULT_GATE_LOG)
    parser.add_argument("--curated-dir", type=Path, default=DEFAULT_CURATED)
    parser.add_argument("--db", type=Path, help="library DB (default: the checkout's)")
    parser.add_argument("--coverage-overlay", type=Path, help="library_coverage.json (default: the checkout's)")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--now", help="aware ISO time; default now")
    parser.add_argument("--output", type=Path, required=True, help="Markdown output; JSON is written beside it")
    args = parser.parse_args(argv)
    now = parse_aware_timestamp(args.now) if args.now else datetime.now(timezone.utc)
    history = json.loads(args.history.read_text(encoding="utf-8"))
    payload = json.loads(args.snapshots.read_text(encoding="utf-8"))
    snapshots = payload.get("snapshots", []) if isinstance(payload, dict) else payload

    from scripts.autopilot import COVERAGE_OVERLAY, load_rotation_pool
    from scripts.build_artwork_library import DEFAULT_DB_PATH

    pool_by_id = {str(t.get("topic_id")): t for t in load_rotation_pool(args.coverage_overlay or COVERAGE_OVERLAY)}
    specs_by_topic = {str(s.get("topic_id")): s for s in load_curated_specs(args.curated_dir)}
    runs = _runs(args.gate_log, now - timedelta(days=args.days), now)
    results = replay(history, snapshots, runs, pool_by_id=pool_by_id, specs_by_topic=specs_by_topic,
                     works=library_works(args.db or DEFAULT_DB_PATH))
    today = model_from_archive(history, snapshots, now=now)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(results, strongest_features(today), today, args.days), encoding="utf-8")
    args.output.with_suffix(".json").write_text(json.dumps({"runs": results, "features": strongest_features(today)},
                                                           indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
