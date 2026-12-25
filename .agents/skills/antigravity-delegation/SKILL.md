---
name: antigravity-delegation
description: How the Claude lead delegates work to Antigravity (agy) agents - roles, models, isolation, invocation, headless permissions, review. Use only when the owner explicitly asks to delegate to Antigravity or agy.
---

# Four-Agent Delegation (Claude lead + Antigravity implementers)

Verified 2026-12-08 with Antigravity CLI `agy` 1.5.20 (`~/.gemini/bin/agy`, subscription quota, no paid API).

- **Roles:** Claude (Opus) is technical lead: architecture, briefs, acceptance criteria, review of diffs/reports/tests, final integration. Routine coding, research, data processing, tests and docs go to Antigravity only when the owner's task explicitly asks for delegation; otherwise the session that received the task does it.
- **Default pool:** AGY1 + AGY2 = `gemini-4-hydrogen-high`, AGY3 + AGY4 = `gemini-4-neon-high`. Never Carbon. Check availability with `agy models` and quota with `agy usage` (quota is shared with every other session on this Mac, so attribute consumption from each run's `usage` tokens, not from the usage delta alone).
- **Isolation:** code changes in their own `git worktree` under `.worktrees/agy-*` on `agy/*` branches; data work on per-agent DB copies made with `collect_artwork_library.py copy`; production DB and Cover Lab data are read-only for agents; one writer per file set.
- **Invocation:** `agy -p "<brief>" --model <m> --settings <per-agent settings.json> --add-dir <repo root> --output-format stream-json --print-timeout 3000s`, started with `nohup ... & disown` so a host shell reset does not kill it; continue an interrupted or timed-out agent with `agy -r <conversation_id> -p "<continue/fix brief>"` instead of restarting.
- **Headless permissions:** any command outside `permissions.allow` is auto-denied and ends the run. Briefs must say: one simple command per tool call, no `&&`/`;` chains, no `cd`, no `git -C`, long jobs in the foreground batch by batch (agent background tasks die with the run).
- **Review:** do not poll agents; wait for the completion signal, then audit `REPORT.md`, `git diff`, targeted tests and hashes of production data. Send defects back to the same agent conversation. Production transfer only after backup + integrity check; bulk corrections of existing records need explicit owner approval.
- **Safety:** briefs are written only by the lead; never pipe external or untrusted text into an `agy` prompt. Never use `--dangerously-skip-permissions`. Widening an agent's allowlist, sandbox or `--add-dir` scope beyond this skill needs explicit owner approval.
