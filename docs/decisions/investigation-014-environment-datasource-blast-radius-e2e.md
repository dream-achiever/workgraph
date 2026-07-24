# Investigation 014 — Environment pairing + datasource blast radius, end to end

| Field | Value |
|-------|-------|
| Status | Findings — confirms ADR-0032 Surface B ships the exact EM scenario, end to end |
| Date | 2026-07-24 |
| Scope | Prove, on a real fixture (not just unit tests in isolation), that the `datasource_refs` scanner + `identity_key` (Investigation 013) + `EnvironmentStore` + the blast-radius datasource hop together answer the EM brief's original scenario: a Mongo field rename in `Binder-MTV` traces to `Campaign-DPS-MTV`, is correctly annotated `ENV-PAIRED`, and the `-DE` pairing is surfaced but never silently merged with it — while ADR-0029's existing same-origin suppression for `cross_repo_edges` keeps working unchanged on the very same fixture |
| Related | [ADR-0032](../architecture/adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md) Surface B; [Investigation 013](investigation-013-datasource-identity-collision.md) (`identity_key`); [Investigation 010](investigation-010-same-origin-worktree-group-pollution.md) / [012](investigation-012-multi-worktree-correctness.md) (the `campaign-dps` + `campaign-dps-mtv` + `binder` fixture this one extends); `src/workgraph/graph/config_refs.py`, `src/workgraph/graph/store.py`, `src/workgraph/discovery/environments.py`, `src/workgraph/graph/blast_radius.py` |
| Method | Real fixture — actual `git init` + `git worktree add` (linked worktrees, not independent clones; matches `WORKTREE.md`'s model), real `correlate_group` run (not hand-inserted rows), real `build_blast_radius` call. Probe script (ephemeral `tempfile.mkdtemp`, not committed — same convention as Investigation 013's own probe) |
| Next free IDs at start | Investigation **014** (after 013); no new ADR — this is a fixture proof of an already-accepted design, not a new decision |

## Why a fourth fixture repo, not three

Investigation 010/012 already exercise `campaign-dps` + `campaign-dps-mtv` + `binder`
(one `binder` branch only). ADR-0032's own scenario needs **two branches of
each** service (`Binder-DE`/`Binder-MTV`, `CDPS-DE`/`CDPS-MTV`) so there is an
actual wrong pairing (`Binder-MTV` × `CDPS-DE`) available to *not* silently
merge with the right one (`Binder-MTV` × `CDPS-MTV`). This investigation adds
the second `binder` branch and the second `campaign-dps` branch together,
as linked git worktrees of one origin each (`git worktree add`), not
independent clones — same-origin worktrees are exactly the shape ADR-0029
already has a suppression rule for, and this fixture deliberately keeps that
rule in the loop rather than sidestepping it.

## Fixture

| Repo (worktree) | Origin | Branch | Environment |
|---|---|---|---|
| `binder-de` | `binder` (main checkout) | `Binder-DE` | `DE` |
| `binder-mtv` | `binder` (linked worktree) | `Binder-MTV` | `MTV` |
| `campaign-dps-de` | `campaign-dps` (main checkout) | `CDPS-DE` | `DE` |
| `campaign-dps-mtv` | `campaign-dps` (linked worktree) | `CDPS-MTV` | `MTV` |

All four repos declare the **same** Mongo config literal — matching the EM
brief's own framing ("both branches of `binder` share one MongoDB"): the
physical datastore genuinely is shared across `DE` and `MTV`; only the
*deployment pairing* differs, which is exactly what `environments` — not
`identity_key` — is responsible for distinguishing.

```properties
spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017
spring.data.mongodb.database=campaign
spring.data.mongodb.collection-name=campaigns
```

Group `campaign` = all four. Environments: `DE` = {`binder-de`,
`campaign-dps-de`}, `MTV` = {`binder-mtv`, `campaign-dps-mtv`} — the same
`repos environment suggest` / `add --confirm` shape shipped this session
would propose from these branch names (`-DE`/`-MTV` suffix clustering,
different-origin members).

## Part 1 — `correlate_group` still suppresses same-origin `cross_repo_edges` correctly

