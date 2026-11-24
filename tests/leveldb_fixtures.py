# SPDX-License-Identifier: Apache-2.0
"""Write tiny LevelDB logs and tables (no compression or a hand-made Snappy
block) so the reader is tested on the real on-disk formats."""

from __future__ import annotations

import struct
from pathlib import Path


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def write_log(path: Path, seq: int, puts: list[tuple[bytes, bytes]]) -> None:
    batch = struct.pack("<QI", seq, len(puts))
    for k, v in puts:
        batch += b"\x01" + varint(len(k)) + k + varint(len(v)) + v
    path.write_bytes(b"\0\0\0\0" + struct.pack("<H", len(batch)) + b"\x01" + batch)


def snappy_literal(raw: bytes) -> bytes:
    """A valid Snappy block made only of literals (60-byte runs)."""
    out = bytearray(varint(len(raw)))
    for i in range(0, len(raw), 60):
        part = raw[i : i + 60]
        out.append((len(part) - 1) << 2)
        out += part
    return bytes(out)


def _block(entries: list[tuple[bytes, bytes]]) -> bytes:
    out, prev = bytearray(), b""
    for k, v in entries:
        shared = 0
        while shared < min(len(k), len(prev)) and k[shared] == prev[shared]:
            shared += 1
        out += varint(shared) + varint(len(k) - shared) + varint(len(v))
        out += k[shared:] + v
        prev = k
    return bytes(out) + struct.pack("<II", 0, 1)


def write_table(
    path: Path, puts: list[tuple[bytes, bytes, int]], compress: bool
) -> None:
    ents = sorted((k + struct.pack("<Q", (seq << 8) | 1), v) for k, v, seq in puts)
    data = _block(ents)
    body = snappy_literal(data) if compress else data
    blob = body + (b"\x01" if compress else b"\x00") + b"\0\0\0\0"
    index = _block([(ents[-1][0], varint(0) + varint(len(body)))])
    ioff = len(blob)
    blob += index + b"\x00\0\0\0\0"
    footer = varint(0) + varint(0) + varint(ioff) + varint(len(index))
    blob += footer.ljust(40, b"\0") + struct.pack("<Q", 0xDB4775248B80FB57)
    path.write_bytes(blob)
