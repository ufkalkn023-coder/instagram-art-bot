"""Data model of an editorial cover."""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

from src.artwork_visual_features import ArtworkVisualFeatures


class CoverMode(str, Enum):
    """Supported editorial presentations of a rights-policy-eligible cover."""

    FULL_ARTWORK = "FULL_ARTWORK"
    DETAIL_CROP = "DETAIL_CROP"


@dataclass(frozen=True)
class CoverScoreBreakdown:
    """Explainable inputs to the deterministic editorial-cover score."""

    theme_relevance: float
    technical_quality: float
    resolution: float
    composition_suitability: float
    crop_flexibility: float
    visual_readability: float
    aspect_ratio: float

    @property
    def total(self) -> float:
        return round(
            self.theme_relevance
            + self.technical_quality
            + self.resolution
            + self.composition_suitability
            + self.crop_flexibility
            + self.visual_readability
            + self.aspect_ratio,
            2,
        )


@dataclass(frozen=True)
class CoverAsset:
    """The selected source artwork and its local editorial presentation."""

    artwork: Mapping[str, Any]
    local_image_path: str
    mode: CoverMode
    cover_score: float
    score_breakdown: CoverScoreBreakdown
    visual_features: ArtworkVisualFeatures | None = None

    @property
    def canonical_id(self) -> str:
        return str(self.artwork["id"])
