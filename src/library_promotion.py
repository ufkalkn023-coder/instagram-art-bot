"""Promote research_only library rows to publish_ready with the existing publish rules.

Most research_only rows came from ``build_artwork_library`` and never entered ``collection_items``,
so ``library_collection.verify`` never sees them. This line probes their images with the same
``probe_image`` (https only, allowlisted public hosts, ranged read, measured pixel size) and applies
the publish rules that already exist elsewhere; it adds no new acceptance rule:

- licence: ``OPEN_LICENSES`` (CC0-1.0 / PDM-1.0) and ``rights_state='verified_open_usable'``;
  V&A and Mauritshuis never; sources whose licence is still under review are skipped. Wikidata rows
  also need the Commons file itself to state CC0 or public domain (``src/commons_licence.py``).
- measured short edge >= ``MIN_CAROUSEL_HIGH_RES_SHORT_EDGE`` (1080 px).
- aspect ratio within ``artwork_intelligence`` bounds (0.32 .. 3.2).
- curator score >= ``QUALITY_FLOOR``.
- no publish_ready row with the same non-empty ``dedup_key``.
- the stored maker says what the museum says ("After Raphael"), and it is no forgery or reproduction
  (``src/museum_attribution.py``, the same check as ``verify``; such a row is held, not rejected).

Museum and art type shares are not checked here (owner decision 2026-12-11): every work that
passes the quality rules enters the library, and the 35% museum / 40% type limits bound what
is published instead (``src/publish_diversity.py``, used by the autopilot).

Every checked row gets one line in ``library_promotion_log`` with its verdict and reasons, so a
rejected row is not probed again. Transient failures are not logged: they are
retried in a later run. Dead images (404/410) also move to ``archive_tier='broken_image'`` like
``verify`` does.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse
from dataclasses import dataclass
from typing import Any, Callable, Collection, Iterable, Mapping, Sequence

import requests

from src import commons_licence as cl
from src import library_collection as lc
from src.museum_attribution import attribution_gaps
from src.rights_policy import is_non_commercial_artwork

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
# Japan Search provider image servers (owner decision 2026-12-11), used only for jpsearch rows whose
# item record states PDM / public domain / CC0 (src/jpsearch_licence.py, verdict 'open').
# Hosts measured on the 1,442 rows re-read on 2026-12-11 (all stated "pdm").
JPSEARCH_IMAGE_HOSTS: tuple[str, ...] = (
    "dl.ndl.go.jp",                        # National Diet Library (IIIF)
    "museumcollection.tokyo",              # Tokyo Museum Collection (Edo-Tokyo Museum)
    "ibmuseum.mapps.ne.jp",                # Aichi Prefectural Museum of Art
    "shimuchi.lib.u-ryukyu.ac.jp",         # University of the Ryukyus
    "catalog.lib.kyushu-u.ac.jp",          # Kyushu University Library
    "d-archive.u-gakugei.ac.jp",           # Tokyo Gakugei University
    "digital-archives.pref.fukui.lg.jp",   # Fukui Prefecture
    "archive.library.metro.tokyo.lg.jp",   # Tokyo Metropolitan Library
    "nier.go.jp",                          # National Institute for Educational Policy Research
)

MUSEUM_ORDER = ("nga", "cleveland", "walters", "smk", "mia", "aic", "stadel", "jpsearch")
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
    from src.jpsearch_licence import SCHEMA_SQL as JPSEARCH_SCHEMA_SQL

    conn.executescript(PROMOTION_SCHEMA_SQL + JPSEARCH_SCHEMA_SQL)


def host_of(url: str) -> str:
    return (urlparse(str(url or "")).hostname or "").lower().rstrip(".")


def _domain_match(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def allowed_hosts(phase: str, museum: str = "") -> tuple[str, ...]:
    base = tuple(lc.IMAGE_HOST_ALLOWLIST) + EXTRA_IMAGE_HOSTS
    if phase == "wikidata":
        return base + COMMONS_IMAGE_HOSTS
    return base + JPSEARCH_IMAGE_HOSTS if museum == "jpsearch" else base


def _probe_with_hosts(url: str, hosts: tuple[str, ...], session: requests.Session | None,
                      timeout: float | tuple[float, float] = 20) -> dict[str, Any]:
    # Passed per call, never through the module global: host workers probe at the same time.
    return lc.probe_image(url, session=session, timeout=timeout, hosts=hosts)


# ----------------------------------------------------------------------------- selection

_BASE_WHERE = (
    "n.archive_tier = 'research_only' AND n.rights_state = 'verified_open_usable' "
    "AND n.image_license IN ('CC0-1.0', 'PDM-1.0') AND COALESCE(n.image_url, '') LIKE 'https://%' "
    "AND COALESCE(n.curator_score, 0) >= ? "
    "AND NOT EXISTS (SELECT 1 FROM library_promotion_log p WHERE p.canonical_id = n.canonical_id) "
    # Japan Search rows only with a licence the item record states (src/jpsearch_licence.py).
    "AND (n.museum_code != 'jpsearch' OR EXISTS (SELECT 1 FROM jpsearch_licence_check j "
    "WHERE j.canonical_id = n.canonical_id AND j.verdict = 'open')) "
    # Rows collected by collect() await library_collection.verify; that line owns them, except the collected
    # Wikidata paintings it hands to the wikidata phase (lc.PROMOTION_OWNED_ITEMS_SQL). A work it marked
    # needs_verification waits for a person (docs/LIBRARY_COLLECTION.md, "Quality classes").
    "AND NOT EXISTS (SELECT 1 FROM collection_items c WHERE c.canonical_id = n.canonical_id "
    "AND (c.verify_status = 'needs_verification' "
    f"OR (c.verify_status IS NULL AND NOT ({lc.PROMOTION_OWNED_ITEMS_SQL}))))"
)
_COLS = ("canonical_id, museum_code, museum_name, image_url, image_width, image_height, image_license, rights_state, "
         "curator_score, classification, artistic_technique_json, title, artist_name, creation_date, dedup_key")


def select_candidates(conn: sqlite3.Connection, phase: str, limit: int, *, min_score: float = lc.QUALITY_FLOOR,
                      exclude_sources: Collection[str] = ()) -> list[dict[str, Any]]:
    """Unchecked research_only rows of one phase, best score first, museums interleaved; works that answered
    403 before come after all others."""
    ensure_promotion_schema(conn)
    excluded = tuple(sorted(NEVER_SOURCES | LICENCE_REVIEW_SOURCES | set(exclude_sources)))
    marks = ",".join("?" * len(excluded))
    where = f"{_BASE_WHERE} AND n.museum_code NOT IN ({marks})"
    params: list[Any] = [min_score, *excluded]
    if phase == "weak_topics":
        clauses = " OR ".join(c.replace("artist_name", "n.artist_name").replace("culture", "n.culture")
                              for group in WEAK_TOPIC_PATTERNS.values() for c in group)
        where += f" AND n.museum_code != 'wikidata' AND ({clauses})"
        # The museums phase reads its own refused works, last of all. Asked here, ahead of that phase, ten of
        # them would drop their host every night before its never-tried works had a turn.
        where += f" AND (f.last_403 IS NULL OR n.museum_code NOT IN ({','.join('?' * len(MUSEUM_ORDER))}))"
        params += list(MUSEUM_ORDER)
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
                    SELECT {', '.join('n.' + c.strip() for c in _COLS.split(','))}, f.last_403,
                           ROW_NUMBER() OVER (PARTITION BY n.museum_code, f.last_403 IS NOT NULL
                                              ORDER BY f.last_403, n.curator_score DESC, n.canonical_id) AS rn
                    FROM normalized_artworks n
                    LEFT JOIN {lc.LAST_403_SQL} f ON f.item_ref = n.canonical_id WHERE {where}
                ) ORDER BY last_403 IS NOT NULL, rn, museum_code LIMIT ?""",
            (*params, limit),
        ).fetchall()
    finally:
        conn.row_factory = None
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------------- judging

