"""Library of Congress Official Free-to-Use JSON Harvester.

Uses the verified HTTP-200 official JSON endpoints under `https://www.loc.gov/free-to-use/?fo=json`
and each curated Free-to-Use & Reuse public-domain set (`www.loc.gov/free-to-use/<slug>/?fo=json`).

Note on LoC endpoints:
- `www.loc.gov/pictures/search/?fo=json` and `www.loc.gov/search/?fo=json` currently present
  a Cloudflare anti-bot challenge (HTTP 403) and are NEVER bypassed.
- `www.loc.gov/free-to-use/?fo=json` and its curated public-domain sets return clean HTTP 200 JSON
  with Library of Congress staff-curated rights clearances ("Free to Use and Reuse").
- Any item containing ambiguous or restricted rights language is rejected by License Guard.
"""

from __future__ import annotations

import hashlib
import re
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

LOC_FREE_INDEX_URL = "https://www.loc.gov/free-to-use/?fo=json"

# Prioritize graphic design, poster, book, advertising, architecture, botanical, and print sets
_PREFERRED_SET_KEYWORDS = (
    "poster", "advertis", "book", "print", "design", "architecture", "art",
    "botanical", "flower", "garden", "map", "travel", "music", "theater",
    "theatre", "circus", "magazine", "illustration", "fashion", "costume",
    "japan", "bird", "animal", "calendar", "card", "holiday", "halloween",
    "autumn", "winter", "spring", "summer", "bridge", "city", "bicycle",
    "aircraft", "ship", "train", "science", "invention", "astronomy", "sport",
    "food", "cat", "dog", "child", "fairy", "classic", "exposition",
)

_AMBIGUOUS_RIGHTS_RE = re.compile(
    r"(?:rights\s+assessment\s+is\s+your\s+responsibility|may\s+be\s+protected|copyright\s+not\s+evaluated|in\s+copyright|©|all\s+rights\s+reserved)",
    re.IGNORECASE,
)


