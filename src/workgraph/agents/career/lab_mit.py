# SPDX-License-Identifier: Apache-2.0
"""MIT 6.5840 (6.824) labs: run the tests, track progress (ADR-0093 §3).

MapReduce, a key/value server, Raft, a replicated key/value service and a
sharded store are the labs most often named for distributed-systems
interviews. You clone the course repo yourself (``git clone
git://g.csail.mit.edu/6.5840-golabs-2026 6.5840`` or the year's URL from the
lab page); ``career lab mit setup DIR`` remembers it. ``career lab mit run
LAB`` runs that lab's tests the way the lab page says, ``--repeat N`` times,
and records pass/fail, the seconds taken and whether it is flaky (passed
some of N runs, the usual sign of a Raft race).

The folder names change by year, so the package is discovered:

- Spring 2026 (pages fetched 2026-12-01 from
  https://pdos.csail.mit.edu/6.824/labs/lab-{mr,kvsrv1,raft1,kvraft1,shard1}.html):
  ``src/Makefile`` with ``make RUN="-run 3A" raft1``, targets ``mr``,
  ``kvsrv1``, ``lock1``, ``raft1``, ``rsm1`` (4A), ``kvraft1`` (4B/4C),
  ``shardkv`` (5A/5B/5C). The Makefile runs ``cd <pkg> && go test -v -race``
  and, for ``mr``, builds the plugins first, so it is used when present.
- Older years (no Makefile): ``go test -run 3A`` in the first ``src/raft*``
  (``src/kvraft*``, ``src/shardkv*``, ``src/kvsrv*``) folder whose tests
  match, and ``bash test-mr.sh`` in ``src/main`` for MapReduce. The old
  pass/fail is read from the exit status (not verified against an old repo).

Repeats set ``GOFLAGS=-count=1`` so Go never answers from its test cache.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths

Run = Callable[..., Any]
TIMEOUT = 1800  # seconds for one run; the 5C tests alone use a 15m go timeout
LOG_TAIL = 150
PAGES = "https://pdos.csail.mit.edu/6.824/labs/"


@dataclass(frozen=True)
class Lab:
    key: str
    title: str
    target: str  # Makefile target (2026 layout)
    pattern: str  # ``-run`` value; "" runs every test of the package
    prefixes: tuple[str, ...]  # src/<prefix>* folders for the no-Makefile layout
    sub: str = ""  # a sub folder inside the package (kvsrv1/lock, kvraft1/rsm)
    page: str = ""


LABS: tuple[Lab, ...] = (
    Lab("mr", "Lab 1: MapReduce", "mr", "", ("mr",), page="lab-mr.html"),
    Lab("kvsrv", "Lab 2: Key/Value Server", "kvsrv1", "", ("kvsrv",),
        page="lab-kvsrv1.html"),
    Lab("lock", "Lab 2: Lock on the K/V server", "lock1", "", ("kvsrv",), "lock",
        "lab-kvsrv1.html"),
    Lab("3a", "Lab 3A: Raft leader election", "raft1", "3A", ("raft",),
        page="lab-raft1.html"),
    Lab("3b", "Lab 3B: Raft log", "raft1", "3B", ("raft",), page="lab-raft1.html"),
    Lab("3c", "Lab 3C: Raft persistence", "raft1", "3C", ("raft",),
        page="lab-raft1.html"),
    Lab("3d", "Lab 3D: Raft log compaction", "raft1", "3D", ("raft",),
        page="lab-raft1.html"),
    Lab("4a", "Lab 4A: Replicated state machine", "rsm1", "4A", ("kvraft",), "rsm",
        "lab-kvraft1.html"),
    Lab("4b", "Lab 4B: Fault-tolerant K/V service", "kvraft1", "4B", ("kvraft",),
        page="lab-kvraft1.html"),
    Lab("4c", "Lab 4C: K/V with snapshots", "kvraft1", "4C", ("kvraft",),
        page="lab-kvraft1.html"),
    Lab("5a", "Lab 5A: Sharded K/V, moving shards", "shardkv", "5A", ("shardkv",),
        page="lab-shard1.html"),
    Lab("5b", "Lab 5B: Sharded K/V, controller failures", "shardkv", "5B",
        ("shardkv",), page="lab-shard1.html"),
    Lab("5c", "Lab 5C: Sharded K/V, concurrent controllers", "shardkv", "5C",
        ("shardkv",), page="lab-shard1.html"),
)  # fmt: skip


def find(key: str) -> Lab:
    for lab in LABS:
        if lab.key == key.lower():
            return lab
    raise ValueError(f"no lab {key!r} (have: {', '.join(x.key for x in LABS)})")


# what to read about each lab family in your website index (study.index_source)
READ_TOPICS: dict[str, tuple[str, ...]] = {
    "mr": ("mapreduce",),
    "kvsrv": ("linearizability", "key value store"),
    "raft": ("raft consensus", "leader election"),
    "kvraft": ("replicated state machine", "raft consensus"),
    "shardkv": ("sharding", "shard migration"),
}


def read_topics(lab: Lab) -> list[str]:
    """The lab's own subject (title after "Lab N:"), then its family's."""
    own = lab.title.partition(":")[2].strip()
    lock = ["distributed lock"] if lab.key == "lock" else []
    return list(dict.fromkeys([*lock, own, *READ_TOPICS.get(lab.prefixes[0], ())]))


def src_dir(root: Path) -> Path:
    return root / "src" if (root / "src").is_dir() else root


# --------------------------------------------------------------- discover


@dataclass(frozen=True)
class Plan:
    """How to run one lab: ``argv`` in ``cwd``."""

    argv: list[str]
    cwd: Path
    mode: str  # "make", "go" or "script"


def _has_target(makefile: Path, target: str) -> bool:
    text = makefile.read_text(encoding="utf-8", errors="replace")
    return re.search(rf"(?m)^{re.escape(target)}\s*:", text) is not None or (
        re.search(rf"\b{re.escape(target)}\b", text) is not None
    )


def _matches(pkg: Path, pattern: str) -> bool:
    """A Go package whose tests include one matching ``pattern``."""
    tests = list(pkg.glob("*_test.go"))
    if not tests:
        return False
    if not pattern:
        return True
    rx = re.compile(rf"func (Test\w*{re.escape(pattern)}\w*)\(")
    return any(
        rx.search(t.read_text(encoding="utf-8", errors="replace")) for t in tests
    )


def package_dir(root: Path, lab: Lab) -> Path | None:
    """The first ``src/<prefix>*[/sub]`` folder with tests for the lab. A lab
    with a ``-run`` pattern also tries the package itself (older years kept
    4A's tests in ``src/kvraft``, with no ``rsm`` sub folder)."""
    src = src_dir(root)
    subs = [lab.sub, ""] if lab.sub and lab.pattern else [lab.sub]
    for sub in subs:
        for prefix in lab.prefixes:
            for cand in sorted(src.glob(f"{prefix}*")):
                pkg = cand / sub if sub else cand
                if pkg.is_dir() and _matches(pkg, lab.pattern):
                    return pkg
    return None


def plan(root: Path, lab: Lab, race: bool = False, run_pattern: str = "") -> Plan:
    """The lab page's command for this checkout; ``ValueError`` when none fits."""
    src = src_dir(root)
    pattern = run_pattern or lab.pattern
    makefile = src / "Makefile"
    if makefile.is_file() and _has_target(makefile, lab.target):
        argv = ["make", lab.target]
        if pattern:
            argv.insert(1, f"RUN=-run {pattern}")
        return Plan(argv, src, "make")  # the Makefile always passes -race
    if lab.key == "mr" and (src / "main" / "test-mr.sh").is_file():
        return Plan(["bash", "test-mr.sh"], src / "main", "script")
    pkg = package_dir(root, lab)
    if pkg is None:
        raise ValueError(
            f"no tests for {lab.key} under {src} (looked for "
            f"{', '.join(p + '*' for p in lab.prefixes)}); is DIR the 6.5840 clone?"
        )
    argv = ["go", "test", "-count=1", "-v"]
    if race:
        argv.append("-race")
    if pattern:
        argv += ["-run", pattern]
    return Plan(argv, pkg, "go")


# -------------------------------------------------------------------- run

_PASS = re.compile(r"^\s*--- PASS: (\S+)", re.M)
_FAIL = re.compile(r"^\s*--- FAIL: (\S+)", re.M)


@dataclass
class Attempt:
    ok: bool
    seconds: float
    passed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    tail: list[str] = field(default_factory=list)


def parse_output(output: str, returncode: int) -> Attempt:
    failed = sorted(set(_FAIL.findall(output)))
    return Attempt(
        returncode == 0 and not failed,
        0.0,
        sorted(set(_PASS.findall(output))),
        failed,
        output.splitlines()[-LOG_TAIL:],
    )


def run_once(p: Plan, run: Run = subprocess.run) -> Attempt:
    env = {**os.environ, "GOFLAGS": "-count=1"}
    start = time.monotonic()
    try:
        r = run(p.argv, cwd=str(p.cwd), capture_output=True, text=True,
                timeout=TIMEOUT, env=env)  # fmt: skip
        att = parse_output(f"{r.stdout or ''}\n{r.stderr or ''}", r.returncode)
    except subprocess.TimeoutExpired:
        att = Attempt(False, 0.0, tail=[f"timed out after {TIMEOUT} s"])
    att.seconds = round(time.monotonic() - start, 1)
    return att


def summary(attempts: list[Attempt]) -> str:
    """ "pass", "fail" or "flaky" (passed some of the runs)."""
    good = sum(a.ok for a in attempts)
    if attempts and good == len(attempts):
        return "pass"
    return "flaky" if good else "fail"


# --------------------------------------------------------------- progress


def progress_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "lab" / "mit.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(progress_path(paths))
    if not isinstance(data.get("labs"), dict):
        data["labs"] = {}
    return data


def set_root(paths: HubPaths, root: Path) -> Path:
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"{root} is not a folder")
    data = load(paths)
    data["root"] = str(root)
    store.write_obj(progress_path(paths), data)
    return root


