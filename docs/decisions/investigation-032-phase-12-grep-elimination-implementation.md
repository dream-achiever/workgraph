# Investigation 032 — Phase 12 grep-elimination implementation

| Field | Value |
|-------|-------|
| Status | **Shipped** — `workgraph_search` + ADR-0030 `source=local_scan` + Grep/shell deny hooks. Adoption gap **fixed-this-session** (global MCP `mcpServers` cleared). Phase 11 untouched |
| Date | 2026-07-30 |
| Scope | Implement Investigation 031’s design; neutralize global dual-registration; structural Grep/shell lockout after the tool works. No new ADR; no `git commit`/`push`/`tag` |
| Related | [Investigation 031](investigation-031-phase-12-search-design.md), [Investigation 009](investigation-009-real-usage-validation.md), [ADR-0030](../architecture/adr/0030-context-assembly-honesty.md), [ADR-0028](../architecture/adr/0028-investigation-009-adoption-registration.md) 2026-07-30 amendment, [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md) Phase 12 |
| Method | Re-verified global/project MCP + `workgraph doctor`; cleared global `mcpServers`; implemented `mcp/search.py` + server wire + tests; confirmed Cursor hooks docs for `preToolUse`/`Grep`; added deny hooks + `no-grep-fallback.mdc`; end-to-end search against a local `workgraph-self` group |
| Next free ID at start | Investigation 032 (confirmed: `investigation-031-phase-12-search-design.md` highest) |

## Step 1 — Adoption gap

| Check | Result |
|-------|--------|
| Global `~/.cursor/mcp.json` before | Live `codegraph` entry (same as Investigation 031) |
| Project `.cursor/mcp.json` | `workgraph` only (unchanged) |
| `workgraph doctor` | `split_brain=True`; daemon `not_running` / `loaded=False`; both DBs schema 9; Application Support **15** repos, **`repo_groups=0`** (no drift vs 031) |
| Action this session | Cleared global `mcpServers` to `{}` (backup: `~/.cursor/mcp.json.bak-inv032-*`) |

**Verdict: fixed-this-session.** Config dual-registration is gone. Cursor may need an MCP reload before a live agent catalog reflects it (this session still could not assume a hot-reloaded workgraph MCP server). Daemon/group recovery on Application Support remains Investigation 027’s open item — not blocking the tool itself (group resolution uses the MCP surface’s `data_dir`).

## Step 2 — What shipped

| Piece | Detail |
|-------|--------|
| `src/workgraph/mcp/search.py` | `SearchRequest` / `build_search` / `iter_searchable_files`; imports `_SKIP_DIR_NAMES`; binary NUL probe; `max_file_bytes=1_048_576`; `git check-ignore --stdin -z` (no new dep); `ThreadPoolExecutor` + soft per-repo / overall timeouts |
| `src/workgraph/mcp/server.py` | 5th tool `workgraph_search` |
| `tests/test_mcp_search.py` | 10 tests: literal/regex, group resolution, omitted cap, context lines, glob, binary/large, gitignore, timeout |
| ADR-0030 | Surface C: `source=local_scan`; notes Phase 11 `local_file` **not shipped in code** |

Deviations from Investigation 031: none material. Soft per-repo cancel cannot kill Python threads — timed-out futures may finish after we stop waiting (documented in module).

## Step 3 — Lockout layer

| Hook | Role |
|------|------|
| `preToolUse` matcher `Grep` → `deny-native-grep-tool.sh` | Deny Cursor Grep (matcher value confirmed on cursor.com/docs/hooks) |
| `beforeShellExecution` → `deny-raw-search-shell.sh` | Sibling script (not a rewrite of `deny-codegraph-shell.sh`) for `grep`/`rg`/`ag`/`ack` word-boundary tokens |
| `.cursor/rules/no-grep-fallback.mdc` | Sibling to `provider-first-dev.mdc` |

Verified offline: Grep payload → deny; `rg pattern src` → deny; `uv run pytest …` / `cat aggregator.py` → allow.

