#!/usr/bin/env python3
"""Idempotent migration to normalize Rijksmuseum attributions and producer facts.

Dry-run by default. Mutates only the SQLite DB passed via ``--db`` when ``--apply``
is explicitly specified, writes a per-row diff CSV, stores structured attribution/
producer facts in ``artwork_facts`` under ``source='museum:rijksmuseum'``, updates
``normalized_artworks.artist_name`` (and ``dedup_key`` when ``artist_name`` changes),
and refreshes ``artworks_fts`` for changed rows. Never raises ``archive_tier``,
rights, or publish readiness.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_artwork_library import _make_dedup_key  # noqa: E402
from src import artwork_enrichment as ae  # noqa: E402
from src.attribution import (  # noqa: E402
    AttributionFact,
    rijks_attribution_facts,
    split_rijks_artist,
    write_attribution_facts,
)
from src.library_collection import refresh_fts  # noqa: E402


def _existing_original_display(conn: sqlite3.Connection, canonical_id: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM artwork_facts "
        "WHERE canonical_id = ? AND source = 'museum:rijksmuseum' AND field = 'artist_display_original' "
        "LIMIT 1",
        (canonical_id,),
    ).fetchone()
    return row[0] if row else None


def _existing_attribution_fact_tuples(
    conn: sqlite3.Connection,
    canonical_id: str,
) -> set[tuple[str, str, str | None, str | None, str, str, str]]:
    rows = conn.execute(
        "SELECT field, value, value_id, source_ref, derivation, verification_status, confidence "
        "FROM artwork_facts "
        "WHERE canonical_id = ? AND source = 'museum:rijksmuseum' "
        "AND (field LIKE 'producer:%' OR field IN ('attribution_qualifier', 'attribution_evidence', 'artist_display_original'))",
        (canonical_id,),
    ).fetchall()
    return {tuple(r) for r in rows}


def _desired_fact_tuples(
    facts: list[AttributionFact],
) -> set[tuple[str, str, str | None, str | None, str, str, str]]:
    return {
        (f.field, f.value, f.value_id, f.source_ref, f.derivation, f.verification_status, f.confidence)
        for f in facts
    }


def migrate_rijksmuseum_attributions(
    db_path: Path,
    *,
    apply: bool = False,
    diff_csv: Path | None = None,
) -> dict[str, Any]:
    """Run dry-run or apply migration on ``db_path`` and write per-row diff CSV."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")

    csv_path = diff_csv or db_path.with_name(f"{db_path.stem}_rijks_attributions_diff.csv")
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    uri = f"file:{db_path.resolve()}?mode=ro" if not apply else str(db_path)
    conn = sqlite3.connect(uri, uri=not apply)
    try:
        if apply:
            ae.ensure_schema(conn)
            ae.register_sql_functions(conn)

        has_facts_table = ae.has_enrichment(conn)
        rows = conn.execute(
            "SELECT canonical_id, title, artist_name, dedup_key, museum_record_url "
            "FROM normalized_artworks WHERE museum_code = 'rijksmuseum' ORDER BY canonical_id"
        ).fetchall()

        pattern_counts: Counter[str] = Counter()
        diff_rows: list[dict[str, Any]] = []
        changed_name_ids: list[str] = []
        facts_updated = 0
        names_updated = 0
        updates: list[tuple[str, str, str, list[AttributionFact], bool, bool]] = []

        for cid, title, current_artist, current_dedup_key, record_url in rows:
            prior_original = _existing_original_display(conn, cid) if has_facts_table else None
            raw_source_name = prior_original if prior_original is not None else (current_artist or "")
            split = split_rijks_artist(raw_source_name)
            pattern_counts[split.pattern_category] += 1

            source_ref = str(record_url or "").strip() or None
            facts = rijks_attribution_facts(raw_source_name, source_ref=source_ref)

            new_dedup = _make_dedup_key(split.artist_name, title or "")
            name_changed = (current_artist or "") != split.artist_name
            dedup_changed = (current_dedup_key or "") != new_dedup and name_changed

            existing_facts = _existing_attribution_fact_tuples(conn, cid) if has_facts_table else set()
            facts_changed = existing_facts != _desired_fact_tuples(facts)

            if name_changed or facts_changed:
                diff_rows.append(
                    {
                        "canonical_id": cid,
                        "pattern_category": split.pattern_category,
                        "old_artist_name": current_artist or "",
                        "new_artist_name": split.artist_name,
                        "artist_display_original": split.raw_artist_name,
                        "attribution_qualifier": split.attribution_qualifier,
                        "attribution_evidence": split.attribution_evidence,
                        "producers": "; ".join(f"{r}:{n}" for r, n in split.producers),
                        "name_changed": str(name_changed).lower(),
                        "facts_changed": str(facts_changed).lower(),
                    }
                )
            if name_changed:
                changed_name_ids.append(cid)
                names_updated += 1
            if facts_changed:
                facts_updated += 1
            if name_changed or dedup_changed or facts_changed:
                updates.append((cid, split.artist_name, new_dedup, facts, name_changed or dedup_changed, facts_changed))

        if apply and updates:
            with conn:
                for cid, new_name, new_dedup, facts, do_row, do_facts in updates:
                    if do_row:
                        conn.execute(
                            "UPDATE normalized_artworks SET artist_name = ?, dedup_key = ? WHERE canonical_id = ?",
                            (new_name, new_dedup, cid),
                        )
                    if do_facts:
                        write_attribution_facts(conn, cid, facts)
                if changed_name_ids:
                    refresh_fts(conn, changed_name_ids)

        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=[
                    "canonical_id",
                    "pattern_category",
                    "old_artist_name",
                    "new_artist_name",
                    "artist_display_original",
                    "attribution_qualifier",
                    "attribution_evidence",
                    "producers",
                    "name_changed",
                    "facts_changed",
                ],
            )
            writer.writeheader()
            writer.writerows(diff_rows)

        return {
            "db_path": str(db_path),
            "applied": apply,
            "total_rijks": len(rows),
            "names_to_update": names_updated,
            "facts_to_update": facts_updated,
            "diff_rows": len(diff_rows),
            "diff_csv": str(csv_path),
            "pattern_counts": dict(pattern_counts),
            "sample_diffs": diff_rows,
        }
    finally:
        conn.close()


