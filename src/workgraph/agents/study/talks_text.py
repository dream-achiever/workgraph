# SPDX-License-Identifier: Apache-2.0
"""Talk transcripts as text: WebVTT clean-up and the saved markdown (ADR-0093 §4).

YouTube's automatic captions "roll": each cue repeats the previous line and
adds a new one, with inline ``<00:00:01.234><c>word</c>`` timing tags. Plain
text keeps every spoken line once: timings, cue numbers, tags and headers go,
and a line already said in the last few lines is dropped. The transcript is
then cut into short paragraphs so the notes index chunks it well.
"""

from __future__ import annotations

import html
import re
from collections import deque
from typing import Any

_TIMING = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s+-->")
_TAG = re.compile(r"<[^>]*>")
_HEADER = ("WEBVTT", "NOTE", "STYLE", "REGION", "Kind:", "Language:")
RECENT = 4  # lines remembered for the rolling-caption de-duplication
PARA_CHARS = 700


def vtt_to_text(vtt: str) -> str:
    """Spoken text of a WebVTT file, each caption line once, joined by spaces."""
    out: list[str] = []
    recent: deque[str] = deque(maxlen=RECENT)
    in_block = False  # inside a NOTE/STYLE/REGION block (until a blank line)
    for raw in vtt.splitlines():
        line = raw.strip()
        if not line:
            in_block = False
            continue
        if in_block or line.startswith(_HEADER):
            in_block = in_block or line.startswith(("NOTE", "STYLE", "REGION"))
            continue
        if _TIMING.match(line) or line.isdigit():
            continue
        text = " ".join(html.unescape(_TAG.sub("", line)).split())
        if not text or text in recent:
            continue
        recent.append(text)
        out.append(text)
    return " ".join(out)


def paragraphs(text: str, size: int = PARA_CHARS) -> list[str]:
    """``text`` cut at sentence ends into paragraphs of about ``size`` chars.
    Text with no punctuation (automatic captions) is cut at word ends."""
    words = text.split()
    paras: list[str] = []
    cur: list[str] = []
    length = 0
    for w in words:
        cur.append(w)
        length += len(w) + 1
        sentence_end = w.endswith((".", "?", "!"))
        if (length >= size and sentence_end) or length >= size * 2:
            paras.append(" ".join(cur))
            cur, length = [], 0
    if cur:
        paras.append(" ".join(cur))
    return paras


def duration_label(seconds: Any) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def date_label(upload_date: Any) -> str:
    """yt-dlp's ``YYYYMMDD`` as ``YYYY-MM-DD``; anything else as given."""
    text = str(upload_date or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def markdown(info: dict[str, Any], text: str, how: str) -> str:
    """The saved transcript: a header (title, url, channel, date, duration)
    and the transcript in paragraphs."""
    title = " ".join(str(info.get("title") or "Untitled talk").split())
    rows = [
        ("URL", str(info.get("url") or "")),
        ("Channel", str(info.get("channel") or "")),
        ("Date", date_label(info.get("upload_date"))),
        ("Duration", duration_label(info.get("duration"))),
        ("Transcript", how),
    ]
    head = "\n".join(f"- {k}: {v}" for k, v in rows if v)
    body = "\n\n".join(paragraphs(text))
    return f"# {title}\n\n{head}\n\n## Transcript\n\n{body}\n"
