"""Autopilot: stock-driven production, rotation, gate-only approval, brake (2026-12-11)."""
from datetime import datetime, timedelta, timezone

import pytest

from src.autopilot import (
    BRAKE_KEY,
    PRODUCTION_KEY,
    Autopilot,
    AutopilotConfig,
    LocalStateStore,
    brake_status,
    engage_brake,
    model_enabled,
    next_topic,
    release_brake,
    used_topics,
)
from src.autopilot_simulation import SimulatedFeed, SimulatedStudio, simulate

NOW = datetime(2026, 12, 17, 6, tzinfo=timezone.utc)
ROTATION = ("barok", "renk", "goya", "dans")


def _topic(tid, series=None, episode=0, **extra):
    return {"topic_id": tid, "title_en": tid.replace("_", " ").title(), "series_id": series, "episode": episode,
            "cover_terms": [tid.split("_")[1] if series else tid], "verification_status": "verified_ready",
            "editorial_score": 90, "library_coverage": 20, "library_coverage_total": 20, **extra}


POOL = [
    *[_topic(f"series_barok_0{i}", "barok", i) for i in (1, 2, 3)],
    *[_topic(f"series_renk_0{i}", "renk", i) for i in (1, 2)],
    *[_topic(f"series_goya_0{i}", "goya", i) for i in (1, 2)],
    _topic("series_dans_01", "dans", 1),
    _topic("plain_topic", None, category="art_movement"),
]


def _pilot(tmp_path, studio, *, stock_days=3, history=(), curated=(), config=None):
    feed = SimulatedFeed([], studio)
    config = config or AutopilotConfig(rotation=ROTATION)
    stock = {"stock_days": stock_days, "ready_count": stock_days, "excluded_artwork_ids": [], "reason": None}
    store = LocalStateStore(tmp_path / "r2")
    pilot = Autopilot(config, studio=studio, stock=lambda: stock, history=lambda: list(history), pool=POOL,
                      store=store, state_dir=tmp_path / "state", curated=curated,
                      safe_composition_ids={"qe_monograph_plate"}, now_fn=lambda: NOW)
    return pilot, store, feed


def test_stock_at_threshold_produces_nothing(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=7)
    assert pilot.run()["action"] == "stock_ok"
    assert studio.manifests == {}


def test_low_stock_fills_to_target_with_alternating_series(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=6)
    summary = pilot.run()
    assert summary["needed"] == 4 and len(summary["approved"]) == 4
    series = [a["series"] for a in summary["approved"]]
    assert series == ["barok", "renk", "goya", "dans"]
    assert all(a != b for a, b in zip(series, series[1:]))
    assert pilot.run()["approved"][0]["series"] == "barok"  # rotation state persists across runs


def test_rotation_never_repeats_series_when_alternative_exists():
    state = {"done": {"series_barok_01": "p"}, "skipped": {}, "last_series": "barok"}
    topic, _ = next_topic(state, POOL, curated=[], rotation=("barok",))
    # unlisted lanes follow the rotation (strongest first), never barok twice in a row
    assert topic["series_id"] != "barok"
    only_barok = [t for t in POOL if t["series_id"] in {"barok", None}]
    topic, _ = next_topic(state, only_barok, curated=[], rotation=("barok",))
    assert topic["topic_id"] == "plain_topic"  # the library lane before barok twice


def test_failed_gate_package_is_rejected_and_never_approved(tmp_path):
    """Acceptance: a package that fails the gate is never published."""
    studio = SimulatedStudio(fault_every=1)  # every package carries a fault
    pilot, store, feed = _pilot(tmp_path, studio, stock_days=0)
    summary = pilot.run()
    assert studio.approved == [] and summary["approved"] == []
    assert set(studio.rejected) == set(studio.manifests)
    feed.sync_approved(NOW)
    assert feed.packages == [] and feed.publish(NOW) is None
    assert summary["gate_failures"] == 3 and summary["action"] == "braked"
    assert brake_status(store)["reason"] == "GATE_FAILED_CONSECUTIVELY"


