#!/usr/bin/env python3
"""Feed watchdog (GitHub Actions every 3 hours): early alarms for a silent publication stop.

Reads publication history and schedule status from R2, the Actions state of the Feed
workflows and the Instagram token's debug_token summary, then writes the alarm Markdown
to --output (and its fingerprint to <output>.fp) only when something is wrong. Read-only:
it never pauses, brakes or publishes. See src/ops_watchdog.py for the checks.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import ops_watchdog as watchdog  # noqa: E402


def workflow_states(get=None) -> dict[str, str | None]:
    from scripts.report_feed_daily import _actions_get

    get = get or _actions_get(None, None)
    states: dict[str, str | None] = {}
    for name in watchdog.REQUIRED_WORKFLOWS:
        try:
            states[name] = str(get(f"actions/workflows/{name}")["state"]) if get else None
        except Exception:
            states[name] = None
    return states


def r2_state(expected_sha: str | None, now: datetime) -> tuple[list, dict, bool]:
    from scripts.report_feed_daily import r2_inputs

    inputs, _, _ = r2_inputs(expected_sha, now)
    return inputs["history"], inputs["schedule"], bool((inputs.get("brake") or {}).get("engaged"))


def collect_alarms(*, now: datetime, history, schedule, brake_engaged: bool, head_committed_at,
                   states, debug) -> list[watchdog.Alarm]:
    return (watchdog.publication_alarms(now=now, history=history)
            + watchdog.schedule_alarms(now=now, schedule=schedule, head_committed_at=head_committed_at,
                                       brake_engaged=brake_engaged)
            + watchdog.workflow_alarms(states)
            + watchdog.token_alarms(debug, now=now))


def sample_alarms(now: datetime) -> list[watchdog.Alarm]:
    return collect_alarms(
        now=now, history=[{"posted_at": (now - timedelta(hours=20)).isoformat()}], schedule={"status": "SHA_MISMATCH"},
        brake_engaged=False, head_committed_at=None,
        states={**{name: "active" for name in watchdog.REQUIRED_WORKFLOWS},
                "instagram_bot.yml": "disabled_inactivity"},
        debug={"is_valid": True, "type": "PAGE", "scopes": sorted(watchdog.REQUIRED_SCOPES),
               "expires_at": 0, "data_access_expires_at": int(now.timestamp()) + 5 * 86400})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r2", action="store_true")
    parser.add_argument("--sample", action="store_true", help="Render sample alarms from fixed inputs")
    parser.add_argument("--expected-sha")
    parser.add_argument("--head-committed-at", help="ISO time of the checked-out main commit")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.sample:
        alarms = sample_alarms(now)
    elif args.r2:
        import config

        try:
            history, schedule, brake_engaged = r2_state(args.expected_sha, now)
        except Exception as error:  # an unreadable state is itself an alarm
            history, schedule, brake_engaged = [], {"status": "UNKNOWN"}, False
            print(f"R2 state unreadable: {type(error).__name__}", file=sys.stderr)
        debug = watchdog.read_debug_token(os.environ.get("INSTAGRAM_ACCESS_TOKEN", ""),
                                          graph_base=config.GRAPH_API_BASE_URL)
        alarms = collect_alarms(now=now, history=history, schedule=schedule, brake_engaged=brake_engaged,
                                head_committed_at=watchdog._parse(args.head_committed_at),
                                states=workflow_states(), debug=debug)
    else:
        parser.error("choose --r2 or --sample")
    print(json.dumps({"alarms": [a.code for a in alarms]}, ensure_ascii=False))
    if alarms:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(watchdog.render_markdown(alarms, now=now), encoding="utf-8")
        args.output.with_suffix(".fp").write_text(watchdog.fingerprint(alarms), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