@dataclass(frozen=True)
class Judgement:
    verdict: str                 # promoted | rejected | broken_image | retry | host_refused (403 or 429)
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
          duplicate_of: str | None = None, licence: cl.FileLicence | None = None) -> Judgement:
    """Pure decision for one probed row (no DB, no network).

    ``licence``: the Commons file licence of a wikidata-phase row. That phase fails closed: a row without a
    checked CC0 / public-domain file licence is rejected (the painter's death year is not a licence).
    """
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
    # By institution as well as code: Wikidata lists Mauritshuis works under its own code.
    if str(row.get("museum_code") or "").lower() in NEVER_SOURCES | LICENCE_REVIEW_SOURCES or is_non_commercial_artwork(row):
        reasons.append("source_excluded")
    if float(row.get("curator_score") or 0) < lc.QUALITY_FLOOR:
        reasons.append("below_quality_floor")
    if duplicate_of:
        reasons.append(f"duplicate_of:{duplicate_of}")
    if phase == "wikidata":
        if licence is None or not licence.publishable:
            reasons.append(f"commons_licence:{licence.licence if licence else 'unchecked'}")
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


def _apply(conn: sqlite3.Connection, row: Mapping[str, Any], phase: str, j: Judgement,
           image_url: str | None = None) -> None:
    """``image_url``: the URL the measured size belongs to, stored with a promotion (wider landscape request)."""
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
            if image_url:
                conn.execute("UPDATE normalized_artworks SET image_url=? WHERE canonical_id=?", (image_url, cid))
        # Rejected rows are left as they are; the measurement lives only in the log. Writing it back would
        # (a) let build_artwork_library promote any official 'verified_ok' row on rebuild and (b) make
        # its <600 px prune delete the row.
        _log(conn, cid, phase, j)
        if j.verdict in ("promoted", "rejected", "broken_image"):
            # A collected row judged here is done for the verify line too.
            status = {"promoted": "publish_ready", "rejected": "research_only"}.get(j.verdict, j.verdict)
            short = min(j.width, j.height) if j.width and j.height else None
            conn.execute("UPDATE collection_items SET verify_status=?, verify_reasons_json=?, verified_at=?, "
                         "verified_short_edge=? WHERE canonical_id=? AND verify_status IS NULL",
                         (status, json.dumps(list(j.reasons)), lc.utc_now(), short, cid))


