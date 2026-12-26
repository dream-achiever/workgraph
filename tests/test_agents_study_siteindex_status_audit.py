# SPDX-License-Identifier: Apache-2.0
"""``site status`` shows what the audits found; Chrome's net-error page is
never stored as a page (2026-12-15)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex_render import FakeCdp, _renderer
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_audit as audit
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_pageaudit as pageaudit
from workgraph.agents.study import siteindex_refresh as refresh
from workgraph.agents.study import siteindex_status_audit as sa

CHROME_ERROR_TEXT = (
    "praxistao.com\n\n# \n This site can\u2019t be reached\n\npraxistao.com took too "
    "long to respond.\n\nTry:\n\nChecking the connection\n\nERR_TIMED_OUT\n\n Reload"
)
DAY = dt.date(2026, 12, 15)


# ------------------------------------------------ Chrome's net-error page
class ErrorTab(FakeCdp):
    """A tab Chrome could not load: location is chrome-error://chromewebdata/."""

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        from workgraph.agents.study import siteindex_render as render

        if params["expression"] == render.READY_JS:
            return {
                "result": {
                    "value": json.dumps(
                        ["complete", "chrome-error://chromewebdata/", 900]
                    )
                }
            }
        return super().call(tab, method, params)


def test_render_refuses_chrome_error_page_and_closes_tab(tmp_path: Path) -> None:
    drv = ErrorTab(page=f"<html><body>{CHROME_ERROR_TEXT}</body></html>")
    with pytest.raises(OSError, match="Chrome error page"):
        _renderer(tmp_path, drv).render("https://praxistao.com/interview")
    assert drv.closed == ["T1"]


def test_wrap_falls_back_to_plain_download_on_chrome_error(tmp_path: Path) -> None:
    drv = ErrorTab(page=f"<html><body>{CHROME_ERROR_TEXT}</body></html>")
    r = _renderer(tmp_path, drv)
    got = r.wrap({"host": "www.udemy.com"}, lambda u: b"<html>plain</html>")(
        "https://www.udemy.com/course/x/"
    )
    assert got == b"<html>plain</html>"


def test_error_page_sees_stored_chrome_error_but_not_an_article() -> None:
    assert pageaudit.error_page("praxistao.com", CHROME_ERROR_TEXT)
    # an article about the error is long: it stays a page
    article = "How to fix it. " + CHROME_ERROR_TEXT + " Step one ... " * 300
    assert not pageaudit.error_page("dns_probe_finished_nxdomain Error", article)
    assert not pageaudit.error_page("Consistent hashing", "Keys sit on a ring.")
    assert pageaudit.error_page("404 Page Not Found")  # title rule unchanged
    issues = pageaudit.issues_of(
        "https://praxistao.com/interview", "praxistao.com", CHROME_ERROR_TEXT, True
    )
    assert "error" in issues and "thin" not in issues


def test_refresh_never_keeps_a_stored_chrome_error_copy() -> None:
    q = {"via": refresh.VIA}
    bad = {"status": "ok", "title": "hamel.dev", "text": CHROME_ERROR_TEXT}
    good = {"status": "ok", "title": "Pods", "text": "Sharing processes " * 50}
    assert not refresh.keeps_copy(q, bad)  # type: ignore[arg-type]
    assert refresh.keeps_copy(q, good)  # type: ignore[arg-type]


# ------------------------------------------------ the audit block in status
def _write(p: Path, data: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data), encoding="utf-8")


def _doctor_files(paths: HubPaths) -> None:
    d = doctor.folder(paths)
    _write(
        d / "state.json",
        {
            "day": DAY.isoformat(),
            "stuck": ["a.com", "b.org"],
            "pushed": {"a.com": "2026-12-15"},
            "unread_before": 3,
        },
    )
    _write(
        d / "page_audit.json",
        {
            "day": DAY.isoformat(),
            "pages": 90,
            "unread": 10,
            "sites": 2,
            "audited": 2,
            "fixed": {"boiler": 4},
            "queued": {"thin": 2},
            "waiting": 5,
            "healed": 1,
            "complete": {"a.com": {"indexed": 40, "pct": 80.0, "unread": 10}},
            "hosts": {
                "a.com": {
                    "pages": 40,
                    "fixed": {"boiler": 4},
                    "queued": {"thin": 2},
                    "wrong": [
                        {
                            "url": "https://a.com/x",
                            "issue": "thin",
                            "chars": 30,
                            "tries": 3,
                        }
                    ],
                }
            },
            "unexplained": [{"url": "https://a.com/y"}],
        },
    )
    _write(
        d / "unread.json",
        {
            "day": DAY.isoformat(),
            "hosts": {
                "a.com": [
                    {
                        "url": "https://a.com/z",
                        "chars": 12,
                        "cause": "script",
                        "matters": "your bookmark",
                    }
                ]
            },
        },
    )


def test_no_audit_yet_says_how_to_run_one(tmp_path: Path) -> None:
    got = sa.load(HubPaths(tmp_path), DAY)
    text = "\n".join(sa.lines(got))
    assert "audit: none yet" in text and "site doctor" in text


