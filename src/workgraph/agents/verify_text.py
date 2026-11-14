# SPDX-License-Identifier: Apache-2.0
"""Grounding check for agent-written text (product plan v3 E4).

``workgraph agents verify-text FILE --sources FILE... [--json] [--out PATH]``

An agent (or a local model) writes a report, a brief or a handoff capsule.
Ids, ticket keys, versions, paths, dates and counts in that text are the
details a reader acts on and the details a model is most likely to invent.
This check extracts them and flags each one that appears in none of the
sources. No model is involved; the check is a plain text match, so the
result is reproducible and cheap.

- A token counts as found when the same token appears in a source with the
  same edges (``12`` is not found inside ``2012``).
- Paths are compared with ``~`` and the home folder treated as the same.
- Output: the text with every unverified token marked ``⚠``, a closing line
  that lists them, and (``--json``) a list for scripts.
- Exit code: 0 when every token is found, 4 when any is not, 1 on errors.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

MARK = "⚠"
MAX_INPUT = 4 * 1024 * 1024

# Order matters: longer, more specific kinds first; their spans are masked so a
# number inside a path or a version is not reported twice.
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "path",
        re.compile(
            r"(?<![\w/~.])(?:~|\.{1,2})?/?(?:[\w.@+-]+/)+[\w.@+-]+"
            r"(?::\d+(?:-\d+)?)?(?![\w/])"
        ),
    ),
    ("date", re.compile(r"(?<![\d-])\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?")),
    ("ticket", re.compile(r"(?<![A-Za-z0-9-])[A-Z][A-Z0-9]{1,9}-\d+(?![\w-])")),
    (
        "hex-id",
        re.compile(
            r"(?<![\w-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w-])"
        ),
    ),
    # A trailing "." ends a sentence unless a word character follows it.
    (
        "version",
        re.compile(
            r"(?<![\w.])v?\d+\.\d+(?:\.\d+)*(?:[-+]\w+(?:\.\w+)*)?(?![\w]|\.\w)"
        ),
    ),
    ("number", re.compile(r"(?<![\w.,-])\d{2,}(?:[.,]\d+)*(?![\w]|\.\w)")),
)


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    line: int

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "text": self.text, "line": self.line}


_EXT = re.compile(r"\.[A-Za-z0-9]{1,8}(?::\d+(?:-\d+)?)?$")


def looks_like_path(token: str) -> bool:
    """A slash-joined token is a path when it is anchored or names a file.

    ``~/x``, ``/x/y``, ``./x`` and ``src/a.py`` are paths; ``E6/E7`` and
    ``done/next/gaps`` are words joined by slashes, so they are skipped.
    """
    if "/" not in token.strip("/"):
        return False
    if token.startswith(("~/", "/", "./", "../")):
        return True
    return bool(_EXT.search(token.rsplit("/", 1)[-1]))


def extract(text: str) -> list[Token]:
    """Every checkable token in ``text``, in reading order, without repeats."""
    taken = [False] * len(text)
    found: list[tuple[int, Token]] = []
    line_starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(line_starts, pos)

    for kind, rx in _KINDS:
        for match in rx.finditer(text):
            start, end = match.span()
            if any(taken[start:end]):
                continue
            word = match.group(0).rstrip(".,;:")
            if kind == "path" and not looks_like_path(word):
                continue
            for i in range(start, end):
                taken[i] = True
            found.append((start, Token(kind, word, line_of(start))))
    found.sort(key=lambda pair: pair[0])
    seen: set[str] = set()
    out: list[Token] = []
    for _, token in found:
        if token.text not in seen:
            seen.add(token.text)
            out.append(token)
    return out


def _variants(token: Token, home: str) -> list[str]:
    text = token.text
    out = [text]
    if token.kind == "path":
        bare = re.sub(r":\d+(?:-\d+)?$", "", text)
        out.append(bare)
        for value in list(out):
            if value.startswith("~/"):
                out.append(home + value[1:])
            elif home and value.startswith(home + "/"):
                out.append("~" + value[len(home) :])
    if token.kind == "version" and text.startswith("v"):
        out.append(text[1:])
    if token.kind == "date" and len(text) > 10:
        out += [text[:10] + "T" + text[11:], text[:10] + " " + text[11:]]
    return list(dict.fromkeys(out))


def _edged(variant: str) -> str:
    """Regex for ``variant`` that does not match inside a longer word."""
    edge_l = r"(?<![\w])" if variant[:1].isalnum() else ""
    edge_r = r"(?![\w])" if variant[-1:].isalnum() else ""
    return edge_l + re.escape(variant) + edge_r


def _present(variant: str, sources: str) -> bool:
    return re.search(_edged(variant), sources) is not None


def unverified(text: str, sources: str, *, home: str | None = None) -> list[Token]:
    """Tokens in ``text`` that appear in none of the ``sources``."""
    base = str(Path.home()) if home is None else home
    return [
        t
        for t in extract(text)
        if not any(_present(v, sources) for v in _variants(t, base))
    ]


def mark(text: str, bad: list[Token]) -> str:
    """``text`` with each unverified token followed by ``⚠`` and a summary line."""
    if not bad:
        return text.rstrip("\n") + (
            "\n\n_Check: every id, path, version and number above appears in "
            "the sources._\n"
        )
    for token in sorted(bad, key=lambda t: -len(t.text)):
        rx = re.compile(_edged(token.text) + r"(?!\s?" + MARK + ")")
        text = rx.sub(lambda m: f"{m.group(0)} {MARK}", text)
    listed = ", ".join(f"`{t.text}`" for t in bad)
    return text.rstrip("\n") + (
        f"\n\n_Check: {MARK} marks text NOT found in the sources "
        f"(check before acting): {listed}._\n"
    )


# ---- CLI ----------------------------------------------------------------------
def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read(MAX_INPUT)
    file = Path(path).expanduser()
    if file.stat().st_size > MAX_INPUT:
        raise ValueError(f"{path} is over {MAX_INPUT // (1024 * 1024)} MB")
    return file.read_text(encoding="utf-8", errors="replace")


def add_verify_parser(asub: Any) -> None:
    parser = asub.add_parser(
        "verify-text",
        help="Flag ids, paths, versions and numbers that no source contains",
    )
    parser.add_argument("file", help="Text to check, or - for stdin")
    parser.add_argument(
        "--sources",
        nargs="+",
        required=True,
        metavar="FILE",
        help="Files the text was written from",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON")
    parser.add_argument("--out", type=Path, help="Write the marked text here")


def cmd_verify_text(args: argparse.Namespace, paths: HubPaths) -> int:
    text = _read(args.file)
    sources = "\n".join(_read(s) for s in args.sources)
    bad = unverified(text, sources, home=str(paths.home))
    marked = mark(text, bad)
    if args.out:
        args.out.expanduser().write_text(marked, encoding="utf-8")
    if args.json:
        print(
            json.dumps(
                {
                    "checked": len(extract(text)),
                    "unverified": [t.to_json() for t in bad],
                },
                indent=2,
            )
        )
    elif not args.out:
        print(marked, end="")
    else:
        print(f"{len(bad)} unverified token(s); marked text: {args.out}")
    return 4 if bad else 0
