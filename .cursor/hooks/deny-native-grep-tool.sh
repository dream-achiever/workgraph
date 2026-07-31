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
{"permission":"deny","user_message":"Enforcement hook could not run because python3 was not found on PATH; denying by default.","agent_message":"The workgraph repo enforcement hook .cursor/hooks/deny-native-grep-tool.sh requires python3 on PATH to parse its JSON payload, and python3 was not found. Denying by default (fail-closed) rather than relying on Cursor's fail-open default for a crashed hook. Install Python 3.12+ (already required by this project, ADR-0015) and ensure python3 resolves on PATH, then retry."}
EOF
  exit 0
fi

payload="$(cat)"
tool_name="$(python3 "$hook_dir/hook_json.py" get tool_name <<<"$payload" 2>/dev/null || true)"

# Matcher already filters to Grep, but defend in depth if the hook is
# registered more broadly.
if [[ "$tool_name" == "Grep" ]]; then
  python3 "$hook_dir/hook_json.py" deny \
    "Built-in Grep is disabled — use WorkGraph (indexes/graphs already exist)." \
    "Cursor Grep is disabled in the workgraph repo. CodeGraph already indexed the code and Graphify already built the graph; WorkGraph orchestrates them for single- and multi-repo work. Use workgraph_context, workgraph_blast_radius, workgraph_coupled_repos, or workgraph_affected_tests. Use workgraph_search only for a rare exhaustive literal string the index/graph tools cannot answer. Do not fall back to shell grep/rg/ag/ack (also denied)."
else
  python3 "$hook_dir/hook_json.py" allow
fi
