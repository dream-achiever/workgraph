# ADR-0035: `workgraph_refs` MCP tool — scope options

- **Status:** Accepted — Option (a) (same-file / structural co-occurrence)
- **Date:** 2026-08-15 (decided 2026-08-22)
- **Related:** [ADR-0030](./0030-context-assembly-honesty.md) (provenance /
  omitted-cap honesty, as amended for `workgraph_files`),
  [ADR-0020](./0020-cross-repo-scope-and-non-goals.md) (orchestrator, not
  reimplementer), `src/workgraph/graph/config_refs.py`,
  `src/workgraph/mcp/{context,merge,search,files,ranking}.py`,
  R21 / R22 / R37 / R38 (`docs/architecture/RISKS.md`),
  [Investigation 031](../investigations/investigation-031-phase-12-search-design.md)

> **DRAFT ONLY.** No implementation in this change. Do not treat any option
> below as chosen.

## Context

Agents need an exhaustive “find all references to X” answer across a
`repo_group`. That shape does not exist on the WorkGraph MCP surface today.

### Why `workgraph_context` cannot serve this use case

`workgraph_context` is a **ranked, budget-capped** merge, not an exhaustive
hit list:

- `merge_snippets` (`src/workgraph/mcp/merge.py:67-189`) docstring:
  “Dedupe, fairness-fill, and truncate to an approximate token budget.”
  Default `char_budget=24_000`; when `rescore=True` it re-applies
  `lexical_score` and keeps score-greedy survivors.
- Omitted snippets are reported only as a count banner
  (`format_budget_omission` / ADR-0030 A2) — callers never receive the
  dropped hits themselves.
- Investigation 031 already recorded the same disqualification for search:
  feeding exhaustive matches through `merge_snippets` would “rescore,
  fairness-floor, and silently drop matches under `char_budget` — the
  opposite of grep honesty.”

R22 (`docs/architecture/RISKS.md`) further shows structural injection /
ranking can promote topically unrelated edge blurbs; that is acceptable for
*context*, fatal for *complete references*.

### Prior blocker on co-occurrence matching — current state (verified)

The in-repo co-occurrence matcher lives in
`src/workgraph/graph/config_refs.py` (`find_config_references` at L127+;
`find_datasource_references` at L921+). Same-file / per-line token matching
was the historical false-positive surface for free-text sibling-repo name
mentions; RISKS.md tracks the mitigations as follows (mitigation text quoted
from the live table):

| Risk | Exact mitigation excerpt (RISKS.md) | Regression tests named in that row (confirmed present) |
|------|-------------------------------------|--------------------------------------------------------|
| **R21** | “**Mitigated 2026-07-28**: widened `_KAFKA_TOPIC_KEY` to also match the singular `.kafka.topic` suffix form and added `_MONGO_COLLECTION_BARE_OR_CAMEL` … (same-file architecture untouched; the bigger "name-only fallback across files" idea it flagged separately was explicitly not attempted).” | `tests/test_datasource_refs.py`: `test_scanner_matches_real_campaign_dps_kafka_topic_singular_suffix`, `test_scanner_matches_real_tasker_bare_and_camelcase_collection_keys`, `test_investigation_022_side_risk_multi_region_collections_share_one_uri` |
| **R37** | “**Mitigated 2026-08-02**: … field-aware, indent-tracking parser (`_workflow_uses_hits`…) scoped to exactly three structural shapes… `name:`/`run:`/comment lines are structurally never visited…” | `tests/test_graph_correlate.py::test_workflow_investigation_043_fixture_no_false_positives` (+ additional workflow unit tests in the same file) |
| **R38** | “**Mitigated 2026-08-02**: … `_looks_like_k8s_manifest` … and `_k8s_manifest_hits` … matching only `image:` fields on `containers:`/`initContainers:` list items… `env`/`envFrom`/`command:`/`args:` … deliberately not matched” | `tests/test_graph_correlate.py::test_k8s_investigation_044_fixture_no_false_positives` (+ additional k8s unit tests in the same file) |

**Verification this session (not assumed):**

```text
uv run pytest -q tests/ -k "config_refs or refs"
```

(Result recorded in the landing session reply; must stay green before any
implementation of option (a).)

Note: R21’s risk text itself states same-file co-occurrence “holds in
concrete real cases” — the R21 defect was **missed positives** from narrow
key regexes, not false positives. R37/R38 are the false-positive class for
free-text co-occurrence of member names in workflows/manifests.

### Baseline pattern any new exhaustive tool must match

`workgraph_search` (`mcp/search.py`) and `workgraph_files` (`mcp/files.py`)
already define the exhaustive-tool contract (ADR-0030 Surface C, as amended):

