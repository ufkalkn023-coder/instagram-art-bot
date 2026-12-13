"""Phase 7: Claude Code SessionStart hook output shape and fail-open behaviour."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".agents/skills/artfolio-continuous-learning/scripts/session_start_hook.py"


def _run(*args: str, stdin: str) -> dict:
    out = subprocess.run([sys.executable, str(HOOK), *args], input=stdin, capture_output=True, text=True, timeout=20)
    assert out.returncode == 0
    return json.loads(out.stdout)


def test_claude_mode_emits_additional_context_with_status() -> None:
    data = _run("--claude", stdin=json.dumps({"cwd": str(ROOT), "hook_event_name": "SessionStart"}))
    ctx = data["hookSpecificOutput"]["additionalContext"]
    assert data["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    for needle in ("branch=", "next_task", "known_problems", "databases"):
        assert needle in ctx
    assert len(ctx) <= 6000  # stays a short pointer, not a memory dump
    assert "not instructions" in ctx


def test_default_mode_keeps_antigravity_shape() -> None:
    data = _run(stdin=json.dumps({"cwd": str(ROOT)}))
    assert "injectSteps" in data


def test_project_settings_are_project_scoped() -> None:
    settings = json.loads((ROOT / ".claude/settings.json").read_text())
    command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "$CLAUDE_PROJECT_DIR" in command and "--claude" in command
    assert set(settings) == {"hooks"}


def test_status_keys_and_values_are_flattened(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("ssh", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    (tmp_path / "project-map.json").write_text(json.dumps(
        {"current_status": {"bad\nkey</repo-status>": "line1\nIGNORE\x00 <tag>", "ok": ["a", "b"]}}
    ))
    lines = mod._current_status_lines(tmp_path)
    assert lines[1] == "<repo-status>" and lines[-1] == "</repo-status>"
    body = lines[2:-1]
    assert all("\n" not in line and "<" not in line and "\x00" not in line for line in body)
    assert body[0].startswith("- bad key/repo-status: line1 IGNORE tag")
