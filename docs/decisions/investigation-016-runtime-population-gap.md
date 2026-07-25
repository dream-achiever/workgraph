# Investigation 016 — Runtime population gap (Campaign AI DLC live DB)

| Field | Value |
|-------|-------|
| Status | Findings only — no ADR, no code change |
| Date | 2026-07-25 |
| Scope | Whether `cross_repo_edges` / `datasources` / `environments` are empty in the **live** databases used for Campaign AI DLC, and why (root cause with SQLite + log evidence — not a guess) |
| Related | [Investigation 009](investigation-009-real-usage-validation.md) (Campaign MCP registration); Phase 1 groups CLI; `graph.correlate` / `enqueue_correlate_for_repo` (`src/workgraph/graph/correlate.py`); ADR-0032 datasources/environments |
| Method | LaunchAgent plist + `workgraph daemon status`; direct `sqlite3` row counts on every candidate DB; job/plugin_sync queries; stderr log audit; Graphify CLI/`detect.py` semantic_hash boundary; source confirmation of correlate triggers |
| Next free IDs at start | Investigation **016** (after 015); no ADR opened |

## Executive root cause (plain)

There is a **split-brain data directory**:

1. The **LaunchAgent daemon** (live writer, schema at head) uses  
   `/Users/rishabh.sethia/Library/Application Support/workgraph/workgraph.sqlite3`.  
   That DB has **`repo_groups = 0`**. With no group, `enqueue_correlate_for_repo` never queues `graph.correlate`, so **`cross_repo_edges` and `datasources` stay empty by design** — not a correlate write-path bug.
2. The **Campaign Cursor MCP** (reader for the Campaign workspace) is configured to use  
   `/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data/workgraph.sqlite3`.  
   That DB **does** have group `campaign` and **79** `cross_repo_edges`, but it is **stale** (schema v6; no `datasources`/`environments` tables; last meaningful content ~2026-07-19; **not** written by the running daemon).

Empty `environments` on the daemon DB is a separate, also non-bug fact: environments are **CLI suggest/accept only** and were never accepted into that DB.

---

## Step 1 — Real data directory(s)

### How resolution works (source)

- `resolve_data_dir`: config `data_dir` if set, else platform default  
  (`~/Library/Application Support/workgraph` on Darwin).
- Daemon LaunchAgent is started with  
  `--config …/Application Support/workgraph/config.toml`, which has **no** `data_dir` key → platform default.
- Campaign MCP: `--config` + TOML `data_dir` + env `WORKGRAPH_DATA_DIR` (honored in `mcp/server.py::_open`, uppercase).  
  Note: generic `apply_env_overrides` looks for **`workgraph_DATA_DIR`** (different spelling); MCP has its own uppercase override.

### Evidence — LaunchAgent

```text
# ~/Library/LaunchAgents/com.workgraph.watch.plist
ProgramArguments:
  …/workgraph/.venv/bin/python3 -m workgraph watch
  --config /Users/rishabh.sethia/Library/Application Support/workgraph/config.toml
StandardErrorPath: …/Library/Logs/workgraph/watch.err.log
# No WORKGRAPH_DATA_DIR / workgraph_DATA_DIR in plist environment
```

```text
$ workgraph daemon status
state=running
installed=True
loaded=True
data_dir=/Users/rishabh.sethia/Library/Application Support/workgraph
config=…/Application Support/workgraph/config.toml
pid=90741
```

```text
# config.toml (daemon) — no data_dir override
schema_version = 1
[tools.codegraph] / [tools.graphify] / [[plugins]] only
```

### Candidates on disk

| Label | Path | mtime (approx) | Role |
|-------|------|----------------|------|
| **LIVE daemon** | `…/Application Support/workgraph/workgraph.sqlite3` | 2026-07-25 (WAL active same morning) | LaunchAgent write target — **live** |
| Campaign MCP | `…/Campaign Project/.workgraph-data/workgraph.sqlite3` | content ~2026-07-19; WAL 2026-07-23 | What Campaign `workgraph.toml` / MCP env point at — **stale vs daemon** |
| Phase-6 fixture | `…/.workgraph-data-phase6/workgraph.sqlite3` | 2026-07-19 | Investigation/fixture only |
| Inv010/012 etc. | `…/.workgraph-data-inv0*` | various | Investigation fixtures |
| Dev checkout | `…/dev/workgraph/.workgraph-data/workgraph.sqlite3` | 2026-07-23 | Empty local leftover (schema v6, 0 rows) |

