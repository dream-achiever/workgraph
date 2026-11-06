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

# One install at a time: mkdir is atomic.
LOCK="$LOG_DIR/self-install.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
    echo "$(date '+%F %T') [$REASON] another self-install is running; skipped"
    exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT INT TERM

echo "$(date '+%F %T') [$REASON] installing workgraph from $ROOT ($(git -C "$ROOT" rev-parse --short HEAD))"
if ! command -v uv >/dev/null 2>&1; then
    echo "uv not found on PATH; skipped"
    exit 0
fi
# --reinstall-package also refreshes uv's build cache for workgraph: without
# it, uv can reuse a cached wheel when only files under src/ changed.
if ! uv tool install --force --reinstall-package workgraph "$ROOT"; then
    echo "$(date '+%F %T') [$REASON] install FAILED"
    exit 1
fi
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
