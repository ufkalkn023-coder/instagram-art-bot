"""Read-only validation of legacy story deliveries kept in durable publication state.

The story delivery path (``src/story_delivery.py`` on origin/main) is retired, but
production state still holds Feed publications, live locks and receipts that carry its
``story_delivery`` payload. Those records must stay readable so preflight, scheduling and
duplicate protection keep working. This module ports the origin/main structural rules
so a legacy payload is accepted only when it is coherent with its own publication.

Writing a new story delivery is not supported: ``publication_state`` rejects any new
publication, reservation or receipt that carries one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

LEGACY_STORY_SCHEMAS = (
    "artfolio-story-delivery-v1",
    "artfolio-story-delivery-v2",
    "artfolio-story-delivery-v3",
)
_DIGEST = r"^[a-f0-9]{64}$"


class LegacyStoryPage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    role: Literal["cover", "artwork", "detail", "comparison", "context", "closing"]
    artwork_ids: tuple[str, ...] = Field(min_length=1, max_length=2)
    sha256: str = Field(pattern=_DIGEST)


class LegacyStoryDelivery(BaseModel):
    """Structural copy of origin/main ``StoryDelivery``; used for reading only."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[
        "artfolio-story-delivery-v1", "artfolio-story-delivery-v2", "artfolio-story-delivery-v3"
    ]
    reviewed_revision: int = Field(ge=1, strict=True)
    reviewed_digest: str = Field(pattern=_DIGEST)
    source_ids: tuple[str, ...] = Field(min_length=1, max_length=8)
    source_sha256: dict[str, str]
    artwork_sha256: dict[str, str]
    caption_sha256: str = Field(pattern=_DIGEST)
    public_title: str = Field(min_length=1, max_length=180)
    theme_id: str = Field(min_length=1, max_length=100)
    theme_title: str = Field(min_length=1, max_length=180)
    narrative: Literal["single_study", "comparison", "thematic_selection"]
    cover_variant: Literal["museum_journal", "artwork_first", "detail_study"]
    headline_kind: Literal["source_title", "factual_collection", "ai_proposal", "user_edit"]
    pages: tuple[LegacyStoryPage, ...] = Field(min_length=1, max_length=10)

    @field_validator("source_sha256", "artwork_sha256")
    @classmethod
    def valid_hashes(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not isinstance(h, str) or not re.fullmatch(_DIGEST, h) for h in value.values()):
            raise ValueError("Invalid story source digest")
        return value

    @model_validator(mode="after")
    def coherent_delivery(self):
        from src.models import require_canonical_artwork_id

        ids = self.source_ids
        for identity in ids:
            require_canonical_artwork_id(identity)
        known = set(ids)
        count = len(ids)
        if (
            count != len(known)
            or set(self.source_sha256) != known
            or set(self.artwork_sha256) != known
            or (self.narrative == "single_study" and count != 1)
            or (self.narrative == "comparison" and count != 2)
            or (self.narrative == "thematic_selection" and not 3 <= count <= 8)
        ):
            raise ValueError("Story source registry does not match narrative")
        pages = self.pages
        if len({page.id for page in pages}) != len(pages):
            raise ValueError("Story page identities must be unique")
        if self.schema_version == "artfolio-story-delivery-v1":
            if (
                len(pages) < 3
                or pages[0].role != "cover"
                or pages[-1].role != "closing"
                or sum(page.role == "cover" for page in pages) != 1
                or sum(page.role == "closing" for page in pages) != 1
            ):
                raise ValueError("Story page order/identity is invalid")
        elif (
            any(page.role not in {"artwork", "detail", "comparison"} for page in pages)
            or pages[0].role not in {"artwork", "detail"}
            or sum(page.role == "artwork" for page in pages) != count
        ):
            raise ValueError("Editorial delivery requires meaningful unique pages and full source views")
        for page in pages:
            expected = 2 if page.role == "comparison" else 1
            if (
                len(page.artwork_ids) != expected
                or len(set(page.artwork_ids)) != expected
                or set(page.artwork_ids) - known
            ):
                raise ValueError("Story page refers to invalid source membership")
        if {page.artwork_ids[0] for page in pages if page.role == "artwork"} != known:
            raise ValueError("Story requires a full page for every source")
        if pages[0].artwork_ids != ids[:1]:
            raise ValueError("Story cover must match first reserved source")
        if self.narrative == "comparison" and not any(page.role == "comparison" for page in pages):
            raise ValueError("Comparison requires a comparison page")
        return self

    @property
    def publication_format(self) -> Literal["single", "carousel"]:
        if self.schema_version != "artfolio-story-delivery-v1" and len(self.pages) == 1:
            return "single"
        return "carousel"


def validate_legacy_story(
    story: Mapping[str, Any], *, publication_type: str, artwork_ids: Sequence[str | None]
) -> LegacyStoryDelivery:
    """Validate a stored legacy story against the publication that carries it."""
    delivery = LegacyStoryDelivery.model_validate(dict(story))
    if delivery.publication_format != publication_type:
        raise ValueError("Legacy story format does not match its publication type")
    if tuple(artwork_ids) != delivery.source_ids:
        raise ValueError("Legacy story source membership/order mismatch")
    return delivery
