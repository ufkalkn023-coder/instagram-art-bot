#!/usr/bin/env python3
"""Render the artist life timeline slide (#99) for every single-artist curated spec, for review.

Read-only: reads data/autopilot/curated/*.json, the topic pool and the knowledge DB; writes
JPEGs and a contact sheet to --out. The slide is not part of any package yet: wiring it into
Studio packages (slide count, preflight, alt text, caption numbering) waits for the owner's
approval of the design.

    .venv/bin/python scripts/preview_timeline_slides.py --out output/timeline_preview
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.artist_timeline import build_timeline, load_life_dates, render_timeline_slide  # noqa: E402

DEFAULT_DB = ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "output" / "timeline_preview")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args(argv)
    from PIL import Image

    from src.editorial_slides.engine import Renderer

    args.out.mkdir(parents=True, exist_ok=True)
    pool = json.loads((ROOT / "data" / "curatorial_topic_pool.json").read_text())
    topics = pool.get("topics", pool) if isinstance(pool, dict) else pool
    by_id = {t.get("topic_id"): t for t in topics}
    conn = sqlite3.connect(f"file:{args.db.resolve()}?mode=ro", uri=True)
    rendered: list[Path] = []
    with Renderer() as renderer:
        for path in sorted((ROOT / "data" / "autopilot" / "curated").glob("*.json")):
            spec = json.loads(path.read_text())
            artist = ((by_id.get(spec["topic_id"]) or {}).get("selection_criteria") or {}).get("artist")
            if not artist:
                print(f"{path.stem}: not a single-artist topic")
                continue
            works = []
            for cid in spec["pinned_ids"]:
                row = conn.execute("SELECT title, creation_date, artist_name FROM normalized_artworks "
                                   "WHERE canonical_id = ?", (cid,)).fetchone()
                if row:
                    works.append({"title": row[0], "date": row[1], "artist": row[2]})
            timeline = build_timeline(artist, works, load_life_dates(artist, args.db))
            if timeline is None:
                print(f"{path.stem}: no timeline (life dates missing or disputed, or a work outside them)")
                continue
            out = args.out / f"{path.stem}.jpg"
            probe = render_timeline_slide(timeline, out, renderer=renderer)
            rendered.append(out)
            print(f"{path.stem}: {timeline.life.birth}-{timeline.life.death}, {len(timeline.events)} works, "
                  f"qa={probe['qa_issues'] or 'ok'}")
    if rendered:
        cols = 4
        rows = (len(rendered) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * 540, rows * 675), "white")
        for i, path in enumerate(rendered):
            with Image.open(path) as im:
                sheet.paste(im.resize((540, 675)), ((i % cols) * 540, (i // cols) * 675))
        sheet.save(args.out / "contact_sheet.jpg", quality=88)
        print(f"contact sheet: {args.out / 'contact_sheet.jpg'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
