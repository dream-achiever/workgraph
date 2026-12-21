# Cross-Repo Roadmap

Status: **Phases 0–12 shipped** (see phase sections below and
[`docs/BUILT.md`](../BUILT.md)).
Supersedes nothing — extends `ROADMAP.md` / `MILESTONES.md` (M1–M4a) with this
track. This is the how-and-when doc; the why-and-what-not is `VISION.md`, which
is frozen ([Decision 024](adr/legacy-024-frozen-vision-v1.md)) and takes
precedence over anything here if the two ever disagree.

## Why this exists

M1–M4a solved "keep CodeGraph and Graphify fresh per repo without me
remembering to run them." That problem is shrinking on its own: CodeGraph now
ships its own per-repo file-watch daemon, and Graphify ships `--watch` and a
git-hook installer. What neither tool does — and what no local-first tool in
this space does — is derive and maintain **relationships between repos**:
shared dependency versions, API contract coupling, and cross-repo change
coupling. That is the differentiated layer this roadmap builds.

## Product shape: single MCP entry point

The concrete product, stated precisely: a developer opens Cursor at a folder
containing many microservice repos. Cursor's workspace MCP config registers
**only workgraph** — not each repo's own CodeGraph/Graphify MCP server. (The
workgraph *git checkout* is an exception until self-host: as of the
2026-08-07 amendment, both `workgraph` and `codegraph` are registered there,
unenforced — [ADR-0028](adr/0028-investigation-009-adoption-registration.md).)
Cursor's
chat sends workgraph a small number of high-level tool calls; workgraph resolves
which repos are in scope, queries their per-repo indexes and the cross-repo
edge store, ranks and fuses the results, and returns one distilled context
bundle. Cursor's own model does the reasoning; workgraph does the retrieval.

**Orchestrator, not aggregator.** workgraph must not simply re-expose every
CodeGraph/Graphify tool per repo (`codegraph_orders_explore`,
`codegraph_payments_explore`, ...) — that just moves the "which of 50 repos do
I look in" problem onto Cursor's model and bloats its tool list, which is the
opposite of the point. workgraph exposes a small, workspace-scoped tool set and
does the fan-out internally, via CLI calls to CodeGraph/Graphify (not by being
an MCP client of their MCP servers — simpler, matches the CLI-facade
discipline from `investigation-003`).

**Tool surface (shipped):**
- `workgraph_context(query, active_file?)` → ranked, budget-capped context bundle across the workspace's repo group
- `workgraph_blast_radius(repo, symbol)` → what depends on this, across repos
- `workgraph_coupled_repos(repo)` → which repos are coupled to this one, and why
- `workgraph_affected_tests(repo, symbol)` → recommend in-repo tests for a symbol change (does not run them; Phase 9a)

**Scope resolution.** The "workspace" a query is scoped to is a `repo_group`
(Phase 1) — inferred automatically from the folder Cursor opened (sibling git
repos under that root), confirmed once, not re-derived per query.

**Performance.** An MCP call must return in ~1-2s. workgraph cannot fan out
live to N CLI processes on every query — the daemon must keep a fast local
read structure warm continuously in the background. This is the real reason
the M1-M4a daemon substrate matters: not just freshness, but having a
sub-second read path ready when the query lands.

**The hard part is ranking**, not plumbing: given a free-text query, decide
which of N repos' symbols/files are actually relevant. `VISION.md` (Design
Principle 4) rules two of the three options in the previous version of this
table out **permanently**, not just for now:

| Strategy | How | Status |
|---|---|---|
| Lexical + structural fusion | BM25/TF-IDF over identifiers, paths, docstrings, comments (deterministic IR, not ML) + graph proximity via `cross_repo_edges` + recency | **In scope.** The only ranking strategy workgraph will ever use. |
| Semantic/embedding search | Vector index over symbols/files | **Rejected.** Violates "no embeddings" (VISION.md §4). |
| LLM re-rank | Heuristic candidates, LLM scores/selects top-K | **Rejected.** Violates "no LLM dependency" and "deterministic by design" (VISION.md §4–5). |

The real design work this forces: get more recall out of lexical + structural
signals than naive substring matching gives you. BM25-style scoring over
symbol names, file paths, docstrings, and comments is still fully deterministic
— it's information retrieval, not machine learning — and meaningfully closes
the gap on queries like "why is checkout failing" that have no exact symbol
match. That, plus `cross_repo_edges` graph-distance, is the ranking function.
There is no embeddings/LLM upgrade path later — if lexical + structural fusion
turns out to be insufficient, the fix is a better deterministic ranking
function, not a different category of tool.

**Cross-repo edges do double duty.** Beyond answering "what's coupled to
this," `cross_repo_edges` is also the pruning index that keeps fan-out
selective — a query about `OrderStatus` should only re-query the 2-3 repos
edges say are coupled to it, not all N repos in the workspace every time.

**Provider-agnostic, in practice.** VISION.md §8 requires CodeGraph and
Graphify to be swappable providers, not hard-coded integrations. Sync /
lifecycle go through `PluginHost`. Query verbs (`query`, `explore`,
`impact`/`callers`) are on the host for the proven set
([ADR-0024](adr/0024-pluginhost-query-verbs.md), resolving ADR-0022’s
deferral). MCP orchestration uses `PluginManager.invoke` rather than
provider-identity branching above the plugin layer.

