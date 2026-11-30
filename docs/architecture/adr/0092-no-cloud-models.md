# ADR-0092: workgraph never uses a cloud model

- **Status:** Accepted
- **Date:** 2026-11-30
- **Related:** ADR-0061 (local models policy, loopback rule), ADR-0071 (runtime adapters), ADR-0090 (no paid services)

## Context

Every model call in workgraph goes through a runtime adapter (`localmodels/runtime.py` for Ollama,
`localmodels/openai_compat.py` for LM Studio and llama.cpp), and since ADR-0061 each adapter refuses a
runtime that is not on 127.0.0.1. That alone does not keep prompts on the Mac: Ollama serves `*-cloud`
models (for example `gpt-oss:120b-cloud`) that look local but forward the prompt to a remote service.
Some callers (bench, study model picking, router, model install) skipped cloud tags, but each feature
had to remember to, and a new feature could forget.

## Decision

- workgraph never sends work to a cloud model, in any existing or future feature. Model work runs only
  on a model whose weights are on this Mac, through a runtime on loopback.
- `runtime.require_local_model(name)` raises `CloudModelRefused` (a `ModelRuntimeError`, so callers
  already treat it as "runtime unavailable") for any cloud tag. Every adapter calls it first in `chat`,
  `embed` and `pull`, so the rule holds for every caller, background or not, before any network call.
- `src/` contains no cloud model SDK (`anthropic`, `openai`, `google.genai`, `litellm`, `langchain`, …),
  no cloud model API host, and never runs an agent CLI headless (`claude -p`, `codex exec`, …).
  Registering MCP servers with `claude mcp add` stays allowed: it calls no model.
- Enforced by `tests/test_no_cloud_models.py`: the adapter refusal, plus a source scan that fails on any
  of the above.

## Consequences

- A feature that would be better with a stronger model uses the best local model, or degrades clearly;
  it does not fall back to a cloud one.
- Reading the public Ollama registry for size and licence before a pull (ADR-0061) is still allowed: it
  sends only a model name, never a prompt.
- Lifting this rule needs a new ADR.
