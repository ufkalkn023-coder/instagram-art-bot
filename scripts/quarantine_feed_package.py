#!/usr/bin/env python3
"""Quarantine one READY prepared-feed package (operator action), R2 and the local queue.

The package is matched by its Studio package id (``pkg-...``) or its queue id. A
verbatim backup of each manifest is written before any change; the R2 write uses the
manifest ETag (compare-and-swap). The local queue is updated too, so a later
``sync_studio_queue_to_r2.py --apply`` cannot upload the package again.
Dry run unless --apply.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.feed_queue import PreparedFeedQueue  # noqa: E402

REASONS = ("fresh_rights_unconfirmed", "invalid_content")
DEFAULT_BACKUP_DIR = ROOT / "data" / "autopilot" / "state" / "queue_backups"


def _matches(package: dict, wanted: str) -> bool:
    meta = (package.get("content") or {}).get("publication_metadata") or {}
    return wanted in {package.get("id"), meta.get("studio_package_id")}


def quarantine(queue, wanted: str, reason: str, *, apply: bool, backup: Path | None) -> dict:
    """Quarantine ``wanted`` in one queue (local or R2) under its own lock."""
    with queue._lock():
        document = queue._load()
        if backup is not None:
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        hits = [p for p in document["packages"] if _matches(p, wanted)]
        if not hits:
            return {"status": "not_found"}
        package = hits[0]
        if package["state"] != "READY":
            return {"status": "unchanged", "state": package["state"], "queue_id": package["id"]}
        if not apply:
            return {"status": "would_quarantine", "queue_id": package["id"]}
        package.update(state="QUARANTINED", reason=reason)
        queue._write(document)
        return {"status": "quarantined", "queue_id": package["id"], "reason": reason}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, help="Studio package id (pkg-...) or queue id")
    parser.add_argument("--reason", choices=REASONS, default="fresh_rights_unconfirmed")
    parser.add_argument("--queue-dir", type=Path, default=ROOT / "data" / "feed_queue")
    parser.add_argument("--backup-dir", type=Path, default=DEFAULT_BACKUP_DIR)
    parser.add_argument("--no-r2", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    result: dict = {}
    if not args.no_r2:
        from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials
        from src.r2_feed_queue import R2PreparedFeedQueue

        load_keychain_credentials(COLLECTOR_PROFILE)
        with tempfile.TemporaryDirectory() as workdir:
            remote = R2PreparedFeedQueue(Path(workdir))
            result["r2"] = quarantine(remote, args.package, args.reason, apply=args.apply,
                                      backup=args.backup_dir / f"r2-manifest-{stamp}.json")
    if (args.queue_dir / "queue.json").is_file():
        result["local"] = quarantine(PreparedFeedQueue(args.queue_dir), args.package, args.reason, apply=args.apply,
                                     backup=args.backup_dir / f"local-queue-{stamp}.json")
    result["backups"] = str(args.backup_dir)
    print(json.dumps(result, indent=2))
    ok = {"quarantined", "would_quarantine", "unchanged"}
    return 0 if all(v.get("status") in ok for k, v in result.items() if isinstance(v, dict)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
