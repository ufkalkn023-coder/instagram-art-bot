"""Shared, source-bound editorial research packet for Artfolio Carousel and Reel prep.

Reads an existing verified artwork record without mutating it, keeps museum-verified
facts, directly visible details, and editorial interpretations in separate fields,
stores image URL, museum record URL, and usage-rights source separately without
fabricating missing provenance or licenses, and derives both a Carousel proposal
and a single-detail Reel proposal from the same packet.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from src.carousel_copy import find_em_dash_or_slop_violations
from src.editorial_copy import check_copy
from src.editorial_design import _validate_focus
from src.editorial_v2 import StrictModel
from src.models import (
    CONFIRMED_RIGHTS_STATUSES,
    NormalizedArtwork,
    normalize_artwork_id,
)
from src.rights_policy import RightsPolicyMode, is_rights_eligible

DEFAULT_POOL_INDEX_PATH = Path(__file__).resolve().parent.parent / "data" / "pool" / "pool_index.json"
DEFAULT_VERIFIED_EXAMPLE_ID = "rijksmuseum_SK-A-2704"
REEL_SAFE_ZONE_PX: dict[str, int] = {
    "top": 110,
    "right": 115,
    "bottom": 260,
    "left": 70,
}

EvidenceLayer = Literal[
    "museum_facts",
    "visible_details",
    "editorial_interpretations",
    "sources",
]

_EM_DASH_CHARS = ("\u2014", "\u2013")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _clean_optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _validate_optional_https_url(value: object, *, field_name: str) -> str | None:
    text = _clean_optional_text(value)
    if text is None:
        return None
    try:
        parsed = urlsplit(text)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError(f"{field_name} must be a valid HTTPS URL")
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid HTTPS URL") from exc
    return text


def _validate_editorial_english(text: str, *, field_name: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    if any(ch in cleaned for ch in _EM_DASH_CHARS):
        raise ValueError(f"{field_name} must not contain em-dashes or en-dashes")
    check_copy(cleaned)
    violations = find_em_dash_or_slop_violations(cleaned)
    if violations:
        raise ValueError(f"{field_name} failed editorial copy checks: {', '.join(violations)}")
    return cleaned


def _first_sentences(text: str, *, max_sentences: int = 2, max_chars: int = 260) -> str:
    """Return a concise verbatim excerpt from a museum curatorial note without fabricating."""
    normalized = " ".join(text.split())
    sentences = _SENTENCE_SPLIT_RE.split(normalized)
    selected = " ".join(sentences[:max_sentences]).strip()
    if len(selected) <= max_chars:
        return selected
    trimmed = selected[: max_chars - 3].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{trimmed}..."


def _sanitize_viewer_line(text: str) -> str:
    """Normalize museum text for viewer-facing lines without adding em-dashes."""
    cleaned = " ".join(text.split())
    cleaned = cleaned.replace("\u2014", ", ").replace("\u2013", " to ")
    cleaned = re.sub(r"\s+,", ",", cleaned)
    return cleaned.strip()


class ArtworkSources(StrictModel):
    """Separate provenance fields; missing URLs, rights, or licenses stay None."""

    image_url: str | None = None
    museum_record_url: str | None = None
    rights_status: str | None = None
    rights_source: str | None = None
    license: str | None = None
    rights_verified: bool = False
    missing_fields: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_provenance_separation(self) -> ArtworkSources:
        _validate_optional_https_url(self.image_url, field_name="image_url")
        _validate_optional_https_url(self.museum_record_url, field_name="museum_record_url")
        if (
            self.image_url is not None
            and self.museum_record_url is not None
            and self.image_url == self.museum_record_url
        ):
            raise ValueError("image_url and museum_record_url must be stored separately")
        if self.rights_verified and self.rights_status not in CONFIRMED_RIGHTS_STATUSES:
            raise ValueError("rights_verified requires a confirmed public-domain/open-access status")
        return self


class MuseumVerifiedFacts(StrictModel):
    """Facts strictly taken from the museum record, never inferred or invented."""

    canonical_id: str = Field(min_length=1, max_length=150)
    source: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=300)
    artist: str | None = None
    creation_date: str | None = None
    medium: str | None = None
    dimensions: str | None = None
    museum_name: str | None = None
    credit_line: str | None = None
    curatorial_note: str | None = None
    fact_entries: tuple[str, ...] = ()


class VisibleDetail(StrictModel):
    """A detail directly observable in the artwork image."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    heading: str = Field(min_length=3, max_length=90)
    observation: str = Field(min_length=8, max_length=350)
    focus: tuple[float, float, float, float] | None = None
    location_hint: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def validate_detail(self) -> VisibleDetail:
        _validate_editorial_english(self.heading, field_name="visible_detail.heading")
        _validate_editorial_english(self.observation, field_name="visible_detail.observation")
        if self.focus is not None:
            _validate_focus(self.focus)
        if self.location_hint is not None:
            _validate_editorial_english(self.location_hint, field_name="visible_detail.location_hint")
        return self


