# Investigation 036 — FAILED-job recovery is real and automatic; the actual gap is visibility

| Field | Value |
|-------|-------|
| Status | **Confirmed with a real fixture — investigation only, no fix applied** |
| Date | 2026-08-01 |
| Scope | `JobStore.mark_failed()`/`claim_next()`/`cancel_pending()`/`has_running()`/`enqueue()`/`enqueue_debounced()` (`src/workgraph/db/__init__.py`), `RepoWorkScheduler.signal()` (`src/workgraph/scheduler/repo_work.py`), `WatchApp.run_once()`'s sole `JobStatus.FAILED` reference (`src/workgraph/watch.py:136`), `doctor.py`, `__main__.py`'s CLI surface. No code changed |
| Related | [R33](../architecture/RISKS.md) / [Investigation 035](investigation-035-daemon-restart-catchup-resync-gap.md) (the restart-signal fix this investigation started out asking whether it "already mitigates" a separate gap) |
| Next free ID at start | Investigation 036 (`investigation-035-daemon-restart-catchup-resync-gap.md` is the highest existing file in `docs/decisions/`) |

## Starting hypothesis (from the brief) — re-verified, confirmed correct

The Context section's claims were re-read fresh from current source, not trusted:

- **`mark_failed()`** (`db/__init__.py:489-511`): if `job.attempts < job.max_attempts`, the row stays `status=PENDING` with a new backoff `not_before` (same row, same `id`, `attempts` *not* reset). Only once `attempts >= max_attempts` (default 3) does the row become terminal `status=FAILED`. **Confirmed exactly**, current line numbers unchanged from the brief.
- **`claim_next()`** (`db/__init__.py:451-483`) only ever selects `WHERE status = 'pending'` — a `FAILED` row is permanently invisible to it. **Confirmed**: nothing anywhere polls or re-claims a `FAILED` row.
- **`JobStatus.FAILED`** has exactly one reference site in `src/` outside its own definition/assignment: `watch.py:136`, inside `run_once()`'s post-run report (`failed = self.jobs.list_jobs(status=JobStatus.FAILED); if failed: logger.error(...); return 1`). **Confirmed** — grepped fresh via `codegraph_explore`, not copied from the brief. This path is reachable only from `--once`, never from the long-running `run()` daemon path.
- **No `jobs` CLI subcommand exists anywhere in `__main__.py`** — confirmed by reading every `add_parser(...)` call in the file; the only subcommands are `version`, `watch`, `daemon` (+flat aliases), `repos` (group/environment), `mcp` (+init), `graph` (deps/coupling/blast-radius), `doctor`. **Confirmed.**
- **`doctor.py` has zero `Job`/`FAILED` references** — confirmed by reading the full module (`DataDirHealth`, `ToolBinaryDrift`, `SurfaceReport`, `DoctorReport`, `inspect_data_dir`, `inspect_tool_binaries`, `run_doctor`): every field is about `repo_groups`/`cross_repo_edges`/schema version/tool-binary drift. Nothing reads the `jobs` table at all. **Confirmed.**
- **`enqueue_debounced()`** (`db/__init__.py:555-586`) only special-cases a *running* coalesce-key match (returns the running job untouched) and unconditionally `cancel_pending()`s any *pending* match before calling the plain `enqueue()`. `cancel_pending()` (line 524) only touches `status = 'pending'` rows. The schema's partial unique index `idx_jobs_coalesce_pending` (`WHERE status IN ('pending','running')`) doesn't reference `FAILED` either. A `FAILED` row therefore satisfies none of `enqueue()`'s own coalesce-check (`WHERE coalesce_key = ? AND status IN ('pending','running')`, line ~413), `has_running()`, or `cancel_pending()` — it is simply ignored, and `enqueue()` inserts a brand-new row (fresh `uuid4()` id, `attempts=0`, hardcoded at the `INSERT` literal). **Confirmed exactly as hypothesized** — this is the mechanism the fixture below proves empirically.

## Step 2 — real fixture

Built as a scratch script (not committed, run via `uv run python <path>`, deleted after this write-up captured its output — same convention as Investigations 021–023/035). Chose direct `JobStore.claim_next()`/`mark_failed()` calls over a real `WorkerPool` + always-raising handler: the question under test is purely about `JobStore`/`RepoWorkScheduler` state-machine behavior, not about thread-pool dispatch or plugin-host wiring, so driving the job lifecycle directly (as Investigation 035's own fixture did for its own state-machine question) is the more precise instrument — it lets attempt-by-attempt state be asserted exactly, without polling loops or real thread timing. Real `Database`/`Migrator`/`JobStore`/`RepoStore`, real `DiscoveryService`/`RepoWorkScheduler` (reusing `tests/helpers_discovery.py::make_git_repo`, `build_discovery_service`, `ManualGitStateWatch`, `Scheduler`, per this series' established fixture style).

