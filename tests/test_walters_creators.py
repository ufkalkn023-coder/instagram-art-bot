"""Fixture-only unit and migration tests for Walters creator resolution."""

from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_artwork_library import FTS_REBUILD_SQL, SCHEMA_SQL  # noqa: E402
from scripts.fix_walters_creators import run_migration  # noqa: E402
from src import artwork_enrichment as ae  # noqa: E402
from src.library_collectors import PoliteClient, fetch_walters, normalize_walters  # noqa: E402
from src.walters_creators import (  # noqa: E402
    WaltersCreator,
    build_walters_role_index,
    get_cached_walters_creator_map,
    get_cached_walters_role_index,
    load_walters_creator_map_from_rows,
    resolve_walters_creators,
)


def _sample_creator_map() -> dict[str, WaltersCreator]:
    return load_walters_creator_map_from_rows(
        [
            {"id": "6741", "name": "Riza 'Abbasi", "sort_name": "'Abbasi, Riza", "date": " (Persian, ca. 1565-1635)", "CreatorURL": "https://art.thewalters.org/browse/creator/riza-abbasi", "biography": ""},
            {"id": "6635", "name": "T'oros Roslin", "sort_name": "Roslin, T'oros", "date": " (Armenian, active 1256-1268)", "CreatorURL": "https://art.thewalters.org/browse/creator/toros-roslin", "biography": ""},
            {"id": "6505", "name": "Flemish", "sort_name": "Flemish", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "7047", "name": "Adriaen Isenbrandt", "sort_name": "Isenbrandt, Adriaen", "date": " (Flemish, died 1551)", "CreatorURL": "https://art.thewalters.org/browse/creator/adriaen-isenbrandt", "biography": ""},
            {"id": "7575", "name": "Antonio Pietro Sallando", "sort_name": "Sallando, Antonio Pietro", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "7576", "name": "Francesco Marmitta", "sort_name": "Marmitta, Francesco", "date": " (Italian, born ca. 1460)", "CreatorURL": "", "biography": ""},
            {"id": "6264", "name": "Ethiopian", "sort_name": "Ethiopian", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "13310", "name": "Unknown", "sort_name": "Unknown", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "7854", "name": "Master of Walters 185", "sort_name": "Master of Walters 185", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "5922", "name": "School of Antoine-Charles-Horace (Carle) Vernet)", "sort_name": "School of Vernet", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "7685", "name": "Imitator of Quentin Massys", "sort_name": "Imitator of Massys", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "7768", "name": "Firdawsi", "sort_name": "Firdawsi", "date": " (Persian poet, died 1020)", "CreatorURL": "https://art.thewalters.org/browse/creator/firdawsi", "biography": ""},
            {"id": "7994", "name": "Muhammad Mirak ibn Mir Muhammad al-Husayni al-Ustadi", "sort_name": "al-Ustadi, Muhammad Mirak", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "4237", "name": "Shaykh 'Abbasi", "sort_name": "'Abbasi, Shaykh", "date": " (Persian, active 1650-1684)", "CreatorURL": "", "biography": ""},
            {"id": "18666", "name": "Muhammad Zaman al-Tabrizi", "sort_name": "Zaman al-Tabrizi, Muhammad", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "2885", "name": "Gold Scrolls Group", "sort_name": "Gold Scrolls Group", "date": "", "CreatorURL": "", "biography": ""},
            {"id": "\nBroken multiline bio text", "name": None, "sort_name": None, "date": None, "CreatorURL": None, "biography": None},
        ]
    )


def test_single_and_duplicate_and_multi_creator_resolution() -> None:
    cmap = _sample_creator_map()

    single = resolve_walters_creators("6741", cmap)
    assert single.status == "named_visual"
    assert single.artist_name == "Riza 'Abbasi"
    assert len(single.producers) == 1
    assert single.producers[0].role == "unspecified"
    assert single.producers[0].creator_id == "6741"

    dup = resolve_walters_creators("6635|6635", cmap)
    assert dup.status == "named_visual"
    assert dup.artist_name == "T'oros Roslin"
    assert len(dup.producers) == 1

    multi = resolve_walters_creators("7575|7576", cmap)
    assert multi.status == "named_visual"
    assert multi.artist_name == "Antonio Pietro Sallando; Francesco Marmitta"
    assert [p.name for p in multi.producers] == ["Antonio Pietro Sallando", "Francesco Marmitta"]


