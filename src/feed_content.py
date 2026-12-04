"""Reusable local Feed content, independent of publication authorization/state."""

from dataclasses import dataclass, field
from typing import Any, Literal
import hashlib
import json


@dataclass(frozen=True)
class PreparedFeedContent:
    publication_format: Literal["single", "carousel"]
    artworks: tuple[dict[str, Any], ...]
    media_paths: tuple[str, ...]
    caption: str
    alt_text: str | None = None
    publication_metadata: dict[str, Any] = field(default_factory=dict)
    theme_id: str | None = None
    theme_family: str | None = None
    carousel_format: str | None = None

    def __post_init__(self) -> None:
        count = len(self.artworks)
        media_count = len(self.media_paths)
        if self.publication_format == "single":
            valid = count == 1 and media_count == 1
        elif self.publication_format == "carousel":
            # Legacy distinct-cover carousels carry N+1 artworks for N+1 slides (4..9).
            # Composite-cover carousels carry N artworks (3..7) with N+1 slides (4..8).
            valid = (
                (4 <= count <= 9 and media_count == count)
                or (3 <= count <= 7 and media_count == count + 1)
            )
        else:
            valid = False
        if not valid:
            raise ValueError("Prepared content must match the Feed format cardinality")
        if not isinstance(self.caption, str) or not self.caption.strip() or len(self.caption) > 2200:
            raise ValueError("Prepared Feed caption is empty or too long")

    @property
    def is_composite_cover(self) -> bool:
        return (
            self.publication_format == "carousel"
            and len(self.media_paths) == len(self.artworks) + 1
        )

    @property
    def publication_ids(self) -> tuple[str, ...]:
        return tuple(art["id"] for art in self.artworks)

    @property
    def featured_ids(self) -> tuple[str, ...]:
        if self.is_composite_cover:
            return self.publication_ids
        return self.publication_ids[1:]


def artwork_digest(artwork: dict) -> str:
    return hashlib.sha256(json.dumps(artwork, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()
