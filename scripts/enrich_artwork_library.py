#!/usr/bin/env python3
"""Enrich library artworks with provenance-tracked metadata (Museum Research Engine stage 2).

Reads official museum records (APIs or the museums' own open-data CSVs) and
Wikidata, stores raw payloads, identifiers and facts in the additive tables
defined in ``src/artwork_enrichment.py``, then rebuilds the FTS index so
search sees trusted enrichment terms. ``normalized_artworks`` is never modified.

Safe to stop and re-run: payloads already fetched (ok / not_found) are reused,
errors are retried. Free sources only; polite per-host pacing.

    .venv/bin/python scripts/enrich_artwork_library.py --pilot-sample 200 --ids-out pilot_ids.json
    .venv/bin/python scripts/enrich_artwork_library.py --ids-file pilot_ids.json --backup
    .venv/bin/python scripts/enrich_artwork_library.py --tier publish_ready --backup
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_artwork_library import DEFAULT_DB_PATH, FTS_REBUILD_SQL, USER_AGENT  # noqa: E402
from src import artwork_enrichment as ae  # noqa: E402
from src.aic_image_policy import aic_request_headers  # noqa: E402
from src.curatorial_selector import parse_year_span  # noqa: E402

CACHE_DIR = DEFAULT_DB_PATH.parent / "source_cache"
BACKUP_DIR = DEFAULT_DB_PATH.parent / "backups"
NGA_TERMS_URL = "https://raw.githubusercontent.com/NationalGalleryOfArt/opendata/main/data/objects_terms.csv"
WALTERS_ART_URL = "https://raw.githubusercontent.com/WaltersArtMuseum/api-thewalters-org/master/art.csv"
WDQS_URL = "https://query.wikidata.org/sparql"
AIC_FIELDS = (
    "id,title,subject_titles,style_titles,description,short_description,provenance_text,"
    "exhibition_history,publication_history,place_of_origin,main_reference_number,"
    "artist_title,artist_display"  # src/museum_attribution.py reads "After ..." from artist_display
)
TERMINAL_STATUSES = ("ok", "not_found")


class Pacer:
    """Minimum interval between requests per host; honours Retry-After on 429."""

    def __init__(self, intervals: dict[str, float]):
        self.intervals = intervals
        self.last: dict[str, float] = {}
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.requests = 0
        self.bytes = 0

    def get(self, host_key: str, url: str, *, params: dict | None = None, headers: dict | None = None,
            timeout: float = 30.0) -> requests.Response:
        for attempt in range(4):
            wait = self.intervals.get(host_key, 0.5) - (time.monotonic() - self.last.get(host_key, 0.0))
            if wait > 0:
                time.sleep(wait)
            self.last[host_key] = time.monotonic()
            resp = self.session.get(url, params=params, headers=headers, timeout=timeout)
            self.requests += 1
            self.bytes += len(resp.content or b"")
            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After", "")
                time.sleep(float(retry_after) if retry_after.isdigit() else 5.0 * (attempt + 1))
                continue
            return resp
        return resp


PACER = Pacer({"aic": 1.1, "cleveland": 0.25, "met": 0.15, "mia": 0.3, "vam": 0.4, "rijks": 0.3,
               "wikidata": 1.5, "iconclass": 0.3})


# --- Scope ---------------------------------------------------------------------------


def load_scope(conn: sqlite3.Connection, *, tier: str | None, ids: Sequence[str] | None) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    cols = "canonical_id, museum_code, source_object_id, title, artist_name, creation_date, subjects_json, classification"
    if ids:
        rows = []
        for i in range(0, len(ids), 500):
            chunk = list(ids[i:i + 500])
            rows += conn.execute(
                f"SELECT {cols} FROM normalized_artworks WHERE canonical_id IN ({','.join('?' * len(chunk))})", chunk
            ).fetchall()
    else:
        rows = conn.execute(f"SELECT {cols} FROM normalized_artworks WHERE archive_tier = ?", (tier,)).fetchall()
    conn.row_factory = None
    return [dict(r) for r in rows]


PILOT_BUCKETS = {
    "mythology": r"\b(venus|narcissus|apollo|diana|bacchus|mars|mercury|hercules|cupid|psyche|orpheus|jupiter|juno|minerva|nymph|satyr|danae|leda|perseus|andromeda|echo|vulcan|actaeon|ariadne)\b",
    "religious": r"\b(madonna|annunciation|magdalen|magdalene|saint|st\.|christ|crucifixion|holy family|virgin|adoration|nativity|pieta|baptism|apostle|judith|david)\b",
    "architecture": r"\b(interior|church|cathedral|nave|chapel|basilica|cloister|facade|palace|ruins?|temple)\b",
    "still_life_genre": r"\b(still life|fish|flowers|fruit|vanitas|tavern|kitchen|market|card players|merry company|peasants?)\b",
    "history_events": r"\b(battle|siege|death of|surrender|coronation|revolution|massacre|execution|oath|landing)\b",
    "city_place": r"\b(amsterdam|venice|paris|rome|london|haarlem|delft|view of|canal|harbou?r)\b",
    "philosophy": r"\b(socrates|plato|diogenes|philosopher|democritus|heraclitus|aristotle|seneca)\b",
}


def pilot_sample(rows: list[dict[str, Any]], size: int, seed: int = 20261207) -> list[str]:
    """Stratified pilot: problem-area buckets first, balanced across museums, then random fill."""
    rng = random.Random(seed)
    by_bucket: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        text = f"{r['title']} {r['subjects_json'][:400]}".lower()
        for bucket, pattern in PILOT_BUCKETS.items():
            if re.search(pattern, text):
                by_bucket[bucket].append(r)
    chosen: dict[str, str] = {}
    per_bucket = max(1, int(size * 0.8) // len(PILOT_BUCKETS))
    museum_cap = size // max(1, len({r["museum_code"] for r in rows})) + 3
    totals: Counter[str] = Counter()
    for bucket, items in by_bucket.items():
        rng.shuffle(items)
        museums: Counter[str] = Counter()
        taken = 0
        for r in sorted(items, key=lambda x: museums[x["museum_code"]]):
            if taken >= per_bucket:
                break
            if (r["canonical_id"] in chosen or museums[r["museum_code"]] >= 3
                    or totals[r["museum_code"]] >= museum_cap):
                continue
            chosen[r["canonical_id"]] = bucket
            museums[r["museum_code"]] += 1
            totals[r["museum_code"]] += 1
            taken += 1
    rest = [r for r in rows if r["canonical_id"] not in chosen]
    rng.shuffle(rest)
    museum_counts = Counter(r["museum_code"] for r in rows if r["canonical_id"] in chosen)
    for r in sorted(rest, key=lambda x: museum_counts[x["museum_code"]]):
        if len(chosen) >= size:
            break
        if museum_counts[r["museum_code"]] >= museum_cap:
            continue
        chosen[r["canonical_id"]] = "random"
        museum_counts[r["museum_code"]] += 1
    return list(chosen)


# --- Official museum fetchers -------------------------------------------------------------


def _json_or_none(resp: requests.Response) -> tuple[str, Any]:
    if resp.status_code == 404:
        return "not_found", None
    if resp.status_code != 200:
        return f"http_{resp.status_code}", None
    try:
        return "ok", resp.json()
    except ValueError:
        return "bad_json", None


def fetch_cleveland(oid: str) -> tuple[str, Any, str]:
    url = f"https://openaccess-api.clevelandart.org/api/artworks/{oid}"
    status, data = _json_or_none(PACER.get("cleveland", url))
    return status, (data or {}).get("data") if data else None, url


def fetch_met(oid: str) -> tuple[str, Any, str]:
    url = f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{oid}"
    status, data = _json_or_none(PACER.get("met", url))
    return status, data, url


def fetch_mia(oid: str) -> tuple[str, Any, str]:
    url = f"https://search.artsmia.org/id/{oid}"
    status, data = _json_or_none(PACER.get("mia", url))
    return status, data, url


def fetch_vam(oid: str) -> tuple[str, Any, str]:
    url = f"https://api.vam.ac.uk/v2/museumobject/{oid}"
    status, data = _json_or_none(PACER.get("vam", url))
    return status, (data or {}).get("record") if data else None, url


def fetch_rijks(object_number: str) -> tuple[str, Any, str]:
    """Object number -> Linked Art object -> VisualItem -> Iconclass notations."""
    search = PACER.get("rijks", "https://data.rijksmuseum.nl/search/collection", params={"objectNumber": object_number})
    status, data = _json_or_none(search)
    items = (data or {}).get("orderedItems") or []
    if status != "ok" or not items:
        return (status if status != "ok" else "not_found"), None, search.url
    obj_uri = items[0]["id"]
    accept = {"Accept": "application/ld+json"}
    status, obj = _json_or_none(PACER.get("rijks", obj_uri, params={"_profile": "la-framed"}, headers=accept))
    if status != "ok":
        return status, None, obj_uri
    shows = [s.get("id") for s in obj.get("shows") or [] if isinstance(s, dict) and s.get("id")]
    notations: list[str] = []
    for vis_uri in shows[:2]:
        vstatus, vis = _json_or_none(PACER.get("rijks", vis_uri, params={"_profile": "la-framed"}, headers=accept))
        if vstatus != "ok":
            continue
        for node in vis.get("represents_instance_of_type") or []:
            for eq in [node, *(node.get("equivalent") or [])] if isinstance(node, dict) else []:
                ident = str(eq.get("id") or "")
                if "iconclass.org/" in ident:
                    notations.append(requests.utils.unquote(ident.split("iconclass.org/", 1)[1]))
        if not notations:
            # Some records nest the Iconclass URI elsewhere; fall back to a text scan.
            notations += [requests.utils.unquote(m) for m in re.findall(r"iconclass\.org/([^\"\s]+)", json.dumps(vis))]
    payload = {"object_number": object_number, "object_uri": obj_uri, "visual_items": shows,
               "iconclass": list(dict.fromkeys(notations))}
    return "ok", payload, obj_uri


def fetch_aic_batch(oids: Sequence[str]) -> dict[str, tuple[str, Any, str]]:
    url = "https://api.artic.edu/api/v1/artworks"
    resp = PACER.get("aic", url, params={"ids": ",".join(oids), "fields": AIC_FIELDS, "limit": len(oids)},
                     headers=aic_request_headers(url, {"User-Agent": USER_AGENT}))
    status, data = _json_or_none(resp)
    out: dict[str, tuple[str, Any, str]] = {}
    if status != "ok":
        return {oid: (status, None, url) for oid in oids}
    found = {str(d.get("id")): d for d in data.get("data") or []}
    for oid in oids:
        rec_url = f"https://api.artic.edu/api/v1/artworks/{oid}"
        out[oid] = ("ok", found[oid], rec_url) if oid in found else ("not_found", None, rec_url)
    return out


def _cached_csv(url: str, name: str, refresh: bool) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / name
    if refresh or not path.exists():
        resp = PACER.get("github", url, timeout=120)
        resp.raise_for_status()
        path.write_bytes(resp.content)
    return path


def csv_lookup_nga(oids: set[str], refresh: bool) -> dict[str, list[dict[str, str]]]:
    path = _cached_csv(NGA_TERMS_URL, "nga_objects_terms.csv", refresh)
    out: dict[str, list[dict[str, str]]] = defaultdict(list)
    with path.open(encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            if row.get("objectid") in oids:
                out[row["objectid"]].append({k: row.get(k, "") for k in ("termid", "termtype", "term")})
    return out


def csv_lookup_walters(oids: set[str], refresh: bool) -> dict[str, dict[str, str]]:
    path = _cached_csv(WALTERS_ART_URL, "walters_art.csv", refresh)
    keep = ("ObjectID", "AccessionNumber", "Title", "Style", "Period", "Description", "Keywords", "Provenance",
            "Exhibitions", "ResourceURL")
    out: dict[str, dict[str, str]] = {}
    csv.field_size_limit(10_000_000)
    with path.open(encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            if row.get("ObjectID") in oids:
                out[row["ObjectID"]] = {k: row.get(k, "") for k in keep}
    return out


SINGLE_FETCHERS: dict[str, Callable[[str], tuple[str, Any, str]]] = {
    "cleveland": fetch_cleveland,
    "met": fetch_met,
    "mia": fetch_mia,
    "vam": fetch_vam,
    "rijksmuseum": fetch_rijks,
}


def _needs_fetch(conn: sqlite3.Connection, cid: str, source: str, refresh: bool) -> bool:
    if refresh:
        return True
    cached = ae.get_raw(conn, cid, source)
    return cached is None or cached[0] not in TERMINAL_STATUSES


def apply_official(conn: sqlite3.Connection, row: dict[str, Any], status: str, payload: Any, ref: str,
                   stats: Counter) -> None:
    museum, cid = row["museum_code"], row["canonical_id"]
    source = f"museum:{museum}"
    ae.store_raw(conn, cid, source, status=status, payload=payload, source_ref=ref)
    stats[f"{museum}:{status}"] += 1
    if status != "ok" or not payload:
        return
    facts, ids = ae.OFFICIAL_EXTRACTORS[museum](payload)
    stats["facts_official"] += ae.replace_facts(conn, cid, source, facts, source_ref=ref)
    for scheme, value, method in ids:
        ae.upsert_identifier(conn, cid, scheme, value, source=source, match_method=method,
                             confidence="high", status="source_asserted")


def run_official(conn: sqlite3.Connection, rows: list[dict[str, Any]], *, refresh: bool, stats: Counter) -> None:
    by_museum: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["museum_code"] in ae.OFFICIAL_EXTRACTORS and _needs_fetch(conn, r["canonical_id"], f"museum:{r['museum_code']}", refresh):
            by_museum[r["museum_code"]].append(r)
    # Inventory numbers that are already our source ids.
    for r in rows:
        if r["museum_code"] in ("smk", "rijksmuseum"):
            ae.upsert_identifier(conn, r["canonical_id"], "accession_number", r["source_object_id"],
                                 source="library", match_method="source_object_id", confidence="high",
                                 status="source_asserted")
    for museum, items in by_museum.items():
        print(f"[official] {museum}: {len(items)} to fetch", flush=True)
        if museum == "aic":
            for i in range(0, len(items), 50):
                chunk = items[i:i + 50]
                results = fetch_aic_batch([r["source_object_id"] for r in chunk])
                for r in chunk:
                    apply_official(conn, r, *results[r["source_object_id"]], stats)
                conn.commit()
        elif museum == "nga":
            terms = csv_lookup_nga({r["source_object_id"] for r in items}, refresh)
            for r in items:
                found = terms.get(r["source_object_id"])
                apply_official(conn, r, "ok" if found else "not_found", {"terms": found} if found else None,
                               f"{NGA_TERMS_URL}#objectid={r['source_object_id']}", stats)
            conn.commit()
        elif museum == "walters":
            recs = csv_lookup_walters({r["source_object_id"] for r in items}, refresh)
            for r in items:
                found = recs.get(r["source_object_id"])
                apply_official(conn, r, "ok" if found else "not_found", found,
                               f"{WALTERS_ART_URL}#ObjectID={r['source_object_id']}", stats)
            conn.commit()
        else:
            fetcher = SINGLE_FETCHERS[museum]
            for n, r in enumerate(items, 1):
                try:
                    status, payload, ref = fetcher(r["source_object_id"])
                except requests.RequestException as error:
                    status, payload, ref = f"error:{type(error).__name__}", None, ""
                apply_official(conn, r, status, payload, ref, stats)
                if n % 25 == 0:
                    conn.commit()
                    print(f"  {museum} {n}/{len(items)}", flush=True)
            conn.commit()


# --- Wikidata ------------------------------------------------------------------------------


def sparql(query: str) -> list[dict[str, Any]]:
    resp = PACER.get("wikidata", WDQS_URL, params={"query": query, "format": "json"}, timeout=90)
    resp.raise_for_status()
    return resp.json()["results"]["bindings"]


def _lit(values: Iterable[str]) -> str:
    return " ".join(json.dumps(str(v)) for v in values)


def _qid(binding: dict[str, Any], key: str) -> str:
    return binding[key]["value"].rsplit("/", 1)[-1]


def find_wikidata_candidates(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> dict[str, dict[str, set[str]]]:
    """cid -> {qid: {methods}} from exact museum-ID properties and inventory+collection."""
    cands: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    by_museum: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_museum[r["museum_code"]].append(r)
    accession = defaultdict(set)
    for cid, value in conn.execute(
        "SELECT canonical_id, value FROM artwork_identifiers WHERE scheme='accession_number'"
    ):
        accession[cid].add(value)
    for museum, items in by_museum.items():
        prop = ae.WIKIDATA_MUSEUM_ID_PROPS.get(museum)
        if prop:
            index = {r["source_object_id"]: r["canonical_id"] for r in items}
            keys = list(index)
            for i in range(0, len(keys), 200):
                q = f"SELECT ?item ?v WHERE {{ VALUES ?v {{ {_lit(keys[i:i + 200])} }} ?item wdt:{prop} ?v . }}"
                for b in sparql(q):
                    cands[index[b["v"]["value"]]][_qid(b, "item")].add(f"museum_id:{prop}")
        coll = ae.WIKIDATA_COLLECTIONS.get(museum)
        if coll:
            inv_index: dict[str, list[str]] = defaultdict(list)
            for r in items:
                for value in accession.get(r["canonical_id"], ()):
                    inv_index[value].append(r["canonical_id"])
            keys = list(inv_index)
            for i in range(0, len(keys), 150):
                q = (
                    f"SELECT DISTINCT ?item ?v WHERE {{ VALUES ?v {{ {_lit(keys[i:i + 150])} }} "
                    f"{{ ?item p:P217 ?st . ?st ps:P217 ?v ; pq:P195 wd:{coll} . }} UNION "
                    f"{{ ?item wdt:P217 ?v ; wdt:P195 wd:{coll} . }} }}"
                )
                for b in sparql(q):
                    for cid in inv_index[b["v"]["value"]]:
                        cands[cid][_qid(b, "item")].add("inventory_in_collection")
    for cid, value in conn.execute(
        "SELECT canonical_id, value FROM artwork_identifiers WHERE scheme='wikidata_qid' AND match_method='museum_declared'"
    ):
        if cid in {r["canonical_id"] for r in rows}:
            cands[cid][value].add("museum_declared")
    return cands


def fetch_wikidata_props(qids: Sequence[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {q: {"props": defaultdict(list), "creators": [], "years": []} for q in qids}
    for i in range(0, len(qids), 80):
        chunk = " ".join(f"wd:{q}" for q in qids[i:i + 80])
        q = (
            f"SELECT ?item ?p ?val ?valLabel WHERE {{ VALUES ?item {{ {chunk} }} "
            "VALUES ?p { wdt:P180 wdt:P1257 wdt:P136 wdt:P135 wdt:P921 wdt:P170 wdt:P571 } "
            "?item ?p ?val . SERVICE wikibase:label { bd:serviceParam wikibase:language \"en\". } }"
        )
        for b in sparql(q):
            qid, pid = _qid(b, "item"), b["p"]["value"].rsplit("/", 1)[-1]
            raw = b["val"]["value"]
            label = b.get("valLabel", {}).get("value", raw)
            entry = out[qid]
            if pid == "P170":
                entry["creators"].append(label)
            elif pid == "P571":
                m = re.match(r"^[+-]?(\d{3,4})", raw)
                if m:
                    entry["years"].append(int(m.group(1)))
            else:
                vid = raw.rsplit("/", 1)[-1] if raw.startswith("http") else raw
                pair = (vid, label)
                if pair not in entry["props"][pid]:
                    entry["props"][pid].append(pair)
    return out


def run_wikidata(conn: sqlite3.Connection, rows: list[dict[str, Any]], *, refresh: bool, stats: Counter) -> None:
    todo = [r for r in rows if _needs_fetch(conn, r["canonical_id"], "wikidata", refresh)]
    print(f"[wikidata] {len(todo)} artworks to match", flush=True)
    if not todo:
        return
    cands = find_wikidata_candidates(conn, todo)
    qid_owners: dict[str, set[str]] = defaultdict(set)
    for cid, by_qid in cands.items():
        for qid in by_qid:
            qid_owners[qid].add(cid)
    resolved: dict[str, str] = {}
    for r in todo:
        cid = r["canonical_id"]
        by_qid = cands.get(cid) or {}
        if not by_qid:
            ae.store_raw(conn, cid, "wikidata", status="not_found", payload=None)
            stats["wikidata:no_match"] += 1
            continue
        if len(by_qid) > 1 or any(len(qid_owners[q]) > 1 for q in by_qid):
            for qid, methods in by_qid.items():
                ae.upsert_identifier(conn, cid, "wikidata_qid", qid, source="wikidata", match_method="+".join(sorted(methods)),
                                     confidence="low", status="ambiguous",
                                     note=f"candidates={sorted(by_qid)} owners={sorted(qid_owners[qid])}")
            ae.store_raw(conn, cid, "wikidata", status="ok", payload={"ambiguous": {q: sorted(m) for q, m in by_qid.items()}})
            ae.replace_facts(conn, cid, "wikidata", [], source_ref=None)
            stats["wikidata:ambiguous"] += 1
            continue
        resolved[cid] = next(iter(by_qid))
    props = fetch_wikidata_props(sorted(set(resolved.values())))
    rows_by_id = {r["canonical_id"]: r for r in todo}
    for cid, qid in resolved.items():
        r, wd = rows_by_id[cid], props.get(qid) or {"props": {}, "creators": [], "years": []}
        verdict, notes = ae.wikidata_sanity(
            artist_name=r["artist_name"], year_span=parse_year_span(r["creation_date"]),
            wd_creators=wd["creators"], wd_years=wd["years"],
        )
        methods = sorted(cands[cid][qid])
        if verdict == "review" and "museum_declared" in methods and not any(n.startswith("date_") for n in notes):
            # The holding museum itself links this QID; a creator-spelling difference is not doubt.
            verdict = "ok"
        status = {"ok": "verified", "review": "needs_review"}.get(verdict, "conflict")
        ae.upsert_identifier(conn, cid, "wikidata_qid", qid, source="wikidata", match_method="+".join(methods),
                             confidence={"ok": "high", "review": "medium"}.get(verdict, "low"), status=status,
                             note=";".join(notes) or None)
        ref = f"https://www.wikidata.org/wiki/{qid}"
        payload = {"qid": qid, "methods": methods, "verdict": verdict, "notes": notes,
                   "props": {k: v for k, v in wd["props"].items()}, "creators": wd["creators"], "years": wd["years"]}
        ae.store_raw(conn, cid, "wikidata", status="ok", payload=payload, source_ref=ref)
        stats[f"wikidata:{verdict}"] += 1
        stats["facts_wikidata"] += ae.replace_facts(conn, cid, "wikidata", ae.wikidata_facts(wd["props"], verdict=verdict),
                                                    source_ref=ref)
    conn.commit()


def run_iconclass_labels(conn: sqlite3.Connection, stats: Counter) -> None:
    have = {r[0] for r in conn.execute("SELECT term_id FROM vocabulary_terms WHERE scheme='iconclass'")}
    notations = sorted({r[0] for r in conn.execute(
        "SELECT DISTINCT value_id FROM artwork_facts WHERE field='iconclass' AND value_id IS NOT NULL")} - have)
    print(f"[iconclass] {len(notations)} labels to fetch", flush=True)
    for n, notation in enumerate(notations, 1):
        url = f"https://iconclass.org/{quote(notation, safe='')}.json"
        try:
            resp = PACER.get("iconclass", url)
            data = resp.json() if resp.status_code == 200 else None
        except (requests.RequestException, ValueError):
            data = None
        label = ((data or {}).get("txt") or {}).get("en") if isinstance(data, dict) else None
        conn.execute("INSERT OR REPLACE INTO vocabulary_terms VALUES (?,?,?,?,?)",
                     ("iconclass", notation, label, ae.utc_now(), json.dumps(data, ensure_ascii=False) if data else None))
        stats["iconclass:labelled" if label else "iconclass:unlabelled"] += 1
        if n % 50 == 0:
            conn.commit()
    conn.commit()


def rebuild_fts_with_enrichment(conn: sqlite3.Connection) -> None:
    ae.register_sql_functions(conn)
    conn.executescript(FTS_REBUILD_SQL)


def backup_db(db_path: Path) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    target = BACKUP_DIR / f"{db_path.stem}.{time.strftime('%Y%m%dT%H%M%S')}.sqlite3"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(target)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--tier", default="publish_ready")
    parser.add_argument("--ids-file", type=Path, help="JSON list of canonical_ids to enrich")
    parser.add_argument("--pilot-sample", type=int, help="Only write a stratified pilot id list and exit")
    parser.add_argument("--ids-out", type=Path)
    parser.add_argument("--stages", default="official,wikidata,iconclass,fts")
    parser.add_argument("--refresh", action="store_true", help="Refetch even cached ok/not_found payloads")
    parser.add_argument("--backup", action="store_true", help="Consistent SQLite backup before writing")
    parser.add_argument("--stats-out", type=Path)
    args = parser.parse_args(argv)

    conn = sqlite3.connect(args.db, timeout=30)
    ae.ensure_schema(conn)
    ids = json.loads(args.ids_file.read_text()) if args.ids_file else None
    rows = load_scope(conn, tier=args.tier, ids=ids)
    if args.pilot_sample:
        sample = pilot_sample(rows, args.pilot_sample)
        out = args.ids_out or Path("pilot_ids.json")
        out.write_text(json.dumps(sample, indent=1))
        print(f"wrote {len(sample)} pilot ids to {out}")
        return 0
    if args.backup:
        print(f"backup: {backup_db(args.db)}", flush=True)
    stages = set(args.stages.split(","))
    stats: Counter = Counter()
    started = time.perf_counter()
    try:
        if "official" in stages:
            run_official(conn, rows, refresh=args.refresh, stats=stats)
        if "wikidata" in stages:
            run_wikidata(conn, rows, refresh=args.refresh, stats=stats)
        if "iconclass" in stages:
            run_iconclass_labels(conn, stats)
        if "fts" in stages:
            rebuild_fts_with_enrichment(conn)
    finally:
        conn.commit()
        conn.close()
    stats["scope"] = len(rows)
    stats["http_requests"] = PACER.requests
    stats["http_bytes"] = PACER.bytes
    stats["elapsed_s"] = round(time.perf_counter() - started, 1)
    print(json.dumps(dict(sorted(stats.items())), indent=1))
    if args.stats_out:
        args.stats_out.write_text(json.dumps(dict(sorted(stats.items())), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
