# Investigation 004 — Graphify global/merge quality & manual cross-repo map

| Field | Value |
|-------|-------|
| Status | Findings only (no implementation) |
| Date | 2026-07-18 |
| Scope | Phase 0 of [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md). Spike A: does Graphify `merge-graphs` / global merge produce real cross-repo semantic edges? Spike B: manually enumerate cross-repo dependencies — (1) negative control on the investigation-003 pair, (2) positive control on Campaign Project siblings. |
| Out of scope | Creating `repo_groups` / `cross_repo_edges`, correlation jobs, rename, Phase 1+ code. |

This document records empirical CLI/source audits. It is **not** an accepted design decision. Pivot + non-goals are recorded in [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md).

**Installed version:** graphify `0.9.5` (`graphifyy` via uv, `~/.local/bin/graphify`). PyPI latest at check time was `0.9.18`; this machine’s CLI is what was measured.

**Fixtures:**

| Role | Repos |
|------|--------|
| Negative control (Spike B §§B.1–B.4) | `workgraph` ↔ `campaign-dps` (same pair as investigation-003) |
| Positive control (Spike B §§B.6–B.10) | Campaign Project siblings under `~/Desktop/Campaign Project/` — primarily `campaign-dps`, `binder`, `campaign-admin-be`; consumer-side refs to `datasnack` (sibling checkout is a stub README only) |

| Repo | Graphify `graph.json` |
|------|------------------------|
| `/Users/rishabh.sethia/dev/workgraph` | `graphify-out/graph.json` (reachable) |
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
  /Users/rishabh.sethia/dev/workgraph/graphify-out/graph.json \
  "/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps/graphify-out/graph.json" \
  --out /tmp/merged-graph.json
