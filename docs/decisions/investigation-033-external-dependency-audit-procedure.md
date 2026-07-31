# Investigation 033 — external-dependency audit procedure (turning the R30 sweep into a standing check)

| Field | Value |
|-------|-------|
| Status | **Procedure defined and enforced** — see `docs/architecture/EXTERNAL_DEPENDENCIES.md` (the allowlist) and `scripts/check_external_binary_deps.py` (the enforcement) |
| Date | 2026-07-31 |
| Scope | Turn the manual "grep for undocumented external-binary dependencies" sweep — already done twice in this thread (once ad hoc while fixing R30's `jq` dependency, once again just now to write this investigation) — into a repeatable, CI-enforced procedure. Not a re-audit of any specific binary's legitimacy; git/codegraph/graphify/launchctl/python3 are not reopened here (see "Already-settled scope" below) |
| Related | [R30](../architecture/RISKS.md) (the motivating incident — undocumented `jq` dependency in `.cursor/hooks/*.sh`, silently fail-open on a machine without it), [R28](../architecture/RISKS.md)/[R29](../architecture/RISKS.md) (the sibling standing-guard precedent this investigation's mechanism deliberately mirrors — `scripts/check_persisted_path_resolve.py`), R7/R14 (codegraph/graphify as the product's stated integration points), R10 (macOS-only M4a daemon, `launchctl`'s scope) |
| Next free ID at start | Investigation 033 (confirmed: `investigation-032-phase-12-grep-elimination-implementation.md` is the highest existing file in `docs/decisions/`) |

## The motivating incident

R30 (`docs/architecture/RISKS.md`): all four `.cursor/hooks/*.sh` enforcement
hooks parsed their JSON stdin payload and built their JSON stdout response
with `jq` — an external binary nothing in the repo checked for, nothing
documented as a requirement, with completely unverified failure behavior.
Confirmed live: Cursor's hooks are fail-open by default on a crashed hook
(cursor.com/docs/agent/hooks), and a scratch `PATH` lacking `jq` crashed all
four scripts with exit 127 on their own deny-case payloads — meaning every
one of these policy hooks would have silently allowed exactly what it exists
to deny, on any machine lacking `jq`. The fix (removing `jq`, moving to
`python3`) closed that one instance. Nothing structural stopped a *second*
undocumented binary dependency from being introduced the same way, in a
different file, next time — that gap is what this investigation closes.

## The audit procedure

Any `shutil.which(...)` call or any subprocess invocation (`subprocess.run`/
`Popen`/`check_call`/`check_output`, etc.) whose `argv[0]` is a literal
string names an external binary. For every such name found in `src/`:

- **(a) Already in `docs/architecture/EXTERNAL_DEPENDENCIES.md`'s table**,
  with a one-line justification for why it's an acceptable dependency — no
  further action needed, the table entry *is* the audit record.
- **(b) Not yet in the table** — it must be added, with a real
  justification, in the same PR/session that introduces the call site. This
  is enforced, not requested: `scripts/check_external_binary_deps.py` (an
  AST walk over `src/`, in the same style as `check_persisted_path_resolve.py`
  — see that script first for the walking/scoping conventions this one
  reuses) fails the build if any referenced binary name isn't in the table.
  Unlike `check_persisted_path_resolve.py`'s `# resolve-ok:` escape hatch,
  this check has **no inline suppression comment** — the whole point is
  forcing the doc to stay current, not letting a call site opt out of being
  documented. The only way to pass is to add the row.

This deliberately does not try to prove a binary is *used safely* (that's
what R28/R29/R30's own fixes and `check_persisted_path_resolve.py` do for
the specific "resolved path baked into persisted state" failure mode) — it
only proves the *existence* of the dependency is documented somewhere a
human will actually read it, closing the specific gap R30 found: an
enforcement mechanism nothing said depended on an external tool.

## Already-settled scope (not relitigated by this investigation or by B2's table)

These dependencies are legitimate and already scoped by prior decisions;
`EXTERNAL_DEPENDENCIES.md` documents them, it does not flag them as
problems, and this investigation does not reopen any of them:

- **`git`** — inherent to a tool whose entire discovery/watch/diff/
  change-coupling machinery operates on git repositories. Not optional,
  not swappable, not a candidate for removal.
- **`codegraph` / `graphify`** — the product's stated first-party
  integration points (ADR-0002 plugin model; R7/R14 name the PATH-resolution
  expectations for these two specifically; R28/R29/R30 already cover the
  resolved-path-persistence and jq-removal failure modes for them). WorkGraph
  orchestrates these tools; it does not vendor or replace them.
- **`launchctl`** — macOS-native, invoked only from `daemon.py`'s LaunchAgent
  lifecycle code, which is itself already scoped as macOS-only (R10, M4a).
  Not expected on Linux/CI; `daemon.py` already gates these call sites behind
  a `platform.name == "darwin"` check.
- **`python3`** (as an invoked subprocess/interpreter target, not this
  process's own runtime) — Python 3.12+ is a hard project dependency
  (ADR-0015, `pyproject.toml`), unlike `jq`, which never was documented
  anywhere. Any call naming `python3`/`sys.executable` is not a new external
  dependency in the sense R30 was about.

`workgraph` itself (`daemon.py::resolve_workgraph_executable`, a
`shutil.which("workgraph")` call) is a special case worth naming explicitly:
it is the running program resolving *its own* install location for a
generated LaunchAgent/`mcp.json` command, not a third-party tool dependency.
`EXTERNAL_DEPENDENCIES.md` lists it for completeness (the audit procedure
above makes no exception for "well, it's just us") but its justification
notes this self-referential nature.

## What this investigation does not do

- Does not re-audit whether any currently-documented binary is *itself*
  used safely (see R28/R29/R30 for that, for the resolved-path-persistence
  failure mode specifically).
- Does not attempt to detect indirect dependencies reached through a layer
  of function-call indirection (e.g. `resolve_tool_binary(name, ...)` calling
  `shutil.which(name)` internally with `name` as a parameter, not a literal
  at that call site) — `check_external_binary_deps.py` matches the same
  literal-AST-shape discipline `check_persisted_path_resolve.py` established:
  precise on the exact shape it checks, not a full call-graph trace. In
  practice this doesn't leave a blind spot for `codegraph`/`graphify`/`git`
  specifically, since each already has at least one direct literal
  `shutil.which("<name>")` or literal subprocess-argv call site elsewhere
  in `src/` that the checker does catch.
- Does not change what any existing dependency does or how it's invoked —
  purely a documentation-and-enforcement mechanism.

## Verification

Ran `scripts/check_external_binary_deps.py` against current `src/` at
landing time: passes with the five names a fresh grep for
`shutil.which(...)` calls and subprocess-literal-argv found — `git`,
`codegraph`, `graphify`, `workgraph`, `launchctl` — all five already present
in `EXTERNAL_DEPENDENCIES.md`'s table with a justification.
`tests/test_check_external_binary_deps.py` proves the script actually
flags an undocumented new binary name via a synthetic fixture, not merely
that it passes on already-documented source.
