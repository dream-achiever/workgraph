#!/usr/bin/env bash
# beforeShellExecution hook: deny terminal commands that invoke the
# `codegraph` or `graphify` CLI binaries directly in this repo. This closes
# the fallback path around deny-codegraph-mcp.sh — an agent blocked at the
# MCP level should not be able to route around it via a raw shell command.
# WorkGraph is the sole graph/context tool here (ADR-0028's 2026-07-30
# amendment; .cursor/rules/provider-first-dev.mdc).
#
# Deliberately does NOT block references to WorkGraph's own internal files
# that happen to contain these words as a substring (e.g.
# `src/workgraph/plugins/codegraph.py`, `graphify-out/`,
# `tests/test_codegraph_integration.py`) — only matches the binary name as a
# standalone command token, via word-boundary matching, so those files
# remain fully readable/runnable via shell as before.
#
# Input (beforeShellExecution): {"command": "...", "cwd": "...", "sandbox": bool}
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
{"permission":"deny","user_message":"Enforcement hook could not run because python3 was not found on PATH; denying by default.","agent_message":"The workgraph repo enforcement hook .cursor/hooks/deny-codegraph-shell.sh requires python3 on PATH to parse its JSON payload, and python3 was not found. Denying by default (fail-closed) rather than relying on Cursor's fail-open default for a crashed hook. Install Python 3.12+ (already required by this project, ADR-0015) and ensure python3 resolves on PATH, then retry."}
EOF
  exit 0
fi

payload="$(cat)"
cmd="$(python3 "$hook_dir/hook_json.py" get command <<<"$payload" 2>/dev/null || true)"

# Word-boundary match: a "boundary" is start/end of string or any char that
# is not part of an identifier/path/version token ([A-Za-z0-9_.-]). This
# matches `codegraph`/`graphify` as an invoked command name (bare, via a
# path, or via a wrapper like `uv run codegraph ...`) while leaving
# substrings like `codegraph.py`, `test_codegraph_...`, or `graphify-out/`
# alone.
matched=false
if [[ "$cmd" =~ (^|[^A-Za-z0-9_.-])[Cc]odegraph([^A-Za-z0-9_.-]|$) ]]; then
  matched=true
elif [[ "$cmd" =~ (^|[^A-Za-z0-9_.-])[Gg]raphify([^A-Za-z0-9_.-]|$) ]]; then
  matched=true
fi

if [[ "$matched" == true ]]; then
  python3 "$hook_dir/hook_json.py" deny \
    "Codegraph/Graphify CLI is disabled for this repo — use WorkGraph." \
    "The codegraph/graphify CLIs are intentionally disabled in the workgraph repo (same policy as the MCP-level block). Use the workgraph MCP tools (workgraph_context, workgraph_blast_radius, workgraph_coupled_repos) or the workgraph CLI (workgraph graph blast-radius / graph deps) instead."
else
  python3 "$hook_dir/hook_json.py" allow
fi
