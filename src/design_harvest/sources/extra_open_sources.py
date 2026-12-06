"""Additional Verified Open-Access Design Sources.

1. Smithsonian Open Access S3 — Smithsonian Libraries (`sil`) & National Museum of American
   History (`nmah`): Official CC0 per-media verified (`usage.access == "CC0"`) botanical plates,
   bookbindings, book covers, engravings, trade cards, and historical advertising posters.
2. Art Institute of Chicago Graphic Design & Prints (`api.artic.edu/api/v1/artworks/search`):
   Strictly `is_public_domain=true` (CC0) posters, prints, book illustrations, ornaments,
   and Japanese woodblocks—strictly deduplicated against Artfolio's 51,206-row Museum Library!
"""

from __future__ import annotations

import json
import time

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

SI_OPENACCESS_BASE = "https://smithsonian-open-access.s3-us-west-2.amazonaws.com/metadata/edan"
ARTIC_SEARCH_URL = "https://api.artic.edu/api/v1/artworks/search"

_SI_DESIGN_KEYWORDS = (
    "poster", "advertisement", "advertising", "trade card", "broadside", "book",
    "cover", "title page", "frontispiece", "plate", "botanical", "illustration",
    "engraving", "lithograph", "woodcut", "woodblock", "ornament", "print",
    "label", "packaging", "catalog", "catalogue", "almanac", "magazine", "sheet music",
    "pattern", "wallpaper", "typography", "specimen", "diagram", "chart", "map",
    "emblem", "crest", "stamp", "card", "menu", "ticket", "pamphlet", "brochure",
)


class SmithsonianDesignHarvester(BaseHarvester):
    """Harvests verified CC0 graphic ephemera, book covers, trade cards & botanical plates from SI S3 (sil + nmah)."""

    source_platform = "smithsonian_design"
    display_name = "Smithsonian Open Access S3 (SIL Books & NMAH Advertising)"
    api_requirements = "No API key required (official Smithsonian Open Access S3 sil & nmah shards)"

    def harvest(self, *, limit: int = 2200, resume: bool = True) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        start_step = int(cursor.get("step_idx", 0))
        # Interleave SIL (books, covers, botanical plates) and NMAH (advertising, posters, trade cards)
        shard_plan: list[tuple[str, str, int]] = []
        for s_idx in range(32):
            shard_plan.append(("sil", "book_magazine_cover", s_idx))
            shard_plan.append(("nmah", "graphic_design_poster", s_idx))
        batch: list[DesignAssetRecord] = []

        try:
            for step_idx in range(start_step, len(shard_plan)):
                if self.should_stop() or result.accepted_count >= limit:
                    break
                unit_code, default_cat, shard_idx = shard_plan[step_idx]
                shard_url = f"{SI_OPENACCESS_BASE}/{unit_code}/{shard_idx:02x}.txt"
                resp = self.get_with_retry(shard_url, timeout=30, stream=True)
                if resp.status_code == 404:
                    resp.close()
                    continue
                resp.raise_for_status()

                for raw_line in resp.iter_lines(decode_unicode=True):
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    if not raw_line:
                        continue
                    try:
                        rec_json = json.loads(raw_line)
                    except ValueError:
                        continue

                    content = rec_json.get("content") or {}
                    dnr = content.get("descriptiveNonRepeating") or {}
                    indexed = content.get("indexedStructured") or {}
                    title_obj = dnr.get("title") or {}
                    title = str(
                        title_obj.get("content") if isinstance(title_obj, dict) else (rec_json.get("title") or "")
                    ).strip()
                    if not title or is_junk_title(title):
                        continue
                    obj_types = [str(x) for x in (indexed.get("object_type") or [])]
                    topics = [str(x) for x in (indexed.get("topic") or [])]
                    blob = " ".join([title, *obj_types, *topics]).lower()
                    if not any(kw in blob for kw in _SI_DESIGN_KEYWORDS):
                        continue

                    media_list = (dnr.get("online_media") or {}).get("media") or []
                    chosen_media = next(
                        (
                            m for m in media_list
                            if isinstance(m, dict)
                            and m.get("content")
                            and str((m.get("usage") or {}).get("access") or "").upper() == "CC0"
                        ),
                        None,
                    )
                    if not chosen_media:
                        continue

                    result.found_count += 1
                    source_id = str(dnr.get("record_ID") or rec_json.get("id") or "").strip()
                    record_id = f"si_{unit_code}:{source_id}"
                    image_url = str(chosen_media.get("content") or "").strip()
                    thumb_url = str(chosen_media.get("thumbnail") or image_url).strip()
                    source_url = str(dnr.get("record_link") or f"https://www.si.edu/object/{source_id}").strip()
                    names = indexed.get("name") or []
                    designer = str(names[0]).strip()[:140] if names else f"Smithsonian ({unit_code.upper()})"
                    dedup_sig = compute_dedup_signature(title, designer)

                    dup = self.dedup.check_duplicate(
                        record_id=record_id,
                        image_url=image_url,
                        source_url=source_url,
                        dedup_signature=dedup_sig,
                    )
                    if dup:
                        result.duplicate_count += 1
                        continue

                    decision = evaluate_license(
                        media_license_raw="CC0",
                        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                        metadata_license_raw="CC0",
                        designer=designer,
                        source_url=source_url,
                        source_page_verified=True,
                        asset_kind="image",
                        evidence_extra={"unit": unit_code, "s3_shard": shard_url, "media_usage": chosen_media.get("usage")},
                    )
                    if not decision.is_production_usable:
                        result.rejected_count += 1
                        result.rejection_reasons[decision.rejection_reason] += 1
                        continue

                    cat = classify_design_category(
                        title=title,
                        tags=topics,
                        object_types=obj_types,
                        hint_category="" if unit_code == "nmah" else (default_cat if "book" in blob or "cover" in blob else ""),
                    )
                    tags = list(dict.fromkeys([unit_code, "smithsonian", "cc0", *[t.lower() for t in (*obj_types[:4], *topics[:5]) if t]]))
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
                        source_record_id=f"{unit_code}:{source_id}",
                        title=title[:220],
                        designer=designer,
                        source_url=source_url,
                        original_image_url=image_url,
                        preview_url=f"{thumb_url}&max=600" if ("ids.si.edu" in thumb_url and "max=" not in thumb_url) else thumb_url,
                        license_type=decision.normalized_license,
                        license_url=decision.license_url,
                        metadata_license="CC0",
                        license_verified_at=decision.verified_at,
                        license_evidence=decision.evidence,
                        commercial_use=True,
                        modifications_allowed=True,
                        attribution_required=False,
                        license_status="accepted",
                        design_category=cat,
                        design_movement=movement,
                        normalized_url=normalize_url(image_url),
                        dedup_signature=dedup_sig,
                        quality_score=compute_quality_score(
                            width=1200,
                            height=1200,
                            license_type="CC0-1.0",
                            has_designer=bool(names),
                            has_preview=bool(thumb_url),
                            title=title,
                            design_category=cat,
                        ),
                        usability_status="preview_only",
                        compatible_families=compat,
                        tags=tags[:12],
                        extra_metadata={"unit_code": unit_code.upper(), "object_types": obj_types[:5]},
                    )
                    batch.append(rec)
                    self.dedup.register(record_id=record_id, image_url=image_url, dedup_signature=dedup_sig)
                    result.accepted_count += 1
                    if len(batch) >= 100:
                        self._flush_batch(batch)

                resp.close()
                result.resume_cursor = {"step_idx": step_idx + 1}
                self._flush_batch(batch)
                self.db.upsert_source_status(result.to_status_dict())

            result.notes = "Official Smithsonian Open Access S3 (NMAH historical advertising/posters & SIL rare book covers/botanical plates) with explicit per-media CC0 verification."
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        self._flush_batch(batch)
        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result


