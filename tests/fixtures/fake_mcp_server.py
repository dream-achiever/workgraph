# SPDX-License-Identifier: Apache-2.0
"""A minimal stdio MCP server for `workgraph agents mcp test` tests.

Mode is the first argument:
  ok        two pages of tools; echoes tools/call arguments
  noisy     prints a non-JSON line before answering
  slow      never answers initialize
  slow-once never answers on the first run (marker file), answers after
  crash     prints a secret-looking line to stderr and exits
  error     answers tools/list with a JSON-RPC error
  fork      starts a child that sleeps and writes its pid to argv[2]
  env       reports FAKE_SECRET's length via tools/call (never its value)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"

if mode == "crash":
    print("fatal: login failed password=hunter2 for user app", file=sys.stderr)
    sys.exit(3)
if mode == "fork":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(sys.argv[2], "w") as handle:
        handle.write(str(child.pid))
if mode == "slow-once":
    marker = sys.argv[2]
    if not os.path.exists(marker):
        open(marker, "w").close()
        time.sleep(60)


def reply(rid: object, result: object) -> None:
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)


for line in sys.stdin:
    msg = json.loads(line)
    method, rid = msg.get("method"), msg.get("id")
    if rid is None:
        continue  # notification
    if method == "initialize":
        if mode == "slow":
            time.sleep(60)
        if mode == "noisy":
            print("starting up (not JSON)", flush=True)
        reply(
            rid,
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"},
            },
        )
    elif method == "tools/list":
        if mode == "error":
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {"code": -32000, "message": "boom"},
                    }
                ),
                flush=True,
            )
            continue
        cursor = (msg.get("params") or {}).get("cursor")
        if cursor is None:
            reply(
                rid,
                {
                    "tools": [{"name": "get_item"}, {"name": "list_items"}],
                    "nextCursor": "p2",
                },
            )
        else:
            reply(rid, {"tools": [{"name": "set_item"}]})
    elif method == "tools/call":
        params = msg.get("params") or {}
        if mode == "env":
            text = f"secret length {len(os.environ.get('FAKE_SECRET', ''))}"
        else:
            args = json.dumps(params.get("arguments"))
            text = f"called {params.get('name')} with {args}"
        reply(rid, {"content": [{"type": "text", "text": text}]})
