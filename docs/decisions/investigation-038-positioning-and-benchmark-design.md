# Investigation 038 — Positioning and proof: honest comparison + benchmark design

| Field | Value |
|-------|-------|
| Status | **Design complete.** Draft README comparison table (below, marked not-yet-applied) plus a benchmark methodology that separates what's structurally reasonable to claim today from what needs a real, future live-agent run. Two material drifts found and corrected: (1) `WorkGraph-Vision-2.1.md` (2026-07-25) is now stale on Phase 8 Surface B ("in progress" → actually **shipped**) and on the MCP tool count (says four tools; **five** ship today, `workgraph_search` added since); (2) README's own tool table is stale again — still lists four tools, missing `workgraph_search`, the exact staleness class this brief warned had happened before |
| Date | 2026-08-01 |
| Scope | Phase 13 ("positioning and proof, not code") design only: honest 3-way comparison table draft + benchmark methodology design. **No benchmark harness built, no README edit lands, `VISION.md` untouched** |
| Related | [WorkGraph-Vision-2.1.md](https://github.com/dream-achiever/workgraph/blob/main/WorkGraph-Vision-2.1.md) §3–§3.5, §6 Phase 13, §7 (existing competitive research this investigation re-verifies and extends), [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md), [README.md](https://github.com/dream-achiever/workgraph/blob/main/README.md), [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [ADR-0024](../architecture/adr/0024-pluginhost-query-verbs.md), Investigation 037 (CODEOWNERS — genuinely new since Vision 2.1), Investigations 030/037 (design-before-build precedent this session follows) |
| Method | Re-read `mcp/server.py`'s `@mcp.tool()` definitions directly (not README/Vision text) for the current tool surface; re-read `CROSS_REPO_ROADMAP.md`'s phase headers directly for shipped/unshipped status; grepped README for an existing comparison section (none found) and for its tool table (found, confirmed stale); queried the live daemon's `cross_repo_edges`/`datasources`/`datasource_references` tables directly for real current counts; re-read `docs/architecture/RISKS.md` R33/R34 entries and `pyproject.toml`'s version field |
| Next free ID at start | Investigation 038 (confirmed: `investigation-037-codeowners-ownership-annotation-design.md` is the highest existing file in `docs/decisions/`) |

## Architecture confirmations (prompt claims + Vision 2.1 claims, re-verified)

| Claim | Verified? | Source |
|-------|-----------|--------|
| Competitive research in this brief (JetBrains Context GA + benchmarks; Sourcegraph 7.0 CODEOWNERS parity) matches what's independently in `WorkGraph-Vision-2.1.md` | **Partially.** Benchmark numbers (68%/59%/48%, 205/175/1953 tasks) are **identical** to Vision 2.1 §3.1, cross-validating both. GA status is **new information** — Vision 2.1 (2026-07-25) described JetBrains Context as early-access-with-subscription at its ~July 21 launch; this brief's 2026-08-01 research says GA. Sourcegraph CODEOWNERS parity is **not** in Vision 2.1 at all (written before Investigation 037 existed on either side) | This brief's cited URLs (taken as given per its own instruction not to re-derive); `WorkGraph-Vision-2.1.md:140-162` |
| Vision 2.1's "Single MCP entry point... exactly four tools" | **Stale.** Five tools ship today | `mcp/server.py`: `workgraph_context` (100), `workgraph_blast_radius` (122), `workgraph_coupled_repos` (159), `workgraph_affected_tests` (191), `workgraph_search` (217) — `workgraph_search` (Phase 12 grep-elimination) shipped after Vision 2.1 was written |
| Vision 2.1's "Environments & datasources — schema only, no scanner/CLI/traversal yet" (§2.1, §2.2, Phase 8B "in progress") | **Stale — this is now fully shipped**, not in progress | `CROSS_REPO_ROADMAP.md:224`: `### Phase 8 — Environment pairing and datasource blast radius (**shipped — Surface A + Surface B**)`; `docs/BUILT.md`'s Phase 8 snapshot row independently confirms scanner + CLI + traversal all closed |
| README has no JetBrains/Sourcegraph comparison table yet | **Confirmed** | `grep -n "JetBrains\|Sourcegraph\|comparison" README.md` — zero hits. Only the pre-existing `## Explicit non-goals (vs. workgraph.ai)` table exists (README.md:270) |
| "README's own tool table was found stale once before" (brief's own claim) | **Confirmed, and still true today** | `README.md:16,237-240` lists exactly the same four tools as Vision 2.1's stale count — `workgraph_search` is missing from both the summary line (16) and the tool table (237-240) |
| Vision 2.1's proposed Phase 12 ("local-only analytics" / `workgraph stats`, closing the JetBrains-gap) is what actually shipped as Phase 12 | **No — a different Phase 12 shipped.** The real Phase 12 was grep-elimination (`workgraph_search`), not analytics/stats | `CROSS_REPO_ROADMAP.md:431`: `### Phase 12 — Grep-elimination...`. Vision 2.1's analytics idea (§6 Phase 12, `WorkGraph-Vision-2.1.md:361-374`) was never built under any phase number — the JetBrains-gap it targeted is **still open** |
| Investigation 037 (CODEOWNERS) is "genuinely new since Vision 2.0/2.1" | **Confirmed** | Investigation 037 dated 2026-08-01, ten days after Vision 2.1 (2026-07-25); not mentioned anywhere in that document |
| Package version still `0.8.0`, matching Vision 2.1's "as of package 0.8.0" framing | **Confirmed, unchanged** | `pyproject.toml:3` — no release has been cut since (the CHANGELOG/release-please tag gap documented repeatedly in `docs/BUILT.md`'s session log is unrelated to this investigation and untouched here) |

## Re-verified current state (not from Vision docs — from source)

- **MCP tool surface, 5 tools, all confirmed live in `mcp/server.py`**: `workgraph_context`, `workgraph_blast_radius`, `workgraph_coupled_repos`, `workgraph_affected_tests`, `workgraph_search`.
- **Phases 0–12 shipped** per `CROSS_REPO_ROADMAP.md`'s own phase headers (0, 1, 1.5, 2, 3, 4, 5, 6, 7, 8 [Surface A+B], 9, 10 [3 slices], 11, 12 all read `**shipped**`). The roadmap's own top-of-file status line ("Phases 0–9 shipped") is itself stale text, contradicted by its later phase headers — a small, separate drift, noted but not fixed here (out of this brief's scope; the brief asks for README/comparison drift, not a roadmap-header copyedit).
- **Investigation 037 (this session's prior turn)**: repo-level CODEOWNERS ownership annotation shipped on `workgraph_blast_radius`/`workgraph_coupled_repos` — `## Ownership (source=local_file)` section, ADR-0024 amended for the third provenance value. This directly changes the "ownership support" comparison cell against Sourcegraph 7.0 from "no answer" to "parity, not differentiation" — must be reported honestly as parity, per this brief's explicit instruction, not oversold.
- **R33/R34** (daemon restart resync signal; FAILED-job doctor visibility), both mitigated 2026-08-01 — internal reliability hardening, not comparison-table material against JetBrains/Sourcegraph (neither competitor's public materials discuss daemon-restart semantics at this granularity); noted here only as "shipped since Vision 2.1," not folded into the table.
- **Live Campaign Project fixture, queried directly** (daemon `cross_repo_edges` table, `Campaign Project` group, 2026-08-01): **1,284** live edges — `config_reference` 1,030, `shared_dependency` 234, `change_coupling` 20, **`contract_match` 0**. `datasources` 396 rows / `datasource_references` 2,030 rows. (These are point-in-time counts from a live, still-syncing daemon — cited as "current live fixture scale," not a frozen benchmark input.)

## Draft comparison table (README candidate — **not applied this session**)

Every cell below traces to either this brief's cited research (JetBrains/Sourcegraph URLs) or re-verified workgraph source above. Cells with no honest backing say **not measured**, not a number.

| Axis | JetBrains Context | Sourcegraph 7.0 | **workgraph** |
|---|---|---|---|
| Retrieval basis | Semantic index (embeddings) | Hybrid: deterministic Code Search + LLM-grounded Deep Search | **Deterministic only** — lexical + structural graph-distance fusion, no embeddings/LLM anywhere in-process (VISION.md Principle 4) |
| Deployment | Hosted backend + local CLI, `jbcontext login` | Sourcegraph Cloud or self-hosted enterprise | **Fully local daemon** — zero cloud, zero account after install |
| Pricing / access | GA (confirmed 2026-08-01); free *with* a JetBrains AI subscription | Enterprise licensing (Cloud or self-hosted) | **Apache-2.0, no subscription, no seat cost** |
| Multi-repo scope | Includes repos **not checked out locally** — real, structural advantage over workgraph | Full org index at cloud scale | **Only what's discoverable on disk** — a real, current gap, not hidden (see Non-goals/tradeoffs below) |
| Ownership / CODEOWNERS | Not confirmed in public materials researched | **Native**: `file:has.owner(...)`, `select:file.owners` | **Shipped 2026-08-01** (Investigation 037): repo-level default owner, `## Ownership` section on blast-radius/coupled-repos — **parity with Sourcegraph, not a differentiator; explicitly stated as such** |
| Agent actions | Read/retrieve only (confirmed from public materials) | Executes changes at scale (Agentic Batch Changes, self-hosted since Sourcegraph 7.5) | **Permanently read-only** (ADR-0020) — a stated trust/safety position, not a missing feature |
| Explainability | Semantic match — not independently traceable to a discrete fact | Search side traceable; Deep Search answers are LLM-mediated | **Every cross-repo edge carries `evidence`, `confidence`, `computed_at`, `generation`, and now `source=` provenance including the new `local_file` class** |
| Branch / environment correctness | Not mentioned in public materials researched | Not mentioned in public materials researched | **Shipped** (`environments`/`datasources`, ADR-0032 Surface A+B, fully closed — corrects Vision 2.1's stale "in progress") |
| Own published benchmark numbers | 68% fewer turns / 59% lower latency / 48% lower cost, self-published, 205 SWE-bench + 175 monorepo + 1,953 localization tasks | **Not measured** (no equivalent published benchmark found in this brief's research) | **Not measured** — no workgraph-side equivalent exists yet (see Benchmark design, below); do not imply parity with JetBrains's numbers |
| MCP tool surface size | Not directly comparable (different integration model) | Sourcegraph MCP server (verb set not itemized in this brief's research) | **5 tools** (`workgraph_context`, `workgraph_blast_radius`, `workgraph_coupled_repos`, `workgraph_affected_tests`, `workgraph_search`) — deliberately small regardless of workspace repo count |

## Benchmark methodology design (not built)

**Representative question set** — drawn from what `workgraph_blast_radius`/`workgraph_coupled_repos` already answer today on the real, live `Campaign Project` fixture (1,284 edges, 11 group members), not hypotheticals. Each mirrors a query already exercised by a real prior investigation on this exact fixture:

| # | Question | workgraph path (1 tool call) | Prior real fixture precedent |
|---|---|---|---|
| Q1 | "What breaks if I change `RecommendationApiFeignClient` in `campaign-dps`?" | `workgraph_blast_radius(repo="campaign-dps", symbol="RecommendationApiFeignClient")` — in-repo impact + cross-repo hops in one call | Investigation 007/019's own fixture query |
| Q2 | "What is `binder` coupled to, and why?" | `workgraph_coupled_repos(repo="binder")` — structured list with `evidence`/`confidence`/`edge_type` | Investigation 019's 978-edge (now 1,284-edge) live correlation |
| Q3 | "Is there a shared Mongo/Kafka datasource coupling two repos across different environment branches?" | Same two tools' `## Shared-datasource hops` section — `ENV-PAIRED` vs `SHARED RESOURCE` | Investigations 013/014/015's real 4-worktree fixture |
| Q4 | "Who owns `campaign-dps`/`binder` for this cross-repo relationship?" | Same two tools' new `## Ownership` section | Investigation 037 (this session's prior turn) — though real signal there was zero live CODEOWNERS content in Campaign repos, so Q4 would currently answer `(no CODEOWNERS found)` on this exact fixture, honestly |

**What's deterministically countable right now, no live run needed** (structural facts about tool-call shape, reasoned from re-verified source, not measured from a transcript):

- **Reachability**: Q1–Q3 have no equivalent single-repo tool at all — a per-repo CodeGraph/Graphify instance scoped to `campaign-dps` alone cannot answer "what happens in `binder`," structurally, regardless of how many turns an agent spends. This is a **binary reachable/unreachable fact**, not a percentage, and is fine to state now.
- **Tool-call count, workgraph path**: exactly 1 per question (Q1–Q4 above), each already implemented and tested.
- **Tool-call count, no-workgraph path**: not a fixed number — depends entirely on whether the agent even knows to look in another repo, which single-repo tools give it no signal to do. Honest framing: "0 (unreachable)" is more accurate than any positive integer guess.
- **Evidence-field presence**: workgraph responses carry `evidence`/`confidence`/`computed_at`/`generation`/`source=` on every cross-repo claim (confirmed from `CrossRepoEdge`/`blast_radius.py` source); this is a structural, checkable fact about the response shape, not a measurement.

**What genuinely requires a real, future live-agent run (explicitly out of scope this session)**:

- Actual latency, actual token/cost counts, actual turn counts on real ambiguous natural-language prompts — the exact metrics JetBrains's post reports. Fabricating a percentage here (the brief explicitly warns against this) would be indistinguishable from marketing copy and is refused.
- A real two-session comparison (same prompt, same live Campaign workspace, `workgraph` MCP registered vs. not) run through an actual coding agent, with transcripts kept the same honest way `docs/BUILT.md` keeps every other investigation's evidence.

**A real, current blocker on ever running that live comparison locally-instrumented**: Vision 2.1's original Phase 12 plan (`workgraph stats` — local query/job history analytics, explicitly designed to be "the mechanism for producing WorkGraph's own version of JetBrains's '68% fewer turns' claim") was **never built** — the Phase 12 that actually shipped was grep-elimination instead (confirmed above). Without it, even a live two-session run would need external, ad hoc instrumentation (manually counting tool calls from a transcript) rather than workgraph's own local job history — worth naming as a real, current gap rather than silently assuming the measurement infrastructure already exists.

## Recommendation

1. **Apply the draft comparison table to README in a follow-up session**, once reviewed — this session does not land it, per explicit scope.
2. **Do not build a benchmark harness this session.** The structural (reachability, tool-call-count, evidence-field) claims above are safe to publish now, exactly as stated, with no live run required. The quantified (latency/cost/turns) claims are not safe to publish until a real live-agent run exists — recommend that as a distinct, later, explicitly-scoped session, not bundled into "apply the comparison table."
3. **Correct `WorkGraph-Vision-2.1.md`'s two stale claims (tool count, Surface B status) in a future light-touch edit** — flagged here, not fixed in this session (Vision 2.1 is not `VISION.md`, so editing it doesn't require an ADR, but this brief's explicit step list didn't ask for it, so it's named as a recommendation rather than done).
4. **Fix README's tool table to include `workgraph_search`** — a second, independent staleness finding (this brief's own suspicion, confirmed true again) with no dependency on the comparison-table work; worth its own small follow-up regardless of Phase 13's timeline.
5. **Revisit Vision 2.1's abandoned Phase 12 analytics idea** as a prerequisite for ever measuring the quantified claims locally — an open question for a human to schedule, not resolved here.

## Explicit non-goals (this session)

- No benchmark harness code, no `workgraph stats` implementation.
- No fabricated or estimated percentage-improvement numbers — every quantified claim in the draft table above is either JetBrains's own cited figure (correctly attributed to them, not claimed for workgraph) or explicitly marked "not measured."
- No `VISION.md` edit (frozen, untouched, per explicit instruction).
- No README edit lands this session — the comparison table above is a draft for future review.
- No `WorkGraph-Vision-2.1.md` edit this session (named as a recommendation only, item 3 above).
