# External binary dependencies

Every external binary invoked from `src/` — via a literal `shutil.which("<name>")`
call, or a subprocess invocation whose `argv[0]` is a literal string — must
have a row here. Enforced by `scripts/check_external_binary_deps.py`
(pre-commit + CI, `.github/workflows/ci.yml`'s `quality` job): a referenced
binary name missing from this table fails the build. See
[Investigation 033](../decisions/investigation-033-external-dependency-audit-procedure.md)
for the full audit procedure and the [R30](RISKS.md) incident that motivated it.

Unlike `scripts/check_persisted_path_resolve.py`, this check has **no
inline suppression comment** — the only way to pass is to add the row here,
with a real justification. That's deliberate: the point is keeping this
table current, not letting a call site opt out of being documented.

| Binary | Invoked from | Checked for absence at runtime? | Justification |
|--------|--------------|----------------------------------|----------------|
| `git` | `gitdiff/__init__.py::_resolve_git_binary`, `graph/change_coupling.py::list_commits_since`, `plugins/graphify.py::_git_head` (all via `shutil.which("git")`); `mcp/freshness.py`, `mcp/search.py` (literal `argv[0]`) | Yes — every call site checks for `None`/raises a clear error (`GitDiffCommandError`, `RuntimeError`, or a `None`/`False` return) rather than crashing on a missing binary | Inherent to a tool whose discovery/watch/diff/change-coupling machinery operates on git repositories. Not optional, not swappable — a workgraph install without `git` on `PATH` has no product to run |
| `codegraph` | `daemon.py::default_daemon_config_text` (`shutil.which("codegraph")`, pins the config value); `mcp/freshness.py::codegraph_pending_dirty` (default parameter value); `plugins/codegraph.py`/`graph/codegraph_routes.py` (via `plugins/resolve.py::resolve_tool_binary`, which raises `ToolNotFoundError` with an actionable message on a missing binary) | Yes — `resolve_tool_binary` / `ToolNotFoundError` is the shared, tested resolution path (R14); `default_daemon_config_text` only pins a binary path if `shutil.which` actually found one | One of the two first-party integration points this product exists to orchestrate (ADR-0002 plugin model; R7/R14/R28/R29/R30 already cover its PATH-resolution and resolved-path-persistence failure modes) |
| `graphify` | `daemon.py::default_daemon_config_text` (`shutil.which("graphify")`); `plugins/graphify.py` (via `resolve_tool_binary(GRAPHIFY_PLUGIN_NAME, ...)`) | Yes — same `resolve_tool_binary`/`ToolNotFoundError` path as `codegraph` | The second first-party integration point, same reasoning as `codegraph` above |
| `workgraph` | `daemon.py::resolve_workgraph_executable` (`shutil.which("workgraph")`) | Yes — falls back to `[sys.executable, "-m", "workgraph"]` if not found, rather than failing | Special case: this is the running program resolving *its own* install location, for a generated LaunchAgent `ProgramArguments`/`mcp.json` `command` — not a third-party tool dependency in the sense the rest of this table is about. Listed for completeness since the audit procedure (Investigation 033) makes no blanket exception for self-references |
| `launchctl` | `daemon.py` (`_launchctl_*` helpers: `print`, `enable`, `bootout`, `bootstrap`, `kickstart` — literal `argv[0]` inline at the call in all but `_launchctl_kickstart`, which builds `argv = ["launchctl", "kickstart"]` as a local variable first, invisible to `check_external_binary_deps.py`'s literal-args-only AST walk but still `launchctl` by inspection — see R31's residual note in RISKS.md) | Not explicitly probed for absence — every call site already gates on `get_platform().name == "darwin"` before running, and `launchctl` ships with every macOS install, so an absence check would be dead code on the only platform these paths execute on | macOS-native, invoked only from the already-scoped-macOS-only M4a LaunchAgent daemon lifecycle (R10). Never reached on Linux/CI |
