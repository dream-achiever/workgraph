# Investigation 044: Kubernetes manifest cross-repo coupling — design

| Field | Value |
|-------|-------|
| Status | Design complete. **Recommend build**, for the same class of reason as Investigation 043 (a confirmed latent precision defect in already-shipped code, independently re-derived — not assumed to transfer), plus zero real live signal in the actual workspace, exactly like 043 |
| Date | 2026-08-02 |
| Scope | Design a field-aware scanner for Kubernetes pod-spec `image:` references (Deployment/StatefulSet/Job/CronJob/Pod/DaemonSet `containers:`/`initContainers:` lists) as a `config_reference` extension, alongside the existing Dockerfile/compose/properties/GitHub-Actions scanning (Phase 10/Phase 8B-adjacent) |
| Related | [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md), [Investigation 043](investigation-043-ci-workflow-config-coupling-design.md) (identical shape: precision-fix-plus-capability, GitHub Actions), R37 (043's mitigated defect), `src/workgraph/graph/config_refs.py` |
| Human decision requested | Build now vs. defer — this doc recommends build, reasoning independently re-derived rather than copied from 043 |
| New RISKS.md row | **R38** — confirmed empirically this session, filed as observed-not-yet-mitigated (design-only, no code shipped) |

## Step 1 — Re-derived live workspace (no drift)

`workgraph doctor` (daemon surface) + direct query of the daemon's live
`workgraph.sqlite3`:

- `repositories`: **17** active rows — identical to Investigations
  037/038/040/043.
- `repo_group_members` for `Campaign Project` (`generation=24`): **11** —
  `avengers`, `binder`, `campaign-admin-be`, `campaign-ai-dlc`,
  `campaign-dps`, `datasnack`, `datasnack-batch`, `dt-lambda`,
  `offer-selector-service`, `tasker`, `user_survey`. No drift from
  Investigation 043.

## Step 2 — Latent-defect check (done first, per the brief's explicit instruction)

Re-verified `_SKIP_DIR_NAMES` from current source
(`config_refs.py:36-48`): `{".git", "target", "node_modules",
"graphify-out", ".codegraph", ".venv", "dist", "build", "__pycache__"}`.
**None** of `k8s`, `deploy`, `deployment`, `manifests`, `helm`, `.helm`,
`charts`, or `kubernetes` are present — confirmed, not assumed from the
brief's recollection. Any `.yaml`/`.yml` file under a directory with any of
those names is walked by `_iter_config_files` exactly like every other
config file today.

Verified empirically (real `find_config_references()` call, Investigation
043's own method) against a realistic Deployment manifest:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: binder-campaign-dps-sync
  labels:
    app: binder
spec:
  template:
    spec:
      containers:
        - name: binder
          image: registry.example.com/acme/campaign-dps:1.4.2
          command: ["./run.sh", "--upstream=campaign-dps"]
          env:
            - name: UPSTREAM_SERVICE
              value: "campaign-dps"
          envFrom:
            - configMapRef:
                name: campaign-dps-config
```

Result — **3** hits, all `dst_repo_name="campaign-dps"`:

| Line | `key` | Correct? |
|------|-------|----------|
| `image: registry.example.com/acme/campaign-dps:1.4.2` | `image` | True positive — the structural signal this design targets |
| `command: ["./run.sh", "--upstream=campaign-dps"]` | `command` | **False positive** — a shell arg string, not a coupling declaration |
| `value: "campaign-dps"` | `value` | **False positive** — an env var's free-text value; `value:` is an extremely generic key present in countless unrelated YAML shapes |

**Confirmed: the identical self-name-token-pollution class Investigation
043 found for GitHub Actions exists here too**, via the same generic
per-line scanner, for the same structural reason (no directory/filename
carve-out exists for K8s manifests either). One informative negative:
`envFrom.configMapRef.name: campaign-dps-config` did **not** match —
`_TOKEN_SPLIT` treats hyphens as token-internal characters, so
`campaign-dps-config` is one token, not equal to `campaign-dps`. Real K8s
naming conventions (suffixing shared resource names) mean `configMapRef`/
`secretRef` names structurally tend to *not* false-positive via this exact
mechanism today — a relevant, empirically-grounded input to Step 4's field
scope decision, not assumed.

**This settles the investigation's shape, per the brief's own stated
test**: a real, confirmed latent defect exists, so this is
"design new capability + fix a live precision defect," not "capability
alone needing 037/040-style cost justification." The defect-fix argument
stands on its own merit regardless of Step 3's live-signal finding below.

## Step 3 — Real signal: zero, matching Investigation 043's pattern exactly

Checked all 16 real repos (11 `Campaign Project` members, 4 same-origin
`campaign-dps` worktree siblings, `workgraph` itself) for: a `k8s`/`deploy`/
`deployment`/`manifests`/`helm`/`.helm`/`charts`/`kubernetes` directory, or
any `.yaml`/`.yml` file anywhere containing a top-level
`kind: Deployment|StatefulSet|Job|CronJob|Service|DaemonSet|Pod`:

| Repo | K8s-shaped directory | `kind:` manifest files |
|------|----------------------|--------------------------|
| avengers | none | 0 |
| binder | none | 0 |
| campaign-admin-be | none | 0 |
| campaign-ai-dlc | none | 0 |
| campaign-dps (+ 4 same-origin siblings) | none | 0 |
| datasnack | none | 0 |
| datasnack-batch | none | 0 |
| dt-lambda | none | 0 |
| offer-selector-service | none | 0 |
| tasker | none | 0 |
| user_survey | none | 0 |
| workgraph (this repo) | none | 0 |

**Zero K8s manifests anywhere in the real workspace** — not assumed to
mirror Investigation 043's CI finding, checked fresh exactly as the brief
required, and it does turn out identical: this real workspace (a set of
services under active local development, not yet deployed via CI or K8s
manifests checked into these particular repos) simply has no orchestration
config of any kind committed anywhere, CI or K8s alike.

## Step 4 — Hit pattern design: `image:` only, explicit reasoning for what's excluded

**In scope (v1)**: `image:` fields on list items under a `containers:` or
`initContainers:` key, anywhere in the file — the direct structural analog
of compose's already-shipped `services.<name>.image` field. Reuses
`_compose_hit`'s existing token-match helper unchanged (no new regex
needed, unlike Investigation 043's `uses:` pattern which needed
owner/repo-structure extraction — an image string is matched by the exact
same whole-token-equality convention every other `config_reference` source
already uses).

**Explicitly out of scope for v1, with reasoning** (the brief asked this be
reasoned through, not assumed):

- **`env`/`envFrom` values** (including the `value:` false positive found
  in Step 2): an environment variable's value is free-text application
  configuration a human could set to anything — unlike `image:` (a
  structural, executable fact: "this pod runs artifact X"), a `value:`
  containing a member's name is not itself a declared coupling reference,
  it's incidental text, the same class as GitHub Actions' `run:`/`name:`
  false positives. Matching it would reintroduce exactly the imprecision
  Step 2 found, not close it.
- **`configMapRef`/`secretRef` names**: these reference same-namespace K8s
  objects (ConfigMaps/Secrets), not other repos — they don't cross repo
  boundaries the way an image registry reference or a `uses:` does. Step
  2's empirical finding reinforces this is also low-value even
  mechanically: real naming conventions (`<service>-config` suffixing)
  mean these don't token-match a bare member name anyway.
- **`command:`/`args:` arrays** (the other Step 2 false positive): shell
  invocation text, structurally identical to GitHub Actions' `run:` — a
  deploy script mentioning a sibling by name is not a declared reference.

**Multi-document files**: unlike compose (always single-document) and
GitHub Actions workflows (always single-document), K8s manifests are
routinely `---`-separated multi-document files. The field-aware parser
must reset all tracked state (current `containers:`/`initContainers:`
block, list index) on every bare `---` line — a genuinely new
consideration beyond what either prior field-aware parser needed, stated
explicitly rather than silently assumed to be a non-issue.

**`key` shape**: `f"{list_kind}[{index}].image"` (e.g.
`containers[0].image`, `initContainers[1].image`) — deliberately not the
full K8s object path (`spec.template.spec.containers[0].image`), mirroring
compose's own shallow `services.<name>.image` convention rather than
over-specifying. Opportunistically tracking the enclosing `kind:` value
(a cheap, top-level, single-key read per `---` document) to prefix the key
(`Deployment.containers[0].image`) is a nice-to-have left for
implementation judgment, not a requirement — it adds no precision (the
structural `containers:`/`image:` shape is already a sufficient signal on
its own) and would silently degrade to absent/empty for Helm templates
that template the `kind:` value itself (`kind: {{ .Values.kind }}`).

## Step 5 — Routing: content-based, not filename/directory-based — a genuinely new mechanism

Compose files route by filename (`_is_compose_file`); GitHub Actions
workflows route by fixed directory (`_is_workflow_file`, `.github/workflows/`
is the only place GitHub itself will ever look). **K8s manifests have no
equivalent fixed location or filename convention** — `k8s/`, `deploy/`,
`manifests/`, `charts/templates/`, or even a repo's root are all real,
common choices. Filename/directory-based routing cannot work here.

**Recommended mechanism**: a cheap content pre-check — does the file
contain any line matching `^\s*(containers|initContainers)\s*:\s*$`? If
yes, route the whole file to the new field-aware parser (same
mutually-exclusive-bucket model compose/workflows already use, just
decided from content instead of the path). If no, the file keeps using the
existing generic per-line scan, completely unchanged — an ordinary Spring/
properties/compose-unrelated YAML file is unaffected either way.

Accepted, stated risk: a non-K8s YAML file that happens to define its own
unrelated top-level `containers:` key would also be diverted away from the
generic scan. Judged low-probability (`containers:` is an uncommon key
outside Kubernetes/K8s-adjacent tooling; compose already uses `services:`,
not `containers:`, so there's no collision with the file type most likely
to have called it something else) and, if wrong, `_is_comment` and every
other generic-scan behavior would otherwise have applied to that file's
`containers:` block anyway — not a new bug class, an accepted
misclassification risk of the same shape as Investigation 022's documented
one-URI-per-file limitation.

## Step 6 — Attachment: extend `config_reference`, do not add a new edge type

**Recommend extending `config_reference`** (reuse `ConfigHit`), identical
conclusion to Investigation 043 and for the identical reason: this is
structurally the same fact every other `config_reference` source already
represents (a config file literally names another member repo), and a
third edge type for a third file format would fragment what's already one
coherent category rather than add real distinguishing value the `key`
field doesn't already provide.

## Step 7 — ADR boundary (verified fresh, not assumed to transfer)

| ADR | Question | Answer |
|-----|----------|--------|
| [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md) (parsing boundary) | Does reading K8s manifest YAML for image references cross into "language parsing"? | **No amendment needed — arguably the clearest fit yet.** Kubernetes manifests are *definitionally* declarative resource manifests (the word is in ADR-0021's own category name: "Interface-definition / manifest parsing... Reading a constrained declarative file for coordinates"). No control flow, no AST — reading a `containers:` list for an `image:` string is squarely this category, the same one covering `package.json`/OpenAPI/compose |
| [ADR-0002](../architecture/adr/0002-plugin-model.md) (plugin model) | Does this cross the CodeGraph/Graphify subprocess boundary? | **Not applicable, confirmed.** Same as 043: in-process Python over already-read YAML text, no subprocess, no plugin protocol |
| [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md) (cross-repo scope) | Inference, or surfacing an already-declared reference? | **Stays in scope, no amendment.** A literal `image:` string is a declared coordinate the manifest's author wrote — `confidence=1.0`, no heuristic scoring, matching every existing `config_reference` hit |

No new ADR, no amendment — the same clean outcome Investigation 043 found,
independently re-verified rather than assumed to transfer automatically
(per the brief's explicit instruction).

## Step 8 — One concrete recommendation

**Recommend building this**, reasoning independently re-derived rather
than copied from Investigation 043 — though it lands in the same place:

1. **The defect-fix argument stands alone, regardless of Step 3's
   zero-signal finding** (per the brief's own explicit framing, confirmed
   applicable here): Step 2 proved the generic scanner already walks any
   K8s-shaped YAML file today and already produces false positives
   (`command:`, generic `value:`) the moment any of the 16 currently
   manifest-free real repos adds one mentioning a sibling by name in a
   deploy script or env value — a live exposure waiting on an ordinary
   future event (any of these actively-developed services adopting K8s
   deployment manifests), not a hypothetical.
2. **A defect-only fix (excluding K8s files from scanning entirely)
   would be a net regression**, not a neutral choice: the generic scanner
   already correctly extracts the one legitimate signal (`image:`) today,
   by coincidence, exactly as it already correctly extracted GitHub
   Actions' `uses:`/`repository:` hits before Investigation 043's fix.
   Simply excluding the file type would destroy that already-working
   signal along with the false positives — the same reasoning that led
   043 to build a field-aware extractor rather than an exclusion, applied
   here independently rather than assumed to transfer.
3. **Cost is low**, by design: the K8s parser needs less new logic than
   Investigation 043's GitHub Actions one — no owner/repo regex extraction
   is required at all, since `image:` values reuse the existing
   `_compose_hit` token-match helper verbatim. The only genuinely new
   surface is the containers-list indent-tracking and the multi-document
   `---` reset, both bounded, well-understood extensions of the
   `_compose_service_hits`/`_workflow_uses_hits` pattern already shipped
   twice in this file.

**What would change this recommendation**: nothing found this session,
stated for completeness matching this series' convention. If a future
re-check still finds zero K8s adoption *and* a reviewer judges the
dormant false-positive risk acceptable to leave unfixed indefinitely, the
calculus would shift toward Investigation 040's deferral posture — not
the case today, for the same reason it wasn't the case for 043: the
defect already exists in running code regardless of whether new capacity
is ever exercised.

## Non-goals

- **No Helm template rendering or value substitution.** Only literal,
  statically-readable image strings are matched — no evaluation of
  `{{ .Values.x }}` expressions. Note the distinction stated plainly: if a
  member's repo name is spelled out **literally** in the raw file text
  adjacent to templated syntax (e.g. a hardcoded image name with a
  templated registry/tag), reading that literal substring is not
  "rendering" the template — it's the same literal-text-reading every
  other scanner in this module already does, not expression evaluation.
- **No Kustomize overlay resolution.** `kustomization.yaml`
  patches/overlays are not merged or resolved; only literal `image:`
  fields as they appear in whatever file is scanned.
- **No live cluster introspection.** No `kubectl`, no API server calls —
  static file reading only, matching this module's existing posture
  everywhere else.
- **No non-Kubernetes orchestration manifests** (Nomad job specs, ECS task
  definitions) in this pass — structurally similar problems, different
  syntax entirely, deferred to a separate future investigation if real
  signal for either ever appears (Step 3 found none for either, though
  neither was explicitly directory-checked this session — a residual
  worth naming, not a claim of exhaustive coverage).

## Non-goals not relitigated

Consistent with Investigation 043 and every other Phase 10 investigation:
scanner-only, reuses `config_reference` and `find_config_references`'s
existing call path — no change to `correlate_group`'s shape, no change to
ADR-0029 same-origin suppression (already applies uniformly regardless of
source file type), no change to freshness/context assembly.
