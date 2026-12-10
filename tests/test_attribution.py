"""Tests for museum attribution parsing, SMK producer facts, and Rijksmuseum migration."""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.build_artwork_library import UPSERT_SQL, init_db, normalize_and_rebuild_fts
from scripts.fix_rijks_attributions import migrate_rijksmuseum_attributions
from src import artwork_enrichment as ae
from src import library_collection as lc
from src.attribution import (
    AttributionFact,
    rijks_attribution_facts,
    smk_producer_facts,
    split_rijks_artist,
)
from src.library_collectors import normalize_rijks, normalize_smk


# ----------------------------------------------------------------------------- Rijksmuseum split & facts


@pytest.mark.parametrize(
    "raw,expected_name,expected_qual,expected_ev,expected_producers,expected_cat",
    [
        (
            "Rembrandt van Rijn",
            "Rembrandt van Rijn",
            "",
            "",
            (("artist", "Rembrandt van Rijn"),),
            "clean",
        ),
        (
            "Willem van de Velde (I)",
            "Willem van de Velde (I)",
            "",
            "",
            (("artist", "Willem van de Velde (I)"),),
            "clean",
        ),
        (
            "Gerard ter Borch (II)",
            "Gerard ter Borch (II)",
            "",
            "",
            (("artist", "Gerard ter Borch (II)"),),
            "clean",
        ),
        (
            "Laura Theresa Alma Tadema (Lady)",
            "Laura Theresa Alma Tadema (Lady)",
            "",
            "",
            (("artist", "Laura Theresa Alma Tadema (Lady)"),),
            "clean",
        ),
        (
            "Michiel Jansz van Mierevelt (signed by artist)",
            "Michiel Jansz van Mierevelt",
            "",
            "signed by artist",
            (("artist", "Michiel Jansz van Mierevelt"),),
            "suffix:signed by artist",
        ),
        (
            "Abraham Storck (mentioned on object)",
            "Abraham Storck",
            "",
            "mentioned on object",
            (("artist", "Abraham Storck"),),
            "suffix:mentioned on object",
        ),
        (
            "Abraham van Strij (I) (signed by artist)",
            "Abraham van Strij (I)",
            "",
            "signed by artist",
            (("artist", "Abraham van Strij (I)"),),
            "suffix:signed by artist",
        ),
        (
            "attributed to Willem van de Velde (I)",
            "Attributed to Willem van de Velde (I)",
            "attributed to",
            "",
            (("artist", "Willem van de Velde (I)"),),
            "prefix:attributed to",
        ),
        (
            "workshop of Jan Brueghel (I)",
            "Workshop of Jan Brueghel (I)",
            "workshop of",
            "",
            (("artist", "Jan Brueghel (I)"),),
            "prefix:workshop of",
        ),
        (
            "copy after Caspar Netscher",
            "Copy after Caspar Netscher",
            "copy after",
            "",
            (("artist", "Caspar Netscher"),),
            "prefix:copy after",
        ),
        (
            "after Ary de Vois",
            "After Ary de Vois",
            "after",
            "",
            (("artist", "Ary de Vois"),),
            "prefix:after",
        ),
        (
            "circle of Rembrandt van Rijn",
            "Circle of Rembrandt van Rijn",
            "circle of",
            "",
            (("artist", "Rembrandt van Rijn"),),
            "prefix:circle of",
        ),
        (
            "attributed to Jurriaan Andriessen (signed by artist)",
            "Attributed to Jurriaan Andriessen",
            "attributed to",
            "signed by artist",
            (("artist", "Jurriaan Andriessen"),),
            "prefix:attributed to+suffix:signed by artist",
        ),
        (
            "Daniël Dupré, Daniël Dupré",
            "Daniël Dupré",
            "",
            "",
            (("artist", "Daniël Dupré"),),
            "duplicate_comma_name",
        ),
        (
            "Smith, John",
            "Smith, John",
            "",
            "",
            (("artist", "Smith, John"),),
            "clean",
        ),
        (
            "anonymous",
            "Unknown Artist",
            "",
            "",
            (("unspecified", "anonymous"),),
            "anonymous_literal",
        ),
        (
            "attributed to anonymous",
            "Unknown Artist",
            "attributed to",
            "",
            (("unspecified", "anonymous"),),
            "prefix:attributed to",
        ),
    ],
)
def test_split_rijks_artist(
    raw: str,
    expected_name: str,
    expected_qual: str,
    expected_ev: str,
    expected_producers: tuple[tuple[str, str], ...],
    expected_cat: str,
) -> None:
    res = split_rijks_artist(raw)
    assert res.raw_artist_name == raw
    assert res.artist_name == expected_name
    assert res.attribution_qualifier == expected_qual
    assert res.attribution_evidence == expected_ev
    assert res.producers == expected_producers
    assert res.pattern_category == expected_cat