class EditorialInterpretation(StrictModel):
    """Editorial commentary clearly separated from verified facts and visual observations."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    claim: str = Field(min_length=12, max_length=400)
    grounded_in: tuple[str, ...] = ()
    is_editorial_interpretation: Literal[True] = True

    @model_validator(mode="after")
    def validate_claim(self) -> EditorialInterpretation:
        _validate_editorial_english(self.claim, field_name="editorial_interpretation.claim")
        return self


class EditorialResearchPacket(StrictModel):
    """Single source-bound research packet shared by Carousel and Reel preparation."""

    schema_version: Literal["artfolio-research-packet-v1"] = "artfolio-research-packet-v1"
    museum_facts: MuseumVerifiedFacts
    visible_details: tuple[VisibleDetail, ...] = ()
    editorial_interpretations: tuple[EditorialInterpretation, ...] = ()
    sources: ArtworkSources
    manual_review_required: Literal[True] = True
    publication_ready: Literal[False] = False

    @model_validator(mode="after")
    def validate_packet_integrity(self) -> EditorialResearchPacket:
        detail_ids = [item.id for item in self.visible_details]
        if len(set(detail_ids)) != len(detail_ids):
            raise ValueError("visible_details IDs must be unique")
        interp_ids = [item.id for item in self.editorial_interpretations]
        if len(set(interp_ids)) != len(interp_ids):
            raise ValueError("editorial_interpretations IDs must be unique")
        valid_refs = set(detail_ids) | {"museum_facts", "curatorial_note"}
        for item in self.editorial_interpretations:
            unknown_refs = [ref for ref in item.grounded_in if ref not in valid_refs]
            if unknown_refs:
                raise ValueError(
                    f"editorial_interpretation '{item.id}' references unknown grounding: {', '.join(unknown_refs)}"
                )
        return self


class CarouselSlidePlan(StrictModel):
    """One slide in a Carousel working proposal derived from a research packet."""

    slide_number: int = Field(ge=1, le=10)
    role: Literal[
        "cover",
        "full_work",
        "comparison",
        "detail",
        "context",
        "editorial_takeaway",
        "provenance",
    ]
    headline: str = Field(min_length=3, max_length=140)
    body: str = Field(min_length=8, max_length=450)
    evidence_layers: tuple[EvidenceLayer, ...] = Field(min_length=1)
    detail_id: str | None = None
    focus: tuple[float, float, float, float] | None = None

    @model_validator(mode="after")
    def validate_slide(self) -> CarouselSlidePlan:
        if any(ch in self.headline for ch in _EM_DASH_CHARS) or any(ch in self.body for ch in _EM_DASH_CHARS):
            raise ValueError("Carousel slide copy must not contain em-dashes or en-dashes")
        if self.focus is not None:
            _validate_focus(self.focus)
        return self


class CarouselProposal(StrictModel):
    """Carousel working proposal focused on visual comparison or a multi-slide sequence."""

    format: Literal["carousel"] = "carousel"
    mode: Literal["visual_comparison", "slide_sequence"]
    packet_artwork_id: str = Field(min_length=1, max_length=150)
    companion_artwork_ids: tuple[str, ...] = ()
    title: str = Field(min_length=3, max_length=120)
    editorial_angle: str = Field(min_length=12, max_length=400)
    slides: tuple[CarouselSlidePlan, ...] = Field(min_length=3, max_length=10)
    provenance_summary: ArtworkSources
    manual_review_required: Literal[True] = True
    publication_ready: Literal[False] = False

    @model_validator(mode="after")
    def validate_carousel(self) -> CarouselProposal:
        _validate_editorial_english(self.title, field_name="carousel.title")
        _validate_editorial_english(self.editorial_angle, field_name="carousel.editorial_angle")
        if self.mode == "visual_comparison" and not self.companion_artwork_ids:
            raise ValueError("visual_comparison mode requires at least one companion artwork")
        return self


class ReelBeatPlan(StrictModel):
    """One narrative beat in a single-detail Reel working proposal."""

    beat_number: int = Field(ge=1, le=8)
    role: Literal[
        "detail_hook",
        "visual_evidence",
        "museum_context",
        "full_reveal",
        "provenance_card",
    ]
    duration_seconds: float = Field(gt=0, le=15)
    camera_note: str = Field(min_length=8, max_length=240)
    on_screen_text: str = Field(min_length=5, max_length=320)
    evidence_layers: tuple[EvidenceLayer, ...] = Field(min_length=1)
    focus: tuple[float, float, float, float] | None = None

    @model_validator(mode="after")
    def validate_beat(self) -> ReelBeatPlan:
        if any(ch in self.on_screen_text for ch in _EM_DASH_CHARS):
            raise ValueError("Reel on_screen_text must not contain em-dashes or en-dashes")
        if self.focus is not None:
            _validate_focus(self.focus)
        return self


class ReelProposal(StrictModel):
    """Reel working proposal built around a single observable detail."""

    format: Literal["reel"] = "reel"
    mode: Literal["single_detail_story"] = "single_detail_story"
    packet_artwork_id: str = Field(min_length=1, max_length=150)
    focus_detail_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=3, max_length=120)
    story_arc: str = Field(min_length=12, max_length=400)
    estimated_duration_seconds: float = Field(ge=20.0, le=60.0)
    audio_mode: Literal["silent_manual_music"] = "silent_manual_music"
    safe_zone_px: dict[str, int] = Field(default_factory=lambda: dict(REEL_SAFE_ZONE_PX))
    beats: tuple[ReelBeatPlan, ...] = Field(min_length=4, max_length=6)
    provenance_summary: ArtworkSources
    manual_review_required: Literal[True] = True
    publication_ready: Literal[False] = False

    @model_validator(mode="after")
    def validate_reel(self) -> ReelProposal:
        _validate_editorial_english(self.title, field_name="reel.title")
        _validate_editorial_english(self.story_arc, field_name="reel.story_arc")
        total = round(sum(beat.duration_seconds for beat in self.beats), 2)
        if abs(total - self.estimated_duration_seconds) > 0.1:
            raise ValueError("estimated_duration_seconds must equal the sum of beat durations")
        return self


class DualFormatProposals(StrictModel):
    """Both Carousel and Reel working proposals generated from one shared research packet."""

    packet: EditorialResearchPacket
    carousel: CarouselProposal
    reel: ReelProposal


def _extract_record_fields(artwork_record: NormalizedArtwork | Mapping[str, Any]) -> dict[str, Any]:
    """Read an existing artwork record without mutating the caller's object."""
    if isinstance(artwork_record, NormalizedArtwork):
        return {
            "canonical_id": artwork_record.canonical_id,
            "source": artwork_record.source,
            "title": _clean_optional_text(artwork_record.title),
            "artist": _clean_optional_text(artwork_record.artist_display_name or artwork_record.artist_name),
            "creation_date": _clean_optional_text(
                artwork_record.creation_date_display or artwork_record.creation_date
            ),
            "medium": _clean_optional_text(artwork_record.medium),
            "dimensions": _clean_optional_text(artwork_record.dimensions),
            "museum_name": _clean_optional_text(artwork_record.museum_name),
            "credit_line": _clean_optional_text(artwork_record.credit_line),
            "curatorial_note": _clean_optional_text(artwork_record.description),
            "museum_record_url": _clean_optional_text(
                artwork_record.artwork_url or artwork_record.museum_url
            ),
            "image_url": _clean_optional_text(artwork_record.image_url),
            "rights_status": _clean_optional_text(artwork_record.rights_status),
            "rights_source": _clean_optional_text(
                artwork_record.rights_text or artwork_record.copyright_notice
            ),
            "license": _clean_optional_text(artwork_record.license),
            "is_public_domain": artwork_record.is_public_domain,
            "normalized_artwork": artwork_record,
        }
    if not isinstance(artwork_record, Mapping):
        raise TypeError("artwork_record must be a NormalizedArtwork or a mapping")

    source = _clean_optional_text(artwork_record.get("source"))
    raw_canonical = _clean_optional_text(
        artwork_record.get("canonical_id") or artwork_record.get("source_key")
    )
    if raw_canonical is None:
        source_id = _clean_optional_text(artwork_record.get("source_id"))
        if source and source_id:
            raw_canonical = f"{source}_{source_id}"
    canonical_id = normalize_artwork_id(raw_canonical) if raw_canonical else None
    if not source and canonical_id and "_" in canonical_id:
        source = canonical_id.split("_", 1)[0]

    raw_public_domain = artwork_record.get("is_public_domain")
    is_public_domain = raw_public_domain if isinstance(raw_public_domain, bool) else None

    return {
        "canonical_id": canonical_id,
        "source": source,
        "title": _clean_optional_text(artwork_record.get("title")),
        "artist": _clean_optional_text(
            artwork_record.get("artist_display_name")
            or artwork_record.get("artist")
            or artwork_record.get("artist_name")
        ),
        "creation_date": _clean_optional_text(
            artwork_record.get("creation_date_display")
            or artwork_record.get("date")
            or artwork_record.get("creation_date")
        ),
        "medium": _clean_optional_text(artwork_record.get("medium")),
        "dimensions": _clean_optional_text(
            artwork_record.get("dimensions_cm") or artwork_record.get("dimensions")
        ),
        "museum_name": _clean_optional_text(
            artwork_record.get("museum_name") or artwork_record.get("institution")
        ),
        "credit_line": _clean_optional_text(artwork_record.get("credit_line")),
        "curatorial_note": _clean_optional_text(
            artwork_record.get("curatorial_note") or artwork_record.get("description")
        ),
        "museum_record_url": _clean_optional_text(
            artwork_record.get("museum_record_url")
            or artwork_record.get("artwork_url")
            or artwork_record.get("museum_url")
        ),
        "image_url": _clean_optional_text(artwork_record.get("image_url")),
        "rights_status": _clean_optional_text(artwork_record.get("rights_status")),
        "rights_source": _clean_optional_text(
            artwork_record.get("rights_source")
            or artwork_record.get("rights_basis")
            or artwork_record.get("rights_text")
            or artwork_record.get("copyright_notice")
        ),
        "license": _clean_optional_text(artwork_record.get("license")),
        "is_public_domain": is_public_domain,
        "normalized_artwork": None,
    }


