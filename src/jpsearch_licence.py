"""Japan Search licence re-verification (owner decision 2026-12-11).

Japan Search rows enter the library only when the item record itself states an open licence:
``common.contentsRightsType`` is public domain, PDM or CC0. Anything else (CC BY and stricter,
missing or unknown) stays research_only and can never be promoted.

The old collector (scripts/build_artwork_library.py ``fetch_japan_search_pd``) wrote
``image_license='PDM-1.0'`` for every row and kept no raw record, so that field is not proof.
Each row is re-read from the Japan Search item API (free, no key, one request a second) and
the result goes to ``jpsearch_licence_check``; promotion requires ``verdict = 'open'`` there.

* open: ``image_license`` follows the record (PDM-1.0 or CC0-1.0); the record's full image
  (``contentsUrl``) replaces the thumbnail so the size check measures the real image.
* not_open: ``rights_state = 'licence_unconfirmed'``; the tier stays research_only.
* missing (HTTP 404/410): ``rights_state = 'licence_unconfirmed'``.

Previous values are kept in the check table, so the correction can be reversed.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from typing import Any, Callable, Mapping

import requests

from src import library_collection as lc

ITEM_API = "https://jpsearch.go.jp/api/item/{id}"
REQUEST_INTERVAL_S = 1.0
USER_AGENT = "ArtfolioLibraryBot/1.0 (+museum open-access research)"

# contentsRightsType values that state an open licence, and the licence they map to.
OPEN_RIGHTS: Mapping[str, str] = {"pdm": "PDM-1.0", "publicdomain": "PDM-1.0", "pd": "PDM-1.0",
                                  "cc0": "CC0-1.0"}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jpsearch_licence_check (
    canonical_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,              -- open | not_open | missing
    rights_type TEXT,
    contents_url TEXT,
    previous_image_url TEXT,
    previous_image_license TEXT,
    previous_rights_state TEXT,
    checked_at TEXT NOT NULL
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def rights_verdict(record: Mapping[str, Any] | None) -> tuple[str, str, str | None]:
    """(verdict, rights_type, full image url) from a Japan Search item record."""
    common = (record or {}).get("common") if isinstance(record, Mapping) else None
    if not isinstance(common, Mapping):
        return "not_open", "", None
    rights = str(common.get("contentsRightsType") or "").strip().lower()
    urls = common.get("contentsUrl") or []
    url = next((str(u).strip() for u in urls if str(u).strip().startswith("https://")), None) \
        if isinstance(urls, list) else None
    return ("open" if rights in OPEN_RIGHTS else "not_open"), rights, url


def fetch_item(source_id: str, session: requests.Session | None = None) -> tuple[int, dict[str, Any] | None]:
    """(HTTP status, record or None). Raises on network errors (the row is retried later)."""
    response = (session or requests).get(ITEM_API.format(id=source_id), headers={"User-Agent": USER_AGENT},
                                         timeout=20)
    if response.status_code != 200:
        return response.status_code, None
    return 200, response.json()


def pending_rows(conn: sqlite3.Connection, limit: int) -> list[tuple[str, str, str, str, str]]:
    ensure_schema(conn)
    return conn.execute(
        "SELECT n.canonical_id, n.source_object_id, n.image_url, n.image_license, n.rights_state "
        "FROM normalized_artworks n WHERE n.museum_code = 'jpsearch' AND n.archive_tier != 'publish_ready' "
        "AND NOT EXISTS (SELECT 1 FROM jpsearch_licence_check j WHERE j.canonical_id = n.canonical_id) "
        "ORDER BY n.canonical_id LIMIT ?", (limit,)).fetchall()


def reverify(conn: sqlite3.Connection, *, limit: int = 2000,
             fetch: Callable[[str], tuple[int, dict[str, Any] | None]] | None = None,
             sleep: Callable[[float], None] = time.sleep,
             should_stop: Callable[[], bool] = lambda: False,
             max_runtime_s: float | None = None) -> dict[str, Any]:
    """Re-read up to ``limit`` unchecked Japan Search rows and record their licence verdict."""
    session = requests.Session()
    fetch = fetch or (lambda sid: fetch_item(sid, session))
    stats: Counter = Counter()
    rights_seen: Counter = Counter()
    t0 = time.monotonic()
    for i, (cid, source_id, image_url, licence, rights_state) in enumerate(pending_rows(conn, limit)):
        if should_stop() or (max_runtime_s and time.monotonic() - t0 > max_runtime_s):
            stats["stopped"] += 1
            break
        if i:
            sleep(REQUEST_INTERVAL_S)
        try:
            status, record = fetch(str(source_id))
        except (requests.RequestException, ValueError):
            stats["transient"] += 1
            continue
        if status in (404, 410):
            verdict, rights, url = "missing", "", None
        elif status != 200:
            stats[f"http_{status}"] += 1
            if status == 429:
                break
            continue
        else:
            verdict, rights, url = rights_verdict(record)
        rights_seen[rights or "(none)"] += 1
        with conn:
            conn.execute(
                "INSERT INTO jpsearch_licence_check (canonical_id, verdict, rights_type, contents_url, "
                "previous_image_url, previous_image_license, previous_rights_state, checked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, verdict, rights, url, image_url, licence, rights_state, lc.utc_now()))
            if verdict == "open":
                new_url = url or image_url
                conn.execute(
                    "UPDATE normalized_artworks SET image_license = ?, image_url = ?, "
                    "image_width = CASE WHEN ? THEN NULL ELSE image_width END, "
                    "image_height = CASE WHEN ? THEN NULL ELSE image_height END WHERE canonical_id = ?",
                    (OPEN_RIGHTS[rights], new_url, new_url != image_url, new_url != image_url, cid))
            else:
                conn.execute("UPDATE normalized_artworks SET rights_state = 'licence_unconfirmed' "
                             "WHERE canonical_id = ?", (cid,))
        stats[verdict] += 1
    remaining = conn.execute(
        "SELECT COUNT(*) FROM normalized_artworks n WHERE n.museum_code = 'jpsearch' "
        "AND n.archive_tier != 'publish_ready' AND NOT EXISTS "
        "(SELECT 1 FROM jpsearch_licence_check j WHERE j.canonical_id = n.canonical_id)").fetchone()[0]
    return {**dict(stats), "rights_types": dict(rights_seen.most_common()), "remaining": int(remaining),
            "elapsed_s": round(time.monotonic() - t0, 1)}


def image_hosts(conn: sqlite3.Connection) -> dict[str, int]:
    """Image hosts of open Japan Search rows (to review the allowlist)."""
    from src.library_promotion import host_of

    ensure_schema(conn)
    hosts: Counter = Counter()
    for (url,) in conn.execute("SELECT n.image_url FROM normalized_artworks n JOIN jpsearch_licence_check j "
                               "ON j.canonical_id = n.canonical_id WHERE j.verdict = 'open'"):
        hosts[host_of(url)] += 1
    return dict(hosts.most_common())


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_schema(conn)
    return {"verdicts": dict(conn.execute("SELECT verdict, COUNT(*) FROM jpsearch_licence_check GROUP BY 1")),
            "hosts": image_hosts(conn)}


if __name__ == "__main__":  # pragma: no cover - manual inspection helper
    import sys

    print(json.dumps(summary(sqlite3.connect(sys.argv[1])), indent=1))
