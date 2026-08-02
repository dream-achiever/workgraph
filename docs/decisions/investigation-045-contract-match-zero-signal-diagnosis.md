# Investigation 045: `contract_match` zero-signal diagnosis (drift detection: not reached)

| Field | Value |
|-------|-------|
| Status | **Diagnosis complete — Phase 1 finding is (b), a confirmed coverage gap, not (a) a real-signal absence.** Phase 2 (drift-detection design) explicitly **not attempted**, per this investigation's own branching instruction |
| Date | 2026-08-02 |
| Scope | Diagnose why `contract_match` has been zero across every real measurement to date, before considering OpenAPI schema-drift detection as an extension of it |
| Related | [ADR-0023](../architecture/adr/0023-contract-match-via-codegraph.md), [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md), Investigation 017/019/038 (prior zero-count observations), Investigation 022 (structurally analogous precedent: real config existed, wrong key patterns), `src/workgraph/graph/contracts.py`, `src/workgraph/graph/codegraph_routes.py`, `src/workgraph/graph/openapi_paths.py`, `src/workgraph/graph/route_match.py` |
| New RISKS.md row | **R39** — confirmed empirically this session, filed as observed-not-yet-mitigated (diagnosis only, no code shipped) |

## Why this investigation is diagnosis-only, by design

