# ADR-0036: Persistent failed-job trend (R34 Option B) — scope options (DRAFT)

- **Status:** Draft — **Decision PENDING — awaiting review**
- **Date:** 2026-08-15
- **Related:** R33 / R34 (`docs/architecture/RISKS.md`),
  [Investigation 036](../../decisions/investigation-036-failed-job-recovery-and-visibility-gap.md),
  `src/workgraph/db/__init__.py` (`JobStore.enqueue_debounced`),
  `src/workgraph/doctor.py` (`DoctorReport` / `inspect_data_dir` / `run_doctor`),
  `src/workgraph/discovery/models.py::coalesce_key_for`,
  schema migrations in `src/workgraph/db/__init__.py` (`_MIGRATIONS`, currently
  versions **1–10**)

> **DRAFT ONLY.** No schema migration, no implementation. Decision unresolved.

## Context

### R34 as recorded (exact residual + Option B deferral)

From `docs/architecture/RISKS.md` R34 (mitigation cell, after Option A
landed):

> **Mitigated 2026-08-01 (Option A, human decision):** `workgraph doctor` now
> surfaces terminal `FAILED` jobs point-in-time, read-only… **Option B
> (persistent cross-row failure history / new migration) was deliberately not
> built** — that tradeoff was already weighed in Investigation 036 and settled
> by explicit human decision on 2026-08-01; **residual gap named explicitly: a
> mid-backoff or just-reset cycling repo still shows nothing at the moment
> `doctor` runs.**

R34’s risk cell also states the mechanism that creates the gap: after
terminal `FAILED` (or mid-backoff `pending`), any later `signal()` produces a
**brand-new `attempts=0` job** via `enqueue_debounced()`’s coalesce logic,
which only special-cases `pending`/`running` — so there is **“no cross-row
memory anywhere (`attempts` resets to 0 on every fresh row) of how many times
this has actually happened.”**

### `enqueue_debounced` / `coalesce_key` (precise behavior)

- Per-repo sync keys: `coalesce_key_for(repo_id)` → `repo-sync:{repo_id}`
  (`discovery/models.py:170-172`).
- Correlate keys: `correlate_coalesce_key(group_id)` (used from
  `enqueue_correlate_for_repo`).
- `JobStore.enqueue_debounced` (`db/__init__.py:579-610`):
  1. If a job with this `coalesce_key` is **running**, return it (no new row).
  2. Else `cancel_pending(coalesce_key)` — any **pending** row for the key
     (including backoff retries) → `CANCELLED`.
  3. Else `enqueue(...)` inserts a **new** row with `attempts=0`.

Terminal `FAILED` rows are not cancelled or updated by this path; they remain
in the table while a fresh pending row becomes the live intent. Doctor’s
Option A only SELECTs `status = 'failed'` at read time — so a quiet cycling
repo can flip between “visible FAILED” and “fresh pending with attempts=0”
depending on when `doctor` runs.

### Doctor today (point-in-time only)

- `DoctorReport.failed_job_surfaces` (`doctor.py:144-154`, populated
  `392-406`).
- `inspect_data_dir` (`doctor.py:157-229`) counts
  `SELECT COUNT(*) … WHERE status = 'failed'` and lists up to
  `_FAILED_JOBS_DETAIL_CAP` detail rows.

**What R34 tests assert vs do not assert** (`tests/test_doctor.py`):

| Test | Asserts | Does **not** assert |
|------|---------|---------------------|
| `test_inspect_data_dir_surfaces_terminal_failed_job` | One terminal FAILED visible with path/attempts/error | History across a subsequent `enqueue_debounced` reset |
| `test_inspect_data_dir_failed_job_without_path_payload_does_not_raise` | `graph.correlate` FAILED without `"path"` does not raise | Trend / cycling |
| `test_doctor_cli_exits_nonzero_and_warns_on_failed_job` | CLI WARNING + rc=1 when FAILED present | Visibility after coalesce reset |
| `test_doctor_cli_exits_zero_when_no_failed_jobs` | Clean tree → rc=0 | That a recently-reset cycling repo is detectable |

