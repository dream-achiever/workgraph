# Investigation 008 — README fresh-machine walkthrough (Campaign)

| Field | Value |
|-------|-------|
| Status | Findings (Phase 6 closed; cross-repo track complete) |
| Date | 2026-07-19 |
| Scope | Validate README walkthrough end-to-end on Campaign fixture; harden missing-tool CLI + group restart test |
| Related | [CROSS_REPO_ROADMAP Phase 6](../architecture/CROSS_REPO_ROADMAP.md), [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [Investigation 007](investigation-007-phase5b-blast-radius.md) |

## Method

Isolated config (does not touch the long-lived `.workgraph-data`):

- Config: `~/Desktop/Campaign Project/.workgraph-phase6.toml`
- Data dir: `~/Desktop/Campaign Project/.workgraph-data-phase6`
- Members (5): `campaign-dps`, `binder`, `datasnack`, `campaign-admin-be`,
  `user_survey`
- Commands run from the workgraph checkout via `uv run workgraph …`
  exactly as the README walkthrough documents.

## Results (captured, not paraphrased)

### 1. Install / version

```text
0.8.0
```

### 2. Discover (`watch --once`)

Completed successfully with plugins enabled (~28s). Repos registered under the
phase-6 data dir.

### 3. Repo group

`repos group suggest` emitted both heuristics without writing:

```text
parent_dir:Campaign Project	repos share parent directory …/Campaign Project
  …/binder
  …/campaign-admin-be
  …/campaign-dps
  …/datasnack
  …/user_survey
remote_namespace:digital	repos share git remote namespace gitlab.devops.telekom.de/digital
  (same five paths)
```

Hand-built path from README (create + add):

```text
created group campaign (ee78240d-5a38-4035-b8d5-acb4fbcc6bf5)
… added five absolute paths …
campaign	ee78240d-5a38-4035-b8d5-acb4fbcc6bf5	members=5
```

### 4. Correlate

```text
group=campaign	edges=79
## shared_dependency (39)
## config_reference (34)
… (includes supported.clients → binder and DATASNACK_APOLLO_URL → datasnack)

group=campaign	edges=6
## change_coupling (6)
```

Matches Investigation 007’s 5-member edge totals (39+34+6 = 79).

### 5. CLI blast-radius

```text
workgraph graph blast-radius campaign-dps:RecommendationApiFeignClient --group campaign
```

Returned in-repo `source=cli` impact (`nodeCount: 8`, includes
`RecommendationApiFeignClient`, `getDataSnackRecommendation`, …) plus
freshness stamps on all five members.

### 6. MCP tools

`create_mcp_server` registers exactly:

```text
['workgraph_blast_radius', 'workgraph_context', 'workgraph_coupled_repos']
```

`workgraph_context` (same code path as the MCP tool) ranked **campaign-dps**
first with `source=edge_store` config_reference hits for datasnack and binder
(`supported.clients`, `DATASNACK_APOLLO_URL`).

`workgraph_coupled_repos(campaign-dps)` listed binder / admin-be / datasnack /
user_survey via edge-store evidence.

### Missing-tool UX (hardening)

**Before:** enabled plugin + missing binary → full Python traceback from
`prepare_watch_app` → `ToolNotFoundError`.

**After:** `_cmd_watch` catches `ToolNotFoundError` and prints one line:

```text
'codegraph' binary not found at configured path /nonexistent/codegraph. Install the tool or fix [tools.codegraph] binary in config.
exit=1
HAS_TRACEBACK=no
```

Integration tests that enable plugins without `codegraph`/`graphify` on PATH
now `skipif` like the other seven suites (`test_build_container`,
`test_plugin_crash_does_not_stop_scheduler_or_watcher`). Composition without
plugins remains covered by `test_build_container_without_plugins`.

### Group restart durability

`test_group_survives_container_restart` only reopened a DI container in-process.
Replaced with `test_group_survives_process_restart`: CLI subprocess A creates
the group; subprocess B lists it from the same `data_dir` SQLite. Phase 1 exit
criterion is now enforced at a real process boundary.

## Verdict

Phase 6 exit met: a stranger can follow the README from clone/`uv sync` through
discover → group → correlate → CLI + MCP query on the Campaign fixture. Non-goals
table in README matches ADR-0020 §2 verbatim. Cross-repo roadmap Phases 0–6 are
complete. No further phases started.
