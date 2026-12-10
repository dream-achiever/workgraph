# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (replayed log lines and history rows, kept one per line)
"""A throwaway hub that replays the real failures of 2026-12-08..10 for the
daily health tests (history rows, job logs and generate.log as written)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours
from workgraph.agents.schedule.model import Job, Step, save_jobs

NOW = dt.datetime(2026, 12, 10, 23, 0)

# 2026-12-10 12:20: career-leads started while workgraph was being reinstalled
LEADS_TAIL = (
    "Traceback (most recent call last):\n"
    '  File "/Users/dev/.local/share/uv/tools/workgraph/lib/python3.15/'
    'site-packages/mcp/server/lowlevel/server.py", line 86, in <module>\n'
    "ModuleNotFoundError: No module named 'mcp.server.experimental.task_scope'"
)


def jobs() -> dict[str, Job]:
    def j(name: str, **kw: Any) -> Job:
        return Job(name=name, steps=[Step(["workgraph", "agents", name])], **kw)

    return {
        "study": j("study", at=["09:00", "11:00", "13:00", "15:00", "18:00"]),
        "office-queue": j("office-queue", every_minutes=30, models=True),
        "career-leads": j(
            "career-leads", at=["11:30"], days=["mon", "tue", "wed", "thu", "fri"],
            models=True, requires=["network"],
        ),
        "career-coding": j("career-coding", at=["10:00"], requires=["network"]),
        "career-presence": j("career-presence", at=["08:30"], requires=["network"]),
        "study-sites": j("study-sites", every_minutes=10, requires=["network"]),
    }  # fmt: skip


def row(
    job: str, started: str, seconds: float, status: str = "ok", **kw: Any
) -> dict[str, Any]:
    exit_ = kw.pop("exit", 0 if status == "ok" else 1)
    tail = kw.pop("tail", "")
    steps = (
        []
        if status == "deferred"
        else [
            {
                "argv": ["workgraph"],
                "exit": exit_,
                "seconds": seconds,
                "tail": tail,
                "timed_out": False,
            }
        ]
    )
    return {
        "job": job, "status": status, "started": started, "seconds": seconds,
        "reason": kw.pop("reason", "slot"), "deferred": kw.pop("deferred", []),
        "steps": steps, "remedy": None, "repair": "", "advice": "", "gaps": [], "todo": "",
    }  # fmt: skip


def history() -> list[dict[str, Any]]:
    return [
        row("study", "2026-12-07T21:00:07", 120, reason="slot 21:00"),
        # 2026-12-08: office-queue held the lock 09:10-13:57, the rebuild
        # held the writer, no pack that day
        row("office-queue", "2026-12-08T09:10:14", 14422.96, "failed", exit=124, reason="first run"),
        row("study", "2026-12-08T13:58:22", 213.42, reason="slot 13:00"),
        row("office-queue", "2026-12-08T17:23:06", 804.75, "failed", reason="every 30 min"),
        row("study", "2026-12-09T21:00:11", 220, reason="slot 21:00"),
        # 2026-12-10
        row("career-coding", "2026-12-10T00:03:22", 3.6, reason="event login"),
        row("career-presence", "2026-12-10T00:03:26", 57.8, reason="event login"),
        row("career-leads", "2026-12-10T12:20:25", 5.75, "failed", reason="slot 11:30"),
        row("office-queue", "2026-12-10T12:25:27", 9684.54, reason="every 30 min"),
        row("study", "2026-12-10T15:06:54", 257.75, reason="slot 15:00"),
        row("study-sites", "2026-12-10T16:00:00", 30, reason="every 10 min"),
        row("career-leads", "2026-12-10T21:50:00", 300, reason="retry after failure"),
    ]  # fmt: skip


LOGS = {
    "office-queue": (
        "\n=== 2026-12-08T13:57:55 $ workgraph agents office run\n\n"
        "[timed out after 14400s]\n=== exit 124\n"
        "\n=== 2026-12-08T17:36:30 $ workgraph agents office run\n"
        "office queue: workgraph agents study rebuild\n=== exit 1\n"
        "\n=== 2026-12-10T15:06:51 $ workgraph agents office run\n"
        "office queue: workgraph agents study rebuild\n=== exit 0\n"
    ),
    "study": (
        "\n=== 2026-12-08T14:01:55 $ workgraph agents study tick --scheduled\n"
        "[13:58:25] a pack is being written in the background; showing the last pack\n"
        "[13:58:31] bookmarks: offline; the rest wait for the next run\n"
        "[13:58:31] sites: javatpoint.com: cannot resolve\n"
        "[14:01:20] note /x/daily-study/a.md (committed, pushed)\n=== exit 0\n"
        "\n=== 2026-12-09T21:02:00 $ workgraph agents study tick --scheduled\n"
        "[21:00:16] sites: javatpoint.com: cannot resolve\n=== exit 0\n"
        "\n=== 2026-12-10T15:11:12 $ workgraph agents study tick --scheduled\n"
        "[15:07:00] sites: javatpoint.com: cannot resolve\n=== exit 0\n"
    ),
    "career-leads": (
        "\n=== 2026-12-10T12:20:31 $ workgraph agents career leads run\n"
        + LEADS_TAIL
        + "\n=== exit 1\n"
        "\n=== 2026-12-10T21:55:00 $ workgraph agents career leads run\nok\n=== exit 0\n"
    ),
    "study-sites": (
        "\n=== 2026-12-10T16:00:30 $ workgraph agents study site index --scheduled\n"
        "site simonwillison.net: read 24, skipped 0, failed 0, sign-in walls 0, archived 0\n"
        "site neetcode.io: read 0, skipped 0, failed 0, sign-in walls 0, archived 0 "
        "(network down: pages put back in the queue for the next run)\n=== exit 0\n"
    ),
}

GENERATE = (
    "\n=== 2026-12-10T15:06:56\n"
    + "".join(
        f"[15:1{i}:00] sites: https://lwn.net/Articles/{i}/: HTTPError: HTTP Error 429: "
        "Forbidden due to abusive downloading\n"
        for i in range(4)
    )
    + "[17:20:31] study PDFs: 2026-12-10-tokens.pdf (committed, pushed)\n"
    "2026-12-10: wrote Tokenization: /x/packs/2026-12-10-tokens/index.html\n"
)


def make(
    tmp: Path, *, leads_days: tuple[str, ...] = ("2026-12-09", "2026-12-10")
) -> HubPaths:
    paths = HubPaths(tmp)
    save_jobs(paths, jobs())
    hours.save(paths, hours.Hours(start="09:00", end="17:30"))
    hist = paths.agents_dir / "schedule" / "history.jsonl"
    hist.parent.mkdir(parents=True, exist_ok=True)
    hist.write_text("".join(json.dumps(r) + "\n" for r in history()), encoding="utf-8")
    logs = paths.home / "Library" / "Logs" / "workgraph" / "jobs"
    logs.mkdir(parents=True)
    for name, text in LOGS.items():
        (logs / f"{name}.log").write_text(text, encoding="utf-8")
    gen = paths.agents_dir / "study" / "logs" / "generate.log"
    gen.parent.mkdir(parents=True)
    gen.write_text(GENERATE, encoding="utf-8")
    sites = paths.agents_dir / "study" / "sites.json"
    sites.write_text(
        json.dumps(
            {
                "sites": [
                    {"url": "https://www.javatpoint.com/"},
                    {"url": "https://lwn.net/"},
                ]
            }
        ),
        encoding="utf-8",
    )
    leads = paths.agents_dir / "career" / "leads"
    leads.mkdir(parents=True)
    for day in leads_days:
        (leads / f"{day}.md").write_text("# leads\n", encoding="utf-8")
        (leads / f"{day}.json").write_text(
            json.dumps({"day": day, "status": {"remoteok": "100 leads"}}),
            encoding="utf-8",
        )
    return paths
