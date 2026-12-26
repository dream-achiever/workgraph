# SPDX-License-Identifier: Apache-2.0
"""One daily run: probes, regressions to work items, tracking, ideas, report."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.evolve import ideas as ideasmod
from workgraph.agents.evolve import probes, proof, report, resume, signals, store, track
from workgraph.agents.evolve.config import EvolveConfig, evolve_dir
from workgraph.agents.hub import feature_hooks, metrics
from workgraph.agents.localmodels.memory import NotEnoughMemory
from workgraph.state import read_json, write_text_atomic

Log = Callable[[str], None]
DEFAULT_PRODUCT = (
    "a local-first command-line tool that wires AI coding agents, local models, "
    "schedules and code intelligence together on a developer's Mac"
)


def runs_dir(paths: HubPaths) -> Path:
    return evolve_dir(paths) / "runs"


def last_run(paths: HubPaths, before: str | None = None) -> dict[str, Any] | None:
    folder = runs_dir(paths)
    if not folder.is_dir():
        return None
    files = sorted(
        p for p in folder.glob("*.json") if before is None or p.stem < before
    )
    if not files:
        return None
    try:
        data: dict[str, Any] = json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data


MEASURED_LOOKBACK = 30  # earlier runs read for a probe's last real answer


def last_measured(paths: HubPaths, before: str) -> dict[str, dict[str, str]]:
    """Probe name -> ``{"status", "day"}`` of its last pass or fail before
    ``before``; a timeout or a command that did not start is no answer."""
    out: dict[str, dict[str, str]] = {}
    folder = runs_dir(paths)
    files = sorted(p for p in folder.glob("*.json") if p.stem < before)
    for f in reversed(files[-MEASURED_LOOKBACK:]):
        try:
            run = read_json(f, default={})
        except OSError:
            continue
        for p in (run.get("probes") or []) if isinstance(run, dict) else []:
            if p.get("status") in probes.MEASURED:
                out.setdefault(
                    str(p.get("name")), {"status": p["status"], "day": f.stem}
                )
    return out


@contextmanager
def _lock(paths: HubPaths) -> Iterator[None]:
    folder = evolve_dir(paths)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another evolve run is busy") from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def roots(paths: HubPaths, cfg: EvolveConfig) -> dict[str, Path]:
    out = {r.name: r for r in cfg.repo_paths() if r.is_dir()}
    out["hub"] = paths.agents_dir
    for name, root in notes_roots(paths).items():
        out.setdefault(name, root)
    return out


def notes_roots(paths: HubPaths) -> dict[str, Path]:
    """The study notes folders (where career practice lands), by folder name."""
    try:
        from workgraph.agents.hub import study_config

        found = study_config.notes_roots(study_config.load(paths))
    except (OSError, ValueError):
        return {}
    return {r.name: r for r in found if r.is_dir()}


def career_text(paths: HubPaths) -> str:
    """The developer's target roles from the study config, '' when unset."""
    try:
        from workgraph.agents.hub import study_config
        from workgraph.agents.hub.curriculum import load_roles

        wanted = study_config.load(paths).roles
        known = load_roles(paths)
    except (OSError, ValueError):
        return ""
    return "; ".join(
        f"{known[r].title} ({known[r].focus})" if r in known else r for r in wanted
    )


def product_text(cfg: EvolveConfig) -> str:
    for repo in cfg.repo_paths():
        readme = repo / "README.md"
        if readme.is_file():
            paras = [
                p.strip()
                for p in readme.read_text(encoding="utf-8", errors="replace").split(
                    "\n\n"
                )
                if p.strip() and not p.lstrip().startswith(("#", "[!", "<", "!["))
            ]
            if paras:
                return " ".join(paras[0].split())[:1200]
    return DEFAULT_PRODUCT


def all_probes(cfg: EvolveConfig) -> list[probes.Probe]:
    out = probes.builtin()
    for repo in cfg.repo_paths():
        if repo.is_dir():
            out += probes.discover(repo, cfg.probe_timeout_s)
    return out + probes.custom(cfg.probes, cfg.probe_timeout_s)


def track_all(
    paths: HubPaths, cfg: EvolveConfig, data: dict[str, Any], today: dt.date,
    tests: bool, log: Log,
) -> dict[str, str]:  # fmt: skip
    where = roots(paths, cfg)
    changes: dict[str, str] = {}
    rows = (
        metrics.read(paths)
        if any(i.get("target") for i in data["ideas"].values())
        else []
    )
    for iid, idea in data["ideas"].items():
        if idea.get("status") not in store.TRACKED:
            continue
        root = where.get(str(idea.get("repo")))
        if root is None:
            log(f"track: {iid} repo {idea.get('repo')!r} not configured; skipped")
            continue
        new = track.update(
            idea, root, list(where.values()), today, tests=tests,
            measure=lambda i: proof.outcome(i, rows, today),
        )  # fmt: skip
        if new:
            changes[iid] = new
            log(f"track: {iid} -> {new}")
    return changes


def _open_work(
    paths: HubPaths, name: str, result: probes.ProbeResult, known: dict[str, str]
) -> str:
    from workgraph.agents import worklog

    old = known.get(name)
    if old:
        try:
            if worklog.get_item(paths, old).get("status") != "done":
                return str(old)
        except (OSError, ValueError):
            pass
    project = Path(result.cwd).name if result.cwd else "agents-hub"
    item = worklog.start_item(
        paths,
        f"evolve: probe {name} regressed",
        project,
        agent="workgraph-evolve",
        repo_path=result.cwd,
        next_steps=[
            f"Reproduce: {name} in {result.cwd or '~'} (see ~/.agents/evolve/reports)",
            "Find the commit that broke it, fix it with a test, rerun "
            "`workgraph agents evolve run --no-ideas`",
        ],
        gaps=[f"last output: {result.tail.splitlines()[-1] if result.tail else ''}"],
        title_trim=True,
    )
    return str(item["id"])


