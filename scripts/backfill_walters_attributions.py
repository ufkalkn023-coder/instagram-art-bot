#!/usr/bin/env python3
"""Idempotent: every Walters creator id kept in artist_display_original gets a readable fact.

Ids already represented by a producer:<role> fact are skipped. Culture names become
'cultural_attribution'; any other unrepresented creator (e.g. an institution) becomes
'producer:unspecified'. Dry run unless --apply.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.walters_creators import CULTURE_ANONYMOUS_NAMES  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--creators-csv", type=Path, required=True)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    names = {r["id"]: (r.get("name") or "").strip() for r in csv.DictReader(a.creators_csv.open(encoding="utf-8")) if r.get("id") and (r.get("name") or "").strip()}
    conn = sqlite3.connect(a.db)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute("SELECT canonical_id, value FROM artwork_facts WHERE source='museum:walters' "
                        "AND field='artist_display_original'").fetchall()
    added = {"cultural_attribution": 0, "producer:unspecified": 0}
    for cid, raw in rows:
        have = {str(v).split(":")[-1] for (v,) in conn.execute(
            "SELECT value_id FROM artwork_facts WHERE canonical_id=? AND value_id LIKE 'walters:%'", (cid,))}
        url = conn.execute("SELECT museum_record_url FROM normalized_artworks WHERE canonical_id=?", (cid,)).fetchone()[0]
        for wid in dict.fromkeys(x.strip() for x in re.split(r"[|;,]", raw or "") if x.strip()):
            name = names.get(wid)
            if not name or wid in have:
                continue
            field = "cultural_attribution" if name in CULTURE_ANONYMOUS_NAMES else "producer:unspecified"
            exists = conn.execute("SELECT 1 FROM artwork_facts WHERE canonical_id=? AND field=? AND value=? "
                                  "AND source='museum:walters'", (cid, field, name)).fetchone()
            if exists:
                continue
            conn.execute("INSERT INTO artwork_facts (canonical_id, field, value, value_id, source, source_ref, retrieved_at, "
                         "derivation, verification_status, confidence) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (cid, field, name, f"walters:{wid}", "museum:walters", url or "walters creators.csv", now,
                          "official_museum", "source_asserted", "high"))
            added[field] += 1
    if a.apply:
        conn.commit()
    else:
        conn.rollback()
    print(json.dumps({"mode": "apply" if a.apply else "dry_run", "added": added}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