def build_editorial_research_packet(
    artwork_record: NormalizedArtwork | Mapping[str, Any],
    *,
    museum_record_url: str | None = None,
    image_url: str | None = None,
    rights_status: str | None = None,
    rights_source: str | None = None,
    license: str | None = None,
    curatorial_note: str | None = None,
    visible_details: Sequence[VisibleDetail | Mapping[str, Any]] = (),
    editorial_interpretations: Sequence[EditorialInterpretation | Mapping[str, Any]] = (),
) -> EditorialResearchPacket:
    """Build an immutable research packet from a read-only artwork record.

    Missing URLs, rights metadata, or license fields are preserved as None and
    listed in ``sources.missing_fields`` instead of being guessed or fabricated.
    """
    extracted = _extract_record_fields(artwork_record)
    canonical_id = extracted["canonical_id"]
    source = extracted["source"]
    title = extracted["title"]
    if not canonical_id or not source or not title:
        raise ValueError("artwork_record must include canonical_id (or source + source_id), source, and title")

    resolved_museum_url = _validate_optional_https_url(
        museum_record_url if museum_record_url is not None else extracted["museum_record_url"],
        field_name="museum_record_url",
    )
    resolved_image_url = _validate_optional_https_url(
        image_url if image_url is not None else extracted["image_url"],
        field_name="image_url",
    )
    resolved_rights_status = _clean_optional_text(
        rights_status if rights_status is not None else extracted["rights_status"]
    )
    resolved_rights_source = _clean_optional_text(
        rights_source if rights_source is not None else extracted["rights_source"]
    )
    resolved_license = _clean_optional_text(
        license if license is not None else extracted["license"]
    )
    resolved_curatorial_note = _clean_optional_text(
        curatorial_note if curatorial_note is not None else extracted["curatorial_note"]
    )

    normalized_artwork = extracted["normalized_artwork"]
    if normalized_artwork is not None and rights_status is None:
        rights_verified = is_rights_eligible(
            normalized_artwork, RightsPolicyMode.STRICT_PUBLIC_DOMAIN
        )
    else:
        public_domain_flag = extracted["is_public_domain"]
        rights_verified = bool(
            resolved_rights_status in CONFIRMED_RIGHTS_STATUSES
            and (public_domain_flag is not False)
        )

    missing_fields = tuple(
        field_name
        for field_name, field_value in (
            ("image_url", resolved_image_url),
            ("museum_record_url", resolved_museum_url),
            ("rights_status", resolved_rights_status),
            ("rights_source", resolved_rights_source),
            ("license", resolved_license),
        )
        if field_value is None
    )

    fact_pairs = (
        ("Title", title),
        ("Artist", extracted["artist"]),
        ("Date", extracted["creation_date"]),
        ("Medium", extracted["medium"]),
        ("Dimensions", extracted["dimensions"]),
        ("Collection", extracted["museum_name"]),
        ("Credit", extracted["credit_line"]),
    )
    fact_entries = tuple(f"{label}: {value}" for label, value in fact_pairs if value)

    facts = MuseumVerifiedFacts(
        canonical_id=canonical_id,
        source=source,
        title=title,
        artist=extracted["artist"],
        creation_date=extracted["creation_date"],
        medium=extracted["medium"],
        dimensions=extracted["dimensions"],
        museum_name=extracted["museum_name"],
        credit_line=extracted["credit_line"],
        curatorial_note=resolved_curatorial_note,
        fact_entries=fact_entries,
    )
    sources = ArtworkSources(
        image_url=resolved_image_url,
        museum_record_url=resolved_museum_url,
        rights_status=resolved_rights_status,
        rights_source=resolved_rights_source,
        license=resolved_license,
        rights_verified=rights_verified,
        missing_fields=missing_fields,
    )
    parsed_details = tuple(
        item if isinstance(item, VisibleDetail) else VisibleDetail.model_validate(dict(item))
        for item in visible_details
    )
    parsed_interpretations = tuple(
        item
        if isinstance(item, EditorialInterpretation)
        else EditorialInterpretation.model_validate(dict(item))
        for item in editorial_interpretations
    )
    return EditorialResearchPacket(
        museum_facts=facts,
        visible_details=parsed_details,
        editorial_interpretations=parsed_interpretations,
        sources=sources,
    )


