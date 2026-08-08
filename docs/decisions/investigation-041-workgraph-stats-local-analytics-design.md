# Investigation 041 — `workgraph stats` (local analytics): design

| Field | Value |
|-------|-------|
| Status | **Design complete, two-phase recommendation: build the logging layer now/soon (needs its own new ADR — a genuine departure from Investigations 037/040's "no new ADR," reasoned independently below), defer the reporting CLI command until real history exists to design the report against.** Corrected Vision 2.1's premise: no query/tool-call history exists anywhere in this codebase today — this is new instrumentation across every MCP handler's write path, not a read of data that already exists. One of Vision 2.1's three target stats ("context-size savings vs. a naive-dump baseline") is not honestly computable as framed and should be cut, not fabricated |
| Date | 2026-08-01 |
| Scope | Design only: logging-layer design (schema, table-vs-jobs-reuse, always-on/opt-out, retention), reporting-layer design (which stats are honestly computable), ADR-boundary analysis. **No code, no migration, no ADR filed** |
| Related | [WorkGraph-Vision-2.1.md](https://github.com/dream-achiever/workgraph/blob/main/WorkGraph-Vision-2.1.md) §6 Phase 12 (original, unbuilt sketch), [Investigation 038](investigation-038-positioning-and-benchmark-design.md) (found the real Phase 12 was grep-elimination; this is the analytics gap that investigation flagged as still open and as the prerequisite for ever honestly measuring quantified benchmark claims), [Investigations 037](investigation-037-codeowners-ownership-annotation-design.md)/[040](investigation-040-lockfile-version-mismatch-design.md) (structural precedent, and the "no new ADR" conclusion this investigation departs from, with reasoning), [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), `mcp/server.py`, `db/__init__.py::JobStore` |
| Method | Read all 5 `@mcp.tool()` handler bodies in full (`mcp/server.py`) rather than grepping; read `JobStore`'s actual methods (`enqueue`, `claim_next`, `mark_succeeded`/`mark_failed`, `cancel_pending`, `enqueue_debounced`) and the `jobs` table DDL directly before deciding fit; queried the live daemon's `jobs` table directly for real row count/date range/growth rate as a proxy signal; read `AppConfig`/`LoggingConfig`'s actual current shape for where a new config toggle would fit; confirmed current migration count (9) directly from `db/__init__.py` |
| Next free ID at start | Investigation 041 (confirmed: `investigation-040-lockfile-version-mismatch-design.md` is the highest existing file in `docs/decisions/`) |

## Step 1 — Re-verifying the logging gap

Read all 5 `@mcp.tool()` handlers in `mcp/server.py` in full, not just grepped for a table name:

| Tool | Body | Writes any persistent log? |
|---|---|:---:|
| `workgraph_context` (line 100) | Calls `build_context(...)`, returns its string, or `f"error: {exc}"` on `ContextError` | **No** |
| `workgraph_blast_radius` (line 122) | Opens stores, `db.read_transaction()`, calls `build_blast_radius(...)`, returns string, closes db in `finally` | **No** |
| `workgraph_coupled_repos` (line 159) | Same shape as blast_radius | **No** |
| `workgraph_affected_tests` (line 191) | Opens stores, calls `build_affected_tests(...)`, returns string | **No** |
| `workgraph_search` (line 217) | Calls `build_search(...)`, returns string, or error string on `ContextError` | **No** |

**Confirmed precisely: zero persistent logging anywhere in the MCP tool-call surface.** Every handler either returns a real result string or an inline `"error: ..."` string — there is no success/failure signal distinguishable from the return value alone without string-matching an `"error: "` prefix, a detail worth flagging for the logging design below (see "what counts as `ok`").

## Step 2 — Logging layer design (the real design question)

### What gets recorded, and what Vision 2.1's three stats actually need

Vision 2.1's three stated stats, assessed for honest computability rather than assumed:

1. **"Queries served"** — trivially computable: a `COUNT(*)` over log rows, needs only a timestamp and tool name per row. **Keep.**
2. **"Context-size savings vs. a naive-dump baseline"** — **not honestly computable as framed, and should not be shipped as a percentage.** A "savings" number requires a baseline of what a naive agent *would have* read without workgraph — but workgraph has no visibility into counterfactual agent behavior; it cannot observe what an agent that never called it would have done instead. Any number here would be workgraph asserting a claim about a process it never observed — the exact fabrication this brief (and Investigation 038, which refused to fabricate JetBrains-style percentages) warns against. **Cut the "savings" framing.** What *is* honestly computable and worth keeping instead: the actual response size returned (`len(response_text)`, UTF-8 bytes) — an absolute, directly-observed number, with no claim about what didn't happen.
3. **"Cross-repo hops a single-repo tool would've missed"** — **honestly computable, and the strongest of the three.** Every cross-repo-aware handler already computes, before formatting its response, whether it found any `source=edge_store` content (blast-radius/coupled-repos hops, `workgraph_context`'s edge-boosted snippets) — this is a structural fact already sitting in memory at the point of response construction, not an inference about anything workgraph didn't observe. A single boolean/count per call (`cross_repo_hit: bool` or a hop count) captures this directly.

**Minimum fields per logged call**, reasoned from the above plus what's trivially available at the handler boundary:

| Field | Source | Notes |
|---|---|---|
| `id` | generated | uuid, matches `jobs`/every other store's convention |
| `tool` | the handler itself | `"workgraph_context"` etc. |
| `called_at` | wall clock | ISO, matches `utcnow_iso()` convention used everywhere else |
| `group_name` | resolved inside the handler | best-effort; `None` if unresolvable (e.g. call failed before group resolution) |
| `duration_ms` | `time.monotonic()` around the handler body | local-only, no external dependency, trivially available |
| `ok` | derived at the call site, **not** string-matched from the return value | requires a small handler-shape change (return a structured success/failure signal internally, format to the existing string contract at the boundary) — flagged as an implementation detail for the later coding session, not resolved here |
| `response_bytes` | `len(result.encode("utf-8"))` | replaces Vision 2.1's "savings" framing — absolute, not comparative |
| `cross_repo_hit` | already-computed hop/edge presence inside each handler | `None`/not-applicable for `workgraph_search`/`workgraph_affected_tests`, which have no cross-repo dimension today |

**Explicitly not logged by default**: full query/pattern/symbol text, full response body. See Step 7 non-goals — this is a deliberate decision, not an oversight, because even fully local storage is still storage a query string (which could contain anything a user types — names, internal tokens, proprietary terms) would sit in indefinitely.

### New table vs. reusing `jobs`

Read `JobStore`'s actual methods before deciding, not assumed from the schema shape alone:

- `enqueue()` inserts `status='pending'`; `claim_next()` does a **single global claim** (`SELECT ... WHERE status='pending' ORDER BY created_at ASC LIMIT 1`, then flips to `running`) — this is a worker-pool primitive: "give me whatever's next in the shared queue," not "let me record that I, right now, already finished this specific unit of work." There's no method to claim-and-complete one specific call synchronously without racing against whatever else might be pending.
- `mark_failed()` re-queues with exponential backoff; `enqueue_debounced()`/`cancel_pending()` coalesce duplicate pending work by `coalesce_key`. None of this applies to an MCP call: a query either succeeds or returns an error string **synchronously, within the same handler invocation** — there is no retry, no backoff, no "duplicate pending call to coalesce" (two concurrent identical queries are two independent, both-meaningful log entries, not one deduped unit of work).
- The `idx_jobs_coalesce_pending` unique index assumes at most one pending-or-running row per `coalesce_key` — meaningless for a call log where many rows for the same tool are expected and desired.

**Recommend a new table** (e.g. `tool_call_log`), append-only — one `INSERT` per completed call, no `status` column, no transitions, no claim/retry machinery. New migration (schema is currently at 9, confirmed directly from `db/__init__.py`'s migration list — this would be migration 10). This is genuinely new schema, not an extension of an existing structure the way Investigations 037/040 attached to `cross_repo_edges`'s existing `evidence` dict — worth carrying into the ADR-boundary reasoning below.

### Always-on vs. opt-in — question Vision 2.1's framing, don't copy it

Vision 2.1 called this "opt-in" without saying why. Reasoned fresh:

- The residual data (per Step 2's exclusion of query text/response bodies) is low-sensitivity: tool name, timing, byte counts, a boolean, a group name — comparable to a shell's own local `history` file, not to telemetry in the privacy-invasive sense. The critical distinction: **the same user who generates this data is the only one who ever reads it**, via a `workgraph stats` command they run themselves, on their own machine. It is never transmitted (VISION Principle 1, unconditionally true regardless of this default) — that's the actual constraint that matters for trust, not an opt-in gate on top of it.
- Defaulting this **off** would directly undercut Investigation 038's own stated motivation for building it at all: if most installs never accumulate history, there's rarely anything to report on, defeating the point of the prerequisite Investigation 038 named. Every existing precedent in this codebase for "do the locally-useful thing by default, gate only the network/cloud boundary" (e.g. `daemon install` not requiring opt-in, R30's mandatory-not-optional external-binary documentation check) points the same direction.
- **Recommend on-by-default, opt-out via config** (`[stats] enabled = false` — a new `StatsConfig` dataclass fits `AppConfig`'s existing per-concern-dataclass pattern more cleanly than folding into the existing `LoggingConfig`, which is about the daemon's own operational log level/format, a different concern). **And**, explicitly designed rather than left assumed: a purge path — `workgraph stats --purge` (or equivalent) deletes all logged rows on demand, giving a user who wants zero residual data a way to get there at any time, independent of the enabled/disabled toggle.

### Retention — real growth rate, not silence

Real signal (Step 4, below): the live daemon's `jobs` table alone accumulated **411 rows in under 3 days**. MCP tool calls happen at least as often as sync jobs during active agent use, likely far more per work session (every `workgraph_context`/`workgraph_blast_radius` call an agent makes, not just periodic background syncs). **"Unbounded is fine" is not a defensible default** for a daemon that can run for months. Recommend a time-based prune (e.g. drop rows older than a configurable window, default on the order of 90 days) over a pure row-count cap — "stats over the last quarter" is a more natural framing for a periodically-run report than "stats over the last N calls," though both are defensible; mirrors the exact awareness R34's `_FAILED_JOBS_DETAIL_CAP` already demonstrated elsewhere in this codebase (keep an exact count cheaply, bound the retained detail).

## Step 3 — Reporting layer design

Given Step 2's honest-computability finding, the report should publish:

- Total queries served, overall and per-tool (`workgraph_context`: N, `workgraph_blast_radius`: N, …).
- Cross-repo-hit rate: what fraction of cross-repo-aware calls (`workgraph_context`/`workgraph_blast_radius`/`workgraph_coupled_repos`) surfaced at least one `source=edge_store` hop — the one Vision 2.1 stat that survives honestly, and the most differentiated one relative to a single-repo tool.
- Average/total response size and average call duration — absolute, observed numbers, explicitly **not** framed as "savings" versus anything.
- The observed date range of the log itself (oldest/newest row) — stated plainly on every report, so a freshly-installed instance with two hours of history reports that honestly rather than implying a longer track record (VISION Principle 7, the same honesty discipline `probe_freshness`/blast-radius's `computed_at`/`generation` lines already apply elsewhere).

**Output shape**: recommend `doctor`'s plain `key=value` / `=== section ===` line style, not blast-radius's `## Section` / `[bracket-tag]` evidence-listing style. `workgraph stats` is a diagnostic summary report (nearest precedent: `doctor`), not a per-item evidence listing with individual provenance tags (blast-radius's actual job) — matching output style to the nearer existing convention rather than the more visually similar but functionally different one.

## Step 4 — Real signal check (proxy: existing `jobs` history)

Queried the live daemon's `jobs` table directly (no query-log exists yet to check directly, so this is explicitly a proxy, not a substitute):

| Metric | Value |
|---|---|
| Total rows | 411 |
| Date range | 2026-07-29T17:30 → 2026-08-01T16:54 (~3 days) |
| Breakdown | `repo.sync`: 276 succeeded / 8 failed / 13 cancelled; `graph.correlate`: 15 succeeded / 99 cancelled |
| DB file size | 3.5 MB (job history alone, plus everything else in the same DB) |

**Plain reading**: this daemon has real, multi-day, non-trivial activity — not a freshly-installed, empty instance. If query logging had been running alongside this same daemon lifetime, there would already be a real report to show, not a day-one empty one. This doesn't substitute for query history (which doesn't exist), but it's a legitimate proxy for "is this environment active enough for a local-history feature to matter" — and the answer is plainly yes, for this environment. It also directly supports the retention-bound reasoning above (411 job rows / 3 days is a real growth rate to extrapolate from, not a hypothetical one).

## Step 5 — ADR boundary

Checked carefully, not defaulted to "no new ADR" the way the last two investigations concluded — this is architecturally different in kind, and the brief asked explicitly not to templated-repeat that conclusion.

| Boundary | Verdict |
|---|---|
| **ADR-0020** (scope/non-goals) — "never writes to external systems," permanent non-goal | **Not crossed.** This writes to workgraph's own local SQLite DB — the same database `jobs`/`repo_groups`/`cross_repo_edges` already live in — not to any system outside workgraph's own control. "External system" in ADR-0020's sense means GitHub/Slack/a ticket system/a cloud backend, not workgraph's own local storage. Confirmed still true regardless of the always-on-by-default decision above, since nothing here is ever transmitted. |
| **"Is this telemetry" — the real question worth stating precisely, not waved through** | **No — and the reasoning matters, not just the verdict.** Telemetry, in the sense VISION.md's local-first stance exists to reject, means data collected *for the tool's own maintainers' visibility into the user's usage* — even if technically stored locally pending upload, or designed to eventually be scraped. This design is the opposite shape: the same person who generates the data is the *only* person who ever consumes it, via a command they run themselves, on their own machine, with no transmission path of any kind ever built. This is structurally closer to a shell's local `history` file than to product telemetry. Stating this distinction explicitly here, on the record, is itself part of why this warrants its own ADR (below) rather than a silent assumption. |
| **New ADR needed?** | **Yes — a genuine departure from Investigations 037/040's "no new ADR," reasoned independently.** Those were narrow, read-only, low-blast-radius additions (one repo-level annotation, one evidence-dict extension) that cleanly fell under existing ADR-0021 parsing-boundary logic. This is different in kind: a **new migration**, a **new write path invoked on every call to all five MCP tools**, a **new persisted data category** workgraph has never stored before (data *about* its own usage, not about the user's repos), and an explicit **default-on** policy decision with real privacy-adjacent tradeoffs (what's excluded from logging, retention, purge) that deserves to be on record as an architecture decision, not just this investigation's opinion. Matches the ADR README's own bar ("architecture-significant decisions... storage...") more clearly than either of the last two investigations did. |
| **Conclusion** | **File a new ADR before implementing** (not filed this session, per explicit design-only scope) — should record: the local-only/non-telemetry framing; on-by-default with `[stats] enabled=false` opt-out and an explicit purge command; new `tool_call_log` table (not `jobs` reuse); retention bound; and the Step 7 non-goals below as permanent constraints, not just this investigation's suggestions. |

## Step 6 — One concrete recommendation

**Two-phase build, not a single all-or-nothing call** — reasoned from Steps 2-5's actual findings, not from Investigation 038's motivation alone (which is real motivation, not itself a design conclusion, per this brief's own instruction):

1. **Phase A — logging infrastructure.** Build this once the new ADR (Step 5) is filed and reviewed: new `tool_call_log` migration, per-handler write calls (the five fields in Step 2), on-by-default with opt-out + purge. This is mechanically simple, low technical risk, and has standalone value independent of the reporting command — every day it's delayed is a day of history that can never be recovered retroactively, and Step 4's real signal shows this environment would already have something to show if it had been running.
2. **Phase B — `workgraph stats` reporting command — deliberately deferred, not bundled with Phase A.** Two reasons, not one: (a) it needs Step 5's ADR filed first, a human decision point this investigation doesn't get to skip; (b) the exact report shape benefits from validating against **real** accumulated data once Phase A has been running for a while, rather than guessing the right cuts/aggregations blind — e.g., whether "cross-repo-hit rate" turns out to be a meaningful, stable number in practice is an empirical question Phase A's own data should answer before Phase B commits to a report format.
3. This explicitly is **not** "defer indefinitely" the way Investigation 040 concluded — Phase A's cost is low and its value (irrecoverable history) is time-sensitive in a way lockfile parsing wasn't. It's also **not** "build everything now" the way Investigation 037/038's "low cost, build anyway" reasoning went — the reporting layer carries real design uncertainty (Vision 2.1's "savings" stat had to be cut) that's better resolved with real data than guessed.

## Explicit non-goals

- **No network transmission of any kind, ever** — this is a permanent constraint, not a phase-1 default that might loosen later. Nothing in this design proposes a path to eventual upload, and none should be added without reopening VISION.md Principle 1 itself.
- **No per-query content logging beyond Step 2's five fields by default** — full query/pattern/symbol text and full response bodies are deliberately excluded, not omitted by oversight. This is a real, named privacy-adjacent design decision even for fully local storage: a query string can contain anything a user types, and local-only doesn't mean risk-free (a laptop can be lost, backed up, or shared).
- **No cross-repo or cross-machine aggregation of any kind** — this logs one daemon instance's own local call history for that same instance's own later reporting; never merged, compared, or correlated across machines or installs.
- **No "context-size savings" percentage claim** — cut per Step 2's honest-computability finding; report absolute response sizes only, never a comparative "% avoided" figure workgraph cannot actually justify.
