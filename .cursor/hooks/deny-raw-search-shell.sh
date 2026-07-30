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

set -euo pipefail

payload="$(cat)"
cmd="$(jq -r '.command // empty' <<<"$payload" 2>/dev/null || true)"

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
  jq -n \
    --arg user_message "Raw grep/rg is disabled — use WorkGraph (indexes/graphs already exist)." \
    --arg agent_message "Shell grep/rg/ag/ack are disabled in the workgraph repo. Do not re-search the filesystem: CodeGraph and Graphify already cover the code; use workgraph_context / workgraph_blast_radius / workgraph_coupled_repos / workgraph_affected_tests. workgraph_search only for a rare exhaustive literal the index/graph tools cannot answer." \
    '{permission: "deny", user_message: $user_message, agent_message: $agent_message}'
else
  jq -n '{permission: "allow"}'
fi
