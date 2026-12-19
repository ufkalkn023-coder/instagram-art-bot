#!/usr/bin/env python3
"""Check the Commons file licence of every Wikidata row in the library and demote the rows that fail.

Wikidata rows were marked PDM-1.0 from the painter's death year. This reads the licence each row's Commons
file states (``src/commons_licence.py``, shared ``artwork-licence-check`` rules) and reports what would change.

Two steps, so the numbers the owner approves are the numbers written:

    # 1. dry run: reads the DB read-only, asks Commons, writes the results file and prints the report
    python3 scripts/check_wikidata_licences.py --db <library.sqlite3> --results <results.jsonl>

    # 2. after the owner's yes: backs up the DB, then applies exactly that results file
    python3 scripts/check_wikidata_licences.py --db <library.sqlite3> --results <results.jsonl> --apply

A row whose image file changed between the two steps is skipped (checked again on the next run).
``--queue`` lists queued feed packages that hold a Wikidata work failing the check; they are reported,
never removed here.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import commons_licence as cl  # noqa: E402

DEFAULT_DB = ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"
DEFAULT_QUEUE = ROOT / "data" / "feed_queue" / "queue.json"
# Commons answered 429 after ~33 extmetadata batches at a 1 s gap (2026-12-18); 3 s keeps the run polite.
REQUEST_GAP_S = 3.0
SAVE_EVERY = 500           # rows between writes of the results file
MAXLAG_RETRIES = 3
RATE_LIMIT_RETRIES = 3     # a 429 is waited out (Retry-After, at least 60 s) this many times, then the run stops
NETWORK_RETRIES = 3        # a timeout or dropped connection is retried after 30 s this many times (slow home link)


def select_rows(conn: sqlite3.Connection, *, recheck: bool = False, limit: int | None = None) -> list[dict[str, Any]]:
    """Wikidata rows to check: every tier except licence_excluded, unchecked ones unless ``recheck``."""
    has_table = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'commons_licence_check'").fetchone())
    where = "n.museum_code = 'wikidata' AND n.archive_tier != 'licence_excluded'"
    if has_table and not recheck:
        where += " AND NOT EXISTS (SELECT 1 FROM commons_licence_check k WHERE k.canonical_id = n.canonical_id)"
    sql = (f"SELECT n.canonical_id, n.image_url, n.archive_tier, n.museum_name, n.image_license, n.rights_state "
           f"FROM normalized_artworks n WHERE {where} "
           "ORDER BY n.archive_tier != 'publish_ready', n.canonical_id")
    if limit:
        sql += f" LIMIT {int(limit)}"
    keys = ("canonical_id", "image_url", "archive_tier", "museum_name", "image_license", "rights_state")
    return [dict(zip(keys, r)) for r in conn.execute(sql)]


def fetch_infos(titles: Iterable[str], *, get: Callable[[Mapping[str, str]], Any],
                sleep: Callable[[float], None] = time.sleep) -> tuple[dict[str, Any], str | None]:
    """title -> imageinfo (``None``: file missing). Stops at the first refusal or error and says why;
    titles not answered are left out, so they are checked on a later run."""
    titles = list(dict.fromkeys(titles))
    out: dict[str, Any] = {}
    for start in range(0, len(titles), cl.BATCH):
        chunk = titles[start:start + cl.BATCH]
        if start:
            sleep(REQUEST_GAP_S)
        payload, problem = None, None
        for attempt in range(max(MAXLAG_RETRIES, RATE_LIMIT_RETRIES, NETWORK_RETRIES) + 1):
            try:
                resp = get(cl.imageinfo_params(chunk))
            except requests.RequestException as error:
                problem = f"network:{type(error).__name__}"
                if attempt >= NETWORK_RETRIES:
                    break
                print(f"  {problem}: retrying in 30 s", file=sys.stderr, flush=True)
                sleep(30.0)
                continue
            if resp.status_code == 429 and attempt < RATE_LIMIT_RETRIES:
                retry = str(getattr(resp, "headers", {}).get("Retry-After", ""))
                wait = max(60.0, float(retry) if retry.isdigit() else 0.0)
                print(f"  429 from Commons: waiting {wait:.0f} s", file=sys.stderr, flush=True)
                sleep(wait)
                continue
            if resp.status_code != 200:
                problem = f"http_{resp.status_code}"
                break
            try:
                payload = resp.json()
            except ValueError:
                problem = "invalid_json"
                break
            code = (payload.get("error") or {}).get("code")
            if not code:
                break
            problem = f"api_{code}"
            if code != "maxlag" or attempt >= MAXLAG_RETRIES:
                break
            sleep(10.0)  # database replicas lagging: Commons asks clients to wait and retry
        if problem and (payload is None or payload.get("error")):
            return out, problem
        out.update(cl.parse_imageinfo(payload, chunk))
    return out, None


def check(rows: list[dict[str, Any]], infos: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One result per row whose file was read."""
    results = []
    for row in rows:
        title = cl.commons_title(row["image_url"]) or ""
        if title not in infos:
            continue
        fl = cl.file_licence(infos[title], museum_name=row.get("museum_name") or "")
        results.append({"canonical_id": row["canonical_id"], "file_title": title, "image_url": row["image_url"],
                        "tier": row["archive_tier"], "new_tier": cl.demoted_tier(row["archive_tier"], fl.verdict),
                        "verdict": fl.verdict, "licence": fl.licence, "evidence": dict(fl.evidence),
                        "notes": list(fl.notes)})
    return results