def _select_diverse_samples(diff_rows: list[dict[str, Any]], limit: int = 20) -> list[dict[str, Any]]:
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for row in diff_rows:
        if row["name_changed"] == "true":
            by_cat.setdefault(row["pattern_category"], []).append(row)
    selected: list[dict[str, Any]] = []
    idx = 0
    while len(selected) < limit:
        added = False
        for cat in sorted(by_cat):
            if idx < len(by_cat[cat]):
                selected.append(by_cat[cat][idx])
                added = True
                if len(selected) >= limit:
                    break
        if not added:
            break
        idx += 1
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(description="Normalize Rijksmuseum attributions and store artwork_facts.")
    parser.add_argument("--db", type=Path, required=True, help="Path to target SQLite database copy.")
    parser.add_argument("--apply", action="store_true", help="Apply updates (default is dry-run).")
    parser.add_argument("--diff-csv", type=Path, default=None, help="Output path for per-row diff CSV.")
    args = parser.parse_args()

    result = migrate_rijksmuseum_attributions(args.db, apply=args.apply, diff_csv=args.diff_csv)
    mode = "APPLIED" if result["applied"] else "DRY-RUN"
    print(f"[{mode}] db={result['db_path']}")
    print(
        f"total_rijks={result['total_rijks']} names_changed={result['names_to_update']} "
        f"facts_changed={result['facts_to_update']} diff_rows={result['diff_rows']}"
    )
    print(f"diff_csv={result['diff_csv']}")
    print("Pattern counts:")
    for pat, cnt in sorted(result["pattern_counts"].items(), key=lambda x: (-x[1], x[0])):
        print(f"  {pat:34s}: {cnt}")

    samples = _select_diverse_samples(result["sample_diffs"], limit=20)
    print(f"\nBefore/after examples ({len(samples)}):")
    for i, row in enumerate(samples, 1):
        print(
            f"  {i:2d}. {row['canonical_id']:26s} | {row['old_artist_name']!r} -> {row['new_artist_name']!r} "
            f"| qual={row['attribution_qualifier']!r} | ev={row['attribution_evidence']!r} ({row['pattern_category']})"
        )


if __name__ == "__main__":
    main()
