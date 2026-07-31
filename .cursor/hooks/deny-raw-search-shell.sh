#!/usr/bin/env bash
# beforeShellExecution hook: deny raw shell invocations of grep / rg / ag /
# ack in this repo. Sibling to deny-codegraph-shell.sh (that file stays
# scoped to codegraph/graphify only). When WorkGraph is enabled, agents
# must orchestrate existing CodeGraph indexes + Graphify graphs via
# workgraph_* tools — not re-search trees on disk (Investigation 032 intent).
#
# Word-boundary matching mirrors deny-codegraph-shell.sh so paths like
# `tests/test_grep_parser.py` or `src/aggregator.py` are not false-positives.
#
# Input (beforeShellExecution): {"command": "...", "cwd": "...", ...}
# Output: {"permission": "allow"|"deny", "user_message": "...",
# "agent_message": "..."}
#
# JSON parse/build goes through hook_json.py (python3), not jq. jq was an
# undocumented, unverified dependency here — see docs/architecture/RISKS.md
# R30. python3 is already a hard project dependency (ADR-0015).

set -euo pipefail

hook_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Fail closed, not silently allow, if python3 itself is unavailable.
# Cursor's hooks are fail-open by default on a crashed/unrunnable hook
# (confirmed against cursor.com/docs/agent/hooks: any exit code other than
# 0 or 2 — including a missing interpreter — proceeds as allow). This is an
# enforcement/security hook, so it must not rely on that default silently
# doing the wrong thing.
if ! command -v python3 >/dev/null 2>&1; then
  cat <<'EOF'
{"permission":"deny","user_message":"Enforcement hook could not run because python3 was not found on PATH; denying by default.","agent_message":"The workgraph repo enforcement hook .cursor/hooks/deny-raw-search-shell.sh requires python3 on PATH to parse its JSON payload, and python3 was not found. Denying by default (fail-closed) rather than relying on Cursor's fail-open default for a crashed hook. Install Python 3.12+ (already required by this project, ADR-0015) and ensure python3 resolves on PATH, then retry."}
EOF
  exit 0
fi

payload="$(cat)"
cmd="$(python3 "$hook_dir/hook_json.py" get command <<<"$payload" 2>/dev/null || true)"

matched=false
# Match grep / rg / ag / ack as standalone command tokens (not substrings).
if [[ "$cmd" =~ (^|[^A-Za-z0-9_.-])grep([^A-Za-z0-9_.-]|$) ]]; then
  matched=true
elif [[ "$cmd" =~ (^|[^A-Za-z0-9_.-])rg([^A-Za-z0-9_.-]|$) ]]; then
  matched=true
elif [[ "$cmd" =~ (^|[^A-Za-z0-9_.-])ag([^A-Za-z0-9_.-]|$) ]]; then
  matched=true
elif [[ "$cmd" =~ (^|[^A-Za-z0-9_.-])ack([^A-Za-z0-9_.-]|$) ]]; then
  matched=true
fi

if [[ "$matched" == true ]]; then
  python3 "$hook_dir/hook_json.py" deny \
    "Raw grep/rg is disabled — use WorkGraph (indexes/graphs already exist)." \
    "Shell grep/rg/ag/ack are disabled in the workgraph repo. Do not re-search the filesystem: CodeGraph and Graphify already cover the code; use workgraph_context / workgraph_blast_radius / workgraph_coupled_repos / workgraph_affected_tests. workgraph_search only for a rare exhaustive literal the index/graph tools cannot answer."
else
  python3 "$hook_dir/hook_json.py" allow
fi