def test_brake_stops_every_later_run_until_released(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    pilot, store, _ = _pilot(tmp_path, studio, stock_days=0)
    engage_brake(store, reason="PUBLISH_FAILED_2_DAYS", detail="x", by="daily_report", now=NOW)
    assert pilot.run()["action"] == "braked" and studio.manifests == {}
    release_brake(store, reason="token renewed", now=NOW)
    assert pilot.run()["approved"]


def test_ninety_day_and_queue_exclusions_reach_the_gate(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, history=[
        {"posted_at": (NOW - timedelta(days=89)).isoformat(), "artwork_ids": ["nga_1000"]},
        {"posted_at": (NOW - timedelta(days=91)).isoformat(), "artwork_ids": ["nga_1001"]},
    ])
    ctx = pilot._gate_context(POOL[0], {"excluded_artwork_ids": ["met_1"]}, NOW)
    assert ctx.recent_published_ids == frozenset({"nga_1000"})
    assert ctx.queued_ids == frozenset({"met_1"})
    summary = pilot.run()
    # the first simulated package reuses nga_1000 as its cover: rejected for the 90-day rule
    assert summary["failure_reasons"].get("repetition") == 1


def test_curated_package_goes_first_and_failure_never_falls_through(tmp_path):
    spec = {"key": "barok-01", "order": 1, "topic_id": "series_barok_01", "pinned_ids": ["a"],
            "copy": {"caption": "A caption with a dash — here."},
            "copy_record": {"origin": "curated_owner_verified"}}
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, curated=[spec])
    summary = pilot.run()
    assert summary["approved"] == [] and summary["attempts"] == 1
    assert "curated spec barok-01 skipped" in summary["notes"][0] and summary["spec_skips"] == ["barok-01"]
    again = pilot.run()  # unchanged file: neither the spec nor its topic is tried again
    assert "series_barok_01" not in [a["topic_id"] for a in again["approved"]] and not again["spec_skips"]
    spec["copy"]["caption"] = ("Barok returns to one subject across four rooms.\n\n"
                               "Barok Painter, Study, 1650. National Gallery of Art\n\n#arthistory")
    assert pilot.run()["approved"][0]["topic_id"] == "series_barok_01"


def _good_spec(key, topic_id, order):
    term = topic_id.split("_")[1].title()  # the fixture topic's cover term opens the caption
    caption = (f"{term} returns to one subject across several rooms.\n\n"
               "Barok Painter, Study, 1650. National Gallery of Art\n\n#arthistory")
    return {"key": key, "order": order, "topic_id": topic_id, "pinned_ids": ["a"],
            "copy": {"caption": caption}, "copy_record": {"origin": "curated_owner_verified"}}


def test_all_curated_specs_are_packaged_even_when_stock_is_full(tmp_path):
    specs = [_good_spec(f"spec-{i}", tid, i) for i, tid in enumerate(
        ["series_barok_01", "series_renk_01", "series_goya_01", "series_dans_01", "series_barok_02",
         "series_renk_02"], start=1)]
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=20, curated=specs)
    summary = pilot.run()
    # More than max_packages_per_run (4), with stock far above min_stock_days (7).
    assert summary["needed"] == 6 and len(summary["approved"]) == 6
    assert [a["topic_id"] for a in summary["approved"]] == [spec["topic_id"] for spec in specs]
    assert pilot.run()["action"] == "stock_ok"  # nothing pending: no model production


def test_model_flag_follows_existing_configuration():
    assert model_enabled({"ARTFOLIO_GEMINI_ENABLED": "true"}) is True
    assert model_enabled({"ARTFOLIO_GEMINI_ENABLED": "false"}) is False
    assert model_enabled({}) is False


def test_run_summary_is_stored_for_the_daily_report(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    pilot, store, _ = _pilot(tmp_path, studio, stock_days=6)
    pilot.run()
    document, _ = store.read("feed-queue/v1/autopilot/production.json")
    assert document["last_run_at"].startswith("2026-12-17") and document["runs"][-1]["approved"]
    assert (tmp_path / "state" / "gate_log.jsonl").is_file()
    assert store.read(BRAKE_KEY) == (None, None)


def test_seven_day_simulation_publishes_every_day(tmp_path):
    result = simulate(days=7, start=datetime(2026, 12, 11, tzinfo=timezone.utc), initial=[], pool=POOL * 1,
                      curated=[], rotation=ROTATION, workdir=tmp_path)
    assert result["published_days"] == 7
    assert result["rejected"] >= 1 and result["rejected_ids_never_queued"]
    assert "Artfolio günlük rapor" in result["timeline"][-1]["report"]


@pytest.mark.parametrize("reason", ["CLAIMED_PRESENT", "QUARANTINED_PRESENT"])


def test_queue_not_ready_waits(tmp_path, reason):
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio)
    pilot.stock = lambda: {"stock_days": 0, "reason": reason}
    assert pilot.run()["action"] == "waiting_for_queue"


