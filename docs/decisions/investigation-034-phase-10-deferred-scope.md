# Investigation 034 — Phase 10 deferred parsers: scoping, not building

| Field | Value |
|-------|-------|
| Status | **Scoping only — no code, no ADR written here.** Converts three informally "deferred" Phase 10 items into precise, file/line-anchored specs so a future session can pick one up without re-deriving context |
| Date | 2026-08-01 |
| Scope | For each of Terraform `module` sources, protobuf/gRPC `contract_match`, and docker-compose inline/flow-form `depends_on:` — state exactly what code would need to change, a rough size estimate, and whether it needs a new ADR. Does **not** re-run Investigation 026/029's live-repo feasibility scans (both dated 2026-07-30, two days old, unchanged conclusions) and does **not** implement anything |
| Related | [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md) Phase 10 deferred list, [Investigation 026](investigation-026-protobuf-grpc-contract-match-feasibility.md) (gRPC feasibility), [Investigation 029](investigation-029-terraform-module-block-feasibility.md) (Terraform feasibility), [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md) (no general-purpose language parser), [ADR-0023](../architecture/adr/0023-contract-match-via-codegraph.md) (HTTP contract-match precedent) |
| Next free ID at start | Investigation 034 (confirmed: `investigation-033-external-dependency-audit-procedure.md` is the highest existing file in `docs/decisions/`) |

## Why this exists

All three items have been sitting as a one-line "deferred" bullet in
`CROSS_REPO_ROADMAP.md`'s Phase 10 section. That's accurate but
undiscoverable — a future session (or human) has to re-read parser source
from scratch to figure out what "deferred" actually means in code terms
before doing anything. This investigation does that reading once and writes
it down, without crossing into actually building any of the three (each is a
real feature needing its own design decision, per this repo's own
"ADRs before implementation" convention — see `CLAUDE.md`/repo history).

---

## 1. Terraform `module "..." { source = ... }` blocks

