# Investigation 029 — Terraform `module` block feasibility

| Field | Value |
|-------|-------|
| Status | **No `.tf` files at all in the Campaign fixture set** — not even the already-shipped `required_providers` parser has a live fixture, let alone `module` blocks. Defer indefinitely (not "never"); revisit if a member repo adopts Terraform. Steps 2–3 (registry-vs-local-vs-git classification; cross-repo registry-source overlap check) **not run** — no fixture to classify |
| Date | 2026-07-30 |
| Scope | Whether Phase 10's one remaining deferred item — Terraform `module "..." { source = ... }` matching — is worth building *at all*, given real Campaign checkouts. Does **not** re-test `find_terraform_provider_dependencies`/`_parse_tf_required_providers` (already shipped, working, out of scope per this investigation's brief). No code, no ADR, no parser |
| Related | [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md) Phase 10 deferred list, [Investigation 026](investigation-026-protobuf-grpc-contract-match-feasibility.md) (same shape: real-signal check before building, "no signal" as a complete outcome; Investigation 026 itself cites Investigation 004's empty expected-set finding as the precedent for this being a valid, non-failure deliverable class) |
| Method | Re-derived the live repo universe from `workgraph doctor` + the daemon's own `workgraph.sqlite3` `repositories` table (not assumed from any prior session's list); `find -iname '*.tf'` (no prune needed — zero hits) across every registered repo |
| Next free ID at start | Investigation 029 (confirmed: `investigation-028-exception-handling-audit.md` is the highest existing file in `docs/decisions/`) |

## Member-list re-derivation (do not assume prior sessions)

