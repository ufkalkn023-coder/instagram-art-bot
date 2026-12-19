#!/usr/bin/env python3
"""Claude spec writer CLI (design: docs/superpowers/specs/2026-12-14-claude-spec-writer-design.md).

  run      nightly job (launchd com.artfolio.spec-writer): plan from stock, prepare, Claude
           writer, code floor, Opus review, promote to data/autopilot/curated/auto, record to R2
  prepare  pick the next N topics (autopilot rotation) and write one brief per topic
  check    run the code floor on draft specs; --promote-to moves passing drafts on

No model call and no network beyond reading the R2 queue and publication history (both
read-only, Keychain credentials in this process only).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from collections.abc import Container
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autonomous_gate import GateContext  # noqa: E402
from src.spec_writer import (  # noqa: E402
    KEY_PATTERN,
    OWNER_ACTION_STATES,
    WORK_FIRST_GROUPS_PER_NIGHT,
    WORK_FIRST_MAX_PER_FIELD,
    WRITER_BATCH,
    attach_images,
    finish_work_first_draft,
    group_brief,
    build_brief,
    check_spec,
    classify_claude_run,
    fill_prompt,
    gate_drafts,
    is_packaged,
    pending_pinned_ids,
    pending_spec_count,
    pick_topics,
    promote_reviewed,
    record_run,
    skip_list_update,
    topics_to_skip,
    skipped_topics,
    taken_topics,
    topics_needed,
    web_allowlist,
    work_first_enabled,
)


def _paths(data_root: Path, args=None) -> dict[str, Path]:
    data = data_root / "data"
    return {
        "db": data / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3",
        "overlay": data / "autopilot" / "state" / "library_coverage.json",
        "state": data / "autopilot" / "state" / "rotation.json",
        "curated": data / "autopilot" / "curated",
        "briefs_root": data / "research_briefs",
        "runs": data / "autopilot" / "spec_runs",
        "skips": data / "autopilot" / "state" / "spec_writer_skips.json",
        "work_first_used": data / "autopilot" / "state" / "work_first_used.json",
        "studio": data / "studio",
        "skill": data_root / ".agents" / "skills" / "artfolio-carousel-editorial" / "SKILL.md",
        "pool_images": data / "pool" / "images",
        "image_cache": data_root / "output" / "image_cache",
        "pool": (getattr(args, "pool", None) or ROOT / "data" / "curatorial_topic_pool.json"),
        **({"overlay": args.overlay} if getattr(args, "overlay", None) else {}),
    }


def _pool(overlay: Path, pool_path: Path) -> list[dict]:
    """Rotation pool with the nightly coverage overlay; a missing overlay is an error here,
    because without it almost no topic is eligible and every draft would fail silently."""
    from scripts.refresh_library_coverage import load_overlay
    from src.curatorial_topics import load_topic_pool
    from src.library_coverage import apply_coverage_overlay

    overlay_topics = load_overlay(overlay)
    if not overlay_topics:
        raise SystemExit(f"coverage overlay unreadable or empty: {overlay}")
    return apply_coverage_overlay(load_topic_pool(pool_path), overlay_topics)


def _library(db: Path):
    import scripts.studio as studio
    from scripts.refresh_library_coverage import library_candidates_fn

    candidates, _ = library_candidates_fn(db)
    rows, error = studio._load_archive_candidates(db, cache_dirs=studio._resolve_cache_dirs(ROOT / "data" / "pool", None))
    if error:
        raise SystemExit(f"library unavailable: {error}")
    records = {str(r.get("canonical_id") or r.get("id")): r for r in rows if r.get("id")}
    return candidates, records


def _all_curated(curated_dir: Path) -> list[dict]:
    """Hand-written and auto specs (load_curated_specs already reads curated/auto)."""
    from src.autopilot import load_curated_specs

    return load_curated_specs(curated_dir)


def _blocked_ids(offline: bool) -> tuple[Container[str], set[str], str]:
    """(works the publisher refuses, queued works), read-only from R2.

    The first is the publisher's own block list: every work ever published and every work of an
    embargoed source. Only ``in`` works on it; a set operation would lose the embargo.
    """
    from src.history_tracker import ProtectedArtworkIds
    from src.publication_state import EMBARGOED_SOURCES

    if offline:
        return ProtectedArtworkIds((), EMBARGOED_SOURCES), set(), "offline: repetition not checked"
    from scripts.autopilot import _protected_ids, _r2_queue

    queue = _r2_queue()  # loads the Keychain credentials the block list needs too
    queued = set(queue.stock_status().get("excluded_artwork_ids") or [])
    return _protected_ids(), queued, "r2"


def _studio_used(paths: dict) -> set[str]:
    """Works of local draft and approved Studio packages, cover included: the set
    StudioService.generate() refuses, so a pinned spec must not name one of them."""
    from src.studio.service import manifest_artwork_ids

    return manifest_artwork_ids(paths["studio"]) if paths.get("studio") else set()


def _facts_fn(db: Path):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    def facts(cid: str):
        return [dict(r) for r in con.execute(
            "SELECT field, value, source, source_ref FROM artwork_facts WHERE canonical_id = ? "
            "AND verification_status NOT IN ('rejected', 'disputed') ORDER BY field, source", (cid,))]
    return facts


def _learning_planner(offline: bool, environ=None, *, load_model=None):
    """Learning selection planner for the topic plan, or None (flag off, the default; offline;
    or the Insights archive unreadable, which keeps today's plan and is reported on stderr)."""
    from src.learning_selection import learning_selection_enabled, load_archive_model, spec_planner

    if not learning_selection_enabled(environ):
        return None
    if offline:
        print("learning selection skipped: offline", file=sys.stderr)
        return None
    model, status = (load_model or load_archive_model)(datetime.now(timezone.utc))
    if model is None:
        print(f"learning selection skipped: {status}", file=sys.stderr)
        return None
    from src.learning_selection import active_slots, load_log

    planner = spec_planner(model, topics_by_id={}, context="spec_writer")
    planner.slot = active_slots(load_log(), "spec_writer")  # 25% across nights, not only per batch
    return planner


def prepare_briefs(paths: dict, count: int, out: Path, offline: bool) -> tuple[list[dict], str]:
    from src.research_briefs import load_brief
    from src.series_catalog import load_metadata

    pool = _pool(paths["overlay"], paths["pool"])
    state = json.loads(paths["state"].read_text(encoding="utf-8")) if paths["state"].is_file() else {}
    metadata = load_metadata()
    skips = json.loads(paths["skips"].read_text(encoding="utf-8")) if paths["skips"].is_file() else {}
    planner = _learning_planner(offline)
    topics = pick_topics(state, pool, count=count, curated=_all_curated(paths["curated"]),
                         exclude=skipped_topics(skips, datetime.now(timezone.utc)), artist_only=True,
                         rotation=tuple(metadata["rotation"]),
                         lane_topics={k: tuple(v) for k, v in (metadata.get("lane_topics") or {}).items()},
                         now=datetime.now(timezone.utc), planner=planner)
    if planner is not None:
        from src.learning_selection import append_log

        out.mkdir(parents=True, exist_ok=True)
        (out / "learning_selection.json").write_text(
            json.dumps({"summary": planner.summary(), "decisions": planner.decisions}, indent=1, ensure_ascii=False),
            encoding="utf-8")
        append_log(planner.decisions, now=datetime.now(timezone.utc), source="spec_writer")
    candidates, _ = _library(paths["db"])
    protected, queued, repetition = _blocked_ids(offline)
    queued |= _studio_used(paths)
    # Works pinned by a pending spec are not offered again (one pending spec per work).
    pending = set(pending_pinned_ids(_all_curated(paths["curated"]), state))
    facts = _facts_fn(paths["db"])
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for topic in topics:
        from src.curatorial_selector import _select_artworks_for_topic as select

        found = candidates(topic)
        result = select(dict(topic), candidates=list(found), min_works=1, target_works=40, download_images=False,
                        fetch_live=False, prefer_cached=False, validate_local_images=False)
        brief = build_brief(topic, result.selected, facts, research_brief=load_brief(topic, paths["briefs_root"]),
                            blocked_ids=queued | pending, protected_ids=protected)
        if len(brief["candidates"]) < brief["works_to_pick"][0]:
            continue
        attach_images(brief, out.parent / "images", local_image_fn(paths, offline))
        path = out / f"{topic['topic_id']}.json"
        path.write_text(json.dumps(brief, indent=1, ensure_ascii=False), encoding="utf-8")
        written.append({"topic_id": topic["topic_id"], "candidates": len(brief["candidates"])})
    return written, repetition


def local_image_fn(paths: dict, offline: bool):
    """A card -> local image path, through the selector's cache-or-download step (the same
    caches and museum download policy the Studio uses; no download when offline)."""
    from src.curatorial_selector import _ensure_cached_image_with_reason

    def local_image(card) -> Path | None:
        item = {"canonical_id": card.get("canonical_id"), "image_url": card.get("image_url")}
        ok, _ = _ensure_cached_image_with_reason(item, cache_dir=paths["pool_images"], allow_download=not offline,
                                                 cache_dirs=(paths["pool_images"], paths["image_cache"]))
        path = item.get("image_path") or item.get("local_path")
        return Path(path) if ok and path else None
    return local_image


def cmd_prepare(args) -> int:
    written, repetition = prepare_briefs(_paths(args.data_root, args), args.count, args.out, args.offline)
    print(json.dumps({"briefs": written, "repetition": repetition}, indent=1))
    return 0


def check_drafts(paths: dict, drafts: Path, promote_to: Path | None, offline: bool,
                 trusted_topics: dict | None = None) -> tuple[list[dict], str]:
    from src.research_briefs import brief_text_for_gate

    pool_by_id = {str(t["topic_id"]): t for t in _pool(paths["overlay"], paths["pool"])}
    _, records = _library(paths["db"])
    protected, queued, repetition = _blocked_ids(offline)
    queued |= _studio_used(paths)
    curated = _all_curated(paths["curated"])
    state = json.loads(paths["state"].read_text(encoding="utf-8")) if paths["state"].is_file() else {}
    taken = taken_topics(curated, state)
    owners = pending_pinned_ids(curated, state)
    results = []
    for path in sorted(drafts.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            results.append({"file": path.name, "failures": [f"invalid_json:{error}"]})
            continue
        if not isinstance(spec, dict):
            results.append({"file": path.name, "failures": ["invalid_shape"]})
            continue
        topic = pool_by_id.get(str(spec.get("topic_id"))) or (trusted_topics or {}).get(str(spec.get("topic_id"))) or {}
        ctx = GateContext(protected_ids=protected, queued_ids=frozenset(queued),
                          research_brief_text=brief_text_for_gate(topic, paths["briefs_root"]) if topic else "")
        failures = check_spec(spec, records=records, pool_by_id=pool_by_id, ctx=ctx, taken_topics=taken,
                              pending_owners=owners, trusted_topics=trusted_topics)
        if spec.get("key") != path.stem:
            failures.append("file_name_not_key")
        elif any((d / path.name).exists() for d in (paths["curated"], paths["curated"] / "auto")):
            failures.append("key_already_exists")
        results.append({"file": path.name, "failures": failures})
        if not failures:
            # A later draft of the same run may not reuse a work this one keeps.
            owners.update({str(w): str(spec.get("key")) for w in spec.get("pinned_ids") or []})
        if promote_to and not failures:
            promote_to.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), promote_to / path.name)
            taken.add(str(spec.get("topic_id")))
    return results, repetition


