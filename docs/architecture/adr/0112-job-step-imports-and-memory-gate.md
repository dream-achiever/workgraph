# ADR-0112: Job steps are checked for missing Python modules; model jobs wait for memory

- **Status:** Accepted
- **Date:** 2026-12-24
- **Related:** ADR-0076 (schedule jobs), ADR-0087 (model hours), ADR-0096/0097 (daily
  health), ADR-0092 (local models only)

## Context

Two scheduled jobs failed on their surroundings, not their code:

- `resolution-learning` failed 17 runs (2026-12-21/22) on `ModuleNotFoundError: No
  module named 'jsonschema'`. Its step was `uv run --no-project --with pyyaml python
  learn.py`; `learn.py` loaded another script by path whose helper imported jsonschema.
  In a terminal it worked: `uv run --no-project` used the terminal's `VIRTUAL_ENV`. The
  job's report blamed an expired login (a 401 earlier in the same traceback).
- `evolve` lost its ideas twice (2026-12-21/22): with the writer `gpt-oss:20b`
  (13.8 GB) loaded, the reviewer `qwen3.5:9b` (7.6 GB) was asked for on a 24 GB Mac and
  Ollama's MLX runner panicked `Insufficient Memory`. The run caught the error, so it
  showed up only as a swallowed-error issue.

## Decision

1. **Step import check** (`schedule/stepcheck.py`). For each step, resolve the
   interpreter the scheduler would use (its PATH, `daemon.tool_path_dirs`, without the
   terminal's `VIRTUAL_ENV`/`PYTHONPATH`): `python*`, a shebang-python script, or
   `uv run [options] python|script.py` (a PEP 723 script with its own dependencies is
   skipped, and so is `workgraph`, whose install the self-install checks). Collect the
   script's imports statically: follow the repo's own modules and `*.py` files it loads
   by path. An import counts unless an `except ImportError` guards it or it sits inside
   a function of a module the script uses, which runs only when called. Then ask that
   interpreter `importlib.util.find_spec` for each name. This finds a module without
   running it, so no script code runs. A missing module is named with its package, the
   exact fixed step (`--with PKG` for `uv run`; a plain python step becomes `uv run
   --no-project --with ...` with every package it takes from site-packages) and the
   `workgraph agents schedule add` command that replaces the job.
   - `schedule add` warns and still adds the job (`--no-check` skips the check).
   - The health run snapshots the check once a day, and again when `schedule.json`
     changes (`~/.agents/health/step-imports.json`). `health status` only reads the
     snapshot. The issue (`missing-python-module`, type `decision`) carries the command.
     A `uv run --with` probe that cannot reach the package index (no DNS, no
     connection) is "not checked", not a broken step: the snapshot keeps the day
     open so the next health run checks again (2026-12-25: six false issues offline).
     workgraph never edits `schedule.json` itself: the developer runs the command.
2. **Memory requirement** (`requires: memory[:GB]`, `localmodels/memory.py`), opt-in per
   job:
   - before the job starts, at least the headroom must be free (models.json
     `memory.headroom_gb`, default 2 GB). Free memory = free + inactive + speculative
     pages (`vm_stat`). Otherwise the job is deferred with the reason `memory:...`.
   - its steps get `WORKGRAPH_MEMORY_GATE=1`, and `make_runtime` then puts
     `MemoryGate` in front of the runtime. Before a chat or embed it compares the
     model's size plus the headroom with free memory. A model already loaded, of unknown
     size, or with free memory unknown passes, as today. If the model does not fit, the
     gate walks models.json `memory.smaller` (`{"gpt-oss:20b": "qwen3.5:9b", ...}`) to
     the first model that fits. If none fits, it raises `NotEnoughMemory` (outcome
     `later`).
   - a step that exits 75 and prints `deferred: REASON` defers the job instead of
     failing it. A plain exit 75 still fails, as before. evolve does this on
     `NotEnoughMemory` and reports no swallowed error.
   - the model jobs workgraph writes (evolve, improve metrics, career collect, career
     leads prepare, career coding, study repair, office queue) ask for `memory`. A
     stored job gets it when its feature's `schedule add` is run again.

## Consequences

- A job that would fail on a missing package is reported with the command that fixes
  it, before it runs and once a day after, never only after its failures.
- Without `memory` in `requires`, nothing changes: the gate is off, and so is the
  pre-start check. Interactive model use never passes through the gate.
- The check is static: a module imported in an unusual way (a computed name) is not
  seen. It errs towards silence, because a check that cries wolf is ignored.
- Model sizes come from the runtime's model list (file size); KV-cache growth is covered
  by the headroom, which the developer can raise.
