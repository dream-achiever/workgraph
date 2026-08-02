# Investigation 043: CI/workflow config coupling — design

| Field | Value |
|-------|-------|
| Status | Design complete. **Recommend build**, driven primarily by a latent precision defect found in already-shipped code, not by live true-positive signal (there is none today) |
| Date | 2026-08-02 |
| Scope | Design a field-aware scanner for GitHub Actions cross-repo references (reusable workflow calls, composite/marketplace action refs, explicit-`repository:` checkout steps) as a `config_reference` extension, alongside the existing Dockerfile/compose/properties scanning (Phase 10) |
| Related | [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md), [Investigation 037](investigation-037-codeowners-ownership-annotation-design.md) (CODEOWNERS — build despite weak signal), [Investigation 040](investigation-040-lockfile-version-mismatch-design.md) (lockfiles — defer, blocked signal), `src/workgraph/graph/config_refs.py`, `src/workgraph/graph/correlate.py` |
| Human decision requested | Build now (Option below) vs. defer — this doc recommends build, for reasons distinct from either precedent it sits between |

## Step 1 — Re-derived live workspace (no drift)

`workgraph doctor` (daemon surface) + direct query of the daemon's live
`workgraph.sqlite3`:

- `repositories`: **17** active rows — unchanged from Investigations
  037/038/040.
- `repo_groups`: 1 (`Campaign Project`, `generation=24`, `cross_repo_edges=1286`).
- `repo_group_members` for `Campaign Project`: **11** — `avengers`,
  `binder`, `campaign-admin-be`, `campaign-ai-dlc`, `campaign-dps`,
  `datasnack`, `datasnack-batch`, `dt-lambda`, `offer-selector-service`,
  `tasker`, `user_survey` — identical set and count to Investigations
  037/038/040. No drift.
- The remaining 6 active-but-ungrouped repos: 4 same-origin `campaign-dps`
  worktree siblings (`-inbound`/`-mtv`/`-oneapp`/`-outbound`, already
  suppressed from `Campaign Project` by ADR-0029, checked below anyway for
  completeness), `LLD-Practice` (personal, out of scope), and `workgraph`
  itself.

