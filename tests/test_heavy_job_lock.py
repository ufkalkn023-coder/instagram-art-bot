"""One heavy job at a time on the production Mac (owner decision 2026-12-18)."""
import json

import pytest

from src.heavy_job_lock import HeavyJobBusy, heavy_job, lock_path


def test_second_job_waits_then_gives_up_while_the_first_holds_the_lock(tmp_path):
    path = tmp_path / "lock"
    waited, lines = [], []
    ticks = iter(range(0, 1000, 10))
    with heavy_job("spec-writer", wait_seconds=60, path=path):
        assert json.loads(path.read_text())["job"] == "spec-writer"
        with pytest.raises(HeavyJobBusy, match="spec-writer"):
            with heavy_job("autopilot", wait_seconds=25, poll_seconds=10, path=path, log=lines.append,
                           sleep=waited.append, clock=lambda: next(ticks)):
                pass
    assert waited == [10, 10] and len(lines) == 1 and "waiting for spec-writer" in lines[0]
    with heavy_job("autopilot", wait_seconds=0, path=path):  # released: the next job gets it at once
        assert json.loads(path.read_text())["job"] == "autopilot"


def test_lock_is_released_when_the_job_raises(tmp_path):
    path = tmp_path / "lock"
    with pytest.raises(ValueError):
        with heavy_job("autopilot", wait_seconds=0, path=path):
            raise ValueError("boom")
    with heavy_job("spec-writer", wait_seconds=0, path=path):
        pass


def test_env_points_the_lock_elsewhere_or_turns_it_off(monkeypatch, tmp_path):
    monkeypatch.setenv("ARTFOLIO_HEAVY_JOB_LOCK", str(tmp_path / "x.lock"))
    assert lock_path() == tmp_path / "x.lock"
    monkeypatch.setenv("ARTFOLIO_HEAVY_JOB_LOCK", "off")
    assert lock_path() is None
    with heavy_job("autopilot", wait_seconds=0) as held:
        assert held is None


def test_busy_autopilot_run_is_not_a_failure(monkeypatch, tmp_path, capsys):
    import scripts.autopilot as autopilot_cli

    monkeypatch.setattr(autopilot_cli, "AUTOPILOT_LOCK_WAIT_SECONDS", 0)
    monkeypatch.setattr(autopilot_cli, "_cmd_run", lambda args: pytest.fail("ran without the lock"))
    with heavy_job("spec-writer", wait_seconds=0):
        code = autopilot_cli.cmd_run(type("Args", (), {"apply": True})())
    assert code == 0 and json.loads(capsys.readouterr().out)["action"] == "busy"
