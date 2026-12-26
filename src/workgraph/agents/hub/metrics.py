# SPDX-License-Identifier: Apache-2.0
"""Per-feature quality metrics with a trend (plan v5 H2, ADR-0082).

A feature adds metrics with a ``feature.toml`` next to its code (found by
walking the package), and the developer adds their own for any repo in
``~/.agents/improve/metrics.toml``. Same shape in both::

    feature = "agents.career"

    [[metrics]]
    entry = "workgraph.agents.career.metrics:brag"   # or: run = "shell cmd"
    lower = ["unsourced_share"]   # names where lower is better
    models = false                # true: needs local models (scheduled runs)
    golden = "golden.toml"        # optional fixed samples, next to the toml
    guardrail = ["leaks"]         # optional: hard rules, any worsening counts
    observe = ["seconds"]         # optional: speed/cost, shown, never a regression

An ``entry`` is ``fn(ctx: Context) -> {name: number | None}``; a ``run``
command prints one JSON object of the same shape. ``None`` means "no data
yet" and is not recorded (never a made-up zero).

Each run appends one row per metric to ``~/.agents/improve/metrics.jsonl``:
feature, metric, value, direction, the code commit, the models used and a
hash of the golden set. ``status`` compares each metric's last value with the
band of its previous ``WINDOW`` runs; a drop beyond the noise band is a
**quality regression**, which opens a work item (as evolve does for a failing
probe) unless one is already open.

Three tiers, never merged into one score (ADR-0113): ``guardrail`` metrics
are hard rules, so any worsening against the previous run is a regression
(no noise band); ``success`` metrics (the default) use the band above;
``observe`` metrics (speed, size, cost) are shown but never open a work item.
A series that reported before and has no value in its feature's latest run
is **not measured** (``stale``): status says so instead of showing its old
value as if it still held.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import shlex
import statistics
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.state import append_text, write_text_atomic

WINDOW = 7  # previous runs that set the noise band
MIN_HISTORY = 3  # runs needed before a drop can count as a regression
REL_NOISE = 0.02  # the band is never narrower than 2 % of the mean
ABS_NOISE = 0.01
MANIFEST = "feature.toml"
TIERS = ("guardrail", "success", "observe")  # display order


def improve_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "improve"


def metrics_path(paths: HubPaths) -> Path:
    return improve_dir(paths) / "metrics.jsonl"


def state_path(paths: HubPaths) -> Path:
    return improve_dir(paths) / "state.json"


@dataclass(frozen=True)
class Spec:
    feature: str
    source: Path  # the toml that declared it
    entry: str = ""
    run: str = ""
    cwd: str = ""
    lower: tuple[str, ...] = ()
    models: bool = False
    golden: Path | None = None
    guardrail: tuple[str, ...] = ()
    observe: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return self.entry or self.run

    def tier(self, name: str) -> str:
        if name in self.guardrail:
            return "guardrail"
        return "observe" if name in self.observe else "success"


@dataclass
class Context:
    """What an ``entry`` gets: the hub, its golden file and, when the run
    allows models, a lazy ``(chat, installed, configured)`` loader."""

    paths: HubPaths
    golden: Path | None
    now: dt.datetime
    load_models: Callable[[], tuple[Any, list[dict[str, Any]]]] | None = None
    used_models: list[str] = field(default_factory=list)


def _specs_from(path: Path) -> list[Spec]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    default = str(data.get("feature") or path.parent.name)
    out = []
    for raw in data.get("metrics") or []:
        if not isinstance(raw, dict):
            continue
        entry, run = str(raw.get("entry") or ""), str(raw.get("run") or "")
        if bool(entry) == bool(run):
            raise ValueError(
                f"{path}: each [[metrics]] needs exactly one of entry, run"
            )
        golden = raw.get("golden")
        out.append(
            Spec(
                feature=str(raw.get("feature") or default),
                source=path,
                entry=entry,
                run=run,
                cwd=str(raw.get("cwd") or ""),
                lower=tuple(str(x) for x in raw.get("lower") or []),
                models=bool(raw.get("models", False)),
                golden=(path.parent / str(golden)) if golden else None,
                guardrail=tuple(str(x) for x in raw.get("guardrail") or []),
                observe=tuple(str(x) for x in raw.get("observe") or []),
            )
        )
    return out


def package_root() -> Path:
    import workgraph

    return Path(workgraph.__file__).resolve().parent


def discover(paths: HubPaths, root: Path | None = None) -> list[Spec]:
    """Every ``feature.toml`` under the package, then the hub's own file."""
    root = root or package_root()
    specs: list[Spec] = []
    for f in sorted(root.rglob(MANIFEST)):
        if "__pycache__" not in f.parts:
            specs += _specs_from(f)
    mine = improve_dir(paths) / "metrics.toml"
    if mine.is_file():
        specs += _specs_from(mine)
    return specs