# ----------------------------------------------------------------------------- Wikidata: Commons API sizes
# Commons answers 429 when many ?width= thumbnails are rendered one by one. Its API returns the size, MIME
# type and licence fields (extmetadata) of 50 files per request without touching the images, so the
# wikidata phase reads those. The file's own licence decides (src/commons_licence.py).

COMMONS_API = cl.COMMONS_API
COMMONS_BATCH = cl.BATCH
commons_title = cl.commons_title


def commons_result(width: int | None, height: int | None, mime: str | None,
                   info: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """A probe-shaped result for one Commons file (``None`` sizes: the file does not exist).

    ``info``: the file's ``imageinfo`` entry, kept so the licence can be judged with the row's museum.
    """
    if not (width and height):
        return {"ok": False, "reason": "commons_file_missing", "status": 404, "transient": False, "bytes": 0}
    if not str(mime or "").startswith("image/") or "svg" in str(mime):
        return {"ok": False, "reason": f"not_a_raster_image:{mime}", "status": None, "transient": False, "bytes": 0}
    return {"ok": True, "reason": "ok", "width": int(width), "height": int(height), "bytes": 0,
            "commons_info": dict(info) if info is not None else None}


def commons_image_sizes(titles: Sequence[str], *, session: Any, sleep: Callable[[float], None] = time.sleep,
                        batch: int = COMMONS_BATCH) -> dict[str, dict[str, Any]]:
    """title -> probe-shaped result from the Commons API, ``batch`` titles per request.

    A refusal (403/429) or a server error stops the run: every title not yet answered gets a transient
    result with that status, so its row stays unlogged and a later run checks it.
    """
    out: dict[str, dict[str, Any]] = {}
    titles = list(dict.fromkeys(titles))
    for start in range(0, len(titles), batch):
        chunk = titles[start:start + batch]
        try:
            resp = session.get(COMMONS_API, params=cl.imageinfo_params(chunk, size=True),
                               headers={"User-Agent": cl.USER_AGENT}, timeout=(5, 60))
        except requests.RequestException as error:
            for t in titles[start:]:
                out[t] = {"ok": False, "reason": f"net_{type(error).__name__}", "transient": True, "bytes": 0}
            break
        if resp.status_code in (403, 429) or resp.status_code >= 500:
            status = resp.status_code if resp.status_code in (403, 429) else None
            for t in titles[start:]:
                out[t] = {"ok": False, "reason": f"http_{resp.status_code}", "status": status,
                          "transient": True, "bytes": 0}
            break
        data = resp.json() or {}
        if data.get("error"):  # maxlag and other API errors: retry later
            for t in titles[start:]:
                out[t] = {"ok": False, "reason": f"api_{data['error'].get('code', 'error')}", "transient": True,
                          "bytes": 0}
            break
        for t, info in cl.parse_imageinfo(data, chunk).items():
            info = info or {}
            out[t] = commons_result(info.get("width"), info.get("height"), info.get("mime"), info)
        if start + batch < len(titles):
            sleep(1.0)
    return out


def _requested_size(url: str, width: int, height: int) -> tuple[int, int]:
    """Size of the image the URL serves: ``?width=N`` scales a wider original down to N pixels wide."""
    try:
        want = int((parse_qs(urlparse(url).query).get("width") or ["0"])[0])
    except ValueError:
        want = 0
    if want and width > want:
        return want, round(height * want / width)
    return width, height



LANDSCAPE_WIDTH = 2560  # a Commons standard thumbnail width (owner decision 2026-12-14)


def _with_width(url: str, width: int) -> str:
    parsed = urlparse(url)
    query = "&".join(p for p in parsed.query.split("&") if p and not p.startswith("width="))
    return parsed._replace(query=f"{query}&width={width}" if query else f"width={width}").geturl()


def requeue_landscape_commons_rejects(conn: sqlite3.Connection) -> int:
    """Forget wikidata-phase rejects that failed only on size while landscape at the requested width, so the
    next wikidata run checks them again with the wider landscape request. Returns how many were forgotten."""
    with conn:
        cur = conn.execute(
            "DELETE FROM library_promotion_log WHERE phase='wikidata' AND verdict='rejected' "
            "AND reasons_json='[\"below_1080px\"]' AND measured_width > measured_height")
    return cur.rowcount

class _Budget:
    """Rows a run may still check, shared with the host workers (a probe takes one, a retry gives it back)."""

    def __init__(self, n: int) -> None:
        self._n = n
        self._closed = False
        self._cv = threading.Condition()

    def take(self, halt: Callable[[], bool]) -> bool:
        with self._cv:
            while self._n <= 0 and not self._closed and not halt():
                self._cv.wait(0.05)
            if self._n <= 0 or self._closed or halt():
                return False
            self._n -= 1
            return True

    def give(self) -> None:
        with self._cv:
            self._n += 1
            self._cv.notify()

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()


def _host_worker(host: str, rows: list[dict[str, Any]], *, phase: str,
                 probe: Callable[[str], dict[str, Any]] | None, probe_timeout: float | tuple[float, float],
                 sleep: Callable[[float], None], max_host_failures: int, budget: _Budget,
                 halt: Callable[[], bool], events: queue.Queue, interval: float | None = None) -> None:
    """Probe one host's rows in order, one request at a time; results go to the writer thread."""
    session = requests.Session() if probe is None else None
    if interval is None:
        interval = lc.VERIFY_HOST_INTERVAL.get(host, lc.DEFAULT_HOST_INTERVAL)
    last: float | None = None
    streak = 0
    refusals = lc.HostRefusals()
    try:
        for i, row in enumerate(rows):
            if halt() or not budget.take(halt):
                break
            if last is not None and (gap := interval - (time.monotonic() - last)) > 0:
                sleep(gap)
            last = time.monotonic()
            url = row["image_url"]
            t = time.perf_counter()
            try:
                if probe is not None:
                    result = probe(url)
                else:
                    result = _probe_with_hosts(url, allowed_hosts(phase, str(row["museum_code"] or "unknown")),
                                               session, probe_timeout)
            except Exception as error:  # a probe bug must not hang the run
                result = {"ok": False, "reason": f"error_{type(error).__name__}", "transient": True, "bytes": 0}
            host_refused = refusals.refused(host, result)
            events.put({"kind": "result", "host": host, "row": row, "result": result, "host_refused": host_refused,
                        "ms": int((time.perf_counter() - t) * 1000)})
            left = len(rows) - i - 1
            if host_refused:
                if left:
                    events.put({"kind": "skip", "host": host, "reason": "refused", "count": left})
                break
            if not result.get("ok") and result.get("transient"):
                streak += 1
                if streak >= max_host_failures:
                    events.put({"kind": "skip", "host": host, "reason": "paused", "count": left})
                    break
            else:
                streak = 0
    finally:
        if session is not None:
            session.close()
        events.put({"kind": "done", "host": host})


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
    probe_timeout: float | tuple[float, float] = (5.0, 10.0),
    max_host_failures: int = lc.MAX_HOST_FAILURES,
    concurrency: int = 4,
    commons_lookup: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
    exclude_sources: Collection[str] = (),
) -> dict[str, Any]:
    """Check up to ``limit`` rows across ``phases``; returns counts and reject reasons.

    Rows are grouped by image host. Up to ``concurrency`` hosts are probed at once, each host
    one request at a time with its own politeness gap; only this thread touches SQLite.

    A host with ``max_host_failures`` transient failures in a row is skipped for the rest of the
    run (its rows stay unlogged, so a later run checks them); one success resets its count.
    """
    ensure_promotion_schema(conn)
    run_id = lc.start_run(conn, "promote", {"phases": list(phases), "limit": limit,
                                            "exclude_sources": sorted(exclude_sources)})
    t0 = time.perf_counter()
    stats: Counter = Counter()
    reasons: Counter = Counter()
    promoted_by: Counter = Counter()
    dedup = _publish_dedup_index(conn)
    refused: set[str] = set()
    paused: set[str] = set()
    remaining = limit
    status = "completed"
    stop = threading.Event()

    def halt() -> bool:
        if not stop.is_set() and (should_stop() or (max_runtime_s and time.perf_counter() - t0 > max_runtime_s)):
            stop.set()
        return stop.is_set()

    for phase in phases:
        # Over-select: rows on a refused or non-allowlisted host are skipped without using the budget.
        # Over-select 4x to cover rows on refused hosts; the Commons batch path skips none, so it takes 1x.
        over = 1 if phase == "wikidata" and probe is None else 4
        rows = select_candidates(conn, phase, remaining * over, min_score=min_score, exclude_sources=exclude_sources)
        stats[f"{phase}:selected"] += len(rows)
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            host = host_of(row["image_url"])
            # Held without a verdict, so a corrected name or a fetched record lets it through on a later night.
            if gaps := attribution_gaps(row, lc.museum_record(conn, row["canonical_id"], str(row["museum_code"] or ""))):
                stats[f"held:{gaps[0].split(':', 1)[0]}"] += 1
            elif not _domain_match(host, allowed_hosts(phase, str(row["museum_code"] or "unknown"))):
                stats["skipped_host_not_allowlisted"] += 1
            elif host in refused:
                stats["skipped_refused_host"] += 1
            elif host in paused:
                stats["skipped_paused_host"] += 1
            else:
                groups.setdefault(host, []).append(row)
        phase_probe, phase_interval = probe, None
        if phase == "wikidata" and probe is None and groups:
            want = [t for t in (commons_title(r["image_url"]) for g in groups.values() for r in g) if t]
            stats["commons_api_titles"] += len(set(want))
            sizes = (commons_lookup or (lambda ts: commons_image_sizes(ts, session=requests.Session(), sleep=sleep)))(want)

            def phase_probe(url: str, _sizes: dict[str, dict[str, Any]] = sizes) -> dict[str, Any]:
                res = dict(_sizes.get(commons_title(url) or "") or commons_result(None, None, None))
                if res.get("ok"):
                    w0, h0 = res["width"], res["height"]
                    res["width"], res["height"] = _requested_size(url, w0, h0)
                    if w0 > h0 and res["height"] < lc.PUBLISH_MIN_SHORT_EDGE:
                        wide = _with_width(url, LANDSCAPE_WIDTH)
                        ww, wh = _requested_size(wide, w0, h0)
                        if wh >= lc.PUBLISH_MIN_SHORT_EDGE:
                            res["width"], res["height"], res["image_url"] = ww, wh, wide
                return res

            phase_interval = 0.0  # a dictionary lookup, not a request
        budget = _Budget(remaining)
        events: queue.Queue = queue.Queue()
        with ThreadPoolExecutor(max_workers=max(1, int(concurrency))) as pool:
            for host, host_rows in groups.items():
                pool.submit(_host_worker, host, host_rows, phase=phase, probe=phase_probe, probe_timeout=probe_timeout,
                            sleep=sleep, max_host_failures=max_host_failures, budget=budget, halt=halt, events=events,
                            interval=phase_interval)
            open_hosts = len(groups)
            while open_hosts:
                halt()
                try:
                    ev = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                kind, host = ev["kind"], ev["host"]
                if kind == "done":
                    open_hosts -= 1
                    continue
                if kind == "skip":
                    if ev["reason"] == "paused":
                        paused.add(host)
                        stats[f"host_paused:{host}"] += 1
                    stats[f"skipped_{ev['reason']}_host"] += ev["count"]
                    continue
                row, result = ev["row"], ev["result"]
                cid, museum = row["canonical_id"], str(row["museum_code"] or "unknown")
                stats["image_requests"] += 1
                stats[f"host:{host}:requests"] += 1
                stats[f"host:{host}:ms"] += ev["ms"]
                if not result.get("ok") and result.get("transient"):
                    stats[f"host:{host}:transient"] += 1
                    stats[f"transient:{result.get('reason')}"] += 1
                dup = dedup.get(row.get("dedup_key") or "")
                licence = None
                if phase == "wikidata" and result.get("ok") and result.get("commons_info") is not None:
                    licence = cl.file_licence(result["commons_info"], museum_name=str(row.get("museum_name") or ""))
                    stats[f"commons_licence:{licence.verdict}"] += 1
                j = judge(row, result, phase=phase, duplicate_of=dup if dup and dup != cid else None,
                          licence=licence)
                if j.verdict in ("host_refused", "retry"):
                    budget.give()
                    lc.record_failure(conn, f"promote:{museum}", cid, "promote", j.reasons[0])
                    if ev["host_refused"]:
                        refused.add(host)
                        stats[f"host_refused:{host}"] += 1
                    elif j.verdict == "host_refused":
                        stats[f"forbidden_works:{host}"] += 1
                    else:
                        stats["transient_failures"] += 1
                    continue
                _apply(conn, row, phase, j, image_url=result.get("image_url"))
                if licence is not None:
                    with conn:
                        cl.apply_to_row(conn, cid, commons_title(row["image_url"]) or "", licence)
                remaining -= 1
                if remaining <= 0:
                    budget.close()  # workers still holding rows stop instead of waiting for a token
                stats["checked"] += 1
                stats[f"{phase}:{j.verdict}"] += 1
                if j.verdict == "promoted":
                    promoted_by[museum] += 1
                    if row.get("dedup_key"):
                        dedup[row["dedup_key"]] = cid
                for r in j.reasons:
                    reasons[r.split(":", 1)[0]] += 1
            budget.close()
        if stop.is_set():
            status = "stopped"
            break
        if remaining <= 0:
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
    ensure_promotion_schema(conn)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            f"""SELECT {', '.join('n.' + c.strip() for c in _COLS.split(','))}, n.subjects_json, n.museum_record_url
                FROM normalized_artworks n LEFT JOIN {lc.LAST_403_SQL} f ON f.item_ref = n.canonical_id
                WHERE n.archive_tier = 'low_quality_excluded'
                  AND n.rights_state = 'verified_open_usable' AND n.image_license IN ('CC0-1.0', 'PDM-1.0')
                  AND n.museum_code NOT IN ('vam', 'mauritshuis', 'wellcome', 'wikidata')
                  AND (n.museum_code != 'jpsearch' OR EXISTS (SELECT 1 FROM jpsearch_licence_check j
                       WHERE j.canonical_id = n.canonical_id AND j.verdict = 'open'))
                  AND COALESCE(n.image_url, '') LIKE 'https://%'
                  AND NOT EXISTS (SELECT 1 FROM library_promotion_log p WHERE p.canonical_id = n.canonical_id)
                ORDER BY f.last_403 IS NOT NULL, f.last_403, n.curator_score DESC, n.canonical_id"""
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
    stats: Counter = Counter()
    last_hit: dict[str, float] = {}
    refused: set[str] = set()
    refusals = lc.HostRefusals()
    for row in resolution_only_excluded(conn, limit):
        hosts = allowed_hosts("museums", str(row.get("museum_code") or ""))
        host = host_of(row["image_url"])
        if not _domain_match(host, hosts) or host in refused:
            stats["skipped_host"] += 1
            continue
        gap = lc.VERIFY_HOST_INTERVAL.get(host, lc.DEFAULT_HOST_INTERVAL) - (time.monotonic() - last_hit.get(host, 0.0))
        if gap > 0:
            sleep(gap)
        last_hit[host] = time.monotonic()
        result = probe(row["image_url"]) if probe is not None else _probe_with_hosts(row["image_url"], hosts, session)
        stats["image_requests"] += 1
        host_refused = refusals.refused(host, result)
        if not result.get("ok"):
            if host_refused:
                refused.add(host)
            if result.get("status") == 403:
                with conn:
                    lc.record_failure(conn, f"remeasure:{row.get('museum_code') or 'unknown'}", row["canonical_id"],
                                      "remeasure", "http_403")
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


