# Investigation 002 — File-scoped incremental cost (codegraph / graphify)

| Field | Value |
|-------|-------|
| Status | Findings only (no implementation) |
| Date | 2026-07-17 |
| Scope | Milestone 2b capability probe. Empirically test whether installed **codegraph** / **graphify** CLIs support genuine file-scoped incremental *cost* (scales with changed files), not merely logical no-op when nothing changed (Investigation 001). |
| Out of scope | Wiring `changed_files_between()` into plugins or the sync path (Milestone 2c). Calling private Python APIs instead of the public CLI. |

This document records flag audits and wall-clock timing against the tools actually installed on this machine. It is **not** an accepted design decision.

**Installed versions:** codegraph `1.2.0`; graphify `0.9.5` (`~/.local/bin/graphify` → uv tool `graphifyy`).

**Fixture repo:** `/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps` (same family as Investigation 001). Pre-existing `.codegraph/` (`fileCount` 469) and `graphify-out/` (AST reports 406 code files). Probe edit: one tracked Java file (`DPS_Application.java`); restored via `git checkout` afterward.

---

## 1. Flag / docs audit — external file scoping

### 1.1 `codegraph`

| Subcommand | File-list / path-filter flags? | Notes |
|------------|--------------------------------|-------|
| `sync` | **No** — only `-q/--quiet` | Help: “Sync changes since last index”. Extra path args rejected: `too many arguments for 'sync'`. |
| `index` / `init` | **No** file list | Full rebuild / initial index of `[path]`. |
| `affected [files...]` | Accepts file list | **Test-impact query**, not sync scoping. Irrelevant to incremental index cost. |

Bundled product framing (`sync` = “changes since last index”) implies internal change detection; there is **no** public CLI input for workgraph to pass a diff file list into sync.

### 1.2 `graphify`

| Subcommand | File-list / path-filter flags? | Notes |
|------------|--------------------------------|-------|
| `update <path>` | **No** — only `--force`, `--no-cluster` | `--files` rejected: `unknown update option: --files`. At most one path (repo root). |
| `extract <path>` | **No** file list | Full headless extract (AST + optional LLM). Not what workgraph invokes today. |
| `watch <path>` | Watches a folder | Event-driven; not an explicit file-list API for one-shot sync. |

**Skill / docs caveat (do not conflate with CLI):**

- Agent skill `/graphify … --update` documents **incremental** re-extract via `detect_incremental` (changed subset in `files`, full corpus in `all_files`). That is an **agent orchestration** runbook, not `graphify update`.
- Installed package `graphify.watch._rebuild_code(..., changed_paths=...)` **does** support extracting only an explicit change list when callers pass it (hooks / watch). The interactive CLI path does **not** expose that:

```3724:3730:~/.local/share/uv/tools/graphifyy/lib/python3.10/site-packages/graphify/__main__.py
        from graphify.watch import _rebuild_code

        print(f"Re-extracting code files in {watch_path} (no LLM needed)...")
        ok = _rebuild_code(watch_path, force=force, no_cluster=no_cluster, block_on_lock=True)
```

With `changed_paths` omitted, `_rebuild_code` re-extracts the **full** code corpus (`extract_targets = code_files`). workgraph’s plugin shells out to this CLI.

**Step 3 (flag test):** No usable external file-scoping flag exists on either tool’s update/sync command. Reject tests above confirm invented flags are ignored as errors, not silently accepted.

---

## 2. Empirical timing — zero change vs one file vs full rebuild

Method: `/usr/bin/time -p` wall clock on the fixture repo. One-file case appended a one-line comment, ran both tools, then restored the file. Full baseline: `codegraph index -q .` (rebuild from scratch). Graphify’s invoked path is `update` (AST-only); a separate `graphify extract` would add LLM semantic work and is **not** comparable to what workgraph runs — `update` already reports full-corpus AST counts.

### 2.1 Results

