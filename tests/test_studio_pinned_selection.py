"""Studio drafts from an explicit, ordered artwork list (curatorial_selector pinned_ids).

Launch prep 2026-12-09: verified packages are rebuilt from their labelled works. The pinned
path never fills a gap with another work: an ineligible pinned work fails the draft.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import scripts.studio as studio_mod
from scripts.studio import build_studio_draft_generator
from src.carousel_studio_server import CarouselStudioService, StudioError
from tests.test_studio_offline import _sample_local_pool_rows

TOPIC = {
    "topic_id": "moon_night_pinned",
    "title_en": "Moonlight Over Quiet Water",
    "title_tr": "Sessiz Suyun Üzerinde Ay Işığı",
    "category": "atmosphere",
    "description_en": "Night scenes lit by the moon.",
    "selection_criteria": {"search_queries": ["moon", "night"]},
}


def _generator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int = 7):
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = _sample_local_pool_rows(pool_dir, count=count)
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")
    monkeypatch.setattr(studio_mod, "load_topic_pool", lambda: [dict(TOPIC)])
    gen = build_studio_draft_generator(
        pool_dir,
        fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")),
        default_count=5,
        library_db=None,
        cache_dir=tmp_path / "cache",
        allow_image_download=False,
    )
    return gen, [r["canonical_id"] for r in rows]


def test_pinned_ids_fix_cover_and_inner_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gen, ids = _generator(tmp_path, monkeypatch)
    pinned = [ids[6], ids[2], ids[0], ids[4], ids[1], ids[3]]
    draft = gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=pinned)
    assert draft["cover_artwork"]["canonical_id"] == pinned[0]
    assert [a["canonical_id"] for a in draft["artworks"]] == pinned[1:]
    assert draft["selection_audit"]["source"] == "pinned_selection"


def test_a_listed_topic_never_triggers_the_library_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """discover_topics reads every publish_ready work; for a topic the lists know its result was thrown away."""
    gen, ids = _generator(tmp_path, monkeypatch)
    monkeypatch.setattr(studio_mod, "discover_topics",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no library scan")))
    draft = gen(use_gemini=False, topic_id=TOPIC["topic_id"].upper(), pinned_ids=ids[:6])
    assert draft["selection_audit"]["source"] == "pinned_selection"


def test_a_topic_only_discovery_knows_is_still_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gen, ids = _generator(tmp_path, monkeypatch)
    monkeypatch.setattr(studio_mod, "load_topic_pool", lambda: [])
    monkeypatch.setattr(studio_mod, "discover_topics", lambda *a, **k: [dict(TOPIC)])
    draft = gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=ids[:6])
    assert draft["cover_artwork"]["canonical_id"] == ids[0]
    monkeypatch.setattr(studio_mod, "discover_topics", lambda *a, **k: [])
    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=ids[:6])
    assert exc_info.value.status == 404


def test_pinned_work_that_is_excluded_fails_instead_of_being_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen, ids = _generator(tmp_path, monkeypatch)
    pinned = ids[:6]
    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=pinned, exclude_ids={ids[3]})
    assert exc_info.value.status == 422
    assert ids[3] in json.dumps(exc_info.value.payload)


def test_pinned_ids_need_a_topic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gen, ids = _generator(tmp_path, monkeypatch)
    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False, pinned_ids=ids[:6])
    assert exc_info.value.status == 400


def test_service_passes_pinned_ids_and_excludes_other_drafts(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    def fake_generator(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        raise StudioError(422, "stop after capture")

    service = CarouselStudioService(tmp_path / "studio", draft_generator=fake_generator)
    with pytest.raises(StudioError):
        service.generate_drafts(count=1, topic_id="t1", pinned_ids=["a", "b", "c", "d", "e", "f"])
    assert seen[0]["pinned_ids"] == ["a", "b", "c", "d", "e", "f"]
    with pytest.raises(StudioError) as exc_info:
        service.generate_drafts(count=2, topic_id="t1", pinned_ids=["a", "b", "c", "d", "e", "f"])
    assert exc_info.value.status == 400


def _capturing_service(tmp_path: Path):
    seen: list[dict[str, Any]] = []

    def fake_generator(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        raise StudioError(422, "stop after capture")

    return CarouselStudioService(tmp_path / "studio", draft_generator=fake_generator), seen


@pytest.mark.parametrize("n", [3, 11])
def test_pinned_ids_count_outside_4_to_10_is_refused(tmp_path: Path, n: int) -> None:
    service, seen = _capturing_service(tmp_path)
    with pytest.raises(StudioError) as exc_info:
        service.generate_drafts(count=1, topic_id="t1", pinned_ids=[f"id{i}" for i in range(n)])
    assert exc_info.value.status == 400
    assert not seen


def test_duplicate_pinned_id_is_refused(tmp_path: Path) -> None:
    service, seen = _capturing_service(tmp_path)
    with pytest.raises(StudioError) as exc_info:
        service.generate_drafts(count=1, topic_id="t1", pinned_ids=["a", "b", "c", "a", "d"])
    assert exc_info.value.status == 400
    assert "a" in str(exc_info.value)
    assert not seen


def test_pinned_work_not_publish_ready_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import library_collection as lc

    db = tmp_path / "lib.sqlite3"
    conn = lc.open_library(db)
    for cid, tier in [("ok_1", "publish_ready"), ("ok_2", "publish_ready"), ("ok_3", "publish_ready"),
                      ("raw_4", "research_only")]:
        conn.execute(
            "INSERT INTO normalized_artworks (artistic_technique_json, subjects_json, work_copyright_status, "
            "canonical_id, source_object_id, museum_name, museum_code, title, artist_name, creation_date, "
            "classification, image_url, image_width, image_height, image_license, rights_state, curator_score, "
            "archive_tier, dedup_key) VALUES ('[]','[]','public_domain',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, cid, "nga", "nga", f"Moon night {cid}", "Jan Steen", "1660", "Painting",
             f"https://api.nga.gov/iiif/{cid}/full/full/0/default.jpg", 2000, 1600, "CC0-1.0",
             "verified_open_usable", 85.0, tier, f"jan steen::{cid}"))
    conn.commit()
    conn.close()
    monkeypatch.setattr(studio_mod, "load_topic_pool", lambda: [dict(TOPIC)])
    gen = build_studio_draft_generator(tmp_path / "pool", library_db=db, cache_dir=tmp_path / "cache",
                                       allow_image_download=False,
                                       fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")))
    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=["ok_1", "ok_2", "ok_3", "raw_4"])
    assert exc_info.value.status == 400
    assert "raw_4" in str(exc_info.value)


def test_pinned_draft_with_unreadable_library_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(studio_mod, "load_topic_pool", lambda: [dict(TOPIC)])
    gen = build_studio_draft_generator(tmp_path / "pool", library_db=tmp_path / "missing.sqlite3",
                                       cache_dir=tmp_path / "cache", allow_image_download=False,
                                       fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")))
    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False, topic_id=TOPIC["topic_id"], pinned_ids=["a", "b", "c", "d"])
    assert exc_info.value.status == 503


def test_work_first_pinned_works_skip_only_the_title_word_checks() -> None:
    """Owner decision 2026-12-16 (#298): for a work-first topic the review judges fit, so pinned
    works without title-word evidence are kept; rights and image checks still reject."""
    from src.curatorial_selector import _select_artworks_for_topic as select

    def work(cid, **extra):
        return {"canonical_id": cid, "id": cid, "title": f"Still Life {cid}", "artist": "Ada Painter",
                "date": "1650", "museum": "National Gallery of Art", "image_url": f"https://example.org/{cid}.jpg",
                "image_width": 2000, "image_height": 1600, "is_public_domain": True,
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN", "license": "CC0-1.0", **extra}

    works = [work(f"nga_{i}") for i in range(6)]
    topic = {"topic_id": "work_first_tables-01", "title_en": "Tables dressed in cloth and carpet",
             "description_en": "A carpet covers every table.", "category": "work_first",
             "selection_criteria": {"search_queries": ["table"]}}
    pinned = [w["canonical_id"] for w in works]
    kwargs = dict(candidates=works, min_works=6, target_works=6, pinned_ids=pinned)
    assert select(topic, **kwargs).sufficient
    assert not select({**topic, "category": "shared_motif"}, **kwargs).sufficient  # written topics unchanged
    works[2] = work("nga_2", is_public_domain=False, rights_status="IN_COPYRIGHT", license="")
    assert not select(topic, **{**kwargs, "candidates": works}).sufficient  # rights stay hard


def test_pinned_draft_finds_a_topic_carried_by_a_work_first_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backlog #298: a work-first topic is not in the pool; the spec carries it."""
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = _sample_local_pool_rows(pool_dir, count=7)
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")
    monkeypatch.setattr(studio_mod, "load_topic_pool", lambda: [])
    carried = {**TOPIC, "topic_id": "work_first_moon-01", "category": "work_first"}
    gen = build_studio_draft_generator(
        pool_dir, fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")), default_count=5,
        library_db=None, cache_dir=tmp_path / "cache", allow_image_download=False,
        extra_topics=lambda: [carried])
    ids = [r["canonical_id"] for r in rows]
    draft = gen(use_gemini=False, topic_id="work_first_moon-01", pinned_ids=ids[:6])
    assert draft["cover_artwork"]["canonical_id"] == ids[0]
    no_extra = build_studio_draft_generator(
        pool_dir, fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")), default_count=5,
        library_db=None, cache_dir=tmp_path / "cache", allow_image_download=False)
    with pytest.raises(StudioError) as exc_info:
        no_extra(use_gemini=False, topic_id="work_first_moon-01", pinned_ids=ids[:6])
    assert exc_info.value.status == 404


def test_curated_spec_topics_reads_work_first_specs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.autopilot as autopilot

    curated = tmp_path / "curated"
    (curated / "auto").mkdir(parents=True)
    spec = {"key": "moon-01", "topic_id": "work_first_moon-01", "pinned_ids": [],
            "topic": {"topic_id": "work_first_moon-01", "title_en": "Moon", "category": "work_first"}}
    (curated / "auto" / "moon-01.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(autopilot, "DEFAULT_CURATED_DIR", curated)
    monkeypatch.setattr(autopilot.load_curated_specs, "__defaults__", (curated,))
    assert [t["topic_id"] for t in studio_mod.curated_spec_topics()] == ["work_first_moon-01"]