## Step 4 — Verification

- Created local group `workgraph-self` (member = this repo) on `.workgraph-data` so group resolution works for dogfood.
- `build_search(pattern="source=local_scan", file_glob="**/*.py")` returned per-repo hits with `source=local_scan` and an `# omitted:` line when capped at 5.
- `uv run pytest tests/test_mcp_search.py` → **10 passed**; with `test_mcp_context.py` → **17 passed**. `ruff` / `mypy` clean on touched sources.

**Non-scope recommendation:** Vision’s separate analytics / `workgraph stats` item should eventually count Grep-denied vs `workgraph_search`-served events; not built here (needs durable hook/query telemetry, not trivial given Step 2 alone).

## Intent clarification (same day, post-ship)

Product intent for denying Grep is **not** “replace ripgrep with another file
walker as the default.” It is: when WorkGraph is installed, running, and
enabled, the agent must not re-search files on disk — CodeGraph already
indexed the code, Graphify already built the graph, and WorkGraph orchestrates
those for single-repo, multi-repo, microservice, and broader software/AI
systems via `workgraph_context` / blast / coupled / affected-tests.
`workgraph_search` remains a narrow escape hatch for exhaustive *literal*
strings the index/graph verbs cannot answer — not the primary substitute for
Grep. Hook deny messages and `.cursor/rules/no-grep-fallback.mdc` were
rewritten to say this explicitly.

## Verification follow-up (2026-07-31) — live MCP catalog

**Verification only** (no further config or code changes).

### Step 1 — Config vs Investigation 032 claim

| Check | Result |
|-------|--------|
| `~/.cursor/mcp.json` | Still `{"mcpServers": {}}` — not reverted |
| Project `.cursor/mcp.json` | `workgraph` only (unchanged) |
| Backup | `~/.cursor/mcp.json.bak-inv032-1785435244` |

**Explicit backup → current diff:** the backup contained **exactly one** server,
named `codegraph` (`type=stdio`, `command=codegraph`, args
`serve --mcp --path ${workspaceFolder}`). Current file has **zero** servers.
Nothing else was removed.

`workgraph doctor` (2026-07-31): still `split_brain=True`; daemon
`not_running` / `loaded=False` / Application Support `repo_groups=0` with 15
repos; CLI/MCP `.workgraph-data` has `repo_groups=1` (`workgraph-self`).

### Step 2 — Catalog + live call (this agent session)

Could **not** spawn a separate Cursor window from inside the agent. This
session’s live MCP catalog (post–Investigation 032 clear) was queried instead:

| Item | Result |
|------|--------|
| Server `project-0-workgraph-workgraph` | **ready** |
| Tools present | `workgraph_context`, `workgraph_blast_radius`, `workgraph_coupled_repos`, `workgraph_affected_tests`, **`workgraph_search`** (+ `mcp_auth`) |
| `codegraph` / `user-codegraph` in catalog | **Absent** (contrast Investigation 031/032 sessions that still saw `user-codegraph`) |
| Live `workgraph_search(pattern="source=local_scan", file_glob="**/search.py")` | **Succeeded** — `group=workgraph-self`, `source=local_scan`, hits in `search.py` |

**Not proven here:** a *blind* agent turn that spontaneously picks
`workgraph_search` for an unrelated ask without the verification prompt naming
the tool. That needs a human-opened fresh chat. Grep lockout hooks are loaded
(deny messages fire in this checkout).

### Step 3 — Verdict (report only)

**Catalog path: fixed-and-confirmed-working in this session.** Residual for
Vaibhav: (1) optional blind-session smoke test; (2) daemon still down /
Application Support still empty groups (Investigation 027) — unrelated to
whether `workgraph_search` appears in the MCP catalog.

## Explicit non-goals

- Phase 11 docs provider
- `workgraph_files` / `workgraph_refs`
- New ADR
- Application Support Investigation 027 group recovery
- Committing / pushing
