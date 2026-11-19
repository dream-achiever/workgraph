# ADR-0074: Pre-commit secret and data-dump guard (`agents precommit`)

- **Status:** Accepted
- **Date:** 2026-11-19
- **Related:** [product plan v4](../product-plan-v4/README.md) D10 extension (F75); ADR-0066 (`preflight --history`
  finds secrets already pushed), ADR-0053 (`workgraph preflight` secret rules), ADR-0059 (opt-in lint hook),
  ADR-0045 (guard)

## Context

`preflight --history` (ADR-0066) finds a secret after it was pushed, when the only fix is rotation. A developer
added a git pre-commit hook that stops secrets and production data before the commit: a secret scanner on the
staged changes with a reviewed baseline, so only new findings fail; env files and data dumps refused by name;
and a block when the scanner is missing (F75). Every repository an agent commits to needs this, and an agent
must not be able to switch it off.

## Decision

1. **`workgraph agents precommit install [REPO]`** writes `.git/hooks/pre-commit`. It never overwrites an
   existing hook. With a hook manager (`.pre-commit-config.yaml`, husky, lefthook, overcommit) or
   `core.hooksPath`, it prints the one line to add instead. The hook runs `workgraph agents precommit run`. When
   `workgraph` cannot be found, the hook blocks the commit and says why.
2. **`workgraph agents precommit run`** (what the hook runs) checks only what the commit adds, copies, modifies
   or renames:
   - **Names:** staged paths that match `refuse_names` (env files, private keys and keystores, raw browser
     captures, database and cache dumps) are refused, unless they match `allow_names` (`.env.example`,
     `*.redacted.har`, ...). A deletion is always allowed. Patterns are data: shipped defaults
     (`precommit/defaults.json`) plus the repo's `.workgraph/precommit.json`.
   - **Secrets:** with `scanner: builtin` (the default) the staged diff is scanned with workgraph's own rules
     (known token prefixes, private keys, credentials in URLs, literal password assignments; the same rules
     as `workgraph preflight`). With `scanner: gitleaks`, `gitleaks git --pre-commit --staged --redact` runs
     with the repo's config and baseline. A configured scanner that is missing blocks the commit.
   - Findings name file, line and rule, never the value. Exit 1 blocks the commit.
3. **Reviewed baseline, only new findings fail.** `.workgraph/secrets-baseline.json` holds one entry per
   reviewed finding: path, rule, line (for reading) and a fingerprint. The fingerprint is a SHA-256 of path,
   rule and the line's text, so moving a line keeps it matched, and the file never holds a value.
   `workgraph agents precommit baseline [REPO]` scans the tracked tree and writes the file for a person to review
   and commit.
4. **Never bypassed by the agent.** The guard (ADR-0045) treats `agents precommit baseline` as human-only and
   asks before `git commit --no-verify` (or `-n`). An agent that hits the hook removes the secret or the file.
   Accepting a finding is a person's decision.
5. **`workgraph agents precommit status [REPO]`** shows whether the hook is installed, the scanner, the
   effective name rules and the number of baseline entries.

## Consequences

- Secrets and dumps are stopped before the commit, which is the only point where no rotation is needed.
- The built-in scanner needs no extra install. Teams that already use gitleaks keep their config and baseline.
- The baseline is a list of accepted findings. It is reviewed like code, and a real secret in it still needs rotation.