def test_culture_unknown_notname_and_unresolvable() -> None:
    cmap = _sample_creator_map()

    mixed = resolve_walters_creators("6505|7047", cmap)
    assert mixed.status == "named_visual"
    assert mixed.artist_name == "Adriaen Isenbrandt"
    assert mixed.culture_attributions == ("Flemish",)
    assert [p.name for p in mixed.producers] == ["Adriaen Isenbrandt"]

    culture_only = resolve_walters_creators("6264", cmap)
    assert culture_only.status == "culture_only"
    assert culture_only.artist_name == "Unknown Artist"
    assert culture_only.culture_attributions == ("Ethiopian",)
    assert culture_only.producers == ()

    unknown_id = resolve_walters_creators("13310", cmap)
    assert unknown_id.status == "unknown"
    assert unknown_id.artist_name == "Unknown Artist"
    assert unknown_id.culture_attributions == ()

    notname = resolve_walters_creators("7854", cmap)
    assert notname.status == "named_visual"
    assert notname.artist_name == "Master of Walters 185"

    missing = resolve_walters_creators("999999", cmap)
    assert missing.status == "unresolvable"
    assert missing.artist_name == "Unknown Artist"
    assert missing.unresolved_ids == ("999999",)


def test_attribution_qualifiers_and_parent_cleanup() -> None:
    cmap = _sample_creator_map()

    school = resolve_walters_creators("5922", cmap, object_name="watercolors (paintings)")
    assert school.status == "named_visual"
    assert school.artist_name == "School of Antoine-Charles-Horace (Carle) Vernet"
    assert school.attribution_qualifiers == ("school of",)
    assert school.producers[0].name == "Antoine-Charles-Horace (Carle) Vernet"
    assert school.producers[0].role == "painter"
    assert school.producers[0].creator_id == "5922"

    imit = resolve_walters_creators("7685", cmap, object_name="paintings")
    assert imit.artist_name == "Imitator of Quentin Massys"
    assert imit.attribution_qualifiers == ("imitator of",)
    assert imit.producers[0].name == "Quentin Massys"
    assert imit.producers[0].role == "painter"


def test_manuscript_roles_from_official_descriptions_and_relationships() -> None:
    cmap = _sample_creator_map()
    art_rows = [
        {
            "ObjectID": "7066",
            "Title": "Book of Kings (Shahnama)",
            "Classification": "Painting",
            "ObjectName": "illuminated manuscripts",
            "Creators": "4237|7768|7994",
            "Description": (
                "<p>Walters manuscript W.602, a copy of Firdawsi's Shahnamah (Book of kings) "
                "was written by Muhammad Mirak ibn Mir Muhammad al-Husayni al-Ustadi in 1028 AH/AD 1618-1619. "
                "Some illustrations are attributed to Shaykh 'Abbasi.</p>"
            ),
        },
        {
            "ObjectID": "78",
            "Title": "Bahram Gur Hunts with his Men",
            "Classification": "Painting",
            "ObjectName": "illuminated manuscripts; folios (leaves)",
            "Creators": "7768|7994",
            "Description": "<p>On this folio from Walters manuscript W.602, Bahram Gur hunts.</p>",
        },
        {
            "ObjectID": "987",
            "Title": "Bahram Bahramiyan Enthroned",
            "Classification": "Painting",
            "ObjectName": "illuminated manuscripts; folios (leaves)",
            "Creators": "4237|7768|7994",
            "Description": "<p>Folio from W.602.</p>",
        },
        {
            "ObjectID": "38101",
            "Title": "Poems",
            "Classification": "Painting",
            "ObjectName": "illuminated manuscripts",
            "Creators": "18666",
            "Description": "<p>Copied in black Nasta'liq script by the calligrapher Muhammad Zaman al-Tabrizi.</p>",
        },
    ]
    rels = [
        {"art1": "7066", "art2": "78", "relationship1": "Book", "relationship2": "Part of a Book"},
        {"art1": "7066", "art2": "987", "relationship1": "Book", "relationship2": "Part of a Book"},
    ]
    role_idx = build_walters_role_index(cmap, art_rows, rels)

    author_only = resolve_walters_creators("7768|7994", cmap, role_index=role_idx, object_id="78")
    assert author_only.status == "author_only_manuscript"
    assert author_only.artist_name == "Unknown Artist"
    assert [(p.role, p.name) for p in author_only.producers] == [
        ("poet", "Firdawsi"),
        ("scribe", "Muhammad Mirak ibn Mir Muhammad al-Husayni al-Ustadi"),
    ]

    with_painter = resolve_walters_creators("4237|7768|7994", cmap, role_index=role_idx, object_id="987")
    assert with_painter.status == "named_visual"
    assert with_painter.artist_name == "Shaykh 'Abbasi"
    assert len(with_painter.producers) == 3

    callig = resolve_walters_creators("18666", cmap, role_index=role_idx, object_id="38101")
    assert callig.status == "named_visual"
    assert callig.artist_name == "Muhammad Zaman al-Tabrizi"
    assert callig.producers[0].role == "calligrapher"

    workshop = resolve_walters_creators("2885", cmap)
    assert workshop.producers[0].role == "workshop"


