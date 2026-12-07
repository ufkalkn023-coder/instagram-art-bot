#!/usr/bin/env python3
"""Migrate Walters creator IDs in normalized_artworks and populate artwork_facts.

Dry-run by default; pass ``--apply`` to persist changes. Only operates on the
SQLite database path passed via ``--db``.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_artwork_library import _compute_curator_score, _make_dedup_key  # noqa: E402
from src import artwork_enrichment as ae  # noqa: E402
from src.library_collection import refresh_fts  # noqa: E402
from src.walters_creators import (  # noqa: E402
    CREATOR_ID_PATTERN,
    WaltersCreator,
    WaltersResolution,
    WaltersRoleIndex,
    build_walters_role_index,
    load_parent_book_map,
    load_walters_creator_map,
    resolve_walters_creators,
)

SOURCE_CACHE_DIR = REPO_ROOT / "data" / "knowledge_engine_v1_4_1" / "source_cache"
DEFAULT_ART_CSV = SOURCE_CACHE_DIR / "walters_art.csv"
DEFAULT_CREATORS_CSV = SOURCE_CACHE_DIR / "walters_creators.csv"
DEFAULT_RELATIONSHIPS_CSV = SOURCE_CACHE_DIR / "walters_relationships.csv"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_art_by_id(art_csv: Path) -> tuple[list[dict[str, str]], dict[str, dict[str, str]]]:
    if not art_csv.is_file():
        return [], {}
    csv.field_size_limit(10_000_000)
    rows: list[dict[str, str]] = []
    by_id: dict[str, dict[str, str]] = {}
    with art_csv.open(encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            rows.append(row)
            oid = str(row.get("ObjectID") or "").strip()
            if oid:
                by_id[oid] = row
    return rows, by_id


def _load_relationships(rel_csv: Path) -> list[dict[str, str]]:
    if not rel_csv.is_file():
        return []
    csv.field_size_limit(10_000_000)
    with rel_csv.open(encoding="utf-8", errors="replace", newline="") as fh:
        return list(csv.DictReader(fh))


def _build_facts_for_row(
    canonical_id: str,
    old_artist: str,
    museum_record_url: str,
    res: WaltersResolution,
    retrieved_at: str,
) -> list[tuple[str, str, str, str | None, str, str, str, str, str, str]]:
    rows: list[tuple[str, str, str, str | None, str, str, str, str, str, str]] = []
    obj_ref = museum_record_url or "walters_art.csv"
    rows.append(
        (
            canonical_id,
            "artist_display_original",
            old_artist,
            None,
            "museum:walters",
            obj_ref,
            retrieved_at,
            "official_museum",
            "source_asserted",
            "high",
        )
    )
    for prod in res.producers:
        val_id = f"walters:{prod.creator_id}" if prod.creator_id else None
        rows.append(
            (
                canonical_id,
                f"producer:{prod.role}",
                prod.name,
                val_id,
                "museum:walters",
                prod.creator_url or "walters_creators.csv",
                retrieved_at,
                "official_museum",
                "source_asserted",
                "high",
            )
        )
    for qual in res.attribution_qualifiers:
        rows.append(
            (
                canonical_id,
                "attribution_qualifier",
                qual,
                None,
                "museum:walters",
                "walters_creators.csv",
                retrieved_at,
                "official_museum",
                "source_asserted",
                "high",
            )
        )
    for ev in res.attribution_evidence:
        rows.append(
            (
                canonical_id,
                "attribution_evidence",
                ev,
                None,
                "museum:walters",
                "walters_creators.csv",
                retrieved_at,
                "official_museum",
                "source_asserted",
                "high",
            )
        )
    return rows


def run_migration(
    *,
    db_path: Path,
    creators_csv: Path,
    relationships_csv: Path | None,
    art_csv: Path | None,
    diff_csv: Path | None,
    apply: bool,
) -> dict[str, Any]:
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")
    if not creators_csv.is_file():
        raise FileNotFoundError(f"Creators CSV not found: {creators_csv}")

    creator_map: dict[str, WaltersCreator] = load_walters_creator_map(creators_csv)
    art_rows, art_by_id = _load_art_by_id(art_csv) if art_csv else ([], {})
    rel_rows = _load_relationships(relationships_csv) if relationships_csv else []
    parent_map = load_parent_book_map(relationships_csv) if relationships_csv and relationships_csv.is_file() else {}
    role_index: WaltersRoleIndex | None = (
        build_walters_role_index(creator_map, art_rows, rel_rows) if art_rows else None
    )

    conn = sqlite3.connect(str(db_path)) if apply else sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        walters_rows = conn.execute(
            """
            SELECT canonical_id, source_object_id, title, artist_name, creation_date,
                   artistic_technique_json, subjects_json, culture, classification,
                   image_width, image_height, museum_record_url, curator_score, dedup_key,
                   archive_tier
            FROM normalized_artworks
            WHERE museum_code = 'walters'
            ORDER BY CAST(source_object_id AS INTEGER), canonical_id
            """
        ).fetchall()

        other_dedup: dict[str, list[str]] = defaultdict(list)
        for cid, dk in conn.execute(
            "SELECT canonical_id, dedup_key FROM normalized_artworks "
            "WHERE museum_code != 'walters' AND COALESCE(dedup_key, '') != ''"
        ).fetchall():
            other_dedup[str(dk)].append(str(cid))

        retrieved_at = _utc_now()
        outcome_counts: Counter[str] = Counter()
        fact_field_counts: Counter[str] = Counter()
        multi_producer_rows = 0
        culture_backfilled = 0
        changed_updates: list[tuple[str, str, str, str]] = []
        changed_ids: list[str] = []
        facts_to_insert: list[tuple[str, str, str, str | None, str, str, str, str, str, str]] = []
        diff_rows: list[dict[str, Any]] = []

        score_deltas: list[float] = []
        score_increased = 0
        score_decreased = 0
        score_unchanged = 0
        projected_walters_dedup: dict[str, list[str]] = defaultdict(list)

        for (
            can_id, oid, title, old_artist, creation_date, tech_json, subj_json,
            old_culture, classification, img_w, img_h, rec_url, old_score, old_dedup,
            archive_tier,
        ) in walters_rows:
            old_artist_str = str(old_artist or "")
            old_culture_str = str(old_culture or "")
            old_dedup_str = str(old_dedup or "")

            if not CREATOR_ID_PATTERN.match(old_artist_str):
                if old_dedup_str:
                    projected_walters_dedup[old_dedup_str].append(can_id)
                outcome_counts["skipped_non_numeric"] += 1
                continue

            art = art_by_id.get(str(oid), {})
            parent_descs = [
                str(art_by_id[pid].get("Description") or "")
                for pid in parent_map.get(str(oid), ())
                if pid in art_by_id
            ]
            res = resolve_walters_creators(
                old_artist_str,
                creator_map,
                role_index=role_index,
                object_id=str(oid),
                classification=str(art.get("Classification") or classification or ""),
                object_name=str(art.get("ObjectName") or ""),
                title=str(art.get("Title") or title or ""),
                description=str(art.get("Description") or ""),
                parent_descriptions=parent_descs,
            )

            outcome_counts[res.status] += 1
            if len(res.producers) > 1:
                multi_producer_rows += 1

            new_artist = res.artist_name
            if not old_culture_str.strip() and res.culture_attributions:
                new_culture = ", ".join(res.culture_attributions)
                culture_backfilled += 1
            else:
                new_culture = old_culture_str

            new_dedup = _make_dedup_key(new_artist, title or "")
            if new_dedup:
                projected_walters_dedup[new_dedup].append(can_id)

            new_score = _compute_curator_score(
                title=title or "",
                artist_name=new_artist,
                creation_date=creation_date or "",
                artistic_technique_json=tech_json or "",
                subjects_json=subj_json or "",
                image_width=img_w,
                image_height=img_h,
                museum_record_url=rec_url or "",
                museum_code="walters",
                classification=classification or "",
            )
            base_score = float(old_score) if old_score is not None else 0.0
            delta = round(new_score - base_score, 1)
            score_deltas.append(delta)
            if delta > 0:
                score_increased += 1
            elif delta < 0:
                score_decreased += 1
            else:
                score_unchanged += 1

            row_changed = (
                new_artist != old_artist_str
                or new_culture != old_culture_str
                or new_dedup != old_dedup_str
            )
            if row_changed:
                changed_updates.append((new_artist, new_culture, new_dedup, can_id))
                changed_ids.append(can_id)

            row_facts = _build_facts_for_row(can_id, old_artist_str, str(rec_url or ""), res, retrieved_at)
            facts_to_insert.extend(row_facts)
            for f in row_facts:
                fact_field_counts[f[1]] += 1

            diff_rows.append(
                {
                    "canonical_id": can_id,
                    "source_object_id": oid,
                    "status": res.status,
                    "old_artist_name": old_artist_str,
                    "new_artist_name": new_artist,
                    "old_culture": old_culture_str,
                    "new_culture": new_culture,
                    "old_dedup_key": old_dedup_str,
                    "new_dedup_key": new_dedup,
                    "old_curator_score": base_score,
                    "new_curator_score": new_score,
                    "curator_score_delta": delta,
                    "archive_tier": archive_tier,
                    "producers": "|".join(f"{p.role}:{p.name}({p.creator_id})" for p in res.producers),
                    "attribution_qualifiers": "|".join(res.attribution_qualifiers),
                    "attribution_evidence": "|".join(res.attribution_evidence),
                    "changed": int(row_changed),
                }
            )

        walters_internal_collisions = {
            dk: cids for dk, cids in projected_walters_dedup.items() if len(cids) > 1
        }
        cross_museum_collisions = {
            dk: (cids, other_dedup[dk])
            for dk, cids in projected_walters_dedup.items()
            if dk in other_dedup
        }

        if diff_csv is not None:
            diff_csv.parent.mkdir(parents=True, exist_ok=True)
            fieldnames = [
                "canonical_id", "source_object_id", "status", "old_artist_name", "new_artist_name",
                "old_culture", "new_culture", "old_dedup_key", "new_dedup_key",
                "old_curator_score", "new_curator_score", "curator_score_delta", "archive_tier",
                "producers", "attribution_qualifiers", "attribution_evidence", "changed",
            ]
            with diff_csv.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(diff_rows)

        facts_inserted = 0
        if apply:
            ae.ensure_schema(conn)
            ae.register_sql_functions(conn)
            with conn:
                if changed_updates:
                    conn.executemany(
                        "UPDATE normalized_artworks SET artist_name = ?, culture = ?, dedup_key = ? "
                        "WHERE canonical_id = ? AND museum_code = 'walters'",
                        changed_updates,
                    )
                if facts_to_insert:
                    before_changes = conn.total_changes
                    conn.executemany(
                        "INSERT OR IGNORE INTO artwork_facts ("
                        "canonical_id, field, value, value_id, source, source_ref, retrieved_at, "
                        "derivation, verification_status, confidence"
                        ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                        facts_to_insert,
                    )
                    facts_inserted = conn.total_changes - before_changes
                if changed_ids:
                    refresh_fts(conn, changed_ids)

        remaining_numeric = sum(
            1
            for (aname,) in conn.execute(
                "SELECT artist_name FROM normalized_artworks WHERE museum_code = 'walters'"
            ).fetchall()
            if CREATOR_ID_PATTERN.match(str(aname or ""))
        )
    finally:
        conn.close()

    return {
        "mode": "apply" if apply else "dry_run",
        "db_path": str(db_path),
        "diff_csv": str(diff_csv) if diff_csv else None,
        "total_walters_rows": len(walters_rows),
        "rows_to_update": len(changed_updates),
        "outcomes": dict(outcome_counts),
        "multi_producer_rows": multi_producer_rows,
        "culture_backfilled": culture_backfilled,
        "facts_planned": len(facts_to_insert),
        "facts_inserted": facts_inserted if apply else 0,
        "facts_by_field": dict(sorted(fact_field_counts.items())),
        "dedup_collisions": {
            "walters_internal_keys": len(walters_internal_collisions),
            "walters_internal_extra_rows": sum(len(v) - 1 for v in walters_internal_collisions.values()),
            "cross_museum_keys": len(cross_museum_collisions),
            "cross_museum_sample": [
                {"dedup_key": dk, "walters": w_ids[:3], "others": o_ids[:3]}
                for dk, (w_ids, o_ids) in list(cross_museum_collisions.items())[:10]
            ],
        },
        "curator_score_impact_unwritten": {
            "increased": score_increased,
            "decreased": score_decreased,
            "unchanged": score_unchanged,
            "mean_delta": round(sum(score_deltas) / len(score_deltas), 2) if score_deltas else 0.0,
        },
        "remaining_numeric_artist_name": remaining_numeric,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve Walters creator IDs and populate artwork_facts.")
    parser.add_argument("--db", type=Path, required=True, help="Target SQLite DB path (explicitly required).")
    parser.add_argument("--creators-csv", type=Path, default=DEFAULT_CREATORS_CSV)
    parser.add_argument("--relationships-csv", type=Path, default=DEFAULT_RELATIONSHIPS_CSV)
    parser.add_argument("--art-csv", type=Path, default=DEFAULT_ART_CSV)
    parser.add_argument("--diff-csv", type=Path, default=None)
    parser.add_argument("--apply", action="store_true", help="Write changes to the database (default: dry-run).")
    args = parser.parse_args(argv)

    diff_csv = args.diff_csv or (args.db.parent / "walters_creators_diff.csv")
    summary = run_migration(
        db_path=args.db,
        creators_csv=args.creators_csv,
        relationships_csv=args.relationships_csv,
        art_csv=args.art_csv,
        diff_csv=diff_csv,
        apply=args.apply,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