def check_pending(paths: dict, offline: bool) -> tuple[list[dict], str]:
    """Run the code floor with this checkout's rules on every pending curated spec.

    Owner decision 2026-12-18: run it from a PR's worktree against the production data
    (``--data-root``) before merging, so a rule change that would fail specs already waiting
    in the queue shows up before the autopilot meets it. Read-only; a spec's own key and topic
    do not count against it.
    """
    from src.research_briefs import brief_text_for_gate

    pool_by_id = {str(t["topic_id"]): t for t in _pool(paths["overlay"], paths["pool"])}
    _, records = _library(paths["db"])
    protected, queued, repetition = _blocked_ids(offline)
    queued |= _studio_used(paths)
    curated = _all_curated(paths["curated"])
    state = json.loads(paths["state"].read_text(encoding="utf-8")) if paths["state"].is_file() else {}
    owners = pending_pinned_ids(curated, state)
    trusted = {str(s.get("topic_id")): s["topic"] for s in curated if isinstance(s.get("topic"), dict)}
    # A running autopilot writes ``done`` only when the run ends: a spec whose works all sit in
    # one Studio package is already packaged, and its own package is not a conflict.
    from src.studio.service import used_artwork_ids

    packages = [used_artwork_ids([json.loads(m.read_text(encoding="utf-8"))])
                for m in sorted(Path(paths["studio"]).glob("packages/*/manifest.json"))] if paths.get("studio") else []
    results = []
    for spec in curated:
        if is_packaged(spec, state):
            continue
        pins = {str(w) for w in spec.get("pinned_ids") or []}
        if pins and any(pins <= package for package in packages):
            continue
        topic = pool_by_id.get(str(spec.get("topic_id"))) or trusted.get(str(spec.get("topic_id"))) or {}
        ctx = GateContext(protected_ids=protected, queued_ids=frozenset(queued),
                          research_brief_text=brief_text_for_gate(topic, paths["briefs_root"]) if topic else "")
        taken = {str(s.get("topic_id")) for s in curated if s is not spec}
        failures = [f for f in check_spec(spec, records=records, pool_by_id=pool_by_id, ctx=ctx, taken_topics=taken,
                                          pending_owners=owners, trusted_topics=trusted or None)
                    if f != "topic_already_used"]
        results.append({"key": spec.get("key"), "failures": failures})
    return results, repetition


