#!/bin/sh
# Install git hooks so this checkout reinstalls workgraph after a pull or push.
#
# Idempotent. Adds a marked block to reference-transaction (every `git pull`,
# including one that pulls nothing), post-merge / post-rewrite (merges and
# rebases done outside `git pull`, e.g. an IDE's fetch + merge) and pre-push. Hooks that already exist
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
    for h in reference-transaction post-merge post-rewrite pre-push; do
        strip_block "$HOOKS_DIR/$h"
        echo "removed workgraph block from $HOOKS_DIR/$h"
    done
    exit 0
fi

SCRIPT='sh "$(git rev-parse --show-toplevel)/scripts/git-hooks/workgraph-self-install.sh"'
# git runs no merge/rebase hook when a pull finds nothing new, but every pull
# (merge or rebase, with or without new commits) commits exactly one
# reference transaction that writes ORIG_HEAD while GIT_REFLOG_ACTION is
# "pull ..." (verified against git 2.50: commit/checkout/fetch never match).
# The hook must read stdin, or git can get SIGPIPE writing to it.
add_block reference-transaction "if [ \"\${1:-}\" = committed ]; then
    case \"\${GIT_REFLOG_ACTION:-}\" in
    pull*) if grep -q ' ORIG_HEAD\$'; then $SCRIPT pull </dev/null || true; fi ;;
    *) cat >/dev/null ;;
    esac
else
    cat >/dev/null
fi"
# During a pull the reference-transaction block above already ran: skip here
# so a pull that does bring commits does not install twice.
add_block post-merge "case \"\${GIT_REFLOG_ACTION:-}\" in pull*) ;; *) $SCRIPT post-merge || true ;; esac"
# post-rewrite gets "rebase" or "amend"; amend is not a pull.
add_block post-rewrite "if [ \"\${1:-}\" = rebase ]; then case \"\${GIT_REFLOG_ACTION:-}\" in pull*) ;; *) $SCRIPT post-rewrite || true ;; esac; fi"
add_block pre-push "$SCRIPT pre-push </dev/null || true"
