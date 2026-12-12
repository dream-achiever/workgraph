# SPDX-License-Identifier: Apache-2.0
"""A one-page text PDF with the standard Helvetica fonts, no dependency.

Made for résumés an applicant tracking system (ATS) must read: real text in
reading order, standard fonts, no images, tables or columns. ``width`` measures
text with the fonts' published metrics, so callers can wrap lines and know the
page fits before writing it.
"""

from __future__ import annotations

import unicodedata
import zlib
from dataclasses import dataclass, field

A4 = (595.28, 841.89)  # points

FONTS = {"R": "Helvetica", "B": "Helvetica-Bold", "I": "Helvetica-Oblique"}

# Advance widths (1/1000 em) of ASCII 32..126 (Adobe Core 14 AFM files).
_REG = (
    "278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 "
    "1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 "
    "333 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 "
    "556 556 333 500 278 556 500 722 500 500 500 334 260 334 584"
)
_BOLD = (
    "278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 333 333 584 584 584 611 "
    "975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 333 278 333 584 556 "
    "333 556 611 556 611 556 333 611 611 278 278 556 278 889 611 611 "
    "611 611 389 556 333 611 556 778 556 556 500 389 280 389 584"
)
_WIDTHS = {
    "R": dict(zip(range(32, 127), map(int, _REG.split()), strict=True)),
    "B": dict(zip(range(32, 127), map(int, _BOLD.split()), strict=True)),
}
_WIDTHS["I"] = _WIDTHS["R"]
# WinAnsi punctuation outside ASCII: byte -> (regular, bold) width
_EXTRA = {
    0x91: (222, 278),
    0x92: (222, 278),
    0x93: (333, 500),
    0x94: (333, 500),
    0x95: (350, 350),
    0x96: (556, 556),
    0x97: (1000, 1000),
}
_MAP = {
    "\u2018": 0x91,
    "\u2019": 0x92,
    "\u201c": 0x93,
    "\u201d": 0x94,
    "\u2022": 0x95,
    "\u25cf": 0x95,  # black circle -> bullet
    "\u25aa": 0x95,
    "\u2013": 0x96,
    "\u2014": 0x97,
}
_SPACES = {"\u00a0": " ", "\u2009": " ", "\u202f": " ", "\t": " "}
_DROP = {"\u200b", "\u200c", "\u200d", "\ufeff"}


def encode(text: str) -> bytes:
    """``text`` in WinAnsi: ASCII, the punctuation above, else its plain
    letters (é -> e), else '?'. ₹ becomes "Rs"."""
    out = bytearray()
    for ch in text:
        if ch in _DROP:
            continue
        ch = _SPACES.get(ch, ch)
        if 32 <= ord(ch) < 127:
            out.append(ord(ch))
        elif ch in _MAP:
            out.append(_MAP[ch])
        elif ch == "₹":
            out += b"Rs"
        else:
            plain = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore")
            out += plain or b"?"
    return bytes(out)


def width(text: str, font: str, size: float) -> float:
    """Width in points of ``text`` set in ``font`` (R, B or I) at ``size``."""
    table = _WIDTHS[font]
    total = 0
    for b in encode(text):
        if b in _EXTRA:
            total += _EXTRA[b][1 if font == "B" else 0]
        else:
            total += table.get(b, 556)
    return total * size / 1000


def wrap(text: str, font: str, size: float, max_w: float) -> list[str]:
    """Lines of ``text`` no wider than ``max_w`` (a word longer than a line
    stays whole on its own line)."""
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}" if cur else word
        if cur and width(trial, font, size) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _esc(raw: bytes) -> bytes:
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


@dataclass
class Page:
    """Drawing operations of one page, in reading order."""

    ops: list[bytes] = field(default_factory=list)

    def text(
        self, x: float, y: float, s: str, font: str = "R", size: float = 10
    ) -> None:
        self.ops.append(
            b"BT /F%s %.2f Tf %.2f %.2f Td (%s) Tj ET"
            % (font.encode(), size, x, y, _esc(encode(s)))
        )

    def rule(self, x1: float, y: float, x2: float, w: float = 0.6) -> None:
        self.ops.append(b"%.2f w %.2f %.2f m %.2f %.2f l S" % (w, x1, y, x2, y))


def write(
    page: Page, title: str = "", author: str = "", size: tuple[float, float] = A4
) -> bytes:
    """The PDF file bytes of one page."""
    stream = zlib.compress(b"\n".join(page.ops))
    font_ids = {k: 5 + i for i, k in enumerate(FONTS)}
    objs: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] "
        b"/Resources << /Font << %s >> >> /Contents 4 0 R >>"
        % (
            size[0],
            size[1],
            b" ".join(b"/F%s %d 0 R" % (k.encode(), n) for k, n in font_ids.items()),
        ),
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream"
        % (len(stream), stream),
    ]
    for name in FONTS.values():
        objs.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /%s "
            b"/Encoding /WinAnsiEncoding >>" % name.encode()
        )
    objs.append(
        b"<< /Title (%s) /Author (%s) /Producer (workgraph) >>"
        % (_esc(encode(title)), _esc(encode(author)))
    )
    info = len(objs)
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += (
        b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (
            len(objs) + 1,
            info,
            xref,
        )
    )
    return bytes(out)
