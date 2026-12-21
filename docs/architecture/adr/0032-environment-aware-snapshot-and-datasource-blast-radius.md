# ADR-0032: Environment-aware snapshot isolation and cross-repo datasource blast radius

- **Status:** Accepted — supersedes [ADR-0025](./0025-branch-commit-dimension-honesty.md);
  amends the non-goals table in [ADR-0020](./0020-cross-repo-scope-and-non-goals.md)
- **Date:** 2026-07-23
- **Related:** [ADR-0020](./0020-cross-repo-scope-and-non-goals.md),
  [ADR-0025](./0025-branch-commit-dimension-honesty.md),
  [ADR-0029](./0029-same-origin-worktree-group-pollution.md),
  [ADR-0030](./0030-context-assembly-honesty.md),
  [ADR-0031](./0031-worktree-freshness-ancestry.md),
  [WORKTREE.md](../WORKTREE.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md),
  [Investigation 010](../investigations/investigation-010-same-origin-worktree-group-pollution.md),
  [Investigation 012](../investigations/investigation-012-multi-worktree-correctness.md),
  [Investigation 013](../investigations/investigation-013-datasource-identity-collision.md),
  `src/workgraph/discovery/groups.py`, `src/workgraph/graph/correlate.py`,
  `src/workgraph/graph/store.py`, `src/workgraph/graph/config_refs.py`,
  `src/workgraph/mcp/freshness.py`, `src/workgraph/db/__init__.py`

## Context

An engineering manager posed a concrete scenario: two coupled microservices,
`campaign-dps` (branches `CDPS-DE`, `CDPS-MTV`) and `binder` (branches
`Binder-DE`, `Binder-MTV`), opened simultaneously as Git worktrees in one
workspace. The valid deployment pairings are `CDPS-DE`↔`Binder-DE` and
`CDPS-MTV`↔`Binder-MTV`; both branches of `binder` share one MongoDB. A
Mongo schema change in `Binder-MTV` should be traceable to affected symbols
in `Campaign-DPS-MTV`, without an agent ever pairing `CDPS-MTV` against
`Binder-DE` by accident.

This is the same fixture already exercised by Investigation 010/012
(`campaign-dps` + `campaign-dps-mtv` + `binder`), extended with a second
`binder` branch and a real shared datastore. It runs directly into two
already-accepted decisions:

1. **ADR-0025** chose "single live snapshot + honest staleness" over a
   versioned/branch-dimensioned `cross_repo_edges` store, and only
   *reactively* reports `STALE` if a query lands mid-resync — it does not
   prevent a query from observing a torn write.
2. **ADR-0020** scopes blast radius to "the symbol/API level, with file:line
   evidence" and lists "impact analysis at the service/deploy level" as an
   explicit non-goal (workgraph.ai's territory, not this project's).
3. `WORKTREE.md` §11 lists "branch-dimensioned `cross_repo_edges` store" as
   **Rejected**, citing ADR-0025.

