# WorkGraph Vision 2.1 — The Local, Deterministic Intelligence Layer for AI Coding Agents

**How to actually differentiate WorkGraph, grounded in what's shipped and fact-checked against live competitor sources**

Prepared: July 25, 2026
Status: Proposed strategy synthesis — **not** a frozen vision, **not** an ADR. Where it touches
scope `VISION.md` v1.0 already freezes, it is written as a *recommendation requiring an ADR*,
not a fait accompli. Where it extends what `CROSS_REPO_ROADMAP.md` already has queued, it is
written as a *sequencing proposal*.

This revision folds in a third research thread (Neo4j's Knowledge Layer, via AI Studio) on top
of the original ChatGPT "vision pillars" and "beat JetBrains Context" conversations, and every
external competitive claim below — JetBrains Context's launch details, benchmarks, and CLI;
Sourcegraph 7.0's repositioning and Agentic Batch Changes rollout — was independently re-verified
against JetBrains's and Sourcegraph's own live blogs and press releases on 2026-07-25, not taken
on faith from a chat transcript. Where a number or date below differs from what a transcript
claimed, this document uses the verified source.

---

## 0. What this document is and isn't

You asked two AI tools — ChatGPT and Google AI Studio — to help think through how WorkGraph
could compete with JetBrains Context, and separately asked AI Studio to research Neo4j's
Knowledge Layer and its implications for WorkGraph. All three conversations were useful for
generating surface area, but none had access to your actual codebase, and none could verify
their own claims about live competitor products against a training-data cutoff. Read against
`docs/BUILT.md`, `VISION.md`, `CROSS_REPO_ROADMAP.md`, and the ADR history — and now against the
actual JetBrains and Sourcegraph blogs — roughly a third of the combined pillar list is already
shipped (in some cases shipped *before* JetBrains Context even launched), a third is a natural
next phase that fits inside the frozen non-goals, and a third would require reopening decisions
your own ADR process already closed for good reasons.

This document does five things:

1. States, honestly, where WorkGraph actually stands today (§2) — the shipped version, as of
   package `0.8.0`, not the aspirational one.
2. Describes the real competitive landscape (§3), fact-checked against JetBrains's and
   Sourcegraph's own July 2026 announcements.
3. Places Neo4j's Knowledge Layer correctly — as an architectural pattern to borrow vocabulary
   from, not a coding-agent competitor to benchmark against (§3.5).
4. Walks through every pillar all three conversations proposed and gives each one a verdict —
   shipped, next, needs-an-ADR, or reject-and-here's-why (§5) — instead of re-pitching the whole
   list as if it were equally viable.
5. Lays out a phased, buildable roadmap (§6) that starts from the one piece of unfinished work
   already on your own roadmap (Phase 8 Surface B) and only then reaches for new scope.

If anything below conflicts with `VISION.md`'s frozen principles (no LLM, no embeddings, fully
offline, deterministic, read-only), that conflict is called out explicitly rather than quietly
assumed away — your own process requires a new ADR to touch that document, and this synthesis
doesn't get to skip that step just because it originated in a chat with a different AI.

---

## 1. Executive summary

WorkGraph's honest identity, stated in one sentence: **WorkGraph is the only local-first, fully
deterministic, evidence-backed cross-repository context layer for AI coding agents that is
correct about which branch of which repository it's actually looking at — and it's the only one
of the four systems researched across these conversations that needs neither an account nor a
subscription nor a byte of cloud infrastructure to work.**

Neither clause is a throwaway. The first is the problem the EM brief, the architecture brief,
and ADR-0032 already spent real engineering effort solving, and no public materials from
JetBrains Context, Sourcegraph 7.0, or Neo4j's Knowledge Layer mention it. The second is a
pattern that only becomes visible once you line up all three research threads side by side (§3,
§3.5): every single reference point researched so far requires `jbcontext login` gated behind a
JetBrains AI subscription, a Sourcegraph Cloud account or self-hosted enterprise deployment, or
Neo4j Aura cloud services. You do not need a dozen new "intelligence pillars" to have a real
position — you need to finish the one you already started (Phase 8 Surface B), and then message
the four differentiators that are structurally true and defensible, instead of trying to
out-feature three well-resourced platforms on their own ground (org-wide semantic search,
enterprise governance dashboards, agentic batch execution, vector-backed knowledge grounding).

