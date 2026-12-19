# SPDX-License-Identifier: Apache-2.0
"""A local cross-encoder reranker server that workgraph keeps running for you.

Ollama has no rerank API, so the reranker (``study/kb_rerank.py`` "server"
mode) is llama.cpp's ``llama-server --reranking`` with a free reranker model
(``MODEL``: BGE reranker v2 m3, Apache-2.0, from Hugging Face; llama.cpp
downloads it on first start into its own cache). It listens on loopback only.

workgraph owns its life:

- ``setup`` installs llama.cpp with Homebrew when it is missing (free, MIT),
  writes the LaunchAgent ``LABEL`` (not started at login by itself), points the
  study config at it (``kb_rerank`` = server) and adds the ``reranker`` job;
- the job runs ``ensure`` every ``EVERY_MINUTES``: inside the model hours of an
  office day the server is started (and kept alive by launchd if it crashes),
  outside them or on a WFH day it is stopped (ADR-0087, ADR-0089). The
  scheduler starts at login, so after a restart the server is back within one
  tick of the hours opening;
- a pack that needs it while it is down starts it on demand (``wake``) and
  waits for it; any failure only leaves passages in word order.
"""

from __future__ import annotations

import datetime as dt
import os
import plistlib
import shutil
import subprocess
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_bytes_atomic

LABEL = "com.workgraph.reranker"
JOB = "reranker"
EVERY_MINUTES = 10
MODEL = "gpustack/bge-reranker-v2-m3-GGUF:Q8_0"
HOST = "127.0.0.1"
PORT = 8080
URL = f"http://{HOST}:{PORT}"
CTX = 8192
WAKE_SECONDS = 120  # first start downloads the model (about 600 MB)
BREW_CANDIDATES = ("/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server")

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=600, check=False
    )


def binary() -> str:
    """The ``llama-server`` path, or ""."""
    found = shutil.which("llama-server")
    if found:
        return found
    return next((p for p in BREW_CANDIDATES if Path(p).is_file()), "")


def plist_path(home: Path) -> Path:
    return home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_path(paths: HubPaths) -> Path:
    return paths.home / "Library" / "Logs" / "workgraph" / "reranker.log"


def plist(paths: HubPaths, server: str) -> dict[str, Any]:
    log = str(log_path(paths))
    return {
        "Label": LABEL,
        "ProgramArguments": [
            server,
            "--reranking",
            "--host",
            HOST,
            "--port",
            str(PORT),
            "-hf",
            MODEL,
            "--ctx-size",
            str(CTX),
        ],
        "RunAtLoad": True,  # loaded = running; ``ensure`` loads and unloads it
        "KeepAlive": {"SuccessfulExit": False},  # back after a crash, while loaded
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "ProcessType": "Background",
    }


def healthy(url: str = URL, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url + "/health", timeout=timeout) as resp:
            return int(resp.status) == 200
    except (OSError, ValueError):
        return False


def configured(paths: HubPaths) -> bool:
    return plist_path(paths.home).is_file()


def may_run(paths: HubPaths, now: dt.datetime | None = None) -> str:
    """ "" inside the model hours of an office day, else why not."""
    from workgraph.agents.localmodels import hours

    now = now or clock.local()
    why = hours.day_off(paths, now.date())
    if why:
        return why
    h = hours.load_safe(paths)
    if not h.open_at(now):
        return f"outside model hours ({h.label()})"
    return ""


def _domain() -> str:
    return f"gui/{os.getuid()}"


def loaded(run: Run = _run) -> bool:
    return run(["launchctl", "print", f"{_domain()}/{LABEL}"]).returncode == 0


def start(paths: HubPaths, run: Run = _run) -> str:
    """Load the LaunchAgent (it starts the server). A short status line."""
    if not configured(paths):
        return "not set up: workgraph agents models reranker setup"
    if loaded(run):
        return "running" if healthy() else "starting"
    done = run(["launchctl", "bootstrap", _domain(), str(plist_path(paths.home))])
    if done.returncode != 0:
        return f"could not start: {(done.stderr or done.stdout).strip()[:200]}"
    return "started"


def stop(run: Run = _run) -> str:
    if not loaded(run):
        return "stopped"
    run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])
    return "stopped now"


def contract(folder: Path, now: dt.datetime | None = None) -> str:
    """Output contract of the ``reranker`` job (ADR-0104): once set up, its
    LaunchAgent plist is in ``folder`` (``~/Library/LaunchAgents``)."""
    paths = HubPaths(home=folder.parent.parent)
    if not configured(paths):
        return ""  # not set up: `ensure` says so and has nothing to keep
    plist = plist_path(paths.home)
    return "" if plist.is_file() else f"set up, but {plist.name} is missing"


def ensure(paths: HubPaths, now: dt.datetime | None = None, run: Run = _run) -> str:
    """Running inside the model hours of an office day, stopped outside."""
    if not configured(paths):
        return "not set up"
    why = may_run(paths, now)
    if why:
        return f"{stop(run)} ({why})"
    return start(paths, run)


def wake(
    paths: HubPaths,
    wait: float = WAKE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    run: Run = _run,
) -> bool:
    """Start the server for a caller that needs it now; True once it answers."""
    if healthy():
        return True
    if not configured(paths) or may_run(paths):
        return False
    start(paths, run)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if healthy():
            return True
        sleep(2)
    return False


def job() -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "models", "reranker", "ensure"], 120)],
        every_minutes=EVERY_MINUTES,
        on=["wake", "login"],
        notify="failure",
    )


def setup(paths: HubPaths, run: Run = _run, log: Callable[[str], None] = print) -> int:
    """Install llama.cpp if needed, write the LaunchAgent, point the study
    config at it and add the ``reranker`` job. Starts nothing on a WFH day."""
    server = binary()
    if not server:
        brew = shutil.which("brew")
        if not brew:
            log("Homebrew not found: install llama.cpp (brew.sh), then run setup again")
            return 1
        log("installing llama.cpp with Homebrew (free, MIT licence)...")
        done = run([brew, "install", "llama.cpp"])
        server = binary()
        if done.returncode != 0 or not server:
            log(f"brew install llama.cpp failed: {(done.stderr or '').strip()[-300:]}")
            return 1
    log_path(paths).parent.mkdir(parents=True, exist_ok=True)
    target = plist_path(paths.home)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(target, plistlib.dumps(plist(paths, server)))
    from workgraph.agents.hub import study_config
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    cfg = study_config.load(paths)
    if cfg.kb_rerank != "server" or cfg.kb_rerank_url != URL:
        cfg.kb_rerank, cfg.kb_rerank_url = "server", URL
        study_config.save(paths, cfg)
    jobs = load_jobs(paths)
    jobs[JOB] = job()
    save_jobs(paths, jobs)
    log(f"reranker ready: {server} serves {MODEL} on {URL} in model hours")
    log(f"now: {ensure(paths, run=run)}")
    return 0


def status(paths: HubPaths, run: Run = _run) -> str:
    if not configured(paths):
        return "not set up (workgraph agents models reranker setup)"
    state = (
        "answering"
        if healthy()
        else ("loaded, not answering yet" if loaded(run) else "stopped")
    )
    why = may_run(paths)
    return f"{state}; {MODEL} on {URL}; " + (
        f"waits: {why}" if why else "model hours open"
    )