`workgraph doctor` (run first, per the brief) reports **`split_brain=True`**
between two data_dirs — this repo's own local `.workgraph-data` (cli/mcp
surfaces, `schema_version=6`, unrelated to Campaign) and the daemon's real
data_dir at `~/Library/Application Support/workgraph` (`schema_version=9`).
The daemon surface is the one holding the real, live-discovered repo set
(Investigation 027's finding — `repo_groups=0`/`cross_repo_edges=0` there
too, unchanged since that investigation; recovery still not run, not this
investigation's concern).

Queried the daemon's `repositories` table directly (`sqlite3
"$data_dir/workgraph.sqlite3" "SELECT id, path, status FROM repositories"`):
**15 active rows**, matching Investigation 027's confirmed count exactly —
no further drift since that investigation closed:

| Repo | Path |
|------|------|
| avengers | `~/Desktop/Campaign Project/avengers` |
| binder | `~/Desktop/Campaign Project/binder` |
| campaign-admin-be | `~/Desktop/Campaign Project/campaign-admin-be` |
| campaign-ai-dlc | `~/Desktop/Campaign Project/campaign-ai-dlc` |
| campaign-dps | `~/Desktop/Campaign Project/campaign-dps` |
| campaign-dps-mtv | `~/Desktop/Campaign Project/campaign-dps-mtv` |
| campaign-dps-oneapp | `~/Desktop/Campaign Project/campaign-dps-oneapp` |
| datasnack | `~/Desktop/Campaign Project/datasnack` |
| datasnack-batch | `~/Desktop/Campaign Project/datasnack-batch` |
| dt-lambda | `~/Desktop/Campaign Project/dt-lambda` |
| offer-selector-service | `~/Desktop/Campaign Project/offer-selector-service` |
| tasker | `~/Desktop/Campaign Project/tasker` |
| user_survey | `~/Desktop/Campaign Project/user_survey` |
| LLD-Practice | `~/Movies/LLD-Practice` |
| workgraph | `~/dev/workgraph` (this repo) |

Scanned all 15, not just the 13 Campaign-path checkouts Investigation
026/027 focused on — Terraform isn't presumptively Campaign-only the way
gRPC-in-a-known-microservice-fleet was, and `find` across two extra repos is
free. `~/Desktop/Campaign Project/graphify-out` and `.../opt` exist on disk
but are not registered in `repositories` (not git repos / not discovered) —
excluded, consistent with prior investigations' scope.

## Step 1 — Does any real repo even have `module` blocks?

Ran `find <repo> -iname '*.tf'` (case-insensitive, no prune needed) against
every one of the 15 live repos before even reaching for `module "`:

| Repo | `*.tf` file count |
|------|-------------------:|
| avengers | 0 |
| binder | 0 |
| campaign-admin-be | 0 |
| campaign-ai-dlc | 0 |
| campaign-dps | 0 |
| campaign-dps-mtv | 0 |
| campaign-dps-oneapp | 0 |
| datasnack | 0 |
| datasnack-batch | 0 |
| dt-lambda | 0 |
| offer-selector-service | 0 |
| tasker | 0 |
| user_survey | 0 |
| LLD-Practice | 0 |
| workgraph | 0 |

**Total: 0 `.tf` files anywhere in the live universe.** A repeat pass with
`grep -rln 'module "' --include="*.tf"` per the brief's literal command is
necessarily also 0 for the same reason — there is no `*.tf` file for the
`--include` filter to match against in the first place.

This is a stronger negative than Investigation 026's gRPC finding: that
investigation found 0 `.proto` files but real gRPC-adjacent manifests were at
least conceivable per-ecosystem. Here, the **already-shipped**
`find_terraform_provider_dependencies`/`_parse_tf_required_providers`
parser — which has been live since Phase 10 slice 1 — has never had a real
fixture to run against in this fixture set either. The `module`-block
question doesn't get to Step 2's local-vs-registry-vs-git classification
because there is no Terraform in this codebase at all, full stop.

Per the brief: **stop here.**

## Steps 2–3 — Not run

Per the investigation brief: when Step 1 is empty across every member repo,
stop before classification (Step 2) or cross-repo overlap checking (Step 3).
No `source =` values exist anywhere to classify as registry / local-path /
git-source. No overlap check possible with zero data points. Speculating
about a hypothetical future Terraform-using repo is explicitly out of scope,
same as Investigation 026's posture.

## Concrete recommendation (not a menu)

**Defer Terraform `module`-block matching indefinitely.** There is no `.tf`
file, let alone a `module` block, anywhere in the live 15-repo universe to
validate a design against — not even the kind of partial signal Investigation
026 at least considered checking for (gRPC deps without `.proto`, or
vice versa). This is the same "defer, not decline" posture as Investigation
026's gRPC outcome, not "considered, declined" — declining would require
having seen real local-vs-registry-vs-git evidence and judged it unsuitable,
which Step 1's zero result never reached. Revisit only when at least one
member repo (or a deliberately added fixture) ships real `.tf` files with
`module` blocks — then resume at Step 2 (source-string classification)
before writing a recommendation on registry-vs-local-vs-git scope, let alone
an implementation prompt.

This closes Phase 10's one remaining open item as **deferred**, mirroring
Investigation 026's exact wording convention — not "blocked on a decision"
(there was never a decision to make without data) and not "considered,
declined" (nothing was evaluated and rejected; there was nothing to evaluate).

## Explicit non-actions

- No change to `src/workgraph/graph/manifests.py` (no `module`-block parser,
  no widening of `find_terraform_provider_dependencies`'s scope).
- No new ADR.
- No source-string classification regex (registry shorthand / registry-host
  path / local relative path / git source) — there was nothing to classify.
- No speculation about which member repo might adopt Terraform next.

## Hit / miss

| Check | Result |
|-------|--------|
| Re-derived member list from live daemon state (did not trust prior session's list) | **Hit** — 15 repos via `workgraph doctor` + direct `repositories` table query, matching Investigation 027's count exactly, no drift |
| Scanned full live universe (15 repos), not just the 13-repo Campaign subset | **Hit** — broader than strictly required, at negligible cost |
| Step 1 (`*.tf` existence) checked before Step 1's literal `module "` grep | **Hit** — 0 `.tf` files makes the literal grep command moot; reported as such rather than running a no-op grep for form's sake |
| Stopped without Steps 2–3 when Step 1 was empty | **Hit** |
| One concrete recommendation, not a menu | **Hit** — defer indefinitely, explicitly distinguished from "declined" |
