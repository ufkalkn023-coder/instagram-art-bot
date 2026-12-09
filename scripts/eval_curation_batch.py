#!/usr/bin/env python3
"""Run the Studio draft pipeline for a fixed topic list and dump a review JSON.

Read-only toward publishing: packages land in a scratch studio dir, nothing is
queued, pushed, or posted. Used to compare curation versions on the same topics.

    .venv/bin/python scripts/eval_curation_batch.py --topics topics.json \
        --out output/curation/phase4_review/run_b.json --cover-engine legacy
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.studio import DEFAULT_ARCHIVE_DB, build_studio_service, parse_args  # noqa: E402
from src.curatorial_topics import load_topic_pool  # noqa: E402

_META_COLS = "canonical_id, creation_date, classification, artistic_technique_json, culture, movement_style"


def _metadata(conn: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(f"SELECT {_META_COLS} FROM normalized_artworks WHERE canonical_id IN ({marks})", ids)
    out = {}
    for cid, date, cls, tech, culture, movement in rows:
        out[cid] = {"date": date, "classification": cls, "technique": tech, "culture": culture, "movement": movement}
    return out


def _work_rows(manifest: dict[str, Any], meta: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    curatorial = (manifest.get("selection_audit") or {}).get("curatorial") or {}
    by_id = {str(w.get("canonical_id")): w for w in curatorial.get("works", [])}
    rows = []
    cover = manifest.get("cover_artwork") or {}
    for slot, art in [("cover", cover), *[(f"inner_{i + 1}", a) for i, a in enumerate(manifest.get("artworks", []))]]:
        cid = str(art.get("canonical_id") or art.get("id") or "")
        audit = by_id.get(cid, {})
        rows.append({
            "slot": slot,
            "canonical_id": cid,
            "title": art.get("title"),
            "artist": art.get("artist"),
            "year": art.get("year"),
            "museum": art.get("museum"),
            **meta.get(cid, {}),
            "tier": audit.get("tier"),
            "reason_en": audit.get("reason_en"),
            "semantic": audit.get("semantic"),
        })
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--topics", required=True, type=Path, help="JSON with 'previous' and 'new' topic id lists")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cover-engine", default="legacy", choices=("legacy", "cover_lab"))
    parser.add_argument("--studio-dir", type=Path, default=None)
    parser.add_argument("--offline", action="store_true", help="Never download images (uncached works are skipped)")
    parser.add_argument("--isolate", action="store_true",
                        help="Give every topic its own empty studio history, so no topic consumes another's works")
    args = parser.parse_args(argv)

    spec = json.loads(args.topics.read_text())
    topic_ids = [*spec.get("previous", []), *spec.get("new", [])]
    pool = {t["topic_id"]: t for t in load_topic_pool()}
    studio_dir = args.studio_dir or Path(tempfile.mkdtemp(prefix="eval_studio_"))

    def _service(target: Path):
        studio_argv = ["--studio-dir", str(target), "--cover-engine", args.cover_engine]
        if args.offline:
            studio_argv.append("--offline")
        return build_studio_service(parse_args(studio_argv))

    svc = None if args.isolate else _service(studio_dir)
    conn = sqlite3.connect(f"file:{DEFAULT_ARCHIVE_DB}?mode=ro", uri=True)
    results = []
    for tid in topic_ids:
        topic = pool.get(tid, {})
        row: dict[str, Any] = {
            "topic_id": tid,
            "set": "previous" if tid in spec.get("previous", []) else "new",
            "category": topic.get("category"),
            "topic_title": topic.get("title_en"),
        }
        started = time.perf_counter()
        topic_dir = studio_dir / tid if args.isolate else studio_dir
        try:
            topic_svc = _service(topic_dir) if args.isolate else svc
            pkg = topic_svc.generate_drafts(count=1, use_gemini=False, topic_id=tid)[0]
            manifest = json.loads((topic_dir / "packages" / pkg["id"] / "manifest.json").read_text()) \
                if (topic_dir / "packages" / pkg["id"] / "manifest.json").exists() else pkg
            ids = [str(a.get("canonical_id") or a.get("id")) for a in
                   [manifest.get("cover_artwork") or {}, *manifest.get("artworks", [])]]
            eq = manifest.get("editorial_quality") or pkg.get("editorial_quality") or {}
            row.update({
                "status": "produced",
                "package_id": pkg["id"],
                "headline": (manifest.get("copy_bundle") or {}).get("cover_headline"),
                "profile": ((manifest.get("selection_audit") or {}).get("curatorial") or {}).get("profile"),
                "research": (manifest.get("selection_audit") or {}).get("research"),
                "research_works": [
                    {k: w.get(k) for k in ("slot", "canonical_id", "movement_or_period", "uncertain")}
                    | {"curator_note_sources": [n.get("source_ref") for n in w.get("curator_notes", [])],
                       "catalogue_terms": [i.get("term") for i in (*w.get("iconography", []), *w.get("subject_terms", []))][:6]}
                    for w in (manifest.get("research_context") or {}).get("works", [])
                ],
                "caption_en": manifest.get("caption"),
                "caption_tr": manifest.get("caption_tr"),
                "cover_design": {k: (manifest.get("cover_design") or {}).get(k) for k in (
                    "engine", "family_id", "composition_id", "qa_passed")},
                "works": _work_rows(manifest, _metadata(conn, ids)),
                "preselected_fallbacks": [str(f.get("canonical_id") or "") for f in
                                          (manifest.get("selection_audit") or {}).get("preselected_fallbacks") or []],
                "judge": (manifest.get("selection_audit") or {}).get("judge"),
                "editorial_quality": {k: eq.get(k) for k in (
                    "passed", "verdict", "ready_for_publish", "score", "editorial_score", "technical_score",
                    "blocking_reasons", "warnings", "review_reasons", "dimension_scores", "checks")},
            })
        except Exception as error:  # noqa: BLE001 - every failure is part of the report
            payload = getattr(error, "payload", None) or {}
            row.update({
                "status": "failed_insufficient" if getattr(error, "status", None) == 422 else "error",
                "error": f"{type(error).__name__}: {str(error)[:400]}",
                "shortfall": payload.get("shortfall") if isinstance(payload, dict) else None,
                "alternatives": payload.get("alternatives") if isinstance(payload, dict) else None,
            })
        row["elapsed_s"] = round(time.perf_counter() - started, 2)
        results.append(row)
        print(f"{tid:45s} {row['status']:20s} {row['elapsed_s']:6.1f}s "
              f"score={row.get('editorial_quality', {}).get('score')}", flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=1, ensure_ascii=False, default=str))
    print(f"wrote {args.out} (studio dir {studio_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
