"""Round 4, task 7: an old draft is marked "replaced by <new id>", never deleted, never approvable."""

from __future__ import annotations

import json
import shutil

import pytest

from src.carousel_studio_server import StudioError
from src.publish_gate import approval_blockers
from tests._helpers import confirm_manual_copy
from tests.test_studio_judge_flag import TOPIC_ID, _service


def test_superseded_manifest_is_not_approvable():
    blockers = approval_blockers({"superseded_by": {"package_id": "pkg-new"}})
    assert [b["code"] for b in blockers] == ["superseded"]
    assert "pkg-new" in blockers[0]["message"]


@pytest.fixture
def two_drafts(tmp_path):
    service, args = _service(tmp_path, "--offline")
    old = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    # The offline pool holds one carousel; the replacement is a copy under a new id.
    packages = args.studio_dir / "packages"
    shutil.copytree(packages / old["id"], packages / "pkg-0000beef")
    manifest_path = packages / "pkg-0000beef" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest_path.write_text(json.dumps({**manifest, "id": "pkg-0000beef"}))
    return service, args, confirm_manual_copy(service, old), service.get_package("pkg-0000beef")


def test_marking_keeps_the_package_and_blocks_approval(two_drafts):
    service, args, old, new = two_drafts
    marked = service.mark_superseded(old["id"], new["id"])
    assert marked["superseded_by"]["package_id"] == new["id"]
    assert marked["superseded_by"]["label"] == f"yerine yenisi geldi: {new['id']}"
    path = args.studio_dir / "packages" / old["id"] / "manifest.json"
    stored = json.loads(path.read_text())
    assert stored["status"] == "draft" and stored["superseded_by"]["package_id"] == new["id"]
    with pytest.raises(StudioError) as err:
        service.approve_package(old["id"])
    assert err.value.status == 409 and err.value.payload["approvability"]["status"] == "superseded"


@pytest.mark.parametrize("bad", ["self", "missing"])
def test_marking_needs_another_existing_package(two_drafts, bad):
    service, _, old, _ = two_drafts
    target = old["id"] if bad == "self" else "pkg-deadbeef"
    with pytest.raises(StudioError):
        service.mark_superseded(old["id"], target)
