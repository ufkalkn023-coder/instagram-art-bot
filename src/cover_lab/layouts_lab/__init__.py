"""Phase 6.1 prototype studios: parametric cover engines grouped by design studio.

Each studio module (``studio_a`` ... ``studio_f``) exports ``LAYOUTS: dict[str, engine]`` with
the same contract as ``layouts_editorial.EDITORIAL_LAYOUTS``: an engine takes an
``EditorialContext`` and returns ``(body_css, body_html)``. Its design-system entries
(families, compositions, palettes, typography pairings) live in
``data/cover_lab/phase61/<studio>.json`` until review promotes them into the production
design system.

Studios are developed in parallel, so ``ARTFOLIO_LAB_STUDIOS`` (comma-separated, e.g.
``studio_a``) restricts which modules are imported: a half-written module in one studio can
never break renders in another. Unset, every studio loads and any import error is raised.
"""

from __future__ import annotations

import importlib
import os
from typing import Any, Callable

STUDIOS: tuple[str, ...] = ("studio_a", "studio_b", "studio_c", "studio_d", "studio_e", "studio_f")
LAB_STUDIOS_ENV = "ARTFOLIO_LAB_STUDIOS"


def selected_studios() -> tuple[str, ...]:
    raw = os.environ.get(LAB_STUDIOS_ENV, "").strip()
    if not raw:
        return STUDIOS
    wanted = {s.strip() for s in raw.split(",") if s.strip()}
    return tuple(s for s in STUDIOS if s in wanted)


def load_lab_layouts() -> dict[str, Callable[[Any], tuple[str, str]]]:
    """Merge the ``LAYOUTS`` of the selected studios; duplicate engine ids are an error."""
    merged: dict[str, Callable[[Any], tuple[str, str]]] = {}
    for name in selected_studios():
        module = importlib.import_module(f"{__name__}.{name}")
        for engine_id, fn in getattr(module, "LAYOUTS", {}).items():
            if engine_id in merged:
                raise ValueError(f"duplicate lab engine id {engine_id!r} in {name}")
            merged[engine_id] = fn
    return merged
