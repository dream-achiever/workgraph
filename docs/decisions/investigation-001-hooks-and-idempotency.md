# Investigation 001 — Git hooks, tool idempotency, DB write paths, scheduler concurrency

| Field | Value |
|-------|-------|
| Status | Findings only (no implementation) |
| Date | 2026-07-14 |
| Scope | Pre–Milestone 3 diagnostic. Did **not** modify Scheduler, Worker Pool, or DB behavior. |
| Out of scope | IntelliJ / Cursor GUI commit panels (manual follow-up by operator) |

This document records empirical and code-audit results needed before designing
hook shims and sync coalescing. It is **not** an accepted design decision.

---

## 1. Git hook reliability (terminal only)

### Method

Scratch repo outside this project:

- Path: `/tmp/workgraph-hook-scratch-88670`
- Git: `git version 2.50.1 (Apple Git-155)`
- Hooks: executable `post-commit`, `post-checkout`, `post-merge` under `.git/hooks/`, each appending a timestamped line to `hooks.log`

### Results

#### (a) Normal `git commit`

Hook **fired**. Log line:

```text
post-commit 2026-07-14 19:03:27
```

Commit succeeded (`exit 0`).

#### (b) `git commit --no-verify`

**Finding (requirement challenge):** `post-commit` **still fired**. It was **not** skipped.

After (b), the log contained two post-commit lines:

```text
post-commit 2026-07-14 19:03:27
post-commit 2026-07-14 19:03:27
```

This matches Git’s documented semantics: `--no-verify` bypasses **`pre-commit` and `commit-msg` only**. It does **not** bypass `post-commit`, `post-checkout`, or `post-merge`.

Implication for workgraph: if M3 installs a **`post-commit`** (or post-checkout / post-merge) shim, operators **cannot** silence it with `--no-verify`. Escape hatches must be policy-based (env var, config, managed-hook marker that no-ops) if skip-on-demand is required. Do **not** design around “users can pass `--no-verify` to skip our sync hook” unless the hook is `pre-commit` / `commit-msg` (which we should not use for tool sync — those block the commit).

#### (c) `git checkout -b test-branch`

`post-checkout` **fired**:

```text
post-checkout ref=4817e33d3d515412e66094ebf4e25401fde93b51 new=4817e33d3d515412e66094ebf4e25401fde93b51 flag=1 2026-07-14 19:03:28
```

(`flag=1` = branch checkout.)

#### (d) Merge (fast-forward)

Branch switch + fast-forward merge against `main` produced both `post-checkout` and `post-merge`:

```text
post-checkout ref=4817e33d3d515412e66094ebf4e25401fde93b51 new=4817e33d3d515412e66094ebf4e25401fde93b51 flag=1 2026-07-14 19:03:28
post-commit 2026-07-14 19:03:28
post-checkout ref=0161d054646b941daedc1a9bd31a0ece6aa3ee39 new=4817e33d3d515412e66094ebf4e25401fde93b51 flag=1 2026-07-14 19:03:28
post-merge squash=0 2026-07-14 19:03:28
```

`post-merge` **does** run on fast-forward merges in this Git version (`squash=0`).

### Authoritative log snippet (first clean experiment, before extra merge probes)

```text
post-commit 2026-07-14 19:03:27
post-commit 2026-07-14 19:03:27
post-checkout ref=4817e33d3d515412e66094ebf4e25401fde93b51 new=4817e33d3d515412e66094ebf4e25401fde93b51 flag=1 2026-07-14 19:03:28
post-checkout ref=4817e33d3d515412e66094ebf4e25401fde93b51 new=4817e33d3d515412e66094ebf4e25401fde93b51 flag=1 2026-07-14 19:03:28
post-commit 2026-07-14 19:03:28
post-checkout ref=0161d054646b941daedc1a9bd31a0ece6aa3ee39 new=4817e33d3d515412e66094ebf4e25401fde93b51 flag=1 2026-07-14 19:03:28
post-merge squash=0 2026-07-14 19:03:28
```

### GUI commit panels

**Not tested here.** Terminal-only. IntelliJ / Cursor GUI results should be pasted before Prompt 3 / M3 hook design is finalized. Prior expectation that GUIs “always use `--no-verify`” would only affect pre-commit/commit-msg, not post-\* hooks.

