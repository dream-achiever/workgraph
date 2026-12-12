# SPDX-License-Identifier: Apache-2.0
"""A bot check (AWS WAF ``x-amzn-waf-action: challenge``, 202 with an empty
body: levels.fyi) is a blocked page, not an empty one: before, it was stored
as ``short`` and never tried again."""

from __future__ import annotations

import pytest

from test_agents_study_siteindex_resilience import _Rend
from workgraph.agents.study import feeds
from workgraph.agents.study import siteindex_crawl as crawl

URL = "https://www.levels.fyi/blog/interview-guides/"


def test_a_waf_challenge_raises_a_403_bot_check() -> None:
    with pytest.raises(feeds.BotChallenge) as got:
        feeds.bot_check(URL, {"x-amzn-waf-action": "challenge"}, b"")
    assert got.value.code == 403
    assert crawl._status(got.value) == "blocked"
    with pytest.raises(feeds.BotChallenge):
        feeds.bot_check(URL, {"x-amzn-waf-action": "captcha"}, b"<html>")


def test_a_normal_answer_is_not_a_bot_check() -> None:
    feeds.bot_check(URL, {}, b"")  # an empty page is just empty
    feeds.bot_check(URL, {"Content-Type": "text/html"}, b"<html>ok</html>")
    feeds.bot_check(URL, {"x-amzn-waf-action": "allow"}, b"<html>ok</html>")


def test_the_browser_gets_one_try_at_a_bot_check() -> None:
    r = _Rend()

    def base(url: str) -> bytes:
        raise feeds.BotChallenge(url, "challenge")

    get = r.wrap({"host": "www.levels.fyi"}, base)
    assert get(URL) == b"<html>rendered</html>"
    assert r.done == [URL]


def test_a_bot_check_the_browser_cannot_pass_stays_blocked() -> None:
    class _Fails(_Rend):
        def render(self, url: str) -> bytes:
            self.done.append(url)
            raise RuntimeError("timed out")

    r = _Fails()

    def base(url: str) -> bytes:
        raise feeds.BotChallenge(url, "challenge")

    with pytest.raises(feeds.BotChallenge) as got:
        r.wrap({"host": "www.levels.fyi"}, base)(URL)
    assert crawl._status(got.value) == "blocked" and r.done == [URL]
