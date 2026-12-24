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
#
# WORKGRAPH_SELF_INSTALL_SOURCE=<uv source> installs that source (a git URL)
# instead of this checkout: `workgraph update` uses it, so its install also
# goes into a version folder (ADR-0108). It reads and writes no stamp.
# WORKGRAPH_SELF_INSTALL_NO_RESTART=1 leaves the watch daemon to the caller.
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

SOURCE="${WORKGRAPH_SELF_INSTALL_SOURCE:-}"
if [ -n "$SOURCE" ]; then
    ROOT=""
else
    ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0
    [ -f "$ROOT/pyproject.toml" ] || exit 0
fi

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

# ADR-0108: each install is built in its own version folder, then the fixed
# uv tool folder ($TOOLS/workgraph) is pointed at it by renaming two symlinks
# (bin, lib). `uv tool install --force` into the fixed folder deletes it first,
# so a job that was running imported modules that were gone. A running process
# now keeps the version folder it started from; the fixed paths that launchd
# plists, MCP configs and hooks name stay the same.
TOOLS="$(uv tool dir 2>/dev/null)" || { echo "uv tool dir failed; skipped"; exit 0; }
TOOL="$TOOLS/workgraph"
VERSIONS="${WORKGRAPH_TOOL_VERSIONS:-$(dirname "$TOOLS")/workgraph-versions}"
UVBIN="$(uv tool dir --bin 2>/dev/null || true)"
LIMIT_S="${WORKGRAPH_SELF_INSTALL_TIMEOUT_S:-600}"
KEEP="${WORKGRAPH_SELF_INSTALL_KEEP:-3}"
MIN_AGE_M="${WORKGRAPH_SELF_INSTALL_MIN_AGE_M:-360}"
TIMED_OUT=0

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
    "$TOOL/bin/python" -c "import workgraph" >/dev/null 2>&1
}
# The version folder the fixed folder points at now (empty when none).
live_dir() {
    lib="$(cd "$TOOL/lib" 2>/dev/null && pwd -P)" || return 0
    dirname "$(dirname "$lib")"
}
# rename(2) one symlink over another: atomic. BSD mv -h, GNU mv -T.
swap() {
    mv -fh "$1" "$2" 2>/dev/null || mv -fT "$1" "$2"
}
# Point the fixed folder at version folder $1.
switch_to() {
    new="$1/workgraph"
    if [ -d "$TOOL" ] && [ ! -L "$TOOL/lib" ]; then
        # a folder uv wrote in place (the old layout, or `workgraph update`)
        # named to sort oldest, below every real version
        legacy="$VERSIONS/00000000-000000-00-legacy-$(date +%Y%m%d%H%M%S)"
        mkdir -p "$legacy" && mv "$TOOL" "$legacy/workgraph" || return 1
        printf '%s\n' "$TOOL" >"$legacy/stable-path"
    fi
    mkdir -p "$TOOL" || return 1
    rm -f "$TOOL/.lib.new" "$TOOL/.bin.new"
    ln -s "$new/lib" "$TOOL/.lib.new" && ln -s "$new/bin" "$TOOL/.bin.new" || return 1
    swap "$TOOL/.lib.new" "$TOOL/lib" && swap "$TOOL/.bin.new" "$TOOL/bin" || return 1
    # uv reads these two in the fixed folder (`uv tool list`, the interpreter);
    # the receipt names the real entry point, so `uv tool uninstall` removes it
    if [ -f "$new/pyvenv.cfg" ]; then
        cp "$new/pyvenv.cfg" "$TOOL/.pyvenv.cfg.new" \
            && mv -f "$TOOL/.pyvenv.cfg.new" "$TOOL/pyvenv.cfg" || return 1
    fi
    if [ -f "$new/uv-receipt.toml" ]; then
        sed "s#$1/.bin/#${UVBIN:-$1/.bin}/#g" "$new/uv-receipt.toml" >"$TOOL/.uv-receipt.toml.new" \
            && mv -f "$TOOL/.uv-receipt.toml.new" "$TOOL/uv-receipt.toml" || return 1
    fi
    if [ -n "$UVBIN" ] && [ ! -e "$UVBIN/workgraph" ]; then
        mkdir -p "$UVBIN" && ln -sf "$TOOL/bin/workgraph" "$UVBIN/workgraph"
    fi
    return 0
}
# Run a command for at most $LIMIT_S seconds.
run_limited() {
    "$@" &
    pid=$!
    t=0
    while kill -0 "$pid" 2>/dev/null; do
        if [ "$t" -ge "$LIMIT_S" ]; then
            # pause it first, so it starts no next step once its child is gone
            kill -STOP "$pid" 2>/dev/null
            pkill -TERM -P "$pid" 2>/dev/null
            kill -TERM "$pid" 2>/dev/null
            kill -CONT "$pid" 2>/dev/null
            wait "$pid" 2>/dev/null
            TIMED_OUT=1
            return 124
        fi
        sleep 1
        t=$((t + 1))
    done
    wait "$pid"
}
# Remove old version folders: never the live one, the newest $KEEP, one
# younger than $MIN_AGE_M minutes (a job runs at most 6 h), or one a running
# process has a file open in (an MCP session, a daemon).
prune() {
    live="$(live_dir)"
    i=0
    for name in $(ls -1 "$VERSIONS" 2>/dev/null | sort -r); do
        d="$VERSIONS/$name"
        i=$((i + 1))
        [ "$d" = "$live" ] || [ "$i" -le "$KEEP" ] && continue
        [ -n "$(find "$d" -maxdepth 0 -mmin "-$MIN_AGE_M" 2>/dev/null)" ] && continue
        command -v lsof >/dev/null 2>&1 || continue
        if [ -n "$(lsof -t +D "$d" 2>/dev/null | head -1)" ]; then
            echo "$(date '+%F %T') [$REASON] kept $name: still in use"
            continue
        fi
        rm -rf "$d" && echo "$(date '+%F %T') [$REASON] removed old version $name"
    done
}
# Tell open MCP sessions and restart the watch daemon onto the live build.
after_switch() {
    # MCP servers are started by each IDE/agent (stdio) from the same binary,
    # so every NEW MCP session runs the live build. Open sessions keep the
    # version folder they started from (prune keeps it while in use); killing
    # them from here would break them, so only report them.
    STALE_MCP="$(pgrep -f 'workgraph mcp' 2>/dev/null | tr '\n' ' ')"
    if [ -n "$STALE_MCP" ]; then
        echo "$(date '+%F %T') [$REASON] workgraph MCP sessions still on the previous build (pids: $STALE_MCP); reconnect them (Claude Code: /mcp -> workgraph -> Reconnect) or start a new session"
    fi
    [ "${WORKGRAPH_SELF_INSTALL_NO_RESTART:-0}" = "1" ] && return 0
    PLIST="$HOME/Library/LaunchAgents/com.workgraph.watch.plist"
    if [ -f "$PLIST" ] && command -v workgraph >/dev/null 2>&1; then
        if workgraph restart; then
            echo "$(date '+%F %T') [$REASON] watch daemon restarted"
        else
            echo "$(date '+%F %T') [$REASON] watch daemon restart FAILED"
        fi
    fi
}

