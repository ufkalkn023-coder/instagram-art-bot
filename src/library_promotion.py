"""Promote research_only library rows to publish_ready with the existing publish rules.

Most research_only rows came from ``build_artwork_library`` and never entered ``collection_items``,
so ``library_collection.verify`` never sees them. This line probes their images with the same
``probe_image`` (https only, allowlisted public hosts, ranged read, measured pixel size) and applies
the publish rules that already exist elsewhere; it adds no new acceptance rule:

- licence: ``OPEN_LICENSES`` (CC0-1.0 / PDM-1.0) and ``rights_state='verified_open_usable'``;
  V&A and Mauritshuis never; sources whose licence is still under review are skipped.
- measured short edge >= ``MIN_CAROUSEL_HIGH_RES_SHORT_EDGE`` (1080 px).
- aspect ratio within ``artwork_intelligence`` bounds (0.32 .. 3.2).
- curator score >= ``QUALITY_FLOOR``.
- no publish_ready row with the same non-empty ``dedup_key``.
- museum (35%) and art type (40%) shares through the existing ``QuotaTracker``.

Every checked row gets one line in ``library_promotion_log`` with its verdict and reasons, so a
rejected row is not probed again. Quota-blocked and transient failures are not logged: they are
retried in a later run. Dead images (404/410) also move to ``archive_tier='broken_image'`` like
``verify`` does.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlparse

import requests

from src import library_collection as lc

PROMOTION_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS library_promotion_log (
    canonical_id TEXT PRIMARY KEY,
    phase TEXT NOT NULL,
    verdict TEXT NOT NULL,              -- promoted | rejected | broken_image
    reasons_json TEXT NOT NULL DEFAULT '[]',
    measured_width INTEGER,
    measured_height INTEGER,
    checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_promotion_log_checked ON library_promotion_log (checked_at);
"""

NEVER_SOURCES = frozenset({"vam", "mauritshuis"})
# Wellcome PDM-1.0 claims are still under licence review (artfolio-overnight README, 2026-12-10).
LICENCE_REVIEW_SOURCES = frozenset({"wellcome"})
# Image hosts of the museums this line serves, beyond lc.IMAGE_HOST_ALLOWLIST (Stadel's open-access CDN).
EXTRA_IMAGE_HOSTS = ("staedelmuseum.de",)
COMMONS_IMAGE_HOSTS = ("wikimedia.org",)

MUSEUM_ORDER = ("nga", "cleveland", "walters", "smk", "mia", "aic", "stadel")
MIN_ASPECT, MAX_ASPECT = 0.32, 3.2   # src/artwork_intelligence.py bounds
PERMANENT_HTTP = frozenset({404, 410})

# Topics whose pool coverage is thin (owner list, 2026-12-11). Matched on artist name or culture.
WEAK_TOPIC_PATTERNS: Mapping[str, tuple[str, ...]] = {
    "goya": ("artist_name LIKE '%Goya%'",),
    "japan_hokusai": ("artist_name LIKE '%Hokusai%'", "artist_name LIKE '%Hiroshige%'", "culture LIKE '%Japan%'"),
    "vermeer": ("artist_name LIKE '%Vermeer%'",),
    "gentileschi": ("artist_name LIKE '%Gentileschi%'",),
    "zurbaran": ("artist_name LIKE '%Zurbar%'",),
    "klimt_schiele": ("artist_name LIKE '%Klimt%'", "artist_name LIKE '%Schiele%'"),
    "wright_of_derby": ("artist_name LIKE '%Wright of Derby%'", "artist_name LIKE 'Joseph Wright%'"),
}
PHASES = ("weak_topics", "museums", "wikidata")


def ensure_promotion_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(PROMOTION_SCHEMA_SQL)


def host_of(url: str) -> str:
    return (urlparse(str(url or "")).hostname or "").lower().rstrip(".")


