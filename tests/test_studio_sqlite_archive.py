"""Tests for Artfolio Studio automatic carousel generation backed by the SQLite publish_ready archive."""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from scripts.serve_archive_browser import generate_carousel_from_ids
from scripts.studio import (
    build_studio_draft_generator,
    build_studio_service,
    parse_args,
)
from src.carousel_studio_server import (
    CarouselStudioService,
    StudioError,
    create_studio_server,
)
from tests._helpers import confirm_manual_copy


def _make_valid_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (1200, 1500)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="JPEG", quality=92)
    return path


def _create_test_archive_db(db_path: Path, rows: list[dict[str, object]]) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE normalized_artworks (
            canonical_id TEXT PRIMARY KEY,
            museum_code TEXT,
            source_object_id TEXT,
            museum_name TEXT,
            museum_record_url TEXT,
            title TEXT,
            artist_name TEXT,
            creation_date TEXT,
            artistic_technique_json TEXT,
            subjects_json TEXT,
            culture TEXT,
            movement_style TEXT,
            style_or_period TEXT,
            classification TEXT,
            cultural_origin TEXT,
            origin_place TEXT,
            image_url TEXT,
            image_width INTEGER,
            image_height INTEGER,
            rights_state TEXT,
            work_copyright_status TEXT,
            image_license TEXT,
            century INTEGER,
            region TEXT,
            curator_score REAL,
            aspect_ratio REAL,
            source_tier TEXT,
            archive_tier TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE artworks_fts USING fts5(
            canonical_id UNINDEXED,
            title,
            artist_name,
            subjects_json,
            movement_style,
            classification
        )
        """
    )
    for row in rows:
        defaults = {
            "museum_code": "aic",
            "source_object_id": str(row["canonical_id"]).split("_", 1)[-1],
            "museum_name": "Art Institute of Chicago",
            "museum_record_url": f"https://www.artic.edu/artworks/{row['canonical_id']}",
            "title": "Moonlit Harbor Study",
            "artist_name": "Artist One",
            "creation_date": "1885",
            "artistic_technique_json": json.dumps(["Oil on canvas"]),
            "subjects_json": json.dumps(["moon", "night", "nocturne"]),
            "culture": "French",
            "movement_style": "Impressionism",
            "style_or_period": "19th century",
            "classification": "Painting",
            "cultural_origin": "France",
            "origin_place": "Paris",
            "image_url": f"https://example.org/images/{row['canonical_id']}.jpg",
            "image_width": 1200,
            "image_height": 1500,
            "rights_state": "verified_open_usable",
            "work_copyright_status": "public_domain",
            "image_license": "CC0-1.0",
            "century": 19,
            "region": "Europe",
            "curator_score": 88.0,
            "aspect_ratio": 0.8,
            "source_tier": "tier1",
            "archive_tier": "publish_ready",
        }
        defaults.update(row)
        cols = list(defaults.keys())
        placeholders = ",".join("?" for _ in cols)
        conn.execute(
            f"INSERT INTO normalized_artworks ({','.join(cols)}) VALUES ({placeholders})",
            [defaults[c] for c in cols],
        )
        conn.execute(
            "INSERT INTO artworks_fts (canonical_id, title, artist_name, subjects_json, movement_style, classification) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                defaults["canonical_id"],
                defaults["title"],
                defaults["artist_name"],
                defaults["subjects_json"],
                defaults["movement_style"],
                defaults["classification"],
            ],
        )
    conn.commit()
    conn.close()
    return db_path


def _sample_moon_rows(count: int = 8) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for idx in range(1, count + 1):
        rows.append(
            {
                "canonical_id": f"aic_moon_{idx}",
                "museum_code": "aic" if idx % 2 else "met",
                "museum_name": "Art Institute of Chicago" if idx % 2 else "The Metropolitan Museum of Art",
                "title": f"Moonlight Over Harbor {idx}",
                "artist_name": f"Nocturne Painter {idx}",
                "creation_date": str(1880 + idx),
                "subjects_json": json.dumps(["moon", "night", "nocturne", "moonlight"]),
                "curator_score": 95.0 - idx,
                "archive_tier": "publish_ready",
            }
        )
    # Add ineligible rows that MUST be excluded
    rows.append(
        {
            "canonical_id": "aic_research_only_1",
            "title": "Moonlight Research Only",
            "artist_name": "Research Artist",
            "curator_score": 99.0,
            "archive_tier": "research_only",
        }
    )
    rows.append(
        {
            "canonical_id": "aic_broken_1",
            "title": "Moonlight Broken Tier",
            "artist_name": "Broken Artist",
            "curator_score": 99.0,
            "archive_tier": "broken_image",
        }
    )
    rows.append(
        {
            "canonical_id": "aic_copyrighted_1",
            "title": "Moonlight Restricted",
            "artist_name": "Restricted Artist",
            "curator_score": 99.0,
            "rights_state": "restricted",
            "work_copyright_status": "in_copyright",
            "archive_tier": "publish_ready",
        }
    )
    return rows


def test_studio_automatic_generation_uses_sqlite_publish_ready_archive_and_6_slides(tmp_path: Path) -> None:
    db_path = _create_test_archive_db(tmp_path / "archive.sqlite3", _sample_moon_rows(8))
    cache_dir = tmp_path / "cache"
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    for idx in range(1, 9):
        _make_valid_image(cache_dir / f"aic_moon_{idx}.jpg", (30 * idx % 255, 50, 90))

    args = parse_args(
        [
            "--studio-dir",
            str(tmp_path / "studio"),
            "--pool-dir",
            str(pool_dir),
            "--library-db",
            str(db_path),
            "--cache-dir",
            str(cache_dir),
            "--queue-dir",
            str(tmp_path / "queue"),
            "--history-path",
            str(tmp_path / "history.json"),
            "--offline",
        ]
    )
    service = build_studio_service(args)
    server = create_studio_server(service, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        html = urllib.request.urlopen(f"{base_url}/").read().decode("utf-8")
        marker = '<script id="studio-config" type="application/json">'
        start = html.index(marker) + len(marker)
        end = html.index("</script>", start)
        token = json.loads(html[start:end])["token"]

        req = urllib.request.Request(
            f"{base_url}/api/generate",
            data=json.dumps({"count": 1, "use_gemini": False, "topic_id": "motif_moon_and_nocturnes"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base_url,
                "X-Artfolio-Studio": token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 201
            payload = json.loads(resp.read().decode("utf-8"))

        draft = payload["generated"][0]
        assert len(draft["slides"]) == 6
        assert len(draft["artworks"]) == 5
        assert draft["cover_artwork"] is not None
        cover_id = draft["cover_artwork"]["canonical_id"]
        inner_ids = [art["canonical_id"] for art in draft["artworks"]]
        assert cover_id not in inner_ids
        assert len(set([cover_id, *inner_ids])) == 6
        assert all(cid.startswith("aic_moon_") for cid in [cover_id, *inner_ids])
        assert draft["library_origin"] == "sqlite"
        assert draft["selection_audit"]["source"] == "sqlite_archive"
        assert draft["selection_audit"]["archive_tier"] == "publish_ready"
        assert draft["selection_audit"]["sqlite_artworks_used"] == 6
        assert draft["selection_audit"]["cache_hits"] == 6
        assert draft["selection_audit"]["copy_origin"] == "offline_template"
        assert draft["preflight"]["passed"] is True

        # Approval flow must still work cleanly on 6-slide archive drafts once a reviewer
        # replaces the offline template copy (publish gate blocks awaiting_model).
        confirm_manual_copy(service, draft)
        approved = service.approve_package(draft["id"])
        assert approved["status"] == "approved"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_studio_archive_corrupt_cached_image_uses_verified_fallback_replacement(tmp_path: Path) -> None:
    rows = _sample_moon_rows(8)
    db_path = _create_test_archive_db(tmp_path / "archive.sqlite3", rows)
    cache_dir = tmp_path / "cache"
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    # Make aic_moon_1 corrupt on disk; aic_moon_2..8 are healthy cached images
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "aic_moon_1.jpg").write_bytes(b"not-a-valid-jpeg-image")
    for idx in range(2, 9):
        _make_valid_image(cache_dir / f"aic_moon_{idx}.jpg", (25 * idx, 70, 120))

    # Disable prefer_cached via direct selector check AND verify Studio offline flow skips/replaces corrupt image
    args = parse_args(
        [
            "--studio-dir",
            str(tmp_path / "studio"),
            "--pool-dir",
            str(pool_dir),
            "--library-db",
            str(db_path),
            "--cache-dir",
            str(cache_dir),
            "--offline",
        ]
    )
    service = build_studio_service(args)
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id="motif_moon_and_nocturnes")[0]
    all_ids = [draft["cover_artwork"]["canonical_id"], *[a["canonical_id"] for a in draft["artworks"]]]
    assert "aic_moon_1" not in all_ids
    assert len(set(all_ids)) == 6
    assert draft["preflight"]["passed"] is True

    # Also test explicit primary failure triggering fallback replacement in select_artworks_for_topic
    from src.curatorial_selector import load_archive_publish_ready_artworks, select_artworks_for_topic

    candidates = load_archive_publish_ready_artworks(db_path, cache_dirs=(cache_dir,))
    topic = {
        "topic_id": "motif_moon_and_nocturnes",
        "title_en": "The Moon as a Lantern in Night Paintings",
        "selection_criteria": {"required_keywords": ["moon", "nocturne"], "min_works": 6, "target_works": 6},
    }
    res = select_artworks_for_topic(
        topic,
        candidates=candidates,
        fetch_live=False,
        download_images=False,
        validate_local_images=True,
        prefer_cached=False,
        cache_dir=cache_dir,
        cache_dirs=(cache_dir,),
        min_works=6,
        target_works=6,
        fallback_count=3,
    )
    assert res.sufficient is True
    assert len(res.selected) == 6
    assert len(res.replacements) == 1
    assert res.replacements[0]["replaced_artwork"]["canonical_id"] == "aic_moon_1"
    assert res.replacements[0]["selected_artwork"]["canonical_id"] == "aic_moon_7"
    assert len(res.failed_candidates) == 1
    assert res.failed_candidates[0]["canonical_id"] == "aic_moon_1"


def test_studio_archive_insufficient_topic_reports_clear_error(tmp_path: Path) -> None:
    # Only 3 matching publish_ready works (need 6: 1 cover + 5 inner)
    db_path = _create_test_archive_db(tmp_path / "archive.sqlite3", _sample_moon_rows(3))
    # Add 5 unrelated works so archive_pool >= 6 overall, but moon topic has only 3
    conn = sqlite3.connect(db_path)
    for idx in range(1, 6):
        conn.execute(
            """
            INSERT INTO normalized_artworks (
                canonical_id, museum_code, source_object_id, museum_name, museum_record_url,
                title, artist_name, creation_date, artistic_technique_json, subjects_json,
                image_url, image_width, image_height, rights_state, work_copyright_status,
                image_license, curator_score, archive_tier
            ) VALUES (?, 'met', ?, 'The Metropolitan Museum of Art', ?, ?, ?, '1875', ?, ?, ?, 1200, 1500,
                      'verified_open_usable', 'public_domain', 'CC0-1.0', 80.0, 'publish_ready')
            """,
            [
                f"met_fruit_{idx}",
                str(idx),
                f"https://www.metmuseum.org/art/collection/search/{idx}",
                f"Still Life with Apples {idx}",
                f"Fruit Painter {idx}",
                json.dumps(["Oil on canvas"]),
                json.dumps(["apples", "still life"]),
                f"https://example.org/fruit_{idx}.jpg",
            ],
        )
    conn.commit()
    conn.close()

    cache_dir = tmp_path / "cache"
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    for idx in range(1, 4):
        _make_valid_image(cache_dir / f"aic_moon_{idx}.jpg", (40 * idx, 60, 100))

    gen = build_studio_draft_generator(
        pool_dir,
        default_count=5,
        library_db=db_path,
        cache_dir=cache_dir,
        allow_image_download=False,
    )
    with pytest.raises(StudioError) as exc_info:
        gen(use_gemini=False, topic_id="motif_moon_and_nocturnes")
    assert exc_info.value.status == 422
    assert "yeterli publish_ready arşiv eseri bulunamadı" in exc_info.value.message


def test_studio_safe_fallback_to_local_pool_when_sqlite_missing(tmp_path: Path) -> None:
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    rows = []
    for idx in range(1, 7):
        img = _make_valid_image(pool_dir / "images" / f"met_pool_{idx}.jpg", (30 * idx, 80, 130))
        rows.append(
            {
                "canonical_id": f"met_pool_{idx}",
                "source": "met",
                "title": f"Moonlight Study {idx}",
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
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")

    gen = build_studio_draft_generator(
        pool_dir,
        default_count=5,
        library_db=tmp_path / "nonexistent_archive.sqlite3",
        cache_dir=tmp_path / "cache",
        allow_image_download=False,
    )
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    draft = service.generate_drafts(count=1, use_gemini=False)[0]
    assert draft["preflight"]["passed"] is True
    assert len(draft["slides"]) == 6
    assert draft["library_origin"] == "local_pool"
    assert draft["selection_audit"]["source"] == "local_pool_fallback"
    assert draft["selection_audit"]["source_fallback_used"] is True
    assert "sqlite_db_missing" in str(draft["selection_audit"]["source_fallback_reason"])


def test_manual_archive_browser_flow_remains_intact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.serve_archive_browser as archive_browser

    db_path = _create_test_archive_db(tmp_path / "archive.sqlite3", _sample_moon_rows(6))
    studio_dir = tmp_path / "studio"
    fake_repo = tmp_path / "repo"
    cache_dir = fake_repo / "output" / "image_cache"
    for idx in range(1, 7):
        _make_valid_image(cache_dir / f"aic_moon_{idx}.jpg", (35 * idx, 55, 110))
    monkeypatch.setattr(archive_browser, "REPO_ROOT", fake_repo)

    ids = [f"aic_moon_{idx}" for idx in range(1, 7)]
    res = generate_carousel_from_ids(
        db_path,
        ids,
        headline="Nocturne Studies Across Six Paintings",
        output_root=studio_dir,
    )
    assert res["slide_count"] == 6
    assert res["preflight_passed"] is True

    service = CarouselStudioService(studio_dir)
    pkg = service.get_package(res["package_id"])
    assert len(pkg["slides"]) == 6
    assert pkg["cover_artwork"]["canonical_id"] == "aic_moon_1"
    assert [a["canonical_id"] for a in pkg["artworks"]] == ids[1:]
