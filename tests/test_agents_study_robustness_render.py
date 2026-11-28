# SPDX-License-Identifier: Apache-2.0
"""Study cards, pages, diagrams and display: odd input never breaks them."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import (
    article,
    diagram,
    doctor,
    linkmap,
    lockscreen,
    mermaid,
    notifier,
    reader,
    render,
    screenshot,
    wallpaper,
)
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.feeds import Item
from workgraph.agents.study.markdown import inline, to_html

REAL_WALLPAPER_RUN = wallpaper._run  # captured before conftest fakes it


def _pack(**extra: Any) -> dict[str, Any]:
    qs = [{"q": f"Q{i}?", "level": "basic", "answer_md": "A"} for i in range(3)]
    return {"title": "ATM", "one_liner": "one", "questions": qs, **extra}


def _hang(*_a: Any, **kw: Any) -> Any:
    raise subprocess.TimeoutExpired("chrome", kw.get("timeout", 1))


# ------------------------------------------------------------------ timeouts
def test_browser_hang_is_a_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", _hang)
    html = tmp_path / "c.html"
    html.write_text("<p>x</p>")
    with pytest.raises(RuntimeError, match="hung"):
        screenshot.shoot(
            Path("/c"), html, tmp_path / "c.png", screenshot.Screen(10, 10, 1), tmp_path
        )
    with pytest.raises(RuntimeError, match="hung"):
        screenshot.print_pdf(Path("/c"), html, tmp_path / "c.pdf", tmp_path)


def test_wallpaper_helper_hang_is_a_failed_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "run", _hang)  # safe: nothing really runs
    monkeypatch.setattr(wallpaper, "_run", REAL_WALLPAPER_RUN)  # conftest fakes it
    done = wallpaper._run(wallpaper.helper("get"))
    assert done.returncode == 124
    assert wallpaper.current() == []


# ------------------------------------------------------------------ wallpaper
def _osa(out: str) -> wallpaper.Run:
    return lambda argv: subprocess.CompletedProcess(argv, 0, out, "")


def test_current_keeps_paths_with_commas_and_quotes() -> None:
    out = '/Pictures/Lake, Norway.jpg\n/a/"q".png\n\n'
    assert wallpaper.current(_osa(out)) == ["/Pictures/Lake, Norway.jpg", '/a/"q".png']


def test_current_and_show_never_use_applescript(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "no readable picture")

    assert wallpaper.current(run) == []
    with pytest.raises(RuntimeError, match="no readable picture"):
        wallpaper.show(tmp_path / "card.png", run=run)
    assert [a[3] for a in seen] == ["get", "set"]
    assert not any("osascript" in " ".join(a) for a in seen)


def test_is_ours_rejects_a_sibling_folder(tmp_path: Path) -> None:
    packs = tmp_path / "packs"
    sibling = f"{tmp_path / 'packs-old' / 'x.png'}\n"
    assert not wallpaper.is_ours(packs, _osa(sibling), tmp_path / "none")
    ours = f"{packs / 'd' / 'cards' / 'c.png'}\n"
    assert wallpaper.is_ours(packs, _osa(ours), tmp_path / "none")


# ------------------------------------------------------------------ screen size
def test_screen_reads_the_main_display_only() -> None:
    out = """Displays:
        DELL U2720Q:
          Resolution: 3840 x 2160 (2160p/4K UHD 1 - Ultra High Definition)
        Color LCD:
          Display Type: Built-in Liquid Retina XDR Display
          Resolution: 3024 x 1964 Retina
          Main Display: Yes
          UI Looks like: 1512 x 982 @ 120.00Hz