def run(
    paths: HubPaths,
    cfg: EvolveConfig,
    now: dt.datetime,
    log: Log,
    models: Callable[[], tuple[ideasmod.Chat, str, str, ideasmod.Embed | None]] | None,
    *,
    with_ideas: bool = True,
    tests: bool = True,
    resumed: bool = False,
) -> tuple[dict[str, Any], Path]:
    """``resumed``: take today's saved probe results of the same command on
    the same clean commit (``resume.py``) instead of running them again."""
    with _lock(paths):
        today = now.date()
        prev = last_run(paths, before=today.isoformat()) or {}
        before = {p["name"]: p["status"] for p in prev.get("probes", [])}
        # a rerun on the same day reuses the work items that run opened
        same_day = last_run(paths, before=(today + dt.timedelta(days=1)).isoformat())
        known_work = {
            **(prev.get("work") or {}),
            **((same_day or {}).get("work") or {}),
        }
        results: list[probes.ProbeResult] = []
        progress = resume.load(paths, today.isoformat())
        reused: list[str] = []
        for probe in all_probes(cfg):
            key = resume.key(probe)
            old = resume.saved(progress, probe.name, key) if resumed else None
            if old is not None:
                log(f"probe {probe.name}: {old.status} (saved earlier today)")
                reused.append(probe.name)
                results.append(old)
                continue
            log(f"probe {probe.name} ...")
            res = probes.run(probe)
            log(f"probe {probe.name}: {res.status} ({res.seconds}s)")
            results.append(res)
            if resume.key(probe) == key:  # no commit or edit while it ran
                resume.save(paths, today.isoformat(), progress, key, res)
        measured = last_measured(paths, today.isoformat())
        regressions, recoveries = probes.compare(
            results, before, {n: m["status"] for n, m in measured.items()}
        )
        unmeasured = {
            r.name: measured.get(r.name, {})
            for r in results
            if r.status not in probes.MEASURED
        }
        work: dict[str, str] = {}
        if cfg.regressions_to_work:
            for name in regressions:
                res = next(r for r in results if r.name == name)
                try:
                    work[name] = _open_work(paths, name, res, known_work)
                except (OSError, ValueError) as exc:
                    log(f"work item for {name} not opened: {exc}")
        # keep links to still-open regression items across days
        for name, iid in known_work.items():
            still_bad = any(r.name == name and r.status != "pass" for r in results)
            if name not in work and before.get(name) != "pass" and still_bad:
                work[name] = iid
        facts = signals.collect(paths, cfg.repo_paths(), results, regressions, now)
        data = store.load(paths)
        changes = track_all(paths, cfg, data, today, tests, log)
        notes: list[str] = []
        if reused:
            notes.append(
                "probe result(s) saved earlier today on the same commit, not run "
                "again: " + ", ".join(reused)
            )
        outcome = ideasmod.Outcome()
        deferred = ""  # why the model work must run later (memory)
        if with_ideas and cfg.ideas_per_day and models is not None:
            try:
                chat, writer, reviewer, embed = models()
                log(f"ideas: writer {writer}, reviewer {reviewer}")
                family = feature_hooks.load("study.models").family

                if family(writer) == family(reviewer):
                    notes.append(
                        f"writer {writer} and reviewer {reviewer} are one model "
                        "family: install a second family for a real cross-check"
                    )
                outcome = ideasmod.generate(
                    data, facts, roots(paths, cfg), product_text(cfg),
                    cfg.ideas_per_day, chat, writer, reviewer, embed, today, log,
                )  # fmt: skip
                career, notes_at = career_text(paths), notes_roots(paths)
                if cfg.career_ideas_per_day and career and notes_at:
                    more = ideasmod.generate(
                        data, facts, notes_at, career, cfg.career_ideas_per_day,
                        chat, writer, reviewer, embed, today, log,
                        track=ideasmod.CAREER,
                    )  # fmt: skip
                    outcome.added += more.added
                    outcome.duplicates += more.duplicates
                    outcome.dropped += more.dropped
            except NotEnoughMemory as exc:  # not a fault: run the ideas later
                deferred = str(exc)
                notes.append(f"ideas deferred: {exc}")
                log(notes[-1])
            except Exception as exc:
                _report.exception("evolve", "run", exc)
                notes.append(f"ideas skipped: {type(exc).__name__}: {exc}")
                log(notes[-1])
        store.save(paths, data)
        record = {
            "day": today.isoformat(),
            "at": now.isoformat(timespec="seconds"),
            "probes": [r.to_json() for r in results],
            "regressions": regressions,
            "recoveries": recoveries,
            "work": work,
            "signals": [s.to_json() for s in facts],
            "tracked_changes": changes,
            "ideas": {
                "added": outcome.added,
                "duplicates": outcome.duplicates,
                "dropped": outcome.dropped,
            },
            "notes": notes,
        }
        if unmeasured:  # no answer today: the last real one, never "fine"
            record["unmeasured"] = unmeasured
        if deferred:  # only then: older readers see the record they knew
            record["deferred"] = deferred
        runs_dir(paths).mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            runs_dir(paths) / f"{today.isoformat()}.json",
            json.dumps(record, indent=1) + "\n",
        )
        path = report.write(paths, record, data["ideas"])
        return record, path
