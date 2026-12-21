# ADR-0036: Persistent failed-job trend (R34 Option B) — scope options

- **Status:** Accepted — Option (a), reset policy (a1) (reset on `mark_succeeded`)
- **Date:** 2026-08-15 (decided 2026-08-22)
- **Related:** R33 / R34 (`docs/architecture/RISKS.md`),
  [Investigation 036](../investigations/investigation-036-failed-job-recovery-and-visibility-gap.md),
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

**Option (a), reset policy (a1) — human decision 2026-08-22.** A new
`job_failure_trends` table (migration 11), keyed by `coalesce_key`, updated
on every transition to terminal `FAILED`; `failure_count` resets to 0 (row
deleted) on the next `mark_succeeded` for the same `coalesce_key`. (a2)/(a3)
are not pursued — (a1) ties the reset to an observable event (a successful
sync) rather than a wall-clock window, avoiding the determinism tension
(a3) would introduce.

## Consequences

- Added migration 11 (`job_failure_trends`); `JobStore.mark_failed` upserts
  the trend row (increment `failure_count`, bump `last_failed_at`) on
  **every** call, not only the terminal-FAILED branch — the residual gap is
  a job that fails once, goes to a backoff-pending retry, and has that
  pending row cancelled by `enqueue_debounced` before ever exhausting
  retries into terminal FAILED, so only recording on every attempt survives
  that reset with any memory of the prior failure. `mark_succeeded` deletes
  the row for that `coalesce_key` (a1). Jobs with no `coalesce_key` are not
  tracked (nothing to survive a coalesce reset for).
- `inspect_data_dir` reads `job_failure_trends` when
  `schema_version >= 11` (gated the same way as `repo_group_count` etc.);
  `DataDirHealth.failure_trend_count`/`failure_trends` follow the existing
  `None`-means-"predates schema" convention. `doctor`'s CLI summary and
  `WARNING`/`rc=1` gate were extended with a `trending_failure_surfaces`
  line, parallel to `failed_job_surfaces` (R34).
- Tests added: "FAILED → enqueue_debounced (fresh row) → trend still
  visible" and "trend clears on mark_succeeded" in `tests/test_db.py`; a
  `doctor` surfacing test in `tests/test_doctor.py`. R33's
  `tests/test_watch.py::test_startup_resignals_all_active_repos_on_restart`
  re-run green, confirming no coalesce/restart regression.
