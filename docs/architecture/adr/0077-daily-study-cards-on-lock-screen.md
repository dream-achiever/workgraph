# ADR-0077: Daily study cards on the lock screen, written by local models

- **Status:** Accepted
- **Date:** 2026-11-19
- **Related:** ADR-0061 (loopback-only model runtimes), ADR-0062 (brief), ADR-0071 (LM Studio / llama.cpp),
  ADR-0076 (`agents schedule` as the one scheduler)

## Context

- **Developers preparing for interviews want one concept a day, in front of them, without asking.** A study
  app or a chat they have to open is easy to skip. The lock screen is seen many times a day.
- **The content should be private and free.** The models are already on the Mac (ADR-0061). A cloud model for
  a daily automated job would break the "automation runs on local models" rule and cost money.
- **Work hours are off limits.** The developer chooses quiet hours (default 11:00–18:00) when no card may show
  and their own desktop picture must be back. Quiet hours apply only on `quiet.days` (default Monday to Friday,
  `config --quiet-days mon-fri|all|none|mon,wed`): on the other days cards show all day. A window that crosses
  midnight belongs to the day it started.
- **macOS has no public API for a lock-screen-only image.** Since macOS 14 the lock screen shows the desktop
  picture, so the desktop picture is the only portable way to put an image there.

## Decision

1. `workgraph agents study` writes one **pack** per study day under `~/.agents/study/packs/<day>-<slug>/`:
   `pack.json`, a full `index.html` (every answer, diagrams, answers folded so the developer can try first)
   and screen-sized `cards/card-NN.png` (an overview card plus one card per question).
2. **Model roles are picked from the installed local models** (`models.py`). The largest chat model writes;
   the smallest other chat model reviews each answer (factual issues and a one-line TL;DR) and, when it finds
   issues, the writer revises once. An embedding model rejects proposed concepts too close to past ones.
   Base (completion-only) and `*-cloud` models are skipped. Config can name any of the three.
3. **What to study** comes from `curriculum.toml` (built-in roles: backend senior/SDE-3/SDE-4, AI engineer,
   forward deployed engineer) plus `~/.agents/study/curriculum.toml`. Roles take turns; an exhausted role asks
   the writer for a new concept.
4. **Diagrams are drawn offline.** The writer returns a small JSON spec (flow, sequence or table) and workgraph
   lays it out as inline SVG. No Mermaid or other third-party script is downloaded or run. Model Markdown is
   escaped before formatting, so model text cannot inject markup.
5. **Cards are screenshots** of local HTML taken by any installed Chromium-based browser in headless mode with a
   throwaway profile, at the main display's size and scale. They keep clear of the lock-screen clock (top
   centre) and the password field (bottom centre); long answers shrink their font until they fit.
6. **Display**: outside quiet hours one `agents schedule` job (`study`, every 10 min plus wake and login)
   rotates the cards as the desktop picture every `rotate_minutes`. Before the first card the wallpaper store
   (`com.apple.wallpaper/Store/Index.plist`) is copied; inside quiet hours, on `pause` and on
   `schedule remove` it is copied back and `WallpaperAgent` is restarted, which restores any picture,
   including system and dynamic ones. A picture the developer picks while cards are off is backed up afresh.
7. **When packs are written**: a study day starts at `quiet_from`, so the pack shown in the evening is still
   shown the next morning. The scheduled tick writes the day's pack only from 45 minutes before quiet hours
   end, so the model does not run during work hours; after a failure it waits 30 minutes and keeps showing the
   last pack. One notification announces each new pack when cards start.
8. **The developer's own notes** (`study notes add <folder> [--push]`): Markdown/HTML/text files are chunked
   and embedded by the local embedder into `~/.agents/study/kb` (incremental, by mtime). The best hits for
   the concept go into the writer's prompt; the reviewer lists gaps and errors in those notes (file and
   heading). The pack is written back as `<folder>/daily-study/<day>-<slug>.md` (Mermaid diagrams) with a
   `README.md` index. Existing notes are never edited in place. When the folder is a git repo only these two
   files are committed. With `--push` the branch is pushed to its upstream with `GIT_TERMINAL_PROMPT=0`;
   if the remote moved on (e.g. a web upload) the commit is rebased once (`pull --rebase --autostash`) and
   pushed again, and a failed rebase is aborted so the repo is left as it was. No upstream means no push.
   The index saves every 400 chunks, so a killed first build (20k chunks is normal) resumes where it stopped.
9. **Learning loop** (all local, no cloud model):
   - *Spaced review* (`srs.py`): every question is a Leitner item (intervals 1, 3, 7, 14, 30, 60, 120 days).
     Each new pack adds `review_cards` (default 2) due questions from earlier packs as extra cards; showing
     one counts as a pass. `study quiz` asks, reads a typed answer and the writer grades it 0–10 against the
     stored answer: ≥ 7 moves the item up, < 4 sends it back to box 0. Results go to `quiz-log.jsonl`.
   - *Coverage* (`coverage.py`): each curriculum concept is compared with every notes chunk; the best
     score gives strong / thin / missing (`COVERAGE.md`). With `prefer_weak` (default on) the next concept
     in a role is the one the notes cover least. Cached until the index or the concept list changes.
   - *Note fixes* (`fixes.py`): each reviewer gap in a Markdown/text note is staged as a patch that inserts
     a marked `Study fix` block at the end of that heading's section. `study fixes list|show|apply|reject`;
     apply refuses when the section changed since staging, then commits only the patched files.
   - *Fresh index*: the scheduled tick, outside quiet hours, re-embeds changed notes files (stat check;
     at most 600 chunks per tick, whole files only, old chunks stay searchable until replaced).
   - *Concept map* (`linkmap.py`): concepts are related when they drew on the same notes file. Each daily
     note gets "See also"; `MAP.md` (Mermaid) shows concepts and the notes they use. Graphify is not used
     here: its `update` re-extracts code only, and document extraction needs an LLM backend.

10. **Correctness first: cross-checked answers and background improvement.** A small reviewer from the
    writer's own family made the answers worse: in the first pack every answer was "revised", often to match
    a wrong review claim. Now:
   - *Roles*: the reviewer is the largest chat model of **another family** than the writer (`models.family`:
     `qwen3.5:9b` -> `qwen`, `gpt-oss:20b` -> `gpt-oss`), else the largest other model. Different families
     make different mistakes.
   - *Claim check* (`generate.check_answer`): every reviewer claim goes to the writer as judge (`VERIFY`);
     only claims both models accept are confirmed. The writer revises once with the confirmed issues; the
     reviewer checks the revision and its claims are judged again. The revision is kept only when it has
     fewer confirmed errors, so a revision never makes an answer worse. Each answer stores
     `check = {status: verified|fixed|disputed|unchecked, confirmed, rejected, open, reviewer, judge,
     tried}`; page, cards and notes show one label (`check_label`) and list open points to verify.
   - *Note fixes* need the reviewer's agreement too (`confirm_gaps`); without a judgement nothing is staged.
   - *Background improvement* (`improve.py`): outside quiet hours, on mains power, a tick that did not write
     a pack re-checks one answer: never checked, still disputed, or not yet seen by the current reviewer
     (a better model was installed). The pack, page, cards and daily note are rewritten. One reviewer never
     checks the same answer twice; a lock keeps runs apart. `study improve -n N` runs it by hand;
     `study config --auto-improve off` stops it.
   - *Quality ledger*: every check appends to `quality.jsonl`; `study status` prints per reviewer the
     answers checked, errors confirmed and the share of its claims that were rejected, which shows when a
     reviewer is unreliable.
   - *Notes index safety*: one index writer at a time (`flock`); readers retry a half-swapped save and
     recover the metadata from `index.json.tmp` after a crash between the two swaps.
   - *Hybrid notes search* (`kb.terms`/`kb.lexical`): the dense top 200 is reranked with
     `dense + 0.15 x keyword match` (query words in the heading count 1, only in the text 0.5; stop words
     like "design" and "system" ignored). Pure embeddings ranked a "semantic cache" section first for
     "consistent hashing"; hybrid finds the "Consistent Hashing" section. Coverage uses the same score on its
     top 40 dense candidates per concept.
   - *Thresholds from real notes* (79 files, 20,724 chunks): matching sections score 0.72–0.99, off-topic
     queries ≤ 0.56, and long "Design X" concepts with no note reach ~0.71 on unrelated text. So notes used
     in a pack need ≥ 0.72 (`NOTE_MIN_SCORE`, was 0.35, which fed unrelated notes into every prompt), and
     coverage is missing < 0.72 ≤ thin < 0.82 ≤ strong (was 0.50/0.62, which rated every concept strong).
   - A pack built while another index build holds the lock searches the existing index instead of
     dropping the notes.
   - *Write-back retry*: each scheduled tick outside quiet hours writes the current pack's note when it
     never reached the notes folder (`runner.ensure_written`: made before a folder was set, or the write
     failed) and records the result in `pack.json` `notes_write`; a written pack is never committed twice.
   - *Quiet hours off for a day* (`study config --quiet-off today|YYYY-MM-DD|clear`, stored as
     `quiet.off_until`): cards show all day up to and including that date, for testing or a day off; quiet
     hours come back on their own the day after, so nothing has to be remembered and undone.
   - *One pack writer at a time*: `runner.generate` takes a non-blocking `flock` on
     `~/.agents/study/.generate.lock`. A scheduled tick that finds a manual `generate` (or another tick)
     writing logs "another run is writing a pack" and keeps rotating the last pack, instead of starting a
     second 10–20 minute model run on the same day.
   - *A pack survives its caller* (`study/background.py`): `study generate` and the scheduled tick start the
     writer as a detached process (`setsid`, output in `~/.agents/study/logs/generate.log`) and return at
     once. Before, the writer ran inside the caller: a closed terminal, an ended agent session or the
     tick's 45-minute step timeout killed it and 10–20 minutes of model work were lost. `generate --wait`
     keeps the old attached behaviour. The writer records a failure in `state.json` so ticks back off.
   - *Killed runs resume* (`runner.save_partial`): the outline and every finished answer are saved
     atomically to `~/.agents/study/partial/<day>.json`; the next run for that day keeps the same concept
     and continues at the first missing answer. The file is removed when the pack is written.
   - *Progress is visible* (`study/progress.py`): a model call can run for minutes without a log line, so
     a detached writer looked the same whether it was working or dead. `study progress` (and a `writer:`
     line in `study status`) joins what is on disk: the writer lock (held, and the pid the writer now
     writes into it), the partial pack (answers done of total), the log (current step and how long it has
     run, seconds since the last line, median time per answer and the time left) and the models Ollama has
     in memory (`/api/ps`). No log line for 15 minutes while the lock is held reads `STALLED?` with what to
     check; killing the writer is safe because it resumes. `study progress --follow` streams new log lines,
     prints a heartbeat every minute while a model is thinking, and exits when the writer ends.
   - *A managed wallpaper; all cards on the lock screen* (`wallpaper.managed_picture`, `study/lockscreen.py`,
     `lock_notify`): on a Mac with an MDM profile `com.apple.desktop` that sets `override-picture-path` (per
     Mac or per user under `/Library/Managed Preferences`), macOS shows the organization's picture on the lock
     screen whatever the desktop holds; the log said `shown` while the developer saw the company picture.
     workgraph does not work around a locked organization setting. Notifications do show on the lock screen,
     so each time the screen locks (`ioreg` console user `CGSSessionScreenIsLocked`) every card of the
     current pack is posted once as a notification (`render.card_texts`), last card first so card 1 is on
     top and the developer scrolls through all of them. Once per lock (keyed by pack and
     `CGSSessionScreenLockedTime`, or reset on unlock), never while unlocked, never in quiet hours or paused.
     A cheap `study-lock` job (every 5 minutes, the dispatcher's resolution, no model work) runs
     `study lockscreen`; the study tick does the same step. `lock_notify` `auto` (default) does this only on
     a managed Mac, `on` always, `off` never; `study lockscreen --now` posts at once to test.
   - *Notifications have their own sender* (`study/notifier.py`): `osascript` notifications are sent as
     Script Editor, so a click on a card opened an empty Script Editor document. workgraph builds a tiny
     AppleScript app with `osacompile` (part of macOS, nothing to install) at `~/Applications/Workgraph
     Study.app` (bundle id `dev.workgraph.study-notifier`, no Dock icon, ad-hoc signed, rebuilt when its
     version or the hub path changes). Cards are written to `~/.agents/study/notify/queue.tsv` and the app is
     started with `open -g -W`; it posts them under its own name. A click starts or reopens the app with an
     empty queue, and it opens the file listed in `notify/open-target` in Preview (the large-print PDF
     below; the card images when there is none). Opening the app itself (Spotlight "Workgraph Study", or
     the app dragged to the Dock) does the same, so the cards are one click away all day.
     `study open` does the same; `study open --page` opens the web page. If the app cannot be
     built, plain `osascript` banners are the fallback.
   - *Large print, anywhere* (`study/reader.py`, `reader.css`): lock-screen cards must fit one screen, and
     shrinking long answers to 11 px strained the eyes. Card images now shrink only to 20 px, then use two
     columns over the full width (a squeezed diagram is dropped there) and say where the rest is. Every
     render also prints `study.pdf`: the same cards in the same order on pages shaped like the Mac's screen
     (`screenshot.screen()`, so Preview in full screen shows one page per screen), text fixed at 32 px in a
     column of about 60 characters, pure black page and near-white text (high contrast in sunlight, no
     glare at night). A long answer flows onto the next page instead of shrinking; flow and sequence
     diagrams are drawn and then repeated as numbered `A -> B: label` lines (`diagram.as_steps`), because
     diagram labels stay small. The PDF is copied, always as `Workgraph Study.pdf`, to iCloud Drive
     (`Workgraph Study` folder, when the Mac is signed in) and to each `reader.dirs` folder
     (`study config --reader-dirs`: a synced Google Drive, Dropbox or OneDrive folder), so another device
     opens the latest day under a fixed name. A failed print is logged and leaves the cards as they are.
   - *What is on screen*: since macOS 26 System Events answers `missing value` for the desktop picture, so
     `wallpaper.is_ours` falls back to the image paths in the wallpaper store. Without it a card left on
     screen after a crash would be backed up as the developer's own picture.

   - *Battery*: local models are the only heavy work (minutes of full CPU/GPU, heat). They run only on mains
     power and outside Low Power Mode (`cli.on_mains`, `policy.power_state().constrained`): a tick on
     battery shows cards but starts no writer, re-indexes no notes and re-checks no answers; `study
     generate` says it waits for mains power unless `--on-battery` is given (passed on to the detached
     writer). The writer asks again after every saved step (`runner.generate(may_run=...)`), so pulling the
     plug stops it within one answer with the progress saved (`PausedOnBattery`, not an error, no retry
     back-off); the next tick on mains power resumes it. What still runs on battery is cheap: the 10-minute
     tick (wallpaper swap), the 5-minute lock check (`ioreg`) and notifications, all as launchd
     `ProcessType=Background` jobs. Rendering (headless Chrome, seconds) happens only after a pack is written.

11. **Every installed model checks; the setup tunes itself** (`models.py`, `generate.panel_review`).
   - *Reviewer panel*: every installed chat model except the writer reviews each answer, other families
     first, then larger first; `study config --reviewers N|all` caps the panel (default 2, 0 = all). The
     claims are merged (same wording asked once) and the writer judges them in one call, as before. The
     revision is reviewed by the same panel, so the confirmed-error counts compare like with like.
     Each answer stores `check.reviewers` and `check.by_reviewer` (confirmed/rejected per model).
   - *Self-tuning*: the quality ledger gets one row per reviewer, and `models.pick` reads it: a reviewer
     with at least 10 answers and 60% or more of its claims rejected is benched (left out of the panel,
     shown in `study status`), unless nothing else is left. Installing a better model adds it to the panel
     on the next run, and the background loop re-checks older answers with only the models that have not
     seen them yet.
   - *Note fixes without a human*: the writer finds gaps in the developer's notes; each other panel model
     judges them in turn and a gap survives only when all agree. With `study config --fixes-auto on`
     (default off) the surviving fixes are applied and committed (only the patched files), and pushed when
     notes push is on; a section edited since staging is refused and stays pending.
   - *Roles*: `principal-engineer` (strategy, migrations, cost, influence) and `bar-raiser` (leadership
     principles, STAR). Behavioural topics get a STAR hint: the example is a template the candidate fills
     in; the model must not invent facts about them.

12. **Newest AI engineering concepts first, dated by the laptop clock** (`study/fresh.py`).
   - *Priority days*: `study config --priority-roles ai-engineer,agentic-engineering` gives those roles
     every other study day (`curriculum.schedule`: `[a, b, c]` with priority `a` -> `a b a c`) *until
     every curriculum concept of those roles is studied* (`curriculum.uncovered`); on those days the
     curriculum comes first, so news never delays covering the AI basics. Then the plain rotation resumes
     (never the same role two days running when the schedule changes).
   - *New AI developments silently improve what you studied* (`study/news.py`, 2026-11-25). The developer
     wants no news, so nothing here becomes a topic, card, headline or listed source. Once a study day,
     during background improvement, the recent items on the priority roles' topics (window `fresh_days`)
     are ranked as below and the writer says which ones materially change or add to an AI concept already
     studied (same corroboration gate). Each match (at most 2 a day) goes into that pack's hidden
     `evidence` (models only; the page and notes list `sources`), and its answers get an open `news` mark
     that `improve.priority` re-checks right after the learner's flags; the news is judged as one more
     claim and the answer is revised only when that leaves fewer errors or missing points. A mark no judge
     ruled on is given up after two tries. Newer local models re-checking old packs (§10) is the other
     way existing packs improve; new curriculum concepts reopen the AI alternation by themselves.
   - *Fresh concepts* (opt-in, `--news-topics on`, default off since 2026-11-25): with `--fresh-days N`
     a priority role whose curriculum is done first reads the public
     Hugging Face daily-papers list (`/api/daily_papers?date=`) for the last N days by the laptop's date
     (no account or key; nothing about the developer is sent), keeps the 25 most up-voted papers, and asks
     the writer for ONE AI *engineering* concept (building, serving, evaluating, securing or operating LLM
     and agent systems; not theory, benchmarks or domain science) plus the papers it comes from. Repeats
     and near-repeats (embedder) are refused; offline or nothing fitting falls back to the curriculum.
   - *Grounding*: a local model knows nothing after its training cutoff, so the chosen papers (title, date,
     link, abstract) travel with the pack as `sources` and are given to the writer, every reviewer and the
     judge (`check_answer(context=...)`), also on background re-checks. A new fact is therefore not
     "corrected" away by a model that never saw it, and the writer marks details found in neither the
     sources nor its certain knowledge as unverified. The page and the daily note list the sources.
   - Every prompt asks for the state of practice as of the laptop's date (the runtime stamps the date).

13. **Fresh concepts from a self-maintaining set of sources** (`study/sources.toml`, `sources.py`, `feeds.py`,
    `article.py`, `fresh.py`). §12 read one list of research papers; papers alone are mostly research, and
    the developer asked for official engineering blogs first.
   - *Registry* (37 sources, all verified live on 2026-11-21): official engineering/research blogs (OpenAI,
     Anthropic via its sitemap, Google DeepMind and Research, Meta, Microsoft Research, AWS ML, NVIDIA,
     Hugging Face, GitHub, Databricks, Cloudflare, Netflix, Airbnb, Pinterest, Spotify, Stripe, Dropbox),
     papers (HF daily papers), expert blogs (Simon Willison, Lilian Weng, Eugene Yan, Chip Huyen, Sebastian
     Raschka, Hamel Husain, Interconnects, Latent Space, Pragmatic Engineer, ByteByteGo, Martin Fowler,
     InfoQ), an aggregator (Hacker News, 200+ points) and Medium tags. Each has a tier and topics; roles
     have topics (`curriculum.toml`). It ships with workgraph and updates with releases;
     `~/.agents/study/sources.toml` adds sources or disables one (`enabled = false`).
   - *Reading*: in parallel (8 at a time, about 8 s for all), RSS/Atom/sitemap/JSON, gzip, http(s) only,
     3 MB cap. XML with an `<!ENTITY>` or a DOCTYPE in its prolog is refused before parsing (no entity
     bombs; expat never fetches external entities), so the stdlib parser is safe without a new dependency.
   - *No SSRF*: feed items name URLs chosen by strangers, so every fetch (feeds, article pages, feed
     discovery) and every redirect hop must resolve only to public addresses (`feeds.public_url`:
     loopback, private, link-local such as 169.254.169.254, reserved and multicast are refused).
   - *Ranking*: tier trust (official 1.0, expert 0.9, papers 0.8, aggregator 0.7, community 0.5) x learned
     source quality x recency, + 0.25 per other source with a similar title (corroboration), + a small
     up-vote bonus; at most 3 items per source in the writer's shortlist of 30, so hundreds of papers a
     week cannot crowd out the engineering blogs (first live run without the cap picked a research topic).
   - *Corroboration gate*: a fresh concept needs an official, papers or expert source, or two different
     sources; Medium or Hacker News alone is never enough (one retry, then the curriculum).
   - *Grounding*: the chosen articles' full text (the feed's own content when long enough, else the page's
     `<article>`/`<main>` text, 6000 characters each) is the pack's `sources` for the writer, every
     reviewer and the judge, and is listed with links on the page and in the daily note.
   - *Self-healing*: per-source health in `sources-state.json`; after 3 failures in a row the site's own
     advertised feed (`<link rel=alternate>`) replaces a moved URL, else the source rests 7 days and is
     tried again. *Self-tuning*: ledger rows carry the pack's source names; `sources.quality` =
     1 / (1 + confirmed errors per answer) lowers sources whose answers needed fixes. *Self-updating*: a
     site the aggregator links 3+ times in the window that advertises a feed is added as `community` (at
     most 20). `study sources [--check]` shows tier, health, newest item and learned quality.
   - *Limits*: nothing makes answers 100% correct. Every new fact is tied to a named, dated, linked source;
     the gate, five cross-family models and the claim judge remove most errors, and what is left is marked
     unverified so the developer checks it against the linked source.

