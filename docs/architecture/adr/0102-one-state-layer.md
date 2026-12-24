# ADR-0102: One state layer: atomic writes, locked appends, WAL SQLite, timed subprocesses

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related:** ADR-0055 (self-install on commit), ADR-0092 (ban-test style), ADR-0096 (daily health)

## Context

workgraph keeps its state in plain files and SQLite databases that several processes touch at
once: the 5-minute schedule tick, its lanes, the watch daemon, MCP servers and the developer's own
commands. Each module wrote that state its own way:

- 99 calls wrote JSON with `write_text(json.dumps(...))`. 41 wrote the file in place (a crash or
  `kill -9` left half a file). 58 wrote a temp file first, but with a fixed name (`<name>.tmp`), so
  two writers at once could rename each other's half-written temp file into place. None fsynced.
- 29 JSONL and log appends used `open(path, "a")` with no lock, some with several `write` calls per
  record, so lines from two processes could interleave.
- 18 SQLite connections set their own options; only two used WAL, so a reader blocked a writer and
  the default 5 s busy wait could end in "database is locked".
- 24 `subprocess` calls had no timeout, so one hung `launchctl`, `git` or `ps` hung the caller.

## Decision

`src/workgraph/state.py` (standard library only, no `workgraph.agents` import, so the core can use
it) is the one way to do these four things:

- `write_text_atomic(path, text, *, mode=None)` / `write_json_atomic(path, data, *, indent=2)`:
  a unique temp file beside the target (`O_EXCL`), write, flush, fsync, `os.replace`, fsync the
  folder; the temp file is removed on any failure. An existing file keeps its permission bits, a new
  one gets the umask default (as `write_text` did); a symlink keeps pointing at its replaced target.
  Callers keep their own `json.dumps(...)` arguments, so every file is byte-identical to before.
- `write_bytes_atomic(path, data, *, mode=None)`: the same for bytes (plists, caches, vectors).
- `locked(path, *, timeout=None)`: an `flock` on `<path>.lock`.
- `append_text(path, text)` / `append_line(path, line)`: the data file's own descriptor is locked
  (no new `.lock` file next to hub files that are kept in git), opened `O_APPEND`, written in one
  call; a file rotated while waiting is reopened.
- `rewrite_text(path, change)`: replace a file that is appended to (trimming a log) while holding
  the lock `append_text` takes, so a line appended at the same moment is never lost; appenders that
  waited follow the new file.
- `connect(path, *, readonly=False, immutable=False, wal=True, timeout_s=30)`: our databases get
  WAL, `busy_timeout` and `synchronous=NORMAL` (an old rollback-journal file switches on first open,
  no migration; a busy file stays as it is, no error). `wal=False` keeps the file's own journal mode,
  for another app's database we write on purpose (Redis for VS Code) and for a file built and then
  renamed over a live one (`kb_fts`: renaming a WAL database under its readers is unsafe).
  `readonly=True` opens `mode=ro`; `immutable=True` opens a browser's live database
  (`immutable=1`, as before). Neither sets anything that writes.
- `run(cmd, *, timeout, reason="")`: `subprocess.run` with a required timeout (`None` only with a
  reason), logging the command, exit code and time; a timeout raises `CommandTimeout`, a
  `subprocess.TimeoutExpired` whose message names the command. Existing calls keep
  `subprocess.run` and gained an explicit `timeout=` (git 60 s, launchctl/ps/open 30 s, gitleaks
  600 s, hub-context runner 300 s by default) or `timeout=None` with a comment (an interactive
  `security` prompt, a model download, the developer's own test run).

`tests/test_state_bans.py` scans `src/` and fails on `write_text(json.dumps(...))`,
`sqlite3.connect`, an untimed `subprocess.run/call/check_call/check_output`, a `subprocess` import
alias, or `open(..., "a")` outside `state.py`. Its allowlist names file and function with a reason
(today: three `flock` lock files and four log files handed to a child process as stdout), and an
entry that matches nothing fails, so the list cannot go stale.

Follow-up (same day, closing Phase 1): three more rules in the same file, each with a
file-and-function allowlist that must match:

- any in-place `Path.write_text` / `Path.write_bytes` (plain text and Markdown reports, plists,
  pid files, caches; not only JSON). Calls on `ctx` / `SyncContext(...)` are skipped:
  `SyncContext.write_text` is itself atomic (unique `mkstemp` temp file and `os.replace`).
  Allowed: scratch files in a fresh temp folder, and exports to a path the developer chose with
  `--out`/`--dir`, which may be `/dev/stdout` or a pipe that an atomic replace cannot write.
- `open(..., "w"/"x")`, `os.open(..., O_TRUNC)` and `os.open(..., O_APPEND)`. Allowed: `flock`
  lock files, extraction into a temp folder, and the MCP gate's hash-chained audit log (previous
  head, append and new head in one critical section under its own lock file).