def test_editorial_memory_keeps_the_decision_log_on_save(tmp_path):
    import json

    from src.editorial_memory import EditorialMemory

    path = tmp_path / "memory.json"
    path.write_text(json.dumps({"version": 2, "entries": [], "decisions": [{"id": "DEC-1"}]}))
    memory = EditorialMemory(path=path)
    memory.save()
    assert json.loads(path.read_text())["decisions"] == [{"id": "DEC-1"}]


def test_curated_credits_become_house_credits_and_prose_stays_verbatim():
    import json
    from pathlib import Path

    from src.autopilot import with_house_credits

    spec = json.loads(Path("data/autopilot/curated/barok-01.json").read_text())
    cover = {"artist": "Dirck van Baburen", "title": "Violin Player with a Wine Glass", "date": "1623",
             "medium": "Oil on canvas", "museum": "Cleveland Museum of Art"}
    inner = [{"artist": "Valentin de Boulogne", "title": f"Work {i}", "date": "ca. 1625–26",
              "medium": "oil on canvas", "museum": "The Metropolitan Museum of Art"} for i in range(6)]
    out = with_house_credits(spec["copy"]["caption"], cover, inner)
    lines = out.split("\n")
    assert lines[lines.index(next(line for line in lines if line.startswith("Cover: ")))] == (
        "Cover: Dirck van Baburen, Violin Player with a Wine Glass, 1623, Oil on canvas, Cleveland Museum of Art")
    assert sum(1 for line in lines if line[:3] in {f"{i}. " for i in range(1, 7)}) == 6
    original = spec["copy"]["caption"].split("\n")
    kept = [line for line in original if not ("metmuseum.org" in line or "nga.gov" in line or "clevelandart" in line)]
    assert all(line in lines for line in kept)  # every non-credit line is unchanged
    assert with_house_credits(out, cover, inner) == out  # already in house format


def test_credit_block_with_initials_in_artist_names_becomes_house_credits():
    """'Hendrik Gerritsz. Pot' or 'William M. Hart' put a '. ' before the first comma (#298 trial)."""
    from src.autopilot import with_house_credits

    caption = "\n".join([
        "Dogs at the feet of their owners.", "",
        "Cariani, Portrait of a Man with a Dog, c. 1520. National Gallery of Art, nga.gov/x",
        "Hendrik Gerritsz. Pot, Portrait of a Woman with a Dog, c. 1635. Cleveland Museum of Art, clevelandart.org/y",
        "William M. Hart, Mountain and River Scene, 1859. The Walters Art Museum, purl.thewalters.org/z",
        "Reinier Zeeman, The Naval Battle near Livorno, 1653 to 1664. Rijksmuseum, rijksmuseum.nl/w", "",
        "Images: public domain, museum open access.", "", "#arthistory"])
    cover = {"artist": "Cariani", "title": "Portrait of a Man with a Dog", "date": "c. 1520",
             "medium": "Oil on canvas", "museum": "National Gallery of Art"}
    inner = [{"artist": a, "title": t, "date": d, "medium": "oil", "museum": m} for a, t, d, m in (
        ("Hendrik Gerritsz. Pot", "Portrait of a Woman with a Dog", "c. 1635", "Cleveland Museum of Art"),
        ("William M. Hart", "Mountain and River Scene", "1859", "The Walters Art Museum"),
        ("Reinier Zeeman", "The Naval Battle near Livorno", "1653 - 1664", "Rijksmuseum"))]
    lines = with_house_credits(caption, cover, inner).split("\n")
    assert lines[2].startswith("Cover: Cariani, Portrait of a Man with a Dog, c. 1520")
    assert lines[5].startswith("3. Reinier Zeeman, The Naval Battle near Livorno, 1653 - 1664")
    assert lines[0] == "Dogs at the feet of their owners." and lines[-1] == "#arthistory"


def test_credit_block_is_not_found_in_prose_paragraphs():
    from src.autopilot import _credit_block_span

    prose = ["One, two. Three.", "", "Four, five. Six.", "", "Seven, eight. Nine."]
    assert _credit_block_span(prose, 2) is None


