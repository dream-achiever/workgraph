# WorkGraph Vision 2.0 — The Local, Deterministic Intelligence Layer for AI Coding Agents

**How to actually beat JetBrains Context, grounded in what WorkGraph has already shipped**

Prepared: July 24, 2026
Status: Proposed strategy synthesis — not a frozen vision, not an ADR. Where it touches
scope `VISION.md` v1.0 already freezes, it is written as a *recommendation requiring an
ADR*, not a fait accompli. Where it extends what `CROSS_REPO_ROADMAP.md` already has
queued, it is written as a *sequencing proposal*.

---

## 0. What this document is and isn't

You asked two AI tools — ChatGPT and Google AI Studio — to help you think through how
WorkGraph could compete with JetBrains Context, and both gave you a long list of
aspirational "pillars" (Workspace Intelligence, Environment Intelligence, Runtime
Intelligence, Engineering Memory, Developer Intent, and so on). Both conversations were
useful for generating surface area, but neither one had access to your actual codebase.
Read against `docs/BUILT.md`, `VISION.md`, `CROSS_REPO_ROADMAP.md`, and the ADR history,
about a third of that list is already shipped (in some cases shipped *before* JetBrains
Context even launched), a third is a natural next phase that fits inside the frozen
non-goals, and a third would require reopening decisions your own ADR process already
closed for good reasons.

This document does four things:

1. States, honestly, where WorkGraph actually stands today (§2) — not the aspirational
   version, the shipped version, as of package `0.8.0`.
2. Describes the real competitive landscape (§3), fact-checked against JetBrains's and
   Sourcegraph's own July 2026 announcements, not against a training-data snapshot.
3. Walks through every pillar the ChatGPT and AI Studio conversations proposed and gives
   each one a verdict — shipped, next, needs-an-ADR, or reject-and-here's-why (§5) —
   instead of re-pitching the whole list as if it were all equally viable.
4. Lays out a phased, buildable roadmap (§6) that starts from the one piece of unfinished
   work already on your own roadmap (Phase 8 Surface B) and only then reaches for new
   scope.

If anything below conflicts with `VISION.md`'s frozen principles (no LLM, no embeddings,
fully offline, deterministic, read-only), that conflict is called out explicitly rather
than quietly assumed away — your own process requires a new ADR to touch that document,
and this synthesis doesn't get to skip that step just because it originated in a chat
with a different AI.

---

## 1. Executive summary

WorkGraph's honest identity, stated in one sentence: **WorkGraph is the only local-first,
fully deterministic, evidence-backed cross-repository context layer for AI coding
agents that is correct about which branch of which repository it's actually looking at.**

That last clause is not a throwaway. It is the one claim neither JetBrains Context nor
Sourcegraph 7.0 makes anywhere in their public materials as of this writing, and it is
exactly the problem the EM brief, the architecture brief, and ADR-0032 already spent real
engineering effort solving. You do not need twelve new "intelligence pillars" to compete —
you need to finish the one you already started (Phase 8 Surface B), and then message the
three or four differentiators that are structurally true and defensible, instead of trying
to out-feature two well-funded incumbents on their own ground (semantic search across an
entire org's remote repositories, enterprise governance dashboards, agentic org-wide batch
changes).

The five things worth actually building, in priority order, are in §6. Everything else in
the ChatGPT/AI Studio "vision pillar" lists is either already done, explicitly out of
scope by your own ADRs, or a distraction from the wedge you're already ahead on.

---

## 2. Where WorkGraph actually stands today (July 24, 2026, v0.8.0)

This is the part the two chat transcripts couldn't see. It matters, because "share the
vision" without this grounding produces a document that re-proposes things you've already
built (or already explicitly rejected).

### 2.1 Shipped and working

