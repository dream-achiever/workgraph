#!/usr/bin/env python3
"""Shared JSON helper for .cursor/hooks/*.sh — replaces jq.

jq was an undocumented, unverified external dependency for these
enforcement hooks (see docs/architecture/RISKS.md R30): nothing checked for
it, nothing documented it, and Cursor's hooks are fail-open by default on a
crashed/unrunnable hook (confirmed against cursor.com/docs/agent/hooks), so
a machine without jq silently disabled every one of these hooks instead of
raising an error. python3 replaces it because Python 3.12+ is already a
hard project dependency (ADR-0015 / pyproject.toml); jq never was.

Subcommands:

  get <field> [<field> ...]
      Print each field's string value from the JSON payload on stdin, one
      per line, empty string for a missing/non-string/null value. Malformed
      or empty stdin degrades to an empty value for every field — this
      matches jq's original ``'.field // empty'`` + ``2>/dev/null || true``
      fallback exactly, not a new/stricter failure mode.

  allow
      Print ``{"permission": "allow"}``.

  deny <user_message> <agent_message>
      Print ``{"permission": "deny", "user_message": ..., "agent_message":
      ...}``.
"""

from __future__ import annotations

import json
import sys


def _cmd_get(fields: list[str]) -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    for field in fields:
        value = payload.get(field)
        print(value if isinstance(value, str) else "")
    return 0


def _cmd_allow() -> int:
    print(json.dumps({"permission": "allow"}))
    return 0


def _cmd_deny(user_message: str, agent_message: str) -> int:
    print(
        json.dumps(
            {
                "permission": "deny",
                "user_message": user_message,
                "agent_message": agent_message,
            }
        )
    )
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print(
            "usage: hook_json.py get <field>... | allow | deny <user> <agent>",
            file=sys.stderr,
        )
        return 2
    cmd, *rest = argv
    if cmd == "get":
        return _cmd_get(rest)
    if cmd == "allow":
        return _cmd_allow()
    if cmd == "deny":
        if len(rest) != 2:
            print(
                "usage: hook_json.py deny <user_message> <agent_message>",
                file=sys.stderr,
            )
            return 2
        return _cmd_deny(rest[0], rest[1])
    print(f"unknown subcommand: {cmd!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
