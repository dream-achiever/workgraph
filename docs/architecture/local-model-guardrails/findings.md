# Findings: how workgraph calls local models today (2026-11-28)

Read from the code on `main` at `10b6059`. Each finding names the file that shows it.

## What already holds

- **Loopback only.** Every runtime adapter refuses a non-loopback URL (`localmodels/runtime.py` `loopback_url`,
  ADR-0061/0071). Prompts never leave the Mac.
- **Cloud tags skipped** by both pickers (`router._allowed`, `study/models.py` `pick`).
- **Model hours and WFH days** stop chat, embed and pull through `backend.HoursGate` (ADR-0087/0089).
- **`delegate.run`** has the full set: 60k-character input cap, `verify-text` marks invented ids and numbers,
  `local-draft` label, usage row in `~/.agents/models/usage.jsonl` (`localmodels/delegate.py`).
- **Strong per-feature checks** exist where they were needed: study claim panel and proven judge
  (`study/models.py`), career leads quote-must-match and fenced post text (`career/leads/classify.py`), form
  answers never submitted (`career/leads/formfill.py`), site removal by two-family vote with evidence,
  bookmark and daily-cap guards (`study/siteindex_review_guard.py`).
- **Scheduled jobs run one at a time** under a machine-wide lock (`schedule/runner.py`).

## Gaps

| ID | Gap | Evidence |
| --- | --- | --- |
| LF1 | Guards live in each feature, not in the call path. Five places call `rt.chat` directly and skip `delegate`'s guards; career reuses study's wrapper. | `study/cli.py:805,837`, `study/siteindex_review_model.py:125`, `evolve/cli.py:111`, `brief/summary.py:70`, `bench/runner.py:59`, `career/cli.py:137` |
| LF2 | No input-size check outside `delegate`. A prompt longer than `num_ctx` (8192 in study, 16384 in evolve) is cut by the runtime without an error, and the cut can drop the instructions. | `study/cli.py` `_RuntimeChat`, `evolve/cli.py` `_models` |
| LF3 | Outside text is fenced as untrusted only in career leads and study article/feeds/sites. Brief facts (tickets, work logs), evolve probe output, `delegate`/MCP input from any agent and bookmark page titles go in unfenced. | `grep -l untrusted` hits 6 files only |
| LF4 | Output checks are uneven. `verify-text` runs in `delegate` and brief only; `<think>` blocks are stripped only in study (`study/llm.py` `strip_think`). | `delegate.py`, `brief/summary.py`, `study/llm.py` |
| LF5 | Model output can leave the Mac or change state: study notes are committed by default and can be pushed (`notes_push`, off by default), and sites are removed. Nothing scans model-written text for secrets or employer material before commit/push. | `study/notes_out.py:269`, `study/config.py:593-594` |
| LF6 | Only `delegate` writes a usage row. Study, evolve, brief, career and site review leave no record of model, time, tokens, failures or truncation. | `delegate._usage` is the only writer of `usage.jsonl` |
| LF7 | `study/models.pick` (used by study, evolve, career) ignores the `models.json` policy: licence, size budget, `disabled_kinds`, battery. A model `delegate` refuses can still write study notes. | `study/models.py:145-160` vs `router._allowed` |
| LF8 | Interactive commands and the MCP `workgraph_delegate` tool are outside the schedule lock, so two large models can load at once. Calls wait up to 900 s with two retries; no per-job time budget and no memory check. | `study/cli.py` `RETRY_WAITS`, `timeout=900` |
| LF9 | Models are tracked by name only. `ollama pull` can replace a model's weights under the same name and nothing re-checks quality before the new weights act (remove sites, write notes). | `router.Model.digest` is read but not logged or compared |
| LF10 | `doctor` does not warn when the runtime itself listens on all interfaces (`OLLAMA_HOST=0.0.0.0`), which lets other machines on the network use it. | no check in `agents/doctor.py` |