def _has_log(conn: sqlite3.Connection) -> bool:
    """Read-only safe: the promotion log may not exist yet."""
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_promotion_log'").fetchone())


def library_status(conn: sqlite3.Connection, *, exclude_sources: Collection[str] = ()) -> dict[str, int]:
    """Library totals for the report: publish_ready, rows still to check, rows checked so far.

    ``exclude_sources``: museums whose works do not count (the Feed embargo, for the daily report).
    ``remaining`` is research_only rows with no promotion verdict yet; rejected rows stay research_only but
    carry a verdict, so they are not counted again. Rows marked needs_verification wait for a person, not for
    this job, and are left out too.
    """
    sources = sorted(exclude_sources)
    counted = f"COALESCE(n.museum_code, '') NOT IN ({','.join('?' * len(sources))})"
    total, research = conn.execute(
        "SELECT COALESCE(SUM(n.archive_tier = 'publish_ready'), 0), COALESCE(SUM(n.archive_tier = 'research_only'), 0) "
        f"FROM normalized_artworks n WHERE {counted}", sources).fetchone()
    checked, unlogged = 0, ""
    if _has_log(conn):
        checked = conn.execute("SELECT COUNT(*) FROM library_promotion_log").fetchone()[0]
        unlogged = "AND NOT EXISTS (SELECT 1 FROM library_promotion_log l WHERE l.canonical_id = n.canonical_id)"
    remaining = conn.execute(
        f"SELECT COUNT(*) FROM normalized_artworks n WHERE n.archive_tier = 'research_only' AND {counted} {unlogged} "
        "AND NOT EXISTS (SELECT 1 FROM collection_items c WHERE c.canonical_id = n.canonical_id "
        "AND c.verify_status = 'needs_verification')", sources).fetchone()[0]
    return {"publish_ready": int(total), "research_only": int(research), "remaining": int(remaining),
            "checked_total": int(checked)}


