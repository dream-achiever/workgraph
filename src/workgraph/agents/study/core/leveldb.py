# SPDX-License-Identifier: Apache-2.0
"""Read-only LevelDB reader, just enough for a browser's local storage.

Chromium keeps ``localStorage`` in LevelDB: recent writes in ``*.log`` files
(write batches), older ones compacted into ``*.ldb`` tables whose blocks are
Snappy-compressed and whose keys share prefixes with the key before them. A
plain byte search misses those, so this walks both formats and yields every
``(user key, value, sequence number)``; the highest sequence is the newest.
Pure Python, no dependencies; never writes.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from pathlib import Path

Entry = tuple[bytes, bytes, int]  # user key, value, sequence (newest = highest)
TABLE_MAGIC = 0xDB4775248B80FB57
MAX_BLOCK = 64 * 1024 * 1024


def varint(data: bytes, pos: int) -> tuple[int, int]:
    n = shift = 0
    while pos < len(data):
        byte = data[pos]
        n |= (byte & 0x7F) << shift
        pos += 1
        if not byte & 0x80:
            return n, pos
        shift += 7
        if shift > 63:
            break
    raise ValueError("bad varint")


def snappy(data: bytes) -> bytes:
    """Decompress a raw Snappy block."""
    size, pos = varint(data, 0)
    if size > MAX_BLOCK:
        raise ValueError("block too large")
    out = bytearray()
    while pos < len(data):
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:  # literal
            n = tag >> 2
            if n >= 60:
                extra = n - 59
                n = int.from_bytes(data[pos : pos + extra], "little")
                pos += extra
            n += 1
            out += data[pos : pos + n]
            pos += n
            continue
        if kind == 1:
            length = ((tag >> 2) & 7) + 4
            offset = ((tag >> 5) << 8) | data[pos]
            pos += 1
        elif kind == 2:
            length = (tag >> 2) + 1
            offset = int.from_bytes(data[pos : pos + 2], "little")
            pos += 2
        else:
            length = (tag >> 2) + 1
            offset = int.from_bytes(data[pos : pos + 4], "little")
            pos += 4
        if offset <= 0 or offset > len(out):
            raise ValueError("bad snappy offset")
        for _ in range(length):  # copies may overlap their own output
            out.append(out[-offset])
    if len(out) != size:
        raise ValueError("snappy size mismatch")
    return bytes(out)


def _block(data: bytes, offset: int, size: int) -> bytes:
    raw = data[offset : offset + size]
    kind = data[offset + size : offset + size + 1]
    if kind == b"\x01":
        return snappy(raw)
    if kind == b"\x00":
        return raw
    raise ValueError("unknown block compression")


def _entries(block: bytes) -> Iterator[tuple[bytes, bytes]]:
    """(full key, value) of one table block; keys rebuilt from shared prefixes."""
    if len(block) < 4:
        return
    restarts = struct.unpack_from("<I", block, len(block) - 4)[0]
    end = len(block) - 4 - 4 * restarts
    pos, key = 0, b""
    while 0 <= pos < end:
        shared, pos = varint(block, pos)
        own, pos = varint(block, pos)
        vlen, pos = varint(block, pos)
        key = key[:shared] + block[pos : pos + own]
        pos += own
        yield key, block[pos : pos + vlen]
        pos += vlen


def _handle(data: bytes, pos: int) -> tuple[int, int, int]:
    off, pos = varint(data, pos)
    size, pos = varint(data, pos)
    return off, size, pos


def table(path: Path, deletes: bool = False) -> Iterator[Entry]:
    """Puts in a table; with ``deletes``, deletions too (value ``None``)."""
    data = path.read_bytes()
    if (
        len(data) < 48
        or struct.unpack_from("<Q", data, len(data) - 8)[0] != TABLE_MAGIC
    ):
        return
    footer = len(data) - 48
    _, _, pos = _handle(data, footer)  # metaindex (unused)
    ioff, isize, _ = _handle(data, pos)
    for _, handle in _entries(_block(data, ioff, isize)):
        off, size, _ = _handle(handle, 0)
        try:
            block = _block(data, off, size)
        except ValueError:
            continue
        for ikey, value in _entries(block):
            if len(ikey) < 8:
                continue
            tag = struct.unpack_from("<Q", ikey, len(ikey) - 8)[0]
            if tag & 0xFF == 1:  # a value (0 = a deletion)
                yield ikey[:-8], value, tag >> 8
            elif deletes and tag & 0xFF == 0:
                yield ikey[:-8], None, tag >> 8  # type: ignore[misc]


def log(path: Path, deletes: bool = False) -> Iterator[Entry]:
    """Puts in a write-ahead log: 32 KB blocks of checksummed records holding
    write batches (sequence, count, then put/delete records)."""
    data = path.read_bytes()
    payload, buf, pos = [], bytearray(), 0
    while pos + 7 <= len(data):
        block_left = 32768 - pos % 32768
        if block_left < 7:
            pos += block_left
            continue
        length = struct.unpack_from("<H", data, pos + 4)[0]
        kind = data[pos + 6]
        chunk = data[pos + 7 : pos + 7 + length]
        pos += 7 + length
        if kind == 0 and length == 0:
            pos += 32768 - pos % 32768 if pos % 32768 else 0
            continue
        if kind in (1, 2):  # full or first
            buf = bytearray(chunk)
        else:
            buf += chunk
        if kind in (1, 4):  # full or last
            payload.append(bytes(buf))
    for batch in payload:
        if len(batch) < 12:
            continue
        seq = struct.unpack_from("<Q", batch, 0)[0]
        count = struct.unpack_from("<I", batch, 8)[0]
        p = 12
        try:
            for i in range(count):
                op = batch[p]
                p += 1
                klen, p = varint(batch, p)
                key = batch[p : p + klen]
                p += klen
                if op == 1:
                    vlen, p = varint(batch, p)
                    yield key, batch[p : p + vlen], seq + i
                    p += vlen
                elif deletes:
                    yield key, None, seq + i  # type: ignore[misc]
        except (IndexError, ValueError):
            continue


def entries(folder: Path) -> Iterator[Entry]:
    """Every put in a LevelDB folder (tables and logs); unreadable files skipped."""
    for f in sorted(folder.glob("*.ldb")) + sorted(folder.glob("*.log")):
        reader = table if f.suffix == ".ldb" else log
        try:
            yield from reader(f)
        except (OSError, ValueError, struct.error, IndexError):
            continue


def ops(folder: Path) -> Iterator[tuple[bytes, bytes | None, int]]:
    """Every put and deletion (value ``None``) in a LevelDB folder: the
    highest sequence per key says whether the key still exists."""
    for f in sorted(folder.glob("*.ldb")) + sorted(folder.glob("*.log")):
        reader = table if f.suffix == ".ldb" else log
        try:
            yield from reader(f, deletes=True)
        except (OSError, ValueError, struct.error, IndexError):
            continue
