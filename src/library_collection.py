"""Incremental, additive collection for the artwork library (Museum Research Engine stage 0).

Two lines, both writing only to the existing SQLite library:

* Line 1, ``collect``: discovery, metadata, normalization, duplicate check, basic licence
  check, art-type classification and a research record. New rows enter
  ``normalized_artworks`` as ``archive_tier='research_only'`` / ``image_verified_status=
  'unverified'``; they are never publish-ready at this stage.
* Line 2, ``verify``: image access and real resolution (a ranged read of the image
  header, no image is stored), licence re-check, official-record facts and Wikidata
  matching through the existing enrichment code, then the publish decision.

Safety rules: rows that existed before a collection run are never updated or deleted.
Inserts use ``INSERT ... ON CONFLICT DO NOTHING`` and every update is limited to ids
listed in ``collection_items`` (rows this system created). Each page is one
transaction together with its cursor, so an interrupted run resumes without
duplicates. Per-source cursors, last success, counters, failures and pauses live in
``collection_source_state`` / ``collection_failures``.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Mapping, Sequence

import requests
from urllib.parse import urlparse

from scripts.build_artwork_library import (
    _compute_curator_score,
    _extract_century,
    _make_dedup_key,
    init_db,
)
from src import artwork_enrichment as ae
from src.aic_image_policy import aic_request_headers
from src.artwork_metadata import is_worded_date, states_bce
from src.library_collectors import (
    AIC_API_PAGE_SIZE,
    FETCHERS,
    Candidate,
    PoliteClient,
    SourceBlocked,
    SourceUnavailable,
    USER_AGENT,
    cleveland_creators,
)

from src.museum_attribution import attribution_gaps, museum_qualifier
from src.quality_filter import MIN_CAROUSEL_HIGH_RES_SHORT_EDGE
from src.region import infer_region, normalize_region

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS collection_source_state (
    stream TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    segment TEXT NOT NULL,
    cursor_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    status_detail TEXT,
    paused_until TEXT,
    last_success_at TEXT,
    last_run_id TEXT,
    scanned INTEGER NOT NULL DEFAULT 0,
    accepted INTEGER NOT NULL DEFAULT 0,
    duplicates INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    requests INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_runs (
    run_id TEXT PRIMARY KEY,
    line TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    params_json TEXT,
    stats_json TEXT
);
CREATE TABLE IF NOT EXISTS collection_items (
    canonical_id TEXT PRIMARY KEY,
    museum_code TEXT NOT NULL,
    stream TEXT NOT NULL,
    run_id TEXT NOT NULL,
    art_type TEXT NOT NULL,
    quality_class TEXT NOT NULL,
    reasons_json TEXT NOT NULL DEFAULT '[]',
    curator_score REAL,
    collected_at TEXT NOT NULL,
    verify_status TEXT,
    verify_reasons_json TEXT,
    verified_at TEXT,
    verified_short_edge INTEGER
);
CREATE INDEX IF NOT EXISTS idx_collection_items_verify ON collection_items (verify_status, museum_code);
CREATE TABLE IF NOT EXISTS collection_failures (
    stream TEXT NOT NULL,
    item_ref TEXT NOT NULL,
    line TEXT NOT NULL,
    category TEXT NOT NULL,
    detail TEXT,
    attempts INTEGER NOT NULL DEFAULT 1,
    last_at TEXT NOT NULL,
    PRIMARY KEY (stream, item_ref, line)
);
CREATE TABLE IF NOT EXISTS collection_deferred (
    canonical_id TEXT PRIMARY KEY,
    museum_code TEXT NOT NULL,
    stream TEXT NOT NULL,
    art_type TEXT NOT NULL,
    century_bucket TEXT NOT NULL,
    region TEXT NOT NULL,
    blocked_by TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    deferred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_collection_deferred_lookup
    ON collection_deferred (museum_code, art_type, century_bucket, region, deferred_at);
"""

COLLECTION_TABLES = (
    "collection_source_state", "collection_runs", "collection_items", "collection_failures", "collection_deferred",
)
OPEN_LICENSES = frozenset({"CC0-1.0", "PDM-1.0"})
MIN_KNOWN_SHORT_EDGE = 600          # existing library prune rule
QUALITY_FLOOR = 60.0                # existing verify_archive_quality floor
PUBLISH_MIN_SHORT_EDGE = MIN_CAROUSEL_HIGH_RES_SHORT_EDGE
HISTORICAL_PHOTO_MAX_YEAR = 1950
STOP_FILENAME = "collection.STOP"
LOCK_FILENAME = "collection.lock"

ART_TYPES = ("painting", "drawing", "watercolor", "print", "miniature", "manuscript_illumination",
             "sculpture", "photograph")
CENTURY_BUCKETS = ("pre_15c", "15c_16c", "17c_18c", "19c", "20c_plus", "unknown")
EXCLUDED_ARCHIVE_TIERS = frozenset({"low_quality_excluded", "broken_image", "duplicate_shadow", "licence_excluded"})


def century_bucket(century: int | None) -> str:
    """Group integer centuries into six coarse historical buckets for diversity quotas."""
    if century is None:
        return "unknown"
    if century <= 14:
        return "pre_15c"
    if century <= 16:
        return "15c_16c"
    if century <= 18:
        return "17c_18c"
    if century == 19:
        return "19c"
    return "20c_plus"


@dataclass(frozen=True)
class Stream:
    source: str
    segment: str
    page_size: int
    art_type: str | None = None  # dominant type when the source filters by type; None = mixed
    region_hint: str | None = None  # optional hint for geographically focused streams (e.g. Met departments)

    @property
    def stream_id(self) -> str:
        return f"{self.source}:{self.segment}"


STREAMS: tuple[Stream, ...] = (
    Stream("cleveland", "bulk", 500),   # local open-access CSV (scripts/fetch_bulk_open_data.sh)
    Stream("cleveland", "Painting", 100, "painting"),
    Stream("cleveland", "Drawing", 100, "drawing"),
    Stream("cleveland", "Print", 100, "print"),
    Stream("cleveland", "Photograph", 100, "photograph"),
    Stream("cleveland", "Sculpture", 100, "sculpture"),
    Stream("cleveland", "Miniature", 100, "miniature"),
    Stream("smk", "Painting", 100, "painting"),
    Stream("smk", "Drawing", 100, "drawing"),
    Stream("smk", "Print", 100, "print"),
    Stream("smk", "Sculpture", 100, "sculpture"),
    Stream("aic", "all", 100),
    Stream("aic", "bulk", 500),      # local dump; falls back to the API stream when the dump is missing
    Stream("mia", "bulk", 500),      # local dump only (src/museums/mia.py rights rules)
    Stream("walters", "all", 500),
    Stream("met", "bulk", 25),                              # open-access CSV ids (paintings, drawings, prints)
    Stream("met", "11", 25, "painting", "europe"),          # European Paintings
    Stream("met", "6", 25, None, "east_asia"),              # Asian Art
    Stream("met", "14", 25, None, "middle_east_north_africa"),  # Islamic Art
    Stream("met", "9", 25),                                 # Drawings and Prints
    Stream("met", "19", 25, "photograph"),                  # Photographs
    Stream("met", "5", 25, None, "sub_saharan_africa"),     # Arts of Africa, Oceania, and the Americas
    Stream("rijksmuseum", "painting", 10, "painting"),
    Stream("rijksmuseum", "drawing", 10, "drawing"),
    Stream("rijksmuseum", "print", 10, "print"),
    Stream("rijksmuseum", "photograph", 10, "photograph"),
    Stream("nga", "all", 500),
    Stream("wikidata", "wdqs", 2000),  # Wikidata paintings from WDQS by collection; needs a --budgets entry
    Stream("smithsonian", "all", 0),
    Stream("europeana", "all", 0),
)


@dataclass(frozen=True)
class SourceBudget:
    max_requests: int   # HTTP requests per run
    max_accepted: int   # new rows per run


