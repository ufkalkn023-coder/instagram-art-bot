# Artfolio Workspace Rules (`instagram-art-bot-push`)

Applies to both **Antigravity** and **Codex** sessions operating in this repository.

## 1. Language & Communication

- **User communication:** Explain plans, findings, and summaries to the user in **Turkish**.
- **Technical artifacts:** Keep all code, comments, configs, commit messages, file paths, and technical identifiers in **English**.
- **Viewer-facing copy:** All Artfolio posts, captions, titles, museum plaques, and reel text must be natural **English** with **zero em-dashes (`—`)**.

## 2. Repository Topology (Never Edit the Wrong Worktree)

- **`/Users/ufuk/Developer/instagram-art-bot-push`** (`main` / Art Bot): Feed/Carousel pipeline, museum data, `src/`, tests, and centralized `.agents/skills/`.
- **`/Users/ufuk/Developer/artfolio-reels-v3`** (Remotion V3/V4 Documentary Studio): Video compositions, Remotion renders, and `v3` QA/tests.
- Always verify `$PWD` and `git branch` before editing files. Never apply V3/V4 Remotion changes inside `instagram-art-bot-push` or Art Bot pipeline changes inside `artfolio-reels-v3`.

## 3. Mandatory Continuous Learning Gate

Use the `artfolio-continuous-learning` skill before and after meaningful dev, render, or debugging work:

- **Pre-Task (Preflight & Selective Recall):**
  ```bash
  python3 .agents/skills/artfolio-continuous-learning/scripts/cl_cli.py preflight --cwd "$PWD" --task "<short task>"
  ```
  (From Codex or outside the root, resolve via `~/.codex/skills/artfolio-continuous-learning/scripts/cl_cli.py` or `~/.gemini/config/skills/artfolio-continuous-learning/scripts/cl_cli.py`.)
  Review active preferences and only relevant `VERIFIED` / `PREFERRED` recalls. Never load the entire `experiences.jsonl` archive.
- **During Task:** Do not retry identical failing commands; diagnose root cause first. Save checkpoints (`cl_cli.py checkpoint save`) on long tasks.
- **Post-Task (Verify -> Reflect -> Record):**
  Only after running actual verification commands/tests, record reusable fixes via `cl_cli.py record` (single-agent/Orchestrator) or `cl_cli.py propose --agent-id <id>` (parallel subagents). Never record unverified claims or `OBSOLETE` rules.

## 4. Non-Negotiable User Preferences

- **Viewer copy:** Natural English only; zero em-dashes (`—`).
- **Audio & music:** No AFM (Apple Foundation Models) audio; silent-first video output; music is added manually by the user unless explicitly instructed otherwise.
- **Reels quality bar:** No 13–15s superficial reels; no unverified or fabricated Visual Critic scores; run deterministic QA before claiming pass.
- **Creative stability:** Never wire unapproved live creative changes (new formats, fonts, music, or publishing flows) without explicit user approval.
- **Carousel editorial standard:** For Artfolio (`@artfolio.db`) Instagram carousel ideation, research, copywriting, slide sequencing, and cover/profile art direction, activate the `artfolio-carousel-editorial` skill (never auto-start production without a brief/request; code/repo/publish actions require separate authorization).

## 5. UfukOS Boundary & Security Gate

- **UfukOS (`/Users/ufuk/Documents/UfukOS`):** Keep personal/cross-project notes separate; do not dump Artfolio code/render details into UfukOS unless asked.
- **Secrets:** Never read into knowledge files, echo, or commit API keys, OAuth tokens, cookies, private keys, `.env` values, or PII.
- **Approvals:** Never trigger paid APIs, escalate permissions, or run `git push` without explicit user approval.
