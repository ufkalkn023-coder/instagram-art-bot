"""Reports with audience numbers go only to the private reports repository (owner 2026-12-23)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any

import pytest
import yaml

from scripts import private_report as pr

ROOT = Path(__file__).resolve().parents[1]
HEADING = "## Artfolio günlük rapor · 2026-12-23"
REPORT_WORKFLOWS = ("feed_daily_report.yml", "feed_weekly_report.yml")


class FakeGitHub:
    def __init__(self, *, private: bool = True, issues: list[dict[str, Any]] | None = None,
                 comments: list[dict[str, Any]] | None = None, error: str | None = None) -> None:
        self.private, self.issues, self.comments, self.error = private, issues or [], comments or [], error
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, path, payload))
        if self.error:
            raise pr.ReportDeliveryError(self.error)
        if path.endswith("/dispatches"):
            return None
        if "/comments" in path:
            return self.comments
        if "/issues" in path:
            return self.issues
        return {"private": self.private}

    @property
    def sent(self) -> list[Any]:
        return [payload for method, _, payload in self.calls if method == "POST"]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv(pr.REPO_ENV, "owner/artfolio-reports")
    monkeypatch.setenv(pr.TOKEN_ENV, "t0ken")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    (tmp_path / "report.md").write_text(f"{HEADING}\n\n- Takipçi: 12345\n", encoding="utf-8")
    return tmp_path


def _send(env: Path, github: FakeGitHub, *extra: str) -> int:
    return pr.main(["send", "--body-file", str(env / "report.md"), *extra], call=github)


def test_a_report_is_sent_as_a_dispatch_and_nothing_of_it_is_printed(env: Path, capsys) -> None:
    github = FakeGitHub()
    assert _send(env, github) == 0
    assert github.sent == [{"event_type": "feed-report",
                            "client_payload": {"body": f"{HEADING}\n\n- Takipçi: 12345\n"}}]
    out = capsys.readouterr()
    assert "12345" not in out.out + out.err and "t0ken" not in out.out + out.err


def test_nothing_is_sent_to_a_public_repository(env: Path) -> None:
    github = FakeGitHub(private=False)
    assert _send(env, github) == 1
    assert github.sent == []


@pytest.mark.parametrize("missing", [pr.REPO_ENV, pr.TOKEN_ENV])
def test_a_missing_token_fails_the_send_but_not_the_check(env: Path, monkeypatch, missing: str) -> None:
    monkeypatch.setenv(missing, "")
    github = FakeGitHub()
    assert _send(env, github) == 1
    # The job that asks also applies the publication brake, so the check never stops it.
    assert pr.main(["posted", "--heading", HEADING, "--github-output"], call=github) == 0
    assert (env / "out").read_text() == "posted=false\n"
    assert github.calls == []


def test_an_unreadable_repository_means_report_anyway(env: Path) -> None:
    assert pr.main(["posted", "--heading", HEADING, "--github-output"], call=FakeGitHub(error="HTTP 401")) == 0
    assert (env / "out").read_text() == "posted=false\n"
    assert _send(env, FakeGitHub(error="HTTP 401")) == 1


@pytest.mark.parametrize("comments, expected", [
    ([{"body": f"{HEADING}\n\n- x"}], "true"),
    ([{"body": f"note\n{HEADING}"}, {"body": None}], "false"),
    ([], "false"),
])
def test_posted_looks_for_the_heading_in_the_report_issue(env: Path, comments, expected: str) -> None:
    github = FakeGitHub(issues=[{"number": 4, "title": "Other"},
                                {"number": 5, "title": "Daily Feed report", "pull_request": {}},
                                {"number": 7, "title": "Daily Feed report"}], comments=comments)
    assert pr.main(["posted", "--heading", HEADING, "--github-output"], call=github) == 0
    assert (env / "out").read_text() == f"posted={expected}\n"
    assert "/issues/7/comments" in github.calls[-1][1]


def test_the_full_weekly_report_is_folded_below_the_summary_when_it_fits(env: Path) -> None:
    (env / "full.md").write_text("# Haftalık Feed raporu\n", encoding="utf-8")
    github = FakeGitHub()
    assert _send(env, github, "--details-file", str(env / "full.md")) == 0
    body = github.sent[0]["client_payload"]["body"]
    assert body.startswith(HEADING) and "<details>" in body and "# Haftalık Feed raporu" in body
    (env / "full.md").write_text("ş" * pr.MAX_PAYLOAD_BYTES, encoding="utf-8")
    github = FakeGitHub()
    assert _send(env, github, "--details-file", str(env / "full.md")) == 0
    body = github.sent[0]["client_payload"]["body"]
    assert "sığmadı" in body and len(json.dumps(body, ensure_ascii=False).encode()) < pr.MAX_PAYLOAD_BYTES


@pytest.mark.parametrize("filename", REPORT_WORKFLOWS)
def test_report_workflows_publish_nothing_in_this_repository(filename: str) -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text())["jobs"]["report"]["steps"]
    for step in steps:
        run = step.get("run", "")
        assert "GITHUB_STEP_SUMMARY" not in run and "gh issue" not in run
        assert "upload-artifact" not in step.get("uses", "")
    send = next(s for s in steps if s.get("id") == "send")
    assert set(send["env"]) == {pr.TOKEN_ENV, pr.REPO_ENV}
    assert send["env"][pr.TOKEN_ENV] == "${{ secrets.ARTFOLIO_REPORTS_TOKEN }}"
    # Only the notice may comment here, and it takes no report file.
    notice = steps[steps.index(send) + 1]
    assert notice["run"].startswith("./scripts/report_not_delivered.sh ") and "report.md" not in notice["run"]


def test_scripts_are_executable_and_parse() -> None:
    script = ROOT / "scripts/report_not_delivered.sh"
    assert script.stat().st_mode & 0o111
    subprocess.run(["bash", "-n", str(script)], check=True)
    posting = yaml.safe_load((ROOT / "ops/reports_repo/post_report.yml").read_text())
    assert posting["on"]["repository_dispatch"]["types"] == [pr.EVENT_TYPE]
    run = posting["jobs"]["post"]["steps"][0]["run"]
    assert f'"{pr.ISSUE_TITLE}"' in run and "client_payload" in run
    subprocess.run(["bash", "-n"], input=run, text=True, check=True)
    # The payload is read from the event file, never pasted into the script.
    assert "${{" not in run