# Sized so that the default run (5,000 new candidates) stays far below each museum's
# published or observed limits. Met is deliberately small: it refused us after ~100
# quick object requests on 2026-12-07.
DEFAULT_BUDGETS: dict[str, SourceBudget] = {
    "cleveland": SourceBudget(80, 1500),
    "smk": SourceBudget(80, 1500),
    "aic": SourceBudget(200, 1200),
    "walters": SourceBudget(0, 800),
    "nga": SourceBudget(0, 1500),  # local bulk CSVs: no HTTP requests
    "mia": SourceBudget(0, 1500),  # local bulk JSON: no HTTP requests
    "met": SourceBudget(400, 300),
    "rijksmuseum": SourceBudget(600, 300),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_schema(conn: sqlite3.Connection) -> None:
    init_db_cols = {r[1] for r in conn.execute("PRAGMA table_info(normalized_artworks)")}
    if not init_db_cols:
        raise RuntimeError("normalized_artworks missing; this is not an artwork library database")
    ae.ensure_schema(conn)
    conn.executescript(SCHEMA_SQL)


def open_library(db_path: Path) -> sqlite3.Connection:
    conn = init_db(db_path)  # CREATE IF NOT EXISTS + missing columns only; never rewrites rows
    conn.execute("PRAGMA busy_timeout = 30000")
    ensure_schema(conn)
    ae.register_sql_functions(conn)
    return conn


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open an artwork library database strictly read-only without schema or file mutations."""
    resolved = Path(db_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"database not found: {db_path}")
    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


# ----------------------------------------------------------------------------- classification

_EXCLUDE = re.compile(
    r"\b(ceramic|porcelain|pottery|stoneware|earthenware|textile|costume|garment|furniture|coin|medal|jewel|jewelry|"
    r"arms|armor|armour|weapon|sword|metalwork|glass|timepiece|clock|watch|vessel|vase|bowl|jar|box|lacquer|enamel|"
    r"leather|mummy|mummies|tool|instrument|basket|bead|fans?|fan leaf|seal|binding|frame|lamp|spoon|cup|dish|tile|"
    r"gold, silver|precious stones|container|ornament|amulet|wallpaper|incunabula|incunabulum|printed book)\b", re.I)
_BOOK = re.compile(r"\b(incunabula|incunabulum|printed book|wallpaper)\b", re.I)
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("photograph", re.compile(r"photograph|albumen|gelatin silver|daguerreotype|salted paper|cyanotype|platinum print|"
                              r"collodion|tintype|ambrotype|chromogenic|carte[- ]de[- ]visite", re.I)),
    ("manuscript_illumination", re.compile(r"illuminat|manuscript", re.I)),
    ("miniature", re.compile(r"miniature", re.I)),
    ("print", re.compile(r"\bprints?\b|etching|engraving|woodcut|lithograph|woodblock|mezzotint|aquatint|drypoint|"
                         r"ukiyo-e|screenprint|intaglio|linocut|stipple", re.I)),
    ("watercolor", re.compile(r"watercolou?r|gouache", re.I)),
    ("drawing", re.compile(r"drawing|chalk|graphite|charcoal|pen and|ink on paper|pastel|sketch|crayon|silverpoint", re.I)),
    ("painting", re.compile(r"painting|oil on|\boil\b|tempera|fresco|hanging scroll|handscroll|\bscreen\b|acrylic|"
                            r"on canvas|on panel|\bicon\b|album leaf", re.I)),
    ("sculpture", re.compile(r"sculpture|statue|statuette|\bbust\b|relief|figure|figurine|carving|\bmask\b", re.I)),
)


_GENERIC_LABELS = re.compile(r"painting & drawing|prints? and drawings?|drawings? and prints?|drawing and watercolou?r|"
                             r"paintings? and drawings?", re.I)


def classify_art_type(type_hint: str) -> str | None:
    """Map a source's classification | object name | medium to an Artfolio art type.

    The source's own classification (first segment) decides first; the medium is only a
    fallback, so "Painting | ... | oil on porcelain" stays a painting while a "Ceramics"
    record painted with enamels stays out of scope. Titles are never used: a painting
    called "Vase of Flowers" must not be excluded as a vase.
    """
    parts = [_GENERIC_LABELS.sub(" ", p).strip() for p in str(type_hint or "").split("|")]
    if _BOOK.search(" ".join(parts)):
        return None  # books and wallpaper stay out even when their medium is a print or watercolor
    first, head = parts[0], " ".join(parts[:2])
    if _EXCLUDE.search(first):
        return None  # the museum's own classification names a decorative object or fan
    # A decisive classification wins: "Photograph | albumen print from glass plate negative" is a photograph.
    for art_type, pattern in _RULES:
        if first and pattern.search(first):
            return art_type
    if _EXCLUDE.search(head):
        return None  # no decisive classification and the object name is out of scope
    for blob in (head, " ".join(parts)):
        for art_type, pattern in _RULES:
            if blob.strip() and pattern.search(blob):
                return art_type
    return None


_NUMERIC_NAME = re.compile(r"^[\d\s|;,]*\d[\d\s|;,]*$")
_YEAR_PAIR = re.compile(r"(?<!\d)(\d{4})\s*[/–-]\s*(\d{4})(?!\d)")
_YEAR = re.compile(r"(?<!\d)(\d{3,4})(?!\d)")
_PLACEHOLDER_VALUES = frozenset({
    "", "unknown", "unknown artist", "anonymous", "anonym", "unidentified",
    "ubekendt", "n/a", "na", "none", "null", "?", "-", "--", "not known", "not applicable",
})
_PLACEHOLDER_PREFIXES = ("unknown ", "anonymous ", "unidentified ", "ubekendt ")


def _is_placeholder(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return text in _PLACEHOLDER_VALUES or text.startswith(_PLACEHOLDER_PREFIXES)


def first_year(text: str) -> int | None:
    m = _YEAR.search(str(text or ""))
    return int(m.group(1)) if m else None


DATE_GAPS = frozenset({"photo_date_unknown", "date_missing", "date_inconsistent"})
_CENTURY_NUMBER = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)\b", re.I)


def date_gaps(creation_date: Any, art_type: str | None) -> list[str]:
    """What is wrong with a museum's date; empty when it states one, in years or as a century, era or period."""
    text = str(creation_date or "")
    year = first_year(text)
    gaps = []
    if art_type == "photograph" and year is None:
        # Only a century that ended before HISTORICAL_PHOTO_MAX_YEAR proves a historical photograph.
        centuries = [int(n) for n in _CENTURY_NUMBER.findall(text)]
        if not centuries or max(centuries) * 100 > HISTORICAL_PHOTO_MAX_YEAR:
            gaps.append("photo_date_unknown")
    if year is None and not is_worded_date(text):
        gaps.append("date_missing")
    pair = _YEAR_PAIR.search(text)
    if pair:
        first, last = int(pair.group(1)), int(pair.group(2))
        if (last > first) if states_bce(text[pair.end():]) else (last < first):  # BCE years count down
            gaps.append("date_inconsistent")
    return gaps


def metadata_gaps(reasons: Iterable[str]) -> list[str]:
    """The reasons a person has to settle. Editorial notes never block metadata, and a possible twin lacks
    nothing: the dedup key lets one work of the pair become publish_ready (``publish_ready_keys``)."""
    return [r for r in reasons if not r.startswith(("editorial:", "possible_match:"))]


@dataclass
class Decision:
    accepted: bool
    quality_class: str          # research_ready | needs_verification | rejected:<reason>
    art_type: str | None
    reasons: list[str] = field(default_factory=list)
    score: float = 0.0


def classify_candidate(cand: Candidate) -> Decision:
    row = cand.row
    reasons = list(cand.notes)
    art_type = classify_art_type(cand.type_hint)
    if _NUMERIC_NAME.match(str(row.get("artist_name") or "")):
        row["artist_name"] = "Unknown Artist"
        reasons.append("artist_id_unresolved")
    if not str(row.get("image_url") or "").startswith("http"):
        return Decision(False, "rejected:no_image", art_type, reasons)
    if row.get("rights_state") != "verified_open_usable" or row.get("image_license") not in OPEN_LICENSES:
        return Decision(False, "rejected:rights_unverified", art_type, reasons)
    if not str(row.get("title") or "").strip():
        return Decision(False, "rejected:missing_title", art_type, reasons)
    if art_type is None:
        return Decision(False, "rejected:out_of_scope", art_type, reasons)
    w, h = row.get("image_width"), row.get("image_height")
    if w and h and min(w, h) < MIN_KNOWN_SHORT_EDGE:
        return Decision(False, "rejected:low_resolution", art_type, reasons)
    year = first_year(row.get("creation_date") or "")
    if art_type == "photograph" and year is not None and year > HISTORICAL_PHOTO_MAX_YEAR:
        return Decision(False, "rejected:photo_not_historical", art_type, reasons)
    score = _compute_curator_score(
        title=row["title"], artist_name=row["artist_name"], creation_date=row.get("creation_date") or "",
        artistic_technique_json=row.get("artistic_technique_json") or "", subjects_json=row.get("subjects_json") or "",
        image_width=w, image_height=h, museum_record_url=row.get("museum_record_url") or "",
        museum_code=row["museum_code"], classification=row.get("classification") or "",
    )
    if score < QUALITY_FLOOR:
        return Decision(False, "rejected:low_quality", art_type, reasons, score)
    reasons += date_gaps(row.get("creation_date"), art_type)
    artist_unknown = _is_placeholder(row.get("artist_name"))
    has_culture = any(
        not _is_placeholder(row.get(k))
        for k in ("culture", "cultural_origin", "origin_place")
    )
    if artist_unknown and not has_culture:
        reasons.append("no_artist_or_culture")
    quality = "needs_verification" if metadata_gaps(reasons) else "research_ready"
    return Decision(True, quality, art_type, reasons, score)


# ----------------------------------------------------------------------------- state


def _stream_by_id() -> dict[str, Stream]:
    return {s.stream_id: s for s in STREAMS}


def load_state(conn: sqlite3.Connection, stream: Stream) -> dict[str, Any]:
    row = conn.execute("SELECT cursor_json, status, paused_until, status_detail FROM collection_source_state WHERE stream=?",
                       (stream.stream_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO collection_source_state (stream, source, segment, updated_at) VALUES (?,?,?,?)",
                     (stream.stream_id, stream.source, stream.segment, utc_now()))
        return {"cursor": {}, "status": "active", "paused_until": None, "detail": None}
    return {"cursor": json.loads(row[0] or "{}"), "status": row[1], "paused_until": row[2], "detail": row[3]}


def _set_status(conn: sqlite3.Connection, stream: Stream, status: str, detail: str | None,
                paused_until: str | None = None) -> None:
    conn.execute("UPDATE collection_source_state SET status=?, status_detail=?, paused_until=?, updated_at=? WHERE stream=?",
                 (status, detail, paused_until, utc_now(), stream.stream_id))


def record_failure(conn: sqlite3.Connection, stream: str, item_ref: str, line: str, category: str,
                   detail: str | None = None) -> None:
    conn.execute(
        "INSERT INTO collection_failures VALUES (?,?,?,?,?,1,?) ON CONFLICT(stream, item_ref, line) DO UPDATE SET "
        "attempts = attempts + 1, category = excluded.category, detail = excluded.detail, last_at = excluded.last_at",
        (stream, item_ref, line, category, (detail or "")[:500], utc_now()),
    )


def pause_for(category: str, retry_after: float | None) -> timedelta:
    """How long a refused stream rests. 403/challenge: a day; 429: Retry-After or an hour."""
    if category in {"HTTP_BLOCKED", "CLOUDFLARE_CHALLENGE", "AUTH_FAILED"}:
        return timedelta(hours=24)
    if category == "RATE_LIMITED":
        return timedelta(seconds=max(retry_after or 3600, 600))
    return timedelta(minutes=30)  # network errors / 5xx: same as the image host circuit


# ----------------------------------------------------------------------------- line 1 writes

_INSERT_COLS = (
    "canonical_id", "museum_code", "source_object_id", "museum_name", "museum_record_url", "title", "artist_name",
    "creation_date", "artistic_technique_json", "subjects_json", "culture", "movement_style", "style_or_period",
    "classification", "cultural_origin", "origin_place", "image_url", "image_width", "image_height", "rights_state",
    "work_copyright_status", "image_license", "century", "region", "curator_score", "aspect_ratio", "source_tier",
    "archive_tier", "image_verified_status", "dedup_key",
)
_INSERT_SQL = (f"INSERT INTO normalized_artworks ({', '.join(_INSERT_COLS)}) VALUES ({', '.join('?' * len(_INSERT_COLS))}) "
               "ON CONFLICT(canonical_id) DO NOTHING")

FTS_COLUMNS = ("canonical_id, title, artist_name, creation_date, artistic_technique_json, subjects_json, culture, "
               "movement_style, style_or_period, classification, cultural_origin, origin_place, museum_name, region, "
               "enrichment_terms")


def refresh_fts(conn: sqlite3.Connection, ids: Sequence[str]) -> None:
    """Replace the FTS rows of the given (collection-owned) ids only."""
    if not ids or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='artworks_fts'").fetchone():
        return
    for i in range(0, len(ids), 400):
        chunk = list(ids[i:i + 400])
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM artworks_fts WHERE canonical_id IN ({marks})", chunk)
        conn.execute(
            f"INSERT INTO artworks_fts ({FTS_COLUMNS}) SELECT canonical_id, COALESCE(title,''), COALESCE(artist_name,''), "
            "COALESCE(creation_date,''), COALESCE(artistic_technique_json,''), COALESCE(subjects_json,''), "
            "COALESCE(culture,''), COALESCE(movement_style,''), COALESCE(style_or_period,''), COALESCE(classification,''), "
            "COALESCE(cultural_origin,''), COALESCE(origin_place,''), COALESCE(museum_name,''), COALESCE(region,''), "
            f"{ae.ENRICHMENT_FTS_SQL} FROM normalized_artworks n WHERE n.canonical_id IN ({marks})",
            chunk,
        )


def _duplicate_reason(conn: sqlite3.Connection, row: Mapping[str, Any], dedup_key: str) -> tuple[str | None, str | None]:
    """('duplicate', id) for an exact record already present; ('possible', id) for a same-key match."""
    exists = conn.execute("SELECT 1 FROM normalized_artworks WHERE canonical_id=?", (row["canonical_id"],)).fetchone()
    if exists:
        return "duplicate", row["canonical_id"]
    same = conn.execute("SELECT canonical_id FROM normalized_artworks WHERE museum_code=? AND source_object_id=? LIMIT 1",
                        (row["museum_code"], row["source_object_id"])).fetchone()
    if same:
        return "duplicate", same[0]
    if dedup_key:
        match = conn.execute(
            "SELECT canonical_id FROM normalized_artworks WHERE dedup_key=? AND COALESCE(archive_tier,'') != 'duplicate_shadow' LIMIT 1",
            (dedup_key,)).fetchone()
        if match:
            return "possible", match[0]
    return None, None


def row_values(cand: Candidate, decision: Decision) -> dict[str, Any]:
    """The normalized_artworks values for a line 1 record (unverified, research_only)."""
    row = cand.row
    w, h = row.get("image_width"), row.get("image_height")
    region = infer_region(culture=row.get("culture") or None, geography=row.get("origin_place") or None,
                          style_or_period=row.get("style_or_period") or row.get("movement_style") or None)
    values = dict(row)
    values.update(
        century=_extract_century(row.get("creation_date") or ""),
        region=region or "unknown",
        curator_score=decision.score,
        aspect_ratio=round(w / h, 3) if w and h else None,
        source_tier="official_museum", archive_tier="research_only", image_verified_status="unverified",
        dedup_key=_make_dedup_key(row.get("artist_name") or "", row.get("title") or ""),
    )
    return values


def write_candidate(conn: sqlite3.Connection, cand: Candidate, decision: Decision, *, stream: str, run_id: str) -> None:
    row = cand.row
    values = row_values(cand, decision)
    conn.execute(_INSERT_SQL, [values.get(c) for c in _INSERT_COLS])
    cid = row["canonical_id"]
    museum = row["museum_code"]
    raw_source = f"museum:{museum}" if cand.official_payload else f"collect:{museum}"
    ae.store_raw(conn, cid, raw_source, status="ok", payload=cand.raw, source_ref=cand.raw_ref)
    for scheme, value, note in cand.identifiers:
        ae.upsert_identifier(conn, cid, scheme, value, source=f"museum:{museum}", match_method="museum_record",
                             confidence="high", status="source_asserted", note=note)
    conn.execute(
        "INSERT INTO collection_items (canonical_id, museum_code, stream, run_id, art_type, quality_class, reasons_json, "
        "curator_score, collected_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (cid, museum, stream, run_id, decision.art_type, decision.quality_class,
         json.dumps(decision.reasons), decision.score, utc_now()),
    )


# ----------------------------------------------------------------------------- line 1 run & diversity quotas

DEFAULT_MAX_CENTURY_SHARE = 0.35
DEFAULT_MAX_REGION_SHARE = 0.45


@dataclass
class CollectConfig:
    target: int = 5000
    budgets: Mapping[str, SourceBudget] = field(default_factory=lambda: dict(DEFAULT_BUDGETS))
    max_source_share: float = 0.35
    max_type_share: float = 0.40
    max_century_share: float | None = None
    max_region_share: float | None = None
    cumulative_quotas: bool = True
    overrepresented_floor_share: float = 0.10
    max_saturated_pages: int = 2
    sources: tuple[str, ...] | None = None
    max_runtime_s: float | None = None

    def __post_init__(self) -> None:
        # When callers explicitly disable both legacy share caps (1.0 / 1.0) without
        # specifying century/region caps, keep century/region uncapped too so existing
        # uncapped callers and tests keep working; otherwise default to 0.35 / 0.45.
        uncapped = self.max_source_share >= 1.0 and self.max_type_share >= 1.0
        if self.max_century_share is None:
            self.max_century_share = 1.0 if uncapped else DEFAULT_MAX_CENTURY_SHARE
        if self.max_region_share is None:
            self.max_region_share = 1.0 if uncapped else DEFAULT_MAX_REGION_SHARE


@dataclass
class LibraryComposition:
    """Active library and cumulative collected counts across museum, type, century bucket, and region."""

    library_total: int = 0
    collected_total: int = 0
    library_by_dim: dict[str, Counter[str]] = field(
        default_factory=lambda: {d: Counter() for d in ("museum", "art_type", "century_bucket", "region")}
    )
    collected_by_dim: dict[str, Counter[str]] = field(
        default_factory=lambda: {d: Counter() for d in ("museum", "art_type", "century_bucket", "region")}
    )


def _row_art_type(classification: str | None, technique_json: str | None) -> str:
    cls = str(classification or "").strip()
    tech = ""
    if technique_json:
        try:
            parsed = json.loads(technique_json)
            tech = " ".join(str(x) for x in parsed) if isinstance(parsed, list) else str(parsed)
        except (TypeError, ValueError):
            tech = str(technique_json)
    return classify_art_type(f"{cls} | {tech}") or "other"


def library_composition(conn: sqlite3.Connection) -> LibraryComposition:
    """Compute current active library and cumulative collected composition without modifying the DB."""
    comp = LibraryComposition()
    has_items = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_items'").fetchone())
    col_types: dict[str, str] = {}
    if has_items:
        col_types = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT canonical_id, art_type FROM collection_items WHERE quality_class NOT LIKE 'rejected:%'"
            )
        }
    excluded = tuple(sorted(EXCLUDED_ARCHIVE_TIERS))
    marks = ",".join("?" * len(excluded))
    rows = conn.execute(
        f"SELECT canonical_id, museum_code, classification, artistic_technique_json, century, region "
        f"FROM normalized_artworks WHERE COALESCE(archive_tier, '') NOT IN ({marks})",
        excluded,
    )
    for cid, museum_code, classification, tech_json, century, region in rows:
        museum = str(museum_code or "unknown").strip() or "unknown"
        atype = col_types[cid] if cid in col_types else _row_art_type(classification, tech_json)
        cb = century_bucket(century if isinstance(century, int) else None)
        reg = normalize_region(region)
        comp.library_total += 1
        comp.library_by_dim["museum"][museum] += 1
        comp.library_by_dim["art_type"][atype] += 1
        comp.library_by_dim["century_bucket"][cb] += 1
        comp.library_by_dim["region"][reg] += 1
        if cid in col_types:
            comp.collected_total += 1
            comp.collected_by_dim["museum"][museum] += 1
            comp.collected_by_dim["art_type"][atype] += 1
            comp.collected_by_dim["century_bucket"][cb] += 1
            comp.collected_by_dim["region"][reg] += 1
    return comp


