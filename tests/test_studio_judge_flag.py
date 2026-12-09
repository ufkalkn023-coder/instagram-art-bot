"""Studio draft flow + selection judge: a review flag in the package JSON, never a gate."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.studio import build_studio_service, parse_args
from src import selection_judge as sj
from src.publish_gate import evaluate_publish_gate
from tests._helpers import confirm_manual_copy
from tests.test_studio_sqlite_archive import _create_test_archive_db, _make_valid_image, _sample_moon_rows

TOPIC_ID = "motif_moon_and_nocturnes"


class FakeModels:
    def __init__(self, warn: set[str]):
        self.warn = warn
        self.calls: list[str] = []

    def generate_content(self, *, model, contents, config):
        self.calls.append(contents)
        ids = [line.split("canonical_id: ")[1].strip() for line in contents.splitlines() if "| canonical_id: " in line]
        works = [{"canonical_id": c, "verdict": "does_not_fit" if c in self.warn else "fits",
                  "unmet_promise": "main_subject" if c in self.warn else "none", "reason": f"why {c}"} for c in ids]
        return SimpleNamespace(text=json.dumps({"works": works}), model_version=model,
                               usage_metadata=SimpleNamespace(prompt_token_count=900, candidates_token_count=150,
                                                              thoughts_token_count=0))


def _service(tmp_path: Path, *extra: str):
    db_path = _create_test_archive_db(tmp_path / "archive.sqlite3", _sample_moon_rows(9))
    cache_dir = tmp_path / "cache"
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    for idx in range(1, 10):
        _make_valid_image(cache_dir / f"aic_moon_{idx}.jpg", (25 * idx % 255, 60, 110))
    args = parse_args([
        "--studio-dir", str(tmp_path / "studio"), "--pool-dir", str(pool_dir), "--library-db", str(db_path),
        "--cache-dir", str(cache_dir), "--queue-dir", str(tmp_path / "queue"),
        "--history-path", str(tmp_path / "history.json"), "--cover-engine", "legacy", "--no-review-memory", *extra,
    ])
    return build_studio_service(args), args


@pytest.fixture
def fake_judge(monkeypatch, tmp_path):
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE_CACHE", str(tmp_path / "judge_cache.jsonl"))
    holder: dict = {}

    def _install(warn: set[str]) -> FakeModels:
        models = FakeModels(warn)
        holder["models"] = models
        monkeypatch.setattr(sj, "_make_client", lambda: SimpleNamespace(models=models))
        # Cards come from the test archive; the real knowledge DB is never opened in tests.
        monkeypatch.setattr(sj, "open_knowledge_db", lambda path=None: _NoDb())
        return models

    return _install


class _NoRows:
    def fetchone(self):
        return None

    def __iter__(self):
        return iter(())


class _NoDb:
    def execute(self, *args, **kwargs):
        return _NoRows()

    def close(self):
        pass

    row_factory = None


def _ids(draft: dict) -> list[str]:
    return [draft["cover_artwork"]["canonical_id"], *[a["canonical_id"] for a in draft["artworks"]]]


def test_cli_flag_parses_and_offline_never_goes_live():
    assert parse_args([]).selection_judge is None
    assert parse_args(["--selection-judge", "live"]).selection_judge == "live"
    with pytest.raises(SystemExit):
        parse_args(["--selection-judge", "maybe"])


def test_judge_is_off_by_default_and_never_creates_a_client(tmp_path, monkeypatch):
    monkeypatch.setattr(sj, "_make_client", lambda: pytest.fail("judge client must not be created"))
    service, _ = _service(tmp_path, "--offline")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    assert draft["selection_audit"]["judge"] == {
        "enabled": False, "status": "disabled", "needs_human_review": False, "blocks_publish": False}


def test_offline_studio_downgrades_live_judge_to_cache_only(tmp_path, monkeypatch, fake_judge):
    models = fake_judge(set())
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE", "live")
    service, _ = _service(tmp_path, "--offline")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    judge = draft["selection_audit"]["judge"]
    assert judge["mode"] == "cache_only" and models.calls == []
    assert judge["status"] == "not_evaluated" and judge["needs_human_review"] is True


def test_live_judge_flags_warn_works_proposes_backups_and_never_swaps_or_blocks(tmp_path, fake_judge):
    service, args = _service(tmp_path, "--selection-judge", "live")
    # First learn the selection with the judge off, then warn its second work.
    plain, _ = _service(tmp_path / "plain", "--offline")
    baseline = plain.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    warned = _ids(baseline)[1]
    models = fake_judge({warned})

    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    assert _ids(draft) == _ids(baseline)  # the judge never removes or swaps a work
    judge = draft["selection_audit"]["judge"]
    assert judge["enabled"] is True and judge["mode"] == "live" and judge["status"] == "evaluated"
    assert judge["needs_human_review"] is True and judge["blocks_publish"] is False
    assert [w["canonical_id"] for w in judge["works"]] == _ids(draft)
    flags = {w["canonical_id"]: w["flag"] for w in judge["works"]}
    assert flags[warned] == "warn" and sum(f == "ok" for f in flags.values()) == 5
    assert judge["works"][1]["reason"] == f"why {warned}"
    fallbacks = [f["canonical_id"] for f in draft["selection_audit"]["preselected_fallbacks"]]
    assert [b["canonical_id"] for b in judge["backups"]] == [f for f in fallbacks if f not in _ids(draft)]
    assert judge["suggestions"] == [{"replace": warned, "with": judge["backups"][0]["canonical_id"],
                                     "backup_flag": "ok", "reason": "next_fitting_backup"}]
    assert len(models.calls) == 2

    # Stored package JSON carries the same judge section.
    manifest = json.loads((args.studio_dir / "packages" / draft["id"] / "manifest.json").read_text())
    assert manifest["selection_audit"]["judge"]["suggestions"] == judge["suggestions"]

    # The publish gate reports the review flag but does not block on it.
    confirm_manual_copy(service, draft)
    approved = service.approve_package(draft["id"])
    assert approved["status"] == "approved"
    gate = json.loads((args.studio_dir / "packages" / draft["id"] / "manifest.json").read_text())["publish_gate"]
    assert gate["passed"] is True
    assert gate["review_flags"]["needs_human_review"] is True
    assert gate["review_flags"]["reasons"] == ["judge_warn:1"]


def test_judge_failure_never_stops_draft_production(tmp_path, monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("judge exploded")

    monkeypatch.setattr(sj, "review_selection", _boom)
    service, _ = _service(tmp_path, "--offline", "--selection-judge", "cache")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    judge = draft["selection_audit"]["judge"]
    assert judge["status"] == "error" and judge["needs_human_review"] is True
    assert judge["blocks_publish"] is False and judge["review_reasons"] == ["judge_error"]


def test_publish_gate_review_flags_without_judge_section():
    gate = evaluate_publish_gate({})
    assert gate["review_flags"] == {"needs_human_review": False, "reasons": [], "source": None}


@pytest.mark.parametrize("judge", [
    {"enabled": True, "needs_human_review": True, "review_reasons": ["judge_warn:2"], "blocks_publish": True},
    {"enabled": True, "needs_human_review": False, "review_reasons": [], "blocks_publish": False},
])
def test_publish_gate_decision_ignores_the_judge(judge):
    base = evaluate_publish_gate({})
    flagged = evaluate_publish_gate({"selection_audit": {"judge": judge}})
    assert {k: v for k, v in flagged.items() if k != "review_flags"} == {
        k: v for k, v in base.items() if k != "review_flags"}
    assert flagged["review_flags"]["needs_human_review"] is judge["needs_human_review"]
    assert flagged["review_flags"]["source"] == "selection_judge"
