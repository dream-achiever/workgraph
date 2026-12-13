# SPDX-License-Identifier: Apache-2.0
"""A bookmarked PDF paper is indexed as its text, never as the file's raw
bytes; papers stored as raw bytes before are read again once."""

from __future__ import annotations

import datetime as dt
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex_rotation import SITEMAP, Web
from workgraph.agents.career.leads import pdfdoc
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_pdf as pdf
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_unread as unread
from workgraph.agents.study.bookmarks_readers import ReadError

DAY = dt.date(2026, 12, 13)
H = "https://pdos.example.edu"
PAPER = f"{H}/papers/chord_sigcomm.pdf"
TITLE = "Chord: A Scalable Peer-to-peer Lookup Service"
LINES = [
    TITLE,
    "Consistent hashing assigns each node and key an m-bit identifier.",
    "Each node keeps a finger table with O(log N) entries for lookups.",
    "A lookup takes O(log N) messages in an N-node network.",
    "Stabilization keeps successor pointers correct as nodes join.",
]


def _paper() -> bytes:
    page = pdfdoc.Page()
    for i, line in enumerate(LINES):
        page.text(60, 780 - 30 * i, line, size=11)
    return pdfdoc.write(page, title=TITLE)


def _fake_run(text: str) -> Any:
    def run(cmd: list[str], **kw: Any) -> Any:
        assert "-layout" not in cmd  # reading order, not columns side by side
        return subprocess.CompletedProcess(cmd, 0, stdout=text, stderr="")

    return run


def _tool(name: str) -> str | None:
    return "/usr/bin/pdftotext" if name == "pdftotext" else None


def test_a_pdf_is_known_by_its_first_bytes() -> None:
    assert pdf.is_pdf(b"%PDF-1.4\n...") and pdf.is_pdf(b"\n  %PDF-1.2")
    assert not pdf.is_pdf(b"<html>%PDF-</html>")
    assert pdf.stored_raw("%PDF-1.2\n7 0 obj") and not pdf.stored_raw("A paper")


def test_read_gives_title_and_text_in_reading_order() -> None:
    text = "\n".join(LINES) + "\n\n" + "Finger tables route lookups. " * 20
    ex = pdf.read(PAPER, b"%PDF-1.4", _fake_run(text), _tool)
    assert ex.title == TITLE
    assert "finger table" in ex.text and "%PDF" not in ex.text


def test_no_reader_or_no_text_is_short_never_noise() -> None:
    with pytest.raises(ReadError) as no_tool:
        pdf.read(PAPER, b"%PDF-1.4", _fake_run("x"), lambda n: None)
    assert no_tool.value.reason == "short" and "poppler" in str(no_tool.value)
    with pytest.raises(ReadError) as scanned:
        pdf.read(PAPER, b"%PDF-1.4", _fake_run("  \n"), _tool)
    assert scanned.value.reason == "short"

    def broken(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.CalledProcessError(1, cmd)

    assert pdf.text_of(b"%PDF-1.4", broken, _tool) == ""


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="needs poppler")
def test_a_real_pdf_is_read_with_pdftotext() -> None:
    ex = pdf.read(PAPER, _paper())
    assert ex.title == TITLE
    assert "finger table" in ex.text and "Stabilization" in ex.text


def _site() -> dict[str, object]:
    return {
        "host": "pdos.example.edu",
        "url": f"{H}/",
        "seeds": [PAPER],
        "whole": True,
        "home": False,
        "bookmarks": 0,
    }


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="needs poppler")
def test_the_crawl_stores_a_paper_as_text_and_rereads_raw_copies(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            PAPER: _paper(),
        }
    )
    crawl.crawl(paths, _site(), max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "pdos.example.edu", create=False) as con:
        page = store.page(con, PAPER)
        assert page is not None and page["status"] == "ok"
        assert page["title"] == TITLE and "finger table" in page["text"]
        # a copy stored before this reader: the file's raw bytes
        con.execute(
            "UPDATE pages SET text=?, title='' WHERE url=?",
            ("%PDF-1.2\n7 0 obj\n<<>>\nstream\nx\x9c" * 100, PAPER),
        )
        # the doctor's audit lists it whatever its length
        (row,) = unread.pages(con)
        assert row["url"] == PAPER and row["cause"] == "pdf" and row["chars"] > 400
        assert pdf.requeue_raw(con, "2026-12-13") == 1
        con.execute("DELETE FROM queue")
        assert pdf.requeue_raw(con, "2026-12-14") == 0  # once per index
        con.execute("DELETE FROM meta WHERE key=?", (pdf.RAW_META,))
        store.set_meta(con, "seeded", "2026-12-01")
    # the next run reads it again as text
    crawl.crawl(paths, _site(), max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "pdos.example.edu", create=False) as con:
        page = store.page(con, PAPER)
        assert page is not None and "finger table" in page["text"]
        assert not pdf.stored_raw(page["text"])


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="needs poppler")
def test_goal_crawl_reads_a_paper_and_refetches_a_raw_copy(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_crawl_goal as goalcrawl
    from workgraph.agents.study.siteindex_http import Got

    asked: list[tuple[str, str]] = []

    def cond(url: str, etag: str, modified: str) -> Got:
        asked.append((etag, modified))
        return Got(_paper(), '"v2"', "")

    paths = HubPaths(tmp_path)
    with store.connect(paths, "pdos.example.edu") as con:
        raw = "%PDF-1.2\n7 0 obj\nstream\nx\x9c" * 50
        store.save_page(
            con,
            {"url": PAPER, "title": "", "text": raw, "status": "ok", "etag": '"v1"'},
        )
        ex, tag, _ = goalcrawl.read_cond(con, PAPER, cond)
    assert asked == [("", "")]  # no "only if changed": the file is sent again
    assert ex is not None and ex.title == TITLE and "finger table" in ex.text
    assert tag == '"v2"'