The five things worth actually building, in priority order, are in §6. Everything else in the
combined "vision pillar" lists is either already done, explicitly out of scope by your own ADRs,
or a distraction from the wedge you're already ahead on.

---

## 2. Where WorkGraph actually stands today (July 25, 2026, v0.8.0)

This is the part none of the three chat transcripts could see. It matters, because "share the
vision" without this grounding produces a document that re-proposes things already built (or
already explicitly rejected).

### 2.1 Shipped and working

| Layer | What ships today |
|---|---|
| **Substrate (M1–M4a)** | Discovery of git repos in a workspace; FS-primary `.git` watch (`HEAD`/`refs/**`); SQLite job queue + scheduler + worker pool; CodeGraph and Graphify wired as out-of-process plugins over stdio JSON-RPC; macOS LaunchAgent daemon with single-instance locking. |
| **Repo groups (Phase 1)** | `repo_groups` / `repo_group_members`; suggestion heuristics (shared parent dir, git remote namespace, same-origin-worktree detection) that never auto-apply. |
| **Single MCP entry point (Phase 1.5)** | `workgraph mcp` exposes exactly five tools — `workgraph_context`, `workgraph_blast_radius`, `workgraph_coupled_repos`, `workgraph_affected_tests`, `workgraph_search` — not one MCP tool per underlying repo. This is the architectural choice that keeps an agent's tool list small regardless of workspace size. (`workgraph_search`, Phase 12, shipped after this document was prepared — Investigation 038.) |
| **Cross-repo edges (Phases 2–4)** | `cross_repo_edges`, populated by `shared_dependency` (manifest parsing: `package.json`, `pyproject.toml`, `pom.xml`, `go.mod`), `config_reference` (exact-token config scanning), `contract_match` (OpenAPI/Swagger `paths:` + CodeGraph call-site correlation, confidence `0.85`), and `change_coupling` (180-day git-history co-occurrence, harmonic-mean confidence, per Decision 025). |
| **Ranking (Phase 5a)** | Deterministic lexical + structural fusion (BM25-style IR, not ML) with 1-hop graph-distance pruning via `cross_repo_edges`. No embeddings, no LLM, anywhere in this path — permanently, per `VISION.md` Principle 4. |
| **Blast radius & provenance (Phase 5b)** | `workgraph_blast_radius` / `workgraph_coupled_repos`, tagged `source=cli` (in-repo, from CodeGraph) vs. `source=edge_store` (cross-repo hop), so an agent can tell which claims are first-party evidence and which are inferred. |
| **Branch/commit honesty (Phase 7)** | Every `workgraph_context` response states `cross_repo_edges computed at <ts> (member HEADs: …)`. Foreign `built_at_commit` stamps are rejected (ADR-0031). Same-origin sibling worktrees are excluded from generic grouping heuristics and hard-skipped in correlation by default (ADR-0029), so indexing `campaign-dps-DE` and `campaign-dps-MTV` together doesn't manufacture noise edges between them. |
| **Atomic, race-free snapshots (Phase 8, Surface A — closed)** | `cross_repo_edges` and `repo_groups` carry a `generation` counter; publication is one atomic transaction, not delete-then-insert; every MCP tool that reads `cross_repo_edges` pins to one generation for the life of the call via `Database.read_transaction()`, proven with real cross-connection concurrency tests. A query can no longer observe a torn mix of two resync cycles. |
| **Environments & datasources (Phase 8, Surface A + Surface B — shipped)** | `environments` / `environment_members` (declares that, e.g., `binder`'s `Binder-MTV` branch is expected to pair with `campaign-dps`'s `CDPS-MTV` branch) and `datasources` / `datasource_references` (typed shared-infrastructure nodes — Mongo collections, Kafka topics — with a collision-resistant `identity_key`, resolved down to host-list normalization and bracketed-IPv6 edge cases via Investigation 013) are **migrated and tested**, and the scanner, CLI verbs, and blast-radius traversal are **all shipped** (`CROSS_REPO_ROADMAP.md` Phase 8: "shipped — Surface A + Surface B" — corrected from this document's original "schema only" status, Investigation 038). |
| **Affected tests (Phase 9)** | `workgraph_affected_tests` recommends (never runs) in-repo tests via CodeGraph impact analysis. |
| **Adoption fix (ADR-0028)** | Real-usage audit (Investigation 009) found **zero** `workgraph_*` MCP calls across real sessions — agents defaulted to whatever was registered, which was per-repo CodeGraph. Fix: multi-repo product workspaces register **only** `workgraph mcp`, nothing else. |
| **Agent hub (ADR-0042 → 0045)** | `workgraph agents` shares one MCP registry, skills folder and AGENTS.md across 8 AI clients (0042); pushes one hook registry and generates a capability map with developer-declared orchestration chains so tools use each other's output (0043); records agents' mistakes in a lessons ledger whose promotion into skills and rules needs a human (0044); and adds a production guard hook, an `agents doctor` check and official-MCP updates that follow every `workgraph update` (0045). Added after this document was prepared (2026-11-07). Stays inside the trust position: no network, no LLM calls in workgraph, nothing deleted, no unreviewed change to what agents are told. |

Fifty-one test files back this. The Apache-2.0 license and the non-goals table (vs.
**workgraph.ai**, a differently-named, differently-scoped cloud ontology competitor — not
JetBrains Context — see ADR-0020) are published in the README, not just in an ADR nobody reads.

### 2.2 The one open thread that matters most

> **Correction (Investigation 038, 2026-08-01):** Phase 8 Surface B has since shipped in
> full — scanner, CLI verbs, and blast-radius traversal are all complete
> (`CROSS_REPO_ROADMAP.md` Phase 8: "shipped — Surface A + Surface B"). The section below is
> preserved as historical context from this document's 2026-07-25 preparation date, not
> current status.

**Phase 8 Surface B is unfinished, and it is precisely the scenario the EM brief, the
architecture brief, and the worktree design brief all independently converged on:** "a Mongo
schema change in `Binder-MTV` should be traceable to `Campaign-DPS-MTV`, without ever pairing
`CDPS-MTV` against `Binder-DE` by accident." The schema for this (`environments`, `datasources`,
`datasource_references`) is done and tested. What's missing:

