# SPDX-License-Identifier: Apache-2.0
"""Gossip Glomers: Fly.io's distributed-systems challenges on Maelstrom (ADR-0093 §3).

Interviews for senior distributed-systems roles ask you to reason about
broadcast, counters, logs and transactions under partitions. The Gossip
Glomers challenges make you build each one and let Jepsen's Maelstrom check
it. This module holds the challenge table (the exact official ``maelstrom
test`` arguments and the efficiency targets), finds a Maelstrom install,
runs one challenge, reads the verdict and the stats in
``store/latest/results.edn`` and keeps your progress in
``~/.agents/career/lab/glomers.json``. No model is needed.

Sources, fetched 2026-12-01:

- commands: https://fly.io/dist-sys/1/ .. /6c/ (one page per challenge).
  6b gives two commands (without, then with ``--nemesis partition``); both
  must pass. The 6c page prints the nemesis flag with an en dash as its
  first dash; the real flag is ``--nemesis``.
- targets: https://fly.io/dist-sys/3d/ (msgs-per-op < 30, median < 400 ms,
  max < 600 ms) and /3e/ (< 20, < 1 s, < 2 s). /5c/ asks for "significantly
  fewer messages per operation" with no number, so it has no target here.
- verdict lines: jepsen ``jepsen/src/jepsen/core.clj`` ("Everything looks
  good!", "Analysis invalid!", "Errors occurred during analysis, but no
  anomalies found."); exit codes 0 / 1 (invalid) / 2 (unknown) / 255
  (crash) from ``jepsen/src/jepsen/cli.clj``.
- results.edn shape: the 3d page's example (``:net {... :servers {...
  :msgs-per-op 63.07}}``, ``:stable-latencies {0 0, 0.5 452, 0.95 674, 0.99
  731, 1 794}`` in milliseconds) and maelstrom ``doc/results.md``
  (``store/latest`` is a link to the last test).
- install: maelstrom ``doc/01-getting-ready`` (JDK 11+, graphviz, gnuplot;
  download ``maelstrom.tar.bz2`` from the GitHub releases page, run
  ``./maelstrom`` in the unpacked folder).
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths

Run = Callable[..., Any]  # ``subprocess.run``-shaped, so tests pass a fake

RELEASES = "https://github.com/jepsen-io/maelstrom/releases/latest"
RELEASES_API = "https://api.github.com/repos/jepsen-io/maelstrom/releases/latest"
TESTED = "0.2.3"  # the version the Fly.io pages say the challenges were tested on
TIMEOUT = 900  # seconds for one maelstrom run (20 s of load plus analysis)
LOG_TAIL = 150


@dataclass(frozen=True)
class Target:
    """Efficiency goals; ``None`` means no goal for that number."""

    msgs_per_op: float | None = None
    median_ms: float | None = None
    max_ms: float | None = None


@dataclass(frozen=True)
class Challenge:
    key: str
    title: str
    workload: str
    binary: str  # the name the page builds, e.g. maelstrom-broadcast
    runs: tuple[tuple[str, ...], ...]  # args after ``--bin PATH``; all must pass
    target: Target | None = None
    goal: str = ""

    @property
    def url(self) -> str:
        page = {"echo": "1", "unique-ids": "2", "g-counter": "4"}.get(self.key)
        return f"https://fly.io/dist-sys/{page or self.key}/"


def _c(*args: str) -> tuple[str, ...]:
    return args


_TXN = _c("--node-count", "2", "--concurrency", "2n", "--time-limit", "20")
_BCAST = _c("--node-count", "25", "--time-limit", "20", "--rate", "100")
_KAFKA2 = _c("--node-count", "2", "--concurrency", "2n", "--time-limit", "20")

CHALLENGES: tuple[Challenge, ...] = (
    Challenge("echo", "Echo", "echo", "maelstrom-echo",
              (_c("--node-count", "1", "--time-limit", "10"),),
              goal="Reply to every echo request."),
    Challenge("unique-ids", "Unique ID Generation", "unique-ids",
              "maelstrom-unique-ids",
              (_c("--time-limit", "30", "--rate", "1000", "--node-count", "3",
                  "--availability", "total", "--nemesis", "partition"),),
              goal="Globally unique ids, totally available under partitions."),
    Challenge("3a", "Single-Node Broadcast", "broadcast", "maelstrom-broadcast",
              (_c("--node-count", "1", "--time-limit", "20", "--rate", "10"),),
              goal="Store broadcast values and return them on read."),
    Challenge("3b", "Multi-Node Broadcast", "broadcast", "maelstrom-broadcast",
              (_c("--node-count", "5", "--time-limit", "20", "--rate", "10"),),
              goal="Gossip values to every node."),
    Challenge("3c", "Fault Tolerant Broadcast", "broadcast", "maelstrom-broadcast",
              (_c("--node-count", "5", "--time-limit", "20", "--rate", "10",
                  "--nemesis", "partition"),),
              goal="Every value reaches every node after partitions heal."),
    Challenge("3d", "Efficient Broadcast, Part I", "broadcast",
              "maelstrom-broadcast", (_c(*_BCAST, "--latency", "100"),),
              Target(30, 400, 600),
              "msgs-per-op < 30, median < 400 ms, max < 600 ms; still correct "
              "with --nemesis partition."),
    Challenge("3e", "Efficient Broadcast, Part II", "broadcast",
              "maelstrom-broadcast", (_c(*_BCAST, "--latency", "100"),),
              Target(20, 1000, 2000),
              "msgs-per-op < 20, median < 1 s, max < 2 s."),
    Challenge("g-counter", "Grow-Only Counter", "g-counter", "maelstrom-counter",
              (_c("--node-count", "3", "--rate", "100", "--time-limit", "20",
                  "--nemesis", "partition"),),
              goal="A counter on the seq-kv store, correct under partitions."),
    Challenge("5a", "Single-Node Kafka-Style Log", "kafka", "maelstrom-kafka",
              (_c("--node-count", "1", "--concurrency", "2n", "--time-limit",
                  "20", "--rate", "1000"),),
              goal="send, poll, commit_offsets, list_committed_offsets."),
    Challenge("5b", "Multi-Node Kafka-Style Log", "kafka", "maelstrom-kafka",
              (_c(*_KAFKA2, "--rate", "1000"),),
              goal="The same log across two nodes using lin-kv."),
    Challenge("5c", "Efficient Kafka-Style Log", "kafka", "maelstrom-kafka",
              (_c(*_KAFKA2, "--rate", "1000"),),
              goal="Fewer messages per op and fewer CaS failures than 5b."),
    Challenge("6a", "Single-Node, Totally-Available Transactions",
              "txn-rw-register", "maelstrom-txn",
              (_c("--node-count", "1", "--time-limit", "20", "--rate", "1000",
                  "--concurrency", "2n", "--consistency-models",
                  "read-uncommitted", "--availability", "total"),),
              goal="A key/value store of read/write transactions."),
    Challenge("6b", "Totally-Available, Read Uncommitted Transactions",
              "txn-rw-register", "maelstrom-txn",
              (_c(*_TXN, "--rate", "1000", "--consistency-models",
                  "read-uncommitted"),
               _c(*_TXN, "--rate", "1000", "--consistency-models",
                  "read-uncommitted", "--availability", "total", "--nemesis",
                  "partition")),
              goal="Replicate writes; stay available under partitions."),
    Challenge("6c", "Totally-Available, Read Committed Transactions",
              "txn-rw-register", "maelstrom-txn",
              (_c(*_TXN, "--rate", "1000", "--consistency-models",
                  "read-committed", "--availability", "total", "--nemesis",
                  "partition"),),
              goal="No dirty reads (G1a/G1b/G1c) while totally available."),
)  # fmt: skip

ALIASES = {"1": "echo", "2": "unique-ids", "4": "g-counter", "counter": "g-counter"}


def find(key: str) -> Challenge:
    want = ALIASES.get(key.lower(), key.lower())
    for c in CHALLENGES:
        if c.key == want:
            return c
    have = ", ".join(c.key for c in CHALLENGES)
    raise ValueError(f"no challenge {key!r} (have: {have})")


# what to read about each workload in your website index (study.index_source)
READ_TOPICS: dict[str, tuple[str, ...]] = {
    "unique-ids": ("unique id generation", "snowflake id"),
    "broadcast": ("gossip protocol", "broadcast"),
    "g-counter": ("crdt", "grow-only counter"),
    "kafka": ("replicated log", "kafka"),
    "txn-rw-register": ("transaction isolation", "read committed"),
}


def read_topics(ch: Challenge) -> list[str]:
    """The workload's concepts, then the challenge title; [] for echo."""
    topics = READ_TOPICS.get(ch.workload, ())
    return [*topics, ch.title] if topics else []


