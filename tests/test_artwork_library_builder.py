"""Unit tests for scripts/build_artwork_library.py and curatorial_selector SQLite compatibility."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.build_artwork_library import UPSERT_SQL, init_db, load_local_pool_rows, normalize_and_rebuild_fts
from src.curatorial_selector import load_library_candidates_for_topic


def test_sqlite_library_compatible_with_curatorial_selector(tmp_path: Path):
    pool_index = tmp_path / "pool_index.json"
    pool_index.write_text(
        json.dumps(
            {
                "artworks": [
                    {
                        "canonical_id": "smk_KMS8575",
                        "source": "smk",
                        "artist": "Julius Paulsen",
                        "title": "Evening Landscape in Moonlight",
                        "date": "1886",
                        "institution": "Statens Museum for Kunst",
                        "museum_url": "https://open.smk.dk/artwork/image/KMS8575",
                        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                        "image_url": "https://api.smk.dk/api/v1/thumbnail/test.jpg",
                        "medium": "Oil on canvas",
                        "description": "Nocturnal twilight landscape",
                        "width": 1600,
                        "height": 1042,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    rows = load_local_pool_rows(pool_index)
    assert len(rows) == 1
    assert rows[0]["canonical_id"] == "smk_KMS8575"

    db_path = tmp_path / "artfolio_knowledge_v1_4_1.sqlite3"
    conn = init_db(db_path)
    with conn:
        conn.executemany(UPSERT_SQL, rows)
    fts_count = normalize_and_rebuild_fts(conn)
    assert fts_count == 1
    century = conn.execute("SELECT century FROM normalized_artworks WHERE canonical_id = 'smk_KMS8575'").fetchone()[0]
    assert century == 19
    conn.close()

    topic = {
        "title_en": "Moonlight Landscapes",
        "selection_criteria": {"search_queries": ["moonlight landscape"]},
    }
    found = load_library_candidates_for_topic(topic, library_db=db_path, pool_index_path=tmp_path / "missing.json")
    assert len(found) == 1
    rec = found[0]
    assert rec["source"] == "smk"
    assert rec["source_id"] == "KMS8575"
    assert rec["title"] == "Evening Landscape in Moonlight"
    assert rec["medium"] == "Oil on canvas"
    assert rec["library_origin"] == "sqlite"
    assert rec["is_public_domain"] is True

    from scripts.serve_archive_browser import query_artworks, query_stats

    stats = query_stats(db_path)
    assert stats["total"] == 1
    search_res = query_artworks(db_path, q="moonlight")
    assert search_res["total"] == 1
    assert search_res["items"][0]["canonical_id"] == "smk_KMS8575"


def test_color_mood_extractor_classifies_nocturne_and_gold():
    import io
    from PIL import Image
    from scripts.extract_archive_colors import analyze_image_bytes

    buf_blue = io.BytesIO()
    Image.new("RGB", (64, 64), (20, 42, 92)).save(buf_blue, format="JPEG")
    hex_b, mood_b, lum_b, sat_b = analyze_image_bytes(buf_blue.getvalue())
    assert hex_b.startswith("#")
    assert mood_b == "midnight_blue"
    assert 0.0 <= lum_b <= 1.0 and 0.0 <= sat_b <= 1.0

    buf_gold = io.BytesIO()
    Image.new("RGB", (64, 64), (218, 165, 58)).save(buf_gold, format="JPEG")
    _hex_g, mood_g, _lum_g, _sat_g = analyze_image_bytes(buf_gold.getvalue())
    assert mood_g == "warm_gold"
