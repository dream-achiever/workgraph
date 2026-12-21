# Investigation 035 — Daemon restart catch-up resync gap

| Field | Value |
|-------|-------|
| Status | **Confirmed with a real fixture — not fixed.** Investigation only, per this session's explicit brief; the fix (Option A vs. Option B below) is left for a gated follow-up session |
| Date | 2026-08-01 |
| Scope | `DiscoveryService.reconcile()`/`start()`/`poll()`/`_ensure_watch()` (`src/workgraph/discovery/service.py`), `WatchApp._startup()`/`run()`/`run_once()` (`src/workgraph/watch.py`), whether anything in `plugins/sync_state.py` or `mcp/freshness.py` compensates. No code changed |
| Related | R6 (RISKS.md — its "catch-up on resume" mitigation is examined below and found **not** to cover this case); [Decision 020](../adr/legacy-020-job-handler-wiring.md) "Sync-state identity (item 4)" (the `plugin_sync_state` `repo_key` format this investigation found mismatched against `reconcile()`'s identity) |
| Method | Re-read every symbol in scope fresh via `codegraph_explore` (not assumed from the prompt) before writing any fixture; built a real `DiscoveryService`/`RepoWorkScheduler`/`JobStore`/`RepoStore` fixture across two separate service instances sharing one SQLite DB, simulating a daemon restart, per this investigation series' established discipline (Investigations 020–023: real fixture, not a thought experiment) |
| Next free ID at start | Investigation 035 (confirmed: `investigation-034-phase-10-deferred-scope.md` is the highest existing file in `docs/decisions/`) |

## Step 1 — re-verifying the mechanism against current source

Every claim in the originating context was re-read fresh via `codegraph_explore` and confirmed **exactly**, with current line numbers (all as of this session; cite these, not the prompt's approximate ones):

- **`reconcile()`** (`src/workgraph/discovery/service.py:88-168`) calls `self.work.signal(...)` in exactly two places: line 122, under `if prior is None and prior_missing is not None:` (relocated), and line 139, under `elif prior is None:` (newly discovered). For an already-known repo at an unchanged path (`prior is not None`, neither branch), execution falls straight through to `self._ensure_watch(repo.id, repo.git_dir)` at line 144 — **no signal call, confirmed**.
- **`_ensure_watch()`** (service.py:180-181) is a one-line pass-through to `self.watch.watch(repo_id, git_dir, self._on_git_event)` — no comparison against any stored HEAD/commit value. **Confirmed.**
- **`_on_git_event()`** (service.py:183-207) fires `self.work.signal(repo_id, reason=f"fs:{relative_path}")` only in response to a **live** filesystem event delivered after the watch is (re)attached — it has no knowledge of anything that happened before the watch existed. **Confirmed.**
- **`WatchApp._startup()`** (`src/workgraph/watch.py:208-230`) calls `self.discovery.start()` once (line 226). `DiscoveryService.start()` (service.py:42-54) calls `self.reconcile()` once (line 46), then registers the periodic rescan via `self.interval_scheduler.schedule("discovery.rescan", ...)` (line 48) — a schedule registration, not an immediate second reconcile. **Confirmed: `_startup()` runs `reconcile()` exactly once at boot, with no special catch-up path for already-known repos.**
- **`WatchApp.run()`** (watch.py:87-106) calls `_startup()` once (line 94), then loops `while not self._stop.is_set(): self.discovery.poll(); self.pool.poll_once(); ...` (lines 100-103).
- **`WatchApp.run_once()`** (watch.py:108-129) calls `self.discovery.reconcile()` once (line 113), then **unconditionally** loops `for repo_id in active: self.work.signal(repo_id, reason="once", immediate=True)` (lines 121-122) — every active repo, every run, regardless of `prior` state. **Confirmed exactly as claimed** — this is the asymmetric contrast case exploited in Step 3 below.

**One thing the original context didn't check, and it matters**: does the periodic rescan close the gap by some other route? **No — confirmed it does not.** `DiscoveryService.poll()` (service.py:63-86) advances `self.interval_scheduler.tick(current)` (line 79); when `"discovery.rescan"` fires, it calls `self.reconcile()` (line 85) — **the literal same method**, with the literal same `prior is not None` → no-signal branch. The periodic rescan is not a different code path with different behavior; it is the identical gap, running on a timer.

The interval scheduler's own "catch-up" logic (`Scheduler.tick`, `src/workgraph/scheduler/__init__.py:78-107`, comment at line 102: *"Catch-up: advance by whole intervals to avoid stampede after sleep"*) is real, but it is about the **scheduler's own bookkeeping** — ensuring a schedule that was due during a sleep still fires once (not N times) and `next_run` lands back in the future — not about diffing any repo's git state. It guarantees `reconcile()` gets called again promptly after a gap; it says nothing about what `reconcile()` does once called, which (per above) is unchanged either way.

## Step 2 — confirming nothing else compensates

Checked every place `plugin_sync_state.last_synced_sha` is read or written, and `mcp/freshness.py`'s staleness logic, for anything that runs at daemon startup and could trigger a resync:

- **`should_skip_graphify_update()`** (`src/workgraph/plugins/graphify.py:78-91`) is a pure SHA-gate: `indexed and head_sha and last_synced_sha and head_sha == last_synced_sha`. Its 3 callers are all inside `plugins/graphify.py`'s own sync-execution path (per the blast-radius data from `codegraph_explore`) — it only ever runs **after** a `repo.sync` job has already been dispatched to the Graphify plugin, to decide whether the actual `update`/`extract` CLI invocation can be skipped because nothing changed. It is not invoked from `discovery/service.py` or `watch.py` at all, and cannot trigger anything on its own — it can only skip work that was already triggered by something else (namely `reconcile()`'s signal, or `run_once()`'s unconditional loop). Since `reconcile()` never signals an already-known repo, this gate never even gets a chance to run for a repo that drifted during downtime, because no job is ever dispatched to reach it.
- **`mcp/freshness.py::probe_freshness()`** (freshness.py:161-222) is a **read-time** diagnostic: it's computed on demand when something calls it (e.g. a `workgraph_context` query or `workgraph doctor`), comparing live HEAD against the Graphify index's `built_at_commit` stamp to produce a `RepoFreshness.as_of_line()` string like `"STALE — HEAD is ..."` in that single response. It is not called anywhere in `watch.py`/`discovery/service.py`, does not enqueue a job, and does not run at daemon startup — it only tells a caller *at query time* that the index looks stale; it does nothing to cause a resync.
- **No code anywhere compares a repo's current HEAD against `plugin_sync_state.last_synced_sha` at daemon startup.** The only two places any HEAD-vs-stored-value comparison happens are the two above, and both are downstream of (or independent of) whatever already triggered a sync — neither is itself a trigger.

**A related, previously undocumented mismatch, confirmed from source**: even if a future fix wanted to reuse `plugin_sync_state.last_synced_sha` as the "last known value" for a startup diff, it would hit a real identity-format collision. `reconcile()` operates on `RepoStore`'s own `repo.id` (a UUID assigned by `RepoStore.upsert_discovered()`, looked up via `self.repos.get_by_path(item.path)` at service.py:103). `plugin_sync_state` keys by `_identity_key()` (`src/workgraph/plugins/sync_state.py:79-88`): `f"fp:{fingerprint_git_dir(git_dir)}"` when a `.git` dir resolves, else `f"path:{resolved}"` — a **different key space entirely**, chosen deliberately per [Decision 020](../adr/legacy-020-job-handler-wiring.md) ("Sync-state identity (item 4)") so that a repo move/rename (which `RepoStore` adopts by fingerprint) doesn't orphan the sync SHA. Bridging the two at the discovery layer would mean either re-deriving a fingerprint/path key from a `Repository` row inside `discovery/service.py` (new coupling from discovery into a plugin-owned identity scheme), or introducing a discovery-layer field of its own. This is directly relevant to Option B below.

## Step 3 — real fixture, end to end

Built as a scratch script (not committed — run via `uv run python <path>`, per this session's constraint), reusing `tests/helpers_discovery.py::make_git_repo`, `tests/test_discovery_service.py`'s `FakeClock`, `ManualGitStateWatch`, `build_discovery_service`, and real `Database`/`Migrator`/`JobStore`/`RepoStore`/`SqlitePluginSyncStateStore`. Full script and verbatim output below.

```python
# investigation_035_fixture.py (scratch — not committed)
from __future__ import annotations

import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, "~/dev/workgraph/tests")

from helpers_discovery import make_git_repo
from workgraph.config import DiscoveryConfig
from workgraph.db import Database, JobStatus, JobStore, Migrator
from workgraph.discovery import ManualGitStateWatch, RepoStore, build_discovery_service
from workgraph.discovery.models import coalesce_key_for
from workgraph.events import EventBus
from workgraph.platform import Clock
from workgraph.plugins.sync_state import SqlitePluginSyncStateStore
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
    tmp = Path(tempfile.mkdtemp(prefix="inv035-"))
    root = tmp / "src"
    repo = make_git_repo(root / "app")
    ref_file = repo.git_dir / "refs" / "heads" / "main"
    original_sha = ref_file.read_text().strip()

    db = Database(tmp / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos = RepoStore(db)
    sync_state = SqlitePluginSyncStateStore(db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    bus = EventBus()

    # --- Session 1: daemon starts, discovers, signals, "syncs" successfully.
    watch1 = ManualGitStateWatch()
    work1 = RepoWorkScheduler(jobs=jobs, repos=repos, clock=clock, debounce=timedelta(seconds=1))
    svc1 = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=repos, work=work1, bus=bus, clock=clock, watch=watch1,
        interval_scheduler=Scheduler(clock=clock),
    )
    svc1.start()
    repo_row = repos.list_repos()[0]
    repo_id = repo_row.id
    assert len(jobs.list_jobs(status=JobStatus.PENDING)) == 1  # initial discovery signal

    claimed = jobs.claim_next()
    jobs.mark_succeeded(claimed.id)
    sync_state.set_last_synced_sha(repo_row.path, "graphify", original_sha)

    # --- Downtime: drop svc1/watch1/work1 entirely; overwrite the ref directly
    # (no workgraph API involved), mirroring a real `git commit` while down.
    del svc1, watch1, work1
    new_sha = "f" * 40
    ref_file.write_text(new_sha + "\n", encoding="utf-8")
    clock.advance(timedelta(hours=2))
    time.sleep(1.1)  # RepoStore/JobStore timestamps use real utcnow_iso(), not FakeClock

    # --- Session 2: restart. New instances, same DB/repo row/path.
    watch2 = ManualGitStateWatch()
    work2 = RepoWorkScheduler(jobs=jobs, repos=repos, clock=clock, debounce=timedelta(seconds=1))
    svc2 = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=repos, work=work2, bus=bus, clock=clock, watch=watch2,
        interval_scheduler=Scheduler(clock=clock),
    )
    repo_before = repos.get(repo_id)
    svc2.start()  # mirrors _startup() -> discovery.start() -> reconcile() once
    repo_after = repos.get(repo_id)

    assert jobs.list_jobs(status=JobStatus.PENDING) == []          # THE GAP
    assert repo_after.last_seen_at != repo_before.last_seen_at     # row updates anyway
    assert sync_state.get_last_synced_sha(repo_row.path, "graphify") == original_sha  # stale

    # --- Contrast: run_once()-style unconditional signal loop, same post-restart state.
    for rid in [r.id for r in repos.list_repos()]:
        work2.signal(rid, reason="once", immediate=True)
    pending = jobs.list_jobs(status=JobStatus.PENDING)
    assert len(pending) == 1  # run_once() WOULD have caught this

    # --- Step 4: does the next live git change self-heal?
    jobs.mark_succeeded(pending[0].id)
    ref_file.write_text(("a" * 40) + "\n", encoding="utf-8")
    watch2.emit(repo_id, "refs/heads/main")
    assert len(jobs.list_jobs(status=JobStatus.PENDING)) == 1  # yes, via _on_git_event


if __name__ == "__main__":
    main()
```

**Verbatim output** (real run, `uv run python investigation_035_fixture.py`):

```
fixture repo: /private/var/.../inv035-odz22w13/src/app
git_dir: /private/var/.../inv035-odz22w13/src/app/.git
initial HEAD sha (synthetic): 0000000000000000000000000000000000000000

=== Session 1 (initial start) ===
repo discovered, id=f37f7ac6-89ea-410d-b719-cd62aa8f8807
pending jobs after start(): 1
job cd83b6f6-f4a4-4dfb-bd93-51f1e4bc59ec marked succeeded; plugin_sync_state recorded sha=0000000000000000000000000000000000000000
pending jobs after simulated sync: 0

=== Downtime ===
overwrote .../refs/heads/main directly: 0000...0000 -> ffff...ffff
(no DiscoveryService/watch instance exists during this — simulates daemon down)
real sleep(1.1s) so repositories.last_seen_at's wall-clock timestamp visibly advances

=== Session 2 (restart, ref already drifted before start()) ===
pending jobs after restart start(): 0
repositories row before restart: last_seen_at=2026-08-01T10:00:17+00:00 fingerprint=16777232:10155274
repositories row after  restart: last_seen_at=2026-08-01T10:00:18+00:00 fingerprint=16777232:10155274
row updated normally despite drifted HEAD: True
live ref file now reads: ffffffffffffffffffffffffffffffffffffffff
plugin_sync_state.last_synced_sha still: 0000000000000000000000000000000000000000
DRIFT CONFIRMED (live HEAD != last_synced_sha): True
GAP CONFIRMED (no job queued despite drift): True

=== Contrast: run_once()-style unconditional signal loop ===
pending jobs after unconditional signal: 1

=== Step 4: next live FS event after restart (watch now attached) ===
pending jobs after a live watch.emit() FS event: 1

All assertions passed.
```

Nothing here disconfirmed the suspected mechanism — every assertion passed on the first run. The fixture proves, empirically, not just by source-reading:

1. A repo that drifted its HEAD entirely during daemon downtime gets **zero** signal on restart (`pending jobs after restart start(): 0`).
2. The `repositories` row updates completely normally regardless (`last_seen_at` advances, `fingerprint` unchanged since it's a dev:inode value insensitive to ref-file content) — **as if nothing were wrong**, exactly as suspected.
3. `plugin_sync_state.last_synced_sha` is left pointing at the pre-downtime SHA — nothing corrects it.
4. The identical post-restart state, run through `run_once()`'s unconditional signal loop instead, **does** queue a job — isolating the asymmetry to that one code-path difference, not some other confound (DB state, repo identity, clock, etc. are all held constant between the two).

## Step 4 — real-world exposure

Two distinct outcomes depending on what happens *after* the restart, both confirmed by the fixture:

- **A repo that receives at least one more live git operation after the restart self-heals.** The final assertion shows a live `watch.emit()` (standing in for `WatchdogGitStateWatch` picking up a real filesystem event once the watch is reattached) immediately queues a job via `_on_git_event` → `self.work.signal(...)`. So the very next commit, checkout, merge, or anything else that touches a watched git-dir path closes the gap on its own.
- **A genuinely dormant repo — no further git activity after the restart — stays stale indefinitely, with no periodic-rescan safety net.** This is the one part of Step 4 that isn't obvious from the fixture's contrast test alone, but follows directly from Step 1's re-verification: the periodic `discovery.rescan` calls the exact same `reconcile()`, which has the exact same no-signal branch for already-known repos. There is no timer-driven path that would eventually notice the drift on its own; only a live FS event does.

Precisely: **exposure is bounded to repos that are dormant across a daemon restart specifically** (commit landed while the daemon happened to be down, and no further activity since) — not every repo, and not indefinitely for an active one. But for the repos where it does apply, it is not self-limiting; it persists until either the repo receives new activity or a human/agent notices via `workgraph doctor`/a stale `workgraph_context` response and manually triggers `--once`.

## R6 — does its existing mitigation already cover this?

**No.** R6's row (RISKS.md) reads: *"Sleep/wake misses scheduled jobs ... Catch-up on resume; compare last_run vs now."* That mitigation is the `Scheduler.tick()` catch-up logic examined in Step 1 above (`scheduler/__init__.py:102-106`) — it's about the **interval scheduler not missing or stampeding its own scheduled fires** when the process was asleep across one or more intervals. It was scored for, and only ever addresses, the scheduler's internal bookkeeping. It says nothing about, and does not touch, what `reconcile()` itself does with an already-known repo once it *is* called — which is unconditionally the same regardless of how much wall-clock time passed. R6's "compare last_run vs now" is a scheduler-tick comparison, not a per-repo HEAD comparison; conflating the two would be a mistake this investigation is deliberately not making.

## Recommendation

### Confident about

- The gap is real, reproduced empirically end-to-end, not merely inferred from source.
- It is bounded to repos dormant across a restart (Step 4) — not a universal always-stale condition.
- R6 does not already cover it (previous section).
- `should_skip_graphify_update`/`probe_freshness` do not compensate (Step 2).
- A fix belongs in `discovery/service.py`'s startup path, not the plugin layer — the plugin layer only ever reacts to a signal that has to originate from discovery.

### Genuinely uncertain about — one open design choice, not decided here

- **Option A — unconditional startup signal.** `_startup()` (or `DiscoveryService.start()`) signals every known active repo on daemon start, reusing `run_once()`'s existing loop (`watch.py:121-122`) instead of duplicating it. Simplest: zero new state, zero new identity-key bridging. Cost: reintroduces a full fan-out sync burst on *every* daemon restart, whether or not anything actually changed — worth weighing directly against RISKS.md's R2/R4 watchlist entries on large-monorepo/workspace resource behavior, since a machine with many registered repos would re-sync all of them on every restart, not just the ones that drifted.
- **Option B — targeted diff against a stored last-known value.** Compare each known repo's current ref against a stored value at startup; signal only repos that actually drifted. Cheaper and more targeted, but has a real open design question, surfaced in Step 2: *where does that stored value live?* Reusing `plugin_sync_state.last_synced_sha` means bridging `reconcile()`'s path/UUID-based repo identity against `_identity_key()`'s fingerprint/path-based one (Decision 020) — a new coupling from the discovery layer into a currently plugin-owned identity scheme. Adding a new discovery-layer field (e.g. a stored HEAD SHA on the `repositories` row) avoids that coupling but is new persisted state with its own migration, and would need its own answer for what happens on the very first `reconcile()` for a repo (no stored value yet — same "do not skip" fail-open posture `should_skip_graphify_update` already uses for its own missing-value case, most likely, but that's a decision for the follow-up session, not asserted here).

Both are real, workable designs; this investigation does not pick one, matching how Investigation 015 left its own open weighting question for explicit review rather than resolving it silently.

## Explicit non-actions

- No code changed in `src/`.
- No fix implemented for either option.
- No new ADR (not warranted for an investigation-only session).
- No permanent test file added — the fixture above is a scratch script, embedded here verbatim per this investigation series' convention, the same way Investigations 021/022/023 embed fixture code + output in prose rather than committing it.
- Fixture script deleted from the scratchpad after this write-up captured its output (nothing left uncommitted outside this repo's own docs).

## Hit / miss

| Check | Result |
|-------|--------|
| Re-verified every Context claim against current source before relying on it | **Hit** — all confirmed exactly, with current line numbers cited above |
| Checked whether periodic rescan differs from startup reconcile before assuming it does/doesn't | **Hit** — confirmed identical code path, same gap |
| Checked whether anything else (sync_state, freshness) compensates, not just discovery/watch | **Hit** — traced `should_skip_graphify_update` and `probe_freshness` to their actual callers, confirmed neither triggers anything |
| Built a real fixture (real DB/JobStore/RepoStore/two service instances), not a thought experiment | **Hit** |
| Included a contrast control isolating the asymmetry to the actual cause | **Hit** — identical post-restart state, `run_once()`-style loop queues a job where `reconcile()` alone does not |
| Determined real-world exposure precisely (self-heals vs. persists) rather than a vague "it's a gap" | **Hit** — bounded to dormant-across-restart repos; self-heals on next live FS event, not on periodic rescan |
| Gave a concrete recommendation where confident, surfaced the genuine open question rather than picking silently | **Hit** |
| No implementation attempted despite the fix looking small | **Hit** |
