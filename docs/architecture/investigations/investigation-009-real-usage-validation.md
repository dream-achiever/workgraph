# Investigation 009 — Real-usage validation (session MCP history)

| Field | Value |
|-------|-------|
| Status | Findings (not a roadmap phase; Phases 0–6 already closed) |
| Date | 2026-07-19 |
| Scope | Did `workgraph_context` / `workgraph_blast_radius` / `workgraph_coupled_repos` answer **real** questions in this Cursor session’s tool-call history — not Campaign-known-answer checks |
| Related | [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) success criteria; [Investigation 008](investigation-008-readme-walkthrough.md) (fixture walkthrough); ADR-0024 provenance |
| Method | Parsed every agent transcript under this project’s Cursor agent-transcripts folder for `CallMcpTool` and for shell/Python paths that invoke the same code as the three MCP tools |

## Corpus audited

| Transcript (id) | Approximate focus | `CallMcpTool` → `workgraph_*` | `CallMcpTool` → `codegraph_explore` |
|-----------------|-------------------|------------------------------|-------------------------------------|
| Phase 6 / hardening (`1618a16f-ba41-4b57-95ae-3a1d7c80006c`) | README walkthrough, ToolNotFoundError test gap | **0** | 7 |
| Rename / daemon (`696e1062-dd76-465f-8235-a2754dbaf05a`) | package rename, daemon lifecycle | **0** | 12 |
| Phases 5a–5b (`ce4e631e-1829-4c7d-8ff6-ae40ecf6d73c`) | ranking, blast-radius implementation | **0** | 6 |

**Total across all three transcripts: 0 MCP invocations of `workgraph_context`, `workgraph_blast_radius`, or `workgraph_coupled_repos`.**

What the agents actually called for “how does this code work” during real implementation work was **CodeGraph’s** MCP (`user-codegraph` / `codegraph_explore`) against the **workgraph** checkout alone — a single-repo provider index, not the cross-repo orchestrator.

## MCP registration (why the empty history is not accidental)

At audit time:

```json
// ~/.cursor/mcp.json  (workspace where agents built workgraph)
{ "mcpServers": { "codegraph": { "command": "codegraph", "args": ["serve", "--mcp", "--path", "${workspaceFolder}"] } } }
```

```json
// ~/Desktop/Campaign Project/.cursor/mcp.json  (fixture workspace only)
{ "mcpServers": { "workgraph": { "command": "…/workgraph", "args": ["mcp", "--config", "…/workgraph.toml"], … } } }
```

Product docs (README / CROSS_REPO_ROADMAP) say the assistant should register **only** workgraph. The developer’s day-to-day Cursor config for the workgraph repo registers **only** CodeGraph. Campaign is the inverse. Agents followed the tools that were actually available.

## Real work: what was asked, what answered

These are representative `codegraph_explore` queries from this session’s real work (not paraphrased):

```text
test_group_survives_container_restart test_build_container test_plugin_crash…
attach_codegraph_plugin attach_graphify_plugin required ToolNotFoundError
cmd_repos_group _open_group_store repos group create add list argparse
provision_daemon_config plugins codegraph graphify enabled
correlate_group change_coupling shared_dependency refresh
```

| Call class | Repo group | active_file | Freshness / provenance | Correct & useful? |
|------------|------------|-------------|------------------------|-------------------|
| `codegraph_explore` (×25 across transcripts) | n/a — **no workgraph group** | workgraph source files | CodeGraph’s own index (not ADR-0017 `as of` / STALE) | **Yes** for single-repo navigation of workgraph itself |
| `workgraph_context` via MCP | — | — | — | **Never invoked** |
| `workgraph_blast_radius` via MCP | — | — | — | **Never invoked** |
| `workgraph_coupled_repos` via MCP | — | — | — | **Never invoked** |

Miss classification for the empty rows: **not** ranking, **not** missing edge, **not** “no tool covers this yet.” The tools exist. This is **“tool not on the agent’s path / not selected”** — a product-adoption / registration gap relative to VISION.md’s primary workflow diagram (assistant → workgraph MCP → …).

## Fixture path in the same session (contrast only)

The same Phase 6 transcript *did* exercise the three tools via shell/Python against the Campaign fixture ([Investigation 008](investigation-008-readme-walkthrough.md)). That is **known-answer validation**, not real usage. Recorded here so the two paths are not collapsed:

### A. `workgraph_context` (same code path as MCP tool)

