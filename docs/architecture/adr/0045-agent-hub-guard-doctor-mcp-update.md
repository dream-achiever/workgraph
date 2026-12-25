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
  the splitter cannot read falls back to whole-text matching. A `case` (its
  branch bodies run; subject and patterns are data, a `$(...)` in a pattern
  runs) and a compound command piped on (`( ... ) | x`, `{ ...; } | x`,
  `done | x`, `fi | x`: every command's output goes to `x`) are split; a case
  or a piped subshell also keeps whole-text matching as a floor, since it fell
  back before (2026-12-25). Code in another language given to a local runner
  is matched as whole text without trying to split it, and a string literal
  from that code that does not split is not reported. Each decision
  carries `matched` (short text), shown in the hook reason and in
  `audit.jsonl`, redacted. New rule `direct-client`: `psql`, `mysql`, `mongosh`,
  `mongo`, `redis-cli`, Kafka console tools, `kcat` and `curl` pointed at a host
  that `~/.agents/connections.json` labels production ask (strict), and deny
  on an obvious write. `agents/path_check.shadowed_commands()` finds user PATH
  executables that hide a system command (wired into doctor separately).
  Tests: `tests/test_agents_guard_parsing.py`.
- **A careful prod read is never stopped (2026-12-25).** `agents/guard_reads.py`
  proves that a command only reads, and then `kube-mutate`, `http-mutate`,
  `cloud-mutate`, `db-client`, `direct-client` and `aws-cli` do not fire. Reads
  it proves: a `kubectl`/`helm`/`oc` read subcommand after known global flags
  (`set` in `-o custom-columns=SET:...` is data). A `curl` GET, `-G`, or a POST
  whose every http(s) URL ends in a read-only query API (`/_search`, `/_count`,
  Prometheus/Loki `/query`, Grafana `/api/ds/query`). `aws logs start-query`,
  an `s3 cp`/`sync` from `s3://` to a local path, and an Athena query whose SQL
  only reads. `mysql -e` and `psql -c` with read-only SQL (allow-listed
  options and built-in functions only),
  `redis-cli` read commands and scan modes, `mongosh --eval` with allow-listed
  calls, `kcat -C`/`-L`, and a console consumer with no `--group`. Every proof
  fails closed: an unknown option, a comment or escape in SQL, a computed call
  in JavaScript, statements in a file or on stdin, an interactive client, or a
  word spliced in from a function or array is not proven, and the rule
  decides as before. In whole-text fallback a match is cut at the next `;`,
  `&` or `|`, and only that command is judged, so a write after a read still
  fires. `db-client` no longer matches a client name inside a longer name
  (`fmp-mysql-prod`, `mysql.connector`). A Telecontext `call_tool` with prod
  arguments stays denied, and its fix now names `call_readonly_tool`, which
  the server checks is read-only. The exact FMP prod MCP allow-lists are
  unchanged: they mirror the read-only proxy. Tests:
  `tests/test_agents_guard_prod_reads.py`.
- **Words in data are not commands (2026-12-25).** Replaying a week of stopped
  calls from session transcripts showed most prod-word stops were text, not
  actions. Four changes: (1) interpreter words (`python`, `node`, `make`, ...)
  are looked for in the commands that run, not the raw text, so "python" in a
  heredoc written to a file, an `echo` argument or a commit message no longer
  forces whole-text matching. (2) Python code from a heredoc or `-c` that
  provably cannot start a process is taken out for program rules
  (`db-client`, `kube-mutate`, `aws-cli`, `git-push`, ...): a script that
  edits a doc naming `mysql` runs no client. The proof is an allow-list over
  the syntax tree (`agents/guard_pycode.py`): it must parse, import only
  listed modules (`os`/`sys` only with read-type attributes such as
  `os.path`, `sys.argv`), name no dynamic-lookup builtin (`exec`, `eval`,
  `getattr`, `vars`, `__import__`, ...) and touch no dunder or spawn-type
  attribute. Perl, Ruby and Node code always stays in view. Text rules
  (`sql-destructive`) still read it. Nothing is taken
  out when the code expands `$(...)`, its output is piped to anything but a
  text tool, or the line runs or sources a file. (3) A function definition
  must be a whole word: `r.text()` in JavaScript given to `$B js` made every
  `$B` an unexpanded function. (4) curl's `-D` (dump headers) is not read as
  `-d` after lowering. A variable set on the line to an interpreter or a
  rule's program (`G=python3`, `K="kubectl --context prod"`) keeps whole-text
  matching, with the value also put back in place of `$K`. Replay: 122 →
  50 `db-client`, 17 → 4 `shell-unresolved`, 11 → 8 `http-mutate` stops;
  each call that became allowed was checked by hand and was a read or text,
  none a write, and none became stricter. Tests:
  `tests/test_agents_guard_inert_code.py`.
- **Your server suites live in your config (2026-12-25).** The prod
  read-tool allow-lists applied to one built-in server-name prefix. That
  prefix is the developer's own fact, so it moved to a rule pack,
  `~/.agents/guard-pack.json` (`agents/guard_pack.py`, format in
  [docs/guard-pack.md](../../guard-pack.md)). The repo keeps the general
  rules: read tools of common MCP servers by store, Grafana always counts as
  prod, the read-verb rule for other prod servers. No pack means no suite (a
  fresh install). A pack that cannot be used fails closed: every refusal a
  suite could give stays, the read-verb rule is added, and nothing passes that
  did not pass before. `agents sync` writes the pack once when it is missing
  and the registry shows a suite (a shared launcher whose first argument is
  the rest of the server name). The pack is protected like `guard.json`.
  Before/after: a 14,288-row table (every suite server × every known read
  tool and 30 verbs, direct and through mcp-lazy) was identical. Tests:
  `tests/test_agents_guard_pack.py`, `tests/test_no_company_names.py`.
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
