# SPDX-License-Identifier: Apache-2.0
"""One-click fill of application forms (ADR-0107): lead match, answers from
the real labels of each ATS form shape, the CORS/token rules, the résumé
endpoint's folder jail, and mark-applied through the helper window.

The page script (``fill.js``) runs in a real headless Chrome against saved,
anonymised form fixtures (``tests/fixtures/autofill``); those tests skip on a
machine without Chrome."""

# ruff: noqa: RUF001  (the en dashes are the real option text of Ashby forms)
from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from workgraph import clock
from workgraph.agents import HubPaths
from workgraph.agents.career import pipeline
from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import autofill, board, resumes, runner, serve
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import tailor as tailormod
from workgraph.agents.career.leads.applylink import links_path
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import write_obj

FIXTURES = Path(__file__).parent / "fixtures" / "autofill"
GH = "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=1234567"
LEVER = "https://jobs.lever.co/acme/0b5ce4e0-c0ff-4875-8a70-3380b1570c06/apply"
ASHBY = "https://jobs.ashbyhq.com/acme/54807946-7328-4e6f-9d43-3243ac9b0d04/application"
EMPLOYER = "https://careers.acme.example/jobs/42"
PDF = b"%PDF-1.4\n% tailored test resume\n"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _lead(i: str, title: str = "Senior Backend Engineer") -> Lead:
    return Lead(
        source="t",
        label="Test board",
        url=f"https://board.example/j/{i}",
        title=title,
        company="Acme",
        text="Java Kafka remote",
        id=i,
        night="fit",
        location="Worldwide",
    )


@pytest.fixture
def seeded(paths: HubPaths, tmp_path: Path) -> lcfg.LeadsConfig:
    base = tmp_path / "general.md"
    base.write_text(
        "Jane Roe\nJava Python Kafka Redis AWS Kubernetes\n", encoding="utf-8"
    )
    cfg = lcfg.LeadsConfig(
        tz="Asia/Kolkata", resumes=[resumes.Resume("general", str(base))]
    )
    cfg.autofill = True
    lcfg.save(paths, cfg)
    leads = [_lead("gh1"), _lead("lv1"), _lead("ab1"), _lead("em1"), _lead("other")]
    write_obj(
        runner.day_path(paths, clock.today()),
        {
            "day": clock.today().isoformat(),
            "generated": "x",
            "new_ids": [x.id for x in leads],
            "leads": [x.to_json() for x in leads],
        },
    )
    write_obj(
        links_path(paths),
        {
            "gh1": {"url": GH, "kind": "greenhouse", "how": "t", "slug": "acme",
                    "job": "1234567"},
            "lv1": {"url": LEVER, "kind": "lever", "how": "t", "slug": "acme",
                    "job": "0b5ce4e0-c0ff-4875-8a70-3380b1570c06"},
            "ab1": {"url": ASHBY, "kind": "ashby", "how": "t", "slug": "acme",
                    "job": "54807946-7328-4e6f-9d43-3243ac9b0d04"},
            "em1": {"url": EMPLOYER, "kind": "employer", "how": "t"},
            "other": {"url": "https://himalayas.app/jobs/x", "kind": "board",
                      "how": "t"},
        },
    )  # fmt: skip
    out = lcfg.tailored_dir(paths, cfg)
    (out / "acme").mkdir(parents=True)
    (out / "acme" / "Jane Roe - Backend.pdf").write_bytes(PDF)
    write_obj(
        out / tailormod.INDEX,
        {"acme/Jane Roe - Backend.pdf": {"leads": ["gh1", "lv1", "ab1", "em1"]}},
    )
    write_obj(
        profmod.profile_path(paths),
        {
            "name": "Jane Roe",
            "email": "jane@example.com",
            "phone": "+91 90000 00000",
            "location": "Bengaluru, India",
            "country": "India",
            "linkedin": "https://linkedin.com/in/janeroe",
            "github": "https://github.com/janeroe",
            "current_company": "Example Corp",
            "rate": "45",
            "authorized": "India",
        },
    )
    return cfg


# ---------------------------------------------------------------- matching


