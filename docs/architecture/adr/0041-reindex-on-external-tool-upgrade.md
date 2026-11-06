# ADR-0041: Force-rebuild every existing index after a codegraph/graphify upgrade

- **Status:** Accepted
- **Date:** 2026-11-06
- **Related:** ADR-0039 (the `codegraph upgrade` / `uv tool upgrade graphifyy`
  step this extends), ADR-0038 (the 24h `com.workgraph.update` LaunchAgent
  that runs `workgraph update`)

## Context

ADR-0039 keeps both tools current, but an upgrade alone leaves every repo's
index as the *old* version built it. The watch daemon's normal sync is
incremental (`codegraph sync`, SHA-gated `graphify update`), so a new
extractor, schema or language never reaches files that did not change, and
graphify's update skips a repo whose HEAD already matches. After an upgrade,
each existing index needs a full rebuild: `codegraph index -f <repo>` and
`graphify update <repo> --force`.

## Decision

`update_external_tools()` reads `<tool> --version` before and after each
upgrade and stores both on `ExternalToolUpdateResult`. `version_changed` is
true only when both reads succeed and differ, so an unreadable version never
starts a laptop-wide rebuild.

`workgraph update` then calls `reindex_repos(tool, paths)` for each tool whose
version changed:

- **Which repos:** every `ACTIVE` repo in the discovery store (`repositories`
  table): all git repos the watch daemon found under its scan roots.
- **Only existing indexes:** codegraph only where `.codegraph/` exists,
  graphify only where `graphify-out/graph.json` exists. First-time indexing
  stays the daemon's job (`ensure_indexed`), so this never creates an index
  the developer did not have.
- **Sequential, best-effort:** one repo at a time (a parallel rebuild of
  every repo would starve the laptop), a 30-minute timeout per repo, failures
  reported per repo, never raised. Reindex failures do not change the
  command's exit code (same rule as ADR-0039).

**Background by default.** A rebuild of every repo takes a long time, so
`workgraph update` does not run it inline. It starts `workgraph reindex
--tools <changed tools>` as a detached process (`start_new_session=True`,
stdin closed, output appended to `<log_dir>/reindex.log`) and returns. The new
session takes the child out of the LaunchAgent job's process group, so launchd
does not kill it when `workgraph update` exits. A pidfile
(`<data_dir>/reindex.pid`) allows only one rebuild at a time: `update` does not
start a second one, and `reindex` exits if one is already running.
`workgraph update --foreground` runs it inline instead.

`workgraph update --force-reindex` runs the same rebuild without a version
change; `workgraph reindex [--tools ...]` runs it directly in the foreground,
with no self-update step.

## Consequences

- No new LaunchAgent: this rides the ADR-0038 24h schedule.
- An upgrade day costs one full rebuild per indexed repo. That is the price
  of indexes matching the installed tool version.
- A rebuild can overlap a daemon sync of the same repo. If the tool refuses,
  that repo is reported failed and the next daemon sync repairs it
  incrementally. Accepted.
- Tests: `tests/test_daemon.py` covers version capture, the unreadable-version
  guard, repo filtering (indexed only, missing paths skipped), per-repo
  failure isolation, CLI gating (only the changed tool; none when unchanged;
  `--force-reindex` does both), and reading active repos from a real SQLite
  store.
