# Investigation 047 — `tool_call_log` real-data sufficiency check (Phase B go/no-go)

| Field | Value |
|-------|-------|
| Status | **No-go. Real accumulated data is not sufficient to design Phase B's report shape against — 1 logged row total, ever, across every real `data_dir` on this machine, 6 days after Phase A shipped. Do not proceed to a Phase B ADR yet.** |
| Date | 2026-08-07 |
| Scope | Investigation and design only, per Investigation 041's own deferral condition ("until real accumulated data exists to validate the report shape against"). No CLI code, no ADR filed or amended this session |
| Related | [Investigation 041](investigation-041-workgraph-stats-local-analytics-design.md) (the deferred design this checks the precondition for), [ADR-0033](../architecture/adr/0033-local-only-tool-call-logging.md) (Phase A, shipped 2026-08-01), `src/workgraph/stats.py::ToolCallLogStore`, `src/workgraph/doctor.py` (split-brain probing method reused here) |
| Method | Ran `workgraph doctor` first to enumerate every surface's live `data_dir`, exactly as R17's own split-brain concern requires, rather than assuming a single data_dir; then queried every real `tool_call_log` table directly with `sqlite3`, plus a machine-wide `find` for any other `.workgraph-data`/`workgraph.sqlite3` files doctor's three probed surfaces might have missed |
| Next free ID at start | Investigation 047 (confirmed: `investigation-046-r40-wildcard-import-candidate-file-gap.md` is the highest existing file in `docs/decisions/`) |

## Step 1 — Finding every real `data_dir`, not assuming one

`workgraph doctor` (read-only, all three surfaces) reported:

```
WARNING: surfaces resolved different data_dirs
=== cli ===  data_dir=/Users/rishabh.sethia/dev/workgraph/.workgraph-data       schema_version=10  repo_groups=workgraph-self  cross_repo_edges=0
=== daemon ==  data_dir=/Users/rishabh.sethia/Library/Application Support/workgraph  schema_version=10  repo_groups=Campaign Project  cross_repo_edges=1286  latest_edge_computed_at=2026-08-02T16:43:47+00:00
=== mcp ===  data_dir=/Users/rishabh.sethia/dev/workgraph/.workgraph-data       schema_version=10  (same as cli)
=== summary === distinct_data_dirs=2
```

Real split-brain, exactly the class R17/`doctor` exists to catch: the CLI/MCP
surfaces resolve to this dev checkout's own `.workgraph-data` (empty
`workgraph-self` group, no real cross-repo edges — a dev/test data_dir, not
where real multi-repo work happens); the daemon surface resolves to the
platform-global `~/Library/Application Support/workgraph`, which has the
real `Campaign Project` group and 1,286 real cross-repo edges as of
2026-08-02.

A machine-wide `find` for any `.workgraph-data*` or `workgraph.sqlite3` file
doctor's three probed surfaces might not cover turned up five more:

| Path | `schema_migrations` max version | Live? |
|---|---|---|
| `Desktop/Campaign Project/.workgraph-data` | 6 | No — predates migration 10 (`tool_call_log` doesn't exist in this file at all) |
| `Desktop/Campaign Project/.workgraph-data-inv010` | 6 | No |
| `Desktop/Campaign Project/.workgraph-data-inv010-nested` | 6 | No |
| `Desktop/Campaign Project/.workgraph-data-inv010-nested-b` | 6 | No |
| `Desktop/Campaign Project/.workgraph-data-inv012` | 6 | No |
| `Desktop/Campaign Project/.workgraph-data-phase6` | 6 | No |

All six are schema-version-6 relics — Investigation 010/012/Phase-6 test
fixtures, stale long before migration 10 (`tool_call_log`) shipped. None of
them has a `tool_call_log` table to query at all. Confirmed not live, not
included below.

**Three real, current `data_dir`s exist; only two are schema-10 and could
possibly hold `tool_call_log` rows.**

## Step 2 — Real numbers, queried directly

```sql
sqlite3 "/Users/rishabh.sethia/dev/workgraph/.workgraph-data/workgraph.sqlite3" "SELECT COUNT(*) FROM tool_call_log;"        -- 1
sqlite3 "/Users/rishabh.sethia/Library/Application Support/workgraph/workgraph.sqlite3" "SELECT COUNT(*) FROM tool_call_log;" -- 0
```

**Total real `tool_call_log` rows on this machine, across every live
`data_dir`, six days after Phase A shipped: 1.**

The one row that exists, in full:

```
id              = 719820de-f6aa-47b5-9640-c4973c868884
tool            = workgraph_search
called_at       = 2026-08-01T17:31:40+00:00
group_name      = (empty)
duration_ms     = 795.471959019778
ok              = 1
response_bytes  = 267
cross_repo_hit  = NULL
```

Date range: **a single point** (`min(called_at) == max(called_at)`, one row).
Tool distribution: `workgraph_search`: 1, every other tool: 0. `ok`
distribution: true: 1, false: 0. `cross_repo_hit`: NULL: 1, true: 0, false: 0
(NULL here is correct per ADR-0033's own design — `workgraph_search` has no
cross-repo dimension — but that also means this one row contributes zero
signal to the `cross_repo_hit` stat either way). `response_bytes`: a single
value, 267. No `response_bytes` distribution exists with n=1.

## Step 3 — Sufficiency assessment, stated explicitly

**Not sufficient**, and not because `retention_days=90` has been exceeded —
it plainly hasn't (day 6 of a 90-day window). The limiting factor is real
call volume, not retention.

Concretely, against this brief's own test questions:

- **"Can you compute a believable 'queries served in the last 7 days'
  number?"** Technically yes — the query runs and returns `1`. But a
  single-row "1" from one `workgraph_search` call six days ago is not a
  believable *report*, it's a coin flip on whether this investigation ran
  before or after that one call. Nothing about "1" validates whether the
  report's grouping/date-range design (per-tool breakdown, daily buckets,
  etc.) will hold up against real traffic shape — there is no traffic
  shape yet, only one point.
