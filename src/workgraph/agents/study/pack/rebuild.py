# SPDX-License-Identifier: Apache-2.0
"""``study rebuild``: every earlier daily pack written again from scratch.

The pack pipeline keeps improving (claim checks, grounding in your bookmarks,
the understanding core, the topic gate, recall on revisit days, the STAR
story). Packs written before an improvement keep their old, weaker content:
their PDF and their note in the notes repo. A rebuild writes each earlier day
again, oldest first, with today's pipeline and only local models.

Per day:

* the same concept, role and sources, unless the topic gate now rejects the
  concept (a beginner topic, a broad survey): then the normal picker chooses
  an on-goal concept for that day;
* a concept already written on an earlier day of this rebuild becomes a
  revisit of it (recall first, no model run), not a regenerated copy; one
  fewer than ``learn.REVISIT_MIN_AGE`` days later gets a new pick instead;
* the old pack folder (and, when the concept changed, its note and PDF in the
  notes repo) is moved to ``study/rebuilt/<run>/``, never deleted; a day whose
  rebuild fails, or is killed, gets its old pack back (a killed run's day is
  put back by ``recover`` at the start of the next run).

The run is resumable: ``study/rebuild.json`` records the days done, so a run
that is stopped (model hours over, on battery, its time budget, a kill)
continues with the next day on the next run. ``RETRY_LATER`` is the exit code
for "more to do": the office queue keeps the command pending without counting
a failed try (``officequeue.py``).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock as _clock
from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import curriculum
from workgraph.agents.study.config import StudyConfig, notes_roots, read_obj, study_dir
from workgraph.agents.study.pack import runner, topic_gate
from workgraph.state import write_text_atomic

RETRY_LATER = 75  # EX_TEMPFAIL: stopped with days left; run again later
MAX_TRIES = 2  # failed runs of one day before it keeps its old pack
BUSY_WAIT_S = 60  # another writer holds the lock (today's pack): wait, retry
DAY_GUESS_S = 110 * 60  # one day's rebuild before any was timed (packs took 60-100 min)
DAY_MARGIN = 1.25  # a day may run this much longer than the slowest one so far

Log = Callable[[str], None]
Write = Callable[[dt.date, curriculum.Pick | None], runner.Generated]


def state_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "rebuild.json"


def load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and isinstance(data.get("days"), list) else {}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=1) + "\n")


class RebuildBusy(RuntimeError):
    """Another ``study rebuild`` runs right now (an overlapping job run)."""


@contextlib.contextmanager
def lock(paths: HubPaths) -> Iterator[None]:
    """One rebuild at a time: an OS lock, freed even if the process is killed."""
    import fcntl

    d = study_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / ".rebuild.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RebuildBusy("a rebuild is already running") from exc
        yield
    finally:
        os.close(fd)


def pack_days(paths: HubPaths, before: dt.date, since: dt.date | None) -> list[str]:
    """Days with a pack, oldest first, before ``before`` (and from ``since``)."""
    days = set()
    for f in runner.packs_dir(paths).glob("*/pack.json"):
        try:
            day = dt.date.fromisoformat(f.parent.name[:10])
        except ValueError:  # not a <day>-<slug> folder
            continue
        if day < before and (since is None or day >= since):
            days.add(day.isoformat())
    return sorted(days)


def begin(
    paths: HubPaths,
    before: dt.date,
    since: dt.date | None = None,
    again: bool = False,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """The rebuild in progress, or a new one over every earlier pack. A
    finished rebuild is kept as is (so a queued command runs it once) unless
    ``again``."""
    data = load(paths)
    if data and (again is False or remaining(data)):
        return data
    now = now or _clock.local()
    data = {
        "run": now.strftime("%Y%m%d-%H%M%S"),
        "started": now.isoformat(timespec="seconds"),
        "before": before.isoformat(),
        "days": pack_days(paths, before, since),
        "done": {},
    }
    save(paths, data)
    return data


def remaining(data: dict[str, Any]) -> list[str]:
    done = data.get("done") or {}
    return [
        d
        for d in data.get("days") or []
        if (done.get(d) or {}).get("status") not in ("rebuilt", "kept")
    ]


def day_estimate(data: dict[str, Any]) -> float:
    """Seconds one more day will likely take: the slowest rebuilt day of this
    run with a margin, or ``DAY_GUESS_S`` before any day was timed."""
    took = [
        float(v["seconds"])
        for v in (data.get("done") or {}).values()
        if v.get("status") == "rebuilt" and v.get("seconds")
    ]
    return max(took) * DAY_MARGIN if took else float(DAY_GUESS_S)


def _stopped_by_hours(exc: BaseException) -> bool:
    """The model hours closed under a running day (a refused model call)."""
    from workgraph.agents.localmodels.backend import OutsideModelHours

    seen: BaseException | None = exc
    for _ in range(5):  # the refusal may be wrapped by a caller
        if seen is None:
            return False
        if isinstance(seen, OutsideModelHours):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def backup_dir(paths: HubPaths, data: dict[str, Any]) -> Path:
    return study_dir(paths) / "rebuilt" / str(data["run"])


def choose(
    old: dict[str, Any],
    roles: dict[str, curriculum.Role],
    written: dict[str, str],
    log: Log,
    day: dt.date | None = None,
) -> curriculum.Pick | None:
    """The pick for an earlier day, from its old pack; None: let the normal
    picker choose (the concept fails today's beginner/survey rules or its
    role is gone). ``written``: concept (lower case) -> pack name rebuilt
    earlier in this run. With ``day``, a repeat of a pack fewer than
    ``learn.REVISIT_MIN_AGE`` days older gets a new pick: a revisit the next
    day fails the gate's ``fresh`` check (12-01 and 12-02, 2026-12-11)."""
    from workgraph.agents.study.pack.learn import REVISIT_MIN_AGE

    concept = str(old.get("concept") or "").strip()
    role = roles.get(str(old.get("role") or ""))
    if not concept or role is None:
        log(f"no concept or role {old.get('role')!r} unknown: a new pick")
        return None
    why = topic_gate.why_not(concept, ())  # beginner and survey rules only
    if why:
        log(f"{concept!r} is {why}: a new on-goal pick")
        return None
    if concept.lower() in written:  # repeated: spaced recall of the first one
        first = written[concept.lower()]
        try:
            gap = (day - dt.date.fromisoformat(first[:10])).days if day else None
        except ValueError:
            gap = None
        if gap is not None and gap < REVISIT_MIN_AGE:
            log(f"{concept!r} was {first} {gap} day(s) before: a new pick")
            return None
        return curriculum.Pick(
            role, concept, "revisit", (), (), of=written[concept.lower()]
        )
    source = str(old.get("source") or "curriculum")
    if source == "revisit":  # its first day is not in this rebuild
        source = "curriculum"
    sources = tuple(
        s for s in old.get("sources") or () if isinstance(s, dict) and s.get("title")
    )
    return curriculum.Pick(
        role, concept, source, sources if source in ("fresh", "course") else ()
    )