def test_lines_sum_up_every_audit(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _doctor_files(paths)
    text = "\n".join(sa.lines(sa.load(paths, DAY)))
    assert "site doctor 2026-12-15;" in text and "not run today" not in text
    assert "90 audited on 2 of 2 sites; 90.0% of known goal pages indexed" in text
    assert "fixed by the audit: boiler 4; read again: thin 2 (+5 waiting)" in text
    assert "still wrong after 3 re-reads: 1 (thin 1)" in text
    assert "no fault kind explains yet: 1" in text
    assert "read as almost nothing: 1 (before: 3) on 1 sites: script 1" in text
    assert "failures that do not heal: 2 sites: a.com, b.org" in text
    assert "no random page marked yet" in text
    later = "\n".join(sa.lines(sa.load(paths, DAY + dt.timedelta(days=1))))
    assert "not run today yet" in later  # a stale report says so


def test_host_lines_for_one_site(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _doctor_files(paths)
    got = sa.load(paths, DAY)
    text = "\n".join(sa.host_lines(got, "a.com"))
    assert (
        "audit of a.com" in text
        and "80.0% of its goal pages indexed (10 to read)" in text
    )
    assert "still wrong after 3 re-reads: https://a.com/x (thin, 30 chars)" in text
    assert (
        "read as almost nothing: https://a.com/z (12 chars, script; your bookmark)"
        in text
    )
    assert "queued again on 2026-12-15" in text
    other = "\n".join(sa.host_lines(got, "c.net"))
    assert "still wrong" not in other and "random audit" in other


def test_random_audit_marks_and_todays_picks(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _write(
        audit.day_path(paths, DAY),
        {
            "day": DAY.isoformat(),
            "pages": [
                {"host": "a.com", "url": "https://a.com/1"},
                {"host": "a.com", "url": "https://a.com/2"},
            ],
        },
    )
    audit.record(paths, {"url": "https://a.com/1", "title": "t"}, True)
    got = sa.load(paths, DAY)
    line = sa._random_line(got)
    assert "1 random pages marked on 1 site, 1 useful" in line
    assert "1 picked for today wait for your mark" in line


def test_status_prints_audit_and_no_audit_hides_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cli_site

    paths = HubPaths(tmp_path)
    _doctor_files(paths)
    cli_site._status_audit(paths, [])
    assert "failures that do not heal: 2 sites" in capsys.readouterr().out
    cli_site._status_audit(paths, ["a.com"])
    assert "audit of a.com" in capsys.readouterr().out
    monkeypatch.setattr(sa, "load", lambda p: (_ for _ in ()).throw(ValueError("bad")))
    cli_site._status_audit(paths, [])  # never fails status
    assert "audit: not available (ValueError: bad)" in capsys.readouterr().out
    ns = argparse.Namespace(no_audit=True)
    assert ns.no_audit  # the flag the parser adds (default off)


def test_doctor_random_picks_need_goals_and_never_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_frontier as frontier

    paths, said = HubPaths(tmp_path), []
    monkeypatch.setattr(frontier, "for_run", lambda p, c: [])
    assert doctor.random_picks(paths, None, DAY, said.append) == 0
    monkeypatch.setattr(frontier, "for_run", lambda p, c: ["goal"])
    monkeypatch.setattr(audit, "pick", lambda p, g, d: {"pages": [{"url": "u"}] * 3})
    assert doctor.random_picks(paths, None, DAY, said.append) == 3
    assert "3 random pages wait for your mark" in said[-1]

    def boom(*a: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(audit, "pick", boom)
    assert doctor.random_picks(paths, None, DAY, said.append) == 0
    assert "random audit not picked (OSError: disk)" in said[-1]


def test_stored_chrome_error_pages_are_read_again_once(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_render as render
    from workgraph.agents.study import siteindex_store as store

    paths = HubPaths(tmp_path)
    with store.connect(paths, "praxistao.com") as con:
        store.save_page(
            con,
            {
                "url": "https://praxistao.com/interview",
                "title": "praxistao.com",
                "text": CHROME_ERROR_TEXT,
                "status": "ok",
                "fetched": "2026-12-13",
            },
        )
        store.save_page(  # an article naming the error stays
            con,
            {
                "url": "https://praxistao.com/dns",
                "title": "DNS errors",
                "text": "ERR_NAME_NOT_RESOLVED means the name did not resolve.",
                "status": "ok",
                "fetched": "2026-12-13",
            },
        )
        assert render.requeue_chrome_errors(con, "2026-12-15") == 1
        (url,) = [r[0] for r in con.execute("SELECT url FROM queue")]
        assert url == "https://praxistao.com/interview"
        assert render.requeue_chrome_errors(con, "2026-12-16") == 0  # once per index


def test_audit_line_counts_only_sites_still_indexed(tmp_path: Path) -> None:
    """A resumed audit kept hosts that left the index in ``done``, so status
    read "audited on 487 of 485 sites" (2026-12-26)."""
    from workgraph.agents.study.siteindex import store

    paths = HubPaths(tmp_path)
    for h in ("a.com", "b.org"):
        with store.connect(paths, h):
            pass
    _write(
        doctor.folder(paths) / "page_audit.json",
        {
            "day": DAY.isoformat(),
            "pages": 90,
            "unread": 10,
            "sites": 2,
            "audited": 3,
            "done": ["a.com", "gone.net", "b.org"],
            "failed": [],
            "complete": {
                "a.com": {"indexed": 40, "pct": 80.0, "unread": 10},
                "gone.net": {"indexed": 5, "pct": 50.0, "unread": 5},
            },
        },
    )
    got = sa.load(paths, DAY)
    assert got["pages"]["audited"] == 2 and got["pages"]["sites"] == 2
    text = "\n".join(sa.lines(got))
    assert "audited on 2 of 2 sites" in text and "1 sites complete" in text
    # an old summary without ``done`` stays as it was
    old = {"audited": 3, "sites": 2}
    assert pageaudit.current(old, ["a.com"]) is old
    # a failed site is in ``done`` but not audited
    fail = {"done": ["a.com", "b.org"], "failed": ["b.org (DatabaseError: x)"]}
    assert pageaudit.current(fail, ["a.com", "b.org"])["audited"] == 1
