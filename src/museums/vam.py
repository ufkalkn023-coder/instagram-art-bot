"""Keyless Victoria and Albert Museum (V&A, London) adapter.

Uses the official V&A Objects Search v2 API with Paintings category filter
(`id_category=THES48917`), pre-1926 creation cutoff (`year_made_to=1925`) for
public-domain safety, and official V&A IIIF image delivery.
"""

from __future__ import annotations

import logging
import random
import re
from typing import Any

import requests

from src.models import NormalizedArtwork
from src.region import infer_region, metadata_text
from src.source_health import classify_exception, classify_http_failure

from .base import AdapterHTTPError, MuseumAdapter

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.vam.ac.uk/v2/objects/search"
PAINTINGS_CATEGORY_ID = "THES48917"
PUBLIC_DOMAIN_YEAR_CUTOFF = 1925
IIIF_MAX_EDGE = 1600
REQUEST_TIMEOUT_SECONDS = 20
USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"


# V&A Explore the Collections images are licensed for non-commercial use only
# (https://www.vam.ac.uk/info/va-websites-terms-conditions). Artfolio uses only
# commercially safe sources (CC0 / PDM), so this adapter is disabled by default.
# Set to True only if V&A adopts an open licence such as CC0.
VAM_ENABLED = False
VAM_DISABLED_REASON = "non_commercial_license"


class VAMAdapter(MuseumAdapter):
    """Victoria and Albert Museum (London) adapter. Disabled: non-commercial image licence."""

    @property
    def source_id(self) -> str:
        return "vam"

    def unavailable_reason(self) -> str | None:
        return None if VAM_ENABLED else VAM_DISABLED_REASON

    def fetch_candidates(
        self,
        limit: int = 20,
        query: str | None = None,
        rng: random.Random | None = None,
        *,
        verification_id: str | None = None,
    ) -> list[NormalizedArtwork]:
        if not VAM_ENABLED:
            return []
        self._clear_source_failure()
        candidates: list[NormalizedArtwork] = []
        page_size = max(1, min(int(limit or 20), 100))
        random_source = rng or random

        params: dict[str, Any] = {
            "images_exist": 1,
            "id_category": PAINTINGS_CATEGORY_ID,
            "year_made_to": PUBLIC_DOMAIN_YEAR_CUTOFF,
            "page_size": page_size,
        }
        if verification_id:
            params["q"] = str(verification_id).strip()
            params["page"] = 1
        else:
            if query and query.strip():
                params["q"] = query.strip()
                params["page"] = 1
            else:
                params["page"] = random_source.randint(1, 25)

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
                logger.warning("[V&A] API returned HTTP %s", resp.status_code)
                return candidates

            records = resp.json().get("records") or []
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                sys_num = str(rec.get("systemNumber") or "").strip()
                images = rec.get("_images") or {}
                iiif_base = str(images.get("_iiif_image_base_url") or "").strip().rstrip("/")
                if not sys_num or not iiif_base.startswith("http"):
                    continue

                title = str(rec.get("_primaryTitle") or rec.get("objectType") or "Untitled").strip()
                maker = rec.get("_primaryMaker") or {}
                artist = (
                    str(maker.get("name") or "").strip()
                    if isinstance(maker, dict)
                    else ""
                ) or "Unknown Artist"
                creation_date = str(rec.get("_primaryDate") or "Unknown Date").strip() or "Unknown Date"
                years = [int(y) for y in re.findall(r"\b(1[0-9]{3}|20[0-2][0-9])\b", creation_date)]
                if years and max(years) > PUBLIC_DOMAIN_YEAR_CUTOFF:
                    continue
                place = metadata_text(rec.get("_primaryPlace"))
                medium = str(rec.get("objectType") or "Painting").strip()

                candidates.append(
                    NormalizedArtwork(
                        source=self.source_id,
                        source_id=sys_num,
                        title=title,
                        artist_name=artist,
                        creation_date=creation_date,
                        medium=medium,
                        geographic_origin=place,
                        region=infer_region(geography=place),
                        museum_name="Victoria and Albert Museum",
                        image_url=f"{iiif_base}/full/!{IIIF_MAX_EDGE},{IIIF_MAX_EDGE}/0/default.jpg",
                        artwork_url=f"https://collections.vam.ac.uk/item/{sys_num}",
                        license="OPEN_ACCESS",
                        is_public_domain=True,
                        rights_status="CONFIRMED_PUBLIC_DOMAIN",
                        rights_text="Pre-1926 V&A Open Access Painting",
                    )
                )
        except AdapterHTTPError:
            raise
        except Exception as exc:
            self._record_source_failure(classify_exception(exc))
            logger.error("[V&A] Error fetching candidates: %s", exc)

        return candidates