"""
    assert screenshot.parse_screen(out) == screenshot.Screen(1512, 982, 2)
    one = "Resolution: 2560 x 1440 (QHD)\n"
    assert screenshot.parse_screen(one) == screenshot.Screen(2560, 1440, 1)
    assert screenshot.parse_screen("") is None


# ------------------------------------------------------------------ cards
def test_notes_card_numbered_before_spaced_reviews() -> None:
    pack = _pack(
        notes_review=[{"file": "/n/a.md", "heading": "H", "problem": "p", "fix": "f"}],
        reviews=[{"from_title": "Raft", "q": {"q": "Old?", "answer_md": "x"}}],
    )
    out = render.cards(pack, "2026-11-20")
    assert "your notes · 5/6" in out[4]
    assert "review · 6/6" in out[5]


def test_card_text_wraps_long_words() -> None:
    assert "overflow-wrap:anywhere" in render.CARD_CSS
    assert "el.scrollWidth > el.clientWidth + 2 || el.scrollHeight" in render.FIT_JS
    assert "el.classList.contains('full')" not in render.FIT_JS


def test_card_texts_tolerate_odd_pack(tmp_path: Path) -> None:
    pack = _pack(
        primer={"answer_md": "x", "prerequisites": ["hashing", 3, None]},
        reviews=[{"q": "not a dict"}, "x"],
    )
    pack["questions"].append("junk")
    texts = render.card_texts(pack)
    assert "You need: hashing, 3, None" in texts[1][1]
    assert len(texts) == 2 + 3
    (tmp_path / "pack.json").write_text("[1, 2]")
    assert lockscreen._pack_texts(tmp_path) == []


def test_evidence_links_are_web_only() -> None:
    q = {
        "check": {
            "evidence": [
                {"id": "1", "url": "javascript:alert(1)", "title": "Bad"},
                {"id": "2", "url": "https://en.wikipedia.org/wiki/X", "title": "Ok"},
            ]
        }
    }
    out = render.trust_box(q)
    assert "javascript:" not in out
    assert 'href="https://en.wikipedia.org/wiki/X"' in out and "Bad" in out


def test_notes_section_with_a_relative_path() -> None:
    out = render.notes_section({"notes": [{"file": "notes/a.md", "heading": "H"}]})
    assert 'href="file:///' in out and "a.md" in out


# ------------------------------------------------------------------ diagrams
def test_as_steps_survives_a_malformed_spec() -> None:
    assert diagram.as_steps({"kind": "flow", "nodes": [{"id": "a"}], "edges": 5}) == ""
    assert diagram.as_steps({"kind": "sequence", "messages": True}) == ""
    assert reader.html(_pack(diagram={"kind": "flow", "edges": 5}), "2026-11-20")


def test_mermaid_ids_never_collide() -> None:
    spec = {
        "kind": "flow",
        "nodes": [{"id": "缓存"}, {"id": "数据"}, {"id": "api-gw"}, {"id": "api_gw"}],
        "edges": [{"from": "缓存", "to": "数据"}, {"from": "api-gw", "to": "api_gw"}],
    }
    out = mermaid.markdown(spec)
    edges = [line.split() for line in out.splitlines() if "-->" in line]
    assert all(a != b for a, _, b in edges)
    assert mermaid.markdown({"kind": "flow", "nodes": 3}) == ""
    assert mermaid._label("a;b#c") == "abc"


def test_linkmap_ids_of_deep_notes_differ() -> None:
    base = "/srv/someone/Documents/my-notes-repository/system-design/distributed/"
    a, b = linkmap._id("f_", base + "caching.md"), linkmap._id("f_", base + "queues.md")
    assert a != b
    assert linkmap._id("f_", "/n/x.md") == "f__n_x_md"  # short ids unchanged


# ------------------------------------------------------------------ markdown
def test_dollar_amounts_are_not_math() -> None:
    assert "<em>" not in inline("It costs $5 per GB and $10 per TB")
    assert inline("$O(1)$ and $N$") == "<em>O(1)</em> and <em>N</em>"


def test_markdown_false_tables_lists_and_nul() -> None:
    assert "<table>" not in to_html("|x| is the absolute value\n\nNext")
    assert "<table>" in to_html("| a | b |\n|---|---|\n| 1 | 2 |")
    mixed = to_html("- a\n- b\n1. one").replace("\n", "")
    assert mixed == "<ul><li>a</li><li>b</li></ul><ol><li>one</li></ol>"
    nested = to_html("- a\n  - b\n- c").replace("\n", "")
    assert nested == "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>"
    assert inline("a\x007\x00b") == "a7b"


# ------------------------------------------------------------------ articles
LONG = "This sentence is long enough to count as a real block."


def test_article_text_without_end_tags() -> None:
    page = f"<article><p>{LONG}<p>{LONG} 2<ul><li>{LONG} 3<li>{LONG} 4</ul></article>"
    assert article.main_text(page).splitlines() == [
        LONG,
        f"{LONG} 2",
        f"{LONG} 3",
        f"{LONG} 4",
    ]


def test_truncated_gzip_falls_back_to_the_teaser() -> None:
    item = Item(
        "src", "blog", "t", "https://x", dt.date(2026, 11, 20), summary="teaser"
    )

    def get(_url: str) -> bytes:
        return gzip.decompress(gzip.compress(b"x" * 100)[:20])

    assert article.full_text(item, get) == "teaser"


# ------------------------------------------------------------------ notes add
def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_second_notes_folder_keeps_commit_and_push(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert _cli(paths, "notes", "add", str(a), "--no-commit", "--push") == 0
    assert _cli(paths, "notes", "add", str(b)) == 0
    cfg = cfgmod.load(paths)
    assert (cfg.notes_commit, cfg.notes_push) == (False, True)
    assert _cli(paths, "notes", "add", str(b), "--commit", "--no-push") == 0
    cfg = cfgmod.load(paths)
    assert (cfg.notes_commit, cfg.notes_push) == (True, False)


# ------------------------------------------------------------------ doctor etc.
class _Odd:
    label = "ollama"

    def version(self) -> str:
        raise ValueError("Expecting value: line 1 column 1")  # not Ollama

    def installed(self) -> list[dict[str, Any]]:
        return []


def _checks(**kw: Any) -> dict[str, doctor.Check]:
    args: dict[str, Any] = dict(
        ram=16,
        browser="/c",
        scheduled=True,
        notifier_app=True,
        constrained_power=False,
        eval_left=0,
        per_answer_s=None,
        questions=5,
        budget_minutes=25,
    )
    args.update(kw)
    return {c.name: c for c in doctor.checks(_Odd(), **args)}


def test_doctor_reports_a_foreign_runtime_and_unknown_eval() -> None:
    rows = _checks(eval_left=-1)
    assert rows["model runtime"].state == "fail"
    assert rows["model eval"].state == "warn"
    assert "every model measured" not in rows["model eval"].found


def test_reader_ignores_empty_sync_dir(tmp_path: Path) -> None:
    assert reader.sync_dirs(tmp_path, ["", "  ", str(tmp_path / "d")]) == [
        tmp_path / "d"
    ]


def test_notifier_recreates_a_deleted_notify_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path / "home")
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    monkeypatch.setattr(notifier, "ensure_app", lambda *_a: tmp_path / "App.app")
    ran: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    n = notifier.post(
        paths,
        [("t", "b")],
        open_target=[tmp_path / "x"],
        run=run,
        now=dt.datetime(2026, 11, 25, 20, 0),
    )
    assert n == 1 and notifier.queue_file(paths).is_file()


def test_loose_ordered_list_keeps_counting() -> None:
    from workgraph.agents.study import markdown

    md = "1. **A**\n   * a1\n\n2. **B**\n   * b1\n\n3. C\n\nafter\n\n5. five"
    html = markdown.to_html(md)
    assert html.count("<ol") == 2  # one list for 1-3; the paragraph ends it
    assert '<ol start="5">' in html and "<p>after</p>" in html
