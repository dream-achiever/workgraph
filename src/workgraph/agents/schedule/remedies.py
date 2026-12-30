# SPDX-License-Identifier: Apache-2.0
"""Failure -> remedy, as data (E13).

Rows come from ``~/.agents/remedies.json`` (``{"remedies": [...]}``, checked
first) and then the built-in rows below. A row is ``{"name", "match": [...],
"remedy": text, "repair": optional action}``. ``match`` items are
case-insensitive substrings, or regular expressions written ``re:...``.

A ``repair`` runs automatically only when it names an action on the
allow-list (:data:`REPAIRS`): local and reversible (start the local model
runtime, pull a local model). Anything else is shown as advice and never
run. workgraph never edits code or config to repair a job.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.context import HubPaths

# A Python process that outlives a reinstall of its own package fails on its
# next lazy import of a workgraph module (seen 2026-11-30 21:00: study tick).
# A start during the reinstall fails on any package of the tool's own
# environment, e.g. ``mcp`` half replaced (seen 2026-12-10 12:20: career-leads).
# A start while uv has removed the tool's interpreter cannot exec it at all
# (seen 2026-12-17 15:52: study-sites "cannot start .../bin/python").
MID_RUN = (
    r"re:(ImportError: cannot import name \S+ from '?workgraph\b"
    r"|ModuleNotFoundError: No module named '?workgraph\."
    r"|uv/tools/workgraph/[^\n]*\n(?:[^\n]*\n)*?(?:ModuleNotFoundError|ImportError):"
    # a version folder of the self-install (ADR-0108)
    r"|uv/workgraph-versions/[^\n]*\n(?:[^\n]*\n)*?(?:ModuleNotFoundError|ImportError):"
    r"|cannot start \S*uv/tools/workgraph/bin/\S+: \[Errno 2\]"
    # importlib.metadata while uv swaps the dist-info (2026-12-19 00:51: agents
    # sync ran 00:50:20-00:51:14, the post-commit reinstall 00:51:13-17)
    r"|No package metadata was found"
    # ``python -m workgraph`` while uv swaps the package (2026-12-22 14:45:
    # study-repair "uv/tools/workgraph/bin/python: No module named workgraph")
    r"|uv/tools/workgraph/bin/python\S*: No module named '?workgraph\b)"
)


def updated_mid_run(tail: str) -> bool:
    return _hits(MID_RUN, tail)


def self_install_running() -> bool:
    """True while ``scripts/git-hooks/workgraph-self-install.sh`` holds its lock."""
    import os

    logs = os.environ.get("WORKGRAPH_LOG_DIR") or str(
        Path.home() / "Library" / "Logs" / "workgraph"
    )
    return (Path(logs) / "self-install.lock").is_dir()


BUILTIN: list[dict[str, object]] = [
    {
        "name": "local-model-runtime-down",
        "match": [
            "127.0.0.1:11434",
            "localhost:11434",
            "re:ollama.*(refused|not running)",
        ],
        "remedy": "The local model runtime is not running. Start it (Ollama app or "
        "`ollama serve`); `workgraph agents models status` checks it.",
        "repair": "start-ollama",
    },
    {
        "name": "dirty-tree",
        "match": [
            "re:(uncommitted changes|working tree (is )?(not clean|dirty))",
            "would be overwritten by checkout",
            "please commit your changes",
        ],
        "remedy": "The repo has uncommitted changes. Commit or stash them by hand; "
        "the job never discards work.",
    },
    {
        "name": "branch-not-detached",
        "match": [
            "re:expected (a )?detached",
            "is checked out at",
            "already checked out",
            "not in detached head",
        ],
        "remedy": "A branch is checked out where the job expects a detached tag. "
        "Check out the tag (`git switch --detach TAG`) after saving any work.",
    },
    {
        "name": "updated-mid-run",
        "match": [MID_RUN],
        "remedy": "workgraph was reinstalled while the job ran (a commit reinstalls "
        "it) and the step failed again after one rerun. Run the job again: "
        "`workgraph agents schedule run NAME`.",
    },
    {
        # a job's script was renamed, or its repo is on another branch
        # (2026-12-18/19: codekb_preprod_sync.py, 20 failed runs)
        "name": "missing-script",
        "match": [
            "re:can't open file '[^']+': \\[Errno 2\\] No such file or directory"
        ],
        "remedy": "The job's script is not on disk: it was renamed or moved, or "
        "its repo has another branch checked out. Fix the job's command "
        "(`workgraph agents schedule add NAME --step ...`) or turn the job off "
        "(`--disabled`).",
    },
    {
        # a job's own Python lacks a package (workgraph's own modules are
        # updated-mid-run, above). 2026-12-21/22: resolution-learning failed 17
        # times on jsonschema and was filed as login-expired (a 401 earlier in
        # the same traceback); it worked in a terminal whose VIRTUAL_ENV had it.
        "name": "missing-python-module",
        "match": [r"re:ModuleNotFoundError: No module named '?(?!workgraph\b)\w"],
        "remedy": "The job's Python lacks a package. A `uv run` step needs "
        "`--with PACKAGE` for it (`uv run --no-project` in a terminal uses that "
        "terminal's VIRTUAL_ENV, so it can work there and fail as a job); a "
        "plain python3 step needs it installed for that interpreter. Change "
        "the step (a developer step: `workgraph agents schedule add NAME "
        "--step ...` replaces the job).",
    },
    {
        "name": "network",
        "match": [
            "could not resolve host",
            "network is unreachable",
            "connection timed out",
            "re:name or service not known",
            "temporary failure in name resolution",
            "no route to host",
            # macOS getaddrinfo, and uv/reqwest's wording (two skill-sync
            # jobs, 2026-12-15, were filed as unknown)
            "nodename nor servname provided",
            "error resolving dns",
        ],
        "remedy": "No network or no route. Check Wi-Fi/VPN; give the job a "
        "`--requires` precondition so it defers instead of failing.",
    },
    {
        "name": "login-expired",
        "match": [
            "re:\\b401\\b",
            "unauthorized",
            "token has expired",
            "re:(sso|session|credentials?) (has )?expired",
            "authentication failed",
            "re:login (is )?required",
        ],
        "remedy": "A login or token has expired. Sign in again (a developer step); "
        "the job will run at its next trigger.",
    },
    # Rows below name what the daily health check finds in job logs
    # (``workgraph agents health``, ADR-0096). Each is specific enough that a
    # failing job matched by none of the rows above keeps its old outcome.
    {
        "name": "http-429-loop",
        "match": [r"re:(?s)(?:HTTP (?:Error )?429\b.*?){3}"],
        "remedy": "A site answered HTTP 429 (too many requests) again and again "
        "and the run kept asking. Site reads stop at the first 429 since "
        "2026-12-10; if it repeats, pause the domain for a few days.",
    },
    {
        "name": "false-offline",
        "match": [
            # a site whose own reads ended in network errors proves nothing
            r"re:(?s)(?:\boffline\b|network down).*?"
            r"(?:\bpushed\)|: read [1-9](?![^\n]*network errors in a row))",
            # pages read, then "offline": a false outage only when the run's
            # own internet probe did not fail in between ("the internet is
            # down" follows ``outage.internet_up`` saying no): a connection
            # lost mid-run is a real outage (study-sites 2026-12-22/26). Sites
            # are read side by side, so another site's line can come after the
            # probe (2026-12-30 10:06): no failed probe anywhere before
            r"re:(?s)\A(?:(?!the internet is down).)*?(?:\bpushed\)|: read [1-9])"
            r"(?:(?!the internet is down).)*?(?:\boffline\b|network down)",
        ],
        "remedy": "The run said the network was down while the same run read "
        "pages or pushed to git: one unreachable site was taken for an "
        "outage. Check the offline test (`study/siteindex_outage.py`).",
    },
    {
        "name": "dead-domain",
        "match": [r"re:\bcannot resolve [a-z0-9.-]+\.[a-z]{2,}"],
        "remedy": "A learning site's domain does not resolve any more. The daily "
        "health check pauses it for 7 days (undo: `workgraph agents health "
        "undo ID`); remove it from sites.json if it stays dead.",
    },
    {
        "name": "lock-wait-office-queue",
        "match": [r"re:waited .* behind office-queue"],
        "remedy": "A long office-queue run held the scheduler lock, so this job "
        "started late. The dispatcher runs the shortest job first and the "
        "queue gives way to other jobs' fixed times (officequeue.next_slot) "
        "since 2026-12-11; if it repeats, a command that cannot pause ran long.",
    },
    {
        "name": "timed-out",
        "match": [r"re:\[timed out after \d+s\]"],
        "remedy": "The step ran past its time limit and was stopped; it goes on "
        "at its next run. If it happens every day, give the step a longer "
        "time limit or less work per run.",
    },
    {
        "name": "timeout-loop",
        "match": [r"re:runs in a row stopped at the time limit"],
        "remedy": "The step was stopped at its time limit run after run, so it "
        "is not going on where it stopped: it starts the same work again each "
        "time. Make the slow part save its progress and stop before the limit "
        "(it can read the time left: schedule.deadline.seconds_left), or move "
        "it to a job of its own with a longer limit.",
    },
    {
        "name": "lock-wait",
        "match": [r"re:waited .* behind \S+"],
        "remedy": "Another job held the scheduler lock, so this job started late "
        "(jobs run one at a time). Move one of them to another time.",
    },
    {
        "name": "server-exited-silently",
        "match": [r"re:MCP server exited \d+ on its own .*printed no error"],
        "remedy": "The MCP server stopped by itself and said nothing on stderr. "
        "When a host named in its environment cannot be reached (VPN off, DNS) "
        "the run is held, not failed, so here the host answered or none was "
        "named: check its credentials, database name and settings. Test it: "
        "workgraph agents mcp test NAME, or run its command by hand to see "
        "the error.",
    },
]


def start_ollama_argv(home: Path | None = None) -> list[str]:
    """How this Mac starts Ollama: its ``ollama serve`` LaunchAgent, else the
    app, else ``ollama serve`` in the background. ``open -a Ollama`` alone
    failed every time on a Homebrew install with a LaunchAgent (2026-12-22
    10:40: study writer, repair exit 1)."""
    import os
    import shutil

    home = home or Path.home()
    from workgraph.agents.hub.ollama_agent import find_server

    plist = find_server(home)
    if plist is not None:
        return ["/bin/launchctl", "kickstart", f"gui/{os.getuid()}/{plist.stem}"]
    for apps in (Path("/Applications"), home / "Applications"):
        if (apps / "Ollama.app").is_dir():
            return ["/usr/bin/open", "-g", "-a", "Ollama"]
    binary = shutil.which("ollama")
    if binary:  # detached: the repair returns while the server keeps running
        return ["/bin/sh", "-c", 'nohup "$0" serve >/dev/null 2>&1 &', binary]
    return ["/usr/bin/open", "-g", "-a", "Ollama"]  # the old answer: says why


# Allow-listed repairs: name -> argv builder. Local and reversible only.
REPAIRS: dict[str, Callable[[str], list[str]]] = {
    "start-ollama": lambda _arg: start_ollama_argv(),
    "pull-model": lambda arg: ["ollama", "pull", arg],
}


@dataclass(frozen=True)
class Remedy:
    name: str
    remedy: str
    repair: str = ""
    source: str = "built-in"

    @property
    def repair_allowed(self) -> bool:
        kind, _, arg = self.repair.partition(":")
        if kind not in REPAIRS:
            return False
        return kind != "pull-model" or bool(re.fullmatch(r"[\w.:/-]{1,80}", arg))

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "remedy": self.remedy,
            "repair": self.repair,
            "repair_allowed": self.repair_allowed,
            "source": self.source,
        }


def remedies_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "remedies.json"


def load_rows(paths: HubPaths) -> list[tuple[dict[str, object], str]]:
    rows: list[tuple[dict[str, object], str]] = []
    path = remedies_file(paths)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"{path}: not valid JSON ({exc})") from exc
        for row in data.get("remedies", []) if isinstance(data, dict) else []:
            if isinstance(row, dict) and row.get("match") and row.get("remedy"):
                rows.append((row, "user"))
    rows.extend((row, "built-in") for row in BUILTIN)
    return rows


def _hits(pattern: str, text: str) -> bool:
    if pattern.startswith("re:"):
        try:
            return bool(re.search(pattern[3:], text, re.IGNORECASE))
        except re.error:
            return False
    return pattern.lower() in text.lower()


def _remedy(row: dict[str, object], source: str) -> Remedy:
    return Remedy(
        name=str(row.get("name", "unnamed")),
        remedy=str(row["remedy"]),
        repair=str(row.get("repair", "") or ""),
        source=source,
    )


def _row_hits(row: dict[str, object], text: str) -> bool:
    patterns = row.get("match")
    items = [patterns] if isinstance(patterns, str) else list(patterns or [])  # type: ignore[call-overload]
    return any(_hits(str(p), text) for p in items)


def match(paths: HubPaths, text: str) -> Remedy | None:
    """The first row whose ``match`` hits ``text``."""
    for row, source in load_rows(paths):
        if _row_hits(row, text):
            return _remedy(row, source)
    return None


def match_all(paths: HubPaths, text: str) -> list[Remedy]:
    """Every row whose ``match`` hits ``text``, in table order, one per name."""
    out: list[Remedy] = []
    for row, source in load_rows(paths):
        if _row_hits(row, text) and all(r.name != row.get("name") for r in out):
            out.append(_remedy(row, source))
    return out


def named(paths: HubPaths, name: str) -> Remedy | None:
    """The row called ``name`` (your ``remedies.json`` first)."""
    for row, source in load_rows(paths):
        if row.get("name") == name:
            return _remedy(row, source)
    return None


def run_repair(
    remedy: Remedy, runner: Callable[[list[str]], int] | None = None
) -> tuple[bool, str]:
    """Run an allow-listed repair; ``(ran_ok, message)``."""
    if not remedy.repair:
        return False, ""
    if not remedy.repair_allowed:
        return False, f"repair {remedy.repair!r} is not on the allow-list; not run"
    kind, _, arg = remedy.repair.partition(":")
    argv = REPAIRS[kind](arg)

    def _default(a: list[str]) -> int:
        try:
            return subprocess.run(
                a, capture_output=True, timeout=600, check=False
            ).returncode
        except (OSError, subprocess.SubprocessError):
            return 127

    rc = (runner or _default)(argv)
    return rc == 0, f"repair {remedy.repair}: exit {rc}"