14. **Basics first** (2026-11-21). An interview pack assumes the basics; a developer who lacks them
   reads the answers without understanding them. So:
   - *Primer*: every pack opens with "Basics first" (`generate.primer`): plain words with an analogy,
     the prerequisites (3-6, most basic first), a glossary of the terms the answers use, a mental model
     from first principles with a worked example, and three check-yourself questions. It is checked by
     the same reviewer panel and claim judge as every answer, and is card 2 on the lock screen, in the
     PDF, on the page and in the daily note. `--primer off` drops it.
   - *Ledger*: the primer's prerequisites land in `~/.agents/study/basics.json` as `new`. The developer
     marks them `known` or `gap` (`study basics rate|known|gap`); a quiz answer under 4/10 turns that
     pack's unrated prerequisites into gaps on its own.
   - *Beginner day*: a gap (the one most packs need first) becomes the day's concept as a `basics` pack:
     first-principles hint, only basic and intermediate questions; it is then `studied`. At most every
     `basics_every` study days (default 2, 0 = off), so the interview track never stalls behind an
     ever-growing list of foundations.

15. **Understanding, not memorising** (2026-11-21). The goal is to reason about a concept in a situation
   never seen before, not to recite an answer. So:
   - *Primer* builds the concept from its problem: "The problem" (the naive solution and where it breaks,
     with numbers), "The idea" (how the concept removes that break), a mental model whose steps each
     say why they are needed, and "Think it through" questions (predict, why not, what breaks).
   - *Questions*: at most one "what is X"; the rest give a scenario and ask to predict, decide, debug or
     justify. *Answers*: every step says why it is needed.
   - *Quiz*: graded on reasoning, not on overlap with the model answer; a different correct approach
     scores as high, recited terms score low, and the grader names the wrong mental model. A question
     seen before (as a card or in a quiz) comes back as a new scenario that needs the same reasoning
     (`quiz.variant`), so it cannot be answered from memory; the original is the fallback.
   - *Review cards* ask to reason it out (why, what breaks) before reading, not to recall.

16. **Answers you can trust: an independent judge, measured models** (2026-11-22). Three days of real use
   showed 14 of 23 checks still `disputed`, and the writer judged the claims against its own answer
   (rejecting 10-12 per answer), so benching a reviewer on "rejected claims" measured the writer's
   defensiveness, not the reviewer.
   - *Judge* (`models.pick`): never the writer, never a reviewer of the same answer. The best judge in
     `study eval`, else the largest model of another family than the writer; with fewer than three chat
     models the writer judges (stored as `check.judge`, `models.judge` in the pack, `judge` in the ledger).
     `study config --judge` overrides.
   - *Structured output*: outline, review, verdict and grade calls pass a JSON schema (`format` in Ollama,
     `response_format` in OpenAI-compatible servers; `fmt=` on `Runtime.chat`). A runtime or model that
     refuses a schema falls back to plain JSON once per model. A parse failure retries with the error and
     twice the tokens; the verdict call sizes its tokens to the number of claims (`judge_tokens`).
   - *Escalating panel* (`generate.Panel`): the first two reviewers check; the rest only when those
     disagree (one finds problems, another none). The revision is reviewed by the first-round reviewers.
   - *Time budget* (`budget_minutes`, default 25): a pack that falls behind an even share per answer gives
     the remaining answers one reviewer and no escalation (`Panel.lean`). `study doctor` estimates the time.
   - *Open points first*: a disputed answer shows "Verify first" with its open points above the answer on
     the card, in the PDF and on the page; it stays out of spaced review and quizzes (`srs.due_reviewable`)
     until background improvement settles it.
   - *Eval* (`evals.py`, `golden.toml`, 20 cases, 5 clean, extendable in `~/.agents/study/golden.toml`):
     each model reviews answers with planted errors (case accuracy + keyword recall, no model in the
     scoring) and judges the true claims plus one false claim. Results are cached per (model, case hash) in
     `eval.json`; the scheduled tick measures 4 items per run before re-checking answers (`auto_eval`). With
     8+ cases a model's scores pick the judge, order the panel and bench a reviewer below 0.35. Without
     them, only ledger rows with an independent judge count for benching (`improve.stats(independent=True)`).
   - *Pack schema* (`packs.py`): `schema_version` 2; `load_pack` upgrades older packs on read.

17. **Close the learning loop: attempts, not exposure** (2026-11-22). No quiz had ever run and a card on
   screen counted as a spaced-review pass, so an item could reach the 120-day box unread.
   - A shown card keeps its box (`srs.seen`); only an attempt moves it: a quiz grade, or a self-rating
     `study review <pack>#<n> got|shaky|missed` (8 / 5.5 / 2 on the quiz scale). "missed" turns the pack's
     unrated prerequisites into basics gaps, like a quiz answer under 4.
   - `study today`: 2 due reviews + 1 unattempted question of the current pack, graded by the local writer
     on reasoning (§15); `--rate` (or no model) rates yourself instead.
   - `study mock --minutes 20 -n 4`: one question from each of the weakest packs, asked as a new scenario,
     with one follow-up per answer ("what if the primary dies?"); the mean grade moves the item.
   - `study report [--days 7]`: attempts by mode, mean score by role, 30-day retention (reasoning on items
     30+ days old), overdue reviews, basics gaps closed, the weakest pack and the disputed share. The
     agents brief shows one study line. Every attempt is a row in `quiz-log.jsonl` with a `mode`.
   - Default dose: 5 questions a day (was 8).
   - *One-click ratings*: every settled answer in the PDF and on the page ends with "After you tried it:
     Got it · Shaky · Missed" links (`workgraph-study://rate/<pack>%23<n>/<rating>`, `learn.rate_url`).
     The Workgraph Study app claims the scheme (`CFBundleURLTypes`, registered with `lsregister`) and
     runs the hidden `study rate-url <link>`, which accepts only that exact shape for an existing
     question (`learn.parse_rate_url`; any web page can open a custom-scheme link, so nothing else is
     possible) and the app shows the result as a notification. Disputed answers and the sample pack have
     no links. macOS does not route links to an app inside a temporary folder; the app lives in
     `~/Applications`. The app calls the installed `workgraph`, so the links work from the release that
     ships `rate-url`.
   - *Weak answers steer what comes next* (`learn.note_weak`, `runner.revisit_pick`): a graded answer
     (quiz, today, mock) under 5 that names a wrong mental model queues its concept in `revisit.json`.
     At most every 7 days the oldest one becomes the day's concept with `source: revisit`; the writer
     gets the misconceptions (`Pick.notes`, `generate.REVISIT`) and builds the overview and questions
     around them. A concept answered weakly again after its revisit is queued again.