def test_page_url_finds_its_lead_by_job_id_or_address(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    gh_page = "https://job-boards.greenhouse.io/acme/jobs/1234567?gh_src=x"
    hit = autofill.match(paths, gh_page)
    assert hit is not None and hit.lead_id == "gh1"
    employer_embed = "https://www.acme.example/careers?gh_jid=1234567"
    assert autofill.match(paths, employer_embed).lead_id == "gh1"  # type: ignore[union-attr]
    lever_desc = LEVER.removesuffix("/apply")
    assert autofill.match(paths, lever_desc).lead_id == "lv1"  # type: ignore[union-attr]
    lever_thanks = LEVER.replace("/apply", "/thanks")
    assert autofill.match(paths, lever_thanks).lead_id == "lv1"  # type: ignore[union-attr]
    assert autofill.match(paths, ASHBY).lead_id == "ab1"  # type: ignore[union-attr]
    assert autofill.match(paths, EMPLOYER + "/").lead_id == "em1"  # type: ignore[union-attr]
    assert autofill.match(paths, "https://elsewhere.example/apply") is None
    assert autofill.match(paths, "javascript:alert(1)") is None


def test_allowed_origins_are_the_ats_hosts_and_known_employers(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    got = autofill.allowed_origins(paths)
    for host in ("job-boards.greenhouse.io", "boards.greenhouse.io",
                 "jobs.lever.co", "jobs.ashbyhq.com"):  # fmt: skip
        assert f"https://{host}" in got
    assert "https://careers.acme.example" in got
    assert not any("himalayas" in o for o in got)  # a job board is never a form
    assert "http://jobs.lever.co" not in got


def test_fit_option_picks_the_range_that_holds_the_rate() -> None:
    opts = ["$15–$29", "$30–$39", "$40–$49", "$150+"]
    assert autofill.fit_option("USD 45/hour", opts) == "$40–$49"
    assert autofill.fit_option("USD 200/hour", opts) == "$150+"
    assert autofill.fit_option("yes", ["Yes", "No"]) == "Yes"
    assert autofill.fit_option("Decline", ["Male", "Decline To Self Identify"]) == (
        "Decline To Self Identify"
    )
    assert autofill.fit_option("maybe", ["Yes", "No"]) == ""


def _by_label(out: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {a["label"]: a for a in out["answers"]}


def test_answers_come_from_the_real_labels(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    fields = [
        {"i": 0, "label": "Full name", "type": "text", "required": True},
        {"i": 1, "label": "Email", "type": "text"},
        {"i": 2, "label": "Resume/CV", "type": "file"},
        {"i": 3, "label": "Cover Letter", "type": "file"},
        {"i": 4, "label": "What is your expected hourly rate (USD)?", "type": "radio",
         "options": ["$15–$29", "$40–$49", "$150+"]},
        {"i": 5, "label": "Why do you want to join Acme?", "type": "textarea"},
        {"i": 6, "label": "Country", "type": "combobox",
         "options": ["Germany +49", "India +91"]},
        {"i": 7, "label": "I agree to the privacy notice", "type": "checkbox"},
        {"i": 8, "label": "Have you worked at Acme?", "type": "combobox",
         "options": ["Yes", "No"]},
        {"i": 9, "label": "Do you have access to power/electricity?", "type": "radio",
         "options": ["Yes", "No"]},
        {"i": 10, "label": "Will you require sponsorship?", "type": "checkbox"},
        {"i": 11, "label": "Country code", "type": "combobox",
         "options": ["Select...", "Germany +49", "India +91", "Kosovo +383"]},
    ]  # fmt: skip
    out = autofill.answers(paths, "ab1", fields)
    got = _by_label(out)
    assert got["Full name"]["value"] == "Jane Roe"
    assert got["Email"]["value"] == "jane@example.com"
    assert got["Resume/CV"] == {**got["Resume/CV"], "value": "Jane Roe - Backend.pdf",
                                "kind": "resume"}  # fmt: skip
    assert (
        got["Cover Letter"]["value"] == "" and "attach" in got["Cover Letter"]["note"]
    )
    assert got["What is your expected hourly rate (USD)?"]["value"] == "$40–$49"
    why = got["Why do you want to join Acme?"]
    assert why["value"] == "" and "draft" in why["note"]
    assert got["Country"]["value"] == "India +91"  # a phone country picker
    assert got["I agree to the privacy notice"]["value"] == "Yes"
    assert got["Have you worked at Acme?"]["value"] == ""
    power = got["Do you have access to power/electricity?"]  # "city" in it
    assert power["value"] == "" and power["note"] == "your call: a yes/no question"
    sponsor = got["Will you require sponsorship?"]  # the rule: no -> stays unticked
    assert sponsor["value"] == "No" and sponsor["kind"] == "rule"
    assert got["Country code"]["value"] == "India +91"  # 3 of 4 have a dial code
    assert out["resume"] == {"name": "general", "file": "Jane Roe - Backend.pdf",
                             "type": "application/pdf"}  # fmt: skip
    assert [a["i"] for a in out["answers"]] == list(range(12))


def test_a_saved_draft_fills_its_question(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    from workgraph.agents.career.leads import formfill

    formfill.save_draft(paths, "ab1", "Why do you want to join Acme?", "Because.", "n")
    field = {"i": 0, "label": "Why do you want to join Acme? *", "type": "textarea"}
    got = autofill.answers(paths, "ab1", [field])["answers"][0]
    assert got["value"] == "Because." and got["kind"] == "draft"


# ------------------------------------------------------------- résumé jail


def test_resume_is_served_only_from_the_tailored_folder_or_the_config(
    paths: HubPaths, seeded: lcfg.LeadsConfig, tmp_path: Path
) -> None:
    out = lcfg.tailored_dir(paths, seeded)
    assert autofill.servable(paths, seeded, out / "acme" / "Jane Roe - Backend.pdf")
    assert autofill.servable(paths, seeded, Path(seeded.resumes[0].path))
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(b"%PDF secret")
    assert not autofill.servable(paths, seeded, out / ".." / ".." / secret.name)
    assert not autofill.servable(paths, seeded, secret)
    link = out / "acme" / "escape.pdf"
    link.symlink_to(secret)
    assert not autofill.servable(paths, seeded, link)  # a link out of the folder
    (out / "acme" / "notes.sh").write_text("echo", encoding="utf-8")
    assert not autofill.servable(paths, seeded, out / "acme" / "notes.sh")
    # a queue entry pointing outside the folder is refused; the tailored PDF wins
    from workgraph.agents.career.leads import queue as queuemod

    write_obj(queuemod.path(paths), {"leads": {}})  # shape does not matter here
    entries = {"gh1": {"id": "gh1", "resume": {"name": "general", "file": str(secret)}}}
    write_obj(queuemod.path(paths), {"leads": entries})
    file, name = autofill.resume_path(paths, seeded, runner.find_lead(paths, "gh1"))
    assert file is not None and file.name == "Jane Roe - Backend.pdf"
    assert name == "general"


# ------------------------------------------------------------------ server


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live(paths: HubPaths, seeded: lcfg.LeadsConfig) -> Iterator[str]:
    port = free_port()
    seeded.port = port
    lcfg.save(paths, seeded)
    server = serve.make_server(paths, port)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def call(
    url: str, body: dict[str, Any] | None = None, /, *, method: str = "", **headers: str
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or None)
    for k, v in headers.items():
        req.add_header(k.replace("_", "-"), v)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, dict(e.headers), e.read()


def token_of(live: str) -> str:
    _, _, page = call(live + "/fill/bridge")
    m = re.search(rb'name="board-token" content="([^"]+)"', page)
    assert m
    return m.group(1).decode()


def test_fill_routes_are_off_unless_the_setting_is_on(
    paths: HubPaths, seeded: lcfg.LeadsConfig, live: str
) -> None:
    seeded.autofill = False
    lcfg.save(paths, seeded)
    for route in ("/fill.js", "/fill/bridge", "/api/autofill/resume?id=gh1"):
        assert call(live + route)[0] == 404
    code, _, page = call(live + "/")
    assert code == 200 and b"Fill with workgraph" not in page
    seeded.autofill = True
    lcfg.save(paths, seeded)
    code, _, page = call(live + "/")
    assert b"Fill with workgraph" in page and b"javascript:" in page


def test_cors_and_token_rules(live: str) -> None:
    tok = token_of(live)
    ats = "https://jobs.lever.co"
    body = {"url": LEVER, "origin": ats}
    match = live + "/api/autofill/match"
    assert call(match, body)[0] == 403  # no token
    assert call(match, body, X_Board_Token="wrong")[0] == 403  # wrong token
    evil = {"X_Board_Token": tok, "Origin": "https://evil.example"}
    assert call(match, body, **evil)[0] == 403  # wrong origin
    code, hdrs, out = call(match, body, X_Board_Token=tok, Origin=ats)
    assert code == 200 and json.loads(out)["lead"]["id"] == "lv1"
    assert json.loads(out)["resume"] == "general"  # for Mark as applied
    assert hdrs["Access-Control-Allow-Origin"] == ats
    # the page origin the helper reports must be a known site or allowed by hand
    unknown = {"url": "https://x.example/a", "origin": "https://x.example"}
    assert call(match, unknown, X_Board_Token=tok, Origin=live)[0] == 403
    allowed = {**unknown, "confirmed": True}
    code, _, out = call(match, allowed, X_Board_Token=tok, Origin=live)
    assert code == 200 and json.loads(out)["lead"] is None
    assert {c["id"] for c in json.loads(out)["choices"]} >= {"gh1", "other"}
    # preflight with Chrome's Private Network Access header
    pre = {"Origin": ats, "Access-Control-Request-Method": "POST",
           "Access-Control-Request-Private-Network": "true"}  # fmt: skip
    code, hdrs, _ = call(match, method="OPTIONS", **pre)
    assert code == 204 and hdrs["Access-Control-Allow-Private-Network"] == "true"
    assert hdrs["Access-Control-Allow-Origin"] == ats
    assert "X-Board-Token" in hdrs["Access-Control-Allow-Headers"]
    bad = {**pre, "Origin": "https://evil.example"}
    assert call(match, method="OPTIONS", **bad)[0] == 403
    assert call(live + "/api/applied", method="OPTIONS", **pre)[0] == 403
    # the board's own buttons still refuse every other origin
    applied = live + "/api/applied"
    assert call(applied, {"id": "gh1"}, X_Board_Token=tok, Origin=ats)[0] == 403
    # résumé download: token needed, file bytes as stored
    res = live + "/api/autofill/resume?id=gh1"
    assert call(res)[0] == 403
    assert call(res, X_Board_Token="wrong")[0] == 403
    assert call(res, X_Board_Token=tok, Origin="https://evil.example")[0] == 403
    code, hdrs, data = call(res, X_Board_Token=tok)
    assert code == 200 and data == PDF and hdrs["Content-Type"] == "application/pdf"
    # the bridge page cannot be framed (no clickjacking of its buttons)
    _, hdrs, _ = call(live + "/fill/bridge")
    assert hdrs["X-Frame-Options"] == "DENY"


def test_answers_endpoint_and_no_answers_in_the_log(
    live: str, capfd: pytest.CaptureFixture[str]
) -> None:
    tok = token_of(live)
    os.environ["WORKGRAPH_LEADS_LOG"] = "1"  # even with request logging on
    try:
        body = {"id": "lv1", "origin": "https://jobs.lever.co",
                "fields": [{"i": 0, "label": "Email", "type": "text"}]}  # fmt: skip
        code, _, out = call(
            live + "/api/autofill/answers", body, X_Board_Token=tok, Origin=live
        )
    finally:
        os.environ.pop("WORKGRAPH_LEADS_LOG", None)
    assert code == 200
    assert json.loads(out)["answers"][0]["value"] == "jane@example.com"
    logged = capfd.readouterr()
    assert "jane@example.com" not in logged.out + logged.err
    assert tok not in logged.out + logged.err


def test_mark_applied_from_the_helper_writes_the_pipeline_like_the_board(
    paths: HubPaths, live: str
) -> None:
    tok = token_of(live)  # the helper window's token = the board page's token
    _, _, page = call(live + "/")
    m = re.search(rb'name="board-token" content="([^"]+)"', page)
    assert m and m.group(1).decode() == tok
    ok = {"X_Board_Token": tok, "Origin": live}
    assert (
        call(live + "/api/applied", {"id": "gh1", "resume": "general"}, **ok)[0] == 200
    )
    assert (
        call(live + "/api/applied", {"id": "lv1", "resume": "general"}, **ok)[0] == 200
    )
    jobs = pipeline.by_lead(paths)
    a, b = jobs["gh1"], jobs["lv1"]
    keys = ("stage", "next_action", "resume", "company", "title")
    assert {k: a[k] for k in keys} == {k: b[k] for k in keys}
    assert a["stage"] == "applied" and a["resume"] == "general"
    assert call(live + "/api/undo", {"id": "gh1"}, **ok)[0] == 200
    assert pipeline.by_lead(paths)["gh1"]["stage"] == "lead"
    bridge = autofill.bridge_page("t", set())
    assert "'/api/applied'" in bridge and "{id:lead.id,resume}" in bridge
    assert "r.status===403" in bridge  # a restarted board: new token, one retry


def test_the_helper_asks_before_filling_an_employer_site(
    paths: HubPaths, live: str
) -> None:
    # apply links are scraped: an employer site in them is CORS-allowed but
    # the helper window must still ask before handing over answers.
    status, _, body = call(live + "/fill/bridge")
    page = body.decode()
    found = re.search(r"id=origins>(.*?)</script>", page)
    assert status == 200 and found
    trusted = json.loads(found.group(1))
    assert set(trusted) == autofill.ats_origins()
    employers = autofill.allowed_origins(paths) - autofill.ats_origins()
    assert employers and not employers & set(trusted)
    assert page.index("if(!await allow(e.origin))") < page.index("pageOrigin=e.origin")


def test_board_html_is_unchanged_when_autofill_is_off(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    seeded.autofill = False
    off = board.render(board.build(paths, seeded), seeded, "tok")
    seeded.autofill = True
    on = board.render(board.build(paths, seeded), seeded, "tok")
    assert "Fill with workgraph" not in off and "Fill with workgraph" in on
    assert on.replace(board._fill_bookmark(seeded), "") == off


def test_config_keeps_autofill(paths: HubPaths) -> None:
    assert lcfg.load(paths).autofill is False  # default: off
    cfg = lcfg.LeadsConfig(autofill=True)
    lcfg.save(paths, cfg)
    assert lcfg.load(paths).autofill is True


# ------------------------------------------------- the page script in Chrome


def chrome() -> str:
    for c in (
        os.environ.get("WORKGRAPH_TEST_CHROME", ""),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("chromium") or "",
        shutil.which("google-chrome") or "",
    ):
        if c and Path(c).exists():
            return c
    return ""


needs_chrome = pytest.mark.skipif(not chrome(), reason="no Chrome on this machine")

HOOK = (FIXTURES / "hook.html").read_text(encoding="utf-8")


def run_page(tmp_path: Path, name: str, collect: bool, answers: Any = None) -> Any:
    page = (FIXTURES / name).read_text(encoding="utf-8")
    hook = HOOK % {
        "collect": "true" if collect else "false",
        "answers": json.dumps(answers or []),
        "pdf": base64.b64encode(PDF).decode(),
    }
    script = autofill.script_for("http://127.0.0.1:9").replace("</", "<\\/")
    page = page.replace("</body>", f"{hook}<script>{script}</script></body>")
    work = tmp_path / "page"
    work.mkdir(exist_ok=True)
    shutil.copy(FIXTURES / "combo.js", work / "combo.js")
    target = work / f"run-{'c' if collect else 'f'}-{name}"
    target.write_text(page, encoding="utf-8")
    proc = subprocess.run(
        [
            chrome(),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            f"--user-data-dir={tmp_path / 'chrome'}",
            "--virtual-time-budget=15000",
            "--dump-dom",
            target.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    m = re.search(r'<pre id="wg-out">(.*?)</pre>', proc.stdout, re.S)
    assert m, f"no result from Chrome: {proc.stderr[-2000:]}"
    return json.loads(html.unescape(m.group(1)))


def fill_form(
    tmp_path: Path, paths: HubPaths, name: str, lead_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    fields = run_page(tmp_path, name, collect=True)
    assert isinstance(fields, list) and fields, fields
    answers = autofill.answers(paths, lead_id, fields)["answers"]
    out = run_page(tmp_path, name, collect=False, answers=answers)
    assert "error" not in out, out
    return fields, out


def _fields(out: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {autofill.clean_label(f["label"]): f for f in out["fields"]}


def _every_required_filled_or_explained(
    fields: list[dict[str, Any]], out: dict[str, Any]
) -> None:
    for f, got in zip(fields, out["fields"], strict=True):
        assert got["mark"] in ("filled", "empty"), got
        if got["mark"] == "empty":
            assert got["why"].startswith("workgraph: ") and len(got["why"]) > 12, got
        if f["required"] and got["mark"] == "filled":
            assert got["value"], got


@needs_chrome
def test_greenhouse_form_is_read_and_filled(
    tmp_path: Path, paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    fields, out = fill_form(tmp_path, paths, "greenhouse.html", "gh1")
    labels = [autofill.clean_label(f["label"]) for f in fields]
    assert labels[:4] == ["First Name", "Last Name", "Preferred First Name", "Email"]
    assert "Resume/CV" in labels and "Cover Letter" in labels
    assert not any(x == "Search" for x in labels)  # the phone picker's search box
    country = next(f for f in fields if autofill.clean_label(f["label"]) == "Country")
    assert country["type"] == "combobox" and "India" in country["options"]
    assert country["required"] is True
    got = _fields(out)
    assert got["First Name"]["value"] == "Jane" and got["Last Name"]["value"] == "Roe"
    assert got["Email"]["value"] == "jane@example.com"
    assert got["Country"]["value"] == "India"
    assert got["Location (City)"]["value"] == "Bengaluru, Karnataka, India"
    assert got["Resume/CV"]["value"] == f"Jane Roe - Backend.pdf:{len(PDF)}"
    assert got["Resume/CV"]["mark"] == "filled"
    assert got["Cover Letter"]["mark"] == "empty"
    assert got["Gender"]["value"] == "Decline To Self Identify"
    assert got["Have you previously worked at Acme?"]["mark"] == "empty"
    assert out["rep"]["resume"] is True
    _every_required_filled_or_explained(fields, out)


@needs_chrome
def test_lever_form_is_read_and_filled(
    tmp_path: Path, paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    fields, out = fill_form(tmp_path, paths, "lever.html", "lv1")
    by = {autofill.clean_label(f["label"]): f for f in fields}
    assert by["Resume/CV"]["type"] == "file"
    assert by["Full name"]["required"] is True
    internet = by["Do you have consistent internet access?"]
    assert internet["type"] == "radio" and internet["options"] == ["Yes", "No"]
    got = _fields(out)
    assert got["Full name"]["value"] == "Jane Roe"
    assert got["Current company"]["value"] == "Example Corp"
    assert got["GitHub URL"]["value"] == "https://github.com/janeroe"
    assert got["Resume/CV"]["value"].startswith("Jane Roe - Backend.pdf")
    assert got["Will you require visa sponsorship?"]["value"] == "No"  # a radio
    assert got["Do you have consistent internet access?"]["mark"] == "empty"
    consent = next(k for k in got if k.startswith("I agree to the privacy notice"))
    assert got[consent]["value"] == "checked"
    _every_required_filled_or_explained(fields, out)


@needs_chrome
def test_ashby_form_is_read_and_filled(
    tmp_path: Path, paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    fields, out = fill_form(tmp_path, paths, "ashby.html", "ab1")
    labels = [autofill.clean_label(f["label"]) for f in fields]
    assert not any("Autofill" in x for x in labels)  # Ashby's own résumé parser
    got = _fields(out)
    assert got["Name"]["value"] == "Jane Roe"
    assert got["Phone Number"]["value"] == "+91 90000 00000"
    assert got["Resume"]["value"].startswith("Jane Roe - Backend.pdf")
    assert got["Please confirm your Linkedin profile"]["value"].endswith("/janeroe")
    rate = got[
        "What is your expected hourly rate (USD) for working on a remote project?"
    ]
    assert rate["value"] == "rate1-2"  # the 40-49 range holds the profile's 45
    assert got["Location"]["value"] == "Bengaluru, Karnataka, India"
    why = got["Why do you want to join Acme?"]
    assert why["mark"] == "empty" and "draft" in why["why"]
    sponsor = got[
        "Will you now or in future require sponsorship of your right to work in India?"
    ]
    assert sponsor["value"] == "No" and sponsor["mark"] == "filled"  # the No button
    tools = next(v for k, v in got.items() if k.startswith("Please select the tools"))
    assert tools["value"] == "tools1-0,tools1-2,tools1-3"  # AWS, Kubernetes, Kafka
    assert not any(k in ("AWS", "Azure") for k in got)  # one question, not four
    _every_required_filled_or_explained(fields, out)


@needs_chrome
def test_unknown_employer_form_fills_by_label_and_says_what_it_could_not(
    tmp_path: Path, paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    _, out = fill_form(tmp_path, paths, "employer.html", "em1")
    got = _fields(out)
    assert got["Your name"]["value"] == "Jane Roe"
    assert got["E-mail address"]["value"] == "jane@example.com"
    assert got["Upload CV"]["value"].startswith("Jane Roe - Backend.pdf")
    assert got["Favourite colour"]["mark"] == "empty"
    assert got["Notice period"]["mark"] == "empty"  # no notice in the profile
    assert "set it once" in got["Notice period"]["why"]
    assert out["rep"]["filled"] == 3 and len(out["rep"]["empty"]) == 2


@needs_chrome
def test_the_script_never_submits(tmp_path: Path, paths: HubPaths,
                                  seeded: lcfg.LeadsConfig) -> None:  # fmt: skip
    src = autofill.script_source()
    assert ".submit(" not in src and "requestSubmit" not in src
    assert "type=submit" not in src.replace(
        "input[type=", ""
    )  # never looks for the submit button
    _, out = fill_form(tmp_path, paths, "lever.html", "lv1")
    assert out["rep"]["filled"] > 5  # the run ended on the same page, filled