def _format_provenance_body(packet: EditorialResearchPacket) -> str:
    facts = packet.museum_facts
    src = packet.sources
    parts = [
        _sanitize_viewer_line(facts.title),
        _sanitize_viewer_line(facts.artist) if facts.artist else None,
        _sanitize_viewer_line(facts.creation_date) if facts.creation_date else None,
        _sanitize_viewer_line(facts.medium) if facts.medium else None,
        _sanitize_viewer_line(facts.museum_name) if facts.museum_name else None,
    ]
    credit_line = ", ".join(part for part in parts if part)
    rights_label = src.rights_status or "Rights status not recorded"
    rights_basis = f" ({src.rights_source})" if src.rights_source else ""
    license_part = f" License: {src.license}." if src.license else " License: not recorded in source."
    return f"{credit_line}. Usage status: {rights_label}{rights_basis}.{license_part}"


def build_carousel_proposal(
    packet: EditorialResearchPacket,
    *,
    companion_packet: EditorialResearchPacket | None = None,
    comparison_aspect: str | None = None,
    title: str | None = None,
) -> CarouselProposal:
    """Derive a Carousel working proposal (visual comparison or slide sequence) from a packet."""
    facts = packet.museum_facts
    if not packet.visible_details and not facts.curatorial_note:
        raise ValueError("Carousel proposal requires at least one visible detail or curatorial note")

    slides: list[CarouselSlidePlan] = []
    if companion_packet is not None:
        if companion_packet.museum_facts.canonical_id == facts.canonical_id:
            raise ValueError("companion_packet must refer to a different artwork")
        aspect = _clean_optional_text(comparison_aspect) or "surface and spatial structure"
        proposal_title = title or f"Two readings of {aspect}"
        angle = (
            f"Compare {_sanitize_viewer_line(facts.title)} and "
            f"{_sanitize_viewer_line(companion_packet.museum_facts.title)} through {aspect}."
        )
        left_obs = (
            packet.visible_details[0].observation
            if packet.visible_details
            else _sanitize_viewer_line(_first_sentences(facts.curatorial_note or "", max_sentences=1))
        )
        right_obs = (
            companion_packet.visible_details[0].observation
            if companion_packet.visible_details
            else _sanitize_viewer_line(
                _first_sentences(companion_packet.museum_facts.curatorial_note or "", max_sentences=1)
            )
            or f"Documented in {companion_packet.museum_facts.museum_name or 'the museum record'}."
        )
        slides.append(
            CarouselSlidePlan(
                slide_number=1,
                role="cover",
                headline=proposal_title,
                body=angle,
                evidence_layers=("museum_facts", "visible_details"),
            )
        )
        slides.append(
            CarouselSlidePlan(
                slide_number=2,
                role="comparison",
                headline=f"Work 1: {_sanitize_viewer_line(facts.title)}",
                body=left_obs,
                evidence_layers=(
                    ("visible_details", "museum_facts")
                    if packet.visible_details
                    else ("museum_facts",)
                ),
                detail_id=packet.visible_details[0].id if packet.visible_details else None,
                focus=packet.visible_details[0].focus if packet.visible_details else None,
            )
        )
        slides.append(
            CarouselSlidePlan(
                slide_number=3,
                role="comparison",
                headline=f"Work 2: {_sanitize_viewer_line(companion_packet.museum_facts.title)}",
                body=right_obs,
                evidence_layers=(
                    ("visible_details", "museum_facts")
                    if companion_packet.visible_details
                    else ("museum_facts",)
                ),
                detail_id=(
                    companion_packet.visible_details[0].id
                    if companion_packet.visible_details
                    else None
                ),
                focus=(
                    companion_packet.visible_details[0].focus
                    if companion_packet.visible_details
                    else None
                ),
            )
        )
        if packet.editorial_interpretations:
            slides.append(
                CarouselSlidePlan(
                    slide_number=len(slides) + 1,
                    role="editorial_takeaway",
                    headline="Editorial comparison note",
                    body=packet.editorial_interpretations[0].claim,
                    evidence_layers=("editorial_interpretations",),
                )
            )
        slides.append(
            CarouselSlidePlan(
                slide_number=len(slides) + 1,
                role="provenance",
                headline="Verified museum records",
                body=_format_provenance_body(packet),
                evidence_layers=("museum_facts", "sources"),
            )
        )
        return CarouselProposal(
            mode="visual_comparison",
            packet_artwork_id=facts.canonical_id,
            companion_artwork_ids=(companion_packet.museum_facts.canonical_id,),
            title=proposal_title,
            editorial_angle=angle,
            slides=tuple(slides),
            provenance_summary=packet.sources,
        )

    lead_detail = packet.visible_details[0] if packet.visible_details else None
    proposal_title = title or (
        lead_detail.heading if lead_detail else f"Reading {_sanitize_viewer_line(facts.title)}"
    )
    angle = (
        packet.editorial_interpretations[0].claim
        if packet.editorial_interpretations
        else f"Step through the visible surface and museum record of {_sanitize_viewer_line(facts.title)}."
    )
    slides.append(
        CarouselSlidePlan(
            slide_number=1,
            role="cover",
            headline=proposal_title,
            body=(
                f"{_sanitize_viewer_line(facts.title)}"
                + (f" by {_sanitize_viewer_line(facts.artist)}" if facts.artist else "")
                + (f", {_sanitize_viewer_line(facts.creation_date)}." if facts.creation_date else ".")
            ),
            evidence_layers=("museum_facts",),
        )
    )
    slides.append(
        CarouselSlidePlan(
            slide_number=2,
            role="full_work",
            headline="Start with the full composition",
            body=(
                f"Full view of {_sanitize_viewer_line(facts.title)}"
                + (f" ({_sanitize_viewer_line(facts.medium)})" if facts.medium else "")
                + ". Notice how the main forms sit across the canvas before isolating details."
            ),
            evidence_layers=("museum_facts",),
        )
    )
    for detail in packet.visible_details[:3]:
        slides.append(
            CarouselSlidePlan(
                slide_number=len(slides) + 1,
                role="detail",
                headline=detail.heading,
                body=detail.observation,
                evidence_layers=("visible_details",),
                detail_id=detail.id,
                focus=detail.focus,
            )
        )
    if facts.curatorial_note:
        slides.append(
            CarouselSlidePlan(
                slide_number=len(slides) + 1,
                role="context",
                headline="What the museum record documents",
                body=_sanitize_viewer_line(_first_sentences(facts.curatorial_note, max_sentences=2)),
                evidence_layers=("museum_facts",),
            )
        )
    if packet.editorial_interpretations:
        slides.append(
            CarouselSlidePlan(
                slide_number=len(slides) + 1,
                role="editorial_takeaway",
                headline="Editorial reading",
                body=packet.editorial_interpretations[0].claim,
                evidence_layers=("editorial_interpretations",),
            )
        )
    slides.append(
        CarouselSlidePlan(
            slide_number=len(slides) + 1,
            role="provenance",
            headline="Museum record and rights",
            body=_format_provenance_body(packet),
            evidence_layers=("museum_facts", "sources"),
        )
    )
    return CarouselProposal(
        mode="slide_sequence",
        packet_artwork_id=facts.canonical_id,
        title=proposal_title,
        editorial_angle=angle,
        slides=tuple(slides),
        provenance_summary=packet.sources,
    )