@pytest.mark.parametrize("flag, stored, state, final_flag", [
    ("true", "k-123", "enabled", "true"),
    ("true", None, "key_missing", "false"),
    ("false", "k-123", "disabled", "false"),
])


def test_model_key_comes_only_from_the_autopilot_keychain_profile(flag, stored, state, final_flag):
    from scripts.autopilot import enable_model_from_keychain

    asked = []

    def reader(variable, *, profile):
        asked.append((variable, profile))
        return stored

    env = {"ARTFOLIO_GEMINI_ENABLED": flag}
    assert enable_model_from_keychain(env, reader=reader) == state
    assert env["ARTFOLIO_GEMINI_ENABLED"] == final_flag
    assert asked == ([] if flag == "false" else [("GOOGLE_GEMINI_API_KEY", "autopilot")])
    assert env.get("GOOGLE_GEMINI_API_KEY") == (stored if state == "enabled" else None)


def test_launchd_template_keeps_the_model_off_and_no_key_in_the_file():
    from pathlib import Path

    text = Path("ops/launchd/com.artfolio.autopilot.plist").read_text()
    # Owner decision 2026-12-14: Claude-written specs, no Gemini.
    assert "<key>ARTFOLIO_GEMINI_ENABLED</key>\n    <string>false</string>" in text
    assert "GOOGLE_GEMINI_API_KEY</key>" not in text
    # stdout and stderr in one file overwrite each other under launchd
    assert "autopilot.log</string>" in text and "autopilot.err.log</string>" in text


def test_launchd_templates_carry_the_live_feature_flags():
    """The install command overwrites the installed job with the template, so a flag that lives only in
    the installed file is switched off by a reinstall without any error."""
    import plistlib
    from pathlib import Path

    def flags(job: str) -> dict[str, str]:
        env = plistlib.loads(Path(f"ops/launchd/com.artfolio.{job}.plist").read_bytes())["EnvironmentVariables"]
        return {k: v for k, v in env.items() if k.startswith("ARTFOLIO_")}

    assert flags("autopilot") == {
        "ARTFOLIO_CONTAIN_ONLY": "1", "ARTFOLIO_DESIGN_LIBRARY_V2": "autopilot",
        "ARTFOLIO_GEMINI_ENABLED": "false", "ARTFOLIO_LEARNING_SELECTION": "true",
    }
    assert flags("spec-writer") == {"ARTFOLIO_LEARNING_SELECTION": "true", "ARTFOLIO_WORK_FIRST": "true"}


# ------------------------------------------------------------------ artist return (2026-12-14)


def test_artist_topic_returns_after_ninety_days():
    state = {"done": {"artist_focus_x": "pkg-1", "series_y_01": "pkg-2"},
             "artist_done_at": {"artist_focus_x": (NOW - timedelta(days=91)).isoformat()}}
    assert used_topics(state, NOW) == {"series_y_01"}


def test_artist_topic_inside_ninety_days_stays_used():
    state = {"done": {"artist_focus_x": "pkg-1"},
             "artist_done_at": {"artist_focus_x": (NOW - timedelta(days=30)).isoformat()}}
    assert used_topics(state, NOW) == {"artist_focus_x"}


def test_legacy_done_without_timestamp_stays_used():
    assert used_topics({"done": {"artist_focus_x": "pkg-1"}}, NOW) == {"artist_focus_x"}


def test_accept_records_artist_done_time(tmp_path):
    from src.autopilot import RunReport

    pilot, _, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0))
    state = {"done": {}, "skipped": {}}
    held = {"topic": _topic("artist_focus_test", category="artist_focus"), "spec": None,
            "attempt": {"package_id": "pkg-9"}, "manifest": {}}
    pilot.window = None
    pilot._accept(state, set(), RunReport(started_at=NOW.isoformat()), held)
    assert state["artist_done_at"] == {"artist_focus_test": NOW.isoformat()}
    series = {**held, "topic": _topic("series_barok_01", "barok", 1)}
    pilot._accept(state, set(), RunReport(started_at=NOW.isoformat()), series)
    assert set(state["artist_done_at"]) == {"artist_focus_test"}


# ------------------------------------------------------------------ curated only (2026-12-14)


