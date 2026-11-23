# Items: every feature improves itself (plan v5, part 3 of 3)

One shared engine, `workgraph agents improve`, generalises study's `improve.py` and the evolve loop (ADR-0079).
Features join it by being in the code (H1); none writes its own loop. Local models only, outside quiet
hours, on mains power, through `agents schedule`.

## H1. Feature graph found from the code; manifests optional (F90, F92). Done, ADR-0080

1. No feature has to register. `agents improve graph` finds every unit (module or package; containers such as
   `agents/` are split), its imports (lazy and relative too, not `TYPE_CHECKING`), the data folders it shares
   with other units (cross features), units that change together with no visible link (hidden links), and the
   tests that cover each. A new module is in the graph the next time it is built.
2. `affected [--run]` gives the changed units, their dependents (2 hops by default) and their tests, and runs
   them. `gaps [--strict]` lists untested units, cross features with no joint test and hidden links.
3. Evolve reads these as `F` facts, so improvement ideas for any feature, dependent or cross feature are
   grounded and tracked like every other idea.
4. A `feature.toml` is only needed later, to add metrics or improvers the code cannot show (H2, H3). It adds to
   the found graph and never replaces it.

## H2. Metrics with a trend, on a fixed sample set (F91). Phase 1

1. A metric is a command or Python entry point that prints `{name: value}` (higher is better unless the
   manifest says otherwise), plus a **golden set**: fixed sample inputs stored with the feature (study already
   has `golden.toml`). Example metrics: study verified answer share and disputed claims; brief items acted on;
   delegate drafts accepted; mock score agreement between judges; résumé bullets with a source.
2. Each run appends to `~/.agents/improve/metrics.jsonl` (feature, metric, value, commit, models, input
   versions). `agents improve status` shows the trend per feature; a drop beyond noise (a band set from the
   last 7 runs) is a **quality regression**. It opens a work item the same way evolve does for a failing probe.

## H3. Improvement levels, ordered by risk (F94). Phase 1–2

| Level | What changes | Who applies | Kept only if |
| --- | --- | --- | --- |
| L1 tune | Numbers in the feature's config (thresholds, top-k, timeouts, model choice) inside bounds the manifest sets | Engine, automatically | Golden-set metric improves beyond noise and H5 holds |
| L2 regenerate | Content the feature made (answers, cards, notes fixes, drafts) | Engine, automatically | Cross-family check finds fewer confirmed errors (ADR-0077 §10) |
| L3 prompt or skill | A prompt template or a skill text | Staged; auto-applied only when the developer turns it on for that feature | Scored bench run is no worse on every metric (ADR-0075) |
| L4 code | A patch | Staged and tested in the sandbox (ADR-0069), a person applies it | Tests pass, and the metrics on the patched copy are no worse |

Each applied L1 or L2 change keeps its previous value. `agents improve undo <id>` restores it, and the engine
restores it by itself if the next run shows a quality regression.

## H4. Change propagation: re-check what depends on a change (F92). Phase 2

1. The engine stores the version of every input a metric run used (model digest, index build id, sources
   state, skill file hash, a feature output version).
2. When an input changes (a new model, a rebuilt index, a feature's output improved), every feature downstream
   of it in the graph is queued for a metric run on its golden set, nearest first, within a daily budget.
3. If a downstream metric drops, the change is flagged as the probable cause (shared input, same window). An
   L1 or L2 change made by the engine is rolled back; an outside change (a new model) becomes a work item with
   both metric runs attached.

## H5. Cross-feature guard: no feature wins by hurting another (F95). Phase 2

1. Before an L1–L3 change is kept, the engine runs the golden sets of the changed feature **and of its direct
   dependents**. The change is kept only if none of them gets worse beyond noise.
2. Each manifest can also declare a **counter-metric** that cannot be traded away (e.g. study: coverage of the
   checklist stays above X while checks pass more often).

## H6. Shared facts bus (F93). Phase 2

Started: graph facts already reach evolve as `F` facts (`improve/facts.py`, ADR-0080). The bus below is the
feature-to-feature part (`improve/bus.py`).

1. Features write facts to `~/.agents/improve/facts.jsonl` with an id, kind, source feature and evidence link
   (the evolve `Signal` shape, made shared). Examples: a debrief question, a concept scored below 4, a reviewer
   whose claims are often rejected, a probe that regressed.
2. A manifest names the fact kinds it reads. Improvers and idea writers may cite only facts they can read, and
   cite them by id, as evolve ideas do today.
3. Examples of cross-feature use: reviewer reliability from the study quality ledger changes model routing
   for delegate, evolve and mocks; debrief questions go into study, mocks and company prep; mock rubric
   weaknesses go into study and the skill map.

## H7. One improvement report and budget (F90). Phase 1

1. `agents improve run` is one scheduled job that replaces study's own improve tick and runs before evolve, so
   evolve reads its results. Daily budget in model minutes, split by how far each feature trails its own best.
2. Report `~/.agents/improve/reports/<day>.md`: quality regressions first, then changes kept, rejected (and
   why), rolled back, staged for a person, and what propagated where. One notification; the session start
   shows regressions and staged changes.

## H8. Improve the improver (F94). Phase 3

1. Per improver and level, a ledger of tries, kept changes, rollbacks and the size of the gains. An improver
   whose changes are rolled back more often than kept is paused for that feature and reported.
2. Evolve receives these as facts, so ideas about the improvement system come from data.
