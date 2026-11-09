# ADR-0045: Agent hub — production guard, doctor, official MCP updates, update-proof setup

- **Status:** Accepted
- **Date:** 2026-11-07
- **Related:** ADR-0042 (hub), ADR-0043 (hooks, map, chains), ADR-0044 (lessons),
  ADR-0039 (codegraph/graphify updates — this reuses `workgraph update`),
  ADR-0020 (scope; see "Scope"), RISKS R43

## Context

The hub now touches every client's config and tells agents to chain tools. Four
problems follow from that:

1. **Prod safety.** A developer with prod access (kubectl contexts, DB
   clients, GitLab/Jira MCP tokens, cloud profiles) runs agents that can
   change prod with one tool call. Nothing in the setup stops that.
2. **Confusion.** Duplicate skill names, skills with no description, hooks
   pointing at deleted programs, a missing launcher or a stale instruction
   block make agents pick the wrong thing or silently lose a control, and the
   developer has no single place to see it.
3. **Staleness.** The local official MCP packages in `~/.mcp/node` are pinned
   and never updated. Hooks written with an absolute path break when workgraph
   is reinstalled or a checkout's `.venv` is recreated.
4. **Weak capture.** ADR-0044 relies on agents choosing to record mistakes.

## Decision

All of it ships inside workgraph, so it follows every `workgraph update`.

- **Guard** (`agents/guard.py`). A built-in `pre_tool` hook,
  `python -m workgraph.agents.guard --client <name>`, added by `agents sync` to
  Claude Code, Gemini CLI and Cursor. Fixed rules, no network, no LLM.
  - `deny`: destructive SQL, mutating `kubectl`/`helm`/cloud/`terraform`/`curl`
    when the command contains a prod word (`prod`, `production`, `prd`, plus
    `extra_prod_words`), force-push to a prod-like branch, `rm -rf` of
    `/`, `~` or `*`.
  - `ask`: `git push`, mutating `kubectl` with no prod word, `curl` writes,
    publish commands, credential-store reads, and MCP tools whose name has a
    mutating verb (a leading read verb such as `get_` wins, so `get_merge_request`
    is allowed). `call_tool` asks; `call_readonly_tool` is allowed.
  - **Self-protection:** edits to `guard.json`, `hooks.json`, `chains.json`,
    client hook settings, `servers.json`, the lessons ledger and `AGENTS.md`,
    and the human-only commands (`lessons promote|reject`, `approve`, `unhide`,
    `hide`, `autosync uninstall`), are asked about. This keeps ADR-0044's
    human gate real.
  - Only Claude Code can ask. For a client that cannot, a `strict` ask (prod,
    destructive MCP verb, self-protection) becomes deny and any other ask
    becomes allow with a notice.
  - **Fail open:** any internal error allows the call and is logged to
    `~/.agents/guard/errors.log`. A broken guard must not stop work; `agents
    doctor` reports the error as an error.
  - **Audit and learning:** every ask/deny is logged to
    `~/.agents/guard/audit.jsonl` with secrets redacted. A **deny** is also
    recorded as a lesson, with text generated from the rule, never copied from
    the command. This is automatic capture that does not depend on the agent.
  - **Policy:** `~/.agents/guard.json` (`enabled`, `allow`, `extra_prod_words`,
    `extra_deny`). `allow` lifts a rule for a matching command; it cannot lift
    `extra_deny`.
  - The capability-map block in AGENTS.md carries a **Production safety**
    paragraph, so clients without a hook still get the rule as text.
- **Doctor** (`agents/doctor.py`, `workgraph agents doctor [--json]`). Read-only
  checks: duplicate or missing skill names and descriptions, broken skill
  links, client skill folders not linked, MCP launchers that do not exist,
  hook programs that do not exist, guard missing in a hook client, installed
  clients without a guard, guard errors and 7-day deny counts, duplicate
  managed blocks, oversized AGENTS.md (> 32 KB), recurring lessons, and a
  version stamp. Exit 1 on any error.
- **Official MCP updates** (`agents/mcp_update.py`, `workgraph agents
  mcp-update [--check]`, also run by `workgraph update`). Only packages with
  an official prefix (`@modelcontextprotocol/`, `@playwright/mcp`,
  `mcp-remote`), only a newer release in the **same major**, installed with
  `--ignore-scripts` and exact pins; `package.json` and the lock file are
  restored and `npm ci` re-run if the install fails. A new major, and any
  other package, is reported and left alone. Hosted official servers
  (Atlassian, Figma, Postman, Context7, AWS Knowledge, GitLab) update on the
  vendor's side. codegraph and graphify stay with ADR-0039.