STAMP="$LOG_DIR/self-install.done"

# `workgraph-self-install.sh rollback`: point the fixed folder at the version
# before the live one. The stamp is removed, so the next commit installs again.
if [ "$REASON" = "rollback" ]; then
    live="$(live_dir)"
    prev=""
    for name in $(ls -1 "$VERSIONS" 2>/dev/null | sort -r); do
        d="$VERSIONS/$name"
        if [ -z "$live" ] || [ "$d" = "$live" ]; then
            live="found"
            continue
        fi
        case "$name" in *-legacy-*) continue ;; esac
        if [ "$live" = "found" ] && [ -x "$d/workgraph/bin/python" ]; then
            prev="$d"
            break
        fi
    done
    if [ -z "$prev" ] || ! switch_to "$prev"; then
        echo "$(date '+%F %T') [$REASON] no earlier version to roll back to"
        exit 1
    fi
    rm -f "$STAMP"
    echo "$(date '+%F %T') [$REASON] rolled back to $(basename "$prev")"
    after_switch
    exit 0
fi

KEY=""
[ -z "$SOURCE" ] && KEY="$(source_key)"
# post-commit, pre-push and pull fire for the same commit within seconds;
# reinstalling the same source again only races the jobs it just restarted
# (2026-12-17 15:51: the third install half-removed the tool and every job
# failed with "cannot start .../bin/python").
if [ -z "$SOURCE" ] && [ "${WORKGRAPH_SELF_INSTALL_FORCE:-0}" != "1" ] && [ -f "$STAMP" ] \
    && [ "$(cat "$STAMP" 2>/dev/null)" = "$KEY" ] && tool_ok; then
    echo "$(date '+%F %T') [$REASON] already installed from this source ($(git -C "$ROOT" rev-parse --short HEAD)); skipped"
    exit 0
