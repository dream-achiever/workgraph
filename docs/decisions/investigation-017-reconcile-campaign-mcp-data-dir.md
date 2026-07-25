# Investigation 017 — Reconcile Campaign MCP onto live daemon DB (proof-of-life prep)

| Field | Value |
|-------|-------|
| Status | **Blocked at Step 4** — Steps 1–3 complete; proposed config diff below is **not applied**. Proceed only after a human applies Step 3 and confirms MCP/Cursor restart |
| Date | 2026-07-25 |
| Scope | Confirm stale Campaign MCP DB edges are regenerable; resolve `workgraph_DATA_DIR` casing ambiguity; propose (not apply) pointing Campaign MCP at the live LaunchAgent data_dir so a fresh group+correlate can produce the first non-empty `cross_repo_edges` on current schema |
| Related | [Investigation 016](investigation-016-runtime-population-gap.md) (split-brain finding); Phase 1 groups / `graph.correlate`; Phase 8B presupposes a live non-empty edge graph |
| Method | Sample 3 edge types from stale `.workgraph-data` DB and verify cited evidence still on disk/git; codegraph + ripgrep of env override call sites; read Campaign `workgraph.toml` + `.cursor/mcp.json` for what actually governs MCP |
| Next free IDs at start | Investigation **017** (after 016); no ADR |

## Why this exists

Investigation 016 showed the LaunchAgent writes Application Support (`repo_groups=0`, edges empty) while Campaign Cursor MCP reads a stale `.workgraph-data` DB (79 edges, schema v6). Before Phase 8B, we need one live, current-schema DB with a real group and non-empty `cross_repo_edges`. This investigation only **prepares** that; Step 4 (group accept + correlate + row-count) waits on a human config apply.

---

## Step 1 — Nothing uniquely lost by retiring the stale MCP DB

Stale DB: `/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data/workgraph.sqlite3`  
Edge mix: `shared_dependency` 39 + `config_reference` 34 + `change_coupling` 6 (no `contract_match` rows). All three types are recomputed by `correlate_group` from manifests / config files / git history — verified by checking **current** evidence for one edge of each type:

### A — `shared_dependency` (binder ↔ campaign-dps)

Stale evidence:

```json
{"coordinate":"org.springframework.boot:spring-boot-starter-parent",
 "src_manifest":"pom.xml","src_repo":"binder","src_version":"3.4.10",
 "dst_manifest":"pom.xml","dst_repo":"campaign-dps","dst_version":"3.4.10"}
```

Still present today:

```text
binder/pom.xml:8-9     spring-boot-starter-parent / 3.4.10
campaign-dps/pom.xml:7-8  spring-boot-starter-parent / 3.4.10
```

### B — `config_reference` (campaign-dps → binder via `supported.clients`)

Stale evidence cited  
`src/main/resources/stream/application-ledger-nonprod.properties:9`  
`cable.configuration.ledger.supported.clients=binder`.

Still present today — **same path, same line number, same value**:

```text
9:cable.configuration.ledger.supported.clients=binder
```

Also re-checked `DATASNACK_APOLLO_URL` (another stale config edge): still at  
`campaign-dps/.../application.properties:350` with the same URL containing `datasnack`.

### C — `change_coupling` (campaign-admin-be ↔ user_survey)

Stale evidence cited concrete SHAs in a 180d proximity pair, e.g.  
`src_sha=2a6d6321…` (admin-be), `dst_sha=bb40e2fc…` (user_survey).

```text
$ git -C campaign-admin-be cat-file -t 2a6d6321496df93a3a0f448f8352e34280ab6582
commit
$ git -C user_survey cat-file -t bb40e2fc753052b154b2fe001ff195f89164b331
commit
```

(Same check passed for a campaign-dps ↔ user_survey pair: `7deede8e…` / `777a4113…`.)

**Verdict:** no non-recoverable payload in the stale DB. Counts/confidence on a fresh correlate may differ (lookback window moves; pom/config edits), but nothing here is a one-shot artifact that would be lost by pointing MCP at the daemon DB and re-correlating. **Proceed.**

---

## Step 2 — `workgraph_DATA_DIR` vs `WORKGRAPH_DATA_DIR`

| Mechanism | Exact key | Where | Callers |
|-----------|-----------|-------|---------|
| `apply_env_overrides` | **`workgraph_DATA_DIR`** (lowercase `workgraph_` prefix) | `config/__init__.py:425-426` | `ConfigManager.load_file` / `load_defaults` only — reached via **`load_watch_config`** (watch, daemon CLI config load, and MCP’s first config load) |
| MCP second override | **`WORKGRAPH_DATA_DIR`** (all-caps) | `mcp/server.py:53-55`, `mcp/context.py:237-239` | After `resolve_data_dir`, **wins** for MCP tool DB opens |

Tests: `tests/test_config.py` exercises the **lowercase** key through `apply_env_overrides`. MCP/context tests set **`WORKGRAPH_DATA_DIR`** (uppercase) and rely on the MCP/context override, not `apply_env_overrides`.

