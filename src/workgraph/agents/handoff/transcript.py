# SPDX-License-Identifier: Apache-2.0
"""Read a client's chat transcript into the signals handoff needs.

Readers are data (``readers.json``): which parser a client's transcript needs,
which client versions the parser was checked against, and where the client
keeps transcripts. A transcript written by a version the reader does not
know is *not* guessed at: :class:`ReaderMismatch` sends the caller to the
rule-only behaviour (the managed rule tells the agent what to do).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

TOOL_EDITS = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})


class ReaderMismatch(Exception):
    """The transcript comes from a client version the reader was not checked on."""


@dataclass
class Stats:
    tokens: int = 0
    peak: int = 0
    model: str = ""
    compactions: int = 0
    prompts: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    errors: list[bool] = field(default_factory=list)
    first: str | None = None
    last: str | None = None
    session: str = ""
    cwd: str | None = None
    branch: str | None = None
    version: str | None = None
    source: str = ""  # transcript path, "" for a manual capsule

    @classmethod
    def manual(cls, cwd: str, branch: str | None, model: str, session: str) -> Stats:
        return cls(model=model, session=session, cwd=cwd, branch=branch)


@lru_cache(maxsize=1)
def readers() -> dict[str, dict[str, Any]]:
    raw = json.loads((Path(__file__).with_name("readers.json")).read_text("utf-8"))
    return {
        k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)
    }


def reader_for(client: str) -> dict[str, Any] | None:
    return readers().get(client)


def _folder_name(cwd: str, style: str) -> str:
    if style == "non-alnum-to-dash":
        return re.sub(r"[^A-Za-z0-9]", "-", cwd)
    raise ValueError(f"unknown folder style {style!r}")


def find_transcript(
    client: str,
    home: Path,
    cwd: str,
    explicit: str | None = None,
    payload: dict[str, Any] | None = None,
) -> Path | None:
    """``explicit`` path, else the hook payload's path, else the newest
    transcript the client keeps for ``cwd``."""
    reader = reader_for(client) or {}
    given = explicit or (payload or {}).get(
        reader.get("payload_key", "transcript_path")
    )
    if given:
        return Path(str(given)).expanduser()
    if not reader.get("dir"):
        return None
    folder = home / reader["dir"] / _folder_name(cwd, reader.get("folder", ""))
    if not folder.is_dir():
        return None
    files = sorted(
        folder.glob(reader.get("glob", "*")), key=lambda f: f.stat().st_mtime
    )
    return files[-1] if files else None


# ---- claude-jsonl ---------------------------------------------------------------
def _user_text(entry: dict[str, Any]) -> str | None:
    """Text of a prompt the developer typed; None for tool results and meta."""
    if (
        entry.get("type") != "user"
        or entry.get("isMeta")
        or entry.get("isCompactSummary")
    ):
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if (
        isinstance(content, list)
        and content
        and all(isinstance(b, dict) and b.get("type") == "text" for b in content)
    ):
        return "\n".join(str(b.get("text", "")) for b in content)
    return None


def _parse_claude(path: Path, versions: list[str]) -> Stats:
    s = Stats(session=path.stem, source=str(path))
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            version = e.get("version")
            if isinstance(version, str) and version:
                if versions and not version.startswith(tuple(versions)):
                    raise ReaderMismatch(
                        f"claude-jsonl reader knows versions {', '.join(versions)}; "
                        f"transcript is {version}"
                    )
                s.version = version
            ts = e.get("timestamp")
            if ts:
                s.first = s.first or ts
                s.last = ts
            s.cwd = e.get("cwd") or s.cwd
            s.branch = e.get("gitBranch") or s.branch
            if e.get("isCompactSummary") or e.get("subtype") == "compact_boundary":
                s.compactions += 1
            raw_msg = e.get("message")
            msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
            if e.get("type") == "assistant" and not e.get("isSidechain"):
                usage = msg.get("usage") or {}
                if usage:
                    s.tokens = sum(
                        int(usage.get(k) or 0)
                        for k in (
                            "input_tokens",
                            "cache_creation_input_tokens",
                            "cache_read_input_tokens",
                        )
                    )
                    s.peak = max(s.peak, s.tokens)
                    s.model = msg.get("model") or s.model
                for block in msg.get("content") or []:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool_use"
                        and block.get("name") in TOOL_EDITS
                    ):
                        args = block.get("input") or {}
                        target = args.get("file_path") or args.get("notebook_path")
                        if target:
                            s.files.append(str(target))
            if e.get("type") == "user":
                text = _user_text(e)
                if text is not None:
                    s.prompts.append(text)
                content = msg.get("content")
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        s.errors.append(bool(block.get("is_error")))
    return s


PARSERS = {"claude-jsonl": _parse_claude}


def parse(path: Path, client: str = "claude") -> Stats:
    """Signals from ``path`` with ``client``'s reader.

    Raises :class:`ReaderMismatch` when the client has no reader or the
    transcript's version is unknown, and ``OSError`` when it cannot be read.
    """
    reader = reader_for(client)
    if reader is None or reader.get("format") not in PARSERS:
        raise ReaderMismatch(f"no transcript reader for client {client!r}")
    return PARSERS[reader["format"]](path, list(reader.get("versions") or []))