def _domain_match(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def allowed_hosts(phase: str) -> tuple[str, ...]:
    base = tuple(lc.IMAGE_HOST_ALLOWLIST) + EXTRA_IMAGE_HOSTS
    return base + COMMONS_IMAGE_HOSTS if phase == "wikidata" else base


# ----------------------------------------------------------------------------- selection

_BASE_WHERE = (
    "n.archive_tier = 'research_only' AND n.rights_state = 'verified_open_usable' "
    "AND n.image_license IN ('CC0-1.0', 'PDM-1.0') AND COALESCE(n.image_url, '') LIKE 'https://%' "
    "AND COALESCE(n.curator_score, 0) >= ? "
    "AND NOT EXISTS (SELECT 1 FROM library_promotion_log p WHERE p.canonical_id = n.canonical_id) "
    # Rows collected by collect() await library_collection.verify; that line owns them.
    "AND NOT EXISTS (SELECT 1 FROM collection_items c WHERE c.canonical_id = n.canonical_id AND c.verify_status IS NULL)"
)
_COLS = ("canonical_id, museum_code, image_url, image_width, image_height, image_license, rights_state, "
         "curator_score, classification, artistic_technique_json, title, artist_name, creation_date, dedup_key")


def select_candidates(conn: sqlite3.Connection, phase: str, limit: int, *,
                      min_score: float = lc.QUALITY_FLOOR) -> list[dict[str, Any]]:
    """Unchecked research_only rows of one phase, best score first, museums interleaved."""
    excluded = tuple(sorted(NEVER_SOURCES | LICENCE_REVIEW_SOURCES))
    marks = ",".join("?" * len(excluded))
    where = f"{_BASE_WHERE} AND n.museum_code NOT IN ({marks})"
    params: list[Any] = [min_score, *excluded]
    if phase == "weak_topics":
        clauses = " OR ".join(c.replace("artist_name", "n.artist_name").replace("culture", "n.culture")
                              for group in WEAK_TOPIC_PATTERNS.values() for c in group)
        where += f" AND n.museum_code != 'wikidata' AND ({clauses})"
    elif phase == "museums":
        where += f" AND n.museum_code IN ({','.join('?' * len(MUSEUM_ORDER))})"
        params += list(MUSEUM_ORDER)
    elif phase == "wikidata":
        where += " AND n.museum_code = 'wikidata'"
    else:
        raise ValueError(f"unknown phase {phase!r}")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""SELECT * FROM (
                    SELECT {', '.join('n.' + c.strip() for c in _COLS.split(','))},
                           ROW_NUMBER() OVER (PARTITION BY n.museum_code
                                              ORDER BY n.curator_score DESC, n.canonical_id) AS rn
                    FROM normalized_artworks n WHERE {where}
                ) ORDER BY rn, museum_code LIMIT ?""",
            (*params, limit),
        ).fetchall()
    finally:
        conn.row_factory = None
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------------- composition and quotas

def publish_composition(conn: sqlite3.Connection) -> lc.LibraryComposition:
    """Museum / art type composition of the publish_ready pool (the pool the quotas protect).

    QuotaTracker then gives an over-represented key at least 10% of a run (its existing floor),
    so painting-heavy pools still grow, slowly, while drawings and prints catch up.
    """
    ensure_promotion_schema(conn)
    comp = lc.LibraryComposition()
    for museum, classification, tech, promoted in conn.execute(
        "SELECT n.museum_code, n.classification, n.artistic_technique_json, p.canonical_id IS NOT NULL "
        "FROM normalized_artworks n LEFT JOIN library_promotion_log p "
        "ON p.canonical_id = n.canonical_id AND p.verdict = 'promoted' WHERE n.archive_tier = 'publish_ready'"
    ):
        atype = lc._row_art_type(classification, tech)
        museum = str(museum or "unknown")
        comp.library_total += 1
        comp.library_by_dim["museum"][museum] += 1
        comp.library_by_dim["art_type"][atype] += 1
        if promoted:  # "collected" = what this line has added, as collection_items is for collect()
            comp.collected_total += 1
            comp.collected_by_dim["museum"][museum] += 1
            comp.collected_by_dim["art_type"][atype] += 1
    return comp


def quota_tracker(conn: sqlite3.Connection, target: int) -> lc.QuotaTracker:
    config = lc.CollectConfig(target=max(1, target), max_source_share=0.35, max_type_share=0.40,
                              max_century_share=1.0, max_region_share=1.0)
    return lc.QuotaTracker(config, publish_composition(conn))


# ----------------------------------------------------------------------------- judging

@dataclass(frozen=True)
class Judgement:
    verdict: str                 # promoted | rejected | broken_image | retry | host_refused
    reasons: tuple[str, ...]
    width: int | None = None
    height: int | None = None


def wikidata_metadata_reasons(row: Mapping[str, Any]) -> list[str]:
    """Stricter metadata bar for the aggregator: real attribution and a datable creation date."""
    reasons = []
    if lc._is_placeholder(row.get("artist_name")) or lc._NUMERIC_NAME.match(str(row.get("artist_name") or "")):
        reasons.append("attribution_missing")
    if lc.first_year(str(row.get("creation_date") or "")) is None:
        reasons.append("date_missing")
    return reasons


def judge(row: Mapping[str, Any], probe: Mapping[str, Any], *, phase: str,
          duplicate_of: str | None = None) -> Judgement:
    """Pure decision for one probed row (no DB, no network)."""
    if not probe.get("ok"):
        status = probe.get("status")
        if status in (403, 429):
            return Judgement("host_refused", (f"http_{status}",))
        if probe.get("transient"):
            return Judgement("retry", (str(probe.get("reason")),))
        if status in PERMANENT_HTTP:
            return Judgement("broken_image", (str(probe.get("reason")),))
        return Judgement("rejected", (str(probe.get("reason")),))
    w = probe.get("width") or row.get("image_width")
    h = probe.get("height") or row.get("image_height")
    reasons: list[str] = []
    if not (w and h):
        reasons.append("resolution_unknown")
    else:
        if min(w, h) < lc.PUBLISH_MIN_SHORT_EDGE:
            reasons.append(f"below_{lc.PUBLISH_MIN_SHORT_EDGE}px")
        if not MIN_ASPECT <= w / h <= MAX_ASPECT:
            reasons.append("aspect_out_of_range")
    if row.get("image_license") not in lc.OPEN_LICENSES or row.get("rights_state") != "verified_open_usable":
        reasons.append("license_not_open")
    if str(row.get("museum_code") or "").lower() in NEVER_SOURCES | LICENCE_REVIEW_SOURCES:
        reasons.append("source_excluded")
    if float(row.get("curator_score") or 0) < lc.QUALITY_FLOOR:
        reasons.append("below_quality_floor")
    if duplicate_of:
        reasons.append(f"duplicate_of:{duplicate_of}")
    if phase == "wikidata":
        reasons += wikidata_metadata_reasons(row)
    return Judgement("rejected" if reasons else "promoted", tuple(reasons), w, h)


# ----------------------------------------------------------------------------- run

def _publish_dedup_index(conn: sqlite3.Connection) -> dict[str, str]:
    return {dk: cid for dk, cid in conn.execute(
        "SELECT dedup_key, canonical_id FROM normalized_artworks "
        "WHERE archive_tier = 'publish_ready' AND COALESCE(dedup_key, '') != ''")}


def _log(conn: sqlite3.Connection, cid: str, phase: str, j: Judgement) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO library_promotion_log "
        "(canonical_id, phase, verdict, reasons_json, measured_width, measured_height, checked_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (cid, phase, j.verdict, json.dumps(list(j.reasons)), j.width, j.height, lc.utc_now()),
    )


def _apply(conn: sqlite3.Connection, row: Mapping[str, Any], phase: str, j: Judgement) -> None:
    cid = row["canonical_id"]
    with conn:
        if j.verdict == "broken_image":
            conn.execute("UPDATE normalized_artworks SET archive_tier='broken_image', image_verified_status='failed' "
                         "WHERE canonical_id=? AND archive_tier='research_only'", (cid,))
        elif j.verdict == "promoted":
            # Measured size wins over the source's claim (the publish gate trusts measurement).
            conn.execute(
                "UPDATE normalized_artworks SET image_width=?, image_height=?, aspect_ratio=?, "
                "image_verified_status='verified_ok', archive_tier='publish_ready' "
                "WHERE canonical_id=? AND archive_tier='research_only'",
                (j.width, j.height, round(j.width / j.height, 3), cid),
            )
        # Rejected rows are left as they are; the measurement lives only in the log. Writing it back would
        # (a) let build_artwork_library promote any official 'verified_ok' row on rebuild and (b) make
        # its <600 px prune delete the row.
        _log(conn, cid, phase, j)


def promote(
    conn: sqlite3.Connection,
    *,
    phases: Iterable[str] = ("weak_topics", "museums"),
    limit: int = 400,
    min_score: float = lc.QUALITY_FLOOR,
    probe: Callable[[str], dict[str, Any]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    should_stop: Callable[[], bool] = lambda: False,
    max_runtime_s: float | None = None,
) -> dict[str, Any]:
    """Check up to ``limit`` rows across ``phases`` in order; returns counts and reject reasons."""
    ensure_promotion_schema(conn)
    run_id = lc.start_run(conn, "promote", {"phases": list(phases), "limit": limit})
    t0 = time.perf_counter()
    session = requests.Session()
    stats: Counter = Counter()
    reasons: Counter = Counter()
    promoted_by: Counter = Counter()
    tracker = quota_tracker(conn, limit)
    dedup = _publish_dedup_index(conn)
    last_hit: dict[str, float] = {}
    refused: set[str] = set()
    remaining = limit
    status = "completed"
    for phase in phases:
        hosts = allowed_hosts(phase)
        if probe is not None:
            do_probe = probe
        else:
            def do_probe(url: str, _hosts: tuple[str, ...] = hosts) -> dict[str, Any]:
                saved = lc.IMAGE_HOST_ALLOWLIST
                lc.IMAGE_HOST_ALLOWLIST = _hosts
                try:
                    return lc.probe_image(url, session=session)
                finally:
                    lc.IMAGE_HOST_ALLOWLIST = saved
        # Over-select: quota-blocked rows are skipped without a request and do not use the budget.
        rows = select_candidates(conn, phase, remaining * 4, min_score=min_score)
        stats[f"{phase}:selected"] += len(rows)
        for row in rows:
            if remaining <= 0:
                break
            if should_stop() or (max_runtime_s and time.perf_counter() - t0 > max_runtime_s):
                status = "stopped"
                break
            url, cid = row["image_url"], row["canonical_id"]
            host = host_of(url)
            if not _domain_match(host, hosts):
                stats["skipped_host_not_allowlisted"] += 1
                continue
            if host in refused:
                stats["skipped_refused_host"] += 1
                continue
            museum = str(row["museum_code"] or "unknown")
            atype = lc._row_art_type(row["classification"], row["artistic_technique_json"])
            blocked = tracker.check(museum=museum, art_type=atype, century_b="unknown", region="unknown")
            if blocked:
                stats[f"quota_deferred:{blocked}"] += 1
                continue
            gap = lc.VERIFY_HOST_INTERVAL.get(host, lc.DEFAULT_HOST_INTERVAL) - (time.monotonic() - last_hit.get(host, 0.0))
            if gap > 0:
                sleep(gap)
            last_hit[host] = time.monotonic()
            result = do_probe(url)
            stats["image_requests"] += 1
            dup = dedup.get(row.get("dedup_key") or "")
            j = judge(row, result, phase=phase, duplicate_of=dup if dup and dup != cid else None)
            if j.verdict == "host_refused":
                refused.add(host)
                lc.record_failure(conn, f"promote:{museum}", cid, "promote", j.reasons[0])
                stats[f"host_refused:{host}"] += 1
                continue
            if j.verdict == "retry":
                lc.record_failure(conn, f"promote:{museum}", cid, "promote", j.reasons[0])
                stats["transient_failures"] += 1
                continue
            _apply(conn, row, phase, j)
            remaining -= 1
            stats["checked"] += 1
            stats[f"{phase}:{j.verdict}"] += 1
            if j.verdict == "promoted":
                tracker.record(museum=museum, art_type=atype, century_b="unknown", region="unknown")
                promoted_by[museum] += 1
                if row.get("dedup_key"):
                    dedup[row["dedup_key"]] = cid
            for r in j.reasons:
                reasons[r.split(":", 1)[0]] += 1
        if status == "stopped" or remaining <= 0:
            break
    out = {
        "run_id": run_id, "status": status, "checked": stats.get("checked", 0),
        "promoted": sum(promoted_by.values()), "promoted_by_museum": dict(promoted_by),
        "reject_reasons": dict(reasons.most_common()), "stats": dict(stats),
        "publish_ready_total": conn.execute(
            "SELECT COUNT(*) FROM normalized_artworks WHERE archive_tier='publish_ready'").fetchone()[0],
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    lc.finish_run(conn, run_id, status, out)
    return out


# ----------------------------------------------------------------------------- low_quality_excluded re-measure

_SCORE_COLS = ("title, artist_name, creation_date, artistic_technique_json, subjects_json, museum_record_url, "
               "classification")


def _score(row: Mapping[str, Any], width: int | None, height: int | None) -> float:
    from scripts.build_artwork_library import _compute_curator_score

    return _compute_curator_score(
        title=row.get("title") or "", artist_name=row.get("artist_name") or "",
        creation_date=row.get("creation_date") or "", artistic_technique_json=row.get("artistic_technique_json") or "",
        subjects_json=row.get("subjects_json") or "", image_width=width, image_height=height,
        museum_record_url=row.get("museum_record_url") or "", museum_code=row.get("museum_code") or "",
        classification=row.get("classification") or "",
    )


IDEAL_EDGE = 4000  # square 4000 px: the best size/ratio bonus the score gives


def resolution_only_excluded(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    """low_quality_excluded rows that fail the quality floor only because of their image size.

    A row qualifies when the existing curator score, recomputed with an ideal image, reaches the floor:
    title, attribution, date, medium and subjects already pass and only the stored (or missing) size
    holds it back. Licence and source rules are the same as ``promote``.
    """
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            f"""SELECT {', '.join('n.' + c.strip() for c in _COLS.split(','))}, n.subjects_json, n.museum_record_url
                FROM normalized_artworks n
                WHERE n.archive_tier = 'low_quality_excluded'
                  AND n.rights_state = 'verified_open_usable' AND n.image_license IN ('CC0-1.0', 'PDM-1.0')
                  AND n.museum_code NOT IN ('vam', 'mauritshuis', 'wellcome', 'wikidata', 'jpsearch')
                  AND COALESCE(n.image_url, '') LIKE 'https://%'
                  AND NOT EXISTS (SELECT 1 FROM library_promotion_log p WHERE p.canonical_id = n.canonical_id)
                ORDER BY n.curator_score DESC, n.canonical_id"""
        )]
    finally:
        conn.row_factory = None
    out = [r for r in rows if _score(r, IDEAL_EDGE, IDEAL_EDGE) >= lc.QUALITY_FLOOR]
    return out[:limit]


def remeasure_excluded(conn: sqlite3.Connection, *, limit: int = 200,
                       probe: Callable[[str], dict[str, Any]] | None = None,
                       sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Re-probe size-only exclusions; a row whose measured size lifts the existing score to the floor
    and reaches 1080 px returns to research_only (and then meets every other rule in ``promote``).
    """
    ensure_promotion_schema(conn)
    session = requests.Session()
    hosts = allowed_hosts("museums")

    def default_probe(url: str) -> dict[str, Any]:
        saved = lc.IMAGE_HOST_ALLOWLIST
        lc.IMAGE_HOST_ALLOWLIST = hosts
        try:
            return lc.probe_image(url, session=session)
        finally:
            lc.IMAGE_HOST_ALLOWLIST = saved

    do_probe = probe or default_probe
    stats: Counter = Counter()
    last_hit: dict[str, float] = {}
    refused: set[str] = set()
    for row in resolution_only_excluded(conn, limit):
        host = host_of(row["image_url"])
        if not _domain_match(host, hosts) or host in refused:
            stats["skipped_host"] += 1
            continue
        gap = lc.VERIFY_HOST_INTERVAL.get(host, lc.DEFAULT_HOST_INTERVAL) - (time.monotonic() - last_hit.get(host, 0.0))
        if gap > 0:
            sleep(gap)
        last_hit[host] = time.monotonic()
        result = do_probe(row["image_url"])
        stats["image_requests"] += 1
        if not result.get("ok"):
            if result.get("status") in (403, 429):
                refused.add(host)
            stats[f"probe_failed:{result.get('reason')}"] += 1
            continue
        w, h = result.get("width"), result.get("height")
        score = _score(row, w, h) if w and h else 0.0
        recovered = bool(w and h and min(w, h) >= lc.PUBLISH_MIN_SHORT_EDGE and score >= lc.QUALITY_FLOOR)
        with conn:
            if recovered:
                conn.execute("UPDATE normalized_artworks SET image_width=?, image_height=?, aspect_ratio=?, "
                             "curator_score=?, archive_tier='research_only' "
                             "WHERE canonical_id=? AND archive_tier='low_quality_excluded'",
                             (w, h, round(w / h, 3), score, row["canonical_id"]))
            else:
                reason = f"below_{lc.PUBLISH_MIN_SHORT_EDGE}px" if not (w and h and min(w, h) >= lc.PUBLISH_MIN_SHORT_EDGE) \
                    else "below_quality_floor"
                _log(conn, row["canonical_id"], "remeasure", Judgement("rejected", (reason,), w, h))
        stats["recovered" if recovered else "still_excluded"] += 1
    return dict(stats)


def library_status(conn: sqlite3.Connection) -> dict[str, int]:
    """Library totals for the report: publish_ready, rows still to check, rows checked so far.

    ``remaining`` is research_only rows with no promotion verdict yet; rejected rows stay
    research_only but carry a verdict, so they are not counted again.
    """
    has_log = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_promotion_log'").fetchone())
    total = conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE archive_tier='publish_ready'").fetchone()[0]
    research = conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE archive_tier='research_only'").fetchone()[0]
    checked = 0
    remaining = research
    if has_log:  # read-only safe: the table may not exist yet
        checked = conn.execute("SELECT COUNT(*) FROM library_promotion_log").fetchone()[0]
        remaining = conn.execute(
            "SELECT COUNT(*) FROM normalized_artworks n WHERE n.archive_tier='research_only' AND NOT EXISTS "
            "(SELECT 1 FROM library_promotion_log l WHERE l.canonical_id = n.canonical_id)").fetchone()[0]
    return {"publish_ready": int(total), "research_only": int(research), "remaining": int(remaining),
            "checked_total": int(checked)}


def daily_library_line(conn: sqlite3.Connection, day_prefix: str) -> str:
    """Report line: publish_ready total, rows promoted on ``day_prefix`` (YYYY-MM-DD, UTC), rows left."""
    status = library_status(conn)
    today = 0
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_promotion_log'").fetchone():  # read-only safe
        today = conn.execute("SELECT COUNT(*) FROM library_promotion_log WHERE verdict='promoted' AND checked_at LIKE ?",
                             (f"{day_prefix}%",)).fetchone()[0]
    return f"Library: {status['publish_ready']} publish_ready, {today} added today, {status['remaining']} left to check"
