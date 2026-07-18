# Getting started

## Prerequisites

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)

## Install

```bash
git clone https://github.com/workgraph/workgraph.git
cd workgraph
uv sync
```

## Verify

```bash
uv run workgraph version
uv run pytest
```

You should see a SemVer version string (for example `0.1.0`) and a green test run.

## Discovery (zero-config)

By default, `workgraph watch` scans your **home directory** (`$HOME`) for git
repositories. You do not need a config file.

To narrow the scan, set explicit roots (they **replace** the `$HOME` default —
they are not merged with it):

```toml
[discovery]
roots = ["~/dev"]
exclude = ["scratch"]   # merged with built-in skips (node_modules, Library, …)
rescan_seconds = 300    # full re-walk; FS watches handle live git changes
```

On macOS, Desktop / Documents / Downloads stay TCC-blocked for headless
processes until you grant **System Settings → Privacy & Security → Full Disk
Access** to the process that runs workgraph. Discovery warns once per blocked
directory and continues elsewhere.

## Optional: docs and hooks

```bash
uv run pre-commit install
uv run mkdocs serve
```

## What this milestone does *not* do

There is no background daemon yet. Commands such as `sync`, `service install`, or
plugin management are deliberately absent until Milestone 2.
