# ADR-0078: The computer's clock is "now" for every local-model chat

- **Status:** Accepted
- **Date:** 2026-11-20
- **Related:** ADR-0061 (loopback-only model runtimes), ADR-0071 (LM Studio / llama.cpp adapters),
  ADR-0077 (study packs)

## Context

- A local model asked "what is today's date?" answers from its training data. Measured on 2026-11-20 with
  `qwen3.5:4b` through Ollama: "Friday, May 23, 2024".
- workgraph's model features (study packs, brief summaries, delegate, bench, quiz grading) produce text that
  depends on "now": the current year, the latest version of a tool, ages, deadlines, relative dates.
- The developer's machine clock is the only time source every user already trusts and keeps right.

## Decision

1. `agents/localmodels/clock.py` builds one line from the local clock: weekday, date, time, zone name and UTC
   offset, plus "treat this as now; not your training data".
2. **Both runtime adapters** (`Ollama.chat`, `OpenAICompat.chat`) put that line in front of the system prompt of
   every chat, once (an already stamped prompt is left alone). Callers change nothing, so every feature that
   calls a local model is covered, including ones added later.
3. Code that needs a date (study days, spaced-review due dates, schedules) keeps reading the same clock
   (`datetime.now()`), never a model's answer.

## Consequences

- After the change the same model answers "Friday, November 20, 2026" (the machine date).
- About 40 extra prompt tokens per chat. The line changes every minute, so a runtime's prompt-prefix cache is
  only reused within that minute; workgraph's calls are one-off, so this costs little.
- A wrong system clock gives wrong answers; that is the developer's clock to fix, and it is what every other
  app on the machine uses too.
