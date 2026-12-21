# Investigation 037 — CODEOWNERS-derived ownership annotation: design

| Field | Value |
|-------|-------|
| Status | **Design complete, build v1** — repo-level attach (new optional `## Ownership` section on `workgraph_blast_radius`/`workgraph_coupled_repos`, mirroring the existing `datasource_hops` optional-section pattern exactly); last-match-wins glob resolution of each repo's own catch-all owner; no section-header/approval-count syntax in v1; no new ADR — **amend ADR-0024** (not ADR-0021/0002/0020) on implement. Real signal is **zero** in every live Campaign repo and in workgraph's own cross-repo scope (single-member group, 0 edges) — v1 ships correctly inert today; recommend building anyway given low implementation cost and a trigger condition (a Campaign repo adding `CODEOWNERS`) entirely outside workgraph's control |
| Date | 2026-08-01 |
| Scope | Design only: real-signal check, parsing-format decisions, attachment-point decision (edge-level vs. repo-level), ADR-boundary analysis. **No code**, no migration, no ADR filed, no CODEOWNERS parser written |
| Related | [ADR-0002](../adr/0002-plugin-model.md), [ADR-0020](../adr/0020-cross-repo-scope-and-non-goals.md), [ADR-0021](../adr/0021-parsing-boundary-interface-defs.md), [ADR-0024](../adr/0024-pluginhost-query-verbs.md), [Decision 012](../adr/legacy-012-codeowners.md), Investigation 030 (structural precedent — design-before-ADR, honest self-dev-vs-product-value split), Investigations 026/029 (zero-real-signal deferral precedent), `graph/models.py::CrossRepoEdge`, `graph/correlate.py`, `graph/blast_radius.py` |
| Method | Re-derived live repo universe from `workgraph doctor` plus the daemon's `repositories` and `repo_group_members` tables directly; checked all three GitHub-recognized `CODEOWNERS` locations across all 17 registered repos (and the 11 actual `Campaign Project` group members) with plain file-existence tests; read `CrossRepoEdge` and all four `edge_type` row constructors (`correlate.py`, `contracts.py`, `change_coupling.py`) for `src_ref`/`dst_ref` granularity; read current ADR-0002/0020/0021/0024 text; read `build_blast_radius`/`build_coupled_repos` section-rendering code (`blast_radius.py`) for the existing optional-section precedent (`datasource_hops`) this design reuses |
| Next free ID at start | Investigation 037 (confirmed: `investigation-036-failed-job-recovery-and-visibility-gap.md` is the highest existing file in `docs/decisions/`) |

## Architecture confirmations (prompt claims, verified)

