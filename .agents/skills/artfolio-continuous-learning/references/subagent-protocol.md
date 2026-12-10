# Parallel Subagent Protocol

Parallel subagents must never write directly to shared canonical knowledge files (`knowledge/experiences.jsonl`, `knowledge/preferences.json`). Concurrent appends or edits from multiple agents risk corrupted JSONL lines, lost updates, and unverified entries entering the knowledge base.

## 1. Write Isolation Rules

- **Read-only on canonical store:** Subagents may run `cl_cli.py preflight` and `cl_cli.py recall` freely.
- **Proposal-only writes:** When a subagent discovers a verified fix, root cause, or reusable pattern, it must submit an isolated proposal:

```bash
python3 <skill_dir>/scripts/cl_cli.py propose --agent-id <agent-id> --file <proposal.json>
```

- **Isolated storage:** `propose` writes a self-contained file under `knowledge/proposals/` scoped by `<agent-id>` and timestamp/UUID so parallel agents never touch the same file.
- **No preference mutation:** Subagents must not modify `preferences.json` or `SKILL.md` / `AGENTS.md` directly unless explicitly assigned ownership of those files by the Orchestrator.

## 2. Proposal Requirements

Every proposal submitted via `cl_cli.py propose` must:
1. Conform to [schema.md](./schema.md).
2. Pass secret/redaction checks (see [security-and-redaction.md](./security-and-redaction.md)).
3. Include concrete verification evidence (commands run after the final edit and observed output).
4. Target a single, atomic learning unit rather than bundling unrelated notes.

## 3. Orchestrator Verification & Merge

Only the **Orchestrator** (parent agent or single-agent session owner) merges proposals into the canonical store:

1. Inspect pending proposals in `knowledge/proposals/` and confirm the underlying code/test changes actually landed and passed.
2. Reject or discard proposals that lack verification evidence, duplicate existing `VERIFIED` records, or violate user preferences.
3. Run the merge command:

```bash
python3 <skill_dir>/scripts/cl_cli.py merge
```

4. Run `cl_cli.py validate` after merging to confirm schema integrity, absence of secrets, and clean JSONL formatting.

## 4. Checkpoints in Subagent Workflows

Subagents running long tasks may save scoped checkpoints using `cl_cli.py checkpoint save --task "<agent-id>-<task>" --summary "..."` so their intermediate state survives context compaction without colliding with other agents.
