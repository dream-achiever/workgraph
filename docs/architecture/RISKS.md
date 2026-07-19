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

## Highest priority watchlist

1. **R2/R4** — resource behavior on real monorepos (measure in M2/M3).
2. **R3** — hook coexistence is a trust breaker; invest in messaging UX.
3. **R11** — protect the plugin boundary in review culture.
4. **R14** — onboarding documentation quality equals feature quality for this product.

## Risk review cadence

- Re-score before each milestone start
- Add new rows for new ADRs that introduce surface area
- Do not delete retired risks — mark **Retired** with date and supersession note