| Layer | What ships today |
|---|---|
| **Substrate (M1–M4a)** | Discovery of git repos in a workspace; FS-primary `.git` watch (`HEAD`/`refs/**`); SQLite job queue + scheduler + worker pool; CodeGraph and Graphify wired as out-of-process plugins over stdio JSON-RPC; macOS LaunchAgent daemon with single-instance locking. |
| **Repo groups (Phase 1)** | `repo_groups` / `repo_group_members`; suggestion heuristics (shared parent dir, git remote namespace, same-origin-worktree detection) that never auto-apply. |
| **Single MCP entry point (Phase 1.5)** | `workgraph mcp` exposes exactly four tools — `workgraph_context`, `workgraph_blast_radius`, `workgraph_coupled_repos`, `workgraph_affected_tests` — not one MCP tool per underlying repo. This is the architectural choice that keeps an agent's tool list small regardless of workspace size. |
| **Cross-repo edges (Phases 2–4)** | `cross_repo_edges`, populated by `shared_dependency` (manifest parsing: `package.json`, `pyproject.toml`, `pom.xml`, `go.mod`), `config_reference` (exact-token config scanning), `contract_match` (OpenAPI/Swagger `paths:` + CodeGraph call-site correlation, confidence 0.85), and `change_coupling` (180-day git-history co-occurrence, harmonic-mean confidence). |
| **Ranking (Phase 5a)** | Deterministic lexical + structural fusion (BM25-style IR, not ML) with 1-hop graph-distance pruning via `cross_repo_edges`. No embeddings, no LLM, anywhere in this path — permanently, per `VISION.md` Principle 4. |
| **Blast radius & provenance (Phase 5b)** | `workgraph_blast_radius` / `workgraph_coupled_repos`, tagged `source=cli` (in-repo, from CodeGraph) vs. `source=edge_store` (cross-repo hop), so an agent can tell which claims are first-party evidence and which are inferred. |
| **Branch/commit honesty (Phase 7)** | Every `workgraph_context` response states `cross_repo_edges computed at <ts> (member HEADs: …)`. Foreign `built_at_commit` stamps are rejected. Same-origin sibling worktrees (two branches of *the same* repo open at once) are excluded from generic grouping heuristics and hard-skipped in correlation by default, so indexing `campaign-dps-DE` and `campaign-dps-MTV` together doesn't manufacture noise edges between them. |
| **Atomic, race-free snapshots (Phase 8, Surface A — closed)** | `cross_repo_edges` and `repo_groups` carry a `generation` counter; publication is one atomic transaction, not delete-then-insert; every MCP tool that reads `cross_repo_edges` pins to one generation for the life of the call via `Database.read_transaction()`, proven with real cross-connection concurrency tests (a paused writer thread, not just sequential assertions). A query can no longer observe a torn mix of two resync cycles. |
| **Environments & datasources — schema (Phase 8, Surface B — schema only)** | `environments` / `environment_members` (declares that, e.g., `binder`'s `Binder-MTV` branch is expected to pair with `campaign-dps`'s `CDPS-MTV` branch) and `datasources` / `datasource_references` (typed shared-infrastructure nodes — Mongo collections, Kafka topics — with a collision-resistant `identity_key`, resolved down to host-list normalization and bracketed-IPv6 edge cases via Investigation 013) are **migrated and tested**, but have **no scanner, no CLI, and no blast-radius traversal yet**. |
| **Affected tests (Phase 9)** | `workgraph_affected_tests` recommends (never runs) in-repo tests via CodeGraph impact analysis. |
| **Adoption fix (ADR-0028)** | Real-usage audit (Investigation 009) found **zero** `workgraph_*` MCP calls across real sessions — agents defaulted to whatever was registered, which was per-repo CodeGraph. Fix: multi-repo product workspaces register **only** `workgraph mcp`, nothing else. This is the exact "MCP registration precedence" adoption risk the ChatGPT conversation's Part 7 flagged as a threat to WorkGraph's rollout — it is not a future risk here, it's a shipped, tested fix. |

Fifty-one test files back this. The non-goals table (vs. **workgraph.ai**, a
differently-named, differently-scoped cloud ontology competitor — not JetBrains
Context — see ADR-0020) is published verbatim in the README, not just in an ADR nobody
reads.

### 2.2 The one open thread that matters most

**Phase 8 Surface B is unfinished, and it is precisely the scenario the EM brief, the
architecture brief, and the worktree design brief all independently converged on:**
"a Mongo schema change in `Binder-MTV` should be traceable to `Campaign-DPS-MTV`,
without ever pairing `CDPS-MTV` against `Binder-DE` by accident." The schema for this
(`environments`, `datasources`, `datasource_references`) is done and tested. What's
missing:

- A `datasource_refs` scanner that extends the existing config-file walk
  (`config_refs.py`) to pull out Mongo/Kafka identity literals
  (`spring.data.mongodb.database`, `*.collection-name=`, `kafka.topics.*=`) using the
  `identity_key` definition Investigation 013 already resolved.