| Scenario | Tool | Wall (`real`) | Key stdout / behavior |
|----------|------|---------------|------------------------|
| Zero intervening changes | `codegraph sync .` | **0.16 s** | `Already up to date` |
| Zero intervening changes | `graphify update .` | **5.58 s** | `AST extraction: 406/406 files (100%)`; topology unchanged |
| Exactly one file modified | `codegraph sync .` | **2.52 s** | `Synced 1 changed files`; `Modified: 1 — 41 nodes in 175ms`; status had `pendingChanges.modified: 1` before sync |
| Exactly one file modified | `graphify update .` | **3.33 s** | **`AST extraction: 406/406 files (100%)` again**; topology unchanged (comment-only edit) |
| Full rebuild | `codegraph index -q .` | **668.19 s** | Quiet rebuild of entire index (`fileCount` 469) |

### 2.2 Interpretation

**codegraph**

- Zero-change is a cheap skip (~0.2 s), matching Investigation 001.
- One-file change is ~**16×** zero-change (~2.5 s) but ~**265× cheaper** than full `index` (~668 s).
- Tool explicitly reports single-file sync. Parse cost for the changed file was reported as 175 ms; most of the 2.5 s was a “Resolving refs” phase (progress 0→100%). That resolve step may still touch graph-wide state, but **cost clearly does not scale with full re-index of 469 files**.
- Conclusion shape: **internally incremental for sync work**, with a non-trivial but bounded resolve overhead — not “SHA unchanged → skip entirely and say nothing about partial changes.”

**graphify**

- Zero-change and one-file-change both pay **full AST extraction (406/406)** at the same order of magnitude (~3–6 s). One-file wall time was not lower in a way that indicates file-scoped work (3.33 s vs 5.58 s is run-to-run variance / cache warmth, not “1/406 of the work”).
- Matches Investigation 001’s no-op finding and extends it: **partial change does not reduce extract scope**.
- CLI has no way to pass the one changed path; the latent `changed_paths` API is unused by `graphify update`.

---

## 3. Conclusions (a / b / c)

### codegraph — **(a) already internally incremental**

workgraph’s `changed_files_between()` is useful mainly as an **internal signal** (e.g. whether HEAD moved enough to bother invoking, coalescing policy, local job metrics / logs), **not** as an input the tool needs. There is no sync flag to wire a file list into. Do **not** invent a fake “pass files to codegraph sync” design in 2c.

### graphify — **(c) neither** (for the CLI workgraph actually runs)

- Not (a): cost does **not** scale with changed-file count; always full-corpus AST on `update`.
- Not (b): no external file-scoping flag; invented `--files` is rejected. (Internal/hook API can take `changed_paths`, but that is not the public CLI contract and is out of scope for this probe.)

**Phase 2 framing challenge:** Calling this an “incremental graph engine” for Graphify overstates what `graphify update` does today. The real leverage point is deciding **when** to pay Graphify’s ~full-AST cost (the existing SHA-gate in `plugin_sync_state` already targets that), **not** reducing cost per invocation via a file list. Milestone 2c should treat Graphify wiring of `changed_files_between()` as **non-actionable** against the current CLI — unless a future graphify release exposes scoping, or workgraph deliberately adopts a non-CLI integration (a separate, explicit decision).

### Milestone 2c implication (do not implement here)

| Tool | Wire diff into tool input? | Honest 2c use of diff |
|------|----------------------------|------------------------|
| codegraph | No (unnecessary) | Optional: skip invoke / coalesce when empty; tool already diffs internally |
| graphify | No (impossible via current CLI) | Gate invoke on “something changed”; accept full AST cost when invoked |

---

## Cross-cutting implications

1. Investigation 001’s cheap codegraph no-op was **not** only a superficial total-skip: partial edits are detected (`pendingChanges`) and processed as a small sync — confirmed here.
2. Graphify skill text that promises incremental `--update` describes the **agent** path; operators and workgraph plugins using `graphify update` get full re-extract. Document that split wherever we mention “incremental graphify.”
3. Do not scope Phase 2 success on “pass N changed files into both tools.” Success for Graphify is mostly **invoke discipline**; for codegraph it is mostly **trust the tool’s sync**.

## Stop line

Investigation complete. **No plugin wiring. No sync-path changes. No Milestone 2c implementation.**
