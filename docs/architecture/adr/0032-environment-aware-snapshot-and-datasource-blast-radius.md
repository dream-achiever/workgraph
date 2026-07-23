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
  [Investigation 010](../../decisions/investigation-010-same-origin-worktree-group-pollution.md),
  [Investigation 012](../../decisions/investigation-012-multi-worktree-correctness.md),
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
       identity_key TEXT NOT NULL UNIQUE,  -- normalized so both repos resolve to one row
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
- New migrations required (design only here; implementation is follow-up
  work): `environments`, `environment_members`, `datasources`,
  `datasource_references` tables; `generation` columns on `repo_groups` and
  `cross_repo_edges`.
- `WORKTREE.md` §11's "Branch-dimensioned `cross_repo_edges` store —
  Rejected, ADR-0025 Option B honesty" row needs a pointer update: the
  *rejection of a versioned/historical store* still stands (Surface A does
  not add history), but the citation should note ADR-0032 for the
  generation/atomicity refinement so the table doesn't read as contradicting
  this decision.
- CLI/MCP surface implied but not designed in full here: `repos environment
  suggest` / `repos environment add`, datasource annotations in blast-radius
  output, generation number in `edges_snapshot_line`. Flagged as follow-up.
- Test fixtures: the existing `campaign-dps` / `campaign-dps-mtv` / `binder`
  Investigation 010/012 fixture is the natural base for a follow-up
  investigation exercising environment pairing and datasource blast radius
  end-to-end (extend with a second `binder` branch and Mongo-identity config
  literals).
- ROADMAP: add as **Phase 8** in `CROSS_REPO_ROADMAP.md` (the doc currently
  jumps Phase 7 → Phase 9; 8 is unused) — new schema and scope, not a
  hardening note folded into Phase 7 the way ADR-0029/0030/0031 were.
