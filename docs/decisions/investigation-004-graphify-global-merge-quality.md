# Investigation 004 — Graphify global/merge quality & manual cross-repo map

| Field | Value |
|-------|-------|
| Status | Findings only (no implementation) |
| Date | 2026-07-18 |
| Scope | Phase 0 of [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md). Spike A: does Graphify `merge-graphs` / global merge produce real cross-repo semantic edges? Spike B: manually enumerate cross-repo dependencies between the investigation-003 fixture pair. |
| Out of scope | Creating `repo_groups` / `cross_repo_edges`, correlation jobs, rename, Phase 1+ code. |

This document records empirical CLI/source audits. It is **not** an accepted design decision. Pivot + non-goals are recorded in [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md).

**Installed version:** graphify `0.9.5` (`graphifyy` via uv, `~/.local/bin/graphify`). PyPI latest at check time was `0.9.18`; this machine’s CLI is what was measured.

**Fixtures (same pair as investigation-003):**

| Repo | Graphify `graph.json` |
|------|------------------------|
| `/Users/rishabh.sethia/dev/devgraph` | `graphify-out/graph.json` (reachable) |
| `/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps` | `graphify-out/graph.json` (reachable) |

---

## Spike A — Graphify multi-repo / merge quality

### A.1 Which command actually exists (0.9.5)

`graphify --help` (this install) exposes:

| Command | Stated purpose |
|---------|----------------|
| **`merge-graphs <g1> <g2> […] [--out …]`** | “merge two or more graph.json files into one cross-repo graph” (default out: `graphify-out/merged-graph.json`) |
| `global add \| remove \| list \| path` | Maintain `~/.graphify/global-graph.json` |
| `merge-driver` | Git union-merge helper for `graph.json` conflicts (unrelated to semantic cross-repo edges) |

There is **no** separate `graphify global-merge` verb on 0.9.5. The help line that markets “cross-repo graph” is **`merge-graphs`**. (`graphify.net` CLI docs URL returned 403/404 from this environment; command names were taken from the installed `--help` and package source under the uv tool env.)

### A.2 What `merge-graphs` does in source

Implementation (`graphify/__main__.py` → `merge-graphs`):

1. Load each `graph.json` as a NetworkX graph.
2. Derive `repo_tag` as **`Path(graph.json).parent.parent.name`** (i.e. the directory that contains `graphify-out/`).
3. Call `prefix_graph_for_global(G, repo_tag)` — relabel every node id to `{repo_tag}::{{old_id}`, set `repo` + `local_id`, **leave labels unchanged**.
4. **`networkx.compose`** the prefixed graphs into one undirected `Graph`.
5. Write node-link JSON.

`prefix_graph_for_global` (in `graphify/build.py`) only namespaces IDs and stamps `repo`. It does **not** create edges between repos, merge same-label nodes, or run a cross-repo inference pass.

### A.3 Empirical merge of the two fixtures

Command run:

```bash
graphify merge-graphs \
  /Users/rishabh.sethia/dev/devgraph/graphify-out/graph.json \
  "/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps/graphify-out/graph.json" \
  --out /tmp/merged-graph.json
```

CLI reported: `Merged 2 graphs -> 6091 nodes, 15790 edges`.

| Metric | devgraph | campaign-dps | Sum | Merged |
|--------|----------|--------------|-----|--------|
| nodes | 1 526 | 4 565 | 6 091 | **6 091** |
| links | 2 589 | 13 201 | 15 790 | **15 790** |

- Node count = exact sum (no dedup of shared symbols).
- Edge count = exact sum (no new edges).
- After merge, every node has `repo` ∈ {`devgraph`, `campaign-dps`} with counts **1526 / 4565**.
- Classifying every merged link by endpoint `repo`: **2589** intra-devgraph, **13201** intra-campaign-dps, **0 cross-repo**.

### A.4 Shared labels are *not* linked

Eight labels appear in **both** corpora (coincidental name collision, not shared identity). Examples:

| Label | What it is in each repo |
|-------|-------------------------|
| `Platform` | DevGraph Python package/`platform` vs Java `GlobalRequestParameters.platform` field |
| `.execute()` | SQLite `Database.execute` vs Java strategy `execute` methods |
| `Logger` | DevGraph logger node vs Java `java.util.logging` / util loggers |
| `README.md` / `ARCHITECTURE.md` | Each repo’s own docs |
| `Retry` | A heading in Decision 020 vs an unrelated campaign-dps node |

