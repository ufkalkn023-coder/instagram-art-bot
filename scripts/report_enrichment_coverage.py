#!/usr/bin/env python3
"""Field-level metadata coverage before and after enrichment.

"Before" uses only ``normalized_artworks`` columns. "After" counts a field as
covered when the column has it OR a trusted enrichment fact exists (official
museum statement, or high-confidence ID-matched Wikidata fact).

    .venv/bin/python scripts/report_enrichment_coverage.py --tier publish_ready --out coverage.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_artwork_library import DEFAULT_DB_PATH  # noqa: E402

_NONEMPTY = "(n.{c} IS NOT NULL AND TRIM(n.{c}) NOT IN ('', '[]'))"
_TRUSTED = (
    "EXISTS (SELECT 1 FROM artwork_facts f WHERE f.canonical_id = n.canonical_id AND f.field IN ({fields}) "
    "AND f.verification_status IN ('source_asserted','id_matched') AND f.confidence = 'high')"
)
_PROSE_IN_SUBJECTS = "(LENGTH(n.subjects_json) > 120 AND n.subjects_json LIKE '%. %')"

# report label -> (before SQL, extra trusted fact fields for "after")
FIELDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "alternative_titles": ("0", ("alt_title",)),
    "artist_name": ("(n.artist_name NOT IN ('', 'Unknown', 'Unknown Artist') AND n.artist_name NOT GLOB '[0-9]*')", ()),
    "date": (_NONEMPTY.format(c="creation_date"), ()),
    "movement_or_style": (_NONEMPTY.format(c="movement_style"), ("movement", "style")),
    "period": (_NONEMPTY.format(c="style_or_period"), ()),
    "work_type": (_NONEMPTY.format(c="classification"), ()),
    "technique_material": (_NONEMPTY.format(c="artistic_technique_json"), ()),
    "genre": ("0", ("genre",)),
    "depicted_content": ("0", ("depicts", "iconclass")),
    "iconclass": ("0", ("iconclass",)),
    "subjects_themes": ("0", ("subject", "theme", "keyword")),
    "any_depicted_or_subject": ("0", ("depicts", "iconclass", "subject", "theme", "keyword", "genre")),
    "place": (_NONEMPTY.format(c="origin_place"), ("place",)),
    "curatorial_description": (_PROSE_IN_SUBJECTS, ("description",)),
    "provenance": ("0", ("provenance",)),
    "exhibition_history": ("0", ("exhibition_history",)),
    "bibliography": ("0", ("bibliography",)),
    "image_resolution": ("(n.image_width > 0)", ()),
    "license": (_NONEMPTY.format(c="image_license"), ()),
    "source_url": (_NONEMPTY.format(c="museum_record_url"), ()),
}


def coverage(conn: sqlite3.Connection, where: str, params: list) -> dict:
    has_facts = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='artwork_facts'").fetchone())
    total = conn.execute(f"SELECT COUNT(*) FROM normalized_artworks n WHERE {where}", params).fetchone()[0]
    out: dict = {"total": total, "fields": {}}
    for label, (before_sql, fact_fields) in FIELDS.items():
        before = conn.execute(f"SELECT SUM({before_sql}) FROM normalized_artworks n WHERE {where}", params).fetchone()[0] or 0
        after_sql = before_sql
        if fact_fields and has_facts:
            trusted = _TRUSTED.format(fields=",".join(f"'{f}'" for f in fact_fields))
            after_sql = f"(({before_sql}) OR {trusted})"
        after = conn.execute(f"SELECT SUM({after_sql}) FROM normalized_artworks n WHERE {where}", params).fetchone()[0] or 0
        out["fields"][label] = {"before": before, "after": after,
                                "before_pct": round(100 * before / max(total, 1), 1),
                                "after_pct": round(100 * after / max(total, 1), 1)}
    if has_facts:
        out["wikidata_qid"] = {
            status: conn.execute(
                "SELECT COUNT(DISTINCT i.canonical_id) FROM artwork_identifiers i JOIN normalized_artworks n "
                f"USING (canonical_id) WHERE i.scheme='wikidata_qid' AND i.source='wikidata' AND i.status=? AND {where}",
                [status, *params],
            ).fetchone()[0]
            for status in ("verified", "needs_review", "conflict", "ambiguous")
        }
        out["trusted_facts"] = conn.execute(
            "SELECT COUNT(*) FROM artwork_facts f JOIN normalized_artworks n USING (canonical_id) "
            f"WHERE f.verification_status IN ('source_asserted','id_matched') AND f.confidence='high' AND {where}",
            params,
        ).fetchone()[0]
        out["untrusted_facts"] = conn.execute(
            "SELECT COUNT(*) FROM artwork_facts f JOIN normalized_artworks n USING (canonical_id) "
            f"WHERE NOT (f.verification_status IN ('source_asserted','id_matched') AND f.confidence='high') AND {where}",
            params,
        ).fetchone()[0]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--tier", default="publish_ready")
    parser.add_argument("--ids-file", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    if args.ids_file:
        ids = json.loads(args.ids_file.read_text())
        conn.execute("CREATE TEMP TABLE scope_ids (cid TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO scope_ids VALUES (?)", [(i,) for i in ids])
        where, params = "n.canonical_id IN (SELECT cid FROM scope_ids)", []
    else:
        where, params = "n.archive_tier = ?", [args.tier]
    report = coverage(conn, where, params)
    print(f"{'field':26s} {'before':>8s} {'after':>8s}")
    for label, row in report["fields"].items():
        print(f"{label:26s} {row['before_pct']:7.1f}% {row['after_pct']:7.1f}%")
    for key in ("wikidata_qid", "trusted_facts", "untrusted_facts"):
        if key in report:
            print(key, report[key])
    if args.out:
        args.out.write_text(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
