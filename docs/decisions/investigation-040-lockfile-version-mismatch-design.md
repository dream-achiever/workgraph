# Investigation 040 — Lockfile-based dependency version-mismatch detection: design

| Field | Value |
|-------|-------|
| Status | **Design complete, recommend indefinite deferral (not "never")** — real signal is worse than Investigation 037's: the dominant live ecosystem (Maven, 9/11 Campaign repos, effectively 100% of live `shared_dependency` edges) has no standard lockfile at all, structurally excluding it regardless of cost; the one ecosystem with a viable lockfile format (npm, 1/11 repos) has zero comparable cross-repo pairs today. Unlike Investigation 037, this feature's cost is not uniformly low (format-specific parsing per ecosystem), so the "build anyway despite weak signal" call does not transfer. Design (attachment point, ADR boundary) completed anyway per this brief's explicit instruction, so it's ready the moment real signal changes |
| Date | 2026-08-01 |
| Scope | Design/feasibility only: real-signal check across the live workspace, per-ecosystem lockfile format assessment, comparison-mechanism design, attachment-point decision, ADR-boundary analysis. **No code, no ADR filed, no parser written** |
| Related | [Investigation 037](investigation-037-codeowners-ownership-annotation-design.md) (structural precedent, contrasting cost/signal outcome), [Investigations 026](investigation-026-protobuf-grpc-contract-match-feasibility.md)/[029](investigation-029-terraform-module-block-feasibility.md) (zero-real-signal deferral precedent, the closer match here), `graph/manifests.py`, `graph/correlate.py`, [ADR-0021](../architecture/adr/0021-parsing-boundary-interface-defs.md), [ADR-0002](../architecture/adr/0002-plugin-model.md), [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md) |
| Method | Re-derived live repo universe from `workgraph doctor` + daemon `repositories`/`repo_group_members` tables directly; checked all 5 manifest formats at repo root across all 17 registered / 11 Campaign-Project-group repos; checked every plausible lockfile per ecosystem actually present; queried the live daemon's `cross_repo_edges` table directly for real `shared_dependency` coordinate strings to confirm ecosystem distribution empirically, not by assumption; inspected the one real `package-lock.json` fixture's actual JSON structure directly (`python3 -c "json.load(...)"`) rather than assuming a shape from memory; re-read `manifests.py::parse_repo_dependencies`/`shared_dependency_pairs` and `correlate.py`'s edge-construction block fresh |
| Next free ID at start | Investigation 040 (confirmed: `investigation-039-repo-key-bridge-debugging-friction-only.md` is the highest existing file in `docs/decisions/`) |

## Architecture confirmations (prompt claims, re-verified)

| Claim | Verified? | Source |
|-------|-----------|--------|
| `parse_repo_dependencies` reads only declared ranges from 5 manifest formats, root-only (except Terraform) | **Yes** | `manifests.py:33-53` — fixed-filename parsers at repo root only; `pom.xml`, `package.json`, `pyproject.toml`, `go.mod`, `Cargo.toml` |
| `correlate.py`'s edge block carries `src_version`/`dst_version` in `evidence`, both manifest-declared | **Yes** | `correlate.py:189-211` — `dep_a.version`/`dep_b.version`, sourced from `DeclaredDependency.version`, which every one of the 5 parsers fills from the manifest's own declared range/pin, never a resolved value |
| No lockfile format parsed anywhere today | **Yes** | Zero hits for `.lock`/lockfile filenames anywhere in `manifests.py` or `graph/` |
| `shared_dependency_pairs` matches purely by `coordinate` string, no version comparison | **Yes** | `manifests.py:371-388` — groups `DeclaredDependency`s by `dep.coordinate` across repos, emits every pairwise combination for a shared coordinate regardless of version |
| Live repo universe still matches Investigation 037/038 (17 registered, 11 in `Campaign Project`) | **Yes, no drift** | Direct `repositories`/`repo_group_members` query, identical set |

## Step 1 — Real signal: manifest and lockfile presence across the live workspace

Manifest presence at repo root, all 11 `Campaign Project` group members plus the 2 non-member `campaign-dps-*` siblings and `LLD-Practice`/`workgraph` for completeness:

