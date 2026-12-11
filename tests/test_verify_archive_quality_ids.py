"""Targeted archive verification (--ids): named works only, no archive-wide changes."""
import sqlite3

from scripts import verify_archive_quality as vaq


def _db(tmp_path):
    path = tmp_path / "lib.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE normalized_artworks (canonical_id TEXT PRIMARY KEY, museum_code TEXT, image_url TEXT, "
                 "curator_score REAL, source_tier TEXT, archive_tier TEXT, image_verified_status TEXT, rights_state TEXT)")
    rows = [
        ("nga_1", "nga", "https://x/1.jpg", 96, "official_museum", "research_only", "unverified", "verified_open_usable"),
        ("nga_2", "nga", "https://x/2.jpg", 90, "official_museum", "research_only", "unverified", "verified_open_usable"),
        ("nga_3", "nga", "https://x/3.jpg", 95, "official_museum", "research_only", "unverified", "verified_open_usable"),
        ("vam_4", "vam", "https://x/4.jpg", 95, "official_museum", "research_only", "unverified", "excluded_noncommercial"),
        ("nga_5", "nga", "https://x/5.jpg", 10, "official_museum", "research_only", "unverified", "verified_open_usable"),
    ]
    conn.executemany("INSERT INTO normalized_artworks VALUES (?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return path


def _tiers(path):
    with sqlite3.connect(path) as conn:
        return dict(conn.execute("SELECT canonical_id, archive_tier FROM normalized_artworks").fetchall())


def test_ids_mode_promotes_only_named_open_works(tmp_path, monkeypatch):
    path = _db(tmp_path)
    checked = []
    monkeypatch.setattr(vaq, "_check_url", lambda url: (checked.append(url) or (url != "https://x/2.jpg", "http_404")))
    summary = vaq.run_quality_verification(path, only_ids=["nga_1", "nga_2", "vam_4", "nga_5"], workers=1)
    assert sorted(checked) == ["https://x/1.jpg", "https://x/2.jpg"]  # non-commercial and low score never checked
    assert summary["quarantined_low_quality"] == 0
    assert _tiers(path) == {"nga_1": "publish_ready", "nga_2": "broken_image", "nga_3": "research_only",
                            "vam_4": "research_only", "nga_5": "research_only"}
