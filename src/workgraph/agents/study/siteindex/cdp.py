# SPDX-License-Identifier: Apache-2.0
"""A small Chrome DevTools Protocol client over the study Chrome's debug port,
used by the automatic sign-in.

Split out of :mod:`workgraph.agents.study.siteindex_autosignin` (ADR-0105),
which imports these names back, so its old names keep working."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import socket
import struct
import urllib.parse
import urllib.request
from typing import Any

from workgraph.agents.study.core import google as google_rules

PORT = 9339


# ------------------------------------------------------- minimal websocket
class _WS:
    """Just enough RFC 6455 for CDP on localhost: text frames, client mask."""

    def __init__(self, url: str, timeout: float = 15.0) -> None:
        u = urllib.parse.urlparse(url)
        if u.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("CDP only on this Mac")
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET {u.path or '/'} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise OSError("websocket closed during handshake")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OSError("websocket handshake refused")
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def _take(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text: str) -> None:
        data = text.encode()
        n = len(data)
        head = bytes([0x81])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(
            head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        )

    def recv(self) -> str:
        parts = b""
        while True:
            b1, b2 = self._take(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._take(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._take(8))[0]
            payload = self._take(n)
            if b1 & 0x0F == 0x8:
                raise OSError("websocket closed by browser")
            if b1 & 0x0F in (0x0, 0x1, 0x2):
                parts += payload
                if b1 & 0x80:
                    return parts.decode("utf-8", errors="replace")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


class Cdp:
    """Driver over Chrome's DevTools endpoint on ``127.0.0.1:port``.

    It never opens, reads or scripts a tab of a host that holds your Google
    session (``core.google``, rule 1) unless ``google`` (you turned
    ``study site signin --google auto`` on)."""

    def __init__(self, port: int = PORT, google: bool = False) -> None:
        self.google = google
        self.base = f"http://127.0.0.1:{port}"
        self.n = 0

    def _http(self, path: str, method: str = "GET") -> Any:
        req = urllib.request.Request(self.base + path, method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"null")

    def alive(self) -> bool:
        try:
            return bool(self._http("/json/version"))
        except (OSError, ValueError):
            return False

    def _ws(self, tab: str) -> str:
        for t in self._http("/json/list"):
            if t.get("id") == tab:
                if not self.google and google_rules.session_url(str(t.get("url"))):
                    return ""
                return str(t.get("webSocketDebuggerUrl") or "")
        return ""

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        url = self._ws(tab)
        if not url:
            return {}
        ws = _WS(url)
        try:
            self.n += 1
            ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == self.n:
                    return dict(msg.get("result") or {})
        finally:
            ws.close()

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """A call on the browser target (not a tab)."""
        ws = _WS(str(self._http("/json/version").get("webSocketDebuggerUrl") or ""))
        try:
            self.n += 1
            ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == self.n:
                    return dict(msg.get("result") or {})
        finally:
            ws.close()

    def open(self, url: str) -> str:
        if not self.google and google_rules.session_url(url):
            return ""
        t = self._http("/json/new?" + urllib.parse.quote(url, safe=":/?&=%"), "PUT")
        return str(t.get("id") or "")

    def pages(self) -> list[tuple[str, str]]:
        return [
            (str(t["id"]), str(t.get("url") or ""))
            for t in self._http("/json/list")
            if t.get("type") == "page"
        ]

    def run_js(self, tab: str, js: str) -> str:
        # Only workgraph's fixed CLICK_SITE / PICK_ACCOUNT scripts reach here.
        try:
            got = self.call(
                tab, "Runtime.evaluate", {"expression": js, "returnByValue": True}
            )
        except (OSError, ValueError):
            return ""
        return str((got.get("result") or {}).get("value") or "")

    def cookie_names(self, tab: str, url: str) -> list[str]:
        try:
            got = self.call(tab, "Network.getCookies", {"urls": [url]})
        except (OSError, ValueError):
            return []
        return [str(c.get("name")) for c in got.get("cookies") or []]

    def close(self, tab: str) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._http(f"/json/close/{tab}")