Two things are true at once: the reasoning behind ADR-0025 and ADR-0020 was
sound for the problems they addressed (avoiding an unbounded versioned-edge
store; not chasing workgraph.ai's cloud-ontology scope), and neither
decision anticipated *atomic publication* of a still-single snapshot, or a
*typed shared-resource node* (a Mongo collection, a Kafka topic) as the hop
that legitimately connects two repos' symbol-level evidence. Both gaps are
closeable without reopening what those ADRs actually rejected.

| Option | Shape | Cost |
|--------|-------|------|
| **Leave ADR-0025/0020 as-is, work around them** | Build environment pairing and datasource nodes as a bolt-on layer that never touches `cross_repo_edges` or the non-goals table | Avoids a formal supersession, but the two surfaces below genuinely require schema/scope changes those ADRs foreclose; a bolt-on would either duplicate `cross_repo_edges` machinery or silently ignore ADR-0020's wording |
| **Adopt ADR-0025 Option A (full versioned/branch-dimensioned store)** | Add `src_commit`/`dst_commit`, retain historical edge rows | Reintroduces the migration/retention/query-complexity cost ADR-0025 explicitly rejected, for a problem (race-condition honesty) that doesn't need history — only atomicity |
| **Supersede ADR-0025 with generation-based atomic publication; amend ADR-0020's service/deploy row (this ADR)** | Keep one live snapshot (no history), but publish it atomically and let a query pin to one generation for its lifetime; add typed datasource nodes whose blast-radius output stays symbol/file:line evidence, just aggregated across a shared-resource hop | New tables and one new column; no history retention; the scope amendment is one row, not a wholesale reversal |

## Decision

Split into two surfaces, following the pattern of ADR-0030.

### Surface A — supersede ADR-0025: generation-based atomic snapshot publication

ADR-0025's core call — **one live snapshot, no retained history** — stands.
What changes is how that snapshot is published and read.

1. Add a `generation INTEGER NOT NULL` counter on `repo_groups`, incremented
   once per successful `correlate_group` run for that group.
2. `cross_repo_edges` gains a `generation INTEGER NOT NULL` column, stamped
   at write time. `replace_group_edges` writes the new generation's rows and
   retires the prior generation's rows for that `group_id` inside **one
   transaction** — an atomic publish, not the current
   delete-then-insert-then-hope sequence.
3. MCP calls that read cross-repo edges (`workgraph_context`, blast-radius,
   affected-tests) resolve the current generation **once** at call start and
   read against it for the lifetime of that call. This replaces "mid-resync
   queries report STALE" (ADR-0025 point 3, reactive) with "queries never
   observe a mix of two generations" (preventive).

   **Mechanism resolved (2026-07-24, `workgraph_blast_radius` slice
   implemented; verified empirically, not assumed):** two mechanisms were
   real candidates — (a) wrap the whole call's reads in one SQLite read
   transaction and rely on snapshot isolation, or (b) read the generation
   once, compare again before returning, and warn-loud if it advanced.
   **Chose (a)**: `Database.read_transaction()` issues an explicit `BEGIN`
   before the call's first read and `COMMIT` after its last, on the one
   connection each MCP tool call already opens per-call
   (`mcp/server.py:_open()`). Confirmed empirically (`tests/
   test_generation_pinning.py`, a real race using a `threading.Event`-paused
   writer thread — not a sequential-only test) that this prevents the actual
   failure mode: `build_blast_radius` reads `cross_repo_edges` **twice**
   (early, for the impact hops; late, for the displayed snapshot line), and
   without pinning, a `correlate_group` publish landing in that window made
   the late read report the *new* generation's timestamp paired with hop
   data computed from the *old* generation's edges — a torn, self-
   contradictory response. With `read_transaction()`, the late read stays
   pinned to the same snapshot as the early one. Mechanism (b) was not
   implemented — (a) gives a stronger guarantee (impossible, not merely
   flagged) once WAL mode is confirmed active (it already is; `Database.
   connect()` sets `journal_mode=WAL` — verified via `PRAGMA journal_mode`,
   not assumed).

   **Scope of the first pinning pass:** implemented for `workgraph_blast_radius`
   only (`mcp/server.py`, `graph/blast_radius.py`) — the narrowest slice per
   the decision to verify one surface end-to-end before propagating. The
   multi-repo subprocess fan-out in `workgraph_context` was flagged as needing
   its own verification pass (held-open transaction duration vs. concurrent
   writer) rather than a same-turn propagation — completed below.

   **Propagated (2026-07-24, verified empirically before writing code, not
   assumed): `workgraph_coupled_repos`.** Read from source first: unlike
   `build_blast_radius`, `build_coupled_repos` called `edges_snapshot_line`
   nowhere and showed no `cross_repo_edges` computed_at/generation stamp at
   all — only the seed repo's own `as of` line, from a single
   `list_for_group` read. So there was no torn-read risk *yet*, and the task
   was two changes together, not a bare `read_transaction()` wrap: (a) add
   an `edges_snapshot_line` to `workgraph_coupled_repos`' output, bringing it
   to `blast_radius`'s honesty standard (computed_at + generation + member
   HEADs) — this adds a *second* `cross_repo_edges` read
   (`latest_computed_at`) alongside the existing `list_for_group` read; (b)
   wrap the whole tool body in `db.read_transaction()` (`mcp/server.py`) so
   those two reads can't straddle a mid-call `correlate_group` publish.
   Proven with the same real-race style as `blast_radius`
   (`tests/test_generation_pinning.py::
   test_coupled_repos_generation_pinning_survives_mid_call_publish`).
   `member_heads` freshness probing was extended to every neighbor that
   actually appears in the listed edges, not just the seed: every edge's
   `src_ref`/`dst_ref` pins a commit in the *neighbor* repo, so — unlike a
   tool that only ever inspects the seed's own code — staleness here is a
   neighbor-repo question too, the same reasoning `blast_radius` already
   applies to its hop neighbors.

   **Propagated (2026-07-24, verified empirically before choosing, not
   assumed): `workgraph_context`.** Same bracketing shape as the other two
   (early `list_for_group` feeds `prune_member_paths` + `hops_from_seed`;
   late `latest_computed_at` feeds `edges_snapshot_line`), but the work
   between those reads is a loop over every pruned member doing up to 3
   subprocess calls across 2 providers — a far longer held-open window than
   `blast_radius`'s single impact call. Before propagating mechanism (a),
   measured a concurrent `correlate_group` COMMIT under a multi-second
   held-open `read_transaction()`: writer finished in tens of ms while the
   reader stayed paused (WAL writers append without waiting on readers).
   Open readers *can* defer `wal_checkpoint` (PASSIVE/RESTART busy), but
   that is not the same as blocking `correlate_group`, and is acceptable
   against the default `discovery.rescan_seconds=300`. Mechanism (a)
   therefore holds for this shape too — no fall-back to (b). Placement:
   wrap inside `build_context` itself (`mcp/context.py`), not in
   `mcp/server.py`, because `build_context` opens its own db via
   `_open_stores` rather than being handed one like `build_blast_radius` /
   `build_coupled_repos` — refactoring the signature to match would touch
   every call site/test for no stronger guarantee. Also passes
   `generation=group.generation` into `edges_snapshot_line` (the last of
   the three tools to do so). Proven with
   `tests/test_generation_pinning.py::
   test_context_generation_pinning_survives_mid_call_publish` (3-member
   Campaign-style fixture, deliberately-slow fake subprocess runner, real
   mid-hold `correlate_group`, asserts snapshot line + prune-scoped repos
   queried stay on the pre-call generation, and that the writer finished
   before the reader resumed).

   **Resolved as N/A (2026-07-24, verified empirically, not assumed):
   `workgraph_affected_tests`.** Read `graph/affected_tests.py` and
   `mcp/server.py` from source: `build_affected_tests` takes no
   `edges_store` parameter and never reads `cross_repo_edges` anywhere —
   `mcp/server.py`'s `workgraph_affected_tests` already discards its edges
   handle as `_edges` and never passes it through. There is nothing to pin.
   This stays N/A, not a lingering "not yet propagated" item, until
   `affected_tests` gains an actual cross-repo read — e.g. Surface B's
   future datasource-hop traversal — at which point it needs the same two-
   part treatment `coupled_repos` got above, evaluated fresh at that time.

   **Surface A complete:** generation pinning now covers every MCP tool that
   reads `cross_repo_edges` (`workgraph_blast_radius`,
   `workgraph_coupled_repos`, `workgraph_context`); `workgraph_affected_tests`
   remains N/A. Remaining Phase 8 work is Surface B only.
