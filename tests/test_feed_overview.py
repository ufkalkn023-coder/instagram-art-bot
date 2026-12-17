from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from src.feed_overview import build_overview, local_queue_covers, studio_index

NOW = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)


def _pkg(qid: str, state: str, *, fmt: str = "carousel", approval: str = "approved", studio: str | None = None,
         theme: str = "", caption: str = "") -> dict:
    meta = {"approval_status": approval, "carousel_theme": theme}
    if studio:
        meta["studio_package_id"] = studio
    return {"id": qid, "state": state, "reason": None, "created_at": "2026-12-13T03:00:00Z",
            "content": {"publication_format": fmt, "publication_metadata": meta, "caption": caption}}


def _build(**overrides):
    args = dict(now=NOW, queue_packages=[], history=[], stock={"stock_days": 3, "ready_count": 3},
                schedule={"status": "WAITING_COOLDOWN", "next_attempt_at": "2026-12-13T17:17:00Z"},
                brake={"engaged": False}, production=None, snapshots=[], studio={})
    args.update(overrides)
    return build_overview(**args)


def test_queue_keeps_order_and_gives_one_estimated_day_each() -> None:
    studio = {"pkg-a": {"title": "Vermeer rooms", "cover": "/c/a.jpg"}}
    overview = _build(queue_packages=[
        _pkg("q1", "CONSUMED", studio="pkg-x"),
        _pkg("q2", "READY", studio="pkg-a"),
        _pkg("q3", "READY", theme="Gold leaf"),
        _pkg("q4", "READY", fmt="single", approval="safe_fallback", caption="Title: Beaker\nmore"),
        _pkg("q5", "QUARANTINED"),
    ], studio=studio)
    assert [row["queue_id"] for row in overview["queue"]] == ["q2", "q3"]
    assert overview["queue"][0]["title"] == "Vermeer rooms"
    assert overview["queue"][0]["cover"] == "/c/a.jpg"
    assert overview["queue"][1]["title"] == "Gold leaf"
    assert overview["queue"][0]["estimated_at"] == "2026-12-13T17:17:00Z"
    assert overview["queue"][1]["estimated_at"] == "2026-12-14T17:17:00Z"
    assert overview["fallback"] == [{"queue_id": "q4", "format": "single", "title": "Title: Beaker"}]


def test_published_rows_are_newest_first_with_best_window_metrics_and_artwork_match() -> None:
    studio = {"pkg-old": {"title": "Older", "artwork_ids": ["a1"], "status": "approved"},
              "pkg-new": {"title": "Still life compared", "cover": "/c/new.jpg",
                          "artwork_ids": ["a1", "a2", "a3", "a4"], "status": "approved"}}
    history = [
        {"id": "p1", "posted_at": "2026-12-10T22:42:10Z", "media_id": "m1", "permalink": "https://www.instagram.com/p/1/",
         "artwork_ids": ["z9"]},
        {"id": "p2", "posted_at": "2026-12-12T17:40:40Z", "media_id": "m2", "permalink": "https://www.instagram.com/p/2/",
         "artwork_ids": ["a1", "a2", "a3", "a5"]},
    ]
    snapshots = [
        {"publication_id": "p2", "media_id": "m2", "target_age_hours": 1, "metrics": {"reach": 2}},
        {"publication_id": "p2", "media_id": "m2", "target_age_hours": 6, "metrics": {"reach": 6, "saved": 1}},
        {"publication_id": "p2", "media_id": "m2", "target_age_hours": 24, "metrics": {}},
    ]
    overview = _build(history=history, snapshots=snapshots, studio=studio)
    first, second = overview["published"]
    assert first["publication_id"] == "p2"
    assert first["studio_package_id"] == "pkg-new"
    assert first["title"] == "Still life compared"
    assert first["cover"] == "/c/new.jpg"
    assert first["metrics"]["window_hours"] == 6 and first["metrics"]["reach"] == 6 and first["metrics"]["saved"] == 1
    assert second["title"] is None and second["metrics"] is None


