#!/usr/bin/env python3
"""Render the twelve V31 cover concepts on real curated topics for the owner's canvas review.

Read-only for production data (knowledge DB opened read-only, nothing fetched, queued or
published). Per topic and concept it writes the 1080 x 1350 cover, the 3:4 profile-grid
crop Instagram shows (centre 1012 x 1350), and ``report.json`` with the QA result.

    .venv/bin/python scripts/cover_concepts_v31.py --keys vuillard-01 durer-01 delacroix-01
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from scripts.design_library_v2_dryrun import _default  # noqa: E402
from src.autopilot import DEFAULT_CURATED_DIR, load_curated_specs  # noqa: E402
from src.design_library_v2.covers_v31 import CONCEPTS, extra_font_css, missing  # noqa: E402
from src.design_library_v2.loader import load_post  # noqa: E402
from src.design_library_v2.page import missing_font_files, page_html  # noqa: E402
from src.design_library_v2.render import qa_issues  # noqa: E402
from src.editorial_slides.engine import Renderer  # noqa: E402

GRID_W = 1012  # Instagram profile grid shows a 3:4 centre crop of a 4:5 post


def grid_crop(src: Path, out: Path, width: int = 300) -> None:
    with Image.open(src) as im:
        x0 = (im.width - GRID_W) // 2
        g = im.crop((x0, 0, x0 + GRID_W, im.height)).resize((width, round(width * 4 / 3)), Image.LANCZOS)
        g.convert("RGB").save(out, quality=88)


def run(args: argparse.Namespace) -> int:
    if missing_font_files():
        raise SystemExit(f"fonts missing: {missing_font_files()}")
    specs = {s["key"]: s for d in (args.curated_dir, args.curated_dir / "auto") for s in load_curated_specs(d)}
    out_root = args.out
    report: dict[str, dict] = {}
    t0 = time.time()
    with Renderer(args.cache, browser=None) as renderer:
        for key in args.keys:
            post, load = load_post(specs[key], db_path=args.db, image_dir=args.images, aic_cache=args.aic_cache)
            if post is None:
                report[key] = {"error": "cover not loaded", "missing_images": load.missing_images}
                continue
            d = out_root / key
            d.mkdir(parents=True, exist_ok=True)
            report[key] = {"headline": post.headline, "cover": post.cover.cid, "designs": {}}
            for cid in args.designs or CONCEPTS:
                name, _, builder, _ = CONCEPTS[cid]
                lack = missing(cid, post)
                if lack:
                    report[key]["designs"][cid] = {"offered": False, "missing": lack}
                    continue
                css, body, ground = builder(post)
                out = d / f"{cid}.jpg"
                probe = renderer.render_html(page_html(extra_font_css() + css, body, ground), out)
                grid_crop(out, d / f"{cid}_grid.jpg")
                report[key]["designs"][cid] = {"offered": True, "qa_issues": qa_issues(probe, "cover"),
                                               "min_font": probe.get("minFont")}
                print(f"{key} {cid} {name}: {report[key]['designs'][cid]['qa_issues'] or 'ok'}", flush=True)
    (out_root / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"done in {time.time() - t0:.0f}s -> {out_root}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys", nargs="+", required=True)
    ap.add_argument("--designs", nargs="*")
    ap.add_argument("--curated-dir", type=Path, default=_default(str(DEFAULT_CURATED_DIR.relative_to(ROOT))))
    ap.add_argument("--db", type=Path, default=_default("data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3"))
    ap.add_argument("--images", type=Path, default=_default("output/image_cache"))
    ap.add_argument("--aic-cache", type=Path,
                    default=_default("data/knowledge_engine_v1_4_1/source_cache/aic/artic-api-data/json/artworks"))
    ap.add_argument("--out", type=Path, default=ROOT / "output" / "design_library_v2" / "v31" / time.strftime("%Y%m%d"))
    ap.add_argument("--cache", type=Path, default=ROOT / "output" / "design_library_v2" / "cache" / "v31")
    return run(ap.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
