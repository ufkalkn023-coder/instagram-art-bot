"""Keyless Wellcome Collection (London) adapter.

Uses the official Wellcome Catalogue v2 API (`workType=k` Pictures) with strict
PDM / CC0 license verification and official Wellcome IIIF high-resolution delivery.
"""

from __future__ import annotations

import logging
import random
from typing import Any

import requests

from src.models import NormalizedArtwork
from src.region import infer_region
from src.source_health import classify_exception, classify_http_failure

from .base import AdapterHTTPError, MuseumAdapter

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.wellcomecollection.org/catalogue/v2/works"
ALLOWED_LICENSES = frozenset({"pdm", "cc0", "cc-0"})
IIIF_MAX_EDGE = 1600
REQUEST_TIMEOUT_SECONDS = 20
USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"


def _wellcome_high_res_url(thumb_url: str) -> str | None:
    url = str(thumb_url or "").strip()
    if not url.startswith("http"):
        return None
    if "/thumbs/" in url and "/full/" in url:
        prefix = url.split("/full/", 1)[0].replace("/thumbs/", "/image/", 1)
        return f"{prefix}/full/!{IIIF_MAX_EDGE},{IIIF_MAX_EDGE}/0/default.jpg"
    return url


class WellcomeAdapter(MuseumAdapter):
    """Keyless public-domain adapter for Wellcome Collection (London)."""

    @property
    def source_id(self) -> str:
        return "wellcome"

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
        page_size = max(1, min(int(limit or 20), 100))
        random_source = rng or random

        params: dict[str, Any] = {
            "workType": "k",
            "availabilities": "online",
            "pageSize": page_size,
            "include": "contributors,subjects",
        }
        if verification_id:
            params["query"] = str(verification_id).strip()
            params["page"] = 1
        else:
            params["query"] = (query or "painting").strip() or "painting"
            params["page"] = 1 if query else random_source.randint(1, 15)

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
                logger.warning("[Wellcome] API returned HTTP %s", resp.status_code)
                return candidates

            results = resp.json().get("results") or []
            for item in results:
                if not isinstance(item, dict):
                    continue
                work_id = str(item.get("id") or "").strip()
                thumb = item.get("thumbnail") or {}
                lic_info = thumb.get("license") if isinstance(thumb, dict) else {}
                lic_id = str((lic_info or {}).get("id") or "").strip().lower()
                if not work_id or lic_id not in ALLOWED_LICENSES:
                    continue

                image_url = _wellcome_high_res_url(thumb.get("url", ""))
                if not image_url:
                    continue

                title = str(item.get("title") or "Untitled").strip()
                contributors = item.get("contributors") or []
                artist = "Unknown Artist"
                if isinstance(contributors, list) and contributors and isinstance(contributors[0], dict):
                    agent = contributors[0].get("agent") or {}
                    label = str(agent.get("label") or "").strip()
                    if label:
                        artist = label

                created = item.get("createdDate") or {}
                creation_date = (
                    str(created.get("label") or "").strip()
                    if isinstance(created, dict)
                    else ""
                ) or "Unknown Date"
                subjects = [
                    str(s.get("label") or "").strip()
                    for s in (item.get("subjects") or [])
                    if isinstance(s, dict) and str(s.get("label") or "").strip()
                ]

                candidates.append(
                    NormalizedArtwork(
                        source=self.source_id,
                        source_id=work_id,
                        title=title,
                        artist_name=artist,
                        creation_date=creation_date,
                        medium="Illustration / Print",
                        description=", ".join(subjects[:8]) or None,
                        region=infer_region(),
                        museum_name="Wellcome Collection",
                        image_url=image_url,
                        artwork_url=f"https://wellcomecollection.org/works/{work_id}",
                        license="PDM-1.0" if lic_id == "pdm" else "CC0-1.0",
                        is_public_domain=True,
                        rights_status="CONFIRMED_PUBLIC_DOMAIN",
                        rights_text=str((lic_info or {}).get("url") or lic_id),
                    )
                )
        except AdapterHTTPError:
            raise
        except Exception as exc:
            self._record_source_failure(classify_exception(exc))
            logger.error("[Wellcome] Error fetching candidates: %s", exc)

        return candidates