def test_summary_fields_and_last_autopilot_run() -> None:
    overview = _build(brake={"engaged": True, "reason": "no_publication_2_days", "engaged_at": "2026-12-12T05:00:00Z"},
                      production={"runs": [{"started_at": "s0"}, {"started_at": "s1", "action": "produced", "attempts": 3,
                                                                   "gate_failures": 1, "failure_reasons": {"text": 1},
                                                                   "approved": [{"title": "Gold"}]}]})
    assert overview["brake"] == {"engaged": True, "reason": "no_publication_2_days", "engaged_at": "2026-12-12T05:00:00Z"}
    assert overview["autopilot"]["approved"] == ["Gold"] and overview["autopilot"]["gate_failures"] == 1
    assert overview["stock"] == {"stock_days": 3, "ready_count": 3}
    assert overview["schedule"]["next_attempt_at"] == "2026-12-13T17:17:00Z"


def test_local_indexes_read_titles_covers_and_queue_images(tmp_path: Path) -> None:
    pkg = tmp_path / "packages" / "pkg-a"
    (pkg / "slides").mkdir(parents=True)
    (pkg / "slides" / "slide_01_cover.jpg").write_bytes(b"x")
    (pkg / "manifest.json").write_text(json.dumps({"theme_title": "T", "status": "approved",
                                                   "slides": ["slide_01_cover.jpg"],
                                                   "artworks": [{"canonical_id": "a1"}]}), encoding="utf-8")
    (tmp_path / "packages" / "broken").mkdir()
    queue = tmp_path / "queue" / "q1"
    queue.mkdir(parents=True)
    (queue / "media-0.jpg").write_bytes(b"x")
    index = studio_index(tmp_path / "packages")
    assert index["pkg-a"]["title"] == "T" and index["pkg-a"]["artwork_ids"] == ["a1"]
    assert index["pkg-a"]["cover"].endswith("slide_01_cover.jpg")
    assert "broken" not in index
    assert local_queue_covers(tmp_path / "queue") == {"q1": str(queue / "media-0.jpg")}


def test_six_hourly_queue_gets_four_estimated_times_a_day_and_settles_on_window_starts() -> None:
    # Live case 2026-12-17: a 16:32 UTC success, so the next attempt is 22:32:58 (completion + 6 h).
    # Late completions keep pushing by six hours until one lands within an hour of a window
    # start (18:33 after the 18:17 window opens); from then on posts follow the window starts.
    now = datetime(2026, 12, 17, 19, 0, tzinfo=timezone.utc)
    overview = _build(now=now, queue_packages=[_pkg(f"q{i}", "READY") for i in range(6)],
                      schedule={"status": "WAITING_COOLDOWN", "next_attempt_at": "2026-12-17T22:32:58Z",
                                "cadence": "six_hourly_utc17", "post_interval_hours": 6})
    assert [row["estimated_at"] for row in overview["queue"]] == [
        "2026-12-17T22:43:00Z", "2026-12-18T05:33:00Z", "2026-12-18T11:43:00Z",
        "2026-12-18T18:33:00Z", "2026-12-19T00:33:00Z", "2026-12-19T06:33:00Z"]
    assert overview["schedule"]["cadence"] == "six_hourly_utc17"


def test_six_hourly_estimate_starts_now_when_the_next_attempt_has_passed() -> None:
    now = datetime(2026, 12, 18, 0, 20, tzinfo=timezone.utc)
    overview = _build(now=now, queue_packages=[_pkg("q1", "READY"), _pkg("q2", "READY")],
                      schedule={"status": "READY", "next_attempt_at": "2026-12-17T18:17:00Z",
                                "cadence": "six_hourly_utc17"})
    assert [row["estimated_at"] for row in overview["queue"]] == ["2026-12-18T00:33:00Z", "2026-12-18T06:33:00Z"]
