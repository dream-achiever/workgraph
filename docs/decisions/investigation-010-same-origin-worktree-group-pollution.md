# Investigation 010 — Same-origin worktree group pollution + nested-repo discovery

| Field | Value |
|-------|-------|
| Status | Findings (not a roadmap phase; Phases 0–7 + 9a already closed) |
| Date | 2026-07-23 |
| Scope | Reproduce whether sibling git worktrees of one Campaign member are suggested into one group and whether correlate then emits `change_coupling` / `shared_dependency` (and related) edges *between* those worktrees; separately, whether a nested `.git`-file worktree under a registered member becomes its own `repositories` row |
| Related | [Investigation 009](investigation-009-real-usage-validation.md); [ADR-0028](../architecture/adr/0028-investigation-009-adoption-registration.md) (multi-repo sole-`workgraph` registration); Phase 1 `repos group suggest`; Phase 2–4 correlate |
| Method | Live CLI on `~/Desktop/Campaign Project` with an isolated inv010 `data_dir`; verbatim MCP file read; `git worktree add` sibling + nested probes; `watch --once` for discovery (no `repos discover` CLI exists); `repos group suggest` + `graph deps` / `graph coupling --json` |
| Next free IDs at start | Investigation **010** (after 009); architecture ADR **0029** unused (no ADR in this write-up — findings only) |

## Fixture / corpus

| Item | Path / value |
|------|----------------|
| Campaign fixture workspace | `/Users/rishabh.sethia/Desktop/Campaign Project` (includes sibling `campaign-ai-dlc` among other members) |
| Member under test | `campaign-dps` @ `dt_fmp_preprod` (`864519796…`) |
| Sibling worktree (probe) | `…/Campaign Project/campaign-dps-mtv` from `origin/dt_fmp_mtv_preprod` (`041315e7c…`) — linked worktree (`.git` file → `campaign-dps/.git/worktrees/campaign-dps-mtv`) |
| Nested worktree (probe) | `…/campaign-dps/inv010-nested-probe` (`.git` file one directory deeper than the registered member root) |
| Isolated configs | `…/Campaign Project/.workgraph-inv010.toml` (+ nested A/B tomls); data under `.workgraph-data-inv010*` |
| Group used for correlate | `inv010-same-origin` (manual create/add after suggest — suggest never writes) |

Worktrees created for this session were removed afterward; inv010 data dirs / tomls left on the fixture for audit.

## 1. MCP registration (ADR-0028 multi-repo policy)

Read from disk at investigation time (`cat` of the fixture workspace file):

```json
{
  "mcpServers": {
    "workgraph": {
      "command": "/Users/rishabh.sethia/dev/workgraph/.venv/bin/workgraph",
      "args": ["mcp", "--config", "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml"],
      "env": {
        "WORKGRAPH_CONFIG": "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml",
        "WORKGRAPH_DATA_DIR": "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data",
        "WORKGRAPH_GROUP": "campaign"
      }
    }
  }
}
```

| Check | Result |
|-------|--------|
| Sole server key | **Yes** — only `"workgraph"` under `mcpServers` |
| Matches ADR-0028 multi-repo policy | **Yes** — sole `workgraph mcp` (no CodeGraph/Graphify MCP servers in this file) |
| Notes | Nested member checkouts may still have their own `.cursor/mcp.json` (e.g. under `campaign-dps`); the **fixture workspace** registration audited here is the Campaign Project root file above |

## 2. Reproduction — `repos group suggest` with same-origin sibling worktrees

### Setup (commands run)

```text
git -C …/campaign-dps worktree add …/campaign-dps-mtv -b dt_fmp_mtv_preprod origin/dt_fmp_mtv_preprod
# Isolated toml roots: campaign-dps, campaign-dps-mtv, binder, datasnack
workgraph watch --config …/.workgraph-inv010.toml --once
```

Discovery registered **four** active `repositories` rows (both worktrees as separate paths; distinct FS fingerprints because linked worktree `git_dir` differs from the main `.git`).

### Verbatim CLI output — `workgraph repos group suggest --config …/.workgraph-inv010.toml`

```text
parent_dir:Campaign Project	repos share parent directory /Users/rishabh.sethia/Desktop/Campaign Project
  /Users/rishabh.sethia/Desktop/Campaign Project/binder
  /Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps
  /Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps-mtv
  /Users/rishabh.sethia/Desktop/Campaign Project/datasnack
remote_namespace:digital	repos share git remote namespace gitlab.devops.telekom.de/digital
  /Users/rishabh.sethia/Desktop/Campaign Project/binder
  /Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps
  /Users/rishabh.sethia/Desktop/Campaign Project/datasnack
```

| Check | Result |
|-------|--------|
| Does suggest propose bundling the two worktrees into one group? | **Yes** — via `parent_dir:Campaign Project` (both listed as members of the same suggestion) |
| Does `remote_namespace` also bundle them? | **No** — `campaign-dps-mtv` omitted from `remote_namespace:digital` |
| Why remote omitted? (measured) | `read_origin_url(campaign-dps-mtv)` returned `None`: `resolve_git_dir` points at `…/campaign-dps/.git/worktrees/campaign-dps-mtv`, which has **no** `config` file (`commondir` → `../..`). Origin is only in the common git dir |

**Hypothesis outcome:** same-origin sibling worktrees **are** proposed together by the parent-dir heuristic. Remote-namespace same-origin pollution **did not** fire for this linked worktree because origin URL read failed — a separate gap, not a refutation of parent-dir bundling.

