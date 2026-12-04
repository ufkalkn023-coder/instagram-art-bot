"""Tests for permanent dated carousel archiving and curation policy rules."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image


def _make_slide(path: Path, size: tuple[int, int] = (1080, 1350)) -> Path:
    img = Image.new("RGB", size, color=(20, 22, 26))
    img.save(path, format="JPEG", quality=92)
    return path


def test_archive_persists_all_slides_caption_and_metadata_in_dated_folder(tmp_path):
    from src.carousel_archive import archive_published_carousel

    slides = [
        _make_slide(tmp_path / f"render_{i:02d}.jpg")
        for i in range(1, 5)
    ]
    published_at = datetime(2026, 12, 4, 15, 30, 0, tzinfo=timezone.utc)
    caption = (
        "3 museum works gathered for close visual study.\n\n"
        "1. Johannes Vermeer, The Milkmaid, c. 1660, Oil on canvas, Rijksmuseum"
    )
    metadata = {
        "package_id": "dutch-light-01",
        "theme_title": "Dutch Interior Light",
        "caption": caption,
        "artworks": [
            {"artwork_id": "rijks_sk_a_2344", "artist": "Johannes Vermeer", "title": "The Milkmaid"},
        ],
    }
    archive_root = tmp_path / "data" / "archive"

    archive_dir = archive_published_carousel(
        package_id="dutch-light-01",
        published_at=published_at,
        slide_paths=slides,
        metadata=metadata,
        archive_root=archive_root,
    )

    assert archive_dir == archive_root / "2026" / "12" / "2026-12-04_dutch-light-01"
    assert archive_dir.is_dir()

    # All slides copied in order
    archived_slides = sorted(archive_dir.glob("slide_*.jpg"))
    assert [p.name for p in archived_slides] == [
        "slide_01.jpg",
        "slide_02.jpg",
        "slide_03.jpg",
        "slide_04.jpg",
    ]
    for p in archived_slides:
        with Image.open(p) as im:
            assert im.size == (1080, 1350)

    # caption.txt and metadata.json persisted
    assert (archive_dir / "caption.txt").read_text(encoding="utf-8") == caption
    saved_meta = json.loads((archive_dir / "metadata.json").read_text(encoding="utf-8"))
    assert saved_meta["package_id"] == "dutch-light-01"
    assert saved_meta["theme_title"] == "Dutch Interior Light"
    assert saved_meta["slide_count"] == 4
    assert saved_meta["archived_slides"] == [
        "slide_01.jpg",
        "slide_02.jpg",
        "slide_03.jpg",
        "slide_04.jpg",
    ]

    # Immutable: archiving same package_id on same date again must fail
    with pytest.raises(FileExistsError):
        archive_published_carousel(
            package_id="dutch-light-01",
            published_at=published_at,
            slide_paths=slides,
            metadata=metadata,
            archive_root=archive_root,
        )


def test_curation_policy_supports_3_to_7_works_monthly_artist_cap_and_50_50_balance():
    from src.carousel_sequence import sequence_carousel_artworks
    from src.carousel_themes import CarouselFormat, CarouselThemeDefinition, ThemeFamily
    from src.museum_pool import select_balanced_carousel_candidates
    from src.quality_filter import ALLOW_UNFILTERED_ARTWORKS, meets_strict_high_res_minimum

    assert ALLOW_UNFILTERED_ARTWORKS is True
    assert meets_strict_high_res_minimum(1080, 1350) is True
    assert meets_strict_high_res_minimum(800, 1200) is False

    candidates = [
        {"canonical_id": "pub_1", "artist": "Claude Monet", "width": 1600, "height": 1200, "is_recognized": True},
        {"canonical_id": "low_res", "artist": "Edgar Degas", "width": 800, "height": 900, "is_recognized": True},
        {"canonical_id": "cap_artist", "artist": "Vincent van Gogh", "width": 1600, "height": 1400, "is_recognized": True},
        {"canonical_id": "rec_1", "artist": "Johannes Vermeer", "width": 1500, "height": 1800, "is_recognized": True},
        {"canonical_id": "rec_2", "artist": "Rembrandt van Rijn", "width": 1400, "height": 1600, "is_recognized": True},
        {"canonical_id": "disc_1", "artist": "Vilhelm Hammershoi", "width": 1500, "height": 1500, "is_recognized": False},
        {"canonical_id": "disc_2", "artist": "Helene Schjerfbeck", "width": 1200, "height": 1500, "is_recognized": False},
    ]

    selected = select_balanced_carousel_candidates(
        candidates,
        count=4,
        published_ids={"pub_1"},
        monthly_artist_counts={"vincent van gogh": 2},
    )

    selected_ids = [item["canonical_id"] for item in selected]
    assert len(selected) == 4
    assert "pub_1" not in selected_ids
    assert "low_res" not in selected_ids
    assert "cap_artist" not in selected_ids
    recognized_count = sum(1 for item in selected if item.get("is_recognized"))
    discovery_count = sum(1 for item in selected if not item.get("is_recognized"))
    assert recognized_count == 2
    assert discovery_count == 2

    # Carousel sequencing accepts 3 artworks under the updated 3-7 policy
    theme = CarouselThemeDefinition(
        id="curation_3_work_test",
        title="Interior Light",
        family=ThemeFamily.SUBJECT,
        format=CarouselFormat.THEMATIC_COLLECTION,
        description="A sufficiently detailed curation test theme.",
        primary_queries=("interior",),
        required_terms=("interior",),
    )
    three_works = [
        {
            "id": f"art_{i}",
            "title": f"Interior Study {i}",
            "artist": f"Artist {i}",
            "museum": f"Museum {i}",
            "date": str(1850 + i * 10),
            "medium": "Oil on canvas",
            "theme_relevance_score": 90 - i,
            "quality_score": 90 - i,
            "selection_score": 90 - i,
        }
        for i in range(3)
    ]
    seq_result = sequence_carousel_artworks(three_works, theme=theme)
    assert len(seq_result.ordered_artworks) == 3


def test_candidate_dimensions_falls_back_to_image_open_on_malformed_metadata(tmp_path):
    from src.museum_pool import select_balanced_carousel_candidates

    img_paths = [_make_slide(tmp_path / f"cand_{i}.jpg", size=(1200, 1500)) for i in range(4)]
    candidates = [
        {
            "canonical_id": f"met_dim_{i}",
            "artist": f"Artist {i}",
            "width": "1200px" if i == 0 else "",
            "height": "unknown",
            "image_path": str(img_paths[i]),
            "is_recognized": i < 2,
        }
        for i in range(4)
    ]

    selected = select_balanced_carousel_candidates(candidates, count=3)
    assert len(selected) == 3


def test_archive_published_carousel_concurrent_mkdtemp_staging_safe(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from src.carousel_archive import archive_published_carousel

    slides = [_make_slide(tmp_path / f"conc_{i}.jpg") for i in range(1, 5)]
    published_at = datetime(2026, 12, 4, 15, 30, 0, tzinfo=timezone.utc)
    archive_root = tmp_path / "archive"

    def _run_archive(idx: int) -> Path:
        return archive_published_carousel(
            package_id=f"concurrent-pkg-{idx}",
            published_at=published_at,
            slide_paths=slides,
            metadata={"caption": f"Caption {idx}"},
            archive_root=archive_root,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_run_archive, range(4)))

    assert len({r.name for r in results}) == 4
    assert all(r.is_dir() for r in results)
    month_dir = archive_root / "2026" / "12"
    assert [p for p in month_dir.iterdir() if p.name.startswith(".tmp_")] == []
