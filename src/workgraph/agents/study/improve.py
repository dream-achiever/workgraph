# SPDX-License-Identifier: Apache-2.0
"""Keep improving old packs in the background (ADR-0077 §10).

A pack is fact-checked once when it is written. Afterwards, one answer per
scheduled tick (outside quiet hours, on mains power) is checked again when:

- it was never cross-checked (packs from before §10, or the check failed),
- it still has open points (``disputed``), or
- the current reviewer is a model that has not checked it yet (a better model
  was installed).

The same cross-check as at generation time runs (:func:`generate.check_answer`):
the answer changes only when a revision has fewer confirmed errors. Every
check is logged to ``quality.jsonl`` so ``study status`` can show how often
each reviewer's claims were wrong.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import generate as gen
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.packs import load_pack

Log = Callable[[str], None]
LOOKBACK_PACKS = 30


def ledger_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "quality.jsonl"


def record(
    paths: HubPaths,
    pack: str,
    q: dict[str, Any],
    writer: str,
    mode: str,
    sources: list[dict[str, Any]] | None = None,
) -> None:
    """One ledger row per reviewer (a panel scores each model on its own)."""
    c = q.get("check") or {}
    base = {
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "mode": mode,
        "pack": pack,
        "q": str(q.get("q", ""))[:120],
        "writer": writer,
        "judge": str(c.get("judge") or writer),
        "status": c.get("status", "unchecked"),
        "open": len(c.get("open") or []),
        "revised": bool(q.get("revised")),
        "sources": sorted({str(x.get("source") or "") for x in sources or []} - {""}),
    }
    by = c.get("by_reviewer") or {}
    if by:
        rows = [
            {
                **base,
                "reviewer": r,
                "confirmed": int(n.get("confirmed", 0)),
                "rejected": int(n.get("rejected", 0)),
            }
            for r, n in by.items()
        ]
    else:
        rows = [
            {
                **base,
                "reviewer": c.get("reviewer", ""),
                "confirmed": len(c.get("confirmed") or []),
                "rejected": len(c.get("rejected") or []),
            }
        ]
    path = ledger_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def stats(paths: HubPaths, independent: bool = False) -> dict[str, dict[str, int]]:
    """Per reviewer: answers checked, claims confirmed and rejected.

    ``independent``: only rows whose judge was not the writer. Rows judged by
    the writer measure how defensive the writer is, not how good the reviewer
    is, so they must not bench a reviewer.
    """
    out: dict[str, dict[str, int]] = {}
    path = ledger_path(paths)
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if independent and (
            not row.get("judge") or row.get("judge") == row.get("writer")
        ):
            continue
        s = out.setdefault(
            str(row.get("reviewer") or "-"),
            {"answers": 0, "confirmed": 0, "rejected": 0, "open": 0},
        )
        s["answers"] += 1
        for k in ("confirmed", "rejected", "open"):
            s[k] += int(row.get(k) or 0)
    return out


def _seen(c: dict[str, Any]) -> set[str]:
    return (
        set(c.get("tried") or [])
        | set(c.get("reviewers") or [])
        | {str(c.get("reviewer") or "")}
    ) - {""}


def needs_check(q: dict[str, Any], reviewer: gen.Reviewers) -> bool:
    panel = gen._panel(reviewer)
    c = q.get("check")
    if not panel:
        return False
    if not isinstance(c, dict):
        return True
    return any(r not in _seen(c) for r in panel)  # a reviewer that has not seen it


def candidates(packs: Path, reviewer: gen.Reviewers) -> list[tuple[Path, int]]:
    """(pack dir, question index), newest pack first."""
    dirs = sorted((p.parent for p in packs.glob("*/pack.json")), reverse=True)
    out = []
    for d in dirs[:LOOKBACK_PACKS]:
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        for i, q in enumerate(pack.get("questions") or []):
            if q.get("answer_md") and needs_check(q, reviewer):
                out.append((d, i))
    return out


def raw_answer(q: dict[str, Any]) -> str:
    """The answer as the writer produced it (Markdown + diagram block)."""
    text = str(q.get("answer_md") or "")
    if q.get("diagram"):
        text += "\n\n```diagram\n" + json.dumps(q["diagram"]) + "\n```"
    return text


def recheck(
    pack: dict[str, Any],
    i: int,
    chat: gen.Chat,
    writer: str,
    reviewer: gen.Reviewers,
    focus: str,
    log: Log,
) -> bool:
    """Re-check question ``i`` in place; True when the answer text changed."""
    q = pack["questions"][i]
    system = gen.SYSTEM.format(title=pack.get("role_title") or "", focus=focus)
    old = q.get("check") if isinstance(q.get("check"), dict) else {}
    panel = gen._panel(reviewer)
    new_eyes: gen.Reviewers = [r for r in panel if r not in _seen(old)] or panel
    if isinstance(reviewer, gen.Panel):  # keep the judge and the rules
        new_eyes = reviewer.only(new_eyes)
    from workgraph.agents.study.fresh import sources_block

    ctx = sources_block(list(pack.get("sources") or []))
    res = gen.check_answer(
        chat, writer, new_eyes, system, q["q"], raw_answer(q), log, ctx
    )
    changed = not res.pop("_keep_draft", True)
    tried = sorted(_seen(old) | set(gen._panel(reviewer)))
    res["check"]["tried"] = tried
    if not res["tldr"]:
        res["tldr"] = gen._tldr({"tldr": q.get("tldr", "")})
    if not changed and q.get("revised"):
        res["revised"] = True  # an earlier fix still stands
    q.update(res)
    return changed


@contextlib.contextmanager
def _lock(d: Path) -> Iterator[bool]:
    import fcntl

    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / ".improve.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def improve_one(
    paths: HubPaths,
    packs: Path,
    chat: gen.Chat,
    writer: str,
    reviewer: gen.Reviewers,
    focus_of: Callable[[str], str],
    log: Log,
) -> tuple[Path, int, bool] | None:
    """Re-check the next answer that needs it; None when nothing is due."""
    with _lock(study_dir(paths)) as got:
        if not got:
            log("improve: another run is busy")
            return None
        todo = candidates(packs, reviewer)
        if not todo:
            return None
        d, i = todo[0]
        pack = load_pack(d)
        q = pack["questions"][i]
        who = ", ".join(gen._panel(reviewer))
        log(f"improve: re-checking {d.name} Q{i + 1} with {who}")
        changed = recheck(
            pack, i, chat, writer, reviewer, focus_of(pack.get("role", "")), log
        )
        tmp = d / "pack.json.tmp"
        tmp.write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
        tmp.replace(d / "pack.json")
        record(paths, d.name, q, writer, "improve", pack.get("sources"))
        log(f"improve: {d.name} Q{i + 1} -> {gen.check_label(q) or 'unchanged'}")
        return d, i, changed
