# Getting started

## Prerequisites

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)
- `codegraph` and `graphify` on `PATH` for sync and MCP/CLI query

## Install

```bash
git clone https://github.com/workgraph/workgraph.git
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
**Fresh-machine walkthrough** in the [repository README](../README.md#fresh-machine-walkthrough).
That path is validated end-to-end in
[Investigation 008](decisions/investigation-008-readme-walkthrough.md).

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

## Optional: docs and hooks

```bash
uv run pre-commit install
uv run mkdocs serve
```

## What is still deferred

- Git hook fast-path (M4b) — FS-primary remains the correctness path
- systemd / Windows Service — LaunchAgent is the only shipped service manager
- Phase 8 Task/Story MCP and Phase 9b affected-services MCP — see
  [BUILT.md](BUILT.md) / [CROSS_REPO_ROADMAP.md](architecture/CROSS_REPO_ROADMAP.md)
- Ticket/chat/incident connectors and action-taking agents — permanent
  non-goals ([ADR-0020](architecture/adr/0020-cross-repo-scope-and-non-goals.md))
