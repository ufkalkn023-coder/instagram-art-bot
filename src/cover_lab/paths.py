"""Safe repository and worktree path resolution for Artfolio Cover Lab.

Cover Lab may run inside an isolated git worktree (e.g. `.worktrees/cover-lab-v1`)
while reading shared read-only Artfolio archives (SQLite artwork library, local
pool images, cached museum downloads, continuous-learning preferences) from the
main repository checkout without ever mutating main-checkout files.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


def _detect_git_common_parent(worktree_root: Path) -> Path | None:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(worktree_root),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if not out:
            return None
        common_dir = Path(out)
        if not common_dir.is_absolute():
            common_dir = (worktree_root / common_dir).resolve()
        else:
            common_dir = common_dir.resolve()
        if common_dir.name == ".git":
            return common_dir.parent
        return None
    except Exception:
        return None


COVER_LAB_HOME_ENV = "ARTFOLIO_COVER_LAB_HOME"
LEGACY_COVER_LAB_WORKTREE = Path(".worktrees") / "cover-lab-v1"
_RUNTIME_MARKERS = (
    Path("data") / "design_library" / "design_library.sqlite3",
    Path("data") / "cover_lab" / "second_brain_state.json",
)


def resolve_cover_lab_home(worktree_root: Path, shared_repo_root: Path) -> Path:
    """Locate the single home of Cover Lab's local runtime data (never committed to git).

    The Design Library SQLite database, its harvested assets, and the Cover Lab Second Brain
    state live in exactly one place so the standalone Cover Lab and the Carousel Studio read
    and write the same library instead of drifting copies. Resolution order:
    1. ``ARTFOLIO_COVER_LAB_HOME`` environment variable.
    2. This checkout, when it already holds the runtime data.
    3. The original ``.worktrees/cover-lab-v1`` worktree, where the library was harvested.
    4. This checkout (fresh, empty home).
    """
    env_home = os.environ.get(COVER_LAB_HOME_ENV, "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    for candidate in (worktree_root, shared_repo_root / LEGACY_COVER_LAB_WORKTREE):
        if any((candidate / marker).is_file() for marker in _RUNTIME_MARKERS):
            return candidate.resolve()
    return worktree_root


@dataclass(frozen=True)
class CoverLabPaths:
    worktree_root: Path
    shared_repo_root: Path
    design_system_path: Path
    pinterest_analysis_path: Path
    fonts_dir: Path
    legacy_fonts_dir: Path
    archive_db_path: Path
    pool_index_path: Path
    pool_images_dir: Path
    image_cache_dir: Path
    topic_pool_path: Path
    cl_knowledge_dir: Path
    studio_packages_dir: Path
    editorial_memory_path: Path
    lab_data_dir: Path
    lab_output_dir: Path
    lab_image_cache_dir: Path
    runtime_home: Path


def resolve_cover_lab_paths(
    *,
    worktree_root: Path | None = None,
    shared_repo_root: Path | None = None,
    lab_data_dir: Path | None = None,
    lab_output_dir: Path | None = None,
) -> CoverLabPaths:
    wt = (worktree_root or Path(__file__).resolve().parents[2]).resolve()
    env_shared = os.environ.get("ARTFOLIO_SHARED_REPO_ROOT", "").strip()
    if shared_repo_root is not None:
        shared = shared_repo_root.resolve()
    elif env_shared:
        shared = Path(env_shared).resolve()
    else:
        detected = _detect_git_common_parent(wt)
        shared = detected if detected is not None else wt

    def _pick_existing(rel: str) -> Path:
        local = wt / rel
        if local.exists():
            return local
        fallback = shared / rel
        if fallback.exists():
            return fallback
        return local

    runtime_home = resolve_cover_lab_home(wt, shared)
    resolved_lab_data = (lab_data_dir or (runtime_home / "data" / "cover_lab")).resolve()
    resolved_lab_output = (lab_output_dir or (wt / "output" / "cover_lab")).resolve()

    return CoverLabPaths(
        worktree_root=wt,
        shared_repo_root=shared,
        design_system_path=wt / "data" / "cover_lab" / "design_system_v1.json",
        pinterest_analysis_path=wt / "data" / "cover_lab" / "pinterest_reference_analysis.json",
        fonts_dir=wt / "assets" / "cover_lab" / "fonts",
        legacy_fonts_dir=_pick_existing("assets/fonts"),
        archive_db_path=_pick_existing(
            "data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3"
        ),
        pool_index_path=_pick_existing("data/pool/pool_index.json"),
        pool_images_dir=_pick_existing("data/pool/images"),
        image_cache_dir=_pick_existing("output/image_cache"),
        topic_pool_path=_pick_existing("data/curatorial_topic_pool.json"),
        cl_knowledge_dir=_pick_existing(
            ".agents/skills/artfolio-continuous-learning/knowledge"
        ),
        studio_packages_dir=_pick_existing("data/studio/packages"),
        editorial_memory_path=_pick_existing("data/editorial_memory.json"),
        lab_data_dir=resolved_lab_data,
        lab_output_dir=resolved_lab_output,
        lab_image_cache_dir=resolved_lab_output / "artwork_cache",
        runtime_home=runtime_home,
    )
