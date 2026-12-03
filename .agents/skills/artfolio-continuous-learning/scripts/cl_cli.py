#!/usr/bin/env python3
"""Artfolio Continuous Learning CLI (stdlib-only).

Manages the canonical knowledge base under `knowledge/` with:
- Symlink-safe default `--kb-root` resolution
- Atomic JSON writes (`NamedTemporaryFile` + `os.replace`)
- Selective index-first recall, preflight checks, recording, parallel agent proposals & merge
- Status lifecycle (`mark-status`), session checkpoints, validation, and benchmarking
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

# Ensure sibling import works whether invoked as a script or module.
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import security_guard  # noqa: E402

DEFAULT_KB_ROOT = _SCRIPTS_DIR.parent / "knowledge"

REQUIRED_EXPERIENCE_FIELDS: tuple[str, ...] = (
    "id",
    "title",
    "recorded_at",
    "project",
    "component",
    "file_paths",
    "task_type",
    "category",
    "symptoms",
    "error_signature",
    "root_cause",
    "failed_approaches",
    "verified_solution",
    "working_commands",
    "preconditions",
    "dependency_versions",
    "verification_method",
    "test_results",
    "source_refs",
    "preventive_control",
    "regression_test",
    "confidence",
    "last_verified",
    "status",
    "tags",
)

VALID_STATUSES: set[str] = {"VERIFIED", "PARTIAL", "UNVERIFIED", "OBSOLETE"}


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON atomically using a temporary file in the same directory + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _extract_index_entries(index_data: Any) -> list[dict[str, Any]]:
    if isinstance(index_data, list):
        return [e for e in index_data if isinstance(e, dict)]
    if isinstance(index_data, dict):
        for key in ("entries", "records", "items"):
            val = index_data.get(key)
            if isinstance(val, list):
                return [e for e in val if isinstance(e, dict)]
    return []


def _extract_shard_records(shard_data: Any) -> tuple[list[dict[str, Any]], str]:
    """Return (records_list, container_key) from a shard JSON structure."""
    if isinstance(shard_data, list):
        return [r for r in shard_data if isinstance(r, dict)], "__list__"
    if isinstance(shard_data, dict):
        for key in ("records", "experiences", "entries"):
            val = shard_data.get(key)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)], key
    return [], "records"


def _shard_dirs(kb_root: Path) -> list[Path]:
    dirs: list[Path] = []
    for name in ("experiences", "shards"):
        d = kb_root / name
        if d.is_dir():
            dirs.append(d)
    return dirs


def _all_shard_files(kb_root: Path) -> list[Path]:
    files: list[Path] = []
    for d in _shard_dirs(kb_root):
        files.extend(sorted(d.glob("*.json")))
    return files


def _resolve_shard_path(
    kb_root: Path,
    shard_ref: str,
    shards_map: dict[str, str] | None = None,
) -> Path:
    if shards_map and shard_ref in shards_map:
        mapped = shards_map[shard_ref]
        if mapped.startswith("knowledge/"):
            mapped = mapped[len("knowledge/") :]
        cand = kb_root / mapped
        if cand.exists():
            return cand

    ref = Path(shard_ref)
    if ref.is_absolute():
        return ref
    if shard_ref.startswith("knowledge/"):
        cand = kb_root / shard_ref[len("knowledge/") :]
        if cand.exists():
            return cand
    direct = kb_root / ref
    if direct.exists():
        return direct

    fname = ref.name if ref.name.endswith(".json") else f"{ref.name}.json"
    for folder in ("experiences", "shards"):
        cand = kb_root / folder / fname
        if cand.exists():
            return cand
    return kb_root / "experiences" / fname


def _shard_key_from_path(shard_path: Path) -> str:
    return shard_path.stem


def _index_entry_from_record(record: dict[str, Any], shard_key: str) -> dict[str, Any]:
    return {
        "id": record.get("id", ""),
        "shard": shard_key,
        "title": record.get("title", ""),
        "project": record.get("project", ""),
        "category": record.get("category", ""),
        "status": record.get("status", "UNVERIFIED"),
        "tags": record.get("tags", []),
        "file_paths": record.get("file_paths", []),
        "last_verified": record.get("last_verified", ""),
        "superseded_by": record.get("superseded_by"),
    }


def rebuild_index(kb_root: Path) -> dict[str, Any]:
    """Rebuild `index.json` atomically from all files in `knowledge/experiences/*.json` (and `shards/`)."""
    index_path = kb_root / "index.json"
    existing_meta: dict[str, Any] = {}
    if index_path.exists():
        try:
            loaded = _read_json(index_path)
            if isinstance(loaded, dict):
                existing_meta = {
                    k: v
                    for k, v in loaded.items()
                    if k not in ("entries", "records", "items", "shards", "total_records", "updated_at")
                }
        except Exception:
            existing_meta = {}

    shards_map: dict[str, str] = {}
    entries: list[dict[str, Any]] = []
    for shard_file in _all_shard_files(kb_root):
        shard_data = _read_json(shard_file)
        records, _ = _extract_shard_records(shard_data)
        shard_key = _shard_key_from_path(shard_file)
        rel = shard_file.relative_to(kb_root).as_posix()
        shards_map[shard_key] = f"knowledge/{rel}"
        for rec in records:
            entries.append(_index_entry_from_record(rec, shard_key))

    entries.sort(key=lambda e: str(e.get("id", "")))
    new_index = {
        "schema_version": existing_meta.get("schema_version", "1.0"),
        **existing_meta,
        "updated_at": _utc_today(),
        "shards": shards_map,
        "entries": entries,
    }
    atomic_write_json(index_path, new_index)
    return new_index


def validate_experience_record(record: Any) -> list[str]:
    """Validate an experience record against the required schema."""
    errors: list[str] = []
    if not isinstance(record, dict):
        return ["Record must be a JSON object"]

    for field in REQUIRED_EXPERIENCE_FIELDS:
        if field not in record:
            errors.append(f"Missing required field: '{field}'")

    status = record.get("status")
    if status not in VALID_STATUSES:
        errors.append(f"Invalid status '{status}'; must be one of {sorted(VALID_STATUSES)}")

    confidence = record.get("confidence")
    if confidence is not None and (
        not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not (0.0 <= float(confidence) <= 1.0)
    ):
        errors.append("Field 'confidence' must be a number between 0.0 and 1.0")

    for list_field in (
        "file_paths",
        "symptoms",
        "failed_approaches",
        "working_commands",
        "preconditions",
        "source_refs",
        "tags",
    ):
        val = record.get(list_field)
        if val is not None and not isinstance(val, list):
            errors.append(f"Field '{list_field}' must be a list")

    return errors


def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    raw_words = re.findall(r"[A-Za-z0-9_.-]+", text.lower())
    tokens: list[str] = []
    for w in raw_words:
        tokens.append(w)
        for sub in re.split(r"[_.-]+", w):
            if sub and sub != w:
                tokens.append(sub)
    # Preserve order, deduplicate.
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _score_index_entry(
    entry: dict[str, Any],
    *,
    query: str | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    category: str | None = None,
    component: str | None = None,
) -> float:
    score = 0.0
    entry_id = str(entry.get("id", "")).lower()
    entry_title = str(entry.get("title", "")).lower()
    entry_project = str(entry.get("project", "")).lower()
    entry_component = str(entry.get("component", "")).lower()
    entry_category = str(entry.get("category", "")).lower()
    entry_sig = str(entry.get("error_signature", "")).lower()
    entry_tags = [str(t).lower() for t in entry.get("tags", [])]
    entry_files = [str(f).lower() for f in entry.get("file_paths", [])]

    if project:
        p_low = project.lower()
        if entry_project == p_low:
            score += 5.0
        elif entry_project in ("shared", "cross-repo", "all", "artfolio"):
            score += 2.0

    if category and entry_category == category.lower():
        score += 6.0

    if component and component.lower() in entry_component:
        score += 6.0

    if tags:
        req_tags = {t.strip().lower() for t in tags if t.strip()}
        matched_tags = req_tags & set(entry_tags)
        score += 4.0 * len(matched_tags)

    if query:
        q_low = query.strip().lower()
        q_tokens = _tokenize(query)
        if q_low == entry_id:
            score += 20.0
        elif q_low in entry_id:
            score += 10.0

        if q_low and q_low in entry_sig:
            score += 12.0
        if q_low and q_low in entry_title:
            score += 8.0

        for tok in q_tokens:
            if len(tok) < 2:
                continue
            if tok in entry_id:
                score += 6.0
            if tok in entry_sig:
                score += 5.0
            if tok in entry_title:
                score += 4.0
            if tok in entry_component:
                score += 3.0
            if any(tok in t for t in entry_tags):
                score += 3.5
            if any(tok in f for f in entry_files):
                score += 2.5
            if tok in entry_category:
                score += 2.0
            if tok in entry_project:
                score += 1.5

    return score


def recall_records(
    kb_root: Path,
    *,
    query: str | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    category: str | None = None,
    component: str | None = None,
    include_obsolete: bool = False,
    max_results: int = 5,
) -> dict[str, Any]:
    """Selectively recall records via `index.json` first, then load only matched shard records."""
    index_path = kb_root / "index.json"
    if not index_path.exists():
        return {
            "results": [],
            "metrics": {
                "index_bytes": 0,
                "loaded_shard_bytes": 0,
                "loaded_shard_records": 0,
                "total_records_in_index": 0,
                "matched_count": 0,
            },
        }

    index_bytes = index_path.stat().st_size
    index_data = _read_json(index_path)
    shards_map = index_data.get("shards", {}) if isinstance(index_data, dict) else {}
    if not isinstance(shards_map, dict):
        shards_map = {}
    entries = _extract_index_entries(index_data)
    total_in_index = len(entries)

    has_filter = any([query, tags, category, component])
    scored: list[tuple[float, dict[str, Any]]] = []

    for entry in entries:
        status = str(entry.get("status", "UNVERIFIED")).upper()
        if status == "OBSOLETE" and not include_obsolete:
            continue

        if category and str(entry.get("category", "")).lower() != category.lower():
            continue
        if component and entry.get("component") and component.lower() not in str(entry.get("component", "")).lower():
            continue
        if project:
            ep = str(entry.get("project", "")).lower()
            if ep != project.lower() and ep not in ("shared", "cross-repo", "all", "artfolio"):
                continue

        sc = _score_index_entry(
            entry,
            query=query,
            tags=tags,
            project=project,
            category=category,
            component=component,
        )

        if has_filter:
            if query or tags:
                if sc <= 0.0:
                    continue
        else:
            # No query/tags: rank verified, high-confidence records first.
            sc += (2.0 if status == "VERIFIED" else 0.0) + float(entry.get("confidence", 0.0))

        # Slight boost for VERIFIED over UNVERIFIED when scores tie.
        if status == "VERIFIED":
            sc += 0.5
        elif status == "OBSOLETE":
            sc -= 0.25

        scored.append((sc, entry))

    scored.sort(key=lambda pair: (-pair[0], -float(pair[1].get("confidence", 0.0)), str(pair[1].get("id", ""))))
    top_entries = [entry for _, entry in scored[: max(0, max_results)]]

    # Group by shard file so each required shard is read at most once.
    needed_by_shard: dict[Path, list[str]] = {}
    for entry in top_entries:
        shard_ref = str(entry.get("shard", ""))
        if not shard_ref:
            continue
        shard_path = _resolve_shard_path(kb_root, shard_ref, shards_map=shards_map)
        needed_by_shard.setdefault(shard_path, []).append(str(entry.get("id", "")))

    loaded_records_by_id: dict[str, dict[str, Any]] = {}
    loaded_shard_bytes = 0
    for shard_path, _ids in needed_by_shard.items():
        if not shard_path.exists():
            continue
        loaded_shard_bytes += shard_path.stat().st_size
        shard_data = _read_json(shard_path)
        records, _ = _extract_shard_records(shard_data)
        id_set = set(_ids)
        for rec in records:
            rid = str(rec.get("id", ""))
            if rid in id_set:
                loaded_records_by_id[rid] = rec

    results: list[dict[str, Any]] = []
    for entry in top_entries:
        rid = str(entry.get("id", ""))
        rec = dict(loaded_records_by_id.get(rid, entry))
        if str(rec.get("status", "")).upper() == "OBSOLETE":
            rec["obsolete_warning"] = "OBSOLETE — DO NOT AUTO-APPLY"
        results.append(rec)

    return {
        "results": results,
        "metrics": {
            "index_bytes": index_bytes,
            "loaded_shard_bytes": loaded_shard_bytes,
            "loaded_shard_records": len(results),
            "total_records_in_index": total_in_index,
            "matched_count": len(scored),
        },
    }


def _git_info(cwd: Path) -> tuple[str | None, str | None]:
    if not cwd.exists():
        return None, None
    try:
        top = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        branch = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        repo_root = top.stdout.strip() if top.returncode == 0 else None
        branch_name = branch.stdout.strip() if branch.returncode == 0 else None
        return repo_root, branch_name
    except Exception:
        return None, None


def _iter_project_map(pm_data: Any) -> list[dict[str, Any]]:
    if isinstance(pm_data, dict):
        for key in ("repositories", "projects"):
            projects = pm_data.get(key)
            if isinstance(projects, list):
                return [p for p in projects if isinstance(p, dict)]
            if isinstance(projects, dict):
                out = []
                for k, v in projects.items():
                    if isinstance(v, dict):
                        out.append({"name": k, **v})
                return out
    if isinstance(pm_data, list):
        return [p for p in pm_data if isinstance(p, dict)]
    return []


def _project_paths(proj_entry: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("path", "repo_path", "local_path", "root"):
        val = proj_entry.get(key)
        if isinstance(val, str) and val:
            paths.append(val)
    for key in ("paths", "repo_paths", "local_paths"):
        val = proj_entry.get(key)
        if isinstance(val, list):
            paths.extend(str(x) for x in val if x)
    return paths


def _detect_project_from_cwd(cwd: Path, repo_root: str | None, pm_entries: list[dict[str, Any]]) -> str | None:
    candidates = [str(cwd.resolve())]
    if repo_root:
        candidates.append(str(Path(repo_root).resolve()))

    for proj in pm_entries:
        name = str(proj.get("id") or proj.get("name") or "")
        for p in _project_paths(proj):
            resolved_p = str(Path(p).expanduser().resolve())
            for cand in candidates:
                if cand == resolved_p or cand.startswith(resolved_p + os.sep):
                    return name
    # Fallback by directory basename
    base = Path(repo_root or cwd).name
    for proj in pm_entries:
        name = str(proj.get("id") or proj.get("name") or "")
        if name and (name == base or base in name):
            return name
    return base or None


def _extract_preferences(pref_data: Any) -> list[dict[str, Any]]:
    if isinstance(pref_data, list):
        return [p for p in pref_data if isinstance(p, dict)]
    if isinstance(pref_data, dict):
        for key in ("preferences", "items", "rules", "entries"):
            val = pref_data.get(key)
            if isinstance(val, list):
                return [p for p in val if isinstance(p, dict)]
    return []


def run_preflight(
    kb_root: Path,
    *,
    cwd: Path,
    project: str | None = None,
    task: str | None = None,
) -> dict[str, Any]:
    """Run preflight context recovery, mismatch detection, preference filtering, and recall."""
    repo_root, branch = _git_info(cwd)

    pm_path = kb_root / "project-map.json"
    pm_entries = _iter_project_map(_read_json(pm_path)) if pm_path.exists() else []
    detected_project = _detect_project_from_cwd(cwd, repo_root, pm_entries)

    warnings: list[str] = []
    effective_project = project or detected_project

    if project and detected_project and project.lower() != detected_project.lower():
        warnings.append(
            f"DIRECTORY_MISMATCH: --project '{project}' does not match current directory project '{detected_project}' ({repo_root or cwd})."
        )

    if task and detected_project:
        t_low = task.lower()
        dp_low = detected_project.lower()
        mentions_reels_v3 = any(
            kw in t_low for kw in ("artfolio-reels-v3", "artfolio-reels", "remotion", "documentary reel", "v3 reel")
        )
        mentions_art_bot = any(
            kw in t_low for kw in ("instagram-art-bot-push", "feed_queue", "carousel", "reel_handoff")
        )
        if mentions_reels_v3 and "art-bot" in dp_low and "remotion" not in t_low and "handoff" not in t_low:
            warnings.append(
                f"DIRECTORY_MISMATCH: Task appears to target Remotion/artfolio-reels-v3 while cwd is '{detected_project}'."
            )
        elif mentions_reels_v3 and "art-bot" in dp_low and ("artfolio-reels-v3" in t_low or "documentary" in t_low):
            warnings.append(
                f"DIRECTORY_MISMATCH: Task mentions artfolio-reels-v3/documentary while cwd is '{detected_project}'."
            )
        elif mentions_art_bot and "reels" in dp_low and "handoff" not in t_low:
            warnings.append(
                f"DIRECTORY_MISMATCH: Task appears to target instagram-art-bot-push while cwd is '{detected_project}'."
            )

    # Filter active preferences
    pref_path = kb_root / "preferences.json"
    all_prefs = _extract_preferences(_read_json(pref_path)) if pref_path.exists() else []
    active_prefs: list[dict[str, Any]] = []
    task_tokens = set(_tokenize(task or ""))
    for pref in all_prefs:
        status = str(pref.get("status", "ACTIVE")).upper()
        if status in ("OBSOLETE", "DISABLED", "INACTIVE"):
            continue
        pref_scope = str(pref.get("project") or pref.get("scope") or "all").lower()
        pref_projects = [str(x).lower() for x in pref.get("projects", [])]
        matches_proj = effective_project and (
            pref_scope == effective_project.lower() or effective_project.lower() in pref_projects
        )
        pref_text = " ".join(
            [
                str(pref.get("title", "")),
                str(pref.get("rule", "")),
                str(pref.get("description", "")),
                " ".join(str(t) for t in pref.get("tags", [])),
                " ".join(str(t) for t in pref.get("trigger_keywords", [])),
            ]
        ).lower()
        is_global = pref_scope in (
            "all",
            "all-viewer-content",
            "global",
            "shared",
            "artfolio",
            "creative",
            "reels",
        )
        matches_task = bool(task_tokens & set(_tokenize(pref_text)))
        if is_global or matches_proj or matches_task or not task:
            active_prefs.append(pref)

    # Top-3 matching experiences
    recall_res = recall_records(
        kb_root,
        query=task,
        project=effective_project if not task else None,
        include_obsolete=False,
        max_results=3,
    )

    # Active checkpoints
    cp_dir = kb_root / "checkpoints"
    checkpoints: list[dict[str, Any]] = []
    if cp_dir.is_dir():
        for cp_file in sorted(cp_dir.glob("*.json")):
            try:
                cp_data = _read_json(cp_file)
                if isinstance(cp_data, dict):
                    checkpoints.append(cp_data)
            except Exception:
                continue

    return {
        "cwd": str(cwd),
        "repo_root": repo_root,
        "git_branch": branch,
        "detected_project": detected_project,
        "effective_project": effective_project,
        "warnings": warnings,
        "active_preferences": active_prefs,
        "top_experiences": recall_res["results"],
        "recall_metrics": recall_res["metrics"],
        "active_checkpoints": checkpoints,
    }


def _choose_shard_name(record: dict[str, Any], explicit_shard: str | None = None) -> str:
    if explicit_shard:
        name = Path(explicit_shard).name
        return name if name.endswith(".json") else f"{name}.json"
    proj = re.sub(r"[^a-z0-9-]+", "-", str(record.get("project", "general")).lower()).strip("-")
    return f"{proj or 'general'}.json"


def _merge_record_into_shard(
    kb_root: Path,
    record: dict[str, Any],
    *,
    explicit_shard: str | None = None,
) -> tuple[str, Path]:
    """Insert or deduplicate `record` into a shard file. Returns (action, shard_path)."""
    shards_dir = kb_root / "experiences"
    if not shards_dir.is_dir() and (kb_root / "shards").is_dir():
        shards_dir = kb_root / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)

    rec_id = str(record.get("id", ""))
    rec_comp = str(record.get("component", "")).strip().lower()
    rec_sig = str(record.get("error_signature", "")).strip().lower()

    # Search existing shards for duplicate by id or (component, error_signature).
    for shard_file in _all_shard_files(kb_root):
        shard_data = _read_json(shard_file)
        records, container_key = _extract_shard_records(shard_data)
        for idx, existing in enumerate(records):
            same_id = rec_id and str(existing.get("id", "")) == rec_id
            same_sig = (
                bool(rec_comp)
                and bool(rec_sig)
                and str(existing.get("component", "")).strip().lower() == rec_comp
                and str(existing.get("error_signature", "")).strip().lower() == rec_sig
            )
            if same_id or same_sig:
                merged = dict(existing)
                merged["occurrences"] = int(existing.get("occurrences", 1)) + 1
                merged["last_verified"] = record.get("last_verified") or _utc_today()

                for list_key in ("source_refs", "tags", "file_paths", "working_commands"):
                    old_list = list(existing.get(list_key, []))
                    for item in record.get(list_key, []):
                        if item not in old_list:
                            old_list.append(item)
                    merged[list_key] = old_list

                if record.get("verified_solution"):
                    merged["verified_solution"] = record["verified_solution"]
                if record.get("test_results"):
                    merged["test_results"] = record["test_results"]
                if record.get("confidence") is not None:
                    merged["confidence"] = max(float(existing.get("confidence", 0.0)), float(record["confidence"]))
                if record.get("status"):
                    merged["status"] = record["status"]

                records[idx] = merged
                _write_shard_container(shard_file, shard_data, records, container_key)
                return "deduplicated", shard_file

    # New record
    target_name = _choose_shard_name(record, explicit_shard)
    target_path = shards_dir / target_name
    if target_path.exists():
        shard_data = _read_json(target_path)
        records, container_key = _extract_shard_records(shard_data)
    else:
        shard_data = {"schema_version": "1.0", "shard": target_name, "records": []}
        records, container_key = [], "records"

    new_rec = dict(record)
    new_rec.setdefault("occurrences", 1)
    records.append(new_rec)
    _write_shard_container(target_path, shard_data, records, container_key)
    return "inserted", target_path


def _write_shard_container(
    shard_path: Path,
    original_data: Any,
    records: list[dict[str, Any]],
    container_key: str,
) -> None:
    if container_key == "__list__":
        atomic_write_json(shard_path, records)
    elif isinstance(original_data, dict):
        updated = dict(original_data)
        updated[container_key] = records
        atomic_write_json(shard_path, updated)
    else:
        atomic_write_json(
            shard_path,
            {"schema_version": "1.0", "shard": shard_path.name, "records": records},
        )


def cmd_record(args: argparse.Namespace) -> int:
    kb_root = Path(args.kb_root).resolve()
    rec_path = Path(args.file)
    record = _read_json(rec_path)

    errors = validate_experience_record(record)
    if errors:
        print(json.dumps({"ok": False, "errors": errors}, indent=2), file=sys.stderr)
        return 1

    findings = security_guard.scan_payload(record)
    if findings:
        print(
            json.dumps({"ok": False, "error": "security_guard blocked record", "findings": findings}, indent=2),
            file=sys.stderr,
        )
        return 1

    action, shard_path = _merge_record_into_shard(kb_root, record, explicit_shard=args.shard)
    index_data = rebuild_index(kb_root)
    print(
        json.dumps(
            {
                "ok": True,
                "action": action,
                "id": record["id"],
                "shard": shard_path.relative_to(kb_root).as_posix(),
                "total_records": len(index_data["entries"]),
            },
            indent=2,
        )
    )
    return 0


def cmd_propose(args: argparse.Namespace) -> int:
    kb_root = Path(args.kb_root).resolve()
    record = _read_json(Path(args.file))

    errors = validate_experience_record(record)
    if errors:
        print(json.dumps({"ok": False, "errors": errors}, indent=2), file=sys.stderr)
        return 1

    findings = security_guard.scan_payload(record)
    if findings:
        print(
            json.dumps({"ok": False, "error": "security_guard blocked proposal", "findings": findings}, indent=2),
            file=sys.stderr,
        )
        return 1

    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short_id = uuid.uuid4().hex[:8]
    safe_agent = re.sub(r"[^A-Za-z0-9_-]+", "-", args.agent_id).strip("-") or "agent"
    proposals_dir = kb_root / "proposals"
    proposals_dir.mkdir(parents=True, exist_ok=True)
    proposal_path = proposals_dir / f"{safe_agent}-{ts}-{short_id}.json"
    atomic_write_json(proposal_path, record)

    print(json.dumps({"ok": True, "proposal_path": str(proposal_path), "id": record["id"]}, indent=2))
    return 0


def cmd_merge(args: argparse.Namespace) -> int:
    kb_root = Path(args.kb_root).resolve()
    proposals_dir = Path(args.proposals_dir).resolve() if args.proposals_dir else (kb_root / "proposals")
    archive_dir = kb_root / "archive" / "merged-proposals"

    merged_count = 0
    deduplicated_count = 0
    rejected: list[dict[str, Any]] = []

    if proposals_dir.is_dir():
        for prop_file in sorted(proposals_dir.glob("*.json")):
            try:
                record = _read_json(prop_file)
            except Exception as exc:
                rejected.append({"file": prop_file.name, "reason": f"invalid JSON: {exc}"})
                continue

            errors = validate_experience_record(record)
            if errors:
                rejected.append({"file": prop_file.name, "reason": "; ".join(errors)})
                continue

            findings = security_guard.scan_payload(record)
            if findings:
                rejected.append({"file": prop_file.name, "reason": "security_guard violation", "findings": findings})
                continue

            action, _ = _merge_record_into_shard(kb_root, record)
            if action == "inserted":
                merged_count += 1
            else:
                deduplicated_count += 1

            if args.clean:
                prop_file.unlink()
            else:
                archive_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(prop_file), str(archive_dir / prop_file.name))

    index_data = rebuild_index(kb_root)
    print(
        json.dumps(
            {
                "ok": True,
                "merged": merged_count,
                "deduplicated": deduplicated_count,
                "rejected": rejected,
                "total_records": len(index_data["entries"]),
            },
            indent=2,
        )
    )
    return 0


def cmd_mark_status(args: argparse.Namespace) -> int:
    kb_root = Path(args.kb_root).resolve()
    shard_files = _all_shard_files(kb_root)
    if not shard_files:
        print(json.dumps({"ok": False, "error": "no shard files found"}), file=sys.stderr)
        return 1

    for shard_file in shard_files:
        shard_data = _read_json(shard_file)
        records, container_key = _extract_shard_records(shard_data)
        for idx, rec in enumerate(records):
            if str(rec.get("id", "")) == args.id:
                updated = dict(rec)
                updated["status"] = args.status
                updated["last_verified"] = _utc_today()
                if args.superseded_by:
                    updated["superseded_by"] = args.superseded_by
                if args.reason:
                    updated["obsolete_reason"] = args.reason
                records[idx] = updated
                _write_shard_container(shard_file, shard_data, records, container_key)
                rebuild_index(kb_root)
                print(json.dumps({"ok": True, "id": args.id, "status": args.status}, indent=2))
                return 0

    print(json.dumps({"ok": False, "error": f"Record '{args.id}' not found"}), file=sys.stderr)
    return 1


def cmd_checkpoint(args: argparse.Namespace) -> int:
    kb_root = Path(args.kb_root).resolve()
    cp_dir = kb_root / "checkpoints"

    if args.cp_action == "save":
        if not args.task_id:
            print(json.dumps({"ok": False, "error": "--task-id is required"}), file=sys.stderr)
            return 1
        payload = {
            "task_id": args.task_id,
            "project": args.project or "",
            "summary": args.summary or "",
            "next_steps": args.next_steps or [],
            "saved_at": _utc_now_iso(),
        }
        findings = security_guard.scan_payload(payload)
        if findings:
            print(
                json.dumps({"ok": False, "error": "security_guard blocked checkpoint", "findings": findings}, indent=2),
                file=sys.stderr,
            )
            return 1
        cp_path = cp_dir / f"{args.task_id}.json"
        atomic_write_json(cp_path, payload)
        print(json.dumps({"ok": True, "checkpoint_path": str(cp_path), "checkpoint": payload}, indent=2))
        return 0

    if args.cp_action == "show":
        if args.task_id:
            cp_path = cp_dir / f"{args.task_id}.json"
            if not cp_path.exists():
                print(json.dumps({"ok": False, "error": f"Checkpoint '{args.task_id}' not found"}), file=sys.stderr)
                return 1
            print(json.dumps(_read_json(cp_path), indent=2))
            return 0
        all_cps = []
        if cp_dir.is_dir():
            for f in sorted(cp_dir.glob("*.json")):
                all_cps.append(_read_json(f))
        print(json.dumps({"checkpoints": all_cps}, indent=2))
        return 0

    if args.cp_action == "clear":
        if not args.task_id:
            print(json.dumps({"ok": False, "error": "--task-id is required"}), file=sys.stderr)
            return 1
        cp_path = cp_dir / f"{args.task_id}.json"
        removed = False
        if cp_path.exists():
            cp_path.unlink()
            removed = True
        print(json.dumps({"ok": True, "task_id": args.task_id, "removed": removed}, indent=2))
        return 0

    return 1


def validate_kb(kb_root: Path, *, strict: bool = False, check_paths: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    security_findings: list[dict[str, Any]] = []

    pm_path = kb_root / "project-map.json"
    if not pm_path.exists():
        errors.append("Missing project-map.json")
    else:
        pm_data = _read_json(pm_path)
        security_findings.extend(security_guard.scan_payload(pm_data))
        pm_entries = _iter_project_map(pm_data)
        if not pm_entries:
            errors.append("project-map.json contains no projects")
        if check_paths:
            for proj in pm_entries:
                for p in _project_paths(proj):
                    if not Path(p).expanduser().exists():
                        msg = f"project-map.json path does not exist: {p}"
                        if strict:
                            errors.append(msg)
                        else:
                            warnings.append(msg)

    pref_path = kb_root / "preferences.json"
    if not pref_path.exists():
        errors.append("Missing preferences.json")
    else:
        pref_data = _read_json(pref_path)
        security_findings.extend(security_guard.scan_payload(pref_data))
        if not _extract_preferences(pref_data):
            errors.append("preferences.json contains no preference items")

    index_path = kb_root / "index.json"
    index_entries: list[dict[str, Any]] = []
    shards_map: dict[str, str] = {}
    if not index_path.exists():
        errors.append("Missing index.json")
    else:
        idx_data = _read_json(index_path)
        security_findings.extend(security_guard.scan_payload(idx_data))
        index_entries = _extract_index_entries(idx_data)
        if isinstance(idx_data, dict) and isinstance(idx_data.get("shards"), dict):
            shards_map = idx_data["shards"]

    shard_files = _all_shard_files(kb_root)
    shard_records_by_id: dict[str, tuple[dict[str, Any], Path]] = {}
    if not shard_files:
        errors.append("Missing experiences/ or shards/ directory with shard files")
    else:
        for shard_file in shard_files:
            shard_data = _read_json(shard_file)
            security_findings.extend(security_guard.scan_payload(shard_data))
            records, _ = _extract_shard_records(shard_data)
            for rec in records:
                for err in validate_experience_record(rec):
                    errors.append(f"{shard_file.name} ({rec.get('id', '?')}): {err}")
                rid = str(rec.get("id", ""))
                if rid in shard_records_by_id:
                    errors.append(f"Duplicate record id '{rid}' across shards")
                shard_records_by_id[rid] = (rec, shard_file)

    # Index parity check
    index_by_id = {str(e.get("id", "")): e for e in index_entries}
    for rid, (rec, shard_file) in shard_records_by_id.items():
        if rid not in index_by_id:
            errors.append(f"Record '{rid}' in {shard_file.name} missing from index.json")
        else:
            ie = index_by_id[rid]
            if ie.get("status") != rec.get("status"):
                errors.append(f"Status mismatch for '{rid}': index={ie.get('status')} vs shard={rec.get('status')}")
            resolved = _resolve_shard_path(kb_root, str(ie.get("shard", "")), shards_map=shards_map)
            if resolved.resolve() != shard_file.resolve():
                errors.append(f"Shard path mismatch for '{rid}': index={ie.get('shard')} vs actual={shard_file.name}")

    for rid in index_by_id:
        if rid not in shard_records_by_id:
            errors.append(f"Index entry '{rid}' has no corresponding shard record")

    if security_findings:
        errors.append(f"Security guard detected {len(security_findings)} finding(s) in knowledge JSONs")

    ok = len(errors) == 0 and (not strict or len(warnings) == 0)
    return {
        "ok": ok,
        "total_shard_records": len(shard_records_by_id),
        "total_index_entries": len(index_entries),
        "errors": errors,
        "warnings": warnings,
        "security_findings": security_findings,
    }


def _estimate_tokens(byte_count: int) -> int:
    return max(1, byte_count // 4) if byte_count > 0 else 0


def _measure_recall_vs_full(kb_root: Path, query: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = recall_records(kb_root, query=query, max_results=5)
    selective_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    full_bytes = 0
    full_records = 0
    for sf in _all_shard_files(kb_root):
        full_bytes += sf.stat().st_size
        recs, _ = _extract_shard_records(_read_json(sf))
        full_records += len(recs)
    full_ms = (time.perf_counter() - t1) * 1000.0

    selective_bytes = res["metrics"]["index_bytes"] + res["metrics"]["loaded_shard_bytes"]
    # Estimate payload bytes actually returned to agent context
    returned_bytes = len(json.dumps(res["results"], ensure_ascii=False).encode("utf-8"))
    savings_pct = round((1.0 - (returned_bytes / full_bytes)) * 100.0, 2) if full_bytes > 0 else 0.0

    return {
        "query": query,
        "selective_latency_ms": round(selective_ms, 3),
        "full_load_latency_ms": round(full_ms, 3),
        "selective_loaded_records": res["metrics"]["loaded_shard_records"],
        "full_archive_records": full_records,
        "index_bytes": res["metrics"]["index_bytes"],
        "selective_disk_bytes": selective_bytes,
        "selective_returned_bytes": returned_bytes,
        "full_archive_bytes": full_bytes,
        "selective_estimated_tokens": _estimate_tokens(returned_bytes),
        "full_archive_estimated_tokens": _estimate_tokens(full_bytes),
        "context_savings_percent": savings_pct,
    }


def run_benchmark(kb_root: Path, *, query: str = "calibration", synthetic_count: int = 0) -> dict[str, Any]:
    report: dict[str, Any] = {"live_kb": _measure_recall_vs_full(kb_root, query)}

    if synthetic_count > 0:
        with tempfile.TemporaryDirectory() as tmpdir:
            syn_root = Path(tmpdir) / "knowledge"
            shards_dir = syn_root / "experiences"
            shards_dir.mkdir(parents=True, exist_ok=True)
            # Distribute across 10 shards so selective recall only touches relevant shard(s).
            per_shard: dict[str, list[dict[str, Any]]] = {}
            for i in range(synthetic_count):
                shard_idx = i % 10
                shard_name = f"shard-{shard_idx:02d}.json"
                is_target = i == 7
                rec = {
                    "id": f"EXP-SYN-{i:04d}",
                    "title": "Target calibration bar crop issue" if is_target else f"Synthetic issue number {i}",
                    "recorded_at": "2026-01-01T00:00:00Z",
                    "project": "artfolio-reels-v3" if is_target else f"proj-{shard_idx}",
                    "component": "artwork_crop" if is_target else f"comp_{shard_idx}",
                    "file_paths": [f"src/file_{i}.py"],
                    "task_type": "bugfix",
                    "category": "image-processing" if is_target else "general",
                    "symptoms": [f"Symptom detail {i} " + ("x" * 180)],
                    "error_signature": "SYN_TARGET_CALIBRATION_ERR" if is_target else f"SYN_ERR_{i:04d}",
                    "root_cause": f"Root cause explanation {i} " + ("y" * 200),
                    "failed_approaches": ["Attempt A", "Attempt B"],
                    "verified_solution": f"Verified solution {i} " + ("z" * 200),
                    "working_commands": [f"pytest tests/test_{i}.py"],
                    "preconditions": ["Python 3.13"],
                    "dependency_versions": {"python": "3.13"},
                    "verification_method": "pytest",
                    "test_results": "1 passed",
                    "source_refs": [f"src/file_{i}.py:10"],
                    "preventive_control": "unit test",
                    "regression_test": f"tests/test_{i}.py",
                    "confidence": 0.95,
                    "last_verified": "2026-01-01",
                    "status": "VERIFIED",
                    "tags": ["calibration", "target"] if is_target else [f"tag_{shard_idx}", "synthetic"],
                }
                per_shard.setdefault(shard_name, []).append(rec)

            for sname, recs in per_shard.items():
                atomic_write_json(shards_dir / sname, {"schema_version": "1.0", "shard": sname, "records": recs})
            rebuild_index(syn_root)
            report["synthetic_kb"] = _measure_recall_vs_full(syn_root, "SYN_TARGET_CALIBRATION_ERR")

    return report


def _format_output(data: Any, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(data, indent=2, ensure_ascii=False)
    # Human-readable text summary
    if isinstance(data, dict) and "results" in data:
        lines = [f"Recalled {len(data['results'])} record(s) (index={data['metrics']['total_records_in_index']}):"]
        for r in data["results"]:
            warn = f" [{r['obsolete_warning']}]" if r.get("obsolete_warning") else ""
            lines.append(f"- {r.get('id')} ({r.get('status')}){warn}: {r.get('title')}")
        return "\n".join(lines)
    return json.dumps(data, indent=2, ensure_ascii=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cl_cli.py", description="Artfolio Continuous Learning CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    # recall
    p_recall = sub.add_parser("recall", help="Selectively recall experiences via index.json")
    p_recall.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_recall.add_argument("--project", default=None)
    p_recall.add_argument("--query", default=None)
    p_recall.add_argument("--tags", default=None)
    p_recall.add_argument("--category", default=None)
    p_recall.add_argument("--component", default=None)
    p_recall.add_argument("--include-obsolete", action="store_true")
    p_recall.add_argument("--max-results", type=int, default=5)
    p_recall.add_argument("--format", choices=("json", "text"), default="json")

    # preflight
    p_pre = sub.add_parser("preflight", help="Run preflight project, preference, and checkpoint checks")
    p_pre.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_pre.add_argument("--cwd", default=".")
    p_pre.add_argument("--project", default=None)
    p_pre.add_argument("--task", default=None)
    p_pre.add_argument("--format", choices=("json", "text"), default="json")

    # record
    p_rec = sub.add_parser("record", help="Validate, security-scan, deduplicate, and record an experience")
    p_rec.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_rec.add_argument("--file", required=True)
    p_rec.add_argument("--shard", default=None)

    # propose
    p_prop = sub.add_parser("propose", help="Write an isolated subagent proposal")
    p_prop.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_prop.add_argument("--agent-id", required=True)
    p_prop.add_argument("--file", required=True)

    # merge
    p_merge = sub.add_parser("merge", help="Validate and merge pending proposals into shards")
    p_merge.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_merge.add_argument("--proposals-dir", default=None)
    p_merge.add_argument("--clean", action="store_true")

    # mark-status
    p_ms = sub.add_parser("mark-status", help="Update an experience status and sync index.json")
    p_ms.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_ms.add_argument("--id", required=True)
    p_ms.add_argument("--status", required=True, choices=sorted(VALID_STATUSES))
    p_ms.add_argument("--superseded-by", default=None)
    p_ms.add_argument("--reason", default=None)

    # checkpoint
    p_cp = sub.add_parser("checkpoint", help="Manage session checkpoints")
    p_cp.add_argument("cp_action", choices=("save", "show", "clear"))
    p_cp.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_cp.add_argument("--task-id", default=None)
    p_cp.add_argument("--project", default="")
    p_cp.add_argument("--summary", default="")
    p_cp.add_argument("--next-steps", nargs="*", default=[])

    # validate
    p_val = sub.add_parser("validate", help="Validate KB schemas, index parity, and security")
    p_val.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_val.add_argument("--strict", action="store_true")
    p_val.add_argument("--check-paths", action="store_true")
    p_val.add_argument("--format", choices=("json", "text"), default="json")

    # benchmark
    p_bench = sub.add_parser("benchmark", help="Benchmark selective recall vs full archive load")
    p_bench.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    p_bench.add_argument("--query", default="calibration")
    p_bench.add_argument("--synthetic-count", type=int, default=0)
    p_bench.add_argument("--format", choices=("json", "text"), default="json")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "recall":
        tags = [t.strip() for t in args.tags.split(",")] if args.tags else None
        out = recall_records(
            Path(args.kb_root).resolve(),
            query=args.query,
            tags=tags,
            project=args.project,
            category=args.category,
            component=args.component,
            include_obsolete=args.include_obsolete,
            max_results=args.max_results,
        )
        print(_format_output(out, args.format))
        return 0

    if args.command == "preflight":
        out = run_preflight(
            Path(args.kb_root).resolve(),
            cwd=Path(args.cwd).resolve(),
            project=args.project,
            task=args.task,
        )
        print(_format_output(out, args.format))
        return 0

    if args.command == "record":
        return cmd_record(args)

    if args.command == "propose":
        return cmd_propose(args)

    if args.command == "merge":
        return cmd_merge(args)

    if args.command == "mark-status":
        return cmd_mark_status(args)

    if args.command == "checkpoint":
        return cmd_checkpoint(args)

    if args.command == "validate":
        out = validate_kb(
            Path(args.kb_root).resolve(),
            strict=args.strict,
            check_paths=args.check_paths,
        )
        print(_format_output(out, args.format))
        return 0 if out["ok"] else 1

    if args.command == "benchmark":
        out = run_benchmark(
            Path(args.kb_root).resolve(),
            query=args.query,
            synthetic_count=args.synthetic_count,
        )
        print(_format_output(out, args.format))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