def build_reel_proposal(
    packet: EditorialResearchPacket,
    *,
    detail_id: str | None = None,
    title: str | None = None,
) -> ReelProposal:
    """Derive a single-detail narrative Reel working proposal from a research packet."""
    if not packet.visible_details:
        raise ValueError("Reel proposal requires at least one visible detail to anchor the story")

    if detail_id is not None:
        chosen = next((item for item in packet.visible_details if item.id == detail_id), None)
        if chosen is None:
            raise ValueError(f"Unknown visible detail id: {detail_id}")
    else:
        chosen = next(
            (item for item in packet.visible_details if item.focus is not None),
            packet.visible_details[0],
        )

    facts = packet.museum_facts
    proposal_title = title or chosen.heading
    story_arc = (
        f"Open tightly on one visible detail ({chosen.heading.lower()}), ground it in the museum "
        f"record, and pull back to the full composition of {_sanitize_viewer_line(facts.title)}."
    )

    location_phrase = f" in {chosen.location_hint.lower()}" if chosen.location_hint else ""
    hook_text = (
        f"Start with {chosen.heading.lower()}."
        if (
            not chosen.location_hint
            or any(
                token in chosen.heading.lower()
                for token in chosen.location_hint.lower().split()
                if len(token) > 3
            )
        )
        else f"Start with {chosen.heading.lower()}{location_phrase}."
    )
    context_text = (
        _sanitize_viewer_line(_first_sentences(facts.curatorial_note, max_sentences=2))
        if facts.curatorial_note
        else (
            f"Documented as {_sanitize_viewer_line(facts.medium or 'a museum work')} "
            f"from {_sanitize_viewer_line(facts.creation_date or 'the collection archive')}."
        )
    )
    reveal_interp = next(
        (
            item
            for item in packet.editorial_interpretations
            if chosen.id in item.grounded_in or not item.grounded_in
        ),
        packet.editorial_interpretations[0] if packet.editorial_interpretations else None,
    )
    full_reveal_text = (
        reveal_interp.claim
        if reveal_interp is not None
        else f"Pulling back places this detail inside {_sanitize_viewer_line(facts.title)}."
    )
    full_reveal_layers: tuple[EvidenceLayer, ...] = (
        ("editorial_interpretations", "museum_facts")
        if reveal_interp is not None
        else ("museum_facts", "visible_details")
    )

    beats = (
        ReelBeatPlan(
            beat_number=1,
            role="detail_hook",
            duration_seconds=4.5,
            camera_note=f"Hold tight close-up on detail '{chosen.id}'{location_phrase} inside safe zone.",
            on_screen_text=hook_text,
            evidence_layers=("visible_details",),
            focus=chosen.focus,
        ),
        ReelBeatPlan(
            beat_number=2,
            role="visual_evidence",
            duration_seconds=5.5,
            camera_note=f"Slow drift across detail '{chosen.id}' to keep brushwork legible.",
            on_screen_text=chosen.observation,
            evidence_layers=("visible_details",),
            focus=chosen.focus,
        ),
        ReelBeatPlan(
            beat_number=3,
            role="museum_context",
            duration_seconds=6.0,
            camera_note="Gradual pull-out from the detail toward surrounding painted passages.",
            on_screen_text=context_text,
            evidence_layers=("museum_facts",),
            focus=chosen.focus,
        ),
        ReelBeatPlan(
            beat_number=4,
            role="full_reveal",
            duration_seconds=5.0,
            camera_note="Settle on the full artwork framing with generous margin inside safe zone.",
            on_screen_text=full_reveal_text,
            evidence_layers=full_reveal_layers,
        ),
        ReelBeatPlan(
            beat_number=5,
            role="provenance_card",
            duration_seconds=3.5,
            camera_note="Static museum plaque card with full credit and usage status.",
            on_screen_text=_format_provenance_body(packet),
            evidence_layers=("museum_facts", "sources"),
        ),
    )

    return ReelProposal(
        packet_artwork_id=facts.canonical_id,
        focus_detail_id=chosen.id,
        title=proposal_title,
        story_arc=story_arc,
        estimated_duration_seconds=round(sum(beat.duration_seconds for beat in beats), 2),
        beats=beats,
        provenance_summary=packet.sources,
    )