class QuotaTracker:
    """Cumulative, library-aware quota enforcement across museum, type, century bucket, and region.

    Quality gates (classify_candidate / verify) are untouched; this only bounds selection volume
    and prioritizes underrepresented streams.
    """

    DIMS = ("museum", "art_type", "century_bucket", "region")

    def __init__(self, config: CollectConfig, composition: LibraryComposition):
        self.config = config
        self.composition = composition
        self.max_shares: dict[str, float] = {
            "museum": config.max_source_share,
            "art_type": config.max_type_share,
            "century_bucket": config.max_century_share,
            "region": config.max_region_share,
        }
        self.accepted_by_dim: dict[str, Counter[str]] = {d: Counter() for d in self.DIMS}
        self.accepted_total = 0

    def cap_for(self, dim: str, key: str) -> int:
        """Maximum new items allowed in this run for ``(dim, key)``."""
        target = max(0, int(self.config.target))
        share = self.max_shares[dim]
        if share >= 1.0 or target == 0:
            return target
        run_cap = max(1, int(target * share))
        if not self.config.cumulative_quotas:
            return run_cap
        col_post = self.composition.collected_total + target
        cum_col_cap = max(0, int(col_post * share) - self.composition.collected_by_dim[dim][key])
        lib_post = self.composition.library_total + target
        lib_headroom = int(lib_post * share) - self.composition.library_by_dim[dim][key]
        floor_share = max(0.0, min(share, self.config.overrepresented_floor_share))
        lib_cap = max(int(target * floor_share), lib_headroom)
        return min(run_cap, cum_col_cap, lib_cap)

    def remaining(self, dim: str, key: str) -> int:
        return max(0, self.cap_for(dim, key) - self.accepted_by_dim[dim][key])

    def check(self, *, museum: str, art_type: str, century_b: str, region: str) -> str | None:
        """Return ``'<dim>:<key>'`` if any quota is exhausted, else ``None``."""
        for dim, key in (("museum", museum), ("art_type", art_type), ("century_bucket", century_b), ("region", region)):
            if self.remaining(dim, key) <= 0:
                return f"{dim}:{key}"
        return None

    def record(self, *, museum: str, art_type: str, century_b: str, region: str) -> None:
        self.accepted_total += 1
        self.accepted_by_dim["museum"][museum] += 1
        self.accepted_by_dim["art_type"][art_type] += 1
        self.accepted_by_dim["century_bucket"][century_b] += 1
        self.accepted_by_dim["region"][region] += 1

    def _current_share(self, dim: str, key: str, *, use_library: bool) -> float:
        if use_library:
            denom = self.composition.library_total + self.accepted_total
            num = self.composition.library_by_dim[dim][key] + self.accepted_by_dim[dim][key]
        else:
            denom = self.composition.collected_total + self.accepted_total
            num = self.composition.collected_by_dim[dim][key] + self.accepted_by_dim[dim][key]
        return (num / denom) if denom > 0 else 0.0

    def stream_priority(self, stream: Stream, *, fetches: int, empty_fetches: int) -> float:
        """Higher score = more underrepresented stream right now; decays with fetches for fairness."""
        m_share_cap = self.max_shares["museum"]
        t_share_cap = self.max_shares["art_type"]
        m_def = max(0.0, m_share_cap - self._current_share("museum", stream.source, use_library=True))
        m_def += max(0.0, m_share_cap - self._current_share("museum", stream.source, use_library=False))
        if stream.art_type:
            t_def = max(0.0, t_share_cap - self._current_share("art_type", stream.art_type, use_library=True))
            t_def += max(0.0, t_share_cap - self._current_share("art_type", stream.art_type, use_library=False))
        else:
            t_def = t_share_cap * 0.5
        r_bonus = 0.0
        if stream.region_hint and self.remaining("region", stream.region_hint) > 0:
            r_share_cap = self.max_shares["region"]
            r_bonus = max(0.0, r_share_cap - self._current_share("region", stream.region_hint, use_library=True)) * 0.5
        base = max(0.01, m_def + t_def + r_bonus)
        return base / (1.0 + fetches + 2.0 * empty_fetches)

    def summary(self, sources: Iterable[str]) -> dict[str, Any]:
        """Compact snapshot of computed caps and accepted counts for run reporting / dry-run planning."""
        return {
            "cumulative_quotas": self.config.cumulative_quotas,
            "library_total_start": self.composition.library_total,
            "collected_total_start": self.composition.collected_total,
            "caps": {
                "museum": {s: self.cap_for("museum", s) for s in sorted(set(sources))},
                "art_type": {t: self.cap_for("art_type", t) for t in ART_TYPES},
                "century_bucket": {c: self.cap_for("century_bucket", c) for c in CENTURY_BUCKETS},
                "region": {
                    r: self.cap_for("region", r)
                    for r in sorted(
                        set(self.composition.library_by_dim["region"])
                        | set(self.composition.collected_by_dim["region"])
                        | {"europe", "east_asia", "south_southeast_asia", "middle_east_north_africa",
                           "sub_saharan_africa", "north_america", "latin_america_caribbean", "oceania", "unknown"}
                    )
                },
            },
        }


def plan_quotas(conn: sqlite3.Connection, config: CollectConfig) -> dict[str, Any]:
    """Dry-run quota plan against the current database (read-only, no network)."""
    comp = library_composition(conn)
    tracker = QuotaTracker(config, comp)
    sources = config.sources or tuple(sorted({s.source for s in STREAMS if s.page_size > 0}))
    return tracker.summary(sources)


def _rss_mb() -> float:
    import resource
    import sys
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024, 1)


def start_run(conn: sqlite3.Connection, line: str, params: Mapping[str, Any]) -> str:
    run_id = f"{line}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}"
    # Only one job runs at a time (lock file), so a run still marked running was killed.
    conn.execute("UPDATE collection_runs SET status='interrupted' WHERE status='running'")
    conn.execute("INSERT INTO collection_runs (run_id, line, started_at, status, params_json) VALUES (?,?,?,?,?)",
                 (run_id, line, utc_now(), "running", json.dumps(params, default=str)))
    conn.commit()
    return run_id


