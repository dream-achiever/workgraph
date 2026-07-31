# Investigation 027 — live `repo_groups` empty on the Application Support daemon (regression since Investigation 019)

| Field | Value |
|-------|-------|
| Status | **Root cause confirmed from source + logs + shell history: a real `workgraph uninstall` → `workgraph install` cycle was run against the production Application Support `data_dir` on 2026-07-29 ~23:00, deleting the entire directory (including `workgraph.sqlite3`, which held Investigation 019's 978 `cross_repo_edges` / 11-member "Campaign Project" group). Not a silent write-path bug, not a discovery.roots regression. Recovery proposed, not applied at the time this row was written. **Update (2026-07-31): recovery executed, see Step 5a** — `repo_groups=1`/`cross_repo_edges=1260` restored |
| Date | 2026-07-30 |
| Scope | Explain why the live Application Support daemon DB, which Investigation 019 populated with a real group and 978 edges, now has `repo_groups=0` / `cross_repo_edges=0` (first observed as a side-finding in Investigation 026). Read-only — no daemon uninstall/install, no group mutation, no `graph deps --refresh`, no commits |
| Related | [Investigation 016](investigation-016-runtime-population-gap.md), [017](investigation-017-reconcile-campaign-mcp-data-dir.md), [019](investigation-019-campaign-mcp-reconcile-resume.md) (prior instances of this failure class; 019 is the session that last populated this DB), [026](investigation-026-protobuf-grpc-contract-match-feasibility.md) (side-finding that started this investigation), [025](investigation-025-production-install-mechanism.md) (same install-testing window, confirmed not the cause — see Step 2), R17/R25 in [RISKS.md](../architecture/RISKS.md) |
| Method | `workgraph doctor` (both surfaces) + `workgraph daemon status` for canonical cross-surface read; `stat`/log/shell-history timeline reconstruction; live read-only SQLite queries; source-level confirmation of `uninstall_daemon`/`ensure_daemon_config`/`Migrator.migrate`/discovery `reconcile()` behavior (not inferred from behavior alone) |
| Next free ID at start | Investigation 027 (confirmed: `investigation-026-...md` is the highest existing file in `docs/decisions/`) |

## Step 1 — `workgraph doctor` / `daemon status`

```
$ workgraph doctor
WARNING: surfaces resolved different data_dirs (Investigation 016/017 failure class).
=== daemon ===
data_dir=/Users/rishabh.sethia/Library/Application Support/workgraph
schema_version=9  repo_groups=0  cross_repo_edges=0  latest_edge_generation=0
daemon_state=not_running  daemon_installed=True  daemon_loaded=False  daemon_responsive=False
=== summary ===
distinct_data_dirs=2  split_brain=True  group_missing_on=-
```

`workgraph doctor --no-daemon-status` reports identical `repo_groups`/`cross_repo_edges`/`schema_version` numbers for the `daemon` surface — the DB-health read and the LaunchAgent-reachability read agree; only the `daemon_state`/`daemon_loaded`/`daemon_responsive` fields disappear, as documented.

**No disagreement with Investigation 026's raw SQL** (`repo_groups=0`, `repo_group_members=0`, `cross_repo_edges=0`, schema v9) — `doctor` confirms it exactly.

The `cli`/`mcp` surfaces both resolve to *this* repo's own `.workgraph-data` (schema v6, also empty) because this session's cwd is `/Users/rishabh.sethia/dev/workgraph`, not Campaign's — that's expected `--config`-less resolution, not a new finding; `distinct_data_dirs=2` / `split_brain=True` here is an artifact of running `doctor` from this repo's own directory, not evidence about the Campaign investigation itself.

`workgraph daemon status`:
```
state=not_running installed=True loaded=False data_dir_exists=True
config=/Users/rishabh.sethia/Library/Application Support/workgraph/config.toml
detail=no instance lock
```
The LaunchAgent is currently **not loaded and not running**, though `install`-time artifacts (plist, config.toml) are present.

## Step 2 — Timeline

| Artifact | Created | Modified |
|---|---|---|
| `~/Library/Application Support/workgraph/config.toml` | 2026-07-29 23:00:06 | 23:00:06 |
| `~/Library/LaunchAgents/com.workgraph.watch.plist` | 2026-07-29 23:00:06 | 23:00:06 |
| `~/Library/Logs/workgraph/` (dir) | 2026-07-29 23:00:06 | 23:00:17 |
| `~/Library/Application Support/workgraph/workgraph.sqlite3` | **2026-07-29 23:00:19** | 23:36:05 |
| Campaign `workgraph.toml` | 2026-07-26 22:01:26 | 22:01:26 (unchanged since Investigation 019) |
| Campaign `.cursor/mcp.json` | 2026-07-26 22:02:26 | 22:02:26 (unchanged since Investigation 019) |

The config.toml, plist, log directory, and sqlite3 file were all **created within 13 seconds of each other, at 23:00:06–23:00:19 on 2026-07-29** — three days after Investigation 019 (2026-07-26) populated this DB with 978 edges. A DB file with a *birth* time this recent, not just a recent mtime, is direct evidence the file is new, not the same file selectively emptied. No `-wal`/`-shm` files are present (clean shutdown). Campaign's own `workgraph.toml`/`.cursor/mcp.json` are untouched since Investigation 019 — ruling out any edit to those files as a contributing factor (see Step 3).

**Log evidence** (`~/Library/Logs/workgraph/watch.err.log`, 478 lines, log file itself born 23:00:06 — no earlier log survives to show the moment of deletion itself, an evidentiary gap noted explicitly rather than papered over):

```
23:00:19 IPC listening on .../workgraph/ipc.sock
23:00:19 discovery.roots empty — scanning default home (/Users/rishabh.sethia)
23:00:21 discovery reconcile: 15 active under 1 roots
23:00:21 startup: roots=['/Users/rishabh.sethia'] repos=15 ... data_dir=.../workgraph
  [13 Campaign repos + LLD-Practice + this workgraph checkout, tracked fresh]
23:00:23–23:36:05 ... repo.sync jobs run (codegraph ok; graphify plugin failed
  exit=1 on at least one repo — a separate, pre-existing plugin issue, not
  investigated further here, out of this investigation's scope)
23:36:05 received signal 15; shutting down
23:36:05 watch stopped
```

No `repos group` / correlate activity appears anywhere in the log for this data_dir — consistent with "never run since the fresh DB was created," not "ran and silently emptied" (rules out hypothesis (b), see Step 4).

After 23:36:05 the log is dominated by this repo's own pytest suite (`test_daemon_install_start_stat*`, `test_start_stop_start_idempote*`) running real daemon-lifecycle tests through 00:11 — those use isolated `data_dir`s (`workgraph-status-e2e`, `workgraph-lifecycle-e2e` under the same real Application Support root, but never the production `workgraph` directory itself) and isolated tmp discovery roots under `/private/var/folders/.../pytest-of-rishabh.sethia/...`. **They share the physical log file with production** (a separate, minor observation — the log path isn't test-isolated — but they do not touch the production data_dir's DB.** The production daemon itself was never restarted after its 23:36:05 shutdown — matching today's `daemon_state=not_running`.

**Shell history** (`~/.zsh_history`, 1871 lines, no per-command timestamps — noted explicitly, not inferred): the last block of `workgraph`-prefixed commands, in order, is:
```
workgraph status
workgraph stop
workgraph status
workgraph start
workgraph status
workgraph restart
workgraph status
workgraph uninstall      <-- deletes the whole data_dir (confirmed, Step 2a)
workgraph status
workgraph install        <-- regenerates config.toml + plist only
workgraph restart
workgraph status
```
This is manual verification of the new top-level daemon lifecycle aliases (`workgraph status/stop/start/restart/uninstall/install`, commit `df398a8`, "feat(cli): add top-level daemon lifecycle aliases + restart command") run **directly against the production Application Support data_dir** — no `--data-dir`/isolated path appears anywhere in this block. History has no timestamps, so this cannot be pinned to the exact second, but it is the last `workgraph`-related activity in the file and its command shape (`uninstall` immediately followed by `install` + `restart`) matches the file-creation evidence exactly. This directly answers the brief's question about whether R24's fix session or Investigation 025 touched this data_dir: **neither did** — Investigation 025 and R24's fix worked through `uv tool install --force git+file://...` against ephemeral tool-install prefixes, a completely different code path from the LaunchAgent `uninstall`/`install` commands exercised here, and Investigation 025's own "no commits, no pushes" claim is not contradicted by this finding (that claim was about the repo, not this data_dir, and holds independently — but it did not cover this data_dir, and shouldn't be read as having certified it, since it never touched it in either direction).

### Step 2a — What `uninstall`/`install` actually do to the data_dir (confirmed from source)

- `workgraph uninstall` → `_cmd_daemon_uninstall` (`src/workgraph/__main__.py:929-949`) → `uninstall_daemon()` (`src/workgraph/daemon.py:607-642`): bootouts/removes the LaunchAgent plist, then calls `remove_daemon_state_dirs(data_dir=..., ...)` (`daemon.py:557-604`), which `shutil.rmtree()`s the resolved `data_dir` in full (guarded by `_is_safe_daemon_state_dir` so it won't touch an arbitrary path, but a legitimately-configured production `data_dir` is fully removed) — **this deletes `workgraph.sqlite3`, `config.toml`, everything**, not a scoped table wipe. `tests/test_daemon.py::test_uninstall_daemon_removes_plist_and_state` asserts exactly this (`not paths.data_dir.exists()` after uninstall).
- `workgraph install` → `provision_daemon_config()` → `ensure_daemon_config()` (`daemon.py:179-194`) **never overwrites an existing config.toml**, but since `uninstall` just deleted it, a fresh default is written — matching the observed `23:00:06` config.toml. The plist is unconditionally rewritten by `install_launch_agent` (`daemon.py:438-507`).
- The sqlite3 DB itself is untouched by `install` — it's created lazily the next time the daemon starts, via `Database(db_path)` + `Migrator(database).migrate()` (`framework.py:91-94`; `db/__init__.py:369-390`). On a missing file this creates an empty DB and runs every migration from scratch (hence fresh `schema_version=9` with zero rows) — this matches the observed `23:00:19` DB birth time and its empty tables exactly.
- No code path selectively clears `repo_groups`/`repo_group_members`/`cross_repo_edges` outside of normal group-removal (`graph/store.py:52`, scoped `WHERE group_id = ?`) — the only relevant DB-affecting action here is the blanket `rmtree` inside `uninstall`.

This is a complete, source-confirmed explanation, not an inference from timing alone.

## Step 3 — `discovery.roots` / `repositories` reconciliation

Confirmed: Campaign's `workgraph.toml` still has `discovery.roots = [".../campaign-dps", ".../binder", ".../datasnack"]`, unchanged since before Investigation 019 (mtime 2026-07-26 22:01:26, i.e. it already looked like this when 019 ran — 019's own "$HOME, 15 repos" result did **not** come from this file, see below).

**This narrowed config is not, and never has been, in the live daemon's own discovery path.** The LaunchAgent plist points `--config` at `~/Library/Application Support/workgraph/config.toml` (confirmed in the plist XML), which has no `[discovery]` section at all — `discovery.roots empty — scanning default home` (log, 23:00:19) confirms the daemon defaults to a full `$HOME` scan, independent of whatever Campaign's own `workgraph.toml` says. Campaign's narrowed file only matters for surfaces explicitly pointed at it via `--config`/`WORKGRAPH_CONFIG` (the MCP server, ad hoc CLI invocations) — not the always-on daemon.

Confirmed from source (`src/workgraph/discovery/service.py:88-143`, `reconcile()`): a repo not seen under the current scan is marked `missing` only if `_still_valid(path)` returns `False` — i.e. only if its `.git` directory is physically gone from disk. Root-membership alone never prunes an already-registered `repositories` row; a repo that still exists on disk but falls outside the current `roots` list is left untouched (`_still_valid` doesn't consult `roots` at all). So **yes**, `repositories` legitimately retains rows for repos outside a narrowed `discovery.roots` — this is by design, not a bug, and it rules out hypothesis (c) on two independent grounds: the narrowed file was never wired into the daemon's discovery to begin with, and even if it had been, it wouldn't retroactively deregister anything.

Live query today: `repositories` has **15** rows (13 Campaign checkouts + `workgraph` + `LLD-Practice`), matching the $HOME scan in the log exactly — not 13, but Investigation 026's "13" figure was scoped to Campaign-only paths and explicitly excluded these same two non-Campaign rows; no discrepancy once that scoping is accounted for.

## Step 4 — Root cause (concrete, not a menu)

**(a) Fresh data_dir**, confirmed. On 2026-07-29 at ~23:00, `workgraph uninstall` was run directly against the production Application Support `data_dir` (per shell history), which `shutil.rmtree()`'d the entire directory — including the `workgraph.sqlite3` that held Investigation 019's "Campaign Project" group (11 members) and 978 `cross_repo_edges`. `workgraph install` immediately after regenerated `config.toml` + the LaunchAgent plist (both fresh at 23:00:06); the subsequent daemon start (23:00:19) created a brand-new, empty `workgraph.sqlite3` and ran every schema migration from scratch, landing at the current `schema_version=9` with `repo_groups=0`/`cross_repo_edges=0`. The daemon's own discovery (governed by its own config, not Campaign's) correctly rediscovered all 15 repos into the fresh `repositories` table within the first two seconds of startup — which is why `repositories` looks populated while `repo_groups`/`cross_repo_edges` do not: discovery is automatic on every daemon start, group creation and correlation are not. Nobody has re-run `repos group create/accept` + `graph deps --refresh` against this data_dir since. The daemon itself has been stopped (SIGTERM at 23:36:05) and not restarted since (`daemon_state=not_running` today).

**(b) Silent write-path bug: ruled out.** No group/correlate code ran against this DB at all in its lifetime (nothing in the log, and the fresh-DB timeline leaves no room for a prior populate-then-silently-clear cycle); the empty state is explained entirely by "never populated," not "populated then lost."

**(c) discovery.roots regression: ruled out**, per Step 3 — the narrowed Campaign config was never part of the live daemon's discovery path, and reconcile's missing-marking is disk-existence-gated, not roots-membership-gated, so it couldn't cause this even hypothetically.

**Contributing factor worth naming plainly**: `workgraph uninstall` performs an unconditional, unprompted `shutil.rmtree` of the entire `data_dir` with no confirmation step and no distinction between "this data_dir is empty/scratch" vs. "this data_dir holds real accumulated cross-repo state" — the same destructive action a developer would reasonably run while manually verifying the new lifecycle aliases against their own dev machine. This is the generalizable risk (see R25), not "someone forgot a step."

## Step 5 — Recovery (proposed only, not run)

```bash
# 0. Reconfirm current state immediately before any mutating step
workgraph doctor

# 1. Bring the daemon back up (currently not_running/not loaded)
workgraph daemon start        # or the new alias: workgraph start
workgraph daemon status

# 2. Re-derive the group candidate from the live (now-repopulated) repositories table
workgraph repos group suggest --config "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml"
# Expect: parent_dir:Campaign Project, 11 repos (same set Investigation 019 accepted:
# avengers, binder, campaign-admin-be, campaign-ai-dlc, campaign-dps, datasnack,
# datasnack-batch, dt-lambda, offer-selector-service, tasker, user_survey).
# CAVEAT: verify the candidate's member list against that exact 11 before accepting —
# do not accept blind. If `suggest` instead reflects Campaign's narrowed 3-root
# workgraph.toml rather than the daemon's already-live 15-repo `repositories` table,
# stop and re-investigate before proceeding; do not accept a narrower group as if
# it were equivalent.

# 3. Accept (recreates repo_groups + repo_group_members)
workgraph repos group accept "parent_dir:Campaign Project" --confirm \
  --config "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml"

# 4. Correlate to repopulate cross_repo_edges
workgraph graph deps --group "Campaign Project" --refresh \
  --config "/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml"

# 5. Re-verify counts match (or reasonably approximate, given 4 days of real commits
#    since Investigation 019) the prior 978-edge / 11-member baseline
workgraph doctor
```

Also unchanged from Investigation 019's posture: the Cursor MCP connection itself needs a human-side reload once this is done — this session cannot do that.

**None of the above was run.** This is a proposal for Vaibhav to review and either run himself or explicitly authorize.

## Step 5a — Recovery executed (2026-07-31)

Vaibhav authorized running this Step 5 proposal. Executed with every gate
from the proposal kept, not skipped, given this still mutates production
`repo_groups`/`cross_repo_edges` state.

**0. Reconfirmed current state immediately before mutating** — `workgraph
doctor`: `daemon_state=running`, `daemon_loaded=True`, `daemon_responsive=True`
(R28's 2026-07-31 fix holding, no fresh crash-loop), and the daemon-surface
data_dir still showed `repo_groups=0` / `cross_repo_edges=0`, byte-for-byte
matching this investigation's Step 1 finding — no drift in the day since,
confirmed rather than assumed.

**Config path used**: `/Users/rishabh.sethia/Desktop/Campaign Project/workgraph.toml`
— confirmed to still exist at this exact path with an unchanged mtime
(2026-07-26 22:01:26, same as this investigation's own Step 2 timeline),
i.e. the same file this investigation already characterized, not a
different one found by chance.

**1. Daemon**: already running (skipped `daemon start`, matched the proposal's
own "or the new alias" framing — no distinct action needed since step 0
already confirmed it up).

**2. `workgraph repos group suggest --config ".../workgraph.toml"`** — the
critical verify-before-accept gate. Returned `parent_dir:Campaign Project`
with exactly the expected 11 members, in the same order this investigation
named them: avengers, binder, campaign-admin-be, campaign-ai-dlc,
campaign-dps, datasnack, datasnack-batch, dt-lambda, offer-selector-service,
tasker, user_survey. (Two sibling candidates were also offered —
`remote_namespace:digital`, same 11 repos, and
`same_origin_worktrees:campaign-dps`, an unrelated 3-member worktree-dedup
group ADR-0029 already suppresses edges for by default — neither is what
this recovery accepted.) Confirmed this was the live 15-repo
`repositories`-table-derived candidate, not a narrower reflection of this
same config file's own 3-root `discovery.roots` — proceeded only because the
list matched exactly.

**3. `workgraph repos group accept "parent_dir:Campaign Project" --confirm
--config ".../workgraph.toml"`** → `accepted parent_dir:Campaign Project →
group Campaign Project`.

**4. `workgraph graph deps --group "Campaign Project" --refresh --config
".../workgraph.toml"`** → `group=Campaign Project edges=1260`.

**5. Re-verified via `workgraph doctor`**: daemon surface now reports
`repo_groups=1 (Campaign Project)`, `cross_repo_edges=1260`,
`latest_edge_generation=1`, `daemon_state=running` /
`daemon_responsive=True` unchanged (the mutation did not disturb the running
daemon). `1260` vs. the pre-loss `978` is growth of the expected kind, not a
red flag — four days of real commits across 11 live repos between
Investigation 019 (2026-07-26) and this recovery is enough to plausibly
account for the difference; it is the same order of magnitude, not a
near-zero or wildly different result.

**Unrelated, pre-existing, not touched by this recovery**: `doctor` also
reports `stale_tool_binaries=daemon:graphify` (the `[tools.graphify]` residual
already named in R28's item (1) — this session's shell `$PATH` resolves
`graphify` to an unrelated project's venv; the pinned config value itself is
untouched and was not part of this recovery's scope).

**Human-side, cannot be done from any session**: the Cursor MCP connection
still needs a manual reload before a live agent session sees the repopulated
group — unchanged from this investigation's original Step 5 note and from
Investigation 019's same posture.

## Step 6 — Docs

- `docs/architecture/RISKS.md`: added **R25** (below), scored as an observed, not hypothetical, risk. Not marked Mitigated — Step 5's recovery has not been run or human-reverified.
- `docs/BUILT.md`: Session log bullet added; `Last material update` already `2026-07-30`.
- `CROSS_REPO_ROADMAP.md`: **not touched** — Step 4 landed on (a), not (b)/(c), so per the brief's own instruction this doesn't get a roadmap follow-up note.

## Explicit non-actions

- No `daemon uninstall`, no `repos group` mutation, no `graph deps --refresh` run against the live daemon this session.
- No `git commit`/push.
- Did not chase the separate `graphify extract_repo failed exit=1` log lines noticed in Step 2 — out of scope for this investigation (about `repo_groups`, not plugin sync health); flagged here only so it isn't lost.
- Did not attempt to recover the pre-uninstall 978-edge DB from any backup — none was found or looked for beyond confirming no `-wal`/`-shm` remnants exist; the daemon's own `data_dir` has no versioning/snapshot mechanism today (a gap R25 also names).

## Hit / miss

| Check | Result |
|-------|--------|
| `workgraph doctor` numbers agree with Investigation 026's raw SQL | **Hit** — identical, no disagreement to report |
| Timeline evidence (file birth times) checked before forming a hypothesis | **Hit** — config/plist/log-dir/DB all born within 13s of each other, 3 days after Investigation 019 |
| Root cause confirmed from source, not inferred from correlation alone | **Hit** — `uninstall_daemon`/`ensure_daemon_config`/`Migrator.migrate` read directly |
| Shell history checked for the exact command sequence | **Hit** — `workgraph uninstall` → `install` → `restart` found verbatim, no timestamps available (noted as a gap, not papered over) |
| R24/Investigation 025 ruled in or out for touching this data_dir | **Hit — ruled out**, different code path (`uv tool install` vs. LaunchAgent `uninstall`/`install`) |
| discovery.roots hypothesis checked against actual `RepoGroupStore`/discovery source, not inferred | **Hit** — `reconcile()` read directly; roots-membership never prunes on its own |
| One concrete root-cause finding, not a menu | **Hit** — (a), with (b)/(c) explicitly ruled out by evidence |
| Recovery proposed, not applied | **Hit** |
