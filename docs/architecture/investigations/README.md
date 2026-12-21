# Investigations

An investigation records what was measured or reproduced before a decision:
the evidence, the options and a recommendation. The decision itself is an
[ADR](../adr/README.md). Until ADR-0105 these lived beside the scaffold
decisions in `docs/decisions/`; old links to those pages redirect to their new place.

| Investigation | Finding |
|---------------|---------|
| [Investigation 001](investigation-001-hooks-and-idempotency.md) | Hooks/idempotency findings |
| [Investigation 002](investigation-002-incremental-scoping.md) | File-scoped incremental cost (codegraph / graphify) |
| [Investigation 003](investigation-003-storage-formats-and-query-surfaces.md) | Storage formats & query surfaces (pre–Graph Query Layer) |
| [Investigation 004](investigation-004-graphify-global-merge-quality.md) | Graphify merge quality & manual cross-repo map (Phase 0; neg + pos Spike B) |
| [Investigation 005](investigation-005-phase15-walking-skeleton.md) | Phase 1.5 walking skeleton on Campaign fixture (lexical ranking gaps) |
| [Investigation 006](investigation-006-phase5a-edge-aware-ranking.md) | Phase 5a edge-aware ranking on Campaign fixture (before/after) |
| [Investigation 007](investigation-007-phase5b-blast-radius.md) | Phase 5b blast-radius + 5-member fixture + ADR-0024 |
| [Investigation 008](investigation-008-readme-walkthrough.md) | Phase 6 README walkthrough on Campaign + hardening |
| [Investigation 009](investigation-009-real-usage-validation.md) | Real-usage audit: 0 workgraph MCP calls in session history |
| [Investigation 010](investigation-010-same-origin-worktree-group-pollution.md) | Same-origin sibling worktrees: parent_dir suggest + correlate edges; nested `.git` not registered |
| [Investigation 011](investigation-011-context-assembly-correctness.md) | Context-assembly: silent budget/dedup/alpha-tie-break; partial-group STALE gap; stale blast payloads — **confirmed; fixed by ADR-0030** |
| [Investigation 012](investigation-012-multi-worktree-correctness.md) | Multi-worktree real-usage verify (3-way Campaign) + freshness explainability gap — **confirmed; fixed by ADR-0031** |
| [Investigation 013](investigation-013-datasource-identity-collision.md) | ADR-0032 `datasources.identity_key` collision risk (name-only vs. cluster/database-qualified) — **confirmed; ADR-0032 amended in place** |
| [Investigation 014](investigation-014-environment-datasource-blast-radius-e2e.md) | ADR-0032 Surface B end-to-end on real 4-worktree Campaign fixture |
| [Investigation 015](investigation-015-datasource-hop-ranking.md) | Datasource hop in `workgraph_context` ranking — recommendation shipped |
| [Investigation 016](investigation-016-runtime-population-gap.md) | Live Campaign/daemon DB population gap — split-brain data_dir; daemon `repo_groups=0` |
| [Investigation 017](investigation-017-reconcile-campaign-mcp-data-dir.md) | Reconcile Campaign MCP onto live daemon DB — Steps 1–3 done; Step 4 blocked on human config apply |
| [Investigation 018](investigation-018-launchd-test-flake-root-cause.md) | Root cause of the `test_daemon_install_start_status_matches_launchctl` flake — `launch_agent_loaded()` race after `bootout`; test reuses live production LaunchAgent label |
| [Investigation 019](investigation-019-campaign-mcp-reconcile-resume.md) | Resume Investigation 017 Step 4 — Campaign MCP config applied, group accepted, correlate produced 978 live `cross_repo_edges` on the daemon DB |
| [Investigation 020](investigation-020-graphify-ast-only-extract.md) | Graphify AST-only extract for `repo.sync` — no literal flag exists; `ensure_indexed`'s first-index path switched from `extract` to `update` (already AST-only), fixing the oneapp doc-file/no-LLM-key hard failure |
| [Investigation 021](investigation-021-edge-aligns-fallback-spurious-boost.md) | `edge_aligns`' `_edge_tokens` fallback confirmed to spuriously boost unrelated snippets (real fixture + real `build_context()` call); investigation only, concrete recommendation given, no fix applied |
| [Investigation 022](investigation-022-datasource-scanner-key-pattern-gap.md) | Why `datasources`/`datasource_references` is still 0 on real Campaign config — same-file co-occurrence genuinely holds in real files (Kafka + Mongo); the scanner's key-suffix regexes don't match this codebase's actual naming conventions. Concrete, narrow fix recommended, not implemented |
| [Investigation 023](investigation-023-structural-edge-self-align.md) | `structural_edge_snippets` self-referential `edge_aligns` confirmed to inject topically irrelevant `cross_repo_edge` snippets into `workgraph_context` (real fixture + real `build_context()`); recommendation shipped as R22 |
| [Investigation 024](investigation-024-adoption-revalidation-post-inv019.md) | Real-usage re-validation after Investigation 019 — root workspace still untested; member-repo session had no `workgraph` registered |
| [Investigation 025](investigation-025-production-install-mechanism.md) | Production install mechanism for bare `workgraph` in generated `mcp.json` — findings only; decision left open |
| [Investigation 026](investigation-026-protobuf-grpc-contract-match-feasibility.md) | protobuf/gRPC `contract_match` feasibility — 0 signal in Campaign; defer indefinitely |
| [Investigation 027](investigation-027-live-repo-groups-empty-regression.md) | Live `repo_groups=0` regression — root-caused to uninstall→install data loss; recovery proposed not applied |
| [Investigation 028](investigation-028-exception-handling-audit.md) | Exception-handling audit — known `except Exception` sites correct; R26 reconcile publish gap found |
| [Investigation 029](investigation-029-terraform-module-block-feasibility.md) | Terraform `module` block feasibility — 0 `*.tf` in live universe; defer indefinitely |
| [Investigation 030](investigation-030-phase-11-engineering-memory-design.md) | Phase 11 engineering-memory design — build it (self-dev value); `docs`/`local_file`; amend ADR-0030 |
| [Investigation 031](investigation-031-phase-12-search-design.md) | Phase 12 `workgraph_search` design — adoption gap not-yet-fixed; design complete; sequence routing fix before implement |
| [Investigation 032](investigation-032-phase-12-grep-elimination-implementation.md) | Phase 12 grep-elimination implementation — `workgraph_search` shipped; global MCP cleared; Grep/shell lockout |