def test_rijks_attribution_facts_contract() -> None:
    facts = rijks_attribution_facts(
        "attributed to Willem van de Velde (I) (signed by artist)",
        source_ref="https://www.rijksmuseum.nl/nl/collectie/object/SK-A-1392",
    )
    by_field = {(f.field, f.value): f for f in facts}
    assert ("artist_display_original", "attributed to Willem van de Velde (I) (signed by artist)") in by_field
    assert ("producer:artist", "Willem van de Velde (I)") in by_field
    assert ("attribution_qualifier", "attributed to") in by_field
    assert ("attribution_evidence", "signed by artist") in by_field
    for f in facts:
        assert f.source == "museum:rijksmuseum"
        assert f.derivation == "official_museum"
        assert f.verification_status == "source_asserted"
        assert f.confidence == "high"
        assert f.value_id is None
        assert f.source_ref == "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-1392"


def test_attribution_fact_rejects_unknown_role_or_field() -> None:
    with pytest.raises(ValueError, match="unknown producer role"):
        AttributionFact(field="producer:curator", value="Someone")
    with pytest.raises(ValueError, match="unknown attribution fact field"):
        AttributionFact(field="subject", value="Landscape")


def test_normalize_rijks_applies_attribution_contract() -> None:
    def _aw(artist_name: str) -> SimpleNamespace:
        return SimpleNamespace(
            is_public_domain=True,
            image_url="https://i.example.org/x.jpg",
            license="https://creativecommons.org/publicdomain/mark/1.0/",
            source_id="SK-A-1392",
            artwork_url="https://www.rijksmuseum.nl/nl/collectie/object/SK-A-1392",
            title="Ships at Sea",
            artist_name=artist_name,
            creation_date="1660",
            medium="oil on canvas",
            classification="painting",
            geographic_origin="Netherlands",
            image_width=2000,
            image_height=1500,
        )

    c1 = normalize_rijks(_aw("attributed to Willem van de Velde (I)"))
    assert c1 is not None
    assert c1.row["artist_name"] == "Attributed to Willem van de Velde (I)"
    assert c1.raw["artist_name"] == "attributed to Willem van de Velde (I)"

    c2 = normalize_rijks(_aw("anonymous"))
    assert c2 is not None
    assert c2.row["artist_name"] == "Unknown Artist"
    assert c2.raw["artist_name"] == "anonymous"

    c3 = normalize_rijks(_aw("Daniël Dupré, Daniël Dupré"))
    assert c3 is not None
    assert c3.row["artist_name"] == "Daniël Dupré"


# ----------------------------------------------------------------------------- SMK producer facts & normalize_smk


def _smk_fixture(**extra) -> dict:
    base = {
        "object_number": "KKSgb15814",
        "public_domain": True,
        "image_iiif_id": "https://iiif.smk.dk/x",
        "titles": [{"title": "Allegory", "language": "engelsk"}],
        "object_names": [{"name": "Drawing"}],
        "techniques": ["pen and ink"],
        "production_date": [{"start": "1600-01-01", "end": "1610-12-31", "period": "1600-1610"}],
        "rights": "https://creativecommons.org/publicdomain/mark/1.0/",
    }
    base.update(extra)
    return base


def test_smk_co_attributed_creators_kept_while_display_preserved() -> None:
    item = _smk_fixture(
        artist=["Hieronymus Wierix", "Hermann Weyer"],
        production=[
            {
                "creator": "Wierix, Hieronymus",
                "creator_forename": "Hieronymus",
                "creator_surname": "Wierix",
                "creator_nationality": "Flemish",
                "creator_role": "attributed to",
                "creator_lref": "31168_person",
            },
            {
                "creator": "Weyer, Hermann",
                "creator_forename": "Hermann",
                "creator_surname": "Weyer",
                "creator_nationality": "German",
                "creator_role": "attributed to",
                "creator_lref": "22902_person",
            },
        ],
    )
    cand = normalize_smk(item)
    assert cand is not None
    assert cand.row["artist_name"] == "Attributed to Hieronymus Wierix"
    assert ("smk_creator_id", "31168_person", "Hieronymus Wierix (attributed to)") in cand.identifiers
    assert ("smk_creator_id", "22902_person", "Hermann Weyer (attributed to)") in cand.identifiers

    facts = smk_producer_facts(item, source_ref=cand.raw_ref)
    producers = {(f.field, f.value, f.value_id) for f in facts if f.field.startswith("producer:")}
    assert ("producer:artist", "Hieronymus Wierix", "smk:31168_person") in producers
    assert ("producer:artist", "Hermann Weyer", "smk:22902_person") in producers
    qualifiers = {(f.value, f.value_id) for f in facts if f.field == "attribution_qualifier"}
    assert ("attributed to", "smk:31168_person") in qualifiers
    assert ("attributed to", "smk:22902_person") in qualifiers
    orig = [f.value for f in facts if f.field == "artist_display_original"]
    assert orig == ["Hieronymus Wierix; Hermann Weyer"]


