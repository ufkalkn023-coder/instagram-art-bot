"""Regression tests for Artfolio Studio --offline mode and online fallback behavior."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

import scripts.studio as studio_mod
from scripts.studio import (
    build_studio_draft_generator,
    build_studio_replacement_provider,
    build_studio_service,
    parse_args,
)
from src.carousel_studio_server import CarouselStudioService, StudioError


def _make_valid_image(
    path: Path,
    color: tuple[int, int, int],
    size: tuple[int, int] = (1200, 1500),
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="JPEG", quality=92)
    return path


def _sample_local_pool_rows(pool_dir: Path, count: int = 6) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx in range(1, count + 1):
        img = _make_valid_image(
            pool_dir / "images" / f"met_offline_{idx}.jpg",
            (25 * idx, 70, 130),
        )
        rows.append(
            {
                "canonical_id": f"met_offline_{idx}",
                "source": "met",
                "title": f"Nocturne Study {idx}",
                "artist": f"Local Artist {idx}",
                "date": f"188{idx}",
                "medium": "Oil on canvas",
                "institution": "The Metropolitan Museum of Art",
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                "image_path": str(img),
                "width": 1200,
                "height": 1500,
                "subjects": ["moon", "night"],
            }
        )
    return rows


def test_offline_empty_pool_and_missing_db_never_calls_fetcher(tmp_path: Path) -> None:
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    fetcher_calls = 0

    def _forbidden_fetcher(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal fetcher_calls
        fetcher_calls += 1
        raise AssertionError("fetcher must not be called in offline mode")

    gen = build_studio_draft_generator(
        pool_dir,
        fetcher=_forbidden_fetcher,
        default_count=5,
        library_db=tmp_path / "missing_archive.sqlite3",
        cache_dir=tmp_path / "cache",
        allow_image_download=False,
    )

    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False)

    assert fetcher_calls == 0
    assert exc_info.value.status == 503
    assert "Offline mode" in exc_info.value.message
    assert "sqlite_db_missing" in exc_info.value.message


def test_cli_offline_flag_blocks_network_fetch_on_empty_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    fetcher_calls = 0

    def _forbidden_pool_fetch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal fetcher_calls
        fetcher_calls += 1
        raise AssertionError("fetch_verified_museum_pool must not be called when --offline is set")

    monkeypatch.setattr(studio_mod, "fetch_verified_museum_pool", _forbidden_pool_fetch)

    args = parse_args(
        [
            "--offline",
            "--studio-dir",
            str(tmp_path / "studio"),
            "--history-path",
            str(tmp_path / "history.json"),
            "--pool-dir",
            str(pool_dir),
            "--library-db",
            str(tmp_path / "missing_archive.sqlite3"),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--queue-dir",
            str(tmp_path / "queue"),
        ]
    )
    service = build_studio_service(args)

    with pytest.raises(StudioError) as exc_info:
        service.generate_drafts(count=1, use_gemini=False)

    assert fetcher_calls == 0
    assert exc_info.value.status == 503
    assert "Offline mode" in exc_info.value.message


def test_offline_uses_valid_local_pool_without_network(tmp_path: Path) -> None:
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = _sample_local_pool_rows(pool_dir, count=6)
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")
    fetcher_calls = 0

    def _forbidden_fetcher(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal fetcher_calls
        fetcher_calls += 1
        raise AssertionError("fetcher must not be called when local pool has sufficient artworks")

    gen = build_studio_draft_generator(
        pool_dir,
        fetcher=_forbidden_fetcher,
        default_count=5,
        library_db=tmp_path / "missing_archive.sqlite3",
        cache_dir=tmp_path / "cache",
        allow_image_download=False,
    )
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    draft = service.generate_drafts(count=1, use_gemini=False)[0]

    assert fetcher_calls == 0
    assert draft["preflight"]["passed"] is True
    assert draft["selection_audit"]["source"] == "local_pool_fallback"
    assert len(draft["slides"]) == 6


def test_offline_replacement_provider_uses_local_pool_only(tmp_path: Path) -> None:
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = _sample_local_pool_rows(pool_dir, count=2)
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")

    replace_fn = build_studio_replacement_provider(
        pool_dir,
        library_db=tmp_path / "missing_archive.sqlite3",
        cache_dir=tmp_path / "cache",
        allow_image_download=False,
    )

    replacement = replace_fn(
        topic={"topic_id": "moon_night", "title_en": "Moonlight", "selection_criteria": {"search_queries": ["moon"]}},
        current_ids={"met_offline_1"},
        excluded_ids=set(),
    )
    assert replacement is not None
    assert replacement["id"] == "met_offline_2"

    exhausted = replace_fn(
        topic={"topic_id": "moon_night", "title_en": "Moonlight", "selection_criteria": {"search_queries": ["moon"]}},
        current_ids={"met_offline_1", "met_offline_2"},
        excluded_ids=set(),
    )
    assert exhausted is None


def test_online_fallback_calls_fetcher_when_local_pool_empty(tmp_path: Path) -> None:
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    fetched_rows = _sample_local_pool_rows(pool_dir, count=6)
    fetcher_calls = 0

    def _fake_fetcher(target_pool_dir: Path, *, target_count: int = 10) -> dict[str, Any]:
        nonlocal fetcher_calls
        fetcher_calls += 1
        assert target_pool_dir == pool_dir
        assert target_count >= 6
        return {"artworks": fetched_rows}

    gen = build_studio_draft_generator(
        pool_dir,
        fetcher=_fake_fetcher,
        default_count=5,
        library_db=tmp_path / "missing_archive.sqlite3",
        cache_dir=tmp_path / "cache",
        allow_image_download=True,
    )
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    draft = service.generate_drafts(count=1, use_gemini=False)[0]

    assert fetcher_calls == 1
    assert draft["preflight"]["passed"] is True
    assert draft["selection_audit"]["source"] == "local_pool_fallback"
    assert len(draft["slides"]) == 6