Per the brief: Phase 2 (drift-detection design) only proceeds if Phase 1
finds (a) — a genuine real-signal absence with no evidence of a latent
mechanism defect (Investigation 040's shape) — or finds nothing blocking.
Phase 1 below finds (b) instead — a confirmed coverage gap in an
already-shipped, ADR-accepted mechanism — so Phase 2 is explicitly not
attempted this session, exactly as instructed. This is a complete,
legitimate result on its own, matching Investigation 039's precedent for a
diagnosis-only outcome.

## Phase 1, Step 1 — Re-derived live workspace: `contract_match` still zero

`workgraph doctor` (daemon surface) + direct query of the live
`workgraph.sqlite3`:

```
SELECT edge_type, COUNT(*) FROM cross_repo_edges GROUP BY edge_type;
  change_coupling    | 20
  config_reference    | 1032
  shared_dependency   | 234
```

**`contract_match` does not appear at all** — confirmed zero, consistent
with Investigation 017 ("no `contract_match` rows"), Investigation 019
("no `contract_match` — consistent with Investigation 017's note"), and
Investigation 038 ("`contract_match` 0" out of 1,284 edges then). 17 active
repos, 11 in `Campaign Project`, no drift from Investigations 037/038/040/
043/044.

## Phase 1, Step 2 — Re-verified the mechanism from current source

`src/workgraph/graph/contracts.py::match_contracts` requires, for every
edge: a `CallSiteRoute` from `collect_call_sites` (consumer) **and** a
matching `OpenApiRoute` from `collect_provider_routes` (provider), with
compatible method (`route_match.methods_compatible`) and path
(`route_match.paths_match`). Both sides re-verified independently:

- **Consumer side** (`codegraph_routes.py::CodeGraphRouteClient.discover_call_sites`):
  asks CodeGraph for `RequestLine`/`{Get,Post,Put,Delete,Patch}Mapping`
  import nodes to find candidate files, fetches each file's full source via
  `codegraph node -f`, then regexes the returned text for
  `@RequestLine(...)`/Spring `@*Mapping(...)` annotation values. Spring
  `@*Mapping` is only trusted as an *outbound* signal when the file/text
  mentions Feign (`_allows_spring_mapping`) — correctly excluding ordinary
  MVC controllers from being misread as outbound calls. This matches
  ADR-0023's Decision section exactly; unchanged since 2026-07-19.
- **Provider side** (`openapi_paths.py::extract_openapi_routes`): scans
  only files named `openapi.yaml`/`.yml`/`swagger.yaml`/`.yml`, or any
  `.yaml`/`.yml` file whose *filename* contains "openapi" or "swagger".
  **No CodeGraph query of any kind is ever made for the provider side** —
  confirmed by reading `collect_provider_routes` in full: its only call is
  to `extract_openapi_routes`.

Both match ADR-0023's own text: "Provider routes remain OpenAPI/Swagger
indentation scans... unchanged by this decision" — i.e., ADR-0023 only
ever redesigned the *consumer* side; the provider side was inherited as-is
from before Phase 3 and never revisited.

## Phase 1, Step 3 — Probed both sides directly against the real workspace

**Consumer side confirmed live and working**, not just via grep — ran the
exact CodeGraph commands `discover_call_sites` issues, against the real
`campaign-dps` checkout:

```
$ codegraph query RequestLine -p ".../campaign-dps" -l 5 -j
→ real import nodes, e.g. .../feign_clients/RecommendationApiFeignClient.java

$ codegraph node -p ".../campaign-dps" -f ".../RecommendationApiFeignClient.java" --limit 30
→ real source, line 16: @RequestLine("POST /recommendation/datasnack")
```

This is the exact ADR-0023 Step 0 probe, re-run today, with the same
result — CodeGraph correctly returns real Feign-annotated call sites, and
the file-fetch + regex path that turns them into `CallSiteRoute` objects
would work correctly against this real output.

**Grep-confirmed consumer signal is real and substantial across the
current (larger) group**, not just the one method ADR-0023 originally
checked:

| Repo | Feign-tagged files | `@RequestLine` sample paths |
|------|--------------------|-------------------------------|
| campaign-admin-be | 32 | `/experiments/*`, `/api/v1/users`, `/fetchById`, `/coupon/admin/api/v1/*`, `/reset/wrongTag`, `*/dagRuns` |
| campaign-dps | 12 | `/recommendation/datasnack`, `/token` |
| binder | 1 | — |
| tasker | 2 | — |

**Provider side confirmed zero, both by the current mechanism's own
definition and empirically**: zero `openapi.yaml`/`.yml`/`swagger.yaml`/
`.yml`-named files (or any `.yaml`/`.yml` filename containing those
strings) exist anywhere across all 11 `Campaign Project` members. `.codegraph/`
indexes exist for all 11 (confirmed — the CodeGraph-availability
precondition is satisfied everywhere, not a factor here).

**But real provider-shaped signal does exist, in a form the mechanism
never looks for**: `@RestController` classes with `@GetMapping`/
`@PostMapping`/etc. annotations — the idiomatic, actual way this
Spring-Boot-based codebase declares its provided routes (no hand-maintained
OpenAPI YAML anywhere, which is unsurprising — that's a spec-first pattern
most real Spring codebases don't use, favoring annotation-first with
runtime-generated docs instead):

| Repo | `@RestController` files | Sample declared routes |
|------|--------------------------|--------------------------|
| campaign-admin-be | 26 | `/addEligibleVersionFields`, `/fetchEligibleFields`, `/versionHistory/{versionType}/{campaignId}`, `/campaign/api/v1/migrate-data` |
| campaign-dps | 7 | `/oa-inAppBanner/api/v1..v6/campaigns` (+ variants), `/campaign/api/v1..v3/fetchCampaigns`, `/oa-userSegment/api/v1/validate` |
| binder | 1 | `/fix/services`, `/poland/consent` |
| offer-selector-service | 1 | (none extracted with method-level annotations in the file checked) |
| tasker | 2 | (routes present but commented out in the file checked) |

**This settles Phase 1 as finding (b), not (a)**: the reason
`contract_match` is zero is not "no repo has both a consumer and a
provider side" — real consumer signal is abundant (campaign-admin-be alone
has 32 Feign-annotated files) and real provider signal is also abundant
(37 `@RestController` files across 5 repos) — it's that the **provider
half of the mechanism only recognizes one narrow declaration style
(static OpenAPI/Swagger YAML) that this real codebase never uses**, while
the actual declaration style it does use (annotations) is only ever
scanned on the consumer side, never the provider side. Structurally
identical in shape to Investigation 022's finding (R21): real config
existed abundantly, just not in the exact pattern the code searched for —
not a "build it, nothing to check against" case like Investigations
026/029/040.

### Important nuance: not a fresh discovery, but never revisited at scale

ADR-0023's own **Consequences** section (2026-07-19, its own creation
date) already documented, for the *original* 3-repo real fixture
(`campaign-dps`, `binder`, `datasnack`): *"neither dps nor binder ships
OpenAPI/Swagger files today, **and Feign routes in dps do not overlap
binder's Spring controller paths**. Manual route-level contract map for
campaign-dps ↔ binder is therefore empty; correlator must emit zero
`contract_match` edges for that pair."* This shows the ADR's authors *did*
manually check Spring controller paths as a candidate provider source at
design time, for that narrow original pair, and correctly predicted zero
overlap — the zero-edges outcome for that specific pair was expected and
documented from day one, not a bug.

