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
  and their own desktop picture must be back.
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

## Consequences

- The cards also show on the desktop behind windows; there is no lock-screen-only option on macOS.
- The first card needs the Automation permission for System Events (macOS asks once).
- Answers come from small local models; the reviewer catches some errors, and the page says to check facts that
  matter. A stronger local model can be named as `writer`.
- No browser means no cards; the HTML page is still written and `status` says why.
- Linux and Windows are out of scope (workgraph is macOS-first); the generator and page are portable, the
  wallpaper module is not.
