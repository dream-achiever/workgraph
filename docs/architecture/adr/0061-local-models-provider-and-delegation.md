# ADR-0061: Free local models as a managed provider, and delegation of simple work

- **Status:** Accepted
- **Date:** 2026-11-14
- **Amends:** [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md)
  principle 4 ("No LLM dependency"), for the agent hub only
- **Related:** [product plan v3](../product-plan-v3/README.md) E3, E6 and the
  Vision note; finding F58; ADR-0058 (`verify-text`)

## Context

Developers already run free local models (Ollama) next to Claude, Cursor and
Codex. Frontier agents spend paid tokens and attention on work a 4B model does
well: summaries, labels, commit messages, field extraction, plain rewrites. In
the field, the setup lived in a personal script that pulled models, kept a
size cap, skipped heavy work on battery, and checked the model's ids and
numbers against the sources (F58). Every developer rebuilt that alone.

Principle 4 forbids local LLMs "anywhere in workgraph's own code". It protects
the engine: indexes, graphs, ranking and every result must stay deterministic
and explainable. It did not foresee the hub (ADR-0042), which already manages
other tools on the developer's behalf.

## Decision

1. **The runtime is a provider; the engine stays model-free.** workgraph may
   install, update, remove, inspect and call a local model runtime (Ollama
   first) from the agent hub (`workgraph agents models`, `agents delegate`,
   MCP `workgraph_delegate` and `workgraph_local_models`). No index, graph,
   ranking, search, blast-radius or other engine result ever uses model
   output, and no model output is stored as metadata. Principle 4 holds
   unchanged for the engine.
2. **Loopback only, never a paid or cloud API.** The runtime URL must resolve
   to 127.0.0.1, `localhost` or `::1`; anything else is refused. Cloud tags
   (`*-cloud`) and manifests without weights are refused. Delegated text never
   leaves the machine.
3. **Free means a free licence.** Before a pull, the licence is read from the
   public registry manifest: Apache-2.0, MIT and BSD pass. Others (Llama
   community, Gemma terms, unknown) are refused unless the developer lists them
   in `accept_licences` in `~/.agents/models.json`. After the pull, the
   runtime's own licence field is checked again; a mismatch removes the model.
   Reading the manifest is the only network call, and it happens only for an
   install or update the developer or an agent asked for.
4. **Resources first.** The default size budget is a third of RAM
   (`max_model_gb` overrides it), and a pull must leave 2 GB of disk free.
   Large task kinds use the smallest fitting model on battery or in Low Power
   Mode (`battery: small`, default), or are not delegated at all
   (`battery: off`).
5. **Route by what the runtime says a model can do.** Capabilities come from
   `/api/show` (`completion`, `tools`, `thinking`, `vision`, `insert`,
   `embedding`). Base and fill-in-the-middle-only models are not chat models.
   Task kinds are data: `summarise`, `classify`, `commit-msg`, `extract`,
   `rewrite` (small); `explain`, `draft` (large); `embed`, `autocomplete`,
   `vision` (routed for editors and agents, not delegated). A pin in
   `routes` wins when the pinned model is installed and allowed.
6. **Every answer is a labelled draft.** Delegation output carries
   `local-draft` and the model name, and goes through `verify-text` against the
   input and `--sources`: invented ids, paths, versions and numbers are marked.
   `classify` returns one of the given labels or `unknown`; `extract` returns
   parsed JSON. When no model fits, the caller is told to do the task itself
   (exit 3). The delegating agent stays responsible for the result.
7. **Measured.** `~/.agents/models/usage.jsonl` records kind, model, seconds,
   tokens and the unverified count (never text); `history.jsonl` records
   installs, updates and removals.
8. **Guard:** `models uninstall` is human-only (it deletes what the developer
   chose). `models install|update` stay open to agents because the gate above
   enforces licence, size and disk. `delegate` is open.

## Consequences

- VISION.md gets an amendment note under principle 4 pointing here. The
  feature litmus test's "works completely offline" holds for delegation;
  installs need the network, as installing workgraph itself does.
- One adapter at first (Ollama). LM Studio and llama.cpp were added behind
  the same loopback rule in [ADR-0071](0071-openai-compatible-model-runtimes.md).
- Output quality depends on the model; the label, the grounding check and the
  "do it yourself" fallback keep a weak answer from passing as checked work.
- The personal `localai` script can become a thin alias of these commands
  (plan v3 E9).