- **"Does `cross_repo_hit=true` appear often enough to be a meaningful
  stat?"** It has never appeared at all — not `true`, not `false`, only one
  `NULL` from a tool where it's structurally inapplicable. Investigation
  041 called this "the strongest of the three" target stats specifically
  *because* it's a real structural fact already in memory at response
  time — but that claim has zero real occurrences to confirm against.
  Whether it turns out stable, skewed, or noisy in practice is exactly the
  empirical question Investigation 041 said Phase A's own data should
  answer before Phase B commits to a report format, and it remains
  completely unanswered.

**A likely reason, worth naming rather than leaving as an unexplained
gap:** the daemon's own `data_dir` — the one with real, substantial
multi-repo activity (1,286 cross-repo edges, `Campaign Project` group,
daemon actively syncing real repos) — has **zero** `tool_call_log` rows.
`tool_call_log` is written by `mcp/server.py`'s five `@mcp.tool()`
handlers, which only fire when an agent actually calls a `workgraph_*` MCP
tool. Real edge-store growth without matching MCP-tool-call growth is
consistent with the same behavioral pattern Investigation 009 originally
measured (0 `workgraph_*` calls vs. 25 `codegraph_explore` calls across real
session transcripts) still holding six days after this instrumentation
shipped — and ADR-0028's 2026-08-07 amendment reopening this checkout to
CodeGraph/Graphify directly plausibly extends that same pattern rather than
correcting it. This investigation does not re-run Investigation 009's
transcript methodology to confirm that explanation — it would be a second,
separate investigation — but it is the most consistent reading of "real
cross-repo work happened here, real MCP-tool-call logging did not,"
and it means a pure day-count recheck may not be sufficient on its own (see
Step 5).

**Steps 3 and 4 of the required investigation (re-deriving Investigation
041's "2 of 3 honestly computable" claim against real rows; designing the
concrete report shape) are not performed here** — both are conditioned on
"if sufficient," and this investigation's answer is no. Investigation 041's
schema-level reasoning for why those two stats are honestly computable
stands unchanged (it was never data-dependent — it followed from what each
handler already computes in memory, which is still true), but re-deriving
it against real rows specifically requires rows that don't yet exist in
any meaningful quantity.

## Step 4 — What's missing, precisely

- **Volume**: 1 row where dozens-to-hundreds would be needed to see any
  real per-tool distribution, `ok` failure rate, or `cross_repo_hit`
  true/false split.
- **Tool diversity**: 1 of 5 tools represented (`workgraph_search` only);
  zero rows for `workgraph_context`, `workgraph_blast_radius`,
  `workgraph_coupled_repos`, `workgraph_affected_tests` — the three
  cross-repo-aware tools that would actually populate `cross_repo_hit`
  are entirely unrepresented.
- **Real `cross_repo_hit` occurrences**: zero, of either value. This is
  the single most important gap — it's the stat Investigation 041 rated
  strongest, and it has no real data point to confirm that rating against.
- **A `data_dir` where real cross-repo work and real MCP-tool-call logging
  both happen together**: currently split across two different `data_dir`s
  (edges in one, the lone log row in the other), which is itself a
  confound Phase B's design should be aware of, not just a sufficiency gap.

## Step 5 — Re-check condition

Not "later." Recheck at **whichever of these comes first**:

1. **30 more days** from this investigation (2026-08-07 → **2026-09-06**),
   giving `retention_days=90`'s own window room to matter and enough
   calendar time for normal usage to accumulate if the current low-volume
   pattern is just early-adoption thinness rather than structural; or
2. **The real `tool_call_log` row count across all live `data_dir`s
   (re-run this same `workgraph doctor` + `sqlite3 COUNT(*)` check) reaches
   50 or more**, with at least 3 of the 5 tools represented and at least
   one real `cross_repo_hit=true` and one real `cross_repo_hit=false` row
   among them — a low bar deliberately, chosen to be "enough to say
   something," not "enough for a polished report."

**If condition 1 is reached first and volume is still this thin** (single
digits), that is itself the finding worth a short follow-up note here or a
new short investigation — not a reason to keep silently pushing the
recheck date. Per Step 3's reasoning, a persistently near-zero
`workgraph_*` MCP-tool-call rate is a plausible, real signal about actual
tool adoption in this environment (an Investigation-009-shaped question),
separate from and prior to whether Phase B's report format is well-designed.

## Conclusion

| Question | Answer |
|---|---|
| Is real accumulated `tool_call_log` data sufficient to validate Phase B's report shape against? | **No — 1 row total, ever, across every real `data_dir` on this machine** |
| Is `retention_days=90` the limiting factor? | **No** — day 6 of 90; volume, not retention, is what's missing |
| Re-derive Investigation 041's "2 of 3 honestly computable" against real rows? | **Not performed** — conditioned on sufficiency, which failed |
| Design the concrete Phase B report shape (CLI output, flags)? | **Not performed** — same reason |
| Proceed to a Phase B ADR this session or soon? | **No-go.** Recheck at 2026-09-06 or 50+ real rows across ≥3 tools with both `cross_repo_hit` values represented, whichever comes first (Step 5) |
| Code, migration, or ADR filed this session? | **None** — investigation only, matching Investigation 041's own established cadence |
