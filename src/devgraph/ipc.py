# SPDX-License-Identifier: Apache-2.0
"""Minimal local IPC: Unix domain socket, NDJSON, ping only (M4a scaffolding)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.log import get_logger

logger = get_logger(__name__)

IPC_FILENAME = "ipc.sock"
PROTOCOL_VERSION = 1
# macOS sockaddr_un.sun_path is typically 104 bytes including NUL.
_UNIX_PATH_MAX = 100
# Prefer a short fixed prefix — ``tempfile.gettempdir()`` is often too deep
# under macOS `$TMPDIR` / pytest for AF_UNIX.
_SHORT_SOCK_DIR = Path("/tmp")


def ipc_path_for(data_dir: Path) -> Path:
    """Socket path for ``data_dir``, shortened when AF_UNIX would overflow.

    Prefers ``<data_dir>/ipc.sock`` so the socket sits next to the instance
    lock. When that absolute path is too long for AF_UNIX (common under nested
    pytest temp dirs), falls back to a stable hashed name under ``/tmp``.
    """
    data = data_dir.expanduser().resolve()
    candidate = data / IPC_FILENAME
    if len(os.fsencode(str(candidate))) <= _UNIX_PATH_MAX:
        return candidate
    digest = hashlib.sha256(os.fsencode(str(data))).hexdigest()[:20]
    return _SHORT_SOCK_DIR / f"workgraph-{digest}.sock"


def encode_message(payload: dict[str, Any]) -> bytes:
    """One NDJSON line."""
    return (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")


def decode_line(line: bytes) -> dict[str, Any]:
    """Parse one NDJSON line into a dict."""
    data = json.loads(line.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("IPC message must be a JSON object")
    return data


Handler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class IpcServer:
    """Accept one request/response per connection (ping handler in M4a)."""

    socket_path: Path
    handlers: dict[str, Handler] = field(default_factory=dict)
    _sock: socket.socket | None = None
    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)

    def register(self, op: str, handler: Handler) -> None:
        """Register an ``op`` handler."""
        self.handlers[op] = handler

    def start(self) -> None:
        """Bind the socket (user-only) and serve in a background thread."""
        path = self.socket_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(path))
        # Bind creates the socket inode subject to umask; chmod after bind so
        # the socket is user-only regardless of the process umask.
        os.chmod(path, 0o600)
        sock.listen(8)
        sock.settimeout(0.5)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._serve_loop, name="workgraph-ipc", daemon=True
        )
        self._thread.start()
        logger.info("IPC listening on %s", path)

    def stop(self) -> None:
        """Stop accepting and remove the socket file."""
        self._stop.set()
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        with contextlib.suppress(OSError):
            self.socket_path.unlink(missing_ok=True)
        logger.debug("IPC stopped")

    def _serve_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                continue
            try:
                self._handle_conn(conn)
            finally:
                with contextlib.suppress(OSError):
                    conn.close()

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        buf = b""
        while b"\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                return
            buf += chunk
            if len(buf) > 64_000:
                conn.sendall(
                    encode_message(
                        {
                            "v": PROTOCOL_VERSION,
                            "ok": False,
                            "error": "message too large",
                        }
                    )
                )
                return
        line, _rest = buf.split(b"\n", 1)
        try:
            req = decode_line(line)
        except (ValueError, json.JSONDecodeError) as exc:
            conn.sendall(
                encode_message(
                    {
                        "v": PROTOCOL_VERSION,
                        "ok": False,
                        "error": f"invalid json: {exc}",
                    }
                )
            )
            return
        op = req.get("op")
        if not isinstance(op, str) or op not in self.handlers:
            conn.sendall(
                encode_message(
                    {
                        "v": PROTOCOL_VERSION,
                        "ok": False,
                        "error": f"unknown op: {op!r}",
                    }
                )
            )
            return
        try:
            resp = self.handlers[op](req)
        except Exception as exc:
            logger.exception("IPC handler %s failed", op)
            conn.sendall(
                encode_message(
                    {
                        "v": PROTOCOL_VERSION,
                        "ok": False,
                        "op": op,
                        "error": str(exc),
                    }
                )
            )
            return
        resp.setdefault("v", PROTOCOL_VERSION)
        resp.setdefault("op", op)
        conn.sendall(encode_message(resp))


def ping_request() -> dict[str, Any]:
    """Build a ping request payload."""
    return {"v": PROTOCOL_VERSION, "op": "ping"}


def send_request(
    socket_path: Path,
    payload: dict[str, Any],
    *,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Send one NDJSON request and return the response object."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(socket_path))
        sock.sendall(encode_message(payload))
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("IPC server closed connection")
            buf += chunk
        line = buf.split(b"\n", 1)[0]
        return decode_line(line)
    finally:
        sock.close()
