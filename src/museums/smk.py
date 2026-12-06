"""Keyless Statens Museum for Kunst (SMK - National Gallery of Denmark) adapter.

Uses the official SMK Open API (https://api.smk.dk/api/v1/art/search/) with
strict public-domain and painting filters, English metadata (`lang=en`), and
IIIF / high-resolution thumbnail URLs.
"""

from __future__ import annotations

import logging
import random
from typing import Any

import requests

from src.models import NormalizedArtwork, normalize_image_dimensions
from src.region import infer_region, metadata_text
from src.source_health import classify_exception, classify_http_failure

from .base import AdapterHTTPError, MuseumAdapter

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.smk.dk/api/v1/art/search/"
REQUEST_TIMEOUT_SECONDS = 20
IIIF_MAX_EDGE = 2048
USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"


def _pick_title(item: dict[str, Any]) -> str:
    titles = item.get("titles") or []
    if isinstance(titles, list):
        for entry in titles:
            if isinstance(entry, dict) and str(entry.get("language") or "").lower() in {"engelsk", "english", "en"}:
                text = str(entry.get("title") or "").strip()
                if text:
                    return text
        for entry in titles:
            if isinstance(entry, dict):
                text = str(entry.get("title") or "").strip()
                if text:
                    return text
    return "Untitled"


def _pick_artist_and_nationality(item: dict[str, Any]) -> tuple[str, str | None]:
    artist_name = "Unknown Artist"
    artists = item.get("artist") or []
    if isinstance(artists, list) and artists:
        first = str(artists[0] or "").strip()
        if first:
            artist_name = first

    nationality = None
    production = item.get("production") or []
    if isinstance(production, list) and production and isinstance(production[0], dict):
        prod0 = production[0]
        if artist_name == "Unknown Artist":
            creator = str(prod0.get("creator") or "").strip()
            if creator:
                artist_name = creator
        nationality = metadata_text(prod0.get("creator_nationality"))

    return artist_name, nationality


def _pick_creation_date(item: dict[str, Any]) -> str:
    dates = item.get("production_date") or []
    if isinstance(dates, list) and dates and isinstance(dates[0], dict):
        d0 = dates[0]
        period = str(d0.get("period") or "").strip()
        if period:
            return period
        start = str(d0.get("start") or "")[:4]
        end = str(d0.get("end") or "")[:4]
        if start and end and start != end:
            return f"{start}-{end}"
        if start:
            return start
    return "Unknown Date"


def _pick_image_url(item: dict[str, Any]) -> str | None:
    iiif_id = str(item.get("image_iiif_id") or "").strip().rstrip("/")
    if iiif_id.startswith("http"):
        return f"{iiif_id}/full/!{IIIF_MAX_EDGE},{IIIF_MAX_EDGE}/0/default.jpg"
    thumb = str(item.get("image_thumbnail") or "").strip()
    if thumb.startswith("http"):
        return thumb
    return None


class SMKAdapter(MuseumAdapter):
    """Keyless public-domain adapter for Statens Museum for Kunst (Copenhagen)."""

    @property
    def source_id(self) -> str:
        return "smk"

    def fetch_candidates(
        self,
        limit: int = 20,
        query: str | None = None,
        rng: random.Random | None = None,
        *,
        verification_id: str | None = None,
    ) -> list[NormalizedArtwork]:
        self._clear_source_failure()
        candidates: list[NormalizedArtwork] = []
        rows = max(1, min(int(limit or 20), 50))
        random_source = rng or random

        params: dict[str, Any] = {
            "lang": "en",
            "rows": rows,
            "filters": "[has_image:true],[public_domain:true],[object_names:Painting]",
        }
        if verification_id:
            params["keys"] = str(verification_id).strip()
            params["offset"] = 0
        else:
            params["keys"] = (query or "*").strip() or "*"
            if not query or query.strip() == "*":
                params["offset"] = random_source.randint(0, 300)
            else:
                params["offset"] = 0

        try:
            resp = requests.get(
                SEARCH_URL,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if resp.status_code != 200:
                category = classify_http_failure(resp.status_code)
                self._record_source_failure(category)
                if resp.status_code in {403, 429}:
                    raise AdapterHTTPError(
                        self.source_id,
                        resp.status_code,
                        operation="search",
                        category=category,
                    )
                logger.warning("[SMK] API returned HTTP %s", resp.status_code)
                return candidates

            payload = resp.json()
            items = payload.get("items") or []
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("public_domain") is not True:
                    continue

                image_url = _pick_image_url(item)
                if not image_url:
                    continue

                obj_num = str(item.get("object_number") or item.get("id") or "").strip()
                if not obj_num:
                    continue

                title = _pick_title(item)
                artist_name, artist_nationality = _pick_artist_and_nationality(item)
                creation_date = _pick_creation_date(item)
                medium = metadata_text(item.get("techniques")) or metadata_text(item.get("materials")) or ""
                department = metadata_text(item.get("responsible_department"))
                rights_url = str(item.get("rights") or "").strip() or "https://creativecommons.org/publicdomain/mark/1.0/"
                artwork_url = str(item.get("frontend_url") or "").strip() or f"https://open.smk.dk/artwork/image/{obj_num}"

                width, height = normalize_image_dimensions(
                    item.get("image_width"),
                    item.get("image_height"),
                )

                candidates.append(
                    NormalizedArtwork(
                        source=self.source_id,
                        source_id=obj_num,
                        title=title,
                        artist_name=artist_name,
                        creation_date=creation_date,
                        medium=medium,
                        artist_nationality=artist_nationality,
                        region=infer_region(
                            artist_nationality=artist_nationality,
                            department=department,
                        ),
                        department=department,
                        museum_name="Statens Museum for Kunst",
                        image_url=image_url,
                        artwork_url=artwork_url,
                        license="PDM-1.0",
                        is_public_domain=True,
                        rights_status="CONFIRMED_PUBLIC_DOMAIN",
                        rights_text=rights_url,
                        image_width=width,
                        image_height=height,
                    )
                )
        except AdapterHTTPError:
            raise
        except Exception as exc:
            self._record_source_failure(classify_exception(exc))
            logger.error("[SMK] Error fetching candidates: %s", exc)

        return candidates