def _abs_loc_url(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("//"):
        return "https:" + s
    if s.startswith("/"):
        return "https://www.loc.gov" + s
    return s


def _infer_loc_category(set_title: str, item_title: str) -> str:
    blob = f"{set_title} {item_title}".lower()
    if any(k in blob for k in ("poster", "advertis", "playbill", "broadside", "sign", "circus", "travel", "wpa", "food")):
        return "graphic_design_poster"
    if any(k in blob for k in ("book", "magazine", "almanac", "sheet music", "cover")):
        return "book_magazine_cover"
    if any(k in blob for k in ("card", "label", "emblem", "seal", "badge", "ornament")):
        return "graphic_component"
    if any(k in blob for k in ("pattern", "wallpaper", "textile", "quilt")):
        return "pattern_motif"
    return classify_design_category(title=item_title, tags=[set_title], hint_category="illustration")


class LibraryOfCongressHarvester(BaseHarvester):
    source_platform = "library_of_congress"
    display_name = "Library of Congress (Free to Use & Reuse)"
    api_requirements = "No API key required (official www.loc.gov/free-to-use/?fo=json)"

    def harvest(self, *, limit: int = 1200, resume: bool = True) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        start_set_idx = int(cursor.get("set_idx", 0))
        batch: list[DesignAssetRecord] = []

        try:
            idx_resp = self.get_with_retry(LOC_FREE_INDEX_URL, timeout=20)
            if idx_resp.status_code == 403:
                result.connection_status = "error"
                result.last_error = "Library of Congress endpoint returned HTTP 403 (anti-bot gate)."
                self.db.upsert_source_status(result.to_status_dict())
                return result
            idx_resp.raise_for_status()
            idx_data = idx_resp.json()
            sets = ((idx_data.get("content") or {}).get("components") or [{}])[0].get("results") or []

            # Sort design-relevant sets first
            def _priority(s: dict[str, Any]) -> tuple[int, str]:
                t = str(s.get("title") or "").lower()
                hit = 0 if any(k in t for k in _PREFERRED_SET_KEYWORDS) else 1
                return (hit, t)

            ordered_sets = sorted(sets, key=_priority)

            for s_idx in range(start_set_idx, len(ordered_sets)):
                if self.should_stop() or result.accepted_count >= limit:
                    break
                set_meta = ordered_sets[s_idx]
                set_title = str(set_meta.get("title") or "").strip()
                set_url = _abs_loc_url(set_meta.get("url") or "")
                if not set_url:
                    continue
                sep = "&" if "?" in set_url else "?"
                sr = self.get_with_retry(f"{set_url}{sep}fo=json", timeout=20)
                if sr.status_code != 200:
                    continue
                try:
                    sd = sr.json()
                except ValueError:
                    continue

                comp0 = ((sd.get("content") or {}).get("components") or [{}])[0]
                items = list(comp0.get("results") or [])
                for gallery in (comp0.get("masonry_gallery") or []):
                    if isinstance(gallery, dict):
                        items.extend(gallery.get("items") or [])
                for item in items:
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    title = str(item.get("title") or "").strip()
                    if not title or is_junk_title(title):
                        continue
                    raw_img = item.get("image") or item.get("image_url") or ""
                    if isinstance(raw_img, list):
                        raw_img = raw_img[0] if raw_img else ""
                    img_url = _abs_loc_url(str(raw_img))
                    item_link = _abs_loc_url(str(item.get("link") or item.get("url") or set_url))
                    if not img_url:
                        continue

                    result.found_count += 1
                    # Guard against ambiguous rights wording inside title/description
                    desc = " ".join(str(x) for x in (item.get("description") or [])) if isinstance(item.get("description"), list) else str(item.get("description") or "")
                    if _AMBIGUOUS_RIGHTS_RE.search(f"{title} {desc}"):
                        result.rejected_count += 1
                        result.rejection_reasons["ambiguous_rights_statement"] += 1
                        continue

                    # Extract creator from "by <Creator>, <Year>" pattern if present
                    m_by = re.search(r"\bby\s+([^.,;]+)", title, re.IGNORECASE)
                    designer = m_by.group(1).strip()[:120] if m_by else "Library of Congress"
                    source_id = hashlib.sha1(f"{item_link}|{img_url}".encode("utf-8")).hexdigest()[:16]
                    record_id = f"loc:{source_id}"
                    dedup_sig = compute_dedup_signature(title, designer)
                    dup = self.dedup.check_duplicate(
                        record_id=record_id,
                        image_url=img_url,
                        source_url=item_link,
                        dedup_signature=dedup_sig,
                    )
                    if dup:
                        result.duplicate_count += 1
                        continue

                    decision = evaluate_license(
                        media_license_raw="Free to Use and Reuse (Public Domain)",
                        license_url="https://www.loc.gov/free-to-use/",
                        metadata_license_raw="Public Domain",
                        designer=designer,
                        source_url=item_link,
                        source_page_verified=True,
                        asset_kind="image",
                        evidence_extra={"loc_free_to_use_set": set_title, "set_url": set_url},
                    )
                    if not decision.is_production_usable:
                        result.rejected_count += 1
                        result.rejection_reasons[decision.rejection_reason] += 1
                        continue

                    cat = _infer_loc_category(set_title, title)
                    tags = list(dict.fromkeys(["loc", "free_to_use", *[w.lower() for w in re.findall(r"[a-zA-Z]{3,}", set_title)[:6]]]))
                    movement = classify_design_movement(title, tags, set_title)
                    compat = map_compatible_families(
                        design_category=cat,
                        design_movement=movement,
                        title=title,
                        tags=tags,
                        custom_family_rules=self.custom_families,
                    )
                    quality = compute_quality_score(
                        width=900,
                        height=900,
                        license_type=decision.normalized_license,
                        has_designer=bool(m_by),
                        has_preview=bool(img_url),
                        has_local=False,
                        title=title,
                        design_category=cat,
                    )
                    rec = DesignAssetRecord(
                        record_id=record_id,
                        source_platform=self.source_platform,
                        source_record_id=source_id,
                        title=title[:220],
                        designer=designer,
                        source_url=item_link,
                        original_image_url=img_url,
                        preview_url=img_url,
                        license_type=decision.normalized_license,
                        license_url=decision.license_url,
                        metadata_license="Public Domain",
                        license_verified_at=decision.verified_at,
                        license_evidence=decision.evidence,
                        commercial_use=True,
                        modifications_allowed=True,
                        attribution_required=False,
                        license_status=decision.license_status,
                        design_category=cat,
                        design_movement=movement,
                        normalized_url=normalize_url(img_url),
                        dedup_signature=dedup_sig,
                        quality_score=quality,
                        usability_status="preview_only",
                        compatible_families=compat,
                        tags=tags[:12],
                        extra_metadata={"loc_set_title": set_title, "loc_set_url": set_url},
                    )
                    batch.append(rec)
                    self.dedup.register(
                        record_id=record_id,
                        image_url=img_url,
                        dedup_signature=dedup_sig,
                    )
                    result.accepted_count += 1
                    if len(batch) >= 60:
                        self._flush_batch(batch)

                result.resume_cursor = {"set_idx": s_idx + 1}
                self._flush_batch(batch)
                self.db.upsert_source_status(result.to_status_dict())
                time.sleep(0.25)

            result.notes = (
                "Harvested from official HTTP 200 Library of Congress Free to Use & Reuse JSON sets. "
                "LoC /pictures/search and /search endpoints are Cloudflare-gated (403) and intentionally not bypassed."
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
