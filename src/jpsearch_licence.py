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
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timezone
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


# ----------------------------------------------------------------------------- NDL full-size images
# National Diet Library rows carry only a 256 px IIIF thumbnail. The same IIIF image at full size
# replaces it only when it answers a plain GET with 200 and its short edge is at least 1080 px
# (owner decision 2026-12-11). The old address is kept in ``image_url_upgrades``.
NDL_THUMB = re.compile(r"^(https://www\.dl\.ndl\.go\.jp/api/iiif/[^/?#]+/[^/?#]+)/full/256,/0/default\.jpg$")
UPGRADE_MIN_SHORT_EDGE = 1080
# NDL answered 429 after about 20 requests at one a second (2026-12-11): pace it slower and
# stop at the first 429; the nightly job takes the rest in small batches.
NDL_REQUEST_INTERVAL_S = 4.0
# 429 handling uses the collection line's own source state and pause rule (lc.pause_for:
# Retry-After, or an hour). Two runs in a row ending in 429 halve the per-run quota.
NDL_STREAM = lc.Stream("jpsearch", "ndl_full_size", 0)
NDL_MIN_LIMIT = 10

UPGRADE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS image_url_upgrades (
    canonical_id TEXT PRIMARY KEY,
    old_image_url TEXT NOT NULL,
    candidate_url TEXT NOT NULL,
    verdict TEXT NOT NULL,              -- upgraded | kept
    http_status INTEGER,
    width INTEGER,
    height INTEGER,
    reason TEXT,
    checked_at TEXT NOT NULL
);
"""


def ndl_full_url(url: str) -> str | None:
    """Full-size IIIF address for an NDL 256 px thumbnail, else None."""
    match = NDL_THUMB.match(str(url or ""))
    return f"{match.group(1)}/full/full/0/default.jpg" if match else None


def _default_full_probe(session: requests.Session) -> Callable[[str], dict[str, Any]]:
    from src.library_promotion import _domain_match, allowed_hosts, host_of

    hosts = allowed_hosts("museums", "jpsearch")

    def probe(url: str) -> dict[str, Any]:
        if not _domain_match(host_of(url), hosts):
            return {"ok": False, "reason": "url_not_allowed", "status": None}
        saved = lc.IMAGE_HOST_ALLOWLIST
        lc.IMAGE_HOST_ALLOWLIST = hosts
        try:
            return lc.probe_image(url, session=session, ranged=False)
        finally:
            lc.IMAGE_HOST_ALLOWLIST = saved

    return probe


def upgrade_verdict(result: Mapping[str, Any]) -> tuple[str, str]:
    """('upgraded' | 'kept', reason): only a 200 with a measured short edge >= 1080 px upgrades."""
    if not result.get("ok"):
        return "kept", str(result.get("reason") or "probe_failed")
    if result.get("status") != 200:
        return "kept", f"http_{result.get('status')}"
    w, h = result.get("width"), result.get("height")
    if not (w and h):
        return "kept", "size_unknown"
    if min(w, h) < UPGRADE_MIN_SHORT_EDGE:
        return "kept", f"below_{UPGRADE_MIN_SHORT_EDGE}px"
    return "upgraded", "ok"


def _now_iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ndl_quota(cursor: Mapping[str, Any], limit: int) -> int:
    """Per-run quota after halvings (never below NDL_MIN_LIMIT, never above ``limit``)."""
    halvings = int(cursor.get("halvings") or 0)
    return min(limit, max(NDL_MIN_LIMIT, limit >> halvings))


def _save_ndl_state(conn: sqlite3.Connection, cursor: Mapping[str, Any], status: str, detail: str | None,
                    paused_until: str | None) -> None:
    lc.load_state(conn, NDL_STREAM)  # creates the row on first use
    lc._set_status(conn, NDL_STREAM, status, detail, paused_until)
    conn.execute("UPDATE collection_source_state SET cursor_json = ? WHERE stream = ?",
                 (json.dumps(dict(cursor), sort_keys=True), NDL_STREAM.stream_id))


def upgrade_ndl_images(conn: sqlite3.Connection, *, limit: int = 1000,
                       probe: Callable[[str], dict[str, Any]] | None = None,
                       sleep: Callable[[float], None] = time.sleep,
                       should_stop: Callable[[], bool] = lambda: False,
                       now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict[str, Any]:
    """Swap NDL thumbnails for full-size IIIF images that pass the 200 / 1080 px rule.

    Only open-licence jpsearch rows outside publish_ready are touched. Transient failures
    (network, 5xx) are not recorded, so a later run retries them. A 429 ends the pass and
    pauses the NDL stream with ``lc.pause_for`` (Retry-After, or an hour); a run while paused
    does nothing. Two runs in a row ending in 429 halve the quota (state in
    ``collection_source_state``, stream ``jpsearch:ndl_full_size``).
    """
    ensure_schema(conn)
    conn.executescript(UPGRADE_SCHEMA_SQL)
    with conn:
        state = lc.load_state(conn, NDL_STREAM)
    cursor = dict(state["cursor"] or {})
    if state["paused_until"] and state["paused_until"] > _now_iso(now()):
        return {"checked": 0, "paused_until": state["paused_until"], "quota": ndl_quota(cursor, limit)}
    limit = ndl_quota(cursor, limit)
    probe = probe or _default_full_probe(requests.Session())
    rows = conn.execute(
        "SELECT n.canonical_id, n.image_url FROM normalized_artworks n JOIN jpsearch_licence_check j "
        "ON j.canonical_id = n.canonical_id AND j.verdict = 'open' "
        "WHERE n.museum_code = 'jpsearch' AND n.archive_tier != 'publish_ready' "
        "AND NOT EXISTS (SELECT 1 FROM image_url_upgrades u WHERE u.canonical_id = n.canonical_id) "
        "ORDER BY n.canonical_id").fetchall()
    stats: Counter = Counter()
    examples: list[dict[str, Any]] = []
    done = 0
    retry_after: float | None = None
    for cid, old_url in rows:
        candidate = ndl_full_url(old_url)
        if candidate is None:
            continue
        if done >= limit or should_stop():
            break
        if done:
            sleep(NDL_REQUEST_INTERVAL_S)
        done += 1
        result = probe(candidate)
        # The candidate is always on the allowlisted NDL host, so url_not_allowed here means a
        # redirect left the allowlist for a moment (32 rows on 2026-12-12, interleaved with
        # successes): retry next run instead of recording it. A failed lookup is transient below.
        if result.get("reason") == "url_not_allowed":
            stats["host_check_failed"] += 1
            continue
        if result.get("transient") or result.get("status") == 429:
            stats["transient"] += 1
            if result.get("status") == 429:
                stats["rate_limited"] += 1
                retry_after = result.get("retry_after")
                break
            continue
        verdict, reason = upgrade_verdict(result)
        w, h = result.get("width"), result.get("height")
        with conn:
            conn.execute(
                "INSERT INTO image_url_upgrades (canonical_id, old_image_url, candidate_url, verdict, http_status, "
                "width, height, reason, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, old_url, candidate, verdict, result.get("status"), w, h, reason, lc.utc_now()))
            if verdict == "upgraded":
                conn.execute("UPDATE normalized_artworks SET image_url = ?, image_width = ?, image_height = ?, "
                             "aspect_ratio = ? WHERE canonical_id = ? AND image_url = ?",
                             (candidate, w, h, round(w / h, 3), cid, old_url))
        stats[verdict] += 1
        stats[f"reason:{reason}"] += 1
        if len(examples) < 10:
            examples.append({"canonical_id": cid, "verdict": verdict, "status": result.get("status"),
                             "width": w, "height": h, "reason": reason})
    if stats["rate_limited"]:
        streak = int(cursor.get("rate_limited_runs") or 0) + 1
        if streak >= 2:  # two runs in a row: halve the quota, count the next pair from zero
            cursor["halvings"] = int(cursor.get("halvings") or 0) + 1
            streak = 0
        cursor["rate_limited_runs"] = streak
        until = _now_iso(now() + lc.pause_for("RATE_LIMITED", retry_after))
        with conn:
            _save_ndl_state(conn, cursor, "paused", f"RATE_LIMITED HTTP 429 (Retry-After {retry_after})", until)
        stats["paused_until"] = until
    elif done:
        cursor["rate_limited_runs"] = 0
        with conn:
            _save_ndl_state(conn, cursor, "active", None, None)
    pending = sum(1 for cid, url in conn.execute(
        "SELECT n.canonical_id, n.image_url FROM normalized_artworks n WHERE n.museum_code = 'jpsearch' "
        "AND NOT EXISTS (SELECT 1 FROM image_url_upgrades u WHERE u.canonical_id = n.canonical_id)")
        if ndl_full_url(url))
    return {**dict(stats), "checked": done, "pending": pending, "quota": limit, "examples": examples}


if __name__ == "__main__":  # pragma: no cover - manual inspection helper
    import sys

    print(json.dumps(summary(sqlite3.connect(sys.argv[1])), indent=1))