def _append(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    append_text(path, json.dumps(row) + "\n")


def _sha(path: Path | None) -> str:
    if path is None or not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def code_version(root: Path | None = None) -> str:
    """The git commit of the package checkout, else the installed version."""
    root = root or package_root()
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    from importlib.metadata import PackageNotFoundError, version

    try:
        return "v" + version("workgraph")
    except PackageNotFoundError:
        return "unknown"


def _numbers(raw: Any, label: str) -> dict[str, float | None]:
    if not isinstance(raw, dict):
        raise ValueError(f"{label}: must return a JSON object of numbers")
    out: dict[str, float | None] = {}
    for k, v in raw.items():
        if v is None:
            out[str(k)] = None
        elif isinstance(v, bool) or not isinstance(v, int | float):
            raise ValueError(f"{label}: {k} is not a number")
        else:
            out[str(k)] = float(v)
    return out


def evaluate(spec: Spec, ctx: Context, timeout: int = 1800) -> dict[str, float | None]:
    if spec.entry:
        module, _, name = spec.entry.partition(":")
        fn = getattr(importlib.import_module(module), name)
        return _numbers(fn(ctx), spec.entry)
    cwd = Path(spec.cwd).expanduser() if spec.cwd else spec.source.parent
    done = subprocess.run(
        shlex.split(spec.run),
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(
            f"{spec.run}: exit {done.returncode}: {(done.stderr or done.stdout)[-300:]}"
        )
    lines = [ln for ln in done.stdout.strip().splitlines() if ln.strip()]
    try:
        return _numbers(json.loads(lines[-1] if lines else ""), spec.run)
    except ValueError as exc:
        raise ValueError(
            f"{spec.run}: last line is not a JSON object ({exc})"
        ) from None


@dataclass
class RunResult:
    rows: list[dict[str, Any]]
    errors: list[str]
    skipped: list[str]


def run(
    paths: HubPaths,
    specs: list[Spec],
    *,
    now: dt.datetime,
    with_models: bool,
    load_models: Callable[[], tuple[Any, list[dict[str, Any]]]] | None = None,
    feature: str = "",
    version: str | None = None,
) -> RunResult:
    """Evaluate ``specs`` and append every number to ``metrics.jsonl``."""
    version = version or code_version()
    stamp = now.isoformat(timespec="seconds")
    res = RunResult([], [], [])
    for spec in specs:
        if feature and spec.feature != feature:
            continue
        if spec.models and not with_models:
            res.skipped.append(f"{spec.feature}: {spec.label} (needs --models)")
            continue
        ctx = Context(paths, spec.golden, now, load_models if spec.models else None)
        try:
            values = evaluate(spec, ctx)
        except Exception as exc:
            report.exception("improve", "run", exc, handled=report.Handled.ISOLATE)
            res.errors.append(f"{spec.feature}: {spec.label}: {str(exc)[:300]}")
            continue
        for name, value in sorted(values.items()):
            if value is None:
                continue
            row = {
                "at": stamp,
                "feature": spec.feature,
                "metric": name,
                "value": round(value, 4),
                "higher": name not in spec.lower,
                "tier": spec.tier(name),
                "commit": version,
                "models": sorted(set(ctx.used_models)),
                "inputs": {"golden": _sha(spec.golden)} if spec.golden else {},
            }
            _append(metrics_path(paths), row)
            res.rows.append(row)
    return res


# ------------------------------------------------------------------- trend


@dataclass
class Trend:
    feature: str
    metric: str
    higher: bool
    last: float
    at: str
    runs: int
    mean: float | None  # of the previous WINDOW runs
    band: float | None
    regression: bool
    best: float
    values: list[float]
    tier: str = "success"
    stale: bool = False  # no value in its feature's latest run: not measured

    def to_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def read(paths: HubPaths) -> list[dict[str, Any]]:
    path = metrics_path(paths)
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def band_of(values: list[float]) -> tuple[float, float]:
    """Mean and noise band of a metric's runs: a move inside it is noise."""
    mean = statistics.mean(values)
    return mean, max(2 * statistics.pstdev(values), REL_NOISE * abs(mean), ABS_NOISE)


def trends(rows: list[dict[str, Any]], feature: str = "") -> list[Trend]:
    series: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        if feature and r.get("feature") != feature:
            continue
        try:
            float(r["value"])
        except (KeyError, TypeError, ValueError):
            continue
        series.setdefault((str(r.get("feature")), str(r.get("metric"))), []).append(r)
    latest: dict[str, str] = {}  # feature -> time of its latest run
    for (feat, _name), rs in series.items():
        latest[feat] = max([latest.get(feat, ""), *(str(r.get("at")) for r in rs)])
    out = []
    for (feat, name), rs in sorted(series.items()):
        rs.sort(key=lambda r: str(r.get("at")))
        values = [float(r["value"]) for r in rs]
        higher = bool(rs[-1].get("higher", True))
        tier = str(rs[-1].get("tier") or "success")
        tier = tier if tier in TIERS else "success"
        last, prev = values[-1], values[:-1][-WINDOW:]
        mean = band = None
        regression = False
        if len(prev) >= MIN_HISTORY:
            mean, band = band_of(prev)
            regression = last < mean - band if higher else last > mean + band
        if tier == "guardrail" and prev:  # a hard rule: any worsening counts
            regression = last < prev[-1] if higher else last > prev[-1]
        elif tier == "observe":  # shown, escalated elsewhere, never a regression
            regression = False
        out.append(
            Trend(
                feat,
                name,
                higher,
                last,
                str(rs[-1].get("at")),
                len(values),
                None if mean is None else round(mean, 4),
                None if band is None else round(band, 4),
                regression,
                max(values) if higher else min(values),
                values[-10:],
                tier,
                str(rs[-1].get("at")) < latest[feat],
            )
        )
    return out


def open_work(paths: HubPaths, regressions: list[Trend]) -> dict[str, str]:
    """A work item per regressed metric; an open one is reused, not doubled."""
    from workgraph.agents import worklog

    try:
        state = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    raw = state.get("work")
    known: dict[str, str] = raw if isinstance(raw, dict) else {}
    opened: dict[str, str] = {}
    for t in regressions:
        key = f"{t.feature}:{t.metric}"
        old = known.get(key)
        if old:
            try:
                if worklog.get_item(paths, old).get("status") != "done":
                    opened[key] = old
                    continue
            except (OSError, ValueError):
                pass
        item = worklog.start_item(
            paths,
            f"improve: quality regression {t.feature} {t.metric}",
            "workgraph",
            agent="workgraph-improve",
            next_steps=[
                f"Reproduce: workgraph agents improve metrics --feature {t.feature}",
                "Find what changed (code commit, model, golden set) between the "
                "last good run and this one in ~/.agents/improve/metrics.jsonl",
            ],
            gaps=[
                f"{t.metric} = {t.last} vs mean {t.mean} ± {t.band} of the last "
                f"{min(WINDOW, t.runs - 1)} runs ({'higher' if t.higher else 'lower'}"
                " is better)"
            ],
            title_trim=True,
        )
        opened[key] = str(item["id"])
    known.update(opened)
    state["work"] = known
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, indent=2) + "\n")
    return opened
