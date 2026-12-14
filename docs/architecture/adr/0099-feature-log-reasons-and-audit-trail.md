# ADR-0099: Every failure gets its reason, gates and stops are not failures, and an audit trail

- **Status:** Accepted
- **Date:** 2026-12-14
- **Related:** ADR-0098 (feature log and rule-based autofix), ADR-0096/0097 (daily health check, issue ledger),
  ADR-0092 (no cloud models)

## Context

The first full day of the feature log (2026-12-14) had 56 failed command runs and 19 runs with no end line:

- 53 of the 56 failures were `exit:1`/`exit:2` with **no message, no error type and no file:line**. A command
  that prints its error and returns 1 (the usual way here) left nothing to match. The remedies table, the
  local-model triage and autofix all had nothing to act on, and every reason had one fingerprint.
- 42 of them were `agents precommit run` **blocking** a commit: the gate working, counted as a failure. They
  also came from the test suite: `tests/test_agents_precommit.py` copied `os.environ` at import time, before
  the sandbox fixture moved the feature log, so its git hooks wrote into the developer's real log.
- 10 of the 19 open runs were MCP servers (`mcp`, `agents.mcp.wrap`) that their client stopped with SIGTERM.
  They were reported as **stalls**, which hid real hangs.
- Automatic actions were in `fixes.jsonl`, a plain file. Nothing recorded the decisions that changed
  nothing ("no rule for this failure"), what a local model answered, or who marked an issue fixed. No record
  could show that a line had been edited or removed. A fix that did not hold was repeated every day.

## Decision

All changes are additive (old lines, old `fixes.jsonl` rows and old readers keep working).

1. **Reason of a failed exit.** A command span (`featurelog.command`) wraps `sys.stderr` in a tee that keeps the
   last 4 lines (everything else is delegated to the real stream; it is given back when the span ends). A
   non-zero exit records them as `msg` (secrets masked, 300 characters), and the fingerprint includes the
   normalised reason, so different failures of one command are different issues and the same one stays the
   same. Sub-feature spans are unchanged.
2. **`cwd`** on the start line of a run's first command (`~`-shortened, not masked: the masker treats long
   paths as keys). It shows which repo a gate or a sync ran in.
3. **Verdicts.** `featurelog.verdict(reason)` marks the running command's non-zero exit as `refused` (with
   `code` and `msg`). `failed()` does not count it; the tree counts it as a good run. Used by
   `agents precommit run` for name/secret refusals only. A broken scanner or config stays a failure.
4. **Stop signals.** A command span installs a SIGTERM/SIGHUP handler only where the default action is still
   set, and only in the main thread. It writes a `stopped` end line with `signal` for every open span,
   restores the default action and sends the signal again. The process dies exactly as before (exit status
   -15/-1). A program's own handler is never replaced. A SIGKILL or crash is still a stall.
5. **Audit trail** (`agents/health/audit.py`): `~/.agents/logs/audit/YYYY-MM-DD.jsonl`, hash-chained across
   days with the MCP gate's `AuditLog`. Every line has `action`, `actor` (`auto` inside a scheduled job, else
   `developer`), the feature-log `run`/`job`/`feature`, and the facts. Actions: `fix` (every write to
   `fixes.jsonl`), `undo`, `autofix` (decision `repair`/`requeue`/`no-rule`/`recurred`/`escalated` with the
   reason), `triage` (the local model, its answer), `marked-fixed` (issue, note). Writing never raises. It is
   not pruned. `workgraph agents health audit [--days N] [--json]` lists it and `--verify` checks the chain
   (exit 1 on a problem).
6. **Fix follow-up.** A fix made by autofix carries the failure fingerprint (`Fix.fp`, default `''`). If the
   newest failure predates the last fix, nothing is repeated. If it failed again after a fix, the trail gets
   `recurred`. After 2 fixes in 7 days it is `escalated`: the same fix is not made again, and the issue stays
   open for a code or setting change (`health brief`).
7. **Tests never write the real log**: the pre-commit tests build the git environment at call time.

## Consequences

- Every failed command now has a reason the rules, the local-model triage and the person can read. Old
  reasonless issues stop being sighted and go quiet by the existing 3-ok-runs rule.
- Gate refusals and client-stopped servers no longer appear as failures or stalls.
- Every automatic decision can be answered later: what, why, by which job, with which undo, and whether it
  held. Tampering with the trail is detected.
- Cost: one stderr tee per command (a deque of 4 lines), one small chained line per decision.
- Still out of scope: patching code automatically (ADR-0096 tier C). Escalation names what needs a person.
