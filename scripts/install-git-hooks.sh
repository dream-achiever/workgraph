#!/bin/sh
# Install git hooks so this checkout reinstalls workgraph after a pull or push.
#
# Idempotent. Adds a marked block to post-merge (git pull, merge/ff),
# post-rewrite (git pull --rebase) and pre-push. Hooks that already exist
# (for example graphify's) are kept: the block is appended, never replaced.
# Remove with: scripts/install-git-hooks.sh --uninstall
set -eu

ROOT="$(git rev-parse --show-toplevel)"
HOOKS_DIR="$(git -C "$ROOT" rev-parse --git-path hooks)"
case "$HOOKS_DIR" in /*) ;; *) HOOKS_DIR="$ROOT/$HOOKS_DIR" ;; esac
mkdir -p "$HOOKS_DIR"

START="# workgraph-self-install-start"
END="# workgraph-self-install-end"

strip_block() {
    [ -f "$1" ] || return 0
    awk -v s="$START" -v e="$END" '$0==s{skip=1;next} $0==e{skip=0;next} !skip' "$1" >"$1.tmp"
    cat "$1.tmp" >"$1" && rm -f "$1.tmp"
}

add_block() {
    hook="$1"; body="$2"
    path="$HOOKS_DIR/$hook"
    strip_block "$path"
    [ -s "$path" ] || printf '#!/bin/sh\n' >"$path"
    {
        echo "$START"
        echo "$body"
        echo "$END"
    } >>"$path"
    chmod +x "$path"
    echo "installed $path"
}

if [ "${1:-}" = "--uninstall" ]; then
    for h in post-merge post-rewrite pre-push; do
        strip_block "$HOOKS_DIR/$h"
        echo "removed workgraph block from $HOOKS_DIR/$h"
    done
    exit 0
fi

SCRIPT='sh "$(git rev-parse --show-toplevel)/scripts/git-hooks/workgraph-self-install.sh"'
add_block post-merge "$SCRIPT post-merge || true"
# post-rewrite gets "rebase" (git pull --rebase) or "amend"; amend is not a pull.
add_block post-rewrite "if [ \"\${1:-}\" = rebase ]; then $SCRIPT post-rewrite || true; fi"
add_block pre-push "$SCRIPT pre-push </dev/null || true"
