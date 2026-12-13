# SPDX-License-Identifier: Apache-2.0
"""The site doctor lists pages that matter but were read as almost nothing
(a roadmap drawn by JavaScript, a PDF read as a few words), with a cause."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_unread as unread

H = "roadmap.example.com"
B = f"https://{H}"
DAY = dt.date(2026, 12, 14)
LONG = "Paged attention stores the KV cache in fixed-size blocks. " * 20


def _page(con: Any, path: str, text: str, **kw: Any) -> str:
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": path, "text": text, "status": "ok", "depth": 2,
         "fetched": "2026-12-01", "kind": "page"} | kw,
    )  # fmt: skip
    return url


def _hub(con: Any, url: str, hub: float) -> None:
    con.execute(
        "INSERT INTO page_goal(url, goal, content, hub, why) VALUES (?, 'g', 0, ?, '')",
        (url, hub),
    )


def _links(con: Any, url: str, n: int) -> None:
    for i in range(n):
        con.execute(
            "INSERT INTO edges(src, dst, rel) VALUES (?, ?, 'links')",
            (f"p:{url}", f"p:{url}/post-{i}"),
        )


def _site(paths: HubPaths) -> dict[str, str]:
    with store.connect(paths, H) as con:
        u = {
            "shell": _page(con, "/inference-engineering", "Inference Engineering"),
            "pdf": _page(con, "/papers/chord.pdf", "Chord", bookmarked=1),
            "start": _page(con, "/tagged/kafka", "Kafka", depth=0),
            "listing": _page(con, "/guides", "Guides"),  # short, links its posts
            "full": _page(con, "/kv-cache", LONG),  # read with its content
            "minor": _page(con, "/ping", "pong"),  # thin, but leads nowhere
            "gone": _page(con, "/old", "x", status="gone"),
        }
        _hub(con, u["shell"], 0.6)
        _hub(con, u["listing"], 0.9)
        _hub(con, u["full"], 0.9)
        _hub(con, u["minor"], 0.1)
        _links(con, u["listing"], 5)
        _links(con, u["shell"], 1)  # "All Roadmaps": one link
    return u


def test_cause_from_the_page_shape() -> None:
    assert unread.cause(f"{B}/files/paper.PDF") == "pdf"
    assert unread.cause(f"{B}/en/login") == "signin"
    assert unread.cause(f"{B}/tagged/mysql") == "listing"
    assert unread.cause(f"{B}/blog") == "listing"
    assert unread.cause(f"{B}/inference-engineering") == "script"
    assert set(unread.CAUSES) == {"pdf", "signin", "listing", "script"}


def test_only_thin_unlinked_pages_that_matter_are_listed(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    with store.connect(paths, H) as con:
        got = unread.pages(con)
    assert [r["url"] for r in got] == [u["pdf"], u["shell"], u["start"]]
    by = {r["url"]: r for r in got}
    assert by[u["pdf"]]["matters"] == "your bookmark"
    assert by[u["pdf"]]["cause"] == "pdf"
    assert by[u["start"]]["matters"] == "a start page"
    assert by[u["shell"]]["matters"] == "leads to goal pages (0.60)"
    assert by[u["shell"]]["cause"] == "script" and by[u["shell"]]["links"] == 1


def test_report_lines_name_cause_fix_and_samples() -> None:
    assert unread.lines({})[-1].startswith("None:")
    rows = [
        {"url": f"{B}/a{i}.pdf", "chars": 9, "links": 0, "matters": "m", "cause": "pdf"}
        for i in range(5)
    ]
    text = "\n".join(unread.lines({H: rows}))
    assert "5 pages on 1 sites: pdf 5" in text
    assert unread.CAUSES["pdf"] in text
    assert f"- {H}: 5" in text
    assert text.count(".pdf (9 chars") == unread.SAMPLES


def test_doctor_writes_the_audit_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    cfg = SimpleNamespace(site_goal_semantic=True, models={})
    no_model = lambda paths, m: (None, "", "outside the model hours")  # noqa: E731
    logs: list[str] = []
    state = doctor.run(paths, cfg, DAY, logs.append, embedder=no_model)
    assert state["unread_total"] == 3 and state["unread_before"] is None
    saved = json.loads((doctor.folder(paths) / "unread.json").read_text())
    assert saved["day"] == DAY.isoformat()
    assert {r["url"] for r in saved["hosts"][H]} == {u["pdf"], u["shell"], u["start"]}
    report = (doctor.folder(paths) / "latest.md").read_text()
    assert "pages that matter read as almost nothing: 3" in report
    assert "## Pages read as almost nothing (check these)" in report
    assert u["shell"] in report and "3 pages read as almost nothing" in logs[-1]
    # read only: nothing changed or removed
    with store.connect(paths, H) as con:
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
    assert st[u["shell"]] == st[u["pdf"]] == "ok"
    # the next day: compared with the day before
    with store.connect(paths, H) as con:
        con.execute("UPDATE pages SET text=? WHERE url=?", (LONG, u["shell"]))
    state = doctor.run(paths, cfg, DAY + dt.timedelta(days=1), logs.append, no_model)
    assert state["unread_total"] == 2 and state["unread_before"] == 3
    report = (doctor.folder(paths) / "latest.md").read_text()
    assert "read as almost nothing: 2 (yesterday 3)" in report
