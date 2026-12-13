"""Round 4, task 4 (EXP-BOT-087): stored gate results carry a rule-version stamp.

A stored editorial or publish-gate result whose stamp is missing or differs from the current
rules is "stale": Studio shows it and refuses approval until the owner recomputes it with one
click (no model call).
"""

from __future__ import annotations

import json

import pytest

from src import publish_gate as pg
from src.carousel_studio_server import StudioError
from tests._helpers import confirm_manual_copy
from tests.test_studio_judge_flag import TOPIC_ID, _service


def test_rule_version_is_stable_and_follows_rule_file_content(tmp_path, monkeypatch):
    rule = tmp_path / "rule.py"
    rule.write_text("A = 1\n")
    monkeypatch.setattr(pg, "GATE_RULE_FILES", (rule,))
    pg.gate_rule_version.cache_clear()
    first = pg.gate_rule_version()
    assert first == pg.gate_rule_version() and len(first) == 16
    rule.write_text("A = 2\n")
    pg.gate_rule_version.cache_clear()
    assert pg.gate_rule_version() != first
    pg.gate_rule_version.cache_clear()


def test_rule_files_cover_the_gate_modules():
    names = {p.name for p in pg.GATE_RULE_FILES}
    assert {"editorial_quality_gate.py", "publish_gate.py", "caption_fact_check.py",
            "carousel_preflight.py", "curatorial_relevance.py"} <= names


@pytest.mark.parametrize("stored,stale", [
    ({}, []),                                                         # nothing stored yet
    ({"editorial_quality": {"passed": True}}, ["editorial_quality"]),  # old manifest, no stamp
    ({"editorial_quality": {"passed": True, "rule_version": "old"}}, ["editorial_quality"]),
    ({"publish_gate": {"passed": True, "rule_version": "old"}}, ["publish_gate"]),
])
def test_stale_results(stored, stale):
    assert pg.stale_gate_results(stored) == stale


def test_current_stamp_is_fresh_and_stale_blocks_approval():
    fresh = {"editorial_quality": pg.stamp_rule_version({"passed": True})}
    assert pg.stale_gate_results(fresh) == []
    blockers = pg.approval_blockers({"editorial_quality": {"passed": True}})
    assert [b["code"] for b in blockers] == ["stale_gate_result"]


def _draft(tmp_path):
    service, args = _service(tmp_path, "--offline")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    draft = confirm_manual_copy(service, draft)
    path = args.studio_dir / "packages" / draft["id"] / "manifest.json"
    return service, path, draft


def test_new_drafts_store_a_stamped_editorial_result(tmp_path):
    _, path, _ = _draft(tmp_path)
    manifest = json.loads(path.read_text())
    assert manifest["editorial_quality"]["rule_version"] == pg.gate_rule_version()


def test_studio_refuses_a_stale_result_then_one_click_recheck_allows_approval(tmp_path, monkeypatch):
    service, path, draft = _draft(tmp_path)
    manifest = json.loads(path.read_text())
    manifest["editorial_quality"].pop("rule_version")  # a manifest from before the stamp
    path.write_text(json.dumps(manifest))

    view = service.get_package(draft["id"])
    assert view["gate_rule_status"]["stale"] == ["editorial_quality"]
    with pytest.raises(StudioError) as err:
        service.approve_package(draft["id"])
    assert err.value.status == 409 and err.value.payload["approvability"]["status"] == "stale_gate_result"

    import src.gemini_ai as gemini_ai
    monkeypatch.setattr(gemini_ai, "_create_client", lambda *a, **k: pytest.fail("recheck must not call a model"))
    rechecked = service.recheck_package(draft["id"])
    assert rechecked["gate_rule_status"]["stale"] == []
    stored = json.loads(path.read_text())
    assert stored["editorial_quality"]["rule_version"] == pg.gate_rule_version()
    assert stored["publish_gate"]["rule_version"] == pg.gate_rule_version()
    assert stored["status"] == "draft"  # recheck never approves
    assert service.approve_package(draft["id"])["status"] == "approved"
