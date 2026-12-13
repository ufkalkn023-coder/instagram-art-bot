#!/usr/bin/env python3
"""Recompute preflight, editorial gate and publish gate for Studio packages (no UI).

Same as Studio's "recheck" button, for every package (or --status): no model call, no
copy change, no approval change. Stale results after a rule change (``gate_rule_version``)
become current. Prints a before/after summary; --json writes the per-package detail.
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


def _verdict(manifest: dict) -> str:
    gate = manifest.get("publish_gate") or {}
    if gate.get("passed"):
        return "passed"
    return ",".join(gate.get("blocking_statuses") or []) or ("not_checked" if not gate else "failed")


def main(argv: list[str] | None = None) -> int:
    import scripts.studio as studio_cli

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", nargs="+", default=["draft", "approved"],
                        help="Package statuses to recheck (default: draft approved)")
    parser.add_argument("--studio-dir", type=Path, default=None)
    parser.add_argument("--json", type=Path, help="Write per-package results here")
    args = parser.parse_args(argv)
    cli = ["--offline", "--no-review-memory"] + (["--studio-dir", str(args.studio_dir)] if args.studio_dir else [])
    service = studio_cli.build_studio_service(studio_cli.parse_args(cli))
    rows = []
    for package in service.list_packages():
        if package.get("status") not in args.status:
            continue
        before = _verdict(service.load_manifest(package["id"]))
        try:
            service.recheck_package(package["id"])
            after = _verdict(service.load_manifest(package["id"]))
        except Exception as error:  # report and continue: one broken package never hides the rest
            after = f"error:{type(error).__name__}"
        rows.append({"id": package["id"], "status": package.get("status"), "before": before, "after": after})
    summary = {
        "rechecked": len(rows),
        "after": dict(Counter(f"{r['status']}:{r['after']}" for r in rows)),
        "changed": [r for r in rows if r["before"] != r["after"]],
    }
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return 1 if any(r["after"].startswith("error:") for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
