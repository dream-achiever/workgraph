# SPDX-License-Identifier: Apache-2.0
"""Minimal IPC ping tests."""

from __future__ import annotations

import os
from pathlib import Path

from workgraph.ipc import (
    PROTOCOL_VERSION,
    IpcServer,
    ipc_path_for,
    ping_request,
    send_request,
)


def test_ping_roundtrip(tmp_path: Path) -> None:
    sock = ipc_path_for(tmp_path)
    server = IpcServer(socket_path=sock)

    def _ping(_req: dict[str, object]) -> dict[str, object]:
        return {"v": PROTOCOL_VERSION, "ok": True, "op": "ping", "pid": 1}

    server.register("ping", _ping)
    server.start()
    try:
        assert sock.exists()
        assert sock.stat().st_mode & 0o777 == 0o600
        resp = send_request(sock, ping_request())
        assert resp["ok"] is True
        assert resp["op"] == "ping"
    finally:
        server.stop()
    assert not sock.exists()


def test_socket_mode_independent_of_umask(tmp_path: Path) -> None:
    """chmod 0600 after bind must beat a permissive umask (not inherit it)."""
    sock = ipc_path_for(tmp_path)
    server = IpcServer(socket_path=sock)
    server.register(
        "ping",
        lambda _r: {"v": PROTOCOL_VERSION, "ok": True, "op": "ping"},
    )
    previous = os.umask(0)  # would otherwise allow world-writable socket inode
    try:
        server.start()
        mode = sock.stat().st_mode & 0o777
        assert mode == 0o600, f"expected 0o600 after chmod, got {oct(mode)}"
        assert mode & 0o077 == 0, "group/other bits must be clear"
    finally:
        os.umask(previous)
        server.stop()
