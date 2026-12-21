# Getting started

## Prerequisites

- macOS. workgraph supports macOS only for now: Windows is refused with a
  clear message, and on Linux only the foreground commands work.
- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)
- `codegraph` and `graphify` on `PATH` for sync and MCP/CLI query

## Install

```bash
git clone https://github.com/dream-achiever/workgraph.git
cd workgraph
uv sync
```

## Verify

```bash
uv run workgraph version
uv run pytest -q
```

## Full walkthrough

For discover → repo group → correlate → CLI + MCP query, follow the
**Fresh-machine walkthrough** in the [repository README](https://github.com/dream-achiever/workgraph/blob/main/README.md#fresh-machine-walkthrough).
That path is validated end-to-end in
[Investigation 008](architecture/investigations/investigation-008-readme-walkthrough.md).

## Narrow discovery (optional)

By default, `workgraph watch` scans `$HOME` for git repositories. To replace
that default with explicit roots:

```toml
[discovery]
roots = ["~/dev"]
exclude = ["scratch"]   # merged with built-in skips (node_modules, Library, …)
rescan_seconds = 300    # full re-walk; FS watches handle live git changes
```

On macOS, Desktop / Documents / Downloads stay TCC-blocked for headless
processes until you grant **System Settings → Privacy & Security → Full Disk
Access** to the process that runs workgraph.

### Nested repos

`scan_root` stops descending once it finds a `.git` — a repo does not look
inside another repo's tree for further repos. A submodule or linked worktree
is still found correctly (each has its own dedicated handling); a plain,
independently-cloned repo sitting inside another repo's directory is not
(ADR-0037 — ADR-0035/0036/0037 index). Register it explicitly by adding its
own path as an *additional* `discovery.roots` entry — `scan_roots` treats
each root as its own independent walk, so this works with no other change:

```toml
[discovery]
roots = ["~/dev/main-project", "~/dev/main-project/vendor/some-nested-clone"]
```

`workgraph doctor` prints a `nested_repo_hints` line (with each hint's path)
when it notices this situation on an already-registered repo, as a nudge —
it never registers the nested repo automatically.

## Share one setup with every AI client

To keep MCP servers, skills, rules and hooks the same in Claude Code, Cursor,
VS Code, Junie, Codex, Gemini, Kiro and Copilot CLI, run
`workgraph agents init`. See the [agent hub guide](agent-hub.md).

## Optional: docs and hooks

```bash
uv run pre-commit install
uv run mkdocs serve
```

## What is out of scope

- systemd / Windows Service — LaunchAgent is the only shipped service manager
- Ticket/chat/incident connectors and action-taking agents — permanent
  non-goals ([ADR-0020](architecture/adr/0020-cross-repo-scope-and-non-goals.md))
- See [BUILT.md](BUILT.md) for the full out-of-scope table
