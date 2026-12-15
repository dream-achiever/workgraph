# SPDX-License-Identifier: Apache-2.0
"""``review-not-helpful.txt``: websites that do not help with software/AI
engineering, interview prep, CS or engineering blogs are flagged (or removed
automatically), sites the person kept are never proposed again, and local
models decide the rest only when two of them agree."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels.runtime import ModelRuntimeError
from workgraph.agents.study import bookmarks
from workgraph.agents.study import siteindex_review as rv
from workgraph.agents.study import siteindex_review_model as rm
from workgraph.agents.study import siteindex_signin as signin

NOW = dt.datetime(2026, 11, 28, 17, 0)


def _site(host: str, bkm: int = 1, **kw: Any) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", "bookmarks": bkm, **kw}


@pytest.mark.parametrize(
    ("host", "titles", "want"),
    [
        ("hostinger.com", ["Cheap web hosting"], "marketing"),  # known host
        ("bestseohosting.net", [], "marketing"),  # host pattern
        ("npmjs.com", ["lodash - npm"], "tools"),
        ("plugins.example.org", [], "tools"),
        ("mypodcast.fm", [], "podcast"),
        ("katacoda.com", ["Learn Kubernetes"], "closed"),
        ("cooking.example", ["Best pasta recipes", "Travel to Rome"], "offtopic"),
        ("javaweekly.example", ["Issue 12"], "borderline"),
        ("zhihu.example", ["如何学习算法", "系统设计面试"], "foreign"),
        # an off-topic word next to a software word is not evidence
        ("blog.example", ["Travel booking system design"], ""),
        # no software word in the titles is not evidence either
        ("projecteuler.net", ["About - Project Euler"], ""),
        ("unknown.example", [], ""),
    ],
)
def test_classify_flags_on_evidence_only(
    host: str, titles: list[str], want: str
) -> None:
    assert rv.classify(_site(host), titles) == want


def test_company_engineering_blog_is_never_flagged() -> None:
    assert rv.classify(_site("medium.com", blog_for=["shop.example"]), ["Shop"]) == ""


def test_model_verdict_is_used_only_after_the_rules() -> None:
    model = {"kids-games.example": "offtopic", "npmjs.com": "x"}
    assert rv.classify(_site("kids-games.example"), ["Fun"], model) == "model"
    assert rv.classify(_site("npmjs.com"), [], model) == "tools"


def test_review_ranks_like_the_list_and_skips_kept_sites() -> None:
    sites = [
        _site("a.dev"),
        _site("npmjs.com"),
        _site("kept-podcast.io"),
        _site("x-podcast.io"),
    ]
    found = rv.review(sites, {}, skip={"a.dev"}, keep={"kept-podcast.io"})
    assert found == {
        "tools": [(1, sites[1], [])],
        "podcast": [(3, sites[3], [])],  # kept-podcast.io still holds rank 2
    }


def test_keep_lines_are_remembered(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    f = tmp_path / "r.txt"
    f.write_text("## X\nnpmjs.com 1\n# KEEP www.Quora.com  rank 3\n#KEEP a.io\n")
    assert rv.kept_in(f) == ["quora.com", "a.io"]
    assert rv.remember_kept(paths, rv.kept_in(f)) == 2
    assert rv.remember_kept(paths, ["a.io"]) == 0
    assert rv.kept(paths) == {"quora.com", "a.io"}


def _bookmarks(monkeypatch: pytest.MonkeyPatch, rows: dict[str, str]) -> None:
    items = [(f"https://{h}/p", {"host": h, "title": t}) for h, t in rows.items()]
    monkeypatch.setattr(bookmarks, "items", lambda *a, **k: items)


def test_write_lists_flagged_sites_for_skip_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _bookmarks(monkeypatch, {"npmjs.com": "lodash", "go.dev": "Effective Go"})
    sites = [_site("go.dev", 9), _site("npmjs.com", 4), _site("quora.com", 2)]
    p, gone = rv.write(paths, sites, {}, NOW)
    text = p.read_text(encoding="utf-8")
    assert gone == []
    assert signin.hosts_in(p) == ["npmjs.com"]  # borderline quora.com is "# KEEP"
    assert "# KEEP quora.com" in text and "1 flagged to remove" in text
    assert "rank    2  bookmarks   4  lodash" in text
    assert signin.choices(paths) == {}  # nothing removed without auto


def test_write_auto_removes_and_logs_but_keeps_borderline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _bookmarks(monkeypatch, {})
    sites = [_site("go.dev"), _site("npmjs.com"), _site("quora.com"), _site("a.fm")]
    rv.remember_kept(paths, ["a.fm"])
    choices: dict[str, str] = {}
    p, gone = rv.write(paths, sites, choices, NOW, auto=True)
    assert gone == ["npmjs.com"]
    assert choices == {"npmjs.com": "skip"} == signin.choices(paths)
    assert rv.removed(paths) == {"npmjs.com": {"date": "2026-11-28", "why": "tools"}}
    text = p.read_text(encoding="utf-8")
    assert "## Removed: Tools" in text and "# npmjs.com" in text
    assert signin.hosts_in(p) == []  # nothing left for --skip-from to act on
    # a second refresh removes nothing new and still reports the removal
    _p, again = rv.write(paths, sites, dict(choices), NOW, auto=True)
    assert again == [] and "# npmjs.com" in p.read_text(encoding="utf-8")


# ------------------------------------------------------------- local models


class FakeRt:
    """Answers per model; ``structured`` False refuses ``fmt`` like qwen3.5."""

    def __init__(self, answers: dict[str, dict[str, str]], structured: bool = True):
        self.answers = answers
        self.structured = structured
        self.calls: list[tuple[str, bool]] = []

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.calls.append((model, kw.get("fmt") is not None))
        if kw.get("fmt") is not None and not self.structured:
            raise ModelRuntimeError(
                '/api/chat: HTTP 501 {"error":"structured output is unavailable"}'
            )
        rows = [
            {"host": h, "verdict": v, "why": "offtopic" if v == "remove" else "useful"}
            for h, v in self.answers[model].items()
            if h in user
        ]
        return {"text": "Sure:\n" + json.dumps({"sites": rows}) + "\nDone."}


def test_parse_keeps_only_asked_hosts_and_valid_verdicts() -> None:
    text = json.dumps(
        {
            "sites": [
                {"host": "WWW.A.dev", "verdict": "remove", "why": "made-up"},
                {"host": "other.dev", "verdict": "remove", "why": "tools"},
                {"host": "b.dev", "verdict": "maybe", "why": "tools"},
                "junk",
            ]
        }
    )
    assert rm.parse(text, ["a.dev", "b.dev"]) == {
        "a.dev": {"verdict": "remove", "why": ""}
    }
    assert rm.parse("no json here", ["a.dev"]) == {}


def test_final_needs_every_voter_to_say_remove() -> None:
    assert rm.final({"m1": "remove", "m2": "remove"}, 2) == "remove"
    assert rm.final({"m1": "remove", "m2": "keep"}, 2) == "keep"
    assert rm.final({"m1": "remove", "m2": "unsure"}, 2) == "unsure"
    assert rm.final({"m1": "remove"}, 2) == ""  # still waiting for a vote
    assert rm.final({"m1": "remove"}, 1) == "remove"  # one family installed


def test_two_models_must_agree_before_a_site_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    monkeypatch.setattr(rm, "models", lambda rt, p: (["m1", "m2"], ""))
    rt = FakeRt(
        {
            "m1": {"games.example": "remove", "blog.example": "remove"},
            "m2": {"games.example": "remove", "blog.example": "keep"},
        },
        structured=False,
    )
    todo = [("games.example", ["Fun games"]), ("blog.example", ["My notes"])]
    assert rm.judge(paths, todo, rt=rt, now=NOW) == (2, "")
    assert rm.removes(paths) == {"games.example": "offtopic"}
    assert rm.load(paths)["blog.example"]["verdict"] == "keep"
    assert ("m1", True) in rt.calls and ("m1", False) in rt.calls  # JSON fallback
    rt.calls.clear()
    assert rm.judge(paths, todo, rt=rt) == (0, "")  # judged once, never again
    assert rt.calls == []


def test_judge_stops_cleanly_when_the_model_is_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    monkeypatch.setattr(rm, "models", lambda rt, p: (["m1"], ""))

    class Down:
        def chat(self, *a: Any, **k: Any) -> dict[str, Any]:
            raise ModelRuntimeError("outside the model hours")

    done, why = rm.judge(paths, [("a.dev", [])], rt=Down())
    assert done == 0 and "outside the model hours" in why
    monkeypatch.setattr(rm, "models", lambda rt, p: ([], "no local model: none"))
    assert rm.judge(paths, [("a.dev", [])], rt=Down()) == (0, "no local model: none")


def test_judge_waits_when_a_batch_would_outlast_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    monkeypatch.setattr(rm, "models", lambda rt, p: (["m1"], ""))

    class Never:
        def chat(self, *a: Any, **k: Any) -> dict[str, Any]:
            raise AssertionError("asked the model with no time left")

    done, why = rm.judge(paths, [("a.dev", [])], rt=Never(), left=lambda: 100.0)
    assert done == 0 and "100s left of this run" in why


# ------------------------------------------------------------------- CLI


def _cli(argv: list[str], paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> str:
    from workgraph.agents.study import cli
    from workgraph.agents.study import config as cfgmod

    parser = cli.argparse.ArgumentParser()
    s = parser.add_subparsers(dest="study_command")
    cli.cli_site.add_parsers(s)
    args = parser.parse_args(argv)
    assert cli.cli_site.HANDLERS["site"](args, paths, cfgmod.load(paths)) == 0
    return capsys.readouterr().out


def test_skip_from_and_undo_remember_kept_sites(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(home=tmp_path)
    f = tmp_path / "review.txt"
    f.write_text("npmjs.com 1\n# KEEP quora.com  rank 3\n", encoding="utf-8")
    _cli(["site", "signin", "--skip-from", str(f)], paths, capsys)
    assert signin.choices(paths) == {"npmjs.com": "skip"}
    assert rv.kept(paths) == {"quora.com"}
    _cli(["site", "signin", "--undo", "npmjs.com"], paths, capsys)
    assert signin.choices(paths) == {}
    assert rv.kept(paths) == {"quora.com", "npmjs.com"}  # never removed again


def test_review_auto_switch_is_saved(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(home=tmp_path)
    assert cfgmod.load(paths).site_review_remove is False  # off unless asked
    out = _cli(["site", "review", "--auto", "on"], paths, capsys)
    assert "remove automatically: on" in out and "review-not-helpful.txt" in out
    assert cfgmod.load(paths).site_review_remove is True