18. **Ready for any Mac** (2026-11-22).
   - `study doctor`: runtime, chat models (3 of 2+ families for an independent judge), embedder, memory
     against the largest model with a model set sized to the Mac's RAM (`doctor.TIERS`), browser,
     notifications app, schedule, power, eval progress and pack time; each problem with the fixing command.
   - `study init [--yes] [--pull]`: the checks, roles and quiet hours, model downloads (asked, or `--pull`),
     the schedule, and a bundled sample pack rendered in `~/.agents/study/sample` (not a study day: no
     history, no spaced review, the real PDF and notification target untouched), so the first cards show in
     seconds instead of after a 15-30 minute model run.
   - Commands are grouped in `--help` (daily / setup / more); `settings` is an alias of `config`, `rate` of
     `review`.
   - *Smaller modules*: `cli.py` (parser, dispatch, pack/display/schedule commands, 725 lines, was 1,232)
     with `cli_learn.py` (learning and setup) and `cli_manage.py` (settings and knowledge: config, notes,
     sources, roles, basics, fixes, coverage); each registers its own parsers and handlers. `generate.py`
     (pack writing, ~540 lines, was 960) with `check.py` (panel, judge, revision) and `llm.py` (`Chat`,
     JSON helpers); `generate` re-exports their names so existing callers keep working.
   - `study export anki|markdown`: Anki "Import File" text (front, back, tags; scenario questions only, no
     disputed answers) or one Markdown file.

19. **Correct and complete, claim by claim** (2026-11-22). After §16 half the answers were still `disputed`,
   "verified" only meant two local models agreed, and nothing checked whether an answer left out the point an
   interviewer waits for. The goal is that every statement shown is either backed by a source or visibly
   marked; local models judging each other cannot prove an answer right, so the guarantee is honesty plus a
   measured error rate, not certainty.
   - *Claims* (`claims.py`, C1): the answer is split in code into atomic claims (sentences and bullets, no
     headings, code or tables, at most 24). The judge rules on each: `supported` (citing a passage id or
     `knowledge`), `contradicted` (a confirmed error) or `unsupported` (shown as "unconfirmed"). One wrong
     sentence can no longer hide in a long answer.
   - *Checklist* (`rubric.py`, C2): every reviewer lists `must_cover` points in its review (no extra call),
     whether or not the answer makes them; reviewer `issues` are now factual errors only. The judge keeps the
     points a strong answer needs (at most 8) and scores each covered, partly or missing; revisions are scored
     against the same agreed points. Missing points go to the revision as their own list, and an answer that
     still misses one is `incomplete`, never `verified`.
   - *Revision rounds* (C5): up to `revise_rounds` (default 2, `study config --revise-rounds`) revisions per
     answer with the errors, the missing points and the unconfirmed statements; a revision is kept only when
     it is strictly better on (errors, missing, unconfirmed), so a weak reviewer can never make an answer worse.
     Behind the time budget the rest of a pack gets one round (`Panel.lean`). Background improvement uses
     `Panel.thorough`: three rounds, and an answer that is still wrong is written again from scratch with the
     sources and checklist; the better version is kept.
   - *Statuses*: `disputed` (an error left), `incomplete` (a needed point missing), `fixed`, `verified`; each
     answer stores `check.version` 2, `claims`, `coverage`, `rules`, `evidence`, `judge_proven`, `grounded`,
     `rounds` and `tries`. Answers checked by the older pipeline are re-checked once in the background.

20. **Sources and checks in code** (2026-11-22).
   - *Reference passages* (`refs.py`, `references.toml`, C3): for each concept, once a month, the pages of
     `references.toml` whose `match` words occur in the concept (RFCs, official docs; extend in
     `~/.agents/study/references.toml`), the best two Wikipedia articles (public API, plain text) and, for
     AI/ML roles or concepts, three arXiv abstracts are fetched (`feeds.fetch`: public hosts only, size and time
     limits) and cached in `~/.agents/study/refs/<slug>.json`. Per question the texts are cut into passages
     (`kb.chunks`) and ranked by keyword match (`kb.terms`/`kb.lexical`) plus a bonus for a text whose title
     names the query, times trust (official 1.0, expert 0.9, papers 0.85, reference 0.8); the top 5 are
     `[R1]..[R5]`. The writer cites them inline, reviewers and the judge see them, and the pack keeps their
     id, title, URL and tier (`check.evidence`), shown under the answer as "Checked against". Only the concept
     name leaves the Mac; a failed fetch is cached for a day; `study config --refs off` turns it off, and then
     no answer can be source-backed. Tests never fetch (`conftest.py` replaces `refs.fetch`).
   - *Checks in code* (`sanity.py`, `facts.toml`, C4), before any model: an equation of plain numbers
     (`10M / 100 = 1M`, `≈` within 15%, `=` within 2% or the shown rounding; ranges and unit-bearing numbers
     are skipped) is recomputed; a `python` block must parse (`ast`), a `json` block must load, a `javascript`
     block must pass `node --check` when Node is installed, and nothing is ever run; `facts.toml` (extend in
     `~/.agents/study/facts.toml`) lists statements known to be wrong, matched per sentence, skipped when the
     sentence calls them a myth or mistake or matches the fact's `unless`. These are confirmed errors without a
     judge. A diagram node the text never mentions becomes a claim for the judge. On the 60 golden cases the
     code checks catch 5 planted errors and raise no alarm on the 26 clean answers.

