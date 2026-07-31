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
{"permission":"deny","user_message":"Enforcement hook could not run because python3 was not found on PATH; denying by default.","agent_message":"The workgraph repo enforcement hook .cursor/hooks/deny-codegraph-mcp.sh requires python3 on PATH to parse its JSON payload, and python3 was not found. Denying by default (fail-closed) rather than relying on Cursor's fail-open default for a crashed hook. Install Python 3.12+ (already required by this project, ADR-0015) and ensure python3 resolves on PATH, then retry."}
EOF
  exit 0
fi

payload="$(cat)"

tool_name="$(python3 "$hook_dir/hook_json.py" get tool_name <<<"$payload" 2>/dev/null || true)"
server_command="$(python3 "$hook_dir/hook_json.py" get command <<<"$payload" 2>/dev/null || true)"
server_url="$(python3 "$hook_dir/hook_json.py" get url <<<"$payload" 2>/dev/null || true)"

is_codegraph=false
if [[ "$server_command" =~ [Cc][Oo][Dd][Ee][Gg][Rr][Aa][Pp][Hh] ]]; then
  is_codegraph=true
elif [[ "$server_url" =~ [Cc][Oo][Dd][Ee][Gg][Rr][Aa][Pp][Hh] ]]; then
  is_codegraph=true
elif [[ "$tool_name" =~ ^[Cc]odegraph_ ]]; then
  is_codegraph=true
fi

if [[ "$is_codegraph" == true ]]; then
  python3 "$hook_dir/hook_json.py" deny \
    "Codegraph is disabled for this repo — use WorkGraph." \
    "Codegraph is intentionally disabled in the workgraph repo. Use the workgraph MCP tools (workgraph_context, workgraph_blast_radius, workgraph_coupled_repos) instead."
else
  python3 "$hook_dir/hook_json.py" allow
fi
