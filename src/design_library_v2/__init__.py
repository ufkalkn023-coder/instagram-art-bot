"""Design Library V2: thirty covers and inner slides from the 2026-12-14 canvas review.

Status: dry run only. Nothing here is called by Studio or the autopilot yet; the owner
approves a dry-run report (``scripts/design_library_v2_dryrun.py``) before the library is
wired into packaging and publishing.

    from src.design_library_v2 import registry, render
    registry.available(post)                       # design ids the post has data for
    render.render([render.Job("V03", post, out)])  # JPEG plus QA probe
"""