4. `edges_snapshot_line` (`mcp/freshness.py`) is extended to include the
   generation number alongside the existing compute timestamp and member
   HEAD short-SHAs — honesty is carried forward, not weakened.
5. **Explicitly out of scope, same as ADR-0025**: no retained historical
   generations, no query-by-past-commit, no retention policy. This is
   atomicity and read-isolation for the one live snapshot, not ADR-0025
   Option A's versioned store. A generation number is a publication
   sequence, not a history — old generations are gone once retired, the
   same as today's full-replace, just without the torn-write window.

This directly answers the "rapid branch switching within 2 seconds" and
"query must never mix two branch states" concerns: a query pinned to
generation *N* keeps reading generation *N* even if `correlate_group`
publishes generation *N+1* while that query is still running.

### Surface B — amend ADR-0020: environments and shared-datasource nodes

1. **`environments` / `environment_members` tables** (new, alongside
   `repo_groups`, not replacing it): an environment pins each member repo to
   an `expected_branch` —

   ```sql
   CREATE TABLE environments (
       id TEXT PRIMARY KEY,
       name TEXT NOT NULL UNIQUE,          -- e.g. "DE", "MTV"
       created_at TEXT NOT NULL,
       updated_at TEXT NOT NULL
   );

   CREATE TABLE environment_members (
       environment_id TEXT NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
       repo_key TEXT NOT NULL,
       expected_branch TEXT NOT NULL,      -- declared pairing, e.g. "Binder-DE"
       added_at TEXT NOT NULL,
       PRIMARY KEY (environment_id, repo_key)
   );
   ```

   A new suggest heuristic proposes an `environment` when different-origin
   repos' current branches share a convention suffix (`-DE`, `-MTV`) — the
   mirror image of ADR-0029's `same_origin_worktrees` kind: that one groups
   *same-origin* siblings in order to suppress edges between them; this one
   groups *different-origin* siblings in order to pair them. Because
   environment members are by construction different-origin (`campaign-dps`
   vs. `binder`), this cannot collide with ADR-0029's same-origin hard-skip
   in `correlate_group` — if a user mistakenly adds two same-origin
   worktrees to one environment, that existing suppression still applies
   unchanged.

   Drift (a member currently checked out to a branch other than its
   `expected_branch`) is a warn-loud annotation on context/freshness output,
   not a hard gate — the same posture ADR-0030 H5 chose for STALE blast
   radius: a wrong pairing costs developer time, not correctness of the
   underlying `cross_repo_edges`/generation mechanism in Surface A.

