# ADR-0101: Ollama vs llama.cpp runtime bench, with a daily report

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related:** ADR-0071 (OpenAI-compatible runtimes), ADR-0087/0089 (model hours, WFH days),
  ADR-0092 (no cloud models), ADR-0090 (no paid services)

## Context

A Mac developer who runs Ollama keeps hearing that llama.cpp (the engine under Ollama) is faster
and leaner. Switching is expensive: models Ollama stores in its own format (for example `nvfp4`)
have no GGUF file, so llama.cpp cannot load them, and tools built on Ollama's `/api/*` stop working.
The decision needs numbers from the developer's own Mac and models, collected over several days
(one run is noisy: other jobs, heat, power).

## Decision

1. `workgraph agents models runtime-bench` (`agents/localmodels/runtime_bench.py`) benches every
   installed Ollama chat model stored as a plain GGUF file through **both runtimes on the same
   file**: Ollama's `/api/chat`, and a private `llama-server` started on a free loopback port for
   that model and stopped after it. Same prompt, context, token limit, temperature 0. Each run starts
   with a new nonce and llama.cpp's prompt cache is off, so no cache answers. Ollama's copy of the
   model is unloaded before and after, so both runtimes never hold it at once.
2. Measured per run: generation and prompt tokens/s (from each runtime's own timings), cold load
   seconds, wall seconds, and peak resident memory of the runtime's process (Ollama's runner
   processes, or `llama-server`), sampled every 0.5 s.
3. Models it cannot compare are listed with the reason: Ollama's own format (llama.cpp cannot load
   it), not a chat model, cloud tag, larger than 60% of RAM.
4. Output: one line per day in `~/.agents/models/runtime-bench/runs.jsonl`; report `YYYY-MM-DD.md`
   and `latest.md` (`runtime-bench --report` prints it). The verdict uses the medians of the last
   10 days with results: "not enough data" under 5 days; llama.cpp "clearly wins" a model at
   >= 1.2x generation speed or >= 1.2x less peak memory; switching is "worth considering" only when
   it wins every benched model.
5. Model hours: the bench refuses to start outside them (exit 75, "run again later") and checks
   again before every model, writing a partial report when they close. The scheduled job uses
   `--models` (office days only, never on a WFH day or holiday) and `--requires ac-power`.
6. Settings, all optional, in `"runtime_bench"` of `~/.agents/models.json`: `models`, `runs`,
   `max_tokens`, `ctx`, `llamacpp_args` (to match Ollama's own server settings, for example
   `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0` -> `["-fa", "on", "-ctk", "q8_0",
   "-ctv", "q8_0"]`).

## Consequences

- Additive: no runtime, adapter or default changes; Ollama stays the default runtime.
- A bench day costs a few minutes of model time per model inside the model hours; it uses only
  local models and software already installed (Ollama, Homebrew `llama.cpp`).
- Peak memory is resident size, which on Apple silicon counts the mapped weights a runtime touched;
  it compares the two runtimes fairly but is not the whole-system memory pressure.
- Speed alone is not the decision: the report lists the models that would need a fresh GGUF
  download, and the switch still needs every Ollama-only caller moved (ADR-0071 lists them).