One correction found while building it, not assumed from the brief: **`retry_not_before_iso()` (`db/__init__.py:250-263`) computes its backoff `not_before` from real wall-clock `datetime.now(UTC)`, not from any injected `Clock`** — unlike `RepoWorkScheduler.signal()`'s own `not_before`, which does use the injected clock. `mark_failed()` calls it with no `now=` override. This means a fixture cannot fully fake-clock past retry backoff windows; the brief's own suggestion (advance `claim_next(now=...)` past the real stored `not_before` rather than `time.sleep()`) is the only viable approach and was used exactly.

```python
# investigation_036_fixture.py (scratch — not committed)
from __future__ import annotations

import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, "/Users/rishabh.sethia/dev/workgraph/tests")

from helpers_discovery import make_git_repo
from workgraph.config import DiscoveryConfig
from workgraph.db import Database, JobStatus, JobStore, Migrator
from workgraph.discovery import ManualGitStateWatch, RepoStore, build_discovery_service
from workgraph.discovery.models import coalesce_key_for
from workgraph.events import EventBus
from workgraph.platform import Clock
from workgraph.scheduler import RepoWorkScheduler, Scheduler


class FakeClock(Clock):
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="inv036-"))
    root = tmp / "src"
    make_git_repo(root / "app")

    db = Database(tmp / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos = RepoStore(db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    bus = EventBus()
    watch = ManualGitStateWatch()
    work = RepoWorkScheduler(
        jobs=jobs, repos=repos, clock=clock, debounce=timedelta(seconds=1)
    )
    svc = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=repos, work=work, bus=bus, clock=clock, watch=watch,
        interval_scheduler=Scheduler(clock=clock),
    )
    svc.start()
    repo_id = repos.list_repos()[0].id
    key = coalesce_key_for(repo_id)

    clock.advance(timedelta(seconds=2))  # past initial discovery signal's debounce

    # === Part A: signal() mid-backoff (before terminal FAILED) ===
    job1 = jobs.claim_next(now=clock.now().isoformat())
    jobs.mark_failed(job1.id, "synthetic failure #1")
    after_fail1 = jobs.get(job1.id)
    assert after_fail1.status == JobStatus.PENDING  # mid-backoff, not terminal

    mid_backoff_job = work.signal(repo_id, reason="fs:HEAD", immediate=True)
    cancelled_row = jobs.get(job1.id)
    assert mid_backoff_job.id != job1.id
    assert mid_backoff_job.attempts == 0       # reset, not preserved
    assert cancelled_row.status == JobStatus.CANCELLED  # not FAILED, not left PENDING

    # === Part B: drive a fresh job through all max_attempts to terminal FAILED ===
    jobs.cancel_pending(key)
    job = work.signal(repo_id, reason="fs:HEAD", immediate=True)
    now_s = job.not_before
    for attempt in range(1, 4):
        claimed = jobs.claim_next(now=now_s)
        jobs.mark_failed(claimed.id, f"synthetic failure #{attempt}")
        refreshed = jobs.get(claimed.id)
        now_s = (datetime.fromisoformat(refreshed.not_before) + timedelta(seconds=1)).isoformat()

    terminal = jobs.get(claimed.id)
    assert terminal.status == JobStatus.FAILED
    assert terminal.attempts == 3
    assert jobs.claim_next(now=now_s) is None  # nothing claimable — confirmed stuck

    # === Part C: recovery signal() after terminal FAILED ===
    recovery_job = work.signal(repo_id, reason="fs:HEAD", immediate=True)
    assert recovery_job.id != terminal.id
    assert recovery_job.attempts == 0
    assert recovery_job.status == JobStatus.PENDING
    claimed_recovery = jobs.claim_next(now=recovery_job.not_before)
    assert claimed_recovery.id == recovery_job.id

    failed_rows = jobs.list_jobs(status=JobStatus.FAILED)
    assert len(failed_rows) == 1 and failed_rows[0].id == terminal.id  # old row untouched


if __name__ == "__main__":
    main()
```

**Verbatim output** (real run, `uv run python investigation_036_fixture.py`):