(`doctor` also surfaced an unrelated pre-existing split-brain warning
between the CLI/MCP `data_dir` — `dev/workgraph/.workgraph-data`, group
`workgraph-self` — and the daemon `data_dir` — Application
Support, group `Campaign Project` — and 13 `campaign-ai-dlc` /
1 `avengers` `FAILED` sync jobs, both already-tracked R17/R34-class
conditions, not new findings, not investigated further here — out of this
investigation's scope.)

## Step 2 — Real signal: zero, and starker than any prior negative in this series

Checked every one of the 11 `Campaign Project` members plus the 4
same-origin siblings and `workgraph` itself (16 real repos total) for
`.github/`, `.gitlab-ci.yml`, `Jenkinsfile`, `.circleci/`:

| Repo | `.github/workflows/` | Other CI config |
|------|----------------------|------------------|
| avengers | none | none |
| binder | none | none |
| campaign-admin-be | none | none |
| campaign-ai-dlc | none | none |
| campaign-dps (+ 4 same-origin siblings) | none | none |
| datasnack | none | none |
| datasnack-batch | none | none |
| dt-lambda | none | none |
| offer-selector-service | none | none |
| tasker | none | none |
| user_survey | none | none |
| workgraph (this repo) | **2 files** (`ci.yml`, `release-please.yml`) | — |

**None of the 15 real `Campaign Project`-family repos have any CI
configuration of any kind** — not just no GitHub Actions, no CI system at
all. This is a starker negative than Investigations 026/029's protobuf/
Terraform checks (which at least searched within real file trees for a
possible-but-absent pattern) — here there is not even a directory to scan
in 15 of 16 repos.

The **one** repo with workflows is `workgraph` itself, re-confirming the
brief's claim exactly: `ci.yml`'s and `release-please.yml`'s every `uses:`
is a third-party public action (`actions/checkout@v4`,
`astral-sh/setup-uv@v5`, `googleapis/release-please-action@v4`) — zero
cross-repo signal, and moot regardless since `workgraph`'s own repo_group
(`workgraph-self`) has no other members (`find_config_references` returns
`[]` immediately whenever `others` is empty — confirmed at
`config_refs.py:70-72` — so no live false-positive exposure exists today
either, checked directly rather than assumed).

**Verdict**: real true-positive signal is zero, in every repo, today. Cost
reasoning below explains why this doesn't settle the recommendation the way
it settled Investigations 026/029/040.

## Step 3 — A load-bearing finding: the existing generic scanner already partially "does this," imprecisely

Before designing anything new, checked whether the generic per-line scanner
in `find_config_references` (`config_refs.py:52-110`) already produces
these three hit types — it walks `.github/workflows/*.yml` today
(`.github` is not in `_SKIP_DIR_NAMES`; `.yml` matches `_CONFIG_SUFFIXES`;
confirmed from source, re-verifying the brief's claim), and workflow files
are not compose files, so they go through the **unstructured**, whole-line
token-split path, not the field-aware `_compose_service_hits` path.

Verified empirically with a real `find_config_references()` call against a
synthetic workflow file (not assumed from reading the regex):

```yaml
name: "Build campaign-dps artifact"
on: push
jobs:
  call-shared:
    uses: acme/campaign-dps/.github/workflows/build.yml@main
  composite-step:
    runs-on: ubuntu-latest
    steps:
      - uses: acme/campaign-dps/actions/setup@v1
      - uses: actions/checkout@v4
        with:
          repository: acme/campaign-dps
      - run: echo "deploying campaign-dps now"
```

Result — **5** hits, all against `dst_repo_name="campaign-dps"`:

| Line | `key` | Correct? |
|------|-------|----------|
| `name: "Build campaign-dps artifact"` | `name` | **False positive** — a human-readable description, not a coupling declaration |
| `uses: acme/campaign-dps/.github/workflows/build.yml@main` | `uses` | True positive (reusable workflow) |
| `- uses: acme/campaign-dps/actions/setup@v1` | `- uses` | True positive (composite action) |
| `repository: acme/campaign-dps` | `repository` | True positive (checkout override) |
| `- run: echo "deploying campaign-dps now"` | `- run` | **False positive** — shell script content, not structure |

This is the **exact same self-name-token-pollution class** ADR-0029 already
documented for sibling worktrees (`application-name=campaign-dps` in a
`.properties` file) and that Phase 10 slice 2 already fixed for compose
files by giving them a field-aware carve-out instead of the generic
per-line scan. **The three target patterns already technically fire today**
— the real gap is not "invisible signal," it's **imprecision**: any
`name:`, `run:`, comment, or other free-text YAML value that happens to
contain a member repo's name as a bare token already produces a spurious
`config_reference` edge, for any repo that adopts a workflow file
mentioning a sibling by name in a description or deploy script — and
nothing observed this defect yet only because zero real repos have
workflow files at all (Step 2). This reframes the ask: this is as much a
**latent correctness fix to already-shipped scanning** as it is new
capability.

## Step 4 — The three hit patterns, designed against real GitHub Actions syntax

All three require a **field-aware, indent-tracking parser** for
`.github/workflows/*.yml` — the same state-machine style already shipped
for compose (`_compose_service_hits`), not a new architecture. Sketch below
is design-level (regex/structure), not final code, per this session's
scope.

**Resolution rule (all three patterns)**: extract the `repo` segment (the
path component immediately after `owner/`) and match it against `others`
— the existing member-name-token set `find_config_references` already
builds (`others = {n for n in member_names if n != repo_name}`,
`config_refs.py:70`). This **inherits the existing, already-accepted
identity convention** — member identity is the repo's local directory
basename (`resolved.name` in `correlate.py`), not its git origin/org — so a
workflow referencing `some-other-org/campaign-dps` still matches
`campaign-dps` exactly as a `docker-compose.yml` `image: campaign-dps:latest`
line already does today. This is a pre-existing limitation of the whole
`config_reference` mechanism (basename match, no origin verification), not
a new one introduced here — not re-solved, just inherited honestly.

### Pattern A — Reusable workflow call

```
uses: <owner>/<repo>/.github/workflows/<file>.y(a)ml@<ref>
```

Appears as a **job-level** key (directly under `jobs.<job_name>:`, not
under a `steps:` list) — GitHub's own syntax requirement; a step-level
`uses:` can never point at `.github/workflows/`. Distinguishing job-level
from step-level `uses:` requires the same indent-context tracking
`_compose_service_hits` already does for `services:` → service name → mode.

Sketch: `^([\w.-]+)/([\w.-]+)/\.github/workflows/[^/@\s]+\.ya?ml@`, applied
only when the `uses:` line's indent matches a tracked job body (not inside
a `steps:` block). `key = f"jobs.{job_name}.uses"`.

### Pattern B — Composite/marketplace action reference

```
uses: <owner>/<repo>[/<subpath>]@<ref>
```

Appears as a **step-level** key (`- uses:` inside a `steps:` list). Must
**not** also match Pattern A's `.github/workflows/` shape (mutually
exclusive by trying A first, falling through to B). Excludes single-segment
forms with no owner (`uses: ./local-action`, a same-repo local action path
— starts with `./` or `docker://`, never a cross-repo reference by
definition).