### Summary table

| Action | Hook expected | Observed |
|--------|---------------|----------|
| `git commit` | post-commit fires | Yes |
| `git commit --no-verify` | (prompt assumed skip) | **post-commit still fires** |
| `git checkout -b …` | post-checkout fires | Yes |
| Fast-forward merge | post-merge fires | Yes |

---

## 2. Codegraph / Graphify idempotency

### 2.1 `codegraph sync` × 2 (zero intervening changes)

| Field | Value |
|-------|-------|
| Repo | `/Users/rishabh.sethia/Desktop/Campaign Project/binder` (pre-existing `.codegraph/`) |
| Command | `codegraph sync` twice, back to back |

| Run | Exit code | Stdout (substantive) | Stderr |
|-----|-----------|----------------------|--------|
| 1 | `0` | `Already up to date` / `Done` | empty |
| 2 | `0` | identical to run 1 | empty |

**Stdout/stderr diffs between runs:** none (`cmp` equal).

**State files (content hashes of durable files):**

| File | SHA-256 (unchanged across before / after1 / after2) |
|------|-----------------------------------------------------|
| `.codegraph/.gitignore` | `47c0dace…5dd003` |
| `.codegraph/codegraph.db` | `db26351f…faf23a` |

**Verdict:** Second run is a **clean logical no-op**. Durable contents identical. Only incidental directory mtime on `.codegraph/` changed when `sync` ran. Suitable to treat as safe to invoke repeatedly from a daemon.

### 2.2 `graphify update` × 2 (zero intervening changes)

| Field | Value |
|-------|-------|
| Repo | `/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps` (pre-existing `graphify-out/graph.json`) |
| Command | `graphify update .` twice |

| Run | Exit code | Stdout (key lines) | Stderr |
|-----|-----------|--------------------|--------|
| 1 | `0` | Re-extract 406/406 files; `No code-graph topology changes detected; outputs left untouched.` | empty |
| 2 | `0` | **identical** to run 1 | empty |

**Stdout/stderr diffs between runs:** none.

**State files:**

- **Content hashes** of all tracked `graphify-out/` files (including `graph.json`, `GRAPH_REPORT.md`, `graph.html`, AST cache, labels, `manifest.json`, `.graphify_root`): **identical** before → after run1 → after run2.
- **Mtime-only touches** on every successful no-op run:
  - `graphify-out/.graphify_root` (same 1-byte contents)
  - `graphify-out/manifest.json` (same contents / size)

**Verdict:** Semantically a no-op for graph content (**good**). Not a pure filesystem no-op: each run still pays full AST re-extraction cost (406 files observed) and rewrites/touches two metadata files. For debounce / scheduling design: calling `graphify update` “just in case” is **CPU-expensive** even when the graph does not change. Prefer change detection before invoke, or accept that cost in policy.

---

## 3. DB write-path audit (M2a code, unmodified)

### Single code path that opens SQLite

There is **one** implementation that calls `sqlite3.connect`:

```85:94:src/workgraph/db/__init__.py
    def connect(self) -> sqlite3.Connection:
        """Open (or return) the shared connection."""
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            self._conn = conn
        return self._conn
```

Observations:

- Always opens a **read/write** connection (no `uri=True`, no `mode=ro`, no read-only API).
- One connection is cached **per `Database` instance**, not process-global and not file-locked against other processes.
- Every public mutate/query path (`execute`, `executescript`, `fetchall`, migrator, `JobStore`) goes through this writer connection.
- `JobStatus.CANCELLED` exists in the schema enum but **no API** marks jobs cancelled.

### Composition root

`build_container()` always constructs `Database(db_path)` and runs `Migrator(database).migrate()` — i.e. the happy-path composition root is itself a **write** path.

### CLI / live state while a daemon is running

Today there is **no** IPC stack, no daemon loop, and no `status`/`logs` commands (`__main__.py` is still version-only). Architecture (ADR-0012, LAYOUT) **defers** IPC to a later milestone.

Therefore:

| Question | Answer |
|----------|--------|
| Does a future `workgraph status` / `logs` currently have a path to read live state while a daemon holds the DB? | **Only by opening the SQLite file directly** via `Database` / `JobStore`. There is **no** IPC/query path yet. |
| Would it need to go through the daemon via IPC? | **Yes, once a daemon owns the file** — that is the intended design, but it is **not implemented**. |
| Is direct multi-writer access currently possible? | **Yes — defect / design gap (not fixed in this pass).** Any second process that constructs `Database(same_path)` (or calls `build_container()` against the same data dir) opens another write connection. Nothing enforces single-writer ownership, exclusive flock, or read-only observers. WAL reduces some contention but does **not** make concurrent multi-writer orchestration safe by policy. |

**Defect flag:** M2a exposes an unrestricted write connection factory with no single-owner guard and no read-only mode. Shipping CLI queries that open the DB beside a future daemon without IPC (or without `mode=ro` + documented locking) would be incorrect. Report only; no fix in this investigation.

---

## 4. Scheduler concurrency audit (M2a code, unmodified)

### Does `Scheduler` enforce per-repo mutual exclusion?

**No.**

`Scheduler` is a name → interval map driven by `tick()`. It has no repo identity, no in-flight set, no mutex keyed by repo, and no coupling to `JobStore` or `WorkerPool`:

```70:92:src/workgraph/scheduler/__init__.py
    def tick(self, now: datetime | None = None) -> list[str]:
        """Fire all due schedules; return names that fired."""
        current = now or self.clock.now()
        fired: list[str] = []
        for entry in list(self._entries.values()):
            if current < entry.next_run:
                continue
            fired.append(entry.name)
            ...
            entry.next_run = next_run
        return fired
```

### Does it support debounce-with-cancellation?

**No.**

There is no pending-job table inside the Scheduler, no “signal supersedes scheduled work”, and no cancel of a queued fire. `schedule()` **replaces** an entry of the same **name**, which is interval registration replacement — not “new sync signal cancels pending sync for repo X”.

`JobStatus.CANCELLED` is unused; `JobStore` has no cancel/supersede helper.

### Related (not Scheduler): `JobStore` coalesce

`JobStore.enqueue(..., coalesce_key=...)` plus partial unique index `idx_jobs_coalesce_pending` **deduplicates** inserts while a job with that key is `pending` or `running` by returning the existing row. That is **not** debounce-with-cancellation:

- It does **not** cancel a pending job and replace payload/`not_before`.
- While a job is **running**, a new enqueue with the same key returns the running job and does **not** queue a follow-up sync (possible stale-after-run gap unless something re-enqueues on completion).
- Nothing in `Scheduler` sets or interprets `coalesce_key`.

WorkerPool `_inflight` caps total concurrency by `max_workers` only — also **not** per-repo exclusion.

### Plain finding

**Neither per-repo mutual exclusion nor debounce-with-cancellation exists on the Scheduler today.** Coalesce on the job store is a related but weaker / differently shaped primitive and lives outside the Scheduler. Treating this as a **gap for M3+ sync design**, not as work completed in M2a.

---

## Cross-cutting implications (for Prompt 3 / M3 planning — do not implement yet)

1. **Hook choice:** Prefer `post-commit` / `post-checkout` / `post-merge` shims that notify a daemon. Do not rely on `--no-verify` as an operator escape hatch for those hooks.
2. **Tool invoke cost:** `codegraph sync` is cheap when up to date; `graphify update` re-walks AST even on no-op — debounce / “only if dirty” matters more for Graphify.
3. **DB ownership:** Before any second process reads live state, decide single-writer + IPC (or explicit read-only + locking). Current `Database` is a multi-writer footgun.
4. **Concurrency policy:** Must be designed explicitly (Scheduler, JobStore coalesce, and/or WorkerPool). M2a does not provide per-repo exclusion or supersede-debounce yet.

## Stop line

Investigation complete. **No Milestone 3 implementation. No Scheduler / Worker Pool / DB behavior changes.** Awaiting manual GUI hook test results before Prompt 3.

CLI commit:
- hook ran: yes
- result: success

IntelliJ commit:
- Run Git hooks option: not present
- hook ran: ?
- result: ?

Cursor commit:
- hook ran: ?
- result: ?