"""Keyless Minneapolis Institute of Art (Mia) adapter.

Uses Mia's public Elasticsearch search endpoint (https://search.artsmia.org/)
with strict public-domain and image-validity checks.
"""

from __future__ import annotations

import logging
import random
from typing import Any
from urllib.parse import quote

import requests

from src.models import NormalizedArtwork, normalize_image_dimensions
from src.region import infer_region, metadata_text
from src.source_health import classify_exception, classify_http_failure

from .base import AdapterHTTPError, MuseumAdapter

logger = logging.getLogger(__name__)

SEARCH_BASE_URL = "https://search.artsmia.org"
REQUEST_TIMEOUT_SECONDS = 20
USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"


class MiaAdapter(MuseumAdapter):
    """Keyless public-domain adapter for Minneapolis Institute of Art."""

    @property
    def source_id(self) -> str:
        return "mia"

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
        size = max(1, min(int(limit or 20), 100))
        random_source = rng or random

        if verification_id:
            search_term = f"id:{str(verification_id).strip()}"
            from_offset = 0
        else:
            base_q = (query or "").strip()
            search_term = f"{base_q} classification:Paintings" if base_q else "classification:Paintings"
            from_offset = 0 if base_q else random_source.randint(0, 400)

        url = f"{SEARCH_BASE_URL}/{quote(search_term, safe='')}"
        params: dict[str, Any] = {"size": size, "from": from_offset}

        try:
            resp = requests.get(
                url,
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
                logger.warning("[Mia] API returned HTTP %s", resp.status_code)
                return candidates

            hits = ((resp.json().get("hits") or {}).get("hits")) or []
            for hit in hits:
                src = hit.get("_source") if isinstance(hit, dict) else None
                if not isinstance(src, dict):
                    continue
                if str(src.get("image") or "").lower() != "valid":
                    continue
                rights_type = str(src.get("rights_type") or "").strip()
                if rights_type.lower() not in {"public domain", "no copyright - united states"}:
                    continue
                if src.get("restricted") not in (None, 0, False, "0"):
                    continue

                obj_id = str(src.get("id") or "").strip()
                if not obj_id:
                    continue

                title = str(src.get("title") or "Untitled").strip()
                artist = str(src.get("artist") or "Unknown Artist").strip() or "Unknown Artist"
                creation_date = str(src.get("dated") or "Unknown Date").strip() or "Unknown Date"
                medium = str(src.get("medium") or src.get("classification") or "").strip()
                culture = metadata_text(src.get("culture"))
                country = metadata_text(src.get("country"))
                department = metadata_text(src.get("department"))
                style_or_period = metadata_text(src.get("style"))
                width, height = normalize_image_dimensions(
                    src.get("image_width"),
                    src.get("image_height"),
                )

                candidates.append(
                    NormalizedArtwork(
                        source=self.source_id,
                        source_id=obj_id,
                        title=title,
                        artist_name=artist,
                        creation_date=creation_date,
                        medium=medium,
                        culture=culture,
                        geographic_origin=country,
                        region=infer_region(
                            culture=culture,
                            geography=country,
                            department=department,
                            style_or_period=style_or_period,
                        ),
                        department=department,
                        style_or_period=style_or_period,
                        museum_name="Minneapolis Institute of Art",
                        image_url=f"https://1.api.artsmia.org/full/{obj_id}.jpg",
                        artwork_url=f"https://collections.artsmia.org/art/{obj_id}",
                        credit_line=src.get("creditline"),
                        description=src.get("description") or src.get("text"),
                        license="CC0-1.0",
                        is_public_domain=True,
                        rights_status="CONFIRMED_PUBLIC_DOMAIN",
                        rights_text=rights_type,
                        image_width=width,
                        image_height=height,
                    )
                )
        except AdapterHTTPError:
            raise
        except Exception as exc:
            self._record_source_failure(classify_exception(exc))
            logger.error("[Mia] Error fetching candidates: %s", exc)

        return candidates