What's changed since: the real group has grown from 3 repos to 11, with
`campaign-admin-be` (0 members, 0 Feign/controller files at ADR-0023's
writing — it wasn't yet a group member) now contributing the single
largest slice of both consumer and provider annotation signal in the
entire group. **This larger real signal has never been rechecked against
the original design-time conclusion.** A representative spot-check this
session (Feign paths above vs. `@RestController` paths above, e.g.
`/coupon/admin/api/v1/fetch/offers` vs. campaign-dps's
`/oa-inAppBanner/oa-coupon/api/v1/validate/*/rules`) found no overlapping
pair in the sample checked — **not an exhaustive cross-reference of every
consumer/provider pair across all 11 repos**, stated as an honest scope
boundary, not a claim that fixing the gap would definitely produce a live
edge today. The structural gap (RestController annotations never
extracted as provider routes, at all, anywhere) is the confirmed finding
regardless of whether any specific pair happens to overlap right now.

## Finding, stated plainly

**(b) — a confirmed coverage gap**, not (a). `contract_match`'s
zero-edges outcome is not evidence of a real-signal absence in this
workspace (the opposite: both a real consumer and a real provider
declaration style exist, abundantly, in real non-stub repos) — it is
evidence that the provider-side extraction mechanism recognizes only one
declaration convention (OpenAPI/Swagger YAML) that this real codebase does
not use, while never scanning the convention it actually does use
(`@RestController` annotations), despite CodeGraph already being queried
for the structurally identical consumer-side annotation family in the same
file (`contracts.py`/`codegraph_routes.py`).

**Recommendation, per the brief's explicit branching instruction**: fix
this coverage gap before any drift-detection work is considered — building
schema-diffing on top of a base mechanism that has *never once* matched in
production, for a reason now shown to be fixable (not structurally
blocked, unlike Investigation 040's Maven-lockfile wall), would validate
the new mechanism against nothing real. This is the priority, not a
parallel or deferred track.

**Fix shape identified, not built this session** (design/diagnose-only
scope): add a symmetric CodeGraph-based provider-route discovery function
— `discover_provider_routes` or similar — querying CodeGraph for
`RestController` (and `RequestMapping`) import/annotation usage the same
way `discover_call_sites` already queries for `RequestLine`/`*Mapping`,
extracting `@GetMapping`/etc. route strings from `@RestController`-context
files (mirroring `_allows_spring_mapping`'s existing Feign-context gate,
inverted: trust `@*Mapping` as a *provider* route only in
`@RestController`-context files, not Feign-client-context ones — the two
gates are natural complements of the same annotation family, not new
logic). `collect_provider_routes` would then merge CodeGraph-discovered
routes with the existing OpenAPI/Swagger file scan (both are legitimate,
non-overlapping provider-declaration styles — this fix should be additive,
not a replacement, since a repo could plausibly use either or both).
`match_contracts`/`route_match.py` need no changes — both already operate
generically on `OpenApiRoute`-shaped tuples regardless of where they came
from.

## Explicit non-goals for this session

- **Phase 2 (schema-shape drift detection) is not designed here** — the
  brief's own branching condition for reaching it was not met.
- **The fix above is not implemented** — diagnosis/design-only scope, per
  the brief.
- **Not an exhaustive path-by-path cross-reference** of every real
  consumer/provider pair across all 11 repos — a representative sample was
  checked; the structural finding (RestController annotations never
  scanned) stands independent of whether any specific pair currently
  overlaps.
- **GraphQL/gRPC provider styles**: out of scope, unrelated to this
  specific REST/Feign-shaped finding; Investigation 026 already covers
  protobuf/gRPC separately (zero real signal, deferred).

## Non-goals not relitigated

Consistent with ADR-0021 (interface-definition/manifest parsing is
workgraph's job, general language parsing is not — the recommended fix
stays squarely on the CodeGraph-query + regex-on-returned-text pattern
ADR-0023 already established, no new parsing category), and ADR-0020
(the recommended fix surfaces already-declared annotation values, no
inference, `confidence` unchanged at ADR-0023's existing 0.85 — segment-
aware structural matching, not exact-token equality, hence lower than
`config_reference`'s 1.0 already).
