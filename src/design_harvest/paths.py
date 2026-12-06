"""Safe path resolution for Artfolio Design Harvest Engine V1.

Keeps all Design Library databases, local assets, and experimental V2 cover outputs
isolated inside the Cover Lab worktree while reading the shared Museum Library SQLite
database in strict read-only mode for cross-library deduplication.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths


@dataclass(frozen=True)
class DesignLibraryPaths:
    cover_lab_paths: CoverLabPaths
    worktree_root: Path
    data_dir: Path
    db_path: Path
    harvest_state_path: Path
    assets_root: Path
    fonts_dir: Path
    templates_dir: Path
    textures_dir: Path
    components_dir: Path
    previews_dir: Path
    downloads_dir: Path
    experimental_output_dir: Path
    museum_archive_db_path: Path
    storage_limit_bytes: int = 5 * 1024 * 1024 * 1024  # 5 GB hard cap


def resolve_design_library_paths(
    *,
    worktree_root: Path | None = None,
    data_dir: Path | None = None,
    assets_root: Path | None = None,
    storage_limit_bytes: int = 5 * 1024 * 1024 * 1024,
) -> DesignLibraryPaths:
    cl_paths = resolve_cover_lab_paths(worktree_root=worktree_root)
    wt = cl_paths.worktree_root
    home = cl_paths.runtime_home
    resolved_data = (data_dir or (home / "data" / "design_library")).resolve()
    resolved_assets = (assets_root or (home / "assets" / "design_library")).resolve()
    exp_out = (cl_paths.lab_output_dir / "experimental_v2").resolve()

    return DesignLibraryPaths(
        cover_lab_paths=cl_paths,
        worktree_root=wt,
        data_dir=resolved_data,
        db_path=resolved_data / "design_library.sqlite3",
        harvest_state_path=resolved_data / "harvest_state.json",
        assets_root=resolved_assets,
        fonts_dir=resolved_assets / "fonts",
        templates_dir=resolved_assets / "templates",
        textures_dir=resolved_assets / "textures",
        components_dir=resolved_assets / "components",
        previews_dir=resolved_assets / "previews",
        downloads_dir=resolved_assets / "on_demand",
        experimental_output_dir=exp_out,
        museum_archive_db_path=cl_paths.archive_db_path,
        storage_limit_bytes=storage_limit_bytes,
    )
