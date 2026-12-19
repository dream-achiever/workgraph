# SPDX-License-Identifier: Apache-2.0
"""Sign-in advice (siteindex_signin_advice): is a website worth a login for
your goal, for any site you ask about and, every day, for the sign-in queue
and the sites your browsers are signed in to.

Before: nothing answered it. You had to ask an agent whether to sign in to
ABBYY's OCR site (2026-12-19); a product site in the queue kept asking for a
sign-in that unlocks nothing to study."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import time
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_site_advise, cookies
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_review as review
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_signin_advice as advice
from workgraph.agents.study import siteindex_signin_queue as squeue
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 19)
VENDOR = (
    "<html><head><title>Acme | The Intelligent Automation Company</title></head>"
    "<body><main>Request a demo. Contact sales. Start your free trial. Pricing."
    " Get a quote.</main></body></html>"
)
COURSES = (
    "<html><head><title>Learnly: System Design Interview Courses</title></head>"
    "<body><main>Pricing. Start your free trial. Request a demo. Plans and pricing"
    "</main></body></html>"
)
BLOG = (
    "<html><head><title>Ana's notes</title></head><body><main>KV cache, batching"
    " and speculative decoding explained.</main></body></html>"
)
WALLED = "walled.example.com"
OPEN = "open.example.com"
SHOP = "vend.example.com"


class FakeJudge:
    def __init__(self, verdict: str, why: str = "") -> None:
        self.verdict, self.why_not, self.calls = verdict, why, 0

    def fit(
        self,
        url: str,
        title: str,
        text: str,
        kind: str = "page",
        meaning_only: bool = False,
    ) -> dict[str, Any]:
        self.calls += 1
        assert meaning_only  # a home page word is never enough
        return {"verdict": self.verdict, "goal": "offer/inference", "words": 0.1}


def _index(paths: HubPaths, host: str, walls: int, ok: int = 0) -> None:
    with store.connect(paths, host) as con:
        for i in range(walls):
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, 'signin')",
                (f"https://{host}/w{i}",),
            )
        for i in range(ok):
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, 'ok')",
                (f"https://{host}/p{i}",),
            )
        store.set_meta(con, "signin", {"state": "public", "login": True})


def _fetch(pages: dict[str, str]) -> Any:
    def fetch(url: str) -> bytes:
        host = url.split("/")[2]
        if host not in pages:
            raise OSError("unreachable")
        return pages[host].encode()

    return fetch


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def _adv(
    paths: HubPaths,
    pages: dict[str, str] | None = None,
    *,
    sites: Sequence[str] = (),
    judge: Any = None,
    signed: AbstractSet[str] = frozenset(),
    titles: dict[str, list[str]] | None = None,
) -> advice.Advisor:
    return advice.Advisor(
        paths,
        sites=[{"host": h, "url": f"https://{h}/"} for h in sites],
        fetch=_fetch(pages or {}),
        judge=judge,
        home=paths.home,
        is_signed=lambda h: h in signed,
        titles=titles or {},
    )


# ---------------------------------------------------------------- host names
@pytest.mark.parametrize(
    "text, want",
    [
        ("ABBYY.com", "abbyy.com"),
        ("https://www.abbyy.com/en/", "abbyy.com"),
        ("www.abbyy.com", "abbyy.com"),
        ("  ", ""),
    ],
)
def test_host_of_takes_any_address(text: str, want: str) -> None:
    assert advice.host_of(text) == want


@pytest.mark.parametrize(
    "host, want",
    [
        (".accounts.google.com", "google.com"),
        ("www.bbc.co.uk", "bbc.co.uk"),
        ("leetcode.com", "leetcode.com"),
    ],
)
def test_site_of_keeps_the_registrable_part(host: str, want: str) -> None:
    assert advice.site_of(host) == want


# ------------------------------------------------------------ core: new sites
def test_a_product_and_sales_site_is_not_worth_a_login(paths: HubPaths) -> None:
    judge = FakeJudge("keep")
    row = _adv(paths, {"acme.com": VENDOR}, judge=judge).advise("https://www.acme.com/")
    assert row["host"] == "acme.com"
    assert (row["verdict"], row["via"]) == (advice.OFF, "sales")
    assert "product and sales site" in row["why"]
    assert judge.calls == 0  # decided before any model
    assert advice.command(row) == "workgraph agents study site signin --skip acme.com"
    assert advice.answer(row).startswith("No, don't sign in")


def test_a_course_platform_that_sells_is_not_a_vendor(paths: HubPaths) -> None:
    row = _adv(paths, {"learnly.io": COURSES}, judge=FakeJudge("keep")).advise(
        "learnly.io"
    )
    assert row["verdict"] == advice.ADD  # title names what it teaches
    assert advice.command(row) == "workgraph agents study sites add https://learnly.io/"


def test_goal_words_beyond_the_review_list_save_a_title(paths: HubPaths) -> None:
    page = VENDOR.replace(
        "The Intelligent Automation Company", "Observability for the agentic era"
    )
    row = _adv(paths, {"grafana.example": page}, judge=FakeJudge("keep")).advise(
        "grafana.example"
    )
    assert row["via"] != "sales"


def test_a_goal_site_not_indexed_yet_is_worth_adding(paths: HubPaths) -> None:
    row = _adv(paths, {"ana.dev": BLOG}, judge=FakeJudge("keep")).advise("ana.dev")
    assert row["verdict"] == advice.ADD and "offer/inference" in row["why"]


def test_far_from_every_goal_is_off_goal_by_meaning(paths: HubPaths) -> None:
    row = _adv(paths, {"ana.dev": BLOG}, judge=FakeJudge("off-goal")).advise("ana.dev")
    assert (row["verdict"], row["via"]) == (advice.OFF, "goal")


def test_no_model_now_waits_for_the_next_day(paths: HubPaths) -> None:
    row = _adv(
        paths,
        {"ana.dev": BLOG},
        judge=FakeJudge("goal-check", "outside the model hours"),
    ).advise("ana.dev")
    assert row["verdict"] == advice.CHECK and "outside the model hours" in row["why"]


def test_no_goals_is_check_not_a_guess(paths: HubPaths) -> None:
    row = _adv(paths, {"ana.dev": BLOG}, judge=None).advise("ana.dev")
    assert row["verdict"] == advice.CHECK and "no study goals" in row["why"]


def test_an_unreachable_home_page_is_check(paths: HubPaths) -> None:
    row = _adv(paths, {}, judge=FakeJudge("keep")).advise("gone.example")
    assert (row["verdict"], row["via"]) == (advice.CHECK, "fetch")


def test_a_company_with_an_engineering_blog_needs_no_login(paths: HubPaths) -> None:
    row = _adv(paths, {}).advise("uber.com")
    assert row["verdict"] == advice.PUBLIC and "/blog/engineering" in row["why"]


def test_review_rules_flag_from_the_home_title(paths: HubPaths) -> None:
    page = "<title>Cheap flights and hotels</title><main>Book now</main>"
    row = _adv(paths, {"trips.example": page}, judge=FakeJudge("keep")).advise(
        "trips.example"
    )
    assert (row["verdict"], row["via"]) == (advice.OFF, "rules")


def test_your_own_skip_and_the_review_log_win(paths: HubPaths) -> None:
    signin.choose(paths, "skipped.example", "skip")
    review.auto_remove(paths, {"offtopic": [(0, {"host": "gone.example"}, [])]})
    review.removed(paths)
    adv = _adv(paths, {})
    assert adv.advise("skipped.example")["via"] == "choice"
    got = adv.advise("gone.example")
    # skipped by the review = a skip choice plus the log's reason
    assert got["verdict"] == advice.OFF and "Not about software" in got["why"]


# ------------------------------------------------------- core: indexed sites
def test_indexed_sites_follow_the_index(paths: HubPaths) -> None:
    _index(paths, WALLED, walls=4)
    _index(paths, OPEN, walls=0, ok=5)
    adv = _adv(
        paths,
        {OPEN: VENDOR},
        sites=[WALLED, OPEN, "mine.example"],
        signed={"mine.example"},
    )
    walled = adv.advise(WALLED)
    assert walled["verdict"] == advice.SIGN_IN and "4 pages" in walled["why"]
    assert advice.command(walled).endswith(f"signin --auto {WALLED}")
    # read pages say it is a real site even when its home page sells
    assert adv.advise(OPEN)["verdict"] == advice.PUBLIC
    assert adv.advise("mine.example")["verdict"] == advice.SIGNED


def test_an_indexed_product_site_with_nothing_read_is_off_goal(paths: HubPaths) -> None:
    _index(paths, SHOP, walls=0, ok=0)
    row = _adv(paths, {SHOP: VENDOR}, sites=[SHOP]).advise(SHOP)
    assert (row["verdict"], row["via"]) == (advice.OFF, "sales")


# ------------------------------------------------------------------ daily run
def _cfg(remove: bool) -> Any:
    return argparse.Namespace(site_review_remove=remove, site_signin_advice=True)


def _daily(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    remove: bool,
    queue: list[str],
    signed: set[str],
    pages: dict[str, str],
    judge: Any = None,
    today: dt.date = DAY,
    **kw: Any,
) -> dict[str, Any]:
    monkeypatch.setattr(squeue, "queue", lambda p: [{"host": h} for h in queue])
    adv = _adv(paths, pages, sites=queue, judge=judge)
    return advice.daily(paths, _cfg(remove), today, advisor=adv, signed=signed, **kw)


def test_daily_removes_an_off_goal_queue_site_when_auto_remove_is_on(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _index(paths, SHOP, walls=0)
    _index(paths, WALLED, walls=4)
    got = _daily(
        paths, monkeypatch, True, [SHOP, WALLED], set(), {SHOP: VENDOR, WALLED: BLOG}
    )
    assert got["removed"] == [SHOP]
    assert signin.choices(paths)[SHOP] == "skip"
    assert review.removed(paths)[SHOP]["why"] == advice.ADVICE_KEY
    saved = advice.load(paths)["hosts"]
    assert saved[SHOP]["removed"] and saved[WALLED]["verdict"] == advice.SIGN_IN
    md = (store.root(paths) / advice.REPORT).read_text()
    assert "removed automatically" in md and WALLED in md


def test_daily_only_reports_when_auto_remove_is_off(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _index(paths, SHOP, walls=0)
    got = _daily(paths, monkeypatch, False, [SHOP], set(), {SHOP: VENDOR})
    assert got["removed"] == [] and SHOP not in signin.choices(paths)
    assert advice.load(paths)["hosts"][SHOP]["verdict"] == advice.OFF


def test_meaning_alone_never_removes_a_queue_site(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a queue site the index has not read: the judge sees it as a new site
    monkeypatch.setattr(squeue, "queue", lambda p: [{"host": "ana.dev"}])
    adv = _adv(paths, {"ana.dev": BLOG}, judge=FakeJudge("off-goal"))
    got = advice.daily(paths, _cfg(True), DAY, advisor=adv, signed=set())
    assert got["removed"] == [] and "ana.dev" not in signin.choices(paths)


def test_daily_judges_once_then_again_when_due(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = {"acme.com": VENDOR}
    j = FakeJudge("goal-check", "outside the model hours")
    first = _daily(paths, monkeypatch, False, [], {"acme.com", "ana.dev"}, pages, j)
    assert first["judged"] == 2
    assert (
        _daily(paths, monkeypatch, False, [], {"acme.com", "ana.dev"}, pages, j)[
            "judged"
        ]
        == 0
    )
    # next day: only the undecided one; 30 days on: both
    nxt = _daily(
        paths,
        monkeypatch,
        False,
        [],
        {"acme.com", "ana.dev"},
        pages,
        j,
        today=DAY + dt.timedelta(days=1),
    )
    assert nxt["judged"] == 1
    late = _daily(
        paths,
        monkeypatch,
        False,
        [],
        {"acme.com", "ana.dev"},
        pages,
        j,
        today=DAY + dt.timedelta(days=advice.FRESH_DAYS + 1),
    )
    assert late["judged"] == 2


def test_daily_keeps_to_its_limit_and_deadline(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = {f"s{i}.example" for i in range(5)}
    got = _daily(paths, monkeypatch, False, [], hosts, {}, per_run=2)
    assert (got["judged"], got["stopped"]) == (2, "per-run limit")
    got = _daily(
        paths, monkeypatch, False, [], {"x.example"}, {}, deadline=time.monotonic() - 1
    )
    assert (got["judged"], got["stopped"]) == (0, "time")


def test_daily_drops_sites_that_left_but_keeps_asked_ones(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _daily(paths, monkeypatch, False, [], {"old.example"}, {})
    data = advice.load(paths)
    data["hosts"]["asked.example"] = {
        "host": "asked.example",
        "verdict": advice.OFF,
        "why": "x",
        "via": "sales",
        "asked": True,
        "day": DAY.isoformat(),
    }
    advice.save(paths, data)
    _daily(paths, monkeypatch, False, [], set(), {})
    assert set(advice.load(paths)["hosts"]) == {"asked.example"}


def test_report_lists_no_personal_site_as_dont_sign_in(paths: HubPaths) -> None:
    rows = {
        "bank.example": {
            "host": "bank.example",
            "verdict": advice.OFF,
            "why": "far",
            "via": "goal",
            "signed": True,
        },
        "ana.dev": {
            "host": "ana.dev",
            "verdict": advice.ADD,
            "why": "fits",
            "via": "goal",
            "signed": True,
            "url": "https://ana.dev/",
        },
        "acme.com": {
            "host": "acme.com",
            "verdict": advice.OFF,
            "why": "sales site",
            "via": "sales",
            "asked": True,
        },
    }
    md = advice.report({"day": DAY.isoformat(), "hosts": rows})
    assert "bank.example" not in md and "1 sites you are signed in to" in md
    assert "ana.dev" in md and "sites add https://ana.dev/" in md
    assert "acme.com" in md and "signin --skip acme.com" in md


# --------------------------------------------------- signed-in sites, cookies
def _cookie_db(folder: Path, rows: list[tuple[str, str, int]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    db = folder / "Cookies"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE cookies (host_key TEXT, name TEXT, expires_utc INT,"
        " encrypted_value BLOB, value TEXT, last_access_utc INT)"
    )
    con.executemany(
        "INSERT INTO cookies (host_key, name, expires_utc) VALUES (?,?,?)", rows
    )
    con.commit()
    con.close()
    return db


def _history(folder: Path, urls: list[str]) -> None:
    con = sqlite3.connect(folder / "History")
    con.execute("CREATE TABLE urls (url TEXT)")
    con.executemany("INSERT INTO urls VALUES (?)", [(u,) for u in urls])
    con.commit()
    con.close()


def test_signed_hosts_are_sites_you_opened_with_a_session_cookie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    future = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US + 10**12
    past = 1
    prof = tmp_path / "Default"
    db = _cookie_db(
        prof,
        [
            (".leetcode.com", "LEETCODE_SESSION", future),
            (".adnetwork.example", "uid", future),  # never opened: an ad network
            ("www.expired.example", "sessionid", past),
            (".shop.example", "csrftoken", future),  # not a session
            (".accounts.google.com", "SID", future),
        ],
    )
    _history(
        prof,
        [
            "https://leetcode.com/problems/x",
            "https://expired.example/",
            "https://shop.example/",
            "https://mail.google.com/",
        ],
    )
    monkeypatch.setattr(cookies, "stores", lambda home, profile="": [("Chrome", db)])
    assert advice.signed_hosts(tmp_path) == {"leetcode.com", "google.com"}


def test_a_profile_without_history_gives_no_signed_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    future = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US + 10**12
    db = _cookie_db(tmp_path / "P" / "Network", [(".x.example", "session", future)])
    monkeypatch.setattr(cookies, "stores", lambda home, profile="": [("Chrome", db)])
    assert advice.signed_hosts(tmp_path) == set()


# ---------------------------------------------------------- job and CLI
def test_job_runs_the_advice_only_when_switched_on(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(run, "run", lambda *a, **k: {"stopped": "done"})
    monkeypatch.setattr(run, "review_step", lambda p, log: {})
    monkeypatch.setattr(run, "doctor_step", lambda *a, **k: {})
    monkeypatch.setattr(run, "remind", lambda *a, **k: 0)
    monkeypatch.setattr(run, "_left", lambda: None)
    monkeypatch.setattr(
        advice, "daily", lambda *a, **k: calls.append("advice") or {"judged": 0}
    )
    cfg = cfgmod.StudyConfig()
    cfg.site_doctor = False
    out = run.job(paths, True, cfg=cfg, today=DAY, signin_step=lambda *a: {})
    assert calls == ["advice"] and out["advice"] == {"judged": 0}
    cfg.site_signin_advice = False
    out = run.job(paths, True, cfg=cfg, today=DAY, signin_step=lambda *a: {})
    assert calls == ["advice"] and "advice" not in out


def test_advice_step_waits_when_the_run_is_short(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run, "_left", lambda: 60.0)
    monkeypatch.setattr(advice, "daily", lambda *a, **k: pytest.fail("ran"))
    assert run.advice_step(paths, _cfg(False), DAY) == {"stopped": "time"}


def test_advice_step_never_fails_the_job(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(run, "_left", lambda: None)
    monkeypatch.setattr(advice, "daily", boom)
    assert "disk" in run.advice_step(paths, _cfg(False), DAY)["error"]


def test_config_switch_defaults_on_and_round_trips(paths: HubPaths) -> None:
    cfg = cfgmod.load(paths)
    assert cfg.site_signin_advice is True
    cfg.site_signin_advice = False
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).site_signin_advice is False


def test_cli_answers_a_site_you_ask_about(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    real = advice.Advisor

    def made(p: HubPaths, **k: Any) -> advice.Advisor:
        return real(
            p,
            sites=[],
            fetch=_fetch({"acme.com": VENDOR}),
            judge=None,
            home=p.home,
            is_signed=lambda h: False,
            titles={},
        )

    monkeypatch.setattr(advice, "Advisor", made)
    args = argparse.Namespace(hosts=["https://acme.com/"], now=False, json=False)
    assert cli_site_advise.run(args, paths, cfgmod.load(paths)) == 0
    out = capsys.readouterr().out
    assert "acme.com: No, don't sign in" in out
    assert "next: workgraph agents study site signin --skip acme.com" in out
    saved = advice.load(paths)["hosts"]["acme.com"]
    assert saved["asked"] is True
    args = argparse.Namespace(hosts=[], now=False, json=False)
    cli_site_advise.run(args, paths, cfgmod.load(paths))
    assert "acme.com" in capsys.readouterr().out


def test_cli_says_when_there_is_no_advice_yet(paths: HubPaths, capsys: Any) -> None:
    args = argparse.Namespace(hosts=[], now=False, json=False)
    cli_site_advise.run(args, paths, cfgmod.load(paths))
    assert "no sign-in advice yet" in capsys.readouterr().out


def test_saved_file_is_json_with_a_report_beside_it(paths: HubPaths) -> None:
    advice.save(paths, {"day": DAY.isoformat(), "hosts": {}})
    assert json.loads(advice.path_of(paths).read_text())["hosts"] == {}
    assert (store.root(paths) / advice.REPORT).is_file()


def test_home_page_closes_an_http_error_it_swallows() -> None:
    # 2026-12-19: every 403 home page left its response open (ResourceWarning)
    import io
    import urllib.error

    from workgraph.agents.study import siteindex_signin_advice as adv

    body = io.BytesIO(b"forbidden")
    err = urllib.error.HTTPError("https://x.example/", 403, "Forbidden", {}, body)  # type: ignore[arg-type]

    def fetch(url: str) -> bytes:
        raise err

    assert adv.home_page("x.example", fetch) == ("", "", "")
    assert body.closed
