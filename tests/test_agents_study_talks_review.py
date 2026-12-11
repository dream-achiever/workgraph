# SPDX-License-Identifier: Apache-2.0
"""``talks_channels = subscriptions``: your YouTube subscriptions feed the
talk finder; the review unsubscribes only channels judged off-goal by
meaning on the channel and every recent video; you can always resubscribe."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import talks_discover as disc
from workgraph.agents.study import talks_review as tr
from workgraph.agents.study import youtube_subs as ys

DAY = dt.date(2026, 12, 11)
A, B, C = "UC" + "a" * 22, "UC" + "b" * 22, "UC" + "c" * 22


def _renderer(cid: str, title: str, desc: str) -> dict[str, Any]:
    return {
        "channelRenderer": {
            "channelId": cid,
            "title": {"simpleText": title},
            "descriptionSnippet": {"runs": [{"text": desc}]},
            "navigationEndpoint": {
                "browseEndpoint": {"canonicalBaseUrl": f"/@{title}"}
            },
            "subscribeButton": {"x": [
                {"unsubscribeEndpoint": {"channelIds": [cid], "params": "UNSUB"}},
                {"subscribeEndpoint": {"channelIds": [cid], "params": "SUB"}},
            ]},
        }
    }  # fmt: skip


def _page(*chs: tuple[str, str, str]) -> str:
    data = {"contents": [_renderer(*c) for c in chs]}
    return (
        '<script>ytcfg.set({"INNERTUBE_CLIENT_VERSION":"2.2026","INNERTUBE_API_KEY":'
        f'"k-1"}});</script><script>var ytInitialData = {json.dumps(data)};</script>'
    )


def _feed(*titles: str) -> bytes:
    entries = "".join(
        f"<entry><yt:videoId>v{i}</yt:videoId><title>{t}</title>"
        f"<media:group><media:description>d</media:description></media:group></entry>"
        for i, t in enumerate(titles)
    )
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
        f'xmlns:media="http://search.yahoo.com/mrss/">{entries}</feed>'
    ).encode()


class Judge:
    """keep: 'sharding' in the text; 'wait': goal-check; else off-goal."""

    why_not = ""

    def fit(self, url: str, title: str, text: str, kind: str = "") -> dict[str, Any]:
        t = f"{title} {text}".lower()
        if "wait" in t:
            return {"verdict": "goal-check"}
        return {"verdict": "keep" if "sharding" in t else "off-goal"}


def _subs(paths: HubPaths) -> None:
    page = ys.parse(_page((A, "Systems", "sharding talks"), (B, "Cooking", "pasta"),
                          (C, "Mixed", "vlogs")))  # fmt: skip
    tr.refresh(paths, Path("/x"), today=DAY, fetch_subs=lambda h, p: page)


FEEDS = {
    A: _feed("intro"),
    B: _feed("pasta", "pizza"),
    C: _feed("vlog", "Sharding 101"),
}


def _get(url: str) -> bytes:
    return FEEDS[url.rsplit("=", 1)[-1]]


def test_parse_reads_channels_and_client() -> None:
    page = ys.parse(_page((A, "Systems", "sharding talks")))
    assert page["client_version"] == "2.2026" and page["api_key"] == "k-1"
    assert page["channels"] == [
        {"id": A, "title": "Systems", "handle": "/@Systems",
         "description": "sharding talks", "unsubscribe": "UNSUB", "subscribe": "SUB"}
    ]  # fmt: skip


def test_auth_header_is_the_page_hash() -> None:
    import hashlib

    want = hashlib.sha1(b"100 sid https://www.youtube.com").hexdigest()
    assert ys.auth_header("sid", now=100) == f"SAPISIDHASH 100_{want}"


def test_subscriptions_replace_the_defaults(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    got = disc.channels(paths, "subscriptions")
    assert got == [f"https://www.youtube.com/channel/{c}" for c in (A, B, C)]
    assert disc.channels(paths) == list(disc.DEFAULTS)  # the old mode unchanged


def test_review_unsubscribes_only_all_off_goal_channels(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    gone: list[str] = []

    def unsub(home: Path, ch: dict[str, Any], page: dict[str, Any], prof: str) -> bool:
        gone.append(ch["id"])
        assert ch["unsubscribe"] == "UNSUB" and page["api_key"] == "k-1"
        return True

    got = tr.review(paths, Judge(), Path("/x"), _get, today=DAY, unsubscribe=True,
                    unsub=unsub)  # fmt: skip
    # A: the channel fits; C: one recent video fits; B: nothing fits
    assert got["keep"] == 2 and got["off-goal"] == 1 and gone == [B]
    data = disc._load(paths)
    assert B not in data["subs"] and data["unsubscribed"][0]["id"] == B
    assert f"https://www.youtube.com/channel/{B}" not in disc.channels(
        paths, "subscriptions"
    )
    # reviewed channels wait REVIEW_DAYS before the next review
    again = tr.review(paths, Judge(), Path("/x"), _get, today=DAY, unsub=unsub)
    assert again["judged"] == 0


def test_review_without_unsubscribe_only_drops_from_the_finder(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    got = tr.review(paths, Judge(), Path("/x"), _get, today=DAY,
                    unsub=lambda *a: (_ for _ in ()).throw(AssertionError))  # fmt: skip
    assert got["off-goal"] == 1 and got["unsubscribed"] == 0
    assert B in disc._load(paths)["subs"]
    assert f"https://www.youtube.com/channel/{B}" not in disc.channels(
        paths, "subscriptions"
    )


def test_no_model_never_calls_a_channel_off_goal(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    FEEDS[B] = _feed("wait", "pasta")
    try:
        got = tr.review(paths, Judge(), Path("/x"), _get, today=DAY, unsubscribe=True,
                        unsub=lambda *a: True)  # fmt: skip
    finally:
        FEEDS[B] = _feed("pasta", "pizza")
    assert got["unsubscribed"] == 0 and got["goal-check"] == 1
    # undecided channels are tried again on the next run
    assert tr.review(paths, Judge(), Path("/x"), _get, today=DAY)["judged"] == 1
    assert tr.review(paths, None, Path("/x"), _get, today=DAY)["judged"] == 0


def test_resubscribe_and_your_own_resubscription_win(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    tr.review(paths, Judge(), Path("/x"), _get, today=DAY, unsubscribe=True,
              unsub=lambda *a: True)  # fmt: skip
    assert tr.resubscribe(paths, B, Path("/x"), sub_fn=lambda *a: True)
    data = disc._load(paths)
    assert B in data["subs"] and data["review"][B]["by"] == "you"
    later = DAY + dt.timedelta(days=tr.REVIEW_DAYS + 5)
    assert tr.review(paths, Judge(), Path("/x"), _get, today=later)["off-goal"] == 0

    # unsubscribed by the review, then subscribed again on YouTube by you
    paths2 = HubPaths(home=tmp_path / "two")
    _subs(paths2)
    tr.review(paths2, Judge(), Path("/x"), _get, today=DAY, unsubscribe=True,
              unsub=lambda *a: True)  # fmt: skip
    _subs_force = ys.parse(_page((B, "Cooking", "pasta")))
    tr.refresh(paths2, Path("/x"), today=DAY, force=True,
               fetch_subs=lambda h, p: _subs_force)  # fmt: skip
    data = disc._load(paths2)
    assert data["review"][B]["by"] == "you" and data["unsubscribed"] == []


def test_config_defaults_keep_the_old_behaviour(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.talks_channels == "defaults" and cfg.talks_unsubscribe is False
    cfg.talks_channels, cfg.talks_unsubscribe = "subscriptions", True
    cfgmod.save(paths, cfg)
    cfg = cfgmod.load(paths)
    assert cfg.talks_channels == "subscriptions" and cfg.talks_unsubscribe is True


class WordJudge(Judge):
    """Words keep 'agents' (an advert's keyword); meaning keeps only 'sharding'."""

    def __init__(self, model: bool = True) -> None:
        self.model = model

    def fit(self, url: str, title: str, text: str, kind: str = "",
            meaning_only: bool = False) -> dict[str, Any]:  # fmt: skip
        t = f"{title} {text}".lower()
        if "agents" in t and not meaning_only:
            return {"verdict": "keep"}
        if meaning_only and not self.model:
            return {"verdict": "goal-check"}
        return {"verdict": "keep" if "sharding" in t else "off-goal"}


def test_strict_review_needs_meaning_and_rejudges_word_keeps(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    FEEDS[B] = _feed("AI agents course ad", "pasta")
    try:
        loose = tr.review(paths, WordJudge(), Path("/x"), _get, today=DAY)
        assert loose["off-goal"] == 0  # a keyword kept the cooking channel
        # strict: word verdicts are due again at once; no model -> kept as is
        wait = tr.review(paths, WordJudge(model=False), Path("/x"), _get, today=DAY,
                         strict=True)  # fmt: skip
        assert wait["goal-check"] == 3 and wait["off-goal"] == 0
        assert disc._load(paths)["review"][B]["verdict"] == "keep"
        got = tr.review(paths, WordJudge(), Path("/x"), _get, today=DAY, strict=True)
    finally:
        FEEDS[B] = _feed("pasta", "pizza")
    data = disc._load(paths)
    assert got["off-goal"] == 1 and data["review"][B]["rule"] == disc.STRICT
    # judged under strict: not due again until REVIEW_DAYS
    assert tr.review(paths, WordJudge(), Path("/x"), _get, today=DAY,
                     strict=True)["judged"] == 0  # fmt: skip


def test_strict_review_leaves_pinned_verdicts(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _subs(paths)
    data = disc._load(paths)
    for cid in (A, B, C):
        data["review"][cid] = {"verdict": "keep", "day": "9999-12-31", "by": "you"}
    disc._save(paths, data)
    assert tr.review(paths, WordJudge(), Path("/x"), _get, today=DAY,
                     strict=True)["judged"] == 0  # fmt: skip
