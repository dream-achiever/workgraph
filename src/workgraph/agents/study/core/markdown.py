# SPDX-License-Identifier: Apache-2.0
"""A small, safe Markdown-to-HTML converter for model answers.

Covers what the writer model produces: ``#``-headings, paragraphs, ``-``/``*``
and numbered lists (one level of nesting by indent), fenced code, pipe tables,
``**bold**``, ``*italic*`` and ``code``. Everything is HTML-escaped first, so
model text can never inject markup or script.
"""

from __future__ import annotations

import html
import re

_BOLD = re.compile(r"\*\*(.+?)\*\*")
# models write LaTeX ($N$, $O(1)$); pandoc's rule keeps "$5 and $10" as money:
# no space just inside the dollars and no digit right after the closing one
_MATH = re.compile(r"\$(?!\s)([^$\n]{1,60}?)(?<!\s)\$(?!\d)")
_ITAL = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_CODE = re.compile(r"`([^`]+)`")
_LIST = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_HEAD = re.compile(r"^(#{1,6})\s+(.*)$")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")


def inline(text: str) -> str:
    out = html.escape(text.replace("\x00", ""), quote=False)
    codes: list[str] = []

    def keep(m: re.Match[str]) -> str:
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    out = _CODE.sub(keep, out)
    out = _MATH.sub(lambda m: f"<em>{m.group(1).replace(chr(92), '')}</em>", out)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    out = _ITAL.sub(r"<em>\1</em>", out)
    return re.sub(
        r"\x00(\d+)\x00", lambda m: f"<code>{codes[int(m.group(1))]}</code>", out
    )


def _table(rows: list[str]) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    body = [r for r in cells[1:] if not all(set(c) <= set("-: ") for c in r)]
    head = "".join(f"<th>{inline(c)}</th>" for c in cells[0])
    rows_html = "".join(
        "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{rows_html}</tbody></table>"


def _start(marker: str) -> str:
    """``start`` for an ordered list that does not begin at 1."""
    n = marker[:-1]
    return f' start="{int(n)}"' if n.isdigit() and int(n) != 1 else ""


def to_html(text: str) -> str:
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    stack: list[tuple[str, int]] = []  # (tag, indent)

    def flush_para() -> None:
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
            para.clear()

    def close_lists(indent: int = -1) -> None:
        while stack and stack[-1][1] > indent:
            out.append(f"</li></{stack.pop()[0]}>")

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            flush_para()
            close_lists()
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(code))}</code></pre>")
        elif (
            line.strip().startswith("|")
            and i + 1 < len(lines)
            and "-" in lines[i + 1]
            and set(lines[i + 1].strip()) <= set("|-: ")
        ):
            flush_para()
            close_lists()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.append(_table(rows))
            continue
        elif _RULE.match(line):
            flush_para()
            close_lists()
            out.append("<hr>")
        elif m := _HEAD.match(line):
            flush_para()
            close_lists()
            level = min(6, len(m.group(1)) + 2)  # answers sit under the page's own h2
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
        elif m := _LIST.match(line):
            flush_para()
            indent, tag = (
                len(m.group(1).expandtabs(4)),
                "ol" if m.group(2)[0].isdigit() else "ul",
            )
            if stack and stack[-1][1] == indent and stack[-1][0] == tag:
                out.append("</li><li>")
            elif stack and stack[-1][1] >= indent:
                close_lists(indent)  # deeper lists end; the one at this indent goes on
                if stack and stack[-1][1] == indent and stack[-1][0] != tag:
                    out.append(f"</li></{stack.pop()[0]}>")  # "- a" then "1. b"
                if stack and stack[-1][1] == indent:
                    out.append("</li><li>")
                else:
                    stack.append((tag, indent))
                    out.append(f"<{tag}{_start(m.group(2))}><li>")
            else:
                stack.append((tag, indent))
                out.append(f"<{tag}{_start(m.group(2))}><li>")
            out.append(inline(m.group(3)))
        elif not line.strip():
            flush_para()
            # a blank line between items ("loose" list) keeps the list open
            nxt = next((x for x in lines[i + 1 :] if x.strip()), "")
            if not (stack and (_LIST.match(nxt) or nxt[:1] in (" ", "\t"))):
                close_lists()
        elif stack:
            out.append(" " + inline(line.strip()))
        else:
            para.append(line.strip())
        i += 1
    flush_para()
    close_lists()
    return "\n".join(out)