```

CLI reported: `Merged 2 graphs -> 6091 nodes, 15790 edges`.

| Metric | workgraph | campaign-dps | Sum | Merged |
|--------|----------|--------------|-----|--------|
| nodes | 1 526 | 4 565 | 6 091 | **6 091** |
| links | 2 589 | 13 201 | 15 790 | **15 790** |

- Node count = exact sum (no dedup of shared symbols).
- Edge count = exact sum (no new edges).
- After merge, every node has `repo` ∈ {`workgraph`, `campaign-dps`} with counts **1526 / 4565**.
- Classifying every merged link by endpoint `repo`: **2589** intra-workgraph, **13201** intra-campaign-dps, **0 cross-repo**.

### A.4 Shared labels are *not* linked

Eight labels appear in **both** corpora (coincidental name collision, not shared identity). Examples:

| Label | What it is in each repo |
|-------|-------------------------|
| `Platform` | workgraph Python package/`platform` vs Java `GlobalRequestParameters.platform` field |
| `.execute()` | SQLite `Database.execute` vs Java strategy `execute` methods |
| `Logger` | workgraph logger node vs Java `java.util.logging` / util loggers |
| `README.md` / `ARCHITECTURE.md` | Each repo’s own docs |
| `Retry` | A heading in Decision 020 vs an unrelated campaign-dps node |

Merged output keeps **separate** namespaced nodes (e.g. `workgraph::…` and `campaign-dps::…`) and adds **no** edge between them.

### A.5 Verdict (Spike A)

**Naive union of two separate graphs with namespaced IDs — not a real cross-repo semantic edge set.**

Evidence: exact additive node/edge counts; `nx.compose` + ID prefix only; zero edges with endpoints in different `repo` values; same-label collisions left unlinked. Marketing language (“cross-repo graph”) describes a **joined view for traversal across a multi-repo bag**, not derived coupling. workgraph cannot treat Graphify merge/global as a substitute for Phases 2–4 correlation.

---

## Spike B — Manual cross-repo dependency map

Method (both controls): read manifests, imports, HTTP/gRPC/Feign client usage, and config URL references. Change-coupling was **not** verified via git history (per Phase 0 brief); where co-change would be expected, it is flagged as *likely*.

---

### Negative control — `workgraph` ↔ `campaign-dps`

Same pair as investigation-003. Remains correct and useful: Phases 2–4 should emit **empty** `cross_repo_edges` on this pair alone.

#### B.1 Shared-dependency-version

| Finding | Category | Evidence |
|---------|----------|----------|
| **None between this pair** | shared-dependency-version | workgraph is Python (`pyproject.toml` / `uv.lock`; runtime deps centered on `watchdog` + std tooling). campaign-dps is Maven/Java (`pom.xml`; Spring Boot, Feign, Drools, Kafka, Mongo drivers, etc.). No shared package ecosystem, no overlapping coordinate names that represent the same artifact. |

A Phase 2 correlator run on this pair alone would correctly emit **zero** `shared_dependency` edges.

#### B.2 Contract / API-call

| Finding | Category | Evidence |
|---------|----------|----------|
| **None between this pair** | contract/API-call | No imports of each other’s packages/modules. campaign-dps source never mentions `workgraph`. workgraph mentions `campaign-dps` only as a **fixture path** in investigation docs (001–003), not as a runtime dependency. No Feign/HTTP client in either repo targeting the other. |

#### B.3 Likely git change-coupling

| Finding | Category | Evidence |
|---------|----------|----------|
| **None expected between this pair** | (likely) git-change-coupling | Unrelated products (local agent/daemon tooling vs CMS campaign DPS). No shared release train, no monorepo, no submodule link. Phase 4 on this pair alone would be a null fixture. |

#### B.4 Complete map for the negative-control pair

**Empty.** Every real cross-repo dependency category between `workgraph` and `campaign-dps` is vacant.

That is itself useful Phase 0 sizing: investigation-003 chose these repos to stress **storage/query formats**, not coupling. They remain excellent for tool-format spikes and **negative** tests for Phases 2–4 (expect empty `cross_repo_edges`).

#### B.5 Fixture note (resolved by positive control below)

§B.5 originally flagged that Campaign Project siblings *do* couple to campaign-dps and recommended expanding the map later. That expansion is now §§B.6–B.10. The note’s examples remain accurate pointers into the positive-control evidence.

---

### Positive control — Campaign Project siblings

Repos under `~/Desktop/Campaign Project/` inspected manually (same categories as §§B.1–B.3). Focus: edges involving **campaign-dps** and siblings that appear in config / Feign / shared Maven coords (`binder`, `campaign-admin-be`, `datasnack`, plus shared-platform signals also visible in `offer-selector-service`).

**Fixture caveat — `datasnack`:** the local checkout is a stub (`README.md` + indexes only; GitLab remote `cms/datasnack`). Consumer-side evidence in campaign-dps still counts for Phase 3 sizing; provider-side OpenAPI/proto matching needs a full source tree when available.

#### B.6 Shared-dependency-version

| Finding | Category | Evidence |
|---------|----------|----------|
| **Same Spring Boot parent** | shared-dependency-version | `spring-boot-starter-parent` **3.4.10** in `campaign-dps`, `binder`, `campaign-admin-be`, and `offer-selector-service` `pom.xml` files. |
| **Same Spring Cloud BOM (subset)** | shared-dependency-version | `spring-cloud.version` **2024.0.2** in `binder` and `campaign-admin-be` (BOM import). campaign-dps uses OpenFeign starters without that BOM property in the same form. |
| **Shared internal platform GAVs** | shared-dependency-version | Multiple siblings depend on `com.dt.boot` (`metric-spring-boot-starter`, `logger-spring-boot-starter`, …), `com.dt.auth:core`, and/or `com.dt.platform:dt-feignclient-spring-boot-starter`. Versions often **diverge** across repos (e.g. campaign-dps `metric-spring-boot-starter` `11.3.4.11-SNAPSHOT` vs campaign-admin-be `15.1.7-SNAPSHOT`; logger `15.0.26-SNAPSHOT` vs `16.0.3`) — Phase 2 should emit edges for the shared coordinate even when versions differ, and surface the version pair as evidence. |

A Phase 2 correlator on this sibling group should emit **non-empty** `shared_dependency` edges (unlike the negative control).

#### B.7 Contract / API-call

| Finding | Category | Evidence |
|---------|----------|----------|
| **campaign-dps → datasnack (Feign + URL)** | contract/API-call | `RecommendationApiFeignClient` `@RequestLine("POST /recommendation/datasnack")` with header `appName: campaign-dps`; wired in `FeignClientConfig` via `${dt.recommendationApi.path}`. `DATASNACK_APOLLO_URL=…/apollo/datasnack` in `application.properties`. `@EnableFeignClients` on `DPS_Application`. |
| **campaign-dps → binder (stream client name)** | contract/API-call | Across `src/main/resources/stream/application-stream-*.properties`, many `cable.configuration.*_stream.supported.clients=binder` entries (e.g. `gdc_stream`, `hu_stream`, `pl_stream`, …). Names the sibling service as the Kafka/cable client for stream pipelines. |
| **campaign-dps → campaign-admin-be (HTTP path match)** | contract/API-call | DPS config: `cms.marketing-user-segment-url=…/user-segment/api/v1/cms-dps?natCoKey=`. campaign-admin-be exposes `CmsDpsApi` `@RequestMapping("/user-segment/api/v1/cms-dps")` — path-level contract match without shared Java packages. |
| **binder → campaign-admin-be (Feign root)** | contract/API-call | binder `application-preprod.properties`: `campaign.admin.feign.root.path=https://campaign-admin.preprod.om.yo-digital.com` (and related CMS campaign API URLs). |

