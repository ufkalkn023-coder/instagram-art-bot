"""Copy Studio-approved packages from the local PreparedFeedQueue into the private R2 queue.

Default is read-only: prints what R2 holds and what would be copied. --apply writes.
Credentials come from the macOS Keychain (collector profile), as the other local tools do.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.feed_queue import PreparedFeedQueue  # noqa: E402
from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials  # noqa: E402


def _studio_id(item: dict) -> str | None:
    return (item.get("content", {}).get("publication_metadata") or {}).get("studio_package_id")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue-dir", type=Path, default=ROOT / "data" / "feed_queue")
    parser.add_argument("--apply", action="store_true", help="Upload missing READY packages to R2")
    args = parser.parse_args()

    present = load_keychain_credentials(COLLECTOR_PROFILE)
    missing = [name for name, ok in present.items() if not ok]
    if missing:
        print("Keychain credentials missing:", ", ".join(missing))
        return 2

    from src.r2_feed_queue import R2PreparedFeedQueue

    local = PreparedFeedQueue(args.queue_dir)
    local_ready = sorted(
        (p for p in local._load().get("packages", []) if p.get("state") == "READY"),
        key=lambda p: p.get("created_at") or "",
    )
    with tempfile.TemporaryDirectory() as workdir:
        remote = R2PreparedFeedQueue(Path(workdir))
        remote_items = remote._load().get("packages", [])
        print(f"R2 queue now holds {len(remote_items)} package(s):")
        for item in remote_items:
            print(f"  {item.get('id')}  state={item.get('state')}  studio={_studio_id(item)}  expires={item.get('expires_at')}")
        remote_ids = {item.get("id") for item in remote_items}
        todo = [p for p in local_ready if p["id"] not in remote_ids]
        print(f"\nLocal READY packages not yet in R2: {len(todo)}")
        for p in todo:
            print(f"  {p['id']}  studio={_studio_id(p)}  expires={p.get('expires_at')}")
        if not args.apply:
            print("\nRead-only run. Re-run with --apply to upload.")
            return 0
        for p in todo:
            remote.enqueue_package(local, p["id"])
            print(f"uploaded {p['id']} ({_studio_id(p)})")
        print(json.dumps(remote.stock_status(), indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