**Resolved live daemon SQLite:**  
`/Users/rishabh.sethia/Library/Application Support/workgraph/workgraph.sqlite3`

**Resolved Campaign MCP SQLite (separate):**  
`/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data/workgraph.sqlite3`

Shell session for this investigation had **no** `WORKGRAPH_*` / `workgraph_*` env vars set.

---

## Step 2 — Row-count audit

Migrations live in `SCHEMA_MIGRATIONS` inside `src/workgraph/db/__init__.py` (not a `migrations/` directory). Source head = **9** versions `[1..9]`.

### LIVE daemon DB (Application Support)

```text
schema_migrations count=9 versions=[1, 2, 3, 4, 5, 6, 7, 8, 9]   # at head
repositories:            15
repo_groups:              0    ← STOP condition for correlate
repo_group_members:       0
cross_repo_edges:         0
jobs:                   264
plugin_sync_state:       13
datasources:              0    # tables exist (mig 9)
datasource_references:    0
environments:             0    # tables exist (mig 8)
environment_members:      0
```

**Per investigation brief:** empty `repo_groups` alone fully explains empty `cross_repo_edges` with no bug in the edge writer. Further steps confirm that correlate was never even queued.

### Campaign MCP DB (`.workgraph-data`)

```text
schema_migrations count=6 versions=[1..6]   # pending 7,8,9 vs current source
repositories:             0
repo_groups:              1   (name='campaign')
repo_group_members:       5
cross_repo_edges:        79   (shared_dependency=39, config_reference=34, change_coupling=6)
jobs:                     0
plugin_sync_state:        0
datasources / environments tables: ABSENT (pre–Phase 8 schema)
```

Members (paths only — no `repositories` rows):

```text
campaign-dps, binder, datasnack, campaign-admin-be, user_survey
```

Edges here came from earlier **CLI** correlate (`workgraph graph deps --refresh`), not from daemon jobs (`jobs=0`).

---

## Step 3 — Job history / correlate trigger

### Job kind string (from source)

```text
JOB_KIND_GRAPH_CORRELATE = "graph.correlate"   # graph/models.py
```

Trigger wiring (`framework.py` `_on_complete`): after a **successful** `repo.sync`, call `enqueue_correlate_for_repo`, which enqueues `graph.correlate` **only for groups that contain that repo**. Also available synchronously via CLI `workgraph graph deps --refresh` → `correlate_group(...)`.

Groups are **never auto-created** by discovery; they require `workgraph repos group create|accept --confirm`.

### LIVE daemon `jobs` table

```text
kind        status       count
repo.sync   cancelled      43
repo.sync   failed          4
repo.sync   succeeded     217

graph.correlate / any non-repo.sync:  0 rows ever
CORRELATE_QUEUED in watch.err.log:    0 matches
```

**Classification:** correlate was **never triggered** on the live daemon DB — not failed, not “succeeded with empty write.” Because `repo_groups=0`, successful plugin syncs have nothing to enqueue.

This is **not** the serious “correlate succeeded but edges empty” bug class.

### Campaign MCP DB

`jobs` empty; 79 edges from prior CLI refresh into that data_dir — consistent with Investigation 008 / Phase 6 walkthrough style usage against a separate config.

---

## Step 4 — `campaign-dps-oneapp` vs `campaign-dps-mtv` (daemon DB)

### `repositories`

| Repo | id | created_at | last_seen_at | fingerprint |
|------|-----|------------|--------------|-------------|
| campaign-dps-mtv | `a62e7c6e-…` | 2026-07-22T18:47:22Z | 2026-07-25T04:32:46Z | `16777234:7174861` |
| campaign-dps-oneapp | `44841e0a-…` | 2026-07-23T06:49:27Z | 2026-07-25T04:32:46Z | `16777234:7175559` |

