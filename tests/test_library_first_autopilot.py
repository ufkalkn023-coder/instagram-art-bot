"""Library-first autopilot (owner rule 2026-12-11): works only from the publish_ready library;
the YouTube archive is a topic/angle/fact source. Coverage gates the rotation; a topic the
library cannot fill is skipped, never counted as a gate failure."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autopilot import (
    LIBRARY_LANE,
    Autopilot,
    AutopilotConfig,
    CoverageMissing,
    LocalStateStore,
    brake_status,
    next_topic,
    topic_artist,
    topic_lane,
    used_topics,
)
from src.autopilot_simulation import SimulatedFeed, SimulatedStudio
from src.feed_daily_report import build_daily_report, render_daily_markdown
from src.library_clusters import (
    archive_depth,
    artist_clusters,
    artist_key,
    clean_artist,
    propose_topics,
    search_phrase,
)
from src.curatorial_topics import load_topic_pool
from src.library_coverage import (
    PACKAGE_WORKS,
    apply_coverage,
    apply_coverage_overlay,
    count_coverage,
    coverage_status,
    rotation_eligible,
)

NOW = datetime(2026, 12, 17, 6, tzinfo=timezone.utc)


def _topic(tid, series=None, coverage=20, total=None, artist=None, **extra):
    criteria = {"min_works": 4, **({"artist": artist} if artist else {})}
    return {"topic_id": tid, "title_en": tid, "series_id": series, "cover_terms": [tid],
            "selection_criteria": criteria, "editorial_score": 86,
            **apply_coverage({"selection_criteria": criteria}, coverage, "2026-12-11", total=total),
            **extra}


# ------------------------------------------------------------------ coverage
def test_coverage_counts_primary_works_and_sets_status():
    result = SimpleNamespace(selected=[{}] * 9, composition={"primary": 2, "secondary": 7})
    calls = {}

    def select(topic, **kwargs):
        calls.update(kwargs)
        return result

    assert count_coverage({"topic_id": "t"}, [{"id": "a"}], select=select) == (2, 9)
    assert calls["download_images"] is False and calls["fetch_live"] is False  # no network
    assert count_coverage({"topic_id": "t"}, [], select=select) == (0, 0)
    topic = {"selection_criteria": {"min_works": 3}}
    assert coverage_status(topic, 2) == "needs_research"
    assert coverage_status(topic, 3) == "verified_ready"


def test_rotation_needs_measured_coverage_and_a_full_package():
    assert rotation_eligible(_topic("a", coverage=PACKAGE_WORKS))
    assert not rotation_eligible(_topic("b", coverage=3, total=40))  # few primary works
    assert not rotation_eligible(_topic("c", coverage=5, total=5))  # verified, cannot fill 6
    assert not rotation_eligible({"topic_id": "d", "verification_status": "verified_ready"})  # never measured
    assert not rotation_eligible(_topic("e", coverage=0))


def test_uncovered_topics_never_enter_the_rotation():
    pool = [_topic("covered", "renk"), _topic("thin", "barok", coverage=2),
            {"topic_id": "unmeasured", "series_id": "goya", "verification_status": "verified_ready"}]
    state = {"done": {}, "skipped": {}, "last_series": None}
    seen = []
    for _ in range(3):
        topic, _ = next_topic(state, pool, curated=[], rotation=("barok", "goya", "renk"))
        if topic is None:
            break
        seen.append(topic["topic_id"])
        state["done"][topic["topic_id"]] = "p"
    assert seen == ["covered"]


def test_curated_spec_waits_for_library_coverage():
    pool = [_topic("series_barok_01", "barok", coverage=2), _topic("other", "renk")]
    spec = {"key": "barok-01", "topic_id": "series_barok_01", "pinned_ids": ["x"]}
    topic, chosen = next_topic({"done": {}, "skipped": {}}, pool, curated=[spec], rotation=("barok", "renk"))
    assert topic["topic_id"] == "other" and chosen is None


# ------------------------------------------------------------------ owner hold (2026-12-13)
HELD_1C = ("geo_cairo_minarets", "geo_boston_harbor", "sociology_barbers_and_bathhouses",
           "motif_open_windows", "period_edwardian_watercolors")
CLEAN_1C = ("artist_focus_vilhelm_hammershoi", "sociology_tailors_and_dressmakers",
            "period_edo_urban_culture", "year_1824_snapshot")


def test_held_topic_never_enters_the_rotation_or_a_curated_slot():
    held = _topic("held", "renk", autopilot_hold="owner review")
    assert not rotation_eligible(held)
    pool = [held, _topic("other", "barok", coverage=8)]
    spec = {"key": "held-01", "topic_id": "held", "pinned_ids": ["x"]}
    state = {"done": {}, "skipped": {}, "last_series": None}
    topic, chosen = next_topic(state, pool, curated=[spec], rotation=("renk", "barok"))
    assert topic["topic_id"] == "other" and chosen is None
    state["done"]["other"] = "p"
    assert next_topic(state, pool, curated=[], rotation=("renk", "barok")) == (None, None)


def test_coverage_refresh_cannot_lift_a_hold():
    held = {"topic_id": "held", "selection_criteria": {"min_works": 4}, "autopilot_hold": "owner review"}
    overlay = {"held": {"library_coverage": 40, "library_coverage_total": 60,
                        "library_coverage_checked_at": "2026-12-20", "verification_status": "verified_ready"}}
    [merged] = apply_coverage_overlay([held], overlay)
    assert merged["verification_status"] == "verified_ready" and merged["autopilot_hold"]
    assert not rotation_eligible(merged)
    assert not rotation_eligible(apply_coverage(held, 40, "2026-12-20", total=60))


def test_pool_holds_the_weak_layer_1c_recoveries_only():
    by_id = {t["topic_id"]: t for t in load_topic_pool()}
    for tid in HELD_1C:
        assert by_id[tid].get("autopilot_hold"), tid
        assert "\u2014" not in by_id[tid]["autopilot_hold"]
        assert not rotation_eligible(apply_coverage(by_id[tid], 40, "2026-12-20", total=60)), tid
    for tid in CLEAN_1C:
        assert not by_id[tid].get("autopilot_hold"), tid
        assert rotation_eligible(apply_coverage(by_id[tid], 40, "2026-12-20", total=60)), tid


def test_lane_rotation_alternates_series_and_keeps_its_place():
    pool = [_topic("e1", "empresyonizm", 40), _topic("e2", "empresyonizm", 30), _topic("m1", "minyatur"),
            _topic("r1", "renk"), _topic("lib_degas", artist="Edgar Degas"),
            _topic("lib_degas2", artist="Edgar Degas", coverage=10), _topic("lib_manet", artist="Edouard Manet", coverage=9)]
    state = {"done": {}, "skipped": {}, "last_series": None}
    order = []
    for _ in range(len(pool)):
        topic, _ = next_topic(state, pool, curated=[], rotation=("empresyonizm", "minyatur", "renk"))
        order.append(topic["topic_id"])
        state["done"][topic["topic_id"]] = "p"
        state["last_series"] = topic_lane(topic)
        state["last_artist"] = topic_artist(topic) or None
    assert order == ["e1", "m1", "r1", "lib_degas", "e2", "lib_degas2", "lib_manet"]
    # inside the library lane the artist of the last package waits while another artist is left
    rest = [t for t in pool if t["topic_id"] in {"lib_degas2", "lib_manet"}]
    topic, _ = next_topic({"done": {}, "skipped": {}, "last_series": "renk", "last_artist": "degas"}, rest,
                          curated=[], rotation=("renk",))
    assert topic["topic_id"] == "lib_manet"
    assert topic_lane(_topic("x", artist="A B")) == LIBRARY_LANE
    assert topic_lane(_topic("bio_rembrandt"), {"barok": ["bio_rembrandt"]}) == "barok"


def test_coverage_skip_expires():
    state = {"done": {}, "skipped": {}, "coverage_skipped": {"t": (NOW - timedelta(days=3)).isoformat(),
                                                               "old": (NOW - timedelta(days=30)).isoformat()}}
    used = used_topics(state, NOW, 14)
    assert "t" in used and "old" not in used


class _NoCoverageStudio(SimulatedStudio):
    def __init__(self, empty: set[str]):
        super().__init__(fault_every=0)
        self.empty = empty

    def generate(self, topic, *, pinned_ids, use_model):
        if topic["topic_id"] in self.empty:
            raise CoverageMissing("library cannot fill")
        return super().generate(topic, pinned_ids=pinned_ids, use_model=use_model)


def test_no_coverage_is_skipped_not_a_gate_failure_and_never_brakes(tmp_path):
    empty = {f"thin_{i}" for i in range(5)}
    pool = [*[_topic(t, f"s{i}") for i, t in enumerate(sorted(empty))], _topic("good", "zz")]
    studio = _NoCoverageStudio(empty)
    store = LocalStateStore(tmp_path / "r2")
    stock = {"stock_days": 6, "ready_count": 6, "excluded_artwork_ids": [], "reason": None}
    pilot = Autopilot(AutopilotConfig(rotation=tuple(f"s{i}" for i in range(5)), max_packages_per_run=1),
                      studio=studio, stock=lambda: stock, history=lambda: [], pool=pool, store=store,
                      state_dir=tmp_path / "state", safe_composition_ids={"qe_monograph_plate"}, now_fn=lambda: NOW)
    SimulatedFeed([], studio)
    summary = pilot.run()
    assert sorted(summary["coverage_skips"]) == sorted(empty)
    assert summary["gate_failures"] == 0 and summary["attempts"] == 1
    assert [a["topic_id"] for a in summary["approved"]] == ["good"]
    assert not brake_status(store).get("engaged")
    state = json.loads((tmp_path / "state" / "rotation.json").read_text())
    assert state.get("consecutive_gate_failures", 0) == 0
    assert set(state["coverage_skipped"]) == empty


def test_daily_report_shows_coverage_skips_on_one_line():
    production = {"last_run_at": NOW.isoformat(), "runs": [
        {"started_at": NOW.isoformat(), "attempts": 1, "gate_failures": 0, "approved": [{"title": "A"}],
         "coverage_skips": ["series_goya_03", "series_japonya_02"]},
        {"started_at": NOW.isoformat(), "attempts": 0, "coverage_skips": ["series_goya_03"]}]}
    report = build_daily_report(now=NOW, history=[], stock={"stock_days": 8, "ready_count": 8},
                                production=production, brake={}, schedule={"status": "READY"}, errors=[])
    assert report["production"]["coverage_skips"] == ["series_goya_03", "series_japonya_02"]
    assert report["production"]["gate_failures"] == 0
    lines = [line for line in render_daily_markdown(report).splitlines() if "Kapsam yok" in line]
    assert lines == ["- Kapsam yok, atlandı (2): series_goya_03, series_japonya_02."]


# ------------------------------------------------------------------ library clusters
def test_clean_artist_drops_labels_places_and_workshops():
    assert clean_artist("Attributed to Katsushika Hokusai (Japanese, 1760-1849)") == "Katsushika Hokusai"
    for label in ("India", "Unknown Artist", "Workshop of Rubens", "North Italian 15th century",
                  "Master of the Middle Rhine", "Circle of Titian"):
        assert clean_artist(label) == ""
    assert artist_key("Lucas Cranach the Elder") == "cranach"
    assert artist_key("Pieter Bruegel the Elder") == "bruegel"
    assert artist_key("Édouard Manet") == "manet"
    assert search_phrase("Alfred Jacob Miller", "miller") == "Jacob Miller"
    assert search_phrase("Raphael", "raphael") == "raphael"


def test_artist_clusters_merge_spellings():
    rows = [{"artist_name": "Francisco Goya"}] * 5 + [{"artist_name": "Attributed to Francisco Goya"}] * 3 + \
           [{"artist_name": "Unknown"}] * 20 + [{"artist_name": "Solo Painter"}] * 2
    assert artist_clusters(rows, min_works=8) == [{"key": "goya", "artist": "Francisco Goya", "works": 8}]


@pytest.fixture()
def archive_index():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE videos(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE VIRTUAL TABLE video_text USING fts5(title, tags, description, video_id UNINDEXED)")
    conn.execute("CREATE VIRTUAL TABLE chunks USING fts5(text, video_id UNINDEXED, lang UNINDEXED, start UNINDEXED)")
    conn.executemany("INSERT INTO videos VALUES (?, ?)", [("v1", "Degas and the dance"), ("v2", "Impressionism"),
                                                           ("v3", "Arthur Miller")])
    conn.execute("INSERT INTO video_text VALUES ('Degas and the dance', '', '', 'v1')")
    conn.executemany("INSERT INTO chunks VALUES (?, ?, 'en', 0)",
                     [("Edgar Degas painted dancers", "v2")] * 3 + [("Edgar Degas once", "v3"), ("Edgar Degas", "v1")]
                     + [("Arthur Miller wrote", "v3")] * 5)
    yield conn
    conn.close()


def test_archive_depth_counts_deep_videos_only(archive_index):
    depth = archive_depth(archive_index, "Edgar Degas", "degas")
    assert depth["videos"] == 2  # v1 by title, v2 by 3 transcript chunks; v3 has one passing mention
    assert {s["video_id"] for s in depth["sources"]} == {"v1", "v2"}
    assert archive_depth(archive_index, "Alfred Jacob Miller", "miller")["videos"] == 0  # not every Miller


def test_propose_topics_adds_new_clusters_and_notes_existing(archive_index):
    clusters = [{"key": "degas", "artist": "Edgar Degas", "works": 40},
                {"key": "hammershoi", "artist": "Vilhelm Hammershoi", "works": 30},
                {"key": "manet", "artist": "Edouard Manet", "works": 20}]
    depth = {"degas": 3, "hammershoi": 0, "manet": 4}
    pool = [_topic("artist_focus_edgar_degas", artist="Edgar Degas"),
            _topic("series_x", "empresyonizm", artist="Edouard Manet")]
    topics, notes, rows = propose_topics(clusters, lambda a, k: {"videos": depth[k], "sources": [{"video_id": k}]},
                                         pool, min_videos=2)
    assert topics == [] and set(notes) == {"artist_focus_edgar_degas"}
    assert notes["artist_focus_edgar_degas"]["archive_sources"] == [{"video_id": "degas"}]
    assert {r["artist"]: r["decision"] for r in rows} == {
        "Edgar Degas": "existing_topic_noted", "Vilhelm Hammershoi": "archive_too_thin", "Edouard Manet": "in_series"}
    new, _, _ = propose_topics(clusters[:1], lambda a, k: {"videos": 5, "sources": []}, [], min_videos=2)
    assert new[0]["topic_id"] == "library_artist_edgar_degas"
    assert new[0]["verification_status"] == "needs_research"  # rotation only after measured coverage
    assert new[0]["library_cluster"]["archive_videos"] == 5


# ------------------------------------------------------------------ series import
def test_series_import_needs_measurement_and_keeps_it_when_unchanged():
    from src.series_catalog import merge_catalog, parse_catalog
    from tests.test_series_catalog_and_briefs import CATALOG, METADATA

    episodes = [e for e in parse_catalog(CATALOG) if e.key == "barok/01"]
    meta = json.loads(json.dumps(METADATA))
    doc, _ = merge_catalog({"topics": []}, episodes, meta)
    topic = doc["topics"][0]
    assert topic["verification_status"] == "needs_research"
    measured = {**topic, **apply_coverage(topic, 18, "2026-12-11")}
    again, _ = merge_catalog({"topics": [measured]}, episodes, meta)
    assert again["topics"][0]["library_coverage"] == 18
    meta["episodes"]["barok/01"]["queries"] = ["Other"]
    changed, _ = merge_catalog({"topics": [measured]}, episodes, meta)
    assert "library_coverage" not in changed["topics"][0]
    assert changed["topics"][0]["verification_status"] == "needs_research"


# ------------------------------------------------------------------ Studio library-only
def test_library_only_never_uses_the_local_pool(tmp_path: Path):
    from scripts.studio import build_studio_draft_generator
    from src.carousel_studio_server import StudioError
    from tests.test_studio_offline import _sample_local_pool_rows

    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = _sample_local_pool_rows(pool_dir, count=7)
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")
    gen = build_studio_draft_generator(pool_dir, default_count=5, library_db=tmp_path / "missing.sqlite3",
                                       cache_dir=tmp_path / "cache", allow_image_download=False, library_only=True)
    with pytest.raises(StudioError) as caught:
        gen(use_gemini=False)
    assert caught.value.payload["status"] == "library_insufficient"


def test_library_only_pinned_works_must_be_publish_ready(tmp_path: Path, monkeypatch):
    import scripts.studio as studio_mod
    from scripts.studio import build_studio_draft_generator
    from src.carousel_studio_server import StudioError
    from tests.test_studio_offline import _sample_local_pool_rows
    from tests.test_studio_pinned_selection import TOPIC

    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = _sample_local_pool_rows(pool_dir, count=7)
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")
    monkeypatch.setattr(studio_mod, "load_topic_pool", lambda: [dict(TOPIC)])
    gen = build_studio_draft_generator(pool_dir, default_count=5, library_db=None, cache_dir=tmp_path / "cache",
                                       allow_image_download=False, library_only=True)
    with pytest.raises(StudioError) as caught:  # local-pool works are not library works
        gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=[r["canonical_id"] for r in rows[:6]])
    assert caught.value.payload["status"] == "pinned_selection_failed"


def test_autopilot_studio_runs_library_only_and_maps_coverage_errors():
    import scripts.autopilot as cli
    from src.carousel_studio_server import StudioError

    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert '"--library-only"' in source

    class Service:
        def __init__(self, status):
            self.status = status

        def generate_drafts(self, **kwargs):
            raise StudioError(422, "no", payload={"status": self.status})

    with pytest.raises(CoverageMissing):
        cli.StudioAdapter(Service("insufficient_relevant_artworks")).generate({"topic_id": "t"}, pinned_ids=None,
                                                                             use_model=False)
    with pytest.raises(StudioError):  # other refusals stay real failures
        cli.StudioAdapter(Service("pinned_selection_failed")).generate({"topic_id": "t"}, pinned_ids=None,
                                                                      use_model=False)


def test_studio_cli_accepts_library_only():
    import scripts.studio as studio_mod

    assert studio_mod.parse_args(["--library-only"]).library_only is True
    assert studio_mod.parse_args([]).library_only is False


def test_pool_has_no_rotation_topic_without_coverage():
    from src.curatorial_topics import load_topic_pool

    pool = load_topic_pool()
    eligible = [t for t in pool if rotation_eligible(t)]
    assert eligible, "pool should have library-covered topics"
    assert all(t["verification_status"] == "verified_ready" and t["library_coverage"] >= 3 for t in eligible)
    series = [t for t in pool if t.get("series_id") and t.get("episode_ref")]
    assert all("library_coverage" in t for t in series)  # every archive topic measured


# ------------------------------------------------------------------ artist pool (2026-12-14)
def test_clusters_without_archive_videos_are_proposed():
    clusters = [{"key": "zorn", "artist": "Anders Zorn", "works": 12}]
    new, _, _ = propose_topics(clusters, lambda a, k: {"videos": 0, "sources": []}, [])
    assert [t["topic_id"] for t in new] == ["library_artist_anders_zorn"]
    assert "archive" not in new[0]["description_en"].lower()


def test_no_limit_by_default_and_no_duplicate_ids():
    clusters = [{"key": f"a{i}", "artist": f"Painter A{i}", "works": 9} for i in range(20)]
    pool = [{"topic_id": "library_artist_painter_a3"}]
    new, _, _ = propose_topics(clusters, lambda a, k: {"videos": 0, "sources": []}, pool)
    assert len(new) == 19
    assert "library_artist_painter_a3" not in {t["topic_id"] for t in new}


def test_workshop_and_unknown_names_make_no_topic():
    rows = [{"artist": n} for n in ["Workshop of Rubens"] * 9 + ["Unknown"] * 9 + ["Japan"] * 9]
    assert artist_clusters(rows) == []


def test_companies_and_honorifics_are_cleaned():
    from src.library_clusters import clean_artist

    assert clean_artist("Photoglob Co") == ""
    assert clean_artist("William Henry Jackson, Detroit Photographic Company") == ""
    assert clean_artist("A. W. A. Plâté Studio") == ""
    assert clean_artist("Sir Lawrence Alma-Tadema, R.A., O.M") == "Sir Lawrence Alma-Tadema"
    assert clean_artist("Richard Cosway, R.A") == "Richard Cosway"