#### B.8 Likely git change-coupling

| Finding | Category | Evidence |
|---------|----------|----------|
| **Same product family / release train** | (likely) git-change-coupling | Sibling CMS/campaign services under one desktop parent; shared internal `com.dt.*` SNAPSHOT platform libs; stream `supported.clients` and Feign URL paths encode sibling names. Platform starter bumps and cable/stream contract changes are *likely* to co-land across repos — not proven via git history in this pass. |
| **Null for Phase 4 risk on negative pair only** | (likely) git-change-coupling | Positive control removes the “no shared history available in fixtures” concern for Phase 4 sizing; the negative pair remains a null fixture. |

#### B.9 Complete map (positive control — summary)

| From → To | shared-dep | contract/API | likely change-coupling |
|-----------|------------|--------------|------------------------|
| campaign-dps → datasnack | (platform only; no datasnack pom in checkout) | **yes** (Feign route + Apollo URL) | likely (product family) |
| campaign-dps → binder | **yes** (Spring Boot 3.4.10 + `com.dt.*`) | **yes** (`supported.clients=binder`) | likely |
| campaign-dps → campaign-admin-be | **yes** (Spring Boot + `com.dt.*` / Spring Cloud on admin) | **yes** (`/user-segment/api/v1/cms-dps`) | likely |
| binder → campaign-admin-be | **yes** | **yes** (admin Feign root URL) | likely |
| offer-selector-service ↔ others | **yes** (same Boot parent + `com.dt.*`) | weaker / indirect in this pass | possible |

#### B.10 Implications vs negative control

- **Negative control** (`workgraph`↔`campaign-dps`): empty map — regression fixture for “correlator stays quiet.”
- **Positive control** (Campaign Project siblings): dense enough to tune Phase 2–4 precision/recall; keep as the primary evaluation group.
- `datasnack` needs a real source checkout before Phase 3 can score provider-side OpenAPI/route matching against the Feign consumer.

---

## Combined implications for CROSS_REPO_ROADMAP

1. **Do not build Phase 2–4 on Graphify merge/global.** It namespaces and unions; workgraph must own `cross_repo_edges` computation (manifests, contracts, git history).
2. **Use both fixture roles.** Keep `workgraph`+`campaign-dps` for empty-result regression; evaluate correlators on the **Campaign Project sibling group** (positive control above).
3. Aligns with investigation-003: prefer tool CLIs for *intra*-repo queries; **cross**-repo coupling is a new workgraph product layer ([ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md)).

---

## Stop line

Investigation complete (negative + positive Spike B maps). **No schema. No correlators. No rename.**
