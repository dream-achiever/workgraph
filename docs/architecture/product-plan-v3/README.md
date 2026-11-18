# Product plan, version 3

- **Status:** Built (2026-11-18): every item is done; see the table below. Versions 1 and 2 are built: see
  [PRODUCT_PLAN.md](../PRODUCT_PLAN.md).
- **Date:** 2026-11-14
- **Audience:** workgraph maintainers and contributors.
- **Platform:** macOS only for now (unchanged; see [Deferred](./order-and-measures.md#deferred)).
- **Next:** [version 4](../product-plan-v4/README.md) adds items learned from daily work by `agents learn`.

## Why a version 3

Version 2 gave every AI client one hub: a registry, a work log, a backup, a gate, a read-only proxy and a review.
Two more days of field sessions show what developers do next with that hub. They:

1. **Run more work in the background:** scheduled briefs, lesson grouping, tag drift checks and index rebuilds.
   They also wire free local models into their editors and agents.
2. **Keep their agent files healthy:** they hold skills, rules, hooks and docs to a size budget and a single
   responsibility, so every client loads less and finds the right thing.
3. **Survive long chats:** they notice when a chat degrades, carry a fact-based capsule into a new chat, and let
   the next agent continue.

Each of these was built by hand as a personal script, with hand-written LaunchAgents, hand-written apply scripts
and hand-checked results. Version 3 turns the general parts into workgraph features. The site-specific parts stay
with the user.

## Inputs

- A logged session of about 5,800 lines. In it, one developer and their agents built a local-model job runner,
  an agent-file size linter, a chat-handoff tool, and refactored a hub of about 60 owned skills.
- The hub state those sessions left: 20 human steps, 41 lessons and 80 review items waiting at session start.
- Versions 1 and 2 of this plan and their ADRs (0046–0057).

A finding goes into this plan only when it generalises to any developer at any company. Company hosts, ticket
keys, repo names and scripts stay with the user.

## Principles

Principles 1–11 from versions 1 and 2 still apply ([PRODUCT_PLAN.md](../PRODUCT_PLAN.md#principles)). New:

- **12. Engines stay external, including models.** workgraph never embeds, ranks or generates text with a model
  (VISION Principle 4). It schedules, gates, wires and checks the user's own model commands. It treats a local
  model runtime as one more client.
- **13. Every command an agent scripts has a machine interface.** `--json` output, a stable id on stdout,
  a non-zero exit with a reason on failure. Scripts must never parse prose or guess from the last line.
- **14. Budgets and thresholds are data.** Size budgets, handoff thresholds, schedules and power rules each
  live in one owned config file. Docs, lints and hooks read that file and never copy the numbers.
- **15. The laptop comes first.** Background work waits for AC power, skips in Low Power Mode, runs one job at
  a time and stays out of the developer's way. "No slowness, no battery drain" is a requirement, not advice.

## Parts (one topic per file)

| File | Topic |
| --- | --- |
| [findings.md](./findings.md) | What the field showed (F41–F62): what was done by hand and the general problem behind it |
| [improve.md](./improve.md) | Track D: improve features that exist (D1–D8) |
| [new-features.md](./new-features.md) | Track E: new features (E1–E8) |
| [order-and-measures.md](./order-and-measures.md) | Build order, success measures, open questions, deferred and out of scope |

## Status

| Item | Title | Closes | Status |
| --- | --- | --- | --- |
| D1 | Work log as a machine interface | F41, F42 | Done (ADR-0058) |
| D2 | Stage and apply for every human-only file | F43, F44 | Done (ADR-0060) |
| D3 | Agent-file lint (sizes, strict front matter, owners) | F45–F48 | Done (ADR-0059) |
| D4 | Backup scanner precision | F49 | Done (ADR-0058) |
| D5 | Secret-file permission watch | F50 | Done (ADR-0068) |
| D6 | A review that shrinks the queues | F51, F52 | Done (ADR-0068) |
| D7 | Pinned-ref drift | F53 | Done (ADR-0069) |
| D8 | Hook health and the remaining client hook formats | F54 | Done (ADR-0068) |
| E1 | Chat handoff | F55 | Done (ADR-0064) |
| E2 | Scheduled user commands with power rules | F56 | Done (ADR-0065, as v4 E11) |
| E3 | Morning brief | F57 | Done (ADR-0062) |
| E4 | Grounding check for agent-written text | F58 | Done (ADR-0058) |
| E5 | MCP profiles | F59 | Done (ADR-0067) |
| E6 | Local model runtimes as clients | F60 | Done (ADR-0061, ADR-0070) |
| E7 | Search over the hub's own knowledge | F61 | Done (ADR-0067) |
| E8 | Doc splitter | F62 | Done (ADR-0059) |
| E9 | workgraph owns the personal setup (`agents adopt`, setup plan) | F55–F62 | Done (ADR-0070) |
| V2-1..4 | Version 2 leftovers | v2 | Done (V2-1..3 shipped in v0.13.0 without their own ADR, see BUILT.md; V2-4 in ADR-0068 and ADR-0059) |

When an item ships, change its status here to `Done (ADR-NNNN)`, and record it in [BUILT.md](../../BUILT.md)
and the [CHANGELOG](https://github.com/dream-achiever/workgraph/blob/main/CHANGELOG.md).

## Vision note

**Decided in [ADR-0061](../adr/0061-local-models-provider-and-delegation.md):** the hub may install,
update and call free local models on loopback (`agents models`, `agents delegate`); the engine stays
model-free. The original note follows.

Two items sit close to the frozen non-goal "no embeddings or LLM inference in workgraph". E6 (local model
runtimes) and E3's `--summarise-with` stay within it, because workgraph only writes client configuration and
runs a command the user names. E7 is lexical search. Before E3, E6 or E7 starts, write one ADR that states this
boundary. Semantic search and model calls belong in user commands or external plugins, never in workgraph's
own code.
