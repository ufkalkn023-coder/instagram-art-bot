"""Typed product policy for adaptive editorial carousel cardinality."""

from dataclasses import dataclass
from typing import Final


# Owner decision 2026-12-15: no Artfolio cap on carousel length below the platform's. The
# Instagram Graph API publishes at most 10 carousel children (the app allows 20, the API
# does not), so a carousel is one cover plus up to 9 featured works.
INSTAGRAM_API_MAX_CAROUSEL_ITEMS: Final[int] = 10
MIN_FEATURED_WORKS: Final[int] = 5
MAX_FEATURED_WORKS: Final[int] = INSTAGRAM_API_MAX_CAROUSEL_ITEMS - 1
MIN_TOTAL_SLIDES: Final[int] = 6
MAX_TOTAL_SLIDES: Final[int] = INSTAGRAM_API_MAX_CAROUSEL_ITEMS
# Automatic selection (no curated spec) keeps its earlier editorial size; the ceilings above
# only stop rejecting longer curated carousels.
ADAPTIVE_MAX_FEATURED_WORKS: Final[int] = 8


@dataclass(frozen=True)
class CarouselSizePolicy:
    """Bounds and explainable marginal-inclusion calibration."""

    min_featured: int = MIN_FEATURED_WORKS
    max_featured: int = ADAPTIVE_MAX_FEATURED_WORKS
    min_total_slides: int = MIN_TOTAL_SLIDES
    max_total_slides: int = ADAPTIVE_MAX_FEATURED_WORKS + 1
    marginal_inclusion_threshold: float = 70.0
    set_effect_weight: float = 2.0
    max_set_effect: float = 5.0
    relaxed_constraint_penalty: float = 4.0

    def __post_init__(self) -> None:
        if self.min_total_slides != self.min_featured + 1:
            raise ValueError("Minimum total slides must include one distinct cover")
        if self.max_total_slides != self.max_featured + 1:
            raise ValueError("Maximum total slides must include one distinct cover")


ADAPTIVE_CAROUSEL_SIZE_POLICY: Final[CarouselSizePolicy] = CarouselSizePolicy()