| Repo | Manifest present | In `Campaign Project` group? |
|---|---|:---:|
| avengers | *(none recognized)* | Yes |
| binder | `pom.xml` | Yes |
| campaign-admin-be | `pom.xml` | Yes |
| campaign-ai-dlc | *(none recognized)* | Yes |
| campaign-dps | `pom.xml` | Yes |
| campaign-dps-mtv | `pom.xml` | No (registered only) |
| campaign-dps-oneapp | `pom.xml` | No (registered only) |
| campaign-dps-inbound | `pom.xml` | No (registered only) |
| campaign-dps-outbound | `pom.xml` | No (registered only) |
| datasnack | *(none recognized)* | Yes |
| datasnack-batch | *(none recognized)* | Yes |
| dt-lambda | `pom.xml` | Yes |
| offer-selector-service | `pom.xml` | Yes |
| tasker | `pom.xml` | Yes |
| user_survey | `package.json` | Yes |
| LLD-Practice | *(none recognized)* | No (no group) |
| workgraph | `pyproject.toml` | No (own `workgraph-self` group; 0 cross-repo edges regardless — Investigation 037/038's precedent) |

**9 of 11 Campaign Project members are Maven (`pom.xml`)** — confirmed empirically, not assumed: queried the live daemon's `cross_repo_edges` table directly for real `shared_dependency` coordinate strings (`SELECT src_ref FROM cross_repo_edges WHERE edge_type='shared_dependency'`), and every single one is a `groupId:artifactId` Maven coordinate (`com.dt.boot:dt-boot-core`, `com.fasterxml.jackson.core:jackson-core`, `ch.qos.logback:logback-classic`, …). **The dominant real ecosystem, by far, is exactly the one the brief already flagged as having no standard single lockfile file.**

**Lockfile presence, checked only where the corresponding manifest exists** (per the brief's explicit instruction not to check for a lockfile with no manifest):

| Ecosystem | Manifest repos | Lockfile checked | Result |
|---|---:|---|---|
| Maven (`pom.xml`) | 9 (5 in-group) | *(no standard lockfile file exists in this ecosystem — see below)* | **N/A, structurally excluded** |
| npm (`package.json`) | 1 (`user_survey`) | `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml` | **`package-lock.json` present** (lockfileVersion 3); `yarn.lock`/`pnpm-lock.yaml` absent |
| Python (`pyproject.toml`) | 1 (`workgraph`, not in Campaign group) | `uv.lock`, `poetry.lock` | `uv.lock` present (workgraph's own tooling) — but single-repo group, zero cross-repo relevance |
| Go (`go.mod`) | 0 | `go.sum` | **N/A — zero `go.mod` anywhere in the live workspace** |
| Rust (`Cargo.toml`) | 0 | `Cargo.lock` | **N/A — zero `Cargo.toml` anywhere in the live workspace** |

Quick sanity check for any Maven-adjacent lockfile-like file in three real `pom.xml` repos (`binder`, `campaign-dps`, `tasker`) — `find <repo> -maxdepth 1 -iname "*lock*"` — **zero hits in all three**, confirming Maven's own ecosystem genuinely has nothing resembling a lockfile here, not just that this brief didn't think to check the right filename.

**Net: the only ecosystem with both a manifest and a resolvable lockfile format anywhere in the live, cross-repo-relevant workspace is npm, and it has exactly one repo (`user_survey`).** `shared_dependency_pairs()` requires **two** repos sharing a coordinate to produce an edge at all — with only one npm repo in the group, there is currently no possible npm `shared_dependency` edge to attach a resolved-version comparison to, even if the parser existed today.

## Step 2 — Per-ecosystem lockfile format assessment

- **npm → `package-lock.json`**: real fixture inspected directly (`user_survey`, lockfileVersion 3). Declared range lives at `packages[""].dependencies["<name>"]` (e.g. `"@angular/core": "^20.3.3"` — matches `package.json` exactly, as expected). **Resolved version lives at `packages["node_modules/<name>"].version`** (e.g. `20.3.25` for the same package) — confirmed by direct JSON inspection, not assumed. `yarn.lock`/`pnpm-lock.yaml` have structurally different (non-JSON) formats and zero real fixtures in this workspace to design against — out of scope for v1 even if npm itself were in scope.
- **Python → `uv.lock` / `poetry.lock`**: both are TOML, and this codebase already parses TOML for `pyproject.toml`/`Cargo.toml` (`tomllib`, confirmed via existing `manifests.py` imports) — mechanically the easiest ecosystem to add. Zero real fixture in Campaign; `workgraph`'s own `uv.lock` is real but single-repo-group-irrelevant, identical dead-end Investigation 037 already found for CODEOWNERS on this same repo.
- **Go → `go.sum`**: brief's own question — does it carry resolved version strings or only hashes? **No real `go.mod`/`go.sum` fixture exists anywhere in this workspace to verify empirically**, stated honestly rather than fabricating a test. Reasoning from Go's documented `go.sum` format only: each line is `<module> <version> <hash>` (plus a second `<module> <version>/go.mod <hash>` line per module) — the version **is** present as a plain second field, not hash-only, so this ecosystem would be technically resolvable if a real fixture existed. Moot here: zero `go.mod` anywhere, so ruling it in or out technically changes nothing for v1.
- **Rust → `Cargo.lock`**: TOML, `[[package]] name = "..." version = "..."` per entry — same tooling precedent as `uv.lock`. Zero real fixture.
- **Maven → no standard lockfile**: confirmed both by the brief's own framing and by direct inspection (zero lockfile-like files in three real `pom.xml` repos). Maven dependency resolution is deterministic from the POM tree plus any parent/BOM `dependencyManagement`, or requires invoking `mvn dependency:tree` — the latter crosses into running the ecosystem's own tooling, explicitly excluded (Step 7 non-goals; also see ADR-0020 boundary below). **Ruled out for v1 on structural grounds, independent of cost** — there's nothing to parse.

## Step 3 — Comparison mechanism design (for npm, the only technically-viable-with-real-signal candidate)

Re-read `shared_dependency_pairs()` (`manifests.py:371-388`) before deciding: it already matches purely by `coordinate` string across `by_repo: dict[str, list[DeclaredDependency]]`, producing every pairwise `(repo_a, repo_b, dep_a, dep_b)` for a shared coordinate. **No new matching algorithm is needed** — a resolved-version lookup is a side table, not a new correlator:

1. Alongside the existing `deps_by_repo` build in `correlate.py` (~line 176-183), build a new `resolved_versions_by_repo: dict[str, dict[str, str]]` — for each repo with a supported lockfile present, parse it once into `{coordinate: resolved_version}`, keyed by the *same* coordinate strings `parse_repo_dependencies` already produces (npm's `dependencies`/`packages` key **is** the same string as `package.json`'s declared-dependency name — confirmed from the real fixture above, no re-mapping needed).
2. Inside the existing `for a, b, dep_a, dep_b in shared_dependency_pairs(deps_by_repo):` loop (`correlate.py:189`), look up `resolved_versions_by_repo.get(a, {}).get(dep_a.coordinate)` and the `b`/`dep_b` equivalent — `None` when that repo has no lockfile or the coordinate isn't in it (a lockfile can omit an entry the manifest declares, e.g. an optional/platform-specific dependency).
3. No new comparison layer, no new edge type (see Step 4) — this is a two-line addition to an existing loop, once the per-repo lockfile parse exists.

## Step 4 — Where does this attach?

**Recommend extending the existing `shared_dependency` edge's `evidence` dict, not a new edge type** — reasoning grounded in what the two facts actually represent, not assumed from the schema shape alone:

- A resolved-version comparison is **additional evidence about the same relationship** `shared_dependency_pairs()` already found (same coordinate, same repo pair) — not a structurally different relationship the way `contract_match` (route matching) differs from `config_reference` (config-token matching). It answers "how divergent is this already-known shared dependency," not "is there a new kind of coupling here."
- `CrossRepoEdge.evidence` is already a free-form JSON blob, already carrying `src_version`/`dst_version` for the declared range (`correlate.py:201-209`) — exactly the field this extends, not a new mechanism.
- A separate edge type would double the edge count for every `shared_dependency` pair (one `shared_dependency` row, plus a redundant `version_mismatch` row for the identical repo pair/coordinate) for no benefit — the same coordinate-match confidence (`1.0`) applies to both; there's nothing a second row would express that a richer `evidence` dict on the existing row can't.
- **Confidence semantics stay unchanged** (`1.0` — the coordinate match is still certain); the *interestingness* of a resolved-version divergence is a ranking/consumer concern, not a correlation-confidence concern — matches how `contract_match`'s `0.85` reflects match-precision uncertainty, not signal importance, elsewhere in this same file.

Concrete shape: add `src_resolved_version`/`dst_resolved_version` keys to the existing evidence dict, `None` (not omitted) when that side's lockfile wasn't found or didn't cover that coordinate — same "didn't look vs. looked and found nothing" honesty distinction this codebase already applies elsewhere (Principle 7).

## Step 5 — ADR boundary

| Boundary | Verdict |
|---|---|
| **ADR-0021** (parsing boundary) | **Cleanly already in scope — no amendment, not even a close call.** Unlike CODEOWNERS (governance-adjacent, needed real argument), a lockfile is a *more* squarely manifest-adjacent file than the CODEOWNERS case: it's the same "constrained declarative file for coordinates... for correlation" category ADR-0021 already names, feeding the *exact same* `shared_dependency` correlator the existing 5 manifest parsers already feed. This is the easiest ADR-0021 call in this project's history so far — no boundary question to argue. |
| **ADR-0002** (plugin model) | **Not crossed.** In-process file reader, same class as every existing parser in `manifests.py`. No lockfile-ecosystem binary (`npm`, `cargo`, `go`, `mvn`) is invoked — static file parse only. |
| **ADR-0020** (scope/non-goals) | **Not reopened.** A lockfile is literally the ecosystem's own already-completed resolution record, written to disk by `npm install`/`cargo build`/`uv lock` *before* workgraph ever reads it — reading it is "surfacing an already-resolved fact from a file already on disk," the same class as manifest parsing, not inference and not live resolution. Explicitly does **not** invoke `mvn dependency:tree` or any other package-manager binary — the one place this could have drifted toward "running the ecosystem's own tooling" is named and excluded. |
| **ADR-0024** (provenance) | **No amendment needed — genuinely different from Investigation 037's case.** CODEOWNERS introduced a *new* provenance class (`source=local_file`) because it was a wholly new kind of fact. A resolved-version field is additional evidence *inside* an existing `shared_dependency` edge, still surfaced through the same `source=edge_store` provenance every `cross_repo_edges` row already carries — no new class, no amendment. |
| **Conclusion** | **No new ADR, no amendment to any existing ADR.** The cleanest possible ADR outcome across this whole investigation series so far — worth stating plainly rather than searching for a boundary question that isn't there. |

## Step 6 — One concrete recommendation

**Defer indefinitely (not "never")** — a materially different call from Investigation 037's "build anyway despite weak signal," reasoned through independently rather than assumed to transfer:

1. **Real signal here is worse than Investigation 037's.** CODEOWNERS had zero live files but a technically trivial parser ready to go the moment any repo added one. This feature's dominant real ecosystem (Maven, ~100% of live `shared_dependency` edges) is **structurally excluded regardless of future signal** — there's no lockfile to wait for, because Maven doesn't have one without adopting `mvn dependency:tree` (a heavier, explicitly out-of-scope commitment). The one ecosystem that *is* technically viable (npm) has exactly one repo today — not "zero files, ready when one appears" (CODEOWNERS' shape), but "zero *comparable pairs*, needs a second npm repo to join the group before this produces anything at all."
2. **Cost is not uniformly low the way CODEOWNERS' was.** CODEOWNERS was one small parser for one simple line-oriented format. This feature would need per-ecosystem lockfile parsing (npm's nested `packages` JSON map alone is a real, non-trivial walk — confirmed 1,110 entries in the one real fixture inspected) with only npm actually justified by real signal, and even npm's real payoff is currently zero (one repo, no pair).
3. **Design is complete and ready** (Steps 3-5 above) — if a second npm-ecosystem repo joins `Campaign Project` with its own lockfile, or if this org's real Maven practice ever produces something lockfile-equivalent, the design above needs no rework, just implementation.
4. **Reactivation triggers, stated explicitly rather than left vague**: (a) a second npm/Python/Rust/Go repo with a lockfile joins the `Campaign Project` group, giving that ecosystem a real comparable pair; (b) a future, separately-scoped investigation decides Maven's `mvn dependency:tree` invocation is worth the heavier commitment (a different, bigger decision than this one, not pre-judged here).

## Explicit non-goals

- No full dependency-tree/transitive-conflict resolution — only direct, lockfile-declared coordinates for the same coordinates `shared_dependency` already scopes to (matches the existing manifest-parsing precedent: direct entries only, not a transitive graph walk).
- No invoking ecosystem package-manager binaries (`npm`, `cargo`, `mvn`, `go`) to resolve or re-resolve anything live — every lockfile, where supported, is read as a static declarative file only, identical posture to every other parser in `manifests.py`.
- No Maven lockfile-equivalent mechanism (`mvn dependency:tree` or otherwise) in this design — named as a real, separate, bigger future decision, not folded in here.
- No new edge type, no new correlator function, no ADR — see Steps 4-5.
