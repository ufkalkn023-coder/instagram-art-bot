"""Build and render library slides.

    from src.editorial_slides.render import render_slides, SlideJob
    probes = render_slides([SlideJob("A07", work, out_path)])

Rendering refuses a design the suitability rules block for that work unless
``enforce_rules=False`` (useful for review boards that show what a rule prevents).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.editorial_slides.engine import Renderer, SlideContext, page_html
from src.editorial_slides.registry import get_design
from src.editorial_slides.suitability import assess
from src.editorial_slides.work import SlideWork


class UnsuitableDesign(ValueError):
    pass


def build_html(design_id: str, work: SlideWork, ctx: SlideContext | None = None, enforce_rules: bool = True) -> str:
    spec = get_design(design_id)
    ctx = ctx or SlideContext()
    if enforce_rules:
        verdict = assess(spec, work, has_companion=ctx.companion is not None)
        if not verdict.ok:
            raise UnsuitableDesign(f"{design_id} blocked for {work.cid}: {', '.join(verdict.blocked_by)}")
    css, body, ground = spec.builder(work, ctx)
    return page_html(css, body, ground)


@dataclass
class SlideJob:
    design_id: str
    work: SlideWork
    out: Path
    ctx: SlideContext = field(default_factory=SlideContext)


def render_slides(jobs: list[SlideJob], enforce_rules: bool = True) -> dict[str, dict]:
    """Render jobs with one Chromium page; returns a probe (text boxes, fonts, contrast, timing) per output."""
    probes: dict[str, dict] = {}
    if not jobs:
        return probes
    with Renderer(jobs[0].ctx.cache_dir) as r:
        for job in jobs:
            doc = build_html(job.design_id, job.work, job.ctx, enforce_rules)
            p = r.render_html(doc, job.out)
            p.update(design=job.design_id, cid=job.work.cid)
            probes[str(job.out)] = p
    return probes