def read_rows(rows: list[dict[str, Any]], path: Path, *, get: Callable[[Mapping[str, str]], Any],
              sleep: Callable[[float], None] = time.sleep) -> tuple[list[dict[str, Any]], str | None]:
    """Check ``rows`` and append the results to ``path`` every SAVE_EVERY rows, so a killed run loses little."""
    results: list[dict[str, Any]] = []
    for start in range(0, len(rows), SAVE_EVERY):
        part = rows[start:start + SAVE_EVERY]
        if start:
            sleep(REQUEST_GAP_S)
        infos, stop_reason = fetch_infos([t for t in (cl.commons_title(r["image_url"]) for r in part) if t],
                                         get=get, sleep=sleep)
        found = check(part, infos)
        with path.open("a", encoding="utf-8") as out:
            out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in found)
        results += found
        print(f"  ... {start + len(part)}/{len(rows)} rows read and saved", file=sys.stderr, flush=True)
        if stop_reason:
            return results, stop_reason
    return results, None


def queue_hits(queue_path: Path, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Queued packages holding a Wikidata work whose check is not ok."""
    if not queue_path.is_file():
        return []
    failing = {r["canonical_id"]: r for r in results if r["verdict"] != "ok"}
    document = json.loads(queue_path.read_text(encoding="utf-8"))
    hits = []
    for package in document.get("packages") or []:
        content = package.get("content") or {}
        cover = (content.get("publication_metadata") or {}).get("cover_artwork")
        for artwork in [*(content.get("artworks") or []), *([cover] if cover else [])]:
            r = failing.get(str(artwork.get("id") or ""))
            if r:
                hits.append({"package_id": package.get("id"), "state": package.get("state"),
                             "canonical_id": r["canonical_id"], "title": artwork.get("title"),
                             "museum": artwork.get("museum"), "verdict": r["verdict"], "licence": r["licence"],
                             "notes": r["notes"]})
    return hits


def report(results: list[dict[str, Any]], *, selected: int, stop_reason: str | None,
           hits: list[dict[str, Any]]) -> dict[str, Any]:
    by_tier: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        by_tier[r["tier"]][r["verdict"]] += 1
    notes = Counter(n.split(":", 1)[0] + (":" + n.split(":", 1)[1] if n.startswith("never_source") else "")
                    for r in results for n in r["notes"])
    return {
        "rows_selected": selected, "rows_checked": len(results), "rows_unread": selected - len(results),
        "stopped": stop_reason,
        "verdicts": dict(Counter(r["verdict"] for r in results).most_common()),
        "licences": dict(Counter(r["licence"] for r in results).most_common()),
        "verdicts_by_tier": {t: dict(c.most_common()) for t, c in sorted(by_tier.items())},
        "tier_changes": dict(Counter(f"{r['tier']}->{r['new_tier']}" for r in results
                                     if r["tier"] != r["new_tier"]).most_common()),
        "ok_licence_changes": dict(Counter(f"PDM-1.0->{r['licence']}" for r in results
                                           if r["verdict"] == "ok" and r["licence"] != "PDM-1.0")),
        "notes": dict(notes.most_common()),
        "queue_packages_with_failing_works": hits,
    }


def backup(db: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = db.parent / "backups" / f"{db.stem}.before_commons_licence_{stamp}.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    src, dst = sqlite3.connect(f"file:{db}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
        ok = dst.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        src.close()
        dst.close()
    if ok != "ok":
        raise SystemExit(f"backup integrity check failed: {ok}")
    return target


def apply(conn: sqlite3.Connection, results: list[dict[str, Any]]) -> dict[str, Any]:
    """Write every result whose row still has the same image file, in one transaction.

    Rows whose recorded check says the same are skipped, so a later, larger results file can be applied
    after a partial apply. A changed answer (``--recheck``) is written; the recorded previous values stay."""
    changes: Counter = Counter()
    skipped = already = 0
    with conn:
        cl.ensure_schema(conn)
        checked = {cid: (verdict, licence) for cid, verdict, licence in conn.execute(
            "SELECT canonical_id, verdict, licence FROM commons_licence_check")}
        for r in results:
            if checked.get(r["canonical_id"]) == (r["verdict"], r["licence"]):
                already += 1
                continue
            row = conn.execute("SELECT image_url FROM normalized_artworks WHERE canonical_id = ?",
                               (r["canonical_id"],)).fetchone()
            if row is None or row[0] != r["image_url"]:
                skipped += 1
                continue
            fl = cl.FileLicence(r["verdict"], r["licence"], r["evidence"], tuple(r["notes"]))
            changes[cl.apply_to_row(conn, r["canonical_id"], r["file_title"], fl)] += 1
    return {"written": sum(changes.values()), "skipped_changed_rows": skipped, "skipped_already_checked": already,
            "tier_changes": dict(changes.most_common())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--results", type=Path, required=True, help="JSONL written by the dry run, read by --apply")
    ap.add_argument("--queue", type=Path, default=DEFAULT_QUEUE, help="local feed queue mirror (queue.json)")
    ap.add_argument("--apply", action="store_true", help="back up the DB, then write the results file")
    ap.add_argument("--recheck", action="store_true", help="also re-read rows already checked")
    ap.add_argument("--resume", action="store_true",
                    help="dry run: keep the results already in --results and read only the rows missing there")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(argv)

    if args.apply:
        if not args.results.is_file():
            raise SystemExit(f"{args.results} not found: run the dry run first")
        results = [json.loads(line) for line in args.results.read_text(encoding="utf-8").splitlines() if line]
        target = backup(args.db)
        print(f"backup: {target}", file=sys.stderr)
        conn = sqlite3.connect(args.db, timeout=120)
        try:
            out = apply(conn, results)
        finally:
            conn.close()
        print(json.dumps({"backup": str(target), **out}, indent=1, ensure_ascii=False))
        return 0

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    try:
        rows = select_rows(conn, recheck=args.recheck, limit=args.limit)
    finally:
        conn.close()
    earlier: list[dict[str, Any]] = []
    if args.resume and args.results.is_file():
        earlier = [json.loads(line) for line in args.results.read_text(encoding="utf-8").splitlines() if line]
        done = {r["canonical_id"] for r in earlier}
        selected = len(rows)
        rows = [r for r in rows if r["canonical_id"] not in done]
        print(f"resume: {len(earlier)} results kept, {len(rows)} of {selected} rows left", file=sys.stderr)
    session = requests.Session()
    session.headers["User-Agent"] = cl.USER_AGENT
    args.results.parent.mkdir(parents=True, exist_ok=True)
    if not args.resume:
        args.results.write_text("", encoding="utf-8")
    print(f"{len(rows)} rows to read", file=sys.stderr, flush=True)
    found, stop_reason = read_rows(rows, args.results,
                                   get=lambda params: session.get(cl.COMMONS_API, params=params, timeout=(10, 90)))
    results = earlier + found
    out = report(results, selected=len(rows) + len(earlier), stop_reason=stop_reason,
                 hits=queue_hits(args.queue, results))
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