def cmd_check_pending(args) -> int:
    results, repetition = check_pending(_paths(args.data_root, args), args.offline)
    failed = [r for r in results if r["failures"]]
    print(json.dumps({"repetition": repetition, "pending": len(results), "failed": len(failed), "failures": failed},
                     indent=1, ensure_ascii=False))
    return 1 if failed else 0


def cmd_check(args) -> int:
    results, repetition = check_drafts(_paths(args.data_root, args), args.drafts, args.promote_to, args.offline)
    print(json.dumps({"repetition": repetition, "results": results,
                      "passed": sum(not r["failures"] for r in results), "failed": sum(bool(r["failures"]) for r in results)},
                     indent=1))
    return 0 if all(not r["failures"] for r in results) else 1


# ------------------------------------------------------------------ nightly run
CLAUDE_FALLBACKS = (Path.home() / ".local" / "bin" / "claude", Path("/opt/homebrew/bin/claude"))
CLAUDE_TIMEOUT_SECONDS = 45 * 60
WRITER_TOOLS = "Read,Write,Edit,Glob,WebSearch,WebFetch"


def claude_path() -> str | None:
    return shutil.which("claude") or next((str(p) for p in CLAUDE_FALLBACKS if p.exists()), None)


def run_claude(prompt: str, *, allowed: list[str], cwd: Path, timeout: int = CLAUDE_TIMEOUT_SECONDS) -> dict:
    """One headless Opus medium run on the owner's subscription (never --bare: that needs an API key)."""
    import os
    import subprocess

    binary = claude_path()
    if binary is None:
        return {"state": "claude_error", "error": "claude CLI not found"}
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # subscription auth only
    cmd = [binary, "-p", prompt, "--model", "opus", "--effort", "medium", "--output-format", "json",
           "--permission-mode", "dontAsk", "--strict-mcp-config", "--disable-slash-commands",
           "--setting-sources", "project", "--tools", WRITER_TOOLS, "--allowedTools", *allowed]
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"state": classify_claude_run(None, None, "", timed_out=True)}
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        result = None
    usage = (result or {}).get("usage") or {}
    return {"state": classify_claude_run(proc.returncode, result, proc.stderr),
            "turns": (result or {}).get("num_turns"), "seconds": round(((result or {}).get("duration_ms") or 0) / 1000),
            "output_tokens": usage.get("output_tokens"), "cache_read_tokens": usage.get("cache_read_input_tokens"),
            "summary": str((result or {}).get("result") or proc.stderr)[-1500:]}