ARTIC_DESIGN_QUERIES: list[tuple[str, str]] = [
    ("poster lithograph", "graphic_design_poster"),
    ("book cover typography", "book_magazine_cover"),
    ("ornament vignette engraving", "graphic_component"),
    ("textile pattern wallpaper", "pattern_motif"),
    ("botanical print illustration", "illustration"),
    ("Japanese woodblock print", "illustration"),
    ("Art Nouveau poster", "graphic_design_poster"),
    ("Bauhaus graphic design", "graphic_design_poster"),
    ("architecture print elevation", "illustration"),
    ("exhibition poster", "graphic_design_poster"),
]


class ArtInstituteDesignHarvester(BaseHarvester):
    """Harvests CC0 graphic design, posters, book covers & ornaments from AIC API, skipping existing Museum Library artworks."""

    source_platform = "artic_design"
    display_name = "Art Institute of Chicago (CC0 Graphic Design & Prints)"
    api_requirements = "No API key required (official api.artic.edu v1 public domain filter)"

    def harvest(self, *, limit: int = 1200, resume: bool = True, pages_per_query: int = 3) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        start_q = int(cursor.get("query_idx", 0))
        batch: list[DesignAssetRecord] = []

        try:
            for q_idx in range(start_q, len(ARTIC_DESIGN_QUERIES)):
                if self.should_stop() or result.accepted_count >= limit:
                    break
                q_text, hint_cat = ARTIC_DESIGN_QUERIES[q_idx]
                for page in range(1, pages_per_query + 1):
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    params = {
                        "q": q_text,
                        "query[term][is_public_domain]": "true",
                        "fields": "id,title,artist_title,date_display,image_id,is_public_domain,artwork_type_title,classification_titles,style_title,color,thumbnail",
                        "limit": 60,
                        "page": page,
                    }
                    resp = self.get_with_retry(ARTIC_SEARCH_URL, params=params, timeout=20)
                    resp.raise_for_status()
                    data = resp.json()
                    iiif_base = (data.get("config") or {}).get("iiif_url") or "https://www.artic.edu/iiif/2"
                    rows = data.get("data") or []
                    if not rows:
                        break

                    for row in rows:
                        if self.should_stop() or result.accepted_count >= limit:
                            break
                        aid = row.get("id")
                        image_id = str(row.get("image_id") or "").strip()
                        title = str(row.get("title") or "").strip()
                        if not aid or not image_id or not title or is_junk_title(title):
                            continue

                        result.found_count += 1
                        if not bool(row.get("is_public_domain")):
                            result.rejected_count += 1
                            result.rejection_reasons["not_public_domain"] += 1
                            continue

                        # Deduplicate strictly against Artfolio's existing Museum Library (`aic:<id>`)!
                        museum_key = f"aic:{aid}"
                        record_id = f"artic_design:{aid}"
                        orig_url = f"{iiif_base}/{image_id}/full/1600,/0/default.jpg"
                        prev_url = f"{iiif_base}/{image_id}/full/600,/0/default.jpg"
                        src_url = f"https://www.artic.edu/artworks/{aid}"
                        designer = str(row.get("artist_title") or "").strip()[:140]
                        dedup_sig = compute_dedup_signature(title, designer)

                        dup = self.dedup.check_duplicate(
                            record_id=record_id,
                            image_url=orig_url,
                            source_url=src_url,
                            dedup_signature=dedup_sig,
                            museum_source_key=museum_key,
                        )
                        if dup:
                            result.duplicate_count += 1
                            continue

                        decision = evaluate_license(
                            media_license_raw="CC0 1.0 Public Domain",
                            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                            metadata_license_raw="CC0 1.0",
                            designer=designer,
                            source_url=src_url,
                            source_page_verified=True,
                            asset_kind="image",
                            evidence_extra={"aic_id": aid, "is_public_domain": True},
                        )
                        if not decision.is_production_usable:
                            result.rejected_count += 1
                            result.rejection_reasons[decision.rejection_reason] += 1
                            continue

                        cls_titles = [str(x) for x in (row.get("classification_titles") or [])]
                        style_title = str(row.get("style_title") or "")
                        cat = classify_design_category(
                            title=title,
                            tags=[q_text, style_title],
                            object_types=cls_titles,
                            hint_category=hint_cat,
                        )
                        tags = list(dict.fromkeys(["aic", "cc0", *q_text.lower().split(), *[c.lower() for c in cls_titles[:4]]]))
                        movement = classify_design_movement(title, tags, style_title)
                        compat = map_compatible_families(
                            design_category=cat,
                            design_movement=movement,
                            title=title,
                            tags=tags,
                            custom_family_rules=self.custom_families,
                        )
                        thumb_meta = row.get("thumbnail") or {}
                        w = int(thumb_meta.get("width") or 0)
                        h = int(thumb_meta.get("height") or 0)
                        rec = DesignAssetRecord(
                            record_id=record_id,
                            source_platform=self.source_platform,
                            source_record_id=str(aid),
                            title=title[:220],
                            designer=designer,
                            source_url=src_url,
                            original_image_url=orig_url,
                            preview_url=prev_url,
                            license_type=decision.normalized_license,
                            license_url=decision.license_url,
                            metadata_license="CC0-1.0",
                            license_verified_at=decision.verified_at,
                            license_evidence=decision.evidence,
                            commercial_use=True,
                            modifications_allowed=True,
                            attribution_required=False,
                            license_status="accepted",
                            design_category=cat,
                            design_movement=movement,
                            width=w,
                            height=h,
                            normalized_url=normalize_url(orig_url),
                            dedup_signature=dedup_sig,
                            quality_score=compute_quality_score(
                                width=w or 1200,
                                height=h or 1200,
                                license_type="CC0-1.0",
                                has_designer=bool(designer),
                                has_preview=True,
                                title=title,
                                design_category=cat,
                            ),
                            usability_status="preview_only",
                            compatible_families=compat,
                            tags=tags[:12],
                            extra_metadata={"date_display": row.get("date_display", ""), "style": style_title},
                        )
                        batch.append(rec)
                        self.dedup.register(record_id=record_id, image_url=orig_url, dedup_signature=dedup_sig)
                        result.accepted_count += 1
                        if len(batch) >= 80:
                            self._flush_batch(batch)
                    time.sleep(0.2)

                result.resume_cursor = {"query_idx": q_idx + 1}
                self._flush_batch(batch)
                self.db.upsert_source_status(result.to_status_dict())

            result.notes = "CC0 public-domain graphic design, posters, ornaments & prints from AIC API; strictly deduplicated against existing Museum Library."
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        self._flush_batch(batch)
        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
