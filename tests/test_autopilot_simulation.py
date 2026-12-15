"""The offline autopilot simulation stays meaningful under today's gate rules.

Every simulated package that is not a deliberate fault must pass the real autonomous
gate. If a new gate rule breaks the stand-in Studio, these tests fail in CI instead of
the simulation braking on day 3 with a false alarm.
"""
from datetime import datetime, timezone

import pytest

from scripts.autopilot import DEFAULT_CURATED_DIR, load_rotation_pool, main
from src.autopilot import load_curated_specs
from src.autopilot_simulation import FAULTS, curated_records, simulate
from src.series_catalog import load_metadata

START = datetime(2026, 12, 15, tzinfo=timezone.utc)


def test_every_curated_spec_has_a_simulated_record_for_each_pinned_work():
    specs = load_curated_specs(DEFAULT_CURATED_DIR, include_auto=False)
    records = curated_records(specs)
    assert specs
    for spec in specs:
        missing = [cid for cid in spec["pinned_ids"] if cid not in records]
        assert not missing, f"{spec['key']}: credit block not parsed for {missing}"
        for cid in spec["pinned_ids"]:
            assert records[cid]["date"] in spec["copy"]["caption"], (spec["key"], cid)


@pytest.mark.parametrize("with_curated", [True, False], ids=["curated", "library_only"])
def test_fourteen_day_simulation_publishes_daily_and_rejects_only_faults(tmp_path, with_curated):
    curated = load_curated_specs(DEFAULT_CURATED_DIR, include_auto=False) if with_curated else []
    result = simulate(days=14, start=START, initial=[], pool=load_rotation_pool(tmp_path / "no_overlay.json"),
                      curated=curated, rotation=load_metadata()["rotation"], workdir=tmp_path / "run")
    stalled = [(day["date"], day["autopilot"], day["failure_reasons"]) for day in result["timeline"]
               if not day["published"]]
    assert result["published_days"] == 14, stalled
    assert all(day["autopilot"] != "braked" for day in result["timeline"])
    assert result["faults"] >= len(FAULTS)  # each kind of fault was exercised
    assert result["rejected_only_faults"] and result["rejected"] == result["faults"]
    assert result["rejected_ids_never_queued"]


def test_simulate_command_exits_zero_for_fourteen_days(capsys):
    assert main(["simulate", "--days", "14", "--empty-queue", "--start", START.date().isoformat()]) == 0
    assert "published on 14/14 days" in capsys.readouterr().out
