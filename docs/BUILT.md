# What is built

Living snapshot of workgraph capabilities. Agents update this file when a turn
changes shipped behavior, decisions, investigations, or milestone status.
Humans can treat it as the short answer to “what works today?”

| Field | Value |
|-------|-------|
| Package version | **0.8.0** (see `README.md` / packaging) |
| Last material update | 2026-07-24 |
| Source of truth for releases | [`CHANGELOG.md`](../CHANGELOG.md) |
| Source of truth for sequencing | [`architecture/MILESTONES.md`](architecture/MILESTONES.md) |

---

## Current snapshot

### Shipped (usable)

| Area | What you get |
|------|----------------|
| **M1 scaffold** | Python 3.12+, uv, Ruff/Black/MyPy/Pytest, MkDocs, CI, Release Please, governance |
| **M2a core** | DI, config (TOML + `${workspaceFolder}`/`${configDir}`/`${env:NAME}` path expansion; file-relative paths), logging, in-process event bus, plugin host protocol, platform, SQLite jobs + migrations, scheduler, worker pool |
| **M3 discovery** | Root scan, SQLite repo registry, FS-primary `.git` watch (`HEAD` / `refs/**`; `index` observe-only), debounce + mutual exclusion (`RepoWorkScheduler`). ADR-0017 |
| **M3.1 CodeGraph plugin** | Detect `.codegraph/`, `init`/`sync` via CLI, timeouts, Event Bus outcomes. Decision 018 |
| **M3.2 Graphify plugin** | `extract` / SHA-gated `update` / skip, `plugin_sync_state`. Decision 019 |
| **M3.3 job wiring** | `repo.sync` → enabled plugins sequentially; fingerprint-keyed sync state (migration 4). Decision 020 |
| **M3.4 watch MVP** | `workgraph watch` / `--once`: discovery + git watch + scheduler + workers. Decision 021 |
| **M4a daemon (macOS)** | Per-data-dir flock + pidfile, LaunchAgent (`com.workgraph.watch`), Unix socket NDJSON `ping`, `workgraph daemon install` (plist only) / `start` (bootstrap|kickstart) / `stop` (**bootout**, KeepAlive-safe) / `status` (`not_running`\|`running`\|`stale` + `installed`/`loaded`/`data_dir_exists`) / `uninstall` (plist **and** data/logs/runtime; idempotent “already uninstalled”). Decision 022 / ADR-0018 |
| **FS sync pipeline (fix)** | Empty `discovery.roots` now still uses `WatchdogGitStateWatch` (was incorrectly `ManualGitStateWatch`). Stage logs: `WATCH_REGISTERED` / `GIT_EVENT` / `REPO_CHANGED` / `SYNC_*` / `PLUGIN_*`. Commits trigger sync; worktree edits / `git add` do not (ADR-0017). |
| **Production hardening** | Ignore git `*.lock` FS events; exponential job retry backoff; plugin/callback exception isolation; skip identical re-watches on rescan; production multi-repo E2E. |
| **Phase 1 repo groups** | Migration 5: `repo_groups` / `repo_group_members`. CLI: `workgraph repos group create\|add\|list\|suggest\|accept --confirm`. Suggestions (parent dir / remote namespace / `same_origin_worktrees`) never auto-create; same-origin siblings omitted from generic heuristics (ADR-0029). |
| **Phase 1.5 MCP skeleton** | First MCP surface: `workgraph_context` + CLI fan-out + per-repo `as of` / STALE (Investigation 005). Later phases added blast/coupled/affected-tests on the same server. |
| **Phase 2 cross-repo edges** | Migration 6: `cross_repo_edges`. `graph.correlate` job + `CorrelateHandler`; manifest `shared_dependency` + config `config_reference` (exact member-name tokens). CLI: `workgraph graph deps [--group] [--json] [--refresh]`. Same-origin member pairs skipped by default (ADR-0029). Campaign audit: 35 shared + 34 config (incl. `supported.clients=binder`). |
| **Phase 3 contract_match** | OpenAPI `paths:` scan + CodeGraph call-site discovery ([ADR-0023](architecture/adr/0023-contract-match-via-codegraph.md)); `confidence=0.85`. Campaign dps↔binder route precision **100%** on empty expected set (no OpenAPI in either repo). |
| **Phase 4 change_coupling** | Decision 025 scoring (180d lookback, 24h proximity, harmonic coverage rates); `workgraph graph coupling`; evidence cites SHAs. |
| **Phase 5a edge-aware context** | Decision 026: 1-hop prune + `lexical + TYPE_WEIGHT×confidence` fusion + structural `cross_repo_edge` snippets inside `workgraph_context` (same MCP surface). Investigation 006. |
| **Phase 5b blast + PluginHost verbs** | MCP `workgraph_blast_radius` / `workgraph_coupled_repos`; CLI `graph blast-radius`; ADR-0024 query verbs; `source=cli` vs `source=edge_store` provenance. Investigation 007 (5-member Campaign). |
| **Phase 6 hardening + positioning** | README fresh-machine walkthrough (discover → group → correlate → CLI + MCP); ADR-0020 non-goals table verbatim in README; process-boundary group restart test; clean `ToolNotFoundError` on `watch`; Investigation 008. |
| **Phase 7 branch/commit honesty** | ADR-0025: single live `cross_repo_edges` snapshot + explicit `member HEADs` line in `workgraph_context`; foreign `built_at_commit` rejected; in-place checkout tests. Hardening: ADR-0029 same-origin worktree suggest/correlate skip; ADR-0030 assembly honesty (budget/dedup/fairness; full-group freshness; warn-loud stale blast); ADR-0031 worktree ancestry for shared-object-store stamps. |
| **Phase 8 schema + atomicity + Surface A generation pinning (ADR-0032; Surface B environments/datasources CLI/MCP surface not built yet)** | Migration 7: `generation` column on `repo_groups` + `cross_repo_edges`; `CrossRepoEdgeStore.replace_group_edges` publishes atomically (`Database.transaction()`) — verified with a real cross-connection concurrency test, not just sequential coverage. Migration 8: `environments` / `environment_members` (branch-pinned, no scanner/CLI yet). Migration 9: `datasources` / `datasource_references` (`identity_key` per Investigation 013 + two addenda). Surface A **fully closed**: `workgraph_blast_radius`, `workgraph_coupled_repos` (wrap in `mcp/server.py`), and `workgraph_context` (wrap inside `build_context`'s own `_open_stores` db — verified empirically that a multi-second held-open WAL read does not block a concurrent `correlate_group` COMMIT) each pin every DB read in the call to one snapshot via `Database.read_transaction()`; each proven with a real race test in `tests/test_generation_pinning.py`. `workgraph_coupled_repos` also gained an `edges_snapshot_line` it previously lacked. `workgraph_affected_tests` needs no pinning — reads no `cross_repo_edges` (resolved N/A). Remaining Phase 8 work is Surface B only. |
| **Phase 9 affected tests** | MCP `workgraph_affected_tests(repo, symbol)` — CodeGraph `impact` + test classification; `source=cli`; does not run tests (ADR-0027). |
| **Freshness defense** | `probe_freshness` ignores Graphify stamps that are not commits in the probed repo (Investigation 009) **and** stamps that exist but are not ancestors of this worktree’s HEAD (Investigation 012 / ADR-0031). |
| **Adoption registration** | ADR-0028: multi-repo product configs = sole `workgraph mcp`; **this checkout** = CodeGraph MCP + Graphify CLI first until self-host (`.cursor/rules/provider-first-dev.mdc`). |

### Explicitly out of scope (not a backlog)

| Area | Notes |
|------|--------|
| systemd / Windows Service | Out of M4a |
| General RPC / multi-user daemon | Non-goal for current surface |
| Sync on uncommitted worktree edits | Intentionally out of scope (ADR-0017); only `HEAD` / `refs/**` |
| Storing CodeGraph/Graphify graphs in workgraph SQLite | Forbidden by ARCHITECTURE §6.9 |
| Embeddings / LLM ranking or inference in workgraph | Permanent non-goal (VISION.md Principle 4; Decision 024) |
| Ticket/chat/incident connectors; agents that take action | Permanent non-goals vs. workgraph.ai (ADR-0020) |
| Git hook fast-path | Not part of shipped M4a; FS-primary remains correctness path (ADR-0017) |

### Investigations (findings only — no product feature)

| ID | Topic | Outcome (one line) |
|----|-------|--------------------|
| [001](decisions/investigation-001-hooks-and-idempotency.md) | Hooks, idempotency, DB write paths | Hook semantics + multi-writer DB footgun documented |
| [002](decisions/investigation-002-incremental-scoping.md) | File-scoped incremental cost | codegraph sync incremental; graphify `update` full AST |
| [003](decisions/investigation-003-storage-formats-and-query-surfaces.md) | Storage formats & query APIs | Prefer CodeGraph/Graphify query CLIs over parsing `.db` / inventing schema |
| [004](decisions/investigation-004-graphify-global-merge-quality.md) | Graphify merge + manual cross-repo map | `merge-graphs` = namespaced union (0 cross edges); **neg** `workgraph`↔`campaign-dps` empty; **pos** Campaign siblings have shared Boot/`com.dt.*`, Feign/URL/stream client edges |
| [005](decisions/investigation-005-phase15-walking-skeleton.md) | Phase 1.5 Campaign fixture session | Feign→datasnack hit; binder noise ranked first; `supported.clients=binder` missed; binder STALE stamped correctly; datasnack empty = stub repo (not index failure) |
| [006](decisions/investigation-006-phase5a-edge-aware-ranking.md) | Phase 5a Campaign before/after | campaign-dps first; `supported.clients` via structural edges; fan-out 3→3 live (5→3 in unit test); datasnack stub unchanged |
| [007](decisions/investigation-007-phase5b-blast-radius.md) | Phase 5b blast + 5-member fixture | FeignClient impact + edge hops; prune 5→2 on datasnack seed; ADR-0024 verbs |
| [008](decisions/investigation-008-readme-walkthrough.md) | Phase 6 README walkthrough | Campaign fresh sequence works; missing-tool CLI clean; process restart test |
| [009](decisions/investigation-009-real-usage-validation.md) | Real-usage MCP audit | 0 `workgraph_*` MCP calls across session transcripts; agents used `codegraph_explore`; vision not dogfooded — **fix shape chosen: ADR-0028 registration** |
| [010](decisions/investigation-010-same-origin-worktree-group-pollution.md) | Same-origin worktree group pollution | Confirmed; fixed by ADR-0029 (suggest kind + correlate skip); nested `.git` under member still not registered (out of scope) |
| [011](decisions/investigation-011-context-assembly-correctness.md) | Context-assembly correctness | Confirmed; fixed by ADR-0030 (budget/dedup/fairness merge; full-group freshness; warn-loud stale blast) |
| [012](decisions/investigation-012-multi-worktree-correctness.md) | Multi-worktree real usage + freshness wording | Part 1 confirmed ADR-0025/0029/0030 on 3-way Campaign; Part 2 ancestry wording fixed by ADR-0031 |
| [013](decisions/investigation-013-datasource-identity-collision.md) | ADR-0032 `datasources.identity_key` collision risk + host-list normalization | Confirmed name-only identity collides unrelated services; qualified key fixes it. Addendum: `urlparse().hostname`-based host normalization was order-dependent and broke on Kafka's bare authority shape — fixed (sort+dedupe); partial-host-subset mismatch left as a documented limitation. ADR-0032 amended directly both times |

### EM whiteboard traceability (addressed items)

| EM whiteboard item | Status | Where |
|----|--------|-------|
| 0.1 — Worktree issues | Closed (honesty + checkout tests + same-origin skip + ancestry wording) | Phase 7 / ADR-0025 / ADR-0029 / ADR-0031 |
| 1 — Staleness/freshness automation | Shipped; `6544e11` stamp bug fixed; sibling-tip wording fixed | § freshness defense |
| 2 — Test suite integration | In-repo recommendations shipped | Phase 9 / ADR-0027 |
| Real-world adoption | Multi-repo: sole workgraph; this checkout: provider-first | ADR-0028 |
| `ARCHITECTURE.md` §6.8 drift | Fixed (ADR-0024 Resolution) | ARCHITECTURE.md |

### Operator surface (today)

```text
workgraph watch [--once] [--log-level …]
workgraph daemon install|uninstall|start|stop|status   # macOS LaunchAgent path
workgraph repos group create|add|list|suggest|accept   # Phase 1 groups
workgraph mcp [--config …]                             # context + blast + coupled + affected-tests
workgraph graph deps [--group <name>] [--json] [--refresh]  # Phase 2–4 edges
workgraph graph coupling [--group] [--json] [--refresh] [--window Nd]  # Phase 4
workgraph graph blast-radius <repo>:<symbol> [--group] [--json]  # Phase 5b
```

Requires `codegraph` and `graphify` on `PATH` for real plugin syncs (daemon config pins absolute binaries).

---

## Session log

Newest first. One line per material agent turn (or human edit of this file).

- **2026-07-24** — Closed ADR-0032 Surface A by propagating generation pinning to `workgraph_context` (`mcp/context.py::build_context`). Before choosing mechanism (a), empirically timed a concurrent `correlate_group` COMMIT under a multi-second held-open `read_transaction()`: writer finished in tens of ms (WAL writers append without waiting on readers; checkpoint deferral is real but acceptable vs. default `rescan_seconds=300`) — so (a) holds for the longer multi-repo subprocess fan-out, no fall-back to (b). Wrap lives inside `build_context` (opens its own db via `_open_stores`) rather than refactoring to the `mcp/server.py` hand-off pattern used by blast_radius/coupled_repos. Also passes `generation=` into `edges_snapshot_line`. Proven with `tests/test_generation_pinning.py::test_context_generation_pinning_survives_mid_call_publish` (3-member Campaign-style fixture, slow fake runner, real mid-hold correlate, asserts snapshot line + prune-scoped repos stay on gen 1, and that the writer finished before the reader resumed). ADR-0032 / CROSS_REPO_ROADMAP / BUILT updated: Surface A fully closed; only Surface B remains in Phase 8. Full suite: 263 passed, 1 pre-existing unrelated failure (`test_daemon_status.py::test_daemon_install_start_status_matches_launchctl`).
- **2026-07-24** — Propagated ADR-0032 generation pinning past the `workgraph_blast_radius` slice, verifying each claim from source before writing code rather than repeating the pattern blindly. `workgraph_coupled_repos` (`graph/blast_radius.py::build_coupled_repos`, `mcp/server.py`): confirmed it previously called `edges_snapshot_line` nowhere and had no torn-read risk yet (only one `cross_repo_edges` read); so the change was two parts together, not a bare wrap — (a) added an `edges_snapshot_line` (computed_at + generation + member HEADs) bringing it to `blast_radius`'s honesty standard, which is itself a *second* `cross_repo_edges` read (`latest_computed_at`); (b) wrapped the whole tool body in `db.read_transaction()` so the two reads can't straddle a mid-call `correlate_group` publish. `member_heads` probes every neighbor with an edge to the seed (not just the seed) — reasoned that `src_ref`/`dst_ref` pin neighbor-repo commits, so neighbor staleness is honesty-relevant here too, the same logic `blast_radius` already applies to its hops. Proven with a real race test mirroring the existing pattern: `tests/test_generation_pinning.py::test_coupled_repos_generation_pinning_survives_mid_call_publish`. `workgraph_affected_tests`: verified from source (`graph/affected_tests.py`, `mcp/server.py`) that `build_affected_tests` takes no `edges_store` and reads no `cross_repo_edges` at all (the MCP tool already discards its edges handle as `_edges`) — resolved N/A in ADR-0032 rather than left as a vague "not yet propagated" line, revisit only if it later gains a real cross-repo read (e.g. Surface B's datasource-hop traversal). `workgraph_context` untouched, exactly as ADR-0032 already flagged (multi-repo subprocess fan-out deserves its own pass). ADR-0032 amended in place (Surface A point 3 + Consequences); `CROSS_REPO_ROADMAP.md` Phase 8 row updated. Full suite: 262 passed, 1 pre-existing unrelated failure (`test_daemon_status.py::test_daemon_install_start_status_matches_launchctl`, the same real-launchd flake noted 2026-07-23).
- **2026-07-24** — Verified (not assumed) the Surface A atomicity claim from the prior turn: re-read `Database.transaction()`/`replace_group_edges` from disk, then proved cross-connection torn-read prevention with an actual concurrency test (`threading.Event`-paused writer thread vs. a separate reader connection) — `tests/test_generation_publish.py::test_transaction_prevents_torn_read_across_connections`. A manual negative-control probe using the pre-Phase-8 per-statement-commit style confirmed the same test setup *does* catch a torn read when the fix is absent. Resolved "generation pinning" (ADR-0032 point 3) by choosing mechanism (a) — `Database.read_transaction()` (explicit `BEGIN…COMMIT`, WAL snapshot isolation, verified empirically) over mechanism (b) (read-compare-warn) — and implemented it for `workgraph_blast_radius` only, the narrowest slice; `edges_snapshot_line` gained an optional `generation` param (backward compatible). Proven with a real race test: `tests/test_generation_pinning.py`. `workgraph_context`/`workgraph_coupled_repos`/`workgraph_affected_tests` explicitly not propagated this turn (flagged as follow-up, not silently skipped — `workgraph_context`'s multi-repo subprocess fan-out needs its own pass). Also fixed two more `datasources.identity_key` host-normalization gaps found via a companion check to Investigation 013: host-list order independence + Kafka's bare-authority shape (sort+dedupe fix), and a bracketed-IPv6 literal bug (`[::1]:27017` truncating to `'['`, a false-positive collision risk — fixed, not just documented, unlike the accepted partial-host-subset limitation). ADR-0032 amended in place three more times (mechanism resolution, IPv6 fix, atomicity verification note); no new ADR.
- **2026-07-23** — Phase 8 schema (ADR-0032), first implementation slice — migrations only, no CLI/MCP surface: migration 7 adds `generation` to `repo_groups`/`cross_repo_edges` and `CrossRepoEdgeStore.replace_group_edges` now publishes atomically via a new `Database.transaction()` (generation bump + delete + inserts in one commit, closing ADR-0025 point 3's reactive-STALE gap); migration 8 adds `environments`/`environment_members` (branch-pinned); migration 9 adds `datasources`/`datasource_references` (`identity_key` per Investigation 013, incl. its addendum fix). `CrossRepoEdge`/`RepoGroup` dataclasses gained a `generation` field (default 0, all existing construction sites unaffected). Tests: `tests/test_phase8_schema.py` (schema/constraints), `tests/test_generation_publish.py` (atomic publish + `correlate_group`/`list_for_group` wiring). Full suite: 259 passed, 1 pre-existing unrelated failure (`test_daemon_status.py::test_daemon_install_start_status_matches_launchctl`, confirmed failing on `main` before this change too — real-launchd flake). CLI (`repos environment suggest/add`) and datasource blast-radius traversal are explicit follow-up, not built this turn.
- **2026-07-23** — Investigation 013 addendum: `identity_key`'s `normalized_host` used `urlparse(uri).hostname`, which only captures the **first** host of a multi-host replica-set/Kafka authority and mis-parses Kafka's bare `bootstrap.servers` value entirely. Fixed to split-on-comma + sort + dedupe (order-independent; covers Kafka's no-scheme shape with no special case). Partial-vs-full host-subset mismatch is left as a documented limitation (false-negative direction, same posture as ADR-0032's cross-environment annotate-not-suppress choice); real fix (`replicaSet=` cluster identity) flagged for the scanner implementation. ADR-0032 amended again in place.
- **2026-07-23** — Investigation 013: probed whether ADR-0032's `datasources.identity_key` should be name-only or cluster/database-qualified, *before* writing any schema. Synthetic fixture confirmed name-only collides two unrelated services sharing a common collection name (`users`) on different clusters — same failure class ADR-0029 fixed for repo-name tokens — while a qualified key (`host/database::name`) avoids that collision and still correctly unifies a genuinely shared cluster. ADR-0032 amended in place with the resolved `identity_key` definition (no superseding ADR — no code had shipped).
- **2026-07-23** — ADR-0032 (Phase 8, **proposed — no code yet**): environment-aware snapshot isolation (supersedes ADR-0025 with a `generation` counter + atomic `cross_repo_edges` publish) and typed `datasources`/`datasource_references` nodes for cross-repo blast radius through a shared resource (amends ADR-0020's service/deploy-level non-goals row, one row only). Updated `docs/architecture/adr/README.md`, ADR-0025's status line, ADR-0020's Consequences, and `CROSS_REPO_ROADMAP.md` (new Phase 8) to point at it.
- **2026-07-23** — `docs/architecture/WORKTREE.md` §11/§13 updated: the "branch-dimensioned `cross_repo_edges` store — Rejected" row now clarifies it's the *versioned/historical* shape that stays rejected, citing ADR-0032 for the generation/atomicity refinement, so the doc no longer reads as contradicting ADR-0032.
- **2026-07-23** — Added `docs/architecture/WORKTREE.md` porting guide (diagrams for path/commondir, suggest, correlate skip, freshness ancestry) for Campaign AI DLC.
- **2026-07-23** — ADR-0031: worktree freshness ancestry — shared-object-store non-ancestor Graphify stamps treated as foreign (Investigation 012 Part 2); Part 1 confirmed 3-way Campaign same-origin + coalesce isolation.
- **2026-07-23** — ADR-0030: context-assembly honesty (Investigation 011 H1–H5) — budget omission, also_matched_in, fairness-floor merge, full-group freshness, warn-loud stale blast/affected-tests.
- **2026-07-23** — Investigation 011: context-assembly can silently truncate/dedupe/alpha-bias under budget; pruned-member STALE gap; stale blast still ships impact JSON (findings only).
- **2026-07-23** — Stop hook no longer follow-ups for pytest confirm or commit subjects; checklist requires both in the same task reply (BUILT missing still nudges).
- **2026-07-23** — ADR-0029: fix worktree `read_origin_url` via `commondir`; `same_origin_worktrees` suggest kind; correlate skips same-origin edges by default with CLI/MCP note (Investigation 010).
- **2026-07-23** — Investigation 010: Campaign sole-workgraph MCP OK; parent_dir suggest + correlate produce same-origin worktree edges; nested `.git` under member not discovered.
- **2026-07-22** — Removed unimplemented deferred backlog from docs (Phase 8/9b, EM ③, M4b task lists); withdrew ADR-0026 and Decision 027; ADR-0027 scoped to shipped affected tests.
- **2026-07-22** — ADR-0028 amended: this checkout is CodeGraph+Graphify-first until self-host; multi-repo product configs stay sole-workgraph; provider-first Cursor rule.
- **2026-07-22** — Doc↔code sync: sole `.cursor/mcp.json` workgraph (ADR-0028); ROADMAP/LAYOUT/index/architecture README aligned to Phases 0–7 + 9a.
- **2026-07-22** — Phase 7 marked shipped; Phase 9a `workgraph_affected_tests` MCP; Phase 8/9b deferred with EM ⓪/④; ADR-0027 litmus (no CodeGraph test kind).
- **2026-07-22** — Close EM gaps: ARCHITECTURE §6.8↔ADR-0024; freshness rejects foreign `built_at_commit`; ADR-0025 Phase 7 honesty + branch-switch tests; ADRs 0026–0028 + Decision 027; Phases 8–9 roadmap only.
- **2026-07-21** — Config path placeholders (`${workspaceFolder}`, `${configDir}`, `${env:NAME}`) + file-relative resolution; dogfood `.workgraph.toml` and `.cursor/mcp.json` register `workgraph mcp` (not CodeGraph alone).
- **2026-07-19** — Investigation 009: session MCP history shows 0 `workgraph_*` calls vs 25 `codegraph_explore`; vision not holding in practice (registration/dogfood gap, not ranking).
- **2026-07-19** — Fix ToolNotFoundError test gap: shared `helpers_tools` skip markers; guard `test_status_cli_finds_running_daemon_despite_cwd_toml`; RISKS R16.
- **2026-07-19** — Phase 6: README walkthrough + ADR-0020 non-goals; Investigation 008 on Campaign; process-boundary group restart test; clean watch ToolNotFoundError; cross-repo track fully shipped.
- **2026-07-19** — Phase 5b: blast-radius + coupled-repos MCP/CLI; ADR-0024 PluginHost query verbs; Campaign group→5 members; `source=cli`/`edge_store` provenance; Investigation 007.
- **2026-07-19** — Phase 5a: Decision 026 edge-aware ranking + 1-hop fan-out prune in `workgraph_context`; Investigation 006 closes 005 ranking misses on Campaign fixture.
- **2026-07-19** — Phase 4: Decision 025 change-coupling scoring; `change_coupling` edges + `workgraph graph coupling`; Campaign positive / workgraph↔dps negative validated.
- **2026-07-19** — Phase 3: ADR-0023 CodeGraph call-site discovery; OpenAPI paths scan; `contract_match` @0.85; Campaign dps↔binder precision 100% (0/0 route edges).
- **2026-07-18** — Phase 2: migration 6 `cross_repo_edges`, `graph.correlate`, manifest+config parsers, `workgraph graph deps`; Campaign audit 35+34 edges; datasnack empty diagnosed as stub.
- **2026-07-18** — Phase 1.5: `workgraph mcp` + `workgraph_context` (CLI fan-out, lexical merge, freshness); Campaign fixture mcp.json; Investigation 005 ranking gaps; always-apply no-auto-commit/push rule.
- **2026-07-18** — Phase 1 repo groups: migration 5, `RepoGroupStore`, CLI create/add/list/suggest/accept(--confirm); suggestions never silent-write; groups survive container restart.
- **2026-07-18** — ADR-0020 Resolution: product name is `workgraph` (selection outside this repo’s decision process); BUILT snapshot drops “name not chosen”.
- **2026-07-18** — Completed incomplete package rename: `src/devgraph` → `src/workgraph` (matches `pyproject.toml`); fixed stale `src/devgraph` path in stop hook; e2e CLI invoke via `python -m workgraph`.
- **2026-07-18** — E2E-reviewed daemon install↔uninstall; status reports `data_dir_exists` + clean detail; always-apply end-of-turn checklist + stop hook (docs/tests/commit subject).
- **2026-07-18** — `daemon uninstall` now removes LaunchAgent **and** platform data/log/runtime dirs (full system cleanup), not plist-only.
- **2026-07-18** — Phase 0 close-out: Spike B positive control (Campaign siblings) in Investigation 004; ADR-0021 parsing boundary; ADR-0022 PluginHost query-verb deferral; Phase 1.5 freshness (`as of <sha>`); two-tier decision-log convention. No Phase 1+ code.
- **2026-07-18** — Vision reconciliation: Decision 024 freezes `VISION.md`; wording fixes in ARCHITECTURE/README/ROADMAP/GLOSSARY/ADR-0010/CROSS_REPO; confirmed no LLM/embeddings/outbound HTTP in `src/`; documented plugin-host query-verb gap. No Phase 1+ code.
- **2026-07-18** — Phase 0 cross-repo: Investigation 004 (Graphify `merge-graphs` = naive union; empty fixture-pair coupling map); ADR-0020 + Decision 023 (pivot + non-goals + name candidates); CROSS_REPO_ROADMAP status updated. No Phase 1+ implementation.
- **2026-07-17** — Production hardening: ignore git `*.lock` FS events; exponential retry backoff; isolate plugin/callback exceptions; skip identical re-watches on rescan; production multi-repo E2E.
- **2026-07-17** — Fixed `daemon stop` KeepAlive restart bug: stop now `bootout`s the LaunchAgent (plist stays); start bootstraps or kickstarts; install no longer auto-loads; status prints `installed`/`loaded`.
- **2026-07-17** — Fixed `daemon status`/`stop` config resolution: no longer uses cwd `.workgraph.toml` (which pointed at the wrong `data_dir` while LaunchAgent used `~/Library/Application Support/workgraph`). Status now loads the daemon config.toml and prints lock/socket probe fields.
- **2026-07-17** — Fixed empty-roots → Manual watch bug so FS events reach scheduler; stage logging; LaunchAgent bootstrap retry + prefer `python -m workgraph`; e2e FS pipeline tests; verified commit→sync manually.
- **2026-07-17** — Added living `docs/BUILT.md`, always-apply Cursor rule, and `stop` hook to refresh it after material turns. Linked from docs index. Investigation 003 already on disk (storage formats / query surfaces; no query layer).
- **2026-07-15** — M4a released as v0.8.0; M3.x through watch MVP in 0.4.0–0.7.0 (see CHANGELOG).