def _move(src: Path, dest_dir: Path) -> Path | None:
    if not src.exists():
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists():  # a retried day: keep the first copy (the original)
        if src.is_dir():
            shutil.rmtree(src)
        else:
            src.unlink()
        return dest
    shutil.move(str(src), str(dest))
    return dest


def _notes_files(cfg: StudyConfig, name: str) -> list[Path]:
    """The note and PDF of pack ``name`` in the notes repo."""
    roots = [r for r in notes_roots(cfg) if r.is_dir()]
    if not roots:
        return []
    out = roots[0] / cfg.notes_dir
    return [p for p in (out / f"{name}.md", out / f"{name}.pdf") if p.is_file()]


def retire_notes(cfg: StudyConfig, name: str, dest: Path, log: Log) -> list[Path]:
    """Move pack ``name``'s note and PDF out of the notes repo (its concept was
    replaced); the removal is committed like a note. Returns the moved files."""
    from workgraph.agents.study.pack import notes_out

    files = _notes_files(cfg, name)
    if not files:
        return []
    root = next(r for r in notes_roots(cfg) if r.is_dir())
    for f in files:
        _move(f, dest / "notes")
    if cfg.notes_commit:
        status = notes_out.commit(
            root, files, f"docs(study): replace {name[:10]} pack", cfg.notes_push
        )
        log(f"old note {name} moved out of the notes ({status})")
    return files


@dataclass
class Result:
    rebuilt: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    stopped: str = ""  # why the run stopped with days left


