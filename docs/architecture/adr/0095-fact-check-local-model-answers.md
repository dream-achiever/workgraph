# ADR-0095: Fact-check every local model answer with a proxy in front of Ollama

- **Status:** Accepted
- **Date:** 2026-12-04
- **Related:** ADR-0077 §19 (claim-by-claim check), ADR-0087/0089 (model hours, WFH), ADR-0090 (no paid
  services), ADR-0092 (no cloud models)

## Context

A developer uses the same local models three ways: typing `ollama run`, through workgraph, and through other
tools (campaign scripts, editor plug-ins). Small local models (4B–20B parameters) state wrong facts with
confidence: an invented flag, a wrong number, an API that does not exist. The developer asked that the models
"never hallucinate".

No prompt, setting or model can promise that. What can be promised is that **an answer is not passed off as
checked when it is not**. Each claim is either confirmed or visibly marked as wrong or unverified.

Checks inside workgraph would never see `ollama run` or other tools. Every one of those callers reaches the
model at the same address, `127.0.0.1:11434`.

## Decision

1. **A proxy owns 11434.** `workgraph agents models factcheck setup` moves the Ollama server's LaunchAgent to
   `127.0.0.1:11435` (only the server reads `OLLAMA_HOST` there) and installs `com.workgraph.factcheck`, a
   small always-running proxy on 11434. No client changes. `factcheck remove` restores the saved LaunchAgent.
   A failed setup rolls itself back.
2. **Pass-through by default.** Every endpoint is relayed as is. A check is considered only for chat answers
   (`/api/chat`, `/api/generate`, `/v1/chat/completions`). It is never run for JSON or schema output
   (`format`, `response_format`), `tools` or tool calls, fill-in-the-middle (`suffix`), embeddings,
   `/v1/messages` (agent runs), or `X-Factcheck: off`.
3. **How a check works** (reusing `study.claims`): the answer is split into claims in code. Passages from the
   developer's notes index (`study.kb`) are added as evidence when they exist. A judge model **of another
   family** than the one that answered rules on each claim: supported, contradicted (Wrong) or unsupported
   (Unverified). The judge is configurable (`models.json` → `factcheck.judges`).
4. **Who sees what.**
   - The Ollama CLI (`User-Agent: ollama/`, configurable) gets a careful-answer system prompt when it sends
     none, and a "Fact check" note under each answer listing wrong and unverified claims. The note is cut from
     the history the CLI sends back, so the model never reads it.
   - Every other client gets the reply **byte for byte** (no added wait, no changed body). Its plain-text
     answers are checked in the background (at most two queued, extras dropped and logged).
     `X-Factcheck: sync` opts a client in to waiting for the check and receiving a `factcheck` object.
   - Every check is logged to `~/Library/Logs/workgraph/factcheck.jsonl` (`factcheck log`).
5. **Rules kept.** The judge only runs inside the model hours of an office day. Outside them a check says
   "not checked (why)", and never "verified". The models are local and free, and the judge talks to Ollama
   behind the proxy, so it is never checked itself. The proxy never blocks or rewrites an answer's text.

## Consequences

- The visible note in the CLI comes after the answer: the judge adds roughly 10–60 s, depending on the
  model and the answer's length.
- A judge without a source only catches what it knows better or doubts. A claim both models get wrong the same
  way can pass. Notes in the index make checks stronger.
- If the proxy is down, nothing answers on 11434: launchd restarts it (`KeepAlive`). `factcheck status`
  shows both ends.
- If Ollama is run from the menu-bar app (no LaunchAgent), setup changes nothing and says so.
- Background checks share the GPU with the developer's own work. The small queue limits that cost.
