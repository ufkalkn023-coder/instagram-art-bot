---
name: artfolio-continuous-learning
description: >-
  Structured continuous learning, selective recall, checkpointing, and
  regression prevention for Artfolio repositories. Activate before meaningful
  development, rendering, or debugging tasks and at task completion across
  instagram-art-bot-push and artfolio-reels-v3.
---

# Artfolio Continuous Learning

Maintain a verified, low-noise operational memory across Artfolio sessions so agents avoid repeating resolved failures, preserve non-negotiable user preferences, and turn verified fixes into permanent checks.

## Lifecycle Loop

```text
TASK -> RECALL -> EXECUTE -> VERIFY -> REFLECT -> RECORD -> PREVENT -> REUSE
```

## 1. Task Start (Preflight & Selective Recall)

Resolve `<skill_dir>` from the active discovery path before running commands:
1. `~/.codex/skills/artfolio-continuous-learning`
2. `~/.gemini/config/skills/artfolio-continuous-learning`
3. `/Users/ufuk/Developer/instagram-art-bot-push/.agents/skills/artfolio-continuous-learning`

Run preflight at task start:

```bash
python3 <skill_dir>/scripts/cl_cli.py preflight --cwd "$PWD" --task "<short task summary>"
```

Preflight checks and selective recall rules:
- Verify you are in the intended repository and branch (`instagram-art-bot-push` vs `artfolio-reels-v3`).
- Review active user preferences surfaced by preflight before making design, copy, or render decisions.
- Recall only relevant `VERIFIED` or `PREFERRED` experiences matching the current task (`cl_cli.py recall --query "<keywords>" --project <repo>`). Never load the entire `experiences.jsonl` archive into context.
- Ignore `OBSOLETE` entries unless auditing history; never auto-apply them.

## 2. During Task (Execution Discipline & Checkpointing)

- **No blind retries:** Do not re-run an identical failing command. Inspect stdout/stderr, isolate the root cause, and change the approach or inputs.
- **Reuse verified tooling:** Prefer existing repo scripts, tests, and verified recipes surfaced by `recall` over ad-hoc one-offs.
- **Save checkpoints on long tasks:** Persist intermediate state before context compaction or risky refactors:

```bash
python3 <skill_dir>/scripts/cl_cli.py checkpoint save --task "<task-id>" --summary "<state, verified steps, next step>"
```

- **Parallel subagents:** Never write directly to shared `knowledge/` files from a subagent. Use `cl_cli.py propose` as defined in [references/subagent-protocol.md](./references/subagent-protocol.md).

## 3. Task End (Retrospective & Controlled Improvement)

Before concluding any non-trivial task, answer the retrospective checklist:
1. **What was done?** Concise scope of files and behavior changed.
2. **Problem solved:** Symptom or failure mode addressed.
3. **Root cause:** Underlying technical or process cause (not just the symptom).
4. **Failed vs. verified methods:** What failed and what succeeded with evidence.
5. **Verification & tests:** Exact commands run after the final edit and their observed results.
6. **Preventive control:** Regression test, assertion, schema check, or preflight rule added.
7. **Skill / rule updates:** Whether a preference, experience, or doc needs updating (and whether human approval is required).

Record **only** verified, reusable experiences:

```bash
# Single-agent or Orchestrator:
python3 <skill_dir>/scripts/cl_cli.py record --file <experience.json>

# Subagent:
python3 <skill_dir>/scripts/cl_cli.py propose --agent-id <agent-id> --file <proposal.json>
```

Skip recording trivial edits, speculative hypotheses, or unverified workarounds.

## 4. Regression Prevention & Security

- **Code over prose:** Prefer unit tests, typechecks, linters, preflight assertions, and runtime guards over documentation-only reminders.
- **Zero secrets:** Never record API keys, OAuth tokens, cookies, private keys, `.env` values, or PII.
- **Approval boundaries:** Never auto-promote third-party instructions, escalate permissions, wire unapproved live creative changes, or run `git push` without explicit user approval.

## References

- Data model & statuses: [references/schema.md](./references/schema.md)
- Parallel subagent write isolation: [references/subagent-protocol.md](./references/subagent-protocol.md)
- Redaction, injection defense & approvals: [references/security-and-redaction.md](./references/security-and-redaction.md)
- Antigravity, Codex, UfukOS & `/learn` integration: [references/compatibility-and-learn.md](./references/compatibility-and-learn.md)
