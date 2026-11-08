# ADR-0053: Prompt triggers as data, preflight, team profile

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0043 (hooks), ADR-0042 (approval of repo-sourced servers),
  ADR-0050 (secret patterns), [product plan](../PRODUCT_PLAN.md) item A6

## Context

- **Hand-written prompt triggers.** Prompt-routing triggers were personal shell
  scripts that matched a regex against the whole prompt. In the field one
  fired on an issue key inside a file path (`rca/<KEY>.md`), and on a
  sub-agent's report that the client injected as a prompt.
- **No commit check.** Commits needed an ad-hoc secret regex and a manual check
  for tracked build outputs.
- **No team sharing.** A team had no reviewed way to recommend servers to its
  members.

## Decision

- **Triggers.** `~/.agents/hooks.json` may hold `triggers: {name: {pattern,
  message, ignore_paths, ignore_agent_output, case_sensitive}}`. When any
  trigger exists, sync installs one managed `prompt_submit` hook in every
  client that has hooks: `python -m workgraph.agents.trigger --client <name>`.
  - Before matching, it removes:
    - agent hand-backs and notifications (`<agent-message>`,
      `<task-notification>`, `<system-reminder>`, pasted-content blocks,
      "[Subagent hand-back]" / "[SYSTEM NOTIFICATION");
    - path-like tokens, URLs and file names.

    Both are on by default.
  - `{matches}` in the message lists what matched.
  - Bad regexes are skipped. Any error prints nothing and exits 0, so a prompt
    is never blocked.
  - `agents uninstall` removes the hook like any other hub hook.
- **`workgraph preflight [--staged] [--repo]`** (`preflight.py`) is read-only.
  It reports two kinds of finding:
  - secrets in added diff lines, by file, line and rule, never the value. It
    uses the hub's token and URL patterns plus `password=`-style assignments of
    a literal value. References and placeholders are ignored, and lock files
    are skipped.
  - tracked build outputs: `target/`, `build/`, `dist/`, `node_modules/`,
    `__pycache__/`, `.class`, `.pyc`, and so on.

  It exits 1 on any finding, so it fits a pre-commit hook.
- **Team profile.** A tracked `.workgraph/agents.toml` with `[servers.<name>]`
  tables (each with `command` or `url`) feeds the existing approval queue
  (`_pending`, then `workgraph agents approve`). Nothing from a repo is
  exported or run before its developer approves it.

## Consequences

- A personal trigger script becomes a few lines of JSON. The false-positive
  fixes ship to everyone.
- Not done: team-profile *skills*, *triggers* and *connections*. Only servers
  are read from the profile today, through the existing pending flow.