def finish_run(conn: sqlite3.Connection, run_id: str, status: str, stats: Mapping[str, Any]) -> None:
    conn.execute("UPDATE collection_runs SET finished_at=?, status=?, stats_json=? WHERE run_id=?",
                 (utc_now(), status, json.dumps(stats, default=str, sort_keys=True), run_id))
    conn.commit()


def _serialize_candidate(cand: Candidate) -> str:
    return json.dumps(
        {
            "row": cand.row,
            "raw": cand.raw,
            "raw_ref": cand.raw_ref,
            "type_hint": cand.type_hint,
            "official_payload": cand.official_payload,
            "identifiers": [list(i) for i in cand.identifiers],
            "notes": list(cand.notes),
        },
        ensure_ascii=False,
        default=str,
    )


def _deserialize_candidate(payload: str) -> Candidate:
    d = json.loads(payload)
    return Candidate(
        row=dict(d["row"]),
        raw=d.get("raw"),
        raw_ref=str(d.get("raw_ref") or ""),
        type_hint=str(d.get("type_hint") or ""),
        official_payload=bool(d.get("official_payload", False)),
        identifiers=[(str(a), str(b), str(c)) for a, b, c in d.get("identifiers") or []],
        notes=list(d.get("notes") or []),
    )


def _serialize_decision(decision: Decision) -> str:
    return json.dumps(
        {
            "quality_class": decision.quality_class,
            "art_type": decision.art_type,
            "reasons": list(decision.reasons),
            "score": decision.score,
        },
        ensure_ascii=False,
    )


def _deserialize_decision(payload: str) -> Decision:
    d = json.loads(payload)
    return Decision(
        accepted=True,
        quality_class=str(d["quality_class"]),
        art_type=d.get("art_type"),
        reasons=list(d.get("reasons") or []),
        score=float(d.get("score") or 0.0),
    )


def _defer_candidate(
    conn: sqlite3.Connection,
    cand: Candidate,
    decision: Decision,
    *,
    stream: str,
    century_b: str,
    region: str,
    blocked_by: str,
) -> None:
    """Persist a quality-accepted candidate blocked by target/quota so a later run drains it without loss."""
    conn.execute(
        "INSERT OR IGNORE INTO collection_deferred "
        "(canonical_id, museum_code, stream, art_type, century_bucket, region, blocked_by, "
        "candidate_json, decision_json, deferred_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            cand.row["canonical_id"],
            cand.row["museum_code"],
            stream,
            decision.art_type or "other",
            century_b,
            region,
            blocked_by,
            _serialize_candidate(cand),
            _serialize_decision(decision),
            utc_now(),
        ),
    )


def _drain_deferred(
    conn: sqlite3.Connection,
    config: CollectConfig,
    quotas: QuotaTracker,
    *,
    run_id: str,
    stats: Counter,
    by_source: dict[str, Counter],
    by_type: Counter,
    by_century: Counter,
    by_region: Counter,
    timing: Counter,
) -> None:
    """Drain eligible previously-deferred candidates before fetching any new pages."""
    rows = conn.execute(
        "SELECT canonical_id, museum_code, stream, art_type, century_bucket, region, candidate_json, decision_json "
        "FROM collection_deferred ORDER BY deferred_at, canonical_id"
    ).fetchall()
    if not rows:
        return
    drained_ids: list[str] = []
    with conn:
        for cid, museum_code, stream_id, art_type, cent_b, reg, cand_json, dec_json in rows:
            if config.sources and museum_code not in config.sources:
                continue
            budget = config.budgets.get(museum_code)
            if budget is None:
                continue
            cand = _deserialize_candidate(cand_json)
            decision = _deserialize_decision(dec_json)
            dedup_key = _make_dedup_key(cand.row.get("artist_name") or "", cand.row.get("title") or "")
            kind, other = _duplicate_reason(conn, cand.row, dedup_key)
            if kind == "duplicate":
                conn.execute("DELETE FROM collection_deferred WHERE canonical_id=?", (cid,))
                stats["duplicates"] += 1
                continue
            if stats["accepted"] >= config.target:
                break
            src = by_source[museum_code]
            if src["accepted"] >= budget.max_accepted:
                continue
            if quotas.check(museum=museum_code, art_type=art_type, century_b=cent_b, region=reg) is not None:
                continue
            if kind == "possible":
                tag = f"possible_match:{other}"
                if tag not in decision.reasons:
                    decision.reasons.append(tag)
            t2 = time.perf_counter()
            write_candidate(conn, cand, decision, stream=stream_id, run_id=run_id)
            timing["db_write_s"] += time.perf_counter() - t2
            conn.execute("DELETE FROM collection_deferred WHERE canonical_id=?", (cid,))
            conn.execute(
                "UPDATE collection_source_state SET accepted=accepted+1, last_run_id=?, updated_at=? WHERE stream=?",
                (run_id, utc_now(), stream_id),
            )
            quotas.record(museum=museum_code, art_type=art_type, century_b=cent_b, region=reg)
            stats["accepted"] += 1
            stats["deferred_drained"] += 1
            stats[f"class:{decision.quality_class}"] += 1
            src["accepted"] += 1
            by_type[decision.art_type] += 1
            by_century[cent_b] += 1
            by_region[reg] += 1
            drained_ids.append(cid)
        refresh_fts(conn, drained_ids)