def argv(maelstrom: str, ch: Challenge, binary: str, run: int = 0) -> list[str]:
    return [maelstrom, "test", "-w", ch.workload, "--bin", binary, *ch.runs[run]]


# ---------------------------------------------------------------- install


def lab_dir(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "lab"


def default_install(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "maelstrom" / "maelstrom"


def find_maelstrom(paths: HubPaths) -> str | None:
    """``$WORKGRAPH_MAELSTROM``, then the career folder, then ``PATH``."""
    env = os.environ.get("WORKGRAPH_MAELSTROM", "").strip()
    if env and Path(env).expanduser().is_file():
        return str(Path(env).expanduser())
    local = default_install(paths)
    if local.is_file():
        return str(local)
    return shutil.which("maelstrom")


def java_ok(run: Run = subprocess.run) -> tuple[bool, str]:
    """(usable, first line of ``java -version``). macOS ships a ``java`` stub
    that only says no runtime is installed, so the version is run."""
    if not shutil.which("java"):
        return False, "java not found"
    try:
        r = run(["java", "-version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    text = f"{r.stderr or ''}{r.stdout or ''}".strip()
    first = text.splitlines()[0] if text else ""
    return r.returncode == 0 and "version" in first, first


def setup_lines(paths: HubPaths, run: Run = subprocess.run) -> list[str]:
    """What is installed and what to do next."""
    out = []
    ok, ver = java_ok(run)
    out.append(f"java: {ver if ok else 'missing'}")
    if not ok:
        out.append("  install a JDK 11+ with: brew install openjdk")
    plots = {"dot": shutil.which("dot"), "gnuplot": shutil.which("gnuplot")}
    for tool, where in plots.items():
        out.append(f"{tool}: {'found' if where else 'missing (plots only)'}")
    if not all(plots.values()):
        out.append("  install with: brew install graphviz gnuplot")
    m = find_maelstrom(paths)
    out.append(f"maelstrom: {m or 'missing'}")
    if not m:
        dest = default_install(paths).parent
        out += [
            f"  download maelstrom.tar.bz2 (not the source code) from {RELEASES}",
            f"  (the challenges were tested on {TESTED}), then:",
            f"    mkdir -p {dest.parent}",
            f"    tar -xjf maelstrom.tar.bz2 -C {dest.parent}",
            f"  so {default_install(paths)} exists, or set WORKGRAPH_MAELSTROM",
        ]
    if not shutil.which("go"):
        out.append("go: missing (the challenges are written in Go: brew install go)")
    return out


# ------------------------------------------------------------------ parse

_VERDICTS = (
    ("Everything looks good!", "valid"),
    ("Analysis invalid!", "invalid"),
    ("Errors occurred during analysis", "unknown"),
)
_EXIT = {0: "valid", 1: "invalid", 2: "unknown", 255: "crashed", 254: "bad-args"}


def verdict(output: str, returncode: int) -> str:
    """The last verdict line Maelstrom printed, else what the exit code says."""
    best, pos = "", -1
    for text, name in _VERDICTS:
        i = output.rfind(text)
        if i > pos:
            best, pos = name, i
    return best or _EXIT.get(returncode, f"exit {returncode}")


def _num(text: str) -> float:
    return float(text)


def parse_results(edn: str) -> dict[str, Any]:
    """msgs-per-op (all, servers) and ``:stable-latencies`` quantiles (ms)."""
    out: dict[str, Any] = {}
    for scope in ("all", "servers"):
        m = re.search(rf":{scope}\s*\{{[^}}]*?:msgs-per-op\s+([\d.]+)", edn)
        if m:
            out[f"msgs_per_op_{scope}"] = _num(m.group(1))
    m = re.search(r":stable-latencies\s*\{([^}]*)\}", edn)
    if m:
        q = dict(re.findall(r"([\d.]+)\s+([\d.]+)", m.group(1)))
        lat = {k: _num(v) for k, v in q.items()}
        for name, key in (("min", "0"), ("median", "0.5"), ("p95", "0.95"),
                          ("p99", "0.99"), ("max", "1")):  # fmt: skip
            if key in lat:
                out[f"latency_{name}_ms"] = lat[key]
    found = re.findall(r":valid\?\s+(true|false|:unknown)", edn)
    if found:
        out["valid"] = found[-1]
    return out


def check_target(target: Target | None, stats: dict[str, Any]) -> list[str]:
    """One line per missed goal; ``[]`` when all are met (or none exist)."""
    if target is None:
        return []
    missed = []
    checks = (
        ("msgs-per-op", target.msgs_per_op, stats.get("msgs_per_op_servers")),
        ("median latency ms", target.median_ms, stats.get("latency_median_ms")),
        ("max latency ms", target.max_ms, stats.get("latency_max_ms")),
    )
    for name, goal, got in checks:
        if goal is None:
            continue
        if got is None:
            missed.append(f"{name}: not in results.edn (goal < {goal:g})")
        elif got >= goal:
            missed.append(f"{name}: {got:g} (goal < {goal:g})")
    return missed


# -------------------------------------------------------------------- run


@dataclass
class Result:
    key: str
    verdict: str
    passed: bool
    stats: dict[str, Any] = field(default_factory=dict)
    missed: list[str] = field(default_factory=list)
    seconds: float = 0.0
    log_tail: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)


def run_challenge(
    paths: HubPaths,
    ch: Challenge,
    binary: str,
    maelstrom: str,
    run: Run = subprocess.run,
    now: Callable[[], dt.datetime] = dt.datetime.now,
) -> Result:
    """Every official command for ``ch``; stops at the first that fails."""
    work = lab_dir(paths) / "glomers"
    work.mkdir(parents=True, exist_ok=True)
    start = now()
    verdicts: list[str] = []
    stats: dict[str, Any] = {}
    tail: list[str] = []
    cmds: list[str] = []
    for i in range(len(ch.runs)):
        cmd = argv(maelstrom, ch, binary, i)
        cmds.append(" ".join(cmd))
        try:
            r = run(cmd, cwd=str(work), capture_output=True, text=True,
                    timeout=TIMEOUT)  # fmt: skip
            output, code = f"{r.stdout or ''}\n{r.stderr or ''}", r.returncode
        except subprocess.TimeoutExpired:
            output, code = f"timed out after {TIMEOUT} s", -1
        tail = output.splitlines()[-LOG_TAIL:]
        v = verdict(output, code)
        edn = work / "store" / "latest" / "results.edn"
        if edn.is_file():
            stats = parse_results(edn.read_text(encoding="utf-8", errors="replace"))
        verdicts.append(v)
        if v != "valid":
            break
    final = verdicts[-1] if verdicts else "not run"
    missed = check_target(ch.target, stats) if final == "valid" else []
    seconds = (now() - start).total_seconds()
    return Result(ch.key, final, final == "valid" and not missed, stats, missed,
                  seconds, tail, cmds)  # fmt: skip


# --------------------------------------------------------------- progress


def progress_path(paths: HubPaths) -> Path:
    return lab_dir(paths) / "glomers.json"


def load_progress(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(progress_path(paths))
    if not isinstance(data.get("challenges"), dict):
        data["challenges"] = {}
    return data


def record(paths: HubPaths, res: Result, at: dt.datetime) -> dict[str, Any]:
    data = load_progress(paths)
    row: dict[str, Any] = data["challenges"].setdefault(res.key, {})
    row["runs"] = int(row.get("runs") or 0) + 1
    row["last"] = {
        "at": at.isoformat(timespec="seconds"),
        "verdict": res.verdict,
        "passed": res.passed,
        "stats": res.stats,
        "missed": res.missed,
        "seconds": round(res.seconds, 1),
    }
    if res.passed and not row.get("passed_at"):
        row["passed_at"] = at.isoformat(timespec="seconds")
    store.write_obj(progress_path(paths), data)
    return row


def status_of(row: dict[str, Any]) -> str:
    if row.get("passed_at"):
        return "passed"
    last = row.get("last") or {}
    if last.get("verdict") == "valid" and last.get("missed"):
        return "correct, too slow"
    return str(last.get("verdict") or "not tried")


def list_lines(paths: HubPaths) -> list[str]:
    rows = load_progress(paths)["challenges"]
    out = []
    for c in CHALLENGES:
        row = rows.get(c.key) or {}
        out.append(f"{c.key:10} {status_of(row):18} {c.title}")
    done = sum(1 for c in CHALLENGES if (rows.get(c.key) or {}).get("passed_at"))
    out.append(f"{done}/{len(CHALLENGES)} passed")
    return out


def spec_text(ch: Challenge, binary: str = "PATH") -> str:
    lines = [f"Gossip Glomers {ch.key}: {ch.title} ({ch.url})", f"Goal: {ch.goal}"]
    lines += [f"Command: maelstrom test -w {ch.workload} --bin {binary} "
              + " ".join(r) for r in ch.runs]  # fmt: skip
    return "\n".join(lines)