21. **Feedback, a proven judge and honest labels** (2026-11-22).
   - *Flags* (`flags.py`, C6): every answer on the page and in the PDF has "Wrong? Flag it"
     (`workgraph-study://flag/<pack>%23<n>`, handled by `study rate-url` through the Workgraph Study app, the
     same exact-shape validation as rating links), and `study flag <pack>#<n> ["what is wrong"] [--clear]`.
     A flagged answer shows "You flagged this answer" above it, leaves review and quizzes, and is re-checked
     first, with the note judged as a claim. A confirmed flag adds the wrong answer as a case to
     `~/.agents/study/golden.toml` (keywords taken from the confirmed errors), so `study eval` measures every
     model on the mistakes that reached the developer. `flags.jsonl` logs every flag.
   - *Re-check order* (`improve.priority`): flagged, disputed, never checked, older pipeline, incomplete, a
     reviewer that has not seen it, unconfirmed statements. The same panel re-checks a disputed or incomplete
     answer at most twice (`MAX_TRIES`); a newly installed model resets that.
   - *Eval and judge gate* (C7): `golden.toml` has 60 cases (20 omission cases with `points`/`missing`, 12
     number cases, 26 clean). Besides reviewer and judge, each model is measured on `claims` (precision and
     recall of its "contradicted" verdicts against the planted wrong sentences, `wrong` or the error keywords)
     and `coverage` (checklist accuracy). A judge is *proven* (`models.proven`) with at least 8 cases, false
     claims rejected ≥ 0.8 and claim precision ≥ 0.85; a proven judge is preferred over a higher raw score.
     Only a proven judge with reference passages can make an answer `grounded`. The scheduled tick runs 12
     eval calls (was 4) until every model is measured.
     *Two-judge agreement* (2026-12-09): no single local judge passed (gemma4:12b precision 0.83, gpt-oss:20b
     rejection 0.79, and the writer may not judge), so no pack could ever be `grounded`. When the judge is not
     proven alone, `models.pick` adds a second judge (`judge2`, never the writer): a reviewer issue is
     confirmed only when both confirm it, and a sentence is contradicted or supported only when both say so
     (`claims.agree`; a split verdict is `unsupported`). The pair is proven on its own numbers
     (`evals.pair_summary`: a false claim counts as rejected when either rejects it; claim precision over the
     sentences both flagged), with the same thresholds (`models.proven_pair`). Eval claims rows now keep the
     flagged sentence numbers (`flagged`); older rows are measured again. A check where the second judge gave
     no reply falls back to one judge and is never `grounded`. Config `judge2` forces a partner.
     *Per-claim evidence* (2026-12-09): the passages chosen for the whole question (5 × 900 chars) backed only
     3 of 14 primer claims. The claim-by-claim check now also gets one passage found for each claim's own
     words (`refs.for_claims`, at most 8 × 600 chars, ids after the question's, kept in `check.evidence`),
     and advice ("Use concrete numbers…", "If …, estimate…") is not fact-checked (`claims.facts`): no source
     can state an instruction, and the reviewers still read it. The eval keeps `claims.split` unchanged.
   - *Labels* (C8), strongest first: "source-backed: N of M claims cite a source", "checked by <models>"
     (", judge not proven" until the gate passes), "covers N of M key points", "open points", "you flagged
     this answer". "Verified" is no longer said for model agreement alone; older checks keep their words.
     Page, PDF, cards and notes show the missing points ("Also cover"), unconfirmed statements and sources.
   - *Report*: `study report` adds the source-backed share (target 0.70+), mean key-point coverage (0.95+),
     wrong and unconfirmed claim rates, the judge and whether it is proven, and the flags; the disputed target
     is now 0.10. `study status` prints a `checks:` line; `study doctor` rows for references and the judge.
22. **Your learning sites back the answers** (2026-11-24, `sites.py`, `cli_sites.py`). Developers learn from
    guide, blog and course sites whose pages are better references for many concepts (rollouts, incident
    response, observability) than Wikipedia. `study sites add URL --paths /guides/ --tier expert` lists one in
    `~/.agents/study/sites.json`; `study sites sync` reads its sitemap (robots.txt `Sitemap:` lines, one level
    of sitemap index), keeps pages under `paths` that robots.txt allows, and saves their main text
    (`<main>`/`<article>` without nav, header, footer, forms) under `~/.agents/study/sites/<host>/`. A page is
    fetched again only when its `lastmod` changes; at most 80 per site per sync, 0.5 s apart. A daily run with
    `refs_online` syncs sites not read for 7 days (40 pages at most). `refs.corpus` adds the saved pages whose
    title (full) or opening (half) holds the concept's words (score ≥ 0.5, best 3) as reference texts of the
    site's tier, outside the per-concept cache, offline too; `study sites match CONCEPT` shows them. Only
    public pages are read: a sign-in wall is too short and is dropped; a signed-in site needs its own adapter.
23. **The course you are taking sets some days** (2026-11-24, `praxistao.py`, `runner.course_pick`). A site
    of kind `praxistao` (`study sites add praxistao.com --kind praxistao`) reads your progress
    (`/progress/courses`: chapters done, last visited) with the sign-in token you save in the Keychain
    (service `workgraph-study-praxistao`, account `token`; sent only to the site's API, never written to disk),
    and saves every chapter of the courses you take into the site library. Chapter texts are public script
    modules named in the app's main bundle (`var e=`...`;export`), so a new file name means a changed chapter.
    `progress.json` records the chapter you are on per course (the last visited one, or the next one not done).
    At most every 2nd study day (after a revisit day) the pack's concept is that chapter ("Go programming:
    Hello World, Packages, and Modules"), source `course`, with the chapter text as its dated source; courses
    take turns; a chapter is never studied twice; an AI course goes to a role with the `ai` topic, else
    `backend`. Without the site or the token nothing changes (a missing token is logged with the command).
24. **A catalog of good, lesser-known sites by field; sites without a sitemap; sign-in from the browser**
    (2026-11-24, `sites-catalog.toml`, `sites_catalog.py`, `sites_discover.py`, `cookies.py`). The catalog
    lists 119 practitioner sites (blogs, course pages, engineering blogs at global scale), each tagged with
    fields (distributed-systems, databases, scale, llm, ml, performance, java, sre, system-design, interview,
    security, kubernetes, ...) and checked to return readable articles; `study sites catalog [--topic T]`
    shows them and `--add T ...|all` configures them, leaving sites you already set up as they are. Many of
    the best small sites publish no sitemap: when the sitemap lists fewer than 5 pages, the site's
    RSS/Atom feed (dated) and the same-site links on the home page and the chosen paths are read instead
    (tags, pagination and files dropped; a one-page site is its own article). Pages without a date are
    fetched again only after 30 days. A daily run syncs at most 8 due sites, longest-unsynced first.
    `study sites add URL --signin cookies [--profile EMAIL]` sends the site's sign-in cookies, read from
    your Chromium browser's cookie store on every sync (the profile that used them last; values decrypted
    with the "<Browser> Safe Storage" Keychain key and the system `openssl`), over https to that exact host only and never
    across a redirect; nothing is stored. When a session expires you sign in again in the browser and the
    next sync uses it; with no cookies the site is read as a public one and the log says to sign in.
    Tokens in local storage (an SPA's API) keep the §23 path: Keychain first, then the browser.
    A second pass the same day added 83 more (202 in all), checked the same way: distributed systems and
    global scale (MIT 6.824 notes, napkin math, PACELC, Raft), LLM serving (vLLM, kipply, Baseten), streaming
    (Confluent, Redpanda, WarpStream), networking (APNIC, HPBN, Systems Approach) and a new `lld` topic.
    A third pass on 2026-11-25 added 103 (305 in all), aimed at the thin fields: every `[[field]]` now has
    at least 8 sites (lld 9, devops 12, kubernetes 13, agents 14, frontend 16, security 18), so one quiet
    blog no longer leaves a concept with nothing to read. A site was kept only when real articles came back
    as readable text, not merely long text: sites whose listing held archives, translated copies or a
    single index page, or whose article markup gave under 1,500 characters, were left out. New rows sit
    after the older ones, so among sites that fit a concept equally the proven ones are still read first.
25. **A new concept every day even when runs keep stopping** (2026-11-24, `runner.carried_over`,
    `sites.sync`, `cli._RuntimeChat`). From 20 to 24 November no new pack was written: a full pack needs
    30-50 minutes of model time, and every run stopped part-way (battery, a model server that timed out
    while starting, a site sync that spent an hour on DNS errors while the Mac was offline), so the same
    pack was resumed for days. Now (a) an unfinished pack carries the day it was started; resumed on a
    later day it is finished with the answers it has, at least 3, and the next day picks a new concept;
    (b) the daily site sync stops when two hosts in a row do not resolve (offline) and starts no new site
    after 5 minutes, and a site that could not be reached is not marked synced, so it stays due; (c) a
    model call that fails because the server is starting or restarting a model (HTTP 500/502/503/504,
    connection refused) is tried again after 15 s and 60 s; a call that ran into its 15-minute timeout is not.

26. **Every concept reads the catalog on demand, follows what experts cite, and draws more kinds of
    pictures** (2026-11-24, `sites_lookup.py`, `diagram_shapes.py`, `generate.outline`). The 202 catalog
    sites were used only after `--add`, and syncing all of them in full would take hours for pages no
    concept needs. Now, with `--refs on` and `study config --sites-catalog on` (the default), each concept
    is put into fields by the `[[field]]` words in `sites-catalog.toml` (concept words count twice the
    role focus); up to 12 catalog sites of those fields are considered, their page lists (sitemap, else
    feed and index links) are kept for 14 days (`sites/listings/`, at most 8 new lists per concept), and
    lists kept from earlier days are searched whatever their field. Pages whose address holds at least half
    of the concept's words are fetched, best first, at most 2 per site and 8 per concept, robots.txt
    respected, and saved in the library like a synced site's, with their links to other sites. When fewer
    than 3 saved pages fit, those links are followed: a page on a new site whose address or link text names
    the concept is read (at most 4, one per site, social/video/shop hosts and Wikipedia skipped), saved with
    trust `reference`, and the site is recorded (`via: linked`, the citing page) so `study sites list`
    shows it as a candidate to add for good. A concept is looked up again only after 14 days; an offline
    or time-limited (150 s) lookup is not marked done. The concept's passages now also reach the outline,
    so key points, the main diagram, the comparison and up to 2 extra `visuals` are grounded on the same
    sources as the answers. Pictures gained five shapes besides flow, sequence, table and class: `state`
    and `tree` (drawn by the flow layout), `layers`, `timeline` and `chart` (horizontal bars, a log scale
    said under the bars when values span more than 100x), each also as Mermaid (`stateDiagram-v2`,
    `flowchart TD`, `timeline`) or a Markdown table in the notes, and as text steps on narrow screens.
    `study sites lookup CONCEPT [--force]` runs a lookup by hand.
27. **The daily run repairs itself** (2026-11-24, `heal.py`, `cli_heal.py`). From 20 to 23 November the
    Mac was awake, yet no pack was written: the scheduler only repairs failures it sees in a job's own
    output, and the pack writer runs detached, so its errors (a model server that timed out while
    starting) only set `last_error` and the next tick waited 30 minutes, every time. Now each scheduled
    tick, before it starts the writer, checks the local model runtime and starts it with the scheduler's
    allow-listed `start-ollama` repair (waiting up to 30 s for it to listen); a failed run caused by the
    runtime is retried after 5 minutes, any other after 30. A writer the tick started (pid recorded in
    `logs/writer.pid`) that holds the writer lock but wrote nothing to its log for 40 minutes is stopped
    and resumes from its saved progress; a run started in a terminal is never stopped. The second failed
    run of a study day makes the next one lean (3 questions, no primer, one revision) so the day still
    gets a pack; the third failure on one concept writes the same concept again from scratch, once
    (its saved outline and answers dropped, its role kept); a concept is never skipped, later failures
    keep being retried. The `study-lock` job (every 5 minutes) is also a watchdog: when the study job is
    missing from the schedule or disabled it is put back, and when it has not started for 30 minutes
    (outside quiet hours, not paused) its tick runs from the lock job; a job removed with
    `study schedule remove` stays removed, and nothing is added where study scheduling was never set up.
    The dispatcher's log lines now carry the time, so a day with no runs can be dated. When repairs have run out (3 failures in a day) one
    notification a day says what is wrong and the scheduler's remedy text for it. Every repair is a line
    in `~/.agents/study/heal.jsonl`; `study heal` shows them and today's plan. Nothing edits code or the
    developer's config.

28. **Understand it first: a two-minute core that is checked, not hoped for** (2026-11-26,
    `understand.py`). The 2026-11-24 note (distributed KV caching) could not be followed and nothing
    stuck the next day. The causes: the outline's structured-output schema listed only `title` and
    `questions`, and Ollama lets a model write only the fields a schema lists. Because of that, every
    pack from 2026-11-22 on had an empty summary, empty key points, no diagram and no comparison.
    What was left was a 500-word primer full of numbers. Now:
    - `OUTLINE_SCHEMA` lists and requires every field the pack reads (a test stops a field from being
      left out again). Renderers never print an empty heading.
    - Every pack opens with "Understand it first" (notes, page, first card, large-print PDF). It has
      the big idea in one plain sentence; the story (problem, obvious fix, why it breaks, the idea),
      so the learner can rebuild the concept instead of recalling it; one picture and where that
      picture stops being true; exactly 3 things to keep, each a cause and its effect; and one "explain
      it back" question that asks why.
    - A deterministic gate (`understand.problems`) checks it. It looks for missing fields, sentences over
      25 words, keep items that are not full cause-and-effect sentences, abbreviations not spelled out,
      more than 2 numbers, and numbers the checked primer does not give. The core is cut from the primer,
      which the panel has already checked, and it adds no facts. The writer gets one retry that lists
      the broken rules. Abbreviations the source explains are spelled out by code (`spell_out`). Gaps
      are filled from the primer (`fallback`), and what still fails is stored in `understand.problems`.
    - The primer itself is shorter (300-450 words) and uses short sentences, terms explained where
      they first appear, and few numbers.
    - Older packs get their core without a full rewrite. `study understand [--day D] [-n N]` does it
      on demand. The background improve tick fills one pack per tick before it re-checks answers, and
      each pack is tried once; `--day` redoes one.

29. **No repeats, and no wrong drafts read as answers** (2026-11-26, `explained.py`, `check.failed`).
    - *Across days*: `explained.ledger` reads the packs on disk (oldest first; the first explanation
      wins). It holds each pack's concept, the primer's prerequisites and its glossary terms. Names of
      one building block share a key ("KV cache", "KV caches", "KV caching"). The writer is told what
      is already explained (outline, primer, answers). `explained.dedupe` then cuts any repeated
      prerequisite or glossary entry to one line, "explained on <day> (<pack>)", without relying on the
      model. Today's own concept is always explained in full. Whole concepts already avoid repeats
      through the curriculum and the similarity check (`curriculum.too_similar`).
    - *Inside a pack*: when the core is shown, the primer's "The problem" and "The idea" are left out
      (`understand.primer_text`). After that the primer opens with the building blocks, before the
      mental model and the questions. Answers are told that the pack's basics were already read.
    - *Answers that failed checking*: the daily run now rewrites a still-wrong answer from scratch once
      (`Panel.rewrite`; `lean()` turns it off). Before, only background improvement did. An answer whose
      errors are still open is never shown as the answer. The notes, page, cards and large-print PDF
      first list what the check found wrong, and hide the unchecked TL;DR. The draft is collapsed in the
      note and page as "Draft that failed checking" and is not shown on cards or in the PDF.
      Background improvement keeps working on these answers first until a re-check passes.
    - *Repairing them, not only hiding them*: background repair never reached a failed answer. Model work
      runs only in the model hours (ADR-0087), the scheduled tick skipped everything in quiet hours, writing
      the daily pack filled the short gap before quiet hours began, and evening ticks ran on battery or went to model eval first. Now
      a failed answer (still disputed, or flagged by the learner) is repaired first: before model eval, the
      two-minute core and news, for up to `REPAIR_MINUTES` (25) per run. Its own job, `study-repair`
      (`study repair --scheduled`, installed by `study schedule install`), runs every 30 minutes with
      `models=True`, so only inside the model hours (Mon-Fri 09:00-17:30 by default), quiet hours included,
      and never shows anything (ADR-0087: quiet hours hold notifications, not models). It also starts on
      `wake` and `login`, so it resumes right after sleep or a restart; a wake outside the hours waits
      for them. It uses only models installed in the local runtime (no cloud tags), and starts that runtime
      first when a restart left it stopped (`heal.before_write`). It takes the same
      power rule as writing a pack (`can_write`: mains, or battery at or above `battery_floor`). A disputed
      answer from an older check pipeline now ranks as disputed (1), not as old (3). `study improve
      --failed` repairs every failed answer by hand.
    - *Hard concepts first, once*: the primer is written after the outline, so it now gets the day's
      questions and key points (`generate.covers`). Its Prerequisites and Glossary must explain every main
      or difficult concept they need, so no answer introduces one unexplained; the answers build on them,
      and the ledger above cuts anything an earlier day already explained.
30. **Questions make you think, at the concept's own level** (2026-11-26, `questions.py`,
    `generate._gate_questions`, `reader.THINK_FIRST`). Real packs still asked recall questions ("What are the
    three mandatory elements of a Go executable file?", "What are the main components of an ATM system?"),
    and a Go "hello world" chapter jumped to staff-level questions about binary size in microservices. No
    attempt had ever been logged, so nothing was practised and every answer was only read.
    - *Depth*: the outline names the concept's depth (fundamentals, core, advanced). A basics day is always
      fundamentals; a missing or unknown answer falls back to the concept name ("hello world", "basics",
      "introduction", ...), else advanced. Fundamentals asks only basic and intermediate questions, core up
      to senior, advanced up to staff, ordered simplest first.
    - *A deterministic gate* (`questions.problems`): a question above the depth, or a second recall question
      (a definition, a list, "describe the components" with no scenario in it), fails. The failing
      questions alone go back to the writer once with the reasons; what still fails is fixed without a
      model (`questions.settle`): recall questions are dropped first while three questions remain, then
      over-level ones, else the level is lowered.
    - *Think first in the PDF*: a PDF cannot hide text, so each question (and each spaced review) ends its
      page with "say your answer out loud before you turn the page", and the answer starts on the next page
      with the question repeated. Trying before reading (and correcting a wrong guess) is what makes the
      idea stay; card numbers are unchanged.

31. **Rebuild it from memory, on the laptop and on github.com** (2026-11-26, `revise.py`, `notes_out.THINK_FIRST`).
    The learner reads on the laptop and on github.com on the phone, and wants concepts to stay until the
    next interview round without preparing again. Reading a concept again only feels like knowing it.
    - *`REVISE.md`* in the notes folder, written with `MAP.md` on every run and by `study coverage --write`
      (no model): every concept with a "Understand it first" core, newest first. Each shows its "explain it
      back" question (else "Why does X exist, and what breaks without it?"), then a folded *Hint* (the
      problem the concept solves) and a folded *Check your answer* (big idea, the four-step story, the
      three things to keep, a link to the day's note). Linked from the notes `README.md`.
    - *The daily note asks first*: each checked question says "Answer it out loud first", and the TL;DR
      moved inside the folded answer, because a TL;DR above the fold gave the answer away.

32. **The notes repo's front page links the day's study** (2026-11-26, `notes_out.front_page`,
    `notes.front_page`). On github.com the repo's front page is its root `README.md`, often the learner's own
    document with no link to `daily-study/`, so today's note and `REVISE.md` were buried among other files on
    a phone. Each write-back keeps a one-line block at the top of the notes folder's `README.md`, between
    `<!-- workgraph-study:start ... -->` and `<!-- workgraph-study:end -->`: today's note, Rebuild it from
    memory, all notes. Only the text between the markers changes; a start marker without an end leaves the
    file alone. Committed with the day's note. On by default; `"notes": {"front_page": false}` turns it off.

33. **Browser history becomes recall, not more reading** (2026-11-26, `history.py`, `history_jobs.py`,
    `history_recall.py`, `study history on|off|profiles|sync|show|recall|forget`). Developers read a lot of
    prep material and answer almost none of it from memory; the browser already records what was read. Off by
    default; `study history on --profile <email or folder>` picks the Chromium profiles (Chrome, Brave, Edge,
    Arc, Chromium), `--deny HOST` excludes hosts. Once a day (scheduled tick, no model) a copy of the profile's
    `History` database is read from the last cursor; only visits the developer opened count (link, typed,
    bookmark, address bar, keyword; not reloads, sub-frames or restored tabs). Only five kinds are kept, in
    `~/.agents/study/history/` (folder 0700, files 0600), for good, because browsers keep about 90 days:
    *read* (an article page on a learning host: configured sites, the catalog, sites read on demand),
    *leetcode* (one row per problem), *video* (a prep-topic title), *job* (an applicant-tracking or LinkedIn job
    page: company, role, applied when an apply or thank-you step was opened; one row per job) and searches
    that ask about a concept ("X vs Y", "why does", "what is") with a study-topic word. Everything else, mail,
    banking, sign-in pages, employer tools and plain searches, is never written. A tab reopened every day is one
    row with its days. *Recall*: in the background loop (after repair and the two-minute core, model hours), a
    local model writes two "explain it back" questions for each article read in the last 14 days, from the
    page text only (the saved site copy, else the public page, fetched only with `refs_online`); a word-overlap
    gate (60% of the answer's content words in the page) drops answers the page does not support. They go to
    the `deck:history-reads` spaced-review deck, due the next day. *DSA*: problems opened but with no accepted
    submission join `career coding next` as "finish" items. `study history forget` deletes the folder.

34. **Interview targets and readiness per round** (2026-11-26, `targets.py`, `readiness.py`, `study target
    add|list|remove|plan`, `study readiness`; mock kinds `lld`, `ai`, `fde`, `scenario`; roles `dsa`,
    `scenario`). Preparation should follow the loop the developer actually faces. A target is a company, a
    role, its rounds (`dsa, lld, hld, ai, fde, scenario, behavioural, agentic`, guessed from the role words when
    not given) and an interview date; targets come from `study target add`, from `career jobs` at screen or
    loop (due date = interview) and, as undated suggestions, from jobs applied to in browser history. The
    active target (the soonest dated within 45 days, else the newest undated manual or pipeline one) puts its
    rounds' study roles in the rotation and makes them priority roles (every other day) until its date.
    `study target plan` lists each day up to the date: a focus role, two timed DSA problems when DSA is a
    round, a mock every other day rotating over the rounds that have one, spaced review; the last two days are
    review and a mock of the weakest round only. `study readiness` gives one line per round from answers only,
    never from reading: recall (share of its questions at Leitner box 2 or more, decks count for every round),
    graded answers and `career mock` scores of the last 30 days, and for DSA the `career coding` level;
    `ready` needs recall >= 0.6 and a mock >= 7, `close` recall >= 0.3 or a score >= 5.5, a round with no
    attempts says `no evidence` and the command to start with. `career mock` gains rubrics for low-level
    design, AI engineering design, forward-deployed customer scenarios and production-judgement scenarios,
    with questions from the matching study role's curriculum.

### 35. Practice before reading, honest history, postings (2026-11-27)

- **History.** Tabs opened together from a bookmark folder (5+ bookmark opens within 3 s each) were opened, not
  read: they never count as reading or watching (`bulk_opened`). Problem pages the profile knows without a visit
  (synced from another device, or past the browser's 90 days) are kept. `study history rebuild` re-reads what the
  browser still has with today's rules; older rows stay.
- **One task a day.** `readiness.next_task` picks the weakest round of the active target; `study practice` prints
  it and the daily notification says it before the concept. `practice_days` shows days with a graded answer.
  Behavioural and scenario readiness count confirmed incident stories and drill scores (ADR-0081 §7).
- **Postings.** `study target jd COMPANY [--apply]` reads the job posting (Lever, Ashby, Greenhouse JSON APIs, else
  the public page), lists the skills it names and adds the rounds they point to. No model.

### 36. One daily session (2026-11-27)

`study session` runs the four steps that move readiness, in order, each skippable: one due recall question
(3 min), a DSA problem planned out loud then solved on a timer (10 min), one mock question of the weakest round
with one dig (8 min), and an incident story (4 min: drill a confirmed one, else write your part of a draft).
`--plan` only prints the steps; each finished session is a line in `sessions.jsonl`.

### 37. Foundation, intermediate, expert; history from everything the browser knows (2026-11-27)

- **Ladder** (`ladder.py`). Each study role climbs three tiers: question level basic -> foundation,
  intermediate -> intermediate, senior/staff -> expert. A tier is mastered with graded answers >= 7 on two
  different days, and the latest answer there not below 4 (a recent miss reopens it). Reading and deck answers
  never count. A role's tier is its lowest tier not mastered, derived from `quiz-log.jsonl` on every call (no
  state, no migration). The day's pack for a role is written no deeper than its tier (foundation ->
  `fundamentals` concept, questions up to intermediate; intermediate -> `core`; expert -> no cap); `study today`
  serves a pack's new questions in tier order. `study ladder` and `study readiness` show the tier. A new learner
  starts every role at foundation; `study config --ladder off` restores the old uncapped packs.
- **Stories climb too** (ADR-0081 §7). A story drill's follow-ups come from its tier's bank: foundation (the
  system, normal vs broken, your part vs others'), intermediate (the mechanism, ruled-out ideas, how the part
  someone else fixed works, proof of the fix), expert (10x load, trade-offs, prevention cost, the first 15
  minutes next time). A checklist score >= 7 moves the story up a tier, < 4 down.
- **History.** Pages the profile knows without a visit row (older than the browser's 90 days of visits, or
  synced from another device) are read for every site, not only problem pages; Google AMP links are unwrapped
  to the real page. Interview-prep sites (`PREP_HOSTS`) count every article; general sites (`GENERAL_HOSTS`:
  Medium, Stack Overflow, GitHub, ...) count an article only when its title names a study topic. Problem pages
  of other judges (Codeforces, GeeksforGeeks, workat.tech, HackerRank, ...) are kind `problem`. AI chat titles
  (ChatGPT, Claude, Gemini, Perplexity) become questions in `searches` (source `chat`) when they name a prep
  word or two study-field words; a title longer than 12 words or 90 characters is a pasted message (private)
  and is never kept. `study history explain` shows per site what is kept and dropped and why (read-only);
  `study history import TAKEOUT` merges a Google Takeout Chrome export (years of history) without moving the
  live sync cursors.

### 38. Bookmarks: every bookmark read and practised

Years of bookmarks were used only to *find sites* (`sites_auto`, six hosts a week, article blogs only): the
problem sites people bookmark most (LeetCode, workat.tech, GeeksforGeeks) were rejected as "no readable article",
and the bookmarked pages, folder names and titles were never read. Now:

- **Stock-take** (`bookmarks.py`, `study bookmarks scan`). Every bookmark of the chosen profiles (the history
  profiles, else all Chromium profiles) is one row per cleaned URL (import duplicates collapse, AMP unwrapped)
  with its folders, date and filing position. Each gets a **type** (problem, editorial, problem list, company
  questions, interview experience, discussion, course, tutorial, article, video, repo, doc, job, download,
  profile, home, search, other), a **route** (study, career, skip; download sites are never fetched), a
  **round** and a ladder **tier** from the page's own words (a folder's "Hard" is not the page's level), a
  **priority** from its folders ("Very Important", "Must" = 2; "Interview Preparation" = 1) and a **company**
  only from strong signals (a company page, a company tag, an interview story; a "<x>-interview-questions" slug
  counts only when a strong signal or job ad names the same company). Rescans mark new and removed bookmarks; a
  scan that finds no browser file changes nothing. `study bookmarks explain URL` shows why.
- **Read every study page** (`bookmarks_read.py`, `bookmarks_readers.py`). Most important first, each page
  is read with its site's reader: LeetCode problems (statement, difficulty, tags, similar problems) and posts
  through its public GraphQL API; GeeksforGeeks practice through the page data (difficulty, topic and company
  tags); GitHub through the README or file; Stack Exchange through its public API; workat.tech problems through
  their editorials, and pages it moved (`MOVES`) at their new address; Medium through the author's feed; Google
  Docs/Sheets/Slides through export (your Google sign-in sent to docs.google.com only); videos through `yt-dlp`
  subtitles when installed; any other page as main text. A read page is saved in the site library with
  `bookmarked: true`, type, round, ladder tier, folders and site facts; `sites.matching` ranks it 1.25x. A
  failure keeps a reason (gone, signin, blocked, scripts, short, network, video, premium) and is retried after
  a per-reason delay; a gone page is looked for on its site (same slug words) and the moved page is read.
- **Whole sites** (`bookmarks_sites.py`). A site with at least 5 study bookmarks is read whole or by section:
  every first path segment holding 2+ bookmarks is a section (account, contest, hiring, year and locale
  segments never are); mostly root-level slugs mean the whole site. It becomes a learning site
  (`source: bookmarks-sections`) with `seeds` (the bookmarked pages, listed even without a sitemap) and a
  `budget` of pages per sync (40 + 10 per bookmark, at most 400). A site you added only gains sections. A site
  whose pages backed no answer for 60 days gets half its budget (never below 20).
- **Practice** (`bookmarks_assets.py`). Problems (with the judge's similar problems), a company bank (shown by
  `study target`), a reading path (priority, then foundation -> intermediate -> expert, then filing order),
  two pages and one problem a day (`study bookmarks today`, a step in `study session`), recall cards checked
  against the page text (deck `bookmarks`, level from the tier), and recent job ads routed to the history's job
  rows.
- **Daily** (`bookmarks_daily.py`, `--bookmarks on` by default). The scan, job routing and sections run once a
  day; every scheduled run reads a slice (10 pages, at most 300 a day, 90 s) and syncs one due site, so a
  backlog of thousands clears in about a week. `study bookmarks coverage` shows per site: bookmarked, read,
  why not, offered, saved, answers backed, cards, problems.

### 39. Every bookmarked website indexed like a repository (2026-11-27)

§38 reads bookmarked *pages*. A bookmark of a site's home page ("this whole site is useful") was skipped, and a
site was read only in the sections you happened to bookmark. CodeGraph and Graphify show the better shape: parse
everything once into a graph, keep it fresh incrementally, and answer questions from it.

- **Store** (`siteindex_store.py`): one SQLite file per host, `~/.agents/study/siteindex/<host>/graph.db`
  (folder 0700): `pages`, `nodes`, `edges` (`contains`, `next`, `prereq`, `links`, `covers`, `asked_by`),
  `queue`, `meta`, and an FTS5 index. `topics.json` joins topics across sites.
- **Candidates** (`siteindex_crawl.candidates`): every host with a study bookmark *or a home-page bookmark*,
  except social, job, download, video, doc and local hosts. `bookmarks_sites.NOT_WHOLE` hosts (GitHub,
  LeetCode, Medium, Stack Overflow...) are page by page: the bookmarked pages and the pages under them,
  through §38's site readers.
- **Crawl**: seeds (bookmarks, home, well-known sections, sitemap), `robots.txt`, one GET at a time with a
  pause, a budget per site, `REFRESH_DAYS` and sitemap dates for re-reads. 429 stops the site for the run. A
  sign-in wall is stored as `signin`, never as content. A bookmarked page that is gone (404/410, or the host no
  longer exists) is read from the Internet Archive (`archived`).
- **Extract** (`siteindex_extract.py`): kind (course, lesson, tutorial, blog, post, interview, problem-list,
  problem, cheatsheet, roadmap, video, docs, page) from the address and the page's *own* title (never the site
  name), lesson order, next page, questions, cheatsheet rows (not header rows), difficulty (labelled only),
  topics (not from listing pages), company. Generic rules, no company names.
- **Map** (`siteindex_graph.finalize`): offerings per kind and section with entry pages, core topics (god
  nodes), clusters (union-find over co-occurring topics), courses with item counts.
- **Sign-in** (`siteindex_signin.py`): no password is ever handled. You sign in in your browser; the index sends
  that browser session to that site only (`sites.signed_fetch`). "Signed in" is judged from cookie *names* only.
  `study site signin` ranks sites where signing in unlocks more and can open them (`site_browser`).
  `site_account` (user config) is compared on this Mac with what a signed-in page shows (match / other /
  unknown); it is never sent or stored in an index.
- **Use**: `study site explore | path | explain | offers | status`, MCP tool `workgraph_site_explore`;
  cheatsheet rows and interview questions become cards in deck `sites` without a model; courses give the next
  lesson in order (`today`, `week`, `done`); problem lists give problems.
- **Public first** (`siteindex_signin.gate`, `public_verdict`; changed 2026-11-28 from "signed in first"): a
  site that only *offers* sign-in is indexed from its public pages, and so is a site whose session expired. It
  waits for sign-in or re-sign-in (`needs`, daily notification, `signin --auto`) only when the public crawl met
  pages behind sign-in: at least `WALL_MIN` (3) wall pages and `WALL_SHARE` (20%) of the pages tried. Under
  `PROBE_PAGES` (10) tried pages the verdict is unknown and the site is indexed public (that crawl is the probe).
  The verdict is refreshed after every crawl and shown by `study site offers <host>`. Why: on 2026-11-28, 12 of
  39 indexed sites were waiting, none with a single wall page; signing in gave nothing their public pages did not.
  A valid session is still used. `study site signin --signin <host>` makes a site always wait for sign-in (for
  example for progress that only shows signed in); `--public <host>` never waits; `--skip <host>` never indexes;
  `--undo <host>` goes back to public first. `study site index --any-signin` bypasses the gate.
- **Automation**: `study schedule install` adds the job `study-sites` (every 20 min, on wake and login, network
  only, no model): 6 sites x 10 pages per run, one slice per site per day, 2,000 pages a day, so every bookmarked
  site gets a first pass in about ten days. - **Schedule**: `_bookmarks_step` runs `siteindex_run.tick` (2 sites, 12 pages, 90 s, one slice per site per
  day, `PAGES_PER_DAY` 600) when `site_index` and `refs_online` are on. No model runs, so model hours do not apply.
- **Browsers**: Safari (`Bookmarks.plist`, needs Full Disk Access) and Firefox (`places.sqlite`, read-only)
  bookmarks are read beside the Chromium ones (`bookmarks_browsers.py`).

- **Sign-in in your own Google profile, and auto sign-in (§39.1, 2026-11-28)**:
  - `study site signin --open N` opens each site in a **new window of your everyday browser profile signed in
    as `site_account`** (`open -na <browser> --args --profile-directory=…`, profile found by email in
    `Local State`), where Google is already signed in, so "Continue with Google" is one click. The indexer
    already reads that profile's cookies.
  - `study site signin --auto [HOST]` (`siteindex_autosignin.py`) clicks for you: the site's "Continue with
    Google", then your account in Google's chooser, until the site's session cookie appears. It drives a
    separate workgraph Chrome profile (`<study>/siteindex/browser`) over the Chrome DevTools Protocol on
    `127.0.0.1` with a stdlib websocket (`_WS`), because Chrome refuses DevTools on the everyday profile and
    AppleScript/JXA does not work on managed Macs. That window needs Google signed in once (`--setup`, by the
    person): copying the everyday profile's cookies was tried and Chrome drops copied cookies on start.
    `cookies.stores` also reads that profile. Never types or reads a password; stops at a password, code or
    challenge (`needs-you`) and at Google's "share your name and email" screen unless `--allow-new`.

  - **Study profile** (`site_profile`, `study site profile <name>`): the browser profile study uses for sign-in,
    re-sign-in, auto sign-in and signed-in indexing, matched by name, folder or email. When it is a profile of
    workgraph's study Chrome, every window opens there (`--profile-directory`, no profile picker) and index runs
    start that Chrome hidden (`open -g -j`) when it is not running. Chrome encrypts that profile's cookies with a
    key workgraph cannot read (`v11`), so signed-in fetches take the site's cookies from the running study Chrome
    over DevTools (`live_cookies`, `Storage.getCookies`, localhost only).
  - **Signed in means the page says so**: a session cookie alone is not proof (dev.to and GitHub set one for
    signed-out visitors). Auto sign-in finishes only when the rendered page shows a sign-out link, a logged-in
    marker or your account, twice in a row; it then records the day, and the gate trusts that for 30 days over a
    cached signed-out home page.

  - **Not every site** (`site_noauto`, `study site signin --no-auto SITE | --allow-auto SITE`): sites the person
    never wants signed in to, or signed in to again, automatically (for example a professional network or a
    cloud console). A pattern with a dot matches the host and subdomains; one without matches a name part
    (`amazon` covers `aws.amazon.com`). They are still indexed with whatever session the person has.
  - **The learner's sign-in page** (`site_login`, `--login-page HOST URL`; built-in `LOGIN_PAGES`): some homes link
    only a recruiter or business login (HackerEarth links `app.hackerearth.com/recruiters/login/`; learners sign in
    at `www.hackerearth.com/login/`). Links matching recruit/employer/business/enterprise are never used.

- **Only helpful websites (§39.2, 2026-11-28)**: years of bookmarks include shopping, hosting, package registries,
  closed services and pages in other languages. Every list refresh also writes `review-not-helpful.txt`: sites
  that do not help with software or AI engineering, interview prep (SDE, FDE), computer science or engineering
  blogs. Rules flag only on evidence (known hosts, host patterns, off-topic title words with no software word,
  non-Latin titles); "no software word in the titles" is not evidence (it flagged Project Euler and cppreference).
  For the rest, two local models of different families vote, a few batches per `study-sites` run inside the model
  hours; a site counts only when both say remove (one model alone removed a well-known web blog). Link-list
  newsletters are borderline and kept. `site_review_remove` (default off; `study site review --auto on`) removes
  flagged sites on every refresh and logs them; `--undo HOST` and `# KEEP` lines are remembered and never
  proposed again.

- **Goal crawl (§39.3, 2026-11-29)**: the classic crawl orders pages by one fixed word list and stops at a page
  count, so two people with different goals got the same pages, and nobody could tell whether *all* relevant pages
  were found. With goals, the index reads a site for them: list widely (cheap), fetch narrowly (expensive), and
  measure coverage.
  - **Goal** (`siteindex_goal.py`): weighted topic phrases, wanted page kinds, level, excluded words. From
    `study site goal "TEXT" [--preset P] [--kind K] [--level L] [--exclude W]` (`goals.json`; text naming a preset
    or an alias such as "hld", "leetcode", "llm" brings that preset's topics as synonyms), the active interview
    target's rounds (curriculum concepts), feedback (`study site mark URL useful|not-useful`), and with
    `site_goal_crawl = "on"` and no other goal the study roles. `site_goal_crawl`: `auto` (default: only when a
    manual or target goal exists, so nothing changes for anyone without one), `on`, `off`.
  - **Scorer** (`siteindex_score.py`, `siteindex_terms.py`): two scores per URL, 0-1, with reasons: `content`
    (useful itself) and `hub` (leads to useful pages). Before fetching: link text, URL words (a sitemap URL's slug
    stands in for link text), parent relevance (a relevant page's next lesson and table-of-contents children
    inherit it), wanted kind, tag/section index pages; account, legal, other-language, AMP/print copies, date
    archives and late listing pages score low. After fetching: title, headings, body, kind, level, share of goal
    links. Fixed rules, no model, no network: the same page always gets the same score.
  - **Inventory** (`siteindex_inventory.py`): every URL seen (sitemap, links, tag pages, the site's feed) with its
    link text, section and estimate, fetched or not. Only URLs at `QUEUE_MIN` (0.3) or more are queued.
  - **Frontier** (`siteindex_frontier.py`): priority = estimate x section yield; a section stops after
    `SATURATE` (15) pages in a row that missed the goal; a site stops after an off-goal budget (a quarter of the
    classic budget, at least 30) or when every relevant listed URL is read; revisits every 21 days for relevant
    pages and 90 for others, doubling when unchanged and halving when changed. A goal change scores stored pages
    and listed URLs again from kept text (no refetch), rebuilds the queue and marks pages relevant to no goal
    `dormant` (kept, never deleted).
  - **Dedup** (`siteindex_dedup.py`): same-site `rel=canonical` to another URL, and a 64-bit simhash of the text
    (3 bits or fewer apart = the same page): the copy is stored as `duplicate` pointing to the original.
  - **Politeness**: `Crawl-delay` in robots.txt lengthens the pause (at most 30 s, both modes); public pages read
    before are asked for with `If-None-Match` / `If-Modified-Since` (`siteindex_http.py`; 304 keeps the copy).
  - **Measure**: `study site coverage` (per goal topic: pages and the best one; per site: relevant read,
    relevant still unread, recall estimate, saturated sections; gaps with bookmarked sites not indexed yet that
    name the topic), `study site why URL` (verdict and score breakdown), `study site rescore`,
    `study site explore --goal NAME|*`, MCP `workgraph_site_explore(goal=...)`.
  - **Optional model** (`site_goal_model`, default off; `siteindex_score_model.py`): one local model rates
    borderline pages (content 0.35-0.6) from titles and headings; it can move a score by at most 0.2, never
    removes a page and never overrides the person's marks; model hours apply (`make_runtime`).
  - Schema 2 adds `page_goal`, `sections`, `inventory` and goal columns on `pages`/`queue` in place to existing
    files; nothing is dropped.
- **Goal tree (§39.4, 2026-11-30)**: one sentence like "an offer from a product company: software engineering,
  AI engineering, interview preparation, FDE, CS, engineering blogs" is many goals at once, and a flat keyword list
  could not say which part was thin, matched pages only by shared words, and never looked past the bookmarks.
  - **Tree** (`siteindex_goaltree.py`, `siteindex_presets.py`): a plan with tracks (one preset or text each, a
    weight, a level, page-role targets per topic, a half-life for topics that age). From the plan's text (presets,
    aliases and groups it names: "interview preparation" = DSA + system design + LLD + behavioural), `--track
    PRESET[:WEIGHT]`, or a job description (`--from-jd FILE`: presets by signal-word hits). Stored as one
    `goals.json` row with `tracks`; each track is crawled, scored and measured as goal `<plan>/<track>`. New
    presets: `cs-fundamentals`, `behavioral`, `fde`, `ai-era`, `eng-blogs`, `career`.
  - **Quality and age** (`siteindex_quality.py`): words, code blocks, figures, sections, publish date and other
    sites cited, read once per page. Score x (0.9 + 0.2 x quality); thin pages (< 250 words, except problems,
    lists, cheatsheets, tables of contents, videos) lose 0.1 more; for a track with a half-life a page loses up to
    0.2 as it ages. `paper` is a page kind (arXiv, USENIX, ACM, OpenReview...).
  - **Coverage grid** (`siteindex_grid.py`): topic x role (learn, read, practice, recall, video) x level against
    the track's targets; a topic matches when its words are together in the title or one heading. Snapshots in
    `grid.json`. `study site grid`.
  - **Planner** (`siteindex_planner.py`, `siteindex_run_goal.py`): each run orders sites by weighted gap x the
    site's yield for that goal x relevant URLs still unread (never-read sites get half the largest gap), and boosts
    each goal's links by 0.6-1.4 with its gap.
  - **Semantic** (`siteindex_semantic.py`, `site_goal_semantic`, default off): a local embedding model's cosine
    between a page and the goal's topics moves the word score half way, at most +0.3 / -0.15, calibrated per model
    on your pages (50th/95th percentile); marks win; vectors kept so a goal change needs no model; model hours apply
    and outside them the last vectors are used.
  - **Sources** (`siteindex_sources.py`, `siteindex_seedpacks.py`): sites cited by 2 of your sites or 3 relevant
    pages (platforms and menu links excluded) are suggested, crawled only after `study site sources --approve`;
    seed packs of public sites per preset are opt-in (`--pack`). Pack sites and page-by-page sections read every
    page in scope (the off-goal budget still stops them). Feeds are read again weekly.
  - **Copies, route, checks** : the same article on two sites is counted once (`siteindex_xdup.py`, simhash bands,
    daily); `study site route` gives the next steps over all sites per topic (learn, read, practice, recall),
    tracks interleaved by weight x gap, done pages skipped; `study site eval` scores your marked pages blind and
    flags a fall in precision or recall > 0.1 (`eval.jsonl`); `study site weekly` / the weekly job write
    `weekly.md` (coverage vs a week ago, strong new pages, gaps, waiting sources, scorer check).
  - Additive: new columns (`quality`, `published`, `xcanon`) and tables (`cites`, `page_vec`); a goal without
    `tracks` reads as before; with no goal none of this runs.
- **Coverage that tells the truth (§39.5, 2026-11-30)**: on the developer's 2,023-page index the grid called
  case studies 58% covered when most "design WhatsApp / Splitwise" hits were one line in a list of 40 interview
  questions; every site read the same pages per run whatever its yield; and seed packs for thin tracks were
  never added because nothing said when they would help.
  - **Depth** (`siteindex_depth.py`): `focus` = topic in the title or first heading; `section` = a heading of a
    page that teaches; `mention` = one item of a collection (a home page, a listing kind, page 2+ or a date
    archive, a blog's root, or a list-like title - "Questions", "Top 10", "Best ... Courses" - with numbered or
    same-first-word peer headings). The grid and route count only focus/section; mentions are shown ("only
    named on N list pages"). A focus page with two solution-shaped headings (requirements, API, data model,
    high-level design, class diagram, deep dive...) counts to `read` as well as its kind's role.
  - **Pages per site by yield** (`siteindex_planner.page_factor`, `pages_for`): a run's pages x 0.5 + 2 x the
    site's smoothed relevant share (0.5-2.5); fewer than 5 pages read keeps the plain budget; nothing relevant
    left gets 0.5. `pages=0` stays 0.
  - **Packs for thin tracks** (`siteindex_sources.gap_packs`, `hint`): a track below 70% whose preset has a
    seed pack not in use is named in `site grid` and the weekly report; `study site sources --gaps` adds them.
    FDE pack gains solution-architecture and engineering-leadership sources (Azure Architecture Center, lethain.com); eng-blogs gains postmortem sources and the preset the words
    "outage, incident report".
  - **Blog posts** (`siteindex_extract.is_blog_host`): a long sectioned page on an engineering blog's own host is
    a `post` (read), not a `tutorial` (learn); other hosts unchanged. Old pages keep their kind until refetched.
- **A browser only for sign-in; incidents as STAR; new bookmarks first (§39.6, 2026-11-30)**: every index run
  started the study Chrome (a real, hidden app) up front; while it ran, macOS sent Dock and Spotlight launches
  of Chrome to it, so the developer saw only the study profile. The rule now: a visible window opens only when
  the person signs in.
  - **Headless, on demand** (`siteindex_headless.py`): `OnDemand.up` starts Chrome's own binary with
    `--headless=new` on the study profile the first time a page needs it (a JavaScript page, or a site whose
    session only the study profile holds: `live_cookies(start=)`); a public site starts nothing. macOS lists
    it as `BackgroundOnly` (no Dock icon, no menu bar). It reads the profile's sessions (verified: dev.to
    signed in). `close` stops it at the end of the run, only when the run started it. A skipped site is
    passed over before its session is read, so it never starts a browser. Chrome 158's new headless mode
    reports a plain `Chrome/158` version, so `is_headless` checks the process arguments; `setup`, `run_all`
    and `open_for_signin` close a headless browser first (`close_headless`) so the sign-in window is visible.
  - **Sign-in queue** (`siteindex_signin_queue.py`): waiting sites ranked by pages behind a wall that fit a
    goal (`inventory.est >= RELEVANT`), then all wall pages. `gate` records `expired` when a session stopped
    working; `after_crawl` also marks it when a signed crawl meets walls on most pages (>= `WALL_MIN`) and
    applies the public-first rule. The daily notification names the pages signing in would unlock and the
    expired sessions; `study site signin --queue` lists them. Background runs never open a window.
  - **Incidents as STAR** (`siteindex_star.py`, `study site incidents [--cards]`): a page is an incident report
    when its own title (site name removed) names an incident or outage and it has an incident section, or it
    has three incident sections including a timeline or root cause. Only headings of up to 6 words count, so
    list and product pages (whose headings are linked posts' titles) do not match. On the developer's
    240-site index the loose first rule matched 290 pages; this one matches the one real postmortem (go.dev
    eMudhra). Sections map to Situation / Task / Action / Result / Root cause by heading words; only full
    sentences from the page are used (no model). A complete outline becomes a `behavioral` card in deck `sites`.
  - **New bookmarks first** (`bookmarks_watch.py`, `siteindex_newmarks.py`): `scan` saves each bookmarks
    file's modification time; a scheduled run rescans when one changed (not Firefox `places.sqlite`, which
    changes on every visit). Bookmarks first seen in the last 7 days (not in the first scan) and not yet read
    put their sites first in the next index run, even a site that already ran today.
- **Goal gaps: word meanings, a high-scale track, thin topics first, incidents told as stories (§39.7,
  2026-11-30)**: measured on the developer's index against an "offer from a product company" goal.
  - **Word meanings** (`siteindex_senses.py`): a preset's topic may list words of another meaning and words of
    its own; a match is dropped when the text has the first and none of the second (scoring and the grid).
    "Leetcode: Palindrome Partitioning" no longer covers system-design *partitioning*; CI "integration tests"
    no longer cover FDE *integrations*. 18 grid matches dropped, all the wrong meaning; topics without an entry
    match exactly as before.
  - **High-scale track** (preset `high-scale`): tail and p99 latency, hot partitions and keys, backpressure,
    load shedding, consensus, CRDTs, LSM trees, idempotency, event sourcing...; named by "high scale",
    "low latency", "high throughput", "billions of"; seed pack of distributed-systems blogs. Cheat sheets were
    added to the system-design pack (every system-design topic lacked its `recall` page).
  - **Thin topics first** (`siteindex_thin.py`): the coverage grid's incomplete topics, and a role most of a
    track's topics lack, lift the queued links that name them (link text or the URL's last part) to their
    estimate + 0.3 at each site's start and when queued. Big sites had 1,600+ links at about the same
    priority, so the pages a gap needed waited behind them.
  - **Incidents told as stories** (`siteindex_star.is_story`): a debugging story ("The initial investigation",
    "The eventual fix") with 8+ incident words of 4+ kinds, told as "we", is an incident; buyer's guides and
    launch posts never are; the outline stops at "related articles" and skips contents lists. Real incidents
    found: 3 of 3 correct (one vendor guide the old rule took is now out). The developer's own incidents
    already become STAR stories in `career stories` (ADR-0081).
