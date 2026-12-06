"""Durable Design Knowledge sync between Design Library and Artfolio Second Brain.

STRICT BOUNDARY RULE:
NEVER dumps raw harvested assets, URLs, or images into Second Brain.
Extracts and persists ONLY durable, reusable design knowledge:
- Proven composition techniques (from MIT OpenTempl blueprints)
- Curated commercial-safe font combinations (from verified SIL OFL Google Fonts)
- APCA-verified editorial color relationships
- Empirical source reliability & license-yield lessons
- Extensible design family registry
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from src.cover_lab.design_system import apca_contrast_lc
from src.cover_lab.second_brain import CoverLabSecondBrain
from src.design_harvest.database import DesignLibraryDB
from src.design_harvest.license_guard import utc_now_iso
from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths


def synthesize_durable_design_knowledge(
    db: DesignLibraryDB,
) -> dict[str, Any]:
    """Distill compact, high-value design intelligence from the Design Library SQLite DB."""
    stats = db.stats()

    # 1. Top proven composition techniques from MIT templates
    tech_counter: Counter[str] = Counter()
    mask_counter: Counter[str] = Counter()
    color_pairs: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    templates = db.search_assets(design_category="editable_template", license_status="accepted", limit=300)["items"]
    for tpl in templates:
        cf = tpl.get("composition_features") or {}
        for t in cf.get("reusable_techniques") or []:
            tech_counter[str(t)] += 1
        for m in cf.get("masking") or []:
            mask_counter[str(m)] += 1
        colors = [c for c in (tpl.get("dominant_colors") or []) if isinstance(c, str) and c.startswith("#") and len(c) == 7]
        if len(colors) >= 2 and len(color_pairs) < 24:
            # Find highest APCA contrast pair inside this template palette
            best_lc = 0.0
            best_pair: tuple[str, str] | None = None
            for i in range(len(colors)):
                for j in range(i + 1, len(colors)):
                    lc = abs(apca_contrast_lc(colors[i], colors[j]))
                    if lc > best_lc:
                        best_lc = lc
                        best_pair = (colors[i], colors[j])
            if best_pair and best_lc >= 62.0 and best_pair not in seen_pairs:
                seen_pairs.add(best_pair)
                accent = next((c for c in colors if c not in best_pair), best_pair[1])
                color_pairs.append(
                    {
                        "ground_or_ink_a": best_pair[0],
                        "ground_or_ink_b": best_pair[1],
                        "accent": accent,
                        "apca_lc": round(best_lc, 1),
                        "movement": tpl.get("design_movement") or "editorial",
                        "compatible_families": tpl.get("compatible_families") or [],
                    }
                )

    # 2. Curated SIL OFL font recommendations grouped by Cover Lab family
    fonts = db.search_assets(design_category="font_family", license_status="accepted", local_only=True, limit=300)["items"]
    fonts_by_family: dict[str, list[str]] = {}
    for f in fonts:
        fname = str(f.get("title") or "")
        for fam in (f.get("compatible_families") or [])[:2]:
            bucket = fonts_by_family.setdefault(fam, [])
            if fname and fname not in bucket and len(bucket) < 10:
                bucket.append(fname)

    # 3. Empirical source reliability & license hygiene lessons
    source_lessons: list[dict[str, Any]] = []
    for s in stats.get("sources") or []:
        found = int(s.get("found_count") or 0)
        acc = int(s.get("accepted_count") or 0)
        rej = int(s.get("rejected_count") or 0)
        dup = int(s.get("duplicate_count") or 0)
        rate = round((acc / max(1, found)) * 100.0, 1) if found else 0.0
        source_lessons.append(
            {
                "source_platform": s["source_platform"],
                "connection_status": s["connection_status"],
                "accepted_count": acc,
                "rejected_count": rej,
                "duplicate_count": dup,
                "license_acceptance_rate_pct": rate,
                "top_rejection_reasons": dict(list((s.get("rejection_reasons") or {}).items())[:3]),
                "lesson": s.get("notes") or s.get("last_error") or "",
            }
        )

    return {
        "updated_at": utc_now_iso(),
        "policy": "Durable design knowledge only; raw harvested assets and binaries remain strictly in Design Library SQLite.",
        "library_totals_snapshot": {
            "accepted_records": stats["accepted_records"],
            "by_category_accepted": stats["by_category_accepted"],
        },
        "proven_composition_techniques": [
            {"technique": k, "template_occurrences": v} for k, v in tech_counter.most_common(15)
        ],
        "masking_techniques_catalog": [
            {"masking": k, "occurrences": v} for k, v in mask_counter.most_common(10)
        ],
        "approved_font_recommendations_by_family": fonts_by_family,
        "apca_verified_color_relationships": color_pairs[:18],
        "source_reliability_lessons": source_lessons,
        "registered_design_families": [
            {"id": f["family_id"], "name": f["name"], "is_core": f["is_core"]}
            for f in db.list_design_families()
        ],
    }


def sync_design_knowledge_to_second_brain(
    *,
    db: DesignLibraryDB | None = None,
    brain: CoverLabSecondBrain | None = None,
    paths: DesignLibraryPaths | None = None,
) -> dict[str, Any]:
    resolved = paths or resolve_design_library_paths()
    library_db = db or DesignLibraryDB(paths=resolved)
    sb = brain or CoverLabSecondBrain(paths=resolved.cover_lab_paths)

    knowledge = synthesize_durable_design_knowledge(library_db)
    sb.state["design_library_knowledge"] = knowledge

    # Add durable approved rules if not already present (idempotent)
    durable_rules = [
        "Verify media license independently of metadata license (e.g. Cooper Hewitt CC0 metadata vs per-media CC0).",
        "Keep raw harvested assets in Design Library SQLite; promote only proven techniques, font pairings, and color rules to Second Brain.",
        "Prefer 2D ambientCG albedo textures and local SIL OFL fonts over synthetic-only overlays when enriching experimental covers.",
    ]
    approved = sb.state.setdefault("approved_rules", [])
    for rule in durable_rules:
        if rule not in approved:
            approved.append(rule)

    sb.save()
    return knowledge
