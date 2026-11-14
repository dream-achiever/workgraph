# ADR-0062: Pending-work brief at set times, on opening the laptop, local models only

- **Status:** Accepted
- **Date:** 2026-11-14
- **Related:** [product plan v3](../product-plan-v3/new-features.md) E3 (morning brief)
  and part of E2 (scheduled jobs with conditions); ADR-0058 (`verify-text`),
  ADR-0061 (local models), ADR-0042 (agent hub)

## Context

Open work is spread over places a developer has to visit one by one: the
shared work log (in-progress and blocked items, their next steps and gaps),
git state in each repo (uncommitted, unpushed, not pulled, stashes, markers
left in code), and the hub queues (steps only the developer can do, lessons
to review, staged proposals). People forget a repo, or read the work log of
the wrong branch. They want the full list at the start of the day and before
the weekend, without asking for it, and without any of it leaving the laptop.

The reference script (`localai brief`) proved the idea but ran on weekdays at
a fixed minute, covered every repo under one folder, could not scope to a
branch, and ran during a dark wake when nobody was looking.

## Decision

1. **`workgraph agents brief`**, with the repos and an optional branch per
   repo in `~/.agents/brief.json` (`brief repo add PATH [--branch B]`). With a
   branch, work items filed on another branch are left out (and counted in a
   note), and git facts are read from that branch's refs even when another
   branch is checked out; uncommitted changes count only when the branch is
   checked out.
2. **Facts are deterministic and grouped by type**: blocked, stale, in
   progress, next steps, gaps, uncommitted, unpushed, behind (as of the last
   fetch, no network), no upstream, TODO/FIXME/XXX/HACK lines the branch added
   since the merge-base with the default branch, stashes; hub-wide: developer
   steps, lessons, staged proposals and the hub review count. When a fact
   cannot be known (no common history with the default branch, missing
   branch), the brief says so instead of showing nothing.
3. **Slots, not cron.** A slot is a named daily window (default `morning`
   05:00-12:00 every day and `friday-night` Friday 18:00-23:59), delivered once
   per day. A LaunchAgent runs `brief run --scheduled` at :00 and :30, at login
   (`RunAtLoad`) and after wake (launchd runs a missed calendar slot at wake).
   A run with no slot due exits at once.
4. **Only when someone is there.** A scheduled run waits up to `wait_minutes`
   (10) for keyboard or trackpad input newer than `idle_minutes` (5), read from
   `ioreg` `HIDIdleTime`; otherwise it skips without marking the slot, so the
   next run tries again. This keeps a Power Nap wake from consuming the slot.
5. **Local models only.** The optional summary uses the ADR-0061 router and
   runtime: loopback only, and the router now refuses `*-cloud` tags for every
   task kind (previously only `models install` refused them). The model sees a
   compact view (key types capped, the rest as counts), its answer is cut to 12
   lines, marked `local-draft`, and checked by `verify-text` against the full
   facts. If no model fits, the runtime is down or `model` is off, the facts
   are still written with the reason.
6. **Output**: `~/.agents/pending/brief.md`, a dated copy in
   `~/.agents/brief/history/` (60 kept), one macOS notification with the main
   counts, and `last_run` / `last_skip` in `~/.agents/brief/state.json`
   (`brief status`).

## Consequences

- A developer gets one list of everything pending in the repos they care
  about, twice a week at least and every morning by default, with no network
  call and no cloud model.
- Installing the schedule stays an explicit step (`brief schedule install`),
  in line with plan v3 E2.5; the general `agents schedule` dispatcher (E2) is
  still open and can absorb this job later.
- A slot whose window passes while the laptop is closed is skipped for that
  day (no catch-up the next morning for `friday-night`). Windows cannot cross
  midnight; use two slots.
- Linux and Windows: `brief run` works; the schedule, presence check and
  notification are macOS-only for now.
