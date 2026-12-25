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

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_rows, study_dir
from workgraph.agents.study.core.packs import load_pack
from workgraph.agents.study.pack import generate as gen
from workgraph.agents.study.pack import news
from workgraph.agents.study.pack.gate import OK, STREAK
from workgraph.state import append_text, write_text_atomic

Log = Callable[[str], None]
LOOKBACK_PACKS = 30
PRIMER = -1  # index of the pack's primer ("basics first") among its answers


def item(pack: dict[str, Any], i: int) -> dict[str, Any]:
    """Answer ``i`` of ``pack``; :data:`PRIMER` is the primer."""
    got: dict[str, Any] = pack["primer"] if i == PRIMER else pack["questions"][i]
    return got


def items(pack: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """(index, answer) of every checked answer: the primer first, then questions.

    The primer is checked like a question when the pack is written, and the
    two-minute core is cut from it, so a wrong primer is repaired the same way.
    """
    out: list[tuple[int, dict[str, Any]]] = []
    primer = pack.get("primer")
    if isinstance(primer, dict) and primer.get("answer_md") and primer.get("q"):
        out.append((PRIMER, primer))
    out += [
        (i, q) for i, q in enumerate(pack.get("questions") or []) if isinstance(q, dict)
    ]
    return out


def label(i: int) -> str:
    return "primer" if i == PRIMER else f"Q{i + 1}"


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
        "at": clock.local().isoformat(timespec="seconds"),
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
    append_text(path, "".join(json.dumps(row) + "\n" for row in rows))


def stats(paths: HubPaths, independent: bool = False) -> dict[str, dict[str, int]]:
    """Per reviewer: answers checked, claims confirmed and rejected.

    ``independent``: only rows whose judge was not the writer. Rows judged by
    the writer measure how defensive the writer is, not how good the reviewer
    is, so they must not bench a reviewer.
    """
    out: dict[str, dict[str, int]] = {}
    for row in read_rows(ledger_path(paths)):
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


GATE_PRIORITY = 6  # = unconfirmed statements: a gated answer :func:`priority` waits on
MAX_TRIES = 2  # re-checks of one answer by the same panel before it waits


def priority(q: dict[str, Any], reviewer: gen.Reviewers) -> int | None:
    """Lower runs first; None = nothing to do for this answer.

    0 flagged by the learner, 1 a newer source may change it (news.py) or
    disputed, 2 never checked, 3 checked by the v1
    pipeline, 4 incomplete, 5 a reviewer has not seen it, 6 unconfirmed
    statements. A disputed or incomplete answer is re-checked by the same
    panel at most ``MAX_TRIES`` times; a new model resets that.
    """
    from workgraph.agents.study.pack import check

    panel = gen._panel(reviewer)
    if not panel:
        return None
    if check.flagged(q):
        return 0
    if news.is_open(q):
        return 1
    c = q.get("check")
    if not isinstance(c, dict):
        return 2
    new_eyes = any(r not in _seen(c) for r in panel)
    version = int(c.get("version") or 1)
    old = version < check.CHECK_VERSION  # a newer pipeline may settle it
    retry = old or new_eyes or int(c.get("tries") or 0) < MAX_TRIES
    status = c.get("status")
    if status == "disputed" and retry:  # a wrong answer first, whatever its age
        return 1
    if version < check.RECHECK_ALL_BELOW:
        return 3
    if status == "unchecked" and retry:
        return 2
    if status == "incomplete" and retry:
        return 4
    if new_eyes:
        return 5
    if (c.get("claims") or {}).get("unsupported") and not c.get("tries"):
        return 6
    return None


def needs_check(q: dict[str, Any], reviewer: gen.Reviewers) -> bool:
    return priority(q, reviewer) is not None


def failed_check(q: dict[str, Any]) -> bool:
    """The answer failed checking: errors still open, or the learner flagged it."""
    from workgraph.agents.study.pack import check

    c = q.get("check")
    return check.flagged(q) or (isinstance(c, dict) and c.get("status") == "disputed")


def repairable(
    q: dict[str, Any], newest: bool, gated: bool = False, primer: bool = False
) -> bool:
    """A repair candidate: it failed checking, or it is an ``incomplete``
    answer of the newest pack, which keeps that pack's gate failing
    (``gate.checked`` passes only verified or fixed answers). Health reported
    the 2026-12-15 pack failed on an incomplete primer that the repair job,
    picking disputed answers only, never took.

    ``gated``: the pack is one of the ``gate.STREAK`` the gate reads. There an
    incomplete answer is taken too, and so is a verified or fixed ``primer``
    that is not source-backed (``gate.grounded``). On 2026-12-25 all 7 gated
    primers failed ``grounded`` and none was a candidate, so ``improve
    --failed`` and the repair job never re-checked them with the fixed claim
    check (2026-12-22 kept its S3..S24 "citations")."""
    if failed_check(q):
        return True
    c = q.get("check")
    if not isinstance(c, dict):
        return False
    if (newest or gated) and c.get("status") == "incomplete":
        return True
    return gated and primer and c.get("status") in OK and not c.get("grounded")


def _gate_retry(q: dict[str, Any]) -> bool:
    """A gate-failing answer :func:`priority` waits on may still be re-checked
    by the same panel: fewer than ``MAX_TRIES`` re-checks so far."""
    c = q.get("check")
    return isinstance(c, dict) and int(c.get("tries") or 0) < MAX_TRIES


def _day(d: Path) -> dt.date | None:
    try:
        return dt.date.fromisoformat(d.name[:10])
    except ValueError:
        return None


def current(dirs: list[Path], today: dt.date | None = None) -> dict[Path, int]:
    """Packs whose gate you see, soonest first (0 = read first): the newest
    pack, as before, and every pack dated ``today`` or later. Packs are
    written days ahead, so the newest is often not today's: on 2026-12-18 the
    12-20 pack was taken for "today" and the 12-18 primer stayed incomplete.
    ``dirs``: newest first."""
    today = today or clock.today()
    keep = [d for d in dirs if (day := _day(d)) is not None and day >= today]
    if dirs and dirs[0] not in keep:
        keep.append(dirs[0])
    keep.sort(key=lambda d: (_day(d) or dt.date.max, d.name))
    return {d: n for n, d in enumerate(keep)}


def any_failed(packs: Path, today: dt.date | None = None) -> bool:
    """Some recent answer failed checking (reads files only, no models)."""
    dirs = sorted((p.parent for p in packs.glob("*/pack.json")), reverse=True)
    now = current(dirs[:LOOKBACK_PACKS], today)
    gated = set(dirs[:STREAK])
    for d in dirs[:LOOKBACK_PACKS]:
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        if any(
            repairable(q, d in now, d in gated, i == PRIMER)
            and (failed_check(q) or d in now or _gate_retry(q))
            for i, q in items(pack)
        ):
            return True
    return False


def candidates(
    packs: Path,
    reviewer: gen.Reviewers,
    only_failed: bool = False,
    today: dt.date | None = None,
) -> list[tuple[Path, int]]:
    """(pack dir, question index): most urgent first, then newest pack first.

    ``only_failed``: just the repair candidates (:func:`repairable`), the
    packs you read next first (:func:`current`: today's, then the ones
    written ahead).
    """
    dirs = sorted((p.parent for p in packs.glob("*/pack.json")), reverse=True)
    now = current(dirs[:LOOKBACK_PACKS], today) if only_failed else {}
    gated = set(dirs[:STREAK]) if only_failed else set()
    found: list[tuple[int, int, Path, int]] = []
    for rank, d in enumerate(dirs[:LOOKBACK_PACKS]):
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        for i, q in items(pack):
            if only_failed and not repairable(q, d in now, d in gated, i == PRIMER):
                continue
            p = priority(q, reviewer) if q.get("answer_md") else None
            if p is None and d in gated and not failed_check(q) and _gate_retry(q):
                p = GATE_PRIORITY  # keeps its pack's gate failing: re-check it
            if p is not None:
                found.append((p, rank, d, i))
    if only_failed:  # the packs read next: their gates first, soonest first,
        last = len(now)  # then the rest of the gate's packs, then older ones
        found.sort(
            key=lambda x: (now.get(x[2], last), x[2] not in gated, x[0], x[1], x[3])
        )
    else:
        found.sort(key=lambda x: (x[0], x[1], x[3]))
    return [(d, i) for _, _, d, i in found]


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
    docs: list[Any] | None = None,
) -> bool:
    """Re-check answer ``i`` in place (:data:`PRIMER`: the primer); True when
    the answer text changed.

    ``docs``: the concept's reference texts (``refs``), for the evidence. A
    flagged answer gets the learner's note as a claim, and its flag is settled
    by the caller (:func:`flags.resolve`).
    """
    from workgraph.agents.study.pack import check, refs

    q = item(pack, i)
    system = gen.SYSTEM.format(title=pack.get("role_title") or "", focus=focus)
    c = q.get("check")
    old: dict[str, Any] = c if isinstance(c, dict) else {}
    panel = gen._panel(reviewer)
    seen_all = all(r in _seen(old) for r in panel)
    new_eyes: gen.Reviewers = [r for r in panel if r not in _seen(old)] or panel
    if isinstance(reviewer, gen.Panel):  # keep the judge and the rules
        new_eyes = reviewer.only(new_eyes).thorough()
    else:
        new_eyes = gen.Panel(new_eyes).thorough()
    from workgraph.agents.study.pack.fresh import sources_block

    # hidden evidence (news.py) is for the models only, never listed to you
    ctx = sources_block(
        list(pack.get("sources") or []) + list(pack.get("evidence") or [])
    )
    ps = refs.passages(docs or [], f"{pack.get('concept', '')} {q['q']}")
    note = ""
    if check.flagged(q):
        note = str(q["flag"].get("note") or "").strip() or "no details given"
    evidence = refs.block(ps)
    # the primer is revised as a primer: its sections and its citing rules
    shape = (
        {"shape": gen.PRIMER_SHAPE, "rules": gen.primer_rules(evidence)}
        if i == PRIMER
        else {}
    )
    res = gen.check_answer(
        chat, writer, new_eyes, system, q["q"], raw_answer(q), log, ctx,
        evidence=evidence, evidence_meta=refs.meta(ps), flag_note=note,
        news_note=news.claim(q),
        claim_evidence=(lambda c: refs.passages(docs, c)) if docs else None,
        **shape,
    )  # fmt: skip
    changed = not res.pop("_keep_draft", True)
    tried = sorted(_seen(old) | set(gen._panel(reviewer)))
    same_version = int(old.get("version") or 1) == check.CHECK_VERSION
    tries = (int(old.get("tries") or 0) if same_version and seen_all else 0) + 1
    if res["check"]["status"] == "unchecked" and old.get("status"):
        # no reviewer answered: keep the earlier verdict (a disputed answer
        # must stay out of quizzes), only count the attempt
        q["check"] = {**old, "tried": tried, "tries": tries, "judged": False}
        return False
    res["check"]["tried"] = tried
    res["check"]["tries"] = tries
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
    online: bool = False,
    only_failed: bool = False,
) -> tuple[Path, int, bool] | None:
    """Re-check the next answer that needs it; None when nothing is due.

    ``online``: fetch the concept's reference texts when none are cached.
    ``only_failed``: repair answers that failed checking, nothing else.
    """
    from workgraph.agents.study.pack import flags, refs

    with _lock(study_dir(paths)) as got:
        if not got:
            log("improve: another run is busy")
            return None
        todo = candidates(packs, reviewer, only_failed)
        if not todo:
            return None
        d, i = todo[0]
        pack = load_pack(d)
        q = item(pack, i)
        who = ", ".join(gen._panel(reviewer))
        log(f"improve: re-checking {d.name} {label(i)} with {who}")
        focus = focus_of(pack.get("role", ""))
        concept = str(pack.get("concept") or pack.get("title") or "")
        docs = refs.cached(paths, concept)
        if not docs and online:
            try:
                docs = refs.corpus(paths, concept, focus, online=True, log=log)
            except (OSError, ValueError) as exc:
                log(f"  references skipped: {exc}")
        before = raw_answer(q)
        changed = recheck(pack, i, chat, writer, reviewer, focus, log, docs)
        if i == PRIMER:
            from workgraph.agents.study.pack import understand

            if changed or understand.stale(pack):  # cut from the old primer
                pack.pop("understand", None)
                log(f"improve: {d.name} core is written again from the checked text")
        else:
            settled = flags.resolve(
                paths, f"{d.name}#{i + 1}", q, before, q["check"].get("confirmed") or []
            )
            if settled:
                log(f"improve: your flag on {d.name} Q{i + 1} is {settled}")
            if fresh_news := news.settle(q):
                log(f"improve: news on {d.name} Q{i + 1} is {fresh_news}")
        write_text_atomic(d / "pack.json", json.dumps(pack, indent=2) + "\n")
        record(paths, d.name, q, writer, "improve", pack.get("sources"))
        log(f"improve: {d.name} {label(i)} -> {gen.check_label(q) or 'unchanged'}")
        return d, i, changed