- CLI verbs: `workgraph repos environment suggest` / `add` (mirroring the existing
  `repos group suggest`/`accept --confirm` pattern — never auto-apply).
- The blast-radius traversal extension: symbol → datasource node → every other repo's
  `datasource_references` on that node → their symbol/file:line, annotated
  `ENV-PAIRED` (high confidence) vs. `SHARED RESOURCE — cross-environment` (still
  surfaced, never suppressed, just labeled differently).
- One more fixture investigation (in the style of Investigation 010/012) that actually
  exercises this end-to-end on a `campaign-dps` + `binder`, two-branches-each workspace.

This is not a new idea to pitch. It's the one thing already designed, already
schema-complete, and already worth finishing before reaching for anything from §5's
"next" list. Concretely scoped, it's §6 Phase 8B below.

---

## 3. The competitive landscape, fact-checked

The ChatGPT and AI Studio transcripts researched this reasonably well but are working
from a snapshot that's already a few weeks stale — JetBrains Context and Sourcegraph 7.0
both moved in July 2026. Here's the current, verified picture.

### 3.1 JetBrains Context (launched publicly ~July 21–22, 2026)

Straight from JetBrains's own announcement, not inference:

- It is a **repository intelligence layer** that "incrementally builds a semantic index
  of your repositories and provides semantic retrieval" — i.e., it is
  **embeddings-based**, not deterministic lexical/structural IR.
- It integrates with **Claude Code, Codex CLI, and Junie CLI**, and is usable from
  JetBrains IDEs, Air, VS Code, and other editors.
- Its standout capability is **multi-repo search across repositories that aren't even
  checked out locally** — an agent can query your org's broader codebase, not just what's
  on disk.
- It ships as part of the **JetBrains AI for Teams and Organizations** rollout: free
  *with* a JetBrains AI subscription, gated behind `jbcontext login` and account
  authentication, with built-in cost/time analytics (`jbcontext analyze`) and a
  companion product, **JetBrains Central**, for org-wide AI governance, model/agent
  policy, and cost attribution.
- Published benchmarks (205 SWE-bench tasks, 175 production-monorepo tasks, 1,953
  code-localization tasks): up to **68% fewer agent turns, 59% lower latency, 48% lower
  execution cost**.
- Nothing in JetBrains's public materials mentions branch pairing, environment
  awareness, worktree isolation, or shared-datastore coupling. Their framing is entirely
  "index repositories, retrieve semantically" — a per-repository or org-wide corpus
  problem, not a per-branch-combination correctness problem.

### 3.2 Sourcegraph 7.0 (repositioned Feb 25, 2026; Agentic Batch Changes shipped
public beta June 30, 2026)

- Explicitly repositioned as "the intelligence layer for AI coding agents and
  developers," combining **Code Search** (deterministic, exact, exhaustive — the one
  place its philosophy overlaps with WorkGraph's), **Deep Search** (natural-language,
  LLM-grounded answers with citations — the place it diverges), a **Sourcegraph MCP
  server** (SCIP-powered context), and **Agentic Batch Changes** (an agent that
  *executes* large-scale changes across thousands of repositories).
- That last capability is the clearest philosophical fork: Sourcegraph's newest flagship
  feature is agents **taking action** across an org's codebase. WorkGraph's read-only,
  never-writes-to-external-systems stance (ADR-0020, reaffirmed unchanged by ADR-0032) is
  a permanent, deliberate non-goal in exactly the direction Sourcegraph is now investing
  in most heavily.
- Deployment is cloud or self-hosted enterprise infrastructure — indexing at Sourcegraph's
  scale is not a laptop-daemon proposition.

### 3.3 The rest of the field, briefly

| Tool | What it actually is | Why it isn't the comparison that matters |
|---|---|---|
| GitHub Copilot Enterprise | AI assistant with enterprise repo search/Q&A bolted on | Assistant-first, not a dedicated context layer; tied to GitHub-hosted repos |
| Continue | Open-source, local indexing + agent framework | Genuinely closer in spirit (local, no lock-in) but explicitly individual-developer-scoped, not an org-wide cross-repo coupling model |
| workgraph.ai (Arctir) | Cloud ontology spanning code + Jira/Linear + Slack + PagerDuty, agents that take action | Already the subject of your own ADR-0020 non-goals table — a different competitor from JetBrains Context, don't conflate the two in messaging |
| OpenGrok / Zoekt / Livegrep / Hound / Comby | Code search engines, some very fast | No AI-agent context assembly, no cross-repo semantics, no branch modeling — infrastructure, not a competitor |

