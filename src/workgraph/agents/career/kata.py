# SPDX-License-Identifier: Apache-2.0
"""Timed low-level design katas: machine coding against tests (ADR-0081).

``career kata start NAME`` copies a built-in kata (``katas/<name>/``: a
problem, a starter module and the tests that fix its interface) into a new
folder and starts the clock. ``career kata check DIR`` runs the kata's tests
with the current Python, records pass/fail counts and the minutes used
against the limit, and (with a local model) grades the code with the two
judges of a ``career mock lld`` round. Each check is a row in
``katas.jsonl``; a graded check is also a mock row, so weak rubric lines come
back in ``career review`` like any mock's.

Every check also measures the code (``lld_metrics`` + ``lld_solid``, ADR-0093
§7): the metrics table is printed, the findings go to the judges as facts,
and the sub-scores are stored in the row's additive ``lld`` field.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.career import mock, store
from workgraph.agents.context import HubPaths

BUILTIN = Path(__file__).with_name("katas")
META = "kata.json"
TEMPLATE = ".tmpl"  # kata files ship as ``*.tmpl`` so no tool imports them
CODE_CAP = 12000  # characters of candidate code given to the judges
TIMEOUT = 180  # seconds for one test run
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)")

Run = Callable[..., Any]  # ``subprocess.run``-shaped, so tests pass a fake


@dataclass(frozen=True)
class Kata:
    name: str
    title: str
    minutes: int
    summary: str
    path: Path


def katas_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "katas.jsonl"


def load(name: str, root: Path = BUILTIN) -> Kata:
    """The built-in kata ``name``; ``ValueError`` names the ones there are."""
    path = root / name
    spec = path / "kata.toml"
    if not spec.is_file():
        have = ", ".join(k.name for k in all_katas(root)) or "none"
        raise ValueError(f"no kata {name!r} (have: {have})")
    data = tomllib.loads(spec.read_text(encoding="utf-8"))
    return Kata(
        name,
        str(data.get("title") or name),
        int(data.get("minutes") or 60),
        str(data.get("summary") or ""),
        path,
    )


def all_katas(root: Path = BUILTIN) -> list[Kata]:
    if not root.is_dir():
        return []
    return [
        load(p.name, root)
        for p in sorted(root.iterdir())
        if (p / "kata.toml").is_file()
    ]


def default_dir(paths: HubPaths, name: str, day: dt.date) -> Path:
    """``~/.agents/career/katas/<name>-<date>``, with ``-2``, ``-3`` on a rerun."""
    base = store.career_dir(paths) / "katas" / f"{name}-{day.isoformat()}"
    out, n = base, 2
    while out.exists():
        out = base.with_name(f"{base.name}-{n}")
        n += 1
    return out


def start(
    kata: Kata, dest: Path, minutes: int | None, now: dt.datetime
) -> dict[str, Any]:
    """Copy the kata into ``dest`` (new or empty) and write ``kata.json``."""
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"{dest} is not empty; pick another --dir")
    dest.mkdir(parents=True, exist_ok=True)
    for src in sorted(kata.path.iterdir()):
        if src.name == "kata.toml" or not src.is_file():
            continue
        name = src.name.removesuffix(TEMPLATE)
        shutil.copyfile(src, dest / name)
    limit = minutes or kata.minutes
    meta = {
        "kata": kata.name,
        "title": kata.title,
        "minutes": limit,
        "started": store.now_iso(now),
        "deadline": store.now_iso(now + dt.timedelta(minutes=limit)),
    }
    store.write_obj(dest / META, meta)
    return meta


def read_meta(folder: Path) -> dict[str, Any]:
    meta = store.read_obj(folder / META)
    if not meta.get("kata") or not meta.get("started"):
        raise ValueError(f"{folder} has no {META}; start one with `career kata start`")
    return meta


def elapsed_minutes(meta: dict[str, Any], now: dt.datetime) -> float:
    started = dt.datetime.fromisoformat(str(meta["started"]))
    return round((now - started).total_seconds() / 60, 1)


def parse_counts(output: str) -> dict[str, int]:
    """Counts from pytest's last summary line, e.g. ``3 passed, 1 failed``."""
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    tail = [ln for ln in output.splitlines() if _COUNT.search(ln)]
    for n, what in _COUNT.findall(tail[-1] if tail else ""):
        key = "errors" if what.startswith("error") else what
        counts[key] = int(n)
    return counts


