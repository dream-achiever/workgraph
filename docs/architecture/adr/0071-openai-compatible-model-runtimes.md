# ADR-0071: LM Studio and llama.cpp as model runtimes

- **Status:** Accepted
- **Date:** 2026-11-18
- **Related:** ADR-0061 (local models and delegation), ADR-0070 (local-model clients),
  [product plan v3](../product-plan-v3/new-features.md) E6

## Context

ADR-0061 shipped one runtime adapter, Ollama, and named LM Studio and llama.cpp
as the next ones. Many Mac users run LM Studio (GUI) or `llama-server`
(llama.cpp) instead of Ollama. Both serve the OpenAI-compatible API (`/v1/models`,
`/v1/chat/completions`, `/v1/embeddings`) on a local port. Neither offers what
workgraph's install gate needs: a registry that states size and licence before
a download. Neither reports a licence for a loaded model.

## Decision

1. **One adapter for both** (`agents/localmodels/openai_compat.py`, class
   `OpenAICompat`, products `lmstudio` port 1234 and `llamacpp` port 8080). It
   implements the same `Runtime` protocol as `Ollama` (`runtime.py`) and goes
   through the same `loopback_url` check: any host other than 127.0.0.1,
   localhost or ::1 is refused before a request is made.
2. **Selection** (`backend.make_runtime`): `WORKGRAPH_MODELS_RUNTIME`, then
   `"runtime"` in `~/.agents/models.json`, then `ollama`. URL:
   `WORKGRAPH_MODELS_URL`, then `"url"`, then the product's default port. Every
   caller (CLI, `delegate`, brief summary, doctor, MCP `workgraph_local_models`
   and `workgraph_delegate`) builds its runtime through this one function.
3. **No installs through these runtimes.** `models install|update|uninstall`
   refuse with the fix ("manage it in LM Studio"). workgraph installs only
   where it can check the licence and size first (Ollama).
4. **Licence by declaration.** `"licences": {"model-id": "apache-2.0"}` in
   models.json states a licence the server cannot. An undeclared model stays
   `unknown` and the router never picks it unless `unknown` is in
   `accept_licences`. The route reason names the block and the fix.
5. **Capabilities**: LM Studio's `/api/v0/models` `type` (`llm`, `vlm`,
   `embeddings`) when it answers; otherwise `embed` in the id means an
   embedding model. Parameter count is read from metadata (`n_params`) or from
   the id (`4b`), so the small-model rule still works.
6. **Thinking off by default.** Hybrid models spend the whole token budget
   thinking over `/v1`. The adapter sends `reasoning_effort: "none"` (Ollama
   `/v1`, OpenAI-style servers; verified live) and
   `chat_template_kwargs.enable_thinking: false` (llama-server). A server that
   answers HTTP 400 gets one retry without them. An empty answer cut by the
   token limit is an error, not an empty draft. Leftover `<think>` blocks are
   removed.
7. **Front ends follow the runtime.** `models client-config continue` writes
   Continue's `lmstudio` or `llama.cpp` provider with the matching `apiBase`.
   The doctor's endpoint probe tries Ollama's API, then `/v1/models`.

## Consequences

- LM Studio and llama.cpp users get `models status|route`, `delegate`, the
  brief summary and Continue config without Ollama. Delegation keeps every
  ADR-0061 rule: loopback only, local-draft label, verify-text check.
- Those users must state licences once. That is the price of the free-licence
  rule when the runtime cannot tell.
- The adapter was verified live against Ollama's own `/v1` API (status, route,
  summarise, classify, embed). LM Studio's `/api/v0` and llama-server's
  `chat_template_kwargs` come from vendor docs and are covered by a loopback
  HTTP fake in `tests/test_agents_openai_compat.py`.