| Claim | Verified? | Source |
|-------|-----------|--------|
| `CrossRepoEdge.src_ref`/`dst_ref` are free-text `str` fields, not structured per-file pointers | **Yes** | `graph/models.py:25-38` — plain `str`, no sub-structure |
| GitHub CODEOWNERS precedence is last-matching-pattern-wins | **Yes** (GitHub's own documented behavior — no in-repo parser exists yet to re-derive this from source; confirmed against the spec, not assumed) | GitHub CODEOWNERS docs |
| This repo's own `.github/CODEOWNERS` is a real, parseable fixture | **Yes** | `.github/CODEOWNERS`: `* @rishabh-sethia`, `/.github/ @rishabh-sethia`, `/docs/architecture/ @rishabh-sethia` — exactly as the brief described |
| `workgraph_blast_radius`/`workgraph_coupled_repos` already have an optional, omit-if-absent section pattern to reuse | **Yes** | `blast_radius.py:259` (`if datasource_hops is not None:` — `None` omits the whole section; empty-but-present prints `"(no shared-datasource hops)"`) and the analogous block at `build_blast_radius` (~line 675) |
| ADR-0024 literally implements the `source=cli`/`source=edge_store` labels this design would extend | **Yes** | `blast_radius.py:234,252,262,282,637,652,665,675,695` — section headers and per-item annotation lines are hard-coded in the exact file this design touches |

## Member-list re-derivation

`workgraph doctor` still reports a split surface: `cli`/`mcp` → this repo's
`.workgraph-data` (`repo_groups=1 (workgraph-self)`, `cross_repo_edges=0`);
`daemon` → `~/Library/Application Support/workgraph` (`repo_groups=1
(Campaign Project)`, `cross_repo_edges=1236`, `daemon_state=running`). Same
split-brain shape Investigation 030 found — not this investigation's concern,
noted for completeness. Daemon also reports 6 `FAILED` jobs (all pre-existing,
R34-visible, unrelated to this brief) and one drifted tool binary (`graphify`).

Queried the daemon's `repositories` table directly
(`sqlite3 "$data_dir/workgraph.sqlite3" "SELECT id, path, status FROM repositories"`):
**17 active rows** — **drifted from Investigation 030's 15.** Two new repos
registered since: `campaign-dps-inbound`, `campaign-dps-outbound`.

| Repo | Path | In `Campaign Project` group? |
|------|------|:---:|
| avengers | `~/Desktop/Campaign Project/avengers` | Yes |
| binder | `~/Desktop/Campaign Project/binder` | Yes |
| campaign-admin-be | `~/Desktop/Campaign Project/campaign-admin-be` | Yes |
| campaign-ai-dlc | `~/Desktop/Campaign Project/campaign-ai-dlc` | Yes |
| campaign-dps | `~/Desktop/Campaign Project/campaign-dps` | Yes |
| campaign-dps-mtv | `~/Desktop/Campaign Project/campaign-dps-mtv` | No (registered only) |
| campaign-dps-oneapp | `~/Desktop/Campaign Project/campaign-dps-oneapp` | No (registered only) |
| campaign-dps-inbound | `~/Desktop/Campaign Project/campaign-dps-inbound` | No (registered only, **new**) |
| campaign-dps-outbound | `~/Desktop/Campaign Project/campaign-dps-outbound` | No (registered only, **new**) |
| datasnack | `~/Desktop/Campaign Project/datasnack` | Yes |
| datasnack-batch | `~/Desktop/Campaign Project/datasnack-batch` | Yes |
| dt-lambda | `~/Desktop/Campaign Project/dt-lambda` | Yes |
| offer-selector-service | `~/Desktop/Campaign Project/offer-selector-service` | Yes |
| tasker | `~/Desktop/Campaign Project/tasker` | Yes |
| user_survey | `~/Desktop/Campaign Project/user_survey` | Yes |
| LLD-Practice | `~/Movies/LLD-Practice` | No (no group) |
| workgraph | `~/dev/workgraph` (this repo) | No (no group on this surface — lives in the separate `workgraph-self` group on the stale `.workgraph-data` surface) |

Queried `repo_group_members` for the `Campaign Project` group id directly:
**11 members**, matching the "Yes" rows above exactly. Cross-repo edges
(and therefore any edge-attached ownership annotation) only exist among
these 11 today — the other 6 registered repos are discovered but ungrouped.

## Step 1 — Real signal: do target repos have `CODEOWNERS`?

Checked all three GitHub-recognized locations, in GitHub's own precedence
order (root wins if present; `.github/` next; `docs/` last — GitHub reads
only the *first* one it finds, it does not merge them), across all 17
registered repos:

| Repo | `CODEOWNERS` (root) | `.github/CODEOWNERS` | `docs/CODEOWNERS` |
|------|:---:|:---:|:---:|
| avengers … user_survey (15 Campaign + LLD-Practice) | MISS | MISS | MISS |
| workgraph | MISS | **HIT** | MISS |

**Zero `CODEOWNERS` files anywhere in the 16 non-`workgraph` repos** —
including all 11 actual `Campaign Project` group members, and the 4 newly
registered `campaign-dps-*` siblings and `LLD-Practice`. This is a sharper
negative than Investigation 030's: 030 at least found *adjacent* content
(`system-architecture.md` files) in several Campaign repos even where the
exact Vision pattern missed; here there is no ownership file of any kind,
anywhere, outside this repo.

`workgraph`'s own `.github/CODEOWNERS` (read in full):

```
# Default owners — replace with your GitHub handles before first public release.
# See docs/decisions/012-codeowners.md

* @rishabh-sethia

# Protect release and CI configuration
/.github/ @rishabh-sethia
/docs/architecture/ @rishabh-sethia
```

Two caveats on treating this as validated signal, not just a parsing
fixture:

1. [Decision 012](../adr/legacy-012-codeowners.md) itself calls this a **placeholder**
   ("Confirm the real GitHub org and usernames before the first public
   push") — it is real *syntax* to parse against, not a real *org's*
   ownership map.
2. Even if trusted at face value, **it cannot exercise the feature this
   investigation is designing**: ownership annotation exists to label the
   two sides of a cross-repo relationship, and `workgraph` belongs to no
   group with any cross-repo edge on the live daemon surface (0 members
   besides itself). There is no edge for `workgraph`'s owner to attach to.

**Net: real signal is zero everywhere the feature would actually produce
visible output** — not just weak, as in Investigation 030's Campaign
finding, but structurally absent on both the product side (no Campaign
`CODEOWNERS`) and the self-dev side (no cross-repo edges to annotate for
`workgraph` itself). This differs from Investigation 030, where self-dev
value alone was sufficient to justify shipping. It is closer in kind to
Investigations 026/029 (protobuf, Terraform — zero live fixtures), except
those recommended indefinite deferral because the *parsers themselves*
were the expensive, single-purpose asset with nothing to amortize the cost
against. See Step 5 for why that precedent is argued *not* to transfer
here.

## Step 2 — Parsing design

**Precedence: confirmed last-matching-pattern-wins**, not first-match and
not most-specific-match. GitHub's own documented CODEOWNERS behavior: when
multiple patterns in one file match a given path, the **last** one in file
order determines the owner(s), regardless of specificity. (This repo's own
fixture — `*` then `/.github/` then `/docs/architecture/` — happens not to
distinguish last-match from most-specific-match, since the later patterns
are also strictly more specific; do not generalize a "most specific wins"
rule from this one fixture, since the two rules diverge on adversarial
inputs, e.g. a broad pattern placed *after* a narrow one.)

**Syntax to support in v1**: gitignore-style glob patterns, one pattern per
non-blank/non-comment line, followed by one or more owner tokens
(`@user`, `@org/team`, or `email@domain`); `#` full-line and (per GitHub's
spec) trailing comments; blank lines ignored.

**Section headers (`[Section Name]`, optional `[Section Name][2]` minimum
approval counts): recommend v1 skip this entirely.** Reasoning, following
Investigation 030's own minimalism precedent exactly (no heading-chunking
built for the docs reader because the real corpus didn't need it): this
repo's own fixture — the only real `CODEOWNERS` fixture in the entire live
workspace — uses none of that syntax, and zero Campaign repos have any
`CODEOWNERS` file at all to potentially use it. There is no real signal in
either direction to design against. Section headers also carry
approval-count semantics (governance/enforcement adjacent) that are out of
scope regardless (see Step 4, ADR-0020). If a real fixture with sections
ever appears, re-scope then — do not build for a hypothetical.

## Step 3 — Where does ownership attach?

Re-read `CrossRepoEdge` (`graph/models.py:25-38`): `src_ref`/`dst_ref` are
plain `str`, confirmed. Read the actual row-construction code for all four
`edge_type`s to check real per-file granularity, not just the schema shape:

| `edge_type` | `src_ref` / `dst_ref` content (from source) | File-path granularity? |
|---|---|:---:|
| `shared_dependency` | `"{coordinate}@{version}"` on both sides (e.g. `com.example:lib@1.2.3`) | **No** — a dependency coordinate, not a file. (`evidence` dict *does* carry `src_manifest`/`dst_manifest` paths, but `src_ref`/`dst_ref` themselves do not.) |
| `config_reference` | src: `"{file_path}:{line}:{key}"` (real file+line); dst: bare `hit.dst_repo_name` (no file at all) | **Asymmetric** — src side has it, dst side never does |
| `contract_match` | both sides: `"{file_path}:{line}:{METHOD} {path}"` | **Yes, symmetric** — the only edge type with real per-file granularity on both ends |
| `change_coupling` | `"git:{lookback_days}d;covered={n}/{total};rate={r}"` on both sides | **No** — a git-history summary statistic, not a file reference at all |

(`correlate.py:189-304`, `contracts.py:91-98`, `change_coupling.py:211-216`.)

**Conclusion: per-edge CODEOWNERS attachment is not uniformly extractable.**
Only `contract_match` (one of four types, and typically the smallest slice
of live edges — 0 in the current 1236-edge daemon corpus were checked by
type breakdown, but historically the minority type per Investigation
007/019 write-ups) has real file-path granularity on *both* sides.
`config_reference` has it on one side only. `shared_dependency` and
`change_coupling` — likely the two largest edge-count contributors per
Investigation 019's 978-edge breakdown (726 config_reference + 234
shared_dependency + 18 change_coupling) — have **no** file path in
`src_ref`/`dst_ref` at all. Building per-edge attachment would mean four
different code paths with three different levels of resolvability, and
would silently omit ownership for a majority of edges even when it
technically could be recovered (e.g. `config_reference`'s evidence dict
does carry a real `file` key that could be glob-matched, `shared_dependency`
genuinely cannot without inventing a file reference that was never part of
the manifest match).

**Recommend the simpler alternative: attach ownership at the repo level.**
Each group member's own root/catch-all (`*`) `CODEOWNERS` pattern is
resolved once per repo (last-match-wins against the synthetic path `"/"`,
i.e. whichever pattern in the file is both last-in-order and matches
everything not more narrowly overridden), and surfaced as a property of
that repo wherever it already appears in `workgraph_blast_radius` /
`workgraph_coupled_repos` output — independent of which edge_type
connects it to the seed. This mirrors exactly how R34 attached
`FailedJobInfo` at the `DataDirHealth`/surface level in `doctor.py` rather
than trying to tie a failure to one specific job row's downstream effect —
same "attach the fact at the level it's actually knowable" reasoning,
confirmed by reading `doctor.py`'s `DataDirHealth`/`ToolBinaryDrift`
classes directly, not assumed by analogy alone.

Concrete integration point: `build_coupled_repos` (`blast_radius.py:407`)
and `build_blast_radius` already group per-neighbor output under `###
{neighbor}` headers (`blast_radius.py:245-257`) and already have a second,
independently-optional section (`datasource_hops: list[...] | None =
None`, `blast_radius.py:259-286`) that is omitted entirely when the caller
doesn't pass a store, and prints `"(no shared-datasource hops)"` when
passed but empty. A new `## Ownership (source=local_file)` section would
follow the identical shape: a new optional parameter (e.g.
`owners_by_repo: dict[str, str | None] | None = None`), omitted when not
provided, one `[ownership source=local_file owner=@x]`-style line per
neighbor when provided and resolved, and an explicit
`(no CODEOWNERS found)` line — never a silent gap — when provided but that
neighbor genuinely has none, matching VISION Principle 7 exactly as the two
existing sections already do.

## Step 4 — ADR boundary

Checked against this project's own ADR README criteria (architecture-
significant decisions only), not assumed from the brief's framing.

