#!/usr/bin/env python3
"""Dry run of Design Library V2 on real curated topics (owner review before going live).

For every curated spec (``data/autopilot/curated``) the script builds the post from the
publish_ready library records and local images, lists which of the 30 designs the post has
data for (and why the others are not offered), renders the offered ones with QA, and writes
per topic a contact sheet plus ``report.json``, and overall ``summary.md``.

Read-only for production data: the knowledge DB is opened read-only, nothing is fetched,
nothing is queued or published.

    .venv/bin/python scripts/design_library_v2_dryrun.py               # all curated topics
    .venv/bin/python scripts/design_library_v2_dryrun.py --keys hokusai-02 --no-render
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from src.autopilot import DEFAULT_CURATED_DIR, load_curated_specs  # noqa: E402
from src.design_library_v2 import registry  # noqa: E402
from src.design_library_v2.loader import load_post  # noqa: E402
from src.design_library_v2.render import Job, render  # noqa: E402


def main_checkout() -> Path:
    """The main checkout holds runtime data (DB, image cache) that worktrees do not have."""
    try:
        common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=ROOT, capture_output=True,
                                text=True, check=True).stdout.strip()
        return (ROOT / common).resolve().parent
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ROOT


def _default(rel: str) -> Path:
    local = ROOT / rel
    return local if local.exists() else main_checkout() / rel


def contact_sheet(paths: list[Path], labels: list[str], out: Path, cols: int = 5, tw: int = 300) -> None:
    from PIL import ImageDraw

    th = int(tw * 1.25)
    rows = max(1, -(-len(paths) // cols))
    sheet = Image.new("RGB", (cols * tw, rows * (th + 28)), (40, 40, 40))
    draw = ImageDraw.Draw(sheet)
    for i, (p, lab) in enumerate(zip(paths, labels)):
        with Image.open(p) as im:
            im = im.convert("RGB").resize((tw, th))
        x, y = (i % cols) * tw, (i // cols) * (th + 28)
        sheet.paste(im, (x, y))
        draw.text((x + 6, y + th + 6), lab, fill=(230, 230, 230))
    sheet.save(out, quality=88)


def run(args: argparse.Namespace) -> int:
    specs = load_curated_specs(args.curated_dir)
    if args.keys:
        wanted = set(args.keys)
        specs = [s for s in specs if s["key"] in wanted]
    out_root = args.out
    out_root.mkdir(parents=True, exist_ok=True)
    designs = args.designs or list(registry.DESIGNS)
    summary: dict[str, dict] = {}
    t0 = time.time()
    for spec in specs:
        post, load = load_post(spec, db_path=args.db, image_dir=args.images, aic_cache=args.aic_cache)
        entry: dict = {"missing_images": load.missing_images, "missing_records": load.missing_records}
        if post is None:
            entry["error"] = "cover work could not be loaded"
            summary[spec["key"]] = entry
            continue
        offered, blocked = [], {}
        for did in designs:
            lack = registry.missing(did, post)
            (blocked.__setitem__(did, lack) if lack else offered.append(did))
        entry.update(offered=offered, blocked=blocked, works=len(post.works) + 1,
                     has_design_spec=bool(post.data))
        if not args.no_render and offered:
            out_dir = out_root / spec["key"]
            jobs = [Job(did, post, out_dir / f"{did}.jpg") for did in offered]
            results = {}
            for job in jobs:  # one failing builder must not hide the others
                try:
                    results.update(render([job], cache_dir=args.cache))
                except Exception as error:  # noqa: BLE001 - reported per design
                    results[str(job.out)] = {"design": job.design_id, "error": f"{type(error).__name__}: {error}"[:300],
                                             "qa_issues": ["render_error"]}
            entry["renders"] = {r["design"]: {k: r.get(k) for k in ("qa_issues", "render_ms", "minFont", "error")}
                                for r in results.values()}
            ok = [Path(p) for p, r in results.items() if Path(p).is_file() and "error" not in r]
            contact_sheet(ok, [f"{Path(p).stem} {registry.DESIGNS[Path(p).stem].name}"
                               + (" !" + ",".join(results[str(p)]["qa_issues"]) if results[str(p)]["qa_issues"] else "")
                               for p in ok], out_dir / "contact_sheet.jpg")
            (out_dir / "report.json").write_text(json.dumps(entry, indent=2), encoding="utf-8")
        summary[spec["key"]] = entry
        print(f"{spec['key']}: offered {len(entry.get('offered', []))}/{len(designs)}", flush=True)
    lines = ["# Design Library V2 dry run", "", f"Topics: {len(summary)}. Elapsed: {time.time() - t0:.0f} s.", "",
             "| design | offered on | QA issues |", "|---|---|---|"]
    for did in designs:
        on = [k for k, e in summary.items() if did in e.get("offered", [])]
        issues = sorted({i for e in summary.values() for i in (e.get("renders", {}).get(did, {}).get("qa_issues") or [])})
        lines.append(f"| {did} {registry.DESIGNS[did].name} | {len(on)} | {', '.join(issues) or 'none'} |")
    (out_root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"wrote {out_root / 'summary.md'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--curated-dir", type=Path, default=DEFAULT_CURATED_DIR)
    ap.add_argument("--keys", nargs="*")
    ap.add_argument("--designs", nargs="*")
    ap.add_argument("--db", type=Path, default=_default("data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3"))
    ap.add_argument("--images", type=Path, default=_default("output/image_cache"))
    ap.add_argument("--aic-cache", type=Path,
                    default=_default("data/knowledge_engine_v1_4_1/source_cache/aic/artic-api-data/json/artworks"))
    ap.add_argument("--out", type=Path, default=ROOT / "output" / "design_library_v2" / "dryrun" / time.strftime("%Y%m%d"))
    ap.add_argument("--cache", type=Path, default=ROOT / "output" / "design_library_v2" / "cache")
    ap.add_argument("--no-render", action="store_true")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
