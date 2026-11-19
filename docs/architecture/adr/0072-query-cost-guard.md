# ADR-0072: Query-cost guard for production data servers

- **Status:** Accepted
- **Date:** 2026-11-19
- **Related:** [product plan v4](../product-plan-v4/README.md) E16 (F73); ADR-0056 (gate and read-only
  proxy), ADR-0067 (result shaping in the same relay), ADR-0050 (registry risk block)

## Context

The read-only proxy (C4) limits **which** tools a production server answers, and the gate (C3) limits **how
often** they are called. Neither limits **how much work one call does**. A read can still load a production
cluster: a `find` with no filter, a pipeline whose plan is a collection scan, an `LRANGE 0 -1` on a big list,
a `SELECT` with no `LIMIT` and no statement timeout, or consuming a topic with an application's group id. A
developer wrote such a guard by hand in front of their production database servers (F73). Every developer who
gives an agent production read access needs the same thing.

## Decision

1. **One more layer in the relay** (`mcp_proxy.Relay`), right after the read-only allow-list and before the
   gate: `query_guard.QueryGuard`. A refused call never uses gate budget and never opens the breaker. A guard
   pre-flight is not gated: it is planner-only and has its own timeout.
2. **Rule sets per store kind, as data.** `query_guard/query_guard.json` ships four stores:
   - `document` (MongoDB-style): `find` and `count` need a non-empty filter, `aggregate` must start with a
     non-empty `$match`, deny-listed stages and operators anywhere, unanchored or case-insensitive regexes
     refused, `explain` only with planner verbosity, sample sizes and limits capped.
   - `key-value` (Redis-style): O(1) tools pass, ranges are bounded (width and depth, no mixed-sign
     `0 -1`), `SCAN`/stream counts are capped, O(N) tools on keys of unknown size are refused.
   - `sql`: one top-level `LIMIT` (added when missing), bounded `OFFSET`, caller hints refused, and for the
     `mysql` dialect a `MAX_EXECUTION_TIME` hint is injected because one long read holds a snapshot.
   - `stream` (Kafka-style): metadata tools only.

   Each store maps **tool names to roles** (`find`, `range`, `query`, `metadata`, ...). The code implements
   roles. The data names the tools of the common official servers. A registry entry can map its own tool
   names with `workgraph.query_guard.tools`. The registry is human-only, so an agent cannot widen this.
3. **Which servers.** A server gets the guard when it runs behind the read-only proxy and its read-only
   profile maps to a store (`profiles` in the data file), or when its registry entry sets
   `workgraph.query_guard.store`. `"store": "none"` turns the guard off for that server.
4. **Planner pre-flight where the store has one.** `document` sends `explain` with verbosity `queryPlanner`
   (never executes) and refuses a `COLLSCAN`, or a whole-index scan (`[MinKey, MaxKey]`) that filters during
   FETCH or has no small limit. `sql` sends `EXPLAIN <statement>` and refuses full scans and joins above the row
   limits. MySQL rows are JSON. PostgreSQL plans are read from the text. The pre-flight uses an internal request id. Its
   reply never reaches the client.
5. **Fail closed.** An unknown tool, malformed arguments, a pre-flight error, a timeout, an unreadable plan or
   an exception inside a rule all refuse.
6. **Refuse or rewrite, never widen.** Rewrites only tighten: a limit or sample size above the cap is lowered
   to the cap, a missing SQL `LIMIT` is added, and a timeout hint is injected. The agent sees a note appended to
   the result that says what was rewritten.
7. **Defaults ship. The user policy can only tighten them.** `~/.agents/query-guard.json` can lower numbers
   (the smaller value wins), merge deny lists and `refuse_tools`, intersect `allowed_*` lists, and set a tool's
   role to `refuse`. Other keys are ignored. A broken file means the defaults, with a warning on stderr.
8. **Refusal shape and audit.** A refusal is a `tools/call` result with `isError: true` and the reason, so the
   agent can change its query. `~/.mcp/query-guard.jsonl` gets one line per refusal or rewrite with
   server, tool, rule id and action, never argument values. The gate audit gets the refusal too.
   `agents gate report` counts refusals per rule.

## Consequences

- An agent with production read access cannot run the query shapes that hurt clusters, even through an
  allow-listed tool.
- A guard pre-flight costs one planner call per guarded `find`, `count`, `aggregate` or SQL query.
- A store kind or server flavour without rules (log search, OpenSearch, Grafana) is not guarded yet. The read-only
  proxy and the gate still apply to it. More stores are added as data and one rules module, without changes to
  the relay.