- A `datasource_refs` scanner that extends the existing config-file walk (`config_refs.py`) to
  pull out Mongo/Kafka identity literals (`spring.data.mongodb.database`, `*.collection-name=`,
  `kafka.topics.*=`) using the `identity_key` definition Investigation 013 already resolved.
- CLI verbs: `workgraph repos environment suggest` / `add` (mirroring the existing
  `repos group suggest` / `accept --confirm` pattern — never auto-apply).
- The blast-radius traversal extension: symbol → datasource node → every other repo's
  `datasource_references` on that node → their symbol/file:line, annotated `ENV-PAIRED` (high
  confidence) vs. `SHARED RESOURCE — cross-environment` (still surfaced, never suppressed, just
  labeled differently).
- One more fixture investigation (Investigation-010/012 style) that exercises this end-to-end on
  a `campaign-dps` + `binder`, two-branches-each workspace.

This is not a new idea to pitch. It's the one thing already designed, already schema-complete,
and already worth finishing before reaching for anything in §5's "next" list. Concretely scoped,
it's §6 Phase 8B below.

---

## 3. The competitive landscape, fact-checked

The ChatGPT transcript researched this reasonably well but was working from a snapshot that was
already a few weeks stale by the time you read it — JetBrains Context and Sourcegraph 7.0 both
moved in 2026. Below is the current, re-verified picture, checked against JetBrains's and
Sourcegraph's own blogs directly on 2026-07-25.

### 3.1 JetBrains Context (launched publicly ~July 21, 2026)

