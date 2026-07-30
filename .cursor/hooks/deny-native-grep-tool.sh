#!/usr/bin/env bash
# preToolUse hook (matcher: Grep): deny Cursor's built-in Grep tool in this
# repo. Exhaustive search goes through workgraph_search; ranked context
# through workgraph_context (Investigation 032 / Phase 12).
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
    --arg user_message "Built-in Grep is disabled in this repo — use workgraph_search." \
    --arg agent_message "Cursor's built-in Grep tool is intentionally disabled in the workgraph repo (Investigation 032 / Phase 12). For exhaustive pattern search use workgraph_search; for ranked cross-repo context use workgraph_context. Do not fall back to shell grep/rg/ag/ack (also denied)." \
    '{permission: "deny", user_message: $user_message, agent_message: $agent_message}'
else
  jq -n '{permission: "allow"}'
fi