Sketch: `^([\w.-]+)/([\w.-]+)(?:/[^@]+)?@` (reject if value starts with
`./` or `docker://`). `key = f"jobs.{job_name}.steps[{step_idx}].uses"`.

### Pattern C — Explicit-`repository:` checkout override

```
- uses: actions/checkout@<ref>
  with:
    repository: <owner>/<repo>
```

**Absence of `repository:` is not a hit** — GitHub's default checkout with
no `repository:` key checks out the current repo (explicitly re-stated per
the brief; confirmed against GitHub's own documented `actions/checkout`
default behavior). Requires step-scoped tracking: only trust a nested
`repository:` value when the *same step's* `uses:` starts with
`actions/checkout` (any ref) — a `repository:` key nested under an
unrelated custom action's `with:` block is a different input entirely and
must not be misread as a checkout override. This is the one pattern that
needs true two-level nesting (step → `with:` block → key), the deepest
extension of the compose parser's existing `service → mode` two-level
model.

Sketch: track `current_step_uses` per step; on `with:` block entry, if
`current_step_uses.startswith("actions/checkout")` and a `repository:` key
appears, extract `owner/repo`. `key = f"jobs.{job_name}.steps[{step_idx}].with.repository"`.

Self-reference is already excluded for free: `others` never contains
`repo_name` itself (`config_refs.py:70`), so a checkout step that
redundantly names the current repo produces no hit regardless.

## Step 5 — Attachment point: extend `config_reference`, do not add a new edge type

**Recommend extending `config_reference`** (reuse `ConfigHit`, the same
edge type Dockerfile/compose/properties hits already produce), not a new
edge type. This directly mirrors Phase 10 slice 2's own precedent: compose
`image:`/`depends_on:`/`build.context` hits are field-aware-scanned but
still surface as plain `config_reference` edges with a descriptive `key`
(`services.<name>.image`, etc.) — not a `compose_reference` edge type. The
new `key` values (`jobs.<job>.uses`, `jobs.<job>.steps[N].uses`,
`jobs.<job>.steps[N].with.repository`) give the same downstream
distinguishability compose's keys already give, with zero new schema,
zero new correlate.py branch beyond the existing
`EDGE_TYPE_CONFIG_REFERENCE` loop (`correlate.py:214-243`) already reading
whatever `find_config_references` returns. Consistent, minimal, and
matches the file's own established convention rather than introducing a
second taxonomy for what is structurally the same fact (a config file
literally names another member repo).

Implementation shape (not built this session): add
`_workflow_uses_hits(path, rel, repo_name, others)` alongside
`_compose_service_hits`; in `find_config_references`, special-case
`.github/workflows/*.yml` the same way compose files are special-cased
today (route to the field-aware function, skip the generic per-line scan
for those specific files only — everything else in the repo keeps its
existing generic-scan coverage unchanged).

## Step 6 — ADR boundary

| ADR | Question | Answer |
|-----|----------|--------|
| [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md) (parsing boundary) | Does reading GitHub Actions YAML for `owner/repo` coordinates cross into "language parsing" (provider territory)? | **No amendment needed.** ADR-0021's own table already classifies "Interface-definition / manifest parsing... Reading a constrained declarative file for coordinates" as workgraph's job — GitHub Actions workflow YAML (job/step keys, no control flow, no AST) is squarely this category, the same one that already covers `package.json`/`pom.xml`/OpenAPI/`.proto`/GraphQL SDL, and — closer still — the exact compose-file field-aware scanning already shipped in this same module. This is, as the brief suspected, the most natural fit of anything scanned so far, not a boundary case |
| [ADR-0002](../architecture/adr/0002-plugin-model.md) (out-of-process plugin model) | Does this need to run through the CodeGraph/Graphify plugin subprocess boundary? | **Not applicable — confirmed, not just assumed.** ADR-0002 governs wrapping *external* CodeGraph/Graphify CLI binaries; `config_refs.py`'s existing parsers (including the compose one this design mirrors) are workgraph's own in-process Python, no subprocess, no plugin protocol involved. This new parser is the same: in-process regex/state-machine over already-read YAML text |
| [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md) (cross-repo scope) | Does this stay "surfacing an already-declared reference," or does it cross into inference? | **Stays in scope, no amendment.** All three patterns read a literal, already-declared `owner/repo` string the workflow author wrote — no heuristic scoring, no embeddings, no LLM, no confidence below 1.0 (matching every existing `config_reference` hit, which is always `evidence confidence=1.0` per `correlate.py:236`). Squarely ADR-0020 §1's already-accepted cross-repo coupling layer, same shape as every other `config_reference` source |

