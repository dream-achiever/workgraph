# ADR-0073: Plan status checked against evidence (`agents plan check`)

- **Status:** Accepted
- **Date:** 2026-11-19
- **Related:** [product plan v4](../product-plan-v4/README.md) E17 (F74); ADR-0063 (`agents learn`, whose
  `check` reads plan item ids)

## Context

Plan status tables are written by hand, so they drift from the code. On 2026-11-18 the plan v4 README said
"every item is done" while four items had not started. A developer kept a versioned plan whose tracker is
checked against evidence in both directions, with a generated status table and a freeze gate (F74). Any
project that keeps a plan in its repo has the same problem.

## Decision

1. **A tracker file per plan:** `tracker.yaml` in the plan's folder, next to the README that shows it.

   ```yaml
   plan: Product plan v4
   version: v4
   state: open            # or frozen
   readme: README.md      # holds the generated status block
   max_age_days: 30       # how long manual evidence stays valid
   items:
     - id: E16
       title: Query-cost guard for production data servers
       closes: [F73]
       status: done        # done | in-progress | planned | blocked | dropped | carried
       owner: agent
       adr: ADR-0072
       evidence:
         - path: src/workgraph/agents/query_guard/guard.py
         - grep: {path: docs/architecture/adr/0072-query-cost-guard.md, pattern: "Status:\\*\\* Accepted"}
         - test: uv run pytest -q tests/test_agents_query_guard.py
   ```

   Evidence kinds: `path` (exists), `grep` / `no_grep` (regex present or absent in a file), `glob_min`
   (`{pattern, min}`), `git_ancestor` (commit is in `HEAD`) and `test` (a command that must exit 0). Paths are
   relative to the repository root. A path that starts with `~` is checked only where it exists, so it is
   *unverifiable* on another machine, not failed. `test` commands run only with `--tests`. Without it they
   are reported as skipped. An item with no evidence must have `manual_evidence` and a `verified` date. A date
   older than `max_age_days` is a warning, and `--strict` makes it an error.
2. **`workgraph agents plan check [PATH...]`** finds every `tracker.yaml` under the given paths (default: the
   repository's `docs/`). It fails (exit 1) when:
   - the tracker is malformed (missing fields, an unknown status, a duplicate id, `blocked` without
     `blocked_by`, `dropped` or `carried` without `reason`, `carried` without `carried_to`);
   - a `done` item's evidence fails;
   - an open item's evidence all passes (stale: it looks done);
   - a `frozen` plan still has open items;
   - the generated status block in the README differs from the tracker.

   `--write` regenerates the block between `<!-- plan-status:begin ... -->` and `<!-- plan-status:end -->`.
   `--json` prints the result per tracker.
3. **`--freeze VERSION`** says whether the plan with that `version` can be frozen: no errors, no open items, no
   stale items. It prints the next steps (set `state: frozen`, then the developer tags). It never edits the
   tracker and never tags.
4. **workgraph's own plans use it.** `product-plan-v3` and `product-plan-v4` get trackers. Their hand-written
   status tables become generated blocks, and a test runs `plan check` on the repository.
5. **`learn check` reads trackers for item ids.** When `plan_dir` holds trackers, a decision's item is
   accepted when it is a tracker id. Ids from older plans without a tracker are still searched in the
   markdown, so existing decisions keep working.

## Consequences

- A status claim is something the tool checks. "Done" without evidence, or evidence without "done", fails.
- Evidence is cheap to write but must be specific. A check that passes too early makes an open item stale, which
  is the point.
- Manual evidence ages out, so items that cannot be checked by a machine are re-verified by a person.