- **Offer gaps: packs pulled by their track, a short queue, off-track pages, shared practice, paired stories
  (§39.8, 2026-11-30)**: five gaps the coverage grid showed for an "offer" goal of 13 tracks.
  - **Pack sites pulled by their track** (`siteindex_planner.pack_value`, `PACK_PULL`): a never-read seed-pack
    site was worth the same `NEW_SITE` share as any of ~1,700 candidate sites, so with two sites per run 6 of 7
    high-scale pack sites were never read (track at 19%). Until it has given `YIELD_MIN_PAGES` pages, a pack
    site is now worth at least its tracks' gaps; then its own yield decides. Candidate rows carry `packs`. Pack
    sites the developer skipped are listed by `study site sources` (never overridden).
  - **A short queue** (`siteindex_frontier.refill`, `trim`, `QUEUE_CAP` 300): sitemaps left 2,000+ URLs queued
    on sites with ~25 pages read. Every queued URL is also in the inventory, so each start keeps the best 300
    (thin topics' links lifted first) and refills from the inventory as the queue drains; only rows the
    inventory can bring back are trimmed, bookmarks and the home page always stay.
  - **Off-track pages** (`siteindex_offtrack.py`): a title naming another job (data analyst, product
    manager...) or a salary page keeps 40% of its score, unless the goal names that role or pay. Seen:
    "Data Analyst Behavioral Interview Questions" filled *STAR method*, a Blind salary table filled *solution
    architecture*. "Partition Numbers" (maths) no longer covers *partitioning*. `siteindex_goal.RULES` is part
    of the goals' version, so a scoring-rule change re-scores every index offline, like a goal change.
  - **Shared practice** (`siteindex_pool.py`, preset keys `practice_pool`, `katas`): a principle is rarely the
    title of a practice problem, so LLD's SOLID, UML and clean code stayed at practice 0/2. The track's
    machine-coding problem pages and every `career kata` whose tests passed now count as practice for all its
    topics; the grid shows where the count came from and suggests the next kata.
  - **Your stories paired with postmortems** (`siteindex_star_pair.py`, `study site incidents --pair`): fixed
    failure patterns (hot key, retry storm, cache stampede, silent wrong result...) pair each `career stories`
    story with the public incidents of the same kind. Story text never goes into cards.
- **The index backs the daily answers; coverage counts what Porter stems (§39.9, 2026-11-30)**:
  - **Coverage false gaps** (`siteindex_coverage._about`): coverage matched topics with FTS5 prefix queries
    built from workgraph's stems (`"dynamic"*`, `"performanc"*`, `"operat"*`), but the index stores Porter
    stems (`dynam`, `perform`, `oper`), so those never matched. On the developer's index it reported 15 gaps
    where 7 were real (dynamic programming, operating systems, performance had 43, 15 and 75 pages). Topics now
    match in Python with the scorer's own `terms.match` and `senses.fits` over title and headings (word
    meanings now apply to coverage too); one query per site, about 2.5 s instead of minutes.
  - **Index pages ground the answers** (`siteindex_ground.pages_for`, called by `refs.with_sites`): answers,
    primer, key points and diagrams were grounded on the learning-site library and Wikipedia only, so the
    thousands of goal-scored pages from the developer's own bookmarked sites never reached them. Up to
    `GROUND_K` 2 index pages per concept now join the sources: the concept's words in title or headings and at
    least half in the title, relevant to a goal, not a listing or stub, one per site. Only public pages
    (`signed=0`): the notes are committed and may be pushed, so text from behind a sign-in never reaches
    them. Config `site_ground` (default on) turns it off.
  - `study site goal list|ls|show` lists the goals; before, it made a goal named "list".
