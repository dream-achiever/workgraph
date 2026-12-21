# Decision 020 — Job handler wiring (M3.3)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-15 |
| Kind | Implementation |

## Decision

### Handler

`RepoSyncHandler` runs for job kind `repo.sync`. It iterates
`PluginManager.list_plugins(enabled_only=True)` and invokes `sync_repo` with
the repo path. Disabled plugins are skipped silently. Enabled plugins without
a real host (binary missing) fail the job with an actionable error — they must
not succeed via `NullPluginHost`.

### Sequential vs concurrent (per repo)

**Sequential** plugin invocation within one job. Rationale: avoids two CLIs
contending on the same working tree and CPU; keeps failure order and
`last_error` attribution simple. Cross-repo concurrency remains the worker
pool.

### Aggregation

Any failed enabled plugin fails the job. `RepoSyncError.to_job_error()` stores
JSON in `jobs.last_error` listing each plugin’s `ok`, `exit_code`, `stderr`,
`error`, and `outcome` so future `status`/`logs` can show real causes.

### Retry

On retry the whole handler re-runs all enabled plugins. Acceptable because:

- CodeGraph `sync` is cheap when already indexed (Investigation 001).
- Graphify only records `last_synced_sha` after success; a failed attempt does
  not poison the SHA gate, so Graphify retries still run `update`/`extract`.
- After Graphify succeeds, a further attempt with unchanged HEAD skips (no
  expensive `update`).

### Mutual exclusion

Rely on Milestone 3 `RepoWorkScheduler`: while a `repo.sync` job is `RUNNING`
for a coalesce key, further signals set `dirty` and do **not** enqueue a second
job. No extra locking in the handler. Reviewed; no gap found for this path.

### Sync-state identity (item 4)

Path-keyed `plugin_sync_state` **would** orphan on RepoStore relocate. Chose
**(a) re-key**: migration 4 uses `repo_key` =
`fp:<fingerprint_git_dir>` when `.git` resolves, else `path:<abs>`. Same
identity RepoStore uses for moves; one redundant sync only if pre-migration
path rows are dropped.

## Consequences

- `workgraph watch` can pull workers with this handler already registered.
- Job wiring does not hardcode CodeGraph/Graphify names.