- **Update-proofing.**
  - `workgraph update` re-runs the hub sync after updating, so new guard rules,
    hooks and map entries reach every client.
  - Built-in hooks are marked `managed`; sync replaces its own stale entry (a
    moved or deleted interpreter) instead of adding a second one.
  - The guard command prefers the `uv tool` install's interpreter
    (`~/.local/share/uv/tools/workgraph/bin/python`), which survives reinstalls,
    over a checkout's `.venv`.
  - `~/.agents/.hub-version` records the workgraph version and a schema number.
    `doctor` warns when workgraph changed without a sync and errors when files
    come from a newer schema (a downgrade).
  - Clients, hook events, guard rules and doctor checks are tables and
    functions in one module each; a new feature adds a row, not a new path.
  - `tests/conftest.py` points `HubPaths.default()` at a temp folder for the
    whole suite, so no test can rewrite the real home (the `workgraph update`
    tests would now do it otherwise).

## Scope

The hub keeps ADR-0042's limits: no network or LLM calls in workgraph, no
secrets written, nothing deleted from client files. The one network use is
`mcp-update` (npm registry), inside the `workgraph update` flow ADR-0039
already established, and it is limited as above.

## Consequences

- **Amendment (product plan B1).** Shell rules now match the commands that
  will run, not the raw text: `guard.executed_commands()` splits on `;`, `&&`,
  `||`, `|`, `&`, newlines and subshells, splits `$(...)`, backticks, `<(...)`,
  `bash -c`, `eval`, `ssh host CMD`, `watch` and `find -exec` again, drops
  comments, treats `echo`/`printf` arguments, grep patterns and git/gh message
  options as data, and drops heredoc bodies that go to a file or text tool
  (`cat > f <<EOF`). A heredoc or piped text into a shell is split again; into
  any other program (SQL into `psql`) it stays attached. Program rules
  (`kube-mutate`, `git-push`, ...) fire only for a command that runs that
  program. Prod words are judged per command plus variable assignments. Text
  the splitter cannot read falls back to whole-text matching. Each decision
  carries `matched` (short text), shown in the hook reason and in
  `audit.jsonl`, redacted. New rule `direct-client`: `psql`, `mysql`, `mongosh`,
  `mongo`, `redis-cli`, Kafka console tools, `kcat` and `curl` pointed at a host
  that `~/.agents/connections.json` labels production ask (strict), and deny
  on an obvious write. `agents/path_check.shadowed_commands()` finds user PATH
  executables that hide a system command (wired into doctor separately).
  Tests: `tests/test_agents_guard_parsing.py`.
- **The guard is a mistake-catcher, not a security boundary.** It matches
  command text. A prod host with no prod word or connection label, an obfuscated
  command (base64, a script file that calls kubectl), or an MCP
  tool whose name has no mutating verb is not caught. A hostile agent can get
  around it. Use `extra_prod_words` for your real prod names (cluster, namespace
  and host names).
- **Coverage:** Claude Code, Gemini CLI and Cursor only. Codex, Copilot CLI,
  Junie, Kiro and VS Code Copilot have no verified hook format (TODO-VERIFY
  each client's file and event names); `doctor` lists them, and they rely on
  the AGENTS.md text.
- Gemini CLI and Cursor cannot ask, so some `ask` rules are weaker there.
- Block signalling for Gemini and Cursor is exit code 2. TODO-VERIFY against
  each client's current docs; a client that ignores it would let `deny` through.
- A guard decision applies to the agent's own tool call. It does not stop the
  developer's terminal or a process an agent started earlier.
- `mcp-update` has no release-age cooldown: a freshly published official
  release is installed on the next run. TODO: add a minimum age.
- "Learn from codebases, repos, microservices and knowledge bases" is
  served by the `workgraph`, `codegraph` and `Telecontext` MCP servers at query
  time and by the chains in ADR-0043. workgraph itself makes no LLM calls, so
  distilled knowledge enters only through ADR-0044 lessons and a human's
  approval. Automatic capture now also comes from guard denials.
- Tests: `tests/test_agents_hub.py` (guard rules per command and MCP tool,
  policy, per-client responses, fail-open, redaction, lessons from denials,
  hook sync and stale replacement, doctor checks, mcp-update planning,
  install, rollback, update wiring) and `tests/conftest.py`.
