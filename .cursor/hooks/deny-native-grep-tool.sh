#!/usr/bin/env bash
# preToolUse hook (matcher: Grep): deny Cursor's built-in Grep tool in this
# repo. When WorkGraph is installed/running/enabled, agents must not
# re-search the filesystem — CodeGraph indexes and Graphify graphs already
# exist; WorkGraph orchestrates them (Investigation 032 intent).
#
# Input (preToolUse): {"tool_name": "Grep", "tool_input": {...}, ...}
# Output: {"permission": "allow"|"deny", "user_message": "...",
# "agent_message": "..."} — same shape as beforeMCPExecution /
# beforeShellExecution (confirmed against cursor.com/docs/hooks).

set -euo pipefail

payload="$(cat)"
tool_name="$(jq -r '.tool_name // empty' <<<"$payload" 2>/dev/null || true)"

# Matcher already filters to Grep, but defend in depth if the hook is
# registered more broadly.
if [[ "$tool_name" == "Grep" ]]; then
  jq -n \
    --arg user_message "Built-in Grep is disabled — use WorkGraph (indexes/graphs already exist)." \
    --arg agent_message "Cursor Grep is disabled in the workgraph repo. CodeGraph already indexed the code and Graphify already built the graph; WorkGraph orchestrates them for single- and multi-repo work. Use workgraph_context, workgraph_blast_radius, workgraph_coupled_repos, or workgraph_affected_tests. Use workgraph_search only for a rare exhaustive literal string the index/graph tools cannot answer. Do not fall back to shell grep/rg/ag/ack (also denied)." \
    '{permission: "deny", user_message: $user_message, agent_message: $agent_message}'
else
  jq -n '{permission: "allow"}'
fi
