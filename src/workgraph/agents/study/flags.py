# SPDX-License-Identifier: Apache-2.0
""" "This answer is wrong": the learner's report is ground truth (ADR-0077 §21, C6).

A "Wrong? Flag it" link under every answer (``workgraph-study://flag/<key>``,
opened by the Workgraph Study app) or ``study flag <pack>#<n> "what is wrong"``:

1. the answer is marked flagged at once: it shows "You flagged this answer"
   above it and leaves spaced review and quizzes;
2. background improvement re-checks flagged answers first, with the note as a
   claim for the judge, and up to three revisions plus a rewrite;
3. when the re-check confirms an error, the flag is ``confirmed`` and the
   wrong answer becomes an eval case in ``~/.agents/study/golden.toml``, so
   ``study eval`` measures every model on the mistakes that reached you. A
   flag the check does not confirm is ``not confirmed`` and shown as such.

Every flag is logged to ``flags.jsonl`` (``study report`` counts them).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from workgraph.agents.context import HubPaths
from workgraph.agents.study import kb
from workgraph.agents.study.check import LEARNER
from workgraph.agents.study.config import read_rows, study_dir
from workgraph.agents.study.packs import load_pack

SCHEME = "workgraph-study"
_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]{1,120}#\d{1,3}$")
MAX_NOTE = 500


def log_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "flags.jsonl"


def flag_url(key: str) -> str:
    return f"{SCHEME}://flag/{quote(key, safe='')}"


def parse_flag_url(url: str) -> str:
    """The question key of a flag link; ValueError for anything else.

    Any web page can open a custom-scheme link, so only this exact shape is
    accepted, and all it can do is flag an existing answer for a re-check.
    """
    parts = urlsplit(url.strip())
    segs = parts.path.strip("/").split("/")
    if parts.scheme != SCHEME or parts.netloc != "flag" or len(segs) != 1:
        raise ValueError("not a study flag link")
    key = unquote(segs[0])
    if not _KEY.fullmatch(key):
        raise ValueError("not a study flag link")
    return key


def flag_link(key: str) -> str:
    return f'<a class="flag" href="{flag_url(key)}">Wrong? Flag it</a>'


def _append(paths: HubPaths, row: dict[str, Any]) -> None:
    path = log_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _save(pack_dir: Path, pack: dict[str, Any]) -> None:
    tmp = pack_dir / "pack.json.tmp"
    tmp.write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
    tmp.replace(pack_dir / "pack.json")


def flag(
    paths: HubPaths, packs: Path, key: str, note: str = "", clear: bool = False
) -> dict[str, Any]:
    """Flag (or with ``clear`` un-flag) answer ``key``; returns the log row."""
    if not _KEY.fullmatch(key):
        raise ValueError(f"no question {key!r} (expected <pack>#<n>)")
    name, _, n = key.rpartition("#")
    pack_dir = packs / name
    if not (pack_dir / "pack.json").is_file():
        raise ValueError(f"no pack {name!r}")
    pack = load_pack(pack_dir)
    qs = pack.get("questions") or []
    i = int(n) - 1
    if not 0 <= i < len(qs):
        raise ValueError(f"no question {key!r}")
    q = qs[i]
    now = dt.datetime.now().isoformat(timespec="seconds")
    if clear:
        q.pop("flag", None)
        row = {"at": now, "key": key, "event": "cleared"}
    else:
        q["flag"] = {"status": "open", "note": note.strip()[:MAX_NOTE], "at": now}
        row = {"at": now, "key": key, "event": "flagged", "note": q["flag"]["note"]}
    _save(pack_dir, pack)
    _append(paths, row)
    return row


def resolve(
    paths: HubPaths,
    key: str,
    q: dict[str, Any],
    wrong_answer: str,
    errors: list[str],
) -> str:
    """Settle an open flag after a re-check; ``errors`` = errors it confirmed.

    Returns ``confirmed`` or ``not confirmed`` and updates ``q["flag"]``. A
    confirmed flag adds the wrong answer to the developer's eval cases.
    """
    f = q.get("flag")
    if not isinstance(f, dict) or f.get("status") != "open":
        return ""
    c = q.get("check")
    if isinstance(c, dict) and c.get("judged") is False:
        return ""  # nothing was ruled on: the flag stays open for the next check
    status = "confirmed" if errors else "not confirmed"
    f.update(status=status, settled=dt.datetime.now().isoformat(timespec="seconds"))
    if errors:
        f["errors"] = errors[:5]
        # the eval case names what is wrong: the errors the check found, else
        # the learner's own words (without the "learner reports" wrapper)
        named = [e for e in errors if not e.startswith(LEARNER)]
        mine = [e[len(LEARNER) :].strip() for e in errors if e.startswith(LEARNER)]
        add_case(paths, key, str(q.get("q") or ""), wrong_answer, named or mine)
    _append(paths, {"at": f["settled"], "key": key, "event": status})
    return status


_VAGUE = frozenset(
    {
        "about", "also", "answer", "claim", "correct", "each", "from", "into",
        "less", "more", "must", "only", "says", "than", "that", "their",
        "there", "this", "when", "which", "with", "would", "wrong",
    }
)  # fmt: skip


def keywords(error: str, n: int = 3) -> list[str]:
    """Distinctive words a reviewer's issue about ``error`` would contain."""
    words = sorted(set(kb.terms(error)) - _VAGUE, key=lambda w: (-len(w), w))
    return [w for w in words if not w.isdigit()][:n] or kb.terms(error)[:1]


def _toml(s: str) -> str:
    # a JSON string is a TOML basic string, except that TOML also forbids a
    # raw DEL (U+007F), which JSON leaves unescaped
    return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")


def add_case(paths: HubPaths, key: str, q: str, answer: str, errors: list[str]) -> str:
    """Append the flagged answer as an eval case; returns its id ("" if known)."""
    cid = "flag-" + re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")
    path = study_dir(paths) / "golden.toml"
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    if f'id = "{cid}"' in old or not answer.strip():
        return ""
    errs = ", ".join(
        "{ claim = " + _toml(e[:300]) + ", keywords = " + json.dumps(keywords(e)) + " }"
        for e in errors[:3]
        if keywords(e)
    )
    if not errs:
        return ""
    block = (
        f"\n# from your flag on {key} ({dt.date.today().isoformat()})\n"
        f"[[case]]\nid = {_toml(cid)}\nq = {_toml(q)}\n"
        f"answer = {_toml(answer[:4000])}\nerrors = [{errs}]\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(block)
    return cid


def stats(paths: HubPaths, since: str = "") -> dict[str, int]:
    """Flags raised, confirmed, not confirmed and still open (since a date)."""
    out = {"raised": 0, "confirmed": 0, "not confirmed": 0}
    path = log_path(paths)
    if not path.is_file():
        return {**out, "open": 0}
    for row in read_rows(path):
        if str(row.get("at", "")) < since:
            continue
        ev = row.get("event")
        if ev == "flagged":
            out["raised"] += 1
        elif ev in out:
            out[str(ev)] += 1
    return {
        **out,
        "open": max(0, out["raised"] - out["confirmed"] - out["not confirmed"]),
    }