- **No automated clicks on Google's sign-in (§39.1 update, 2027-01-02)**: automatic sign-in drove Google's
  account chooser from the hidden (headless) study browser, which looks to Google like a second browser using your
  session and brings suspicious sign-in alerts. Now `signin --auto` and the job only check whether a site's session
  still works; for the rest the site's page opens in the visible study window and you click. The hidden browser
  cannot reach Google's sign-in servers at all (`headless.GOOGLE_SIGNIN`). `study site signin --google auto`
  (`site_google_auto`, default off) brings the clicks back, in a visible window only. We do not disguise the browser.
  Later the same day, two more ways your Google session left your own browser were closed: the hidden browser now
  reaches no `google.com` or `youtube.com` host (a reCAPTCHA or video frame in an article got the session too), and
  with `site_google_auto` off no background job sends Google cookies from a script. YouTube subscriptions stay as last
  read until `study talks subscriptions --refresh`; a talk behind YouTube's bot check and a private Google Doc are not
  read. `signin --auto` also goes on in the tab it left open instead of opening one more.
  Three more the same afternoon: the cookies read from the study browser for a site never include Google's own
  (`cookies.google_host`: `cloud.google.com` would have got the `.google.com` session); the hidden browser does not
  reach your country's Google (`google.co.in`) either; and no page is read in the visible window you sign in with,
  where nothing blocks Google. While that window is open (30 minutes at most) JavaScript pages are read as plain
  downloads.
