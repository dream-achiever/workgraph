# ADR-0060: Stage and apply for human-only hub files (plan v3, wave 3)

- **Status:** Accepted
- **Date:** 2026-11-14
- **Related:** [product plan v3](../product-plan-v3/README.md) item D2; findings
  F43, F44; ADR-0056 (B3.1 `mcp stage`), ADR-0053 (triggers), ADR-0043 (hooks)

## Context

The guard keeps `hooks.json`, `chains.json`, `guard.json` and each client's
hook settings human-only, which is right. But only MCP changes could be staged
(`mcp stage`). For every other file, an agent that wanted a change wrote a
README with a merge block or an `apply-*.sh` script in `~/.agents/pending/`.
The developer then had to read shell, merge JSON by hand, and remember that the
step existed. Nothing tested a proposed hook before it ran on every prompt.

## Decision

- One proposal format for five kinds: `hooks`, `triggers` (`hooks.json`),
  `chains` (`chains.json`), `guard` (`guard.json`: `allow`, `extra_deny`,
  `extra_prod_words`, `enabled`) and `client-hooks` (the client's own hook file,
  `--client NAME`, `NAME` = the client's event name). A proposal is one JSON
  file in `~/.agents/pending/proposals/` holding the entry, `--why`, who staged
  it, and an optional test.
- `agents pending stage KIND NAME --value JSON|--value-file F [--remove]
  --why TEXT [--test-file F]` validates the entry as its reader would (hook
  events, trigger regex and message, chain steps `skill:`/`mcp:`, guard
  regexes, client event names), refuses secret-looking values, checks that the
  live file accepts the merge, and adds one todo. Agents may run it.
- **Tests:** for hooks, a list of `{input, expect}` (stdin; expected stdout
  substring, or `{"exit": N, "stdout": "..."}`); for other kinds,
  `{"command": "..."}`. A staged test is agent-written shell, so it runs only
  after the developer chose to: `pending show --run-tests` (human-only in the
  guard; plain `show` prints the command and runs nothing), or `pending apply`
  after the developer answered yes to a prompt that lists every command. It runs
  under macOS `sandbox-exec` (no network, writes only inside a throwaway home
  that holds the merged file), with a short allow-listed environment (no tokens
  or cloud credentials from the caller) and a 10-second limit. Without
  `sandbox-exec` the test is reported as not run. A failing test stops apply
  before anything is written unless `--skip-tests`.
- `agents pending apply [ID ...] [--yes]` stacks every chosen proposal per
  target file, shows **one** combined diff, asks **once**, backs each file up
  (`agents restore STAMP`), writes it, moves the proposals to
  `proposals/applied/`, closes their todos and runs sync. `pending reject ID`
  moves the proposal to `proposals/rejected/` and drops its todo. Nothing is
  deleted.
- Lists merge by appending items that are not already present (guard lists,
  client hook groups); `--remove` takes the same items out. Objects are set or
  removed by name.
- The guard's `hub-human-only` rule now covers `pending apply|reject`;
  `pending stage|list|show` stay open to agents.
- The doctor reports staged proposals (info) and warns about hand-written
  `apply-*.sh` files and `*proposal*.md` files in `pending/`, naming
  `agents pending stage` as the fix. `pending list` also shows staged MCP
  changes, so one command shows everything waiting.

## Consequences

- Rollouts no longer end with shell scripts for the developer to read.
- `agents restore` brings back an earlier file. It cannot remove a file that
  did not exist before apply (for example a first `guard.json`); the backup
  folder then holds nothing for it, and the doctor shows the new file.
- Running a staged test runs agent-written shell. That needs a human decision
  first and happens inside a sandbox; once applied, a hook command runs
  unsandboxed in every session, which is why the developer reads it in the diff.
