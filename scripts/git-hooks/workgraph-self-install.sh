#!/bin/sh
# Reinstall workgraph from this checkout after `git pull` / `git push`, then
# restart the watch daemon so the long-running process runs the new code.
#
# Called by the git hooks that scripts/install-git-hooks.sh installs. By
# default it re-launches itself detached (nohup, output to a log file) and
# returns at once, so git is never held up. Set WORKGRAPH_SELF_INSTALL_SYNC=1
# to run inline (used for debugging).
#
# Usage: workgraph-self-install.sh <reason>
set -u

REASON="${1:-manual}"
LOG_DIR="${WORKGRAPH_LOG_DIR:-$HOME/Library/Logs/workgraph}"
LOG="$LOG_DIR/self-install.log"
mkdir -p "$LOG_DIR"

if [ "${WORKGRAPH_SELF_INSTALL_SYNC:-0}" != "1" ]; then
    WORKGRAPH_SELF_INSTALL_SYNC=1 nohup sh "$0" "$REASON" >>"$LOG" 2>&1 </dev/null &
    echo "workgraph: reinstalling in background ($REASON); log: $LOG"
    exit 0
fi

ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0
[ -f "$ROOT/pyproject.toml" ] || exit 0

# One install at a time: mkdir is atomic. A hook that finds an install
# running waits for it (a commit right after another must still get its own
# install), then skips if that install already covered the same source.
LOCK="$LOG_DIR/self-install.lock"
WAIT_S="${WORKGRAPH_SELF_INSTALL_WAIT_S:-300}"
waited=0
until mkdir "$LOCK" 2>/dev/null; do
    if [ "$waited" -ge "$WAIT_S" ]; then
        echo "$(date '+%F %T') [$REASON] another self-install is running; skipped"
        exit 0
    fi
    sleep 1
    waited=$((waited + 1))
done
trap 'rmdir "$LOCK" 2>/dev/null' EXIT INT TERM

if ! command -v uv >/dev/null 2>&1; then
    echo "uv not found on PATH; skipped"
    exit 0
fi

# The source this install is for: HEAD plus any uncommitted package change.
source_key() {
    {
        git -C "$ROOT" rev-parse HEAD
        git -C "$ROOT" status --porcelain --untracked-files=all -- src pyproject.toml uv.lock
        git -C "$ROOT" diff HEAD -- src pyproject.toml uv.lock
    } 2>/dev/null | cksum | tr -d ' \t'
}
# The installed tool works: its interpreter exists and imports the package.
tool_ok() {
    tool_dir="$(uv tool dir 2>/dev/null)" || return 1
    "$tool_dir/workgraph/bin/python" -c "import workgraph" >/dev/null 2>&1
}
STAMP="$LOG_DIR/self-install.done"
KEY="$(source_key)"
# post-commit, pre-push and pull fire for the same commit within seconds;
# reinstalling the same source again only races the jobs it just restarted
# (2026-12-17 15:51: the third install half-removed the tool and every job
# failed with "cannot start .../bin/python").
if [ "${WORKGRAPH_SELF_INSTALL_FORCE:-0}" != "1" ] && [ -f "$STAMP" ] \
    && [ "$(cat "$STAMP" 2>/dev/null)" = "$KEY" ] && tool_ok; then
    echo "$(date '+%F %T') [$REASON] already installed from this source ($(git -C "$ROOT" rev-parse --short HEAD)); skipped"
    exit 0
fi

echo "$(date '+%F %T') [$REASON] installing workgraph from $ROOT ($(git -C "$ROOT" rev-parse --short HEAD))"
# --reinstall-package also refreshes uv's build cache for workgraph: without
# it, uv can reuse a cached wheel when only files under src/ changed.
# --compile-bytecode writes every .pyc now, so running workgraph processes do
# not add __pycache__ files to the tool folder while the next install removes
# it ("failed to remove directory .../lib: Directory not empty").
install_once() {
    uv tool install --force --compile-bytecode --reinstall-package workgraph "$ROOT" && tool_ok
}
if ! install_once; then
    echo "$(date '+%F %T') [$REASON] install failed; trying once more"
    sleep "${WORKGRAPH_SELF_INSTALL_RETRY_S:-3}"
    if ! install_once; then
        rm -f "$STAMP"
        echo "$(date '+%F %T') [$REASON] install FAILED"
        exit 1
    fi
fi
printf '%s\n' "$KEY" >"$STAMP"
echo "$(date '+%F %T') [$REASON] installed: $(workgraph --version 2>/dev/null || echo '?')"

# MCP servers are started by each IDE/agent (stdio) from the same binary, so
# every NEW MCP session already runs this build. Sessions that are already
# open keep the old code until their client restarts them; killing them from
# here would break those sessions, so only report them.
STALE_MCP="$(pgrep -f 'workgraph mcp' 2>/dev/null | tr '\n' ' ')"
if [ -n "$STALE_MCP" ]; then
    echo "$(date '+%F %T') [$REASON] workgraph MCP sessions still on the previous build (pids: $STALE_MCP); reconnect them (Claude Code: /mcp -> workgraph -> Reconnect) or start a new session"
fi

PLIST="$HOME/Library/LaunchAgents/com.workgraph.watch.plist"
if [ -f "$PLIST" ] && command -v workgraph >/dev/null 2>&1; then
    if workgraph restart; then
        echo "$(date '+%F %T') [$REASON] watch daemon restarted"
    else
        echo "$(date '+%F %T') [$REASON] watch daemon restart FAILED"
    fi
fi
