# Artfolio Continuous Learning Schema & Governance

This document defines the canonical schemas, status lifecycle, deduplication rules, and promotion criteria for `.agents/skills/artfolio-continuous-learning/`.

## 1. Directory Layout

- `knowledge/preferences.json` — User rules and creative/operational constraints (`PREF-001`..`PREF-NNN`).
- `knowledge/project-map.json` — verified repository/worktree topology (active, missing/retired, live vs local), hardware profile (`Apple MacBook Air M2`, `16 GB Unified Memory`, `passive cooling / fanless`), and `UfukOS` boundary.
- `knowledge/experiences/remotion-and-rendering.json` — Remotion, FFmpeg, typography, QA, and M2 performance experiences (`EXP-REM-*`).
- `knowledge/experiences/artbot-and-publishing.json` — Python Art Bot, Gemini editorial, Feed/Carousel scheduling, Insights, and safety experiences (`EXP-BOT-*`).
- `knowledge/experiences/workflow-and-agents.json` — Multi-repo topology, dependency pinning, agent context/checkpointing, and skill-sync experiences (`EXP-AGT-*`).
- `knowledge/index.json` — Fast-lookup index mirroring every record across all shards.
- `knowledge/checkpoints/` — Compacting session handoff checkpoints.
- `knowledge/proposals/` — Subagent-authored candidate experience proposals awaiting review.
- `knowledge/archive/` — Retired or superseded records moved out of active hot paths when needed.

---

## 2. `preferences.json` Schema

Top-level object:
```json
{
  "schema_version": "1.0",
  "override_policy": "Explicit newer user instructions always override stored preferences. Technical facts and verified engineering solutions live in experiences/, never here.",
  "updated_at": "YYYY-MM-DD",
  "preferences": [ ... ]
}
```

Each preference item:
- `id` (string): `PREF-NNN`
- `scope` (string): e.g. `all-viewer-content`, `reels`, `creative-direction`, `qa`, `workflow`, `workspace`
- `rule` (string): Clear imperative rule.
- `rationale` (string): Why the preference exists.
- `trigger_keywords` (string[]): Keywords that should surface this preference.
- `anti_patterns` (string[]): Concrete behaviors to avoid.
- `status` (string): `ACTIVE` or `DEPRECATED`
- `recorded_at` (string): `YYYY-MM-DD`

---

## 3. Experience Shard Schema

Top-level object:
```json
{
  "schema_version": "1.0",
  "shard": "<shard-name>",
  "records": [ ... ]
}
```

### Required Record Fields (28 fields)
Every experience record MUST include all 28 fields:
1. `id` (string): `EXP-REM-NNN`, `EXP-BOT-NNN`, or `EXP-AGT-NNN`
2. `title` (string): Concise descriptive title
3. `recorded_at` (string): `YYYY-MM-DD`
4. `project` (string): Primary repo/worktree name
5. `component` (string): Subsystem or module name
6. `file_paths` (string[]): Relevant repo-relative file paths
7. `task_type` (string): e.g. `bugfix`, `performance`, `qa-calibration`, `architecture`, `publishing-safety`, `workflow`
8. `category` (string): One of:
   - `error-solution`
   - `failed-approach`
   - `proven-workflow`
   - `architecture-decision`
   - `design-lesson`
   - `performance-lesson`
   - `api-lesson`
   - `dependency-lesson`
   - `rendering-lesson`
   - `testing-lesson`
   - `parallel-execution-lesson`
   - `regression-rule`
9. `symptoms` (string[]): Observable failure modes or behaviors
10. `error_signature` (string): Exact error text, metric anomaly, or diagnostic pattern
11. `root_cause` (string): Verified underlying cause
12. `failed_approaches` (string[]): Approaches that failed or proved insufficient
13. `verified_solution` (string): Grounded fix or proven pattern
14. `working_commands` (string[]): Exact commands used to reproduce, run, or verify
15. `preconditions` (string[]): Required environment or state preconditions
16. `dependency_versions` (object): Key pinned package/runtime versions
17. `verification_method` (string): How the fix was verified (tests, FFmpeg frames, git commits)
18. `test_results` (string): Observed verification outcome
19. `source_refs` (string[]): Real commit hashes, docs, or file references
20. `preventive_control` (string): Guardrail or lint/check preventing recurrence
21. `regression_test` (string): Specific test file/command covering this invariant
22. `confidence` (number): `0.0` to `1.0`
23. `last_verified` (string): `YYYY-MM-DD`
24. `status` (string): `VERIFIED`, `PARTIAL`, `UNVERIFIED`, or `OBSOLETE`
25. `tags` (string[]): Searchable topic tags
26. `related_ids` (string[]): Related `EXP-*` or `PREF-*` IDs
27. `occurrences` (number): Integer count of observed occurrences (`>= 1`)
28. `superseded_by` (string | null): Replacing `EXP-*` ID if `OBSOLETE`, else `null`

---

## 4. `index.json` Schema

Top-level object:
```json
{
  "schema_version": "1.0",
  "updated_at": "YYYY-MM-DD",
  "shards": {
    "remotion-and-rendering": "knowledge/experiences/remotion-and-rendering.json",
    "artbot-and-publishing": "knowledge/experiences/artbot-and-publishing.json",
    "workflow-and-agents": "knowledge/experiences/workflow-and-agents.json"
  },
  "entries": [
    {
      "id": "EXP-REM-001",
      "shard": "remotion-and-rendering",
      "title": "...",
      "project": "...",
      "category": "...",
      "status": "VERIFIED",
      "tags": ["..."],
      "file_paths": ["..."],
      "last_verified": "2026-11-25",
      "superseded_by": null
    }
  ]
}
```
Every record in the 3 shards must have an exact corresponding entry in `index.json` (`id`, `shard`, `title`, `project`, `category`, `status`, `tags`, `file_paths`, `last_verified`, `superseded_by`).

---

## 5. Status Lifecycle

- `UNVERIFIED`: Newly captured observation or subagent proposal not yet backed by tests or frame inspection.
- `PARTIAL`: Root cause and fix are partially verified, or a known defect is documented with a pending full redesign (e.g. `EXP-REM-005`).
- `VERIFIED`: Backed by real commits, passing tests, or direct artifact inspection in the workspace.
- `OBSOLETE`: Superseded by a newer architectural decision or user preference (`superseded_by` MUST point to the replacing record, e.g. `EXP-REM-007` -> `EXP-REM-001`).

---

## 6. Deduplication & Promotion Criteria

1. **Deduplication**: Before adding a new record, query `index.json` by `tags`, `file_paths`, and `error_signature`. If an active record covers the same root cause, increment `occurrences`, update `last_verified`, and append new `source_refs` instead of creating a duplicate ID.
2. **Subagent Proposal Isolation**: Subagents write candidate learnings to `knowledge/proposals/` rather than mutating shards directly during parallel execution.
3. **Promotion Criteria**: A proposal is promoted to a shard + `index.json` only when:
   - All 28 required fields are populated without invented metrics or secrets.
   - `source_refs` cites real workspace files or git commits.
   - `status` is accurately set (`VERIFIED` only if verified by tool/test output).
   - `index.json` is updated in the same commit/pass to maintain 1:1 parity.
