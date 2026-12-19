"""One whole nightly run with a scripted Claude: which topics wait thirty days (audit O1, 2026-12-19)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import scripts.spec_writer as cli
import src.autopilot as autopilot
from src.spec_writer import WRITER_BATCH

TOPICS = ["t_good", "t_rejected", "t_floor", "t_gate", "t_unjudged", "t_gave_up", "t_seventh", "t_next_batch"]
DRAFTS = {"good-01": "t_good", "rejected-01": "t_rejected", "floor-01": "t_floor", "gate-01": "t_gate",
          "unjudged-01": "t_unjudged"}


@pytest.fixture
def night(monkeypatch, tmp_path):
    """``night(writer_states, verdicts, review_state)`` runs the real job; nothing leaves tmp_path."""
    store = autopilot.LocalStateStore(tmp_path / "r2")
    queue = SimpleNamespace(stock_status=lambda **_: {"stock_days": 0, "posts_per_day": 4})
    monkeypatch.setattr("scripts.autopilot._r2_queue", lambda: queue)
    monkeypatch.setattr(autopilot, "R2StateStore", lambda _: store)
    monkeypatch.setattr(cli, "prepare_briefs", lambda *a, **k: ([{"topic_id": t} for t in TOPICS], None))
    monkeypatch.setattr(cli, "stage_reference", lambda *a: None)
    monkeypatch.setattr(cli, "_pool", lambda *a: [])
    monkeypatch.setattr(cli, "_library", lambda db: (None, {}))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), ""))
    monkeypatch.setattr(cli, "_studio_used", lambda paths: set())
    monkeypatch.setattr(cli, "check_spec", lambda spec, **_: ["caption"] if spec["key"] == "floor-01" else [])
    network = {"error": None}

    def build(spec):
        if spec["key"] == "gate-01":
            if network["error"]:
                raise network["error"]
            return ["image"]
        return []
    monkeypatch.setattr(cli, "studio_gate_builder", lambda *a, **k: build)

    def run(writer_states, verdicts, review_state="ok"):
        states = list(writer_states)

        def claude(prompt, *, allowed, cwd):
            if states:  # a writer batch; only the first one writes
                if len(states) == len(writer_states):
                    for key, topic in DRAFTS.items():
                        (cwd / "drafts" / f"{key}.json").write_text(json.dumps({"key": key, "topic_id": topic}))
                return {"state": states.pop(0)}
            for key, verdict in verdicts.items():
                (cwd / "verdicts" / f"{key}.json").write_text(json.dumps({"verdict": verdict}))
            return {"state": review_state}

        monkeypatch.setattr(cli, "run_claude", claude)
        code = cli._cmd_run(SimpleNamespace(data_root=tmp_path, apply=True, count=None, pool=None, overlay=None))
        skips = tmp_path / "data" / "autopilot" / "state" / "spec_writer_skips.json"
        record = store.read(autopilot.SPEC_WRITER_KEY)[0]["runs"][-1]
        return code, record, set(json.loads(skips.read_text())) if skips.is_file() else set()

    (tmp_path / "data" / "autopilot" / "state").mkdir(parents=True)
    run.network = network
    assert WRITER_BATCH == 7  # so the eighth topic is a second batch
    return run


def test_a_full_night_bans_only_what_was_turned_down(night):
    code, record, skips = night(["ok", "ok"], {"good-01": "promote", "rejected-01": "reject"})
    assert code == 0 and record["promoted"] == ["good-01"] and record["no_verdict"] == ["unjudged-01"]
    assert skips == set(TOPICS) - {"t_good", "t_unjudged"}


def test_a_usage_limit_bans_nothing_it_did_not_judge(night):
    """2026-12-18: the limit came before the review and all 17 topics were banned."""
    _, record, skips = night(["usage_limit"], {})
    assert record["state"] == "usage_limit" and skips == {"t_floor", "t_gate"}


def test_a_review_that_stops_halfway_keeps_the_rest_for_the_next_night(night):
    _, record, skips = night(["ok", "claude_error"], {"good-01": "promote"}, review_state="timeout")
    assert record["state"] != "ok" and "t_good" not in skips
    assert skips == {"t_floor", "t_gate", "t_gave_up", "t_seventh"}


@pytest.mark.parametrize("error,banned", [(ConnectionError("reset"), False), (ValueError("bad spec"), True)])
def test_a_network_error_in_the_gate_build_decides_nothing(night, error, banned):
    night.network["error"] = error
    _, record, skips = night(["ok", "ok"], {})
    assert ("t_gate" in skips) is banned
    assert "gate-01.json" in [r["file"] for r in record["gate_rejected"]]