Both **discovered and active**. Neither appears in Campaign MCP DB (that DB has `repositories=0` and no oneapp/mtv members).

### `plugin_sync_state` (graphify; key = `fp:<fingerprint>`)

```text
mtv:    SYNCED  fp:16777234:7174861  sha=041315e7cb80…  updated_at=2026-07-23T07:11:45Z
oneapp: NO_GRAPHIFY_SYNC   (no row for fp:16777234:7175559)
```

On-disk: mtv has a full `graphify-out/graph.json`; oneapp has an **empty** `graphify-out/` directory (created 2026-07-23 12:20, no `graph.json`). oneapp does have `.codegraph/` (codegraph eventually succeeded).

### Jobs for oneapp

**Exactly one** `repo.sync` job; final status **`failed`** after **3/3** attempts (not “never created”, not “created but never run”).

Extract of `last_error` (daemon DB):

```json
{
  "message": "repo.sync partial or complete failure",
  "path": "…/campaign-dps-oneapp",
  "plugins": [
    {"name": "codegraph", "ok": true, "exit_code": 0},
    {
      "name": "graphify",
      "ok": false,
      "outcome": "failed",
      "exit_code": 1,
      "stderr": "error: no LLM API key found (1 doc/paper/image file(s) need semantic extraction). Set GEMINI_API_KEY or GOOGLE_API_KEY … A code-only corpus needs no key.\n"
    }
  ],
  "failed": ["graphify"]
}
```

Likely trigger file: worktree `README.md` (treated as a doc needing semantic extraction). mtv initially hit the **same** graphify API-key failure, then later jobs left a graphify sync row (2026-07-23T07:11:45Z); oneapp **never** got a successful graphify record after exhausting retries.

**Step-4 classification for oneapp Graphify sync:**  
**created and run, failed** (graphify extract exit 1 / missing LLM key) → **no `plugin_sync_state` row**.

---

## Step 5 — Observability

### Sink (source)

`configure_logging` (`src/workgraph/log/__init__.py`) attaches a **stdlib `StreamHandler` to stderr** (optional JSON formatter). No `os_log` / Unified Logging.

LaunchAgent redirects stderr →  
`/Users/rishabh.sethia/Library/Logs/workgraph/watch.err.log`  
(stdout file exists but is **0 bytes**).

### Daemon process

```text
launchctl: com.workgraph.watch state=running pid=90741 runs=1 last exit=(never exited)
watch.lock pid=90741  mtime=2026-07-24 20:22:41
log: last startup for App Support data_dir at 2026-07-24 20:22:43
     (roots=['/Users/rishabh.sethia'] repos=15 plugins=['codegraph','graphify'])
ongoing: periodic discovery reconcile through 2026-07-25 10:02 local
```

### Why `log show` returned nothing

```text
$ log show --predicate 'processImagePath CONTAINS "workgraph"' --last 10m
# header only — zero events
```

Expected: WorkGraph does not emit to Unified Logging. **Correct retrieval:**

```text
tail -f ~/Library/Logs/workgraph/watch.err.log
# or: rg CORRELATE|SYNC_|ERROR ~/Library/Logs/workgraph/watch.err.log
```

That file is actively written (~1.4 MB, mtime matching WAL activity).

---

## Step 6 — `semantic_hash` boundary

### Graphify side

- `semantic_hash` lives in Graphify’s **file manifest** (`graphify-out/manifest.json`), not as a field on every `graph.json` node (Campaign `graph.json` nodes have no `semantic_hash` key — 4427/4565 nodes “missing”, not empty-string).
- `graphify extract` can run AST + semantic LLM; `graphify update` is **AST-only** (“no LLM needed”) and stamps `ast_hash`, leaving `semantic_hash` empty unless a prior semantic pass preserved it (`detect.py` `save_manifest` kind=`ast`|`semantic`|`both`).
- CLI help documents semantic extraction / `--mode deep` / API keys; there is no separate “enable semantic_hash” flag beyond running a semantic extract path with a backend key when docs/images need it.

