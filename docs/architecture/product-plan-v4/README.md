# Product plan, version 4: learned from daily work

- **Status:** Built (2026-11-18): every item is done; see the table below.
- **Date:** 2026-11-16
- **Audience:** workgraph maintainers and contributors.
- **Platform:** macOS only for now (unchanged).

## Why a version 4

Version 3 came from one long session that was read by hand. Version 4 is the first plan fed by `workgraph agents
learn` (E10). Every commit on a developer's own tooling branch lands in a ledger, gets a decision, and is checked
for completeness. Each finding below cites the ledger decisions behind it, which live in the user's hub, not in
this repo. Company names, hosts, ticket keys and repo names stay in the hub.

Version 3 items that are not built yet stay in [version 3](../product-plan-v3/README.md). This version only adds.

## How this plan is fed (the loop)

1. The developer keeps fixing daily problems wherever they work.
2. `workgraph agents learn scan` runs at every brief (ADR-0062). The session start block says how many commits are
   waiting.
3. An agent follows the skill `workgraph-learn`. It reads each waiting commit, generalises it, and then either
   points it at an existing feature (`adopted`), adds or extends an item here (`planned`), or records why it stays
   with the user (`site-specific`, `duplicate`, `skipped`).
4. `workgraph agents learn check` exits 0 only when every commit is decided and every item a decision names exists
   in `docs/architecture/`. That exit code is how "100% accounted for" is measured.

## Principles

Principles 1–15 from versions 1–3 still apply. New:

- **16. The product learns from use, and can prove it.** A fix made by hand for a daily problem is product input.
  workgraph keeps a complete, checkable record of each one and of what was decided.
- **17. Defer, don't degrade.** A background job whose precondition fails (network, VPN, a login, power) waits
  for the condition and runs then. It never runs with less evidence and reports success.

## Parts

| File | Topic |
| --- | --- |
| [findings.md](./findings.md) | What the ledger showed (F63–F76) |
| [items.md](./items.md) | Items D7 (extended), D10, E10–E18 |

## Status

| Item | Title | Closes | Status |
| --- | --- | --- | --- |
| E10 | Learn from daily tooling commits (`agents learn`) | F63 | Done (ADR-0063) |
| E11 | Jobs with preconditions and event triggers | F64, F70 | Done (ADR-0065) |
| E12 | Source preflight, blockers first | F65 | Done (ADR-0066) |
| E13 | Job self-repair: a remedies table as data | F66 | Done (ADR-0065) |
| E14 | Stage a model-proposed patch, tested in a sandbox | F67 | Done (ADR-0069) |
| E15 | Result shaping for oversized tool results | F72 | Done (ADR-0067) |
| D7 (ext.) | Deployed-ref drift: tag series, proof command, rollback | F68 | Done (ADR-0069) |
| D10 | Credential fallback and secrets already pushed | F69 | Done (ADR-0066) |
| E16 | Query-cost guard for production data servers | F73 | Planned |
| E17 | Plan status checked against evidence (`agents plan check`) | F74 | Planned |
| D10 (ext.) | Pre-commit secret and data-dump guard (`agents precommit install`) | F75 | Planned |
| E18 | Scored replay bench for prompts, skills and models | F76 | Planned |

Adopted with no new item: F71 (the script gate is ADR-0056, C3), build outputs in a commit (ADR-0053), grounding
policy for agent text (ADR-0058), local semantic recall (v3 E7).

When an item ships, set its status here to `Done (ADR-NNNN)` and record it in [BUILT.md](../../BUILT.md).
