# ADR-0093: Free, local AI capabilities for senior interview preparation

- **Status:** Accepted
- **Date:** 2026-12-01
- **Related:** ADR-0077 (study), ADR-0081 (career prep), ADR-0087/0089 (model hours, WFH), ADR-0090 (no paid
  services), ADR-0092 (no cloud models)

## Context

A developer preparing for senior SDE or Forward Deployed Engineer (FDE) loops at product companies needs to
practise more than recall. They need to know which concepts are weak, find the right source fast, build and break
real distributed systems, measure a design's claims, get objective feedback on object-oriented design, rehearse
customer discovery, and tell incident stories without leaking an employer's data. workgraph already had study
packs, a site and notes index, mocks, katas and STAR stories. This batch adds seven capabilities, all free and all running on
the Mac. Each one must improve how a real interview round is answered.

Shared rules for every section:

- No new required Python dependency. Optional tools are detected at run time (`shutil.which`), listed in
  `EXTERNAL_DEPENDENCIES.md`, and their absence gives an install hint rather than an error.
- Model work goes through `make_runtime` (loopback only, never a cloud model, inside model hours). Other model-like
  steps (whisper transcription, MLX training) check `hours.allowed` themselves. Steps that use no model (Maelstrom,
  Go tests, k6) run at any time.
- Existing data and function signatures keep working; new state migrates lazily.

## Decision

- **§1 FSRS scheduling and concept mastery.** Spaced repetition moves from fixed Leitner boxes to FSRS-5, which
  models how fast each item is forgotten. Leitner stays available through `srs_scheduler = "leitner"`. Each graded
  attempt also updates a Bayesian Knowledge Tracing estimate per concept, and the daily review puts the weakest
  concepts first (`study mastery`).
- **§2 Hybrid retrieval.** The notes index adds a SQLite FTS5 (BM25) ranking next to the vector ranking and merges
  them with Reciprocal Rank Fusion. A reranker is optional: a loopback llama.cpp server started with
  `--reranking`, or pointwise scoring by the local chat model. Ollama has no rerank API. Extraction adds PDF
  (Docling if installed, else `pdftotext`), EPUB (stdlib) and trafilatura for HTML when installed.
- **§3 Distributed-systems labs.** `career lab glomers` runs Fly.io's Gossip Glomers challenges on Jepsen's
  Maelstrom and checks the efficiency targets. `career lab mit` runs and tracks the MIT 6.5840 labs (Raft,
  fault-tolerant and sharded key-value stores).
- **§4 Conference talks.** `study talks` turns talk URLs into transcripts in the notes index. It uses free captions
  through yt-dlp first and falls back to ffmpeg plus whisper.cpp (model hours apply). With `talks_auto` on
  (default off), the hourly `study-talks` job also follows YouTube channels through their free public feed (no API
  key). The `goal_only` judge (`goal_fit`) checks each new video's title and description. Videos that fit are queued.
  Off-goal videos are judged again after 30 days. Videos the job found that stop fitting are moved out of the
  index, never deleted, and come back when they fit again. Talks you add by hand are never touched
  (`talks_discover`; `study talks follow|channels|discover`). With `talks_channels = subscriptions`, the channels
  are your own YouTube subscriptions. They are read once a day from `youtube.com/feed/channels` with your browser's
  sign-in cookies; there is no API key or OAuth app. The review (`talks_review`) judges each channel every 30
  days, using its name, its description and its 10 latest videos. A channel is off-goal only when the embedding
  model judges the channel and every one of those videos off-goal; word scores alone never do. An off-goal channel
  leaves the talk finder. With `talks_unsubscribe` on, it is also unsubscribed through YouTube's own web call (the
  same call the page makes), and `study talks resubscribe ID` undoes it. A channel you subscribe to again yourself
  is kept from then on.
- **§7 LLD graders.** AST metrics for Python (complexity, cohesion, type switches, fat interfaces, concrete
  construction of collaborators) give deterministic SOLID sub-scores, with ruff and PMD used when installed. The
  findings feed `kata check` and the new `career lld review`.
- **§8 FDE simulator.** `career fde sim` gives a customer persona with hidden requirements, a seeded messy dataset
  and a flaky API spec. Grading counts the hidden requirements uncovered and the planted data issues found, plus
  a model rubric when a model is available.
- **§9 Safe stories and postmortem drills.** A local redactor replaces emails, hosts, IPs, cloud account IDs,
  tickets, tokens and the developer's own list of names with consistent pseudonyms on every export path.
  `career stories postmortem` drills public postmortems in STAR form and adds them as review cards.

## Consequences

- Three proposed items were dropped on 2026-12-01 because none improves how an interview round is answered:
  - §5, model-call tracing and judge evals;
  - §6, a k6/Toxiproxy design lab;
  - §10, MLX LoRA fine-tuning.

  Section numbers are kept so references stay stable.
- Every capability works with whatever subset of tools is installed. `doctor`-style checks name what is missing.
- sqlite-vec was rejected because brute-force cosine search over the in-process vectors is fast enough at notes
  scale.
- Microsoft Presidio is used only when it is already installed, because it needs spaCy and a large language model
  download.
- Live checks that need a model wait for model hours. Checks that need an uninstalled tool wait until it is
  installed. Each feature's e2e skill records both.