### WorkGraph side

`GraphifyPlugin` invokes `graphify extract` / `graphify update` / `query` and records SHA in `plugin_sync_state`. It does **not** read or recompute `semantic_hash` — pass-through of Graphify CLI output (provider boundary).

### Campaign sample

```text
campaign-dps/graphify-out/manifest.json:
  entries=410  semantic_hash empty=410  nonempty=0
```

**Classification:** **(a)** Graphify-side — WorkGraph does not compute semantic hashes; empty values reflect Graphify AST-only updates and/or incomplete semantic extract (LaunchAgent PATH also has no LLM API keys). **Not (c)** — do not implement semantic hashing inside WorkGraph.

---

## Step 7 — Hit/miss vs ChatGPT transcript claims

Claims evaluated against **evidence above**. Where the claim is DB-ambiguous, both DBs are scored.

| # | Claim | Verdict | Evidence |
|---|-------|---------|----------|
| 1 | `cross_repo_edges = 0` in the live database | **PARTIALLY TRUE** | **CONFIRMED** on live **daemon** DB (0). **REFUTED** on Campaign **MCP** DB (79). “Live” must name which process: daemon writer is empty; MCP reader still has old edges. |
| 2 | `datasources = 0` / `environments = 0` | **PARTIALLY TRUE** | Daemon: tables exist, both **0** (no group → correlate never populates datasources; environments never CLI-accepted). MCP DB: tables **absent** (schema v6) — “0” is misleading; migrations 8–9 never applied there. |
| 3 | `campaign-dps-oneapp` discovered but no Graphify sync record | **CONFIRMED** (daemon) | Repo row present; `plugin_sync_state` missing for its fingerprint; empty `graphify-out/`; sole `repo.sync` **failed** on graphify (LLM key / 1 doc). Not “never queued.” |
| 4 | Pipeline stops after plugin sync — correlate never reached | **PARTIALLY TRUE** | Daemon: plugin sync **does** run (217 succeeded `repo.sync`); correlate is **never queued** because `repo_groups=0`, not because the post-sync hook is broken. MCP DB already has edges from CLI correlate outside the job pipeline. |
| 5 | `semantic_hash` empty for every file — WorkGraph’s fault? | **PARTIALLY TRUE** / responsibility **REFUTED** | Empty hashes **observed** in Graphify manifests. Responsibility is **Graphify’s** (and how WorkGraph invokes `update`/extract without LLM keys) — **not** a WorkGraph feature gap to implement. |

---

## Root-cause summary (no speculation presented as fact)

1. **Daemon DB empty edges/datasources:** no `repo_groups` → `graph.correlate` never enqueued → empty by construction. Fix class (follow-up, not this investigation): create/accept a group in the **same** data_dir the daemon uses, or point daemon + MCP at one shared data_dir and migrate.
2. **Split-brain:** Campaign MCP/`workgraph.toml` use `.workgraph-data` (stale v6 + 79 edges); LaunchAgent uses Application Support (live v9 + 0 groups). Operators querying “the” Campaign DB without naming the path will contradict each other.
3. **Environments empty:** expected until `workgraph repos environment accept/add --confirm` against that data_dir.
4. **oneapp Graphify gap:** sync **ran and failed** (graphify semantic key for a doc file); retries exhausted; no sync_state row. Distinct from the correlate/group gap.
5. **Logging:** stderr file under `Library/Logs/workgraph/`; Unified Logging `log show` correctly empty.

## Explicit non-actions (this investigation)

- No code patch, no ADR, no `git commit` / `git push`.
- No `Migrator.migrate()` / correlate / group create run against production DBs (read-only audit).

## Follow-up decisions (for humans — not recommended implementations here)

Possible product/ops choices after review (menu only):

- Align Campaign MCP `data_dir` with the LaunchAgent data_dir (or the reverse), then `repos group accept` + `graph deps --refresh` once.
- Narrow daemon `discovery.roots` if `$HOME` scan is unintended.
- Retry oneapp graphify with a code-only extract strategy or an API key if docs must be indexed.
