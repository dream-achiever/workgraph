# ADR-0015: Core language — Python

- **Status:** Accepted
- **Date:** 2026-07-14
- **Supersedes:** [ADR-0001](./0001-language-go.md)

## Context

workgraph is a long-lived, user-scoped laptop daemon plus CLI: filesystem watches, git-hook shims, SQLite job orchestration, and out-of-process plugins that wrap tools such as CodeGraph and Graphify ([ARCHITECTURE.md](../ARCHITECTURE.md)). Language choice is not a taste question. It sets daemon footprint, how we ship to macOS/Linux/Windows, how fragile FS watching will be across OS APIs, and how fast a single maintainer can iterate on CLI and plugin-host code.

ADR-0001 chose Go primarily for static binaries and a strong service/watch story. That rationale is still coherent. This ADR reopens the decision against workgraph’s *actual* constraints, rather than treating a Milestone 1 scaffold toolchain as the reason to switch.

### Constraints that matter

| Constraint | Why it bites |
|------------|--------------|
| Background daemon footprint | Idle RSS, cold start, and behaviour after months resident on a developer laptop (sleep/wake, leak discipline, restart cost) |
| Cross-platform packaging | Path to `brew install` / OSS “one command” install; friction of interpreter + deps vs a single static binary |
| Filesystem event watching | OS-native recursive watches with debounce/coalesce ([ADR-0008](./0008-filesystem-watching.md)); maturity and binding fragility of watch stacks |
| CLI + plugin-host velocity | Subcommand UX, IPC, plugin protocol, SQLite jobs — most early LOC lands here |
| Maintainer reality | One primary maintainer through early milestones; iteration speed dominates theoretical peak efficiency |

**Non-drivers (do not decide this):** Matching Graphify’s language for *in-process* embedding — plugins are out-of-process by design ([ADR-0002](./0002-plugin-model.md)). A Milestone 1 prompt that lists `pyproject.toml` / uv / Ruff — scaffolding follows language; language does not follow scaffolding.

## Options considered

### A. Go (ADR-0001)

Daemon + CLI as a single Go module, static cross-compiled binaries, `fsnotify`-class watching, OS service adapters wrapping that binary.

### B. Python 3.12+ (this ADR)

Daemon + CLI as an installable Python package under `src/workgraph`, managed with uv; asyncio (or equivalent) in-process concurrency; plugins remain separate processes; watching via a maintained Python stack (e.g. watchdog) that binds to native OS APIs.

### C. Split core (rejected)

Go daemon + Python CLI/plugins as the default architecture. Doubles packaging, CI, and IPC surface for a product whose first-party tools are already subprocesses. Rejected until a measured need forces it — would require a new ADR.

## Comparison

### 1. Background daemon footprint

| | Go | Python |
|---|----|--------|
| Idle RSS | Typically smaller for a quiet orchestrator; no interpreter heap baseline | Higher steady-state floor (runtime + imports); acceptable if we stay lean and avoid pulling heavy ML/data stacks into the daemon process |
| Cold start | Fast; good for crash loops and service restarts | Slower process start; mitigated because the daemon is meant to stay up, not restart per sync |
| Months resident | Predictable GC; fewer accidental retain cycles if APIs stay small | Real leak risk via caches, watch handles, and asyncio task bookkeeping — must treat long-lived process hygiene as a first-class test concern |

**Verdict:** Go wins on raw footprint and cold start. For workgraph, the daemon is *supposed* to be long-lived (“install once, forget forever”), so cold start is secondary. Idle RSS matters — users notice a greedy always-on agent — but workgraph’s steady work is scheduling and subprocess orchestration, not in-process graph builds. Python is workable if we keep the daemon thin and measure RSS under a multi-repo idle soak. Footprint alone does not force Go.

### 2. Cross-platform packaging and distribution

| | Go | Python |
|---|----|--------|
| Shipping model | One static binary per OS/arch; trivial to drop in `$PATH` | Interpreter + locked deps (`uv`/`pip`); or later freeze with PyInstaller / ship via pipx / uvx |
| Homebrew / OSS friction | `brew install` maps naturally to bottled binaries | Homebrew formula must install a Python env or a frozen binary; classic Python CLI friction (“which Python?”, venv confusion) until we invest in packaging |
| Enterprise laptop story | Low ceremony; service unit points at one path | Higher ceremony for LaunchAgent / systemd user units unless we publish a frozen binary or a carefully documented `uv tool install` path |

**Verdict:** Go wins distribution for OSS and brew-like adoption. This is the strongest remaining argument for Go, and **the risk we explicitly accept by choosing Python**.

### 3. Filesystem event watching

| | Go | Python |
|---|----|--------|
| Default stack | `fsnotify` (and wrappers) — battle-tested in many daemons | `watchdog` (and peers) — mature, wraps FSEvents / inotify / ReadDirectoryChanges |
| Cross-platform reality | Still platform quirks (recursive macOS, inotify watch limits, Windows edge cases) | Same OS quirks plus an extra binding layer; native extension / ctypes fragility is real but shared by every serious Python watcher |
| Product needs | Debounce, coalesce, honor ignores — policy in our code either way | Same; library choice is an adapter, not architecture |