def test_curated_only_waits_for_specs_instead_of_library_topics(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    config = AutopilotConfig(rotation=ROTATION, curated_only=True)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=3, config=config)
    summary = pilot.run()
    assert summary["action"] == "waiting_for_specs"
    assert studio.manifests == {}


def test_curated_only_packages_specs_and_stops_there(tmp_path):
    specs = [_good_spec("spec-1", "series_barok_01", 1), _good_spec("spec-2", "series_renk_01", 2)]
    studio = SimulatedStudio(fault_every=0)
    config = AutopilotConfig(rotation=ROTATION, curated_only=True)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=3, curated=specs, config=config)
    summary = pilot.run()
    assert [a["topic_id"] for a in summary["approved"]] == ["series_barok_01", "series_renk_01"]
    assert len(studio.manifests) == 2


def test_curated_specs_load_from_the_auto_folder(tmp_path):
    from src.autopilot import load_curated_specs

    (tmp_path / "auto").mkdir()
    (tmp_path / "a.json").write_text('{"key": "a-01", "order": 2, "topic_id": "t1"}')
    (tmp_path / "auto" / "b.json").write_text('{"key": "b-01", "order": 900, "topic_id": "t2"}')
    assert [s["key"] for s in load_curated_specs(tmp_path)] == ["a-01", "b-01"]

def test_missing_stock_days_are_filled_at_the_feed_rate(tmp_path):
    # Two missing days (6 of 8): eight packages at four posts a day, two at one a day.
    for posts_per_day, expected in ((4, 8), (1, 2)):
        config = AutopilotConfig(rotation=ROTATION, max_packages_per_run=12, posts_per_day=posts_per_day,
                                 target_stock_days=8)
        studio = SimulatedStudio(fault_every=0)
        pilot, _, _ = _pilot(tmp_path / str(posts_per_day), studio, stock_days=6, config=config)
        assert pilot.run()["needed"] == expected


def test_spread_curated_keeps_one_artist_apart_and_drops_nothing():
    from src.autopilot import spec_subject, spread_curated

    keys = ["cassatt-01", "cassatt-02", "corot-01", "courbet-01", "daumier-01", "daumier-02", "degas-01"]
    specs = [{"key": k, "order": 900, "topic_id": k} for k in keys]
    ordered = spread_curated(specs, spec_subject)
    subjects = [spec_subject(s) for s in ordered]
    assert sorted(s["key"] for s in ordered) == keys
    assert all(a != b for a, b in zip(subjects, subjects[1:]))
    assert [s["key"] for s in ordered] != keys  # not the alphabet any more
    assert ordered == spread_curated(list(reversed(specs)), spec_subject)  # stable, input order free


def test_spread_curated_keeps_owner_order_and_starts_after_recent_artists():
    from src.autopilot import spec_subject, spread_curated

    specs = [{"key": "zorn-01", "order": 1}, {"key": "monet-01", "order": 900}, {"key": "degas-01", "order": 900}]
    ordered = spread_curated(specs, spec_subject, recent=["degas"])
    assert [s["key"] for s in ordered] == ["zorn-01", "monet-01", "degas-01"]
    # Only one subject left: it still goes in, the spread never holds a spec.
    assert [s["key"] for s in spread_curated(specs[1:2], spec_subject, recent=["monet"])] == ["monet-01"]


def test_spec_subject_uses_the_topic_artist_and_strips_the_number():
    from src.autopilot import spec_subject

    assert spec_subject({"key": "greco-01"}) == "greco"
    assert spec_subject({"key": "work_first_print_rooms"}) == "work_first_print_rooms"
    assert spec_subject({"key": "elgreco-01"}, {"selection_criteria": {"artist": "El Greco"}}) \
        == spec_subject({"key": "greco-01"}, {"selection_criteria": {"artist": "El Greco"}})


def test_run_packages_same_order_specs_without_neighbouring_artists(tmp_path):
    specs = [{**_good_spec(key, tid, 900), "key": key} for key, tid in (
        ("aa-01", "series_barok_01"), ("aa-02", "series_renk_01"), ("bb-01", "series_goya_01"),
        ("bb-02", "series_dans_01"))]
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=20, curated=specs)
    summary = pilot.run()
    by_topic = {s["topic_id"]: s["key"] for s in specs}
    packaged = [by_topic[a["topic_id"]].split("-")[0] for a in summary["approved"]]
    assert len(packaged) == 4 and all(a != b for a, b in zip(packaged, packaged[1:]))