- **Two browsers, one rule book (§39.1 update 2, 2027-01-02)**: one Chrome did two jobs on the study profile: workgraph
  drove it over DevTools and you typed your Google sign-in into it, and the Google rules were written in four modules.
  Now the roles are apart. The *hidden* browser is driven and cannot reach Google; the *sign-in window*
  (`siteindex/signin_window.py`) is an ordinary Chrome with no DevTools port, so "Continue with Google" there is you in
  Chrome. They use the profile one at a time (Chrome's `SingletonLock` says which one has it). `signin --auto` first looks
  in the hidden browser which sessions still work, then opens the rest in the window; running it again opens no second
  tab. The watcher knows you are done from cookie *names* on disk and the macOS window list.
  `core/google.py` holds the three rules, each enforced where it cannot be skipped: every browser with a DevTools port
  gets `browser_flags` and `Cdp` refuses Google tabs; the sign-in window is never driven; `cookies.for_host` gives no
  Google cookies without `google=True` (three known callers, held by a test). The talks job unsubscribes only with
  `--google auto`. That opt-in still works as before, default off. Google can still ask you to confirm a first sign-in in
  a new profile; that one is you.
- **One profile for indexing (2027-01-02)**: with a profile chosen (`study site profile NAME`) website indexing reads
  sessions from that profile only (`signin.scope`): cookie names, IndexedDB, cookies sent to a site and the sign-in
  advice. Before, a session in any personal or work profile counted. A chosen profile that is gone gives no session.
  None chosen: every profile, as before; a learning site with its own `browser_profile` keeps it. A session that cannot be
  read right now (the sign-in window has the profile) means public pages for that run, not "expired". The session check
  also knows an account menu with no sign-in control as signed in (thita.ai shows neither a sign-out link nor an email).
- **Status from kept counts (2027-01-02)**: `site status` ran schema statements on all 1,313 indexes and then read every
  one again for the per-day table. Both now read only and keep each site's counts in `plan_cache` until its index or the
  counting code changes.
- Outcomes counted as failures (2027-01-02): a blocked guess with no copy anywhere, a short tag
  list and a short source file are `empty` at once; installers and archives are out of scope; HTTP
  405 and Fastly's "Client Challenge" are `blocked`; a browser page with less text than the
  download never replaces it.
- **Empty topics pull the sites that list them (§39.10, 2026-11-30)**: after §39.9 the developer's real gaps
  were 7 topics (high-scale: billion requests, load shedding, CRDTs, thundering herd, fan-out on write, write
  amplification; fde: rapid prototyping), yet every one was already *listed, unread* in the inventory of a
  site being indexed (arpitbhayani.me, algomaster.io, designgurus.io, lldcoding.com, master.dev...). The
  planner pulled a site by its track's gap or its seed packs only, and the thin lift (§39.7) reorders links
  inside a site only once that site runs, so with ~1,700 candidates and 2 sites per run those pages waited.
  `siteindex_thin.empty` now lists the goal topics no read page covers in any role, and
  `siteindex_planner.topic_value` makes a site whose unread links name them (`thin.named`, same last-URL-part
  and word-meaning rules as the lift) worth at least the gaps of those topics' tracks, plus `TOPIC_STEP` per
  extra topic. The run log says `site plan: empty topics first: host (topics)`. A topic with a page is no
  longer empty, so the pull ends by itself. ~7 s for 1,688 candidates.
  - **Empty also means a coverage gap** (`siteindex_coverage.uncovered`): the grid counts a 2-of-3-word title
    hit ("LLMs can read & **write** ... cuts Autoresearch **out** of ..." for *fan-out on write*), so a topic
    `site coverage` lists as a gap could still look covered. `thin.empty` and `thin.from_grid` now take the
    coverage gaps too; for an empty topic a link naming most of a 3+ word phrase is enough (`EMPTY_FIT`),
    while topics with pages keep the full match.
  - **Closed compounds** (`siteindex_terms.COMPOUND`): `fanout`, `ratelimiter`, `hotkeys`... read as their
    open words, so `/learn/.../fanout` names *fan-out*. `siteindex_goal.RULES` 3 re-scores every index.
  - Live result (2026-11-30, 10 + 4 site runs, ~330 pages): high-scale 21 -> 28 of 28 topics, fde 10 -> 11
    of 11; coverage shows no gap. *Fan-out on write* is held only by a weak page (fan-out and write in
    separate headings): its two dedicated pages are behind algomaster's sign-in and a JavaScript shell that
    de-duplication took for another page.
  - Not changed: requiring every word of a 3-word topic in the grid would drop false hits ("Codecademy Blog
    - Page 2" for *AI pair programming*) but also real ones where stems differ ("LLM Evaluation: Methods,
    Metrics & Tools"); left for a separate decision.
- **A templated site's lessons are not one page (§39.11, 2026-11-30)**: systemdesignschool.io sends each
  lesson as a JavaScript shell; the HTML holds only the shared course sidebar and the title, so the text
  fingerprints of different lessons (*celebrity problem and hybrid fan-out*, *Kafka exercise*, *message
  queue*...) were 2-4 bits apart (threshold 3) and 8 of them were kept as duplicates of one page.
  `siteindex_dedup.twin` now also needs the titles to agree (`same_title`: one title's words all in the
  other's; an empty title cannot tell), which mirrors, print copies and the same post under two categories
  still do. Because the crawl never re-queues a URL that has a page row, `dedup.release` deletes the old
  `duplicate` marker rows once per index (meta `dedup_rule` < `RULE` = 2, in `Frontier.start`); the inventory
  queues them again and today's rule re-checks them (canonical copies are simply marked again). Live: 8
  released and re-read, 0 duplicates, the fan-out lesson kept. Other indexes re-check their duplicates once
  on their next run (a few hundred reads in all).
- **Fast, precise page lookup; blogs checked; pack pages kept; jobs survive a reinstall (§39.12,
  2026-12-01)**: `sites.matching` (the lookup behind daily answers, `refs.with_sites`, `sites_lookup`) read
  all ~5,400 saved pages (~100 MB) per concept: 21 s each, and "Design a parking lot" matched "A lot more
  to come" on the common words *design* and *lot*. It now scores from `sites.heads` (title + opening,
  cached in `sites/.match-cache.json` by file size and time; only changed files are read) and loads the
  full page only for the winners (1.2 s). Concept words are weighted by rarity in the library (smoothed
  IDF) and the rarest one must be on the page, so a missing *parking* rules a page out. The alive check
  (`study site alive`) now also visits the engineering blogs that replace company sites
  (`siteindex_crawl.blog_hosts`; 7 never checked before, all alive), and `candidates` leaves out a blog
  the check found gone. A seed pack's page is never swapped for a company blog (amazon.jobs leadership
  principles) and always joins the site's seeds, even on a site bookmarked whole (the page may sit
  deeper than the crawl reaches). Behavioural and FDE packs gained pages checked live (svpg.com was
  tried and dropped: 1 relevant page of 15). The scheduler re-runs a step once, after the self-install
  lock clears, when it failed with an `ImportError` from workgraph itself: a `feat` commit reinstalls
  workgraph (ADR-0055) and the 2026-11-30 21:00 study tick died mid-run on a module the new install had
  just replaced (`remedies.updated_mid_run`, remedy `updated-mid-run` if the re-run fails too).
- **One loop: goal gaps pick the concept, sign-in where it unlocks goal pages (§39.13, 2026-12-01)**: the
  daily concept came from role rotation and weak notes only, so a thin goal track (behavioural 56%, FDE 58%)
  got no more days than a complete one. `siteindex_concepts.gap_bonus` builds the coverage grid (~3 s) and
  gives a curriculum concept that names an incomplete topic the gap of its track; `runner` subtracts it
  from the weak-notes rank (ties keep curriculum order; no goals = no change; an error only logs). New
  built-in role `cs-fundamentals` (OS, memory, networking, storage engines, isolation, GC). The sign-in
  queue listed only sites whose public pages were "not enough" (here marketplace.eclipse.org, 0 goal
  pages) and never public-indexed sites holding goal pages behind a wall (algomaster.io 39,
  systemdesignschool.io 9, w3schools.com 4). `siteindex_signin_queue.worth` adds sites not signed in with
  >= `UNLOCK_MIN` 3 goal pages behind the wall, unless you chose public or skip; `signin --auto` covers
  them. Wall pages are retried daily (`RETRY`) and the gate crawls signed in once a session exists.
  Signed-in text still never grounds the committed notes (§39.9: `signed=0`); it serves cards, explore
  and the route on this Mac.
- **A course day only when the chapter serves the goal (§39.14, 2026-12-01)**: `runner.course_pick` runs
  before the goal-steered pick and made the chapter you are on in a course you take the concept of every
  other study day without looking at the goal. A Go course opened once gave "Go programming: Hello World,
  Packages, and Modules" to the Backend SDE-3/SDE-4 role. `course_fit.check` keeps a chapter whose course
  name or title names a goal topic, or whose text has >= `MIN_PER_1K` 6 goal-topic mentions per 1,000
  words across >= `MIN_TOPICS` 2 topics (measured: Go "Hello World" 2.2-2.7, a Generative AI chapter
  13.5). Others are skipped with a log line and the day falls through to the goal-steered pick. No goals
  or `site_index` off = every chapter fits, as before; an error in the check only logs.
