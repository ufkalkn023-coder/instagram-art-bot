#!/usr/bin/env python3
"""CLI for Artfolio Design Harvest Engine V1 (pilot, scale, status, search, second-brain sync)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.design_harvest.engine import HARVESTER_REGISTRY, DesignHarvestEngine  # noqa: E402


def cmd_harvest(args: argparse.Namespace) -> int:
    engine = DesignHarvestEngine()
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
    custom_limits = {}
    if args.limit and sources:
        for s in sources:
            custom_limits[s] = args.limit
    report = engine.run_sync(
        mode=args.mode,
        sources=sources,
        custom_limits=custom_limits or None,
        resume=not args.no_resume,
    )
    compact = {
        "run_id": report["run_id"],
        "mode": report["mode"],
        "status": report["status"],
        "accepted_total": report["library_stats"]["accepted_records"],
        "total_records": report["library_stats"]["total_records"],
        "by_category_accepted": report["library_stats"]["by_category_accepted"],
        "storage_mb": report["storage"]["total_mb"],
        "sources": {
            k: {
                "connection_status": v["connection_status"],
                "found": v["found_count"],
                "accepted": v["accepted_count"],
                "review_sa": v["review_sa_count"],
                "needs_review": v["needs_review_count"],
                "rejected": v["rejected_count"],
                "duplicates": v["duplicate_count"],
                "downloaded_files": v["downloaded_files_count"],
                "downloaded_mb": round(v["downloaded_bytes"] / (1024 * 1024), 2),
                "elapsed_s": v["elapsed_seconds"],
                "top_rejections": dict(list(v.get("rejection_reasons", {}).items())[:4]),
            }
            for k, v in report["sources"].items()
        },
    }
    print(json.dumps(compact, indent=2, ensure_ascii=False))
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    engine = DesignHarvestEngine()
    print(
        json.dumps(
            {
                "library": engine.db.stats(),
                "storage": engine.storage.snapshot().to_dict(),
                "job": engine.job_status(),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    engine = DesignHarvestEngine()
    res = engine.db.search_assets(
        q=args.q,
        source_platform=args.source,
        design_category=args.category,
        family_id=args.family,
        license_status=args.license_status,
        limit=args.limit,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Artfolio Design Harvest Engine V1 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_h = sub.add_parser("harvest", help="Run pilot or scaled harvest across open design sources")
    p_h.add_argument("--mode", choices=["pilot", "scale"], default="pilot")
    p_h.add_argument("--sources", default="", help=f"Comma-separated subset of: {','.join(HARVESTER_REGISTRY.keys())}")
    p_h.add_argument("--limit", type=int, default=0, help="Override per-source limit when --sources is specified")
    p_h.add_argument("--no-resume", action="store_true", help="Ignore previous resume cursors")
    p_h.set_defaults(func=cmd_harvest)

    p_s = sub.add_parser("status", help="Show Design Library stats, source statuses, and storage usage")
    p_s.set_defaults(func=cmd_status)

    p_q = sub.add_parser("search", help="Search indexed Design Library assets")
    p_q.add_argument("--q", default="")
    p_q.add_argument("--source", default="")
    p_q.add_argument("--category", default="")
    p_q.add_argument("--family", default="")
    p_q.add_argument("--license-status", default="accepted")
    p_q.add_argument("--limit", type=int, default=15)
    p_q.set_defaults(func=cmd_search)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
