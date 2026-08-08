# Investigation 024 — Real-usage re-validation after Investigation 019 (Campaign daemon fix)

| Field | Value |
|-------|-------|
| Status | **Findings — inconclusive on the intended question, confirms a prior one.** Real usage of `workgraph_*` MCP tools is still 0 since Investigation 019's 2026-07-26 fix, but the one real post-fix session never had `workgraph` registered at all — the root multi-repo workspace where it *is* registered was not reopened for any agent session since 2026-07-16. Investigation 019's own open question ("did Cursor's MCP client reload the corrected config?") remains **untested**, not answered. |
| Date | 2026-07-29 |
| Scope | Real Cursor agent-transcript history for the Campaign workspace, post-Investigation-019 |
| Related | [Investigation 009](investigation-009-real-usage-validation.md) (original 0-usage audit, method reused verbatim); [Investigation 019](investigation-019-campaign-mcp-reconcile-resume.md) (fixed daemon population, could not confirm MCP client reload); [ADR-0028](../architecture/adr/0028-investigation-009-adoption-registration.md) (registration fix; explicitly rules out ranking/edge-type changes as a response to adoption findings); [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) success criteria |
| Method | Same as Investigation 009: locate this machine's Cursor agent-transcript storage, parse every transcript for `CallMcpTool` invocations of `workgraph_*` vs. `codegraph_explore`, restricted here to transcripts dated after 2026-07-26 (Investigation 019's fix date). No fixture re-run substituted for real data. |
| Next free ID at start | Investigation 024 |

## The question

Investigation 009 found 0 real `workgraph_*` MCP calls across 3 transcripts (25 `codegraph_explore` instead), attributed to registration: the workspace in use registered CodeGraph only. ADR-0028 fixed registration for the Campaign workspace. Investigation 019 (2026-07-26) then got that workspace's daemon fully populated (978 live `cross_repo_edges`) but explicitly flagged as unresolved: *did Cursor's MCP client actually reload the corrected `.cursor/mcp.json`?* Nobody re-ran Investigation 009's audit since. Has real usage changed?

## Step 1 — locate the evidence

Investigation 009 parsed `CallMcpTool` entries from this machine's Cursor agent-transcript storage. Located and confirmed still active: `~/.cursor/projects/<url-safe-workspace-path>/agent-transcripts/<id>/<id>.jsonl` (one JSON-Lines file per agent session; role/content/tool_use schema unchanged from what Investigation 009 described). Storage location has **not** moved since 2026-07-19 — accessible, method reused unmodified.

## Step 2 — corpus and real counts

All Cursor project slugs whose path starts with the Campaign workspace root or one of its member repos, and every `agent-transcripts/*` entry under each, sorted by file mtime:

| Date | Workspace window (Cursor project slug) | `.cursor/mcp.json` in that window | Transcript |
|------|------------------------------------------|-------------------------------------|------------|
| 2026-07-02 (×4) | `Campaign-Admin-Backend-campaign-admin-be`, `Campaign-Admin-Frontend-user-survey` | not re-checked (pre-ADR-0028) | — |
| 2026-07-06 → 2026-07-16 (×6) | `Campaign-Project` (**root**, workgraph-registered) | — | latest of these: 2026-07-16 12:06 |
| 2026-07-16 → 2026-07-17 (×3) | `Campaign-Project-campaign-ai-dlc`, `Campaign-Project-user-survey` | per-repo `codegraph` only | — |
| 2026-07-21 → 2026-07-23 (×5) | `Campaign-Project-campaign-admin-be` | per-repo `codegraph` only | all before cutoff |
| **2026-07-28 13:43** | `Campaign-Project-campaign-admin-be` | **`codegraph` only — no `workgraph` entry** | **`1503538b-9275-4a88-bd7d-56a360b82610`** (only one after the 2026-07-26 cutoff) |

20 transcripts total across the whole Campaign corpus, all time. **Exactly one is dated after Investigation 019's 2026-07-26 fix**, confirmed both by file mtime and by an embedded session timestamp inside the transcript itself (`Tuesday, Jul 28, 2026, 1:43 PM (UTC+5:30)`). The **root** `Campaign-Project` workspace — the one whose `.cursor/mcp.json` actually registers `workgraph` (verified this session, matches Investigation 019 exactly: sole `workgraph` server, `WORKGRAPH_GROUP=Campaign Project`) — has **zero** transcripts of any kind after 2026-07-16, twelve days *before* Investigation 019's fix and still true today.