class _InfraStudio(SimulatedStudio):
    """Approval fails like today's R2 timeouts for the listed topics."""

    def __init__(self, failing):
        super().__init__(fault_every=0)
        self.failing = set(failing)

    def approve(self, package_id):
        if self.manifests[package_id]["topic"].get("topic_id") in self.failing:
            raise RuntimeError("Queue approval sync failed: Prepared R2 write outcome is uncertain; do not retry")
        return super().approve(package_id)


def test_infra_failure_never_counts_toward_the_brake_and_the_run_goes_on(tmp_path):
    from src.autopilot import is_infra_failure

    assert is_infra_failure(TimeoutError()) and not is_infra_failure(ValueError("pinned_selection_failed"))
    specs = [_good_spec(f"s-{i}", tid, i) for i, tid in enumerate(
        ["series_barok_01", "series_renk_01", "series_goya_01"], start=1)]
    studio = _InfraStudio({"series_barok_01"})
    pilot, store, _ = _pilot(tmp_path, studio, stock_days=20, curated=specs)
    summary = pilot.run()
    assert summary["infra_failures"] == ["s-1"] and summary["gate_failures"] == 0 and summary["brake"] is None
    assert [a["topic_id"] for a in summary["approved"]] == ["series_renk_01", "series_goya_01"]
    assert pilot.load_state()["consecutive_gate_failures"] == 0
    studio.failing.clear()  # the network is back: the next run retries the deferred spec
    assert [a["topic_id"] for a in pilot.run()["approved"]] == ["series_barok_01"]


def test_two_infra_failures_in_a_row_stop_the_run_without_the_brake(tmp_path):
    specs = [_good_spec(f"s-{i}", tid, i) for i, tid in enumerate(
        ["series_barok_01", "series_renk_01", "series_goya_01"], start=1)]
    studio = _InfraStudio({"series_barok_01", "series_renk_01", "series_goya_01"})
    pilot, store, _ = _pilot(tmp_path, studio, stock_days=20, curated=specs)
    summary = pilot.run()
    assert summary["infra_failures"] == ["s-1", "s-2"] and summary["brake"] is None
    assert "run stopped" in summary["notes"][-1]
    assert not brake_status(store)["engaged"]


def test_queue_sync_runs_before_the_stock_read_and_its_result_reaches_the_summary(tmp_path):
    order = []
    pilot, store, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0), stock_days=20)
    stock = pilot.stock
    pilot.stock = lambda: order.append("stock") or stock()
    pilot.sync_queue = lambda: order.append("sync") or {"released": ["pkg-1"]}
    assert pilot.run()["queue_sync"] == {"released": ["pkg-1"]}
    assert order == ["sync", "stock"]  # released works must not count as queued
    assert store.read(PRODUCTION_KEY)[0]["runs"][-1]["queue_sync"] == {"released": ["pkg-1"]}


def test_failed_queue_sync_is_reported_and_never_stops_production(tmp_path):
    def broken():
        raise RuntimeError("Prepared R2 object read failed")

    specs = [_good_spec("s-1", "series_barok_01", 1)]
    pilot, _, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0), stock_days=20, curated=specs)
    pilot.sync_queue = broken
    summary = pilot.run()
    assert summary["queue_sync"] == {"error": "RuntimeError"} and len(summary["approved"]) == 1


def test_summary_has_no_queue_sync_without_a_callback(tmp_path):
    pilot, _, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0), stock_days=20)
    assert "queue_sync" not in pilot.run()


def test_queue_sync_also_runs_under_the_brake(tmp_path):
    """Publishing goes on during a production brake, so a rejected package must still leave the queue."""
    pilot, store, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0))
    engage_brake(store, reason="GATE_FAILED_CONSECUTIVELY", detail="x", by="autopilot", now=NOW)
    pilot.sync_queue = lambda: {"withdrawn_from_r2": ["pkg-1"]}
    summary = pilot.run()
    assert summary["action"] == "braked" and summary["queue_sync"] == {"withdrawn_from_r2": ["pkg-1"]}