def studio_gate_builder(paths: dict, run_dir: Path, offline: bool = False, trusted_topics: dict | None = None):
    """A ``build(spec) -> gate failures`` that mirrors the autopilot's packaging of a curated
    spec (generate, curated copy, annotate, recheck, autonomous gate) in an isolated Studio:
    its own package folder, queue folder and history copy, no R2, no Second Brain writes."""
    import os

    import scripts.studio as studio_cli
    from scripts.autopilot import StudioAdapter
    from src.autonomous_gate import evaluate_autonomous_gate
    from src.contain_policy import CONTAIN_ONLY_ENV
    from src.cover_lab.design_system import CoverDesignSystem
    from src.research_briefs import brief_text_for_gate

    os.environ[CONTAIN_ONLY_ENV] = "1"  # as the autopilot run
    studio_dir = run_dir / "studio"
    history = run_dir / "studio_history.json"
    source_history = paths["db"].parents[1] / "history.json"
    if source_history.is_file() and not history.exists():
        shutil.copy(source_history, history)
    args = studio_cli.parse_args(["--no-review-memory", "--library-only", "--studio-dir", str(studio_dir),
                                  "--history-path", str(history), "--library-db", str(paths["db"]),
                                  "--pool-dir", str(paths["db"].parents[1] / "pool"),
                                  "--queue-dir", str(run_dir / "studio_queue"),
                                  *(["--offline"] if offline else [])])
    # Work-first topics come only from the runner's record of this run (backlog #298).
    trusted = dict(trusted_topics or {})
    adapter = StudioAdapter(studio_cli.build_studio_service(
        args, extra_topics=lambda: [*studio_cli.curated_spec_topics(), *trusted.values()]))
    pool_by_id = {str(t["topic_id"]): t for t in _pool(paths["overlay"], paths["pool"])}
    protected, queued, _ = _blocked_ids(offline)
    safe = CoverDesignSystem.load().contain_safe_composition_ids()

    notes_dir = run_dir / "gate_notes"

    def build(spec) -> list[str]:
        from src.caption_fact_check import check_caption_facts
        from src.carousel_copy import style_judged_by_review

        topic = pool_by_id.get(str(spec["topic_id"])) or trusted[str(spec["topic_id"])]
        # Style is the Opus review's call (owner decision 2026-12-15): style findings become
        # notes for the reviewer; everything else must pass here as it would at packaging.
        with style_judged_by_review(True):
            package_id = adapter.generate(topic, pinned_ids=spec["pinned_ids"], use_model=False)
            adapter.apply_curated_copy(package_id, spec)
            adapter.annotate(package_id, {"curated_copy": spec.get("copy_record")})
            adapter.recheck(package_id)
            manifest = adapter.manifest(package_id)
            ctx = GateContext(protected_ids=protected, queued_ids=frozenset(queued),
                              safe_composition_ids=safe, research_brief_text=brief_text_for_gate(topic))
            result = evaluate_autonomous_gate(manifest, ctx, review_judged=True)
        facts = [{"code": f.code, "detail": f.detail, "excerpt": getattr(f, "excerpt", "")}
                 for f in check_caption_facts(manifest).errors]
        notes = {"key": spec.get("key"), "flags": result.advisories, "fact_check": facts}
        notes_dir.mkdir(parents=True, exist_ok=True)
        (notes_dir / f"{spec.get('key')}.json").write_text(json.dumps(notes, indent=1, ensure_ascii=False),
                                                         encoding="utf-8")
        return result.failures

    return build


