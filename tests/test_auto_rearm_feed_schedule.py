from pathlib import Path

import yaml

from scripts.auto_rearm_feed_schedule import rearm

SHA = "a" * 40
OLD = "b" * 40


class FakeGitHub:
    def __init__(self, sha=SHA):
        self.sha = sha

    def main_sha(self):
        return self.sha


class FakeManager:
    def __init__(self, status="SHA_MISMATCH", paused=False):
        self.state = status
        self.paused = paused
        self.enabled = []

    def status(self, *, expected_sha):
        return {"status": self.state, "cadence": "daily_once_utc1717",
                "next_attempt_at": "2026-12-11T17:17:00Z"}

    def inspect(self):
        return {"safety_generation": 7, "schedule_control": {"paused": self.paused}}

    def enable_continuous(self, **kwargs):
        self.enabled.append(kwargs)
        self.state = "WAITING_WINDOW"
        return "approval-1"


def test_rearms_only_the_tested_head_of_main_and_keeps_cadence():
    manager = FakeManager()
    result = rearm(manager, FakeGitHub(), tested_sha=SHA, run_ref="run 1")
    assert result["action"] == "rearmed" and result["status"] == "WAITING_WINDOW"
    call = manager.enabled[0]
    assert call["approved_sha"] == call["main_sha"] == SHA
    assert call["expected_generation"] == 7 and call["cadence"] == "daily_once_utc1717"


def test_skips_when_main_moved_on_after_the_tested_commit():
    manager = FakeManager()
    assert rearm(manager, FakeGitHub(OLD), tested_sha=SHA, run_ref="r")["reason"] == "MAIN_MOVED_ON"
    assert manager.enabled == []


def test_never_lifts_an_operator_pause():
    manager = FakeManager(paused=True)
    assert rearm(manager, FakeGitHub(), tested_sha=SHA, run_ref="r")["reason"] == "OPERATOR_PAUSED"
    assert manager.enabled == []


def test_does_nothing_unless_the_commit_pin_is_the_blocker():
    for state in ("ATTEMPT_ACTIVE", "WAITING_WINDOW", "BLOCKED"):
        manager = FakeManager(status=state)
        assert rearm(manager, FakeGitHub(), tested_sha=SHA, run_ref="r")["action"] == "skipped"
        assert manager.enabled == []


def test_workflow_runs_after_green_ci_on_main_and_shares_the_publish_lock():
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "auto_rearm_feed_schedule.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    trigger = workflow[True]["workflow_run"] if True in workflow else workflow["on"]["workflow_run"]
    assert trigger == {"workflows": ["CI"], "types": ["completed"], "branches": ["main"]}
    assert workflow["concurrency"]["group"] == "instagram-bot"
    job = workflow["jobs"]["rearm"]
    assert "conclusion == 'success'" in job["if"] and "event == 'push'" in job["if"]
    text = path.read_text(encoding="utf-8")
    assert "INSTAGRAM" not in text