```text
query='How does campaign-dps call datasnack and binder? Feign RecommendationApi supported.clients'
active_file=…/campaign-dps/…/FeignClientConfig.java
group=campaign (phase-6 isolated data dir)

## Freshness (ADR-0017 — commit-only sync)
binder as of 6544e11 (STALE — HEAD is 7c7854e; graphify index behind HEAD)
campaign-admin-be as of 6544e11 (STALE — HEAD is 20fa82e; graphify index behind HEAD)
campaign-dps as of 8645197 (indexes match HEAD)
datasnack as of dde6e49 (indexes match HEAD)
user_survey as of 6544e11 (STALE — HEAD is 24d24cf; graphify index behind HEAD)

## Context …
### campaign-dps
[cross_repo_edge source=edge_store score=2.00]
config_reference … DATASNACK_APOLLO_URL → datasnack
[cross_repo_edge source=edge_store score=2.00]
config_reference … supported.clients → binder
```

| Check | Result | Bucket |
|-------|--------|--------|
| Ranking (campaign-dps first) | Hit | — |
| Provenance `source=edge_store` on structural edges | Hit (ADR-0024) | — |
| Freshness STALE on binder/admin/user_survey | Hit vs graphify `built_at_commit` lag (note: some stamps showed `6544e11`, a workgraph SHA, which looks like a **stale freshness** quirk worth a separate look — not validated as HEAD of those repos) | possible **stale freshness** anomaly |
| datasnack provider-side content | Still thin | **missing data** (stub), same as Inv 005/006 — not ranking |

### B. `workgraph_blast_radius` / `workgraph_coupled_repos`

```text
registered tools: ['workgraph_blast_radius', 'workgraph_context', 'workgraph_coupled_repos']
workgraph_blast_radius … RecommendationApiFeignClient → in-repo source=cli impact (nodeCount 8) + edge_store hops
workgraph_coupled_repos campaign-dps → binder/admin/datasnack/user_survey via edge_store
```

Fixture verdict: tools return correct, provenance-tagged answers when deliberately driven — consistent with Investigations 006–008. **That does not satisfy VISION success criteria for this session’s real work.**

## Hit / miss summary (real usage only)

| Kind | Count | Notes |
|------|-------|-------|
| Ranking problem | 0 observed | No real `workgraph_context` rankings to judge |
| Missing edge / data | 0 observed in real usage | Campaign datasnack stub remains a fixture-only data gap |
| Wrong provenance tag | 0 observed in real usage | |
| Stale freshness (real usage) | n/a | workgraph freshness stamps never consulted during real work |
| **No tool covers this** | 0 | Tools exist |
| **Tool never invoked / not registered** | **all real questions** | Recurring across 3 transcripts, 25 `codegraph_explore` vs 0 `workgraph_*` MCP |

## Recurring pattern → implied fix shape (finding only — do not implement)

Pattern: when the task is “change workgraph itself,” agents reach for **per-repo CodeGraph MCP** (what’s registered). `workgraph_*` is only exercised when a human/agent deliberately scripts Campaign or opens the Campaign workspace.

Implied fix shapes (any one may be enough; none started here):

1. **Registration / default config** — make workgraph the sole MCP entry in the developer’s Cursor config for multi-repo workspaces (README already says this; practice doesn’t match for the workgraph checkout). Roadmap-worthy as **docs + onboarding**, not a new edge type.
2. **Single-repo usefulness** — today workgraph’s value proposition is cross-repo; a solo checkout of workgraph has little reason to call it. If day-to-day development of workgraph itself should dogfood the MCP, that implies either a self-group (workgraph + fixture siblings) always registered, or accepting that dogfooding only happens in Campaign. Product decision, not ranking.
3. **Not** a new ranking function or edge type from this audit — we have no real-usage ranking failures to fix.

## Verdict vs VISION.md

VISION success criteria require: install once; point at a workspace; connect an assistant to a **single** MCP server; ask cross-repository questions naturally; get fast, accurate, deterministic answers **without manually searching repositories or configuring multiple tools**.

In this session’s actual history:

- The assistant was configured with **CodeGraph**, not workgraph, for the repo where work happened.
- Cross-repo MCP tools were **never** used to answer a live engineering question.
- Fixture scripts still show the pipeline works when forced.

**The vision is not holding up in practice here.** Fixture green (004–008) proves the machinery; this audit proves the machinery was not on the critical path of real agent work. Closing that gap is adoption/registration (and possibly dogfooding setup), not another Campaign ranking tweak.