### 3.4 The comparison that actually matters

| Axis | JetBrains Context | Sourcegraph 7.0 | **WorkGraph** |
|---|---|---|---|
| Retrieval basis | Semantic index (embeddings) | Hybrid: deterministic search + LLM-grounded Deep Search | **Deterministic only — lexical + structural graph distance, permanently (VISION.md §4)** |
| Deployment | Local CLI + JetBrains-hosted backend/account | Cloud or self-hosted enterprise | **Fully local daemon, zero cloud, zero account, after install (VISION.md §1–2)** |
| Cost/licensing | Free *with* a paid JetBrains AI subscription | Enterprise licensing | **Apache-2.0, no subscription, no seat cost** |
| Branch / environment correctness | Not mentioned in public materials | Not mentioned in public materials | **Explicit `environments` model in progress (Phase 8B) — the exact EM-brief scenario** |
| Shared-infrastructure coupling (DB/queue) | Not mentioned | Not mentioned | **Schema shipped (`datasources`), traversal in progress (Phase 8B)** |
| Multi-repo scope | Includes repos **not checked out locally** — a real, structural advantage | Full org index, cloud-scale | **Only what's discoverable on disk — a real, honest tradeoff, not hidden (see §7)** |
| Agent actions | Read/retrieve only | **Executes changes at scale (Agentic Batch Changes)** | **Permanently read-only (ADR-0020) — a trust/safety position, not a missing feature** |
| Explainability | Semantic match — inherently less traceable | Search side traceable; Deep Search cites but is LLM-mediated | **Every edge carries `evidence`, `confidence`, `computed_at`, `generation` — nothing is a black box (VISION.md §7)** |
| Analytics | `jbcontext analyze` built in | Enterprise dashboards | **None yet — a legitimate gap, see §6 Phase 12** |

The honest read: JetBrains Context and Sourcegraph are both better resourced and cover
more surface area on breadth (org-wide search, governance, action-taking). WorkGraph's
defensible ground is depth on **correctness inside a single developer's or small team's
actual working set** — which branch of which repo is really live, what it's really
coupled to, and proof for every claim — delivered with zero infrastructure and zero
recurring cost. That is a real wedge, not a consolation prize: it is the thing a
enterprise-scale semantic index structurally cannot guarantee, because "index everything,
retrieve semantically" and "know exactly which branch pairing is live right now" are
different problems.

---

## 4. The wedge, stated as a positioning claim

> **WorkGraph doesn't try to know everything about your org's code. It tries to never be
> wrong about the part of it you're actually standing in.**

Three structurally true claims support this, each traceable to a specific shipped or
in-progress mechanism, not marketing:

1. **"We never mix two branches' evidence."** Same-origin worktree suppression
   (ADR-0029) + branch-aware freshness ancestry (ADR-0031) + atomic generation-pinned
   snapshots (ADR-0032 Surface A). A query against `binder-mtv` cannot silently absorb
   evidence computed against `binder-de`, even mid-resync.
2. **"We tell you when we don't know, instead of guessing."** Explicit `STALE` marking,
   `also_matched_in` dedup notes, budget-omission banners (ADR-0030), and — once Phase 8B
   ships — `SHARED RESOURCE — different environment pairing` annotations instead of
   silent suppression or silent merging.
3. **"Every edge has a receipt."** `evidence`, `confidence`, `computed_at`,
   `source=cli|edge_store` provenance on every claim. No claim originates from a model
   guessing at relevance.

This is also, not coincidentally, a values-aligned pitch to the exact class of
organization most likely to distrust a semantic-only or action-taking competitor: teams
with strict compliance, security, or correctness requirements around multi-environment
deployments — which is precisely the shape of problem the EM brief was written about in
the first place.

---

## 5. Filtering the ChatGPT / AI Studio pillars against reality

Both transcripts produced long pillar lists. Rather than re-pitch them uncritically, here
is a verdict on each — mapped to what's shipped, what's a reasonable next phase, and what
would need a new ADR (or should simply be declined) because it conflicts with a decision
your own process already made deliberately.

