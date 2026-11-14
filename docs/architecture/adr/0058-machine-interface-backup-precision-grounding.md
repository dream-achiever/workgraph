# ADR-0058: Work log machine interface, backup term precision and a grounding check (plan v3, wave 1)

- **Status:** Accepted
- **Date:** 2026-11-14
- **Related:** [product plan v3](../product-plan-v3/README.md) items D1, D4, E4;
  findings F41, F42, F49, F58; ADR-0056 (work log, backup)

## Context

Agents are the main callers of `workgraph agents work`, `todo`, `lessons` and
`review`, yet those commands printed text meant for people. An agent had to make
two calls to start an item with its next steps, and a title over the limit failed
with no hint. Items for the hub were split across `agents` and `agent-hub`.

The backup filter matched `doc_terms` and `name_terms` as substrings, so a short
term blocked unrelated words (`om` in `commit`) and the report did not say which
term or line caused a block.

Local models and agents write briefs, reports and handoff capsules. The details
a reader acts on (ids, ticket keys, versions, paths, counts) are the details a
model most often invents, and nothing checked them.

## Decision

### D1. Work log as a machine interface

- `agents work start TITLE [--next T]... [--file P]... [--gap T]... [--json]
  [--quiet] [--title-trim]` records the item and its first steps in one write.
- Every `agents work` subcommand takes `--json`. On failure the exit code is 1
  and, with `--json`, stdout holds `{"error": ..., "command": ...}`.
- A title over 200 characters fails with its length, the limit, and the two
  ways out. `--title-trim` cuts at a word boundary and keeps the full text as
  the first next step.
- Project resolution: an explicit `--project` (hub aliases fold), then the hub
  folder (`hub`), then the git repository, else the folder name with a warning.
  `agents`, `.agents` and `agent-hub` are aliases of `hub`; the first `work`
  command moves items filed under them into `hub`, after copying the old folders
  to `~/.mcp/backups/<stamp>-worklog-hub/`.
- `agents todo add`, `agents lessons add` and `agents review` take `--json`.

### D4. Backup scanner precision

- Terms match whole word parts. A letter on either side stops a match; digits,
  `_`, `-`, `.` and camelCase humps end a word. So `natco` hits `natcoKey`,
  `myNatco` and `OMUS14722` hits `omus`, while `om` no longer hits `commit`.
  Plain `\b` matching was rejected: on the author's own hub it would have let
  `natcoKey` and `OMUS14722_` into the backup.
- `{"term": "x", "substring": true}` opts one term into substring matching
  (plurals, glued words).
- Skip reasons and the secret rescan name the term (or `content_patterns[N]`,
  never the pattern) and the line, never the matched text.
- `agents backup check PATH... [--json]` shows what a run would do with given
  files (`kept`, `blocks dropped`, `left out`, `blocked`, `unreadable`) and
  writes nothing. Exit 0 when every file is kept unchanged, else 3, so an agent
  can run it before adding a path to `backup init --include`.
- Checked on the author's hub before release: the export was byte-identical
  under the old and new rules (72 files).

### E4. Grounding check

- `agents verify-text FILE --sources FILE... [--json] [--out PATH]` extracts
  paths, dates, ticket keys, hex ids, versions and numbers of two or more
  digits, and flags each one that no source contains with the same edges
  (`12` is not found in `2012`; `~/x` and `$HOME/x` are the same path).
- Output: the text with `⚠` after each unverified token and a closing line
  that lists them; `--json` gives `{checked, unverified: [{kind, text, line}]}`.
  Exit 0 when everything is found, 4 when not.
- No model is involved (principle 12 holds). The handoff capsule (E1) and the
  brief (E3) will run it on what they write.

## Consequences

- Scripts and agents parse JSON instead of scraping text; text output is
  unchanged for people.
- A plural or glued form of a filter term is no longer caught unless the term
  opts into substring matching; the docs say so, and `backup check` shows the
  effect on any file before it is added.
- `verify-text` cannot tell a correct number derived from the sources (a sum)
  from an invented one; it marks it for a human to check.
