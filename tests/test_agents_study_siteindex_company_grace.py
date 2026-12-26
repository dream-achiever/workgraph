# SPDX-License-Identifier: Apache-2.0
"""A company site's index is not dropped because one run's site list missed it.

2026-12-25 21:43: a timing script patched ``crawl.candidates`` to two hosts and
ran ``run.run`` on the real hub; ``discard.company_leftovers`` sent the indexes
of 15 company sites to the Trash (mistral.ai's 40 /news posts among them)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import discard, store

T0 = dt.datetime(2026, 12, 25, 21, 43)


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    (tmp_path / ".Trash").mkdir()
    for h in ("mistral.ai", "langchain.com", "highscalability.com"):
        with store.connect(paths, h) as con:
            store.save_page(
                con, {"url": f"https://{h}/news/x", "status": "ok", "text": "t"}
            )
    return paths


def _site(host: str) -> dict[str, str]:
    return {"host": host, "url": f"https://{host}/"}


def test_one_cut_down_site_list_drops_no_company_index(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    gone = discard.company_leftovers(paths, [_site("highscalability.com")], T0)
    assert gone == {}
    assert store.hosts(paths) == ["highscalability.com", "langchain.com", "mistral.ai"]


def test_a_site_back_in_the_list_is_forgotten(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    discard.company_leftovers(paths, [_site("highscalability.com")], T0)
    every = [_site(h) for h in ("highscalability.com", "langchain.com", "mistral.ai")]
    assert discard.company_leftovers(paths, every, T0 + dt.timedelta(minutes=17)) == {}
    # missing again a day later: the clock starts again, nothing goes yet
    later = T0 + dt.timedelta(hours=30)
    assert discard.company_leftovers(paths, [_site("highscalability.com")], later) == {}
    assert len(store.hosts(paths)) == 3


def test_missing_for_the_whole_grace_drops_it(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    keep = [_site("highscalability.com"), _site("langchain.com")]
    assert discard.company_leftovers(paths, keep, T0) == {}
    assert discard.company_leftovers(paths, keep, T0 + dt.timedelta(hours=23)) == {}
    gone = discard.company_leftovers(paths, keep, T0 + dt.timedelta(hours=24))
    assert list(gone) == ["mistral.ai"]
    assert store.hosts(paths) == ["highscalability.com", "langchain.com"]
    assert discard.missing_file(paths).read_text(encoding="utf-8").strip() == "{}"


def test_grace_zero_drops_at_once_as_before(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    gone = discard.company_leftovers(paths, [_site("highscalability.com")], T0, 0)
    assert sorted(gone) == ["langchain.com", "mistral.ai"]
    assert not discard.missing_file(paths).exists()
