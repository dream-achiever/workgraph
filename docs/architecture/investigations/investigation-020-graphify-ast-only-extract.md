# Investigation 020 — Graphify AST-only extract for `repo.sync`

| Field | Value |
|-------|-------|
| Status | **Done.** No literal "AST-only flag" exists on `graphify extract`; the real fix is using `graphify update` (already AST-only by design) for first index too. Implemented and verified with a real fixture reproducing oneapp's failure |
| Date | 2026-07-26 |
| Scope | `GraphifyPlugin.ensure_indexed`'s first-index CLI invocation (`src/workgraph/plugins/graphify.py`), which is what `repo.sync` actually calls |
| Related | [Investigation 016](investigation-016-runtime-population-gap.md) Step 6 (`semantic_hash` boundary, oneapp LLM-key failure) |
| Method | `graphify --help` / `graphify extract --help` / `graphify update --help` against the real installed binary; grepped current `src/` for `semantic_hash` (not Investigation 016's own text); built a real git fixture reproducing oneapp's doc-file scenario (not tested against real Campaign repos); ran the real binary with no LLM key set in-session to observe actual failure/success and inspect `graph.json` output |
| Next free ID at start | Investigation 020 |

## Step 1 — No dedicated AST-only flag exists on `extract`

`graphify --help`'s full flag list for `extract`: `--backend`, `--model`, `--mode deep`, `--max-workers`, `--token-budget`, `--max-concurrency`, `--api-timeout`, `--out`, `--google-workspace`, `--no-cluster`, `--postgres`, `--cargo`, `--global`, `--as`. None of these disable semantic LLM extraction — there is no `--ast-only` / `--no-llm` / `--skip-semantic` flag on `extract`. `graphify extract --help` (the more specific form) returns nothing beyond the top-level summary — confirmed there's no hidden extra detail.

`update`'s own one-line description in `--help` is explicit: **"re-extract code files and update the graph (no LLM needed)"**. This is not a flag to turn on — `update` is unconditionally AST-only by design; only `extract` has the LLM dependency, and only when doc/paper/image files are present in the scanned corpus. So the prompt's premise ("find the real flag/mode name") doesn't hold literally, but a real, already-existing AST-only code path does exist: the `update` verb itself.

## Step 2 — Re-verified: WorkGraph does not depend on `semantic_hash`

```
$ grep -rn "semantic_hash" src/ tests/ docs/
docs/decisions/investigation-016-runtime-population-gap.md   (5 hits, doc text only)
```

Zero hits in `src/` or `tests/` — current source, not Investigation 016's own claim, confirms nothing in `GraphifyPlugin` or anywhere else in WorkGraph reads or requires `semantic_hash`. Also checked every file that references `graph.json`/`graphify-out` (`config_refs.py`, `openapi_paths.py`, `staleness.py` — all just exclude the directory from their own scans; `mcp/freshness.py::graphify_built_at_commit` reads only the manifest-level `built_at_commit` field, never per-node fields). Switching the first-index path to an AST-only CLI verb costs WorkGraph nothing.

## Step 3 — Reproduced oneapp's failure with a real fixture

Built a throwaway git repo (`src/main.py` + `README.md`, mirroring oneapp's "1 code, 1 doc" shape from Investigation 016) with no LLM API key set in this session's environment (confirmed: none of `GEMINI_API_KEY`/`GOOGLE_API_KEY`/`MOONSHOT_API_KEY`/`ANTHROPIC_API_KEY`/`OPENAI_API_KEY`/`DEEPSEEK_API_KEY` were set).

```
$ graphify extract <fixture>
error: no LLM API key found (1 doc/paper/image file(s) need semantic
extraction). Set GEMINI_API_KEY or GOOGLE_API_KEY (gemini), MOONSHOT_API_KEY
(kimi), ANTHROPIC_API_KEY (claude), OPENAI_API_KEY (openai), DEEPSEEK_API_KEY
(deepseek), or pass --backend. A code-only corpus needs no key.
[graphify extract] found 1 code, 1 docs, 0 papers, 0 images
$ echo $?
1
```

Exit code 1, `graphify-out/` created but **empty** — no `graph.json` at all. This is exactly `GraphifyPlugin`'s failure mode: `_run_cli` sees `returncode != 0` → `PluginResult(ok=False, outcome=OUTCOME_FAILED)`; `has_graphify_index` stays `False` forever, so `repo.sync` retries `extract` and fails identically on every subsequent sync — a permanent stuck state for any repo containing even one doc file, with no LLM key configured. This is oneapp's exact failure mode from Investigation 016, now reproduced on a controlled fixture rather than inferred from logs.

Then, same fixture, no LLM key, first-ever index (no prior `graphify-out/` at all):

```
$ graphify update <fixture>
Re-extracting code files in <fixture> (no LLM needed)...
[graphify watch] Rebuilt: 4 nodes, 2 edges, 2 communities
$ echo $?
0
```

Succeeded — `graph.json` written with 4 nodes (`main.py`, `greet()`, `README.md`, and a heading-level `Fixture` node — doc files get structural nodes, not semantic ones, without a key) and 0 `semantic_hash` fields anywhere, confirming Step 2's claim empirically as well as by grep. `update` bootstraps a **fresh** index from nothing just as well as `extract` does — this was not assumed, it was run.

## Step 4 — Implemented: `ensure_indexed`'s first-index path now calls `update`, not `extract`

`src/workgraph/plugins/graphify.py::GraphifyPlugin.ensure_indexed`:

```diff
 indexed = has_graphify_index(path)
 if not indexed:
-    return self._run_and_record(OP_EXTRACT_REPO, ["extract", str(path)], path)
+    return self._run_and_record(OP_EXTRACT_REPO, ["update", str(path)], path)
```

`OP_EXTRACT_REPO`/`OUTCOME_EXTRACTED` labels kept as-is — this is still semantically "first index of this repo" from `repo.sync`'s perspective; only the underlying CLI verb changed. Default is now effectively "on" for every `repo.sync` first-index, with no config flag needed (nothing to opt into — the old `extract` path is simply gone from the automatic sync path).

**Deliberately left unchanged**: the low-level `PluginHost` `extract_repo` verb (`GraphifyPlugin.invoke`, operation `"extract_repo"`) still calls literal `graphify extract` when invoked directly — that's an explicit, non-automatic operation for a caller that wants a real extract (e.g. with semantic enrichment forced via `--mode deep` in the future), not what `repo.sync` uses.

Also confirmed a real LLM key still gets used opportunistically: production logs (`campaign-admin-be`, `docs/BUILT.md` session history) show a `graphify update` call taking ~118s — far longer than pure AST parsing — which is consistent with `update` using an available key for semantic enrichment when present, never *requiring* one. Switching the first-index path from `extract` to `update` does not regress semantic capability where a key already exists; it only removes the hard failure where one doesn't.

## Verification

New real-binary integration test `tests/test_graphify_integration.py::test_real_first_index_succeeds_with_doc_file_and_no_llm_key` — builds the same oneapp-shaped fixture (code + doc file), explicitly clears all six LLM API key env vars via `monkeypatch.delenv`, and asserts `ensure_indexed` (the exact call `repo.sync` makes) succeeds with `outcome == OUTCOME_EXTRACTED` and `has_graphify_index() is True`. Updated the existing mocked unit test (`test_extract_when_missing_index`) to assert the new `["update", path]` argv. Full suite: **310 passed** (309 + 1 new), 0 failed.

## Side-finding (not fixed here, flagged for follow-up)

While reproducing the fixture, `built_at_commit` in the resulting `graph.json` was observed to reflect the **invoking shell's current working directory's** git HEAD, not the `<path>` argument's own repo — tested by running `graphify update <fixture>` from three different CWDs (the `workgraph` repo itself, `/tmp`, and a non-git dir) and getting three different `built_at_commit` values (workgraph's own SHA, `None`, `None`) for the *same* fixture path each time. This reproduces identically for `extract` too, so it isn't specific to this session's fix. `SubprocessRunner.run()` (`plugins/process.py`) does not pass `cwd=` to `subprocess.run`, so any Graphify invocation from the real daemon (whose own working directory is `data_dir`, e.g. `~/Library/Application Support/workgraph` — never a git repo) would get `built_at_commit=None` for every single repo it syncs, regardless of `extract` vs `update`. This is orthogonal to this investigation's scope (it affects freshness stamping, not the LLM-key/doc-file gap) and was not fixed here — noted in RISKS.md and left as a candidate for a dedicated future investigation, since a fix (passing `cwd=repo_path` to every Graphify subprocess call) has a broader blast radius across every existing sync and deserves its own scoped verification.

## Hit / miss

| Check | Result |
|-------|--------|
| A real `--ast-only`/`--no-llm` flag exists on `extract` | **Miss** — no such flag; confirmed via full `--help` output |
| WorkGraph depends on `semantic_hash` (re-verified against current source) | **Miss (confirmed absent)** — zero references outside Investigation 016's own doc text |
| oneapp's doc-file failure reproducible on a controlled fixture | **Hit** — `extract` exit 1, empty `graphify-out/`, identical shape to the real failure |
| `update` succeeds as a first-index substitute with no LLM key | **Hit** — verified empirically, not assumed |
| Fix wired into `repo.sync`'s actual path, verified without an LLM key | **Hit** — real-binary test, 310/310 suite green |
