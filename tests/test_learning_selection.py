"""Learning selection: Insights reorder the topic plan and package order, never the gate (2026-12-15)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.autopilot import Autopilot, AutopilotConfig, LocalStateStore, next_topic, spec_subject, spread_curated
from src.autopilot_simulation import SimulatedStudio
from src.engagement_learning import EngagementModel, FeatureEstimate
from src.feed_weekly_report import _learning_lines, summarize_learning_week
from src.learning_selection import (
    EXPLORATION_SHARE,
    is_exploration_slot,
    learning_selection_enabled,
    load_log,
    model_from_archive,
    score_topic,
    spec_planner,
    topic_feature_keys,
)
from src.spec_writer import pick_topics

NOW = datetime(2026, 12, 17, 6, tzinfo=timezone.utc)


def _estimate(score, confidence, observations=6):
    return FeatureEstimate(score=score, observed_score=score, confidence=confidence, observations=observations,
                           effective_observations=float(observations))


def _model(estimates, *, confidence=0.8, baseline=50.0):
    return EngagementModel(global_score=baseline, confidence=confidence, useful_publications=30,
                           feature_estimates=estimates)


def _topic(tid, artist=None, series=None):
    return {"topic_id": tid, "series_id": series, "title_en": tid, "verification_status": "verified_ready",
            "library_coverage": 20, "library_coverage_total": 20,
            **({"selection_criteria": {"artist": artist}, "category": "artist_focus"} if artist else {})}


def _planner(model, **kwargs):
    return spec_planner(model, topics_by_id={}, context="test", **kwargs)


# ---------------------------------------------------------------- flag
@pytest.mark.parametrize("value,expected", [(None, False), ("", False), ("false", False), ("1", False),
                                            ("yes", False), ("true", True), (" TRUE ", True)])
def test_flag_is_off_unless_exactly_true(value, expected):
    environ = {} if value is None else {"ARTFOLIO_LEARNING_SELECTION": value}
    assert learning_selection_enabled(environ) is expected


# ---------------------------------------------------------------- features and scoring
def test_topic_features_carry_theme_artist_and_work_features():
    keys = topic_feature_keys(_topic("artist_focus_vermeer", "Johannes Vermeer"),
                              [{"artist_name": "Johannes Vermeer", "museum_name": "Rijksmuseum"}])
    assert keys == ("theme:artist_focus_vermeer", "artist:johannes vermeer", "museum:rijksmuseum")


def test_low_sample_feature_is_pulled_to_the_baseline():
    # A strong observed score from two posts: confidence under the floor, so no effect.
    model = _model({"artist:a": _estimate(80.0, 0.2, observations=2)})
    signal = score_topic(model, "t", ["artist:a"])
    assert signal.learned_score == 80.0 and not signal.proven and signal.effect == 0.0


def test_low_account_confidence_proves_nothing():
    # Today's archive: tiny reach keeps the carousel model near zero confidence.
    model = _model({"artist:a": _estimate(80.0, 0.9)}, confidence=0.02)
    assert score_topic(model, "t", ["artist:a"]).proven is False


def test_tiny_proven_difference_does_not_reorder():
    model = _model({"artist:a": _estimate(50.5, 0.9)})
    signal = score_topic(model, "t", ["artist:a"])
    assert signal.proven and signal.effect == 0.0


# ---------------------------------------------------------------- planning
def test_exploration_slots_are_exactly_a_quarter():
    assert EXPLORATION_SHARE == 0.25
    slots = [n for n in range(16) if is_exploration_slot(n)]
    assert slots == [3, 7, 11, 15]


def test_without_proven_signal_the_order_is_unchanged_and_logged():
    planner = _planner(_model({}))
    items = [_topic(f"t{i}") for i in range(5)]
    assert planner.order(items) == items
    assert [d["kind"] for d in planner.decisions] == ["baseline"] * 5
    assert all(d["reason"] == "no_proven_signal" and d["moved"] == 0 for d in planner.decisions)


def test_proven_topics_move_by_effect_and_unproven_stay_at_baseline():
    model = _model({"artist:good": _estimate(70.0, 0.8), "artist:weak": _estimate(35.0, 0.8)})
    items = [_topic("weak", "weak"), _topic("n1"), _topic("n2"), _topic("good", "good")]
    planner = _planner(model)
    order = [t["topic_id"] for t in planner.order(items)]
    # slot 0-2 exploit (good, then unproven baseline n1, n2), slot 3 explore: only weak is left.
    assert order == ["good", "n1", "n2", "weak"]
    first = planner.decisions[0]
    assert first["item_id"] == "good" and first["base_position"] == 3 and first["new_position"] == 0
    assert first["effect"] == pytest.approx(20.0) and first["features"][0]["key"] == "artist:good"


def test_exploration_slot_goes_to_the_first_unproven_topic():
    model = _model({f"artist:p{i}": _estimate(60.0 + i, 0.8) for i in range(4)})
    items = [*(_topic(f"p{i}", f"p{i}") for i in range(4)), _topic("new1"), _topic("new2")]
    planner = _planner(model)
    order = [t["topic_id"] for t in planner.order(items)]
    assert order[3] == "new1" and planner.decisions[3]["kind"] == "explore"
    assert order[:3] == ["p3", "p2", "p1"]
    assert sorted(order) == sorted(t["topic_id"] for t in items)  # nothing added or dropped


def test_pick_first_records_one_slot_and_keeps_the_rest_in_order():
    model = _model({"artist:b": _estimate(75.0, 0.8)})
    items = [_topic("a"), _topic("b", "b"), _topic("c")]
    planner = _planner(model)
    assert [t["topic_id"] for t in planner.pick_first(items)] == ["b", "a", "c"]
    assert planner.slot == 1 and len(planner.decisions) == 1 and planner.decisions[0]["moved"] == 1


# ---------------------------------------------------------------- flag off keeps today's behaviour
def test_next_topic_without_hook_is_unchanged_and_hook_keeps_the_lane():
    pool = [_topic("series_a_01", series="a"), _topic("series_a_02", "star", series="a"),
            _topic("series_b_01", series="b")]
    state = {"done": {}, "skipped": {}, "last_series": "b"}
    baseline, _ = next_topic(state, pool, curated=[], rotation=("a", "b"))
    assert baseline["topic_id"] == "series_a_01"
    planner = _planner(_model({"artist:star": _estimate(80.0, 0.9)}))
    learned, _ = next_topic(state, pool, curated=[], rotation=("a", "b"), within_lane=planner.pick_first)
    assert learned["topic_id"] == "series_a_02" and learned["series_id"] == "a"


def test_pick_topics_without_planner_matches_a_planner_with_no_evidence():
    pool = [_topic(f"artist_focus_{i}", f"artist {i}") for i in range(6)]
    kwargs = dict(count=4, curated=(), rotation=(), lane_topics=None, now=NOW)
    plain = pick_topics({"done": {}}, pool, **kwargs)
    assert pick_topics({"done": {}}, pool, **kwargs, planner=None) == plain
    assert pick_topics({"done": {}}, pool, **kwargs, planner=_planner(_model({}))) == plain


ROTATION = ("barok", "renk")
POOL = [_topic(f"series_{s}_0{i}", series=s) for s in ROTATION for i in (1, 2, 3)]


def _spec(key, topic_id, order, pinned=("a",)):
    term = topic_id.split("_")[1].title()  # the topic term opens the caption (gate search check)
    caption = (f"{term} returns to one subject across several rooms.\n\n"
               "Barok Painter, Study, 1650. National Gallery of Art\n\n#arthistory")
    return {"key": key, "order": order, "topic_id": topic_id, "pinned_ids": list(pinned),
            "copy": {"caption": caption}, "copy_record": {"origin": "curated_owner_verified"}}


def _pilot(tmp_path, curated, learning=None):
    stock = {"stock_days": 20, "ready_count": 20, "excluded_artwork_ids": [], "reason": None}
    return Autopilot(AutopilotConfig(rotation=ROTATION), studio=SimulatedStudio(fault_every=0), stock=lambda: stock,
                     history=lambda: [], pool=POOL, store=LocalStateStore(tmp_path / "r2"),
                     state_dir=tmp_path / "state", curated=list(curated),
                     safe_composition_ids={"qe_monograph_plate"}, now_fn=lambda: NOW, learning=learning)


def _specs():
    return [_spec("owner-1", "series_barok_01", 1), _spec("auto-a", "series_renk_01", 999, ["w_plain"]),
            _spec("auto-learned", "series_barok_02", 999, ["w_star"]), _spec("auto-c", "series_renk_02", 999, ["w_plain"])]


def test_autopilot_flag_off_summary_and_state_are_unchanged(tmp_path):
    summary = _pilot(tmp_path, _specs()).run()
    assert "learning" not in summary
    # Without learning the order is the subject spread (owner order first, src.autopilot.spread_curated)
    spread = spread_curated(_specs(), spec_subject)
    assert [a["topic_id"] for a in summary["approved"]] == [s["topic_id"] for s in spread]
    assert spread[0]["key"] == "owner-1"
    assert not (tmp_path / "state" / "learning_selection.jsonl").exists()


def test_autopilot_learning_reorders_only_within_owner_order_and_never_touches_the_gate(tmp_path):
    works = {"w_star": {"artist_name": "Star Painter"}, "w_plain": {"artist_name": "Plain Painter"}}
    model = _model({"artist:star painter": _estimate(75.0, 0.9)})
    planner = spec_planner(model, topics_by_id={t["topic_id"]: t for t in POOL},
                           works=lambda ids: [works[i] for i in ids if i in works], context="autopilot")
    off = _pilot(tmp_path / "off", _specs()).run()
    on = _pilot(tmp_path / "on", _specs(), learning=planner).run()
    # owner order 1 stays first; the learned spec (second in the spread) jumps the spec-writer
    # group, the rest keep the spread
    rest = [s["topic_id"] for s in spread_curated(_specs(), spec_subject)[1:] if s["key"] != "auto-learned"]
    assert [a["topic_id"] for a in on["approved"]] == ["series_barok_01", "series_barok_02", *rest]
    # same packages pass, same gate outcome: only the order differs
    assert sorted(a["topic_id"] for a in on["approved"]) == sorted(a["topic_id"] for a in off["approved"])
    assert on["gate_failures"] == off["gate_failures"] == 0
    assert on["learning"]["moved"] >= 1 and on["learning"]["model"]["carousel_confidence"] == 0.8
    logged = load_log(tmp_path / "on" / "state" / "learning_selection.jsonl")
    assert {row["source"] for row in logged} == {"autopilot"}
    assert any(row["item_id"] == "auto-learned" and row["kind"] == "exploit" for row in logged)


# ---------------------------------------------------------------- script wiring
def test_script_planners_are_none_and_read_nothing_when_the_flag_is_off():
    from scripts.autopilot import _learning_planner as autopilot_planner
    from scripts.spec_writer import _learning_planner as writer_planner

    def explode(_now):
        raise AssertionError("the archive must not be read with the flag off")

    assert autopilot_planner(POOL, {}, load_model=explode) is None
    assert writer_planner(False, {}, load_model=explode) is None


def test_unreadable_archive_keeps_todays_order(capsys):
    from scripts.spec_writer import _learning_planner as writer_planner

    on = {"ARTFOLIO_LEARNING_SELECTION": "true"}
    assert writer_planner(False, on, load_model=lambda _now: (None, "archive_unavailable:OSError")) is None
    assert "archive_unavailable" in capsys.readouterr().err
    assert writer_planner(True, on, load_model=lambda _now: (_model({}), "loaded")) is None  # offline


# ---------------------------------------------------------------- archive replay and weekly report
def test_model_from_archive_ignores_snapshots_captured_later():
    posted = NOW - timedelta(days=10)
    history = {"publications": [{"id": "p1", "media_id": "m1", "type": "carousel", "artwork_ids": ["x"],
                                 "posted_at": posted.isoformat()}], "posted_artworks": []}
    snapshot = {"publication_id": "p1", "media_id": "m1", "target_age_hours": 72,
                "captured_at": (posted + timedelta(hours=72)).isoformat(),
                "metrics": {"reach": 900, "saved": 9, "shares": 4, "likes": 30, "comments": 2}}
    before = model_from_archive(history, [snapshot], now=posted + timedelta(hours=24))
    after = model_from_archive(history, [snapshot], now=NOW)
    assert before.for_format("carousel").useful_publications == 0
    assert after.for_format("carousel").useful_publications == 1


def test_weekly_learning_section_counts_this_week_only():
    rows = [{"at": (NOW - timedelta(days=1)).isoformat(), "source": "autopilot", "kind": "exploit", "item_id": "a",
             "moved": 2, "base_position": 2, "new_position": 0, "effect": 12.0, "confidence": 0.5,
             "features": [{"key": "artist:x"}]},
            {"at": (NOW - timedelta(days=2)).isoformat(), "source": "spec_writer", "kind": "explore", "item_id": "b",
             "moved": 0},
            {"at": (NOW - timedelta(days=9)).isoformat(), "source": "autopilot", "kind": "exploit", "item_id": "old",
             "moved": 3}]
    summary = summarize_learning_week(rows, start=NOW - timedelta(days=7), end=NOW)
    assert summary["decisions"] == 2 and summary["moved"] == 1 and summary["exploration_share"] == 0.5
    text = "\n".join(_learning_lines(summary))
    assert "Öğrenme seçimi nasıl etkiledi" in text and "| autopilot | a | 2 → 0 | exploit | 12.0 | 0.5 | artist:x |" in text
    assert "kapalı" in "\n".join(_learning_lines(summarize_learning_week([], start=NOW, end=NOW)))


def test_decision_log_lines_are_json(tmp_path):
    from src.learning_selection import append_log

    path = tmp_path / "log.jsonl"
    append_log([{"kind": "baseline", "item_id": "a"}], now=NOW, path=path, source="spec_writer")
    assert json.loads(path.read_text())["source"] == "spec_writer"


def test_weekly_learning_section_reads_r2_run_summaries():
    learning = {"decisions": 4, "kinds": {"exploit": 3, "explore": 1}, "moved": 1,
                "largest_moves": [{"item_id": "auto-b", "from": 3, "to": 0, "kind": "exploit", "effect": 9.5,
                                   "confidence": 0.41, "features": [{"key": "artist:star"}]}]}
    runs = [("autopilot", {"started_at": (NOW - timedelta(days=1)).isoformat(), "learning": learning}),
            ("spec_writer", {"started_at": (NOW - timedelta(days=2)).isoformat()}),  # flag off: no summary
            ("autopilot", {"started_at": (NOW - timedelta(days=10)).isoformat(), "learning": learning})]
    summary = summarize_learning_week([], start=NOW - timedelta(days=7), end=NOW, runs=runs)
    assert summary["decisions"] == 4 and summary["moved"] == 1 and summary["sources"] == {"autopilot": 4}
    assert summary["exploration_share"] == 0.25
    assert "| autopilot | auto-b | 3 → 0 | exploit | 9.5 | 0.41 | artist:star |" in "\n".join(_learning_lines(summary))


def test_planner_summary_is_small_enough_for_the_run_record():
    model = _model({f"artist:p{i}": _estimate(60.0 + i, 0.8) for i in range(30)})
    planner = _planner(model)
    planner.order([_topic(f"p{i}", f"p{i}") for i in range(30)])
    assert len(json.dumps(planner.summary())) < 4000


def test_exploration_share_holds_across_small_runs(tmp_path):
    """One package per run must still explore every fourth slot (the slot count is continued)."""
    from src.learning_selection import active_slots, append_log

    model = _model({"artist:known": _estimate(70.0, 0.8)})
    log = tmp_path / "log.jsonl"
    kinds = []
    for run in range(8):
        planner = _planner(model)
        planner.slot = active_slots(load_log(log), "autopilot")
        chosen = planner.pick_first([_topic(f"known{run}", "known"), _topic(f"new{run}")])
        kinds.append(planner.decisions[0]["kind"])
        assert chosen[0]["topic_id"] == (f"new{run}" if kinds[-1] == "explore" else f"known{run}")
        append_log(planner.decisions, now=NOW, path=log, source="autopilot")
    assert kinds.count("explore") == 2 and kinds[3] == kinds[7] == "explore"


def test_baseline_decisions_do_not_use_slots():
    planner = _planner(_model({}))
    planner.order([_topic("a"), _topic("b")])
    planner.pick_first([_topic("c")])
    assert planner.slot == 0 and len(planner.decisions) == 3


def test_autopilot_script_continues_the_slot_count_from_its_log(tmp_path):
    from scripts.autopilot import _learning_planner as autopilot_planner
    from src.learning_selection import append_log

    append_log([{"kind": "exploit"}, {"kind": "explore"}, {"kind": "baseline"}], now=NOW,
               path=tmp_path / "learning_selection.jsonl", source="autopilot")
    planner = autopilot_planner(POOL, {"ARTFOLIO_LEARNING_SELECTION": "true"},
                                load_model=lambda _now: (_model({}), "loaded"), state_dir=tmp_path)
    assert planner is not None and planner.slot == 2
