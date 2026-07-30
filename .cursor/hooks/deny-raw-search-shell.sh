#!/usr/bin/env bash
# beforeShellExecution hook: deny raw shell invocations of grep / rg / ag /
# ack in this repo. Sibling to deny-codegraph-shell.sh (that file stays
# scoped to codegraph/graphify only — Investigation 032). Agents should use
# workgraph_search (exhaustive) or workgraph_context (ranked) instead.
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
    --arg user_message "Raw grep/rg/ag/ack is disabled in this repo — use workgraph_search." \
    --arg agent_message "Shell grep/rg/ag/ack are intentionally disabled in the workgraph repo (Investigation 032 / Phase 12). Use workgraph_search for exhaustive matches or workgraph_context for ranked context." \
    '{permission: "deny", user_message: $user_message, agent_message: $agent_message}'
else
  jq -n '{permission: "allow"}'
fi