Merged output keeps **separate** namespaced nodes (e.g. `devgraph::…` and `campaign-dps::…`) and adds **no** edge between them.

### A.5 Verdict (Spike A)

**Naive union of two separate graphs with namespaced IDs — not a real cross-repo semantic edge set.**

Evidence: exact additive node/edge counts; `nx.compose` + ID prefix only; zero edges with endpoints in different `repo` values; same-label collisions left unlinked. Marketing language (“cross-repo graph”) describes a **joined view for traversal across a multi-repo bag**, not derived coupling. DevGraph cannot treat Graphify merge/global as a substitute for Phases 2–4 correlation.

---

## Spike B — Manual cross-repo dependency map (fixture pair)

Method: read manifests, imports, HTTP/gRPC/Feign client usage, and config URL references across **devgraph ↔ campaign-dps** only. Change-coupling was **not** verified via git history (per Phase 0 brief); where co-change would be expected, it is flagged as *likely*.

### B.1 Shared-dependency-version

| Finding | Category | Evidence |
|---------|----------|----------|
| **None between this pair** | shared-dependency-version | DevGraph is Python (`pyproject.toml` / `uv.lock`; runtime deps centered on `watchdog` + std tooling). campaign-dps is Maven/Java (`pom.xml`; Spring Boot, Feign, Drools, Kafka, Mongo drivers, etc.). No shared package ecosystem, no overlapping coordinate names that represent the same artifact. |

A Phase 2 correlator run on this pair alone would correctly emit **zero** `shared_dependency` edges.

### B.2 Contract / API-call

| Finding | Category | Evidence |
|---------|----------|----------|
| **None between this pair** | contract/API-call | No imports of each other’s packages/modules. campaign-dps source never mentions `devgraph`. DevGraph mentions `campaign-dps` only as a **fixture path** in investigation docs (001–003), not as a runtime dependency. No Feign/HTTP client in either repo targeting the other. |

### B.3 Likely git change-coupling

| Finding | Category | Evidence |
|---------|----------|----------|
| **None expected between this pair** | (likely) git-change-coupling | Unrelated products (local agent/daemon tooling vs CMS campaign DPS). No shared release train, no monorepo, no submodule link. Phase 4 on this pair alone would be a null fixture. |

### B.4 Complete map for the mandated pair

**Empty.** Every real cross-repo dependency category between `devgraph` and `campaign-dps` is vacant.

That is itself useful Phase 0 sizing: investigation-003 chose these repos to stress **storage/query formats**, not coupling. They remain excellent for tool-format spikes and **negative** tests for Phases 2–4 (expect empty `cross_repo_edges`).

### B.5 Fixture note (not part of the pair map — sizing for later phases)

Under `~/Desktop/Campaign Project/` there **are** sibling git repos that *do* couple to campaign-dps (e.g. config URLs / client names referencing `datasnack`, `binder`, Feign-enabled Spring Cloud clients, shared `com.dt.*` platform artifacts). Examples from campaign-dps alone:

- `DATASNACK_APOLLO_URL=…/apollo/datasnack` in `application.properties`
- stream configs: `supported.clients=binder`
- `@EnableFeignClients` in `DPS_Application.java`
- Maven `com.dt.platform` / `com.dt.boot` / `com.dt.auth` groupIds (internal platform libs — may or may not map 1:1 to sibling checkout folders)

**Recommendation for Phases 2–4:** keep `devgraph`+`campaign-dps` as a negative control; add a **Campaign Project sibling group** (e.g. `campaign-dps` + `datasnack` / `binder` / `campaign-admin-be`) as the positive fixture set. Not expanded into a full manual map here — out of scope for the mandated pair.

---

## Combined implications for CROSS_REPO_ROADMAP

1. **Do not build Phase 2–4 on Graphify merge/global.** It namespaces and unions; DevGraph must own `cross_repo_edges` computation (manifests, contracts, git history).
2. **investigation-003 fixtures alone under-size Phases 2–4.** Need a same-ecosystem multi-repo group for precision/recall; keep the current pair for “empty result” regression.
3. Aligns with investigation-003: prefer tool CLIs for *intra*-repo queries; **cross**-repo coupling is a new DevGraph product layer ([ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md)).

---

## Stop line

Investigation complete. **No schema. No correlators. No rename.**
