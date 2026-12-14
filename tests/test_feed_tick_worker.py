"""The Cloudflare Worker tick (workers/feed-tick) must match the Mac tick and the workflows."""

import re
from pathlib import Path

from scripts import feed_tick
from src.feed_schedule import FEED_REPOSITORY

WORKER = Path(__file__).resolve().parents[1] / "workers" / "feed-tick"


def _hours(field: str) -> set[int]:
    hours: set[int] = set()
    if field == "*":
        return set(range(24))
    for part in field.split(","):
        lo, _, hi = part.partition("-")
        hours.update(range(int(lo), int(hi or lo) + 1))
    return hours


def test_worker_crons_fire_only_in_the_tick_hours():
    toml = (WORKER / "wrangler.toml").read_text()
    crons = re.findall(r'"(\d+ \S+ \* \* \*)"', re.search(r"^crons = \[(.*)\]$", toml, re.M).group(1))
    fired = set()
    for cron in crons:
        minute, hour = cron.split()[:2]
        # :35 stays apart from the Mac (:25) and the GitHub crons (:17, :47).
        assert int(minute) not in (17, 25, 47) and 17 < int(minute) < 60
        fired |= _hours(hour)
    expected = set().union(*(set(h) for h in feed_tick.TICK_HOURS_UTC.values()))
    assert fired == expected


def test_worker_targets_the_feed_repository_and_events():
    toml = (WORKER / "wrangler.toml").read_text()
    assert f'GITHUB_REPOSITORY = "{FEED_REPOSITORY}"' in toml
    assert "GITHUB_TOKEN" not in re.sub(r"#.*", "", toml)  # the token is a secret, never a var
    source = (WORKER / "src" / "index.js").read_text()
    for event, hours in feed_tick.TICK_HOURS_UTC.items():
        assert f'"{event}"' in source
        js_hours = {"feed-tick": "FEED_EVENT", "daily-report-tick": "REPORT_EVENT"}[event]
        match = re.search(rf"\[{js_hours}\]: \[([\d, ]+)\]", source)
        assert match and {int(h) for h in match.group(1).split(",")} == set(hours)
