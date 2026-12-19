# SPDX-License-Identifier: Apache-2.0
"""Install, update, uninstall and inspect local models (ADR-0061).

Every install and update passes one gate before a byte is downloaded:

1. not a cloud tag (those run remotely) and the manifest has weights;
2. the licence (read from the registry) is free, or listed in
   ``accept_licences`` in ``~/.agents/models.json``;
3. the download fits the size budget (default a third of RAM) and the free disk
   keeps a margin.

After a pull the runtime's own licence field is checked again. Results are
logged to ``~/.agents/models/history.jsonl`` (names and sizes only).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.localmodels.router import KINDS, Model, Route, model_from, route
from workgraph.agents.localmodels.runtime import (
    ModelRuntimeError,
    Runtime,
    is_cloud_tag,
)
from workgraph.state import append_text

DISK_MARGIN = 2_000_000_000  # keep 2 GB free after a pull
Progress = Callable[[str], None]


def _installs(rt: Runtime) -> None:
    """Refuse early on a runtime (LM Studio, llama.cpp) that manages its own models."""
    if not rt.can_install:
        rt.registry_info("")  # raises ModelRuntimeError with the fix


def inventory(rt: Runtime) -> list[Model]:
    return [model_from(tag, rt.show(str(tag["name"]))) for tag in rt.installed()]


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    ok: bool
    size_gb: float
    licence: str
    problems: tuple[str, ...]


UNKNOWN_LICENCE_HINT = (
    "the registry lists no licence; read the model card, then install with "
    "--licence-after-pull to check the licence the runtime reports"
)


def check(
    rt: Runtime,
    name: str,
    settings: policy.Settings,
    *,
    free: int | None = None,
    known_licence: str = "unknown",
) -> Gate:
    """The pre-pull gate. ``known_licence``: what the runtime reports for an
    installed copy, used when the registry lists no licence."""
    if is_cloud_tag(name):
        return Gate(
            name, False, 0, "?", ("a cloud tag runs on a remote service, not here",)
        )
    info = rt.registry_info(name)
    licence = policy.classify_licence(info.licence_text)
    if licence == "unknown":
        licence = known_licence
    gb = round(info.size / 1e9, 1)
    problems = []
    if not info.has_weights:
        problems.append("no model weights in the manifest (a remote or cloud model)")
    if licence == "unknown" and not settings.licence_ok(licence):
        problems.append(UNKNOWN_LICENCE_HINT)
    elif not settings.licence_ok(licence):
        problems.append(
            f"licence {licence} is not free; add it to accept_licences in "
            "~/.agents/models.json only if you accept its terms"
        )
    if gb > settings.max_model_gb:
        problems.append(
            f"{gb} GB is over the {settings.max_model_gb} GB budget (max_model_gb)"
        )
    disk = policy.free_disk(policy.models_dir()) if free is None else free
    if info.size + DISK_MARGIN > disk:
        problems.append(f"only {round(disk / 1e9, 1)} GB disk free")
    return Gate(name, not problems, gb, licence, tuple(problems))


def _log(paths: HubPaths, event: dict[str, Any]) -> None:
    path = paths.agents_dir / "models" / "history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    append_text(
        path, json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}) + "\n"
    )


PULL_STALL_S = 30 * 60  # no new bytes past the best so far for this long: stop
# (Ollama retries failed parts itself; a try that stops starts again from 0 %)


class PullStalled(ModelRuntimeError):
    """A download that keeps restarting or stands still (flaky network)."""


RETRY_LATER = 75  # EX_TEMPFAIL: the network failed, not the model; try again later
_NETWORK = (
    "no such host",
    "name resolution",
    "nodename nor servname",
    "network is unreachable",
    "timed out",
    "timeout",
    "connection reset",
    "connection refused by peer",
    "unexpected eof",
    "max retries exceeded",
    "no download progress",
)


def network_failure(exc: BaseException) -> bool:
    """True when a pull failed because the network dropped (DNS lookups that
    fail, a stalled or reset download): a later try may well work, so it is
    not the model's fault and must not use up a queued command's tries."""
    if isinstance(exc, PullStalled):
        return True
    text = str(exc).lower()
    return isinstance(exc, ModelRuntimeError) and any(w in text for w in _NETWORK)


def _pull(
    rt: Runtime,
    name: str,
    progress: Progress,
    clock: Callable[[], float] = time.monotonic,
    stall_s: float = PULL_STALL_S,
) -> None:
    """Stream the pull; stop with ``PullStalled`` when no layer got past its
    best downloaded size for ``stall_s`` (a pull that restarts from lower
    percentages over and over never finishes; seen for hours on bad wifi)."""
    last = ""
    best: dict[str, int] = {}  # layer status ("pulling <digest>") -> bytes
    moved = clock()
    for line in rt.pull(name):
        status = str(line.get("status", ""))
        total, done = line.get("total"), line.get("completed")
        if isinstance(done, int) and done > best.get(status, -1):
            best[status] = done
            moved = clock()
        elif not total:  # a step with no bytes (manifest, verify, write) is progress
            if status != last:
                moved = clock()
        if clock() - moved > stall_s:
            raise PullStalled(
                f"{name}: no download progress for {int(stall_s // 60)} min "
                "(the network keeps dropping it); try again on a steadier network"
            )
        text = f"{status} {round(done / total * 100)}%" if total and done else status
        if text != last:
            progress(text)
            last = text


def install(
    paths: HubPaths,
    rt: Runtime,
    name: str,
    settings: policy.Settings,
    progress: Progress,
    *,
    licence_after_pull: bool = False,
) -> Model:
    """Pull ``name`` if it passes the gate. ``licence_after_pull`` lets a model
    whose registry entry lists no licence through; the runtime's licence is
    checked after the pull either way, and a non-free model is removed again."""
    _installs(rt)
    gate = check(rt, name, settings)
    problems = [
        p
        for p in gate.problems
        if not (licence_after_pull and p == UNKNOWN_LICENCE_HINT)
    ]
    if problems:
        raise ValueError(f"not installing {name}: " + "; ".join(problems))
    _pull(rt, name, progress)
    model = next(m for m in inventory(rt) if m.name in (name, f"{name}:latest"))
    if not settings.licence_ok(model.licence):
        rt.delete(model.name)
        raise ValueError(
            f"removed {name} again: the runtime reports licence {model.licence}"
        )
    _log(
        paths,
        {
            "op": "install",
            "model": model.name,
            "gb": model.gb,
            "licence": model.licence,
        },
    )
    return model


def uninstall(paths: HubPaths, rt: Runtime, name: str) -> None:
    _installs(rt)
    names = {m["name"] for m in rt.installed()}
    if name not in names and f"{name}:latest" not in names:
        raise ValueError(f"{name} is not installed")
    rt.delete(name)
    _log(paths, {"op": "uninstall", "model": name})


@dataclass(frozen=True, slots=True)
class Update:
    model: str
    status: str  # updated | current | skipped | failed
    detail: str = ""


def update(
    paths: HubPaths,
    rt: Runtime,
    settings: policy.Settings,
    names: list[str],
    progress: Progress,
) -> list[Update]:
    """Re-pull installed models; only changed layers download."""
    _installs(rt)
    before = {m["name"]: m.get("digest", "") for m in rt.installed()}
    targets = names or sorted(before)
    out = []
    for name in targets:
        if name not in before:
            out.append(Update(name, "skipped", "not installed"))
            continue
        try:
            known = policy.licence_of(rt.show(name))
            gate = check(rt, name, settings, known_licence=known)
            hard = [p for p in gate.problems if "disk" not in p and "budget" not in p]
            if hard:  # a licence change or a cloud move: keep the old copy
                out.append(Update(name, "skipped", "; ".join(hard)))
                continue
            progress(f"{name}:")
            _pull(rt, name, progress)
        except (ModelRuntimeError, ValueError) as exc:
            out.append(Update(name, "failed", str(exc)))
            continue
        after = {m["name"]: m.get("digest", "") for m in rt.installed()}.get(name, "")
        changed = after != before[name]
        out.append(Update(name, "updated" if changed else "current"))
        if changed:
            _log(paths, {"op": "update", "model": name})
    return out


def status(paths: HubPaths, rt: Runtime) -> dict[str, Any]:
    """Everything an agent needs to decide whether to delegate (JSON-ready)."""
    settings = policy.load_settings(paths)
    power = policy.power_state()
    out: dict[str, Any] = {
        "runtime": {
            "name": rt.label,
            "url": rt.url,
            "version": None,
            "reachable": False,
        },
        "power": asdict(power),
        "budget_gb": settings.max_model_gb,
        "models": [],
        "loaded": [],
        "routes": {},
    }
    try:
        out["runtime"]["version"] = rt.version()
        models = inventory(rt)
        out["runtime"]["reachable"] = True
        out["loaded"] = [str(m.get("name")) for m in rt.loaded()]
    except ModelRuntimeError as exc:
        out["runtime"]["error"] = str(exc)
        models = []
    out["models"] = [
        {
            "name": m.name,
            "gb": m.gb,
            "params_b": round(m.params / 1e9, 1),
            "capabilities": sorted(m.capabilities),
            "licence": m.licence,
            "allowed": settings.licence_ok(m.licence) and m.gb <= settings.max_model_gb,
        }
        for m in sorted(models, key=lambda m: m.size)
    ]
    for kind in KINDS:
        r: Route = route(kind, models, settings, power)
        out["routes"][kind] = {
            "model": r.model,
            "reason": r.reason,
            "delegable": KINDS[kind].delegable,
        }
    return out