def run_tests(folder: Path, run: Run = subprocess.run) -> dict[str, Any]:
    """Run the folder's tests with ``sys.executable -m pytest -q``."""
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    try:
        proc = run(cmd, cwd=folder, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"tests ran over {TIMEOUT}s", "output": ""}
    output = f"{proc.stdout or ''}{proc.stderr or ''}"
    counts = parse_counts(output)
    total = counts["passed"] + counts["failed"] + counts["errors"]
    return {
        **counts,
        "total": total,
        "ok": proc.returncode == 0 and total > 0,
        "output": output[-3000:],
    }


def pytest_missing() -> bool:
    return importlib.util.find_spec("pytest") is None


def candidate_code(folder: Path, cap: int = CODE_CAP) -> str:
    """The candidate's Python files (tests excluded), each under a header."""
    parts = [
        f"# file: {p.name}\n{p.read_text(encoding='utf-8', errors='replace')}"
        for p in sorted(folder.glob("*.py"))
        if not p.name.startswith(("test_", "conftest"))
    ]
    text = "\n\n".join(parts)
    return text if len(text) <= cap else text[:cap] + "\n# ... (cut)"


def static_review(folder: Path) -> dict[str, Any]:
    """Deterministic LLD metrics, findings and sub-scores of the candidate code."""
    from workgraph.agents.career import lld_metrics, lld_solid

    return lld_solid.report(lld_metrics.analyse(folder, skip_tests=True))


def lld_summary(rep: dict[str, Any]) -> dict[str, Any]:
    """The part of a static review kept in ``katas.jsonl``."""
    return {
        "scores": rep.get("scores") or {},
        "findings": len(rep.get("findings") or []),
        "rules": sorted({str(f.get("rule")) for f in rep.get("findings") or []}),
    }


def session(
    meta: dict[str, Any], problem: str, code: str, level: str, role: str
) -> mock.Session:
    """A one-turn ``lld`` mock whose candidate answer is the code."""
    q = mock.Question(
        f"Kata: {meta.get('title') or meta['kata']}", f"kata:{meta['kata']}"
    )
    s = mock.Session("lld", level, role, q, int(meta.get("minutes") or 60))
    s.turns.append({"who": "interviewer", "text": problem.strip()[:4000]})
    s.turns.append({"who": "candidate", "text": code})
    s.stopped = "kata"
    return s


def result_row(
    meta: dict[str, Any],
    tests: dict[str, Any],
    minutes: float,
    now: dt.datetime,
    graded: dict[str, Any] | None = None,
    lld: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One ``katas.jsonl`` row: tests, time against the limit, grade if any,
    and (additive, ADR-0093 §7) the static review summary under ``lld``."""
    limit = int(meta.get("minutes") or 0)
    stamp = store.now_iso(now)
    row: dict[str, Any] = {
        "id": store.short_id(str(meta["kata"]), str(meta["started"]), stamp),
        "at": stamp,
        "kata": meta["kata"],
        "started": meta["started"],
        "limit": limit,
        "minutes": minutes,
        "in_time": minutes <= limit if limit else None,
        **{k: tests.get(k, 0) for k in ("passed", "failed", "errors", "total")},
        "tests_ok": bool(tests.get("ok")),
    }
    if lld is not None:
        row["lld"] = lld_summary(lld)
    if graded:
        row.update(
            mock=graded.get("id"),
            overall=graded.get("overall"),
            weak=graded.get("weak") or [],
        )
    return row


def record(paths: HubPaths, row: dict[str, Any]) -> None:
    store.append_row(katas_path(paths), row)


def history(paths: HubPaths, name: str | None = None) -> list[dict[str, Any]]:
    return [
        r for r in store.read_rows(katas_path(paths)) if name in (None, r.get("kata"))
    ]