- It is a repository intelligence layer that **incrementally builds a semantic index of your
  repositories and provides semantic retrieval** — confirmed: it is embeddings-based, not
  deterministic lexical/structural IR.
- Integrates with **Claude Agent, OpenAI Codex, and JetBrains Junie**, usable from JetBrains
  IDEs, Air, VS Code, and other supported editors.
- Its standout capability is **multi-repo search across repositories that aren't even checked
  out locally** — an agent can query your org's broader codebase, not just what's on disk. This
  is confirmed and is a genuine, structural capability WorkGraph does not and cannot match while
  staying local-first.
- Ships as part of the **JetBrains AI for Teams and Organizations** rollout: early access at no
  additional cost *with* a JetBrains AI subscription, gated behind `jbcontext login`. A companion
  product, **JetBrains Central**, handles org-wide AI governance, access management, model/agent
  policy, and cost attribution (confirmed by name, directly from JetBrains's own announcement).
- Published benchmarks, confirmed exactly: validated on 205 open-source SWE-bench tasks, 175
  production-monorepo tasks, and 1,953 code-localization tasks; reduced agent turns by up to
  **68%**, latency by up to **59%**, execution cost by up to **48%**.
- CLI surface confirmed: `jbcontext login`, `setup-agent`, `index`, `analyze`, `send-feedback`.
- Nothing in JetBrains's public materials mentions branch pairing, environment awareness,
  worktree isolation, or shared-datastore coupling. Their framing is entirely "index
  repositories, retrieve semantically" — an org-wide corpus problem, not a per-branch-combination
  correctness problem.

### 3.2 Sourcegraph 7.0 (repositioned Feb 25, 2026; Agentic Batch Changes public beta June 30, 2026)

- Confirmed: Sourcegraph 7.0 was announced Feb 25, 2026 as "the intelligence layer for AI coding
  agents and developers," combining **Code Search** (deterministic, exact — the one place its
  philosophy overlaps with WorkGraph's), **Deep Search** (natural-language, LLM-grounded answers
  — the place it diverges), a **Sourcegraph MCP server**, and **Agentic Batch Changes**.
- Agentic Batch Changes — confirmed public beta June 30, 2026 for Sourcegraph Cloud customers,
  self-hosted availability with Sourcegraph 7.5 on July 8, 2026 — is an agent that plans,
  executes, and ships changes across hundreds or thousands of repositories from a single prompt,
  delegating to coding agents like Claude Code or Codex for judgment calls via the Sourcegraph
  MCP. That is the clearest philosophical fork in the whole landscape: Sourcegraph's newest
  flagship feature is agents **taking action** across an org's codebase at scale. WorkGraph's
  read-only, never-writes-to-external-systems stance (ADR-0020, reaffirmed unchanged by
  ADR-0032) is a permanent, deliberate non-goal in exactly the direction Sourcegraph is now
  investing in most heavily.
- Deployment is Sourcegraph Cloud or self-hosted enterprise infrastructure — indexing at
  Sourcegraph's scale is not a laptop-daemon proposition.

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

The honest read: JetBrains Context and Sourcegraph are both better resourced and cover more
surface area on breadth (org-wide search, governance, action-taking). WorkGraph's defensible
ground is depth on **correctness inside a single developer's or small team's actual working
set** — which branch of which repo is really live, what it's really coupled to, and proof for
every claim — delivered with zero infrastructure and zero recurring cost.

---

## 3.5 A fourth reference point: Neo4j's Knowledge Layer (a pattern, not a competitor)

The most recent research thread looked at Neo4j's Knowledge Layer rather than a coding-agent
product. Worth being precise about what it is: Neo4j is not building repository intelligence for
coding agents — it's a general-purpose enterprise-AI-grounding pattern (semantic model + graph +
vector-backed retrieval + agent memory + governance, sitting in front of arbitrary enterprise
data: CRMs, ERPs, data lakes, documents). It's useful vocabulary to borrow, not a feature list to
import wholesale, and not something to benchmark WorkGraph against directly.

