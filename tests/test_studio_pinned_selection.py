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
