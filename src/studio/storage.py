"""Package manifest serialization and atomic file-state helpers for the Studio."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any


from src.carousel_copy import (
    CarouselCopyBundle,
)
from src.carousel_preflight import PreflightResult
from src.studio.common import (
    PREVIOUS_COVER_FILENAME,
    StudioError,
    _utc_now_iso,
)


def _bundle_to_dict(bundle: CarouselCopyBundle) -> dict[str, Any]:
    return {
        "cover_headline": bundle.cover_headline,
        "opening_hook": bundle.opening_hook,
        "narrative_paragraph": bundle.narrative_paragraph,
        "closing_question": bundle.closing_question,
        "hashtags": list(bundle.hashtags),
        "seo_keywords": list(bundle.seo_keywords),
    }


def _bundle_from_dict(data: dict[str, Any]) -> CarouselCopyBundle:
    return CarouselCopyBundle(
        cover_headline=str(data.get("cover_headline") or ""),
        opening_hook=str(data.get("opening_hook") or ""),
        narrative_paragraph=str(data.get("narrative_paragraph") or ""),
        closing_question=(
            str(data["closing_question"])
            if data.get("closing_question") is not None
            else None
        ),
        hashtags=[str(t) for t in data.get("hashtags", [])],
        seo_keywords=[str(k) for k in data.get("seo_keywords", [])],
    )


def _preflight_to_dict(result: PreflightResult) -> dict[str, Any]:
    raw = asdict(result)
    raw["errors"] = list(result.errors)
    return raw


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _stage_file_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    with open(dest, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _require_matching_revision(
    manifest: dict[str, Any],
    payload: dict[str, Any],
    *,
    required: bool,
    message: str = "Taslak değişti. İnceleme ekranını yenileyin.",
) -> None:
    if not required and ("revision" not in payload or payload["revision"] is None):
        return
    supplied = payload.get("revision")
    current = int(manifest.get("revision", 1))
    if type(supplied) is not int or supplied != current:
        raise StudioError(409, message)


def _cover_snapshot_from_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    cover_template = str(manifest.get("cover_template") or "hero_triptych")
    raw_cover_palette = manifest.get("cover_palette")
    effective_cover_palette = str(raw_cover_palette or manifest.get("palette") or "light")
    bundle = manifest.get("copy_bundle") if isinstance(manifest.get("copy_bundle"), dict) else {}
    cover_headline = str(bundle.get("cover_headline") or manifest.get("theme_title") or "")
    snapshot: dict[str, Any] = {
        "cover_template": cover_template,
        "cover_palette": effective_cover_palette,
        "has_cover_palette": "cover_palette" in manifest and raw_cover_palette is not None,
        "cover_headline": cover_headline,
        "theme_title": str(manifest.get("theme_title") or ""),
        "filename": PREVIOUS_COVER_FILENAME,
        "revision": int(manifest.get("revision", 1)),
        "saved_at": _utc_now_iso(),
    }
    if "cover_artwork" in manifest and manifest["cover_artwork"] is not None:
        snapshot["cover_artwork"] = copy.deepcopy(manifest["cover_artwork"])
        snapshot["has_cover_artwork"] = True
    else:
        snapshot["has_cover_artwork"] = False
    if isinstance(manifest.get("cover_headline_editor"), dict):
        snapshot["cover_headline_editor"] = copy.deepcopy(manifest["cover_headline_editor"])
    if isinstance(manifest.get("cover_design"), dict):
        snapshot["cover_design"] = copy.deepcopy(manifest["cover_design"])
        snapshot["has_cover_headline_editor"] = True
    else:
        snapshot["has_cover_headline_editor"] = False
    return snapshot



def _normalize_artwork_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    art = dict(raw)
    if not art.get("source_url"):
        fallback_url = art.get("artwork_url") or art.get("museum_url")
        if fallback_url:
            art["source_url"] = str(fallback_url)
    for key in ("inclusion_reason_en", "inclusion_reason_tr", "source_url", "rights_status"):
        if key in raw and raw[key] is not None:
            art[key] = str(raw[key]).strip()
    return art
