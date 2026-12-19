"""Per-museum incremental collectors for the artwork library (collection stage 1).

Each collector reads one page or batch from an official source, starting at a stored
cursor, and returns normalized library rows plus the raw record they came from. No
collector writes to the database; ``src/library_collection.py`` decides what to keep.

Sources keep their own access method: Cleveland, SMK, AIC, Met and Rijksmuseum use
their public APIs page by page; Walters reads the open-data CSV already cached by the
enrichment stage. NGA needs its bulk CSVs (objects.csv, published_images.csv), which
are not cached locally, so its stream reports ``unavailable`` instead of downloading.

HTTP rules: one polite client per run with a minimum interval per host. A 403 or 429
is never retried or worked around: it raises ``SourceBlocked`` and the stream pauses.
"""

from __future__ import annotations

import csv
import functools
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote
from typing import Any, Callable, Mapping

import requests

from src import commons_licence as cl
from src.aic_image_policy import aic_request_headers
from src.museums.rijksmuseum import (
    MAX_RESOLUTION_ATTEMPTS,
    RijksmuseumAdapter,
    _persistent_integer,
    _RequestBudget,
    _ResolutionBudgetExhausted,
)
from src.museums.base import AdapterHTTPError
from src.museums.smk import (
    _pick_artist_and_nationality as smk_pick_artist,
    _pick_creation_date as smk_pick_date,
    _pick_image_url as smk_pick_image,
    _pick_title as smk_pick_title,
)
from src.artwork_enrichment import is_curation_term
from src.attribution import split_rijks_artist
from src.source_health import classify_exception, classify_http_failure
from src.walters_creators import (
    WaltersCreator,
    WaltersRoleIndex,
    get_cached_walters_creator_map,
    get_cached_walters_role_index,
    resolve_walters_creators,
)

USER_AGENT = "ArtfolioLibraryCollector/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"
ROOT = Path(__file__).resolve().parents[1]
SOURCE_CACHE_DIR = ROOT / "data" / "knowledge_engine_v1_4_1" / "source_cache"
WALTERS_CSV = SOURCE_CACHE_DIR / "walters_art.csv"
CLEVELAND_CSV = SOURCE_CACHE_DIR / "cleveland_data.csv"
WALTERS_CREATORS_CSV = SOURCE_CACHE_DIR / "walters_creators.csv"
WALTERS_RELATIONSHIPS_CSV = SOURCE_CACHE_DIR / "walters_relationships.csv"
WALTERS_IMAGE_BASE = "https://art.thewalters.org/images/raw/"
NGA_OBJECTS_CSV = SOURCE_CACHE_DIR / "nga_objects.csv"
NGA_IMAGES_CSV = SOURCE_CACHE_DIR / "nga_published_images.csv"
NGA_TERMS_CSV = SOURCE_CACHE_DIR / "nga_objects_terms.csv"
AIC_BULK_DIR = SOURCE_CACHE_DIR / "aic" / "artic-api-data" / "json" / "artworks"
MIA_BULK_DIR = SOURCE_CACHE_DIR / "mia" / "collection-main" / "objects"
MET_OBJECTS_CSV = SOURCE_CACHE_DIR / "met_objects.csv"
# Bulk order: paintings first, then drawings, then prints (first segment of the CSV Classification).
MET_BULK_CLASSIFICATIONS = ("Paintings", "Drawings", "Prints")
MIA_OPEN_RIGHTS = frozenset({"public domain", "no copyright - united states"})
# NGA "Index of American Design": 1930s watercolour renderings of American decorative objects.
# Off Artfolio's focus and ~18k rows that would crowd out painting/drawing; flip to () to include.
NGA_EXCLUDED_CLASSIFICATIONS = frozenset({"index of american design"})

# Minimum seconds between requests per host (stricter than or equal to the enrichment pacer).
HOST_INTERVALS = {
    "qlever.dev": 20.0,  # shared public endpoint; answered 429 at one request per second
    "query.wikidata.org": 30.0,  # WDQS allows 60 s of query time a minute; 429 after 9 pages at 10 s
    "commons.wikimedia.org": 1.0,  # file licences, 50 titles per request (src/commons_licence.py)
    "openaccess-api.clevelandart.org": 0.5,
    "api.smk.dk": 0.5,
    "api.artic.edu": 1.1,
    "collectionapi.metmuseum.org": 1.0,
    "data.rijksmuseum.nl": 0.5,
    "id.rijksmuseum.nl": 0.5,
    "iiif.micr.io": 0.5,
}


class SourceBlocked(RuntimeError):
    """The source refused us (403/429/challenge) or failed repeatedly; pause the stream."""

    def __init__(self, category: str, status: int | None = None, retry_after: float | None = None):
        self.category = category
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"{category} (HTTP {status})" if status else category)


class SourceUnavailable(RuntimeError):
    """Configuration prevents this stream from running (missing key or local file)."""


@dataclass
class Candidate:
    row: dict[str, Any]
    raw: Any
    raw_ref: str
    type_hint: str
    official_payload: bool = False  # raw matches the enrichment extractor for this museum
    identifiers: list[tuple[str, str, str]] = field(default_factory=list)  # (scheme, value, note)
    notes: list[str] = field(default_factory=list)


@dataclass
class PageResult:
    candidates: list[Candidate]
    next_cursor: dict[str, Any]
    exhausted: bool
    scanned: int


class PoliteClient:
    """requests.Session with per-host pacing and request/byte accounting."""

    def __init__(self, intervals: Mapping[str, float] | None = None, sleep: Callable[[float], None] = time.sleep):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.intervals = dict(HOST_INTERVALS if intervals is None else intervals)
        self.last: dict[str, float] = {}
        self.requests = 0
        self.bytes = 0
        self.by_host: dict[str, int] = {}
        self._sleep = sleep

    def get_json(self, url: str, *, params: Mapping[str, Any] | None = None,
                 headers: Mapping[str, str] | None = None, timeout: float = 45.0) -> Any:
        host = requests.utils.urlparse(url).netloc.lower()
        wait = self.intervals.get(host, 1.0) - (time.monotonic() - self.last.get(host, 0.0))
        if wait > 0:
            self._sleep(wait)
        self.last[host] = time.monotonic()
        try:
            resp = self.session.get(url, params=params, headers=dict(headers or {}), timeout=timeout)
        except requests.RequestException as error:
            raise SourceBlocked(classify_exception(error)) from error
        self.requests += 1
        self.by_host[host] = self.by_host.get(host, 0) + 1
        self.bytes += len(resp.content or b"")
        if resp.status_code != 200:
            retry = resp.headers.get("Retry-After", "")
            raise SourceBlocked(classify_http_failure(resp.status_code, resp.headers), resp.status_code,
                                float(retry) if retry.isdigit() else None)
        try:
            return resp.json()
        except ValueError as error:
            raise SourceBlocked("INVALID_RESPONSE", resp.status_code) from error


# ----------------------------------------------------------------------------- helpers


def _text(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(v).strip() for v in value if str(v or "").strip())
    return str(value or "").strip()


def _int(value: Any) -> int | None:
    try:
        number = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _row(**kwargs: Any) -> dict[str, Any]:
    base = {
        "canonical_id": "", "museum_code": "", "source_object_id": "", "museum_name": "",
        "museum_record_url": "", "title": "", "artist_name": "Unknown Artist", "creation_date": "",
        "artistic_technique_json": "[]", "subjects_json": "[]", "culture": "", "movement_style": "",
        "style_or_period": "", "classification": "", "cultural_origin": "", "origin_place": "",
        "image_url": "", "image_width": None, "image_height": None,
        # Fail closed: every normalizer must state the rights it checked (see open_rights).
        "rights_state": "unverified", "work_copyright_status": "unknown", "image_license": "",
    }
    base.update(kwargs)
    return base


def open_rights(license_: str) -> dict[str, str]:
    """Rights fields for a record whose source flagged it public domain / CC0 just above."""
    return {"rights_state": "verified_open_usable", "work_copyright_status": "public_domain", "image_license": license_}