| Neo4j Knowledge Layer component | WorkGraph's equivalent / verdict |
|---|---|
| **Semantic Model** (typed vocabulary for entities) | ✅ Already present, expressed as typed schema — the `cross_repo_edges` kinds (`shared_dependency` / `config_reference` / `contract_match` / `change_coupling`), plus `environments` and `datasources`, are exactly this, just for software-engineering entities instead of business ones |
| **Knowledge Graph / Connected Data** | ✅ Already shipped — this is `cross_repo_edges` |
| **Explainability** | ✅ Already exceeds the bar Neo4j describes — every WorkGraph edge carries `evidence`, `confidence`, `computed_at`, `source`, not just a generally "traceable" answer |
| **GraphRAG** (vector search + graph traversal + LLM-grounded answers) | ❌ **Direct, unambiguous conflict.** GraphRAG's entire premise is embeddings plus LLM-mediated retrieval — precisely what `VISION.md` Principle 4 forecloses by name, permanently, with no upgrade path. This isn't a scoping question needing an ADR; `VISION.md` already answers it |
| **Agent Memory** (short/long-term/reasoning memory persisted across sessions) | ⚠️ **Mostly out of scope; a narrow version already exists elsewhere.** Persistent, synthesized memory of an agent's reasoning is a different data category from workspace evidence, and any synthesis step would need an LLM WorkGraph doesn't run. A narrow, non-inferential version — raw local query/job history, already sitting in SQLite — is exactly what §6 Phase 12's local analytics already plans to read. Don't build a second thing for this |
| **Business Rules** (approval workflows, compliance requirements, policy) | ❌ **Out of scope.** Enterprise policy data is orthogonal to code intelligence and edges toward workgraph.ai's / JetBrains Central's territory (org governance), not WorkGraph's |
| **Governance** (access control, audit trails, compliance, enterprise security) | ❌ **Out of scope, wrong product layer.** A single-developer/small-team local daemon has no multi-tenant surface to govern — this is what JetBrains Central and Sourcegraph's enterprise dashboards exist to do, for a different buyer, on purpose |

This comparison sharpens rather than changes the picture, and it's worth stating as a
positioning point in its own right: **every reference point researched across all three
threads — JetBrains Context, Sourcegraph 7.0, and Neo4j's Knowledge Layer — requires an account,
a subscription, or cloud infrastructure** (`jbcontext login` gated behind a JetBrains AI
subscription; Sourcegraph Cloud or self-hosted enterprise deployment; Neo4j Aura cloud services).
WorkGraph's "no cloud services, no account, no subscription, after installation" posture
(`VISION.md` Principle 1) is the one claim that stays true against everything researched so far —
and it's structurally expensive for any of these incumbents to copy without cannibalizing their
own subscription or cloud revenue.

---

## 4. The wedge, stated as a positioning claim

> **WorkGraph doesn't try to know everything about your org's code. It tries to never be wrong
> about the part of it you're actually standing in — and it never asks you to log in to find
> out.**

Four structurally true claims support this, each traceable to a specific shipped or in-progress
mechanism, not marketing:

1. **"We never mix two branches' evidence."** Same-origin worktree suppression (ADR-0029) +
   branch-aware freshness ancestry (ADR-0031) + atomic generation-pinned snapshots (ADR-0032
   Surface A). A query against `binder-mtv` cannot silently absorb evidence computed against
   `binder-de`, even mid-resync.
2. **"We tell you when we don't know, instead of guessing."** Explicit `STALE` marking,
   `also_matched_in` dedup notes, budget-omission banners (ADR-0030), and — once Phase 8B ships —
   `SHARED RESOURCE — different environment pairing` annotations instead of silent suppression or
   silent merging.
3. **"Every edge has a receipt."** `evidence`, `confidence`, `computed_at`,
   `source=cli|edge_store` provenance on every claim. No claim originates from a model guessing
   at relevance — the one thing GraphRAG- and semantic-index-based competitors structurally
   cannot say about every result.
4. **"Nothing here requires an account."** Not JetBrains's subscription, not Sourcegraph's cloud
   or enterprise deployment, not Neo4j's Aura — install once, point it at a workspace, done.

