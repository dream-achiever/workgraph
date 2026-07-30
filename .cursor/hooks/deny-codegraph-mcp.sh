#!/usr/bin/env bash
# beforeMCPExecution hook: deny calls routed to the "codegraph" MCP server in
# this repo only. WorkGraph is the sole graph/context tool here (ADR-0028's
# 2026-07-30 amendment; .cursor/rules/provider-first-dev.mdc). The global,
# user-level Cursor MCP config on this machine still registers codegraph for
# every other project — untouched by this hook, which only ever sees calls
# made from within this checkout.
#
# Input (beforeMCPExecution): {"tool_name": "...", "tool_input": "...",
# "command": "..."} for stdio servers or {"url": "..."} for remote servers.
# Output: {"permission": "allow"|"deny", "user_message": "...",
# "agent_message": "..."} (snake_case, confirmed against cursor.com/docs/agent/hooks).

set -euo pipefail

payload="$(cat)"

tool_name="$(jq -r '.tool_name // empty' <<<"$payload" 2>/dev/null || true)"
server_command="$(jq -r '.command // empty' <<<"$payload" 2>/dev/null || true)"
server_url="$(jq -r '.url // empty' <<<"$payload" 2>/dev/null || true)"

is_codegraph=false
if [[ "$server_command" =~ [Cc][Oo][Dd][Ee][Gg][Rr][Aa][Pp][Hh] ]]; then
  is_codegraph=true
elif [[ "$server_url" =~ [Cc][Oo][Dd][Ee][Gg][Rr][Aa][Pp][Hh] ]]; then
  is_codegraph=true
elif [[ "$tool_name" =~ ^[Cc]odegraph_ ]]; then
  is_codegraph=true
fi

if [[ "$is_codegraph" == true ]]; then
  jq -n \
    --arg user_message "Codegraph is disabled for this repo — use WorkGraph." \
    --arg agent_message "Codegraph is intentionally disabled in the workgraph repo. Use the workgraph MCP tools (workgraph_context, workgraph_blast_radius, workgraph_coupled_repos) instead." \
    '{permission: "deny", user_message: $user_message, agent_message: $agent_message}'
else
  jq -n '{permission: "allow"}'
fi
