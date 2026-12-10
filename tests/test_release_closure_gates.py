"""Artfolio 1.0 closure decisions (owner, 2026-12-07) locked as regression tests."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from src import model_usage
from src.carousel_studio_server import CarouselStudioService, StudioError
from src.editorial_quality_gate import caption_independent_blockers
from src.publish_gate import evaluate_publish_gate
from tests._helpers import MODEL_COPY_AUDIT
from tests.test_carousel_studio_server import (
    _approvable_period_topic,
    _make_sample_artworks,
    _make_stub_generator,
)

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def _workflow(name: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    # PyYAML reads the bare key `on` as boolean True; the repo quotes it, but accept both.
    data["on"] = data.get("on", data.get(True))
    return data


# ---------------------------------------------------------------- 1-4 workflows
def test_auto_generate_carousel_has_no_automatic_trigger_but_file_is_kept():
    wf = _workflow("auto_generate_carousel.yml")
    assert set(wf["on"]) == {"workflow_dispatch"}


def test_reels_workflow_is_closed_but_kept():
    wf = _workflow("instagram_reels.yml")
    assert set(wf["on"]) == {"workflow_dispatch"}
    assert (Path(__file__).resolve().parents[1] / "scripts" / "produce_reel.py").is_file()


@pytest.mark.parametrize("name", ["instagram_insights.yml", "feed_weekly_report.yml"])
def test_insights_and_weekly_report_workflows_are_preserved(name):
    wf = _workflow(name)
    assert "schedule" in wf["on"]


# ---------------------------------------------------------------- 6 publish gate
def _manifest(*, preflight=True, editorial=True, model_used=True, manual=False, research=True):
    manifest = {
        "preflight": {"passed": preflight},
        "editorial_quality": {"passed": editorial},
        "selection_audit": {
            "model": {"requested": True, "used": model_used},
            "research": {"sufficient": research},
        },
        "cover_design": {"cover_id": "c1"},
    }
    if manual:
        manifest["manual_copy"] = {"edited_at": "2026-12-07T00:00:00Z", "fields": ["caption"], "revalidated": False}
    return manifest


@pytest.mark.parametrize(
    ("kwargs", "blocked"),
    [
        ({"preflight": False}, "technical_failed"),
        ({"editorial": False}, "editorial_blocked"),
        ({"model_used": False}, "awaiting_model"),
        # A template caption stays blocked even when the label would say needs_research.
        ({"model_used": False, "research": False}, "awaiting_model"),
    ],
)
def test_publish_gate_blocks_the_three_owner_statuses(kwargs, blocked):
    gate = evaluate_publish_gate(_manifest(**kwargs))
    assert gate["passed"] is False
    assert blocked in gate["blocking_statuses"]


def test_publish_gate_ignores_a_stale_ready_label():
    manifest = _manifest(editorial=False)
    manifest["production"] = {"editorial_status": "ready_for_review"}
    gate = evaluate_publish_gate(manifest)
    assert gate["passed"] is False
    assert gate["stored_editorial_status"] == "ready_for_review"


def test_manual_copy_passes_only_with_fresh_validation():
    assert evaluate_publish_gate(_manifest(model_used=False, manual=True))["passed"] is True
    assert evaluate_publish_gate(_manifest(model_used=False, manual=True, editorial=False))["passed"] is False


def test_on_approve_refuses_a_manifest_without_a_passed_gate(tmp_path):
    from scripts.studio import build_studio_on_approve

    on_approve = build_studio_on_approve(tmp_path / "queue")
    with pytest.raises(StudioError):
        on_approve({"id": "x", "slides": []}, tmp_path)
    with pytest.raises(StudioError):
        on_approve({"id": "x", "slides": [], "publish_gate": {"passed": False}}, tmp_path)


def test_template_package_is_blocked_and_never_calls_on_approve(tmp_path):
    generator, _ = _make_stub_generator(tmp_path / "src")
    queued: list[str] = []

    def template_generator(use_gemini=False, theme_title="", exclude_ids=None):
        draft = generator(use_gemini=use_gemini, theme_title=theme_title, exclude_ids=exclude_ids)
        draft["selection_audit"] = {"model": {"requested": False, "used": False}, "research": {"sufficient": True}}
        return draft

    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=template_generator,
        on_approve=lambda manifest, _dir: queued.append(manifest["id"]),
    )
    draft = service.generate_drafts()[0]
    with pytest.raises(StudioError) as blocked:
        service.approve_package(draft["id"])
    assert blocked.value.status == 422
    assert blocked.value.payload["publish_gate"]["blocking_statuses"] == ["awaiting_model"]
    assert queued == []


def test_manual_copy_edit_resets_readiness_until_approval_revalidates(tmp_path):
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    draft = service.generate_drafts()[0]
    edited = service.regenerate_package(
        draft["id"], {"mode": "edit_copy", "revision": draft["revision"], "caption": draft["caption"]}
    )
    assert edited["manual_copy"]["revalidated"] is False
    approved = service.approve_package(draft["id"])
    assert approved["status"] == "approved"
    stored = json.loads((tmp_path / "studio" / "packages" / draft["id"] / "manifest.json").read_text())
    assert stored["manual_copy"]["revalidated"] is True


# ---------------------------------------------------------------- 7-8 model budget
def test_default_monthly_cap_is_five_usd_and_cannot_be_raised_by_env(monkeypatch):
    assert model_usage.DEFAULT_MONTHLY_COST_CAP_USD == 5.0
    monkeypatch.setenv("ARTFOLIO_MODEL_MONTHLY_CAP_USD", "50")
    assert model_usage.default_monthly_cap_usd() == 5.0
    monkeypatch.setenv("ARTFOLIO_MODEL_MONTHLY_CAP_USD", "1.5")
    assert model_usage.default_monthly_cap_usd() == 1.5


def _exhaust_month(ledger: Path) -> None:
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"at": now, "outcome": "ok", "estimated_cost_usd": 5.0}) + "\n", encoding="utf-8")


def test_call_outside_any_guard_is_ledgered_and_capped(monkeypatch, tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    monkeypatch.setenv("ARTFOLIO_MODEL_USAGE_LEDGER", str(ledger))
    assert model_usage.active_guard() is None

    with model_usage.guarded_call("caption", "gemini-3.5-flash-lite") as call:
        assert call["skip"] is None
        call["outcome"] = "ok"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    assert rows[-1]["purpose"] == "caption" and rows[-1]["outcome"] == "ok"

    _exhaust_month(ledger)
    with model_usage.guarded_call("caption", "gemini-3.5-flash-lite") as call:
        assert call["skip"] == "model_cost_cap"


def test_studio_actions_run_under_a_shared_budget_guard(tmp_path):
    seen: list[object] = []
    generator, _ = _make_stub_generator(tmp_path / "src")

    def spying_generator(use_gemini=False, theme_title="", exclude_ids=None):
        seen.append(model_usage.active_guard())
        return generator(use_gemini=use_gemini, theme_title=theme_title, exclude_ids=exclude_ids)

    service = CarouselStudioService(tmp_path / "studio", draft_generator=spying_generator)
    service.generate_drafts(count=2, use_gemini=False)
    assert len(seen) == 2 and all(isinstance(g, model_usage.ModelCallGuard) for g in seen)
    assert seen[0] is seen[1]  # one guard per Studio action
    assert seen[0].budget.ledger_path == model_usage.default_ledger_path()
    assert seen[0].budget.monthly_cost_cap_usd == 5.0
    assert model_usage.active_guard() is None


def test_studio_reuses_an_outer_autonomous_guard(tmp_path):
    seen: list[object] = []
    generator, _ = _make_stub_generator(tmp_path / "src")

    def spying_generator(use_gemini=False, theme_title="", exclude_ids=None):
        seen.append(model_usage.active_guard())
        return generator(use_gemini=use_gemini, theme_title=theme_title, exclude_ids=exclude_ids)

    service = CarouselStudioService(tmp_path / "studio", draft_generator=spying_generator)
    outer = model_usage.ModelCallGuard(model_usage.ModelBudget(ledger_path=tmp_path / "run.jsonl"))
    with model_usage.use_guard(outer):
        service.generate_drafts()
    assert seen == [outer]


def test_cover_alignment_button_is_refused_when_budget_is_spent(monkeypatch, tmp_path):
    from src import cover_headline_editor
    from src.cover_headline_editor import CoverAlignmentError, review_cover_alignment

    ledger = tmp_path / "ledger.jsonl"
    monkeypatch.setenv("ARTFOLIO_MODEL_USAGE_LEDGER", str(ledger))
    _exhaust_month(ledger)

    class NoCallClient:
        class models:  # noqa: N801 - mimics the SDK attribute
            @staticmethod
            def generate_content(**_kwargs):
                raise AssertionError("model must not be called over budget")

    monkeypatch.setattr(cover_headline_editor, "_encode_preview_jpeg", lambda _p: b"jpeg")
    artworks = _make_sample_artworks(tmp_path / "src", count=3)
    paths = [Path(a["image_path"]) for a in artworks] + [Path(artworks[0]["image_path"])]
    with pytest.raises(CoverAlignmentError, match="bütçe"):
        review_cover_alignment(
            "Quiet Light", _approvable_period_topic(), artworks, paths, client=NoCallClient()
        )


# ---------------------------------------------------------------- 9 pre-model check
def test_caption_independent_blockers_catch_off_topic_works_before_any_model_call(tmp_path):
    artworks = _make_sample_artworks(tmp_path / "src", count=4)
    assert caption_independent_blockers(_approvable_period_topic(), artworks) == []

    off_topic = copy.deepcopy(artworks)
    for art in off_topic:
        art["date"] = "1702"
        art["year"] = 1702
    assert "artwork_topic_relevance" in caption_independent_blockers(_approvable_period_topic(), off_topic)


def test_model_copy_audit_helper_is_a_model_copy():
    assert evaluate_publish_gate({**_manifest(), "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT)})["passed"]
