"""Build ``PostData`` from a curated spec, the knowledge DB, local images and a design spec.

Read-only: the DB is opened with ``mode=ro`` and nothing is downloaded. A pinned work
without a local image is reported and left out rather than fetched.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from src.design_library_v2.model import PostData, Work, viewer_text
from src.design_library_v2.records import load_facts

DESIGN_SPEC_DIR = Path(__file__).resolve().parents[2] / "data" / "design_library_v2" / "specs"


@dataclass
class LoadReport:
    key: str
    missing_images: list[str] = field(default_factory=list)
    missing_records: list[str] = field(default_factory=list)


def load_design_spec(key: str, directory: Path = DESIGN_SPEC_DIR) -> dict[str, Any]:
    path = Path(directory) / f"{key}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _row(db: sqlite3.Connection, cid: str) -> Mapping[str, Any] | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        "select canonical_id, title, artist_name, creation_date, museum_name, culture, cultural_origin "
        "from normalized_artworks where canonical_id = ?", (cid,)).fetchone()


def _work(db: sqlite3.Connection, cid: str, image_dir: Path, aic_cache: Path | None,
          extra: Mapping[str, Any], report: LoadReport) -> Work | None:
    row = _row(db, cid)
    if row is None:
        report.missing_records.append(cid)
        return None
    image = Path(image_dir) / f"{cid}.jpg"
    if not image.is_file():
        report.missing_images.append(cid)
        return None
    focal = tuple(extra.get("focal") or (0.5, 0.5))
    return Work(
        cid=cid,
        title=viewer_text(row["title"]),
        artist=viewer_text(row["artist_name"]),
        date_text=str(row["creation_date"] or ""),
        museum=viewer_text(row["museum_name"]),
        image=image,
        facts=load_facts(cid, db=db, aic_cache=aic_cache),
        culture=" ".join(str(row[k] or "") for k in ("culture", "cultural_origin")),
        focal=(float(focal[0]), float(focal[1])),
        label=extra.get("label"),
    )


def load_post(curated: Mapping[str, Any], *, db_path: Path, image_dir: Path, aic_cache: Path | None = None,
              design_spec: Mapping[str, Any] | None = None) -> tuple[PostData | None, LoadReport]:
    key = str(curated.get("key") or "")
    spec = dict(design_spec if design_spec is not None else load_design_spec(key))
    report = LoadReport(key)
    ids = list(curated.get("pinned_ids") or [])
    cover_id = spec.get("cover") or (ids[0] if ids else None)
    per_work = spec.get("works") or {}
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        works = {cid: _work(db, cid, image_dir, aic_cache, per_work.get(cid) or {}, report) for cid in ids}
    cover = works.get(cover_id)
    if cover is None:
        return None, report
    inner = [w for cid, w in works.items() if w is not None and cid != cover_id]
    copy = curated.get("copy") or {}
    post = PostData(
        key=key,
        headline=viewer_text(copy.get("headline")),
        kicker=viewer_text(copy.get("cover_kicker")),
        caption=str(copy.get("caption") or ""),
        cover=cover,
        works=inner,
        data=spec,
    )
    return post, report
