#!/usr/bin/env python3
"""Compare the museum and date of the library's Wikidata rows with the items' statements, and correct them.

Rows were written with whichever collection the importer walked first, so a work listed by two collections
could name the wrong one ("Ophelia": National Gallery instead of Tate). This reads each item's statements and
applies the importers' own rules (``src/wikidata_claims.py``).

Two steps, so the rows the owner approves are the rows written:

    # 1. dry run: reads the DB read-only, asks Wikidata, writes <out>/results.jsonl and report.json
    python3 scripts/audit_wikidata_museums.py --out <dir>

    # 2. after the owner's yes: backs up the DB, then writes exactly the changes of that results file
    python3 scripts/audit_wikidata_museums.py --out <dir> --apply museum,exclude,date

What Wikidata said is kept in <out>/claims.jsonl and places.json, and a later run starts from there (10 requests
a minute, about 35 minutes for 15,000 rows). Every row gets one museum verdict:

* same: the row names a current holder, or a part or parent of it
* rename: the right collection under a wrong name (Tate shown as "Tate Britain")
* change: the row's museum is no current holder, only owns the work (a state collection, a dealer), or passed
  its works on to the museum where Wikidata locates this one (``TRANSFERRED``)
* exclude: the row or a current collection names a museum whose images are never published
  (src/rights_policy.py). Written as its own field: the row gets that name and moves to licence_excluded
* review: Wikidata names no current museum, only an owner, or several museums; reported, not written. With two
  current museums the work is often on deposit (Velazquez's Mariana: Thyssen, shown at the MNAC in Barcelona),
  so the row is not wrong

A date is written only when Wikidata states a usable one that differs; a row is never left undated. ``--queue`` and ``--specs`` list waiting packages and curated specs that
hold an affected work; they are never changed here.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_artwork_library import _extract_century  # noqa: E402
from src import wikidata_claims as wc  # noqa: E402
from src.artwork_enrichment import register_sql_functions  # noqa: E402
from src.library_collection import refresh_fts  # noqa: E402
from src.rights_policy import is_non_commercial_source  # noqa: E402

DEFAULT_DB = ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"
DEFAULT_QUEUE = ROOT / "data" / "feed_queue" / "queue.json"
DEFAULT_SPECS = ROOT / "data" / "autopilot" / "curated"
REQUEST_GAP_S = 7.0      # 429 after 10 requests a minute (2026-12-19)
RETRIES = 5
# Names the old importers gave a collection that are not its name: value -> item, and the place it would be true for.
WRONG_NAMES = {"Tate Britain": ("Q430682", "Q195436"), "Department of Paintings of the Louvre": ("Q3044768", "")}
# Museums whose works moved to another one while Wikidata still lists both: National Gallery -> Tate, Louvre ->
# Musée d'Orsay, Kunsthistorisches Museum -> Belvedere.
TRANSFERRED = {("Q180788", "Q430682"), ("Q3044768", "Q23402"), ("Q19675", "Q23402"), ("Q95569", "Q303139")}
PROPS = ("P195", "P276", "P571")

CORRECTION_TABLE = ("CREATE TABLE IF NOT EXISTS wikidata_museum_correction (canonical_id TEXT PRIMARY KEY, "
                    "previous_museum_name TEXT NOT NULL, previous_subjects_json TEXT NOT NULL, "
                    "previous_archive_tier TEXT, previous_rights_state TEXT, "
                    "new_museum_name TEXT NOT NULL, verdict TEXT NOT NULL, reason TEXT NOT NULL, corrected_at TEXT NOT NULL)")

# Same table as the correction of 2026-12-19, which applied the importer's rules of that day.
DATE_TABLE = ("CREATE TABLE IF NOT EXISTS wikidata_date_correction (canonical_id TEXT PRIMARY KEY, "
              "previous_creation_date TEXT, previous_century INTEGER, new_creation_date TEXT NOT NULL, "
              "new_century INTEGER, corrected_at TEXT NOT NULL)")


def select_rows(conn: sqlite3.Connection, tiers: Iterable[str]) -> list[dict[str, Any]]:
    keys = ("canonical_id", "source_object_id", "title", "artist_name", "museum_name", "creation_date", "archive_tier")
    tiers = list(tiers)
    sql = (f"SELECT {', '.join(keys)} FROM normalized_artworks WHERE museum_code = 'wikidata' "
           f"AND archive_tier IN ({', '.join('?' * len(tiers))}) ORDER BY canonical_id")
    return [dict(zip(keys, r)) for r in conn.execute(sql, tiers)]


def polite_ask(session: Any, sleep: Callable[[float], None] = time.sleep) -> wc.Ask:
    def ask(params: Mapping[str, str]) -> Mapping[str, Any]:
        for attempt in range(RETRIES + 1):
            sleep(REQUEST_GAP_S)
            try:
                resp = session.get(wc.ENTITY_API, params=params, timeout=(10, 90))
            except requests.RequestException as error:
                problem, wait = type(error).__name__, 30.0
            else:
                payload = resp.json() if resp.status_code == 200 else {}
                if payload and not payload.get("error"):
                    return payload
                retry = str(resp.headers.get("Retry-After", ""))
                problem = (payload.get("error") or {}).get("code") or f"HTTP {resp.status_code}"
                wait = max(30.0, float(retry) if retry.isdigit() else 0.0)
            if attempt < RETRIES:
                print(f"  {problem}: waiting {wait:.0f} s", file=sys.stderr, flush=True)
                sleep(wait)
        raise SystemExit(f"Wikidata did not answer ({problem}); run again to continue from the saved statements")
    return ask


def read_statements(qids: list[str], path: Path, ask: wc.Ask) -> dict[str, Mapping[str, Any]]:
    """qid -> statements, from ``path`` where already read, else from Wikidata (saved after every request)."""
    known: dict[str, Mapping[str, Any]] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            known[entry["qid"]] = entry["claims"]
    left = [q for q in dict.fromkeys(qids) if q not in known]
    with path.open("a", encoding="utf-8") as out:
        for start in range(0, len(left), wc.BATCH):
            chunk = left[start:start + wc.BATCH]
            found = wc.read_claims(chunk, ask)
            for qid in chunk:   # a deleted item is kept as "no statements": it ends up under review
                known[qid] = {p: (found.get(qid) or {}).get(p) or [] for p in PROPS}
                out.write(json.dumps({"qid": qid, "claims": known[qid]}) + "\n")
            out.flush()
            if (start // wc.BATCH) % 20 == 0:
                print(f"  {start + len(chunk)}/{len(left)} items read", file=sys.stderr, flush=True)
    return known


def load_places(path: Path) -> dict[str, wc.Place]:
    if not path.is_file():
        return {}
    return {q: wc.Place(q, label, tuple(parents))
            for q, (label, parents) in json.loads(path.read_text(encoding="utf-8")).items()}


def names_to_items(places: Mapping[str, wc.Place]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for qid, place in places.items():
        out[place.label].add(qid)
        out[place.name].add(qid)
    for name, (qid, _) in WRONG_NAMES.items():
        out[name].add(qid)
    return out


def judge(museum_name: str, claims: Mapping[str, Any], places: Mapping[str, wc.Place],
          items: Mapping[str, set[str]]) -> tuple[str, str, str]:
    """(verdict, new museum name or '', reason) for one row."""
    choice = wc.choose_museum(claims, places)
    barred = museum_name if is_non_commercial_source(museum_name) else choice and wc.never_published(choice, places)
    if barred:
        return "exclude", barred, "never_published_museum"
    if choice is None:
        return "review", "", "no_current_museum"
    now = items.get(museum_name, set())
    if choice.reason == "ambiguous" and not all(any(wc.related(q, other, places) for q in now)
                                                for other in (choice.qid, *choice.others)):
        return "review", "", "several_museums"
    if choice.qid in now:
        true_at = WRONG_NAMES.get(museum_name, ("", None))[1]
        if true_at is None or true_at in wc.located_at(claims):
            return "same", "", choice.reason
        return "rename", choice.name, choice.reason
    if any(wc.related(q, choice.qid, places) for q in now):
        return "same", "", "part_of"
    if wc.kind(places[choice.qid]) != 0:
        return "review", choice.name, "not_clearly_a_museum"
    current = now & set(choice.others)
    if any(wc.kind(places[q]) == 0 and (q, choice.qid) not in TRANSFERRED for q in current):
        return "review", choice.name, "located_at_another_museum"
    return "change", choice.name, choice.reason if current else "row_museum_not_current"


def audit(rows: list[dict[str, Any]], claims: Mapping[str, Mapping[str, Any]],
          places: Mapping[str, wc.Place]) -> list[dict[str, Any]]:
    items, out = names_to_items(places), []
    for row in rows:
        statements = claims.get(row["source_object_id"]) or {}
        verdict, museum, reason = judge(row["museum_name"], statements, places, items)
        out.append({"canonical_id": row["canonical_id"], "title": row["title"], "artist": row["artist_name"],
                    "tier": row["archive_tier"], "museum": row["museum_name"], "verdict": verdict,
                    "new_museum": museum, "reason": reason, "date": row["creation_date"] or "",
                    "wikidata_date": wc.date_of(row["source_object_id"], statements)})
    return out


def _ids(document: Any) -> set[str]:
    return set(re.findall(r"wikidata_Q\d+", json.dumps(document)))


def waiting_hits(results: list[dict[str, Any]], queue: Path, specs: Path) -> dict[str, list[dict[str, Any]]]:
    """Waiting packages and curated specs (also held ones) with a work whose museum is not ``same``."""
    wrong = {r["canonical_id"]: r for r in results if r["verdict"] != "same"}
    out: dict[str, list[dict[str, Any]]] = {"queue": [], "specs": []}
    packages = json.loads(queue.read_text(encoding="utf-8")).get("packages") or [] if queue.is_file() else []
    for package in packages:
        if package.get("state") in ("READY", "CLAIMED"):
            meta = (package.get("content") or {}).get("publication_metadata") or {}
            out["queue"] += [{"package": package.get("id"), "studio_package": meta.get("studio_package_id"), **wrong[i]}
                             for i in sorted(_ids(package) & set(wrong))]
    for path in sorted(specs.rglob("*.json")) if specs.is_dir() else []:
        out["specs"] += [{"spec": str(path.relative_to(specs)), **wrong[i]}
                         for i in sorted(_ids(json.loads(path.read_text(encoding="utf-8"))) & set(wrong))]
    return out


def report(results: list[dict[str, Any]], hits: Mapping[str, Any]) -> dict[str, Any]:
    moves = Counter((r["verdict"], r["museum"], r["new_museum"]) for r in results if r["verdict"] != "same")
    return {"rows": len(results), "verdicts": dict(Counter(r["verdict"] for r in results).most_common()),
            "reasons": {f"{v}:{why}": n for (v, why), n in
                        Counter((r["verdict"], r["reason"]) for r in results).most_common()},
            "moves": [{"verdict": v, "from": a, "to": b, "rows": n} for (v, a, b), n in moves.most_common()],
            "date_differs": sum(r["date"] != r["wikidata_date"] for r in results), "waiting": hits}


def backup(db: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = db.parent / "backups" / f"{db.stem}.before_wikidata_museums_{stamp}.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    src, dst = sqlite3.connect(f"file:{db}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        src.close()
        dst.close()
    if ok != "ok":
        raise SystemExit(f"backup integrity check failed: {ok}")
    return target


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_museums(conn: sqlite3.Connection, results: list[dict[str, Any]],
                  verdicts: tuple[str, ...] = ("change", "rename")) -> tuple[list[str], int]:
    """(ids written, rows skipped because they no longer name the museum the audit saw)."""
    conn.execute(CORRECTION_TABLE)
    written, skipped = [], 0
    for r in results:
        if r["verdict"] not in verdicts:
            continue
        row = conn.execute("SELECT museum_name, subjects_json, archive_tier, rights_state FROM normalized_artworks "
                           "WHERE canonical_id = ?", (r["canonical_id"],)).fetchone()
        if row is None or row[0] != r["museum"]:
            skipped += 1
            continue
        # The importers also put the museum among the subjects, where the search index reads it.
        subjects = [r["new_museum"] if s == row[0] else s for s in json.loads(row[1] or "[]")]
        conn.execute("INSERT OR IGNORE INTO wikidata_museum_correction VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (r["canonical_id"], *row, r["new_museum"], r["verdict"], r["reason"], _now()))
        conn.execute("UPDATE normalized_artworks SET museum_name = ?, subjects_json = ? WHERE canonical_id = ?",
                     (r["new_museum"], json.dumps(subjects, ensure_ascii=False), r["canonical_id"]))
        written.append(r["canonical_id"])
    return written, skipped


def write_exclusions(conn: sqlite3.Connection, results: list[dict[str, Any]]) -> tuple[list[str], int]:
    """Name the museum that bars publishing and close the row, as src/commons_licence.py does for a "no"."""
    written, skipped = write_museums(conn, results, ("exclude",))
    conn.executemany("UPDATE normalized_artworks SET archive_tier = 'licence_excluded', rights_state = 'licence_not_open' "
                     "WHERE canonical_id = ?", [(cid,) for cid in written])
    return written, skipped


def write_dates(conn: sqlite3.Connection, results: list[dict[str, Any]]) -> tuple[list[str], int]:
    """(ids written, rows skipped because their date changed since the audit)."""
    conn.execute(DATE_TABLE)
    written, skipped = [], 0
    for r in results:
        if not r["wikidata_date"] or r["wikidata_date"] == r["date"]:
            continue
        row = conn.execute("SELECT creation_date, century FROM normalized_artworks WHERE canonical_id = ?",
                           (r["canonical_id"],)).fetchone()
        if row is None or (row[0] or "") != r["date"]:
            skipped += 1
            continue
        named = re.match(r"(\d+)(?:st|nd|rd|th) century", r["wikidata_date"])
        century = int(named.group(1)) if named else _extract_century(r["wikidata_date"]) or row[1]
        # The first recorded previous value stays; what is written now replaces the earlier new value.
        conn.execute("INSERT INTO wikidata_date_correction VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(canonical_id) DO UPDATE "
                     "SET new_creation_date = excluded.new_creation_date, new_century = excluded.new_century, "
                     "corrected_at = excluded.corrected_at",
                     (r["canonical_id"], row[0], row[1], r["wikidata_date"], century, _now()))
        conn.execute("UPDATE normalized_artworks SET creation_date = ?, century = ? WHERE canonical_id = ?",
                     (r["wikidata_date"], century, r["canonical_id"]))
        written.append(r["canonical_id"])
    return written, skipped


WRITERS = {"museum": write_museums, "exclude": write_exclusions, "date": write_dates}


def apply(conn: sqlite3.Connection, results: list[dict[str, Any]], fields: Iterable[str]) -> dict[str, dict[str, int]]:
    """Write the approved fields in one transaction and refresh the search rows."""
    done, touched = {}, set()
    with conn:
        for name in fields:
            written, skipped = WRITERS[name](conn, results)
            touched |= set(written)
            done[name] = {"written": len(written), "skipped_changed_rows": skipped}
        refresh_fts(conn, sorted(touched))
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--out", type=Path, required=True, help="folder for the statements, results and report")
    ap.add_argument("--tiers", default="publish_ready", help="comma list of archive tiers to audit")
    ap.add_argument("--queue", type=Path, default=DEFAULT_QUEUE, help="local feed queue mirror (queue.json)")
    ap.add_argument("--specs", type=Path, default=DEFAULT_SPECS, help="curated spec folder")
    ap.add_argument("--apply", default="", metavar="FIELDS",
                    help="back up the DB, then write these parts of the results file: comma list of museum, exclude, date")
    args = ap.parse_args(argv)
    fields = [f.strip() for f in args.apply.split(",") if f.strip()]
    if set(fields) - set(WRITERS):
        ap.error(f"--apply takes a comma list of {', '.join(WRITERS)}")
    results_path = args.out / "results.jsonl"

    if fields:
        if not results_path.is_file():
            raise SystemExit(f"{results_path} not found: run the dry run first")
        results = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines() if line]
        target = backup(args.db)
        conn = sqlite3.connect(args.db, timeout=120)
        try:
            register_sql_functions(conn)
            done = apply(conn, results, fields)
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
        print(json.dumps({"backup": str(target), **done, "integrity_check": integrity}, indent=1))
        return 0 if integrity == "ok" else 1

    args.out.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    try:
        rows = select_rows(conn, args.tiers.split(","))
    finally:
        conn.close()
    session = requests.Session()
    session.headers["User-Agent"] = wc.USER_AGENT
    ask = polite_ask(session)
    claims = read_statements([r["source_object_id"] for r in rows], args.out / "claims.jsonl", ask)
    places_path = args.out / "places.json"
    places = load_places(places_path)
    wc.read_places(claims.values(), ask, places)
    places_path.write_text(json.dumps({q: (p.label, p.parents) for q, p in places.items()}, ensure_ascii=False),
                           encoding="utf-8")
    results = audit(rows, claims, places)
    results_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8")
    out = report(results, waiting_hits(results, args.queue, args.specs))
    (args.out / "report.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
