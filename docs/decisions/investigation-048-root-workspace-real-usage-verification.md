# Investigation 048 — Real-usage verification, root workspace, post-2026-07-26 fix

| Field | Value |
|-------|-------|
| Status | **Still-untested — unchanged from Investigation 024, now confirmed to persist 23 days after the fix.** Zero agent sessions of any kind in the root Campaign Project workspace since 2026-07-16 — before Investigation 019's 2026-07-26 fix and before Investigation 024's 2026-08-01 audit. New this session: the workspace's own Cursor-side storage (not just chat transcripts) shows zero activity of any kind since 2026-07-20, including the MCP tool-discovery cache for `workgraph` itself — meaning even a client-side reconnect event, independent of any chat message, hasn't happened post-fix either. |
| Date | 2026-08-08 |
| Scope | Investigation only. No source, config, or MCP registration file modified, in this repo or any Campaign member repo |
| Related | [Investigation 019](investigation-019-campaign-mcp-reconcile-resume.md) (2026-07-26 fix — group/edges populated, MCP client reload left untested), [Investigation 024](investigation-024-adoption-revalidation-post-inv019.md) (2026-08-01 — found zero root-workspace sessions since 2026-07-16, left the reload question open), [Investigation 009](investigation-009-real-usage-validation.md) (original method) |
| Method | Re-read the live root-workspace `.cursor/mcp.json`; re-located and re-verified the Cursor project slug for the root workspace specifically (ruling out unrelated hash-suffixed and member-repo-suffixed slugs); enumerated every transcript and every other stored artifact under that slug by mtime | 
| Next free ID at start | Investigation 048 (confirmed: `investigation-047-tool-call-log-data-sufficiency-check.md` is the highest existing file in `docs/decisions/`) |

## The question

Investigation 024 found zero real `workgraph_*` MCP calls post-Investigation-019-fix, but attributed this entirely to the fact that no agent session had run in the root Campaign Project workspace (the only window where `workgraph` is registered) since 2026-07-16 — twelve days *before* the fix even landed. Investigation 019's own open question — did Cursor's MCP client actually reload the corrected config? — was therefore never tested, only left open. This investigation re-checks, as of today, whether a real session has since occurred in that window.

## Step 1 — root workspace `.cursor/mcp.json`, re-read live