This is also a values-aligned pitch to the exact class of organization most likely to distrust a
semantic-only, action-taking, or cloud-dependent competitor: teams with strict compliance,
security, or correctness requirements around multi-environment deployments — precisely the shape
of problem the EM brief was written about in the first place.

---

## 5. Filtering the ChatGPT / AI Studio pillars against reality

Both original transcripts produced long pillar lists. Rather than re-pitch them uncritically,
here is a verdict on each, mapped to what's shipped, what's a reasonable next phase, and what
would need a new ADR (or should simply be declined) because it conflicts with a decision your own
process already made deliberately. (Neo4j's pillars are covered separately in §3.5.)

| Proposed pillar | Verdict | Why |
|---|---|---|
| **Branch Intelligence** / **Worktree & Branch Isolation** | ✅ **Shipped** | Same-origin suppression (ADR-0029), ancestry-honest freshness (ADR-0031), per-worktree repo registration (`WORKTREE.md` §4) |
| **Environment Intelligence** | 🟡 **Schema shipped, surface in progress** | `environments`/`environment_members` migrated (ADR-0032); CLI + drift warnings are Phase 8B |
| **Deterministic Intelligence** | ✅ **Already the whole point** | `VISION.md` Principles 4–5; this isn't a pillar to add, it's the foundation everything else sits on |
| **Cross-Repository Intelligence** (API contracts, shared deps, config inheritance) | ✅ **Shipped for the covered types** | `shared_dependency`, `config_reference`, `contract_match` (Phases 2–3); protobuf/gRPC/GraphQL specifically **not yet covered** — real gap, see §6 Phase 10 |
| **Runtime Intelligence** (Kafka, Redis, queues, DB, live traffic) | 🟡 **Datastore schema shipped; live-traffic introspection explicitly rejected** | `datasources` covers Mongo/Kafka *declared config identity*, not live telemetry. ADR-0020's non-goals table (amended by ADR-0032, one row only) still excludes runtime/deploy-topology introspection — that stays out of scope, deliberately |
| **Change Intelligence** (blast radius, affected tests/services) | ✅ **Shipped** | Phase 5b + Phase 9; Phase 8B extends it one more hop through shared datasources |
| **Context Intelligence** (minimal, ranked context instead of dumping files) | ✅ **Shipped** | Budget-capped, deduped, fairness-floor MCP context assembly (Decision 026, ADR-0030) |
| **Engineering Memory** (ADRs, conventions, runbooks, migration guides) | 🟢 **Compatible next phase — no ADR needed** | Just another structured local file type to index (like manifests/config today), not an external ticket/chat connector. See §6 Phase 11 |
| **Real-Time Intelligence** (continuous updates on git/FS changes) | ✅ **Shipped** | FS-primary watch + debounced scheduler, the substrate since M3 |
| **Cross-Language Intelligence** (Java/Python/Go/Kotlin/TS/Rust/SQL/YAML/Terraform/Docker/protobuf as one system) | 🟡 **Partially shipped, real gap remains** | Manifest parsing covers `package.json`/`pyproject.toml`/`pom.xml`/`go.mod` only — no `Cargo.toml`, Terraform, Dockerfile, or protobuf. See §6 Phase 10 |
| **Agent Independence / Multi-Agent Context** | ✅ **Already true by construction** | MCP is the only interface; nothing agent-specific is baked in. One daemon, one SQLite store, one MCP server — nothing to deduplicate across agents because there was never more than one index |
| **Architecture Intelligence** (auto-derived services/domains/bounded-context graph) | ⚠️ **Needs an ADR — real scope question** | Synthesizing an architectural model *above* file-level edges risks drifting toward "inferred relationships," which Principles 5 and 7 both constrain hard. Don't build this opportunistically |
| **Developer Intent prediction** ("you're probably working on MTV push notifications") | ❌ **Reject as stated** | Exactly the inference `VISION.md` Principle 4 rules out — "no AI-based relationship inference... anywhere in workgraph's own code," full stop. A *non-inferential* version (rank by which worktree owns the active file, already shipped in `mcp/context.py` seed resolution) is fine; a probabilistic "intent" model is not |
| **Workspace State Intelligence** (terminal sessions, failed tests, debugger state, Docker Compose/K8s manifests) | ⚠️ **Mostly out of scope, one piece isn't** | Terminal/debugger state has no defined channel or evidence model — skip. Docker Compose / K8s manifests as another *structured-config source* for `datasource_references` and `config_reference` is a reasonable, narrow extension of Phase 8B |
| **Repository Evolution** (architectural drift, API evolution over time) | ❌ **Conflicts with an explicit rejection** | `WORKTREE.md` §11 and ADR-0032 both explicitly reject a versioned/historical edge store ("one live snapshot, no retained history"). If this becomes a real ask, it needs its own ADR arguing why the prior rejection no longer holds |
| **"Understand the entire software ecosystem" / ontology framing** | ❌ **Reject the framing itself** | Almost verbatim workgraph.ai's pitch — the exact positioning ADR-0020 exists to avoid being mistaken for |

**Net read:** roughly 40% already shipped, 30% a legitimate and scoped next phase, 15% needs a
real ADR discussion before being pursued, and 15% should be declined outright.

---

## 6. The practical roadmap

Ordered by leverage, not by how interesting each item is. Phases 8B–10 fit inside the frozen
non-goals with no new ADR required (or, for 8B, are already ADR-approved and just unbuilt).
Phases 11–13 are flagged where a new decision is genuinely needed.

### Phase 8B — Finish what's already designed (highest leverage, lowest new risk)

**Goal:** close the one gap that directly answers the EM brief's whole scenario.

- Build the `datasource_refs` scanner: extend `config_refs.py`'s existing walk to pull Mongo/
  Kafka identity literals, using the `identity_key` function already specified (host-normalized,
  order-independent, IPv6-safe, per Investigation 013).
- Ship `workgraph repos environment suggest` (heuristic: different-origin repos whose current
  branches share a naming convention like `-DE`/`-MTV`) and `workgraph repos environment add
  --confirm` — mirroring the existing group suggest/accept pattern exactly.
- Extend blast-radius traversal one hop: symbol → datasource node → every other worktree's
  reference to that node → their symbol/file:line, labeled `ENV-PAIRED` vs. `SHARED
  RESOURCE — different environment pairing` (never hard-suppressed).
- Run one more fixture investigation (Investigation-010/012 style) on an extended `campaign-dps`
  + `binder`, two-branches-each workspace with real Mongo config literals.
- **Exit criteria:** a developer working in `binder-mtv` who renames a Mongo field gets a ranked
  blast-radius answer that correctly includes `campaign-dps-mtv` (high confidence) and correctly
  *surfaces but downweights* `campaign-dps-de` / `binder-de` — the exact EM-brief scenario, end
  to end, provably.

### Phase 10 — Close the cross-language and cross-repo-edge-type gaps

**Goal:** the "cross-language intelligence" pillar, scoped to what's actually deterministic and
evidence-backed.

- Extend `shared_dependency` manifest parsing to `Cargo.toml` (Rust) and Terraform
  provider/module blocks — same pattern as today's parsers, no new architecture.
- Add a `contract_match` source for gRPC/protobuf service definitions (`.proto` files), parallel
  to the existing OpenAPI/Swagger path scan.
- Add Dockerfile / docker-compose service references as another `config_reference` input —
  narrow, structured, no scope creep into live container introspection.
- **Exit criteria:** the same precision/recall validation Phase 3 already did for OpenAPI,
  measured against a real polyglot fixture.

### Phase 11 — Engineering memory (new local content type, not a new architecture)

**Goal:** index ADRs, runbooks, and migration guides that already live in the repos WorkGraph
already watches, so `workgraph_context` can surface "here's the ADR that explains why this API
looks the way it does" alongside code evidence.

- Scope narrowly: local Markdown/text files matching a configurable pattern (e.g.
  `docs/architecture/adr/**`, `docs/decisions/**`) inside already-discovered repos — content
  already on disk in a workspace WorkGraph already indexes, not a new external connector, and
  explicitly not Confluence/Notion/wiki integration (that would reopen the workgraph.ai
  non-goal).
- Rank with the same deterministic lexical fusion already used for code — no new ranking
  category, just a new corpus.
- **This does not need a new ADR** if scoped this narrowly.

### Phase 12 — Local-only analytics (closing the one honest feature gap vs. JetBrains Context)

**Goal:** JetBrains ships `jbcontext analyze` — real, verified, cost/time savings from real
usage. WorkGraph doesn't have an equivalent, and that's a legitimate gap, not a distraction.

- A `workgraph stats` command that reads WorkGraph's own local job/query history (already in
  SQLite) and reports things like: queries served, average context size returned vs. a naive
  "dump every file" baseline, blast-radius calls that caught a cross-repo hop a single-repo tool
  would have missed. This is also the narrow, deterministic version of "Agent Memory" from
  §3.5 — raw local history, not synthesized recall.
