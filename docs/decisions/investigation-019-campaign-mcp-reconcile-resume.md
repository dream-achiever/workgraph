# Investigation 019 — Campaign MCP reconcile onto live daemon data_dir (resumes Investigation 017)

| Field | Value |
|-------|-------|
| Status | **Done.** Config applied, group accepted, correlate produced 978 live `cross_repo_edges` on the daemon's Application Support DB |
| Date | 2026-07-26 |
| Scope | Resume Investigation 017 Step 4, which was explicitly blocked pending human config apply |
| Related | [Investigation 016](investigation-016-runtime-population-gap.md) (split-brain finding), [Investigation 017](investigation-017-reconcile-campaign-mcp-data-dir.md) (Steps 1–3, proposed diff) |
| Method | Applied Investigation 017's proposed diff verbatim (confirmed current file contents matched its documented "before" state first); ran `workgraph repos group suggest` / `accept --confirm` / `graph deps --refresh` against the real Application Support data_dir via Campaign's own `--config`; row-count audit before/after on both the stale and live DBs |
| Next free ID at start | Investigation 019 |

## What this resumes

Investigation 017 Steps 1–3 confirmed the stale `.workgraph-data` DB's 79 edges were regenerable and proposed (but did not apply) pointing Campaign's MCP `workgraph.toml` + `.cursor/mcp.json` at the live LaunchAgent's Application Support data_dir. Step 4 (group accept + correlate + row-count proof-of-life) was explicitly left blocked on a human applying that config and restarting the MCP connection. This investigation applies it.

## Step 1 — Confirmed current state matched Investigation 017's documented "before"

```
Desktop/Campaign Project/workgraph.toml:
  data_dir = "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data"

Desktop/Campaign Project/.cursor/mcp.json:
  WORKGRAPH_DATA_DIR = "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data"
  WORKGRAPH_GROUP = "campaign"
```

Matched exactly — nothing had drifted since Investigation 017.

## Step 2 — Applied the proposed diff

Both files edited exactly as Investigation 017 proposed:

```diff
 schema_version = 1
-data_dir = "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data"
+data_dir = "/Users/rishabh.sethia/Library/Application Support/workgraph"
```

```diff
-        "WORKGRAPH_DATA_DIR": "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data",
+        "WORKGRAPH_DATA_DIR": "/Users/rishabh.sethia/Library/Application Support/workgraph",
```

Daemon LaunchAgent itself untouched, as instructed (it already uses Application Support via platform default).

**MCP connection restart**: I cannot restart Cursor's own MCP client process from this session — that is a Cursor-side action only the human can take (reload the MCP connection, or restart Cursor). The config files are now correct; the CLI proof below runs against the identical `--config`/data_dir the MCP will use once reloaded, so the group/edges it will see are already real, not merely predicted.

## Step 3 — Group suggest/accept found a naming mismatch, corrected

`workgraph repos group suggest --config .../workgraph.toml` (now resolving to the live data_dir, discovery roots = `$HOME`, 15 repos) returned three candidates; the relevant one:

```
parent_dir:Campaign Project  (11 repos: avengers, binder, campaign-admin-be,
  campaign-ai-dlc, campaign-dps, datasnack, datasnack-batch, dt-lambda,
  offer-selector-service, tasker, user_survey)
```

This is exactly the Campaign AI DLC subset — Investigation 017 flagged that the daemon's 15-repo `$HOME` discovery might propose more than Campaign and require human correction; it did not (non-Campaign repos like this `workgraph` checkout and `Music/Parcero/TAY` were correctly excluded by the heuristic, and same-origin `campaign-dps` worktrees were correctly split into their own `same_origin_worktrees` suggestion instead of being folded in).

```
$ workgraph repos group accept "parent_dir:Campaign Project" --confirm
accepted parent_dir:Campaign Project → group Campaign Project
```

The CLI has no group-rename flag, so the accepted group is named **"Campaign Project"**, not `campaign` (the name `WORKGRAPH_GROUP` in `.cursor/mcp.json` already assumed). Per Investigation 017's own explicit note ("update `WORKGRAPH_GROUP` to the accepted name"), updated:

```diff
-        "WORKGRAPH_GROUP": "campaign"
+        "WORKGRAPH_GROUP": "Campaign Project"
```

## Step 4 — Correlate ran; row-count audit

```
$ workgraph graph deps --group "Campaign Project" --refresh --config .../workgraph.toml
group=Campaign Project  edges=978
```

| Table | Stale `.workgraph-data` (schema v6, untouched) | Live Application Support (schema v9) — before | Live Application Support — after |
|-------|---|---|---|
| `repo_groups` | 1 | 0 | 1 (`Campaign Project`, generation 1) |
| `repo_group_members` | — | 0 | 11 |
| `cross_repo_edges` | 79 | 0 | **978** |
| `datasources` | (table doesn't exist at v6) | 0 | 0 |
| `datasource_references` | (table doesn't exist at v6) | 0 | 0 |

`cross_repo_edges` by type on the live DB: `config_reference` 726, `shared_dependency` 234, `change_coupling` 18 (no `contract_match` — consistent with Investigation 017's note that the stale DB also had none).

This is the first non-empty, current-schema (`v9`, generation-pinned per ADR-0032) `cross_repo_edges` on the live daemon DB — the exact proof-of-life Investigation 016/017 were blocked on. `datasources`/`datasource_references` stayed empty; not investigated further here (out of this step's scope — Investigation 016 already covered why `datasources` scanning is separate from group/correlate wiring, and this session's Step 3 covers Graphify AST-only extraction, a different gap).

## Explicit non-actions

- Stale `.workgraph-data` DB left on disk, untouched (not deleted) — same posture as Investigation 017.
- Daemon LaunchAgent config/process untouched.
- Did not (cannot) restart Cursor's own MCP client connection — config is ready; a human needs to reload it in their editor for the live MCP surface to reflect this.
- No `git commit`/`git push` (this investigation's file edits are outside this repo — Campaign's own `workgraph.toml`/`.cursor/mcp.json` — and this repo's own doc changes are left staged, not committed).

## Hit / miss

| Check | Result |
|-------|--------|
| Config matched Investigation 017's documented before-state | **Hit** |
| `group suggest` proposes Campaign-only subset (no human correction needed) | **Hit** |
| Group naming mismatch (`campaign` vs. accepted name) | **Hit (as predicted by 017)** — corrected `WORKGRAPH_GROUP` to `Campaign Project` |
| Non-zero live `cross_repo_edges` on schema v9 | **Hit** — 978 edges, 3 types, real group with 11 members |
| MCP connection actually restarted this session | **Miss (as expected)** — outside this session's reach; human action required |