fi

if [ -n "$SOURCE" ]; then
    SHA="source"
    echo "$(date '+%F %T') [$REASON] installing workgraph from $SOURCE"
else
    SHA="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo nohead)"
    echo "$(date '+%F %T') [$REASON] installing workgraph from $ROOT ($SHA)"
fi
# --reinstall-package also refreshes uv's build cache for workgraph: without
# it, uv can reuse a cached wheel when only files under src/ changed.
# --compile-bytecode writes every .pyc now, so running workgraph processes do
# not add __pycache__ files to the version folder later.
install_once() {
    stamp_ts="$(date +%Y%m%d-%H%M%S)"
    n=1
    while [ -e "$VERSIONS/$stamp_ts-$(printf %02d "$n")-$SHA" ]; do n=$((n + 1)); done
    VDIR="$VERSIONS/$stamp_ts-$(printf %02d "$n")-$SHA"
    mkdir -p "$VDIR/.bin" || return 1
    printf '%s\n' "$TOOL" >"$VDIR/stable-path"
    # PATH names .bin only to quiet uv's "not on your PATH" warning
    if ! run_limited env UV_TOOL_DIR="$VDIR" UV_TOOL_BIN_DIR="$VDIR/.bin" PATH="$VDIR/.bin:$PATH" \
        uv tool install --force --compile-bytecode --reinstall-package workgraph "${SOURCE:-$ROOT}" \
        || ! "$VDIR/workgraph/bin/python" -c "import workgraph" >/dev/null 2>&1; then
        rm -rf "$VDIR"  # never live: nothing was switched to it
        return 1
    fi
    switch_to "$VDIR" && tool_ok
}
fail() {
    [ -z "$SOURCE" ] && rm -f "$STAMP"  # an update's failure leaves the hook's stamp
    echo "$(date '+%F %T') [$REASON] $1"
    exit 1
}
if ! install_once; then
    [ "$TIMED_OUT" = 1 ] && fail "install timed out after ${LIMIT_S}s; the live version is unchanged and the install is still owed"
    echo "$(date '+%F %T') [$REASON] install failed; trying once more"
    sleep "${WORKGRAPH_SELF_INSTALL_RETRY_S:-3}"
    if ! install_once; then
        [ "$TIMED_OUT" = 1 ] && fail "install timed out after ${LIMIT_S}s; the live version is unchanged and the install is still owed"
        fail "install FAILED"
    fi
fi
[ -z "$SOURCE" ] && printf '%s\n' "$KEY" >"$STAMP"
echo "$(date '+%F %T') [$REASON] installed: $(workgraph --version 2>/dev/null || echo '?') ($(basename "$VDIR"))"
prune
after_switch