def build_format_proposals(
    packet: EditorialResearchPacket,
    *,
    companion_packet: EditorialResearchPacket | None = None,
    comparison_aspect: str | None = None,
    carousel_title: str | None = None,
    reel_detail_id: str | None = None,
    reel_title: str | None = None,
) -> DualFormatProposals:
    """Produce both Carousel and Reel working proposals from one verified research packet."""
    return DualFormatProposals(
        packet=packet,
        carousel=build_carousel_proposal(
            packet,
            companion_packet=companion_packet,
            comparison_aspect=comparison_aspect,
            title=carousel_title,
        ),
        reel=build_reel_proposal(
            packet,
            detail_id=reel_detail_id,
            title=reel_title,
        ),
    )


def load_pool_artwork_record(
    pool_index_path: Path = DEFAULT_POOL_INDEX_PATH,
    canonical_id: str = DEFAULT_VERIFIED_EXAMPLE_ID,
) -> dict[str, Any]:
    """Read a single verified artwork record from the local museum pool index (read-only)."""
    payload = json.loads(Path(pool_index_path).read_text(encoding="utf-8"))
    artworks = payload.get("artworks", [])
    target_id = normalize_artwork_id(canonical_id)
    for item in artworks:
        item_id = normalize_artwork_id(str(item.get("canonical_id") or item.get("source_key") or ""))
        if item_id == target_id:
            return dict(item)
    raise KeyError(f"Artwork '{canonical_id}' not found in {pool_index_path}")