**Naming.** This doc still says "workgraph" throughout, matching VISION.md.
That is not a naming decision — see ADR-020 for the actual candidate list
and the collision problem it exists to solve.

## Explicit non-goals (vs. workgraph.ai)

workgraph is not, and should not become, a clone of workgraph.ai (Arctir).

| workgraph.ai | This project |
|---|---|
| Code + infra + Jira/Linear + Slack + Confluence + PagerDuty ontology | Code and git history only — no ticket/chat/incident connectors |
| Cloud SaaS, account, dashboard | Local daemon, zero cloud, nothing leaves the machine |
| Ontology built from API integrations pulling tool metadata | Graph built from static/AST extraction (CodeGraph, Graphify) and git history |
| Audience: whole team, chat-style Q&A | Audience: AI coding agents and the developer, via MCP |
| Impact analysis at the service/deploy level | Blast radius at the symbol/API level, with file:line evidence |
| Agents take action (create tickets, trigger deploys, update docs) | Read-only context layer. Never writes to external systems. Permanent non-goal. |

## Phases

### Phase 0 — De-risk and rename
- Spike A: test Graphify's global/merge feature on real fixture repos — real semantic edges or naive graph union? (**done** — Investigation 004: naive union)
- Spike B: manually enumerate real cross-repo dependencies — negative control + Campaign Project positive control (**done** — Investigation 004 §§B.1–B.10)
- ADR-020: record the pivot decision and the non-goals table above. (**done**)
- Candidate new names (avoid collision with `workgraph` OSS CLI and workgraph.ai). (**done** — `workgraph` selected; ADR-0020 Resolution)
- Exit criteria: spike findings written up, ADR merged, name decided. (**met**)

### Phase 1 — Repo groups (coupling scope)
- New tables: `repo_groups`, `repo_group_members`. (**done** — migration 5)
- CLI: `workgraph repos group create|add|list`. (**done**; also `suggest` / `accept --confirm`)
- Discovery suggests groups (shared parent dir / git remote namespace); never auto-creates. (**done**)
- Exit criteria: groups survive daemon restart; suggestions appear without being silently applied. (**met**)

