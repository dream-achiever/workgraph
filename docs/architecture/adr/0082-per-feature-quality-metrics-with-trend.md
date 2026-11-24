# ADR-0082: Per-feature quality metrics with a trend and a regression work item

- **Status:** Accepted
- **Date:** 2026-11-24
- **Related:** ADR-0080 (feature graph), ADR-0079 (evolve loop), ADR-0081 (career), product plan v5 H2, H3

## Context

- Tests say whether a feature works, not whether it got *better or worse*. A prompt or model change can lower
  answer quality with every test still green.
- Keep-only-if-better changes (H3) need a number per feature to compare before and after, a fixed sample to
  measure it on, and a noise band so one unlucky run is not called a regression.
- Any repo and any new feature must be able to add metrics without editing the runner.

## Decision

1. **Declared next to the code.** A feature adds a `feature.toml` beside its package (`feature = "..."`, one or
   more `[[metrics]]`). The runner finds them by walking the package; the developer adds metrics for any repo
   in `~/.agents/improve/metrics.toml` with the same shape. A metric is either `entry = "module:fn"`
   (`fn(ctx) -> {name: number | None}`) or `run = "<shell command>"` printing one JSON object. `lower` names the
   metrics where lower is better; `models = true` marks metrics that need local models; `golden` names a fixed
   sample file beside the toml.
2. **No made-up zeros.** `None` means "no data yet" and is not recorded.
3. **One log.** `agents improve metrics [--models]` appends one row per metric to
   `~/.agents/improve/metrics.jsonl`: feature, metric, value, direction, code commit, models used and a hash of
   the golden set, so a change in the sample or the models is visible next to the value.
4. **Trend and regression.** `agents improve status` compares the last value with the previous 7 runs. After at
   least 3 runs, a value outside `mean ± max(2·stdev, 2 % of mean, 0.01)` in the bad direction is a quality
   regression. It opens a work item (as evolve does for a failing probe) unless one is already open.
5. **Scheduled on local models.** `agents improve schedule` adds a daily job; model metrics run there on local
   models only (global rule: automation never uses a cloud model).
6. **First users.** Study (`study/metrics.py`: verified, disputed and open points per answer) and career
   (ADR-0081: data metrics plus golden judge agreement).

## Consequences

- H3 can keep a change only when its feature's metrics do not regress, and H4 can re-measure dependents found by
  the feature graph.
- A golden set fixes the input, not the models; the models and golden hash in each row explain jumps, but a
  model upgrade still shifts the band until 3 new runs exist.
- Data metrics measure the developer's own usage, so a quiet week can move them; they are reported, and only
  a drop beyond the band opens work.