def test_smk_secondary_after_and_printmaker_roles_kept() -> None:
    item = _smk_fixture(
        object_number="KKS5261",
        artist=["Antonio da Trento"],
        production=[
            {
                "creator": "Trento, Antonio da",
                "creator_forename": "Antonio da",
                "creator_surname": "Trento",
                "creator_role": None,
                "creator_lref": "29997_person",
            },
            {
                "creator": "Parmigianino",
                "creator_surname": "Parmigianino",
                "creator_role": "after",
                "creator_lref": "1709_person",
            },
            {
                "creator": "Rihel, Theodosius",
                "creator_forename": "Theodosius",
                "creator_surname": "Rihel",
                "creator_role": "printer",
                "creator_lref": "9999_person",
            },
        ],
    )
    cand = normalize_smk(item)
    assert cand is not None
    assert cand.row["artist_name"] == "Antonio da Trento"
    assert len(cand.identifiers) == 3

    facts = smk_producer_facts(item, source_ref=cand.raw_ref)
    producers = {(f.field, f.value, f.value_id) for f in facts if f.field.startswith("producer:")}
    assert ("producer:artist", "Antonio da Trento", "smk:29997_person") in producers
    assert ("producer:artist", "Parmigianino", "smk:1709_person") in producers
    assert ("producer:printmaker", "Theodosius Rihel", "smk:9999_person") in producers
    assert any(f.field == "attribution_qualifier" and f.value == "after" and f.value_id == "smk:1709_person" for f in facts)


def test_smk_placeholder_plus_earlier_ascribed_kept_in_facts_not_artist_name() -> None:
    item = _smk_fixture(
        object_number="KKS10132",
        artist=["Unknown"],
        production=[
            {"creator": "Unknown KKS", "creator_surname": "Ubekendt KKS", "creator_lref": "16236_person"},
            {
                "creator": "Füssli, Johann Heinrich",
                "creator_forename": "Johann Heinrich",
                "creator_surname": "Füssli",
                "creator_role": "earlier ascribed to",
                "creator_lref": "555_person",
            },
        ],
    )
    cand = normalize_smk(item)
    assert cand is not None
    assert cand.row["artist_name"] == "Unknown Artist"

    facts = smk_producer_facts(item, source_ref=cand.raw_ref)
    producers = {(f.field, f.value, f.value_id) for f in facts if f.field.startswith("producer:")}
    assert ("producer:unspecified", "Unknown KKS", "smk:16236_person") in producers
    assert ("producer:artist", "Johann Heinrich Füssli", "smk:555_person") in producers
    assert any(
        f.field == "attribution_qualifier" and f.value == "earlier ascribed to" and f.value_id == "smk:555_person"
        for f in facts
    )


# ----------------------------------------------------------------------------- Migration script


def _rijks_row(cid: str, title: str, artist_name: str, *, tier: str = "research_only") -> dict:
    oid = cid.split("_", 1)[1]
    return {
        "canonical_id": cid,
        "museum_code": "rijksmuseum",
        "source_object_id": oid,
        "museum_name": "Rijksmuseum, Amsterdam",
        "museum_record_url": f"https://www.rijksmuseum.nl/nl/collectie/object/{oid}",
        "title": title,
        "artist_name": artist_name,
        "creation_date": "1660",
        "artistic_technique_json": '["oil on canvas"]',
        "subjects_json": '["Painting"]',
        "culture": "Dutch",
        "movement_style": "",
        "style_or_period": "",
        "classification": "painting",
        "cultural_origin": "Netherlands",
        "origin_place": "Netherlands",
        "image_url": f"https://example.org/{oid}.jpg",
        "image_width": 2000,
        "image_height": 1500,
        "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain",
        "image_license": "PDM-1.0",
    }


