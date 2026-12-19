# SPDX-License-Identifier: Apache-2.0
"""Put the fact-check proxy in front of Ollama, or take it out (ADR-0095).

``setup``:

1. finds the LaunchAgent that runs ``ollama serve`` (``com.ollama.serve``,
   Homebrew's ``homebrew.mxcl.ollama`` or any agent whose program is
   ``ollama serve``) and keeps a copy of it;
2. moves Ollama to ``127.0.0.1:11435`` (its ``OLLAMA_HOST``; only the server
   reads it there, so clients keep using the usual address);
3. writes the LaunchAgent ``PROXY_LABEL`` (always running, back after a crash)
   that listens on ``127.0.0.1:11434``;
4. restarts Ollama, starts the proxy and checks a reply carries the proxy's
   header. Any failure puts everything back as it was.

``remove`` puts the saved Ollama LaunchAgent back and deletes the proxy's.
Ollama run by the menu-bar app has no LaunchAgent to move: setup says so and
changes nothing.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import factcheck_proxy as proxy
from workgraph.agents.localmodels import factcheck_runner as runner
from workgraph.state import write_bytes_atomic

PROXY_LABEL = "com.workgraph.factcheck"
LISTEN = f"http://127.0.0.1:{runner.LISTEN_PORT}"
UPSTREAM_HOST = "127.0.0.1:11435"
KNOWN = ("com.ollama.serve", "homebrew.mxcl.ollama")
WAIT_SECONDS = 30.0

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
Probe = Callable[[str], "dict[str, str] | None"]
Log = Callable[[str], None]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=120, check=False
    )


def probe(url: str) -> dict[str, str] | None:
    """Lower-cased reply headers of ``GET url/``, or None when nothing answers."""
    try:
        with urllib.request.urlopen(url + "/", timeout=3) as resp:
            return {k.lower(): v for k, v in resp.getheaders()}
    except (OSError, ValueError):
        return None


def _domain() -> str:
    return f"gui/{os.getuid()}"


def agents_dir(home: Path) -> Path:
    return home / "Library" / "LaunchAgents"


def proxy_plist_path(home: Path) -> Path:
    return agents_dir(home) / f"{PROXY_LABEL}.plist"


def backup_path(home: Path, label: str) -> Path:
    return (
        home
        / "Library"
        / "Application Support"
        / "workgraph"
        / "factcheck"
        / f"{label}.plist"
    )


def _is_ollama_serve(data: dict[str, Any]) -> bool:
    argv = [str(a) for a in data.get("ProgramArguments") or []]
    return bool(argv) and Path(argv[0]).name == "ollama" and "serve" in argv[1:]


def find_server(home: Path) -> Path | None:
    """The LaunchAgent plist that runs ``ollama serve``, or None."""
    d = agents_dir(home)
    known = [d / f"{label}.plist" for label in KNOWN]
    others = (
        sorted(p for p in d.glob("*.plist") if p not in known) if d.is_dir() else []
    )
    for path in [*known, *others]:
        if path.name == f"{PROXY_LABEL}.plist" or not path.is_file():
            continue
        try:
            data = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if isinstance(data, dict) and _is_ollama_serve(data):
            return path
    return None


def proxy_plist(paths: HubPaths) -> dict[str, Any]:
    from workgraph.daemon import resolve_workgraph_executable

    log = str(paths.home / "Library" / "Logs" / "workgraph" / "factcheck-proxy.log")
    return {
        "Label": PROXY_LABEL,
        "ProgramArguments": [
            *resolve_workgraph_executable(),
            "agents",
            "models",
            "factcheck",
            "serve",
        ],
        "EnvironmentVariables": {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "WORKGRAPH_FACTCHECK_UPSTREAM": f"http://{UPSTREAM_HOST}",
        },
        "RunAtLoad": True,
        "KeepAlive": True,  # every model call goes through it: always back up
        "ProcessType": "Background",
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def _restart(label: str, plist: Path, run: Run) -> None:
    run(["launchctl", "bootout", f"{_domain()}/{label}"])
    run(["launchctl", "bootstrap", _domain(), str(plist)])


def _wait(
    url: str,
    want_proxy: bool,
    probe_fn: Probe,
    wait: float,
    sleep: Callable[[float], None],
) -> bool:
    end = time.monotonic() + wait
    while True:
        h = probe_fn(url)
        if h is not None and (proxy.MARK_HEADER.lower() in h) == want_proxy:
            return True
        if time.monotonic() >= end:
            return False
        sleep(1)


def setup(
    paths: HubPaths,
    run: Run = _run,
    probe_fn: Probe = probe,
    log: Log = print,
    wait: float = WAIT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    server = find_server(paths.home)
    if server is None:
        log(
            "No LaunchAgent runs `ollama serve`, so there is nothing to move (the "
            "Ollama menu-bar app binds 11434 itself). Quit the app, run "
            "`brew services start ollama` (or write a LaunchAgent for `ollama serve`), "
            "then run setup again."
        )
        return 1
    data = plistlib.loads(server.read_bytes())
    label = str(data.get("Label") or server.stem)
    backup = backup_path(paths.home, label)
    if not backup.is_file():
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(server, backup)
    env = dict(data.get("EnvironmentVariables") or {})
    env["OLLAMA_HOST"] = UPSTREAM_HOST
    data["EnvironmentVariables"] = env
    write_bytes_atomic(server, plistlib.dumps(data))
    target = proxy_plist_path(paths.home)
    target.parent.mkdir(parents=True, exist_ok=True)
    (paths.home / "Library" / "Logs" / "workgraph").mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(target, plistlib.dumps(proxy_plist(paths)))

    log(f"moving Ollama ({label}) to {UPSTREAM_HOST}...")
    _restart(label, server, run)
    if not _wait(f"http://{UPSTREAM_HOST}", False, probe_fn, wait, sleep):
        log("Ollama did not answer on the new port; putting everything back")
        remove(paths, run, probe_fn, log, wait, sleep)
        return 1
    log(f"starting the fact-check proxy on {LISTEN}...")
    _restart(PROXY_LABEL, target, run)
    if not _wait(LISTEN, True, probe_fn, wait, sleep):
        log(
            "the proxy did not answer; putting everything back "
            "(its log: ~/Library/Logs/workgraph/factcheck-proxy.log)"
        )
        remove(paths, run, probe_fn, log, wait, sleep)
        return 1
    log(
        f"fact check on: every client of {LISTEN} now goes through the proxy. "
        "`ollama run` answers end with a Fact check note; other clients' answers "
        "are checked in the background (`workgraph agents models factcheck log`)."
    )
    return 0


def remove(
    paths: HubPaths,
    run: Run = _run,
    probe_fn: Probe = probe,
    log: Log = print,
    wait: float = WAIT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    run(["launchctl", "bootout", f"{_domain()}/{PROXY_LABEL}"])
    proxy_plist_path(paths.home).unlink(missing_ok=True)
    server = find_server(paths.home)
    if server is None:
        log("proxy removed; no Ollama LaunchAgent found to move back")
        return 0
    data = plistlib.loads(server.read_bytes())
    label = str(data.get("Label") or server.stem)
    backup = backup_path(paths.home, label)
    if backup.is_file():
        shutil.copy2(backup, server)
        backup.unlink()
    else:
        env = dict(data.get("EnvironmentVariables") or {})
        env["OLLAMA_HOST"] = f"127.0.0.1:{runner.LISTEN_PORT}"
        data["EnvironmentVariables"] = env
        write_bytes_atomic(server, plistlib.dumps(data))
    _restart(label, server, run)
    ok = _wait(LISTEN, False, probe_fn, wait, sleep)
    log(
        f"fact check off: Ollama is back on {LISTEN}"
        if ok
        else f"fact check off, but Ollama does not answer on {LISTEN} yet "
        f"(`launchctl print {_domain()}/{label}`)"
    )
    return 0 if ok else 1


def status(paths: HubPaths, probe_fn: Probe = probe) -> str:
    if not proxy_plist_path(paths.home).is_file():
        return "off (workgraph agents models factcheck setup)"
    front = probe_fn(LISTEN)
    back = probe_fn(runner.upstream_url())
    state = (
        "on: the proxy answers on " + LISTEN
        if front is not None and proxy.MARK_HEADER.lower() in front
        else "set up, but the proxy does not answer on " + LISTEN
    )
    state += "; Ollama behind it " + (
        "answers" if back is not None else "does NOT answer"
    )
    from workgraph.agents.localmodels import factcheck

    why = factcheck.may_check(paths)
    return state + (
        "; checks wait: " + why if why else "; checks run now (model hours)"
    )