No new ADR, no amendment to any existing one — the cleanest ADR outcome
available in this series, matching Investigation 040's precedent for that
specific finding (not the rest of its conclusion).

## Step 7 — One concrete recommendation: build, but state the real driver honestly

**Recommend building this**, but explicitly **not** for the reason the
brief's framing invited ("mechanically simpler than lockfiles, so build
it") and **not** by copying Investigation 037's "build despite weak
signal" conclusion wholesale either. The actual, independently-reasoned
driver:

1. **This is a precision fix to already-shipped, already-running code**,
   not purely new capability. Step 3 proved the generic scanner *already*
   walks every real repo's `.github/workflows/*.yml` today and *already*
   would produce spurious `config_reference` edges (`name:`/`run:`/
   comment lines) the moment any of the 15 signal-free repos in Step 2
   adds a workflow file mentioning a sibling by name — a live exposure
   waiting on an ordinary, likely-near-term event (any of these real,
   actively-developed repos adopting CI), not a hypothetical.
2. **Cost is genuinely low**, confirmed by design, not asserted: the field-
   aware parser is a direct extension of `_compose_service_hits`'s already
   -proven state-machine shape, reuses `ConfigHit`/`config_reference`
   unchanged, needs no new edge type, no schema change, and — per Step 6 —
   no ADR amendment. Meaningfully cheaper than Investigation 040's
   per-ecosystem lockfile parsing (1,110+ nested entries in one real npm
   fixture alone) and comparable to or cheaper than Investigation 037's
   CODEOWNERS parser (single-file, single-pass, no nested block state).
3. **Unlike lockfiles' Maven blocker, there is no structural barrier to
   future true-positive signal** — any of the 15 real, currently CI-less
   repos could add a `.github/workflows/*.yml` with a reusable-workflow
   call or explicit cross-repo checkout at any time, with zero migration
   or format decision required on their part (unlike Maven, which has no
   lockfile format to ever produce signal from). The zero-signal finding
   in Step 2 is a snapshot of current adoption, not a ceiling the way
   Investigation 040's Maven finding was.

Point 1 alone would justify building the false-positive guard even absent
any new-capability motivation at all (fixing a confirmed defect in shipped
code); points 2–3 are why bundling the full field-aware Pattern A/B/C
extraction alongside that guard, rather than a narrower fix, is worth the
marginal cost.

**What would change this recommendation**: nothing found this session —
stated for completeness, matching this series' convention of naming the
counter-case rather than implying certainty. If a future re-check of real
signal still finds zero adoption *and* the false-positive risk is
independently judged acceptable to leave latent (e.g., because these
repos' actual workflow content, once it exists, turns out never to
mention sibling names in free text), the precision-fix argument alone
would weaken and this would look more like Investigation 040's deferral.
Not the case today.

## Step 8 — Explicit non-goals

- **No dynamic/templated `uses:` resolution.** Matrix-expanded values
  (`uses: ${{ matrix.workflow }}`), variable interpolation
  (`uses: ${{ github.repository_owner }}/shared/.github/workflows/x.yml@main`),
  or any non-literal, non-statically-readable reference is out of scope —
  only literal `owner/repo[...]@ref` strings are matched, exactly like
  every other `config_reference` source in this codebase (no expression
  evaluation anywhere in `config_refs.py` today).
- **No execution or validation of the workflow.** This reads YAML text for
  coordinates; it never runs `act`, never calls the GitHub API, never
  checks that the referenced `owner/repo`/ref/path actually exists.
- **No non-GitHub CI systems in this pass.** GitLab CI (`.gitlab-ci.yml`
  `include:`/`extends:` cross-project references), CircleCI orbs, and
  Jenkinsfiles (`load()`/shared-library references) are structurally
  similar problems but different syntax entirely — explicitly deferred to
  a separate future investigation if real signal for any of them ever
  appears (Step 2 found none for any CI system, GitHub Actions included).

## Non-goals not relitigated

Consistent with every other Phase 10 investigation in this series
(020/026/029/034/040): this stays scanner-only, reusing the existing
`config_reference` edge type and `find_config_references` call path — no
change to `correlate_group`'s overall shape, no change to same-origin
suppression (ADR-0029, which already applies uniformly to every
`config_reference` hit regardless of source file type), no change to
freshness/context assembly.
