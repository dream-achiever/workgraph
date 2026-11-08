# ADR-0051: Index trust — repos health, coverage gaps, skill and instruction checks

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0046 (index states), ADR-0047 (failure groups), ADR-0030
  (freshness honesty), [product plan](../PRODUCT_PLAN.md) item A3

## Context

The field showed four problems:

- **Freshness guessing.** A developer ran a forced full reindex twice just to
  find out whether an index was fresh.
- **A silent coverage gap.** A whole language was missing from the graph
  because an optional parser extra was not installed. Graphify skipped the
  files, and nothing reported it.
- **Stale skill copies.** Skill copies installed by a tool stayed one version
  behind the tool. The installer also left `SKILL.md.bak` in the shared skills
  folder, which every client loads.
- **Broken paths in instructions.** Hidden per-repo instructions named a tool
  path that did not exist (`.venv/bin/graphify`), and agents followed it.

## Decision

- **`workgraph repos health [REPO…] [--fast] [--json]`** (`index_health.py`).
  With no paths, it covers every active repo the daemon tracks. For each repo it
  reports:
  - the CodeGraph index state (ADR-0046);
  - freshness against HEAD (the same `probe_freshness` that MCP answers use;
    `--fast` skips it);
  - the newest failure group (ADR-0047);
  - coverage gaps.

  Graph size above graphify's 5,000-node HTML threshold is a *note*, not a
  problem, because queries are unaffected. The command is read-only.
- **Coverage gaps** come from a table of `Extractor(language, suffixes, tool,
  package, extra, module)`. Only verified rows are listed (today: SQL →
  `graphifyy[sql]` / `tree_sitter_sql`). A guessed row would send users to
  install something that does not help.
  - Whether the parser is installed is checked with the tool's *own*
    interpreter, read from its console script's shebang.
  - A gap names the exact pinned command:
    `uv tool install --force "graphifyy[sql]==<installed version>"`.
- **`workgraph graphify-ignore suggest REPO [--write]`** suggests `*.ext` lines
  for tracked data and binary files that `.graphifyignore` does not cover yet.
  `--write` only appends, so it never leaves a backup file in the repo.
- **`workgraph doctor`** prints `repos_without_index=` for active repos whose
  index is missing or broken. It is informational and does not change the exit
  code.
- **`workgraph agents doctor`** adds two checks:
  - **Skill hygiene.** A skill folder holding `.<tool>_version` is compared with
    `<tool> --version`, for any tool that does this, not only graphify. The fix
    names the tool's installer: one run updates every client, because their
    skill folders link to the central one. `*.bak`, `*.orig` and `*~` files in
    skill folders are flagged.
  - **Instruction paths.** Backticked absolute and `~/` paths in
    `~/.agents/AGENTS.md` and per-repo instruction files must exist.
    Placeholders and globs are skipped, and so are workgraph's own generated
    blocks, which name optional hub files on purpose.

## Consequences

- "Is my index fresh and complete?" is one read-only command. Nobody needs to
  force a rebuild to find out.
- Not done yet: per-repo sync timeouts for genuinely large repos (plan E2, still
  open).
