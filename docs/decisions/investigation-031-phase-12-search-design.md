# Investigation 031 — Phase 12 `workgraph_search` design

| Field | Value |
|-------|-------|
| Status | **Design complete — sequence adoption-gap fix before implementing the tool.** `workgraph_search` signature/pipeline/provenance recommended below; global `codegraph` MCP entry still live (Investigation 009 root cause **not-yet-fixed**) |
| Date | 2026-07-30 |
| Scope | Phase 12 feasibility/design only: adoption-gap verification + exhaustive `workgraph_search` design. **No code**, no new MCP tool wired, no ADR filed. Does **not** touch Phase 11 / Investigation 030 |
| Related | [Investigation 009](investigation-009-real-usage-validation.md), [Investigation 024](investigation-024-adoption-revalidation-post-inv019.md), [Investigation 030](investigation-030-phase-11-engineering-memory-design.md) (parallel track — leave alone), [ADR-0002](../architecture/adr/0002-plugin-model.md), [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [ADR-0030](../architecture/adr/0030-context-assembly-honesty.md), [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md), [RISKS.md](../architecture/RISKS.md) R21 |
| Method | Re-derived live repo universe via `workgraph doctor` + daemon `repositories`; read global + project + Campaign MCP JSON; counted real tool invocations in Cursor agent transcripts; re-read `server.py` / `verbs.py` / `context.py` / `merge_snippets` / `config_refs._SKIP_DIR_NAMES` from source |
| Next free ID at start | Investigation 031 (confirmed: `investigation-030-phase-11-engineering-memory-design.md` is the highest existing file in `docs/decisions/`) |

## Architecture confirmations (prompt claims, verified)

| Claim | Verified? | Source |
|-------|-----------|--------|
| Exactly 4 MCP tools; no search/file-listing tool | **Yes** | `mcp/server.py` 96–211: `workgraph_context`, `workgraph_blast_radius`, `workgraph_coupled_repos`, `workgraph_affected_tests` |
| Provider verbs are `query` / `explore` / `impact` / `callers` only | **Yes** | `plugins/verbs.py` — no search/literal verb |
| Fan-out is synchronous; `timeout_seconds=60.0`, `char_budget=24_000` | **Yes** | `ContextRequest` defaults `context.py` 67–70; loop 170–180 |
| `merge_snippets` is scored/budgeted/deduped — wrong for exhaustive match | **Yes** | Docstring: “Dedupe, fairness-fill, and truncate to an approximate token budget”; default `rescore=True` re-applies `lexical_score`. Exhaustive callers need every hit up to an **explicit** cap, not score-greedy truncation |
| `config_refs` bounding: `_SKIP_DIR_NAMES` + `root.resolve()` | **Yes** | `config_refs.py` 25–37, 72, 270–286, 430 — still current; no `.gitignore`, no binary skip, no max-file-size gate (reads with `errors="replace"`) |

**Naming note vs Vision 2.1:** Vision’s “Phase 12” is local-only analytics (`jbcontext analyze` gap). This investigation opens **roadmap Phase 12 as grep-elimination / `workgraph_search`**. Vision’s analytics item stays backlog (Vision Phase 12 / roadmap later) — do not silently merge the two.

## Member-list re-derivation

`workgraph doctor` (this session):

| Surface | Finding |
|---------|---------|
| split_brain | **True** (CLI/MCP → `.workgraph-data`; daemon → Application Support) |
| daemon | `not_running` / `installed=True` / `loaded=False` / `responsive=False` |
| both DBs | `schema_version=9`, `repo_groups=0`, `cross_repo_edges=0` |

Daemon `repositories`: **15 active** — same set as Investigations 027/029/030 (**no drift**).

## Step 1 — Adoption-gap verdict

Investigation 009’s root cause: global `~/.cursor/mcp.json` loads `codegraph` alongside project-level `workgraph`, Cursor merges scopes, agents prefer the narrower-named tool.

### MCP config state (2026-07-30)

| File | Servers present |
|------|-----------------|
| `~/.cursor/mcp.json` (global) | **`codegraph` only — still active, not neutralized/removed** |
| `workgraph/.cursor/mcp.json` | `workgraph` only (correct) |
| `Campaign Project/.cursor/mcp.json` | `workgraph` only (correct; still sets `WORKGRAPH_GROUP=Campaign Project` against empty `repo_groups`) |
| `binder` / `campaign-dps` / `tasker` `.cursor/mcp.json` | **both** `codegraph` and `workgraph` |
| `campaign-admin-be/.cursor/mcp.json` | **`codegraph` only** — workgraph entry absent (regressed vs Investigation 024’s 2026-07-29 “applied to all four” write-up, or never persisted in that checkout) |

### This session’s live MCP catalog

`GetMcpTools` for `project-0-workgraph-workgraph` failed: server **not found**. Available servers included `user-codegraph` and assorted plugins — **no workgraph**. That is direct, current evidence the dual-registration / routing problem still hides WorkGraph tools even in the project that registers them locally.

### Transcript counts (Investigation 009 methodology)

Cursor agent-transcript JSONL under `~/.cursor/projects/` (toolName / CallMcpTool / `"name":"Grep"` patterns — not mere prose mentions):

| Workspace slug | Sessions | `workgraph_*` tool calls | `codegraph_explore` | Cursor `Grep` tool |
|----------------|---------:|-------------------------:|--------------------:|-------------------:|
| `…-dev-workgraph` | 18 | 11 | 124 | 145 |
| `…-Desktop-Campaign-Project` (root) | 7 | **0** | 110 | 164 |
| `…-campaign-admin-be` | 6 | **0** | 62 | 23 |
| campaign-admin-be, post-2026-07-28 | 1 | **0** | 13 | 11 |

Campaign root still has **zero** `workgraph_*` invocations across stored transcripts. Grep remains a primary exploration tool everywhere. Workgraph-checkout sessions mention workgraph tools in prose/rules far more than they successfully CallMcp them (string-mention totals in a coarser pass were higher; precise toolName counts stay low).

Daemon was not running; no `--refresh` / correlate proof-of-life this session (and `repo_groups=0` still blocks group-scoped tools regardless).

### Verdict

**not-yet-fixed.**

Prescribed Investigation 009 steps (neutralize global `codegraph`, verify daemon, refresh, log real queries) have **not** landed end-to-end. A new `workgraph_search` would be equally invisible under the same routing. This **changes sequencing** (Step 4): design now, implement only after the adoption gap is closed (or at least global `codegraph` neutralized and workgraph MCP confirmed present in a real agent session).

## Step 2 — Design `workgraph_search`

### Signature

```text
workgraph_search(
  pattern: str,
  regex: bool = False,           # False = literal substring; True = Python re
  active_file: str | None = None, # same group resolution as workgraph_context
  file_glob: str | None = None,   # e.g. "**/*.java"; None = all text files after filters
  repos: list[str] | None = None, # None = all group members; else intersect with group
  max_matches_per_repo: int = 50, # hard cap; never silent
  context_lines: int = 0,         # lines before/after each hit (grep -A/-B)
)
```

Optional implement-time defaults (not signature-blocking): overall `timeout_seconds: float = 60.0`, `max_file_bytes: int = 1_048_576`.

### Pipeline placement

| Path | Use? | Why |
|------|------|-----|
| `PluginManager.invoke` / `verbs.py` | **No** | No upstream CLI search verb; ADR-0002 plugins wrap external executables. This is an in-process walk over already-discovered repo trees — same class as `config_refs` / Investigation 030’s docs reader, not a provider capability |
| `Snippet` / `merge_snippets` | **No** | Merge exists to produce one scored, budget-capped, fingerprint-deduped answer. Search must return exhaustive matches up to an **explicit** per-repo cap. Feeding hits through `merge_snippets` would rescore, fairness-floor, and silently drop matches under `char_budget` — the opposite of grep honesty |

No evidence found that either choice should flip; the prompt’s framing holds.

### Output contract

Flat text, per-repo sections, line-numbered, Principle 7 provenance on the banner (not via `Snippet.provider`):

```text
workgraph_search group=<name> pattern=<repr> regex=<bool> source=local_scan
file_glob=<…|*> repos=<all|a,b,…> max_matches_per_repo=<N> context_lines=<C>
# timeout_seconds=<T> members_searched=<M>

### <repo>
<path>:<line>:<content>
<path>:<line>-:<context before>     # only when context_lines > 0; '-' = before, '+' = after
<path>:<line>+:<context after>
# omitted: <K> matches (hit max_matches_per_repo=<N>)

### <repo2>
…
```

Rules:

- Paths are repo-relative POSIX (`relative_to(root)`).
- Match lines use `:` after the line number; context lines use `-` / `+` (rg-style).
- When the cap trips, emit the `# omitted: K matches …` line for that repo (same honesty class as `merged.omitted_by_repo` / ADR-0030).
- Empty repo: omit the section, or include `### repo` with `(no matches)` — prefer **omit empty sections** to keep the payload short; state `(no matches in any searched repo)` if all empty.
- Errors (bad regex, path outside group): `error: …` string, same as existing tools.

### Timeout / parallelization

Live registered repos = **15**; a real Campaign group historically had **11** members (Investigation 019) — today `repo_groups=0`, so any group-scoped tool fails until recovery. Design against ~11–15 members.

Today’s `workgraph_context` fan-out is **synchronous** and shares one 60s budget across **two CLI providers × N pruned members**. A full-tree literal scan is heavier and must not inherit that serial pattern.

**Recommend: thread-pool parallel fan-out over member paths** (`concurrent.futures.ThreadPoolExecutor`), with:

- **Per-repo soft timeout** (e.g. `min(15.0, timeout_seconds / max(1, member_count - 1))` floor at ~5s) — cancel/skip that repo and report `# timed_out: <repo>` rather than poisoning the whole call.
- **Overall wall clock** = `timeout_seconds` (default 60), matching `ContextRequest`.
- Reuse the existing thread-pool *pattern* from `workers/` (daemon job pool) for familiarity — do **not** couple MCP search to the daemon `WorkerPool` instance.

Reject pure `timeout_seconds / member_count` serial slicing: it makes each repo slower as the group grows and still finishes last under wall-clock even when cores are idle.

### Provenance label

Because results never become `Snippet`s:

| Label | Meaning |
|-------|---------|
| `source=local_scan` | In-process, repo-root-bounded filesystem scan (exhaustive match list) |

Distinct from Investigation 030’s recommended `source=local_file` (docs corpus → `Snippet` headers) and from `cli` / `edge_store`. Banner carries `source=local_scan` once at the top.

### Walker reuse

Extract (or introduce) a single bounded walker — proposed home `workgraph/fs/bounded_walk.py` (name flexible) — that:

1. `root = repo_path.resolve()`
2. Skips any path whose parts intersect `_SKIP_DIR_NAMES` (**same frozenset as `config_refs.py`**, import or share — do not fork the list)
3. Yields only paths with successful `relative_to(root)`
4. Modes: `iter_files(root, *, glob=None)` for search; listing mode later for `workgraph_files`

**Search-only additions** (config_refs does **not** do these today — document as search policy, not silent divergence of bounding):

- Skip likely-binary files (NUL in first 8 KiB, or non-text MIME heuristic).
- Skip / truncate files larger than `max_file_bytes` (default 1 MiB) with a per-file omit note if a match would have been searched.
- Optionally respect `.gitignore` via `pathspec` or `git check-ignore` — **recommend yes for v1** (grep-replacement UX); keep `_SKIP_DIR_NAMES` as the mandatory floor even when gitignore is missing/malformed.

Do **not** design a second walker for `workgraph_files`; that tool stays out of scope until this walker exists.

## Step 3 — Does this need a new ADR?

| Boundary | Verdict |
|----------|---------|
| **ADR-0002** | **Not crossed.** Plugins are out-of-process executables. An in-process FS walker is not a plugin and must not be stuffed into `verbs.py` / `PluginManager`. |
| **ADR-0020** | **Not reopened.** Searching local files inside discovered repos is on-disk code content, not Confluence/Notion/ticket connectors. |
| **Safety beyond config_refs** | Binary skip, max-file-size, and `.gitignore` are **new** relative to `config_refs` (which only does skip-dirs + `errors="replace"` text reads). They are implementation constraints for a grep-class tool, not a new product-scope ADR — record them in this investigation + tests. |
| **Provenance honesty** | Non-Snippet MCP responses with a `source=` banner extend the Principle 7 surface ADR-0030 already owns for context assembly. |

**Answer: no new ADR.** On implement, **amend ADR-0030** to document non-Snippet tool provenance (`source=local_scan` for search; keep Investigation 030’s `local_file` for docs snippets when that ships). Same amend-in-place posture as Phase 11’s recommendation — can be one ADR-0030 edit covering both when either lands.

## Step 4 — One concrete recommendation

1. **Adoption first.** Verdict is **not-yet-fixed**. Do **not** prioritize wiring `workgraph_search` into `server.py` until:
   - global `~/.cursor/mcp.json` `codegraph` entry is removed or neutralized, **and**
   - a real agent session shows `workgraph_*` tools in the MCP catalog (this session did not), **and**
   - preferably daemon up + group recovery (Investigation 027) so group resolution works.
   Design docs can land now; implementation waits on routing or ships only into an environment where workgraph is already the sole/default tool.
2. **Ship design as specified in Step 2** when unblocked: signature above; in-process walker; **no** PluginManager / **no** `merge_snippets`; output format with `# omitted:`; thread-pool + per-repo timeout; `source=local_scan`.
3. **ADR:** amend ADR-0030 on implement; no new ADR.
4. **Explicit non-scope**
   - **`workgraph_files`:** deferred until the shared bounded walker is real under search; avoid a second divergent tree-walker.
   - **`workgraph_refs`:** blocked on a larger identity/matching design than this phase. Investigation 022 / R21: the regex gap is **Mitigated (2026-07-28)**; the **same-file co-occurrence architecture was intentionally left untouched**, and the “name-only fallback across files at lower confidence” idea remains an **open, separate design question** (not an open RISKS row — R21 is mitigated). `workgraph_refs` must not start from that unresolved cross-file story.
5. **Phase 11:** untouched this session.

## Explicit non-goals

- Extending `plugins/verbs.py` with a search verb.
- Funneling search hits through `Snippet` / `merge_snippets`.
- Embeddings / semantic search (VISION Principle 4).
- Searching repos not on disk / not in the resolved `repo_group`.
- Implementing `workgraph_files` or `workgraph_refs` in this phase.
- Fixing the adoption gap in this investigation (report only; human/config change).
