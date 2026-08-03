# Investigation 046: R40 wildcard-import blind spot — diagnosis and fix path

| Field | Value |
|-------|-------|
| Status | **Diagnosis complete, split finding.** A clean, ADR-compliant fix exists for the *provider* side (the larger half of R40's gap) — CodeGraph already exposes a first-class `route` node kind, unaffected by import style. No equivalent exists for the *consumer* (Feign) side; the only fallback (regexing `.java` files directly) is confirmed, via ADR-0023's own history, to cross ADR-0021's boundary — not recommended without a new ADR decision |
| Date | 2026-08-02 |
| Scope | Determine whether R40 (`_candidate_files`'s wildcard-import blind spot, filed during R39's live-verification) can be fixed without crossing ADR-0021's parsing-boundary line |
| Related | [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md), [ADR-0023](../architecture/adr/0023-contract-match-via-codegraph.md), R39/R40 (`docs/architecture/RISKS.md`), Investigation 045 (contract_match diagnosis), `src/workgraph/graph/codegraph_routes.py` |
| No git operations | Diagnosis/design only — no code, no ADR filed, no fix implemented |

## Step 1 — Re-verified `_candidate_files`/`_IMPORT_QUERIES` and the quantified numbers

Re-read `codegraph_routes.py` fresh: `_candidate_files` (still lines
167-187) loops `_IMPORT_QUERIES = ("RequestLine", "GetMapping",
"PostMapping", "PutMapping", "DeleteMapping", "PatchMapping")`, running
`codegraph query <name> -p <root> -l 50 -j` for each, and collects
`node.filePath` for every returned item ending in `.java` — **no filter on
`node.kind`** at all (worth flagging: this also silently admits `kind:
"method"` results whose method *name* happens to textually match the query
string, e.g. a POJO's `getMapping()` accessor — harmless today since
`_parse_routes_from_codegraph_text`'s annotation regex won't match
unrelated method bodies, but it is wasted `_file_source` cost, a minor
efficiency note, not a correctness bug, out of this investigation's scope
to fix).

Re-confirmed the quantified `campaign-admin-be` numbers this session, not
trusted from R40's filed text:

```
$ grep -rhcE "@(Get|Post|Put|Delete|Patch)Mapping\(" campaign-admin-be --include="*.java" | awk '{s+=$1} END{print s}'
20

$ codegraph query GetMapping -p campaign-admin-be -l 50 -j | ...
→ 3 import-kind results (CampaignApiController.java, CampaignMigrationApiController.java, CMSTokenClient.java)
→ 2 method-kind false-adjacent matches (getMapping()/getMappingString() accessor methods, unrelated)

$ grep -c "explicit-per-annotation-import" across 26 real @RestController files
→ 2 of 26
```

Confirmed a specific, real wildcard-import file directly:
`campaign-admin-core/.../flow/version/CampaignVersionController.java` has
`import org.springframework.web.bind.annotation.*;`, a real `@RestController`,
and 4 real `@{Get,Post}Mapping`-annotated routes — and does **not** appear
in `codegraph query GetMapping`'s or `PostMapping`'s results at all (grep
count: 0 in both). R40's finding reconfirmed exactly.

## Step 2 — Probed CodeGraph's actual query surface live (the load-bearing check)

`codegraph --help` lists `query`, `explore`, `node`, `files`, `callers`,
`callees`, `impact`, `affected` as the available commands. `codegraph query
--help` reveals a `-k, --kind <kind>` filter ("function, class, etc.") not
previously used by this codebase's `_candidate_files` at all.

Ran `codegraph explore` (not `query`) against the wildcard-import file
directly, since `explore` does semantic/structural exploration rather than
literal-name matching:

```
$ codegraph explore "@GetMapping annotated controller methods CampaignVersionController versionHistory" -p campaign-admin-be --max-files 5
```

The output's **Source Code** header line names each source file's symbols
by kind, and for `CampaignVersionController.java` it lists:

```
versionHistory(method), CampaignVersionController(class),
GET /campaign/poqVersionHistory/{campaignId}(route),
addVersionEligibleFields(method), fetchEligibleFields(method),
com.dt.cms.flow.version(namespace),
POST /campaign/addEligibleVersionFields(route),
GET /campaign/fetchEligibleFields(route),
GET /campaign/versionHistory/{versionType}/{campaignId}(route),
versionHistoryService(field)
```

**CodeGraph has a first-class node kind, `route`**, resolved for this exact
file — the one `_IMPORT_QUERIES`'s import-node approach completely misses.
Confirmed this is directly queryable, not just an `explore`-only artifact:

```
$ codegraph query "" -p campaign-admin-be -k route -l 200 -j
```

(empty-string search + `-k route` filter — confirmed this is the correct
invocation: omitting the search argument entirely errors
`missing required argument 'search'`; `"*"` as a literal search string
returns `[]`; `""` returns every route node.) Result: **24** structured
route nodes for `campaign-admin-be`, each shaped exactly like:

```json
{
  "id": "route:campaign-admin-core/.../CampaignVersionController.java:48:GET:/campaign/fetchEligibleFields",
  "kind": "route",
  "name": "GET /campaign/fetchEligibleFields",
  "filePath": "campaign-admin-core/.../CampaignVersionController.java",
  "startLine": 48
}
```

— method and path both present in `name` (space-separated, trivially
split), full `filePath`/`startLine`, **no regex parsing of source text
needed at all**.

### A second, previously-unknown accuracy gap found in the same check

`CampaignVersionController.java` has a **class-level**
`@RequestMapping("/campaign")` (confirmed directly: `grep` shows it on line
22, immediately after `@RestController` on line 21) — and CodeGraph's
`route` node correctly resolves the **prefixed** full path
(`GET /campaign/fetchEligibleFields`), not the bare method-level annotation
value (`/fetchEligibleFields`). R39's `_parse_provider_routes_from_codegraph_text`
does **not** apply class-level `@RequestMapping` prefixing — it was
designed against Investigation 045's real-fixture sample, which (checked
only 2 lines immediately preceding `@RestController`, not lines *after* it)
missed that this exact prefixing pattern is real and in use. This means
R39's regex-based provider discovery would produce an **incomplete path**
(missing the `/campaign` prefix) even for a file it successfully discovers
via the explicit-import path, wherever that file also has a class-level
`@RequestMapping`. Confirmed this is a second, distinct, real accuracy gap,
not merely a discovery-completeness one — and it does not affect
`CampaignMigrationApiController.java` (R39's one live-confirmed discovery),
which has no class-level `@RequestMapping`, so its full path is already
correctly self-contained in the method-level annotation. Both gaps (R40's
discovery blind spot and this prefixing gap) are fixed together by the same
recommended change below, since `route` nodes are already fully resolved by
CodeGraph regardless of prefixing style.

### Confirmed: `route` kind exists only for provider-side (Spring MVC), not consumer-side (Feign)

Queried `campaign-dps` (which has real, live Feign clients) the same way:
**21** `route` nodes, all from `@RestController`/`@RequestMapping`-context
provider files (`CampaignManagementApiController.java`,
`KafkaRestController.java`, etc.) — none corresponding to any outbound
Feign method. Directly checked the specific known Feign call
(`getDataSnackRecommendation`, `@RequestLine("POST /recommendation/datasnack")`)
— it does **not** appear anywhere in `route`-kind results. Tried several
plausible alternate kind names for an outbound-call equivalent
(`endpoint`, `feign_client`, `outbound_call`, `http_call`, `client_call`,
`annotation`) — every one returned `[]`. **CodeGraph has no structured,
import-independent equivalent for outbound Feign calls.** The consumer
side's wildcard-import gap (a smaller one: 9/11 explicit-import files in
`campaign-admin-be`, 4/6 in `campaign-dps`, vs. the provider side's 2/26)
has no CodeGraph-native fix available today.

## Step 3 — Fix design for the provider side (Option 1, confirmed safe)

Replace (or supplement) `discover_provider_routes`'s current
`_candidate_files` + `_file_source` + regex approach with a direct
`route`-kind query:

```
codegraph query "" -p <root> -k route -l <n> -j
```

parsing each result's `name` (split on the first space into method/path),
`filePath`, `startLine` directly into an `OpenApiRoute` — **no local regex
parsing of source text at all** for this path. This is strictly simpler
than the current implementation (removes `_parse_provider_routes_from_codegraph_text`,
`_allows_provider_mapping`, and the `_file_source` round-trip entirely for
the provider side) and fixes both R40 (wildcard-import discovery) and the
newly-found base-path-prefixing gap in the same change, since CodeGraph's
own route resolution already handles both correctly.

**Confirmed this stays cleanly inside ADR-0023's/ADR-0021's existing
boundary**: still 100% CodeGraph-mediated (a `codegraph query` CLI call,
the same primitive `_candidate_files` already uses, just with a different
`-k` filter and no local file-content regexing needed at all) — if
anything, this is a *smaller* footprint against ADR-0021 than the current
implementation, since it removes a local parsing step rather than adding
one. `-l <n>` (result limit) needs a real value above the tool's default
10 — confirmed 24/21 real routes exist per repo checked, so a limit in the
hundreds (matching `_candidate_files`'s own existing `-l 50` convention,
raised if needed) should be used, not the CLI default.

Not designed further this session (implementation, not diagnosis): whether
to keep `extract_openapi_routes`'s file-based scan as a redundant fallback
alongside this (harmless — additive-merge is already R39's established
pattern) or whether the whole provider path could rely on `route` nodes
alone; left for the implementation session to decide, since it doesn't
change this investigation's core recommendation either way.

## Step 4 — ADR-0021 boundary reasoning for the consumer-side residual (Option 2)

No CodeGraph-native answer exists for Feign call sites (Step 2). The only
remaining option is reading `.java` files' raw content directly (bypassing
CodeGraph) and regexing for the same fixed, narrow annotation family
already matched today (`@RequestLine`, Feign-context `@*Mapping`) — just
applied to file text read directly rather than text CodeGraph itself
returned.

