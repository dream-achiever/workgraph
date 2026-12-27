# ADR-0017: Filesystem observation of `.git` is the primary change signal

- **Status:** Accepted
- **Date:** 2026-07-14
- **Updated:** 2026-07-15 (M3 correction: trigger set + rationale + gaps)
- **Supersedes (partial):** [ADR-0008](./0008-filesystem-watching.md) (watcher *target* and primacy vs hooks)
- **Related:** [Investigation 001](../investigations/investigation-001-hooks-and-idempotency.md)

## Context

workgraph needs a change signal that can drive eventual `repo.sync` work without
depending on git hooks as a correctness requirement, and without drowning the
scheduler in IDE noise.

### What Investigation 001 actually showed (and did not)

Investigation 001 **confirmed** that from the terminal, `post-commit`,
`post-checkout`, and `post-merge` fire as expected, and that `--no-verify` does
**not** skip those `post-*` hooks. GUI commit panels were **left untested** — not
proven unreliable. Therefore earlier wording that “hooks do not fire reliably
across our target tools” **overstated** the evidence and is withdrawn.

A future observation that “I tested hooks and they fired fine” (especially in
terminal git) would be consistent with Investigation 001 and would **not** by
itself reverse this ADR.

### Why FS-primary is still the right call

Hooks remain **best-effort**, not a correctness substrate, for reasons that do
not depend on measuring hook fire rates:

1. **Initial appearance:** no repo-local hook can observe `git clone` / `git init`
   of a newly appeared tree. Discovery and registration require a scan (and
   ongoing reconcile) that hooks cannot replace.
2. **Silent failure + environment skew:** `post-*` hook failures are silent to
   the invoking git UX. Follow-up research on macOS IDE launches: GUI-started
   tools frequently **do not** inherit shell-profile `PATH` modifications, so a
   hook that shells out to workgraph (or related CLIs) may no-op or fail in ways
   that look like “hooks are fine” in terminal and “nothing happened” in the
   IDE — again making hooks unsuitable as the sole source of truth.
3. **Noise cost:** Investigation 001 found `graphify update` is CPU-expensive
   even as a content no-op. Primary triggers must stay sparse before invoke is
   wired.

Hooks (Milestone 4) may still become an **optional** path to shorten debounce
latency when they fire. Correctness must not require them. workgraph must **not**
set `core.hooksPath` or rewrite unrelated git config (collision with
husky / pre-commit / lefthook).

## Decision

1. **Primary change detection (triggers `repo.sync`):** filesystem events under
   `.git` for **`HEAD`** and **`refs/**` only**.
   (ADR-0114 adds `logs/HEAD` and `reftable/tables.list`.)
2. **Non-triggering observation:** `.git/index` is classified as observe-only.
   IDEs continuously touch the index via `git status` for gutter / changed-file
   UI. Index events **must not** reset debounce timers or enqueue jobs. A later
   feature may surface “uncommitted changes” from index observations without
   changing this rule.
3. **Discovery:** scan configured roots for repositories on startup (and
   reconcile), persist them in SQLite, detect missing / relocated repos.
4. **Scheduling:** per-repo **debounce-with-cancellation** and **mutual exclusion**.
5. **Hooks:** not part of the FS-primary correctness path (optional fast path
   was never shipped; ADR-0017 remains SoT).

### Watcher process lifecycle

- `WatchdogGitStateWatch` starts a **persistent in-process** `watchdog.Observer`
  thread on the first `watch()` and keeps it until `close()`.
- M4a (ADR-0018) adds a macOS LaunchAgent for `workgraph watch`, a per-data-dir
  flock+pidfile acquired before SQLite, and a local ping socket. Hooks remain
  out of scope.

### Move/rename fingerprint (macOS-now / Windows later)

Relocation matching uses POSIX `st_dev:st_ino`. That is correct for **macOS**
(current development priority). **Windows NTFS File ID support is a known,
deliberate gap** — not silently assumed to work. Do not implement Windows-specific
fingerprint logic until cross-platform work is explicitly scheduled.

## Consequences

**Positive:** Sparse triggers aligned with ref movement; IDE index polling cannot
storm the job queue; rationale survives “hooks fired in my terminal” testing;
gaps (Windows fingerprint; hooks out of correctness path) are explicit.

**Negative:** Uncommitted worktree edits alone do not enqueue sync (by design,
until a separate observe-only product surface exists); merge/rebase progress
that only touches non-`refs` / non-`HEAD` files may be quieter until a ref
moves — acceptable for tool sync which cares about committed/ref state.

**Rejected:** Hooks-as-primary; treating Investigation 001 as proof that hooks
“don’t fire”; index (or other IDE-polled paths) as primary triggers; global
`core.hooksPath`; implementing Windows fingerprint in this macOS-focused
correction pass (single-instance landing is ADR-0018 / M4a).