def build_verified_artfolio_example(
    pool_index_path: Path = DEFAULT_POOL_INDEX_PATH,
) -> DualFormatProposals:
    """Build a real verified Artfolio example using Rijksmuseum SK-A-2704 from the local pool."""
    record = load_pool_artwork_record(pool_index_path, DEFAULT_VERIFIED_EXAMPLE_ID)
    packet = build_editorial_research_packet(
        record,
        visible_details=(
            VisibleDetail(
                id="green_underpaint_right",
                heading="Green brushstrokes beneath the brown foreground",
                observation=(
                    "Muted green brushstrokes show through the warm brown paint along the lower "
                    "right foreground beside the dark wooden boat."
                ),
                focus=(0.52, 0.72, 0.98, 0.98),
                location_hint="the lower right foreground",
            ),
            VisibleDetail(
                id="drawbridge_arch_beams",
                heading="Pale drawbridge arch against muted sky",
                observation=(
                    "A pale stone drawbridge arch and two long wooden balance beams cut across "
                    "the upper canvas, framing darker masts and canal facades behind."
                ),
                focus=(0.14, 0.16, 0.72, 0.56),
                location_hint="the upper center",
            ),
            VisibleDetail(
                id="foreground_figures_railing",
                heading="Two figures divided by the canal railing",
                observation=(
                    "A dark coated figure leans against the pale railing on the left while a "
                    "figure in a white cap bends over the boat below."
                ),
                focus=(0.24, 0.75, 0.80, 0.98),
                location_hint="the lower foreground",
            ),
        ),
        editorial_interpretations=(
            EditorialInterpretation(
                id="reused_canvas_tension",
                claim=(
                    "Seeing the green bank emerge through the brown canal quay turns a quiet "
                    "Amsterdam street scene into physical evidence of an earlier painting underneath."
                ),
                grounded_in=("green_underpaint_right", "curatorial_note"),
            ),
            EditorialInterpretation(
                id="architectural_contrast",
                claim=(
                    "The pale geometry of the raised drawbridge holds the upper frame still while "
                    "the lower canal edge stays dense with dark brushwork and daily labor."
                ),
                grounded_in=("drawbridge_arch_beams", "foreground_figures_railing"),
            ),
        ),
    )
    return build_format_proposals(
        packet,
        carousel_title="A reused canvas hiding an older bank",
        reel_detail_id="green_underpaint_right",
        reel_title="Why green paint shows through this brown quay",
    )


def _record_canonical_id(item: Mapping[str, Any]) -> str | None:
    raw = _clean_optional_text(item.get("canonical_id") or item.get("source_key"))
    if raw is None:
        source = _clean_optional_text(item.get("source"))
        source_id = _clean_optional_text(item.get("source_id"))
        if source and source_id:
            raw = f"{source}_{source_id}"
    return normalize_artwork_id(raw) if raw else None


def _select_artwork_from_list(
    artworks: Sequence[Mapping[str, Any]],
    *,
    artwork_id: str | None,
    source_path: Path,
) -> dict[str, Any]:
    if not artworks:
        raise ValueError(f"No artwork records found in {source_path}")
    if artwork_id is None:
        if len(artworks) == 1:
            return dict(artworks[0])
        sample_ids = [cid for item in artworks[:5] if (cid := _record_canonical_id(item))]
        hint = f" (e.g., {', '.join(sample_ids)})" if sample_ids else ""
        raise ValueError(
            f"Multiple artworks found in {source_path}; pass --artwork-id{hint} or --example"
        )
    target_id = normalize_artwork_id(artwork_id)
    for item in artworks:
        if _record_canonical_id(item) == target_id:
            return dict(item)
    raise KeyError(f"Artwork '{artwork_id}' not found in {source_path}")


