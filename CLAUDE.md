@AGENTS.md

## Claude Code notes

- `AGENTS.md` above is the single source of rules for every agent. Do not copy rules into this file; edit `AGENTS.md` instead.
- Project memory for engineering lessons is the continuous-learning skill in `.agents/skills/artfolio-continuous-learning/` (run `preflight` before meaningful work, as `AGENTS.md` section 3 describes). Claude's own auto-memory (`~/.claude/projects/-Users-ufuk-Developer-instagram-art-bot-push/memory/`) only holds short session-to-session pointers and must not duplicate it.
- `.claude/settings.json` (project scope only) runs `session_start_hook.py --claude` at session start. It injects the KB summary plus `current_status` from `knowledge/project-map.json` (purpose, branch, architecture, databases, phases, known problems, next task). Keep that block short and current. Still run `preflight` for task-specific recall; remove the hook block from `.claude/settings.json` to turn it off.
- Delegation: follow `AGENTS.md` section 6. Claude acts as lead and reviewer and sends routine implementation to the four Antigravity agents through the `agy` CLI. Do not spawn Claude subagents for work Antigravity can do.
