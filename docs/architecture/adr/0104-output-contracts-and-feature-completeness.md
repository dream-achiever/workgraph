# ADR-0104: Output contracts and feature completeness: incomplete runs, known skip reasons, per-feature complete checks

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related:** ADR-0076 (schedule), ADR-0082 (improve feature manifests), ADR-0096/0097 (daily health,
  feature status), ADR-0103 (no silent failures), ADR-0077 (study pack and gate), ADR-0083/0084
  (career leads)

## Context

A scheduled job counted as `ok` when its steps exited 0. That did not show that the job did its
work:

- the study tick only starts a background writer, so a run could be `ok` and leave no pack, or a
  pack with no PDF;
- `Job.writes` was a list of paths that nothing checked after a run;
- a skipped run (`deferred`) could carry any reason, or none, and health accepted it;
- an input a job expects (`expects`) could be missing every run, and each run only counted it as a
  gap;
- no user-facing feature (study, career leads, brief, health) had a machine check that its whole
  output was there today.

## Decision

1. **Output contract on `Job.writes`** (`schedule/contract.py`). Each entry is either a plain path
   string, as before, which means "exists", or a dict
   `{path, fresh_within, min_bytes, json, check: "module:func"}`. `path` takes `~` and globs; the
   newest match is checked. `fresh_within` (`90m`, `26h`, `8d`) counts back from the **end of the
   run**, so a weekday job is not stale at the weekend. A folder's freshness is that of its newest
   direct entry, because directory mtimes do not show writes. `check(path, now) -> str` returns ""
   for ok or a reason. A raising check is recorded through `report.exception` (ADR-0103) and
   counts as invalid.
2. **New run state `incomplete`** (`schedule/runner.py`). After an `ok` run the runner verifies the
   outputs. A broken one turns the run into `incomplete` and records
   `contract: [{path, cause, why}]` in history and state. The causes are `output-missing`,
   `output-stale` and `output-invalid`. `last_success` still moves, so when a job is due does not
   change; health reports the run instead. A failed run is not checked.
3. **Built-in contracts in code** (`schedule/contracts.py: BUILTIN`). Every job that workgraph
   defines has one, and a test bans a new job without one. A job whose first step is not
   `workgraph` keeps its own `writes`. A dict contract the developer set
   (`workgraph agents schedule contract JOB --writes ...`) wins over the built-in one.
   `schedule status` prints a contract verdict per job, checked at the last run's end.
4. **Known skip reasons** (`health/contracts.py`). A deferred run's reason must be a precondition
   kind (network, route, host, command, ac-power, not-low-power, idle-minutes) or one of
   office-hours, model-hours, quiet-hours, requires-unmet, deferred. An empty or unknown reason is
   the issue `skip-reason-unknown`. An `expects` input missing in 3 runs in a row is the issue
   `input-missing`.
5. **Per-feature complete checks** (`improve/complete.py`). A `feature.toml` declares
   `[[complete]] name, entry = "module:func"`, where `fn(ctx) -> Verdict` returns complete,
   incomplete (why) or skipped (why). The first four checks:
   - **study:** today's due pack passes the gate, has every section, and each answer traces to a
     source;
   - **career-leads:** every enabled source answered or failed, a moved board stays shown, and the
     board renders;
   - **brief:** an open slot delivered every section;
   - **health:** a fresh health.md and ledger, and a liveness verdict for every enabled job.

   `health status` shows one line per feature. Every other scheduled job, workgraph's own or
   personal, gets its line from `health/job_complete.py`: its output contract checked at its last
   run's end (complete), a known skip reason or `disabled` (skipped), or the exact gap
   (incomplete: broken output, failed or never ran, or no contract, with the
   `schedule contract JOB --writes` command that sets one).
6. **End-to-end smoke tests** `tests/test_e2e_<feature>.py`, marked `e2e`, run the real command
   line interface (CLI) and schedule runner in a temporary home folder, inside `scripts/check.sh`.
   They cover study, career leads, brief, health, schedule tick, evolve and graph core, and each
   takes under 20 s.
7. **Study gate over 7 days** (`tests/test_study_gate_seven_days.py`). With a frozen clock, a fake
   index and a fake local model, 7 office days in a row must pass the gate.

## Consequences

- An `ok` run that left no output now shows in health with the path, not as a silent success.
- Old `schedule.json` files load unchanged: plain strings stay plain, and personal jobs get only
  an exists check on what they already declared.
- A new built-in job must declare a contract, or the test fails.
- The 2026-12-19 root-cause fix: a list lead-in such as "A typical pattern is:" was fact-checked
  as a claim and was always unsupported, which failed `grounded`. Such a lead-in is no longer
  checked.
