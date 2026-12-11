# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import talks_catalog as cat
from workgraph.agents.study import talks_discover as disc


def test_sync_follows_catalog_and_defaults_in_subscriptions_mode(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    added = cat.sync(paths, "subscriptions")
    chans = disc.channels(paths, "subscriptions")
    assert set(disc.DEFAULTS) <= set(chans)
    assert "https://www.youtube.com/@vllm-project" in chans
    assert len(added) == len(cat.urls("subscriptions")) == len(set(chans))
    assert cat.sync(paths, "subscriptions") == []  # nothing new the next run


def test_an_unfollowed_catalog_channel_is_not_followed_again(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cat.sync(paths, "subscriptions")
    url = "https://www.youtube.com/@vllm-project"
    disc.follow(paths, url, remove=True, mode="subscriptions")
    disc.follow(paths, disc.DEFAULTS[0], remove=True, mode="subscriptions")
    assert cat.sync(paths, "subscriptions") == []
    chans = disc.channels(paths, "subscriptions")
    assert url not in chans and disc.DEFAULTS[0] not in chans


def test_defaults_mode_adds_only_the_catalog(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cat.sync(paths)
    chans = disc.channels(paths)
    assert chans[: len(disc.DEFAULTS)] == list(disc.DEFAULTS)
    assert len(chans) == len(set(chans)) == len(disc.DEFAULTS) + len(cat.CATALOG)


def test_a_followed_handle_already_subscribed_is_read_once(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cid = "UC" + "a" * 22
    data = disc._load(paths)
    data["subs"][cid] = {"title": "ByteByteGo"}
    data["ids"]["https://www.youtube.com/@ByteByteGo"] = cid
    disc._save(paths, data)
    cat.sync(paths, "subscriptions")
    chans = disc.channels(paths, "subscriptions")
    assert f"https://www.youtube.com/channel/{cid}" in chans
    assert "https://www.youtube.com/@ByteByteGo" not in chans
