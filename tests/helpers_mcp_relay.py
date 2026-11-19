# SPDX-License-Identifier: Apache-2.0
"""A fake stdio MCP server and an in-process relay rig for C3/C4 tests."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from workgraph.agents.mcp_gate import GateSession
from workgraph.agents.mcp_proxy import AllowList, Relay

# Tools: two pages on tools/list. tools/call appends the tool name to
# $FAKE_COUNT, sleeps args.sleep, fails on args.fail, answers with an inner
# -32001 refusal on args.refuse, returns args.size bytes of text.
FAKE_SERVER = r"""
import json, os, sys, time
counter = os.environ.get("FAKE_COUNT", os.devnull)
PAGES = [["find", "aggregate", "insert-many", "mysql_query"],
         ["get", "set", "delete", "delete-many"]]
for line in sys.stdin:
    msg = json.loads(line)
    msgs = msg if isinstance(msg, list) else [msg]
    out = []
    for m in msgs:
        meth, mid = m.get("method"), m.get("id")
        if meth == "notifications/initialized":
            with open(counter, "a") as f:
                f.write("NOTIFY\n")
        if mid is None:
            continue
        if meth == "initialize":
            out.append({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"}}})
        elif meth == "tools/list":
            cursor = (m.get("params") or {}).get("cursor")
            page = 1 if cursor == "p2" else 0
            res = {"tools": [{"name": n, "inputSchema": {"type": "object"}}
                             for n in PAGES[page]]}
            if page == 0:
                res["nextCursor"] = "p2"
            out.append({"jsonrpc": "2.0", "id": mid, "result": res})
        elif meth == "tools/call":
            a = m["params"].get("arguments") or {}
            with open(counter, "a") as f:
                f.write(m["params"]["name"] + "\n")
            time.sleep(a.get("sleep", 0))
            if a.get("fail"):
                out.append({"jsonrpc": "2.0", "id": mid, "result": {"isError": True,
                            "content": [{"type": "text", "text": "boom"}]}})
            elif a.get("refuse"):
                out.append({"jsonrpc": "2.0", "id": mid,
                            "error": {"code": -32001, "message": "inner refusal"}})
            else:
                pad = "x" * a.get("size", 0)
                text = "SERVER-RAN " + m["params"]["name"] + " " + pad
                out.append({"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": text}]}})
        elif meth == "ping":
            out.append({"jsonrpc": "2.0", "id": mid, "result": {}})
    for o in out:
        sys.stdout.write(json.dumps(o) + "\n")
    sys.stdout.flush()
"""


class Rig:
    """One relay in this process, talking to the fake server over pipes."""

    def __init__(
        self,
        tmp: Path,
        *,
        name: str = "srv",
        readonly: AllowList | None = None,
        gate: GateSession | None = None,
        on_refusal: Any = None,
        count: Path | None = None,
        cmd: list[str] | None = None,
        guard: Any = None,
    ) -> None:
        script = tmp / "fake_server.py"
        script.write_text(FAKE_SERVER)
        self.count = count or tmp / "count"
        self.count.touch()
        self.c_read, self.c_write = os.pipe()  # client -> relay
        self.r_read, self.r_write = os.pipe()  # relay -> client
        env = {**os.environ, "FAKE_COUNT": str(self.count)}
        self.relay = Relay(
            cmd=cmd or [sys.executable, str(script)],
            env=env,
            name=name,
            readonly=readonly,
            gate=gate,
            on_refusal=on_refusal,
            guard=guard,
            in_fd=self.c_read,
            out_fd=self.r_write,
            grace_s=2.0,
        )
        self.rc: int | None = None
        self.n = 0
        self.replies: dict[Any, Any] = {}
        self.cv = threading.Condition()
        self._closed = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _run(self) -> None:
        self.rc = self.relay.run()
        os.close(self.r_write)

    def _read(self) -> None:
        with os.fdopen(self.r_read, "rb") as handle:
            for line in handle:
                msg = json.loads(line)
                with self.cv:
                    for m in msg if isinstance(msg, list) else [msg]:
                        self.replies[m.get("id")] = m
                    self.cv.notify_all()

    def raw(self, obj: Any) -> None:
        os.write(self.c_write, (json.dumps(obj) + "\n").encode())

    def send(self, method: str, params: Any = None) -> int:
        self.n += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        self.raw(msg)
        return self.n

    def wait_for(self, i: Any, timeout: float = 20) -> Any:
        end = time.time() + timeout
        with self.cv:
            while i not in self.replies:
                left = end - time.time()
                if left <= 0:
                    raise AssertionError(f"no reply to request {i}")
                self.cv.wait(left)
            return self.replies[i]

    def call(self, tool: str, **args: Any) -> Any:
        return self.wait_for(self.send("tools/call", {"name": tool, "arguments": args}))

    def initialize(self, client: str = "unit-test-ide") -> Any:
        return self.wait_for(
            self.send("initialize", {"clientInfo": {"name": client, "version": "9.9"}})
        )

    def executed(self) -> list[str]:
        return [x for x in self.count.read_text().split("\n") if x and x != "NOTIFY"]

    def close(self) -> int | None:
        if not self._closed:
            self._closed = True
            os.close(self.c_write)
            self.thread.join(timeout=30)
            self.reader.join(timeout=5)
            os.close(self.c_read)
        return self.rc