def _allow(run_dir: Path, write_to: Path, briefs: Path) -> list[str]:
    """Reads and globs inside the run folder only (no repo directory is added, so no secret
    file is in reach), writes to one folder, web reads only on source hosts."""
    urls = [c.get("museum_record_url", "") for f in sorted(briefs.glob("*.json"))
            for c in json.loads(f.read_text(encoding="utf-8")).get("candidates", [])]
    return [f"Read(/{run_dir}/**)", f"Glob(/{run_dir}/**)", f"Write(/{write_to}/**)", f"Edit(/{write_to}/**)",
            *web_allowlist(urls)]


def stage_reference(paths: dict, ref: Path) -> None:
    """Copies of what the prompts cite, so the run never needs the repository itself."""
    ref.mkdir(parents=True, exist_ok=True)
    shutil.copy(paths["skill"], ref / "editorial_standard.md")
    for name in ("vermeer-01", "barok-01"):
        source = paths["curated"] / f"{name}.json"
        if source.is_file():
            shutil.copy(source, ref / f"example-{name}.json")
    keys = sorted(p.stem for d in (paths["curated"], paths["curated"] / "auto") for p in d.glob("*.json"))
    (ref / "existing_keys.txt").write_text("\n".join(keys) + "\n", encoding="utf-8")


