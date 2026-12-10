# Compatibility, Discovery, and `/learn` Integration

`artfolio-continuous-learning` is designed to work consistently across **Antigravity**, **Codex**, **UfukOS**, and Antigravity's built-in `/learn` workflow without duplicating knowledge stores.

## 1. Discovery Paths & Environment Matrix

| Surface | Skill Discovery Path | Rule Entrypoint | Hook Support |
| :--- | :--- | :--- | :--- |
| **Antigravity (Workspace)** | `.agents/skills/artfolio-continuous-learning/` | `AGENTS.md` (repo root) | `.agents/hooks.json` (`SessionStart` preflight reminder) |
| **Antigravity (Global)** | `~/.gemini/config/skills/artfolio-continuous-learning/` | Global/workspace `AGENTS.md` | Same workspace hooks when inside repo |
| **Codex** | `~/.codex/skills/artfolio-continuous-learning/` | `AGENTS.md` (repo root) | **None** (no automatic pre-turn or post-turn hook) |

### Honest Platform Limitations

- **Antigravity** supports `SessionStart` hooks (`.agents/hooks.json`) that can run `cl_cli.py preflight` or inject startup reminders automatically, plus workspace `AGENTS.md`.
- **Codex** relies purely on `AGENTS.md` instructions and `SKILL.md` discovery (`~/.codex/skills/`). Codex has **no automatic post-turn or session-end hook**, so preflight and end-of-task retrospective discipline depend on `AGENTS.md` compliance and agent self-discipline.
- Both environments share the same canonical knowledge directory and `scripts/cl_cli.py` entrypoint so learnings recorded in one tool are immediately recallable in the other.

## 2. Boundary with UfukOS (`/Users/ufuk/Documents/UfukOS`)

Keep responsibilities strictly separated to avoid dual maintenance:

- **UfukOS (`/Users/ufuk/Documents/UfukOS`):** Personal operating system, high-level life/project goals, cross-project notes, and personal context. Do **not** mirror Artfolio codebase bugfixes, Remotion render flags, or QA thresholds into UfukOS unless the user explicitly asks.
- **Artfolio Continuous Learning (`artfolio-continuous-learning`):** Artfolio-specific operational memory (repo topology, Remotion/Python/FFmpeg pitfalls, verified fixes, render profiles, and Artfolio creative/QA preferences).

## 3. Relationship with Antigravity `/learn`

Antigravity's `/learn` command captures session-level observations into Antigravity's own workflow, whereas `artfolio-continuous-learning` maintains a structured, schema-validated, cross-tool (`Antigravity` + `Codex`) knowledge base via `cl_cli.py`.

To avoid duplication and drift:
1. Treat `knowledge/experiences.jsonl` and `knowledge/preferences.json` as the **single source of truth** for Artfolio operational learnings.
2. When `/learn` is invoked in an Artfolio repo, extract only verified, reusable Artfolio technical lessons into `cl_cli.py record` (or `propose` for subagents) rather than leaving Artfolio-specific fixes trapped solely in IDE-local notes.
3. Never auto-import unverified `/learn` summaries as `VERIFIED` or `PREFERRED` without running verification checks first.
