# workgraph

Local-first **workspace intelligence orchestrator** for AI coding assistants.

**Shipped today:** a CodeGraph & Graphify synchronization daemon (discover repos,
keep provider indexes fresh). **Product direction:** a single offline MCP server
that plans and fuses cross-repository context — without replacing those tools,
and without embeddings or LLM calls in workgraph’s own code
([VISION.md](./VISION.md); [CROSS_REPO_ROADMAP](./docs/architecture/CROSS_REPO_ROADMAP.md)).

**Install once. Forget forever.**

## Status — v0.8.0 (M4a daemon lifecycle, macOS)

Foreground or LaunchAgent-backed `workgraph watch` with a per-data-dir
single-instance lock and a minimal local ping socket. Git hooks remain deferred
([Decision 017](docs/decisions/017-mvp-before-daemon.md),
[ADR-0018](docs/architecture/adr/0018-daemon-lifecycle-m4a.md)).

| Available now | Not yet |
|---------------|---------|
| `workgraph watch` / `--once` | Git hook fast-path (M4b) |
| Single-instance lock + IPC ping | systemd / Windows Service |
| `workgraph daemon install\|start\|stop\|status` | General RPC |

A second `workgraph watch` on the same data dir **fails fast** with the holding PID.

## Requirements

- Python **3.12+**
- [uv](https://docs.astral.sh/uv/)
- macOS for LaunchAgent commands (`daemon install` / `start`)
- `codegraph` and `graphify` on PATH for real syncs

## Quick start

```bash
uv sync
# zero-config foreground: discovery scans $HOME; plugins stay empty until configured
uv run workgraph watch --log-level INFO
# background via launchd (provisions ~/Library/Application Support/workgraph/config.toml
# with codegraph+graphify enabled, and bakes absolute --config into the plist):
uv run workgraph daemon install
uv run workgraph daemon status
```

No config file is required. Discovery walks `$HOME` for git repositories,
skipping heavy directories (`node_modules`, `Library`, virtualenvs, build
artifacts, …). Set explicit roots if you want a narrower scan:

```toml
# .workgraph.toml — optional; explicit roots replace the $HOME default entirely
[discovery]
roots = ["~/dev", "~/src"]
# extra exclude patterns are merged with the built-in defaults
exclude = ["scratch"]
# full re-walk interval (FS watches cover live changes between rescans)
rescan_seconds = 300
```

### macOS Full Disk Access

Headless / background processes cannot read **Desktop**, **Documents**, or
**Downloads** without Full Disk Access (TCC). Without it, discovery logs a
one-time warning per blocked folder and continues scanning the rest of `$HOME`.

To include repos in those locations:

1. Open **System Settings → Privacy & Security → Full Disk Access**
2. Unlock, click **+**, and add the `workgraph` binary (or the Terminal /
   `uv` host you use to run it; for LaunchAgent, add the installed agent
   executable)
3. Restart `workgraph watch` / the LaunchAgent

```python
from pathlib import Path
from workgraph.framework import build_container
from workgraph.db import JobStore

container = build_container(database_path=Path("./tmp/workgraph.sqlite3"))
store = container.resolve(JobStore)
```

## Documentation

- Decisions: [`docs/decisions/`](./docs/decisions/index.md)
- Architecture: [`docs/architecture/`](./docs/architecture/README.md)