| Convention | Where |
|------------|--------|
| `source=local_scan` provenance banner | `search.py` `_format_search`; `files.py` equivalent; ADR-0030 §6 + amendment |
| Explicit per-repo omitted cap (`# omitted: N matches`) | same formatters; never silent drop |
| Timeout slicing via shared fan-out | `per_repo_timeout = max(5.0, min(15.0, timeout_seconds / n))` + `fan_out_repos` (`mcp/_fanout.py`) |
| Not routed through `merge_snippets` / `Snippet` | ADR-0030 Surface C |

A `workgraph_refs` tool, if shipped, must satisfy the same honesty axis —
not invent a fourth silent-truncation path.

## Options

| ID | Option | Shape |
|----|--------|-------|
| **(a)** | Same-file / structural co-occurrence only | Expose a group-scoped MCP tool that reuses `config_refs.py` (and/or a thin generalization of its token/structural matchers) to list hits where a symbol/member name appears under the existing same-line / field-aware rules. Fastest to ship; scope limited to what `find_config_references` / datasource scanners already understand — **not** a general IDE “Find References” across call graphs. |
| **(b)** | Cross-file reference model + new indexing pass | Build (or persist) a cross-file reference index: at minimum a **symbol table + import/call graph** (and likely definition→use edges). Query would return exhaustive refs up to an explicit cap. **This duplicates CodeGraph (and partially Graphify) functionality** that WorkGraph already orchestrates via PluginHost verbs (`query` / `explore` / `impact` / `callers`). Doing so in-process would violate the Permanent Constraint (orchestrator, not reimplementer) unless the tool is a pure thin fan-out over those CLIs with `source=cli` provenance — in which case it is not a new index, and completeness/staleness inherit provider limits. |
| **(c)** | Defer indefinitely / intentional non-goal | Document “find all references” as out of scope for WorkGraph MCP, parallel to Investigation 026/029’s disposition of gRPC/Terraform module sources: agents use `workgraph_search` (literal) + provider tools (`codegraph_explore` / Graphify) instead. |

## Tradeoffs

| Dimension | (a) Same-file co-occurrence | (b) Cross-file index / pass | (c) Non-goal |
|-----------|----------------------------|-----------------------------|--------------|
| **Determinism** | High — same inputs as correlate scanners | High if AST/CLI-deterministic; low if any fuzzy ranking sneaks in | N/A (no new tool) |
| **Offline guarantee** | Holds (in-process FS read) | Holds only if no network LLM; a home-grown index still needs disk + sync | Holds |
| **Orchestrator vs reimplementer** | Reuses existing WorkGraph scanners; does **not** claim general refs | **High risk** of reimplementing CodeGraph/Graphify unless strictly CLI-orchestrated | Compliant — pushes general refs to providers |
| **Completeness for “refs to X”** | Low/medium — config/manifest shaped only | High *if* a real symbol graph exists | Relies on other tools |
| **False-positive residual** | Bounded by R37/R38 structural carve-outs; generic per-line path still exists for non-carved files | Depends on resolver quality | None new |
| **Ship cost** | Lowest | Highest (schema, sync, staleness, tests) | Docs only |

## Decision

**Option (a) — same-file / structural co-occurrence, human decision
2026-08-22.** `workgraph_refs` reuses
`find_config_references` directly (called with `member_names=(symbol,)`,
generalizing its existing member-name matching to an arbitrary caller-given
token) rather than a third scanner or a new cross-file index. Options
(b) and (c) are not pursued.

## Consequences

- Shipped `workgraph_refs` as a `source=local_scan` tool
  (`src/workgraph/mcp/refs.py`, registered in `src/workgraph/mcp/server.py`)
  matching the `workgraph_search`/`workgraph_files` omitted-cap + timeout
  conventions (`fan_out_repos`, explicit `# omitted: N matches`, `timed_out`/
  `error` per-repo sections).
- Reuses `find_config_references` unchanged rather than a third scanner —
  no new regex/parsing logic, so the R37/R38 false-positive carve-outs
  (GitHub Actions `uses:`, Kubernetes `image:`, docker-compose `services:`)
  apply to `workgraph_refs` results automatically.
- Hard scope limits documented in the tool docstring (whole-token
  case-sensitive match, structured config files only, self-repo excluded,
  not a cross-file symbol lookup — use CodeGraph/Graphify for that).
- RISKS/BUILT/CROSS_REPO_ROADMAP's "out of scope: `workgraph_refs`" line
  (`docs/architecture/CROSS_REPO_ROADMAP.md:545`) should be updated to
  reflect this ship in a follow-up docs pass.