def run(
    paths: HubPaths,
    cfg: StudyConfig,
    data: dict[str, Any],
    write: Write,
    log: Log,
    open_reason: Callable[[], str] = lambda: "",
    deadline: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    finish_by: float | None = None,
) -> Result:
    """Rebuild the days left in ``data``, oldest first. ``write(day, pick)``
    writes one day (``runner.generate`` with ``rebuild=True``);
    ``open_reason()`` is "" while model work may run (office day, model
    hours); ``deadline``: a ``clock()`` value after which no new day starts;
    ``finish_by``: a ``clock()`` value a day must end before (the caller's
    time limit, the model hours closing), so no day is started that would be
    cut off halfway (``day_estimate``)."""
    res = Result()
    roles = curriculum.load_roles(paths)
    done: dict[str, Any] = data.setdefault("done", {})
    written = {  # concepts already rebuilt in this run (for revisits)
        str(v["concept"]).lower(): str(v["pack"])
        for v in done.values()
        if v.get("status") == "rebuilt" and v.get("concept") and v.get("pack")
    }
    log = safe_log(log)
    backup = backup_dir(paths, data)
    for day_s in recover(paths, data):
        log(f"{day_s}: old pack put back (an earlier run was stopped mid-day)")
    days = remaining(data)
    while days:
        day_s = days[0]
        why = open_reason()
        if not why and deadline is not None and clock() >= deadline:
            why = "time budget used"
        if not why and finish_by is not None:
            need = day_estimate(data)
            if clock() + need > finish_by:
                why = f"no time for one more day (about {round(need / 60)} min)"
        if why:
            res.stopped = why
            break
        day = dt.date.fromisoformat(day_s)
        old_dir = runner.pack_for(paths, day)
        old = read_obj(old_dir / "pack.json") if old_dir else {}
        pick = choose(old, roles, written, log, day) if old else None
        moved = [_move(d, backup) for d in _day_dirs(paths, day)]
        began = clock()
        try:
            got = write(day, pick)
        except runner.GenerationBusy:
            _restore(paths, day, moved)
            log(f"{day_s}: another pack is being written; waiting {BUSY_WAIT_S} s")
            sleep(BUSY_WAIT_S)
            continue
        except runner.PausedOnBattery as exc:
            _restore(paths, day, moved)
            res.stopped = str(exc)
            break
        except Exception as exc:  # one day failing must not stop the rest
            report.exception("study", "run", exc, handled=report.Handled.ISOLATE)
            _restore(paths, day, moved)
            if _stopped_by_hours(exc):  # not the day's fault: no try used
                res.stopped = f"model hours closed ({exc})"
                log(f"{day_s}: stopped, model hours closed; old pack kept for now")
                break
            entry = done.get(day_s) or {}
            tries = int(entry.get("tries", 0)) + 1
            status = "kept" if tries >= MAX_TRIES else "failed"
            done[day_s] = {
                **entry,
                "status": status,
                "tries": tries,
                "error": str(exc)[:300],
            }
            save(paths, data)
            then = "kept the old pack" if status == "kept" else "tried again next run"
            log(f"{day_s}: rebuild failed ({exc}); {then}")
            if status == "kept":
                res.kept.append(day_s)
                days.pop(0)
                continue
            res.stopped = f"{day_s} failed"
            break
        except BaseException:  # a kill (SIGTERM), Ctrl-C: no try used, old pack back
            _restore(paths, day, moved)
            raise
        old_name = old_dir.name if old_dir else ""
        if old_name and old_name != got.pack_dir.name:
            retire_notes(cfg, old_name, backup, log)
        done[day_s] = {
            "status": "rebuilt",
            "concept": got.concept,
            "pack": got.pack_dir.name,
            "was": old_name,
            "at": _clock.local().isoformat(timespec="seconds"),
            "seconds": round(clock() - began),
        }
        save(paths, data)
        written.setdefault(got.concept.lower(), got.pack_dir.name)
        res.rebuilt.append(day_s)
        log(f"{day_s}: rebuilt {got.concept} ({got.pack_dir.name})")
        days.pop(0)
    res.left = remaining(data)
    return res


def recover(paths: HubPaths, data: dict[str, Any]) -> list[str]:
    """Days not yet rebuilt whose old pack is still in this run's backup with
    no pack in their place (the run was killed while writing the day): the
    old pack goes back, so no day is ever missing. Returns those days."""
    backup = backup_dir(paths, data)
    if not backup.is_dir():
        return []
    back = []
    for day_s in remaining(data):
        day = dt.date.fromisoformat(day_s)
        if runner.pack_for(paths, day) is not None:
            continue
        saved = sorted(p.parent for p in backup.glob(f"{day_s}-*/pack.json"))
        if saved:
            _restore(paths, day, list(saved))
            back.append(day_s)
    return back


def safe_log(log: Log) -> Log:
    """A log line that cannot end the run: when whoever read the output is
    gone (a stopped queue), printing raises BrokenPipeError mid-write."""

    def out(msg: str) -> None:
        with contextlib.suppress(OSError):
            log(msg)

    return out


def _day_dirs(paths: HubPaths, day: dt.date) -> list[Path]:
    return sorted(
        p.parent for p in runner.packs_dir(paths).glob(f"{day.isoformat()}-*/pack.json")
    )


def _restore(paths: HubPaths, day: dt.date, moved: list[Path | None]) -> None:
    """Put the day's old pack folders back when no new pack was written."""
    if runner.pack_for(paths, day) is not None:
        return
    for src in moved:
        if src is not None and src.exists():
            shutil.move(str(src), str(runner.packs_dir(paths) / src.name))