**Verdict:** Go’s watching ecosystem is slightly more “daemon-native,” but neither language eliminates OS API fragility. We will still need ignore rules, debounce, and documented `fs.inotify.max_user_watches` guidance ([ADR-0008](./0008-filesystem-watching.md)). Watcher maturity is **not** a deciding gap large enough to outweigh velocity for this maintainer. Choosing Python implies implementing ADR-0008 against a Python watcher adapter (spike in M2), not that watching becomes polling-only.

### 4. CLI and plugin development velocity on this codebase

Early workgraph work is orchestration glue: argparse/typer-style CLIs, JSON-RPC plugin host, SQLite schemas/migrations, TOML config, structured logging, fakes for OS services. On this shape of code:

- Python shortens the edit–run–assert loop for CLI and plugin-protocol experiments.
- Typing is opt-in discipline (MyPy strict) rather than a compiler gate — acceptable for an orchestrator that shells out for heavy work.
- First-party plugins wrapping existing CLIs are trivial subprocess adapters in either language; Python does not gain an in-process Graphify free lunch because we refuse shared address space ([ADR-0002](./0002-plugin-model.md)).

**Verdict:** Python wins for the code we will actually write first and often.

### 5. Realistic iteration speed for a single maintainer

Through v1, workgraph succeeds or fails on shipping a reliable forgettable daemon with clear ops, not on squeezing the last megabyte of RSS. One maintainer holding Go *and* Python packaging (Graphify/CodeGraph side of the world, docs, CI) splits attention. One primary language for daemon, CLI, tests, and docs compounds learning and review throughput.

**Verdict:** Python wins under single-maintainer constraint. Revisit only if packaging/adoption or daemon resource behaviour become demonstrated product failures — not anticipatory polyglot.

## Decision

Implement workgraph (daemon + CLI + framework) in **Python 3.12+**, managed with **uv**, packaged as an installable library+CLI under `src/workgraph`.

Component architecture from the design package remains valid: ports/adapters, SQLite orchestration, out-of-process plugins, user-scoped services. Adapters are Python modules. Filesystem watching stays OS-native-via-library with debounce/coalesce; library choice is an implementation detail under [ADR-0008](./0008-filesystem-watching.md) (Python watcher stack, not Go `fsnotify`).

## Consequences

**Accepted risk (primary):** Distribution and packaging friction relative to Go — weaker story for “download one binary” and for low-friction Homebrew/OSS install until we invest further. We are choosing maintainer velocity and a thin-orchestrator Python core over Go’s packaging default.

**Mitigation / revisit plan:** If post-v1 OSS adoption friction is *measured* (install support burden, brew/issue traffic, enterprise “no Python on laptop” gates), ship a frozen artifact path — **PyInstaller** (or equivalent) and/or **pipx**/`uv tool install` as the documented install — before considering a Go rewrite. A language revert requires a **new ADR**, not a silent rollback. Dual Go-daemon + Python plugins remains rejected as the default until that ADR.

**Other positives:** Fast iteration on CLI, plugin host, and SQLite orchestration; one primary language for this repo’s tests and docs; MyPy + CI for type discipline.

**Other negatives:** Higher idle RSS floor; colder process start; long-lived leak discipline must be tested; OS service wrappers point at a Python entrypoint or frozen binary, not a tiny static file; concurrency is asyncio/process-pool rather than goroutines (plugins remain processes either way).

**Still rejected:** Option C (split core) as the v1 default.

## Milestone scope note

This ADR does not change Milestone 1’s scaffold-only boundary (tooling, docs, governance; no business logic). It does change *why* that scaffold is Python: architectural tradeoff above, not toolchain checklist fiat.

## Amendment (2026-07-29): mitigation plan invoked — `uv tool install` adopted

**Post-v1 OSS adoption friction was measured**, per this ADR's own gating language ("If post-v1 OSS adoption friction is *measured*..."): a bare `workgraph` command only resolved inside a shell that had activated the dev checkout's `.venv` at a specific machine-local path — a fresh terminal opened in any other directory produced `command not found`, with no cwd or activation workaround available. That is exactly the "install support burden" / "no Python on laptop"-adjacent friction class this ADR's mitigation/revisit plan named as the trigger condition, concretely instantiated rather than theoretical.

**Action taken:** `uv tool install` from git — the first of this ADR's two named options ("**PyInstaller**... and/or **pipx**/`uv tool install` as the documented install") — is now the documented primary install path (`README.md` "Install workgraph" section; see [Investigation 025](../investigations/investigation-025-production-install-mechanism.md)'s "Resolution (2026-07-29)" for the full comparison and decision trail). This is pre-authorized by this ADR's own text, not a new architectural decision — no new ADR was needed to take this step, matching the plan's framing that only a full **language revert** (not incremental packaging mitigation) requires one.

**Not done:** the frozen-artifact half of the named mitigation (PyInstaller or equivalent) remains unimplemented — `uv tool install` was judged sufficient for the measured friction (a PATH-resolution gap, not a "no Python interpreter available at all" gap); revisit if evidence later shows the frozen-binary path is actually needed (e.g. enterprise no-Python-on-laptop gates, which `uv tool install` does not solve — it still requires `uv` and a Python toolchain on the target machine).