def checked_since(conn: sqlite3.Connection, since: str, *, exclude_sources: Collection[str] = ()) -> dict[str, int]:
    """Works that verify or promote judged since ``since`` (UTC, a date or a full timestamp), each counted once,
    and how many of them are publish_ready."""
    sources = sorted(exclude_sources)
    logged = "OR n.canonical_id IN (SELECT canonical_id FROM library_promotion_log WHERE checked_at >= ?)"
    has_log = _has_log(conn)
    checked, added = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(n.archive_tier = 'publish_ready'), 0) FROM normalized_artworks n "
        f"WHERE COALESCE(n.museum_code, '') NOT IN ({','.join('?' * len(sources))}) "
        "AND (n.canonical_id IN (SELECT canonical_id FROM collection_items WHERE verified_at >= ?) "
        f"{logged if has_log else ''})", (*sources, since, *([since] if has_log else []))).fetchone()
    return {"checked": int(checked), "added": int(added)}


def daily_library_line(conn: sqlite3.Connection, since: str, *, exclude_sources: Collection[str] = ()) -> str:
    """Log line: publish_ready total, works added since ``since`` (see ``checked_since``), rows left."""
    status = library_status(conn, exclude_sources=exclude_sources)
    added = checked_since(conn, since, exclude_sources=exclude_sources)["added"]
    return f"Library: {status['publish_ready']} publish_ready, {added} added, {status['remaining']} left to check"
