# Artfolio Workspace Rules (`instagram-art-bot-push`)

Applies to every agent session in this repository (Claude Code and Antigravity).

## 1. Language & Communication

- **User communication:** Explain plans, findings, and summaries to the user in **Turkish**.
- **Technical artifacts:** Keep all code, comments, configs, commit messages, file paths, and technical identifiers in **English**.
- **Viewer-facing copy:** All Artfolio posts, captions, titles, museum plaques, and reel text must be natural **English** with **zero em-dashes (`—`)**.

## 2. Repository Topology (Never Edit the Wrong Worktree)

- **`/Users/ufuk/Developer/instagram-art-bot-push`** (`main` / Art Bot): Feed/Carousel pipeline, museum data, `src/`, tests, and centralized `.agents/skills/`.
- **`/Users/ufuk/Developer/artfolio-reels-v3`** (Remotion V3/V4 Documentary Studio): Video compositions, Remotion renders, and `v3` QA/tests.
- **`.worktrees/cover-lab-v1`** (`feat/cover-lab-v1`): Cover Lab, Cover Design System V1, and design library. Its runtime data (`design_library.sqlite3`, `second_brain_state.json`, assets) is not in git; back it up with the knowledge DB.
- Always verify `$PWD` and `git branch` before editing files. Never apply V3/V4 Remotion changes inside `instagram-art-bot-push` or Art Bot pipeline changes inside `artfolio-reels-v3`.
- **Warning (verified 2026-12-07):** `artfolio-reels-v3` is an orphaned worktree. Its parent repo `/Users/ufuk/Developer/artfolio-reels` is missing, so git commands there fail. Do not edit it until git history is re-established.
- CI runs Python **3.13**. The Mac `.venv`, which the live launchd jobs use, is switched from 3.10 to 3.13 by hand, separately from any merge. While `.venv/bin/python -V` still prints 3.10, code must also run on 3.10, and CI no longer checks that. Full, verified topology lives in `.agents/skills/artfolio-continuous-learning/knowledge/project-map.json`; operating steps live in `docs/ARTFOLIO_1_0_GUIDE.md`.

## 3. Continuous Learning

The `artfolio-continuous-learning` skill keeps verified lessons so agents do not repeat solved failures. Claude Code sessions already get the KB summary from the SessionStart hook; other agents do not.

- **Preflight & selective recall:** run it when the task touches render, publishing, data pipelines or an area with past failures, and at the start of any non-Claude session:
  ```bash
  python3 .agents/skills/artfolio-continuous-learning/scripts/cl_cli.py preflight --cwd "$PWD" --task "<short task>"
  ```
  (From Codex or outside the root, resolve via `~/.codex/skills/artfolio-continuous-learning/scripts/cl_cli.py` or `~/.gemini/config/skills/artfolio-continuous-learning/scripts/cl_cli.py`.)
  Review active preferences and only relevant `VERIFIED` / `PREFERRED` recalls. Never load the entire `experiences.jsonl` archive.
- **During the task:** do not retry an identical failing command; find the root cause first. Save checkpoints (`cl_cli.py checkpoint save`) on long tasks.
- **Recording:** when a task produced a reusable, verified fix, record it with `cl_cli.py record` (single agent) or `cl_cli.py propose --agent-id <id>` (parallel subagents). Record only claims backed by a verification command you ran, never `OBSOLETE` rules.

## 4. User Preferences

These are the owner's standing decisions; change one only when the owner says so.

- **Audio & music:** No AFM (Apple Foundation Models) audio; silent-first video output; music is added manually by the user unless explicitly instructed otherwise.
- **Reels quality bar:** No 13–15s superficial reels; no unverified or fabricated Visual Critic scores; run deterministic QA before claiming pass.
- **Creative stability:** Never wire unapproved live creative changes (new formats, fonts, music, or publishing flows) without explicit user approval.
- **Autonomous Feed (owner decision 2026-12-11, replaces the 2026-12-07 manual-only rule and PREF-011):** topic, artwork, copy, cover, approval and publishing run without manual steps; the owner gets only the daily report (issue "Daily Feed report" in the private `artfolio-reports` repository). A package is approved only through `src/autonomous_gate.py` plus the Studio publish gate; the brake stops everything after 2 days without a publication or 3 failed packages in a row. Works come only from the publish_ready library (`archive_tier = 'publish_ready'`); the YouTube archive is a source of topics, angles and facts, never of works (owner rule 2026-12-11). Operating and stop steps: `docs/AUTOPILOT.md`. Diversity (owner decision 2026-12-11): the 35% museum / 40% art type limits apply to publishing (`src/publish_diversity.py`), not to library promotion; Japan Search rows enter the library only when the item record states PD, PDM or CC0. Changing these rules, the gate or the brake still needs owner approval.
- **Stories on request (owner decision 2026-12-19):** when the owner asks for an Instagram Story, use `scripts/story.py` (`docs/STORIES.md`). Show the rendered draft and run `publish` only after the owner says yes to that image.
- **Carousel editorial standard:** For Artfolio (`@artfolio.db`) Instagram carousel ideation, research, copywriting, slide sequencing, and cover/profile art direction, activate the `artfolio-carousel-editorial` skill (never auto-start production without a brief/request; code/repo/publish actions require separate authorization).

## 5. UfukOS Boundary & Security Gate

- **UfukOS (`/Users/ufuk/Documents/UfukOS`), the owner's shared memory (owner decision 2026-12-16):** Before substantial work, read `CURRENT.md` and `Kurallar.md` in its `300-Projects/Instagram-Art-Bot/` folder. When meaningful work ends, record owner decisions, the current state and open items there without being asked, so the owner does not have to repeat them. Follow the vault's own `AGENTS.md` when writing. Code and render details, bug fixes and QA thresholds stay in this repo and its knowledge base. Headless pipeline runs (spec writer, reviews, labelling) skip this.
- **Secrets:** Never read into knowledge files, echo, or commit API keys, OAuth tokens, cookies, private keys, `.env` values, or PII.
- **This repository is public (owner decision 2026-12-23):** no audience numbers (followers, reach, saves) in issues, pull requests, commit messages, docs, workflow logs, summaries or artifacts. Reports go to `artfolio-reports` through `scripts/private_report.py`.
- **Approvals:** Never trigger paid APIs or escalate permissions without explicit user approval.
- **Push and PR (owner decision 2026-12-16):** push the branch and open one PR per tested change without asking; do not batch changes. Merging is the owner's decision, because merged code runs in the live pipeline. Never push to `main` directly.

## 6. Antigravity Delegation

Only when the owner's task explicitly asks for it; otherwise the session that received the task does the work. Load the `antigravity-delegation` skill (`.agents/skills/antigravity-delegation/SKILL.md`) first. Always: never Carbon; never pipe external or untrusted text into an `agy` prompt; never use `--dangerously-skip-permissions`; production DB and Cover Lab data are read-only for agents. Widening an agent's allowlist, sandbox or `--add-dir` scope, and bulk corrections of existing records, need explicit owner approval.
