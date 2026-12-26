#!/bin/sh
# The quality gate that must pass before code leaves this machine (pre-push)
# or is released (bump-version.py, ADR-0055): ruff, black --check and mypy,
# the fast steps of scripts/check.sh. Each step runs even after one fails, so
# the summary names every failing step. The full suite stays in
# scripts/check.sh (pytest takes minutes, too slow for every push).
#
# It checks the commit (HEAD), which is what a push or a release is built from;
# WORKGRAPH_GATE_REV=<rev> checks another commit.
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

# What is checked: the commit (HEAD, or WORKGRAPH_GATE_REV), not the working
# tree. Several agent sessions share one checkout: one session's half-written
# file made another session's commit red (release held, push refused, the same
# commit made again), and a broken file in a commit passed when the tree had
# it fixed (2026-12-25/26). A tree that matches the commit is checked in
# place, as before; otherwise a copy of the commit is checked in
# .git/workgraph-gate/tree, kept between runs so ruff and mypy reuse their
# caches (about 1 s warm).
REV="${WORKGRAPH_GATE_REV:-HEAD}"
GITDIR="$(git rev-parse --absolute-git-dir)" || exit 1
if [ "$REV" = HEAD ] && git diff --quiet HEAD -- 2>/dev/null; then
    : # the tree is the commit: check it in place
elif git rev-parse --verify --quiet "$REV^{commit}" >/dev/null; then
    GATE="$GITDIR/workgraph-gate"
    mkdir -p "$GATE"
    # one snapshot at a time; a lock older than 10 minutes is a dead run's
    waited=0
    while ! mkdir "$GATE/lock" 2>/dev/null; do
        if [ -n "$(find "$GATE/lock" -maxdepth 0 -mmin +10 2>/dev/null)" ]; then
            rmdir "$GATE/lock" 2>/dev/null
            continue
        fi
        waited=$((waited + 1))
        if [ "$waited" -gt 300 ]; then
            echo "workgraph gate: another gate run holds $GATE/lock" >&2
            echo "workgraph gate: FAILED: lock" >&2
            exit 1
        fi
        sleep 1
    done
    trap 'rmdir "$GATE/lock" 2>/dev/null' EXIT INT TERM
    mkdir -p "$GATE/tree"
    find "$GATE/tree" -mindepth 1 -maxdepth 1 ! -name .mypy_cache ! -name .ruff_cache \
        -exec rm -rf {} +
    if ! git archive "$REV" | tar -x -C "$GATE/tree"; then
        echo "workgraph gate: could not copy $REV to check it" >&2
        echo "workgraph gate: FAILED: snapshot" >&2
        exit 1
    fi
    echo "workgraph gate: checking commit $(git rev-parse --short "$REV") (the working tree has other changes)" >&2
    cd "$GATE/tree" || exit 1
fi

failed=""
step() {
    name="$1"
    shift
    echo "==> $name" >&2
    # --frozen: never rewrite uv.lock from a hook; --project: the checkout's
    # environment, also when checking the commit's copy
    if ! uv run --project="$ROOT" --frozen --quiet "$@" >&2; then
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
