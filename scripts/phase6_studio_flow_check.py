#!/usr/bin/env python3
"""Exercise the real Carousel Studio cover flows on an already produced draft package.

Runs: cover alternatives -> select an alternative -> manual composition pin -> headline edit
(design must stay pinned) -> switch to legacy -> undo back to Cover Lab. Work on a COPY of a
studio directory; it rewrites that package. Nothing is queued, pushed or published.

    .venv/bin/python scripts/phase6_studio_flow_check.py /path/to/copied/topic_studio_dir
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.studio import build_studio_service, parse_args  # noqa: E402


def main() -> int:
    topic_dir = Path(sys.argv[1])
    svc = build_studio_service(parse_args(["--studio-dir", str(topic_dir), "--cover-engine", "cover_lab", "--offline"]))
    pkg_id = next((topic_dir / "packages").iterdir()).name
    manifest = json.loads((topic_dir / "packages" / pkg_id / "manifest.json").read_text())
    log: dict = {"start": manifest["cover_design"].get("composition_id")}
    t0 = time.perf_counter()
    opts = svc.generate_cover_options(pkg_id, {"count": 4})
    log["options"] = [(o.get("family_id"), o.get("composition_id"), o.get("qa_passed")) for o in opts["options"]]
    log["options_s"] = round(time.perf_counter() - t0, 1)
    sel = svc.select_cover_option(pkg_id, {"option_id": opts["options"][1]["option_id"]})
    log["selected"] = (sel["cover_design"].get("selection_mode"), sel["cover_design"].get("composition_id"))
    manual = svc.update_style(pkg_id, {"cover_design": {"engine": "cover_lab", "family_id": "museum_catalogue",
                                                        "composition_id": "mc_gallery_wall"}, "revision": sel["revision"]})
    log["manual"] = (manual["cover_design"].get("selection_mode"), manual["cover_design"].get("composition_id"),
                     manual["cover_design"].get("qa_passed"))
    head = svc.update_style(pkg_id, {"cover_headline": "Rooms That Hold the Light", "revision": manual["revision"]})
    log["headline_edit"] = (head["cover_design"].get("composition_id"), head["copy_bundle"]["cover_headline"])
    leg = svc.update_style(pkg_id, {"cover_design": {"engine": "legacy"}, "revision": head["revision"]})
    log["legacy"] = leg["cover_design"].get("engine")
    und = svc.undo_cover(pkg_id, {"revision": leg["revision"]})
    log["undo"] = (und["cover_design"].get("engine"), und["cover_design"].get("composition_id"))
    print(json.dumps(log, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