### Phase 1.5 — Walking skeleton: end-to-end MCP orchestrator
Deliberately inserted before any correlation work. The single-entry-point
product is the actual value proposition — validate the full path early,
with primitive ranking, rather than only at Phase 5 after all data layers
are built.
- Stand up the workgraph MCP server exposing `workgraph_context(query)` only. (**done** — `workgraph mcp`; FastMCP/`mcp` SDK)
- On call: resolve the workspace's `repo_group`, fan out synchronously to
  each member repo's `codegraph query`/`explore` and `graphify query` **CLI
  directly** (not via `PluginHost` — query verbs deferred per
  [ADR-0022](adr/0022-pluginhost-query-verb-deferral.md); no `cross_repo_edges`
  yet — doesn't exist until Phase 2), merge with simple lexical scoring
  (dedupe, cap to a token budget, group by repo), return. No embeddings, no
  LLM call, anywhere in this path — see VISION.md. (**done**)
- **Freshness (design requirement):** every `workgraph_context` response must
  state what commit its context reflects (e.g. `as of <sha>` per repo, or an
  equivalent explicit stamp). Per [ADR-0017](adr/0017-fs-primary-change-detection.md),
  uncommitted worktree edits do not trigger sync — indexes lag dirty trees.
  Callers must be able to see that lag without guessing. (**done**)
- Register this MCP server in `.cursor/mcp.json` for a real multi-repo
  workspace and use it for a week before building anything else. (**Campaign Project registered**; session findings in [Investigation 005](investigations/investigation-005-phase15-walking-skeleton.md))
- Exit criteria: a real Cursor session gets a usable answer to a real
  cross-repo question, end-to-end, using nothing but Phase 1 + existing
  per-repo tools. Findings here (what ranking got wrong, what was missing)
  directly inform how much Phases 2-4 actually need to build. (**met** — see Investigation 005)

### Phase 2 — Shared-dependency + config-reference graph (**shipped**)
- New table: `cross_repo_edges` (shared by all edge types from here on; migration 6).
- New job kind `JOB_KIND_GRAPH_CORRELATE = "graph.correlate"`, `coalesce_key = group_id`.
- New `CorrelateHandler`, structured like `RepoSyncHandler`; triggers after successful `repo.sync` for group members.
- CLI: `workgraph graph deps [--group <name>] [--json] [--refresh]`.
- Structured-file parsing only: manifests (`package.json` / `pyproject.toml` / `pom.xml` / `go.mod`) for `shared_dependency`; `.properties`/`.yml`/`.yaml` for exact case-sensitive `config_reference` tokens (member repo names). No fuzzy matching / route normalization (Phase 3).
- Exit criteria: `workgraph graph deps --group campaign` matches a manual audit of Campaign fixtures (35 shared + 34 config refs including `supported.clients=binder`).

### Phase 3 — Contract-matched service edges (**shipped**)
- Provider routes: indentation-aware OpenAPI/Swagger `paths:` scan (ADR-0021 interface-def category).
- Call sites: CodeGraph CLI (`query` → `node -f` / `callers`) per [ADR-0023](adr/0023-contract-match-via-codegraph.md) — annotation values come from CodeGraph source dumps; no repo-wide Java scan (branch 1 of the Phase 3 brief).
- `edge_type='contract_match'`, `confidence=0.85` (ADR-0023), evidence both sides.
- Exit criteria vs **campaign-dps ↔ binder** route map: **met at 100% precision / 100% recall** on an **empty** expected set — neither repo ships OpenAPI/Swagger, and Feign paths in dps do not overlap binder controllers. Investigation 004’s dps→binder signal remains Phase 2 `config_reference` (`supported.clients=binder`). datasnack provider side still unverifiable (stub).

### Phase 4 — Cross-repo change coupling (**shipped**)
- Git-history correlation across repo boundaries (Decision 025): lookback **180d**, proximity **24h**, confidence = harmonic mean of coverage rates; evidence cites commit SHAs/timestamps.
- `edge_type='change_coupling'` on existing `cross_repo_edges` (no new migration).
- CLI: `workgraph graph coupling [--group] [--json] [--refresh] [--window Nd]`.
- Exit criteria: **met** — Campaign siblings emit non-empty coupling; workgraph↔campaign-dps stays empty; at least one Phase 2/3-missed pair (e.g. different ecosystems on the same release train) surfaces via commit co-occurrence alone.

### Phase 5 — Mature the orchestrator (**shipped**)
Split complete: **5a** (Decision 026 ranking + prune) + **5b** (this section).
- ~~Ranking / prune~~ — Decision 026; Investigation 006.
- ~~`workgraph_blast_radius` / `workgraph_coupled_repos`~~ — CLI
  `workgraph graph blast-radius <repo>:<symbol>`; MCP tools alongside
  `workgraph_context`; Investigation 007 on 5-member Campaign group.
- ~~ADR-0022 revisit~~ — [ADR-0024](adr/0024-pluginhost-query-verbs.md)
  folds proven CLI shapes into PluginHost verbs (`query` / `explore` /
  `impact` / `callers`).
- Freshness + `source=cli` / `source=edge_store` provenance retained.
- Exit criteria: **met** — agent in repo A answers what breaks elsewhere on
  the fixture (in-repo impact + edge-store hops); real 5-member prune
  demonstrated (e.g. datasnack seed 5→2).

### Phase 6 — Hardening and positioning (**shipped**)
- Docs under the `workgraph` name; README walkthrough (fresh machine →
  discover → group → correlate → query CLI + MCP).
- Non-goals table published in README, **verbatim** from
  [ADR-0020 §2](adr/0020-cross-repo-scope-and-non-goals.md) (ADR remains SoT).
- Hardening: process-boundary group restart test; PATH-missing plugin tests
  skip like other integration suites; Investigation 008 validates the README
  walkthrough on the Campaign fixture.
- Exit criteria: **met** — walkthrough works from the README alone
  ([Investigation 008](investigations/investigation-008-readme-walkthrough.md)).

### Phase 7 — Branch/commit honesty for live edge snapshots (**shipped**)
- **Goal.** Make the branch/commit basis of each `repo_group` query and the
  live `cross_repo_edges` snapshot explicit; prove in-place
  `git checkout <existing-branch>` (not only new commits).
- **Design:** [ADR-0025](adr/0025-branch-commit-dimension-honesty.md) —
  **explicit single-snapshot honesty** (not a versioned edge store).
- **Shipped:**
  - `cross_repo_edges computed at <ts> (member HEADs: …)` in
    `workgraph_context` freshness (`edges_snapshot_line`).
  - Freshness rejects Graphify `built_at_commit` values that are not commits
    in the probed repo (Investigation 009 `6544e11` anomaly).
  - In-place checkout → mid-window `STALE`; after settle, stamp matches new
    HEAD (`tests/test_branch_switch_e2e.py`).
- **Schema:** no migration (single live edge snapshot).
- **Exit criteria:** **met** — EM worktree scenario covered by tests;
  edges freshness line names the member HEAD combination.
- **Hardening (post-ship):** ADR-0029 — same-origin sibling worktrees are
  omitted from generic `parent_dir`/`remote_namespace` suggestions (surfaced
  as `same_origin_worktrees`); correlate skips the four edge types between
  same-origin members by default with an explicit suppression note
  ([Investigation 010](investigations/investigation-010-same-origin-worktree-group-pollution.md)).
  ADR-0030 — context-assembly honesty: budget omission banner + dedup
  `also_matched_in` + fairness-floor merge; freshness for full group
  membership (independent of fan-out prune); warn-loud STALE block on
  blast/affected-tests
  ([Investigation 011](investigations/investigation-011-context-assembly-correctness.md)).
  ADR-0031 — Graphify stamps that exist in a shared object store but are not
  ancestors of this worktree’s HEAD are treated as foreign (not “behind HEAD”)
  ([Investigation 012](investigations/investigation-012-multi-worktree-correctness.md)).

### Phase 8 — Environment pairing and datasource blast radius (**shipped — Surface A + Surface B**)
- **Goal.** Model cross-repo branch pairing (e.g. `campaign-dps@CDPS-DE` ↔
  `binder@Binder-DE`) as a first-class concept, and add typed shared-datasource
  nodes (Mongo collections, Kafka topics) so blast radius can cross a repo
  boundary via a shared resource, not only a direct `cross_repo_edges` row.
  Also closes the read-isolation gap Phase 7 only handled reactively: publish
  `cross_repo_edges` atomically per generation so a query can never observe a
  mix of two resync cycles.
- **Design:** [ADR-0032](adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md) —
  supersedes ADR-0025's reactive-staleness posture with generation-based
  atomic publication (still a single live snapshot, no retained history);
  amends ADR-0020's "service/deploy level" non-goals row to permit a
  symbol-level-evidence rollup across a shared datasource node.
- **Schema:** **shipped** — migrations 7–9: `environments`, `environment_members`,
  `datasources`, `datasource_references` tables; `generation` column on
  `repo_groups` and `cross_repo_edges` with atomic publish, verified with an
  actual cross-connection concurrency test, not just sequential coverage
  (`tests/test_phase8_schema.py`, `tests/test_generation_publish.py`).
- **Generation pinning (Surface A): fully closed** — `Database.read_transaction()`
  (mechanism (a)) pins every DB read in the call to one snapshot for
  `workgraph_blast_radius`, `workgraph_coupled_repos` (wrap in `mcp/server.py`),
  and `workgraph_context` (wrap inside `build_context`, which opens its own db).
  Context's longer multi-repo subprocess fan-out was verified empirically
  before propagating: a concurrent `correlate_group` COMMIT finishes in tens
  of ms under a multi-second held-open WAL read (writers do not wait on
  readers; checkpoint deferral is acceptable vs. `rescan_seconds=300`).
  Each tool proven with a real race test in `tests/test_generation_pinning.py`.
  `workgraph_coupled_repos` also gained an `edges_snapshot_line` it previously
  lacked. `workgraph_affected_tests` needs **no** pinning (reads no
  `cross_repo_edges` — resolved N/A in ADR-0032).
- **Exit criteria:** Surface A met (schema + atomicity + pinning for every
  MCP tool that reads `cross_repo_edges`, plus one surface resolved N/A).
  **Surface B also met (2026-07-24)**: `datasource_refs` scanner
  (`graph/config_refs.py::find_datasource_references`, `identity_key` per
  Investigation 013 ported verbatim with committed regression tests) wired
  into `correlate_group`/`CorrelateHandler`/the daemon composition root/CLI
  `graph deps`; `workgraph repos environment suggest` / `add --confirm`
  CLI (`discovery/environments.py`, mirrors `repos group suggest`/`accept`
  exactly); datasource-hop blast-radius traversal
  (`graph/blast_radius.py::datasource_hops_for_repo`, `ENV-PAIRED` /
  `SHARED RESOURCE - different environment pairing` labeling) wired into
  `workgraph_blast_radius`, `workgraph_coupled_repos`, and CLI
  `graph blast-radius` (text + `--json`) as of 2026-07-24 — all reusing the
  same `datasource_hops_for_repo` helper, no duplicated traversal logic;
  **`workgraph_context` also closed (2026-07-24)** per
  [Investigation 015](investigations/investigation-015-datasource-hop-ranking.md)'s
  reviewed recommendation: `prune_member_paths` widens via an explicit
  `datasource_neighbor_names` set (never a fake `CrossRepoEdge` row);
  `TYPE_WEIGHT["datasource_hop"]=1.00` with `ENV-PAIRED`/`SHARED RESOURCE`
  confidence `1.0`/`0.4` through a `RankableEdge` Protocol + adapter;
  structural snippets/boosts reuse the existing ranking path;
  `datasource_hop_freshness_note` states the non-generation-pinned freshness
  guarantee honestly. Phase 8 (Surface A + Surface B, all four MCP tools)
  is fully closed — no remaining flagged follow-up;
  [Investigation 014](investigations/investigation-014-environment-datasource-blast-radius-e2e.md)
  proves the EM scenario end-to-end on a real 4-worktree fixture, backed by
  a committed regression test.

### Phase 9 — Affected tests (**shipped**)
- **Goal.** Recommend in-repo tests affected by a symbol change; do not run
  tests (ADR-0020).
- **Design:** [ADR-0027](adr/0027-impact-intelligence-affected-tests-services.md).
- **Shipped:** MCP `workgraph_affected_tests(repo, symbol)` — CodeGraph
  `impact` walk + test classification (prefer `kind` when present; else
  path/name heuristic). Provenance `source=cli`.
- **Exit criteria:** **met** — `tests/test_affected_tests.py`.

### Phase 10 — Cross-language manifest and config coverage (slice 1: Cargo.toml, Terraform providers, Dockerfile; slice 2: docker-compose field-aware scanning; slice 3: compose `depends_on:` inline/flow + condition-mapping forms) (**shipped**)
- **Goal.** Extend the Phase 2 structured-file → coordinate → exact-match
  pattern to additional ecosystems without new architecture or reopening
  ADR-0020 non-goals (same reasoning as Vision 2.1 §6).
- **Shipped (slice 1):**
  - `shared_dependency`: root `Cargo.toml` `[dependencies]` /
    `[dev-dependencies]` / `[build-dependencies]` (non-recursive; no
    `[workspace.dependencies]` / nested crate manifests — consistent with
    existing root-only manifest parsers).
  - `shared_dependency`: Terraform `required_providers` across all `*.tf`
    under a repo (relative `manifest_path`; regex + brace-matching, no HCL
    library).
  - `config_reference`: bare `Dockerfile` / `Dockerfile.*` added to the
    existing config-file walk (exact member-name tokens unchanged).
- **Shipped (slice 2) — correction to slice 1's own framing:** slice 1's
  note above ("`docker-compose.yml`/`.yaml` already covered via `.yml`/
  `.yaml` suffixes") was true but incomplete in a way worth stating
  plainly, not glossing over: compose files were never a **coverage** gap —
  `_TOKEN_SPLIT` already tokenized `image: myregistry/campaign-dps:latest`
  and matched via the generic per-line scan. The actual gap was
  **precision**: that same generic scan matched a member-repo-name token
  appearing *anywhere* in a compose file — `environment:`, `volumes:`,
  `labels:`, any value — producing noisier hits than a file with this much
  real structure should require. Slice 2 (2026-07-30) fixes exactly that: compose files
  (`docker-compose.yml`/`.yaml`, `compose.yml`/`.yaml`, and
  `docker-compose.<env>.yml` override variants) are now excluded from the
  generic scan and matched by a field-aware `services: → <name>: →
  {image, depends_on, build.context}` scanner only (`config_refs.py`,
  indentation state machine mirroring `openapi_paths.py`'s technique).
  `depends_on:` was matched in **block-list form only** at the time
  (`- name`); inline/flow form and the condition-mapping form were
  explicitly deferred, not silently under-matched — closed in slice 3
  below. `build:` matches both the shorthand string form and the nested
  `context:` mapping form. `_iter_config_files` (shared with
  `find_datasource_references`) is unchanged — compose files stay fully
  visible to datasource scanning, only `find_config_references`'s handling
  of them changed.
- **Shipped (slice 3) — the two compose `depends_on:` forms slice 2 deferred:**
  per [Investigation 034](investigations/investigation-034-phase-10-deferred-scope.md)'s
  scoping (2026-08-01), extended `_compose_service_hits`
  (`src/workgraph/graph/config_refs.py`) to also match:
  - **Inline/flow form** — `depends_on: [a, b]` on one line. Matched
    without entering the existing multi-line `depends_on` mode (smaller
    diff — a single-line construct doesn't need mode/indent state), via a
    dedicated `_COMPOSE_DEPENDS_ON_INLINE_RE` pattern checked alongside the
    other per-line field checks.
  - **Condition-mapping form** (`depends_on:\n  svc:\n    condition:
    service_healthy`) — the state machine now tracks the indent of the
    first dependency-name key seen inside `depends_on:` mode
    (`depends_on_entry_indent`), so a sibling dependency name (`svc:`) can
    be told apart from a deeper-nested `condition:` key, which is
    deliberately not matched (it's config, not a repo reference).
  - Both produce the identical `key=f"services.{service_name}.depends_on"`
    `ConfigHit` shape the block-list form already produced — no downstream
    ranking/dedup/edge code needed any change.
  - **Verified against live signal first, per Investigation 034's own
    requirement**: zero `docker-compose`/`compose` files exist anywhere
    across the full live Campaign repo universe (checked by filename
    pattern and by a broader `depends_on` grep, which only turned up an
    unrelated custom "topology contracts" YAML schema) — proceeded on
    synthetic fixtures only, the same posture slice 2 itself used.
  - Malformed/unexpected indentation still under-extracts rather than
    raising — same posture as every other form in this function; not
    changed by this slice.
- **Shipped (slice 4) — CI workflow and Kubernetes manifest coupling, plus
  a same-day fix for a latent precision defect each design uncovered in
  already-shipped scanning:** per
  [Investigation 043](investigations/investigation-043-ci-workflow-config-coupling-design.md)
  and [Investigation 044](investigations/investigation-044-k8s-manifest-config-coupling-design.md)
  (both 2026-08-02), two new field-aware, indent-tracking scanners in
  `config_refs.py`, mirroring `_compose_service_hits`'s proven shape:
  - `_workflow_uses_hits` — `.github/workflows/*.yml`/`.yaml` (routed by
    path, mirroring compose's filename routing): job-level `uses:`
    (reusable workflow), step-level `uses:` (composite/marketplace
    action), and a checkout step's `with: repository:` override (trusted
    only when that same step's `uses:` starts with `actions/checkout`).
    Also fixes [RISKS.md](RISKS.md) **R37** (filed and mitigated the same
    day): the pre-existing generic per-line scanner already walked
    `.github/workflows/` and produced false-positive `config_reference`
    hits on ordinary `name:`/`run:`/comment lines that merely mention a
    sibling repo by name.
  - `_k8s_manifest_hits` — Kubernetes manifests, routed by content (a
    `containers:`/`initContainers:` key pre-check, not filename or a
    fixed directory, since K8s manifests have no fixed location
    convention): matches only `image:` fields on `containers:`/
    `initContainers:` list items, reusing `_compose_hit`'s existing
    token-match helper unchanged; `env`/`envFrom`/`command:`/`args:`/
    `configMapRef`/`secretRef` deliberately not matched. Also fixes
    [RISKS.md](RISKS.md) **R38** (filed and mitigated the same day) — the
    identical self-name-token-pollution class as R37.
  - Both extend `config_reference` (new descriptive `key` values), zero
    schema change, `confidence=1.0` matching every other source.
- **Deferred (explicitly out of scope):** Terraform `module "..." {
  source = ... }` blocks — **deferred indefinitely** per
  [Investigation 029](investigations/investigation-029-terraform-module-block-feasibility.md)
  (0 `*.tf` files of any kind across all 15 live registered repos — a
  stronger negative than the gRPC finding below, since not even the
  already-shipped `required_providers` parser has a live fixture here;
  revisit only if a member repo adopts Terraform, then resume at
  local-vs-registry-vs-git source classification); protobuf/gRPC
  `contract_match` — **deferred indefinitely** per
  [Investigation 026](investigations/investigation-026-protobuf-grpc-contract-match-feasibility.md)
  (0 `*.proto` and 0 gRPC manifest coords across all live Campaign checkouts;
  revisit only if a member adopts gRPC); `.env` variable interpolation
  inside compose values (literal text matched as written, no `${VAR}`
  resolution) — still out of scope, deliberately not folded into slice 3.
  [Investigation 034](investigations/investigation-034-phase-10-deferred-scope.md)
  (2026-08-01) scoped all three of the above (the compose `depends_on:`
  forms it scoped shipped as slice 3 the same day; Terraform/gRPC remain
  deferred exactly as it left them) into file/line-anchored specs with size
  estimates and an ADR-need call for each, so "deferred" is findable rather
  than just a one-line bullet.
- **Exit criteria:** **met** — `tests/test_graph_correlate.py` (Cargo /
  Terraform / Dockerfile unit + corrupt-manifest + end-to-end
  `correlate_group` coverage for slice 1; compose field-aware unit tests +
  filename-recognition table + negative control proving the precision fix +
  end-to-end `correlate_group` `depends_on:` edge for slice 2; inline/flow-form
  unit test, condition-mapping unit test with an explicit negative assertion
  against the nested `condition:` key/value, a mixed-forms-in-one-file
  negative control proving no state leaks between services, and an
  end-to-end `correlate_group` edge test for the inline form, for slice 3).

### Phase 10.5 — CODEOWNERS ownership annotation (**shipped**)
- **Goal.** Surface repo ownership (from an existing `CODEOWNERS` file) on
  `workgraph_blast_radius`/`workgraph_coupled_repos`, so an agent sees who
  owns a coupled repo without a separate lookup.
- **Design:** [Investigation 037](investigations/investigation-037-codeowners-ownership-annotation-design.md)
  — repo-level attach (not per-edge; only `contract_match` has file-path
  granularity on both sides), last-bare-`*`-wins glob resolution, no
  section-header/approval-count syntax (v1 scope).
- **Shipped (2026-08-01):** `graph/codeowners.py::resolve_repo_owner` —
  checks root/`.github`/`docs` `CODEOWNERS` in GitHub's own precedence
  order (first found wins, never merged). Wired into `graph/blast_radius.py`
  via `owners_for_repos`/`_ownership_section_lines`: a new, always-rendered
  `## Ownership (source=local_file)` section (never omitted, unlike
  `datasource_hops`) on both `workgraph_blast_radius` and
  `workgraph_coupled_repos`; `(no CODEOWNERS found)` per repo when absent.
  ADR-0024 point 5 amended in place for the third `source=local_file`
  provenance value; no new ADR. CLI `--json` untouched (text tools only,
  per the investigation).
- **Exit criteria:** **met** — `tests/test_codeowners.py` (9 tests:
  precedence, last-`*`-wins, no-file, comments/blank-line parsing,
  multi-owner join) plus `test_mcp_blast_radius.py` coverage of mixed
  CODEOWNERS presence in both MCP tools' text output.

### Phase 11 — Engineering memory (local ADR/decision Markdown in `workgraph_context`) (**shipped**)
- **Goal.** Surface local engineering-memory Markdown (ADRs, decisions,
  architecture notes already on disk inside discovered repos) in
  `workgraph_context` alongside code CLI snippets and edge-store facts —
  same lexical merge, no new ranking category, no external wiki/ticket
  connectors (ADR-0020 non-goals unchanged).
- **Design summary**
  ([Investigation 030](investigations/investigation-030-phase-11-engineering-memory-design.md)):
  - Integration point: `_snippets_from_local_docs(path, query=...)` in
    `build_context`’s per-`query_paths` loop (`mcp/context.py`), feeding the
    same `snippets` list as codegraph/graphify.
  - Defaults: `docs/architecture/adr/**/*.md`, `docs/decisions/**/*.md`,
    `docs/architecture/**/*.md` (Markdown only; path-deduped). Whole-file
    snippets with the existing 8,000-char truncate precedent.
  - Provenance: `provider="docs"` labeled `source=local_file` (third label —
    not `cli`, not `edge_store`); amend ADR-0030 on implement, **no new ADR**.
  - Walk bounding: reuse `config_refs._SKIP_DIR_NAMES` + repo-root
    `resolve`/`relative_to` (same as existing config scanners).
- **Live-signal finding (Investigation 030):** Vision’s ADR/decision globs
  hit **only** this repo (31 ADR + 56 decisions files) across all 15 live
  registered repos; Campaign has no ADR/decision trees. Four Campaign repos
  do have a top-level `docs/architecture/system-architecture.md` — covered by
  the broader architecture glob. **Build anyway:** self-development sessions
  on `workgraph` are a real user (unlike Investigations 026/029, where zero
  fixtures meant zero cross-repo edge value).
- **Shipped:**
  - `_snippets_from_local_docs` added to `mcp/context.py`, wired into
    `build_context`’s per-`query_paths` loop alongside
    `_snippets_from_codegraph` / `_snippets_from_graphify`; default globs and
    8,000-char whole-file truncate exactly as designed.
  - `mcp/merge.py::_format_snippet_header` gained a third branch —
    `provider == "docs"` → `source=local_file`; `format_merged`'s provenance
    banner comment updated to name all three labels.
  - ADR-0030 Surface C amended in place (no new ADR) to record
    `source=local_file` as shipped.
  - Tests: `tests/test_context_local_docs.py` (glob scan + dedup, skip-dir
    bounding, truncation vs whole-file, non-Markdown exclusion, provenance
    header, end-to-end `build_context` docs snippet).
  - Residual/deferred (unchanged from the design): heading-level chunking
    remains out of scope for v1 (whole-file only); no config option to
    customize the glob patterns; still zero Confluence/Notion/wiki surface.
- **Exit criteria:** **met** — docs snippets appear in `workgraph_context`
  with `source=local_file`; ADR-0030 amended for ternary provenance; focused
  tests for scan bounding, truncation, header label, and merge participation;
  still zero Confluence/Notion/wiki surface.

### Phase 12 — Grep-elimination (`workgraph_search` + structural grep lockout) (**shipped**)
- **Goal.** Give agents an exhaustive, deterministic, cross-repo pattern search
  over the resolved `repo_group` so WorkGraph can replace ad hoc `Grep`/ripgrep
  for “find every occurrence” questions — not another scored/budgeted context
  blend. (Vision 2.1’s “Phase 12 — local-only analytics” is a **different**
  item; it remains backlog under a later roadmap phase — do not conflate.)
- **Design:** [Investigation 031](investigations/investigation-031-phase-12-search-design.md).
- **Shipped** ([Investigation 032](investigations/investigation-032-phase-12-grep-elimination-implementation.md)):
  - MCP `workgraph_search(pattern, regex, active_file, file_glob, repos,
    max_matches_per_repo, context_lines)` — in-process walk
    (`mcp/search.py`); **not** PluginManager / **not** `merge_snippets`;
    banner `source=local_scan`; `# omitted: N matches` on cap; binary skip,
    1 MiB max-file skip, `git check-ignore` (no new third-party dep);
    `ThreadPoolExecutor` + per-repo soft timeout + overall 60s wall.
  - ADR-0030 amended (Surface C — non-Snippet `source=local_scan`; Phase 11
    `source=local_file` noted as design-only / not yet in code).
  - Structural lockout: `preToolUse` matcher `Grep` →
    `deny-native-grep-tool.sh`; `beforeShellExecution` →
    `deny-raw-search-shell.sh` (grep/rg/ag/ack word-boundary); rule
    `.cursor/rules/no-grep-fallback.mdc`. Codegraph/graphify deny hooks
    untouched.
  - Adoption gap **fixed-this-session, then corrected 2026-07-31**: the
    initial fix cleared global `~/.cursor/mcp.json` `mcpServers` to `{}`
    (backup beside the file), which over-scoped ADR-0028's amendment —
    that amendment authorized removing only the *project-level* `codegraph`
    entry, not the global one, and the global clear broke `codegraph` for
    every other project on the machine. Restored `codegraph` into the global
    config on 2026-07-31 (see Investigation 032's "Correction (2026-07-31)"
    section); project `.cursor/mcp.json` still registers `workgraph` only,
    unaffected throughout. Daemon still not running / Application Support
    still `repo_groups=0` (Investigation 027 recovery separate). Local
    `.workgraph-data` gained a `workgraph-self` group for dogfood search.
- **Exit criteria:** **met** for tool + hooks + tests
  (`tests/test_mcp_search.py`, 10 passed). Residual: Cursor MCP client may
  need a reload before this session’s agent catalog drops the old global
  server and shows `workgraph_search`; Vision analytics / `workgraph stats`
  grep-denied counters remain backlog.
- **`workgraph_files` close-out (shipped):** the file-listing complement to
  `workgraph_search`'s content scan — bounded, deterministic glob-only
  listing, no file content read for matching.
  - MCP `workgraph_files(file_glob, active_file, repos,
    max_matches_per_repo)` (`mcp/files.py`); reuses `search.py`'s
    `iter_searchable_files` walker unchanged (same `_SKIP_DIR_NAMES`
    bounding, binary-probe/size-gate, `git check-ignore`) — no
    reimplementation.
  - Shared timeout-sliced `ThreadPoolExecutor` fan-out factored out of
    `workgraph_search`'s original `_fan_out` into `mcp/_fanout.py`'s
    `fan_out_repos`, so both tools use one engine instead of forking the
    executor bookkeeping; `workgraph_search` itself refactored onto it
    with no behavior change.
  - Same response shape as `workgraph_search`: banner `source=local_scan`,
    `# omitted: N matches` per repo on cap, `timed_out` per repo on the
    overall wall-clock deadline.
  - ADR-0030 amended in place (Surface C) to name `workgraph_files` as a
    second `source=local_scan` surface — no new provenance label, no new
    ADR.
  - Tests: `tests/test_mcp_files.py` — glob match across group, no-match
    case, empty-glob validation error, omitted-cap, binary/size skip,
    `git check-ignore` exclusion, per-repo timeout, zero-content-read proof
    (spy on `search.py`'s `_looks_binary` probe confirming non-glob-matching
    files are never opened), and MCP tool-catalog registration.
  - **Exit criteria:** **met** — closes this phase's last open item.
- **Out of scope (unchanged):** Vision local-analytics Phase 12.
  `workgraph_refs` shipped 2026-08-22 per ADR-0035 Option (a) —
  `src/workgraph/mcp/refs.py`, reusing `find_config_references` for an
  arbitrary caller-given token; see the ADR for hard scope limits.

### Phase 12.5 — Local-only tool-call logging (**Phase A shipped; Phase B not shipped**)
- **Goal.** The instrumentation layer behind Vision 2.1's original
  "Phase 12 — local-only analytics" sketch (distinct from Phase 12 above,
  which shipped grep-elimination instead — see that phase's own goal
  note): record each MCP tool call locally so a future `workgraph stats`
  report has real data to draw on, without any network transmission or
  cross-repo/cross-machine aggregation.
- **Design:** [ADR-0033](adr/0033-local-only-tool-call-logging.md),
  recording [Investigation 041](investigations/investigation-041-workgraph-stats-local-analytics-design.md)'s
  design.
- **Shipped — Phase A only (2026-08-01):** migration 10, append-only
  `tool_call_log` table (`tool`, `called_at`, `group_name`, `duration_ms`,
  `ok`, `response_bytes`, `cross_repo_hit`; query/response content
  excluded by default). All five `@mcp.tool()` handlers instrumented via a
  shared `_log_call` closure in `mcp/server.py` — a log-write failure
  never breaks the caller's response. New `StatsConfig`
  (`[stats] enabled`/`retention_days`, default on/90 days);
  `stats.py::ToolCallLogStore` (`record`/`purge`/`prune_older_than`); CLI
  `workgraph stats --purge`.
- **Phase B — NOT shipped.** The `workgraph stats` reporting command
  itself is deliberately deferred, not designed yet. Per
  [Investigation 047](investigations/investigation-047-tool-call-log-data-sufficiency-check.md)
  (2026-08-07), real accumulated data is not yet sufficient to design the
  report shape against — only 1 real `tool_call_log` row exists across
  every live `data_dir` on the machine, with zero `cross_repo_hit`
  true/false occurrences to validate that stat's usefulness. **Explicit
  recheck condition (not "later"): 2026-09-06, or 50+ real rows across
  ≥3 tools with both `cross_repo_hit` values represented, whichever comes
  first.** Do not begin Phase B design before that condition is met.
- **Exit criteria:** Phase A **met** — `tests/test_stats.py`,
  `tests/test_mcp_stats_logging.py`. Phase B **not started**, gated on
  the recheck condition above.

## Schema sketches

```sql
-- Phase 1
CREATE TABLE repo_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE repo_group_members (
    group_id TEXT NOT NULL REFERENCES repo_groups(id) ON DELETE CASCADE,
    repo_key TEXT NOT NULL,
    added_at TEXT NOT NULL,
    PRIMARY KEY (group_id, repo_key)
);

CREATE INDEX idx_repo_group_members_repo ON repo_group_members (repo_key);

-- Phase 2+ (shared by all edge types)
CREATE TABLE cross_repo_edges (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL REFERENCES repo_groups(id) ON DELETE CASCADE,
    edge_type TEXT NOT NULL,              -- 'shared_dependency' | 'contract_match' | 'change_coupling'
    src_repo_key TEXT NOT NULL,
    src_ref TEXT NOT NULL,
    dst_repo_key TEXT NOT NULL,
    dst_ref TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    evidence TEXT NOT NULL DEFAULT '{}',
    computed_at TEXT NOT NULL,
    UNIQUE (group_id, edge_type, src_repo_key, src_ref, dst_repo_key, dst_ref)
);

CREATE INDEX idx_cross_repo_edges_src ON cross_repo_edges (src_repo_key, edge_type);
CREATE INDEX idx_cross_repo_edges_dst ON cross_repo_edges (dst_repo_key, edge_type);
```
