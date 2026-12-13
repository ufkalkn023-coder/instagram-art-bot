#!/usr/bin/env python3
"""Resumable high-speed quality gate & image verifier for Artfolio's SQLite archive.

1. Quarantines low-quality noise (curator_score < min_floor) into ``low_quality_excluded``.
2. Samples top-scored unverified official museum artworks round-robin across museums.
3. Verifies live HTTP 200 + valid image MIME + >= 15 KB via pooled HTTP keep-alive sessions.
4. Promotes passing artworks to ``archive_tier='publish_ready'`` and quarantines broken
   URLs into ``archive_tier='broken_image'``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_artwork_library import DEFAULT_DB_PATH  # noqa: E402

USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"
_thread_local = threading.local()


def _get_session() -> requests.Session:
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update({"User-Agent": USER_AGENT})
        _thread_local.session = sess
    return sess


def _check_url(url: str) -> tuple[bool, str]:
    sess = _get_session()
    try:
        r = sess.head(url, timeout=8, allow_redirects=True)
        if r.status_code in {405, 501}:
            r = sess.get(url, timeout=8, stream=True)
            r.close()
        if r.status_code != 200:
            return False, f"http_{r.status_code}"
        ct = str(r.headers.get("content-type") or "").lower()
        if ct and "image" not in ct and "octet-stream" not in ct:
            return False, "non_image_mime"
        cl = r.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) < 15_000:
            return False, "too_small_bytes"
        return True, "ok"
    except requests.RequestException as exc:
        return False, f"net_{type(exc).__name__}"


def run_quality_verification(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    batch_size: int = 3500,
    min_score_for_publish: float = 78.0,
    quality_floor: float = 60.0,
    workers: int = 24,
    only_ids: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    conn = sqlite3.connect(str(db_path))

    quarantined_low_quality = 0
    if only_ids:
        # Targeted run: the same eligibility and image check for the named works only;
        # no archive-wide quarantine, no score threshold beyond the quality floor.
        marks = ",".join("?" for _ in only_ids)
        rows = conn.execute(
            f"""
            SELECT canonical_id, museum_code, image_url, curator_score
            FROM normalized_artworks
            WHERE canonical_id IN ({marks})
              AND source_tier = 'official_museum'
              AND archive_tier = 'research_only'
              AND image_verified_status = 'unverified'
              AND rights_state = 'verified_open_usable'
              AND COALESCE(curator_score, 0) >= ?
            ORDER BY canonical_id
            """,
            (*only_ids, quality_floor),
        ).fetchall()
    else:
        # 1) Quarantine low-quality noise so it never pollutes default searches
        with conn:
            cur = conn.execute(
                "UPDATE normalized_artworks SET archive_tier = 'low_quality_excluded' "
                "WHERE archive_tier = 'research_only' AND COALESCE(curator_score, 0) < ?",
                (quality_floor,),
            )
            quarantined_low_quality = cur.rowcount

        # 2) Select highest-quality unverified official museum candidates (excluding AIC bulk hammering)
        rows = conn.execute(
            """
            SELECT canonical_id, museum_code, image_url, curator_score
            FROM normalized_artworks
            WHERE source_tier = 'official_museum'
              AND archive_tier = 'research_only'
              AND image_verified_status = 'unverified'
              AND museum_code != 'aic'
              AND COALESCE(curator_score, 0) >= ?
            ORDER BY curator_score DESC, canonical_id
            """,
            (min_score_for_publish,),
        ).fetchall()

    # Round-robin across museums so publish_ready grows with balanced museum diversity
    by_museum: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for cid, m_code, url, _score in rows:
        by_museum[m_code].append((cid, m_code, url))

    selected: list[tuple[str, str, str]] = []
    museum_keys = sorted(by_museum.keys(), key=lambda k: len(by_museum[k]), reverse=True)
    idx = 0
    while len(selected) < batch_size and museum_keys:
        next_keys = []
        for mk in museum_keys:
            bucket = by_museum[mk]
            if idx < len(bucket):
                selected.append(bucket[idx])
                next_keys.append(mk)
                if len(selected) >= batch_size:
                    break
        museum_keys = next_keys
        idx += 1

    passed_ids: list[tuple[str]] = []
    failed_ids: list[tuple[str]] = []
    passed_by_museum: Counter[str] = Counter()
    failed_by_reason: Counter[str] = Counter()
    failed_by_museum: Counter[str] = Counter()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_check_url, url): (cid, m_code) for cid, m_code, url in selected}
        for fut in as_completed(futs):
            cid, m_code = futs[fut]
            ok, reason = fut.result()
            if ok:
                passed_ids.append((cid,))
                passed_by_museum[m_code] += 1
            else:
                failed_ids.append((cid,))
                failed_by_reason[reason] += 1
                failed_by_museum[m_code] += 1

    with conn:
        if passed_ids:
            conn.executemany(
                "UPDATE normalized_artworks SET archive_tier = 'publish_ready', image_verified_status = 'verified_ok' "
                "WHERE canonical_id = ?",
                passed_ids,
            )
        if failed_ids:
            conn.executemany(
                "UPDATE normalized_artworks SET archive_tier = 'broken_image', image_verified_status = 'failed' "
                "WHERE canonical_id = ?",
                failed_ids,
            )

    tier_totals = dict(
        conn.execute(
            "SELECT archive_tier, COUNT(*) FROM normalized_artworks GROUP BY archive_tier ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    ready_by_museum = dict(
        conn.execute(
            "SELECT museum_code, COUNT(*) FROM normalized_artworks "
            "WHERE archive_tier = 'publish_ready' GROUP BY museum_code ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    avg_ready_score = round(
        float(
            conn.execute(
                "SELECT COALESCE(AVG(curator_score), 0) FROM normalized_artworks WHERE archive_tier = 'publish_ready'"
            ).fetchone()[0]
        ),
        1,
    )
    conn.close()

    return {
        "elapsed_seconds": round(time.perf_counter() - t0, 1),
        "quarantined_low_quality": quarantined_low_quality,
        "checked_this_batch": len(selected),
        "promoted_publish_ready": len(passed_ids),
        "quarantined_broken_images": len(failed_ids),
        "pass_rate_pct": round(100.0 * len(passed_ids) / max(1, len(selected)), 1),
        "promoted_by_museum": dict(passed_by_museum.most_common()),
        "failed_by_museum": dict(failed_by_museum.most_common()),
        "failed_by_reason": dict(failed_by_reason.most_common()),
        "publish_ready_total": tier_totals.get("publish_ready", 0),
        "publish_ready_avg_score": avg_ready_score,
        "publish_ready_by_museum": ready_by_museum,
        "archive_tier_totals": tier_totals,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify & promote high-quality artworks to publish_ready.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--batch", type=int, default=3500)
    parser.add_argument("--min-score", type=float, default=78.0)
    parser.add_argument("--floor", type=float, default=60.0)
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--ids", nargs="+", help="Verify only these canonical ids (no archive-wide quarantine)")
    args = parser.parse_args()
    summary = run_quality_verification(
        args.db,
        batch_size=args.batch,
        min_score_for_publish=args.min_score,
        quality_floor=args.floor,
        workers=args.workers,
        only_ids=args.ids,
    )
    if args.ids:
        summary["requested_ids"] = list(args.ids)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