def root_of(paths: HubPaths) -> Path:
    raw = load(paths).get("root")
    if not raw:
        raise ValueError("no clone yet: workgraph agents career lab mit setup DIR")
    return Path(str(raw))


def record(
    paths: HubPaths, lab: Lab, p: Plan, attempts: list[Attempt], at: dt.datetime
) -> dict[str, Any]:
    data = load(paths)
    row: dict[str, Any] = data["labs"].setdefault(lab.key, {})
    verdict = summary(attempts)
    row["runs"] = int(row.get("runs") or 0) + len(attempts)
    row["last"] = {
        "at": at.isoformat(timespec="seconds"),
        "result": verdict,
        "passed_runs": sum(a.ok for a in attempts),
        "repeat": len(attempts),
        "seconds": [a.seconds for a in attempts],
        "failed_tests": sorted({t for a in attempts for t in a.failed}),
        "command": " ".join(p.argv),
    }
    if verdict == "pass" and not row.get("passed_at"):
        row["passed_at"] = at.isoformat(timespec="seconds")
    store.write_obj(progress_path(paths), data)
    return row


def list_lines(paths: HubPaths) -> list[str]:
    data = load(paths)
    out = [f"clone: {data.get('root') or 'not set (career lab mit setup DIR)'}"]
    done = 0
    for lab in LABS:
        row = data["labs"].get(lab.key) or {}
        last = row.get("last") or {}
        if row.get("passed_at"):
            done += 1
        state = "passed" if row.get("passed_at") else last.get("result", "not tried")
        extra = ""
        if last:
            got = f"{last.get('passed_runs')}/{last.get('repeat')}"
            extra = f"  last {last.get('result')} {got}"
        out.append(f"{lab.key:6} {state:10} {lab.title}{extra}")
    out.append(f"{done}/{len(LABS)} passed")
    return out


def spec_text(lab: Lab) -> str:
    tests = lab.pattern or "all"
    return f"MIT 6.5840 {lab.title} ({PAGES}{lab.page}); tests: -run {tests}"