def run_work_first(paths: dict, run_dir: Path, *, briefs: Path, drafts: Path, ref: Path,
                   now: datetime, offline: bool = False, run_claude_fn=None) -> dict:
    """Work-first lane (backlog #298, off unless ARTFOLIO_WORK_FIRST is set): seed groups of
    works sharing one record fact go to the writer, which looks at them and writes the topic
    last. Its drafts carry that topic and then take the same floor, Studio gate and review as
    every other draft. A tried group is not offered again."""
    from scripts.work_first_groups import library_groups

    run_claude_fn = run_claude_fn or run_claude
    used_path = paths["work_first_used"]
    used_rows = json.loads(used_path.read_text(encoding="utf-8")) if used_path.is_file() else []
    used = {(str(r["field"]), str(r["value"])) for r in used_rows}
    protected, queued, _ = _blocked_ids(offline)
    queued |= _studio_used(paths)
    state = json.loads(paths["state"].read_text(encoding="utf-8")) if paths["state"].is_file() else {}
    blocked = queued | set(pending_pinned_ids(_all_curated(paths["curated"]), state))
    chosen = library_groups(paths["db"], count=WORK_FIRST_GROUPS_PER_NIGHT, seed=int(now.strftime("%Y%m%d")),
                            max_per_field=WORK_FIRST_MAX_PER_FIELD, used=used, blocked=blocked,
                            protected=protected)["groups"]
    if not chosen:
        return {"groups": [], "state": "no_group"}
    _, records = _library(paths["db"])
    facts = _facts_fn(paths["db"])
    wf_briefs = run_dir / "wf_briefs"
    wf_briefs.mkdir(parents=True, exist_ok=True)
    local_image = local_image_fn(paths, offline)
    by_id = {}
    for group in chosen:
        brief = group_brief(group, records, facts)
        attach_images(brief, run_dir / "images", local_image)
        (wf_briefs / f"{group['group_id']}.json").write_text(json.dumps(brief, indent=1, ensure_ascii=False),
                                                             encoding="utf-8")
        by_id[group["group_id"]] = (group, brief)
    writer = (ROOT / "ops" / "spec_writer" / "writer_prompt_workfirst.md").read_text(encoding="utf-8")
    result = run_claude_fn(fill_prompt(writer, BRIEFS=str(wf_briefs), DRAFTS=str(drafts), REF=str(ref),
                                       GROUPS=", ".join(by_id)),
                           allowed=_allow(run_dir, drafts, wf_briefs), cwd=run_dir)
    written: list[str] = []
    # The topics this runner built: the only work-first topics the floor and the gate trust.
    built: dict[str, dict] = {}
    for path in sorted(drafts.glob("*.json")):
        try:
            draft = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not isinstance(draft, dict) or draft.get("group_id") not in by_id:
            continue
        # The key names files (the carried topic id, the review brief): only a well-formed key
        # that matches its own file name is used; anything else is left for the floor to reject.
        if not (re.fullmatch(KEY_PATTERN, str(draft.get("key") or "")) and draft["key"] == path.stem):
            continue
        group, brief = by_id[draft["group_id"]]
        done = finish_work_first_draft(draft, group)
        path.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
        # The reviewer reads <briefs>/<topic_id>.json: the carried topic and the group's works.
        briefs.mkdir(parents=True, exist_ok=True)
        (briefs / f"{done['topic_id']}.json").write_text(json.dumps(
            {"topic": done["topic"], "candidates": brief["candidates"]}, indent=1, ensure_ascii=False),
            encoding="utf-8")
        written.append(done["key"])
        built[done["topic_id"]] = done["topic"]
    if result.get("state") == "ok":  # a writer that could not run uses up no group
        used_rows += [{"field": g["seed_field"], "value": g["seed_value"], "at": now.isoformat(timespec="seconds")}
                      for g, _ in by_id.values()]
        used_path.parent.mkdir(parents=True, exist_ok=True)
        used_path.write_text(json.dumps(used_rows, indent=1, ensure_ascii=False), encoding="utf-8")
    (run_dir / "work_first_topics.json").write_text(json.dumps(built, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"groups": [f"{g['seed_field']}={g['seed_value']}" for g, _ in by_id.values()], "drafts": written,
            "topics": built,
            "state": result.get("state"), **{k: result.get(k) for k in ("seconds", "output_tokens")}}


# Heavy jobs take turns (src/heavy_job_lock.py): the 04:10 run may wait for the nightly library job.
WRITER_LOCK_WAIT_SECONDS = 4 * 3600


def _record_crash(started: datetime, error: BaseException) -> None:
    """Leave a ``crashed`` run for the daily report; the type only, messages can carry request data."""
    from scripts.autopilot import _r2_queue
    from src.autopilot import SPEC_WRITER_KEY, R2StateStore

    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        store = R2StateStore(_r2_queue())
        document, etag = store.read(SPEC_WRITER_KEY)
        store.write(SPEC_WRITER_KEY, record_run(document, {
            "started_at": started.isoformat(timespec="seconds"), "finished_at": at, "state": "crashed",
            "error": type(error).__name__}), etag)
    except (Exception, SystemExit) as failure:  # R2 or the Keychain is the cause: the log has the rest
        print(f"crashed run not recorded: {type(failure).__name__}", file=sys.stderr)


def cmd_run(args) -> int:
    """plan -> prepare -> write -> code floor -> review -> promote -> record (owner design 2026-12-14)."""
    if not args.apply:
        return _cmd_run(args)
    from src.heavy_job_lock import HeavyJobBusy, heavy_job

    started = datetime.now(timezone.utc)
    try:
        with heavy_job("spec-writer", wait_seconds=WRITER_LOCK_WAIT_SECONDS,
                       log=lambda line: print(line, file=sys.stderr)):
            return _cmd_run(args)
    except HeavyJobBusy as busy:  # not a failure: the next night tries again
        print(json.dumps({"state": "busy", "detail": str(busy)}, indent=1))
        return 0
    except (Exception, SystemExit) as error:  # SystemExit: the library or the overlay is unreadable
        _record_crash(started, error)
        raise


def _draft_topics(drafts: Path) -> dict[str, str]:
    """Draft key (file name) -> topic id, for every readable draft of this run."""
    out: dict[str, str] = {}
    for path in sorted(drafts.glob("*.json")):
        try:
            topic_id = json.loads(path.read_text(encoding="utf-8")).get("topic_id")
        except (OSError, ValueError, AttributeError):
            continue
        if topic_id:
            out[path.stem] = str(topic_id)
    return out


def _cmd_run(args) -> int:
    from scripts.autopilot import _r2_queue
    from src.autopilot import SPEC_WRITER_KEY, R2StateStore

    paths = _paths(args.data_root, args)
    started = datetime.now(timezone.utc)
    run: dict = {"started_at": started.isoformat(timespec="seconds"), "state": "ok"}
    queue = _r2_queue()
    store = R2StateStore(queue)
    key = SPEC_WRITER_KEY

    def finish(code: int = 0) -> int:
        run["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if args.apply:
            document, etag = store.read(key)
            store.write(key, record_run(document, run), etag)
        print(json.dumps(run, indent=1, ensure_ascii=False))
        return code

    stock = queue.stock_status(min_stock_days=7)
    state = json.loads(paths["state"].read_text(encoding="utf-8")) if paths["state"].is_file() else {}
    pending = pending_spec_count(_all_curated(paths["curated"]), state)
    run.update(stock_days=stock.get("stock_days"), posts_per_day=stock.get("posts_per_day"), pending_specs=pending)
    count = args.count if args.count is not None else topics_needed(
        int(stock.get("stock_days") or 0), pending, posts_per_day=int(stock.get("posts_per_day") or 1))
    run["topics_planned"] = count
    if count == 0:
        run["state"] = "skipped_stock_ok"
        return finish()
    if not args.apply:
        run["state"] = "dry_run"
        return finish()
    run_dir = paths["runs"] / started.strftime("%Y%m%dT%H%M%SZ")
    briefs, drafts, passed, verdicts = (run_dir / n for n in ("briefs", "drafts", "passed", "verdicts"))
    for folder in (drafts, verdicts):
        folder.mkdir(parents=True, exist_ok=True)
    written, _ = prepare_briefs(paths, count, briefs, offline=False)
    if (briefs / "learning_selection.json").is_file():  # learning selection on: its summary goes to R2
        run["learning"] = json.loads((briefs / "learning_selection.json").read_text(encoding="utf-8"))["summary"]
    ref = run_dir / "ref"
    stage_reference(paths, ref)
    topics = [w["topic_id"] for w in written]
    run["topics"] = topics
    prompts = ROOT / "ops" / "spec_writer"
    writer = (prompts / "writer_prompt.md").read_text(encoding="utf-8")
    run["writer"] = []
    finished_topics: set[str] = set()
    for start in range(0, len(topics), WRITER_BATCH):
        batch = topics[start:start + WRITER_BATCH]
        result = run_claude(fill_prompt(writer, BRIEFS=str(briefs), DRAFTS=str(drafts), REF=str(ref),
                                        TOPICS=", ".join(batch)),
                            allowed=_allow(run_dir, drafts, briefs), cwd=run_dir)
        run["writer"].append({k: v for k, v in result.items() if k != "summary"})
        if result["state"] == "ok":
            finished_topics.update(batch)
        else:
            run["state"] = result["state"]
            run["error"] = result.get("summary", "")[-300:]
            if result["state"] in OWNER_ACTION_STATES:
                break
    trusted_topics: dict = {}
    if work_first_enabled() and run["state"] not in OWNER_ACTION_STATES:
        run["work_first"] = run_work_first(paths, run_dir, briefs=briefs, drafts=drafts, ref=ref, now=started)
        trusted_topics = run["work_first"].pop("topics", {})
        if run["work_first"].get("state") in OWNER_ACTION_STATES:
            run["state"] = run["work_first"]["state"]
    floor = run_dir / "floor"
    draft_topics = _draft_topics(drafts)  # before the checks move the drafts on
    unbuilt: list[str] = []
    results, _ = check_drafts(paths, drafts, floor, offline=False, trusted_topics=trusted_topics)
    run["drafts"] = len(results)
    run["code_floor_rejected"] = [{"file": r["file"], "failures": r["failures"][:3]} for r in results if r["failures"]]
    # Full gate on a real, isolated Studio build: what the autopilot would refuse never
    # reaches the review, the queue or the brake (owner decision 2026-12-15).
    if floor.is_dir() and any(floor.glob("*.json")):
        gated = gate_drafts(floor, passed, studio_gate_builder(paths, run_dir, trusted_topics=trusted_topics))
        unbuilt = [Path(r["file"]).stem for r in gated if r.get("infra")]
        run["gate_rejected"] = [{"file": r["file"], "failures": r["failures"][:3]} for r in gated if r["failures"]]
    if passed.is_dir() and any(passed.glob("*.json")) and run["state"] not in OWNER_ACTION_STATES:
        review = (prompts / "review_prompt.md").read_text(encoding="utf-8")
        result = run_claude(fill_prompt(review, BRIEFS=str(briefs), DRAFTS=str(passed), REF=str(ref),
                                        VERDICTS=str(verdicts), NOTES=str(run_dir / "gate_notes")),
                            allowed=_allow(run_dir, verdicts, briefs), cwd=run_dir)
        run["review"] = {k: v for k, v in result.items() if k != "summary"}
        if result["state"] != "ok" and run["state"] == "ok":
            run["state"] = result["state"]
    outcome = promote_reviewed(passed, verdicts, paths["curated"] / "auto")
    run.update(promoted=outcome["promoted"], review_rejected=outcome["rejected"], no_verdict=outcome["no_verdict"])
    # A topic decided against waits SKIP_DAYS; one the run never got to judge is tried again.
    failed = topics_to_skip(topics, finished=finished_topics, drafts=draft_topics,
                            promoted=outcome["promoted"], undecided=[*outcome["no_verdict"], *unbuilt])
    if failed:
        old = json.loads(paths["skips"].read_text(encoding="utf-8")) if paths["skips"].is_file() else {}
        paths["skips"].write_text(json.dumps(skip_list_update(old, failed, datetime.now(timezone.utc)), indent=1),
                                  encoding="utf-8")
    run["skipped_for_30_days"] = failed
    return finish(0 if run["state"] == "ok" else 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", type=Path, default=ROOT, help="Checkout whose data/ holds the library and state.")
    parser.add_argument("--offline", action="store_true", help="Skip the R2 repetition lookup (tests).")
    parser.add_argument("--pool", type=Path, help="Topic pool file (default: this checkout's).")
    parser.add_argument("--overlay", type=Path, help="Coverage overlay (default: under --data-root).")
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--count", type=int, default=6)
    prepare.add_argument("--out", type=Path, required=True)
    check = sub.add_parser("check")
    check.add_argument("--drafts", type=Path, required=True)
    check.add_argument("--promote-to", type=Path)
    sub.add_parser("check-pending", help="Code floor on every pending curated spec (run before a merge).")
    run = sub.add_parser("run", help="Nightly job: plan, write, check, review, promote, record.")
    run.add_argument("--apply", action="store_true", help="Without it: plan only, nothing written or recorded.")
    run.add_argument("--count", type=int, help="Topics to try (default: from stock and pending specs).")
    args = parser.parse_args(argv)
    return {"prepare": cmd_prepare, "check": cmd_check, "check-pending": cmd_check_pending,
            "run": cmd_run}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