**This crosses ADR-0021's boundary, confirmed by ADR-0023's own history,
not a fresh judgment call**: ADR-0023's Context section states plainly —
*"An earlier attempt (outside this repo, without CodeGraph or real
fixtures) regex-scanned Java trees directly and recorded that as a tracked
ADR-0021 deviation. This ADR replaces that approach now that CodeGraph
indexes exist."* Option 2 is **exactly** that earlier, explicitly-rejected
approach, reintroduced for one narrower purpose (candidate-file discovery
only, not full route extraction) — but the *mechanism* ADR-0021 draws its
line around is "reading general-purpose source directly," not "how much of
the file you read once you're in it." A narrow regex pattern doesn't change
which side of that line the *read* itself falls on. Confirmed, not
hand-waved: this is a real ADR-0021 deviation, requiring an ADR amendment
or a new ADR authorizing it explicitly before any implementation — not a
quiet workaround, exactly as the brief anticipated as a live possibility.

**Not recommended to pursue that ADR path this session**, for a reasoned
cost/benefit, not a default refusal: the consumer-side gap is smaller in
magnitude than the provider-side gap Option 1 already fully resolves (9/11
and 4/6 explicit-import coverage vs. the provider side's 2/26), and R39's
own live-verification (Investigation 045's follow-up) already found **zero
real path overlap** across the entire group *regardless* of import style,
via an exhaustive manual grep cross-reference — meaning this residual gap
currently has no live consequence to justify reopening a settled ADR
boundary. Revisit only if either (a) real signal changes (a genuine
overlapping pair emerges that this gap would hide) or (b) CodeGraph ships
a future query capability that closes it without any boundary question at
all.

## Step 5 — Real-world impact re-check (restated plainly, not inflated)

Fixing R40 has **no current live consequence** — Investigation 045's
exhaustive real-path cross-reference already accounted for every real
route regardless of import style and found zero overlap. The case for
fixing the provider side now rests entirely on foundational correctness
(a mandatory-threshold-scored gap in an already-shipped, ADR-accepted
mechanism, plus the newly-found base-path-prefixing accuracy bug) and on
being a genuinely *simpler* implementation than what it replaces — not on
an active production miss. No urgency inflation intended or warranted.

## Step 6 — One concrete recommendation

**Split recommendation, driven directly by Steps 2-4's findings:**

1. **Build the provider-side fix now (or in the next implementation
   session)**: replace `discover_provider_routes`'s regex-based extraction
   with a direct `codegraph query "" -k route -j` call. Low risk (stays
   inside CodeGraph, removes local parsing rather than adding it), fixes
   both R40's provider-side discovery gap and the newly-found base-path
   prefixing bug in one change, and is a net simplification of the
   codebase.
2. **Do not pursue the consumer-side (Feign) fix via direct file
   regexing** without first getting an explicit ADR decision authorizing
   that specific ADR-0021 deviation — confirmed via ADR-0023's own history
   that this exact approach was already tried and explicitly rejected once.
   Given zero live consequence today, recommend leaving this residual gap
   named and tracked (not silently dropped), revisited only if real signal
   or CodeGraph's own capabilities change.
3. **No ADR filed this session** — the provider-side fix needs none (stays
   inside ADR-0023's existing decision); the consumer-side path is
   explicitly *not* being pursued, so no amendment is needed for a path not
   taken.

## Non-goals not relitigated

Consistent with Investigation 045: `match_contracts`/`route_match.py` need
no changes regardless of which discovery path feeds them — both already
operate generically on `OpenApiRoute`-shaped tuples. `confidence` stays at
ADR-0023's existing 0.85, unaffected by the discovery mechanism.
