# ADR-0064: Chat handoff (`agents handoff`)

- **Status:** Accepted
- **Date:** 2026-11-17
- **Related:** [product plan v3](../product-plan-v3/README.md) E1 (closes F55); ADR-0058 (machine interface,
  grounding check), ADR-0043 (one hook registry), ADR-0048 (clients as data), plan v3 E9 (workgraph owns the
  personal setup)

## Context

Long chats are the most frequent quality problem in the field. Past a few hundred thousand tokens, after a
compaction, or after the developer has corrected the agent twice, answers get worse, yet the agent keeps going.
Developers worked around it with a personal script that read the client's transcript, warned in a prompt hook,
wrote a "capsule" before compaction and injected it into the next chat. The script lived outside the product: its
thresholds were hard-coded, its capsules sat next to the hub, and only one client got it.

## Decision

1. **`workgraph agents handoff check|capsule|resume|hook|status`**, every subcommand with `--json`. `check` exits
   0 for `ok` or `warn`, 3 for `handoff`, and 2 when no transcript can be read. `resume` exits 1 when there is no
   recent capsule. `hook` always exits 0.
2. **Signals** come from the client's transcript: context tokens and their share of the model's window,
   compactions, number of developer prompts, chat age, a streak of failed tool calls, and corrections in the last
   three prompts. Talking *about* hallucination is not a correction. Defaults: warn at 150k tokens or 50%, hand
   off at 250k tokens, 70%, any compaction, 70 prompts or two corrections. Thresholds and window sizes per model
   prefix live in one file, `~/.agents/handoff.json` (Principle 14). A legacy `context-handoff.json` is read when
   the new file is missing.
3. **Transcript readers are data** (`handoff/readers.json`): for each client, the parser, the client versions it
   was checked against, and where the client keeps transcripts. Claude Code (JSON lines) is the first reader. A
   transcript from an unknown version is not guessed at: the hook stays silent and `check` exits 2, so the
   managed rule takes over.
4. **Capsule.** The agent's 10–15 line summary plus facts workgraph collects itself: the first and latest
   requests, files edited, `git status` and diff stat, and the project's open work items (from the work log). It
   is marked "a lead, not evidence". The summary runs through the grounding check (`verify-text`) against the
   facts and the transcript, and every id, path, version or number no source contains is marked. Capsules are
   written with mode 600 in `~/.local/state/workgraph/handoff/<project>/` (folder mode 700), outside the hub and
   its backup, because they quote the developer's prompts. `latest.md` points at the newest; it is offered for 48
   hours.
5. **Hooks**, registered by `agents sync` for clients that have both a transcript reader and the event:
   - on each prompt, a warning once per 10% band, then handoff steps on every prompt until a capsule exists;
   - before compaction (new hub event `pre_compact`, Claude Code `PreCompact`), an automatic capsule;
   - at session start (new, cleared or compacted chat), the newest unused capsule, injected once.
   Hooks run `python -m workgraph.agents.handoff.hook`, read stdin and fail open. To keep them fast, the
   `workgraph.agents` package now loads its exported names lazily, so a hook no longer imports the sync
   machinery (about 150 ms saved for the guard and trigger hooks too). `"hooks": false` in `handoff.json` turns
   the hooks off.
6. **Hand-rolled hooks are kept.** When a client's settings already run a personal `context-handoff hook EVENT`,
   sync adds no second hook for that event (`skip_if`). The personal script can become a three-line alias of
   `workgraph agents handoff` (E9) at the developer's pace.
7. **Other clients** get a managed rule in the capability block every client loads: run `handoff check`, then
   `handoff capsule --summary-file`, and `handoff resume` in the new chat. `handoff status` shows which clients
   get hooks and which get only the rule, and why.
8. **Limit:** no client lets a hook open a new chat. The developer's one step is the client's own "new chat" or
   `/clear`.

## Consequences

- In Claude Code, a chat that crosses the threshold gets a capsule and the next chat starts with it, with no
  step from the developer except "new chat".
- Capsules never reach the hub backup, and a fabricated id in the summary is visibly marked.
- A new client is supported by adding a reader row and a parser, not by changing the hook logic.
- Hub and client hook settings change only through `agents sync`. Developers with a hand-rolled handoff hook keep
  it until they remove it.