def test_fix_rijks_attributions_dry_run_apply_idempotent_and_fts(tmp_path: Path) -> None:
    db_path = tmp_path / "rijks_test.sqlite3"
    conn = init_db(db_path)
    ae.ensure_schema(conn)
    with conn:
        conn.executemany(
            UPSERT_SQL,
            [
                _rijks_row("rijksmuseum_SK-A-1250", "Portrait of a Woman", "Michiel Jansz van Mierevelt (signed by artist)"),
                _rijks_row("rijksmuseum_SK-A-1392", "Calm Sea", "attributed to Willem van de Velde (I)"),
                _rijks_row("rijksmuseum_SK-A-5015", "Landscape", "Daniël Dupré, Daniël Dupré"),
                _rijks_row("rijksmuseum_AK-MAK-1208", "Mural", "anonymous"),
            ],
        )
        conn.execute(
            "UPDATE normalized_artworks SET archive_tier='research_only' WHERE canonical_id='rijksmuseum_SK-A-1250'"
        )
        ae.replace_facts(
            conn,
            "rijksmuseum_SK-A-1250",
            "museum:rijksmuseum",
            [ae.official("iconclass", "61B2", "61B2")],
            source_ref="https://www.rijksmuseum.nl/nl/collectie/object/SK-A-1250",
        )
        conn.execute(
            "INSERT INTO vocabulary_terms VALUES ('iconclass', '61B2', 'historical portrait', '2026-12-08T00:00:00Z', '{}')"
        )
    ae.register_sql_functions(conn)
    normalize_and_rebuild_fts(conn)
    conn.close()

    dry_csv = tmp_path / "dry.csv"
    dry = migrate_rijksmuseum_attributions(db_path, apply=False, diff_csv=dry_csv)
    assert not dry["applied"]
    assert dry["total_rijks"] == 4
    assert dry["names_to_update"] == 4
    assert dry_csv.is_file()

    # Dry-run must leave DB untouched
    ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    assert (
        ro.execute("SELECT artist_name FROM normalized_artworks WHERE canonical_id='rijksmuseum_SK-A-1250'").fetchone()[0]
        == "Michiel Jansz van Mierevelt (signed by artist)"
    )
    assert ro.execute("SELECT COUNT(*) FROM artwork_facts WHERE field='artist_display_original'").fetchone()[0] == 0
    ro.close()

    # Apply migration
    apply_csv = tmp_path / "apply.csv"
    res = migrate_rijksmuseum_attributions(db_path, apply=True, diff_csv=apply_csv)
    assert res["applied"]
    assert res["names_to_update"] == 4
    assert res["facts_to_update"] == 4

    with apply_csv.open(encoding="utf-8") as fh:
        csv_rows = list(csv.DictReader(fh))
    assert len(csv_rows) == 4

    check = lc.open_library(db_path)
    names = dict(check.execute("SELECT canonical_id, artist_name FROM normalized_artworks").fetchall())
    assert names["rijksmuseum_SK-A-1250"] == "Michiel Jansz van Mierevelt"
    assert names["rijksmuseum_SK-A-1392"] == "Attributed to Willem van de Velde (I)"
    assert names["rijksmuseum_SK-A-5015"] == "Daniël Dupré"
    assert names["rijksmuseum_AK-MAK-1208"] == "Unknown Artist"

    # Never raise archive_tier
    tiers = dict(check.execute("SELECT canonical_id, archive_tier FROM normalized_artworks").fetchall())
    assert tiers["rijksmuseum_SK-A-1250"] == "research_only"

    # Pre-existing iconclass fact preserved alongside new attribution facts
    facts_1250 = check.execute(
        "SELECT field, value FROM artwork_facts WHERE canonical_id='rijksmuseum_SK-A-1250' ORDER BY field"
    ).fetchall()
    assert ("iconclass", "61B2") in facts_1250
    assert ("artist_display_original", "Michiel Jansz van Mierevelt (signed by artist)") in facts_1250
    assert ("attribution_evidence", "signed by artist") in facts_1250
    assert ("producer:artist", "Michiel Jansz van Mierevelt") in facts_1250

    facts_anon = check.execute(
        "SELECT field, value FROM artwork_facts WHERE canonical_id='rijksmuseum_AK-MAK-1208' ORDER BY field"
    ).fetchall()
    assert ("producer:unspecified", "anonymous") in facts_anon
    assert ("artist_display_original", "anonymous") in facts_anon

    # FTS refreshed and enrichment_terms preserved
    assert check.execute("SELECT canonical_id FROM artworks_fts WHERE artworks_fts MATCH 'Dupré'").fetchall() == [
        ("rijksmuseum_SK-A-5015",)
    ]
    assert check.execute(
        "SELECT canonical_id FROM artworks_fts WHERE artworks_fts MATCH '\"historical portrait\"'"
    ).fetchall() == [("rijksmuseum_SK-A-1250",)]
    assert check.execute(
        "SELECT COUNT(*) FROM artworks_fts WHERE artworks_fts MATCH '\"signed by artist\"'"
    ).fetchone()[0] == 0
    check.close()

    # Second apply must be a strict idempotent no-op
    idem_csv = tmp_path / "idem.csv"
    res2 = migrate_rijksmuseum_attributions(db_path, apply=True, diff_csv=idem_csv)
    assert res2["names_to_update"] == 0
    assert res2["facts_to_update"] == 0
    assert res2["diff_rows"] == 0
    with idem_csv.open(encoding="utf-8") as fh:
        assert list(csv.DictReader(fh)) == []