def _load_local_selection(
    input_path: Path,
    *,
    artwork_id: str | None = None,
    companion_id: str | None = None,
) -> dict[str, Any]:
    """Load a primary artwork (and optional companion/editorial notes) from a local JSON file."""
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        artworks = [item for item in payload if isinstance(item, Mapping)]
        primary = _select_artwork_from_list(artworks, artwork_id=artwork_id, source_path=input_path)
        companion = (
            _select_artwork_from_list(artworks, artwork_id=companion_id, source_path=input_path)
            if companion_id is not None
            else None
        )
        return {
            "primary": primary,
            "companion": companion,
            "visible_details": primary.get("visible_details") or (),
            "editorial_interpretations": primary.get("editorial_interpretations") or (),
            "companion_visible_details": (companion.get("visible_details") if companion else None) or (),
            "companion_editorial_interpretations": (
                companion.get("editorial_interpretations") if companion else None
            )
            or (),
            "comparison_aspect": None,
            "carousel_title": None,
            "reel_detail_id": None,
            "reel_title": None,
        }

    if not isinstance(payload, Mapping):
        raise TypeError(f"Unsupported JSON structure in {input_path}: expected object or array")

    artworks_list = payload.get("artworks")
    artworks = (
        [item for item in artworks_list if isinstance(item, Mapping)]
        if isinstance(artworks_list, list)
        else []
    )
    effective_artwork_id = artwork_id or _clean_optional_text(payload.get("artwork_id"))
    effective_companion_id = companion_id or _clean_optional_text(payload.get("companion_artwork_id"))

    if isinstance(payload.get("artwork"), Mapping):
        primary = dict(payload["artwork"])
        if effective_artwork_id is not None:
            primary_id = _record_canonical_id(primary)
            if primary_id != normalize_artwork_id(effective_artwork_id):
                if artworks:
                    primary = _select_artwork_from_list(
                        artworks, artwork_id=effective_artwork_id, source_path=input_path
                    )
                else:
                    raise KeyError(f"Artwork '{effective_artwork_id}' not found in {input_path}")
    elif artworks:
        primary = _select_artwork_from_list(
            artworks, artwork_id=effective_artwork_id, source_path=input_path
        )
    else:
        primary = dict(payload)
        if effective_artwork_id is not None:
            primary_id = _record_canonical_id(primary)
            if primary_id != normalize_artwork_id(effective_artwork_id):
                raise KeyError(f"Artwork '{effective_artwork_id}' not found in {input_path}")

    companion: dict[str, Any] | None = None
    if effective_companion_id is not None:
        if isinstance(payload.get("companion_artwork"), Mapping) and (
            _record_canonical_id(payload["companion_artwork"])
            == normalize_artwork_id(effective_companion_id)
        ):
            companion = dict(payload["companion_artwork"])
        elif artworks:
            companion = _select_artwork_from_list(
                artworks, artwork_id=effective_companion_id, source_path=input_path
            )
        else:
            raise KeyError(f"Companion artwork '{effective_companion_id}' not found in {input_path}")
    elif isinstance(payload.get("companion_artwork"), Mapping):
        companion = dict(payload["companion_artwork"])

    return {
        "primary": primary,
        "companion": companion,
        "visible_details": payload.get("visible_details") or primary.get("visible_details") or (),
        "editorial_interpretations": (
            payload.get("editorial_interpretations") or primary.get("editorial_interpretations") or ()
        ),
        "companion_visible_details": (
            payload.get("companion_visible_details")
            or (companion.get("visible_details") if companion else None)
            or ()
        ),
        "companion_editorial_interpretations": (
            payload.get("companion_editorial_interpretations")
            or (companion.get("editorial_interpretations") if companion else None)
            or ()
        ),
        "comparison_aspect": _clean_optional_text(payload.get("comparison_aspect")),
        "carousel_title": _clean_optional_text(payload.get("carousel_title")),
        "reel_detail_id": _clean_optional_text(payload.get("reel_detail_id")),
        "reel_title": _clean_optional_text(payload.get("reel_title")),
    }


def build_cli_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for generating shared Carousel/Reel research packets."""
    parser = argparse.ArgumentParser(
        prog="python3 -m src.editorial_research_packet",
        description=(
            "Build a shared, source-bound Artfolio research packet (and optional Carousel/Reel "
            "working proposals) from a local artwork selection JSON without mutating source files."
        ),
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_POOL_INDEX_PATH,
        help="Path to a local artwork selection or pool JSON file (default: data/pool/pool_index.json).",
    )
    parser.add_argument(
        "--artwork-id",
        default=None,
        help="Canonical artwork ID (or source_key) to select from a multi-artwork JSON file.",
    )
    parser.add_argument(
        "--companion-id",
        default=None,
        help="Optional companion artwork ID for visual-comparison Carousel proposals.",
    )
    parser.add_argument(
        "--comparison-aspect",
        default=None,
        help="Optional comparison aspect when --companion-id is used with --with-proposals.",
    )
    parser.add_argument(
        "--carousel-title",
        default=None,
        help="Optional Carousel working title when --with-proposals is enabled.",
    )
    parser.add_argument(
        "--reel-detail-id",
        default=None,
        help="Optional visible_details ID to anchor the Reel proposal when --with-proposals is enabled.",
    )
    parser.add_argument(
        "--reel-title",
        default=None,
        help="Optional Reel working title when --with-proposals is enabled.",
    )
    parser.add_argument(
        "--with-proposals",
        action="store_true",
        help="Also derive Carousel and Reel working proposals alongside the shared packet.",
    )
    parser.add_argument(
        "--example",
        action="store_true",
        help=(
            f"Run the verified local Artfolio example ({DEFAULT_VERIFIED_EXAMPLE_ID}) and emit "
            "the shared packet plus both Carousel and Reel working proposals."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output JSON path. Prints formatted JSON to stdout when omitted.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for building shared Carousel and Reel research packets."""
    parser = build_cli_parser()
    args = parser.parse_args(argv)
    input_path = Path(args.input)

    try:
        if not input_path.exists():
            raise FileNotFoundError(f"Input file not found: {input_path}")

        if args.example:
            result: EditorialResearchPacket | DualFormatProposals = build_verified_artfolio_example(
                input_path
            )
        else:
            selection = _load_local_selection(
                input_path,
                artwork_id=args.artwork_id,
                companion_id=args.companion_id,
            )
            packet = build_editorial_research_packet(
                selection["primary"],
                visible_details=selection["visible_details"],
                editorial_interpretations=selection["editorial_interpretations"],
            )
            if args.with_proposals:
                companion_packet = None
                if selection["companion"] is not None:
                    companion_packet = build_editorial_research_packet(
                        selection["companion"],
                        visible_details=selection["companion_visible_details"],
                        editorial_interpretations=selection["companion_editorial_interpretations"],
                    )
                result = build_format_proposals(
                    packet,
                    companion_packet=companion_packet,
                    comparison_aspect=args.comparison_aspect or selection["comparison_aspect"],
                    carousel_title=args.carousel_title or selection["carousel_title"],
                    reel_detail_id=args.reel_detail_id or selection["reel_detail_id"],
                    reel_title=args.reel_title or selection["reel_title"],
                )
            else:
                result = packet
    except (FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    serialized = json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False)
    if args.output is not None:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(f"{serialized}\n", encoding="utf-8")
    else:
        print(serialized)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