### The one post-cutoff transcript

Real task: *"User Segment Versioning should happen for the APIs mentioned below using Aspect, just like done for Campaign creation, updation etc."* — an in-repo Spring/Java Aspect-based versioning feature for `campaign-admin-be`, single-repo in nature (no cross-repo question was asked).

Tool calls (verified by parsing `tool_use` blocks directly, not by string-matching the raw file):

| Tool | Count |
|------|-------|
| `CallMcpTool` → `codegraph_explore` (server `user-codegraph`) | **11** |
| `CallMcpTool` → any `workgraph_*` | **0** |
| `GetMcpTools` (server discovery) | 2, against `project-0-campaign-admin-be-codegraph` and `user-codegraph` — `workgraph` was never queried because it was not among the registered servers in this window |
| Literal string `"workgraph"` anywhere in the transcript (case-insensitive) | **0** |

This matches Investigation 009's original pattern exactly, for the same underlying reason: the window this real session ran in — a Cursor instance opened directly on the `campaign-admin-be` sub-directory, not the root `Campaign Project` multi-repo workspace — has its own separate `.cursor/mcp.json` (`Desktop/Campaign Project/campaign-admin-be/.cursor/mcp.json`) registering **only** `codegraph`. `workgraph` was not reachable from this window regardless of daemon population or MCP-client reload state.

## Config-drift check (separate from usage counts, as requested)

The root workspace's `.cursor/mcp.json` (`~/Desktop/Campaign Project/.cursor/mcp.json`) is **unchanged and correct** — still exactly what Investigation 019 left: sole `workgraph` entry, corrected `WORKGRAPH_GROUP=Campaign Project`. **No drift.** The gap is not a broken config; it's that no agent session has run inside the workspace window where that config lives, at any point since 2026-07-16.

## Hit / miss summary (real usage only)

| Kind | Count | Notes |
|------|-------|-------|
| Real `workgraph_*` calls, any post-fix session | 0 | Only one real Campaign-related session exists post-fix, and it ran in a window without `workgraph` registered |
| Real cross-repo question asked, any post-fix session | 0 | The one real session's task was single-repo (Aspect versioning in `campaign-admin-be`) |
| Root-workspace (`workgraph`-registered) sessions, any, post-fix | 0 | Root workspace not reopened since 2026-07-16 |
| MCP-client-reload question (Investigation 019) | **Still open — untested**, not confirmed either way | No session exists in the one window where it could be tested |

## Verdict vs VISION.md

VISION's success criteria: install once, point at a workspace, connect an assistant to a **single** MCP server, ask cross-repository questions naturally, get fast/accurate/deterministic answers without manually searching or configuring multiple tools.

**This audit cannot confirm or deny that criteria are being met**, because the necessary condition to test it — a real agent session in the root Campaign workspace, after the fix — hasn't happened yet. What it does confirm: the *pattern* Investigation 009 found (real work happens in narrower, per-repo windows where only `codegraph` is registered, not the root multi-repo workspace where `workgraph` lives) is still the dominant real-world usage shape, independent of daemon population or MCP-client reload state. Fixing the daemon (Investigation 019) and the root config (ADR-0028) addressed necessary but not sufficient conditions — the actual human workflow of opening a sub-repo folder directly for single-repo feature work bypasses both fixes entirely, by construction, regardless of whether they're correct.

**This is not a regression and not a new finding requiring a code fix.** ADR-0028 already ruled out ranking/edge-type changes in response to Investigation 009's findings, and nothing here changes that: the miss classification is still 100% "tool not on the agent's path / window never opened," not a ranking, data, or provenance failure. No product code was touched or should be, per this investigation's own evidence.

## Recommendation (concrete, not a menu)

The next step is **not a code change**. It is, in order:

