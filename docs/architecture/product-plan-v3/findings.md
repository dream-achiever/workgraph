# What the field showed (version 3)

Part of [product plan v3](./README.md). Numbering continues from version 2 (F17–F40 in
[PRODUCT_PLAN.md](../PRODUCT_PLAN.md#what-the-field-showed-version-2)).

Each row states what the developer or agent did by hand, or what went wrong, and then the general problem.
Company names, hosts and ticket keys are left out on purpose.

## Work log and proposals

| # | What happened | General problem |
| --- | --- | --- |
| F41 | A scheduled script called `agents work start` with a 200+ character title. The command refused, the script ignored the exit code, and no item was created. The fix needed a second call to add next steps, and read the new id from "the last line of stdout" | The work log has no machine interface: no `--json`, no `--next`/`--file` on `start`, and errors that scripts cannot act on |
| F42 | `work start` run from the hub folder filed the item under project `agents`. Items for one effort ended up under `agents`, `agent-hub` and a repo name | Project resolution is silent when the current folder is not a repo, and there is no name for "the hub itself" |
| F43 | In one session, changes to chains, hooks and client hook settings were staged in four hand-made formats: a pending JSON, a README with a merge block, a hook script folder, and an `apply-claude.sh` | `stage`/`apply-pending` covers MCP servers only. Every other human-only file needs a hand-written proposal |
| F44 | The agent tested each proposal by hand: it piped sample prompts into a hook script and dry-ran an apply script against a copied home folder | A proposal carries no test, so the developer cannot see that it works before applying it |

## Agent files (skills, rules, hooks, docs)

| # | What happened | General problem |
| --- | --- | --- |
| F45 | The developer asked that every agent keep skills, rules, hooks and markdown small, with one responsibility each. Doctor checks only `SKILL.md` line counts, so the agent wrote a linter covering references, `AGENTS.md` rule sections, hub docs and hook scripts. Two hub files gave different budgets (150 lines vs 200/500) | Size budgets cover one file kind and have no single owner |
| F46 | The hand-written part of the always-loaded instructions was 246 lines, with procedures inside rules, plus about 70 generated lines (project table, capability map). Moving five procedures into skills brought it to 138 lines | Nothing measures or limits what every client loads on every turn |
| F47 | 31 of about 60 owned skills had front matter that strict YAML parsers reject (an unquoted colon followed by a space in the description). Lenient clients accepted it, stricter ones may not | Front matter is checked leniently, so broken skills look fine |
| F48 | Installer-generated skills without the usual marker were counted as the user's own, so the size audit flagged files the user must not edit | Skill ownership is guessed from one marker (v2 item B6.2 is still open) |

## Backup, secrets, queues and refs

| # | What happened | General problem |
| --- | --- | --- |
| F49 | Before adding a script to the backup, the agent scanned it for employer terms by hand. A short term matched inside an ordinary word ("unified"), so the agent renamed a git flag to avoid a false block | Backup `doc_terms` match substrings, and there is no "check this file before I add it" command |
| F50 | Installing an editor extension made the editor rewrite its settings file. The file mode went from `600` to `644`, exposing stored database passwords. It was caught only because doctor happened to run | Nothing notices when a file that holds secrets loosens its permissions |
| F51 | At session start the hub reported 20 human steps, 41 lessons and 80 review items. To make the 36 lessons reviewable, the agent grouped them by similarity (33 groups at one threshold, 31 at another) | The review lists items but does not rank them, group them or help the queues shrink |
| F52 | More than 30 per-change e2e test skills load in every session. The rule says "archive when merged", but nobody does it | Finished work keeps costing context |
| F53 | A script compared each release tag pinned as "deployed" with newer tags that share its prefix (after `git fetch --tags`), and opened one work item for the 6 of 29 lines that had moved | Pinned refs go stale silently |
| F54 | Seven hooks from five tools run on prompt and session events. Five clients still have no verified hook format, so every new behaviour reaches them as a rule only | No view of hook count, latency or coverage per client |

## Long chats, background jobs and local models

| # | What happened | General problem |
| --- | --- | --- |
| F55 | One chat reached 450k tokens over 14 hours. The agent built a tool that reads the client transcript (tokens, % of window, compactions, prompts, age, tool-error streak, developer corrections), writes a capsule from facts plus a short agent summary, saves one before compaction, and injects it once into the next chat | Nothing tells an agent its chat is degrading, and nothing carries a fact-based summary into the next chat |
| F56 | Seven scheduled jobs were written as hand-made LaunchAgents. One job lacked `/usr/sbin` on its `PATH` and printed `?` instead of failing. The status output cut off "not running". Every job carried its own battery check | No safe way to schedule a user command with power rules, logs and failure reporting |
| F57 | A morning brief was assembled from todos, lessons, open work, failed jobs, repo state, tag drift and the size lint | The facts exist in workgraph, but there is no daily summary view |
| F58 | A small local model summarised the brief and mistyped a lesson id. The agent added a check that flags any id or number missing from the source text | Agent-written text is not checked against its sources |
| F59 | 46 MCP servers do not fit a small model's context. The agent generated per-task subsets (code, triage, QA) from the registry, with mode `600` | No named subsets of the registry for small-context or task-specific sessions |
| F60 | Local models were wired by hand: an editor extension's YAML config, a coding agent pointed at a local endpoint, an IDE setting changed in the UI. One model tag did not exist; three downloaded models were too large to run beside the IDEs | Local model front ends are not clients the hub knows about |
| F61 | Searching past postmortems, runbooks, lessons and skills by meaning found the right incident first for two real symptoms | Agents cannot search the hub's own knowledge, not even by keyword |
| F62 | A 1,157-line guide and a 348-line plan were split into topic files: fence-aware split, an index, a check that no line was lost, and in-page links rewritten across files | Splitting a big doc safely is repeated by hand |
