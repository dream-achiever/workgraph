# ADR-0034: R40 consumer-side (Feign) wildcard-import fallback — narrow ADR-0021 exception

- **Status:** Accepted
- **Date:** 2026-08-08
- **Related:** [ADR-0021](./0021-parsing-boundary-interface-defs.md),
  [ADR-0023](./0023-contract-match-via-codegraph.md), R40
  (`docs/architecture/RISKS.md`),
  [Investigation 046](../investigations/investigation-046-r40-wildcard-import-candidate-file-gap.md),
  `src/workgraph/graph/codegraph_routes.py`

## Context

R40 (filed 2026-08-02, provider-side mitigated 2026-08-03) found that
`CodeGraphRouteClient._candidate_files`'s import-node query
(`_IMPORT_QUERIES`, run via `codegraph query <Name> -j`) only indexes
exact per-annotation imports and silently misses `.java` files using a
wildcard import (`import org.springframework.web.bind.annotation.*;`).
The provider side was fixed by switching `discover_provider_routes` to
CodeGraph's native `route` node kind, which resolves independent of
import style. Investigation 046 confirmed **no equivalent node kind
exists for outbound Feign calls** (six plausible kind names tried, all
empty) — there is no CodeGraph-native fix for the consumer side.

Investigation 046 Step 4 reasoned that the only remaining option —
reading `.java` file content directly and regexing for the existing
Feign annotation family — crosses [ADR-0021](./0021-parsing-boundary-interface-defs.md)'s
parsing boundary. It cited [ADR-0023](./0023-contract-match-via-codegraph.md)'s
own Context section, which records that an earlier direct-regex-scan
attempt was explicitly rejected and replaced once CodeGraph indexes
existed. Investigation 046 correctly declined to implement that fallback
without an explicit ADR, and recommended leaving the consumer-side
residual open pending a product-owner decision. This ADR is that
decision.

### New finding this session: candidate-file listing does not require a filesystem walk

Investigation 046's Step 2 tool probe noted `codegraph --help` lists a
`files` command but did not explore it. Probed it live against the real
`campaign-admin-be` checkout before writing this decision:

```
$ codegraph files -p . --pattern "*.java" -j | jq length
1561
$ find . -name "*.java" -not -path "*/target/*" -not -path "*/build/*" | wc -l
1561
$ codegraph files -p . --pattern "*CampaignVersionController*" -j
[{"path": "campaign-admin-core/.../CampaignVersionController.java", ...}]
```

`codegraph files --pattern "*.java" -j` returns a complete, untruncated
listing of every `.java` file in the index (count matches a filesystem
`find` exactly) — including the known wildcard-import file R40/Investigation
046 used as its confirming example — and it is resolved from the index,
independent of import style. This closes the gap Investigation 046 left
open: candidate-file **identification** for the fallback set does not
need an independent filesystem walk after all. Only the file-**content**
read, for a confirmed miss, remains a genuine boundary crossing.

## Decision

**Accepted.** `CodeGraphRouteClient` may add a narrow, fallback-only
consumer-side candidate-file path, bound by all four conditions below
simultaneously:

1. **Signal scope.** Only the existing Feign annotation family already
   matched by `_REQUEST_LINE`, `_SPRING_MAP`, `_SPRING_MAP_PATH_ONLY`,
   gated by the existing `_allows_spring_mapping` logic, may be
   extracted from fallback-read text. No new annotation, pattern, or
   extraction target is authorized.

2. **Fallback-only, CodeGraph-first.** `_candidate_files`'s import-node
   query always runs first and is unchanged. Candidate-file
   *identification* for the fallback set is done via
   `codegraph files -p <root> --pattern "*.java" -j` — a CodeGraph
   index-mediated listing, confirmed above to be complete and
   import-style-independent — never an independent filesystem walk
   (no `Path.rglob`/`glob` over the checkout). The fallback set is the
   files that listing returns minus the files `_candidate_files`
   already found. Only for that confirmed-miss set is a direct
   file-**content** read (bypassing CodeGraph) permitted.

3. **No new deviation elsewhere.** This authorizes exactly one signal
   source — consumer-side Feign candidate-file discovery in
   `discover_call_sites` — and nothing else. `discover_provider_routes`
   and every other CodeGraph-mediated path in this codebase are
   untouched. This is not a general reopening of ADR-0021.

4. **Product-owner decision.** This ADR is an explicit, scoped exception
   granted by the product owner for this one gap, not a re-derivation or
   reinterpretation of ADR-0021's boundary reasoning. ADR-0021's general
   rule — workgraph does not grow a general-purpose language parser —
   stands unchanged everywhere else.

## Consequences

- `discover_call_sites` gains a bounded, additive fallback: files
  confirmed missed by the import-node query but present in CodeGraph's
  own file listing get their content read directly from disk once, and
  the existing Feign regex family applied unchanged. `discover_provider_routes`
  is untouched.
- This is a real, logged ADR-0021 deviation — not eliminated by the
  `files`-command finding above, only narrowed to the content read
  itself. It must not be cited as precedent for any other file-content
  bypass; any future proposal to cross ADR-0021's boundary elsewhere
  needs its own ADR.
- Graceful degradation is required: an unreadable file, a file with no
  matching annotation, or malformed content must not raise — skip
  silently, consistent with `_file_source`'s existing failure
  convention.
- Should CodeGraph ever ship a native outbound-call/Feign node kind
  (mirroring `route` for providers), this fallback should be retired in
  favor of it. Not scheduled by this ADR — noted as the natural
  supersession path.