**What's missing.** `src/workgraph/graph/manifests.py` already parses
`required_providers` blocks end-to-end
(`find_terraform_provider_dependencies` at
[manifests.py:283](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/manifests.py#L283), delegating
to `_parse_tf_required_providers` at
[manifests.py:321](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/manifests.py#L321) and
`_parse_tf_provider_entries` at
[manifests.py:339](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/manifests.py#L339), using the
shared brace-matching helper `_extract_braced_block` at
[manifests.py:301](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/manifests.py#L301)). There is
**no** equivalent walk for `module "<name>" { source = "..." }` blocks —
`find_terraform_provider_dependencies` only ever searches for the literal
string `"required_providers"` (manifests.py:289 via the `text.find(...)`
call inside `_parse_tf_required_providers`); a `module` block would need its
own top-level search term (`module "`) parsed the same brace-matching way,
plus classification of the resulting `source = "..."` string into one of
three shapes (registry shorthand e.g. `terraform-aws-modules/vpc/aws`,
local relative path e.g. `./modules/vpc`, or a git/HTTP source URL) —
Investigation 029's Step 2, never reached because Step 1 found zero `.tf`
files anywhere in the live fixture universe.

**Size estimate.** Small-to-medium. The brace-matching and per-repo file-walk
infrastructure is already built and reusable as-is
(`_extract_braced_block`, the `*.tf` `rglob` walk in
`find_terraform_provider_dependencies`). New work is: a `module "name" {`
search term, a `source = "..."` regex, and the three-way source-string
classifier (new — no existing precedent in this codebase to crib from).
Realistic scope: one new function pair (`find_terraform_module_sources` +
`_parse_tf_module_sources`) mirroring the existing `required_providers` pair,
plus the classifier and its own test fixtures. No new architecture, no new
edge type needed — reuses `shared_dependency_pairs`
([manifests.py](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/manifests.py):~373) if a shared
module source is treated as a `DeclaredDependency`, same as providers are.

**ADR?** **No new ADR needed.** This is a same-shape extension of an
already-ADR'd-and-shipped parsing pattern (Phase 10 slice 1, no dedicated
ADR of its own beyond the CROSS_REPO_ROADMAP entry) — it doesn't cross
ADR-0020's non-goals or ADR-0021's "no general-purpose language parser"
boundary any more than `required_providers` already does (still regex +
brace-matching, not an HCL library).

**Blocking precondition, unchanged from Investigation 029:** zero `.tf`
files exist anywhere across the live 15-repo Campaign universe as of
2026-07-30. Building this with no fixture to validate against would mean
shipping an untested classifier for a code shape that has never been seen
in this codebase's actual usage. Revisit when a real repo has one.

---

## 2. protobuf/gRPC `contract_match`

**What's missing.** Today's `contract_match` pipeline
(`src/workgraph/graph/contracts.py`) is HTTP/OpenAPI-specific end to end:
`collect_provider_routes` ([contracts.py:23](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/contracts.py#L23))
calls `extract_openapi_routes` (parses `paths:` from OpenAPI/Swagger docs,
`openapi_paths.py`); `collect_call_sites`
([contracts.py:41](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/contracts.py#L41)) calls
`CodeGraphRouteClient.discover_call_sites`
(`codegraph_routes.py`, built for ADR-0023's Feign/Spring HTTP-annotation
call-site shape — `@RequestLine`, `@{Get,Post,...}Mapping`); `match_contracts`
([contracts.py:68](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/contracts.py#L68)) matches on
HTTP path + method via `route_match.py`'s `methods_compatible`/`paths_match`.
None of this has a gRPC-shaped equivalent: no `.proto` service/method
extractor (the `extract_openapi_routes` analogue), no gRPC-stub call-site
discovery (the `CodeGraphRouteClient` analogue — a *different* CodeGraph
query shape, since gRPC call sites look like generated-stub method calls,
not HTTP-client annotations), and no service/method matcher (the
`route_match.py` analogue).

**Size estimate. Large — a parallel pipeline, not a small addition.** This
is not "add a case to an existing matcher"; it is three new modules shaped
like the three existing ones (`.proto` extractor, gRPC call-site
CodeGraph query + client, gRPC-specific matcher), because the underlying
artifact (protobuf service definitions + generated stub calls) shares
essentially no shape with OpenAPI paths + HTTP annotations. Investigation
026 flagged the CodeGraph-indexing question (can CodeGraph resolve generated
stub call sites back to the `.proto` service that generated them?) as the
first thing Step 2 would need to answer, and Step 2 was never reached.

**ADR?** **Yes, a new ADR is needed** — parallel to ADR-0023, not an
amendment to it. ADR-0023 is scoped specifically to the Feign/Spring
HTTP-annotation call-site shape; a gRPC call-site discovery mechanism is a
different CodeGraph query pattern entirely and deserves its own documented
decision, the same way ADR-0023 itself superseded an earlier non-CodeGraph
attempt.

**Blocking precondition, unchanged from Investigation 026:** zero `.proto`
files and zero gRPC-shaped manifest coordinates across every live Campaign
checkout as of 2026-07-30.

---

## 3. Docker-compose inline/flow-form `depends_on:` (and condition-mapping form)

**What's missing.** `_compose_service_hits` in
[config_refs.py:112](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/config_refs.py#L112) is a
line-by-line indentation state machine that already handles block-list-form
`depends_on:` (a `mode == "depends_on"` branch matching `- name` lines, set
at [config_refs.py:210-211](https://github.com/dream-achiever/workgraph/blob/main/src/workgraph/graph/config_refs.py#L210)).
Two forms are explicitly unhandled, per the function's own docstring
(config_refs.py:117-121):

- **Inline/flow form** — `depends_on: [a, b]` on one line. Today's parser
  only recognizes the block-scalar opener (`^depends_on\s*:\s*$` at
  config_refs.py:210), so a same-line `[...]` value falls through entirely
  unmatched — it's neither the `mode == "depends_on"` branch nor any other
  branch. Needs a new `elif` before/alongside line 210 matching
  `^depends_on\s*:\s*\[.*\]\s*$`, splitting the bracketed list on commas.
- **Condition-mapping form** — `depends_on:\n  svc:\n    condition:
  service_healthy`. Here each dependency is itself a nested mapping key
  (`svc:`), not a `- svc` list item, so the existing `stripped.startswith("- ")`
  check at config_refs.py:167 never fires; the service name is the first
  non-comment line inside the `depends_on:` block at one indent level deeper
  than the block opener, which the state machine doesn't currently track
  (it only tracks "in depends_on mode", not "expecting a list item vs. a
  mapping key" within that mode).

**Size estimate. Small.** Both forms live inside the same function and
follow the same indentation-state-machine technique already in place; no
new modules, no new file walk, no new edge type (`ConfigHit`/
`config_reference` unchanged). The inline form is close to a one-line regex
addition; the condition-mapping form needs a few more lines of state
(distinguish "next line is a list item" vs "next line is a mapping key"
inside `depends_on` mode) but no new architecture.

**ADR?** **No.** Same-file, same-function extension of an already-shipped,
non-ADR'd parser (Phase 10 slice 2 shipped without a dedicated ADR beyond
the CROSS_REPO_ROADMAP entry); doesn't touch ADR-0020's non-goals.

**Blocking precondition:** none, unlike the other two — compose files with
these forms plausibly exist or could exist in the live fixture set. This is
the one item of the three not gated on "no signal to build against"; it's
simply not yet prioritized. A future session picking this up should first
confirm via a fresh grep of the live Campaign compose files whether either
form is actually present before investing in it, so the fix is validated
against a real fixture rather than only synthetic ones.

---

## Explicit non-actions (this investigation)

- No code changes to `manifests.py`, `contracts.py`, `config_refs.py`, or
  any other parser.
- No new ADR written (two of the three items are scoped as *needing* one —
  writing that ADR is separate, future work).
- No re-run of Investigation 026/029's live-repo scans — their 2026-07-30
  zero-signal findings are treated as current (two days old, no member-repo
  changes reported since).
- No implementation prompt or task-list beyond the size estimates above.

## Hit / miss

| Check | Result |
|-------|--------|
| Precise file/line references for all three items, not just prose description | **Hit** — manifests.py, contracts.py, config_refs.py all cited with function names and line numbers |
| Size/complexity estimate for all three | **Hit** — small/medium (Terraform), large (gRPC), small (compose) |
| ADR-need determination for all three, with reasoning | **Hit** — no (Terraform, extension of shipped pattern), yes (gRPC, new call-site discovery mechanism parallel to ADR-0023), no (compose, same-function extension) |
| Did not implement any of the three | **Hit** |
| Did not re-derive Investigation 026/029's feasibility conclusions from scratch | **Hit** — cited and dated instead |
