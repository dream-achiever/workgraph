#!/bin/sh
# Install git hooks so this checkout reinstalls workgraph after a commit on a
# release branch, a pull or a push, and bumps the version after a feature or
# fix commit (ADR-0055).
#
# Idempotent. Adds a marked block to reference-transaction (every `git pull`,
# including one that pulls nothing), post-merge / post-rewrite (merges and
# rebases done outside `git pull`, e.g. an IDE's fetch + merge) and pre-push (which first runs the quality
# gate, scripts/git-hooks/quality-gate.sh, and refuses a red push). Hooks that already exist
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
    hook="$1"; body="$2"; where="${3:-append}"
    path="$HOOKS_DIR/$hook"
    strip_block "$path"
    [ -s "$path" ] || printf '#!/bin/sh\n' >"$path"
    block="$(printf '%s\n%s\n%s' "$START" "$body" "$END")"
    if [ "$where" = top ]; then
        # After the shebang, before other tools' blocks: graphify's post-commit
        # block exits early in several cases, so an appended block may never run.
        { head -n 1 "$path"; echo "$block"; tail -n +2 "$path"; } >"$path.tmp"
        cat "$path.tmp" >"$path" && rm -f "$path.tmp"
    else
        echo "$block" >>"$path"
    fi
    chmod +x "$path"
    echo "installed $path"
}

if [ "${1:-}" = "--uninstall" ]; then
    for h in reference-transaction post-merge post-rewrite pre-push post-commit commit-msg; do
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
# Refuse a push whose code fails the quality gate (ruff, black, mypy) before
# it reinstalls; skip once with WORKGRAPH_SKIP_GATE=1 (it warns). A checkout
# without the gate script pushes as before. At the top, so another tool's
# block that exits early cannot hide the gate.
add_block pre-push "_wg_gate=\"\$(git rev-parse --show-toplevel)/scripts/git-hooks/quality-gate.sh\"
if [ -f \"\$_wg_gate\" ]; then
    sh \"\$_wg_gate\" </dev/null || { echo 'workgraph: push refused by the quality gate' >&2; exit 1; }
fi
$SCRIPT pre-push </dev/null || true" top
# A commit on a release branch (default main; `git config workgraph.bumpBranches`)
# first bumps the version for feat/fix commits (amending it into the same
# commit and tagging vX.Y.Z), then reinstalls. The amend runs this hook again
# with WORKGRAPH_BUMPING=1, which skips the block, so it installs once.
# Exit 3 means the quality gate held the release: no bump, so no reinstall.
add_block post-commit "if [ \"\${WORKGRAPH_BUMPING:-0}\" != 1 ]; then
    _wg_root=\"\$(git rev-parse --show-toplevel)\"
    _wg_held=0
    python3 \"\$_wg_root/scripts/git-hooks/bump-version.py\" || _wg_held=\$?
    _wg_branches=\"\$(git config --get workgraph.bumpBranches || echo main)\"
    case \" \$_wg_branches \" in
    *\" \$(git branch --show-current) \"*) [ \"\$_wg_held\" = 3 ] || $SCRIPT post-commit </dev/null || true ;;
    esac
fi" top
# Refuse a commit that changes package code unless its subject is Conventional
# Commits (a subject like "Suggested commit message: feat: x" or "changes"
# would silently make no release). Skip once with WORKGRAPH_NO_BUMP=1.
add_block commit-msg "_wg_bump=\"\$(git rev-parse --show-toplevel)/scripts/git-hooks/bump-version.py\"
if [ -f \"\$_wg_bump\" ] && command -v python3 >/dev/null 2>&1; then
    python3 \"\$_wg_bump\" --check-message \"\$1\" || exit 1
fi" top
# Publish the vX.Y.Z tags with every push.
git -C "$ROOT" config push.followTags true
