"""Permanent immutable dated archive for published Artfolio carousels."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_package_id(package_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(package_id or "").strip()).strip("._-")
    if not cleaned:
        raise ValueError("package_id must contain at least one alphanumeric character")
    return cleaned


def archive_published_carousel(
    package_id: str,
    published_at: datetime,
    slide_paths: Sequence[Path],
    metadata: dict,
    archive_root: Path,
) -> Path:
    """Persist all slides, caption.txt, and metadata.json into an immutable dated folder.

    Layout: ``<archive_root>/YYYY/MM/YYYY-MM-DD_<sanitized_package_id>/``
    Raises ``FileExistsError`` if the target archive directory already exists.
    """
    sanitized_id = _sanitize_package_id(package_id)
    if not slide_paths:
        raise ValueError("slide_paths must not be empty")

    resolved_slides = [Path(p) for p in slide_paths]
    for slide in resolved_slides:
        if not slide.is_file():
            raise FileNotFoundError(f"Slide file not found: {slide}")

    month_dir = Path(archive_root) / f"{published_at.year:04d}" / f"{published_at.month:02d}"
    folder_name = f"{published_at.strftime('%Y-%m-%d')}_{sanitized_id}"
    target_dir = month_dir / folder_name

    if target_dir.exists():
        raise FileExistsError(f"Archive target already exists: {target_dir}")

    month_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = month_dir / f".tmp_{folder_name}_{os.getpid()}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)

    try:
        tmp_dir.mkdir(parents=True, exist_ok=False)
        archived_slide_names: list[str] = []
        for idx, src_slide in enumerate(resolved_slides, start=1):
            suffix = src_slide.suffix or ".jpg"
            dest_name = f"slide_{idx:02d}{suffix}"
            shutil.copy2(src_slide, tmp_dir / dest_name)
            archived_slide_names.append(dest_name)

        caption_text = str(metadata.get("caption") or "")
        (tmp_dir / "caption.txt").write_text(caption_text, encoding="utf-8")

        archived_metadata = dict(metadata)
        archived_metadata["package_id"] = package_id
        archived_metadata["published_at"] = published_at.isoformat()
        archived_metadata["slide_count"] = len(archived_slide_names)
        archived_metadata["archived_slides"] = archived_slide_names
        (tmp_dir / "metadata.json").write_text(
            json.dumps(archived_metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if target_dir.exists():
            raise FileExistsError(f"Archive target already exists: {target_dir}")
        tmp_dir.rename(target_dir)
    except Exception:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return target_dir
