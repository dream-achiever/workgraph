# Investigation 039 — repo_key format bridge: confirmed non-issue, documentation recommended

| Field | Value |
|-------|-------|
| Status | **Confirmed debugging-friction only — not a live correctness gap.** Exhaustive grep across the entire `src/` tree (not just the two files this brief's own prior check already covered) found zero application code paths — MCP tools, CLI commands, `doctor.py`, daemon scheduling — that cross-reference `repo_group_members`/`cross_repo_edges`'s path-keyed `repo_key` against `plugin_sync_state`'s fingerprint-keyed `repo_key`. The two formats coexist safely because nothing reads across them. Recommend documentation only (`GLOSSARY.md` entry); explicitly recommend against a `doctor` cross-reference view or a translation helper function — reasoning below |
| Date | 2026-08-01 |
| Scope | Diagnose whether the two `repo_key` formats are a live correctness gap or documentation-only friction (Investigation 035 side-finding, never resolved). **No code changes** (none needed — no bug found), no ADR, no `RISKS.md` row |
| Related | [Investigation 035](investigation-035-daemon-restart-catchup-resync-gap.md) (original side-finding, line 35), [Decision 020](../adr/legacy-020-job-handler-wiring.md) "Sync-state identity (item 4)" (the deliberate rationale), `discovery/groups.py::repo_key_for_path`, `plugins/sync_state.py::_identity_key`, `discovery/models.py::fingerprint_git_dir` |
| Method | Grepped every reader of `plugin_sync_state`/`last_synced_sha`/`_identity_key` and every reader of `repo_group_members`/`cross_repo_edges` across the entire `src/` tree (not scoped to the two files this brief's own prior check already covered); read `doctor.py`, `discovery/service.py`, `watch.py`, `scheduler/` directly for zero-hit confirmation; read `plugins/sync_state.py`, `mcp/provider_invoke.py`, `mcp/freshness.py::probe_freshness`, `discovery/models.py::fingerprint_git_dir`, `discovery/groups.py::repo_key_for_path`, and Decision 020's original rationale in full |
| Next free ID at start | Investigation 039 (confirmed: `investigation-038-positioning-and-benchmark-design.md` is the highest existing file in `docs/decisions/`) |

## Step 1 — Settling the core question

**Every reader of the fingerprint-keyed `plugin_sync_state`, found by grepping `last_synced_sha`/`plugin_sync_state`/`_identity_key` across all of `src/`:**

| File | What it does | Cross-references `repo_key_for_path()`? |
|---|---|:---:|
| `plugins/graphify.py` | `get_last_synced_sha(path, ...)` / `set_last_synced_sha(path, ...)` — Graphify's own sync-skip logic, keyed by a raw `Path` throughout | **No** |
| `plugins/sync_state.py` | Defines `_identity_key()` itself; both `MemoryPluginSyncStateStore` and `SqlitePluginSyncStateStore` compute the key **internally** from the `Path` argument — callers never pass a pre-computed key of either format | **No** (by construction — the key is derived, not passed in) |
| `mcp/provider_invoke.py` | Constructs an ephemeral `GraphifyPlugin` with a **fresh, never-persisted** `MemoryPluginSyncStateStore()` for MCP query-verb invocation — always starts empty, writes nothing back | **No** |
| `framework.py` | Composition root: wires `SqlitePluginSyncStateStore(database)` into the real daemon's `GraphifyPlugin` | **No** (wiring only, no key logic) |
| `db/__init__.py` | Migration DDL for the `plugin_sync_state` table | **No** (schema only) |

**Zero hits** in `doctor.py`, `discovery/service.py`, `watch.py`, or `scheduler/` for `plugin_sync_state`/`sync_state`/`_identity_key` — confirmed by direct grep, not inferred. The daemon's own scheduling/reconciliation logic never touches this table at all.

**Every reader of `repo_group_members`/`cross_repo_edges`** (the path-keyed side): `discovery/groups.py`, `graph/correlate.py`, `graph/blast_radius.py`, `graph/store.py`, `mcp/context.py`, `mcp/ranking.py`, `mcp/freshness.py`, `mcp/server.py`, `doctor.py`, `__main__.py`, `db/__init__.py` — **none** of these import or call `_identity_key()`/`fingerprint_git_dir()`, confirmed by grep on those names inside each file.

**This brief's own prior check about `probe_freshness()` re-verified directly**: `mcp/freshness.py::probe_freshness()` (`freshness.py:161-171`) calls `git_head_sha(repo_path)`, `graphify_built_at_commit(repo_path)`, `codegraph_pending_dirty(repo_path, ...)` — all direct filesystem/subprocess reads keyed by `Path`, zero `plugin_sync_state`/`repo_key` involvement of any kind. Confirmed accurate, not just trusted.

**Verdict: no live application code path ever needs to cross-reference the two key spaces.** This is exactly what this brief's own prior check found, now confirmed exhaustively rather than from a two-file sample. Not a correctness bug — a fact about the codebase worth stating plainly rather than searching harder for a problem that isn't there.

## Why two formats exist, and why that's architecturally sound, not accidental

Re-read Decision 020's own text (`020-job-handler-wiring.md:47-53`), not just Investigation 035's paraphrase:

> "Path-keyed `plugin_sync_state` **would** orphan on RepoStore relocate. Chose **(a) re-key**: migration 4 uses `repo_key` = `fp:<fingerprint_git_dir>` when `.git` resolves, else `path:<abs>`. **Same identity RepoStore uses for moves** — one redundant sync only if pre-migration path rows are dropped."

This is a third confirmation point Investigation 035 didn't have reason to check: `plugin_sync_state`'s fingerprint key isn't an arbitrary independent choice — it's **deliberately the same identity scheme `RepoStore` itself already uses for its own move/rename detection** (`discovery/service.py:104`'s `find_missing_by_fingerprint`, backed by `discovery/models.py::fingerprint_git_dir`). So the real picture is two coherent, deliberately-scoped identity schemes, not an accidental mismatch:

- **Path-scoped** (`repo_key_for_path()`): `repo_groups`/`repo_group_members`/`cross_repo_edges` — a human explicitly names a path when building a group; group membership is a location-scoped, user-declared fact.
- **Fingerprint-scoped** (`_identity_key()`, `fingerprint_git_dir()`): `plugin_sync_state` and the core `repositories` discovery table — background daemon bookkeeping that must survive a repo being moved or renamed without losing state, by design (Decision 020's explicit stated goal).

Both ultimately derive from the same starting `Path` at the call site, so translating between them (for the rare case a human wants to) is trivial — `repo_key_for_path(p)` and `f"fp:{fingerprint_git_dir(resolve_git_dir(p.expanduser().resolve()))}"` on the same `p` — not a deep technical incompatibility, just two different keys for two different purposes.

## Step 2 — What's actually worth building, if anything

Weighed against Step 1's actual finding (zero live callers, ever) rather than a hypothetical:

| Option | Verdict | Reasoning |
|---|:---:|---|
| **Nothing — document only** | **Recommended** | The friction is real but narrow: a human doing manual `sqlite3` inspection across `repo_group_members` and `plugin_sync_state` for the same physical repo has to know to compute two different keys. That's it — no live code is affected. `GLOSSARY.md` (`docs/architecture/GLOSSARY.md`) has no entry for either key format today (confirmed by grep — zero hits for `repo_key`/`identity_key`/`fingerprint`) despite already being exactly the right place: a flat term table, already used for project-specific vocabulary like "Coalesce" and "Hook shim." A two-row addition (path-keyed `repo_key` vs. fingerprint-keyed `repo_key`, one line each, cross-referencing Decision 020) closes the friction for the only audience it affects — a future person reading source or querying the DB by hand |
| **`doctor` cross-reference view** | **Not recommended** | This would mirror R34's "surface a fact, don't build a mechanism" scope reasonably in shape, but R34 addressed a **confirmed, live, recurring visibility gap** (FAILED jobs silently accumulating with no surface anywhere). This friction has no live analog — it doesn't recur in production, doesn't affect any shipped tool's output, and is not something an operator would ever need `doctor` to surface for them, since no live behavior depends on it. Building a permanent CLI section for a friction that only bites during rare, deliberate manual SQL debugging is solving a problem with a tool disproportionate to it |
| **Translation helper function** | **Not recommended** | Would have **zero current callers** — Step 1 confirmed nothing in this codebase needs to cross the boundary today, and nothing is proposed here that would. This is exactly the "speculative, unused abstraction" this project's own stated preference rejects (no half-finished implementations, no designing for hypothetical future requirements, three similar lines over a premature abstraction) — and the translation itself is already three lines, inline, whenever (if ever) a real caller shows up |

## Recommendation

Add two rows to `docs/architecture/GLOSSARY.md` (not done in this session — design/diagnose only, per explicit scope):

| Term | Meaning |
|------|---------|
| **repo_key (path-keyed)** | Resolved absolute path string (`discovery/groups.py::repo_key_for_path`) — identifies a repo for `repo_groups`/`repo_group_members`/`cross_repo_edges`. A repo move/rename changes this key |
| **repo_key (fingerprint-keyed)** | `fp:<st_dev>:<st_ino>` of the `.git` dir, or `path:<resolved>` fallback (`plugins/sync_state.py::_identity_key`) — identifies a repo for `plugin_sync_state`, same identity scheme `RepoStore` uses for its own move detection (Decision 020). Deliberately different from the path-keyed form above so a rename doesn't orphan sync state |

No other action recommended. This is a legitimate, complete outcome — not every side-finding needs a fix.

## Explicit non-goals

- No unification of the two key formats — Decision 020's rationale for keeping them separate still holds and isn't reopened here.
- No `doctor` addition, no translation helper — see Step 2 above.
- No `RISKS.md` row — this is a documentation gap, not a confirmed system risk, matching this series' own convention (R-rows are for confirmed bugs).
- No ADR — nothing here changes architecture; it clarifies existing, already-decided (Decision 020) behavior.
