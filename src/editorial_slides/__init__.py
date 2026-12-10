"""Editorial inner-slide library for Artfolio carousels (owner-approved 2026-12-08).

Thirty HTML/CSS slide compositions chosen by the owner from the Carousel Design Lab
(families A art book, B contemporary editorial, C museum catalogue, N adaptive).
Each design takes one verified artwork record and returns a 1080x1350 page that a
local Chromium renders. The artwork pixels are never generated, extended or edited:
designs only place, scale or crop the museum image.

Studio renders inner slides from this library (src/studio/editorial_inner.py, flag
config.EDITORIAL_SLIDES_MODE / ARTFOLIO_EDITORIAL_SLIDES, default on since 2026-12-09);
sequence.py plans roles and designs per carousel. Covers stay with Cover Lab.
"""
from __future__ import annotations

from src.editorial_slides.registry import DESIGNS, DesignSpec, get_design, owner_library_ids
from src.editorial_slides.suitability import Suitability, assess, suitable_designs
from src.editorial_slides.work import SlideWork

__all__ = [
    "DESIGNS",
    "DesignSpec",
    "SlideWork",
    "Suitability",
    "assess",
    "get_design",
    "owner_library_ids",
    "suitable_designs",
]
