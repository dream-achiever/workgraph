# SPDX-License-Identifier: Apache-2.0
"""``talks_auto``: followed YouTube channels feed the talk queue with videos
that fit your goals; videos it found that stop fitting are set aside and come
back when they fit again; talks you added by hand are never touched."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_talks, kb, talks
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import talks_discover as disc

DAY = dt.date(2026, 12, 11)
CID = "UC" + "a" * 22


def _feed(*videos: tuple[str, str, str]) -> bytes:
    entries = "".join(
        f"""<entry><yt:videoId>{vid}</yt:videoId><title>{title}</title>
        <published>2026-12-10T10:00:00+00:00</published>
        <media:group><media:title>{title}</media:title>
        <media:description>{desc}</media:description></media:group></entry>"""
        for vid, title, desc in videos
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">{entries}</feed>""".encode()


class FakeJudge:
    """keep when the title or text names 'sharding', off-goal otherwise;
    ``wait`` titles answer goal-check (no model now)."""

    def __init__(self, word: str = "sharding", model: bool = True) -> None:
        self.word = word
        self.model = model  # meaning_only: False = no model may run now
        self.calls: list[str] = []
        self.meaning_only: list[bool] = []

    def fit(
        self,
        url: str,
        title: str,
        text: str,
        kind: str = "page",
        meaning_only: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(title)
        self.meaning_only.append(meaning_only)
        if "wait" in title or (meaning_only and not self.model):
            return {"verdict": "goal-check"}
        hit = self.word in f"{title} {text}".lower()
        return {"verdict": "keep" if hit else "off-goal"}


def _get(feed: bytes, pages: list[str] | None = None) -> Any:
    def get(url: str) -> bytes:
        (pages if pages is not None else []).append(url)
        if url.startswith(disc.FEED):
            return feed
        return f'<html>"externalId":"{CID}"</html>'.encode()

    return get


def _only_one_channel(paths: HubPaths) -> None:
    for c in disc.DEFAULTS[1:]:
        disc.follow(paths, c, remove=True)


def test_channel_url_forms() -> None:
    assert disc.channel_url("@usenix") == "https://www.youtube.com/@usenix"
    assert (
        disc.channel_url("https://youtube.com/@usenix/videos")
        == "https://www.youtube.com/@usenix"
    )
    assert disc.channel_url(f"www.youtube.com/channel/{CID}").endswith(CID)
    for bad in ("https://example.com/@x", "https://www.youtube.com/watch?v=1"):
        with pytest.raises(ValueError):
            disc.channel_url(bad)


def test_follow_and_unfollow_defaults_and_own(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    assert disc.channels(paths) == list(disc.DEFAULTS)
    assert disc.follow(paths, "@mychan") == ("https://www.youtube.com/@mychan", True)
    assert disc.follow(paths, "@mychan")[1] is False  # already followed
    assert disc.channels(paths)[-1] == "https://www.youtube.com/@mychan"
    assert disc.follow(paths, disc.DEFAULTS[0], remove=True)[1] is True
    assert disc.DEFAULTS[0] not in disc.channels(paths)
    disc.follow(paths, disc.DEFAULTS[0])  # following again undoes the removal
    assert disc.DEFAULTS[0] in disc.channels(paths)


def test_follow_a_default_in_subscriptions_mode(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    url = disc.DEFAULTS[0]
    assert url not in disc.channels(paths, "subscriptions")  # no subscriptions
    assert disc.follow(paths, url, mode="subscriptions") == (url, True)
    assert url in disc.channels(paths, "subscriptions")
    assert disc.follow(paths, url, mode="subscriptions")[1] is False
    assert disc.channels(paths).count(url) == 1  # defaults mode: no duplicate
    assert disc.follow(paths, url, remove=True, mode="subscriptions")[1] is True
    assert url not in disc.channels(paths, "subscriptions")


def test_parse_videos_reads_id_title_description() -> None:
    rows = disc.parse_videos(_feed(("abc", "Sharding at scale", "how we shard")))
    assert rows == [
        {
            "url": "https://www.youtube.com/watch?v=abc",
            "title": "Sharding at scale",
            "description": "how we shard",
            "date": "2026-12-10",
        }
    ]


def test_discover_queues_only_on_goal_videos(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    feed = _feed(
        ("a", "Sharding at scale", ""),
        ("b", "Cooking pasta", "a recipe"),
        ("c", "Postgres internals", "row sharding explained"),  # by description
        ("d", "wait for it", ""),
    )
    pages: list[str] = []
    got = disc.discover(paths, FakeJudge(), _get(feed, pages), today=DAY)
    assert got["queued"] == 2 and got["off-goal"] == 1 and got["goal-check"] == 1
    rows = {r["url"].rsplit("=", 1)[-1]: r for r in talks.load(paths)}
    assert set(rows) == {"a", "c"} and rows["a"]["source"] == "channel"
    # the channel id is looked up once and remembered
    again = disc.discover(paths, FakeJudge(), _get(feed, pages), today=DAY)
    assert sum(not p.startswith(disc.FEED) for p in pages) == 1
    # queued and off-goal videos are not judged again; goal-check is
    assert again["new"] == 1 and again["goal-check"] == 1
    # an off-goal video is judged again after RETRY_OFF days (goals change)
    later = DAY + dt.timedelta(days=disc.RETRY_OFF + 1)
    j = FakeJudge(word="pasta")
    disc.discover(paths, j, _get(feed), today=later)
    assert "Cooking pasta" in j.calls
    assert any(r["url"].endswith("=b") for r in talks.load(paths))


def test_discover_without_judge_keeps_everything(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    got = disc.discover(paths, None, _get(_feed(("x", "Anything", ""))), today=DAY)
    assert got["queued"] == 1


def test_a_failing_channel_does_not_stop_the_others(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)

    def get(url: str) -> bytes:
        if "usenix" in url:
            raise OSError("timeout")
        return _get(_feed(("s", "Sharding", "")))(url)

    got = disc.discover(paths, FakeJudge(), get, today=DAY)
    assert got["failed"] == 1 and got["channels"] == len(disc.DEFAULTS) - 1
    assert got["queued"] == 1  # the same video in every fake feed: queued once


def test_prune_sets_aside_found_talks_and_brings_them_back(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    disc.discover(paths, FakeJudge(), _get(_feed(("q", "Sharding", ""))), today=DAY)
    talks.add(paths, "https://www.youtube.com/watch?v=mine", "My pick")  # by hand
    # one found talk is transcribed already
    rows = talks.load(paths)
    tdir = kb.talks_dir(paths)
    tdir.mkdir(parents=True)
    f = tdir / "sharding-q.md"
    f.write_text("# Sharding\n\nconsistent hashing and sharding", encoding="utf-8")
    rows[0].update(state="done", file=str(f))
    talks.save(paths, rows)

    # just checked: nothing happens until RECHECK days pass
    assert disc.prune(paths, FakeJudge("gpu"), today=DAY)["checked"] == 1
    assert disc.prune(paths, FakeJudge("gpu"), today=DAY)["checked"] == 0
    rows = {r["url"]: r for r in talks.load(paths)}
    found = rows["https://www.youtube.com/watch?v=q"]
    assert found["state"] == "off-goal" and not f.exists()
    assert Path(found["file"]).parent == disc.off_dir(paths)  # moved, not deleted
    assert rows["https://www.youtube.com/watch?v=mine"]["state"] == "queued"

    later = DAY + dt.timedelta(days=disc.RECHECK + 1)
    assert disc.prune(paths, FakeJudge(), today=later)["back"] == 1
    found = {r["url"]: r for r in talks.load(paths)}[
        "https://www.youtube.com/watch?v=q"
    ]
    assert found["state"] == "done" and f.is_file()


def test_prune_uses_the_description_for_untranscribed_talks(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    feed = _feed(("p", "Postgres internals", "row sharding explained"))
    disc.discover(paths, FakeJudge(), _get(feed), today=DAY)
    assert disc.prune(paths, FakeJudge(), today=DAY)["set-aside"] == 0


def test_prune_without_judge_or_model_changes_nothing(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    disc.discover(paths, None, _get(_feed(("w", "wait for it", ""))), today=DAY)
    assert disc.prune(paths, None, today=DAY) == {"checked": 0, "set-aside": 0,
                                                    "back": 0}  # fmt: skip
    assert disc.prune(paths, FakeJudge(), today=DAY)["checked"] == 0
    assert talks.load(paths)[0]["state"] == "queued"


def test_talks_run_ignores_set_aside_talks(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    talks.add(paths, "https://www.youtube.com/watch?v=z", source="channel")
    rows = talks.load(paths)
    rows[0]["state"] = "off-goal"
    talks.save(paths, rows)
    got = talks.run(paths, 5, talks.Tools(which=lambda n: None), lambda m: None)
    assert got == {"done": 0, "waiting": 0, "failed": 0, "error": 0}


def test_add_without_source_keeps_the_old_row_shape(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    row, _ = talks.add(paths, "https://www.youtube.com/watch?v=old")
    assert "source" not in row


def test_scheduled_run_does_nothing_with_talks_auto_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.talks_auto is False
    args = argparse.Namespace(talks_command="run", limit=2, scheduled=True)
    assert cli_talks._talks(args, paths, cfg) == 0
    assert "talks_auto is off" in capsys.readouterr().out
    assert talks.load(paths) == []


def test_talks_auto_round_trips_and_job_is_valid(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    cfg.talks_auto = True
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).talks_auto is True
    job = disc.schedule_job()
    job.validate()
    assert job.requires == ["network"] and "network-change" in job.on
    assert "--scheduled" in job.steps[0].argv


# ---------------------------------------------------------------- talks_strict
def _short(feed: bytes, vid: str) -> bytes:
    """Mark one video of a feed as a Short (its link is /shorts/ID)."""
    tag = f"<yt:videoId>{vid}</yt:videoId>"
    link = f'<link rel="alternate" href="https://www.youtube.com/shorts/{vid}"/>'
    return feed.replace(tag.encode(), (tag + link).encode())


def test_parse_videos_marks_shorts_only() -> None:
    feed = _short(_feed(("s", "Sharding in 60s", ""), ("l", "Sharding", "")), "s")
    rows = {r["url"][-1]: r for r in disc.parse_videos(feed)}
    assert rows["s"]["short"] == "1" and "short" not in rows["l"]
    assert disc.is_short({"title": "BFS trick #Shorts"})
    assert not disc.is_short({"title": "Sharding at scale"})


def test_strict_skips_shorts_and_waits_for_the_meaning_check(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    feed = _short(
        _feed(
            ("s", "Sharding in 60s", ""),
            ("t", "Sharding #shorts", ""),
            ("a", "Sharding at scale", ""),
        ),
        "s",
    )
    # no model now: a goal word is not enough, the video waits
    j = FakeJudge(model=False)
    got = disc.discover(paths, j, _get(feed), today=DAY, strict=True)
    assert got["shorts"] == 2 and got["queued"] == 0 and got["goal-check"] == 1
    assert j.calls == ["Sharding at scale"] and j.meaning_only == [True]
    # the model hours: the meaning fits, it is queued; Shorts are not judged
    j = FakeJudge()
    got = disc.discover(paths, j, _get(feed), today=DAY, strict=True)
    assert got["queued"] == 1 and got["shorts"] == 0
    assert j.calls == ["Sharding at scale"]
    assert [r["url"][-1] for r in talks.load(paths)] == ["a"]


def test_without_strict_shorts_and_words_keep_as_before(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    feed = _short(_feed(("s", "Sharding in 60s", "")), "s")
    j = FakeJudge(model=False)
    got = disc.discover(paths, j, _get(feed), today=DAY)
    assert got["queued"] == 1 and got["shorts"] == 0 and j.meaning_only == [False]


def test_strict_prune_checks_old_talks_again_at_once(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for vid, title in (("a", "Sharding at scale"), ("b", "Sharding #shorts"),
                       ("c", "Cooking with sharding")):  # fmt: skip
        talks.add(paths, f"https://www.youtube.com/watch?v={vid}", title,
                  source="channel")  # fmt: skip
    assert disc.prune(paths, FakeJudge(), today=DAY)["checked"] == 3
    # checked today under the old rule: strict checks them again at once
    got = disc.prune(paths, FakeJudge("scale"), today=DAY, strict=True)
    assert got == {"checked": 3, "set-aside": 2, "back": 0}
    state = {r["url"][-1]: (r["state"], r["rule"]) for r in talks.load(paths)}
    assert state == {"a": ("queued", "strict"), "b": ("off-goal", "strict"),
                     "c": ("off-goal", "strict")}  # fmt: skip
    # then only every RECHECK days, as before
    assert disc.prune(paths, FakeJudge(), today=DAY, strict=True)["checked"] == 0
    # no model now: nothing changes
    rows = talks.load(paths)
    for r in rows:
        r.pop("rule")
    talks.save(paths, rows)
    got = disc.prune(paths, FakeJudge(model=False), today=DAY, strict=True)
    assert got["set-aside"] == 0 and got["back"] == 0


def test_talks_strict_round_trips(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.talks_strict is False
    cfg.talks_strict = True
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).talks_strict is True
