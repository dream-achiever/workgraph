# Items (plan v4)

## E10. Learn from daily tooling commits (F63). Done, ADR-0063

`agents learn source|scan|list|show|decide|check|status|forget`. It keeps a ledger per (source, commit). Themes are
data. A decision is one of adopted, planned, site-specific, duplicate or skipped. `check` exits 1 for an unscanned,
undecided or rebased commit, or for a decision whose item is missing from the plan. Scans run with each brief, and
the session start shows the count. Skill: `workgraph-learn`.

## E11. Jobs with preconditions and event triggers (F64, F70; extends v3 E2)

1. A job in `agents schedule` has `steps` (commands run in order, each with a timeout) and `requires`, a list of
   preconditions: `host:NAME[:PORT]` reachable, `route:CIDR` in the routing table, `command:ARGV` exits 0 (for a
   VPN or login check the user owns), `ac-power` and `not-low-power`.
2. `ensure` per precondition, optional: a user command that tries to establish it (for example, connect the VPN),
   then waits up to `ensure_wait_minutes`. If it still fails, the run is **deferred**: it is recorded as deferred,
   not failed, and nothing runs (Principle 17).
3. Triggers besides the clock: `on: network-change` (launchd `WatchPaths` on the system network configuration),
   `on: wake`, `on: login`, plus a fallback interval. `once_per_day_after_success: true` makes every trigger after
   a successful run that day exit at once.
4. One report per run (steps, durations, exit codes, deferred reason), one notification, and a hub todo when a
   step asks for human review (exit code 3 by convention).
5. `brief` and `learn` become jobs of this dispatcher. Their own LaunchAgent goes away.

## E12. Source preflight, blockers first (F65)

1. `workgraph agents preflight [--only NAMES] [--json] [--ensure]` checks every MCP server and connection in the
   registry. It checks the routing table and DNS first, which is instant, then makes one bounded probe per
   source. All checks run concurrently, and the total time is the slowest check.
2. The output starts with **blockers**: each unusable source with its reason (`no route`, `dns`, `401`,
   `timeout`, `login expired`) and the fix command. Usable sources follow. `--json` prints
   `{source: {usable, reason, ms}}`.
3. A trigger can tell agents to run it before any evidence-gathering task, so a run never finds a dead source
   halfway through.

## E13. Job self-repair: a remedies table as data (F66)

1. `~/.agents/remedies.json`: `{match: [substrings or regex], remedy: text, repair: optional command}`. Built-in
   rows cover a local model runtime that is down, a dirty tree, a branch checked out where a detached tag is
   expected, network errors and expired logins.
2. A job failure is matched against the table, and the first match is shown in the report and the notification.
   A `repair` runs automatically only if it is on an allow-list of local, reversible actions (start a local
   service, pull a local model). It never edits code or config.
3. When nothing matches, an optional advisory note comes from a local model through `agents delegate`. It is
   marked as a local draft and never acted on.
4. Coverage check: a job can declare its expected inputs (for example, every repo in a registry). A missing input
   is reported as a gap, not skipped silently.

## E14. Stage a model-proposed patch, tested in a sandbox (F67; extends ADR-0060)

1. `agents pending stage patch --repo PATH --diff FILE --tests "ARGV" [--only-file PATH]` refuses a diff that
   touches files other than the allowed one, or that adds, deletes or renames files.
2. The diff is applied in a throw-away copy. The tests run under `sandbox-exec`, with no network, writes only in
   the copy, and an allow-listed environment. Without `sandbox-exec`, the patch is staged as `untested`.
3. `pending show` displays the diff and the test result. A human runs `pending apply`, which runs `git apply` in
   the repo. Nothing commits or pushes.

## E15. Result shaping for oversized tool results (F72)

1. Per-tool rules in the proxy: `fields` (a JSON path allow-list), `max_items` and `max_bytes`. The full result is
   stored locally, and the agent gets the shaped result with a note on how to fetch more.
2. `agents gate report` lists the tools whose results were cut most often, so the rules can be tuned.

## E16. Query-cost guard for production data servers (F73; extends ADR-0056). Done, ADR-0072

1. One more proxy layer per MCP server in the registry: a rule set per store kind (document, key-value, SQL,
   log/stream) as data, applied to every `tools/call` before it reaches the server. It refuses or rewrites (row
   limit, server-side time limit), never widens.
2. Planner-only pre-flight where the store has one (`explain` without execution, `EXPLAIN`): a full scan or an
   unreadable plan is refused. Unknown tools, pre-flight errors and timeouts refuse (fail closed).
3. Defaults ship with workgraph; a user policy file can only tighten them (smaller numbers, merged deny lists,
   intersected allow lists). A broken file means the defaults.
4. A refusal is a tool result with `isError` and the reason, so the agent can change its query; the audit line
   names tool and rule, never argument values. `agents gate report` counts refusals per rule.

## E17. Plan status checked against evidence (F74). Done, ADR-0073

1. A tracker file per plan: items with status, owner and evidence checks (`path`, `grep`, `no_grep`, `glob_min`,
   `git_ancestor`, or a test command). Manual evidence needs a `verified` date and expires.
2. `agents plan check` fails when a `done` item's evidence fails, when an open item's evidence all passes (stale),
   or when the generated status block in the plan README differs; `--write` regenerates it.
3. `--freeze VERSION` says whether a plan version can be frozen (no open or stale items). It never tags.
4. workgraph's own `product-plan-v*` status tables move to this, and `learn check` reads the tracker for item ids.

## D7 extended. Deployed-ref drift (F68; extends v3 D7)

1. Tag series by pattern: semver, prefixed semver and date series (`prefix-YYYY.MM.DD[-N]`). "Newer" means newer
   within the same series.
2. `--proof-command ARGV`: a user command that prints JSON (`{tag, commit, proven: bool, evidence}`) for a
   candidate. workgraph cross-checks the commit against `git ls-remote` and records the evidence. Without a proof,
   a candidate stays a candidate.
3. Rollback: report when the proven tag is older than the pin.
4. Recovery candidates: tags newer than an incident's tag, listed for the user to prove.
5. Apply touches only the pin (and its detached, clean checkout). A dirty tree or a checked-out branch is reported
   and skipped (E13 remedy).

## D10. Credential fallback and secrets already pushed (F69)

1. `agents connections` can hold an ordered list of credential sources for one connection (Keychain item,
   git-ignored env file, environment variable). A probe tries them in order and reports `credentials_tried` (names
   only, never values).
2. `workgraph preflight --history [--since REF]` scans pushed history for secrets. Each finding names the commit,
   path and rule (never the value), lists which remote branches contain it, and opens a hub todo to **rotate** the
   secret. It never rewrites history.
3. Secret-file watch (v3 D5) also flags a secret file that git tracks.
4. Done, ADR-0074. `agents precommit install` adds a pre-commit hook to a repo: secret scan of the staged diff with a reviewed
   baseline (only new findings fail), refuse env files and data dumps by name pattern from config, block when the
   scanner is missing. Never bypassed by the agent (F75).

## E18. Scored replay bench for prompts, skills and models (F76). Done, ADR-0075

1. `agents bench run --cases DIR` replays labelled cases (input, expected fields) through a named prompt or skill step
   on a chosen model and scores each expected field.
2. Each run appends one ledger line: commit, model, prompt/skill hash, score per case, preconditions. A run whose
   preconditions are not proven is stored with `valid: false` and never becomes the best run.
3. `agents bench compare` prints the delta against the best valid run; a prompt or skill change is accepted only with
   a run that is not worse. The local-model eval (job G) is one bench suite and decides model routing per task.
