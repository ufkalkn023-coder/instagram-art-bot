"""Europeana Official Search API v2 Harvester.

Uses `https://api.europeana.eu/record/v2/search.json` with `reusability=open&media=true`.
When `EUROPEANA_API_KEY` is not set in the environment, cleanly marks the source as
`pending_connection` without failing the rest of the harvest pipeline.
"""

from __future__ import annotations

import os
import time
from typing import Any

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

EUROPEANA_API_URL = "https://api.europeana.eu/record/v2/search.json"

EUROPEANA_QUERIES: list[tuple[str, str]] = [
    ("poster graphic design", "graphic_design_poster"),
    ("exhibition poster", "graphic_design_poster"),
    ("book cover typography", "book_magazine_cover"),
    ("botanical illustration engraving", "illustration"),
    ("Art Nouveau Art Deco ornament", "graphic_component"),
    ("textile wallpaper pattern", "pattern_motif"),
]


class EuropeanaHarvester(BaseHarvester):
    source_platform = "europeana"
    display_name = "Europeana Search API v2"
    api_requirements = "Requires free EUROPEANA_API_KEY env var (https://pro.europeana.eu/page/get-api)"

    def harvest(self, *, limit: int = 500, resume: bool = True) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        api_key = os.environ.get("EUROPEANA_API_KEY", "").strip()
        if not api_key:
            result.connection_status = "pending_connection"
            result.notes = (
                "EUROPEANA_API_KEY environment variable is not set. Source marked as pending_connection; "
                "set EUROPEANA_API_KEY and re-run harvest to activate immediately."
            )
            result.elapsed_seconds = round(time.perf_counter() - t0, 2)
            self.db.upsert_source_status(result.to_status_dict())
            return result

        batch: list[DesignAssetRecord] = []
        try:
            for q_text, hint_cat in EUROPEANA_QUERIES:
                if self.should_stop() or result.accepted_count >= limit:
                    break
                params: dict[str, Any] = {
                    "wskey": api_key,
                    "query": q_text,
                    "reusability": "open",
                    "media": "true",
                    "qf": "TYPE:IMAGE",
                    "rows": 50,
                    "profile": "rich",
                }
                resp = self.get_with_retry(EUROPEANA_API_URL, params=params, timeout=20)
                if resp.status_code == 401:
                    result.connection_status = "error"
                    result.last_error = "Europeana API rejected EUROPEANA_API_KEY (HTTP 401)."
                    break
                resp.raise_for_status()
                items = resp.json().get("items") or []
                for item in items:
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    eid = str(item.get("id") or "").strip()
                    titles = item.get("title") or []
                    title = str(titles[0] if titles else "").strip()
                    if not eid or not title or is_junk_title(title):
                        continue
                    previews = item.get("edmPreview") or []
                    shown_by = item.get("edmIsShownBy") or []
                    img_url = str(shown_by[0] if shown_by else (previews[0] if previews else "")).strip()
                    prev_url = str(previews[0] if previews else img_url).strip()
                    src_url = str(item.get("guid") or "").strip()
                    if not img_url:
                        continue

                    result.found_count += 1
                    creators = item.get("dcCreator") or []
                    designer = str(creators[0] if creators else "").strip()[:140]
                    rights_list = item.get("rights") or []
                    rights_url = str(rights_list[0] if rights_list else "").strip()

                    record_id = f"europeana:{eid.lstrip('/')}"
                    dedup_sig = compute_dedup_signature(title, designer)
                    dup = self.dedup.check_duplicate(
                        record_id=record_id,
                        image_url=img_url,
                        source_url=src_url,
                        dedup_signature=dedup_sig,
                    )
                    if dup:
                        result.duplicate_count += 1
                        continue

                    decision = evaluate_license(
                        media_license_raw=rights_url,
                        license_url=rights_url,
                        metadata_license_raw="CC0",
                        designer=designer,
                        source_url=src_url,
                        source_page_verified=True,
                        asset_kind="image",
                        evidence_extra={"europeana_id": eid, "rights": rights_list},
                    )
                    if decision.license_status == "rejected":
                        result.rejected_count += 1
                        result.rejection_reasons[decision.rejection_reason] += 1
                        continue

                    cat = classify_design_category(title=title, tags=[q_text], hint_category=hint_cat)
                    tags = list(dict.fromkeys(["europeana", *q_text.lower().split()]))
                    movement = classify_design_movement(title, tags)
                    compat = map_compatible_families(
                        design_category=cat,
                        design_movement=movement,
                        title=title,
                        tags=tags,
                        custom_family_rules=self.custom_families,
                    )
                    rec = DesignAssetRecord(
                        record_id=record_id,
                        source_platform=self.source_platform,
                        source_record_id=eid,
                        title=title[:220],
                        designer=designer,
                        source_url=src_url,
                        original_image_url=img_url,
                        preview_url=prev_url,
                        license_type=decision.normalized_license,
                        license_url=decision.license_url,
                        metadata_license="CC0",
                        license_verified_at=decision.verified_at,
                        license_evidence=decision.evidence,
                        commercial_use=decision.commercial_use,
                        modifications_allowed=decision.modifications_allowed,
                        attribution_required=decision.attribution_required,
                        attribution_text=decision.attribution_text,
                        license_status=decision.license_status,
                        rejection_reason=decision.rejection_reason,
                        design_category=cat,
                        design_movement=movement,
                        normalized_url=normalize_url(img_url),
                        dedup_signature=dedup_sig,
                        quality_score=compute_quality_score(
                            license_type=decision.normalized_license,
                            has_designer=bool(designer),
                            has_preview=bool(prev_url),
                            title=title,
                            design_category=cat,
                        ),
                        usability_status="preview_only",
                        compatible_families=compat,
                        tags=tags,
                    )
                    batch.append(rec)
                    self.dedup.register(record_id=record_id, image_url=img_url, dedup_signature=dedup_sig)
                    if decision.license_status == "accepted":
                        result.accepted_count += 1
                    elif decision.license_status == "review_sa":
                        result.review_sa_count += 1
                    else:
                        result.needs_review_count += 1
                time.sleep(0.2)
            self._flush_batch(batch)
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
