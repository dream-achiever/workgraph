# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_sources as sources

DAY = dt.date(2026, 12, 12)


class Judge:
    """Meaning keeps 'paxos'; ``model=False``: no model may run now."""

    def __init__(self, model: bool = True) -> None:
        self.model = model
        self.calls: list[str] = []

    def fit(self, url: str, title: str, text: str, kind: str = "",
            meaning_only: bool = False) -> dict[str, Any]:  # fmt: skip
        assert meaning_only
        self.calls.append(title)
        if not self.model:
            return {"verdict": "goal-check"}
        return {"verdict": "keep" if "paxos" in text else "off-goal"}


def _suggest(paths: HubPaths, *rows: tuple[str, float, list[str]]) -> None:
    data = sources.load(paths)
    for host, value, seeds in rows:
        data["discovered"][host] = {"host": host, "value": value, "seeds": seeds,
                                    "anchors": [], "status": "suggested"}  # fmt: skip
    sources._save(paths, data)


def _status(paths: HubPaths) -> dict[str, str]:
    return {h: r["status"] for h, r in sources.load(paths)["discovered"].items()}


def test_auto_decide_by_meaning_and_rejects_non_sources(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(
        paths,
        ("lamport.example", 9, ["https://lamport.example/pubs/paxos-simple.pdf"]),
        ("celebrity.example", 8, ["https://celebrity.example/gossip"]),
        ("threads.net", 7, ["https://threads.net/@a"]),
    )
    j = Judge()
    got = sources.auto_decide(paths, j, DAY)
    assert got == {"approved": 1, "rejected": 2, "waiting": 0}
    assert _status(paths) == {"lamport.example": "approved",
                              "celebrity.example": "rejected",
                              "threads.net": "rejected"}  # fmt: skip
    assert "threads.net" not in j.calls  # no model needed
    assert sources.load(paths)["discovered"]["lamport.example"]["by"] == "auto"


def test_no_model_leaves_sites_suggested(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, ("a.example", 9, ["https://a.example/paxos"]),
             ("b.example", 8, ["https://b.example/x"]))  # fmt: skip
    got = sources.auto_decide(paths, Judge(model=False), DAY)
    assert got["waiting"] == 1 and got["approved"] == got["rejected"] == 0
    assert set(_status(paths).values()) == {"suggested"}
    assert sources.auto_decide(paths, None, DAY)["approved"] == 0


def test_limit_and_your_decisions_are_kept(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, *((f"s{i}.example", 10 - i, ["https://x/paxos"]) for i in range(5)))
    sources.decide(paths, "s0.example", "rejected")  # your choice
    got = sources.auto_decide(paths, Judge(), DAY, limit=2)
    assert got["approved"] == 2
    st = _status(paths)
    assert st["s0.example"] == "rejected" and st["s3.example"] == "suggested"


def test_not_source_hosts_only_the_host_itself() -> None:
    assert sources.not_source("linkedin.com") and sources.not_source("www.x.com")
    assert sources.not_source("lh3.googleusercontent.com")
    assert not sources.not_source("engineering.linkedin.com")
    assert not sources.not_source("amazon.science")
    assert not sources.not_source("discord.com")


def test_non_sources_are_rejected_while_the_model_waits(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, ("a.example", 9, ["https://a.example/paxos"]),
             ("g2.com", 8, ["https://g2.com/x"]))  # fmt: skip
    got = sources.auto_decide(paths, Judge(model=False), DAY)
    assert got == {"approved": 0, "rejected": 1, "waiting": 1}
    assert _status(paths) == {"a.example": "suggested", "g2.com": "rejected"}