def _create_fixture_db(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    db_path = tmp_path / "test_library.sqlite3"
    creators_csv = tmp_path / "walters_creators.csv"
    rel_csv = tmp_path / "walters_relationships.csv"
    art_csv = tmp_path / "walters_art.csv"

    with creators_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "sort_name", "name", "CreatorURL", "gender", "biography", "date", "CreatorArt"])
        w.writeheader()
        w.writerow({"id": "6741", "sort_name": "'Abbasi, Riza", "name": "Riza 'Abbasi", "CreatorURL": "https://art.thewalters.org/browse/creator/riza-abbasi", "gender": "", "biography": "", "date": " (Persian, ca. 1565-1635)", "CreatorArt": "10"})
        w.writerow({"id": "6264", "sort_name": "Ethiopian", "name": "Ethiopian", "CreatorURL": "", "gender": "", "biography": "", "date": "", "CreatorArt": "20"})
        w.writerow({"id": "7768", "sort_name": "Firdawsi", "name": "Firdawsi", "CreatorURL": "https://art.thewalters.org/browse/creator/firdawsi", "gender": "", "biography": "", "date": " (Persian poet, died 1020)", "CreatorArt": "30"})
        w.writerow({"id": "5922", "sort_name": "School of Vernet", "name": "School of Antoine-Charles-Horace (Carle) Vernet)", "CreatorURL": "", "gender": "", "biography": "", "date": "", "CreatorArt": "40"})

    with rel_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "art1", "art2", "relationship1", "relationship2"])
        w.writeheader()

    with art_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["ObjectID", "Classification", "ObjectName", "Title", "Description", "Creators"])
        w.writeheader()
        w.writerow({"ObjectID": "10", "Classification": "Painting & Drawing", "ObjectName": "paintings", "Title": "Youth Kneeling", "Description": "", "Creators": "6741"})
        w.writerow({"ObjectID": "20", "Classification": "Manuscripts & Rare Books", "ObjectName": "illuminated manuscripts", "Title": "Gospels", "Description": "", "Creators": "6264"})
        w.writerow({"ObjectID": "30", "Classification": "Painting", "ObjectName": "illuminated manuscripts; folios (leaves)", "Title": "Shahnamah Leaf", "Description": "", "Creators": "7768"})
        w.writerow({"ObjectID": "40", "Classification": "Painting & Drawing", "ObjectName": "watercolors (paintings)", "Title": "Circus Scene", "Description": "", "Creators": "5922"})

    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA_SQL)
    ae.ensure_schema(conn)
    ae.register_sql_functions(conn)
    rows = [
        ("walters_10", "walters", "10", "The Walters Art Museum", "https://art.thewalters.org/detail/10/", "Youth Kneeling", "6741", "1600", "[]", "[]", "Iranian", "", "", "Painting & Drawing", "Iranian", "Iranian", "https://example.com/10.jpg", 1000, 1200, "verified_open_usable", "public_domain", "CC0-1.0", 17, "middle_east", 70.0, 0.83, "official_museum", "research_only", "unverified", "6741::youth kneeling"),
        ("walters_20", "walters", "20", "The Walters Art Museum", "https://art.thewalters.org/detail/20/", "Gospels", "6264", "1500", "[]", "[]", "", "", "", "Manuscripts & Rare Books", "", "", "https://example.com/20.jpg", 1000, 1200, "verified_open_usable", "public_domain", "CC0-1.0", 15, "unknown", 65.0, 0.83, "official_museum", "publish_ready", "verified_ok", "6264::gospels"),
        ("walters_30", "walters", "30", "The Walters Art Museum", "https://art.thewalters.org/detail/30/", "Shahnamah Leaf", "7768", "1600", "[]", "[]", "Islamic", "", "", "Painting", "Islamic", "Islamic", "https://example.com/30.jpg", 1000, 1200, "verified_open_usable", "public_domain", "CC0-1.0", 17, "middle_east", 68.0, 0.83, "official_museum", "research_only", "unverified", "7768::shahnamah leaf"),
        ("walters_40", "walters", "40", "The Walters Art Museum", "https://art.thewalters.org/detail/40/", "Circus Scene", "5922", "1820", "[]", "[]", "", "", "", "Painting & Drawing", "", "", "https://example.com/40.jpg", 1000, 1200, "verified_open_usable", "public_domain", "CC0-1.0", 19, "europe", 72.0, 0.83, "official_museum", "research_only", "unverified", "5922::circus scene"),
        ("met_1", "met", "1", "The Metropolitan Museum of Art", "https://metmuseum.org/1", "Landscape", "Claude Monet", "1880", "[]", "[]", "French", "", "", "Painting", "French", "France", "https://example.com/met1.jpg", 1200, 900, "verified_open_usable", "public_domain", "CC0-1.0", 19, "europe", 88.0, 1.33, "official_museum", "publish_ready", "verified_ok", "claude monet::landscape"),
    ]
    conn.executemany("INSERT INTO normalized_artworks VALUES (" + ",".join("?" * 30) + ")", rows)
    conn.execute(
        "INSERT INTO artwork_facts VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("walters_10", "depicts", "flower garden", None, "wikidata", "Q1", "2026-12-01T00:00:00Z", "secondary_structured", "id_matched", "high"),
    )
    conn.executescript(FTS_REBUILD_SQL)
    conn.commit()
    conn.close()
    return db_path, creators_csv, rel_csv, art_csv


