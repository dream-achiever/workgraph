# SPDX-License-Identifier: Apache-2.0
"""A leads board with every section (ADR-0106 tests): direct forms, a
job-board-only lead, a lead not looked up yet, "just posted" leads, an
earlier day and a "Not for me" lead. Used by the queue tests and to write
the board snapshot (``tests/snapshots/career_board_queue_off.html``) from the
code before the apply queue existed, so the queue-off page is proved equal.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents import HubPaths
from workgraph.agents.career.leads import applylink, resumes, runner
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import append_row, write_obj

# 01:30 on 2026-11-25 in Asia/Kolkata: "today" is 2026-11-25
NOW = dt.datetime(2026, 11, 24, 20, 0, tzinfo=dt.UTC)
TODAY = "2026-11-25"
RESUME = (
    "Asha Rao\nasha@example.com\nSUMMARY\nBackend engineer, 7 years of Python "
    "and Kafka.\nEXPERIENCE\nAcme Pay, Senior Engineer\n2019 - 2026\n"
    "- Cut payment latency by 40% with Kafka and Redis\n"
    "- Led 5 engineers building RAG search\nSKILLS\nPython, Kafka, Redis, AWS\n"
)


def lead(i: str, title: str, text: str = "", **kw: Any) -> Lead:
    base: dict[str, Any] = {
        "source": "t",
        "label": "Test",
        "url": f"https://example.com/j/{i}",
        "title": title,
        "company": f"Co{i}",
        "text": text,
        "id": i,
        "night": "fit",
    }
    base.update(kw)
    return Lead(**base)


def save(folder: Path, day: str, leads: list[Lead], new: list[str]) -> None:
    write_obj(
        folder / f"{day}.json",
        {
            "day": day,
            "generated": f"{day}T19:30:00",
            "new_ids": new,
            "leads": [x.to_json() for x in leads],
        },
    )


def seed(home: Path, **cfg_kw: Any) -> tuple[HubPaths, lcfg.LeadsConfig]:
    paths = HubPaths(home / "home")
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    cv = home / "general.md"
    cv.write_text(RESUME, encoding="utf-8")
    cfg = lcfg.LeadsConfig(
        tz="Asia/Kolkata",
        resumes=[resumes.Resume("general", str(cv))],
        fresh_minutes=10,
        **cfg_kw,
    )
    lcfg.save(paths, cfg)
    folder = lcfg.leads_dir(paths)
    save(
        folder, "2026-11-23", [lead("old", "Python dev", "kafka", pay="$50/h")], ["old"]
    )
    save(
        folder,
        "2026-11-24",
        [
            lead("a", "Backend Engineer", "Kafka Redis python", pay="$60-80/h"),
            lead("b", "Data Engineer", "python"),
            lead("c", "Kept, not new"),
            lead("d", "Platform Engineer", "aws"),
            lead("e", "Python Engineer", "python kafka"),
            lead("h", "Skipped role", "python"),
        ],
        ["a", "b", "d", "e", "h"],
    )
    save(
        lcfg.fresh_dir(paths),
        TODAY,
        [
            lead("f", "AI Engineer", "python rag", posted_at="2026-11-24T19:55:00Z"),
            lead("g", "ML Engineer", "python", posted_at="2026-11-24T19:50:00Z"),
        ],
        ["f", "g"],
    )
    links = {
        "a": applylink.ApplyLink(
            "https://job-boards.greenhouse.io/coa/jobs/11", "greenhouse",
            "the job board links the form", "coa", "11",
        ),
        "b": applylink.ApplyLink("https://example.com/j/b", "board", "no direct form"),
        "e": applylink.ApplyLink(
            "https://jobs.lever.co/coe/e1/apply", "lever", "the company's board"
        ),
        "f": applylink.ApplyLink(
            "https://jobs.ashbyhq.com/cof/f1/application", "ashby", "own board"
        ),
        "g": applylink.ApplyLink("https://example.com/j/g", "board", "no direct form"),
        "old": applylink.ApplyLink(
            "https://jobs.lever.co/coold/o1/apply", "lever", "the company's board"
        ),
    }  # fmt: skip
    write_obj(applylink.links_path(paths), {k: v.to_json() for k, v in links.items()})
    append_row(
        runner.votes_path(paths),
        {"id": "h", "vote": -1, "title": "Skipped role", "company": "Coh",
         "at": "2026-11-24T20:00:00"},
    )  # fmt: skip
    return paths, cfg


def render_page(home: Path) -> str:
    """The board page of the seeded hub (fixed clock and token)."""
    from workgraph.agents.career.leads import board

    paths, cfg = seed(home)
    return board.render(board.build(paths, cfg, NOW), cfg, "tok")


if __name__ == "__main__":  # write the snapshot: python tests/career_queue_seed.py OUT
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        Path(sys.argv[1]).write_text(render_page(Path(tmp)), encoding="utf-8")
