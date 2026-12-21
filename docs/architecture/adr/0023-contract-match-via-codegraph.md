# ADR-0023: Contract-match call-site discovery via CodeGraph

- **Status:** Accepted
- **Date:** 2026-07-19
- **Related:** [ADR-0021](./0021-parsing-boundary-interface-defs.md),
  [ADR-0022](./0022-pluginhost-query-verb-deferral.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 3,
  [Investigation 004](../investigations/investigation-004-graphify-global-merge-quality.md),
  [Investigation 005](../investigations/investigation-005-phase15-walking-skeleton.md)

## Context

Phase 3 needs outbound HTTP call-site routes (Feign `@RequestLine`, Spring
`@{Get,Post,…}Mapping` on client interfaces) to match against provider
OpenAPI/Swagger `paths:` entries. ADR-0021 forbids workgraph growing a
general-purpose language parser and requires reusing CodeGraph for call-site
discovery.

An earlier attempt (outside this repo, without CodeGraph or real fixtures)
regex-scanned Java trees directly and recorded that as a tracked ADR-0021
deviation. This ADR replaces that approach now that CodeGraph indexes exist
on the Campaign fixtures.

### Step 0 findings (campaign-dps, 2026-07-19)

Exact CLI probes against
`~/Desktop/Campaign Project/campaign-dps`:

1. **`codegraph node getDataSnackRecommendation -p <dps>`** returns the
   method body including
   `@RequestLine("POST /recommendation/datasnack")` — annotation **values**
   are present in CodeGraph’s verbatim source output (not a separate
   structured annotation field, but available without opening the file on
   disk ourselves).
2. **`codegraph callers getDataSnackRecommendation -p <dps> -j`** returns
   `getDatasnackData` in `RecommendationServiceImpl.java` — call sites are
   available with enough context to identify the Feign method.
3. **`codegraph query RequestLine -p <dps> -j`** lists `feign.RequestLine`
   **import** nodes and thus the Feign interface files to inspect via
   `codegraph node -f <file>`.
4. CodeGraph does **not** expose a dedicated “list annotation values”
   API; values ride along in `node` / `explore` source dumps.

**Branch chosen: (1)** — CodeGraph exposes annotation values on symbols
(via `node`/`explore` source). Call-site discovery asks CodeGraph for
Feign/Spring-annotated methods and parses route strings from **that**
returned text. No repo-wide filesystem Java scan. No ADR-0021 deviation.

Provider routes remain OpenAPI/Swagger indentation scans (interface-definition
category under ADR-0021), unchanged by this decision.

## Decision

1. **Discover candidate files** with
   `codegraph query` for `RequestLine` / Spring `*Mapping` imports (`-j`).
2. **Load symbol/file source only through CodeGraph**
   (`codegraph node -f <path>` or `codegraph node <method>`).
3. **Extract route strings** with small annotation regexes applied to
   CodeGraph-returned text (not to an independent walk of `**/*.java`).
4. **Record callers** via `codegraph callers` when available, for evidence.
5. **Match** normalized call-site paths to OpenAPI path templates
   (`{id}` / `:id` / `<id>` segments). Emit `edge_type='contract_match'`.
6. **Confidence = 0.85** — not 1.0 (Phase 2 exact-token / exact-coord
   matches) and not an unexamined copy of 0.9. Justification: segment-aware
   template equality is strong structural evidence, but it is still a
   pattern match (verbs may be under-specified; OpenAPI indentation scan can
   under-extract; pathless Feign `@RequestLine("POST")` cannot match). 0.85
   sits below “exact” and above weak heuristics.

PluginHost still has no query verbs ([ADR-0022](./0022-pluginhost-query-verb-deferral.md));
Phase 3 calls the CodeGraph CLI directly, same as Phase 1.5.

## Consequences

- Phase 3 correlator requires `codegraph` on `PATH` (or `[tools.codegraph]
  binary`) and a `.codegraph/` index per member repo; missing index → skip
  that repo’s call sites with an isolated error, do not fail the group.
- Campaign group (`campaign-dps`, `binder`, `datasnack`): neither dps nor
  binder ships OpenAPI/Swagger files today, and Feign routes in dps do not
  overlap binder’s Spring controller paths. Manual route-level contract map
  for **campaign-dps ↔ binder** is therefore **empty**; correlator must emit
  **zero** `contract_match` edges for that pair (Investigation 004’s
  dps→binder signal was `supported.clients=binder`, already Phase 2
  `config_reference`). datasnack remains unverifiable on the provider side
  (stub; Investigation 005).
- Unit tests use a fake CodeGraph runner + synthetic OpenAPI fixtures; real
  Campaign verification is the exit criterion for the pair above.