| Proposed pillar (ChatGPT / AI Studio) | Verdict | Why |
|---|---|---|
| **Branch Intelligence** / **Worktree & Branch Isolation** | ✅ **Shipped** | Same-origin suppression (ADR-0029), ancestry-honest freshness (ADR-0031), per-worktree repo registration (`WORKTREE.md` §4) |
| **Environment Intelligence** | 🟡 **Schema shipped, surface in progress** | `environments`/`environment_members` migrated (ADR-0032); CLI + drift warnings are Phase 8B |
| **Deterministic Intelligence** | ✅ **Already the whole point** | `VISION.md` Principle 4–5; this isn't a pillar to add, it's the foundation everything else sits on |
| **Cross-Repository Intelligence** (API contracts, shared deps, config inheritance) | ✅ **Shipped for the covered types** | `shared_dependency`, `config_reference`, `contract_match` (Phases 2–3); protobuf/gRPC/GraphQL specifically **not yet covered** — real gap, see §6 Phase 10 |
| **Runtime Intelligence** (Kafka, Redis, queues, DB, live traffic) | 🟡 **Datastore schema shipped; live-traffic introspection explicitly rejected** | `datasources` covers Mongo/Kafka *declared config identity*, not live telemetry. ADR-0020's non-goals table (amended by ADR-0032, one row only) still excludes runtime/deploy-topology introspection — that stays workgraph.ai's territory, deliberately |
| **Change Intelligence** (blast radius, affected tests/services) | ✅ **Shipped** | Phase 5b + Phase 9; Phase 8B extends it one more hop through shared datasources |
| **Context Intelligence** (minimal, ranked context instead of dumping files) | ✅ **Shipped** | Budget-capped, deduped, fairness-floor MCP context assembly (Decision 026, ADR-0030) |
| **Engineering Memory** (ADRs, conventions, runbooks, migration guides) | 🟢 **Compatible next phase — no ADR needed** | This is just another structured local file type to index (like manifests/config today), not an external ticket/chat connector. Genuinely on-mission. See §6 Phase 11 |
| **Real-Time Intelligence** (continuous updates on git/FS changes) | ✅ **Shipped** | FS-primary watch + debounced scheduler has been the substrate since M3 |
| **Cross-Language Intelligence** (Java/Python/Go/Kotlin/TS/Rust/SQL/YAML/Terraform/Docker/protobuf as one system) | 🟡 **Partially shipped, real gap remains** | Manifest parsing covers `package.json`/`pyproject.toml`/`pom.xml`/`go.mod` only — no `Cargo.toml`, Terraform, Dockerfile, or protobuf. See §6 Phase 10 |
| **Agent Independence / Multi-Agent Context** (Cursor, Claude Code, Codex, Gemini CLI, Junie, any MCP client, one shared index) | ✅ **Already true by construction** | MCP is the only interface; nothing agent-specific is baked in. This is already the default outcome of "one MCP server, provider-agnostic plugin host" (VISION.md §8) |
| **Architecture Intelligence** (auto-derived services/domains/bounded-context graph) | ⚠️ **Needs an ADR — real scope question** | Would mean synthesizing an architectural model *above* file-level edges. Possibly valuable, but it's new abstraction-inventing territory that risks drifting toward "inferred relationships," which VISION.md Principle 7 (explainability) and Principle 5 (determinism) both constrain hard. Don't build this opportunistically; scope it deliberately if pursued |
| **Developer Intent prediction** ("you're probably working on MTV push notifications") | ❌ **Reject as stated** | This is exactly the kind of inference `VISION.md` Principle 4 rules out — "no AI-based relationship inference... anywhere in workgraph's own code," full stop, no clarification carve-out for this one. A *non-inferential* version (e.g., "rank by which worktree owns the active file," already shipped in `mcp/context.py` seed resolution) is fine; a probabilistic "developer intent" model is not |
| **Workspace State Intelligence** (terminal sessions, failed tests, debugger state, Docker Compose/K8s manifests) | ⚠️ **Mostly out of scope, one piece isn't** | Terminal/debugger state has no defined channel and no clear evidence model — skip. Docker Compose / K8s manifests as *another structured-config source* for `datasource_references` and `config_reference` is a reasonable, narrow extension of Phase 8B, not a new pillar |
| **Repository Evolution** (architectural drift, API evolution, ownership changes over time) | ❌ **Conflicts with an explicit rejection** | `WORKTREE.md` §11 explicitly rejects a versioned/historical edge store; ADR-0032 reaffirmed "one live snapshot, no retained history" even while fixing atomicity. Tracking drift *over time* is exactly the shape of thing already declined twice. If this becomes a real ask, it needs its own ADR arguing why the prior rejection no longer holds — don't smuggle it in as a rebrand of "engineering memory" |
| **Multi-Agent Context** dedup / no duplicate indexing across agents | ✅ **Already true** | One daemon, one SQLite store, one MCP server — there is nothing to deduplicate because there was never more than one index |
| **"Understand the entire software ecosystem" / ontology framing** (the most sweeping AI Studio framing) | ❌ **Reject the framing itself** | This is, almost verbatim, workgraph.ai's pitch — the exact positioning ADR-0020 exists to *avoid* being mistaken for. Don't adopt language that makes WorkGraph sound like the cloud ontology competitor it's explicitly not |