- any `fcntl` call, and `from fcntl import`. Allowed: the existing `flock` lock files (their
  names are shared with older installed versions), the daemon's single-instance lock, and
  `F_DUPFD_CLOEXEC` on Chrome's pipe descriptors.

Everything else that wrote state in place was moved to the helpers: 95 `write_text`/`write_bytes`
calls (job reports, the brief, launchd plists, pid files, caches, work items, notes), a note
fix written through `open(..., "w")`, the schedule run-history trim (it read, then replaced the
file without the append lock, losing lines other lanes appended in between), the handoff files and the MCP gate head (`O_TRUNC` in place), and three audit
logs appended with a bare `O_APPEND` descriptor. The `json.dump` writers that already used a unique
`mkstemp` temp file and `os.replace` (`evolve/store.py`, `schedule/model.py`,
`result_shaping._store`) were left as they are.

## Consequences

- A crash, `kill -9` or a second writer leaves each state file as the old or the new version.
- Our SQLite files gain `-wal`/`-shm` side files while open; readers no longer block the indexer.
  A database in a read-only folder cannot be read in WAL mode (none of ours is).
- Every write pays one fsync (milliseconds on an SSD).
- A command that hangs now fails with a clear error after its limit instead of hanging the job.

## Addendum (2026-12-24): one way to read saved JSON

**Context.** Writes had one safe layer; reads did not. On 2026-12-24, 176 calls in 143 files
outside `state.py` read JSON with `json.loads(<path>.read_text())` (or `json.load`) themselves,
and each one met a broken file its own way: the schedule, the todo queue and the lessons ledger
raised (every later command failed), the health ledger and the site-index state silently started
again from `{}` (the broken file was overwritten on the next save, so a hand edit was lost), and
the career store renamed it to `<name>.broken` (overwriting the previous one). Nothing was
reported.

**Decision.**

- `state.read_json(path, *, default, version=None, migrate=None)` (standard library, platform
  layer):
  - a missing file gives a copy of `default`;
  - a broken file (not JSON, not UTF-8, empty) is renamed to `<file>.corrupt-<YYYYmmddTHHMMSS>`
    (a `-N` suffix when that name is taken; the real file when `path` is a symlink), reported
    through `report.exception` with `Handled.FALLBACK` (so the daily health run lists it), and a
    copy of `default` comes back. It is renamed only if it is still the file that was read (same
    device and inode), so a good file another process wrote meanwhile is never moved; writes are
    atomic, so a reader never sees a half-written file in the first place;
  - with `version`, the file's top-level `"version"` (missing or not a number counts as 0) is
    compared: an older file goes through `migrate(data, found)` in memory, and the caller's next
    atomic write stores the new version. A read never writes;
  - any other `OSError` is raised as `read_text` did, and valid input gives exactly what
    `json.loads(path.read_text(encoding="utf-8"))` gave.
- `report` imports `featurelog`, which imports `state`, so `state` reaches `report.exception`
  through `wiring.load_ref` (the ADR-0105 registry) at the moment of the report, not an import.
- `tests/test_state_bans.py::test_no_new_direct_json_read` bans the direct read with a baseline
  that only shrinks (the ADR-0105 pattern): `tests/fixtures/json_read_baseline.json` counts the
  direct reads per `file::function`; a new site, a count above the entry, an entry that matches
  fewer reads than it says (lower or remove it) and an entry above the frozen 2026-12-24 copy
  (`json_read_baseline_frozen.json`, never edited) all fail.
- The hub stores read through it first: the schedule (`schedule.json`, its `state.json`), the
  health ledger (`health/issues.json`), the todo queue, the lessons ledger, worklog items, the
  site-index state (`watch/state.json`, the doctor folder), and the career leads store
  (`hub/career_store.read_obj`, used by every `leads/*.json`, and `leads/boards.json`).
  Baseline: 176 reads in 171 functions before, 167 in 162 after.

**Consequences.**

- A broken hub file no longer stops every command, and it is never lost: it waits as
  `<file>.corrupt-<time>` beside the store and shows up in the health ledger. The store goes on
  from its default; for the schedule that means no jobs run until the developer fixes and moves
  the file back (before, every tick failed with the same result). A worklog item that is broken
  is set aside and then reads as missing (`FileNotFoundError`), as a deleted item did.
- The career store's set-aside name changes from `<name>.broken` to `<name>.corrupt-<time>`;
  nothing read the old name.
- Files of other apps (Chrome's `Local State`) and HTTP caches stay on the baseline: they must
  not be renamed, and leave it with a reason rather than through `read_json`.
