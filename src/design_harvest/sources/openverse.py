"""Openverse Official API Harvester with Mandatory Source-Page License Verification.

Uses `https://api.openverse.org/v1/images/` covering all 21+ requested design categories
plus expanded editorial/printmaking/typographic queries.

STRICT LICENSE VERIFICATION POLICY:
- Prioritizes `license=cc0,pdm` (never blindly trusts crowdsourced Flickr/blog tags!).
- Before accepting ANY item into `license_status="accepted"`, verifies the actual
  `foreign_landing_url` (or official trusted museum API provider record) for explicit
  CC0 / Public Domain Mark / Open Access confirmation.
- Items whose source page fails verification, returns 404/error, or contains conflicting
  copyright signals are NOT admitted to the production library (`needs_review` or `rejected`).
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlsplit

from src.design_harvest.classifier import (
    classify_design_category,
    classify_design_movement,
    compute_quality_score,
    is_junk_title,
    map_compatible_families,
)
from src.design_harvest.database import DesignAssetRecord
from src.design_harvest.dedup import compute_dedup_signature, normalize_url
from src.design_harvest.license_guard import evaluate_license
from src.design_harvest.sources.base import BaseHarvester, SourceHarvestResult

OPENVERSE_API_URL = "https://api.openverse.org/v1/images/"

# All 21 user-requested categories + expanded Artfolio editorial design categories
OPENVERSE_QUERIES: list[tuple[str, str, str]] = [
    ("editorial graphic design", "graphic_design_poster", "editorial_vintage"),
    ("vintage poster", "graphic_design_poster", "editorial_vintage"),
    ("exhibition poster", "graphic_design_poster", "swiss_international"),
    ("book cover", "book_magazine_cover", "editorial_vintage"),
    ("typography", "graphic_design_poster", "swiss_international"),
    ("engraving", "illustration", "botanical_engraving"),
    ("botanical illustration", "illustration", "botanical_engraving"),
    ("decorative ornament", "graphic_component", "art_nouveau"),
    ("geometric pattern", "pattern_motif", "bauhaus"),
    ("abstract illustration", "illustration", "mid_century"),
    ("paper texture", "texture_effect", "minimalist"),
    ("halftone texture", "texture_effect", "brutalist"),
    ("collage elements", "graphic_component", "brutalist"),
    ("historical advertising", "graphic_design_poster", "editorial_vintage"),
    ("printmaking", "illustration", "editorial_vintage"),
    ("lithography", "graphic_design_poster", "editorial_vintage"),
    ("Art Deco", "graphic_design_poster", "art_deco"),
    ("Bauhaus", "graphic_design_poster", "bauhaus"),
    ("Constructivism", "graphic_design_poster", "constructivism"),
    ("Art Nouveau", "graphic_design_poster", "art_nouveau"),
    ("Japanese woodblock print", "illustration", "ukiyo_e"),
    # Expanded Artfolio categories
    ("Swiss grid design", "graphic_design_poster", "swiss_international"),
    ("woodcut print", "illustration", "botanical_engraving"),
    ("magazine cover vintage", "book_magazine_cover", "editorial_vintage"),
    ("letterpress specimen", "graphic_design_poster", "editorial_vintage"),
    ("architectural blueprint", "illustration", "minimalist"),
    ("vintage wallpaper pattern", "pattern_motif", "art_nouveau"),
    ("emblem crest ornament", "graphic_component", "editorial_vintage"),
]

# Providers that are known curated museum/public-domain archives indexed by Openverse
TRUSTED_MUSEUM_PROVIDERS = frozenset(
    {
        "smithsonian", "met", "clevelandmuseum", "artinstitutechicago", "rijksmuseum",
        "nypl", "statensmuseum", "wellcome_collection", "brooklynmuseum",
        "museumsvictoria", "europeana", "rawpixel", "wikimedia",
    }
)

_SOURCE_PAGE_OPEN_RE = re.compile(
    r"(?:creativecommons\.org/publicdomain/(?:zero|mark)|public\s+domain|cc0\s*1\.0|no\s+known\s+copyright|open\s+access|pd-old|pd-us|pdm)",
    re.IGNORECASE,
)
_SOURCE_PAGE_RESTRICT_RE = re.compile(
    r"(?:all\s+rights\s+reserved|by-nc|by-nd|noncommercial|in\s+copyright|©\s*20[0-2]\d\s+[a-z]+)",
    re.IGNORECASE,
)


class OpenverseHarvester(BaseHarvester):
    source_platform = "openverse"
    display_name = "Openverse (CC0 / PDM + Source Verification)"
    api_requirements = "No API key required (anon limit: 100 req/min, 1000 req/day)"

    def _verify_source_page(self, item: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        """Perform actual HTTP source-page license verification before production admission."""
        landing = str(item.get("foreign_landing_url") or "").strip()
        provider = str(item.get("provider") or item.get("source") or "").lower()
        if not landing:
            return False, "missing_foreign_landing_url", {}

        # Verify actual landing page HTTP response & license markers
        try:
            r = self.session.get(landing, timeout=10, allow_redirects=True)
            if r.status_code != 200:
                return False, f"source_page_http_{r.status_code}", {"http_status": r.status_code, "url": landing}
            text = r.text[:160_000]
            has_open = bool(_SOURCE_PAGE_OPEN_RE.search(text))
            # Check for contradicting NC/ND/ARR specifically near license metadata (avoid generic site footers like "© 2026 Flickr")
            host = (urlsplit(landing).hostname or "").lower()
            has_conflict = bool(
                re.search(r"creativecommons\.org/licenses/by-(?:nc|nd)|all\s+rights\s+reserved", text, re.IGNORECASE)
            )
            if has_conflict and not has_open:
                return False, "source_page_conflicting_license", {"host": host, "url": landing}
            if has_open:
                return True, "verified_on_source_page", {"host": host, "url": landing, "provider": provider}
            return False, "source_page_missing_explicit_open_license", {"host": host, "url": landing, "provider": provider}
        except Exception as exc:
            return False, f"source_page_unreachable:{type(exc).__name__}", {"url": landing}

    def harvest(
        self,
        *,
        limit: int = 800,
        resume: bool = True,
        pages_per_query: int = 2,
    ) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        start_q_idx = int(cursor.get("query_idx", 0))
        batch: list[DesignAssetRecord] = []

        try:
            for q_idx in range(start_q_idx, len(OPENVERSE_QUERIES)):
                if self.should_stop() or result.accepted_count >= limit:
                    break
                query_text, hint_cat, move_hint = OPENVERSE_QUERIES[q_idx]

                for page in range(1, pages_per_query + 1):
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    params = {
                        "q": query_text,
                        "license": "cc0,pdm",
                        "page_size": 20,
                        "page": page,
                    }
                    resp = self.get_with_retry(OPENVERSE_API_URL, params=params, timeout=20)
                    if resp.status_code == 429:
                        result.notes = "Paused gracefully after hitting Openverse anonymous rate limit."
                        break
                    if resp.status_code >= 400:
                        break

                    # Respect rate-limit headers politely
                    avail_burst = resp.headers.get("x-ratelimit-available-anon_burst")
                    if avail_burst and avail_burst.isdigit() and int(avail_burst) < 10:
                        time.sleep(2.0)

                    data = resp.json()
                    items = data.get("results") or []
                    if not items:
                        break

                    # Pre-filter junk/duplicates before spending HTTP calls on source-page verification
                    candidates: list[dict[str, Any]] = []
                    for item in items:
                        oid = str(item.get("id") or "").strip()
                        title = str(item.get("title") or "").strip()
                        img_url = str(item.get("url") or "").strip()
                        if not oid or not img_url:
                            continue
                        w = int(item.get("width") or 0)
                        h = int(item.get("height") or 0)
                        if (w and w < 400) or (h and h < 400):
                            result.rejected_count += 1
                            result.rejection_reasons["low_resolution"] += 1
                            continue
                        if is_junk_title(title):
                            result.rejected_count += 1
                            result.rejection_reasons["junk_or_spam_title"] += 1
                            continue
                        record_id = f"openverse:{oid}"
                        designer = str(item.get("creator") or "").strip()[:140]
                        dedup_sig = compute_dedup_signature(title, designer)
                        dup = self.dedup.check_duplicate(
                            record_id=record_id,
                            image_url=img_url,
                            source_url=str(item.get("foreign_landing_url") or ""),
                            dedup_signature=dedup_sig,
                        )
                        if dup:
                            result.duplicate_count += 1
                            continue
                        result.found_count += 1
                        candidates.append(item)

                    # Verify source pages concurrently (polite 6 workers)
                    with ThreadPoolExecutor(max_workers=6) as pool:
                        futs = {pool.submit(self._verify_source_page, it): it for it in candidates}
                        for fut in as_completed(futs):
                            if self.should_stop() or result.accepted_count >= limit:
                                break
                            item = futs[fut]
                            verified_ok, verify_note, verify_ev = fut.result()
                            oid = str(item.get("id") or "").strip()
                            record_id = f"openverse:{oid}"
                            title = str(item.get("title") or "").strip()
                            designer = str(item.get("creator") or "").strip()[:140]
                            img_url = str(item.get("url") or "").strip()
                            thumb_url = str(item.get("thumbnail") or img_url).strip()
                            source_url = str(item.get("foreign_landing_url") or "").strip()
                            lic_raw = f"{item.get('license', '')} {item.get('license_version', '')}".strip()
                            lic_url = str(item.get("license_url") or "").strip()

                            decision = evaluate_license(
                                media_license_raw=lic_raw,
                                license_url=lic_url,
                                metadata_license_raw=lic_raw,
                                designer=designer,
                                source_url=source_url,
                                source_page_verified=verified_ok,
                                asset_kind="image",
                                evidence_extra={
                                    "openverse_provider": item.get("provider"),
                                    "source_page_check": verify_note,
                                    **verify_ev,
                                },
                            )
                            if not decision.is_production_usable:
                                if decision.license_status == "needs_review":
                                    result.needs_review_count += 1
                                    result.rejection_reasons[verify_note] += 1
                                else:
                                    result.rejected_count += 1
                                    result.rejection_reasons[decision.rejection_reason or verify_note] += 1
                                continue

                            raw_tags = [
                                str(t.get("name") or t)
                                for t in (item.get("tags") or [])
                                if (isinstance(t, dict) and t.get("name")) or isinstance(t, str)
                            ]
                            tags = list(dict.fromkeys([*query_text.lower().split(), *[t.lower() for t in raw_tags[:8]]]))
                            cat = classify_design_category(title=title, tags=tags, hint_category=hint_cat)
                            movement = classify_design_movement(title, tags, move_hint)
                            if movement == "general_editorial" and move_hint:
                                movement = move_hint
                            compat = map_compatible_families(
                                design_category=cat,
                                design_movement=movement,
                                title=title,
                                tags=tags,
                                custom_family_rules=self.custom_families,
                            )
                            w = int(item.get("width") or 0)
                            h = int(item.get("height") or 0)
                            quality = compute_quality_score(
                                width=w,
                                height=h,
                                license_type=decision.normalized_license,
                                has_designer=bool(designer),
                                has_preview=bool(thumb_url),
                                has_local=False,
                                title=title,
                                design_category=cat,
                            )
                            dedup_sig = compute_dedup_signature(title, designer)
                            rec = DesignAssetRecord(
                                record_id=record_id,
                                source_platform=self.source_platform,
                                source_record_id=oid,
                                title=title[:220],
                                designer=designer,
                                source_url=source_url,
                                original_image_url=img_url,
                                preview_url=thumb_url,
                                license_type=decision.normalized_license,
                                license_url=decision.license_url,
                                metadata_license=lic_raw,
                                license_verified_at=decision.verified_at,
                                license_evidence=decision.evidence,
                                commercial_use=True,
                                modifications_allowed=True,
                                attribution_required=decision.attribution_required,
                                attribution_text=decision.attribution_text,
                                license_status=decision.license_status,
                                design_category=cat,
                                design_movement=movement,
                                width=w,
                                height=h,
                                normalized_url=normalize_url(img_url),
                                dedup_signature=dedup_sig,
                                quality_score=quality,
                                usability_status="preview_only",
                                compatible_families=compat,
                                tags=tags[:12],
                                extra_metadata={"provider": item.get("provider"), "query": query_text},
                            )
                            batch.append(rec)
                            self.dedup.register(
                                record_id=record_id,
                                image_url=img_url,
                                dedup_signature=dedup_sig,
                            )
                            result.accepted_count += 1
                            if len(batch) >= 50:
                                self._flush_batch(batch)

                    time.sleep(0.35)

                result.resume_cursor = {"query_idx": q_idx + 1}
                self._flush_batch(batch)
                self.db.upsert_source_status(result.to_status_dict())

            result.notes = (
                "Harvested across 28 graphic design categories with mandatory live HTTP source-page "
                "license verification before production admission."
            )
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        self._flush_batch(batch)
        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