```
~/Desktop/Campaign Project/.cursor/mcp.json:
{
  "mcpServers": {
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

Identical to what Investigation 019 left and Investigation 024 re-confirmed: sole `workgraph` entry, no `codegraph`, `WORKGRAPH_GROUP=Campaign Project`. **No drift** in the nine days since Investigation 024's last check.

## Step 2 — locating the root workspace's transcript slug, not a lookalike

`~/.cursor/projects/` contains 8 differently-suffixed slugs whose name starts `Users-rishabh-sethia-Desktop-Campaign-Project`. Only one is the root workspace:

| Slug | What it is | Contents |
|------|-----------|----------|
| `Users-rishabh-sethia-Desktop-Campaign-Project` (no suffix) | **The root workspace** — matches the path Investigation 019/024 edited `.cursor/mcp.json` in | 7 transcripts, canvases, an `mcps/` tool-discovery cache — real data |
| `...-Campaign-Project-{0a70620,271fd39,2f8f76b,3218783,34636b8,71e0936,ae65d65,ce5e31b}` (8 hash-suffixed) | Short-lived/empty window slugs (mtimes scattered Jul 3 – Jul 28) | **Zero files of any kind** in every one — no transcripts, no canvases, nothing. Not the root workspace's real storage; ruled out |
| `...-Campaign-Project-{binder,tasker,user-survey,campaign-admin-be,campaign-dps,campaign-ai-dlc,...}` | Member sub-repo windows (each with its own `.cursor/mcp.json`, per Investigation 024's follow-up) | Separate storage, separate scope — out of scope for "root workspace" by definition (Investigation 024's own past miss was conflating these) |

Confirms Investigation 009/024's slug identification was already correct and remains correct; no change in Cursor's slug-naming scheme.

## Step 3 — newest transcript in the root workspace slug

All 7 transcript files under `agent-transcripts/*/`, by mtime:

| Transcript file | mtime |
|---|---|
| `8ca24ee2-…jsonl` | 2026-07-06 11:31:56 |
| `93d6635d-…jsonl` | 2026-07-08 15:13:50 |
| `935cf537-…jsonl` | 2026-07-10 19:18:43 |
| `ca4b02ff-…jsonl` | 2026-07-14 12:54:28 |
| `3bd6a92e-…jsonl` | 2026-07-14 16:18:43 |
| `7c6dde73-…jsonl` | 2026-07-15 17:51:43 |
| `84ef148e-…jsonl` (newest) | **2026-07-16 12:20:59** |

Identical set to what Investigation 024 found on 2026-07-29/08-01 (same 7 files, same newest mtime). **No new transcript** has landed in the 8 days between Investigation 024's audit and today (2026-08-08), and none in the 23 days since Investigation 019's 2026-07-26 fix. Per this investigation's own method (step 3): stopping here rather than extrapolating from an older session, since none exists after the fix.

## Step 4 — a sharper negative signal than "no transcript": zero storage activity of any kind

Beyond transcripts, the root workspace's entire Cursor project directory (`canvases/`, `agent-tools/`, `terminals/`, and `mcps/` — Cursor's per-server tool-discovery cache) was checked for anything newer than the last known transcript. The single newest file anywhere in the whole directory tree is:

```
mcps/project-0-Campaign_Project-workgraph/tools/workgraph_coupled_repos.json  →  2026-07-20 10:13:24
```

— the `workgraph` MCP server's own cached tool schema (`workgraph_blast_radius`, `workgraph_context`, `workgraph_coupled_repos`), written the one time Cursor's MCP client connected to and enumerated this server. That timestamp is **2026-07-20 — six days before Investigation 019's fix (2026-07-26)**. No file under this workspace's Cursor storage, of any kind, has a newer mtime. This means:

- The workspace window has not been opened by Cursor at all (not just "no chat message sent") since 2026-07-20.
- The last recorded `workgraph` MCP tool-discovery event predates the fix — there is no evidence the client has reconnected to (and thus reloaded the config for) `workgraph` since the fix landed, independent of whether any chat used it.

This doesn't prove the client *would* fail to reload on next connect (tool schemas are static regardless of `data_dir`/`WORKGRAPH_GROUP` values, so a same-schema reconnect might not necessarily rewrite this file — that mechanism wasn't verified here and isn't assumed). It does confirm the reload question remains **exactly as untested as Investigation 019 left it**, now with directly-dated evidence of the last known connection event rather than only the absence of a transcript.

## Steps 5–6 — not applicable

No post-fix transcript exists to count `workgraph_*`/`codegraph_explore` calls against, check for prompt-coaching, or evaluate answer accuracy. Per the brief's own instruction, this is reported plainly rather than substituted with the pre-fix (2026-07-16) or unrelated member-repo sessions.

## Hit / miss summary

| Check | Result |
|-------|--------|
| Root workspace `.cursor/mcp.json` still correct, no drift | **Hit** |
| Correct project slug identified (root, not a lookalike or member repo) | **Hit** |
| New transcript exists post-2026-07-26 fix | **Miss** — none; newest is 2026-07-16, ten days *before* the fix |
| New transcript exists post-Investigation-024 (2026-08-01) | **Miss** — none |
| Any Cursor-side workspace activity (not just chat) post-fix | **Miss** — newest file of any kind is 2026-07-20, still pre-fix |
| Investigation 019's MCP-client-reload question resolved | **Still open — untested**, not confirmed either way |

## Verdict

**Still-untested**, unchanged in kind from Investigation 024, now confirmed unchanged in fact 23 days after the fix and 8 days after the last audit. What's still missing is exactly what Investigation 024 already named: a real agent session opened directly in the **root** `~/Desktop/Campaign Project` workspace window. None has occurred — not before the fix's own follow-up audit, not since. This session adds one new piece of evidence (the `mcps/` tool-discovery cache dated 2026-07-20, six days pre-fix, is the single newest file anywhere in the workspace's storage) that sharpens *how* untested it is — the window hasn't been opened at all, not merely "opened without asking a cross-repo question" — but it is the same open question, not a new one.

Per this investigation's explicit scope, this does not reopen ADR-0028 and is not treated as a new, previously-unknown gap: RISKS.md and CROSS_REPO_ROADMAP.md are unchanged this session.

## Explicit non-actions

- No source, config, or MCP registration file modified — in this repo or any Campaign member repo.
- No synthetic/staged query run to manufacture a transcript.
- No file outside this repo's own git checkout was written.
- Investigation 024's recommendation (open the root workspace directly, at least for cross-repo-shaped tasks) is unchanged and still the only concrete next step — repeated here, not re-litigated.
