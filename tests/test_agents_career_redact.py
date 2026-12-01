# SPDX-License-Identifier: Apache-2.0
"""Safe incident stories (ADR-0093 §9): detectors, pseudonyms, exports."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_stories, cli_stories_safe, redact, stories
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career.presence import model as presence_model


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _r(text: str, terms: tuple[str, ...] = (), **kw: object) -> tuple[str, dict]:
    return redact.redact(text, terms, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("mail jane.d@example-corp.io now", "email"),
        ("call +1 (555) 123-4567 now", "phone"),
        ("call 555-123-4567 now", "phone"),
        ("box 10.2.3.4:8080 died", "ip"),
        ("box 2001:db8::1 died", "ip"),
        ("see https://wiki.acme.corp/page now", "url"),
        ("host db1.orders.internal died", "host"),
        ("arn:aws:iam::123456789012:role/Admin", "arn"),
        ("account 123456789012 billed", "aws-account"),
        ("id 123e4567-e89b-12d3-a456-426614174000", "uuid"),
        ("see OPS-1234 for it", "ticket"),
        ("key AKIAIOSFODNN7EXAMPLE leaked", "secret"),
        ("tok ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789 leaked", "secret"),
        ("tok xoxb-1234567890-abcdefghij leaked", "secret"),
        ("tok Zx8Qp2Lm9Rt4Vw7Ky1Bn5Hd3Fg6Js0Ce leaked", "secret"),
        ("sha 3f9a1c2b7d8e4f60a1b2 commit", "hash"),
    ],
)
def test_each_detector(text: str, kind: str) -> None:
    out, counts = _r(text)
    assert counts.get(kind) == 1, (out, counts)
    assert f"<{kind}-1>" in out


@pytest.mark.parametrize(
    "text",
    [
        "p99 went from 120 ms to 4,300 ms at 12:30:45 on 2026-11-27",
        "UTF-8 and SHA-256 and CVE-2021-44228",
        "see https://github.com/org/repo/issues/5 and en.wikipedia.org",
        "edit README.md and stories.py; node.js, e.g. this",
        "the path src/workgraph/agents/career is fine",
    ],
)
def test_public_and_ordinary_text_is_kept(text: str) -> None:
    out, counts = _r(text)
    assert out == text and not counts


def test_configured_domain_redacted_even_if_public() -> None:
    out, counts = _r("see https://github.com/x and github.com", domains=["github.com"])
    assert "github" not in out and counts["url"] == 1 and counts["host"] == 1


def test_pseudonyms_consistent_and_readable() -> None:
    terms = ("company:Acme", "person:Jane Doe", "service:orion", "Bob=a colleague")
    text = "Acme paged Jane Doe; ACME's orion failed; jane doe and Bob fixed orion."
    r = redact.Redactor(terms[:3], terms[3:])
    out = r.redact(text)
    assert out == (
        "Company A paged Person A; Company A's Service A failed; Person A and "
        "a colleague fixed Service A."
    )
    assert r.counts == {"company": 2, "person": 2, "service": 2, "private-term": 1}
    assert r.redact("another doc mentions Acme") == "another doc mentions Company A"


def test_second_value_gets_next_letter_and_number() -> None:
    out, _ = _r(
        "Acme and Globex; a@x.io b@y.io a@x.io",
        ("company:Acme", "company:Globex"),
    )
    assert out == "Company A and Company B; <email-1> <email-2> <email-1>"


def test_report_never_holds_originals() -> None:
    secret = "jane@acme.io Acme AKIAIOSFODNN7EXAMPLE"
    _, counts = _r(secret, ("company:Acme",))
    shown = "\n".join(redact.report_lines(counts)) + redact.summary(counts)
    for word in ("jane", "acme", "AKIA"):
        assert word.lower() not in shown.lower()


def test_analyzer_findings_are_added() -> None:
    def fake(text: str) -> list[tuple[str, int, int]]:
        i = text.find("Zed Quill")
        return [("PERSON", i, i + 9)] if i >= 0 else []

    r = redact.Redactor(analyzer=fake)
    assert r.redact("Zed Quill paged me") == "Person A paged me"


def test_parse_term_kinds() -> None:
    assert redact.parse_term("company:Acme") == ("company", "Acme", "")
    assert redact.parse_term("Acme=a retailer") == ("name", "Acme", "a retailer")
    assert redact.parse_term("weird:Acme") == ("name", "weird:Acme", "")


def test_config_round_trip_and_old_files(paths: HubPaths) -> None:
    cfg = cfgmod.load(paths)  # no file: defaults
    assert cfg.redact_exports and cfg.redact_terms == []
    cfg.redact_terms = ["company:Acme"]
    cfg.redact_domains = ["acme.io"]
    cfg.redact_exports = False
    cfgmod.save(paths, cfg)
    back = cfgmod.load(paths)
    assert back.redact_terms == ["company:Acme"] and back.redact_domains == ["acme.io"]
    assert back.redact_exports is False
    cfgmod.config_path(paths).write_text('{"private_terms": ["X"]}', "utf-8")
    old = cfgmod.load(paths)
    assert old.redact_exports is True and old.private_terms == ["X"]


def _story(paths: HubPaths, **kw: object) -> dict:
    s = {
        "id": "abc12345", "status": "confirmed", "title": "Acme checkout outage",
        "context": "orion on db1.orders.internal ran out of connections",
        "my_role": "I paged jane@acme.io and rolled back", "themes": ["hardest"],
    } | kw  # fmt: skip
    stories.save(paths, {"stories": [s]})
    return s


def _cfg(**kw: object) -> cfgmod.CareerConfig:
    cfg = cfgmod.CareerConfig(redact_terms=["company:Acme", "service:orion"])
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def test_stories_export_is_redacted_and_store_untouched(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _story(paths)
    out = tmp_path / "x.md"
    assert cli_stories._export(argparse.Namespace(out=str(out)), paths, _cfg()) == 0
    text = out.read_text()
    assert "Acme" not in text and "orion" not in text and "jane@" not in text
    assert "Company A" in text and "<host-1>" in text
    assert "redacted:" in capsys.readouterr().err
    assert stories.load(paths)["stories"][0]["title"] == "Acme checkout outage"


def test_stories_export_flag_off_keeps_text(paths: HubPaths, tmp_path: Path) -> None:
    _story(paths)
    out = tmp_path / "x.md"
    cli_stories._export(
        argparse.Namespace(out=str(out)), paths, _cfg(redact_exports=False)
    )
    assert "Acme" in out.read_text()


def test_brag_export_is_redacted(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.career import brag, cli

    brag.add_manual(
        paths, {"title": "Fixed Acme orion", "action": "I mailed a@acme.io"}
    )
    cfgmod.save(paths, _cfg())
    ns = argparse.Namespace(brag_command="export", out=None)
    assert cli._brag(ns, paths, _cfg()) == 0
    shown = capsys.readouterr().out
    assert "Acme" not in shown and "Company A" in shown and "<email-1>" in shown


def test_presence_highlights_redacted() -> None:
    entries = [{"id": "e1", "status": "confirmed", "title": "Saved Acme 40%",
                "result": "orion p99 down", "number": "40%",
                "action": "x"}]  # fmt: skip
    r = redact.Redactor(["company:Acme", "service:orion"])
    got = presence_model.public_highlights(entries, ["e1"], [], r)
    assert got[0]["title"] == "Saved Company A 40%"
    assert got[0]["result"] == "Service A p99 down"
    assert presence_model.public_highlights(entries, ["e1"], [])[0]["title"] == (
        "Saved Acme 40%"
    )


def test_redact_check_exit_codes(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _story(paths)
    ns = argparse.Namespace(id="abc", all=False, check=True, out=None)
    assert cli_stories_safe._redact(ns, paths, _cfg()) == 1
    shown = capsys.readouterr().out
    assert "company: " in shown and "Acme" not in shown
    _story(paths, title="A checkout outage", context="the pool ran dry",
           my_role="I rolled back")  # fmt: skip
    assert cli_stories_safe._redact(ns, paths, _cfg()) == 0


def test_redact_prints_safe_text(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _story(paths)
    ns = argparse.Namespace(id=None, all=True, check=False, out=None)
    assert cli_stories_safe._redact(ns, paths, _cfg()) == 0
    assert "Acme" not in capsys.readouterr().out
    with pytest.raises(ValueError):
        cli_stories_safe._redact(
            argparse.Namespace(id=None, all=False, check=False, out=None), paths, _cfg()
        )