def test_migration_dry_run_apply_idempotency_and_fts(tmp_path: Path) -> None:
    db_path, creators_csv, rel_csv, art_csv = _create_fixture_db(tmp_path)
    diff_csv = tmp_path / "diff.csv"

    dry = run_migration(
        db_path=db_path,
        creators_csv=creators_csv,
        relationships_csv=rel_csv,
        art_csv=art_csv,
        diff_csv=diff_csv,
        apply=False,
    )
    assert dry["mode"] == "dry_run"
    assert dry["rows_to_update"] == 4
    assert dry["facts_inserted"] == 0
    assert diff_csv.is_file()

    # Dry run must not touch DB
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT artist_name FROM normalized_artworks WHERE canonical_id='walters_10'").fetchone()[0] == "6741"
    conn.close()

    applied = run_migration(
        db_path=db_path,
        creators_csv=creators_csv,
        relationships_csv=rel_csv,
        art_csv=art_csv,
        diff_csv=diff_csv,
        apply=True,
    )
    assert applied["mode"] == "apply"
    assert applied["rows_to_update"] == 4
    assert applied["remaining_numeric_artist_name"] == 0
    assert applied["facts_inserted"] == 8  # 4 artist_display_original + 3 producers + 1 attribution_qualifier

    conn = sqlite3.connect(str(db_path))
    w10 = conn.execute("SELECT artist_name, culture, curator_score, archive_tier FROM normalized_artworks WHERE canonical_id='walters_10'").fetchone()
    assert w10 == ("Riza 'Abbasi", "Iranian", 70.0, "research_only")
    w20 = conn.execute("SELECT artist_name, culture, archive_tier FROM normalized_artworks WHERE canonical_id='walters_20'").fetchone()
    assert w20 == ("Unknown Artist", "Ethiopian", "publish_ready")
    w30 = conn.execute("SELECT artist_name, dedup_key FROM normalized_artworks WHERE canonical_id='walters_30'").fetchone()
    assert w30 == ("Unknown Artist", "unknown artist::shahnamah leaf")
    w40 = conn.execute("SELECT artist_name FROM normalized_artworks WHERE canonical_id='walters_40'").fetchone()
    assert w40 == ("School of Antoine-Charles-Horace (Carle) Vernet",)
    # Non-Walters untouched
    assert conn.execute("SELECT artist_name FROM normalized_artworks WHERE canonical_id='met_1'").fetchone()[0] == "Claude Monet"
    # FTS updated AND existing enrichment_terms preserved
    assert conn.execute("SELECT COUNT(*) FROM artworks_fts WHERE artworks_fts MATCH 'Abbasi' AND canonical_id='walters_10'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM artworks_fts WHERE artworks_fts MATCH 'flower' AND canonical_id='walters_10'").fetchone()[0] == 1
    # Verify facts schema contract
    facts = conn.execute(
        "SELECT canonical_id, field, value, value_id, source, derivation, verification_status, confidence "
        "FROM artwork_facts WHERE source='museum:walters' ORDER BY canonical_id, field"
    ).fetchall()
    assert ("walters_30", "producer:poet", "Firdawsi", "walters:7768", "museum:walters", "official_museum", "source_asserted", "high") in facts
    assert ("walters_40", "attribution_qualifier", "school of", None, "museum:walters", "official_museum", "source_asserted", "high") in facts
    assert ("walters_40", "producer:painter", "Antoine-Charles-Horace (Carle) Vernet", "walters:5922", "museum:walters", "official_museum", "source_asserted", "high") in facts
    conn.close()

    # Idempotency check
    rerun = run_migration(
        db_path=db_path,
        creators_csv=creators_csv,
        relationships_csv=rel_csv,
        art_csv=art_csv,
        diff_csv=diff_csv,
        apply=True,
    )
    assert rerun["rows_to_update"] == 0
    assert rerun["facts_inserted"] == 0


