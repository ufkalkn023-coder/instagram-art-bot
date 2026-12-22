#!/usr/bin/env python3
"""Send the owner's Feed reports to the private reports repository (owner decision 2026-12-23).

This repository is public, so issue comments, job summaries, artifacts and logs are too. The
daily and weekly reports carry audience numbers; they go to ``<owner>/artfolio-reports`` as a
``repository_dispatch``, and the workflow there (``ops/reports_repo/post_report.yml``) writes the
comment. The comment must come from that workflow and not from this script: GitHub does not email
people about comments made with their own token.

Standard library only, so a run that has nothing to do can stop before it installs anything.

    python3 scripts/private_report.py posted --heading "## Artfolio günlük rapor · 2026-12-23" --github-output
    python3 scripts/private_report.py send --body-file report.md [--details-file full.md]

Needs ``ARTFOLIO_REPORTS_TOKEN``: a fine-grained token for the reports repository only, with
Contents read/write (the dispatch) and Issues read (the "already posted" check).
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = "https://api.github.com"
ISSUE_TITLE = "Daily Feed report"
EVENT_TYPE = "feed-report"
# GitHub rejects a client_payload of 64 KB or more.
MAX_PAYLOAD_BYTES = 60_000
TOKEN_ENV = "ARTFOLIO_REPORTS_TOKEN"
REPO_ENV = "ARTFOLIO_REPORTS_REPO"

Call = Callable[[str, str, "dict[str, Any] | None"], Any]


class ReportDeliveryError(RuntimeError):
    """The report did not reach the private repository. The text never holds report content."""


def github_call(token: str) -> Call:
    def call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        request = Request(f"{API}/{path}", data=data, method=method, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "artfolio-feed-report",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https host
                body = response.read()
        except HTTPError as error:
            raise ReportDeliveryError(f"GitHub answered HTTP {error.code} to {method} {path.split('?')[0]}") from None
        except (URLError, TimeoutError) as error:
            raise ReportDeliveryError(f"GitHub not reachable ({type(error).__name__})") from None
        return json.loads(body) if body else None

    return call


def require_private(call: Call, repo: str) -> None:
    if (call("GET", f"repos/{repo}", None) or {}).get("private") is not True:
        raise ReportDeliveryError("the reports repository is not private; nothing was sent")


def already_posted(call: Call, repo: str, heading: str, *, today: str) -> bool:
    """True when a comment of ``today`` (UTC) starts with ``heading``."""
    issues = call("GET", f"repos/{repo}/issues?state=open&per_page=100", None) or []
    number = next((i["number"] for i in issues if i.get("title") == ISSUE_TITLE and "pull_request" not in i), None)
    if number is None:
        return False
    comments = call("GET", f"repos/{repo}/issues/{number}/comments?since={today}T00:00:00Z&per_page=100", None) or []
    return any(str(c.get("body") or "").startswith(heading) for c in comments)


def compose(body: str, details: str | None = None) -> str:
    """The comment text. A full report that does not fit is left out, and the comment says so."""
    body = body.strip() + "\n"
    if not details:
        return body
    full = f"{body}\n<details><summary>Tam rapor</summary>\n\n{details.strip()}\n\n</details>\n"
    if len(json.dumps(full, ensure_ascii=False).encode()) <= MAX_PAYLOAD_BYTES:
        return full
    return f"{body}\nTam rapor yoruma sığmadı.\n"


def send(call: Call, repo: str, text: str) -> None:
    if len(json.dumps(text, ensure_ascii=False).encode()) > MAX_PAYLOAD_BYTES:
        raise ReportDeliveryError("the report is larger than GitHub accepts")
    require_private(call, repo)
    call("POST", f"repos/{repo}/dispatches", {"event_type": EVENT_TYPE, "client_payload": {"body": text}})


def _target(call: Call | None) -> tuple[str, Call]:
    repo, token = os.environ.get(REPO_ENV, "").strip(), os.environ.get(TOKEN_ENV, "").strip()
    if not repo or not token:
        raise ReportDeliveryError(f"{REPO_ENV} or {TOKEN_ENV} is not set")
    return repo, call or github_call(token)


def main(argv: list[str] | None = None, *, call: Call | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    posted = commands.add_parser("posted", help="Is there already a comment of today with this heading?")
    posted.add_argument("--heading", required=True)
    posted.add_argument("--github-output", action="store_true")
    sending = commands.add_parser("send", help="Send one report")
    sending.add_argument("--body-file", type=Path, required=True)
    sending.add_argument("--details-file", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "send":
            repo, call = _target(call)
            details = args.details_file.read_text(encoding="utf-8") if args.details_file else None
            send(call, repo, compose(args.body_file.read_text(encoding="utf-8"), details))
            print("Report sent to the private reports repository")
            return 0
    except ReportDeliveryError as error:
        print(f"::error::Report not delivered: {error}", file=sys.stderr)
        return 1
    try:
        repo, call = _target(call)
        found = already_posted(call, repo, args.heading, today=datetime.now(timezone.utc).date().isoformat())
    except ReportDeliveryError as error:
        # Never stop here: the same job applies the publication brake, which counts one report per day.
        print(f"::warning::Could not check for today's report: {error}")
        found = False
    print(f"Already posted today: {str(found).lower()}")
    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"posted={str(found).lower()}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
