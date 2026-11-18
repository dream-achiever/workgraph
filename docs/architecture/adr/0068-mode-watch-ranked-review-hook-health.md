# ADR-0068: Secret-file mode watch, a ranked review, and hook health per client

- **Status:** Accepted
- **Date:** 2026-11-17
- **Related:** [product plan v3](../product-plan-v3/improve.md) D5, D6, D8 (and V2-4);
  ADR-0043 (hook registry), ADR-0045 (guard, doctor), ADR-0048 (clients as data),
  ADR-0044 (lessons), ADR-0049 (human steps)

## Context

Three hygiene problems kept coming back in the field:

- **Secret files loosen.** Editor settings with database connections, generated MCP profiles and handoff
  capsules hold secrets by design. Editors and extensions rewrite them and leave them `644`. Doctor reported it,
  but nothing fixed it, and nobody read doctor in time.
- **Queues only grow.** The hub review listed 114 items, the lessons queue 60, the human-step queue 27, and e2e
  skills for long-merged work stayed in every agent's skill list. A flat list gives no order, so nothing moved.
- **Hooks are invisible.** Each prompt runs hooks from several tools. Nobody knew how many, or how long they
  took. Five installed clients (Codex, VS Code, Junie, Kiro, Copilot CLI) had no guard because their hook format
  was never verified.

## Decision

### D5: secret-file mode watch (`agents/mode_watch.py`)

1. Secret-holding files are registered with an expected mode: every file under
   `~/.local/share/workgraph/mcp-profiles/` and `~/.local/state/workgraph/handoff/`, the human-step queue, editor
   settings files that hold a connection secret right now, and user rows in `~/.agents/mode-watch.json`
   (`{"files": [{"path", "mode", "why"}]}`).
2. `agents doctor --watch-modes on|off|status` sets the choice. **On**: the watch daemon restores the mode within
   one tick (throttled to 30 s) and logs each restore to `~/.agents/mode-watch/log.jsonl`. **Off**: one
   notification per file and mode, and the hub review lists the file. **Not chosen yet**: the daemon does nothing;
   doctor and the review still report the files.
3. The daemon calls it as a *side tick* of the watch loop. A side tick throttles itself and never raises.
4. Doctor reports each too-open file once (the old editor "(file mode)" row is folded into this check).
5. Installing or updating an editor extension may rewrite that editor's settings file and reset its mode. The
   watch exists for that case.

### D6: a review that shrinks the queues

1. **Ranked top 5** (`agents/review_rank.py`): score = impact × (1 + min(age days, 90) / 30), with impacts as
   data (doctor error 100, secret file 90, blocked work 60, stale work 45, human step 40, doctor warning 25,
   lesson 15 + 5 per repeat, finished e2e skill 10). `agents review` prints the top 5, each with its command; the
   full list stays in `hub-review.md`, now under a "Top 5" section. Doctor runs once per review.
2. **Lesson groups** (`agents/lesson_groups.py`): by component, then single-link on distinctive-word overlap
   (Jaccard ≥ 0.25, stop words removed). No model. Group ids hash their member ids. `agents lessons groups`,
   `agents lessons review --group` (promote all, reject all, split one by one, skip) and
   `agents lessons promote|reject --group GID`.
3. **Finished e2e skills** (`agents/skill_archive.py`): `agents skills archive --merged` lists e2e skills whose
   named branch is merged into the repo's default branch (local refs, no fetch) or whose work item is `done`;
   `--yes` moves them to `~/.agents/skills-archive/`. A skill names its branch in front matter (`repo:`,
   `branch:`) or in a body line like `` `repo` branch `name` ``.
4. **Old human steps**: `agents todo age` asks once about steps older than 30 days: keep (never asked again),
   drop, or snooze N days (the step leaves the ranking until then). `--answer ID keep|drop|snooze` answers
   without a prompt. The command lives under `todo` because it changes the queue's items.
5. The guard treats `todo age --answer`, `skills archive --yes` and group promote/reject as human-only.

### D8: hook health and client hook formats

1. `agents/hook_health.py` lists hooks per client and hub event. `agents doctor --measure-hooks` times each
   command (3 runs, median) with a sample payload, a throw-away `HOME` and working folder, a 3 s timeout and
   `WORKGRAPH_HOOK_PROBE=1`, and caches the result in `~/.agents/hook-health.json`. Doctor shows one line per
   client and warns when an event's total is over budget (`hook_ms` in `~/.agents/budgets.json`; default 1000 ms
   for `prompt_submit` and `pre_tool`). Plain doctor never runs a hook.
2. **Verified hook formats**, recorded in `clients.toml`:
   - **VS Code** (Copilot agent hooks, a preview behind `chat.useHooks`): user hook files in
     `~/.copilot/hooks/*.json`, Claude-compatible event names and payload (`tool_name`, `tool_input`), and
     Claude's `hookSpecificOutput` with allow/ask/deny. workgraph writes `~/.copilot/hooks/workgraph.json` for
     `PreToolUse` and `PostToolUse` only; the plain-text output contract of prompt and session events is not
     verified, so those stay rules. Source: the installed VS Code bundle and its Copilot extension.
   - **Junie CLI**: `~/.junie/config.json` (project hook files are ignored by Junie), nested
     `matcher`/`hooks` like Claude, events `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `Stop` (no
     `PostToolUse`), output `{"decision": allow|ask|deny, "reason"}`, exit 2 blocks. Source: Junie's own CLI docs
     shipped with the install.
   - **Not verified** on this platform (no local install or docs): Codex, Kiro, Copilot CLI. They keep no guard
     and say so in doctor.
3. The guard answers each client in its own contract: Claude JSON for `claude` and `vscode`, Junie JSON for
   `junie`, exit 2 for the rest. `vscode` and `junie` can ask. VS Code tool names (`run_in_terminal`,
   `replace_string_in_file`, ...) are classified like their Claude equivalents.
4. `agents status` prints, per installed client, the hub behaviours it gets only as AGENTS.md rules (for
   example: production guard, prompt triggers, session block).

## Consequences

- A loosened secret file is fixed within a tick when the developer opts in, and is visible either way.
- The review leads with five actions instead of 114 lines; lessons are decided a group at a time.
- Two more clients get the production guard. Hook cost becomes a number the developer can act on.
- Measuring hooks runs other tools' code. It is explicit, sandboxed by `HOME` and working folder, and time-boxed,
  but a hook that writes to absolute paths can still write there. That is why plain doctor never runs it.
- Ranking weights are a judgement; they are data in one place and easy to change.
