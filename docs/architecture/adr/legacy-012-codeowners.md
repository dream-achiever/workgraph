# Decision 012 — CODEOWNERS

## Status

Accepted (placeholder owners)

## Context

CODEOWNERS routes review responsibility on GitHub.

## Decision

Ship `.github/CODEOWNERS` with a **placeholder** GitHub handle (`@rishabh-sethia`)
covering the whole tree, with tighter ownership on `.github/` and architecture docs.

## Challenge / action required

Confirm the real GitHub org and usernames before the first public push. Wrong
CODEOWNERS silently fails to request reviewers.

## Consequences

- Protected paths can later require owner review via branch protection rules.