**Plain answer:** lowercase `workgraph_DATA_DIR` is **live code, not dead** — every TOML/default config load runs it. It is **not** what Campaign’s MCP env sets today. Campaign sets uppercase `WORKGRAPH_DATA_DIR`, which:

- **is** honored on the MCP path (server + context overrides), and
- **is ignored** by `apply_env_overrides` (so a watch/daemon process that relied only on uppercase `WORKGRAPH_DATA_DIR` with no TOML `data_dir` would silently keep the platform default).

That is a real casing inconsistency on a live path; **not fixed in this investigation** (per brief). Campaign’s current MCP still works for data_dir because both TOML `data_dir` and uppercase `WORKGRAPH_DATA_DIR` point at `.workgraph-data`.

---

## Step 3 — Proposed reconciliation (NOT applied)

### What actually governs Campaign Cursor MCP

From `.cursor/mcp.json`:

```text
command: …/workgraph/.venv/bin/workgraph
args:    mcp --config …/Campaign Project/workgraph.toml
env:     WORKGRAPH_CONFIG=…/workgraph.toml
         WORKGRAPH_DATA_DIR=…/Campaign Project/.workgraph-data   ← MCP override (wins)
         WORKGRAPH_GROUP=campaign
```

Resolution order in MCP (`server.py::_open` / `context.py::_open_stores`):

1. `--config` → `load_watch_config` → TOML `data_dir` (today: `.workgraph-data`)
2. `resolve_data_dir(config)`
3. If `WORKGRAPH_DATA_DIR` set → **replace** data_dir

So **both** TOML `data_dir` and `WORKGRAPH_DATA_DIR` currently select the stale DB. Changing only one leaves a footgun (CLI with `--config` alone vs MCP with env). Change **both** to the live daemon data_dir. Do **not** restart daemon LaunchAgent — it already uses Application Support via platform default + no TOML `data_dir` in its own config.

Target data_dir:

```text
/Users/rishabh.sethia/Library/Application Support/workgraph
```

(SQLite file: `…/workgraph/workgraph.sqlite3`)

### Proposed diff (show only — human applies)

**`Desktop/Campaign Project/workgraph.toml`**

```diff
 schema_version = 1
-data_dir = "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data"
+data_dir = "/Users/rishabh.sethia/Library/Application Support/workgraph"

 [discovery]
 roots = ["/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps", "/Users/rishabh.sethia/Desktop/Campaign Project/binder", "/Users/rishabh.sethia/Desktop/Campaign Project/datasnack"]
```

**`Desktop/Campaign Project/.cursor/mcp.json`**

```diff
       "env": {
         "WORKGRAPH_CONFIG": "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml",
-        "WORKGRAPH_DATA_DIR": "/Users/rishabh.sethia/Desktop/Campaign Project/.workgraph-data",
+        "WORKGRAPH_DATA_DIR": "/Users/rishabh.sethia/Library/Application Support/workgraph",
         "WORKGRAPH_GROUP": "campaign"
       }
```

After apply: restart Cursor’s workgraph MCP connection (or reload MCP). **Do not** `daemon uninstall` / wipe Application Support — that is the live discovery DB we want to keep.

### Notes before Step 4

- Daemon DB still has **`repo_groups=0`**; `WORKGRAPH_GROUP=campaign` will fail MCP tools until a group named `campaign` exists (or the env is updated to match whatever `repos group suggest/accept` creates). Prefer accepting a suggestion **named/relabeled `campaign`**, or update `WORKGRAPH_GROUP` to the accepted name.
- Daemon discovery roots today are `$HOME` (15 repos including non-Campaign). `group suggest` may propose more than the Campaign AI DLC subset — Step 4 must flag if human correction is needed, not silently override.
- Stale `.workgraph-data` can be left on disk or deleted later; retiring it is optional once MCP no longer points there.

---

## Step 4 — Blocked (awaiting human)

Not run. After the human confirms Step 3 applied + MCP restarted, resume with:

1. `workgraph repos group suggest` against the daemon data_dir / config  
2. `accept --confirm` (or report if suggestion needs correction)  
3. Natural post-sync correlate **or** `workgraph graph deps --refresh`  
4. Same row-count audit as Investigation 016 on Application Support DB (before/after)

Until then, this investigation does **not** claim a non-zero live `cross_repo_edges` count.

---

## Hit / miss (this session)

| Check | Result |
|-------|--------|
| Stale edges regenerable from current repos | **Hit** — verified one shared_dependency, two config_reference keys, and change_coupling SHAs |
| Lowercase `workgraph_DATA_DIR` dead code? | **Miss (as dead)** — live via `apply_env_overrides`; casing mismatch with MCP’s uppercase override is a real inconsistency, unfixed here |
| Config reconciliation applied | **Not done** — proposed only |
| Live non-zero `cross_repo_edges` on schema v9 | **Blocked** on Step 4 |

## Explicit non-actions

- No product code change; no `git commit` / `git push` of Campaign config (outside this repo).  
- No daemon restart, no MCP reload, no group create/accept, no correlate.  
- Stale DB not deleted.
