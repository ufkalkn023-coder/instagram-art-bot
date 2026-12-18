"""Build and render V2 designs with the library's local-only Chromium page.

QA per slide (deterministic, run on every render): exact 1080 x 1350 size, no em dash in
viewer text, no clipped fitted text, readable text contrast, and the minimum font size of
the slide's role (covers follow Cover Lab, 17 px; inner slides follow the editorial library,
24 px).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from src.design_library_v2.model import PostData
from src.design_library_v2.page import missing_font_files, page_html
from src.design_library_v2.registry import COVER, get_design, missing
from src.editorial_slides.engine import DEFAULT_CACHE, MIN_TEXT_CONTRAST, Renderer, W, H

MIN_FONT = {COVER: 17, "inner": 24}


class UnsuitableDesign(ValueError):
    pass


def build_html(design_id: str, post: PostData, *, enforce: bool = True) -> str:
    spec = get_design(design_id)
    if enforce:
        lack = missing(design_id, post)
        if lack:
            raise UnsuitableDesign(f"{design_id} needs: {', '.join(lack)}")
    css, body, ground = spec.builder(post)
    return page_html(css, body, ground)


def qa_issues(probe: dict[str, Any], role: str) -> list[str]:
    issues = []
    if probe.get("size") != [W, H]:
        issues.append("wrong_size")
    if probe.get("em_dash"):
        issues.append("em_dash")
    if probe.get("minFont", 999) < MIN_FONT[role] - 0.5:
        issues.append(f"font_below_{MIN_FONT[role]}px")
    if probe.get("overflow"):
        issues.append("text_clipped")
    if any(c < MIN_TEXT_CONTRAST for c in probe.get("contrast", [])):
        issues.append("low_text_contrast")
    return issues


@dataclass
class Job:
    design_id: str
    post: PostData
    out: Path


def render(jobs: Iterable[Job], *, cache_dir: Path = DEFAULT_CACHE, browser: Any = None) -> dict[str, dict]:
    """Render each job to a JPEG; returns its probe with ``qa_issues`` for the slide's role."""
    jobs = list(jobs)
    lost = missing_font_files()
    if lost:
        raise FileNotFoundError(f"design library fonts missing: {', '.join(lost)}")
    results: dict[str, dict] = {}
    if not jobs:
        return results
    with Renderer(Path(cache_dir) / "v2", browser=browser) as renderer:
        for job in jobs:
            spec = get_design(job.design_id)
            probe = renderer.render_html(build_html(job.design_id, job.post), job.out)
            probe["qa_issues"] = qa_issues(probe, spec.role)
            probe.update(design=job.design_id, role=spec.role, level=spec.level, post=job.post.key)
            results[str(job.out)] = probe
    return results
