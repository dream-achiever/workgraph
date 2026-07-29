# Investigation 026 — protobuf/gRPC `contract_match` feasibility

| Field | Value |
|-------|-------|
| Status | **No real gRPC/protobuf signal in the Campaign fixture set.** Defer indefinitely (not “never”); revisit if a member repo adopts gRPC. Steps 2–3 (CodeGraph call-site probes; provider-side `.proto` extraction design) **not run** — no fixture to validate against |
| Date | 2026-07-30 |
| Scope | Whether Phase 10’s deferred protobuf/gRPC `contract_match` item is worth building *at all*, given real Campaign checkouts. Does **not** re-litigate ADR-0021 (`.proto` already accepted as interface-definition parsing). No code, no ADR, no parser |
| Related | [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md), [ADR-0023](../architecture/adr/0023-contract-match-via-codegraph.md) (method template for a future Step 2, not exercised here), [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md) Phase 10 deferred list, Investigation 004 (“no signal” is a valid deliverable) |
| Method | Re-derived the Campaign member universe from the live daemon DB (not last session’s assumed group list); `find` for `*.proto` and independent manifest greps for gRPC coordinates in every Campaign-path checkout |
| Next free ID at start | Investigation 026 (confirmed: `investigation-025-production-install-mechanism.md` is the highest existing file in `docs/decisions/`) |

## Member-list correction (do not assume prior sessions)

Investigation 019 left a live group named **"Campaign Project"** (11 repos) on the
Application Support data_dir with 978 `cross_repo_edges`. **That group is gone
today:**

| Source | Finding |
|--------|---------|
| `~/Library/Application Support/workgraph/workgraph.sqlite3` | `repo_groups=0`, `repo_group_members=0`, `cross_repo_edges=0` (schema still at migration 9) |
| Campaign `workgraph.toml` | `data_dir` still points at Application Support; `discovery.roots` narrowed to three paths (`campaign-dps`, `binder`, `datasnack`) |
| `.cursor/mcp.json` | Still sets `WORKGRAPH_GROUP=Campaign Project` (stale relative to empty `repo_groups`) |
| Stale `~/Desktop/Campaign Project/.workgraph-data/workgraph.sqlite3` | Group `campaign` with 5 members only — not used as the primary scan set |

**Scan set used instead:** every path under `~/Desktop/Campaign Project/` that is
currently registered in the live `repositories` table (13 checkouts, including
the two `campaign-dps` worktrees). This is the same Campaign universe prior
investigations used, plus worktrees discovered since — not a guessed subset,
and not limited to the empty `repo_groups` row.

Repos scanned: `avengers`, `binder`, `campaign-admin-be`, `campaign-ai-dlc`,
`campaign-dps`, `campaign-dps-mtv`, `campaign-dps-oneapp`, `datasnack`,
`datasnack-batch`, `dt-lambda`, `offer-selector-service`, `tasker`,
`user_survey`.

(Non-Campaign rows also present in `repositories` — `workgraph` itself and
`LLD-Practice` — were excluded; this investigation is about the Campaign
fixture, not this repo’s own tree.)

## Step 1 — Cheap explanation first: does any real repo use gRPC?

### Signal A — `*.proto` files

`find <repo> … -iname '*.proto'` (pruning `.git`, `node_modules`, `target`,
`.venv`):

| Repo | `*.proto` count |
|------|----------------:|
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

**Total: 0.**

### Signal B — gRPC dependencies in manifests (independent of co-located `.proto`)

| Repo | Maven `io.grpc` in `pom.xml` (file hits) | Go `google.golang.org/grpc` in `go.mod` | Node `@grpc/` / `grpc` in `package.json` | Python `grpcio` in pyproject/requirements |
|------|---:|---:|---:|---:|
| avengers | 0 | 0 | 0 | 0 |
| binder | 0 | 0 | 0 | 0 |
| campaign-admin-be | 0 | 0 | 0 | 0 |
| campaign-ai-dlc | 0 | 0 | 0 | 0 |
| campaign-dps | 0 | 0 | 0 | 0 |
| campaign-dps-mtv | 0 | 0 | 0 | 0 |
| campaign-dps-oneapp | 0 | 0 | 0 | 0 |
| datasnack | 0 | 0 | 0 | 0 |
| datasnack-batch | 0 | 0 | 0 | 0 |
| dt-lambda | 0 | 0 | 0 | 0 |
| offer-selector-service | 0 | 0 | 0 | 0 |
| tasker | 0 | 0 | 0 | 0 |
| user_survey | 0 | 0 | 0 | 0 |

A broader secondary pass (`grep -li grpc` across `pom.xml` / `go.mod` /
`package.json` / `pyproject.toml` / `requirements*.txt` / `Cargo.toml` /
`build.gradle*`, same prune set) also returned **no hits in any repo**.

**Both independent signals are zero.** The cheap explanation (“none of these
repos use gRPC / ship protobuf IDL”) is **confirmed**, not ruled out.

## Steps 2–3 — Not run

Per the investigation brief: when Step 1 is empty across every member repo,
stop. No CodeGraph stub/call-site probes (ADR-0023 Step-0 style). No
provider-side `.proto` regex design. Speculating about a hypothetical future
repo is explicitly out of scope.

ADR-0021 already allows `.proto` as interface-definition parsing; that
permission is unchanged and unused until a real fixture exists.

## Concrete recommendation (not a menu)

**Defer protobuf/gRPC `contract_match` indefinitely.** There is no real Campaign
fixture to validate an implementation against today. Revisit only when at least
one member repo (or a deliberately added fixture) ships either `*.proto` files
or a gRPC client/server dependency — then resume at Step 2 (CodeGraph indexing
of generated stubs + call-site evidence) before writing an ADR parallel to
ADR-0023 or an implementation prompt.

This is a complete investigation outcome in the same class as Investigation
004’s empty expected-set / “no signal” findings — not a failed investigation.

## Explicit non-actions

- No change to `src/workgraph/graph/contracts.py`, `codegraph_routes.py`,
  `openapi_paths.py`, or `route_match.py`.
- No new ADR.
- No `.proto` parser.
- No speculation about generated-stub indexing failure modes (would require a
  real stub to probe).

## Hit / miss

| Check | Result |
|-------|--------|
| Re-derived member list from live state (did not trust prior session’s group) | **Hit** — noted empty `repo_groups`; scanned live Campaign `repositories` paths |
| Signal A (`*.proto`) empty across all scanned repos | **Hit — 0** |
| Signal B (gRPC coords in manifests) empty across all scanned repos | **Hit — 0** |
| Stopped without Steps 2–3 when both signals empty | **Hit** |
| One concrete recommendation, not a menu | **Hit** — defer indefinitely; revisit on adoption |