@pytest.mark.parametrize("sync_error", [True, False])
def test_works_queued_by_an_unsettled_write_are_not_held_against_the_spec(tmp_path, sync_error):
    """A rolled-back package may still sit in R2 while the sync cannot reach it."""
    specs = [_good_spec("s-1", "series_barok_01", 1)]
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=20, curated=specs)
    pilot.sync_queue = lambda: {"error": "RuntimeError"} if sync_error else {}
    recheck = studio.recheck

    def queued(package_id):
        recheck(package_id)
        works = [a["id"] for a in studio.manifests[package_id]["artworks"]]
        pilot._gate_context = lambda topic, stock, now, real=type(pilot)._gate_context: real(
            pilot, topic, {**stock, "excluded_artwork_ids": works}, now)

    studio.recheck = queued
    summary = pilot.run()
    if sync_error:
        assert summary["infra_failures"] == ["s-1"] and summary["spec_skips"] == []
        assert pilot.load_state()["consecutive_gate_failures"] == 0
    else:
        assert summary["infra_failures"] == [] and summary["spec_skips"] == ["s-1"]


# ---------------------------------------------------------------- audit O2 and O9 (2026-12-19)
def _bad_spec(key, topic_id, order):
    return {**_good_spec(key, topic_id, order), "copy": {"caption": "A caption with a dash — here."}}


def test_released_brake_starts_counting_again_and_the_third_spec_is_not_retried(tmp_path):
    specs = [_bad_spec(f"bad-{i}", tid, i) for i, tid in enumerate(
        ["series_barok_01", "series_renk_01", "series_goya_01", "series_dans_01"], start=1)]
    pilot, store, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0), stock_days=20, curated=specs)
    first = pilot.run()
    assert first["action"] == "braked" and first["spec_skips"] == ["bad-1", "bad-2", "bad-3"]
    release_brake(store, reason="cause fixed", now=NOW)
    again = pilot.run()  # one more bad spec used to bring the brake straight back
    assert again["spec_skips"] == ["bad-4"] and again["brake"] is None
    assert pilot.load_state()["consecutive_gate_failures"] == 1
    pilot.run()
    assert pilot.load_state()["consecutive_gate_failures"] == 1  # one release resets once


def test_a_run_that_dies_keeps_what_it_already_packaged(tmp_path):
    class DyingStudio(SimulatedStudio):
        def approve(self, package_id):
            if len(self.approved) == 1:
                raise KeyboardInterrupt  # the Mac shuts down
            return super().approve(package_id)

    specs = [_good_spec("s-1", "series_barok_01", 1), _good_spec("s-2", "series_renk_01", 2)]
    pilot, _, _ = _pilot(tmp_path, DyingStudio(fault_every=0), stock_days=20, curated=specs)
    with pytest.raises(KeyboardInterrupt):
        pilot.run()
    assert set(pilot.load_state()["done"]) == {"s-1", "series_barok_01"}


def test_spread_starts_after_the_last_packaged_subjects_not_the_alphabet(tmp_path):
    """2026-12-19: the state file is key-sorted, so the last keys of ``done`` were always V to Z artists."""
    specs = [{"key": "monet-02", "topic_id": "m2"}, {"key": "zorn-02", "topic_id": "z2"}]
    pilot, _, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0), curated=specs)
    pilot._save_state({"done": {"zorn-01": "p1", "monet-01": "p2"}, "recent_subjects": ["zorn", "monet"]})
    pilot._spread_curated(pilot.load_state())
    assert [s["key"] for s in pilot.curated] == ["zorn-02", "monet-02"]


def test_recent_subjects_continue_from_artist_times_in_an_older_state(tmp_path):
    from src.autopilot import RunReport, topic_artist

    pilot, _, _ = _pilot(tmp_path, SimulatedStudio(fault_every=0))
    topics = {name: _topic(f"artist_focus_{name}", category="artist_focus", selection_criteria={"artist": name.title()})
              for name in ("zorn", "monet", "degas")}
    pilot.pool, pilot.window = list(topics.values()), None
    state = {"done": {}, "skipped": {}, "artist_done_at": {"artist_focus_monet": "2026-12-18T00:00:00+00:00",
                                                           "artist_focus_zorn": "2026-12-16T00:00:00+00:00"}}
    held = {"topic": topics["degas"], "spec": None, "attempt": {"package_id": "p"}, "manifest": {}}
    pilot._accept(state, set(), RunReport(started_at=NOW.isoformat()), held)
    assert state["recent_subjects"] == [topic_artist(topics[n]) for n in ("zorn", "monet", "degas")]