**Net read:** roughly 40% already shipped, 30% a legitimate and scoped next phase, 15%
needs a real ADR discussion before being pursued (not a reflexive no, but not a green
light either), and 15% should be declined outright because it either contradicts a
decision already made for good reasons or drifts the product toward the wrong
competitor's shape.

---

## 6. The practical roadmap

Ordered by leverage, not by how interesting each item is. Phases 8B–10 fit inside the
frozen non-goals with no new ADR required (or, for 8B, are already ADR-approved and just
unbuilt). Phases 11–13 are flagged where a new decision is genuinely needed.

### Phase 8B — Finish what's already designed (highest leverage, lowest new risk)

**Goal:** close the one gap that directly answers the EM brief's whole scenario.

- Build the `datasource_refs` scanner: extend `config_refs.py`'s existing walk to pull
  Mongo/Kafka identity literals, using the `identity_key` function already specified
  (host-normalized, order-independent, IPv6-safe, per Investigation 013).
- Ship `workgraph repos environment suggest` (heuristic: different-origin repos whose
  current branches share a naming convention like `-DE`/`-MTV`) and
  `workgraph repos environment add --confirm` — mirroring the existing group
  suggest/accept pattern exactly, so it doesn't introduce a new UX idiom.
- Extend blast-radius traversal one hop: symbol → datasource node → every other
  worktree's reference to that node → their symbol/file:line, labeled `ENV-PAIRED` vs.
  `SHARED RESOURCE — different environment pairing` (never hard-suppressed).
- Run one more fixture investigation (Investigation-010/012 style) on an extended
  `campaign-dps` + `binder`, two-branches-each workspace with real Mongo config literals,
  and publish it the same way every prior investigation was published.
- **Exit criteria:** a developer working in `binder-mtv` who renames a Mongo field gets a
  ranked blast-radius answer that correctly includes `campaign-dps-mtv` (high confidence)
  and correctly *surfaces but downweights* `campaign-dps-de` / `binder-de` — the exact
  scenario in the EM brief, end to end, provably.

### Phase 10 — Close the cross-language and cross-repo-edge-type gaps

**Goal:** the "cross-language intelligence" pillar, scoped to what's actually
deterministic and evidence-backed.

- Extend `shared_dependency` manifest parsing to `Cargo.toml` (Rust) and Terraform
  provider/module blocks — same pattern as today's parsers, no new architecture.
- Add a `contract_match` source for gRPC/protobuf service definitions (`.proto` files),
  parallel to the existing OpenAPI/Swagger path scan.
- Add Dockerfile / docker-compose service references as another `config_reference`
  input — narrow, structured, no scope creep into live container introspection.
- **Exit criteria:** the same kind of precision/recall validation Phase 3 already did for
  OpenAPI (measured against a real polyglot fixture, not just unit tests).

### Phase 11 — Engineering memory (new local content type, not a new architecture)

**Goal:** index ADRs, runbooks, and migration guides that already live in the repos
WorkGraph already watches, so `workgraph_context` can surface "here's the ADR that
explains why this API looks the way it does" alongside code evidence.

- Scope narrowly: local Markdown/text files matching a configurable pattern (e.g.
  `docs/architecture/adr/**`, `docs/decisions/**`) inside already-discovered repos.
  This is content already on disk in a workspace WorkGraph already indexes — not a new
  external connector, and explicitly not Confluence/Notion/wiki integration (that would
  reopen the workgraph.ai non-goal).
