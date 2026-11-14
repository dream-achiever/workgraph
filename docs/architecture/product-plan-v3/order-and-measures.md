# Order, success measures and open questions

Part of [product plan v3](./README.md).

## Order

Sizes: S is a day or less, M is a few days, L is a week or more.

| Step | Depends on | Size | Why here |
| --- | --- | --- | --- |
| V2-1..V2-4 | — | M | Version 2 leftovers (see [new-features.md](./new-features.md#version-2-leftovers)) |
| D1 | — | S | Every later feature scripts the work log; it needs a machine interface first |
| D4 | — | S | A false block in the backup teaches agents to rename things to dodge the filter |
| D3 | — | M | Agents edit skills and rules every day; a single budget owner stops them from growing back |
| D2 | D1 | M | Removes the hand-written apply scripts that every other item would otherwise add |
| E4 | — | S | Small and deterministic; E1 and E3 use it |
| E1 | D1, D2, E4 | M | Long chats are the most frequent quality problem in the field; hooks are installed through D2 |
| E2 | D2 | M | Every background job (E3, D7, lint, index) needs a safe scheduler |
| D7 | E2 | S | Runs as a scheduled job |
| D6 | D3 | M | Grouping and archiving shrink the queues that D3 and E1 feed |
| E3 | E2, E4, D6, D7 | S | Mostly a view over facts that already exist |
| D5 | — | S | Independent; uses the daemon's existing watcher |
| D8 | — | M | Needs each client's hook format checked by hand once |
| E5 | — | S | Independent; E6 uses it |
| Vision ADR | — | S | States the model boundary before E6 and E7 |
| E6 | E5, Vision ADR | M | Client rows as data on top of A1 |
| E7 | Vision ADR | M | Extends an existing MCP tool |
| E8 | D3 | M | The lint finds big docs; the splitter fixes them |
| E9 | D3, D4, E1, E2, E3 | M | Last: every personal script hands over once its replacement ships |

## Success measures

- A script can create, log and close a work item without parsing prose, and a failure is never silent (D1).
- No hand-written `apply-*.sh` or README-only proposal in `~/.agents/pending/`; every proposal has a test that
  ran before apply (D2).
- `agents lint` reports no file over its hard limit, and the budget numbers appear in exactly one file (D3).
- The managed instructions every client loads stay under 200 hand-written lines (D3).
- Every owned skill's front matter parses as strict YAML (D3).
- The backup gives no false block on the field's recorded files (kept as a test corpus) (D4).
- A secret-holding file never stays more open than `600` for longer than one daemon tick when the watch is on (D5).
- Lessons and todos waiting at session start shrink week over week; the review's top 5 each carry a command (D6).
- In Claude Code, a chat that crosses the handoff threshold gets a capsule, and the next chat starts with it,
  with no step from the developer except "new chat" (E1).
- No scheduled job runs a model on battery, and a job's failure shows in the next session block (E2).
- Every id and number in a brief or capsule summary appears in its sources, or is marked (E3, E4).
- The engine makes no model calls and no embeddings; the hub calls only a loopback runtime (ADR-0061).

## Open questions

1. **Personal scripts that already exist — decided 2026-11-14: workgraph owns the whole setup.** Each script in
   the user's hub becomes a thin alias that hands over to the workgraph command that replaces it (item E9), the
   pattern `handoff` → `agents work` used in version 2. Site-specific values move into local config files.
2. **One LaunchAgent per scheduled command, or one dispatcher — decided: one dispatcher LaunchAgent** that reads
   the schedule file, so the shared lock and the power checks are one code path.
3. **Transcript formats.** Claude Code's transcript is JSON lines with token usage; other clients either hide
   theirs or change the format between versions. Ship readers as data with a version check, and fall back to
   rule-only behaviour when a reader does not match.
4. **Budget defaults.** The field numbers (100/150 lines per skill, 300 characters per description) suit one
   developer's hub. Ship them as defaults, or ship looser defaults and let `agents init` offer the strict set?
5. **Name for the hub's own project in the work log** (D1.4): `hub` is proposed.

## Deferred

**Linux and Windows** (unchanged from version 2): a portable file lock, per-OS client paths, systemd and Task
Scheduler backends, notifications without `osascript`, power detection without `pmset`, and a CI matrix.

## Out of scope

- Models or embeddings in the engine (index, graph, ranking). The hub may manage and call free local models on
  loopback since [ADR-0061](../adr/0061-local-models-provider-and-delegation.md).
- Opening a new chat window for the user. No client allows it; E1 stops at the capsule and the reminder.
- Querying CI, deploy, ticket or chat systems. Tag drift (D7) lists candidates from git only.
- Editing installer-owned or repo-owned skills. Lint reports them as "not yours".
- Everything already out of scope in [PRODUCT_PLAN.md](../PRODUCT_PLAN.md#out-of-scope).