| Boundary | Verdict |
|---|---|
| **ADR-0021** (parsing boundary) | **Does not need a new row or amendment.** ADR-0021's category ("interface-definition/manifest parsing") is specifically scoped to files read to extract *coordinates or route/RPC signatures* for cross-repo **correlation** (`package.json`, OpenAPI, `.proto`, GraphQL SDL — all inputs to `correlate_group`'s edge-discovery logic). CODEOWNERS parsing shares the *mechanical* property that makes ADR-0021 comfortable ("not general-purpose language parsing" — true here too, it's line-oriented glob+owner pairs) but is not itself used to *discover* a relationship between repos the way manifest/interface parsing is; it's a plain governance-metadata lookup attached read-only to relationships already discovered by other means. It falls outside what ADR-0021 was deciding, in either direction — the same posture Investigation 030 implicitly took for the Markdown docs reader, which also was not folded into ADR-0021. No amendment needed because the question ADR-0021 answers ("is this workgraph doing language parsing?") has an easy independent "no" that doesn't require reopening that ADR's specific table. |
| **ADR-0002** (plugin model) | **Not crossed.** In-process local file reader, same class as `config_refs.py` and Investigation 030's docs reader — reads at most 3 fixed-path files per repo, no subprocess, no PluginHost registration. |
| **ADR-0020** (scope/non-goals) | **Not reopened — but this is the one to state precisely, per the brief.** Pure read-only ownership annotation is *surfacing an already-declared fact from a file already on disk* — the same class as manifest parsing (already in scope) and Investigation 030's docs reader (already in scope). It is categorically **not** *inferring or enforcing governance/business rules* — ADR-0020's non-goals table explicitly and permanently rejects "Agents take action" (create tickets, trigger deploys, update docs) and this project stays read-only, local-first, no external-system writes. This design recommends reading `CODEOWNERS` and printing what it already says — nothing about branch protection, required reviewers, or any other enforcement mechanism (which [Decision 012](../adr/legacy-012-codeowners.md) itself gestures at as a *possible future GitHub-side use* of the same file, unrelated to workgraph) is proposed here, now or as a "future phase." That stays explicitly out of scope (see Non-goals below). |
| **ADR-0024** (PluginHost query verbs) | **Needs amendment on implement**, following the exact same reasoning Investigation 030 applied to ADR-0030. Checked ADR-0024's actual current decision text and the code it governs: point 5 ("Response provenance … CLI results marked `source=cli`; `cross_repo_edges` injections marked `source=edge_store`") is not aspirational — it is literally implemented as hard-coded section headers and annotation-line text *inside `blast_radius.py`* (`source=cli` at line 637, `source=edge_store` at lines 234/252/262/282/652/665/675/695), the exact file and exact tool outputs (`workgraph_blast_radius`/`workgraph_coupled_repos`) this design adds a third section to. A `source=local_file` ownership line is a third provenance class in a file whose binary `cli`/`edge_store` contract is owned by ADR-0024, not ADR-0030 (which governs the separate `workgraph_context`/snippet-merge path in `mcp/merge.py`/`mcp/context.py` — a different tool, different code). |
| **Conclusion** | **No new ADR.** Amend **ADR-0024** on implementation to document the ternary provenance (`cli` / `edge_store` / `local_file`) for `workgraph_blast_radius`/`workgraph_coupled_repos` specifically. Do not amend ADR-0002, ADR-0020, or ADR-0021. |

## Step 5 — One concrete recommendation

**Build v1**, with the design fixed above (repo-level attach, last-match-
wins, no section-header syntax, amend ADR-0024 not a new ADR) — stated
plainly alongside the honest real-signal finding rather than let the zero
result silently argue for deferral by omission:

1. Unlike Investigations 026/029 (protobuf, Terraform), where zero signal
   argued for indefinite deferral, the *cost side* of this tradeoff is
   different enough to change the answer: those features each require a
   new `edge_type`, a new correlator wired into `correlate_group`, and
   (for protobuf) a new ADR of their own (per Investigation 034) —
   substantial, single-purpose investment with literally nothing to show
   for it while signal stays at zero. This design is a small, read-only,
   repo-level annotation on **existing** output surfaces — no new
   `edge_type`, no `correlate_group` change, no schema migration, no new
   correlator. The implementation is closer in size to Investigation
   030's `docs` snippet reader (accepted despite a similarly weak
   Campaign-side finding) than to a new contract-match correlator.