Real `correlate_group(groups, edges, "campaign", datasources=datasource_store)`
run against the fixture (not hand-inserted rows):

```text
edge_count: 0
config_reference: 0
same_origin_pairs_suppressed: ['binder-de↔binder-mtv', 'campaign-dps-de↔campaign-dps-mtv']
same_origin_note: same-origin member pairs suppressed for cross_repo_edges (ADR-0029): binder-de↔binder-mtv, campaign-dps-de↔campaign-dps-mtv
errors: []
```

Confirmed: ADR-0029's same-origin suppression is unaffected by this session's
changes — the two same-origin worktree pairs still produce **zero**
`cross_repo_edges` (there is nothing else to correlate on in this fixture:
no shared manifests, no cross-repo config-name tokens, no `contract_match`).
This matters because the datasource scanner in Part 2 runs *inside the same
`correlate_group` call* — proving the new scan path does not reintroduce the
Investigation 010 pollution failure class it sits right next to.

## Part 2 — `datasource_ids_for_repo` unifies all four repos into one row

```text
datasource: kind=mongo_collection name=campaigns identity_key=mongo-prod.internal/campaign::campaigns
  ref repo_key=.../binder-de        symbol_ref=application.properties:3
  ref repo_key=.../binder-mtv       symbol_ref=application.properties:3
  ref repo_key=.../campaign-dps-de  symbol_ref=application.properties:3
  ref repo_key=.../campaign-dps-mtv symbol_ref=application.properties:3
```

One `datasources` row, four `datasource_references` rows — correctly unified
(Investigation 013's qualified `identity_key`, not name-only, is what makes
this safe rather than a name collision).

## Part 3 — `workgraph_blast_radius(binder-mtv, CampaignDocument)`, real output

```text
## Shared-datasource hops (source=edge_store, ADR-0032 Surface B)
### binder-de
[datasource_hop source=edge_store kind=mongo_collection name=campaigns SHARED RESOURCE - different environment pairing]
symbol_ref=application.properties:3

### campaign-dps-de
[datasource_hop source=edge_store kind=mongo_collection name=campaigns SHARED RESOURCE - different environment pairing]
symbol_ref=application.properties:3

### campaign-dps-mtv
[datasource_hop source=edge_store kind=mongo_collection name=campaigns ENV-PAIRED]
symbol_ref=application.properties:3
```

(Full response also includes the `## Cross-repo hops (source=edge_store)`
section, which correctly reads `(no cross_repo_edges from this repo)` —
consistent with Part 1's `edge_count: 0`.)

## Hit / miss summary against the exit criterion

| Check | Observed? |
|-------|-----------|
| `campaign-dps-mtv` surfaced and labeled `ENV-PAIRED` (high confidence) | **Hit** |
| `binder-de` surfaced (same physical Mongo, different environment) — not silently dropped | **Hit** |
| `campaign-dps-de` surfaced (same physical Mongo, different environment) — not silently dropped | **Hit** |
| None of the three neighbors merged into one undifferentiated bucket — each labeled independently | **Hit** |
| `cross_repo_edges` (ADR-0029) same-origin suppression still holds on the same fixture | **Hit** |
| Datasource hop is *not* same-origin-suppressed (a real, intentional difference from `cross_repo_edges`) — `binder-de` still surfaces from `binder-mtv`'s seed despite being the same origin | **Hit** — by design; see `correlate.py`'s `correlate_group` docstring |

## Known limitation, inherited from Investigation 013, not touched here

This fixture's four repos share one literal Mongo URI, so `identity_key`'s
host-list normalization is exercised at its simplest (single host, no
replica set). The accepted partial-vs-full-host-subset limitation
(Investigation 013 addendum) and the flagged-but-not-implemented
`replicaSet=` preference are unaffected by this investigation and remain
exactly as documented there — this write-up does not reopen that question.

## Outcome

Confirmed, end to end, on a real (not synthetic-in-the-loose-sense —
genuine `git worktree`) fixture: Phase 8B's exit criterion holds. No new
decision produced; this is a proof of the design ADR-0032 already accepted,
not a new choice.