## 3. Correlate — edges *between* the two worktrees

After accepting the bundling intent by creating group `inv010-same-origin` with members `binder`, `campaign-dps`, `campaign-dps-mtv`, `datasnack`:

```text
workgraph graph deps --group inv010-same-origin --json --refresh --config …/.workgraph-inv010.toml
workgraph graph coupling --group inv010-same-origin --json --config …/.workgraph-inv010.toml
```

### Summary (from deps JSON)

```json
{
  "group": "inv010-same-origin",
  "members": ["binder", "campaign-dps", "campaign-dps-mtv", "datasnack"],
  "edge_count": 857,
  "shared_dependency": 172,
  "config_reference": 682,
  "contract_match": 0,
  "change_coupling": 3,
  "coupling_lookback_days": 180,
  "errors": []
}
```

### Edges whose endpoints are exactly `{campaign-dps, campaign-dps-mtv}`

| Edge type | Count between the two worktrees |
|-----------|----------------------------------|
| `change_coupling` | **1** |
| `shared_dependency` | **102** |
| `config_reference` | **615** |
| **Total** | **718** of 857 group edges |

### Verbatim coupling sample (between worktrees)

From `workgraph graph coupling … --json` (one of three `change_coupling` edges in the group):

```text
campaign-dps -> campaign-dps-mtv  confidence=0.366412213740458
  src_ref=git:180d;covered=33/143;rate=0.231
  dst_ref=git:180d;covered=32/36;rate=0.889
```

All three coupling edges in the group were: `binder→campaign-dps`, `binder→campaign-dps-mtv`, `campaign-dps→campaign-dps-mtv`.

### Config-reference mechanism observed

Many `config_reference` edges from `campaign-dps-mtv` → `campaign-dps` cited lines such as `metric.tape.application-name=campaign-dps` / `logger.config.application-name=campaign-dps` — token match on the **sibling worktree directory name**, not a second service.

| Check | Result |
|-------|--------|
| Are `change_coupling` edges produced between the two worktrees? | **Yes** (1) |
| Are `shared_dependency` edges produced between them? | **Yes** (102) |
| Other edge types between them? | **Yes** — 615 `config_reference` (dominant) |

## 4. Nested repo under a registered member

There is **no** `workgraph repos discover` subcommand (`workgraph repos` only exposes `group`). Discovery was exercised via `workgraph watch --once` (same reconcile path as the daemon).

Nested probe: linked worktree at  
`/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps/inv010-nested-probe`  
with `.git` file content:

```text
gitdir: /Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps/.git/worktrees/inv010-nested-probe
```

| Config | Roots | Active repos | Rows with `%inv010-nested%` |
|--------|-------|--------------|-----------------------------|
| A | `…/Campaign Project` (max_depth=4) | 12 siblings (incl. `campaign-dps`, `campaign-dps-mtv`, `campaign-ai-dlc`, …) | **0** |
| B | `…/campaign-dps` | 1 (`campaign-dps` only) | **0** |

Direct `scan_root` checks in the same session:

```text
scan_root(Campaign Project): includes …/campaign-dps and …/campaign-dps-mtv; does not include …/inv010-nested-probe
scan_root(campaign-dps): ['…/campaign-dps'] only
scan_root(inv010-nested-probe) alone: finds the nested path
```

| Check | Result |
|-------|--------|
| Is the nested `.git`-file worktree registered as its own `Repository` row when the parent member (or fixture root) is the discovery root? | **No** |
| Mechanism (code path exercised) | `scan_root` stops descending once a `.git` is found at the member root (“Do not descend into a nested repo tree”) |

## Hit / miss summary

| Kind | Observed? | Notes |
|------|-----------|-------|
| ADR-0028 sole-workgraph at Campaign fixture root | Hit | File quoted in §1 |
| Parent-dir suggest bundles same-origin sibling worktrees | **Hit** | Verbatim §2 |
| Remote-namespace suggest bundles those worktrees | Miss (this run) | Origin unread on linked worktree |
| `change_coupling` between same-origin worktrees in one group | **Hit** | 1 edge |
| `shared_dependency` between same-origin worktrees | **Hit** | 102 edges |
| `config_reference` between same-origin worktrees | **Hit** | 615 edges (self-name tokens) |
| Nested worktree registered as own repo under parent scan | **Miss** | 0 rows; intentional non-descent |

## Verdict

1. **Registration:** Campaign Project `.cursor/mcp.json` is sole-`workgraph`, consistent with ADR-0028’s multi-repo policy.
2. **Group pollution (confirmed):** `repos group suggest` **does** propose putting two sibling worktrees of `campaign-dps` in one `parent_dir` group. Once both are group members, correlate emits substantial **intra-origin** `shared_dependency` and `config_reference` edges plus a `change_coupling` edge between them — majority of the group’s edge table in this four-member probe (718/857).
3. **Nested discovery (confirmed absence):** A nested `.git`-file worktree under a registered member is **not** registered as its own `repositories` row when discovery roots are the fixture parent or the member itself. (It *would* register only if that nested path were itself a discovery root.)

No product change is proposed in this document.

## Follow-up

Implemented in [ADR-0029](../architecture/adr/0029-same-origin-worktree-group-pollution.md)
(`read_origin_url` + `commondir`, `same_origin_worktrees` suggest kind, correlate
same-origin skip). Nested-repo discovery (§4) remains out of scope.
