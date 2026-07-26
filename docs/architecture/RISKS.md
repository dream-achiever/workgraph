# Risk Analysis

Risks are scored **Impact × Likelihood** on a 1–5 scale (max 25). Mitigation is mandatory for score ≥12 before the milestone that introduces exposure.

| ID | Risk | I | L | Score | Phase | Mitigation |
|----|------|---|---|-------|-------|------------|
| R1 | Plugin crashes take down daemon | 5 | 2 | 10 | M1 | Out-of-process plugins; process groups; timeouts ([ADR-0002](./adr/0002-plugin-model.md)) |
| R2 | Graph sync storms on large monorepos | 4 | 4 | 16 | M2 | Debounce, coalesce, per-repo concurrency=1 heavy, resource class |
| R3 | Hook conflicts corrupt developer workflows | 5 | 3 | 15 | M2 | Detect markers; never silent overwrite; dry-run + report |
| R4 | Battery drain from FS watch + rebuilds | 4 | 4 | 16 | M3 | Battery policy; increase debounce on battery; pause heavy jobs |
| R5 | SQLite lock contention under parallel workers | 3 | 3 | 9 | M1 | WAL; short transactions; single writer discipline |
| R6 | Sleep/wake misses scheduled jobs | 3 | 4 | 12 | M2 | Catch-up on resume; compare last_run vs now |
| R7 | Tool CLI UX changes break wrappers | 4 | 3 | 12 | M1+ | Pin documented CLI flags; contract tests; version probes |
| R8 | Privilege escalation via socket | 5 | 2 | 10 | M1 | User-only socket perms; reject non-owner peers where OS allows |
| R9 | Path escape writing outside repo | 5 | 2 | 10 | M1 | Canonicalize paths; plugin argv only with abs repo root validated |
| R10 | Windows service parity lag / fragile SCM | 3 | 4 | 12 | M2 | Foreground first; isolate winservice adapter; CI on windows runners |
| R11 | Scope creep into “platform for everything” | 4 | 4 | 16 | all | Capability class limited ([C8](./REQUIREMENTS_CHALLENGE.md)); ADR for expansions |
| R12 | Architecture docs drift from code | 3 | 4 | 12 | all | Milestone checklist; superseding ADRs only |
| R13 | Licensing / dependency license contamination | 4 | 2 | 8 | M0 | LICENSE policy; `go-licenses` in CI |
| R14 | Users expect managed tools without installing them | 3 | 5 | 15 | M1 | Clear errors + install docs; health check probes `PATH` |
| R15 | Concurrent CodeGraph + Graphify thrash same tree | 3 | 3 | 9 | M2 | Interleave policies; optional mutual exclusion mutex per repo |
| R16 | Tests assume provider CLIs on PATH and hard-fail instead of skip | 2 | 4 | 8 | all | Shared markers in `tests/helpers_tools.py` (`requires_codegraph` / `requires_graphify` / `requires_codegraph_and_graphify`); same failure mode as process-boundary assumptions that only hold when the environment matches CI |
| R17 | Multiple surfaces (LaunchAgent daemon, MCP client, ad hoc CLI) can each point at a different `data_dir` for the same logical project, producing a silent split-brain: one surface sees a populated, current-schema DB while another reads an empty or stale one with no error raised (Investigation 016: daemon `repo_groups=0`/empty `cross_repo_edges` vs. Campaign MCP's separate, stale, older-schema DB with real data) | 4 | 3 | 12 | M4a+ (daemon/MCP coexistence) | Investigation 017/019 reconciled one real instance by pointing MCP config at the daemon's `data_dir` and proving a fresh `group`+`correlate` populates it; no structural guard yet against the two surfaces drifting apart again (e.g. a future config edit, a second project, a daemon `data_dir` change) — a `workgraph doctor`-style cross-surface data_dir consistency check is the natural mitigation, not yet built |
| R18 | Env-var casing must agree across every surface that reads it, or one surface silently ignores a value the other honors, with no error (`apply_env_overrides` checked lowercase `workgraph_DATA_DIR`; MCP's own override checked uppercase `WORKGRAPH_DATA_DIR` — Investigation 017 found live production config only ever set the uppercase form, so the lowercase branch was silently dead for that path) | 3 | 3 | 9 | M2a config | **Mitigated 2026-07-26**: `apply_env_overrides` now checks `WORKGRAPH_DATA_DIR` (uppercase), matching the MCP override and every real documented/deployed config; `tests/test_config.py` updated; repo-wide grep confirmed no remaining lowercase-form dependents. Residual: the other seven `workgraph_*` override keys in the same function remain lowercase-only by design (no MCP-side counterpart exists for them today) — would need the same fix if any surface ever grows an uppercase-reading counterpart |
| R19 | Graphify's `built_at_commit` stamp (used for freshness/staleness signaling) reflects the **invoking process's own cwd** git repo, not the `<path>` argument being synced — `SubprocessRunner.run()` never passes `cwd=` (Investigation 020 side-finding, reproduced for both `extract` and `update` from three different cwds, three different results for the same target path). **Practical effect, confirmed 2026-07-26**: since the real LaunchAgent daemon's own cwd (`data_dir`) is never a git repo, `built_at_commit` is `None` for every repo it has ever synced — `freshness.py` fails *safe*, not dangerously (it appends "no graphify built_at_commit" and marks the section **STALE** rather than lying about freshness), but the observable effect is that **every real answer from `workgraph_context`/blast-radius through the live daemon today carries a permanent STALE warning banner**, confirmed directly in this session's own real `build_context()` probes. This is a trust/adoption risk, not a correctness one — a tool whose answers are *always* flagged "may not match current HEAD" trains users to ignore the warning (or the tool), which is worse than the warning being rare and meaningful | 4 | 5 | 20 | M4a+/Phase 7 freshness | Not yet fixed. Raised from L=4 to L=5 and flagged as a candidate for the **very next implementation session**, not an indefinite someday item — the fix itself is narrow and well-understood (pass `cwd=repo_path` to every Graphify subprocess call in `SubprocessRunner`/wherever it's invoked), the blast radius is every existing sync (already true before this reframing), and the cost of leaving it is compounding: every day of production use banks more STALE-labeled answers a user has to mentally discount |
| R20 | `workgraph_context` ranking (`edge_aligns`' `_edge_tokens` fallback) can spuriously boost a topically unrelated snippet to the top of its section when a cross-repo edge's real distinguishing ref content is empty/generic (e.g. a trivial `application.config=<repo>` property) — the fallback reintroduces both the excluded endpoint repo name and generic evidence-JSON-schema words, exactly the noise class the primary computation exists to exclude (Investigation 021, confirmed with a real fixture through an actual `build_context()` call: `score=1.00` for a snippet with zero topical relation to the query) | 3 | 3 | 9 | Phase 5a/8 ranking | Investigation only — concrete recommendation given (delete the fallback; let `edge_aligns` return `False` on empty `_distinctive_ref_tokens`), not yet implemented; needs review first (ADR-0032's own note on this exact open item) |

## Highest priority watchlist

1. **R19** — every real answer from the live daemon carries a permanent STALE banner today (score 20, highest on this list); fix is narrow and understood — next implementation session, not someday.
2. **R2/R4** — resource behavior on real monorepos (measure in M2/M3).
3. **R3** — hook coexistence is a trust breaker; invest in messaging UX.
4. **R11** — protect the plugin boundary in review culture.
5. **R14** — onboarding documentation quality equals feature quality for this product.

## Risk review cadence

- Re-score before each milestone start
- Add new rows for new ADRs that introduce surface area
- Do not delete retired risks — mark **Retired** with date and supersession note
