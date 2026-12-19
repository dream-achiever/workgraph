#!/bin/sh
# The quality gate that must pass before code leaves this machine (pre-push)
# or is released (bump-version.py, ADR-0055): ruff, black --check and mypy,
# the fast steps of scripts/check.sh. Each step runs even after one fails, so
# the summary names every failing step. The full suite stays in
# scripts/check.sh (pytest takes minutes, too slow for every push).
#
# It checks the working tree, which is what a push or a release is built from.
#
# Exit 0: green (or skipped). Exit 1: red; the last line is
#   workgraph gate: FAILED: <step> [<step> ...]
#
# Skip once (prints a warning): WORKGRAPH_SKIP_GATE=1 git push
set -u

if [ "${WORKGRAPH_SKIP_GATE:-0}" = "1" ]; then
    echo "workgraph gate: WARNING: skipped (WORKGRAPH_SKIP_GATE=1); ruff, black and mypy did not run" >&2
    exit 0
fi

ROOT="$(git rev-parse --show-toplevel)" || exit 1
cd "$ROOT" || exit 1

# A git client started from the Dock or an IDE may not have uv on PATH.
PATH="$PATH:$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin"
if ! command -v uv >/dev/null 2>&1; then
    echo "workgraph gate: uv not found, so ruff, black and mypy cannot run." >&2
    echo "Install uv, or skip once with WORKGRAPH_SKIP_GATE=1." >&2
    echo "workgraph gate: FAILED: uv" >&2
    exit 1
fi

failed=""
step() {
    name="$1"
    shift
    echo "==> $name" >&2
    # --frozen: never rewrite uv.lock from a hook
    if ! uv run --frozen --quiet "$@" >&2; then
        failed="$failed $name"
    fi
}

step ruff ruff check src tests
step black black --check --quiet src tests
step mypy mypy

if [ -n "$failed" ]; then
    echo "Fix them (scripts/check.sh --quick shows the details), or skip once with WORKGRAPH_SKIP_GATE=1." >&2
    echo "workgraph gate: FAILED:$failed" >&2
    exit 1
fi
echo "workgraph gate: passed (ruff, black, mypy)" >&2
exit 0
