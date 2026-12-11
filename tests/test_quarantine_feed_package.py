"""Operator quarantine of one READY package: backup first, only that package changes."""
import json
import shutil
from pathlib import Path

import pytest

from scripts.quarantine_feed_package import quarantine
from src.feed_queue import PreparedFeedQueue

SNAPSHOT = sorted(Path("data/autopilot/state/queue_backups").glob("local-queue-*.json"))


@pytest.mark.skipif(not SNAPSHOT, reason="needs a local queue snapshot (production Mac)")
def test_quarantine_changes_only_the_named_ready_package(tmp_path):
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir()
    shutil.copy(SNAPSHOT[0], queue_dir / "queue.json")
    before = json.loads((queue_dir / "queue.json").read_text())
    target = next(p for p in before["packages"] if p["state"] == "READY")
    sid = target["content"]["publication_metadata"]["studio_package_id"]
    queue = PreparedFeedQueue(queue_dir)
    assert quarantine(queue, sid, "fresh_rights_unconfirmed", apply=False, backup=None)["status"] == "would_quarantine"
    backup = tmp_path / "backup.json"
    result = quarantine(queue, sid, "fresh_rights_unconfirmed", apply=True, backup=backup)
    assert result == {"status": "quarantined", "queue_id": target["id"], "reason": "fresh_rights_unconfirmed"}
    assert json.loads(backup.read_text())["packages"] == before["packages"]
    after = {p["id"]: p for p in PreparedFeedQueue(queue_dir)._load()["packages"]}
    for package in before["packages"]:
        expected = (("QUARANTINED", "fresh_rights_unconfirmed") if package["id"] == target["id"]
                    else (package["state"], package.get("reason")))
        assert (after[package["id"]]["state"], after[package["id"]].get("reason")) == expected
    assert quarantine(queue, sid, "fresh_rights_unconfirmed", apply=True, backup=None)["status"] == "unchanged"
    assert quarantine(queue, "pkg-none", "fresh_rights_unconfirmed", apply=True, backup=None)["status"] == "not_found"
