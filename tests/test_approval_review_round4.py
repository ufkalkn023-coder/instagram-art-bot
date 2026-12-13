"""Round 4, task 3: the publish gate and the selection judge decide approvability together.

The gate may still say "passed"; a package whose judge says off-topic (warn) or unsure is
"review required" and can be approved or queued only after the owner records a written reason.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from scripts.studio import build_studio_on_approve
from src.carousel_studio_server import StudioError
from src.publish_gate import approval_blockers, approvability
from tests._helpers import confirm_manual_copy
from tests.test_studio_judge_flag import TOPIC_ID, _NoDb, _service
from src import selection_judge as sj


def _judge(needs_review: bool, reasons=("judge_unsure:1",)) -> dict:
    return {"selection_audit": {"judge": {"enabled": True, "needs_human_review": needs_review,
                                          "review_reasons": list(reasons) if needs_review else []}}}


def test_review_flag_makes_a_passed_package_not_approvable():
    blockers = approval_blockers(_judge(True))
    assert [b["code"] for b in blockers] == ["review_required"]
    assert approval_blockers(_judge(False)) == []


def test_owner_override_with_a_reason_clears_the_review_block():
    manifest = _judge(True)
    manifest["review_override"] = {"reason": "Checked: the parrot scene sits in a palace garden.",
                                   "review_reasons": ["judge_unsure:1"], "at": "2026-12-09T10:00:00Z"}
    assert approval_blockers(manifest) == []


def test_override_for_other_judge_findings_does_not_count():
    manifest = _judge(True, reasons=("judge_warn:1",))
    manifest["review_override"] = {"reason": "Checked earlier findings carefully.", "review_reasons": ["judge_unsure:1"]}
    assert [b["code"] for b in approval_blockers(manifest)] == ["review_required"]


def test_approvability_combines_gate_and_blockers():
    gate = {"passed": True}
    assert approvability(_judge(False), gate)["approvable"] is True
    status = approvability(_judge(True), gate)
    assert status["approvable"] is False and status["status"] == "review_required"
    assert approvability(_judge(False), {"passed": False})["status"] == "blocked"


class UnsureModels:
    def __init__(self, unsure: set[str]):
        self.unsure = unsure

    def generate_content(self, *, model, contents, config):
        ids = [line.split("canonical_id: ")[1].strip() for line in contents.splitlines() if "| canonical_id: " in line]
        works = [{"canonical_id": c, "verdict": "unsure" if c in self.unsure else "fits",
                  "unmet_promise": "none", "reason": f"why {c}"} for c in ids]
        return SimpleNamespace(text=json.dumps({"works": works}), model_version=model,
                               usage_metadata=SimpleNamespace(prompt_token_count=900, candidates_token_count=150,
                                                              thoughts_token_count=0))


@pytest.fixture
def unsure_studio(tmp_path, monkeypatch):
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE_CACHE", str(tmp_path / "judge_cache.jsonl"))
    monkeypatch.setattr(sj, "open_knowledge_db", lambda path=None: _NoDb())
    plain, _ = _service(tmp_path / "plain", "--offline")
    baseline = plain.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    unsure = baseline["cover_artwork"]["canonical_id"]
    monkeypatch.setattr(sj, "_make_client", lambda: SimpleNamespace(models=UnsureModels({unsure})))
    service, args = _service(tmp_path, "--selection-judge", "live")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    return service, args, confirm_manual_copy(service, draft)


def test_studio_refuses_approval_while_review_is_required(unsure_studio):
    service, args, draft = unsure_studio
    assert draft["selection_audit"]["judge"]["needs_human_review"] is True
    with pytest.raises(StudioError) as err:
        service.approve_package(draft["id"])
    assert err.value.status == 409 and err.value.payload["approvability"]["status"] == "review_required"
    manifest = json.loads((args.studio_dir / "packages" / draft["id"] / "manifest.json").read_text())
    assert manifest["status"] == "draft"
    assert manifest["publish_gate"]["passed"] is True  # the gate itself still passes


def test_override_needs_a_real_reason_then_approval_works(unsure_studio):
    service, _, draft = unsure_studio
    with pytest.raises(StudioError) as err:
        service.override_review(draft["id"], {"reason": "ok"})
    assert err.value.status == 400
    service.override_review(draft["id"], {"reason": "Looked at the cover: the moon is the main subject."})
    assert service.approve_package(draft["id"])["status"] == "approved"


def test_queue_refuses_a_package_with_an_open_review(tmp_path):
    on_approve = build_studio_on_approve(tmp_path / "queue")
    manifest = {"id": "pkg-x", "publish_gate": {"passed": True}, **_judge(True)}
    with pytest.raises(StudioError) as err:
        on_approve(manifest, tmp_path)
    assert "review" in err.value.message.lower()
