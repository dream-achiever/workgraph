# ADR-0059: Agent-file lint and doc splitter (plan v3, wave 2)

- **Status:** Accepted
- **Date:** 2026-11-14
- **Related:** [product plan v3](../product-plan-v3/README.md) items D3, E8;
  findings F45–F48, F62; ADR-0056 (doctor skill checks, B6.1/B6.2)

## Context

Skills, rules and hub docs are loaded by agents on every turn, so their size is
paid again and again. The budgets lived in a skill's table and a hub script
(`~/.agents/bin/agent-files-lint`), while the doctor used its own 500-line limit
for skills. Installer-owned skills were recognised by one name suffix. A skill
description with an unquoted `: ` broke strict YAML parsers, and some clients
then dropped the skill without a word. Splitting a long doc by hand took many
edits and broke relative links.

## Decision

### D3. `agents lint`

- `workgraph agents lint [PATH...] [--all] [--json] [--fix]`. With no path it
  lints the hub (own skills, `AGENTS.md`, hub markdown, hooks); with paths it
  lints a repo (folders with `SKILL.md` as skills, other markdown as docs).
- One budget file, `~/.agents/budgets.json` (`{"skill": [target, hard]}`);
  missing keys use defaults from field use (skill 100/150, e2e skill 120/150,
  reference 120/150, description 250/300 characters, rule section 4/6,
  hand-written `AGENTS.md` 150/200, doc 120/150, hook 60/100). Unknown keys are
  errors, so a typo is not silently ignored.
- The doctor's `agent-files` section runs the same lint, and the old 500-line
  skill limit is removed: one source of budgets.
- **Owners by content:** a skill is not the user's when it is a symlink, in
  `.skill-lock.json`, an installer name, or its `SKILL.md` holds an installer
  marker. Markers are data (`owner_markers` in the budget file adds more).
  Such skills are counted as "not yours", never reported as over budget.
- **Strict front matter without a YAML dependency:** a plain value that starts
  with a YAML indicator, or holds `": "` or `" #"`, is reported as invalid.
  `--fix` wraps it in double quotes, only after checking that unquoting gives
  back the same value. Nothing else is edited.
- **Always-loaded total:** `AGENTS.md` is reported as hand-written lines plus
  generated lines (from the first `<!-- NAME:START` marker).
- **Opt-in pre-commit:** `--install-hook REPO` writes `.git/hooks/pre-commit`
  only when there is no hook and no hook manager (`.husky`, pre-commit,
  lefthook, overcommit, `core.hooksPath`); otherwise it prints the line to add.
  The hook runs `lint --staged`, which blocks only markdown that crosses a hard
  limit in this commit; a file already over the limit is reported, not
  blocked. workgraph still does not use git hooks for its own syncing.

### E8. `agents split-doc`

- `workgraph agents split-doc FILE [--level 2|3] [--apply] [--json]`; a dry run
  by default.
- The file keeps its path and becomes the index (front matter, the text before
  the first split heading, a list of parts with their first sentence), so
  links to it keep working. Parts go to `references/` for a `SKILL.md`, else to
  a folder named after the file. Each part links back to the index.
- Relative links in moved sections are rewritten for the deeper folder;
  headings inside fenced code are not split points; existing part files are
  never overwritten. The original is copied to `~/.mcp/backups/` first.

## Consequences

- `~/.agents/bin/agent-files-lint` can become a thin alias of `agents lint`
  (plan v3 E9). Checked before release: on the author's hub both report the
  same files (0 over the hard limit, the same files over target; `agents lint`
  also counts hub memory files as docs).
- The strict front-matter check covers the failures seen in the field, not the
  full YAML grammar; a value it passes could still be rejected by a parser for
  a rarer reason.
- Shortening the always-loaded generated text is a wording decision left to
  the user; the lint makes the cost visible.
