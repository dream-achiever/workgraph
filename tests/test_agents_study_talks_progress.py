# SPDX-License-Identifier: Apache-2.0
"""``study talks progress``: per YouTube channel, how many videos are done,
queued, failed, set aside; talks queued before channels were kept get their
channel the next time ``discover`` reads that channel's feed."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_talks, talks
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import talks_discover as disc
from workgraph.agents.study import talks_progress as tp

DAY = dt.date(2026, 12, 11)
CID = "UC" + "a" * 22
CH = disc.DEFAULTS[0]


def _feed(*videos: tuple[str, str]) -> bytes:
    entries = "".join(
        f"<entry><yt:videoId>{vid}</yt:videoId><title>{title}</title></entry>"
        for vid, title in videos
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns="http://www.w3.org/2005/Atom">{entries}</feed>""".encode()


def _get(feed: bytes) -> Any:
    def get(url: str) -> bytes:
        if url.startswith(disc.FEED):
            return feed
        return f'<html>"externalId":"{CID}"</html>'.encode()

    return get


class Judge:
    def fit(self, url: str, title: str, text: str, kind: str = "page",
            meaning_only: bool = False) -> dict[str, Any]:  # fmt: skip
        return {"verdict": "keep" if "sharding" in title.lower() else "off-goal"}


def _one_channel(paths: HubPaths) -> None:
    for c in disc.DEFAULTS[1:]:
        disc.follow(paths, c, remove=True)


def _url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def test_add_keeps_the_channel_and_fills_it_in_later(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    row, new = talks.add(paths, _url("a"), "A", source="channel", channel=CH)
    assert new and row["channel"] == CH
    old, _ = talks.add(paths, _url("b"), "B", source="channel")
    assert "channel" not in old  # unchanged when no channel is given
    talks.add(paths, _url("b"), channel=CH)
    assert talks.load(paths)[1]["channel"] == CH
    other = "https://www.youtube.com/@other"
    talks.add(paths, _url("b"), channel=other)  # a known channel is kept
    assert talks.load(paths)[1]["channel"] == CH
    assert talks.set_channels(paths, {_url("a"): other}) == 0


def test_discover_records_channels_and_backfills_old_talks(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _one_channel(paths)
    talks.add(paths, _url("old"), "Sharding old", source="channel")  # no channel
    feed = _feed(("old", "Sharding old"), ("new", "Sharding new"), ("x", "Cooking"))
    disc.discover(paths, Judge(), get=_get(feed), today=DAY)
    by_url = {r["url"]: r for r in talks.load(paths)}
    assert by_url[_url("old")]["channel"] == CH
    assert by_url[_url("new")]["channel"] == CH
    assert disc._load(paths)["seen"][_url("x")]["channel"] == CH


def test_progress_counts_per_channel(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _one_channel(paths)
    talks.add(paths, _url("old"), "Sharding old", source="channel")
    feed = _feed(("old", "Sharding old"), ("new", "Sharding new"), ("x", "Cooking"))
    disc.discover(paths, Judge(), get=_get(feed), today=DAY)
    rows = talks.load(paths)
    rows[0]["state"] = "done"
    talks.save(paths, rows)
    talks.add(paths, _url("mine"), "Mine")  # by hand
    talks.add(paths, _url("lost"), "Lost", source="channel")  # feed moved on
    got = {r["channel"]: r for r in tp.progress(paths)}
    ch = got[CH]
    assert (ch["done"], ch["queued"], ch["off-goal"], ch["videos"]) == (1, 1, 1, 3)
    assert ch["share"] == 0.5
    assert got[tp.BY_HAND]["queued"] == 1 and got[tp.UNKNOWN]["queued"] == 1
    assert [r["channel"] for r in tp.progress(paths, match="nomatch")] == []
    assert any(r["videos"] == 0 for r in tp.progress(paths, every=True)) is False


def test_progress_every_lists_quiet_channels_and_uses_subscription_titles(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    data = disc._load(paths)
    data["subs"] = {CID: {"title": "Sharding Talks"}}
    disc._save(paths, data)
    url = f"https://www.youtube.com/channel/{CID}"
    assert tp.channel_name(url, data) == "Sharding Talks"
    assert tp.channel_name("https://www.youtube.com/@usenix", data) == "@usenix"
    rows = tp.progress(paths, "subscriptions", every=True)
    assert [(r["name"], r["videos"], r["share"]) for r in rows] == [
        ("Sharding Talks", 0, 0.0)
    ]
    assert tp.progress(paths, "subscriptions") == []


def test_cli_progress_table_and_json(tmp_path: Path, capsys: Any) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.StudyConfig()
    args = argparse.Namespace(talks_command="progress", name="", all=False, json=False)
    assert cli_talks._talks(args, paths, cfg) == 0
    assert "no channel videos yet" in capsys.readouterr().out
    talks.add(paths, _url("a"), "A", source="channel", channel=CH)
    talks.add(paths, _url("b"), "B", source="channel")
    assert cli_talks._talks(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "usenix" in out.lower() or CH.rsplit("/", 1)[-1] in out
    assert "1 videos were queued before channels were kept" in out
    args.json = True
    assert cli_talks._talks(args, paths, cfg) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["channel"] for r in rows} == {CH, tp.UNKNOWN}
    args.json, args.all = False, True  # quiet channels listed, not counted
    assert cli_talks._talks(args, paths, cfg) == 0
    assert "1 channels with videos (of" in capsys.readouterr().out