- **Constraint that must hold:** stays 100% local, opt-in, never phones home — anything else
  contradicts Principle 1 and would need its own ADR to even discuss.
- This is the mechanism for producing WorkGraph's own version of JetBrains's "68% fewer turns"
  claim — see §7.

### Phase 13 — Positioning and proof, not code

- Build a small internal benchmark harness modeled on JetBrains's own methodology (agent turns /
  latency / cost, before vs. after WorkGraph is registered as the MCP server) run against the
  Campaign fixture or an equivalent multi-repo polyglot workspace. Publish the numbers the same
  honest way `docs/BUILT.md` publishes everything else — real investigation writeups, not
  marketing copy.
- Add a second README comparison table — vs. JetBrains Context, Sourcegraph 7.0, and (if useful)
  the Neo4j-pattern framing specifically, not just vs. workgraph.ai — using the verified facts in
  §3–§3.5.

---

## 7. Honest tradeoffs — say these out loud, don't let a competitor say them first

- **No visibility into repositories not on disk.** JetBrains Context's multi-repo search spans
  an entire org's codebase, including repos you haven't cloned. WorkGraph only knows what's
  discoverable in the workspace root — the direct cost of being local-first.
- **Lexical + structural ranking has a real recall ceiling** that semantic/embedding/GraphRAG
  search doesn't share, particularly on paraphrased or conceptual queries with no matching
  identifier. `CROSS_REPO_ROADMAP.md` already states this is a permanent, accepted tradeoff — the
  mitigation is a better deterministic ranking function, never an embeddings upgrade path. Say
  this proactively.