That last column is exactly R34’s residual gap (cycling-repo / mid-backoff
invisibility).

### Migration numbering baseline

Built-in `_MIGRATIONS` currently ends at **version 10**. Any Option B table
would be **migration 11+** following the existing `(version, sql)` tuple
pattern in `src/workgraph/db/__init__.py`.

## Options

| ID | Option | Shape |
|----|--------|-------|
| **(a)** | New persisted table keyed by `coalesce_key` | e.g. `job_failure_trends(coalesce_key PRIMARY KEY, failure_count, first_failed_at, last_failed_at)` updated on every transition to terminal `FAILED` (and optionally on each `mark_failed` attempt). Survives job-row cancel/replace. **What resets the counter?** Review must pick one (or combine) of: **(a1)** reset on `mark_succeeded` for that key; **(a2)** reset only via explicit admin/CLI action; **(a3)** decay/reset after a time window (e.g. N days since `last_failed_at`). **Determinism tension:** (a3) makes `doctor` output depend on wall-clock relative to the window — a status query that can flip “warning” → “clean” solely because time passed, without a successful sync. That conflicts with VISION’s determinism principle unless the window and clock source are documented as an intentional, explainable exception (and preferably injectable for tests). |
| **(b)** | Extend the existing `jobs` row schema | Add columns on `jobs` (e.g. `lifetime_failures`). **Feasibility check (from code, not assumption):** `enqueue_debounced` **cancels pending and INSERTs a new row**; it does not revive `FAILED` rows. Failure history on the old row therefore does **not** automatically follow the new intent unless logic changes to UPDATE-in-place instead of INSERT. So (b) is **not viable as a drop-in column add** without also changing coalesce semantics (resurrect FAILED / stop inserting fresh rows). Presenting (b) as “just a migration” would be misleading. |
| **(c)** | Accept Option A as permanent | Close R34’s residual-gap sentence as an **accepted limitation** (point-in-time FAILED only); no new state. Matches “do nothing further.” |

## Tradeoffs

| Dimension | (a) Trend table | (b) Columns on `jobs` | (c) Accept A |
|-----------|-----------------|----------------------|--------------|
| New state / migration | Yes (v11+) | Yes, but insufficient alone | None |
| Survives coalesce reset | Yes (if keyed by `coalesce_key`) | Only with coalesce rewrite | N/A |
| Interaction with R33 coalescing | Must not break “exactly one pending job” on restart — protected today by `tests/test_watch.py::test_startup_resignals_all_active_repos_on_restart` (R33) | High risk if INSERT→UPDATE changes cancel/running rules | None |
| Determinism | (a1)/(a2) OK; **(a3) flagged tension** | Depends on rewrite | Status quo |
| Doctor UX for cycling repos | Can surface “failed N times, last at …” even when no current FAILED row | Only if rewrite lands | Still blind mid-cycle |

## Decision

**PENDING — awaiting review.**

In particular, reviewers must explicitly choose a **counter-reset policy**
among (a1)/(a2)/(a3) (or reject (a) entirely) — that question must not be
left implicit at implementation time.

## Consequences

- **If (a) is chosen,** then: add migration 11+; update `mark_failed` /
  `mark_succeeded` (and possibly `enqueue_debounced`) to maintain the trend
  row; extend `inspect_data_dir` / CLI WARNING to read trends; add tests for
  “FAILED → enqueue_debounced → trend still visible”; document reset policy;
  re-run R33 coalesce restart test to prove no regression.
- **If (b) is chosen,** then: first redesign coalesce so history is not
  stranded on cancelled/failed rows (likely UPDATE-in-place for the key) —
  treat as a jobs-lifecycle ADR amendment, not a cosmetic schema tweak.
- **If (c) is chosen,** then: amend RISKS.md R34 residual line to “accepted
  limitation”; no migration; doctor remains point-in-time only.