2. **`datasources` / `datasource_references` tables** (new): typed
   shared-infrastructure nodes —

   ```sql
   CREATE TABLE datasources (
       id TEXT PRIMARY KEY,
       kind TEXT NOT NULL,                 -- 'mongo_collection' | 'kafka_topic'
       name TEXT NOT NULL,                 -- e.g. "campaigns"
       identity_key TEXT NOT NULL UNIQUE,  -- see identity_key definition below
       created_at TEXT NOT NULL
   );

   CREATE TABLE datasource_references (
       id TEXT PRIMARY KEY,
       datasource_id TEXT NOT NULL REFERENCES datasources(id) ON DELETE CASCADE,
       repo_key TEXT NOT NULL,
       symbol_ref TEXT NOT NULL,           -- file:line / CodeGraph symbol id
       evidence TEXT NOT NULL DEFAULT '{}',
       computed_at TEXT NOT NULL,
       UNIQUE (datasource_id, repo_key, symbol_ref)
   );
   ```

   Detection extends `config_refs.py`'s existing config-file scan (today:
   exact-token match of one member repo's name against another's config
   files) with a second signal — datasource-identity literals in the same
   `.properties`/`.yml`/`.yaml` files already being walked (e.g.
   `spring.data.mongodb.database`, `*.collection-name=`, `kafka.topics.*=`).
   Scope is deliberately limited to config-declared identities; this is not
   a connection-string parser and does not introspect a live database or
   broker.

   **`identity_key` definition (resolved by
   [Investigation 013](../investigations/investigation-013-datasource-identity-collision.md),
   amending this ADR directly — no code had shipped yet, so no superseding
   ADR was needed):**

   ```text
   identity_key = f"{normalized_host}/{database_or_namespace}::{resource_name}"
   ```

   `database_or_namespace` is the declared database/keyspace (Mongo) or
   empty for `kind='kafka_topic'` (Kafka has no database-equivalent segment;
   the host-list already scopes it to a cluster — `identity_key =
   f"{normalized_host}::{resource_name}"` in that case); `resource_name` is
   the collection/topic name. **Name alone is explicitly rejected** —
   Investigation 013 reproduced a false collision between two unrelated
   services that coincidentally both declare a `users` collection on
   different clusters (the same failure class ADR-0029 fixed for repo-name
   tokens, one layer up), while confirming the qualified key still correctly
   unifies a genuinely shared cluster (`binder-mtv` ↔ `campaign-dps-mtv` on
   one Mongo — the actual EM scenario) into one row.

   **`normalized_host` (amended same day, Investigation 013 addendum):**
   *not* `urlparse(uri).hostname` — that only returns the first host of a
   comma-separated multi-host authority and mis-parses a bare (no-scheme)
   Kafka `bootstrap.servers` value entirely. Instead: take `urlparse(value
   ).netloc` if `"://"` is present, else treat the whole value as the
   authority (covers Kafka); strip `user:pass@` userinfo; split on `,`; take
   the host portion of each token, lowercase; **sort and dedupe**, join with
   `,`. This makes `identity_key` independent of host-list *order* (a real
   bug found in the first definition: `"host1,host2,host3"` vs.
   `"host3,host1,host2"` for the same replica set produced different keys)
   and lets the same function cover Kafka's bare authority-list shape with
   no Kafka-specific branch. Per-token host extraction is bracket-aware: a
   token starting with `[` (a bracketed IPv6 literal, e.g. `[::1]:27017`)
   takes everything through the matching `]` as the host, instead of naively
   splitting on the first `:` — the naive split truncates an IPv6 literal at
   its own first internal colon (`[::1]:27017` → `'['`), which Investigation
   013's second addendum confirmed collapses **unrelated** IPv6-addressed
   services toward the same one-character key — a false positive, not the
   acceptable false-negative direction, so this was fixed rather than
   documented as a limitation.

   **Known, accepted limitation (not fixed):** a config declaring a *partial*
   host subset (e.g. `host1,host2`) normalizes to a different `identity_key`
   than a config declaring the *full* replica-set host list (`host1,host2,
   host3`) for the same cluster — a false negative (missed datasource-hop),
   never a false positive. This is the same posture ADR-0032 already chose
   for cross-environment datasource hits (accept an imperfect signal rather
   than suppress or over-engineer), stated explicitly rather than left
   implicit. The real fix is **cluster identity**, not host-list matching —
   Mongo connection strings carry an authoritative `replicaSet=<name>` query
   parameter that is a strictly better qualifier than any host list. Flagged
   for the `datasource_refs` scanner implementation to prefer `replicaSet=`
   when present, falling back to the sorted host list only when absent; out
   of scope for this ADR pass.

3. **Blast-radius traversal extension**: today, cross-repo blast radius only
   crosses a repo boundary via a `cross_repo_edges` row. A changed symbol
   whose file has a `datasource_references` row now also walks *symbol →
   datasource node → every other repo's `datasource_references` row on that
   same `datasource_id` → their symbol/file:line* — the missing hop for
   "a Mongo field rename in `binder-mtv` affects `campaign-dps-mtv`."
   Same-environment hits (both repos are `environment_members` of the same
   `environments` row) are annotated high-confidence; cross-environment
   hits (e.g. a `binder-mtv` datasource reference matching a
   `campaign-dps-de` reference) still surface — never hard-suppressed, since
   that would hide a real signal the same way ADR-0029 hides intra-origin
   noise — but are labeled "different environment pairing." This is how the
   EM's "don't merge DE and MTV" concern is answered: by annotation, not by
   suppression.

4. **Amend ADR-0020's non-goals table, one row only**:

   | Row | Before (ADR-0020) | After (this ADR) |
   |-----|--------------------|-------------------|
   | Impact analysis at the service/deploy level | Out of scope entirely | Still out of scope: live infra introspection, deploy topology, runtime telemetry. Now in scope: a rollup of symbol-level, file:line evidence across repos that share a config-declared datasource identity — the output remains file:line evidence, just aggregated across a shared-resource hop instead of only a direct repo-to-repo `cross_repo_edges` row. |

   The other five rows of ADR-0020's non-goals table — local-first/no cloud,
   static/AST/git-history-only extraction, MCP-and-developer audience,
   read-only (never writes to external systems), no ticket/chat/incident
   connectors — are reaffirmed **unchanged**. This is a one-row scope
   amendment, not a reversal of ADR-0020's product pivot.

## Consequences

- ADR-0025's `Status:` becomes `Superseded by ADR-0032` (pointer only, per
  this repo's rule to never silently rewrite decision history); its Context
  and Decision text stand as the historical record of why Option B was
  chosen over Option A at the time.
- ADR-0020's non-goals table is not edited in place; ADR-0020 gains a
  pointer under its Consequences to this ADR for the amended row, so the
  original table remains the historical record.
