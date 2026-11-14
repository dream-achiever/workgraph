# Track D: improve what exists

Part of [product plan v3](./README.md). Each item names the findings it closes ([findings.md](./findings.md)) and
the version 2 feature it extends ([PRODUCT_PLAN.md](../PRODUCT_PLAN.md)).

## D1. Work log as a machine interface (F41, F42; extends C2)

1. `agents work start TITLE [--next TEXT]... [--file PATH]... [--gap TEXT]... [--json]` creates the item and its
   first log entry in one call. `--json` prints `{"id", "project", "status"}`.
2. Every `agents work` subcommand takes `--json`, exits non-zero with a reason on failure, and prints the item id
   alone on stdout with `--quiet`.
3. Title over the limit: the error names the limit and the length, and suggests putting the detail in `--next`.
   `--title-trim` cuts at a word boundary and keeps the full text as the first next step.
4. Project resolution: when the current folder is not inside a git repo and `--project` is not given, warn and
   name the project that will be used. The hub folder resolves to a fixed project name, `hub`, and
   `--project agents` and `--project agent-hub` become aliases of it (existing items are moved once, with a backup).
5. The same machine interface (principle 13) for `agents todo add`, `agents lessons add` and `agents review`.

## D2. Stage and apply for every human-only file (F43, F44; extends B3.1)

1. `agents pending stage KIND` for `hooks`, `chains`, `triggers`, `guard` and `client-hooks` (a client's own hook
   settings, for example `~/.claude/settings.json`), next to the existing MCP kind. A proposal is one JSON file in
   `~/.agents/pending/` with the block to merge, why, who staged it, and an optional test.
2. A proposal test is a list of `{input, expect}` pairs (stdin and expected stdout or exit code) for hooks, or a
   command for other kinds. `pending show ID` runs it in a sandbox home and shows pass/fail beside the diff.
3. `agents pending list|show|apply|reject`: apply shows one combined diff, asks, backs up, merges, syncs and adds
   an undo entry (`agents restore`). It replaces hand-written README merge blocks and `apply-*.sh` scripts.
4. Doctor warns about hand-written `apply-*.sh` files and README-only proposals in `pending/`, and names the
   command that replaces them.
5. Each staged proposal adds a todo. Applying or rejecting the proposal closes the todo.

## D3. Agent-file lint (F45–F48; extends B6.1 and B6.2)

1. `agents lint [PATH...] [--all] [--json] [--fix]`, also run as a doctor section. With no path it lints the hub;
   with paths it lints a repo's skills and docs.
2. File kinds and default budgets (lines unless stated). The defaults come from the field; the user changes them
   in one file, `~/.agents/budgets.json`, and docs link to it instead of copying the numbers.

   | Kind | Target | Hard limit |
   | --- | --- | --- |
   | `SKILL.md` | 100 | 150 |
   | `e2e-*` `SKILL.md` | 120 | 150 |
   | `references/*.md` | 120 | 150 |
   | Skill description (characters) | 250 | 300 |
   | One rule section in `AGENTS.md` | 4 | 6 |
   | Hand-written part of `AGENTS.md` | 150 | 200 |
   | Other hub markdown | 120 | 150 |
   | Hook script | 60 | 100 |

3. **Always-loaded total:** report the hand-written and generated parts of the managed instructions separately.
   Make the generated blocks compact (one line per project, and a link to `CAPABILITIES.md` instead of the inline
   map) so they stay under a fixed share of the budget.
4. **Strict front matter:** parse with a strict YAML parser. `--fix` quotes a description that contains a colon followed by a space, and
   changes nothing else; a check confirms the parsed value is unchanged.
5. **Owners by content** (finishes B6.2): installer-owned skills are found by markers held as data (generated-file
   banners, installer paths), not by one suffix. Linked and installer-owned skills are reported as "not yours",
   never as over budget.
6. Opt-in pre-commit check for a repo (`agents lint --install-hook REPO`). It writes `.git/hooks/pre-commit` only
   when asked and refuses when the repo already uses a hook manager (print the line to add instead). It blocks
   only files that cross the hard limit in this commit. workgraph still does not use git hooks for syncing.

## D4. Backup scanner precision (F49; extends C1.3)

1. `doc_terms` and `name_terms` match whole words by default. A term can opt into substring matching
   (`{"term": "...", "substring": true}`).
2. `agents backup check PATH...` builds and scans only those files and prints each hit with its line and term.
   It never commits or pushes. Agents run it before adding a file to the backup's include list.
3. The backup report shows the matched term and line for every blocked file, never the surrounding secret text.

## D5. Secret-file permission watch (F50; extends doctor `secrets`)

1. Files the doctor knows to hold secrets (client settings with connection passwords, generated MCP profiles,
   capsules) are registered with their expected mode.
2. The daemon already watches the file system. When such a file's mode loosens, it restores the mode (opt-in,
   `agents doctor --watch-modes on`) or posts a notification and a review item. Each restore is logged.
3. Docs warn that installing an editor extension may rewrite that editor's settings file.

## D6. A review that shrinks the queues (F51, F52; extends C5 and B2.5)

1. `agents review` ranks items by impact and age and prints the top 5 with their commands. The full list stays in
   `hub-review.md`.
2. `agents lessons review --group` walks lessons in groups (same component, then overlap of distinctive words, which
   needs no model). One decision can promote or reject a whole group, and the developer can still split it.
3. **Finished e2e skills:** `agents skills archive --merged` lists e2e skills whose branch is merged into the
   default branch, or whose work item is `done`. It moves them to the archive after confirmation.
4. Todos older than 30 days ask once whether they are still needed (`keep`, `drop`, `snooze`).

## D7. Pinned-ref drift (F53; extends B5)

1. `worktree pin --check-newer` runs `git fetch --tags` (the only network call, in the user's own git) and lists
   tags that are newer than each pinned ref and share its prefix.
2. Each newer tag is shown as a candidate only, with the pin's evidence line. workgraph never claims a deployment.
3. New drift since the last run becomes one review item and, optionally, one work item.

## D8. Hook health and client hook formats (F54; finishes B1.4)

1. Doctor lists each hook event per client with the number of hooks and their measured median run time. It warns
   above a budget (default: 1 s in total per prompt event).
2. Verify the hook formats of Codex, VS Code, Junie, Kiro and Copilot CLI and record them in `clients.toml`, so
   the guard, the session block and the handoff hooks (E1) reach every client that supports hooks.
3. For clients with no hooks, `agents status` shows which behaviours they get only as rules.