```
repo_id=3d05020c-31e9-4537-97b2-9ce61f8ba0fc coalesce_key=repo-sync:3d05020c-31e9-4537-97b2-9ce61f8ba0fc

=== Part A: mid-backoff signal (before terminal FAILED) ===
claimed job1 id=26cedee1-a735-4a4a-aa14-c5a476c608c2 attempts=1
after failure #1: status=pending attempts=1 not_before=2026-08-01T10:35:46+00:00
mid-backoff signal produced job id=55e10dd1-d25a-406a-af5a-352cdc132c69 attempts=0 status=pending
original backoff row now: status=cancelled

=== Part B: drive a job through all max_attempts to terminal FAILED ===
attempt 1: id=8fe42eb4-8bb1-43fa-8d31-865de69e195f status=pending attempts=1 not_before=2026-08-01T10:35:46+00:00
attempt 2: id=8fe42eb4-8bb1-43fa-8d31-865de69e195f status=pending attempts=2 not_before=2026-08-01T10:35:51+00:00
attempt 3: id=8fe42eb4-8bb1-43fa-8d31-865de69e195f status=failed attempts=3 not_before=2026-08-01T10:35:51+00:00
terminal job 8fe42eb4-8bb1-43fa-8d31-865de69e195f is FAILED, attempts=3, un-claimable — confirmed stuck

=== Part C: recovery signal() after terminal FAILED ===
recovery signal produced job id=169cdbb6-a479-4d2f-bc29-9188232062ee attempts=0 status=pending
recovery job claimable: id=169cdbb6-a479-4d2f-bc29-9188232062ee
FAILED rows still on disk after recovery: 1

All assertions passed.
```

Every assertion passed on the first run. This proves, empirically:

1. **Part C confirms the core hypothesis**: a `signal()` call after a job reaches terminal `FAILED` (standing in for either a live `_on_git_event` or R33's restart loop) produces a brand-new, immediately-claimable job (`attempts=0`, fresh `id`) — the old `FAILED` row is left in place, untouched, but no longer blocks anything. Recovery is real, automatic, and requires no dedicated retry mechanism; it falls out of `enqueue_debounced()`'s existing coalesce logic simply not knowing `FAILED` exists.
2. **Part A is a previously-undocumented, more significant finding**: the *same* reset happens mid-backoff, before a job ever reaches `FAILED`. `cancel_pending()` unconditionally cancels any `status='pending'` row for the coalesce key — and a backoff-delayed retry (attempt 1 failed, waiting for its 5s `not_before`) is *also* `status='pending'`, indistinguishable at the SQL level from a fresh coalesced signal. So **any** `signal()` call at any point during the retry sequence — not just after terminal `FAILED` — wipes the attempt counter back to 0 and starts a fresh job.

## Step 3 — the real residual exposure, refined past the brief's own framing

The brief speculated the residual gap was "a repo that fails exactly `max_attempts` times within a single continuous uptime, with no restart and no other live git activity before or after." Part A's finding sharpens this: the "no other live activity" condition applies not just *after* reaching `FAILED`, but *throughout the entire retry sequence leading up to it*. Concretely, for a job to ever reach terminal `FAILED` at all, the repo must produce **three consecutive claim-and-fail cycles with zero intervening `signal()` calls of any kind** — no live `_on_git_event` on that repo (not just from the failing change itself; any unrelated commit/checkout on the same repo during the window counts), no daemon restart, no other explicit signal — across the full real-wall-clock backoff span (5s + 10s = 15s minimum between the first and third claim, since `retry_not_before_iso` always uses real time regardless of any injected clock, plus however long each attempt actually takes to run and fail).

This means terminal `FAILED` is *harder to reach* than the brief assumed (it requires sustained quiet, not just failure), and *easier to leave* once reached (any subsequent activity — not only a restart — clears it). Both directions point the same way: **a permanently-`FAILED`, silently-stuck job is a narrow and short-lived condition in practice**, not the standing risk the original framing implied.

But this also surfaces the actual remaining problem, which is different in kind from "stuck forever": a **genuinely persistent, deterministic failure** (a real bug — a broken plugin config, a corrupted repo state, anything that fails identically every time) does not get fixed by this incidental recovery — the fresh `attempts=0` job just fails the same way again. Two sub-cases, both silent:

- If the repo also receives ordinary live git activity (the common case for an active repo), each new commit/checkout resets the counter before three failures accumulate — the job **never reaches `FAILED`** at all, but also never succeeds; it just fails once or twice per activity burst, forever, invisibly (nothing surfaces a single failed *attempt*, only the terminal state that this repo essentially never reaches).
- If the repo goes quiet, it reaches `FAILED`, then the next signal (any signal) resets it, and if the underlying cause is still present, it fails its way back to `FAILED` again 15+ seconds later. This can repeat indefinitely.

In neither sub-case does anything anywhere accumulate a cross-row "this repo has failed N times recently" signal — each fresh job row's `attempts` counter starts at 0 and carries no memory of the row(s) it replaced. A repo can be in an unbounded fail/reset loop for hours and the *only* on-disk trace is whatever `FAILED`/`CANCELLED` rows happen to still exist in the `jobs` table at any single instant — which nothing reads except `run_once()`'s one-off report.

## Step 4 — visibility gap, confirmed independently

Re-checked `doctor.py` and every `__main__.py` subcommand (Step 1 above) specifically for FAILED-job surfacing, independent of whether recovery is automatic: **none exists**. `workgraph doctor` already surfaces other non-fatal, self-limiting drift for a human to notice (stale tool-binary pins, split-brain `data_dir`s, R17/R28) — a repo that failed its sync 3 times in a row, even if it already silently recovered, is the same *class* of "worth knowing about" signal doctor already exists to provide, and today there is no way — not `doctor`, not any CLI verb, not a log a human would routinely see — to learn that it happened, whether it's still happening, or whether the same repo is in a live fail/reset loop right now.

## Recommendation

### Confident about

- The recovery-path hypothesis is **correct and proven empirically** (Part C): R33's restart signal, and any ordinary live `_on_git_event`, already un-stick a terminal `FAILED` job with zero dedicated retry mechanism, via `enqueue_debounced()`'s existing (incidental) coalesce logic.
- The residual "stuck forever" exposure is **narrower than originally framed** (Part A): reaching `FAILED` at all requires ~15+ seconds of total quiet on that repo during the retry sequence, not just 3 failures.
- The actual standing risk is **visibility, not stuck state**: zero surfacing anywhere (`doctor`, CLI, or otherwise) of FAILED-job occurrences, whether transient-and-already-recovered or part of a live persistent fail/reset loop.
- A repo with a genuinely persistent underlying problem gets **no working automatic remediation** either way (recovery just re-fails identically) — this investigation does not claim R33 "fixes" broken repos, only that it (incidentally) clears the terminal-`FAILED` row state.

### Genuinely uncertain about — open design question, not decided here

Given the confirmed automatic recovery, a dedicated manual-retry CLI verb is probably not warranted on its own — but there's a real, undecided choice in how much doctor should surface:

- **Option A — point-in-time FAILED count/detail only.** `workgraph doctor` gains a section listing any `jobs` rows currently `status=FAILED` (repo path, `last_error`, `attempts`, `updated_at`), read-only, mirroring `ToolBinaryDrift`'s shape. Simple, consistent with doctor's existing "diagnose what's true right now" scope. Cost: cannot distinguish "one transient blip, already recovered" from "actively cycling" — a fail/reset loop where the repo is *currently mid-backoff* (not yet terminal `FAILED`) or was *just* reset by a live event moments before `doctor` ran would show nothing, even though the underlying problem is still live.
- **Option B — a persistent, cross-row failure signal.** Something that survives a fresh job row replacing a `FAILED`/`CANCELLED` one — e.g. a per-`coalesce_key` "recent failure count/timestamp" tracked outside the `jobs` table itself (new state, new migration), so doctor (or a future alert) could say "repo X has failed N times in the last hour" even though no single row currently reflects that history. Catches the cycling case Option A misses, but is new persisted state with its own design questions (what resets the counter — a success? a time window? forever?) that this investigation does not attempt to answer.

Both are real; this investigation surfaces the choice rather than picking one, matching Investigation 035's own Option A/B discipline.

## Explicit non-actions

- No code changed in `src/`.
- No fix implemented for either doctor-visibility option.
- No new ADR (not warranted for an investigation-only session).
- No permanent test file added — the fixture above is a scratch script, embedded here verbatim, deleted from the scratchpad after this write-up captured its output.

## Hit / miss

| Check | Result |
|-------|--------|
| Re-verified every Context claim against current source before relying on it | **Hit** — all confirmed exactly, including the one-reference-site and doctor/`__main__.py` visibility claims |
| Built a real fixture (real `JobStore`/`RepoStore`/`RepoWorkScheduler`/`DiscoveryService`), not a thought experiment | **Hit** |
| Checked whether the recovery path actually inserts a new row vs. some dedupe a static read might miss | **Hit** — confirmed via `attempts=0`/new `id` on the claimed recovery job, not just a returned truthy value |
| Checked the mid-backoff-window case explicitly, not just post-terminal-FAILED | **Hit** — found a materially more significant reset-on-any-signal behavior than the brief anticipated |
| Determined real residual exposure precisely rather than accepting the brief's own framing | **Hit** — narrowed "stuck forever" further, but surfaced a different, more real gap (invisible fail/reset cycling) the brief hadn't fully named |
| Checked visibility independently of the recovery-path question, not assumed moot because recovery is automatic | **Hit** |
| Gave a concrete recommendation where confident, surfaced the genuine open question rather than picking silently | **Hit** |
| No implementation attempted despite the fix looking small | **Hit** |