_NOT_A_SUBJECT = re.compile(r"^(collected by|gift of|purchased|bequest|acquired|credit)\b", re.I)
_CREATOR_IDS = re.compile(r"^[\d\s|;,]+$")
# Rijksmuseum appends how the name is known ("signed by artist", "mentioned on object"); it is not part of the name.
_SIGNED_SUFFIX = re.compile(r"(?:\s*\((?:signed(?: by artist)?|gesigneerd|mentioned on object)\))+\s*$", re.I)
ATTRIBUTION_ROLES = {
    "attributed to": "Attributed to", "copy after": "Copy after", "after": "After", "workshop of": "Workshop of",
    "follower of": "Follower of", "circle of": "Circle of", "school of": "School of", "manner of": "Manner of",
    "studio of": "Studio of", "imitator of": "Imitator of",
}


def subject_terms(values: Any, limit: int = 12) -> list[str]:
    """Source subject tags, minus provenance phrases and terms the curation filter already ignores."""
    out: list[str] = []
    for value in values or []:
        term = str(value or "").strip()
        if term and not _NOT_A_SUBJECT.match(term) and is_curation_term(term) and term not in out:
            out.append(term)
    return out[:limit]


def is_creator_id(value: str) -> bool:
    return bool(_CREATOR_IDS.match(str(value or ""))) and any(ch.isdigit() for ch in str(value))


def _license_from_uri(uri: str) -> str | None:
    low = str(uri or "").lower()
    if "publicdomain/zero" in low:
        return "CC0-1.0"
    if "publicdomain/mark" in low:
        return "PDM-1.0"
    return None


# ----------------------------------------------------------------------------- Cleveland

_CMA_DROP_KEYS = ("alternate_images", "external_resources", "models", "sketchfab_id", "sketchfab_url",
                  "early_education_description", "artlens_description", "gallery_donor_text")


def normalize_cleveland(item: Mapping[str, Any]) -> Candidate | None:
    oid = str(item.get("id") or "").strip()
    if not oid or item.get("share_license_status") != "CC0":
        return None
    images = item.get("images") if isinstance(item.get("images"), Mapping) else {}
    asset = images.get("print") or images.get("web") or {}
    url = str(asset.get("url") or "").strip()
    if not url or url.lower().endswith((".tif", ".tiff")):
        asset = images.get("web") or {}
        url = str(asset.get("url") or "").strip()
    creators = [c for c in item.get("creators") or [] if isinstance(c, Mapping)]
    artist = "Unknown Artist"
    if creators:
        desc = str(creators[0].get("description") or "").strip()
        artist = desc.split("(")[0].strip() or artist
    culture = _text(item.get("culture"))
    technique = str(item.get("technique") or "").strip()
    row = _row(
        **open_rights("CC0-1.0"),  # share_license_status == "CC0" checked above
        canonical_id=f"cleveland_{oid}", museum_code="cleveland", source_object_id=oid,
        museum_name="Cleveland Museum of Art", museum_record_url=str(item.get("url") or "").strip(),
        title=str(item.get("title") or "").strip(), artist_name=artist,
        creation_date=str(item.get("creation_date") or "").strip(),
        artistic_technique_json=json.dumps([technique] if technique else [], ensure_ascii=False),
        culture=culture, movement_style=str(item.get("department") or "").strip(),
        style_or_period=str(item.get("creation_date") or "").strip(),
        classification=str(item.get("type") or "").strip(), cultural_origin=culture,
        origin_place=str((item.get("find_spot") or "") if isinstance(item.get("find_spot"), str) else "").strip(),
        image_url=url, image_width=_int(asset.get("width")), image_height=_int(asset.get("height")),
    )
    raw = {k: v for k, v in item.items() if k not in _CMA_DROP_KEYS}
    return Candidate(row=row, raw=raw, raw_ref=f"https://openaccess-api.clevelandart.org/api/artworks/{oid}",
                     type_hint=f"{row['classification']} | {technique}", official_payload=True)