- **The best concept for the goal each day, not the rotation's next role (§39.15, 2026-12-08)**: the day's
  role came from a fixed 10-role rotation and only that role's concepts were ranked, so a role no interview
  round tests (cs-fundamentals, principal-engineer) got a day as often as the goal's weakest round. With
  `best_concept` (default on; `study config --best-concept off` restores the rotation) the rotation only
  decides whether today is a priority-role day (the AI roles keep every other day until their curriculum is
  covered); `curriculum.best_pick` then ranks every concept left over every role of that kind: the existing
  rank (weak notes, thin goal topic gap, bookmark backing) minus `runner._round_bonus` of its role
  (`ROUND_BONUS` 0.5 when a round of the active target, else any round in `targets.ROLE_OF`, tests it, plus
  `READY_BONUS` by that round's `readiness` level: no evidence 0.2, gap 0.15, close 0.05, ready 0), plus a
  penalty for a role studied 1/2/3 days ago (0.6/0.3/0.15) so the days spread over the goal's rounds. A
  "names any goal topic" bonus was tried and dropped: generic goal stems ("process", "level", "cach")
  matched almost every concept. The run log names the winner, its score and the next three. Without a rank
  signal (no notes index, goals or site index) the pick is exactly as before; a readiness error only logs.
- **The right page per topic, and one site never stops the crawl (§39.16, 2026-12-08)**: an audit of the 186
  goal topics found about 42 best pages wrong (a "Two Pointer" page whose sidebar lists every DSA topic was
  best for heaps, backtracking and linked lists; "chat system" -> an interview "A chat with Byron Cook"). Now
  `siteindex_coverage._about` ranks a page whose own title names the topic first (`TITLE_FIRST`), and
  `siteindex_senses.SENSES` gained other-meaning words for caching, sharding, chat system, leaderboard,
  parking lot, library management, snake ladder, sorting, processes, threads, file systems, virtual memory,
  isolation, database internals, levels, postmortem, incident review, event sourcing (senses are part of the
  goal version, so the next run re-scores). 155 scheduled `study-sites` runs (2026-12-05..08) failed with
  `[Errno 9] Bad file descriptor` right after a new bookmark (neetcode.io) was unreachable, and the job log had
  no line to fix: `siteindex_run.run` now catches an `OSError` per site (`_site_error` logs type, file:line and
  the traceback, then moves on), marks the site `unreachable` for the day so a new bookmark stops leading
  every run, and `study --scheduled` failures print the traceback. Precision is measured with marked pages
  (`site mark`, `site eval`): 28 labels from the audit give precision 0.54 / recall 1.0 for the page scorer,
  which still reads a long body where the right-meaning words appear somewhere (next step).
- **Every goal page audited and fixed daily (§39.17, 2026-12-13)**: the site doctor runs
  `siteindex_pageaudit` once a day over every goal page (`content` >= `RELEVANT`, read, not a duplicate) of
  every site. A site scored for an older goal is scored again offline (stored meaning vectors, no model).
  Fixed at once: a page missing from search, without a title, or with escaped emoji (`\uD83D`). Read again
  first on its site: a page under 400 characters (not read from the site's own data) or a PDF stored as raw
  bytes, with its ETag cleared so the site cannot answer "not modified"; the planner visits such a site
  first. After 3 re-reads a page is listed with its cause and read again weekly; nothing is removed. The
  report shows coverage (goal pages and sites audited out of all). First run: 15,469 goal pages on 334 of
  334 sites, 8 fixed at once, 266 thin pages queued.
  Second pass (2026-12-13, correct and complete): the audit also fixes at once HTML entities left in text
  or title (`&amp;gt;`; skipped on a page about HTML escaping) and mojibake (`â€™`, only the C2/C3/E2/F0
  leads and only when the decoded character is in that lead's range: a times sign and a dash stay). It
  reads again a site's error page stored as the page (title "404 / page not found"; "404. In-Memory File
  System" is a problem, not an error) and the preview before a paywall, sign-in or bot check (wall line in
  the first 1,500 characters of a page under 3,000). A weekly re-read refused with a 404 no longer keeps a
  stored error page as "the good copy" (`siteindex_refresh.keeps_copy`), so a broken link leaves search.
  Still wrong after 3 re-reads: cause `paid` or `broken`. Completeness per site: goal pages indexed against
  links the crawl found and predicts fit the goal (queued at `RELEVANT` or over, not read yet), with the
  days left at `site_pages_per_day`. Measured on the real index: 57 entity, 27 mojibake, 28 wall and 1
  error pages; about 50,000 predicted goal links waiting.
  The planner then visits the least complete indexed sites first (`siteindex_planner.least_complete_first`):
  daily sites and sites waiting too long (incl. audit re-reads) still lead; within each of those groups the
  indexed sites trade slots by completeness (value breaks ties). A never-indexed site has no completeness and
  keeps the slot its value gave it, so new sites are tried as often as before (1,263 of 1,589 candidates).
  Third pass (2026-12-13, what the first two missed, measured over all 15,537 goal pages): (1) `shared`:
  the same text (400+ characters) on 3 or more goal pages of one site is a template, not the page; dedup
  keeps such pages on purpose because their titles differ (deeplearning.ai lessons stored the notebook help
  note, neetcode lessons the "Get Pro" upsell). Read again first; after 3 tries cause `shared` (sign in,
  render, or a site reader). (2) `wall` also when a paid-post line ("This post is for paid subscribers",
  "Keep reading with a 7-day free trial", "Continue reading this post for free") is in the first 1,500 or
  the last 800 characters, at any length: Substack previews run to 33,000 characters and passed the 3,000
  limit. (3) `sitetitle`, fixed offline: a title shared by 3 or more goal pages that is none of the page's
  own headings ("ByteByteGo | Technical Interview Prep", "Medium") becomes the heading the text starts with
  (when it shares a word with the address's last part) or the heading matching 60% of that part's words;
  home pages and pages with no clear name keep their title. Live run: 133 pages renamed, 193 paid previews
  and 41 template pages queued; a second run the same day changes nothing.
  Learned kinds (2026-12-13, `siteindex_pagefaults`): every hand pass found kinds no check knew, so the
  audit also finds faults by how a page differs from the other goal pages of its own site and keeps what it
  learns per site (meta `page_learned`), with no model: (1) `cut`, read again: a line ending 3+ of the
  site's short pages (under a quarter of its median, median 2,000+, 8+ goal pages), when pages ending with
  it are under half the length of its pages without it and the line speaks of access (subscribe, sign in,
  member, premium, paid, unlock, ...), marks where the site cuts pages; every page ending with it, of any
  length, is read again (cause `cut`). (2) `boiler`, offline: a 30+ character line on 30% (and 5+) of the
  site's goal pages (ad, promo, menu, newsletter box) is taken out of each page outside code blocks, unless
  that takes half the page. (3) `junk`, offline: zero-width spaces, byte order marks, soft hyphens and
  control characters removed (the emoji joiner stays). Short pages nothing explains are reported grouped by
  their last line, so the next kind shows up in the daily report without a hand scan. Run on a copy of the
  live index: 7 cut markers learned (6 real paywalls, 1 call to action), 124 pages queued, 986 boilerplate
  lines on 143 sites taken out of 8,819 pages, 625 pages cleaned of invisible characters; the next day
  changed nothing.
- **One page lifecycle (§39.18, 2026-12-24)**: the states a crawled page can be in (grouped as indexed, short,
  blocked, gone, passing, settled), the named moves between them and the retry schedules (bookmark 1-32 days,
  failed 1/7/30, blocked weekly via the archive, reseed, weekly refresh) are data in `siteindex/lifecycle.py`;
  every status write goes through it and a move outside the table is reported, not silent. See ADR-0111.
- **Goal only** (`goal_only`, default off, 2026-12-11): keep only what serves a goal. Site search (CLI and
  `workgraph_site_explore`) defaults to any goal (`*`), `site explain` drops pages under `RELEVANT`, and the
  bookmark reader asks `goal_fit.Judge` about each read page or video (title and transcript): kept when the
  word score is relevant or the meaning is close to a goal topic (`siteindex_semantic`, mapped similarity
  `FIT_MIN`), else `off-goal` (looked at again in 30 days) or `goal-check` outside the model hours (next
  day). The word score alone is not enough for bookmarks (it reads mostly the title: 243 of 286 read
  bookmarks scored 0.1 or less). Link titles lose a tab's `(123)` count and ` - YouTube` (which matched the
  topic "design YouTube"), and `-ancer`/`-encer` stem like `-ancing` ("load balancer").
  `study bookmarks fit` previews it without changing anything: every read bookmark (title and saved text)
  and every unread bookmarked video (title only) with its verdict, word score and meaning score, so the
  cut-off is checked on your own bookmarks before `goal_only` is turned on.

Backward compatible: additive tables and files; `site_index` defaults on and can be turned off; §38 routing is
unchanged (home bookmarks stay `skip` there and are used here); `site_review_remove` defaults off, so nothing is
removed for anyone who did not turn it on; the goal crawl runs only when a goal exists (`site_goal_crawl = auto`),
and without one the crawl is byte-for-byte the classic one apart from honouring `Crawl-delay`.

**Unread pages before re-reads, planning from kept rows (2026-12-23).** Coverage stayed near 60% while 48 pages were
read in 20 runs. Causes and changes:

- Re-reads of kept goal pages (weekly refresh, and all of them after a page reader change) stood before every unread
  page, 18,353 of them. They now wait behind the unread goal pages (`siteindex_refresh.LATER`); start pages, thin
  pages and audit repairs keep their place. Rows queued before move once (`settle_order`).
- Re-reads used up the 300-row queue cap, so six sites could not queue any new goal page. They no longer count.
- Every run matched every stored page with every topic before reading (45 s of a 180 s share). Each site's rows are
  kept in `<site>/plan.json` until its index, the goals or the code change (`siteindex_plan_cache`), and up to 60 s
  of planning is given back to the crawl.
- The meaning calibration ran in every model-hours run over up to 40,000 pages; now once a day on 2,000.
- The healer grows the crawl share back after six clean runs since the last kill, not a day after it.
- A guessed address no page links to that answers with nothing is `empty`, not a failure to retry.
- `site status` names the listed goal-like addresses that wait outside the queue; the percentage leaves them out.

**Pages per hour, first passes, sites no longer read (2026-12-23, later).** After the fixes above, each run read
1-3 sites; a profile showed 2.8 s a page, 1 s of it an idle pause added after a 1.5 s download, and the 204 stale
sites always went first, so the 958 sites never indexed got no turn. Changes:

- The politeness pause counts from the request (`siteindex_crawl`): still one page at a time, at most one every
  `PAUSE_S` (or the site's `Crawl-delay`), without idle time after a slow answer. Same site, same two minutes:
  65 -> 118 pages (blog.acolyer.org), 31 -> 42 (developer.nvidia.com).
- A scheduled run starts with one never-indexed site for `NEW_SLOT_S` (90 s), the first of the plan's next three
  that is read (`siteindex_run._first_pass_slot`); indexed sites keep their order after it. A run by hand is unchanged.
- `site status` counts no waiting pages on an indexed site the indexer no longer reads (moved, left out, no longer
  bookmarked): its queue never drains. The row says why; its pages stay searchable.

**Only goal content in the index (mandatory note, 2026-12-23).** Never index promotional, marketing or paid pages,
or anything not aligned to the latest goal version. With `goal_only`, 2,237 searchable pages fit no goal on their own
(tag, comment, archive and syllabus pages kept as hubs) and product, webinar, press and paywall-teaser pages scored
as relevant on topic words. Changes:

- `siteindex_promo.why(url, title, text)`: a landing area as the first path segment (`/products/`, `/compare/`,
  `/customers/` ...), a sales step anywhere (`/webinars/`, `/free-trial/`, `/coupons/` ...), a selling title
  ("Starting at $", "% off", "book a demo", "customer story" ...; "Design a ..." problems excepted) or a paywall
  teaser under 3,000 characters. The scorer gives such a page and link no content and no hub value; a useful mark wins.
- `siteindex_goal_index.OUT`: a page is searchable only when its own content reaches `RELEVANT`; a hub page is
  still read for its links but never indexed, and only dormant pages count against the off-goal budget.
- `siteindex_goal.RULES` 4: every site is scored again on its next run. On a copy of the real index: 23,631 -> 21,160
  searchable pages (321 promotional or paid, 1,889 listing-only).

**Every store, not only the website index (2026-12-23, later).** The same rule set (`siteindex_promo`, one copy)
now keeps promotional and paid content out of every store that feeds study, each only with `goal_only` on (off: as
before). Measured on a clone of the real data: the learning-site library held 59 such pages of 10,677 (algomaster
and Hello Interview paid teasers, Substack paid posts, funding news, affiliate and advertise pages); the talk queue 2
of 1,585 (a "Black Friday Sale" video, one transcribed into the notes index); recent feed items 1 of 750 (a pricing
page); refs, pack sources/evidence and kept history copies none. Changes:

- `sites.sync_site` skips such a page; `sites.pages`/`heads`/`matching` leave out stored ones (`sites.is_promo`;
  `HEAD` 4000 >= `TEASER_CHARS` 3000, so the cached opening decides like the whole text).
- `bookmarks_read`: with a goal judge, such a bookmark is not saved (ledger reason `promotional`, tried again later).
- `talks_discover`: such a video is off-goal before the judge (`discover`), and `prune` sets a queued or transcribed
  one aside at once (file moved to `talks-off-goal/`, never deleted); for a recording "webinar" names the format
  (`title_why(video=True)`); talks added by hand are never touched.
- `sources.collect` drops such feed items (so `news` and fresh packs never use one); `history_recall.read_texts`
  leaves out such kept copies.
- `study site rescore` now also runs `goal_index.sync` with `goal_only`, so the index follows the new scores at once.
- `goal_index.sync` takes a page out of the goal out of the index whatever its status (only `ok` pages come back):
  80 gone tag and listing pages that fit no goal kept search text, nodes or links (9 answered searches).
- Result on a clone of the real index after `study site rescore`: 23,847 -> 21,326 searchable pages; left: 2 paid
  teasers you marked `useful` (your mark wins; `study site mark URL clear` takes them out).
- False positives fixed (measured): "free trial", "success story" and "Black Friday" in article titles (a fraud
  study, a Gradle migration, an outage), `/post/black-friday/` and `/blog/2014/plans/` (blog paths), "unlock the full
  potential" (pytorch.org), documentation paths (`/docs/`, `/commands/`: Redis `SUBSCRIBE`, Stripe Checkout), and a
  "Design a ..." problem at `/lld/pricing`. `RULES` 5: every site is scored again offline by its next run or the
  daily page audit (`pageaudit.realign` + `goal_index.sync`).
- Goal fit of the library: its pages reach a pack only through `sites.matching(concept)` for a concept of the
  current goal's curriculum (plus `refs.about`), so the gate follows the goal version on every run; bookmarks are
  also judged when read. Stored library pages are not judged again when the goal changes (not needed for use).

## Consequences

- The cards also show on the desktop behind windows; there is no lock-screen-only option on macOS.
- The first card needs the Automation permission for System Events (macOS asks once).
- Answers come from local models. Cross-family checking, claim-by-claim judging against reference passages
  and checks in code remove many errors but cannot prove an answer right: every statement is either
  source-backed or visibly marked (open points, missing points, unconfirmed), and `study report` measures the
  rest. A stronger model is picked up automatically, and the background loop re-checks older answers with it.
- A pack takes longer: two more judge calls per evaluated version (claims, checklist) and up to two revision
  rounds; `budget_minutes` still caps it (one round when behind).
- Reference fetching sends the concept name to Wikipedia, arXiv and the listed documentation hosts.
- No browser means no cards; the HTML page is still written and `status` says why.
- Linux and Windows are out of scope (workgraph is macOS-first); the generator and page are portable, the
  wallpaper module is not.
- Bookmarks are read on this Mac; only the pages' own sites (and api.stackexchange.com, raw.githubusercontent.com,
  LeetCode's GraphQL API, Medium feeds) are fetched. Medium refuses most reads (only an author's latest posts
  come through its feed); videos need `yt-dlp`; private Google Docs need a browser sign-in Google accepts.
- Browser history is read only when turned on and only on this Mac; recall needs the page once over the
  network (the developer's own earlier visit), off with `refs_online` false. A site that blocks the fetch or
  shows a sign-in wall gives no card (two tries, then skipped).