- Migrations **shipped** (2026-07-23/24, schema-only turn, no CLI/MCP
  surface for `environments`/`datasources` yet): `environments`,
  `environment_members`, `datasources`, `datasource_references` tables;
  `generation` columns on `repo_groups` and `cross_repo_edges`.
  `datasources.identity_key` is host/database-qualified, not name-only —
  resolved by Investigation 013 (plus two same-day addenda: host-list order/
  Kafka-shape/bracketed-IPv6 fixes) before any migration was written,
  closing the same collision failure class ADR-0029 fixed for repo-name
  tokens.
- **Atomicity verified empirically, not assumed**: `Database.transaction()`
  (used by `CrossRepoEdgeStore.replace_group_edges`) was checked by reading
  its current source from disk (confirmed it uses the yielded raw connection
  directly, not `Database.execute()`'s per-call commit) and by an actual
  concurrency test — a second, independent `Database` connection polling
  `list_for_group` while a writer thread paused mid-transaction (before its
  commit), via `threading.Event`, proved the reader always saw either the
  fully-intact prior generation or the fully-intact new one, never a mix
  (`tests/test_generation_publish.py::
  test_transaction_prevents_torn_read_across_connections`). A manual
  negative-control probe using the pre-Phase-8 per-statement-commit style
  confirmed the same test setup **does** detect a torn read when the fix is
  absent, so the positive result is not a vacuously-passing test.
- **Generation pinning implemented for all Surface A MCP tools that read
  `cross_repo_edges`** — `workgraph_blast_radius`, `workgraph_coupled_repos`
  (both via `mcp/server.py`'s `db.read_transaction()`), and
  `workgraph_context` (via `build_context`'s own wrap around `_open_stores`'
  db, after an empirical timed probe confirmed a multi-second held-open WAL
  read does not block a concurrent `correlate_group` COMMIT). Mechanism (a)
  throughout; see Surface A point 3 for the per-tool evidence.
  `workgraph_affected_tests` remains N/A (reads no `cross_repo_edges`).
  `edges_snapshot_line` accepts an optional `generation` parameter; all three
  tools that stamp the snapshot line now pass it.
- `WORKTREE.md` §11's "Branch-dimensioned `cross_repo_edges` store —
  Rejected, ADR-0025 Option B honesty" row needs a pointer update: the
  *rejection of a versioned/historical store* still stands (Surface A does
  not add history), but the citation should note ADR-0032 for the
  generation/atomicity refinement so the table doesn't read as contradicting
  this decision.
- **Surface B shipped (2026-07-24)**: `datasource_refs` scanner
  (`graph/config_refs.py::find_datasource_references`, extending the
  existing config-file walk with Mongo/Kafka identity literals) +
  `datasource_identity_key`/`extract_hosts`/`normalized_host` (Investigation
  013's resolved definition, ported verbatim and now covered by committed
  regression tests reproducing its negative/positive controls and all four
  addendum cases — the investigation itself only ran an ad hoc, uncommitted
  probe). `DatasourceStore` (`graph/store.py`) persists `datasources`/
  `datasource_references`, get-or-create by `identity_key`, delete+insert
  scoped to one `repo_key` per rescan. Wired into `correlate_group` (optional
  `datasources=` param, backward compatible) and threaded through
  `CorrelateHandler`, the daemon composition root (`framework.py`), and the
  `workgraph graph deps`/`coupling` CLI — real rescans populate the tables,
  not just tests. `EnvironmentStore` + `suggest_environments` +
  `accept_environment_suggestion` (`discovery/environments.py`) mirror
  `discovery/groups.py`'s group suggest/accept pattern exactly; suggestion
  heuristic clusters different-origin repos by a branch-name suffix (`-DE`,
  `-MTV` via `branch_suffix()`), needs a new `read_current_branch()`
  (`discovery/models.py`, no `git` binary). CLI: `workgraph repos environment
  suggest` / `workgraph repos environment add <suggestion> --confirm`
  (never auto-applies, matching `repos group suggest`/`accept`).
  Blast-radius traversal extension (`graph/blast_radius.py::
  datasource_hops_for_repo`) walks seed -> `datasource_references` ->
  every other **group member's** reference to the same `datasource_id`
  (stays group-scoped like every other blast-radius hop), labeled
  `ENV-PAIRED` when seed and neighbor share an `environments` row via
  `EnvironmentStore.environment_ids_for_repo`, else `SHARED RESOURCE -
  different environment pairing` — always surfaced, never suppressed. Wired
  into `workgraph_blast_radius` in `mcp/server.py` initially (same session:
  also propagated to `workgraph_coupled_repos` and CLI `graph blast-radius`
  text/`--json` — see the propagation entry below; `workgraph_context`
  intentionally not propagated, also below), inside the existing
  `db.read_transaction()` block; `datasources`/`datasource_references` carry
  no `generation` column (unlike `cross_repo_edges`), so no new pinning
  mechanism was needed, only reading them inside the same transaction block.
  When `datasource_store` is not passed, the section is omitted entirely
  (not shown empty) — VISION Principle 7: don't claim "nothing found" for
  something that was never looked at.
- **Investigation 014** (`docs/decisions/investigation-014-environment-
  datasource-blast-radius-e2e.md`) extends the Investigation 010/012 fixture
  with a second branch of *both* `binder` and `campaign-dps` as real linked
  `git worktree`s (not independent clones) and real Mongo config literals,
  proving end-to-end: a symbol change seeded in `binder-mtv` surfaces
  `campaign-dps-mtv` as `ENV-PAIRED` and both `-DE` siblings as `SHARED
  RESOURCE`, never silently merged or dropped, while ADR-0029's same-origin
  `cross_repo_edges` suppression keeps holding unchanged on the identical
  fixture (`edge_count: 0`, both same-origin pairs suppressed) — proof the
  new datasource-scan path sitting inside the same `correlate_group` call
  does not reintroduce the Investigation 010 pollution failure class.
  Backed by a committed regression test
  (`tests/test_blast_radius_datasource_hop.py::
  test_investigation_014_real_worktree_fixture_end_to_end`), not just the
  investigation's own throwaway probe script.
- Known, deliberately out-of-scope items carried forward unchanged from
  Investigation 013: the partial-vs-full Mongo host-subset false negative,
  and the flagged-but-not-implemented `replicaSet=` preference in the
  scanner.
- **Datasource hop propagated to `workgraph_coupled_repos` and the CLI
  `graph blast-radius` (text + `--json`) (2026-07-24)**, closing two of the
  three follow-ups the prior entry flagged. Read from source first, per this
  repo's discipline, rather than assuming what was missing:
  - `build_coupled_repos` (`graph/blast_radius.py`) previously surfaced
    coupling from `cross_repo_edges` only — a repo coupled to the seed
    *solely* through a shared datasource (no direct edge row at all) was
    invisible to this tool, exactly the silent-drop failure Surface B exists
    to prevent. Fixed by reusing the existing `datasource_hops_for_repo`
    helper (no new traversal logic needed) and a new `datasource_hops`
    param on `format_coupled_repos`, labeled identically to
    `build_blast_radius` (`ENV-PAIRED` / `SHARED RESOURCE - different
    environment pairing`). `format_coupled_repos`'s early-return-on-empty-
    edges bug (would have skipped the new section entirely when
    `cross_repo_edges` was empty) was fixed as part of this change, not
    left latent. Wired into `workgraph_coupled_repos` in `mcp/server.py`,
    inside the same `db.read_transaction()` already wrapping the tool.
    Proven with a real fixture (a repo pair coupled only via datasource, no
    edges at all) and a race test extending
    `test_coupled_repos_generation_pinning_survives_mid_call_publish`'s
    pattern: a mid-call `correlate_group` republish that changes *both* a
    shared manifest dependency (moving `cross_repo_edges`' generation) and
    a Mongo collection name (changing `datasource_references` content)
    produces a response that reflects one coherent pre-publish moment
    throughout, never a mix of the two runs.
  - CLI `graph blast-radius` (`__main__.py::_cmd_blast_radius`): confirmed
    from source that this is a thin facade calling `build_blast_radius` /
    `blast_radius_json` directly — the datasource-hop *rendering* logic
    `build_blast_radius` already had was simply never reached because the
    CLI never constructed a `DatasourceStore`/`EnvironmentStore` to pass in.
    Text mode: mechanical fix, construct-and-pass. `--json` mode
    (`blast_radius_json`) is a **separate** implementation that never called
    `datasource_hops_for_repo` at all — not a rendering gap but a missing
    computation; added the same optional `datasource_store`/
    `environment_store` params and a `datasource_hops` JSON key, present
    only when a store is passed (mirrors the text renderer's
    section-omission honesty in JSON: key absence, not an empty list, is
    "we didn't look"). Proven with `@requires_codegraph`-gated CLI-level
    tests invoking `main()` end-to-end for both output modes.
  - **`workgraph_context` — investigated, not propagated; requires a
    product decision, not a mechanical one.** Read `mcp/context.py::
    build_context` and `mcp/ranking.py` in full. Unlike `coupled_repos`
    (which just lists `CrossRepoEdge` rows and could reuse the existing
    datasource-hop list verbatim) and unlike `workgraph_affected_tests`
    (cleanly N/A — it reads no `cross_repo_edges` at all, nothing to
    extend), `build_context`'s fan-out prune (`prune_member_paths`) and
    ranking (`apply_edge_boosts`, `structural_edge_snippets`, `edge_aligns`)
    are built entirely around `CrossRepoEdge`'s shape: a `confidence` float,
    a `TYPE_WEIGHT` per `edge_type`, and `src_ref`/`dst_ref` text used for
    query-token alignment. A `DatasourceHop` has none of that shape (no
    confidence gradient, no `edge_type`, its "ref" is a bare `file:line`
    with none of the query-alignable evidence a `cross_repo_edge` carries).
    Plugging a datasource hop into this pipeline requires *new* product
    judgment calls this ADR does not already answer: should a
    datasource-only neighbor widen the fan-out prune (query more repos per
    call)? What confidence/weight does a datasource hop get relative to
    `shared_dependency` (0.25) or `config_reference` (1.00) in the existing
    `TYPE_WEIGHT` table? Should `ENV-PAIRED` vs. `SHARED RESOURCE` change
    that weight, or just annotate? None of this is implied by "propagate
    the same pattern" — it's a new scoring decision. Per this session's
    explicit instruction, options were presented rather than one being
    picked silently; resolution pending. Not resolved N/A (unlike
    `workgraph_affected_tests`) — this stays an open, explicitly-tracked
    follow-up, not an ambiguous gap.
  - **Resolved by [Investigation 015](../investigations/investigation-015-datasource-hop-ranking.md)
    (2026-07-24) — recommendation only, not yet implemented.** Amending
    this ADR in place per Investigation 013's precedent (no new ADR
    number; nothing has shipped yet for this question either). A real
    probe against an extended Investigation 014 fixture (not intuition)
    found the visibility question has two different answers depending on
    whether the seed already has other `cross_repo_edges`: when it has
    none, `prune_member_paths`'s existing "no hops → full group" fallback
    already means a datasource-only-coupled neighbor gets queried and
    (via ADR-0030's fairness floor) shown — confirmed empirically, not
    omitted. When the seed *does* have other edges — the realistic case
    for most repos — the datasource-only neighbor is completely excluded
    from fan-out, confirmed empirically as a real, unconditional omission
    distinct from any ranking-quality question.

    **Recommendation**, stated concretely rather than as a menu:
    1. **Widen `prune_member_paths`** to also include neighbor names from
       `datasource_hops_for_repo(...)` when a `DatasourceStore` is
       available. Confirmed empirically that `prune_member_paths`'s
       `allowed_names` set never consults edge *strength* — any
       registered hop is sufficient, so this fix is independent of the
       weight question below and should not wait on it. Do **not**
       synthesize a fake `CrossRepoEdge` row to reuse `hops_from_seed`
       unchanged (tried as a probe shortcut; rejected for the real
       implementation — it would fabricate meaningless `id`/`group_id`/
       `generation` fields and complicate `edges_snapshot_line`'s
       generation-pinning honesty line). Give `prune_member_paths` a
       second, explicitly-separate optional input for datasource-neighbor
       names instead. Confirmed this widening stays bounded the same way
       Decision 026's original 1-hop prune is bounded — it adds only the
       (typically small) set of repos sharing a specific datasource
       identity, not the full group, so it does not reopen the "query
       everyone every time" fan-out cost Phase 5a was built to avoid.
    2. **`TYPE_WEIGHT["datasource_hop"] = 1.00`**, with the `ENV-PAIRED` /
       `SHARED RESOURCE - different environment pairing` distinction
       carried in `confidence` (`1.0` / `0.4` respectively), reusing the
       existing `edge_strength = TYPE_WEIGHT[type] × confidence` formula
       exactly as `contract_match` already does (`TYPE_WEIGHT=1.00`,
       `confidence=0.85` at write time) — one type-weight entry, not two,
       with confidence carrying the nuance. `1.00` because `identity_key`
       matching is deterministic evidence, the same tier `config_reference`/
       `contract_match` already occupy — not fuzzy like `shared_dependency`
       (0.25) or heuristic like `change_coupling` (0.40). Empirically
       verified this experiment end-to-end with a monkeypatched
       `TYPE_WEIGHT` entry against the real (unmodified)
       `hops_from_seed`/`apply_edge_boosts`/`structural_edge_snippets`
       functions — no code changed, mechanism confirmed.
    3. Extend `structural_edge_snippets` to datasource hops too, using the
       same injection mechanism already in place for `cross_repo_edges`.

    **Confident about**: the prune fix (unconditionally correct, low risk,
    doesn't need the weight question resolved first) and putting the type
    weight at `1.00` (matches the existing deterministic-evidence tier).
    **Genuinely uncertain about**: the exact `SHARED RESOURCE` confidence
    value — `0.4` (`change_coupling` parity, "real but heuristic-adjacent")
    is defensible, but `0.25` (`shared_dependency` parity, weighting
    *practical relevance to this pairing* over *evidence quality*, which
    are conflated in this one case since a datasource hop's evidence is
    always deterministic regardless of environment match) is equally
    defensible without real multi-repo usage data to arbitrate between
    them — stated as an open question, not resolved by fiat. Also
    genuinely uncertain whether `edge_aligns`' structural-injection path's
    existing self-referential alignment behavior (true for *all* edge
    types already, not introduced here) is desirable to inherit unchanged
    for datasource hops, or worth tightening as part of this change.
    **Ruled out**: resolving N/A like `workgraph_affected_tests` (this
    tool genuinely can be improved, unlike that one); fabricating a fake
    `CrossRepoEdge` row (see above); widening prune beyond the
    datasource-sharing repos specifically (would reopen Decision 026's
    rejected "query everyone" cost for no evidentiary benefit).

    **Implementation is a follow-up session**, gated on review of this
    recommendation — a ranking change reaches every `workgraph_context`
    call, a wider blast radius than the mechanical propagations to
    `workgraph_coupled_repos` / CLI `graph blast-radius` needed.
  - **Implemented (2026-07-24), per the reviewed recommendation above —
    Phase 8 Surface B now genuinely complete.** Two decisions the
    investigation explicitly left open were resolved by direction rather
    than re-litigated: `SHARED RESOURCE` confidence is `0.4` (`change_coupling`
    parity, not `shared_dependency`'s `0.25`) — the constant
    (`graph/blast_radius.py::DATASOURCE_HOP_SHARED_RESOURCE_CONFIDENCE`)
    carries an inline comment stating this is a judgment call pending real
    usage data, not a derived number, so a future session revisiting it
    (e.g. once Phase 12-style local usage stats exist) has the right
    context. `edge_aligns`' self-referential structural-injection behavior
    was deliberately left untouched — inherited unchanged for datasource
    hops, exactly as it already behaves for every existing edge type; not
    fixed this session (see the open question flagged below, carried over
    unresolved).

    **Shape actually shipped, resolving the step-2 adapter-vs-protocol
    question by reading the consumers first, not assuming:**
    `apply_edge_boosts` / `structural_edge_snippets` / `edge_aligns` /
    `_distinctive_ref_tokens` / `_edge_tokens` never read `CrossRepoEdge`'s
    `id`/`group_id`/`generation`/`computed_at` — only seven attributes
    (`src_repo_key`, `dst_repo_key`, `src_ref`, `dst_ref`, `evidence`,
    `edge_type`, `confidence`). That confirmed a narrow structural
    `typing.Protocol` (`mcp/ranking.py::RankableEdge`), not a wrapper
    duplicating `CrossRepoEdge`, is the accurate shape — `CrossRepoEdge`
    satisfies it with zero changes to `graph/models.py`. `EdgeHop.edge`
    retyped from `CrossRepoEdge` to `RankableEdge`; the three module-level
    functions that read an edge object directly retyped the same way; the
    functions that only ever handle `EdgeHop`/`Sequence[EdgeHop]` needed no
    changes at all. One real snag, not anticipated by the investigation:
    mypy rejected the first version of the Protocol (plain attribute
    annotations imply read *and write* access; both real implementations
    are frozen dataclasses) — fixed by declaring the Protocol's members as
    read-only `@property` stubs instead of plain attributes. `graph/
    blast_radius.py::_RankableDatasourceHop` (module-private) is the
    concrete adapter — `src_repo_key`/`dst_repo_key` are the seed's and
    neighbor's bare names (not full paths; `repo_name_from_key` round-trips
    a bare name to itself, so no real key was needed), `src_ref`/`dst_ref`
    carry the query-alignable identity (`"{kind}:{name}"`, the neighbor's
    `symbol_ref`) — the same shape Investigation 015's probe already
    proved. `datasource_hops_to_edge_hops` (`graph/blast_radius.py`, not
    `mcp/ranking.py` — avoids a circular import, since `blast_radius.py`
    already imports from `mcp.ranking`) constructs real `EdgeHop`s reusing
    `edge_strength` unchanged; `build_context` (`mcp/context.py`) computes
    `datasource_hops_for_repo(...)` for the seed inside the same
    `db.read_transaction()` block as the `cross_repo_edges` reads, unions
    the neighbor names into `prune_member_paths`'s new
    `datasource_neighbor_names` parameter, and appends the adapted
    `EdgeHop`s to the list already passed to `structural_edge_snippets` /
    `apply_edge_boosts` — both functions needed no logic changes.

    **Freshness honesty (point 4 of the implementation ask):** new
    `mcp/freshness.py::datasource_hop_freshness_note(hop_count)` — always
    appended to `workgraph_context`'s freshness lines (not conditional on
    `hop_count > 0`, since datasource hops are now unconditionally
    considered, unlike `workgraph_blast_radius`/`workgraph_coupled_repos`
    where the store is an optional param) — states explicitly that
    datasource hops reflect the latest committed scan, not a
    generation-pinned snapshot, since `datasources`/`datasource_references`
    carry no `generation` column at all (unlike `cross_repo_edges`, whose
    `edges_snapshot_line` above it does make a `generation N` claim).
    Reading it inside the same `read_transaction()` block still keeps the
    whole response to one point-in-time view — a read-isolation guarantee,
    stated as exactly that, not inflated into a generation-pinning claim
    the data doesn't support.

    **Tests** (`tests/test_context_datasource_hop_ranking.py`, new): a real
    `build_context()` call reproducing Investigation 015 Scenario B proves
    the previously-excluded datasource-only neighbors are now included; a
    companion test proves the honesty line reports `0` (not omitted)
    when there is genuinely nothing to find; `datasource_hops_to_edge_hops`
    tested directly (not the constant in isolation) for ENV-PAIRED vs.
    SHARED RESOURCE strength; `apply_edge_boosts` tested end-to-end for the
    same distinction via the real ranking path; and — closing the
    Investigation 015 Part 1.3(b) gap explicitly — a new test asserts
    `TYPE_WEIGHT`'s exact key set and values, so a future accidental change
    (to any entry, not just `datasource_hop`) is now caught, where before
    nothing enumerated it. Full suite: 305 passed (300 prior + 5 new), 1
    pre-existing unrelated failure (`test_daemon_status.py::
    test_daemon_install_start_status_matches_launchctl`, the same
    real-launchd flake noted every prior session).

    **Left open, not fixed this session (as instructed):** `edge_aligns`'
    structural-injection self-referential alignment behavior (Investigation
    015 Part 1.3c) — worth a second look in a future session; extending
    datasource hops into that path inherits a known, pre-existing weak-
    alignment property rather than introducing a new one, but "pre-existing
    and now used by one more edge type" is not the same as "fine to leave
    forever."
- ROADMAP: add as **Phase 8** in `CROSS_REPO_ROADMAP.md` (the doc currently
  jumps Phase 7 → Phase 9; 8 is unused) — new schema and scope, not a
  hardening note folded into Phase 7 the way ADR-0029/0030/0031 were.
