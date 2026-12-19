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


@pytest.fixture
def recorded(monkeypatch, tmp_path):
    """The production record in a local store: no Keychain, no R2."""
    import scripts.autopilot as autopilot_cli
    from src.autopilot import PRODUCTION_KEY, LocalStateStore

    store = LocalStateStore(tmp_path / "state")
    monkeypatch.setattr(autopilot_cli, "_r2_queue", lambda: None)
    monkeypatch.setattr(autopilot_cli, "R2StateStore", lambda queue: store)
    return lambda: (store.read(PRODUCTION_KEY)[0] or {}).get("runs", [])


def _apply():
    return type("Args", (), {"apply": True})()


def test_busy_autopilot_run_is_not_a_failure(monkeypatch, capsys, recorded):
    import scripts.autopilot as autopilot_cli

    monkeypatch.setattr(autopilot_cli, "AUTOPILOT_LOCK_WAIT_SECONDS", 0)
    monkeypatch.setattr(autopilot_cli, "_cmd_run", lambda args: pytest.fail("ran without the lock"))
    with heavy_job("spec-writer", wait_seconds=0):
        code = autopilot_cli.cmd_run(_apply())
    assert code == 0 and json.loads(capsys.readouterr().out)["action"] == "busy"
    assert [r["action"] for r in recorded()] == ["busy"]


def test_crashed_autopilot_run_leaves_a_record_without_the_message(monkeypatch, recorded):
    import scripts.autopilot as autopilot_cli

    def crash(args):
        raise RuntimeError("secret-bearing request data")
    monkeypatch.setattr(autopilot_cli, "_cmd_run", crash)
    with pytest.raises(RuntimeError):
        autopilot_cli.cmd_run(_apply())
    assert [(r["action"], r["notes"]) for r in recorded()] == [("crashed", ["RuntimeError"])]


def test_a_crash_is_never_hidden_by_a_record_that_cannot_be_written(monkeypatch, capsys):
    import scripts.autopilot as autopilot_cli

    def no_keychain():
        raise SystemExit("Keychain credentials missing")

    def crash(args):
        raise ValueError("the real cause")
    monkeypatch.setattr(autopilot_cli, "_r2_queue", no_keychain)
    monkeypatch.setattr(autopilot_cli, "_cmd_run", crash)
    with pytest.raises(ValueError, match="the real cause"):
        autopilot_cli.cmd_run(_apply())
    assert "unfinished run not recorded: SystemExit" in capsys.readouterr().err


@pytest.mark.parametrize("error", [RuntimeError("secret-bearing request data"), SystemExit("library unavailable")])
def test_crashed_spec_writer_run_leaves_a_record_without_the_message(monkeypatch, tmp_path, error):
    import scripts.autopilot as autopilot_cli
    import scripts.spec_writer as writer_cli
    import src.autopilot as autopilot
    from src.autopilot import SPEC_WRITER_KEY, LocalStateStore

    store = LocalStateStore(tmp_path / "writer-r2")
    monkeypatch.setattr(autopilot_cli, "_r2_queue", lambda: None)
    monkeypatch.setattr(autopilot, "R2StateStore", lambda queue: store)

    def crash(args):
        raise error
    monkeypatch.setattr(writer_cli, "_cmd_run", crash)
    with pytest.raises(type(error)):
        writer_cli.cmd_run(_apply())
    run = store.read(SPEC_WRITER_KEY)[0]["runs"][-1]
    assert (run["state"], run["error"]) == ("crashed", type(error).__name__)