2. The trigger condition — a repo maintainer adding a `CODEOWNERS` file —
   is a standard GitHub convention entirely outside workgraph's own
   development cycle; it can happen with zero advance notice and zero
   workgraph-side change once v1 ships, unlike protobuf/Terraform adoption
   which are speculative technology bets.
3. Ships **correctly inert today**, not silently broken: with the
   optional-section, omit-if-absent pattern from Step 3, a group with no
   `CODEOWNERS` anywhere (true of `Campaign Project` right now) prints
   `(no CODEOWNERS found)` per neighbor rather than fabricating or hiding
   anything — matching VISION Principle 7, and identical in spirit to how
   `datasource_hops=None` already omits its section without complaint.
4. **Open question genuinely left to the human, not resolved here**:
   whether v1 is worth building *now*, given the real-signal finding is
   as stark as it is (stronger negative than either 026/029 or 030). The
   design above is the same regardless of timing — this is a scheduling
   call, not a design gap.

## Explicit non-goals

- **No CODEOWNERS enforcement.** No branch-protection integration, no
  required-reviewer wiring, no "does this PR have owner approval" check —
  read-only annotation only, surfaced in `workgraph_blast_radius` /
  `workgraph_coupled_repos` text output. [Decision 012](../adr/legacy-012-codeowners.md)'s
  own mention of a possible future GitHub-side branch-protection use is
  unrelated to workgraph and not adopted here as a future phase.
- **No ownership inference from git blame or commit history.** A
  meaningfully different, much fuzzier feature (who actually touches this
  code) than reading a file a maintainer explicitly declared. Not what was
  asked for; not designed here.
- **No writing or modifying `CODEOWNERS` files.** Read-only, same as every
  other manifest/config reader in this codebase.
- **No section-header (`[Section Name]`) or minimum-approval-count
  (`[Section Name][2]`) syntax support in v1** — see Step 2. Revisit only
  if a real fixture using that syntax appears in a live repo.
- **No per-edge ownership attachment** — see Step 3; repo-level only for
  v1, given the edge_type-by-edge_type granularity findings above.