def fetch_cleveland(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    skip = int(cursor.get("skip") or 0)
    payload = client.get_json("https://openaccess-api.clevelandart.org/api/artworks/",
                              params={"cc0": 1, "has_image": 1, "type": segment, "limit": page_size, "skip": skip})
    batch = payload.get("data") or []
    total = int((payload.get("info") or {}).get("total") or 0)
    cands = [c for c in (normalize_cleveland(item) for item in batch) if c]
    nxt = skip + len(batch)
    return PageResult(cands, {"skip": nxt, "total": total}, exhausted=not batch or nxt >= total, scanned=len(batch))


def _cleveland_csv_item(rec: Mapping[str, Any]) -> dict[str, Any]:
    """One open-access CSV row in the API's shape, so normalize_cleveland and extract_cleveland apply unchanged.

    The CSV flattens the API's lists into text: provenance, the legacy exhibitions and the citations are
    kept whole as one entry each rather than split on separators that also occur inside entries.
    """
    def text(key: str) -> str:
        return str(rec.get(key) or "").strip()

    legacy = text("exhibitions").split("LEGACY:", 1)
    return {
        "id": text("id"), "accession_number": text("accession_number"),
        "share_license_status": text("share_license_status"), "title": text("title"),
        "creation_date": text("creation_date"), "culture": text("culture"), "technique": text("technique"),
        "type": text("type"), "department": text("department"), "url": text("url"), "find_spot": text("find_spot"),
        "description": text("description"), "did_you_know": text("did_you_know"),
        "creators": [{"description": text("creators")}] if text("creators") else [],
        "images": {k: {"url": text(f"image_{k}")} for k in ("print", "web") if text(f"image_{k}")},
        "provenance": [{"description": text("provenance")}] if text("provenance") else [],
        "exhibitions": {"legacy": [legacy[1].strip()]} if len(legacy) == 2 and legacy[1].strip() else {},
        "citations": [{"citation": text("citations")}] if text("citations") else [],
    }


def fetch_cleveland_bulk(
    client: PoliteClient | None,
    cursor: Mapping[str, Any],
    *,
    segment: str,
    page_size: int,
    csv_path: Path | None = None,
) -> PageResult:
    """Cleveland open-access CSV from the local source cache. No network; the same CC0 rule as the API."""
    path = csv_path or CLEVELAND_CSV
    if not path.is_file():
        raise SourceUnavailable(f"local file missing: {path} (run scripts/fetch_bulk_open_data.sh cleveland)")
    start = int(cursor.get("row") or 0)
    csv.field_size_limit(10_000_000)
    cands: list[Candidate] = []
    scanned = 0
    at_end = True
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        for idx, rec in enumerate(csv.DictReader(fh)):  # streamed; stops once the page is full
            if idx < start:
                continue
            if scanned >= page_size:
                at_end = False
                break
            scanned += 1
            cand = normalize_cleveland(_cleveland_csv_item(rec))
            if cand:
                cands.append(cand)
    nxt = start + scanned
    return PageResult(cands, {"row": nxt}, exhausted=at_end, scanned=scanned)


def fetch_cleveland_any(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    """``cleveland:bulk`` reads the open-access CSV; the type segments keep the API walk."""
    if segment == "bulk":
        return fetch_cleveland_bulk(client, cursor, segment=segment, page_size=page_size)
    return fetch_cleveland(client, cursor, segment=segment, page_size=page_size)



# ----------------------------------------------------------------------------- Wikidata paintings (QLever)
# The public Wikidata Query Service stops a query after 60 s, which the full painting list exceeds.
# QLever (University of Freiburg) serves the same Wikidata data and answers it in seconds, so the
# paintings are read from it page by page. Images are Commons files; the promote wikidata phase checks
# their size through the Commons API. Same rules as the earlier Wikidata rows: a painting with an image,
# a holding collection, and a creator who died in or before 1950. That death year only narrows the query:
# the licence of each row is the one its Commons file states (apply_commons_licences).

QLEVER_WIKIDATA = "https://qlever.dev/api/wikidata"
_WIKIDATA_PAINTINGS = """PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX p: <http://www.wikidata.org/prop/>
PREFIX psv: <http://www.wikidata.org/prop/statement/value/>
PREFIX pq: <http://www.wikidata.org/prop/qualifier/>
PREFIX pqv: <http://www.wikidata.org/prop/qualifier/value/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?item (SAMPLE(?title) AS ?itemLabel) (SAMPLE(?cname) AS ?creatorLabel) (SAMPLE(?image) AS ?img)
       (MIN(?inception) AS ?date) (MAX(?inception) AS ?dateLast) (MIN(?precision) AS ?datePrecision)
       (SAMPLE(?circumstance) AS ?dateCirca) (MIN(?from) AS ?dateEarliest) (MAX(?to) AS ?dateLatest)
       (GROUP_CONCAT(DISTINCT ?mname; SEPARATOR="|") AS ?museums)
       (GROUP_CONCAT(DISTINCT ?country; SEPARATOR="|") AS ?countries) WHERE {
  ?item wdt:P31 wd:Q3305213 ; wdt:P18 ?image ; wdt:P170 ?creator ; wdt:P195 ?museum ; p:P571 ?dated .
  ?dated a wikibase:BestRank ; psv:P571 ?dateValue .
  ?dateValue wikibase:timeValue ?inception ; wikibase:timePrecision ?precision .
  OPTIONAL { ?dated pq:P1480 ?circumstance }
  OPTIONAL { ?dated pqv:P1319 ?fromValue . ?fromValue wikibase:timeValue ?from ; wikibase:timePrecision ?fromPrecision .
             FILTER(?fromPrecision >= 9) }
  OPTIONAL { ?dated pqv:P1326 ?toValue . ?toValue wikibase:timeValue ?to ; wikibase:timePrecision ?toPrecision .
             FILTER(?toPrecision >= 9) }
  ?creator wdt:P570 ?death . FILTER(YEAR(?death) <= 1950)
  ?item rdfs:label ?title . FILTER(LANG(?title) = "en")
  ?creator rdfs:label ?cname . FILTER(LANG(?cname) = "en")
  OPTIONAL { ?museum rdfs:label ?mname . FILTER(LANG(?mname) = "en") }
  OPTIONAL { ?creator wdt:P27 ?citizenship . ?citizenship rdfs:label ?country . FILTER(LANG(?country) = "en") }
}
GROUP BY ?item ORDER BY ?item LIMIT {limit} OFFSET {offset}"""
# Collections that only record where a painting passed through (wartime collecting points, the planned
# Linz museum, the Mauerbach looted-art holding auctioned in 1996). They are never shown as the museum;
# a painting with only such collections is skipped.
_PROVENANCE_ONLY_COLLECTIONS = ("führermuseum", "collecting point", "sonderauftrag linz", "mauerbach")
_MUSEUM_WORDS = ("museum", "gallery", "galerie", "museo", "musée", "musee", "collection", "louvre", "hermitage")
_QID = re.compile(r"^Q\d+$")


def _wikidata_museum(names: str) -> str:
    """The collection to show as the museum: a real holder, preferring names that say museum or gallery."""
    opts = [n.strip() for n in str(names or "").split("|") if n.strip() and not _QID.match(n.strip())]
    good = [n for n in opts if not any(k in n.lower() for k in _PROVENANCE_ONLY_COLLECTIONS)]
    good.sort(key=lambda n: (not any(w in n.lower() for w in _MUSEUM_WORDS), n))
    return good[0] if good else ""


def _wikidata_year(value: str) -> int | None:
    return int(value[:4]) if value[:4].isdigit() else None


def _wikidata_date(value: Callable[[str], str]) -> str:
    """The date as firmly as Wikidata states it: '1650', 'c. 1650', '1626-1628', '1650s', '17th century' or ''.

    A time value is always a full timestamp ("17th century" is stored as 1700-01-01), so without its
    precision (9 = year, 8 = decade, 7 = century) the year means nothing and is left out. Earliest and
    latest dates, and statements that name different years, give a range; any sourcing circumstance
    (circa, presumably, possibly) gives "c.".
    """
    first, last = _wikidata_year(value("date")), _wikidata_year(value("dateLast"))
    if first is None or not value("datePrecision").isdigit():
        return ""
    last, level = last or first, int(value("datePrecision"))
    earliest, latest = _wikidata_year(value("dateEarliest")), _wikidata_year(value("dateLatest"))
    if level >= 9:
        low, high = min(first, earliest or first), max(last, latest or last)
    elif earliest and latest:
        low, high = earliest, latest
    elif level == 8 and first // 10 == last // 10:
        return f"{first // 10 * 10}s"
    elif level == 7 and (first + 99) // 100 == (last + 99) // 100:
        century = (first + 99) // 100
        suffix = "th" if 10 < century % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(century % 10, "th")
        return f"{century}{suffix} century"
    else:
        return ""
    return ("c. " if value("dateCirca") else "") + (str(low) if low == high else f"{low}-{high}")


def normalize_wikidata_painting(binding: Mapping[str, Any]) -> Candidate | None:
    def value(key: str) -> str:
        return str((binding.get(key) or {}).get("value") or "").strip()

    qid = value("item").rsplit("/", 1)[-1]
    title, artist, museum = value("itemLabel"), value("creatorLabel"), _wikidata_museum(value("museums"))
    image = value("img")
    if not _QID.match(qid) or not title or _QID.match(title) or not artist or _QID.match(artist) or not museum:
        return None
    if "Special:FilePath/" not in image:
        return None
    filename = unquote(image.split("Special:FilePath/", 1)[1])
    # The painter's citizenship (P27) is the only place hint Wikidata gives; collect uses it for the region.
    countries = "; ".join(c.strip() for c in value("countries").split("|") if c.strip() and not _QID.match(c.strip()))
    # Rights stay fail-closed here; apply_commons_licences sets them from the Commons file page.
    row = _row(
        canonical_id=f"wikidata_{qid}", museum_code="wikidata", source_object_id=qid, museum_name=museum,
        museum_record_url=f"https://www.wikidata.org/wiki/{qid}", title=title, artist_name=artist,
        creation_date=_wikidata_date(value), origin_place=countries, artistic_technique_json=json.dumps(["Painting"]),
        subjects_json=json.dumps([museum], ensure_ascii=False), classification="Painting",
        image_url=f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(filename)}?width=1600",
    )
    return Candidate(row=row, raw={k: value(k) for k in binding}, raw_ref=f"https://www.wikidata.org/wiki/{qid}",
                     type_hint="Painting | painting")


def apply_commons_licences(client: PoliteClient, cands: list[Candidate]) -> list[Candidate]:
    """Give each Wikidata candidate the licence its Commons file states (50 files per request).

    A refused or failed request raises ``SourceBlocked`` (the stream pauses and the page is read again
    later); a candidate is never kept with an assumed licence. Rows that are not CC0 / public domain keep
    their real licence and are then rejected by ``classify_candidate`` as rights_unverified.
    """
    titles = list(dict.fromkeys(t for t in (cl.commons_title(c.row.get("image_url", "")) for c in cands) if t))
    infos: dict[str, dict[str, Any] | None] = {}
    for start in range(0, len(titles), cl.BATCH):
        chunk = titles[start:start + cl.BATCH]
        payload = client.get_json(cl.COMMONS_API, params=cl.imageinfo_params(chunk),
                                  headers={"User-Agent": cl.USER_AGENT}, timeout=60.0)
        if (payload or {}).get("error"):  # maxlag or another API error: try the page again later
            raise SourceBlocked("API_ERROR")
        infos.update(cl.parse_imageinfo(payload, chunk))
    for cand in cands:
        title = cl.commons_title(cand.row.get("image_url", "")) or ""
        fl = cl.file_licence(infos.get(title), museum_name=str(cand.row.get("museum_name") or ""))
        cand.row.update(cl.licence_rights(fl))
        if isinstance(cand.raw, dict):
            cand.raw["commons_licence"] = {"file": title, "verdict": fl.verdict, "licence": fl.licence,
                                           "evidence": dict(fl.evidence), "notes": list(fl.notes)}
    return cands


def fetch_wikidata_qlever(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str,
                          page_size: int) -> PageResult:
    """One page of Wikidata paintings from QLever (``offset`` cursor). ``page_size=0`` is a no-op probe."""
    offset = int(cursor.get("offset") or 0)
    if page_size <= 0:
        return PageResult([], dict(cursor), exhausted=False, scanned=0)
    payload = client.get_json(QLEVER_WIKIDATA, params={"query": _WIKIDATA_PAINTINGS.replace("{limit}", str(page_size))
                                                       .replace("{offset}", str(offset))},
                              headers={"Accept": "application/sparql-results+json"}, timeout=120.0)
    bindings = ((payload or {}).get("results") or {}).get("bindings") or []
    cands = apply_commons_licences(client, [c for c in (normalize_wikidata_painting(b) for b in bindings) if c])
    return PageResult(cands, {"offset": offset + len(bindings)}, exhausted=len(bindings) < page_size,
                      scanned=len(bindings))


# Wikidata's own query service (WDQS) stops a query after 60 s, so the whole painting set cannot be paged
# there. It answers fast per collection: one list query (collections holding at least 20 paintings, largest
# first, ~45 s), then each collection is paged with the same row rules as the QLever query. A painting held by
# several collections comes back once per collection; the collect duplicate check keeps the first copy.
WDQS_SPARQL = "https://query.wikidata.org/sparql"
_WDQS_COLLECTIONS = """SELECT ?museum (COUNT(?item) AS ?n) WHERE {
  ?item wdt:P31 wd:Q3305213 ; wdt:P195 ?museum .
} GROUP BY ?museum HAVING (COUNT(?item) >= 20) ORDER BY DESC(?n)"""
_WDQS_COLLECTION_PAINTINGS = _WIKIDATA_PAINTINGS.replace(
    "WHERE {\n", "WHERE {\n  ?item wdt:P195 wd:{museum} .\n", 1)


WDQS_SERVER_ERROR_RETRIES = 2   # a 502 on a page that answered in 4 s a minute later: wait and ask again
WDQS_RETRY_WAIT = 60.0


def _wdqs(client: PoliteClient, query: str) -> list[dict[str, Any]]:
    for attempt in range(WDQS_SERVER_ERROR_RETRIES + 1):
        try:
            payload = client.get_json(WDQS_SPARQL, params={"query": query},
                                      headers={"Accept": "application/sparql-results+json"}, timeout=90.0)
            return ((payload or {}).get("results") or {}).get("bindings") or []
        except SourceBlocked as error:
            if error.status not in (500, 502, 503, 504) or attempt == WDQS_SERVER_ERROR_RETRIES:
                raise
            getattr(client, "_sleep", time.sleep)(WDQS_RETRY_WAIT)
    return []


def fetch_wikidata_wdqs(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str,
                        page_size: int) -> PageResult:
    """One page of one collection's paintings from WDQS. Cursor: collection list, its index, offset in it."""
    if page_size <= 0:
        return PageResult([], dict(cursor), exhausted=False, scanned=0)
    collections = list(cursor.get("collections") or [])
    if not collections:
        collections = [str((b.get("museum") or {}).get("value") or "").rsplit("/", 1)[-1]
                       for b in _wdqs(client, _WDQS_COLLECTIONS)]
        collections = [q for q in collections if _QID.match(q)]
    index, offset = int(cursor.get("index") or 0), int(cursor.get("offset") or 0)
    if index >= len(collections):
        return PageResult([], {"collections": collections, "index": index, "offset": 0}, exhausted=True, scanned=0)
    bindings = _wdqs(client, _WDQS_COLLECTION_PAINTINGS.replace("{museum}", collections[index])
                     .replace("{limit}", str(page_size)).replace("{offset}", str(offset)))
    cands = apply_commons_licences(client, [c for c in (normalize_wikidata_painting(b) for b in bindings) if c])
    if len(bindings) < page_size:
        index, offset = index + 1, 0
    else:
        offset += len(bindings)
    return PageResult(cands, {"collections": collections, "index": index, "offset": offset},
                      exhausted=index >= len(collections), scanned=len(bindings))


def fetch_wikidata_any(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str,
                       page_size: int) -> PageResult:
    """``wikidata:wdqs`` walks WDQS collection by collection; ``qlever`` keeps the QLever walk."""
    if segment == "qlever":
        return fetch_wikidata_qlever(client, cursor, segment=segment, page_size=page_size)
    return fetch_wikidata_wdqs(client, cursor, segment=segment, page_size=page_size)

# ----------------------------------------------------------------------------- SMK


_SMK_PLACEHOLDER = ("ubekendt", "unknown", "anonym")
_SMK_DIRECT_ROLES = frozenset({"artist"})  # a blank role is not proof of authorship


def _smk_creator_name(entry: Mapping[str, Any]) -> str:
    name = " ".join(
        x for x in (str(entry.get("creator_forename") or "").strip(),
                    str(entry.get("creator_surname") or "").strip()) if x
    ) or str(entry.get("creator") or "").strip()
    return "" if name.lower().startswith(_SMK_PLACEHOLDER) else name


def _smk_production_identifiers(prod: list[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """Preserve every production[] creator_lref and role in artwork_identifiers."""
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for entry in prod:
        lref = str(entry.get("creator_lref") or "").strip()
        if not lref or lref in seen:
            continue
        seen.add(lref)
        named = _smk_creator_name(entry)
        label = named or str(entry.get("creator") or "").strip()
        raw_role = str(entry.get("creator_role") or "").strip().lower()
        role = raw_role or ("artist" if named else "unspecified")
        out.append(("smk_creator_id", lref, f"{label} ({role})" if label else role))
    return out


def normalize_smk(item: Mapping[str, Any]) -> Candidate | None:
    obj = str(item.get("object_number") or "").strip()
    if not obj or item.get("public_domain") is not True:
        return None
    image = smk_pick_image(dict(item)) or ""
    artist, nationality = smk_pick_artist(dict(item))
    if artist.strip().lower().startswith(_SMK_PLACEHOLDER):
        artist = "Unknown Artist"
    notes: list[str] = []
    prod = [p for p in item.get("production") or [] if isinstance(p, Mapping)]
    if prod:
        primary = prod[0]
        name = _smk_creator_name(primary)
        if not name:
            # SMK often puts a placeholder ("Ubekendt", "Ubekendt KKS") first and the
            # real attributed/copied creator in a later production entry; skip rejected
            # historical attributions ("earlier ascribed to") and printers/publishers.
            for entry in prod[1:]:
                cand_name = _smk_creator_name(entry)
                cand_role = str(entry.get("creator_role") or "").strip().lower()
                if cand_name and (cand_role in ATTRIBUTION_ROLES or cand_role in _SMK_DIRECT_ROLES):
                    primary = entry
                    name = cand_name
                    break
        role = str(primary.get("creator_role") or "").strip().lower()
        if name and role in ATTRIBUTION_ROLES:
            # Keep the museum's attribution qualifier; "copy after X" is not a work by X.
            artist = f"{ATTRIBUTION_ROLES[role]} {name}"
        elif name and artist.strip().lower() in {"unknown", "unknown artist", ""}:
            artist = name
        born = str(primary.get("creator_date_of_birth") or "")[:4]
        died = str(primary.get("creator_date_of_death") or "")[:4]
        dates = [d for d in item.get("production_date") or [] if isinstance(d, Mapping)]
        if dates and born and died and str(dates[0].get("start") or "")[:4] == born and str(dates[0].get("end") or "")[:4] == died:
            notes.append("date_is_artist_lifespan")
    if not any(isinstance(t, Mapping) and str(t.get("language") or "").lower() in {"engelsk", "english", "en"}
               for t in item.get("titles") or []):
        notes.append("editorial:title_not_english")
    names = [str(n.get("name")).strip() for n in item.get("object_names") or [] if isinstance(n, Mapping) and n.get("name")]
    techniques = [str(t).strip() for t in item.get("techniques") or [] if str(t).strip()]
    subjects = subject_terms(item.get("content_subject"))
    license_ = _license_from_uri(_text(item.get("rights")))
    if license_ is None:
        # public_domain is True but the rights URI is not one we recognise: leave the rights fail-closed.
        notes.append("license_uri_unrecognised")
    row = _row(
        **(open_rights(license_) if license_ else {}),  # public_domain is True, checked above
        canonical_id=f"smk_{obj}", museum_code="smk", source_object_id=obj, museum_name="Statens Museum for Kunst",
        museum_record_url=str(item.get("frontend_url") or f"https://open.smk.dk/artwork/image/{obj}"),
        title=smk_pick_title(dict(item)), artist_name=artist or "Unknown Artist",
        creation_date=smk_pick_date(dict(item)),
        artistic_technique_json=json.dumps(techniques, ensure_ascii=False),
        subjects_json=json.dumps(subjects, ensure_ascii=False),
        culture=nationality or "", classification=", ".join(names), cultural_origin=nationality or "",
        image_url=image, image_width=_int(item.get("image_width")), image_height=_int(item.get("image_height")),
    )
    identifiers = _smk_production_identifiers(prod)
    return Candidate(row=row, raw=dict(item), raw_ref=f"https://api.smk.dk/api/v1/art/?object_number={obj}",
                     type_hint=f"{row['classification']} | {' '.join(techniques)}",
                     identifiers=identifiers, notes=notes)


def fetch_smk(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    offset = int(cursor.get("offset") or 0)
    payload = client.get_json("https://api.smk.dk/api/v1/art/search/", params={
        "keys": "*", "lang": "en", "rows": page_size, "offset": offset,
        "filters": f"[has_image:true],[public_domain:true],[object_names:{segment}]",
    })
    batch = [i for i in payload.get("items") or [] if isinstance(i, Mapping)]
    found = int(payload.get("found") or 0)
    nxt = offset + len(batch)
    cands = [c for c in (normalize_smk(i) for i in batch) if c]
    return PageResult(cands, {"offset": nxt, "total": found}, exhausted=not batch or nxt >= found, scanned=len(batch))


# ----------------------------------------------------------------------------- AIC

AIC_LIST_FIELDS = (
    "id,title,artist_title,artist_display,date_display,date_start,date_end,medium_display,place_of_origin,"
    "style_titles,classification_title,artwork_type_title,department_title,subject_titles,is_public_domain,"
    "image_id,thumbnail,main_reference_number,description,short_description,provenance_text,"
    "exhibition_history,publication_history"
)


def normalize_aic(item: Mapping[str, Any], iiif_base: str = "https://www.artic.edu/iiif/2") -> Candidate | None:
    oid = str(item.get("id") or "").strip()
    image_id = str(item.get("image_id") or "").strip()
    if not oid or item.get("is_public_domain") is not True or not image_id:
        return None
    thumb = item.get("thumbnail") if isinstance(item.get("thumbnail"), Mapping) else {}
    styles = [str(s) for s in item.get("style_titles") or []]
    row = _row(
        **open_rights("CC0-1.0"),  # is_public_domain checked above
        canonical_id=f"aic_{oid}", museum_code="aic", source_object_id=oid, museum_name="Art Institute of Chicago",
        museum_record_url=f"https://www.artic.edu/artworks/{oid}", title=str(item.get("title") or "").strip(),
        artist_name=str(item.get("artist_title") or "").strip() or "Unknown Artist",
        creation_date=str(item.get("date_display") or "").strip(),
        artistic_technique_json=json.dumps([str(item.get("medium_display") or "").strip()] if item.get("medium_display") else [], ensure_ascii=False),
        subjects_json=json.dumps(subject_terms(item.get("subject_titles")), ensure_ascii=False),
        movement_style=", ".join(styles[:3]), style_or_period=str(item.get("department_title") or "").strip(),
        classification=str(item.get("artwork_type_title") or item.get("classification_title") or "").strip(),
        origin_place=str(item.get("place_of_origin") or "").strip(),
        cultural_origin=str(item.get("place_of_origin") or "").strip(),
        image_url=f"{iiif_base.rstrip('/')}/{image_id}/full/1686,/0/default.jpg",
        image_width=_int(thumb.get("width")), image_height=_int(thumb.get("height")),
    )
    return Candidate(row=row, raw=dict(item), raw_ref=f"https://api.artic.edu/api/v1/artworks/{oid}",
                     type_hint=f"{row['classification']} | {item.get('classification_title') or ''} | {item.get('medium_display') or ''}",
                     official_payload=True)


AIC_API_PAGE_SIZE = 100  # maximum batch size per AIC search request
AIC_SEARCH_URL = "https://api.artic.edu/api/v1/artworks/search"


def fetch_aic(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    """Walk AIC public-domain artworks deterministically using ``id ASC`` keyset pagination.

    ``/api/v1/artworks`` sorts by ``updated_at DESC`` and shifts continuously during live syncs,
    causing offset drift even with a fixed limit. Keyset pagination on ``/api/v1/artworks/search``
    with ``id > after_id`` and ``sort: [{"id": {"order": "asc"}}]`` is drift-free, avoids
    Elasticsearch's 10,000-offset cap, and filters to public-domain records server-side.
    Legacy ``{"page": ...}`` or ``{"offset": ...}`` cursors restart from ``after_id=0``
    (safe because dedup skips repeats; skips are avoided).
    """
    after_id = max(0, int(cursor.get("after_id") or 0))
    want = max(1, min(AIC_API_PAGE_SIZE, int(page_size)))
    query_body = {
        "query": {
            "bool": {
                "filter": [
                    {"term": {"is_public_domain": True}},
                    {"range": {"id": {"gt": after_id}}},
                ]
            }
        },
        "sort": [{"id": {"order": "asc"}}],
        "fields": AIC_LIST_FIELDS.split(","),
        "limit": want,
    }
    payload = client.get_json(
        AIC_SEARCH_URL,
        params={"params": json.dumps(query_body, separators=(",", ":"))},
        headers=aic_request_headers(AIC_SEARCH_URL, {"User-Agent": USER_AGENT}),
    )
    batch = [i for i in payload.get("data") or [] if isinstance(i, Mapping)]
    iiif = str((payload.get("config") or {}).get("iiif_url") or "https://www.artic.edu/iiif/2")
    if not batch:
        return PageResult([], {"after_id": after_id}, exhausted=True, scanned=0)
    last_id = max(int(i.get("id") or 0) for i in batch)
    cands = [c for c in (normalize_aic(i, iiif) for i in batch) if c]
    remaining = int((payload.get("pagination") or {}).get("total") or 0)
    exhausted = last_id <= after_id or len(batch) < want or (remaining > 0 and remaining <= len(batch))
    return PageResult(
        cands,
        {"after_id": last_id, "remaining": max(0, remaining - len(batch)) if remaining > 0 else 0},
        exhausted=exhausted,
        scanned=len(batch),
    )


# ----------------------------------------------------------------------------- Met

MET_SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
MET_OBJECT = "https://collectionapi.metmuseum.org/public/collection/v1/objects/{}"
MET_SEARCH_WINDOW = 10_000  # the v1.1 search returns at most this many ids per query


def _met_year_span(d: Mapping[str, Any]) -> str:
    """The Met's own begin/end years when the display date is empty (a range, not a guess)."""
    begin, end = d.get("objectBeginDate"), d.get("objectEndDate")
    if not isinstance(begin, int) or not isinstance(end, int) or (begin == 0 and end == 0):
        return ""
    return str(begin) if begin == end else f"{begin}–{end}"


def normalize_met(d: Mapping[str, Any]) -> Candidate | None:
    oid = str(d.get("objectID") or "").strip()
    image = str(d.get("primaryImage") or "").strip()
    if not oid or d.get("isPublicDomain") is not True or not image:
        return None
    tags = subject_terms(t.get("term") for t in d.get("tags") or [] if isinstance(t, Mapping))
    medium = str(d.get("medium") or "").strip()
    culture = str(d.get("culture") or "").strip()
    row = _row(
        **open_rights("CC0-1.0"),  # isPublicDomain checked above
        canonical_id=f"met_{oid}", museum_code="met", source_object_id=oid, museum_name="The Metropolitan Museum of Art",
        museum_record_url=str(d.get("objectURL") or f"https://www.metmuseum.org/art/collection/search/{oid}"),
        title=str(d.get("title") or "").strip(),
        artist_name=str(d.get("artistDisplayName") or "").strip() or "Unknown Artist",
        creation_date=str(d.get("objectDate") or "").strip() or _met_year_span(d),
        artistic_technique_json=json.dumps([medium] if medium else [], ensure_ascii=False),
        subjects_json=json.dumps(tags, ensure_ascii=False), culture=culture,
        movement_style=str(d.get("department") or "").strip(),
        style_or_period=" ".join(x for x in (str(d.get("period") or ""), str(d.get("dynasty") or "")) if x).strip(),
        classification=str(d.get("classification") or d.get("objectName") or "").strip(),
        cultural_origin=culture,
        origin_place=", ".join(x for x in (str(d.get("country") or ""), str(d.get("region") or ""), str(d.get("city") or "")) if x),
        image_url=image,
    )
    return Candidate(row=row, raw=dict(d), raw_ref=MET_OBJECT.format(oid),
                     type_hint=f"{row['classification']} | {d.get('objectName') or ''} | {medium}", official_payload=True)


def fetch_met(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    offset = int(cursor.get("offset") or 0)
    ids_page = client.get_json(MET_SEARCH, params={"departmentId": segment, "hasImages": "true", "q": "*",
                                                   "offset": offset, "limit": page_size})
    ids = [int(i) for i in ids_page.get("objectIDs") or []]
    total = min(int(ids_page.get("total") or 0), MET_SEARCH_WINDOW)
    cands: list[Candidate] = []
    scanned = 0
    for oid in ids:
        try:
            detail = client.get_json(MET_OBJECT.format(oid))
        except SourceBlocked as blocked:
            if blocked.status == 404:
                scanned += 1
                continue
            # Keep the progress made before the refusal; the caller pauses the stream.
            blocked.partial = PageResult(cands, {"offset": offset + scanned, "total": total}, False, scanned)  # type: ignore[attr-defined]
            raise
        scanned += 1
        cand = normalize_met(detail)
        if cand:
            cands.append(cand)
    nxt = offset + scanned
    return PageResult(cands, {"offset": nxt, "total": total}, exhausted=not ids or nxt >= total, scanned=scanned)


@functools.lru_cache(maxsize=2)
def _met_bulk_ids(path: Path, mtime: float) -> tuple[int, ...]:
    """Public-domain painting / drawing / print object ids from the Met open-access CSV, in bulk order."""
    csv.field_size_limit(10_000_000)
    by_class: dict[str, list[int]] = {c: [] for c in MET_BULK_CLASSIFICATIONS}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        for rec in csv.DictReader(fh):  # streamed
            if str(rec.get("Is Public Domain") or "").strip() != "True":
                continue
            cls = str(rec.get("Classification") or "").split("|")[0].strip()
            oid = str(rec.get("Object ID") or "").strip()
            if cls in by_class and oid.isdigit():
                by_class[cls].append(int(oid))
    return tuple(i for c in MET_BULK_CLASSIFICATIONS for i in sorted(by_class[c]))


def fetch_met_bulk(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int,
                   csv_path: Path | None = None) -> PageResult:
    """Ids from the local Met CSV; each object (and its primaryImage) comes from the Met API, paced by PoliteClient.

    The CSV has no image URLs, so this is the only Met line that needs requests; the met budget bounds it.
    """
    path = csv_path or MET_OBJECTS_CSV
    if not path.is_file():
        raise SourceUnavailable(f"local file missing: {path} (run scripts/fetch_bulk_open_data.sh met)")
    ids = _met_bulk_ids(path, path.stat().st_mtime)
    start = max(0, int(cursor.get("index") or 0))
    cands: list[Candidate] = []
    scanned = 0
    for oid in ids[start:start + max(1, int(page_size))]:
        try:
            detail = client.get_json(MET_OBJECT.format(oid))
        except SourceBlocked as blocked:
            if blocked.status == 404:
                scanned += 1
                continue
            blocked.partial = PageResult(cands, {"index": start + scanned, "total": len(ids)}, False, scanned)  # type: ignore[attr-defined]
            raise
        scanned += 1
        cand = normalize_met(detail)
        if cand:
            cands.append(cand)
    nxt = start + scanned
    return PageResult(cands, {"index": nxt, "total": len(ids)}, exhausted=nxt >= len(ids), scanned=scanned)


def fetch_met_any(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    """``met:bulk`` walks the CSV ids; department segments keep the search walk."""
    if segment == "bulk":
        return fetch_met_bulk(client, cursor, segment=segment, page_size=page_size)
    return fetch_met(client, cursor, segment=segment, page_size=page_size)


# ----------------------------------------------------------------------------- Rijksmuseum

RIJKS_SEARCH = "https://data.rijksmuseum.nl/search/collection"


def normalize_rijks(aw: Any) -> Candidate | None:
    if aw is None or not getattr(aw, "is_public_domain", False) or not aw.image_url:
        return None
    license_ = _license_from_uri(aw.license or "")
    notes = [] if license_ else ["license_uri_unrecognised"]
    split = split_rijks_artist(aw.artist_name)
    row = _row(
        **(open_rights(license_) if license_ else {}),  # is_public_domain checked above; unknown URI stays fail-closed
        canonical_id=f"rijksmuseum_{aw.source_id}", museum_code="rijksmuseum", source_object_id=aw.source_id,
        museum_name="Rijksmuseum, Amsterdam", museum_record_url=aw.artwork_url or "",
        title=aw.title or "", artist_name=split.artist_name,
        creation_date=aw.creation_date or "",
        artistic_technique_json=json.dumps([aw.medium] if aw.medium else [], ensure_ascii=False),
        classification=aw.classification or "", origin_place=aw.geographic_origin or "",
        cultural_origin=aw.geographic_origin or "", image_url=aw.image_url,
        image_width=aw.image_width, image_height=aw.image_height,
    )
    raw = {k: getattr(aw, k, None) for k in ("source_id", "title", "artist_name", "creation_date", "medium",
                                              "dimensions", "geographic_origin", "classification", "description",
                                              "artwork_url", "image_url", "image_width", "image_height", "license",
                                              "rights_status")}
    return Candidate(row=row, raw=raw, raw_ref=aw.artwork_url or "", type_hint=f"{aw.classification or ''} | {aw.medium or ''}",
                     notes=notes)


def fetch_rijksmuseum(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    """Resolve up to ``page_size`` objects from the stored search page, then move on.

    The search page holds 100 persistent ids; the cursor keeps the page URL and the
    index inside it, so a run resolves a bounded number of objects (about five
    resolver requests each, paced by the client) and the next run continues there.
    """
    adapter = RijksmuseumAdapter()
    page_url = str(cursor.get("page_url") or "")
    index = int(cursor.get("index") or 0)
    params = None if page_url else {"type": segment, "imageAvailable": "true"}
    payload = client.get_json(page_url or RIJKS_SEARCH, params=params, headers={"Accept": "application/ld+json"})
    current_url = page_url or f"{RIJKS_SEARCH}?type={segment}&imageAvailable=true"
    ids = [i["id"] for i in payload.get("orderedItems") or []
           if isinstance(i, Mapping) and i.get("type") == "HumanMadeObject" and _persistent_integer(i.get("id"))]
    nxt_rec = payload.get("next") if isinstance(payload.get("next"), Mapping) else None
    next_page = str(nxt_rec.get("id")) if nxt_rec and nxt_rec.get("id") else ""
    cands: list[Candidate] = []
    scanned = 0
    for pid in ids[index:index + page_size]:
        failures: list[str] = []
        # Pace the adapter's own resolver requests through the client's clock.
        for host in ("id.rijksmuseum.nl", "data.rijksmuseum.nl"):
            wait = client.intervals.get(host, 0.5) * 5 - (time.monotonic() - client.last.get(host, 0.0))
            if wait > 0:
                client._sleep(wait)
            client.last[host] = time.monotonic()
        try:
            aw = adapter._resolve_candidate(pid, failures, _RequestBudget(MAX_RESOLUTION_ATTEMPTS))
        except _ResolutionBudgetExhausted:
            aw = None
        except AdapterHTTPError as error:
            blocked = SourceBlocked(error.category, error.status_code)
            blocked.partial = PageResult(cands, {"page_url": current_url, "index": index + scanned}, False, scanned)  # type: ignore[attr-defined]
            raise blocked from error
        client.requests += 5  # resolver chain estimate: object, rights, visual, digital, info.json
        scanned += 1
        cand = normalize_rijks(aw)
        if cand:
            cands.append(cand)
    new_index = index + scanned
    if new_index >= len(ids):
        cursor_out = {"page_url": next_page, "index": 0}
        exhausted = not next_page
    else:
        cursor_out = {"page_url": current_url, "index": new_index}
        exhausted = False
    return PageResult(cands, cursor_out, exhausted=exhausted, scanned=scanned)


# ----------------------------------------------------------------------------- Walters (local CSV)


def normalize_walters(
    r: Mapping[str, str],
    *,
    creator_map: Mapping[str, WaltersCreator] | None = None,
    role_index: WaltersRoleIndex | None = None,
) -> Candidate | None:
    oid = str(r.get("ObjectID") or "").strip()
    images = [p.strip() for p in str(r.get("Images") or "").split("|") if p.strip()]
    if not oid or not images:
        return None
    creator = str(r.get("Creators") or "").strip()
    notes: list[str] = []
    identifiers: list[tuple[str, str, str]] = []
    artist = "Unknown Artist"
    culture = str(r.get("Culture") or "").strip()
    if creator_map is None:
        creator_map = get_cached_walters_creator_map(WALTERS_CREATORS_CSV)
    if creator_map is not None:
        res = resolve_walters_creators(
            creator,
            creator_map,
            role_index=role_index,
            object_id=oid,
            classification=str(r.get("Classification") or "").strip(),
            object_name=str(r.get("ObjectName") or "").strip(),
            title=str(r.get("Title") or "").strip(),
            description=str(r.get("Description") or "").strip(),
        )
        artist = res.artist_name
        if not culture and res.culture_attributions:
            culture = ", ".join(res.culture_attributions)
        prod_by_id = {p.creator_id: p for p in res.producers if p.creator_id}
        unresolved = set(res.unresolved_ids)
        for cid_ in res.creator_ids:
            if cid_ in prod_by_id:
                prod = prod_by_id[cid_]
                identifiers.append(("walters_creator_id", cid_, f"{prod.name} ({prod.role})"))
            elif cid_ in unresolved:
                identifiers.append(("walters_creator_id", cid_, "creator name not in cached art.csv"))
            else:
                rec = creator_map.get(cid_)
                label = rec.name if rec and rec.name else cid_
                identifiers.append(("walters_creator_id", cid_, f"{label} (cultural attribution)"))
        if res.unresolved_ids:
            notes.append("artist_id_unresolved")
    elif is_creator_id(creator):
        # The open-data CSV holds creator ids, not names; never publish an id as a name.
        for cid_ in [c.strip() for c in re.split(r"[|;,]", creator) if c.strip()]:
            identifiers.append(("walters_creator_id", cid_, "creator name not in cached art.csv"))
        notes.append("artist_id_unresolved")
    elif creator:
        artist = creator
    row = _row(
        # The Walters releases its whole open-data image set as CC0; the CSV has no per-record column.
        **open_rights("CC0-1.0"),
        canonical_id=f"walters_{oid}", museum_code="walters", source_object_id=oid, museum_name="The Walters Art Museum",
        museum_record_url=str(r.get("ResourceURL") or f"https://art.thewalters.org/detail/{oid}/").strip(),
        title=str(r.get("Title") or "").strip(), artist_name=artist, creation_date=str(r.get("DateText") or "").strip(),
        artistic_technique_json=json.dumps([str(r.get("Medium") or "").strip()] if r.get("Medium") else [], ensure_ascii=False),
        subjects_json=json.dumps(subject_terms(str(r.get("Keywords") or "").replace("|", ";").split(";")), ensure_ascii=False),
        culture=culture, movement_style=str(r.get("Style") or "").strip(),
        style_or_period=" ".join(x for x in (str(r.get("Period") or ""), str(r.get("Dynasty") or "")) if x).strip(),
        classification=str(r.get("Classification") or "").strip() or str(r.get("ObjectName") or "").strip(),
        cultural_origin=culture, origin_place=culture, image_url=WALTERS_IMAGE_BASE + images[0],
    )
    return Candidate(row=row, raw=dict(r), raw_ref=f"{row['museum_record_url']}", identifiers=identifiers, notes=notes,
                     type_hint=f"{r.get('Classification') or ''} | {r.get('ObjectName') or ''} | {r.get('Medium') or ''}",
                     official_payload=True)


def fetch_walters(
    client: PoliteClient,
    cursor: Mapping[str, Any],
    *,
    segment: str,
    page_size: int,
    csv_path: Path | None = None,
    creators_csv: Path | None = None,
    relationships_csv: Path | None = None,
) -> PageResult:
    path = csv_path or WALTERS_CSV
    if not path.is_file():
        raise SourceUnavailable(f"local file missing: {path}")
    c_path = creators_csv or WALTERS_CREATORS_CSV
    r_path = relationships_csv or WALTERS_RELATIONSHIPS_CSV
    creator_map = get_cached_walters_creator_map(c_path)
    role_index = (
        get_cached_walters_role_index(path, c_path, r_path)
        if creator_map is not None
        else None
    )
    start = int(cursor.get("row") or 0)
    csv.field_size_limit(10_000_000)
    cands: list[Candidate] = []
    scanned = 0
    total = 0
    with path.open(encoding="utf-8", errors="replace", newline="") as fh:
        for idx, rec in enumerate(csv.DictReader(fh)):  # streamed; never loads the whole file
            total = idx + 1
            if idx < start or scanned >= page_size:
                continue
            scanned += 1
            cand = normalize_walters(rec, creator_map=creator_map, role_index=role_index)
            if cand:
                cands.append(cand)
    nxt = start + scanned
    return PageResult(cands, {"row": nxt, "total": total}, exhausted=nxt >= total, scanned=scanned)


@functools.lru_cache(maxsize=2)
def _nga_image_index(path: Path, mtime: float) -> dict[str, dict[str, Any]]:
    """objectid -> open-access image (primary view preferred). Same rules as build_artwork_library."""
    del mtime  # cache key only: a refreshed CSV is re-read
    index: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            if str(row.get("openaccess") or "").strip() != "1":
                continue
            oid = str(row.get("depictstmsobjectid") or "").strip()
            iiif = str(row.get("iiifurl") or "").strip().rstrip("/")
            if not oid or not iiif.startswith("https://"):
                continue
            primary = str(row.get("viewtype") or "").strip().lower() == "primary"
            if oid not in index or primary:
                index[oid] = {"iiif": iiif, "width": _int(row.get("width")), "height": _int(row.get("height"))}
    return index


@functools.lru_cache(maxsize=2)
def _nga_terms_index(path: Path, mtime: float) -> dict[str, list[dict[str, str]]]:
    """objectid -> official term rows (keyword, theme, style, school ...) for the enrichment extractor."""
    del mtime
    index: dict[str, list[dict[str, str]]] = {}
    if not path.is_file():
        return index
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            oid = str(row.get("objectid") or "").strip()
            if oid:
                index.setdefault(oid, []).append(
                    {"termid": row.get("termid") or "", "termtype": row.get("termtype") or "", "term": row.get("term") or ""})
    return index


def normalize_nga(r: Mapping[str, str], image: Mapping[str, Any] | None,
                  terms: list[Mapping[str, str]] | None = None) -> Candidate | None:
    """One NGA objects.csv row joined with its open-access image. No image = not open = no candidate."""
    oid = str(r.get("objectid") or "").strip()
    if not oid or not image:
        return None
    classification = str(r.get("classification") or "").strip()
    if classification.lower() in NGA_EXCLUDED_CLASSIFICATIONS:
        return None
    sub = str(r.get("subclassification") or "").strip()
    medium = str(r.get("medium") or "").strip()
    timespan = str(r.get("visualbrowsertimespan") or "").strip()
    subjects = [str(x).strip() for x in (r.get("visualbrowserclassification"), sub) if str(x or "").strip()]
    identifiers: list[tuple[str, str, str]] = []
    if str(r.get("accessionnum") or "").strip():
        identifiers.append(("accession_number", str(r["accessionnum"]).strip(), "museum_record"))
    if str(r.get("wikidataid") or "").strip():
        identifiers.append(("wikidata", str(r["wikidataid"]).strip(), "museum_record"))
    row = _row(
        # NGA publishes open-access images (openaccess=1 in published_images.csv) under CC0.
        **open_rights("CC0-1.0"),
        canonical_id=f"nga_{oid}", museum_code="nga", source_object_id=oid, museum_name="National Gallery of Art",
        museum_record_url=f"https://www.nga.gov/collection/art-object-page.{oid}.html",
        title=str(r.get("title") or "").strip(),
        artist_name=str(r.get("attribution") or "").strip() or "Unknown Artist",
        creation_date=str(r.get("displaydate") or "").strip(),
        artistic_technique_json=json.dumps([medium] if medium else [], ensure_ascii=False),
        subjects_json=json.dumps(subjects, ensure_ascii=False),
        movement_style=timespan, style_or_period=timespan,
        classification=" / ".join(x for x in (classification, sub) if x),
        image_url=f"{image['iiif']}/full/!1600,1600/0/default.jpg",
        image_width=image.get("width"), image_height=image.get("height"),
    )
    raw = dict(r)
    raw["terms"] = list(terms or [])
    raw["open_access_image"] = dict(image)
    return Candidate(row=row, raw=raw, raw_ref=row["museum_record_url"], identifiers=identifiers,
                     type_hint=f"{classification} | {sub} | {medium}", official_payload=True)


def fetch_nga(
    client: PoliteClient,
    cursor: Mapping[str, Any],
    *,
    segment: str,
    page_size: int,
    objects_csv: Path | None = None,
    images_csv: Path | None = None,
    terms_csv: Path | None = None,
) -> PageResult:
    """NGA open-data bulk CSVs from the local source cache (scripts/fetch_bulk_open_data.sh). No network."""
    o_path = objects_csv or NGA_OBJECTS_CSV
    i_path = images_csv or NGA_IMAGES_CSV
    t_path = terms_csv or NGA_TERMS_CSV
    for path in (o_path, i_path):
        if not path.is_file():
            raise SourceUnavailable(f"local file missing: {path} (run scripts/fetch_bulk_open_data.sh nga)")
    images = _nga_image_index(i_path, i_path.stat().st_mtime)
    terms = _nga_terms_index(t_path, t_path.stat().st_mtime if t_path.is_file() else 0.0)
    start = int(cursor.get("row") or 0)
    csv.field_size_limit(10_000_000)
    cands: list[Candidate] = []
    scanned = 0
    total = 0
    with o_path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        for idx, rec in enumerate(csv.DictReader(fh)):  # streamed; never loads the whole file
            total = idx + 1
            if idx < start or scanned >= page_size:
                continue
            scanned += 1
            oid = str(rec.get("objectid") or "").strip()
            cand = normalize_nga(rec, images.get(oid), terms.get(oid))
            if cand:
                cands.append(cand)
    nxt = start + scanned
    return PageResult(cands, {"row": nxt, "total": total}, exhausted=nxt >= total, scanned=scanned)


# ----------------------------------------------------------------------------- AIC and Mia (local JSON dumps)


@functools.lru_cache(maxsize=4)
def _json_dump_index(root: Path, mtime: float) -> tuple[Path, ...]:
    """Every ``{id}.json`` under ``root`` (one level of sub-folders allowed), sorted by numeric id.

    Listed once per folder state (``mtime``) so a page never rescans 140k files.
    """
    files = [p for p in root.glob("*.json")] + [p for p in root.glob("*/*.json")]

    def key(p: Path) -> tuple[int, str]:
        return (int(p.stem), "") if p.stem.isdigit() else (1 << 62, p.stem)

    return tuple(sorted(files, key=key))


def _read_json(path: Path) -> Mapping[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def _fetch_json_dump(root: Path, normalize: Callable[[Mapping[str, Any]], Candidate | None],
                     cursor: Mapping[str, Any], page_size: int, hint: str) -> PageResult:
    if not root.is_dir():
        raise SourceUnavailable(f"local dump missing: {root} (run scripts/fetch_bulk_open_data.sh {hint})")
    files = _json_dump_index(root, root.stat().st_mtime)
    start = max(0, int(cursor.get("index") or 0))
    page = files[start:start + max(1, int(page_size))]
    cands = [c for c in (normalize(d) for d in map(_read_json, page) if d is not None) if c]
    nxt = start + len(page)
    return PageResult(cands, {"index": nxt, "total": len(files)}, exhausted=nxt >= len(files), scanned=len(page))


def fetch_aic_bulk(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int,
                   root: Path | None = None) -> PageResult:
    """AIC public data dump: each file is the API record, so ``normalize_aic`` applies unchanged. No network."""
    return _fetch_json_dump(root or AIC_BULK_DIR, normalize_aic, cursor, page_size, "aic")


def fetch_aic_any(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    """``aic:bulk`` reads the dump; every other AIC segment keeps the API walk (and its after_id cursor)."""
    if segment == "bulk":
        return fetch_aic_bulk(client, cursor, segment=segment, page_size=page_size)
    return fetch_aic(client, cursor, segment=segment, page_size=page_size)


_MIA_ARTIST_PART = re.compile(r"^\s*([a-z][a-z \-]*?)\s*:\s*(.+?)\s*$", re.I)
_MIA_NOT_THE_ARTIST = re.compile(r"\b(formerly attributed|previously attributed|once attributed)\b", re.I)


def mia_artist(value: Any) -> tuple[str, bool]:
    """First real ``artist:`` entry of Mia's role list; (name, resolved).

    ``"artist: A; artist: Formerly attributed to B"`` -> ``("A", True)``. A former attribution is
    never written as the artist; when nothing clean is left the row says Unknown Artist and is flagged.
    """
    text = str(value or "").strip()
    if not text:
        return "Unknown Artist", False
    parts = [p for p in text.split(";") if p.strip()]
    for part in parts:
        m = _MIA_ARTIST_PART.match(part)
        role, name = (m.group(1).lower(), m.group(2)) if m else ("artist", part.strip())
        if role != "artist" or _MIA_NOT_THE_ARTIST.search(name):
            continue
        return name, True
    return "Unknown Artist", False


def normalize_mia(d: Mapping[str, Any]) -> Candidate | None:
    """Mia open-data object JSON; rights checks match ``src/museums/mia.py`` exactly."""
    oid = str(d.get("id") or "").rstrip("/").rsplit("/", 1)[-1].strip()
    if not oid or str(d.get("image") or "").lower() != "valid":
        return None
    if str(d.get("rights_type") or "").strip().lower() not in MIA_OPEN_RIGHTS:
        return None
    if d.get("restricted") not in (None, 0, False, "0"):
        return None
    artist, resolved = mia_artist(d.get("artist"))
    classification = _text(d.get("classification"))
    object_name = _text(d.get("object_name"))
    medium = _text(d.get("medium"))
    culture = _text(d.get("culture"))
    country = _text(d.get("country"))
    row = _row(
        **open_rights("CC0-1.0"),
        canonical_id=f"mia_{oid}", museum_code="mia", source_object_id=oid, museum_name="Minneapolis Institute of Art",
        museum_record_url=f"https://collections.artsmia.org/art/{oid}", title=_text(d.get("title")) or "Untitled",
        artist_name=artist, creation_date=_text(d.get("dated")),
        artistic_technique_json=json.dumps([medium] if medium else [], ensure_ascii=False),
        culture=culture, movement_style=_text(d.get("style")), style_or_period=_text(d.get("style")),
        classification=classification or object_name, cultural_origin=culture or country,
        origin_place=", ".join(x for x in (country, _text(d.get("continent"))) if x),
        image_url=f"https://1.api.artsmia.org/full/{oid}.jpg",
        image_width=_int(d.get("image_width")), image_height=_int(d.get("image_height")),
    )
    return Candidate(row=row, raw=dict(d), raw_ref=f"https://collections.artsmia.org/art/{oid}",
                     notes=[] if resolved else ["artist_needs_verification"],
                     type_hint=f"{classification} | {object_name} | {medium}", official_payload=True)


def fetch_mia_bulk(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int,
                   root: Path | None = None) -> PageResult:
    """Mia ``collection-main`` dump (objects/{folder}/{id}.json). No network."""
    return _fetch_json_dump(root or MIA_BULK_DIR, normalize_mia, cursor, page_size, "mia")


def unavailable_nga(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
    """Kept for callers/tests that import it; the live registry now uses fetch_nga."""
    raise SourceUnavailable("NGA bulk CSVs are not cached locally (run scripts/fetch_bulk_open_data.sh nga)")


def unavailable_keyed(env: str) -> Callable[..., PageResult]:
    def _fetch(client: PoliteClient, cursor: Mapping[str, Any], *, segment: str, page_size: int) -> PageResult:
        if not os.environ.get(env, "").strip():
            raise SourceUnavailable(f"missing free API key {env}")
        raise SourceUnavailable("collector not enabled in this release (adapter exists in src/museums)")
    return _fetch


FETCHERS: dict[str, Callable[..., PageResult]] = {
    "cleveland": fetch_cleveland_any,
    "smk": fetch_smk,
    "aic": fetch_aic_any,
    "mia": fetch_mia_bulk,
    "met": fetch_met_any,
    "rijksmuseum": fetch_rijksmuseum,
    "walters": fetch_walters,
    "nga": fetch_nga,
    "wikidata": fetch_wikidata_any,
    "smithsonian": unavailable_keyed("SMITHSONIAN_API_KEY"),
    "europeana": unavailable_keyed("EUROPEANA_API_KEY"),
}