def collect(
    conn: sqlite3.Connection,
    config: CollectConfig,
    *,
    client: PoliteClient | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    fetchers: Mapping[str, Callable[..., Any]] | None = None,
    streams: Sequence[Stream] = STREAMS,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> dict[str, Any]:
    client = client or PoliteClient()
    fetchers = fetchers or FETCHERS
    comp = library_composition(conn)
    quotas = QuotaTracker(config, comp)
    run_id = start_run(
        conn,
        "collect",
        {
            "target": config.target,
            "sources": config.sources,
            "max_source_share": config.max_source_share,
            "max_type_share": config.max_type_share,
            "max_century_share": config.max_century_share,
            "max_region_share": config.max_region_share,
            "cumulative_quotas": config.cumulative_quotas,
            "overrepresented_floor_share": config.overrepresented_floor_share,
        },
    )
    t_start = time.perf_counter()
    timing = Counter()
    stats: Counter = Counter()
    by_source: dict[str, Counter] = defaultdict(Counter)
    by_type: Counter = Counter()
    by_century: Counter = Counter()
    by_region: Counter = Counter()
    stream_fetches: Counter = Counter()
    stream_empty: Counter = Counter()
    stream_saturated: Counter = Counter()
    status = "completed"

    active: list[Stream] = []
    for s in streams:
        if config.sources and s.source not in config.sources:
            continue
        st = load_state(conn, s)
        if st["status"] == "exhausted" and s.page_size > 0:
            continue
        if st["status"] == "unavailable" and s.page_size > 0:
            # Re-check with an empty probe: a local bulk file or an API key may have arrived since.
            try:
                fetchers[s.source](client, {}, segment=s.segment, page_size=0)
            except SourceUnavailable as why:
                _set_status(conn, s, "unavailable", str(why))
                continue
            _set_status(conn, s, "active", None)
            stats["streams_reactivated"] += 1
        if st["paused_until"] and st["paused_until"] > now().strftime("%Y-%m-%dT%H:%M:%SZ"):
            stats["streams_paused"] += 1
            continue
        if s.page_size <= 0 or s.source not in config.budgets:
            try:
                fetchers[s.source](client, {}, segment=s.segment, page_size=0)
            except SourceUnavailable as why:
                _set_status(conn, s, "unavailable", str(why))
            continue
        active.append(s)
    conn.commit()
    stream_order = {s.stream_id: idx for idx, s in enumerate(active)}

    try:
        _drain_deferred(
            conn,
            config,
            quotas,
            run_id=run_id,
            stats=stats,
            by_source=by_source,
            by_type=by_type,
            by_century=by_century,
            by_region=by_region,
            timing=timing,
        )
        while active and stats["accepted"] < config.target:
            # Drop streams whose source budget, museum quota, or dominant art-type quota is exhausted.
            eligible: list[Stream] = []
            for s in active:
                budget = config.budgets[s.source]
                src = by_source[s.source]
                if (
                    src["accepted"] >= budget.max_accepted
                    or quotas.remaining("museum", s.source) <= 0
                    or (budget.max_requests and src["requests"] >= budget.max_requests)
                    or (s.art_type and quotas.remaining("art_type", s.art_type) <= 0)
                    or (s.region_hint and quotas.remaining("region", s.region_hint) <= 0)
                ):
                    continue
                eligible.append(s)
            active = eligible
            if not active:
                break
            if should_stop():
                status = "stopped"
                raise StopIteration
            if config.max_runtime_s and time.perf_counter() - t_start > config.max_runtime_s:
                status = "time_budget"
                raise StopIteration

            # Pick the most underrepresented eligible stream; ties break deterministically by STREAMS order.
            s = max(
                active,
                key=lambda strm: (
                    quotas.stream_priority(
                        strm,
                        fetches=stream_fetches[strm.stream_id],
                        empty_fetches=stream_empty[strm.stream_id],
                    ),
                    -stream_order[strm.stream_id],
                ),
            )
            budget = config.budgets[s.source]
            src = by_source[s.source]
            st = load_state(conn, s)
            req0 = client.requests
            t0 = time.perf_counter()
            page = None
            blocked: SourceBlocked | None = None
            try:
                room = min(
                    budget.max_accepted - src["accepted"],
                    quotas.remaining("museum", s.source),
                    config.target - stats["accepted"],
                )
                if s.art_type:
                    room = min(room, quotas.remaining("art_type", s.art_type))
                if s.art_type is not None:
                    size = max(1, min(s.page_size, room))
                else:
                    size = max(5, min(s.page_size, room * 2))
                page = fetchers[s.source](client, st["cursor"], segment=s.segment, page_size=size)
            except SourceBlocked as error:
                blocked = error
                page = getattr(error, "partial", None)
            except SourceUnavailable as why:
                _set_status(conn, s, "unavailable", str(why))
                conn.commit()
                active.remove(s)
                continue
            timing["fetch_s"] += time.perf_counter() - t0
            used = client.requests - req0
            src["requests"] += used
            stats["requests"] += used
            stream_fetches[s.stream_id] += 1

            t1 = time.perf_counter()
            with conn:  # one transaction: rows + cursor
                counts = Counter()
                page_ids: list[str] = []
                if page is not None:
                    for cand in page.candidates:
                        decision = classify_candidate(cand)
                        if not decision.accepted:
                            counts["rejected"] += 1
                            stats[decision.quality_class] += 1
                            continue
                        dedup_key = _make_dedup_key(cand.row.get("artist_name") or "", cand.row.get("title") or "")
                        kind, other = _duplicate_reason(conn, cand.row, dedup_key)
                        if kind == "duplicate":
                            counts["duplicates"] += 1
                            stats["duplicates"] += 1
                            continue
                        vals = row_values(cand, decision)
                        cent_b = century_bucket(vals.get("century"))
                        reg = normalize_region(vals.get("region"))
                        blocked_by: str | None = None
                        if stats["accepted"] >= config.target:
                            blocked_by = "target"
                        elif src["accepted"] >= budget.max_accepted:
                            blocked_by = f"budget:{s.source}"
                        else:
                            blocked_by = quotas.check(
                                museum=cand.row["museum_code"],
                                art_type=decision.art_type or "other",
                                century_b=cent_b,
                                region=reg,
                            )
                        if blocked_by is not None:
                            _defer_candidate(
                                conn,
                                cand,
                                decision,
                                stream=s.stream_id,
                                century_b=cent_b,
                                region=reg,
                                blocked_by=blocked_by,
                            )
                            counts["deferred"] += 1
                            stats["deferred"] += 1
                            stats[f"deferred:{blocked_by}"] += 1
                            continue
                        if kind == "possible":
                            decision.reasons.append(f"possible_match:{other}")
                        t2 = time.perf_counter()
                        write_candidate(conn, cand, decision, stream=s.stream_id, run_id=run_id)
                        timing["db_write_s"] += time.perf_counter() - t2
                        quotas.record(
                            museum=cand.row["museum_code"],
                            art_type=decision.art_type or "other",
                            century_b=cent_b,
                            region=reg,
                        )
                        counts["accepted"] += 1
                        stats["accepted"] += 1
                        stats[f"class:{decision.quality_class}"] += 1
                        src["accepted"] += 1
                        by_type[decision.art_type] += 1
                        by_century[cent_b] += 1
                        by_region[reg] += 1
                        page_ids.append(cand.row["canonical_id"])
                    refresh_fts(conn, page_ids)
                    scanned = page.scanned
                    stats["scanned"] += scanned
                    src["scanned"] += scanned
                    counts["scanned"] = scanned
                    conn.execute(
                        "UPDATE collection_source_state SET cursor_json=?, last_success_at=?, last_run_id=?, "
                        "scanned=scanned+?, accepted=accepted+?, duplicates=duplicates+?, rejected=rejected+?, "
                        "requests=requests+?, updated_at=? WHERE stream=?",
                        (json.dumps(page.next_cursor), utc_now(), run_id, counts["scanned"], counts["accepted"],
                         counts["duplicates"], counts["rejected"], used, utc_now(), s.stream_id),
                    )
                    if page.exhausted and blocked is None:
                        _set_status(conn, s, "exhausted", "source reports no further records")
                    elif blocked is None and st["status"] != "active":
                        _set_status(conn, s, "active", None)
                if blocked is not None:
                    until = (now() + pause_for(blocked.category, blocked.retry_after)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    _set_status(conn, s, "paused", f"{blocked.category} HTTP {blocked.status}", until)
                    conn.execute("UPDATE collection_source_state SET failures=failures+1 WHERE stream=?", (s.stream_id,))
                    record_failure(conn, s.stream_id, json.dumps(st["cursor"]), "collect", blocked.category,
                                   f"HTTP {blocked.status}")
                    stats[f"paused:{blocked.category}"] += 1
            timing["process_s"] += time.perf_counter() - t1

            if counts["accepted"] == 0:
                stream_empty[s.stream_id] += 1
            if counts["accepted"] == 0 and counts["deferred"] > 0:
                stream_saturated[s.stream_id] += 1
            else:
                stream_saturated[s.stream_id] = 0

            if blocked is not None or (page is not None and page.exhausted):
                active.remove(s)
                # A refusal pauses every stream of that host's source, not only this one.
                if blocked is not None and blocked.category in {"HTTP_BLOCKED", "RATE_LIMITED", "CLOUDFLARE_CHALLENGE"}:
                    for other in [o for o in active if o.source == s.source]:
                        active.remove(other)
            elif (
                config.max_saturated_pages > 0
                and stream_saturated[s.stream_id] >= config.max_saturated_pages
            ):
                active.remove(s)
                stats["streams_quota_saturated"] += 1
            elif page is None or (not page.scanned and not page.candidates):
                active.remove(s)
    except StopIteration:
        pass
    except KeyboardInterrupt:
        status = "interrupted"
    stats_out = {
        "run_id": run_id, "status": status, **dict(stats),
        "by_source": {k: dict(v) for k, v in by_source.items()}, "by_type": dict(by_type),
        "by_century": dict(by_century), "by_region": dict(by_region),
        "quotas": quotas.summary(by_source.keys() or [s.source for s in streams if s.page_size > 0]),
        "http_bytes": client.bytes, "elapsed_s": round(time.perf_counter() - t_start, 2),
        "timing_s": {k: round(v, 2) for k, v in timing.items()}, "peak_rss_mb": _rss_mb(),
    }
    finish_run(conn, run_id, status, stats_out)
    return stats_out


# ----------------------------------------------------------------------------- line 2: verify


# Image hosts of the collected museums (registrable domains; subdomains match). Probing anything else is refused.
IMAGE_HOST_ALLOWLIST = ("artic.edu", "artsmia.org", "clevelandart.org", "metmuseum.org", "micr.io", "nga.gov",
                        "rijksmuseum.nl", "smk.dk", "thewalters.org")


def _is_local_host(host: str) -> bool:
    import ipaddress
    if host.lower() in {"localhost"} or host.lower().endswith((".local", ".localhost", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not ip.is_global


def _host_allowed(host: str, resolve: Callable[[str], list[str]] | None = None,
                  hosts: tuple[str, ...] | None = None) -> bool:
    """Allowlisted museum host whose every resolved address is public (blocks DNS names pointing inward).

    Raises ``OSError`` when an allowlisted host does not resolve: that says nothing about the address.
    """
    host = str(host or "").lower().rstrip(".")
    if not host or _is_local_host(host):
        return False
    if not any(host == d or host.endswith("." + d) for d in (IMAGE_HOST_ALLOWLIST if hosts is None else hosts)):
        return False
    addresses = (resolve or _resolve_host)(host)
    return bool(addresses) and not any(_is_local_host(a) for a in addresses)


def _resolve_host(host: str) -> list[str]:
    import socket
    return sorted({info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})


def probe_image(url: str, *, session: requests.Session | None = None, max_bytes: int = 262_144,
                resolve: Callable[[str], list[str]] | None = None, ranged: bool = True,
                timeout: float | tuple[float, float] = 20, hosts: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Read of the image head: status, MIME and real pixel size. Nothing is stored.

    ``ranged`` asks for the first ``max_bytes`` only (200 or 206 accepted). ``ranged=False``
    sends a plain GET, so the caller can require a 200; the stream is still closed after the
    header bytes, never downloaded in full. ``hosts`` replaces ``IMAGE_HOST_ALLOWLIST`` for this call.
    """
    from PIL import ImageFile

    sess = session or requests.Session()
    resp = None
    for _hop in range(4):  # follow redirects by hand so every hop is checked
        parsed = urlparse(str(url or ""))
        try:
            allowed = parsed.scheme == "https" and _host_allowed(parsed.hostname or "", resolve, hosts)
        except OSError:  # no network or no DNS: the work must stay readable on a later night
            return {"ok": False, "reason": "dns_lookup_failed", "transient": True, "bytes": 0, "status": None}
        if not allowed:
            if resp is not None:
                resp.close()
            return {"ok": False, "reason": "url_not_allowed", "transient": False, "bytes": 0, "status": None}
        base = {"User-Agent": USER_AGENT, **({"Range": f"bytes=0-{max_bytes - 1}"} if ranged else {})}
        headers = aic_request_headers(url, base)
        try:
            resp = sess.get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
        except requests.RequestException as error:
            return {"ok": False, "reason": f"net_{type(error).__name__}", "transient": True, "bytes": 0}
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            url = requests.compat.urljoin(url, resp.headers["location"])
            resp.close()
            continue
        break
    try:
        if resp.status_code not in (200, 206):
            transient = resp.status_code in (429, 500, 502, 503, 504, 520, 521, 522, 523, 524)
            retry = str(resp.headers.get("Retry-After") or "").strip()
            return {"ok": False, "reason": f"http_{resp.status_code}", "transient": transient, "bytes": 0,
                    "status": resp.status_code, "retry_after": float(retry) if retry.isdigit() else None}
        ctype = str(resp.headers.get("content-type") or "").lower()
        if ctype and "image" not in ctype and "octet-stream" not in ctype:
            return {"ok": False, "reason": "non_image_mime", "transient": False, "bytes": 0}
        parser = ImageFile.Parser()
        read = 0
        for chunk in resp.iter_content(16_384):
            read += len(chunk)
            parser.feed(chunk)
            if parser.image is not None or read >= max_bytes:
                break
        size = parser.image.size if parser.image is not None else None
        return {"ok": True, "reason": "ok", "transient": False, "bytes": read, "status": resp.status_code,
                "width": size[0] if size else None, "height": size[1] if size else None}
    except Exception as error:  # corrupt stream or decoder error
        return {"ok": False, "reason": f"decode_{type(error).__name__}", "transient": False, "bytes": 0}
    finally:
        resp.close()


VERIFY_HOST_INTERVAL = {"www.artic.edu": 1.1}
DEFAULT_HOST_INTERVAL = 0.5
# A 403 speaks for one work: AIC served 14 of 14 other works in the same minute as two it refused (December
# 2026). Only a run of them speaks for the host. Mia refuses about half of its works, so three in a row (the
# download limit in src/aic_image_policy.py) would stop it after about ten works; ten in a row take over a
# thousand on average, and then the rest of the museum waits one night.
HOST_403_LIMIT = 10
MAX_HOST_FAILURES = 5  # transient failures in a row (timeouts, no DNS, 5xx) before a run leaves a host alone
# When each work last answered 403. The steps read these works after every never-tried one, so a refused work
# waits at the back and holds nobody up.
LAST_403_SQL = ("(SELECT item_ref, MAX(last_at) AS last_403 FROM collection_failures "
                "WHERE category = 'http_403' GROUP BY item_ref)")


class HostRefusals:
    """Tells a host that refuses us from a host that refuses single works, within one run."""

    def __init__(self) -> None:
        self.streak: Counter = Counter()

    def refused(self, host: str, result: Mapping[str, Any]) -> bool:
        """True when ``host`` must not be asked again in this run: a 429, a 403 for a whole Commons API batch
        (marked transient), or ``HOST_403_LIMIT`` works in a row with a 403."""
        status = result.get("status")
        if status == 429 or (status == 403 and result.get("transient")):
            return True
        if status == 403:
            self.streak[host] += 1
        elif not result.get("transient"):
            self.streak[host] = 0
        return self.streak[host] >= HOST_403_LIMIT


def _official_facts_from_cache(conn: sqlite3.Connection, cid: str, museum: str) -> int | None:
    """Extract official facts from the record stored at collection time (no network)."""
    extractor = ae.OFFICIAL_EXTRACTORS.get(museum)
    cached = ae.get_raw(conn, cid, f"museum:{museum}")
    if extractor is None or cached is None or cached[0] != "ok" or not cached[1]:
        return None
    ref = conn.execute("SELECT source_ref FROM artwork_source_records WHERE canonical_id=? AND source=?",
                       (cid, f"museum:{museum}")).fetchone()[0]
    facts, ids = extractor(cached[1])
    count = ae.replace_facts(conn, cid, f"museum:{museum}", facts, source_ref=ref)
    for scheme, value, method in ids:
        ae.upsert_identifier(conn, cid, scheme, value, source=f"museum:{museum}", match_method=method,
                             confidence="high", status="source_asserted")
    return count


# Verification order by value for the feed (owner decision 2026-12-13): paintings first, prints late,
# medals, coins and bound volumes last. Nothing is excluded; a lower tier only waits longer.
_VERIFY_TIER_SQL = """
    CASE
        WHEN lower(COALESCE(n.classification, '')) LIKE '%medal%' OR lower(COALESCE(n.classification, '')) LIKE '%plaquette%'
          OR lower(COALESCE(n.classification, '')) LIKE '%coin%' OR lower(COALESCE(n.classification, '')) LIKE '%volume%'
          OR c.art_type IS NULL OR c.art_type = '' THEN 3
        WHEN c.art_type IN ('painting', 'watercolor', 'miniature', 'manuscript_illumination') THEN 0
        WHEN c.art_type IN ('drawing', 'sculpture', 'photograph') THEN 1
        WHEN c.art_type = 'print' THEN 2
        ELSE 3
    END"""


# Collected Wikidata paintings with clean metadata are judged by the promotion wikidata phase (Commons API
# sizes in batches, the 2560 landscape request), not by verify's one-by-one image downloads.
PROMOTION_OWNED_ITEMS_SQL = "c.museum_code = 'wikidata' AND c.quality_class = 'research_ready'"


def _verify_queue_sql(exclude_sources: Collection[str]) -> tuple[str, list[str]]:
    """FROM and WHERE of the works waiting for verify, and their parameters."""
    return (f"""FROM collection_items c JOIN normalized_artworks n ON n.canonical_id = c.canonical_id
            LEFT JOIN {LAST_403_SQL} f ON f.item_ref = c.canonical_id
            WHERE c.verify_status IS NULL AND c.quality_class NOT LIKE 'rejected:%'
              AND NOT ({PROMOTION_OWNED_ITEMS_SQL})
              AND c.museum_code NOT IN ({','.join('?' * len(exclude_sources))})""", sorted(exclude_sources))


def waiting_for_verification(conn: sqlite3.Connection, *, exclude_sources: Collection[str] = ()) -> int:
    """How many works verify has yet to read. Works that answered 403 are left out, because a museum can refuse
    them for good. Works of such a museum that were never asked still count."""
    queue_sql, params = _verify_queue_sql(exclude_sources)
    return int(conn.execute(f"SELECT COUNT(*) {queue_sql} AND f.last_403 IS NULL", params).fetchone()[0])


def select_for_verification(conn: sqlite3.Connection, limit: int, *,
                            exclude_sources: Collection[str] = ()) -> list[dict[str, Any]]:
    """Highest value tier first (see _VERIFY_TIER_SQL); within a tier, round-robin across museums so one
    source never fills the verification budget. Works that answered 403 before come after all others."""
    queue_sql, params = _verify_queue_sql(exclude_sources)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        f"""
        SELECT * FROM (
            SELECT c.canonical_id, c.museum_code, c.quality_class, c.art_type, n.image_url, n.image_width,
                   n.image_height, n.image_license, n.rights_state, n.curator_score, n.source_object_id,
                   n.title, n.artist_name, n.creation_date, n.subjects_json, n.classification,
                   n.dedup_key, c.reasons_json,
                   {_VERIFY_TIER_SQL} AS tier, f.last_403,
                   ROW_NUMBER() OVER (PARTITION BY {_VERIFY_TIER_SQL}, c.museum_code, f.last_403 IS NOT NULL
                                      ORDER BY f.last_403, c.collected_at, c.canonical_id) AS rn
            {queue_sql}
        ) ORDER BY last_403 IS NOT NULL, tier, rn, museum_code LIMIT ?
        """,
        (*params, limit),
    ).fetchall()
    conn.row_factory = None
    return [dict(r) for r in rows]


def publish_ready_keys(conn: sqlite3.Connection) -> dict[str, str]:
    """dedup_key -> the publish_ready work that holds it. Verify and promote let one work per key through."""
    return dict(conn.execute("SELECT dedup_key, canonical_id FROM normalized_artworks "
                             "WHERE archive_tier = 'publish_ready' AND COALESCE(dedup_key, '') != ''"))


def _current_reasons(row: Mapping[str, Any]) -> list[str]:
    """The reasons stored at collection, with the date judged again: the backlog was collected under older rules."""
    stored = json.loads(row["reasons_json"] or "[]")
    gaps = date_gaps(row["creation_date"], row["art_type"])
    if row["quality_class"] != "research_ready" and all(r.startswith("editorial:") for r in stored):
        gaps.append("marked_without_reason")  # nothing says what to settle, so a person still has to look
    return [r for r in stored if r not in DATE_GAPS or r in gaps] + [g for g in gaps if g not in stored]


def museum_record(conn: sqlite3.Connection, cid: str, museum: str) -> Any:
    """The museum's own record of a work as stored, or None."""
    for source in (f"museum:{museum}", f"collect:{museum}"):
        if (cached := ae.get_raw(conn, cid, source)) and cached[1]:
            return cached[1]
    return None


def verify(
    conn: sqlite3.Connection,
    *,
    limit: int = 1000,
    with_wikidata: bool = True,
    should_stop: Callable[[], bool] = lambda: False,
    probe: Callable[[str], dict[str, Any]] | None = None,
    enrich_official: Callable[[sqlite3.Connection, list[dict[str, Any]], Counter], None] | None = None,
    enrich_wikidata: Callable[[sqlite3.Connection, list[dict[str, Any]], Counter], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    exclude_sources: Collection[str] = (),
    max_runtime_s: float | None = None,
    max_host_failures: int = MAX_HOST_FAILURES,
    ask_creators: Callable[[str], list[dict[str, Any]] | None] | None = None,
) -> dict[str, Any]:
    """Judge up to ``limit`` waiting works by their image. A host that refuses us, or fails ``max_host_failures``
    times in a row, is left alone for the rest of the run; its works keep waiting for a later one.

    ``ask_creators``: makers of a Cleveland work whose stored record cannot tell "follower of" (``cleveland_creators``)."""
    run_id = start_run(conn, "verify", {"limit": limit, "with_wikidata": with_wikidata,
                                        "exclude_sources": sorted(exclude_sources), "max_runtime_s": max_runtime_s})
    t_start = time.perf_counter()
    session = requests.Session()
    probe = probe or (lambda url: probe_image(url, session=session))
    ask_creators = ask_creators or (lambda oid: cleveland_creators(oid, session=session))
    rows = select_for_verification(conn, limit, exclude_sources=exclude_sources)
    stats: Counter = Counter()
    timing = Counter()
    last_hit: dict[str, float] = {}
    refused_hosts: set[str] = set()
    paused_hosts: set[str] = set()
    failures: Counter = Counter()
    refusals = HostRefusals()
    done: list[str] = []
    published = publish_ready_keys(conn)
    status = "completed"
    t0 = time.perf_counter()
    for r in rows:
        if should_stop():
            status = "stopped"
            break
        if max_runtime_s and time.perf_counter() - t_start > max_runtime_s:
            status = "time_budget"
            break
        url = r["image_url"]
        host = requests.utils.urlparse(url).netloc.lower()
        if host in refused_hosts:
            stats["skipped_refused_host"] += 1
            continue
        if host in paused_hosts:
            stats["skipped_paused_host"] += 1
            continue
        record = museum_record(conn, r["canonical_id"], r["museum_code"])
        if r["museum_code"] == "cleveland" and isinstance(record, dict) and museum_qualifier("cleveland", record) is None:
            if failures["creators"] >= max_host_failures:
                stats["skipped_creators_unanswered"] += 1
                continue
            try:
                creators = ask_creators(r["source_object_id"])
            except (requests.RequestException, ValueError) as error:  # no verdict without the museum's own words
                failures["creators"] += 1
                record_failure(conn, "verify:cleveland", r["canonical_id"], "verify", f"creators_{type(error).__name__}")
                stats["transient_failures"] += 1
                continue
            failures["creators"] = 0
            if creators is not None:
                record = {**record, "creators": creators}
                with conn:
                    conn.execute("UPDATE artwork_source_records SET payload_json=? WHERE canonical_id=? AND source=?",
                                 (json.dumps(record, ensure_ascii=False), r["canonical_id"], "museum:cleveland"))
        gap = VERIFY_HOST_INTERVAL.get(host, DEFAULT_HOST_INTERVAL) - (time.monotonic() - last_hit.get(host, 0.0))
        if gap > 0:
            sleep(gap)
        last_hit[host] = time.monotonic()
        result = probe(url)
        stats["image_requests"] += 1
        stats["image_bytes"] += int(result.get("bytes") or 0)
        reasons: list[str] = []
        cid = r["canonical_id"]
        refused = refusals.refused(host, result)
        failures[host] = failures[host] + 1 if not result["ok"] and result.get("transient") else 0
        if not result["ok"]:
            if result.get("status") in (403, 429):
                record_failure(conn, f"verify:{r['museum_code']}", cid, "verify", f"http_{result.get('status')}")
                if refused:
                    refused_hosts.add(host)  # never push past a refusal; retry in a later run
                    stats[f"host_refused:{host}"] += 1
                else:
                    stats[f"forbidden_works:{host}"] += 1
                continue
            if result.get("transient"):
                record_failure(conn, f"verify:{r['museum_code']}", cid, "verify", result["reason"])
                stats["transient_failures"] += 1
                if failures[host] >= max_host_failures:
                    paused_hosts.add(host)
                    stats[f"host_paused:{host}"] += 1
                continue
            with conn:
                conn.execute(
                    "UPDATE normalized_artworks SET archive_tier='broken_image', image_verified_status='failed' "
                    "WHERE canonical_id=? AND canonical_id IN (SELECT canonical_id FROM collection_items)", (cid,))
                conn.execute("UPDATE collection_items SET verify_status='broken_image', verify_reasons_json=?, verified_at=? "
                             "WHERE canonical_id=?", (json.dumps([result["reason"]]), utc_now(), cid))
            stats["verify:broken_image"] += 1
            done.append(cid)
            continue
        src_w, src_h = r["image_width"], r["image_height"]
        # The publish gate trusts the measured size; the source's claim is only a fallback.
        w = result.get("width") or src_w
        h = result.get("height") or src_h
        short = min(w, h) if w and h else None
        if short is None:
            reasons.append("resolution_unknown")
        elif short < PUBLISH_MIN_SHORT_EDGE:
            reasons.append(f"below_{PUBLISH_MIN_SHORT_EDGE}px")
        if r["image_license"] not in OPEN_LICENSES or r["rights_state"] != "verified_open_usable":
            reasons.append("license_not_open")
        if r["museum_code"] == "wikidata":
            reasons.append("commons_licence_unchecked")  # only the wikidata phase of promote reads the file licence
        twin = published.get(r["dedup_key"] or "")
        if twin and twin != cid:
            reasons.append(f"duplicate_of:{twin}")
        metadata = _current_reasons(r)
        unsettled = bool(metadata_gaps(metadata))
        if unsettled:
            reasons.append("metadata_needs_verification")
        attribution = attribution_gaps(r, record)
        reasons += attribution
        publish = not reasons
        needs_check = bool(unsettled or attribution)
        verdict = "publish_ready" if publish else ("needs_verification" if needs_check else "research_only")
        with conn:
            conn.execute(
                "UPDATE normalized_artworks SET image_width=COALESCE(image_width, ?), image_height=COALESCE(image_height, ?), "
                "aspect_ratio=COALESCE(aspect_ratio, ?), image_verified_status='verified_ok', archive_tier=? "
                "WHERE canonical_id=? AND canonical_id IN (SELECT canonical_id FROM collection_items)",
                (w, h, round(w / h, 3) if w and h else None, "publish_ready" if publish else "research_only", cid),
            )
            conn.execute("UPDATE collection_items SET quality_class=?, reasons_json=?, verify_status=?, "
                         "verify_reasons_json=?, verified_at=?, verified_short_edge=? WHERE canonical_id=?",
                         ("needs_verification" if unsettled else "research_ready", json.dumps(metadata), verdict,
                          json.dumps(reasons), utc_now(), short, cid))
        if publish and r["dedup_key"]:
            published[r["dedup_key"]] = cid
        stats[f"verify:{verdict}"] += 1
        done.append(cid)
    timing["image_check_s"] = time.perf_counter() - t0

    # Enrichment through the existing Museum Research Engine stage 2.
    t1 = time.perf_counter()
    scope = [r for r in rows if r["canonical_id"] in set(done)]
    need_fetch: list[dict[str, Any]] = []
    with conn:
        for r in scope:
            n = _official_facts_from_cache(conn, r["canonical_id"], r["museum_code"])
            if n is None:
                if r["museum_code"] in ae.OFFICIAL_EXTRACTORS:
                    need_fetch.append(r)
                else:
                    stats[f"no_official_extractor:{r['museum_code']}"] += 1
            else:
                stats["facts_official_cached"] += n
    if need_fetch and enrich_official is not None and not should_stop():
        enrich_official(conn, need_fetch, stats)
    if with_wikidata and scope and enrich_wikidata is not None and not should_stop():
        enrich_wikidata(conn, scope, stats)
    with conn:
        refresh_fts(conn, done)
    timing["enrichment_s"] = time.perf_counter() - t1
    out = {"run_id": run_id, "status": status, "selected": len(rows), "verified": len(done), **dict(stats),
           "elapsed_s": round(time.perf_counter() - t_start, 2), "timing_s": {k: round(v, 2) for k, v in timing.items()},
           "peak_rss_mb": _rss_mb()}
    finish_run(conn, run_id, status, out)
    return out


# ----------------------------------------------------------------------------- integrity & merge

BASELINE_TABLES: dict[str, str] = {
    "normalized_artworks": "canonical_id",
    "artwork_facts": "canonical_id, field, value, source",
    "artwork_identifiers": "canonical_id, scheme, value, source",
    "artwork_source_records": "canonical_id, source",
}


# Line 2 measures image size when the source omits it; renormalize must not mistake that for a metadata change.
_MEASURED_COLS = ("image_width", "image_height", "aspect_ratio")
_RENORMALIZE_COLS = tuple(c for c in _INSERT_COLS
                          if c not in {"canonical_id", "archive_tier", "image_verified_status", *_MEASURED_COLS})
_MEASURED_SET = ", ".join(f"{c}=COALESCE({c}, ?)" for c in _MEASURED_COLS)


def _normalize_raw(museum: str, payload: Mapping[str, Any]) -> Candidate | None:
    from types import SimpleNamespace

    from src import library_collectors as lc
    if museum == "rijksmuseum":
        fields = dict(payload)
        fields.setdefault("is_public_domain", True)  # line 1 only stores public-domain records
        return lc.normalize_rijks(SimpleNamespace(**fields))
    fn = {"cleveland": lc.normalize_cleveland, "smk": lc.normalize_smk, "aic": lc.normalize_aic,
          "met": lc.normalize_met, "walters": lc.normalize_walters}.get(museum)
    return fn(payload) if fn else None


def renormalize(conn: sqlite3.Connection) -> dict[str, int]:
    """Rebuild collection-owned rows from the raw records stored at collection time.

    Only ids listed in collection_items are touched. A record the current rules reject is
    moved to archive_tier='low_quality_excluded' (never deleted). A record whose metadata
    changed loses any earlier line 2 verdict and must be verified again.
    """
    stats = {"checked": 0, "changed": 0, "now_rejected": 0, "unchanged": 0, "no_raw": 0}
    items = conn.execute("SELECT canonical_id, museum_code FROM collection_items ORDER BY canonical_id").fetchall()
    touched: list[str] = []
    for cid, museum in items:
        stats["checked"] += 1
        # The line 1 record first: line 2 may later store a different official payload under museum:<code>.
        cached = ae.get_raw(conn, cid, f"collect:{museum}") or ae.get_raw(conn, cid, f"museum:{museum}")
        cand = _normalize_raw(museum, cached[1]) if cached and cached[0] == "ok" and cached[1] else None
        if cand is None:
            stats["no_raw"] += 1
            continue
        decision = classify_candidate(cand)
        item_prev = conn.execute("SELECT reasons_json FROM collection_items WHERE canonical_id=?", (cid,)).fetchone()
        # Dedupe findings come from the collection run, not the record: keep them.
        decision.reasons += [r for r in json.loads(item_prev[0] or "[]") if r.startswith("possible_match:")]
        current = conn.execute(f"SELECT {', '.join(_RENORMALIZE_COLS)} FROM normalized_artworks WHERE canonical_id=?",
                               (cid,)).fetchone()
        values = row_values(cand, decision)
        new_vals = [values.get(c) for c in _RENORMALIZE_COLS]
        item = conn.execute("SELECT art_type, quality_class, reasons_json FROM collection_items WHERE canonical_id=?",
                            (cid,)).fetchone()
        sets = ", ".join(f"{c}=?" for c in _RENORMALIZE_COLS) + ", " + _MEASURED_SET
        measured = [values.get(c) for c in _MEASURED_COLS]
        if not decision.accepted:
            tier = conn.execute("SELECT archive_tier FROM normalized_artworks WHERE canonical_id=?", (cid,)).fetchone()
            status = conn.execute("SELECT verify_status FROM collection_items WHERE canonical_id=?", (cid,)).fetchone()[0]
            if item[1] == decision.quality_class and tier and tier[0] == "low_quality_excluded" and status == "excluded":
                stats["unchanged"] += 1
                continue
            # Kept, never deleted: excluded from every Studio and publish query, out of line 2 for good.
            conn.execute(f"UPDATE normalized_artworks SET {sets}, archive_tier='low_quality_excluded', "
                         "image_verified_status='unverified' WHERE canonical_id=?", [*new_vals, *measured, cid])
            conn.execute("UPDATE collection_items SET quality_class=?, reasons_json=?, verify_status='excluded', "
                         "verify_reasons_json=?, verified_at=NULL WHERE canonical_id=?",
                         (decision.quality_class, json.dumps(decision.reasons),
                          json.dumps([decision.quality_class]), cid))
            stats["now_rejected"] += 1
            touched.append(cid)
            continue
        meta_changed = current is not None and list(current) != new_vals
        class_changed = (item[0], item[1], item[2]) != (decision.art_type, decision.quality_class,
                                                         json.dumps(decision.reasons))
        if not (meta_changed or class_changed):
            stats["unchanged"] += 1
            continue
        conn.execute(f"UPDATE normalized_artworks SET {sets}, archive_tier='research_only', "
                     "image_verified_status='unverified' WHERE canonical_id=?", [*new_vals, *measured, cid])
        conn.execute("UPDATE collection_items SET art_type=?, quality_class=?, reasons_json=?, curator_score=?, "
                     "verify_status=NULL, verify_reasons_json=NULL, verified_at=NULL WHERE canonical_id=?",
                     (decision.art_type, decision.quality_class, json.dumps(decision.reasons), decision.score, cid))
        stats["changed"] += 1
        touched.append(cid)
    # Older verdicts let both works of a pair stay publish_ready: the one named as the twin is checked again.
    twins = [r[0] for r in conn.execute(
        "SELECT a.canonical_id FROM collection_items a JOIN normalized_artworks na ON na.canonical_id = a.canonical_id "
        "WHERE a.verify_status='publish_ready' AND EXISTS (SELECT 1 FROM normalized_artworks nb "
        "JOIN collection_items b ON b.canonical_id = nb.canonical_id "
        "WHERE nb.dedup_key = na.dedup_key AND nb.archive_tier='publish_ready' "
        "AND b.reasons_json LIKE '%\"possible_match:' || a.canonical_id || '\"%')")]
    for cid in twins:
        conn.execute("UPDATE normalized_artworks SET archive_tier='research_only' WHERE canonical_id=?", (cid,))
        conn.execute("UPDATE collection_items SET verify_status=NULL, verify_reasons_json=NULL, verified_at=NULL "
                     "WHERE canonical_id=?", (cid,))
    stats["twin_reverify"] = len(twins)
    touched += twins
    refresh_fts(conn, touched)
    conn.commit()
    return stats


def baseline_digest(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Row count and SHA-256 of every pre-existing row (rows not created by collection)."""
    has_items = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_items'").fetchone())
    owned = "SELECT canonical_id FROM collection_items" if has_items else "SELECT NULL WHERE 0"
    out: dict[str, dict[str, Any]] = {}
    for table, order in BASELINE_TABLES.items():
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            continue
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        # Every column is hashed, timestamps included: no pre-existing row may change at all.
        sql = f"SELECT {', '.join(cols)} FROM {table} WHERE canonical_id NOT IN ({owned}) ORDER BY {order}"
        h = hashlib.sha256()
        n = 0
        for row in conn.execute(sql):
            h.update(json.dumps(row, ensure_ascii=False, default=str).encode())
            n += 1
        out[table] = {"rows": n, "sha256": h.hexdigest()}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='vocabulary_terms'").fetchone():
        h = hashlib.sha256()
        n = 0
        for row in conn.execute("SELECT * FROM vocabulary_terms ORDER BY scheme, term_id"):
            h.update(json.dumps(row, ensure_ascii=False, default=str).encode())
            n += 1
        out["vocabulary_terms"] = {"rows": n, "sha256": h.hexdigest()}
    return out


def compare_baseline(before: Mapping[str, Mapping[str, Any]], after: Mapping[str, Mapping[str, Any]]) -> list[str]:
    problems = []
    for table, info in before.items():
        if table == "vocabulary_terms":
            if after.get(table, {}).get("rows", 0) < info["rows"]:
                problems.append(f"{table}: rows decreased")
            continue
        if after.get(table) != info:
            problems.append(f"{table}: pre-existing rows changed ({info} -> {after.get(table)})")
    return problems


def vocabulary_unchanged(base: sqlite3.Connection, other: sqlite3.Connection) -> bool:
    if not base.execute("SELECT 1 FROM sqlite_master WHERE name='vocabulary_terms'").fetchone():
        return True
    if not other.execute("SELECT 1 FROM sqlite_master WHERE name='vocabulary_terms'").fetchone():
        return base.execute("SELECT COUNT(*) FROM vocabulary_terms").fetchone()[0] == 0
    old = dict(((r[0], r[1]), r[2:]) for r in base.execute("SELECT scheme, term_id, label_en, payload_json FROM vocabulary_terms"))
    for (scheme, term), vals in old.items():
        row = other.execute("SELECT label_en, payload_json FROM vocabulary_terms WHERE scheme=? AND term_id=?",
                            (scheme, term)).fetchone()
        if row is None or tuple(row) != tuple(vals):
            return False
    return True


def check_integrity(baseline_path: Path, db_path: Path) -> dict[str, Any]:
    """Compare db_path against baseline_path strictly read-only (never modifies either file)."""
    base = open_readonly(baseline_path)
    other = open_readonly(db_path)
    try:
        before, after = baseline_digest(base), baseline_digest(other)
        problems = compare_baseline(before, after)
        if not vocabulary_unchanged(base, other):
            problems.append("vocabulary_terms: an existing term changed")
        orphan = (
            other.execute(
                "SELECT COUNT(*) FROM collection_items "
                "WHERE canonical_id NOT IN (SELECT canonical_id FROM normalized_artworks)"
            ).fetchone()[0]
            if other.execute("SELECT 1 FROM sqlite_master WHERE name='collection_items'").fetchone()
            else 0
        )
        if orphan:
            problems.append(f"collection_items without library row: {orphan}")
        if other.execute("SELECT 1 FROM sqlite_master WHERE name='artworks_fts'").fetchone():
            fts_missing = other.execute(
                "SELECT COUNT(*) FROM normalized_artworks "
                "WHERE canonical_id NOT IN (SELECT canonical_id FROM artworks_fts)"
            ).fetchone()[0]
            if fts_missing:
                problems.append(f"rows missing from search index: {fts_missing}")
        else:
            problems.append("artworks_fts table missing")
        dup = other.execute(
            "SELECT COUNT(*) FROM (SELECT museum_code, source_object_id FROM normalized_artworks "
            "GROUP BY 1,2 HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        dup_base = base.execute(
            "SELECT COUNT(*) FROM (SELECT museum_code, source_object_id FROM normalized_artworks "
            "GROUP BY 1,2 HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        if dup > dup_base:
            problems.append(f"new duplicate source records: {dup - dup_base}")
        totals = {
            "baseline_rows": base.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0],
            "rows": other.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0],
        }
    finally:
        base.close()
        other.close()
    return {"ok": not problems, "problems": problems, "baseline": before, "checked": after, **totals}


def migrate_aic_cursor(
    conn: sqlite3.Connection,
    *,
    offset: int,
    limit: int = AIC_API_PAGE_SIZE,
    stream: str = "aic:all",
    apply: bool = False,
    diff_csv: Path | None = None,
) -> dict[str, Any]:
    """Explicit, logged, idempotent migration of a legacy AIC page cursor to an offset cursor.

    Superseded for collection: fetch_aic now pages by id (keyset) and restarts any legacy
    ``page`` or ``offset`` cursor from the beginning, so no migration is needed to avoid skips.

    Rewrites ``{"page": ..., ...}`` to ``{"offset": N, "limit": <fixed>}`` only when given
    a verified non-negative ``offset`` and only when the existing cursor is still legacy
    (contains ``"page"`` and not ``"offset"``). Dry-run by default (``apply=False``).
    """
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"offset must be a non-negative integer, got {offset!r}")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    if not stream or not stream.startswith("aic:"):
        raise ValueError(f"stream must be an AIC stream (e.g. 'aic:all'), got {stream!r}")

    has_state = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_source_state'").fetchone()
    )
    row = (
        conn.execute(
            "SELECT cursor_json, status, scanned, accepted, requests, updated_at "
            "FROM collection_source_state WHERE stream=?",
            (stream,),
        ).fetchone()
        if has_state
        else None
    )
    target_cursor = {"offset": offset, "limit": limit}
    ts = utc_now()
    if row is None:
        result: dict[str, Any] = {
            "stream": stream,
            "action": "missing",
            "changed": False,
            "applied": False,
            "old_cursor": None,
            "new_cursor": target_cursor,
            "scanned": None,
            "accepted": None,
            "requests": None,
            "updated_at": None,
            "timestamp": ts,
        }
    else:
        raw_cursor, status, scanned, accepted, reqs, updated_at = row
        old_cursor = json.loads(raw_cursor or "{}")
        if old_cursor == target_cursor:
            action = "noop_already_migrated"
            changed = False
            applied = False
        elif "offset" in old_cursor or "page" not in old_cursor:
            action = "skipped_non_legacy"
            changed = False
            applied = False
        else:
            changed = True
            if apply:
                with conn:
                    conn.execute(
                        "UPDATE collection_source_state SET cursor_json=?, updated_at=? WHERE stream=?",
                        (json.dumps(target_cursor), ts, stream),
                    )
                action = "migrated"
                applied = True
                updated_at = ts
            else:
                action = "dry_run"
                applied = False
        result = {
            "stream": stream,
            "action": action,
            "changed": changed,
            "applied": applied,
            "status": status,
            "old_cursor": old_cursor,
            "new_cursor": target_cursor if changed else old_cursor,
            "scanned": scanned,
            "accepted": accepted,
            "requests": reqs,
            "updated_at": updated_at,
            "timestamp": ts,
        }
    logger.info(
        "migrate_aic_cursor stream=%s action=%s applied=%s old=%s new=%s",
        stream,
        result["action"],
        result["applied"],
        json.dumps(result["old_cursor"]),
        json.dumps(result["new_cursor"]),
    )
    if diff_csv is not None:
        diff_path = Path(diff_csv)
        diff_path.parent.mkdir(parents=True, exist_ok=True)
        with diff_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=(
                    "stream",
                    "action",
                    "changed",
                    "applied",
                    "old_cursor_json",
                    "new_cursor_json",
                    "scanned",
                    "accepted",
                    "requests",
                    "timestamp",
                ),
            )
            writer.writeheader()
            writer.writerow(
                {
                    "stream": stream,
                    "action": result["action"],
                    "changed": result["changed"],
                    "applied": result["applied"],
                    "old_cursor_json": json.dumps(result["old_cursor"], sort_keys=True),
                    "new_cursor_json": json.dumps(result["new_cursor"], sort_keys=True),
                    "scanned": result["scanned"],
                    "accepted": result["accepted"],
                    "requests": result["requests"],
                    "timestamp": ts,
                }
            )
        result["diff_csv"] = str(diff_path)
    return result


def backup_database(db_path: Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    src = open_readonly(db_path)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
    finally:
        src.close()
        dst.close()
    return target


def merge_into(prod: sqlite3.Connection, staging_path: Path) -> dict[str, int]:
    """Copy collection-owned rows from a verified staging copy into production, additively."""
    ensure_schema(prod)
    prod.execute("ATTACH DATABASE ? AS s", (str(staging_path),))
    counts: dict[str, int] = {}
    try:
        prod.execute("BEGIN IMMEDIATE")
        # Only qualified rows move; rejected ones stay in the staging copy for the record.
        prod.execute("CREATE TEMP TABLE merge_ids AS SELECT canonical_id FROM s.collection_items "
                     "WHERE quality_class NOT LIKE 'rejected:%' "
                     "AND canonical_id NOT IN (SELECT canonical_id FROM main.normalized_artworks)")
        for table in ("normalized_artworks", "artwork_facts", "artwork_identifiers", "artwork_source_records",
                      "collection_items"):
            cols = [r[1] for r in prod.execute(f"PRAGMA main.table_info({table})")]
            scols = {r[1] for r in prod.execute(f"PRAGMA s.table_info({table})")}
            use = [c for c in cols if c in scols]
            cur = prod.execute(f"INSERT INTO main.{table} ({', '.join(use)}) SELECT {', '.join(use)} FROM s.{table} "
                               "WHERE canonical_id IN (SELECT canonical_id FROM temp.merge_ids)")
            counts[table] = cur.rowcount
        counts["vocabulary_terms"] = prod.execute(
            "INSERT OR IGNORE INTO main.vocabulary_terms SELECT * FROM s.vocabulary_terms").rowcount
        prod.execute("INSERT OR IGNORE INTO main.collection_runs SELECT * FROM s.collection_runs")
        prod.execute("INSERT OR REPLACE INTO main.collection_source_state SELECT * FROM s.collection_source_state")
        prod.execute("INSERT OR REPLACE INTO main.collection_failures SELECT * FROM s.collection_failures")
        if prod.execute("SELECT 1 FROM s.sqlite_master WHERE name='collection_deferred'").fetchone():
            prod.execute(
                "INSERT OR IGNORE INTO main.collection_deferred SELECT * FROM s.collection_deferred "
                "WHERE canonical_id NOT IN (SELECT canonical_id FROM main.normalized_artworks)"
            )
            prod.execute(
                "DELETE FROM main.collection_deferred "
                "WHERE canonical_id IN (SELECT canonical_id FROM main.normalized_artworks)"
            )
        ids = [r[0] for r in prod.execute("SELECT canonical_id FROM temp.merge_ids")]
        refresh_fts(prod, ids)
        prod.execute("DROP TABLE temp.merge_ids")
        prod.commit()
    except Exception:
        prod.rollback()
        raise
    finally:
        prod.execute("DETACH DATABASE s")
    return counts


# ----------------------------------------------------------------------------- status


def status_report(conn: sqlite3.Connection) -> dict[str, Any]:
    streams = [dict(zip(("stream", "status", "detail", "paused_until", "last_success_at", "scanned", "accepted",
                         "duplicates", "rejected", "failures", "requests", "cursor"), r))
               for r in conn.execute("SELECT stream, status, status_detail, paused_until, last_success_at, scanned, "
                                     "accepted, duplicates, rejected, failures, requests, cursor_json "
                                     "FROM collection_source_state ORDER BY stream")]
    items = dict(conn.execute("SELECT quality_class, COUNT(*) FROM collection_items GROUP BY 1").fetchall())
    verified = dict(conn.execute("SELECT COALESCE(verify_status,'pending'), COUNT(*) FROM collection_items GROUP BY 1").fetchall())
    tiers = dict(conn.execute("SELECT n.archive_tier, COUNT(*) FROM collection_items c JOIN normalized_artworks n "
                              "USING (canonical_id) GROUP BY 1").fetchall())
    by_museum_type = [list(r) for r in conn.execute(
        "SELECT museum_code, art_type, COUNT(*) FROM collection_items GROUP BY 1,2 ORDER BY 1,2")]
    runs = [dict(zip(("run_id", "line", "status", "started_at", "finished_at"), r)) for r in conn.execute(
        "SELECT run_id, line, status, started_at, finished_at FROM collection_runs ORDER BY started_at DESC LIMIT 5")]
    deferred_pending = (
        conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_deferred'").fetchone()
        else 0
    )
    return {"library_total": conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0],
            "collected_total": sum(items.values()), "quality_class": items, "verify_status": verified,
            "archive_tier_of_collected": tiers, "by_museum_type": by_museum_type, "streams": streams,
            "recent_runs": runs,
            "deferred_pending": deferred_pending,
            "open_failures": conn.execute("SELECT COUNT(*) FROM collection_failures").fetchone()[0]}


# ------------------------------------------------------------------ single object
SINGLE_OBJECT_SOURCES = {"met": ("MET_OBJECT", "normalize_met")}


def add_object(conn: sqlite3.Connection, source: str, object_id: str, *, client: PoliteClient | None = None) -> dict[str, Any]:
    """Add one named museum object through the official API and the normal collection rules.

    Same normalisation, classification and write path as ``collect`` (stream
    ``single:<source>``); the row then goes through ``verify`` like any collected row.
    Refuses an object that is already in the library, not public domain, or rejected.
    """
    from src import library_collectors as collectors

    if source not in SINGLE_OBJECT_SOURCES or not str(object_id).strip().isdigit():
        raise ValueError(f"unsupported source or object id: {source} {object_id}")
    url_name, normalizer = SINGLE_OBJECT_SOURCES[source]
    object_id = str(object_id).strip()
    canonical_id = f"{source}_{object_id}"
    if conn.execute("SELECT 1 FROM normalized_artworks WHERE canonical_id=?", (canonical_id,)).fetchone():
        return {"canonical_id": canonical_id, "status": "already_present"}
    client = client or PoliteClient()
    detail = client.get_json(getattr(collectors, url_name).format(object_id))
    cand = getattr(collectors, normalizer)(detail)
    if cand is None:
        return {"canonical_id": canonical_id, "status": "not_open_access"}
    decision = classify_candidate(cand)
    if not decision.accepted:
        return {"canonical_id": canonical_id, "status": decision.quality_class, "reasons": decision.reasons}
    run_id = start_run(conn, "single", {"source": source, "object_id": object_id})
    try:
        write_candidate(conn, cand, decision, stream=f"single:{source}", run_id=run_id)
        conn.commit()
    except Exception:
        conn.rollback()
        finish_run(conn, run_id, "failed", {"canonical_id": canonical_id})
        raise
    finish_run(conn, run_id, "completed", {"canonical_id": canonical_id, "quality_class": decision.quality_class})
    return {"canonical_id": canonical_id, "status": "added", "quality_class": decision.quality_class,
            "title": cand.row.get("title"), "artist": cand.row.get("artist_name"), "run_id": run_id}
