# ADR-0033: Local-only tool-call logging (`tool_call_log`)

- **Status:** Accepted
- **Date:** 2026-08-01
- **Related:** [WorkGraph-Vision-2.1.md](https://github.com/dream-achiever/workgraph/blob/main/WorkGraph-Vision-2.1.md) §6
  Phase 12 (original, unbuilt sketch), [Investigation 038](../investigations/investigation-038-positioning-and-benchmark-design.md)
  (found the real Phase 12 was grep-elimination; flagged this as the
  prerequisite for ever honestly measuring quantified benchmark claims),
  [Investigation 041](../investigations/investigation-041-workgraph-stats-local-analytics-design.md)
  (full design this ADR records), [ADR-0020](./0020-cross-repo-scope-and-non-goals.md),
  [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 1 / Principle 7,
  `src/workgraph/mcp/server.py`, `src/workgraph/db/__init__.py::JobStore`

## Context

`WorkGraph-Vision-2.1.md`'s Phase 12 sketch proposed a `workgraph stats`
command reading "local job/query history (already in SQLite)" to report
queries served, context-size savings vs. a naive dump, and cross-repo hops
a single-repo tool would've missed — closing the one honest gap vs.
JetBrains Context's `jbcontext analyze`. The Phase 12 that actually shipped
was grep-elimination (`workgraph_search`), not this — Investigation 038
found the analytics idea was never built, and flagged it as the
prerequisite for ever honestly measuring the quantified benchmark claims
that investigation explicitly declined to fabricate.

Investigation 041 corrected Vision 2.1's premise: no query/tool-call
history exists anywhere in this codebase today. Reading all five
`@mcp.tool()` handler bodies in `mcp/server.py` directly (not grep)
confirmed every one of `workgraph_context`, `workgraph_blast_radius`,
`workgraph_coupled_repos`, `workgraph_affected_tests`, and
`workgraph_search` returns its result (or an inline `"error: ..."` string)
with no persistent write anywhere. This is new instrumentation across
every MCP handler's write path, not a read of data that already exists —
a materially bigger commitment than Investigations 037/040's read-only
additions, and Investigation 041 concluded (independently, not by
template) that it needs its own ADR before implementation: a new
migration, a new write path invoked on every call to all five tools, and a
new persisted data category workgraph has never stored before (data about
its own usage, not about the user's repos).

## Decision

**Accepted premise, not yet accepted design** — this ADR proposes:

1. **New table, not `jobs` reuse.** `JobStore`'s state machine
   (`enqueue`/`claim_next`/`mark_succeeded`/`mark_failed`/
   `cancel_pending`/`enqueue_debounced`) exists for asynchronous,
   retryable, coalesced work — a worker pool claiming whatever's next
   pending, with exponential backoff on failure and duplicate-pending
   dedup by `coalesce_key`. An MCP tool call is none of that: it resolves
   synchronously within the handler invocation, never retries through
   workgraph's own scheduler, and every call (even a duplicate query) is
   independently meaningful, not something to coalesce away. Forcing tool
   calls through `JobStore` would fit `claim_next`'s single global claim
   and `idx_jobs_coalesce_pending`'s one-pending-per-key assumption
   nowhere. A new append-only `tool_call_log` table — one `INSERT` per
   completed call, no `status` column, no transitions — is the correct
   shape (new migration; schema is at 9 today, this would be 10).

2. **Five logged fields per call, no more by default:**

   | Field | Content |
   |---|---|
   | `id` | generated uuid |
   | `tool` | which of the five MCP tools |
   | `called_at` | ISO timestamp |
   | `group_name` | resolved repo_group, best-effort, `None` if unresolvable |
   | `duration_ms` | wall-clock time of the handler body |
   | `ok` | success/failure, derived at the call site (not string-matched from the return value) |
   | `response_bytes` | UTF-8 byte length of the returned string |
   | `cross_repo_hit` | whether the response included any `source=edge_store` content; not applicable for `workgraph_search`/`workgraph_affected_tests` |

   **Full query/pattern/symbol text and full response bodies are
   deliberately excluded from logging by default.** Even fully local
   storage is still storage a query string — which can contain anything a
   user types: names, internal tokens, proprietary terms — would sit in
   indefinitely.

3. **On by default, opt-out via config, with an explicit purge path.**
   `[stats] enabled = false` disables logging (new `StatsConfig`,
   `AppConfig`'s existing per-concern-dataclass pattern — distinct from
   `LoggingConfig`, which governs the daemon's own operational log
   level/format, a different concern). A `workgraph stats --purge` (or
   equivalent) command deletes all logged rows on demand, independent of
   the enabled/disabled toggle. Default-on because the residual fields
   above are low-sensitivity (no query/response content), nothing here is
   ever transmitted regardless of this default, and defaulting off would
   leave most installs with nothing to report on, defeating the reason
   this exists.

4. **Time-based retention, not unbounded growth.** Default on the order of
   90 days; rows older than the window are pruned. The live daemon's own
   `jobs` table accumulated 411 rows in under three days during
   Investigation 041's real-signal check — a concrete, non-hypothetical
   growth rate an MCP-call log would likely match or exceed under active
   use, across a daemon that can run for months.

5. **This is not telemetry, and the distinction is load-bearing, not
   rhetorical.** Telemetry, in the sense VISION.md's local-first stance
   exists to reject, is data collected for the tool's own maintainers'
   visibility into a user's usage — even if technically staged locally
   pending upload. This design is the opposite shape: the same person who
   generates the data is the only person who ever consumes it, through a
   command they run themselves, on their own machine, with no
   transmission path of any kind ever built. It writes to workgraph's own
   local SQLite database — the same one `jobs`/`repo_groups`/
   `cross_repo_edges` already live in — not to any system outside
   workgraph's own control, so ADR-0020's "never writes to external
   systems" non-goal is not crossed.

## Consequences

- **Enables** a future Phase B `workgraph stats` reporting command
  (deliberately not designed or scheduled by this ADR — Investigation 041
  recommended it wait for real accumulated data before committing to a
  report shape) and, eventually, an honest local basis for the kind of
  benchmark measurement Investigation 038 declined to fabricate without
  data.
- **Costs**: a new migration; a small write on every one of the five MCP
  tool handlers' completion paths, on every call, forever (an
  always-present, if small, latency/IO cost on the hot path of every
  query); ongoing local disk growth, bounded by the retention window
  above, not unbounded.
- **Permanent constraints this ADR fixes, not implementation suggestions
  a future session may loosen without superseding this ADR**:
  - No network transmission of any kind, ever.
  - No per-query content logging beyond the five fields above by default
    — no full query text, no full response bodies.
  - No cross-repo or cross-machine aggregation of any kind — this logs
    one daemon instance's own local call history for that same instance's
    own later reporting only.
  - No fabricated "context-size savings" percentage — Vision 2.1's
    original third stat is not honestly computable (workgraph cannot
    observe what a naive agent would have read instead) and is cut;
    absolute response size may be logged and reported, never framed as a
    comparative "% saved."
- **Not yet implemented.** This ADR proposes the design; Phase A
  (migration + per-handler writes) is a separate, later session, gated on
  this ADR's acceptance — matching this project's own governance
  (architecture evolves through ADRs, implementation follows, never
  reversed).
