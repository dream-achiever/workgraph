# ADR-0075: Scored replay bench for prompts, skills and models (`agents bench`)

- **Status:** Accepted
- **Date:** 2026-11-19
- **Related:** [product plan v4](../product-plan-v4/README.md) E18 (F76); ADR-0061 (local models, loopback only),
  ADR-0065 (job preconditions), ADR-0071 (OpenAI-compatible runtimes)

## Context

Prompt, skill and model changes are made blind. A developer wrote an offline bench that replays labelled past
incidents through the agent's prompts, scores each run and appends it to a ledger with the commit, model and
preconditions. A run whose preconditions were not proven was stored as invalid, and a compare mode showed the
delta against the best valid run (F76). Agents need this the way code needs tests.

## Decision

1. **Cases are data.** A cases folder holds one JSON or YAML file per case:
   `{id, input, expected: {field: matcher}}`. A matcher is a plain value (equal; text compared trimmed and
   case-insensitive, lists as sets) or one of `{contains}`, `{regex}`, `{one_of}`, `{min, max}`. A case scores
   the share of its expected fields that match the first JSON object in the answer.
2. **`workgraph agents bench run --cases DIR (--prompt FILE | --skill NAME) (--model NAME | --command ARGV)`**
   replays every case. The system prompt is the prompt file or the skill's `SKILL.md` plus one line naming the
   expected fields. `--model` uses an installed local model through the hub's runtime (ADR-0061, ADR-0071), and
   cloud tags are refused. `--command` runs a user command per case, with
   `{system, input, fields}` as JSON on stdin and the answer on stdout. That way any harness the user owns can
   be benched, and workgraph itself calls no cloud model.
3. **One ledger line per run** in `~/.agents/bench/ledger.jsonl`: run id, suite, time, commit, model, runner,
   prompt hash, cases hash, score per case, total, the preconditions with `proven` true or false, and `valid`.
   The preconditions are:
   - `all_answered`: every case got an answer;
   - `sources_clean`: the prompt and the cases are committed in their git work tree, so the commit identifies
     them;
   - every `--requires` entry (ADR-0065 syntax: `host:`, `route:`, `command:`, `ac-power`, ...).

   A run with any precondition not proven is stored with `valid: false` and is never a best run.
4. **`workgraph agents bench compare --suite S [--run ID]`** prints the delta, per case and in total, between a run
   (default: the latest) and the best earlier valid run with the same cases hash. It exits 1 when the run is
   invalid or worse, so a prompt or skill change is accepted only with a run that is not worse.
   `bench list --suite S` shows the runs.
5. **Model routing from the bench.** `workgraph agents bench route --suite S --kind K` names the model with the
   best valid total for the suite. With `--write` it sets `routes[K]` in `~/.agents/models.json`, which the
   router already honours (ADR-0061). The local-model eval is one bench suite per task kind, so routing follows
   scores and not model size.

## Consequences

- A prompt, skill or model change comes with a score and a ledger line, and a regression is visible as a
  negative delta and exit 1.
- Scores depend on the cases. A suite grows when a real failure becomes a new case.
- workgraph does not call cloud models for benches. A user who wants to bench one wraps it in `--command`
  and owns that call.