def test_collector_fetch_walters_streaming_and_per_process_cache(tmp_path: Path, monkeypatch) -> None:
    creators_csv = tmp_path / "walters_creators.csv"
    rel_csv = tmp_path / "walters_relationships.csv"
    art_csv = tmp_path / "walters_art.csv"

    with creators_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "sort_name", "name", "CreatorURL", "gender", "biography", "date", "CreatorArt"])
        w.writeheader()
        w.writerow({"id": "7768", "sort_name": "Firdawsi", "name": "Firdawsi", "CreatorURL": "", "gender": "", "biography": "", "date": " (Persian, died 1020)", "CreatorArt": ""})
        w.writerow({"id": "7994", "sort_name": "al-Ustadi", "name": "Muhammad Mirak ibn Mir Muhammad al-Husayni al-Ustadi", "CreatorURL": "", "gender": "", "biography": "", "date": "", "CreatorArt": ""})
        w.writerow({"id": "6264", "sort_name": "Ethiopian", "name": "Ethiopian", "CreatorURL": "", "gender": "", "biography": "", "date": "", "CreatorArt": ""})
        w.writerow({"id": "6741", "sort_name": "Abbasi", "name": "Riza 'Abbasi", "CreatorURL": "", "gender": "", "biography": "", "date": "", "CreatorArt": ""})

    with rel_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "art1", "art2", "relationship1", "relationship2"])
        w.writeheader()
        w.writerow({"id": "1", "art1": "7066", "art2": "78", "relationship1": "Book", "relationship2": "Part of a Book"})

    with art_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["ObjectID", "Classification", "ObjectName", "Title", "Description", "Creators", "Images", "DateText", "Medium", "Keywords", "Culture", "Style", "Period", "Dynasty", "ResourceURL"])
        w.writeheader()
        w.writerow({
            "ObjectID": "7066", "Classification": "Painting", "ObjectName": "illuminated manuscripts",
            "Title": "Book of Kings (Shahnama)",
            "Description": "<p>Copy of Firdawsi's Shahnamah (Book of kings) was written by Muhammad Mirak ibn Mir Muhammad al-Husayni al-Ustadi in 1618.</p>",
            "Creators": "7768|7994", "Images": "7066.jpg", "DateText": "1618", "Medium": "ink", "Keywords": "",
            "Culture": "Islamic", "Style": "", "Period": "", "Dynasty": "", "ResourceURL": "https://art.thewalters.org/detail/7066/",
        })
        w.writerow({
            "ObjectID": "78", "Classification": "Painting", "ObjectName": "illuminated manuscripts; folios (leaves)",
            "Title": "Bahram Gur Hunts", "Description": "<p>Folio from W.602.</p>",
            "Creators": "7768|7994", "Images": "78.jpg", "DateText": "1618", "Medium": "ink", "Keywords": "",
            "Culture": "Islamic", "Style": "", "Period": "", "Dynasty": "", "ResourceURL": "https://art.thewalters.org/detail/78/",
        })
        w.writerow({
            "ObjectID": "20", "Classification": "Painting", "ObjectName": "illuminated manuscripts",
            "Title": "Gospel", "Description": "",
            "Creators": "6264", "Images": "20.jpg", "DateText": "1500", "Medium": "tempera", "Keywords": "",
            "Culture": "", "Style": "", "Period": "", "Dynasty": "", "ResourceURL": "",
        })
        w.writerow({
            "ObjectID": "10", "Classification": "Painting & Drawing", "ObjectName": "paintings",
            "Title": "Youth Kneeling", "Description": "",
            "Creators": "6741|999999", "Images": "10.jpg", "DateText": "1600", "Medium": "gouache", "Keywords": "",
            "Culture": "", "Style": "", "Period": "", "Dynasty": "", "ResourceURL": "",
        })

    # Module-level cache reuses objects across calls and invalidates on mtime change
    cmap1 = get_cached_walters_creator_map(creators_csv)
    cmap2 = get_cached_walters_creator_map(creators_csv)
    assert cmap1 is cmap2

    ridx1 = get_cached_walters_role_index(art_csv, creators_csv, rel_csv)
    ridx2 = get_cached_walters_role_index(art_csv, creators_csv, rel_csv)
    assert ridx1 is ridx2

    client = PoliteClient()
    p1 = fetch_walters(client, {}, segment="all", page_size=2, csv_path=art_csv, creators_csv=creators_csv, relationships_csv=rel_csv)
    p2 = fetch_walters(client, p1.next_cursor, segment="all", page_size=2, csv_path=art_csv, creators_csv=creators_csv, relationships_csv=rel_csv)
    assert not p1.exhausted and p2.exhausted
    by_id = {c.row["canonical_id"]: c for c in (p1.candidates + p2.candidates)}

    # Author/scribe-only folio resolves to Unknown Artist and retains creator_id identifiers
    assert by_id["walters_78"].row["artist_name"] == "Unknown Artist"
    assert ("walters_creator_id", "7768", "Firdawsi (author)") in by_id["walters_78"].identifiers
    assert ("walters_creator_id", "7994", "Muhammad Mirak ibn Mir Muhammad al-Husayni al-Ustadi (scribe)") in by_id["walters_78"].identifiers
    assert "artist_id_unresolved" not in by_id["walters_78"].notes

    # Culture-only row fills empty culture
    assert by_id["walters_20"].row["artist_name"] == "Unknown Artist"
    assert by_id["walters_20"].row["culture"] == "Ethiopian"
    assert by_id["walters_20"].identifiers == [("walters_creator_id", "6264", "Ethiopian (cultural attribution)")]

    # Mixed resolved + unresolved ID flags artist_id_unresolved while keeping resolved name
    assert by_id["walters_10"].row["artist_name"] == "Riza 'Abbasi"
    assert "artist_id_unresolved" in by_id["walters_10"].notes
    assert ("walters_creator_id", "999999", "creator name not in cached art.csv") in by_id["walters_10"].identifiers

    # normalize_walters fallback when creators CSV is not passed / absent. Point the module default at a
    # missing file so the result does not depend on the local source cache (fetch_bulk_open_data.sh).
    import src.library_collectors as collectors
    monkeypatch.setattr(collectors, "WALTERS_CREATORS_CSV", tmp_path / "missing_walters_creators.csv")
    fallback = normalize_walters({"ObjectID": "5", "Images": "5.jpg", "Creators": "6741", "Title": "T"})
    assert fallback is not None and fallback.row["artist_name"] == "Unknown Artist"
    assert "artist_id_unresolved" in fallback.notes


def test_unspecified_creator_in_manuscript_is_not_shown_as_artist() -> None:
    from src.walters_creators import WaltersCreator, resolve_walters_creators

    creators = {"7716": WaltersCreator(creator_id="7716", name="Peter Lombard", sort_name="Lombard, Peter",
                                       date="", biography="", creator_url="")}
    res = resolve_walters_creators("7716", creators, classification="Manuscripts & Rare Books/illuminated manuscripts")
    assert res.artist_name == "Unknown Artist"
    assert [(p.name, p.role) for p in res.producers] == [("Peter Lombard", "unspecified")]


def test_unspecified_creator_on_painting_stays_visible() -> None:
    from src.walters_creators import WaltersCreator, resolve_walters_creators

    creators = {"18143": WaltersCreator(creator_id="18143", name="Guanxiu", sort_name="Guanxiu",
                                        date="(Chinese, 832-912)", biography="", creator_url="")}
    res = resolve_walters_creators("18143", creators, classification="Painting & Drawing/albums (books)")
    assert res.artist_name == "Guanxiu"
