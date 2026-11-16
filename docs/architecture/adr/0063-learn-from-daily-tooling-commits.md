# ADR-0063: Learn from the developer's daily tooling commits

- **Status:** Accepted
- **Date:** 2026-11-16
- **Related:** [product plan v4](../product-plan-v4/README.md) E10; ADR-0062 (brief),
  ADR-0058 (machine interface), plan v3 E9 (workgraph owns the personal setup)

## Context

Developers fix their daily problems where they work. The fix is often a script, a LaunchAgent, a hook or a skill,
committed to a side branch of a team repo. The product (workgraph) only learns about these fixes when someone
remembers to write a plan entry. Plans v1 to v3 were each built from one long, hand-read session. Nothing proved
that every fix had been looked at. Fixes made between plans were lost, and a fix that was rewritten in a rebase
could be counted twice or not at all.

## Decision

1. **`workgraph agents learn`** watches one or more *sources*. A source is a repo, a branch and an optional
   *base* ref (`learn source add PATH --branch B --base origin/main`). Commits that are also on the base belong to
   the team and are left out. Merges are left out too.
2. **A ledger** (`~/.agents/learn/ledger.json`, private to the hub) holds one row per (source, commit). Each row
   records the subject, date, files (globs from `exclude` are dropped), file *kinds* (skill, rule, schedule,
   hook, mcp-config, test, script, doc, config, data) and *themes*. It also stores the `git patch-id --stable`,
   so a rebased or cherry-picked copy is linked (`same_patch_as`).
3. **Themes are data** (Principle 14). There is a built-in catalog in `learn/themes.json`, plus the user's
   `themes` in `~/.agents/learn.json`. Each theme names the workgraph feature that owns it and the plan item that
   tracks it, so the suggestion reads "compare with `agents gate` [C3]", not prose.
4. **Every commit gets a decision**: `adopted` (workgraph already does it; names the feature or ADR), `planned`
   (names a plan item), `site-specific` (needs a note), `duplicate` (needs `--of`) or `skipped` (needs a note).
   Each decision records who made it and when.
5. **`learn check` proves completeness.** It exits 1 for any of these: a commit in range that was never scanned,
   a row with no decision, a row whose commit left the branch (rebase or force-push; `learn forget` drops it only
   after that), or a decision that names an item missing from the plan folder (`plan_dir`, matched as a whole
   token, so `E1` does not match `E11`). The coverage line is `decided/total (pct)`.
6. **Automatic, local and cheap.** `learn scan` uses local refs only: no fetch, no network, no model. The session
   start block counts waiting commits without running `patch-id`. Each brief run (ADR-0062) scans and lists the
   waiting commits under "Tooling commits waiting for a product decision". The report is
   `~/.agents/pending/learn.md`.
7. **The judgement stays with a person or a cloud agent working with one.** The skill `workgraph-learn` walks an
   agent through reading each waiting commit, generalising it (no company names, hosts or secrets in the repo),
   writing the finding and item into the plan and recording the decision. workgraph never edits the plan by
   itself.

## Consequences

- Every tooling commit on a watched branch is accounted for, and `learn check` turns "did we miss anything?" into
  an exit code.
- The ledger and report contain commit subjects from the user's work, so they stay in the hub (private) and are
  never written to the workgraph repo. Only generalised findings reach the plan.
- Theme matching is lexical. It suggests and never decides. A commit with tooling files and no known theme is
  flagged as a candidate new feature.
- Linux and Windows: everything works except the brief schedule, which is macOS-only (ADR-0062).
