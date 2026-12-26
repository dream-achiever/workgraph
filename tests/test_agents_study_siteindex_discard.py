# SPDX-License-Identifier: Apache-2.0
"""Skipping a website also drops the pages already indexed from it: the
index goes to the Trash, search stops answering from it, and sites you kept
are never removed by a ``--skip-from`` file."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_discard as discard
from workgraph.agents.study import siteindex_review as rv
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store


def _index(paths: HubPaths, host: str, n: int = 2) -> None:
    with store.connect(paths, host) as con:
        for i in range(n):
            store.save_page(
                con,
                {
                    "url": f"https://{host}/p{i}",
                    "title": f"Consistent hashing {i}",
                    "status": "ok",
                    "text": "consistent hashing spreads keys over nodes",
                },
            )


def _cli(argv: list[str], paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> str:
    from workgraph.agents.study import cli
    from workgraph.agents.study import config as cfgmod

    parser = cli.argparse.ArgumentParser()
    s = parser.add_subparsers(dest="study_command")
    cli.cli_site.add_parsers(s)
    args = parser.parse_args(argv)
    assert cli.cli_site.HANDLERS["site"](args, paths, cfgmod.load(paths)) == 0
    return capsys.readouterr().out


def test_skip_moves_the_index_to_the_trash(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _index(paths, "spam.example", 3)
    gone = signin.choose(paths, "spam.example", "skip")
    assert gone == {"spam.example": 3}
    assert "spam.example" not in store.hosts(paths)  # search no longer sees it
    trashed = list(discard.TRASH().glob("workgraph-siteindex-*/spam.example/graph.db"))
    assert len(trashed) == 1  # recoverable, not destroyed


def test_other_choices_keep_the_index(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _index(paths, "good.example")
    for choice in ("public", "signin", ""):
        assert signin.choose(paths, "good.example", choice) == {}
    assert store.hosts(paths) == ["good.example"]


def test_skip_many_reports_only_indexed_sites(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _index(paths, "a.example", 2)
    gone = signin.choose_many(paths, ["a.example", "never-indexed.example"], "skip")
    assert gone == {"a.example": 2}
    assert signin.choices(paths) == {
        "a.example": "skip",
        "never-indexed.example": "skip",
    }
    assert "2 indexed pages of 1 websites moved to the Trash" in discard.summary(gone)


def test_without_a_trash_folder_the_index_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _index(paths, "a.example")
    monkeypatch.setattr(discard, "TRASH", lambda: tmp_path / "no-trash-here")
    assert discard.discard(paths, ["a.example"]) == {"a.example": 2}
    assert not store.folder(paths, "a.example").exists()
    assert not (tmp_path / "no-trash-here").exists()


def test_skip_from_file_drops_pages_but_never_a_kept_site(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(home=tmp_path)
    _index(paths, "spam.example")
    _index(paths, "kept.example")
    rv.remember_kept(paths, ["kept.example"])
    f = tmp_path / "review.txt"
    f.write_text("spam.example 1\nkept.example 1\n", encoding="utf-8")
    out = _cli(["site", "signin", "--skip-from", str(f)], paths, capsys)
    assert signin.choices(paths) == {"spam.example": "skip"}
    assert store.hosts(paths) == ["kept.example"]
    assert "left alone, you kept them: kept.example" in out
    assert "2 indexed pages of 1 websites moved to the Trash: spam.example" in out


def test_skip_one_host_on_the_command_line_reports_pages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(home=tmp_path)
    _index(paths, "spam.example")
    out = _cli(["site", "signin", "--skip", "www.spam.example"], paths, capsys)
    assert "moved to the Trash: spam.example" in out
    assert store.hosts(paths) == []


def test_sweep_drops_indexes_left_by_older_skips(tmp_path: Path) -> None:
    """A host skipped before skip dropped pages keeps no index after a sweep;
    hosts with other choices or no choice keep theirs."""
    paths = HubPaths(home=tmp_path)
    for h in ("marketplace.eclipse.org", "kept.dev", "public.dev"):
        _index(paths, h)
    signin.choices_path(paths).write_text(
        '{"marketplace.eclipse.org": "skip", "public.dev": "public", '
        '"never-indexed.com": "skip"}',
        encoding="utf-8",
    )
    assert discard.leftovers(paths) == ["marketplace.eclipse.org"]
    gone = discard.sweep(paths)
    assert gone == {"marketplace.eclipse.org": 2}
    assert store.hosts(paths) == ["kept.dev", "public.dev"]
    assert discard.sweep(paths) == {}  # nothing left to do the second time


def _deck(paths: HubPaths, sources: list[str]) -> None:
    import json

    from workgraph.agents.study.cards import srs
    from workgraph.agents.study.siteindex import practice

    deck = {
        "title": "From your websites",
        "questions": [
            {"q": f"q{i}", "source": u, "day": "2026-12-20"}
            for i, u in enumerate(sources)
        ],
    }
    practice.deck_path(paths).parent.mkdir(parents=True, exist_ok=True)
    practice.deck_path(paths).write_text(json.dumps(deck), encoding="utf-8")
    state = srs.load(paths)
    import datetime as dt

    srs.add_pack(state, practice.DECK_KEY, len(sources), dt.date(2026, 12, 20))
    srs.save(paths, state)
    prog = practice.progress(paths)
    prog["carded"] = {
        "spam.example|c:1": 1,
        "star|spam.example|u": 2,
        "good.example|c:1": 3,
    }
    prog["star_seen"] = {"spam.example": "2026-12-20", "good.example": "2026-12-20"}
    practice._write(practice.progress_path(paths), prog)


def test_skip_retires_the_sites_cards_and_keeps_card_numbers(tmp_path: Path) -> None:
    from workgraph.agents.study.cards import srs
    from workgraph.agents.study.siteindex import practice

    paths = HubPaths(home=tmp_path)
    _index(paths, "spam.example")
    _deck(
        paths,
        [
            "https://www.spam.example/a",
            "https://spam.example/b",
            "https://good.example/c",
        ],
    )
    signin.choose(paths, "spam.example", "skip")
    qs = practice._read(practice.deck_path(paths))["questions"]
    assert len(qs) == 3  # card 3 is still card 3
    assert [bool(q.get("retired")) for q in qs] == [True, True, False]
    assert "q0" not in str(qs[0])  # nothing of the dropped site is kept
    items = srs.load(paths)["items"]
    assert sorted(items) == ["deck:sites#3"]
    packs = paths.home / ".agents" / "study" / "packs"
    assert srs.question(packs, "deck:sites#1") is None
    assert srs.question(packs, "deck:sites#3") is not None  # real path
    assert practice.progress(paths)["carded"] == {"good.example|c:1": 3}
    assert practice.progress(paths)["star_seen"] == {"good.example": "2026-12-20"}


def test_skip_drops_the_site_from_topics(tmp_path: Path) -> None:
    import json

    from workgraph.agents.study.siteindex import graph

    paths = HubPaths(home=tmp_path)
    _index(paths, "spam.example")
    p = graph.topics_path(paths)
    p.write_text(
        json.dumps(
            {
                "social posts": {"spam.example": 4},
                "hashing": {"spam.example": 1, "good.example": 2},
            }
        )
    )
    signin.choose(paths, "spam.example", "skip")
    assert json.loads(p.read_text()) == {"hashing": {"good.example": 2}}
