"""Shared test fixture helpers preserved after removing out-of-scope test modules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw

from src.editorial_v2 import SourceArtwork
from src.models import NormalizedArtwork

NOW = datetime(2026, 10, 7, 19, tzinfo=timezone.utc)


def make_sources(directory, count=3):
    sources = []
    for index in range(count):
        path = directory / f"art-{index}.jpg"
        image = Image.new("RGB", (1600, 1800), "ivory")
        draw = ImageDraw.Draw(image)
        for n in range(15):
            draw.rectangle((n * 80, n * 90, n * 80 + 400, n * 90 + 400), fill=(n * 15, 80, 160))
        image.save(path)
        art = NormalizedArtwork(
            source="cleveland",
            source_id=str(index),
            title=f"Painting {index}",
            artist_name="Known Artist",
            museum_name="Cleveland",
            creation_date="1873",
            is_public_domain=True,
            license="CC0",
            rights_status="CONFIRMED_OPEN_ACCESS",
        )
        sources.append(SourceArtwork(artwork=art, image_path=str(path)))
    return sources


def publication(index=0, format_name="single", age=80):
    return {
        "id": f"p-{index}",
        "media_id": f"m-{index}",
        "type": format_name,
        "artwork_ids": [f"aic_{index}"] if format_name == "single" else [f"aic_{index}", f"met_{index}"],
        "posted_at": (NOW - timedelta(hours=age)).isoformat(),
    }


def snapshot(pub, target=72, metrics=None, status=None, failure=None, capture_age=None):
    captured_at = datetime.fromisoformat(pub["posted_at"]) + timedelta(hours=capture_age or target)
    return {
        "publication_id": pub["id"],
        "media_id": pub["media_id"],
        "target_age_hours": target,
        "captured_at": captured_at.isoformat(),
        "metrics": {"reach": 100, "saved": 0} if metrics is None else metrics,
        **({"completion_status": status} if status else {}),
        **({"failure_category": failure} if failure else {}),
    }


def _candidate(
    identifier: str = "candidate",
    *,
    artist: str = "Claude Monet",
    classification: str | None = "Landscape",
    width: int | None = 1600,
    height: int | None = 1000,
) -> NormalizedArtwork:
    return NormalizedArtwork(
        source="aic",
        source_id=identifier,
        title="A title that must not be semantic evidence",
        artist_name=artist,
        creation_date="1900",
        medium="Oil on canvas",
        classification=classification,
        museum_name="Museum",
        image_url=f"https://images.example/{identifier}.jpg",
        image_width=width,
        image_height=height,
        is_public_domain=True,
        rights_status="CONFIRMED_PUBLIC_DOMAIN",
    )


# Studio stub drafts stand for model-written copy; the publish gate (2026-12-07) keeps
# template-only copy (awaiting_model) out of the queue, so stubs say which copy they carry.
MODEL_COPY_AUDIT = {"model": {"requested": True, "used": True, "provider": "existing_gemini"},
                    "research": {"sufficient": True}, "copy_origin": "existing_gemini"}


def confirm_manual_copy(service, package: dict) -> dict:
    """Simulate a reviewer rewriting the template caption (manual copy, re-validated on approve)."""
    return service.regenerate_package(
        package["id"],
        {"mode": "edit_copy", "revision": package.get("revision", 1), "caption": package["caption"]},
    )