1. **The concrete, immediate ask for Rishabh:** the next time real Campaign work is done, open the **root** `~/Desktop/Campaign Project` workspace (not an individual member repo like `campaign-admin-be`) in Cursor, at least for tasks that plausibly touch more than one repo, so the already-correct `workgraph` registration is actually reachable. Without this, Investigation 019's own open question (client-reload) can never be tested, and neither can VISION's success criteria.
2. Separately, **worth a product decision, not an engineering task**: single-repo feature work (like the User Segment Aspect task in this transcript) is currently and correctly served by per-repo `codegraph` alone — `workgraph`'s value is cross-repo by design (Investigation 009 finding #2, still true). If the intent is for `workgraph` to also be reachable from sub-repo-scoped windows (so cross-repo questions can be asked without switching to the root workspace), that's a registration-strategy decision (e.g., register `workgraph` in every member repo's own `.cursor/mcp.json` too), not something this investigation should decide unilaterally.
3. Re-run this exact audit once a real root-workspace session exists post-fix. Until then, "real usage improved" cannot honestly be claimed — the honest status is **untested, not zero-and-failing**.

## Self-host flip condition (ADR-0028 point 4) — explicitly not evaluated

Per this session's scope, the self-host flip condition (whether the `workgraph` checkout itself should dogfood `workgraph` MCP instead of provider-first CodeGraph/Graphify) was **not attempted**. In this investigator's judgment it is lower priority than confirming adoption in the real multi-repo target scenario (Campaign) above — Campaign is the actual product target VISION.md describes; the `workgraph` checkout dogfooding itself is a secondary signal. Flagged here as a recommendation for human review, not a decision acted on.

## Follow-up (2026-07-29) — staging recommendation #2 as a proposal, not applying it

Recommendation #2 above ("register `workgraph` in every member repo's own `.cursor/mcp.json` too") is actioned here only as far as **staging a reviewable proposal** — no file outside this repo's own git checkout was written. Filed as a follow-up section on this investigation rather than a new Investigation number: it isn't a new question, it's the direct next step on a recommendation this doc already made: locate current state, then show (not apply) the diff that would implement it.

**Why staging matters here specifically:** the Campaign workspace is shared with a collaborator (Rishabh) who actively works in `campaign-admin-be` day to day (per this investigation's own corpus — the one real post-fix session was his). Changing his registered MCP tool surface without him knowing first is a real workflow disruption, not a no-op — a fourth server appearing in his tool list changes what an agent might reach for mid-task. Proposals only; Rishabh (and Rishabh, for `campaign-admin-be` specifically) need to sign off before anything is written.

### Step 1 — current state (re-verified fresh, not assumed from the prior finding)

Every `.git`-containing directory directly under `~/Desktop/Campaign Project/` was enumerated (13 total: `avengers`, `binder`, `campaign-admin-be`, `campaign-ai-dlc`, `campaign-dps`, `campaign-dps-mtv`, `campaign-dps-oneapp`, `datasnack`, `datasnack-batch`, `dt-lambda`, `offer-selector-service`, `tasker`, `user_survey`). Only **four** have their own `.cursor/mcp.json`:

| Member repo | Current registration | Matches Investigation 024's finding? |
|---|---|---|
| `binder` | `codegraph` only | Confirmed (not directly audited before; consistent) |
| `campaign-admin-be` | `codegraph` only | **Confirmed** — same file this investigation already inspected, re-checked, unchanged |
| `campaign-dps` | `codegraph` only | Confirmed |
| `tasker` | `codegraph` only | Confirmed |

The other nine member repos (`avengers`, `campaign-ai-dlc`, `campaign-dps-mtv`, `campaign-dps-oneapp`, `datasnack`, `datasnack-batch`, `dt-lambda`, `offer-selector-service`, `user_survey`) have **no** `.cursor/mcp.json` of their own at all — opening one of those directly registers no MCP server, not even `codegraph`. They're out of scope for "add `workgraph` alongside the existing `codegraph` entry" since there's no existing entry to add alongside; flagged here, not acted on.

### Step 2 — proposed diff, per file (not written)

Same shape as the root workspace's already-correct entry (`~/Desktop/Campaign Project/.cursor/mcp.json`, Investigation 019's format) — command, args, and all three env vars identical across every member repo, because `workgraph mcp`'s repo-scoping comes from `WORKGRAPH_GROUP` / `active_file` / cwd at query time (`src/workgraph/mcp/context.py`), not from anything in the MCP server's launch args. Confirmed from source before proposing this, not assumed. Proposed addition to each of the four files (`binder/.cursor/mcp.json`, `campaign-admin-be/.cursor/mcp.json`, `campaign-dps/.cursor/mcp.json`, `tasker/.cursor/mcp.json`), keeping the existing `codegraph` entry untouched:

```json
{
  "mcpServers": {
    "codegraph": {
      "type": "stdio",
      "command": "codegraph",
      "args": ["serve", "--mcp"]
    },
    "workgraph": {
      "command": "/Users/rishabh.sethia/dev/workgraph/.venv/bin/workgraph",
      "args": ["mcp", "--config", "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml"],
      "env": {
        "WORKGRAPH_CONFIG": "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml",
        "WORKGRAPH_DATA_DIR": "/Users/rishabh.sethia/Library/Application Support/workgraph",
        "WORKGRAPH_GROUP": "Campaign Project"
      }
    }
  }
}
```

This is identical in all four proposed files — only the pre-existing `codegraph` block (already present, untouched) varies by which repo's `.cursor/mcp.json` it's in, and it doesn't, in practice, since all four currently have the exact same `codegraph` stanza too.

**Not written anywhere.** This is a proposal for review, not a staged file change — unlike Part A of this session's release-please fix, there is nothing in this repo's `git status` for this part. Needs sign-off from Rishabh, and specifically from Rishabh for `campaign-admin-be` before that one file changes, since it's his active daily-work window.

## Follow-up (2026-07-29, later) — applied to all four member repos

The proposal above was **applied**, on explicit instruction, to all four files: `binder/.cursor/mcp.json`, `campaign-admin-be/.cursor/mcp.json`, `campaign-dps/.cursor/mcp.json`, `tasker/.cursor/mcp.json`. Existing `codegraph` entries were left untouched; `workgraph` was added alongside. No commits were made in any of the four repos — edits are working-tree-only, per instruction. This closes the loop on recommendation #2 (`## Recommendation (concrete, not a menu)` above) for the four repos that already have their own `.cursor/mcp.json`; the other nine member repos remain out of scope, unchanged from Step 1's finding.

**Re-verification before writing:** all four files were re-read first and confirmed still `codegraph`-only, unchanged since this doc's prior "Step 1 — current state" check earlier the same day. No drift.

**Values, derivation:** command and config path were **not re-derived independently** — both were read directly from the root workspace's own `~/Desktop/Campaign Project/.cursor/mcp.json` (the already-working entry, unchanged since Investigation 019), then reused verbatim in all four files:
- `command`: `/Users/rishabh.sethia/dev/workgraph/.venv/bin/workgraph`
- `--config` / `WORKGRAPH_CONFIG`: `/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml`

Both were confirmed to exist on disk (binary is executable; toml file present) before use.

**Cursor-native substitution — checked, found unusable here:** researched whether Cursor's own mcp.json parser supports variable substitution (`${workspaceFolder}`, `${userHome}`, `${env:NAME}`, etc.) that could express the root's path relative to each member repo's own file, instead of a hardcoded absolute path. Cursor's current docs (cursor.com/docs/mcp.md) do document `${workspaceFolder}`, `${workspaceFolderBasename}`, `${env:NAME}`, `${userHome}`, and `${pathSeparator}`/`${/}` substitutions. Critically, `${workspaceFolder}` resolves **per-file**, to the folder containing that specific `.cursor/mcp.json` — i.e., for a member repo's own file it resolves to that member repo, not to the root one level up. **No parent-relative expression is documented** (no `${workspaceFolder}/..`-equivalent). Since the root binary/config sit one level *above* each member repo, there is no verified, documented way for Cursor's substitution to reach them from inside a member repo's own file. Per the instruction's own fallback rule, this means: use the same literal absolute path in all four files, exactly matching the root's already-working entry — which is what was done. **Do not re-investigate this specific question again** unless Cursor ships a documented parent-relative or multi-root substitution mechanism; re-check cursor.com/docs/mcp.md's changelog before assuming this has changed.

**`WORKGRAPH_DATA_DIR` deliberately omitted** from all four new entries, unlike the root config's entry (which does set it explicitly to `/Users/rishabh.sethia/Library/Application Support/workgraph`, and unlike this doc's own earlier proposal draft above, which had copied that explicit value). Omitting it lets each new entry fall back to the platform default data directory — the same default the `workgraph` daemon itself resolves to when no override is given. Setting it explicitly in some registrations and not others risks a split-brain where an explicit override in one config and a default-resolved path in another silently point at different data directories (the doctor R17 failure class). Omitting it everywhere except the pre-existing root entry (left as-is, not touched by this change) avoids introducing that risk in the four new entries; it does mean the root entry and the four new entries are not byte-identical in their `env` block — that asymmetry is intentional, not an oversight.

**Not done, per explicit instruction:** no commits, in this repo or any of the four member repos. **Still outstanding, flagged again:** Rishabh has not been given a heads-up that `campaign-admin-be`'s registered MCP tool list now includes `workgraph` — this remains a courtesy notification for Rishabh to send, not an action for this session to take.
