"""Cover experiment: Design Library V2 covers against the current Cover Lab covers.

Owner decision 2026-12-18 ("hepsini teker teker yap"): the thirty V2 designs (2026-12-14, dry run
approved for an experiment) go live as one arm of a cover experiment, not as a replacement.
Each curated spec gets an arm from a stable hash of its key: ``v2`` packages get a V2 cover,
``control`` packages keep the cover Studio rendered. The arm and the design travel with the
package into the queue (``publication_metadata``) so reach can later be compared by arm.

Only covers: a V2 cover replaces the cover slide (credited as ``Cover:`` like any cover), so the
inner-slide credit question of docs/DESIGN_LIBRARY_V2.md does not arise. A V2 cover is used
only when the post has every record its design needs and the render passes V2 QA at the legacy
cover's size; otherwise the package keeps its Studio cover and is labelled ``v2_fallback``.
The autopilot's gate then judges the package as usual. Autonomous packages show whole works
only (``src/contain_policy.py``), so designs that crop or cover the work are never offered.

``ARTFOLIO_DESIGN_LIBRARY_V2=autopilot`` turns it on (default ``off``), in the autopilot plist.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from src.contain_policy import V2_COVER_ENGINE, WHOLE_WORK_V2_COVERS

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT = "cover_v2_2026_12"
FLAG_ENV = "ARTFOLIO_DESIGN_LIBRARY_V2"
ENGINE = V2_COVER_ENGINE
COVER_SIZE = (1080, 1350)
RECENT_DESIGNS = 5  # a design does not come back within this many V2 covers
DB_PATH = ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"
AIC_CACHE = ROOT / "data" / "knowledge_engine_v1_4_1" / "source_cache" / "aic" / "artic-api-data" / "json" / "artworks"
IMAGE_DIRS = (ROOT / "output" / "image_cache", ROOT / "data" / "pool" / "images")


def enabled(environ: Mapping[str, str] = os.environ) -> bool:
    return str(environ.get(FLAG_ENV) or "off").strip().lower() == "autopilot"


def arm_for(key: str) -> str:
    """``v2`` or ``control``, half each, stable for a spec key."""
    digest = hashlib.sha256(f"{EXPERIMENT}:{key}".encode()).digest()
    return "v2" if digest[0] % 2 == 0 else "control"


def offered_covers(post: Any) -> list[str]:
    """Experiment covers this post has the records for, without those the gate would refuse."""
    from src.design_library_v2 import registry

    return [did for did, design in registry.DESIGNS.items()
            if design.role == registry.COVER and design.experiment and did in WHOLE_WORK_V2_COVERS
            and not registry.missing(did, post)]


def choose_design(key: str, offered: Sequence[str], recent: Sequence[str] = ()) -> str | None:
    """A stable pick per key among the offered covers, avoiding the last few V2 designs."""
    if not offered:
        return None
    fresh = [did for did in offered if did not in set(recent[-RECENT_DESIGNS:])] or list(offered)
    return min(fresh, key=lambda did: hashlib.sha256(f"{key}:{did}".encode()).hexdigest())


def _stage_images(ids: Sequence[str], target: Path, image_dirs: Sequence[Path]) -> None:
    """V2 reads ``<id>.jpg`` from one folder; production images sit in two caches."""
    for cid in ids:
        for folder in image_dirs:
            source = Path(folder) / f"{cid}.jpg"
            if source.is_file():
                (target / f"{cid}.jpg").symlink_to(source.resolve())
                break


def _render_in_thread_browser(jobs: Sequence[Any]) -> dict[str, dict]:
    """Render with the Chromium Studio already runs in this thread.

    Playwright's sync API allows one driver per thread, so a second one fails with
    "Sync API inside the asyncio loop" whenever Studio has rendered a cover before.
    """
    from src.design_library_v2.render import render
    from src.studio.editorial_inner import thread_browser

    with thread_browser() as browser:
        return render(jobs, browser=browser)


def render_v2_cover(spec: Mapping[str, Any], out: Path, *, recent_designs: Sequence[str] = (),
                    db_path: Path = DB_PATH, image_dirs: Sequence[Path] = IMAGE_DIRS,
                    aic_cache: Path | None = AIC_CACHE, render_fn: Any = None) -> dict[str, Any]:
    """Render the chosen V2 cover for ``spec`` to ``out``; ``applied`` says whether it can be used."""
    from PIL import Image

    from src.design_library_v2.loader import load_post
    from src.design_library_v2.render import Job

    key = str(spec.get("key") or "")
    with tempfile.TemporaryDirectory(prefix="artfolio-v2-") as staging:
        _stage_images(list(spec.get("pinned_ids") or []), Path(staging), image_dirs)
        post, load = load_post(spec, db_path=db_path, image_dir=Path(staging),
                               aic_cache=aic_cache if aic_cache and Path(aic_cache).is_dir() else None)
        if post is None:
            return {"applied": False, "reason": "cover_work_not_loaded",
                    "missing_images": load.missing_images, "missing_records": load.missing_records}
        offered = offered_covers(post)
        design_id = choose_design(key, offered, recent_designs)
        if design_id is None:
            return {"applied": False, "reason": "no_design_offered"}
        try:
            result = (render_fn or _render_in_thread_browser)([Job(design_id, post, Path(out))])[str(out)]
        except Exception as error:  # noqa: BLE001 - a failed render keeps the Studio cover
            return {"applied": False, "reason": f"render_error:{type(error).__name__}", "design_id": design_id}
    issues = list(result.get("qa_issues") or [])
    if not issues and Path(out).is_file():
        with Image.open(out) as image:
            if image.size != COVER_SIZE:
                issues.append(f"size:{image.size[0]}x{image.size[1]}")
    if issues:
        return {"applied": False, "reason": "qa_failed", "design_id": design_id, "qa_issues": issues}
    # What the cover shows, for the gate's text and topic checks.
    shown = [str(t.get("t") or "") for t in result.get("texts") or [] if not t.get("deco")]
    return {"applied": True, "design_id": design_id, "offered": offered,
            "headline": post.headline, "subline": " ".join(shown)}