- **No org-wide governance layer.** JetBrains Central and Sourcegraph's enterprise dashboards
  solve a real problem (which teams use which agents, cost attribution, policy) that WorkGraph
  has no answer to and, per its current non-goals, isn't trying to solve. Fine to say "not our
  layer" — bad to imply feature parity that isn't there.
- **Smaller surface area, by design, not by resource constraint.** Worth framing as a strength
  (depth over breadth, one team's correctness over an org's approximate coverage) rather than
  apologizing for it.

---

## 8. Closing recommendation

Ship Phase 8B before anything else in this document. It is fully designed, already has an
accepted ADR, and it is the single piece of work that turns "WorkGraph is architecturally
well-positioned to out-correctness JetBrains Context on multi-branch, multi-environment
workspaces" from a claim into a demonstrated, fixture-tested fact — the same evidentiary standard
every other phase in this project has already been held to.

One open strategic question worth a real answer before Phase 10+ get scheduled: **is "zero
visibility into repos not on disk" an acceptable permanent tradeoff, or does it need its own
future ADR** (e.g., an explicitly-scoped, opt-in "peek at a declared remote's manifest via `git
ls-remote`" — a narrow, deliberate exception to "fully offline," not a quiet reinterpretation of
it)? That's a product call for whoever owns `VISION.md`, not something this document should
decide unilaterally — consistent with how every other scope question in this codebase has been
handled so far.