- Rank with the same deterministic lexical fusion already used for code — no new ranking
  category, just a new corpus.
- **This does not need a new ADR** if scoped this narrowly; it's a natural extension of
  "structured local files WorkGraph already parses," the same category manifests and
  config files are already in.

### Phase 12 — Local-only analytics (closing the one honest feature gap vs. JetBrains
Context)

**Goal:** JetBrains ships `jbcontext analyze` — cost/time savings from real usage. That's
a legitimate, useful feature, and WorkGraph doesn't have an equivalent.

- A `workgraph stats` (or similar) command that reads WorkGraph's own local job/query
  history (already in SQLite) and reports things like: queries served, average context
  size returned vs. a naive "dump every file" baseline, blast-radius calls that caught a
  cross-repo hop a single-repo tool would have missed.
- **Constraint that must hold:** this stays 100% local, opt-in, and never phones home —
  anything else contradicts VISION.md Principle 1 ("no telemetry requirement, after
  installation") and would need its own ADR to even discuss.
- This is also the mechanism for producing WorkGraph's own version of JetBrains's
  "68% fewer turns" claim — see §7.

### Phase 13 — Positioning and proof, not code

- Build a small internal benchmark harness modeled on JetBrains's own methodology
  (agent turns / latency / cost, before vs. after WorkGraph is registered as the MCP
  server) run against the Campaign fixture or an equivalent multi-repo polyglot
  workspace. Publish the numbers the same honest way `docs/BUILT.md` publishes
  everything else — real investigation writeups, not marketing copy.
- Update the README's non-goals table to add a **second** comparison table — vs.
  JetBrains Context and Sourcegraph specifically, not just vs. workgraph.ai — using the
  verified facts in §3.4 above. Right now a reader only sees the workgraph.ai
  comparison, which is the wrong competitor for most readers landing on this repo in
  mid-2026.

---

## 7. Honest tradeoffs — say these out loud, don't let a competitor say them first

A credible "how we beat JetBrains Context" story includes the places WorkGraph is
genuinely behind, stated plainly:

- **No visibility into repositories not on disk.** JetBrains Context's multi-repo search
  spans an entire org's codebase, including repos you haven't cloned. WorkGraph only
  knows what's discoverable in the workspace root. This is the direct cost of being
  local-first — worth stating as a deliberate tradeoff (see the closing question in §8),
  not hiding it and letting someone else point it out first.
- **Lexical + structural ranking has a real recall ceiling** that semantic/embedding
  search doesn't share, particularly on paraphrased or conceptual queries with no
  matching identifier. `CROSS_REPO_ROADMAP.md` already states this is a permanent,
  accepted tradeoff, not a temporary gap — the mitigation is a better deterministic
  ranking function (BM25-style IR + graph distance), never an embeddings upgrade path.
  Say this proactively; don't let "why is your recall worse on vague queries" be a
  surprise objection.
- **No org-wide governance layer.** JetBrains Central and Sourcegraph's enterprise
  dashboards solve a real problem (which teams use which agents, cost attribution,
  policy) that WorkGraph has no answer to and, per its current non-goals, isn't trying
  to solve. Fine to say "not our layer" — bad to imply feature parity that isn't there.
- **Smaller surface area, by design, not by resource constraint.** Worth framing as a
  strength (depth over breadth, one team's correctness over an org's approximate
  coverage) rather than apologizing for it.

---

## 8. Closing recommendation

Ship Phase 8B before anything else in this document. It is fully designed, already has
an accepted ADR, and it is the single piece of work that turns "WorkGraph is
architecturally well-positioned to out-correctness JetBrains Context on multi-branch,
multi-environment workspaces" from a claim into a demonstrated, fixture-tested fact —
the same evidentiary standard every other phase in this project has already been held to.

One open strategic question worth a real answer before Phase 10+ get scheduled: **is
"zero visibility into repos not on disk" an acceptable permanent tradeoff, or does it
need its own future ADR** (e.g., an explicitly-scoped, opt-in "peek at a declared
remote's manifest via `git ls-remote`" — which would be a narrow, deliberate exception to
"fully offline," not a quiet reinterpretation of it)? That's a product call for whoever
owns `VISION.md`, not something this document should decide unilaterally — consistent
with how every other scope question in this codebase has been handled so far.
