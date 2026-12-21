# ADR-0105: Layered architecture enforced by import-linter; one ADR series

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related:** ADR-0042 (agent hub), ADR-0090 (no paid services), ADR-0103 (no silent failures),
  ADR-0104 (output contracts); RISKS.md R11 (scope creep) and R12 (docs drift)

## Context

`src/workgraph` grew to about 168k lines; `agents/` alone is 144k (study 63k, career 26k and 73
loose modules directly in `agents/`). Nothing said which package may import which. On 2026-12-19
(main at `68b469ed`) an AST count of every `import workgraph.…` line, including imports inside
functions, found **30 two-way import cycles between packages**: the agents root against 14
subpackages, `featurelog` and `runconfigs`; health, study, career, brief, improve, evolve,
localmodels and schedule against each other; `graph`↔`mcp`; `discovery`↔`scheduler`;
`__main__`↔`support`. Six core modules imported from `agents/` (mostly `HubPaths`). 30 source
files were over 800 lines, and `ARCHITECTURE.md` described only the graph core. Two decision
record series existed (`docs/decisions/` 001-026 and `docs/architecture/adr/` 0001-0104).

## Decision

1. **Five layers, imports point downward only.**

   | # | Layer | Modules | May import |
   |---|---|---|---|
   | 1 | platform | `workgraph` (root), `state`, `clock`, `report`, `featurelog`, `log`, `config`, `platform`, `paths` | stdlib and third-party only |
   | 2 | core | `db`, `graph`, `discovery`, `scheduler`, `jobs`, `workers`, `events`, `plugins`, `mcp`, `daemon`, `gitdiff`, `framework`, `di`, `ipc`, `instance`, `uv_tool_pin`, `checkouts`, `drift`, `index_health`, `stats`, `mcp_init`, `preflight`, `runconfigs`, `watch`, `doctor` | platform |
   | 3 | hub | every `workgraph.agents.*` module that is not a feature or entry: context, secrets, todo, lessons, worklog, guard, mcp_gate/proxy, query_guard (the proxy's read-only guard), schedule, localmodels, health, handoff, sync, backup, doctor, clients … | core, platform |
   | 4 | features | `agents.study`, `career`, `brief`, `evolve`, `improve`, `learn`, `plan`, `bench`, `precommit` | hub, core, platform; never another feature |
   | 5 | entry | `workgraph.__main__`, `workgraph.support`, `agents.cli`, `agents.skill_park_cli` | anything (wiring only) |

   A feature's own `cli*.py` modules stay inside the feature package and so in the feature
   layer: import-linter counts a module's descendants as part of it, and a feature CLI that
   wires only its own feature needs nothing more. A cross-feature need (career reading study's
   site index, health inspecting study) goes through a small protocol or registry in the hub
   layer, never a direct import.
2. **Enforced by import-linter** (free, offline; allowed by ADR-0090) in `scripts/check.sh`,
   quick mode included, with three contracts in `pyproject.toml`:
   `layers` (the table), `features-independent` (independence) and `no-package-cycles`
   (`acyclic_siblings` over `workgraph` and `workgraph.agents`, depth 0).
3. **The layer map lives in one place**, `scripts/import_contracts.py`, which writes the
   contracts block of `pyproject.toml`. Every module must fall in a layer
   (`tests/test_import_contracts.py`).
4. **Baseline that only shrinks.** The violations that existed when the gate was introduced are
   listed in each contract's `ignored_imports`. `import_contracts.py --shrink` drops entries
   that are no longer needed and never adds one; `--check` fails while a stale entry remains;
   a test fails if any entry is not in the frozen Stage A baseline
   (`tests/fixtures/import_baseline.json`). Phase 4 takes the baseline to zero.
5. **Moves keep every old module path.** A module that moves leaves a re-export module at its
   old path with the same public names; a `DeprecationWarning` is raised only when
   `WORKGRAPH_WARN_SHIMS=1`, so `filterwarnings = ["error"]` in pytest and every
   `module:func` reference outside the repo (feature.toml `entry`, schedule contract `check`,
   `~/.agents/schedule.json` argv, launchd plists, MCP entry points) keep working. Removing a
   re-export module needs its own ADR with a deprecation window.

## Consequences

- A new upward or cross-feature import fails `scripts/check.sh` with a message that points here.
- The import graph is checked in about 3 seconds; no hosted service is involved.
- The layer map is a file to keep current: a new top-level module must be placed in a layer
  before the check passes.

## Amendment (2026-12-21): how the two series became one

6. **One ADR series.** `docs/decisions/` is merged into `docs/architecture/`:
   the 26 decisions keep their numbers as `adr/legacy-NNN-….md` (renumbering
   would break every "Decision NNN" citation in code, tests and commits, and
   `0023`/`0026` already belong to other ADRs), the investigations move to
   `architecture/investigations/`, every link is rewritten, and an MkDocs hook
   (`scripts/mkdocs_redirects.py`, no plugin to install) writes a redirect page
   at every old URL (`tests/test_docs_moves.py`). New decisions take the next
   four-digit number. Records whose decision no longer holds say so in their
   status line (009, 010, 011, 014, 017).
7. **The architecture page follows the code.** `ARCHITECTURE.md` describes the
   five layers, the gates, the state locations, the scheduled-job model and
   health as they are; its package map is generated by
   `scripts/package_map.py` and checked by `tests/test_package_map.py`.
