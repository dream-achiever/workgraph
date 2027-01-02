# SPDX-License-Identifier: Apache-2.0
"""Your YouTube subscriptions, read with your browser's sign-in.

``talks_channels = "subscriptions"`` makes the talk finder
(``talks_discover``) follow the channels you subscribe to instead of its
built-in list. No API key, OAuth app or paid service: the page
``youtube.com/feed/channels`` is fetched with the youtube.com cookies of the
browser you are signed in to (``cookies.for_host``, the same as site
sign-in) and its ``ytInitialData`` lists every channel with its
unsubscribe and subscribe calls.

``unsubscribe`` / ``subscribe`` send those calls to YouTube's own web API
(``/youtubei/v1/subscription/...``) as the page does: a ``SAPISIDHASH``
header made from the ``SAPISID`` cookie. Cookies go to youtube.com only and
are never stored or printed.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.study import feeds
from workgraph.agents.study.core import cookies

ORIGIN = "https://www.youtube.com"
PAGE = f"{ORIGIN}/feed/channels"
_DATA = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.S)
_VERSION = re.compile(r'"INNERTUBE_CLIENT_VERSION":"([\d.]+)"')
_KEY = re.compile(r'"INNERTUBE_API_KEY":"([\w-]+)"')

Get = Callable[[str, dict[str, str]], bytes]
Post = Callable[[str, dict[str, str], bytes], bytes]


class NotSignedIn(Exception):
    """No youtube.com sign-in in any browser (or the Keychain said no)."""


def _text(o: Any) -> str:
    if not isinstance(o, dict):
        return ""
    if "simpleText" in o:
        return str(o["simpleText"])
    return "".join(str(r.get("text", "")) for r in o.get("runs", []))


def _endpoint(o: Any, name: str) -> str:
    """The ``params`` of the first ``name`` endpoint inside ``o``."""
    if isinstance(o, dict):
        if name in o and isinstance(o[name], dict):
            return str(o[name].get("params") or "")
        for v in o.values():
            got = _endpoint(v, name)
            if got:
                return got
    elif isinstance(o, list):
        for v in o:
            got = _endpoint(v, name)
            if got:
                return got
    return ""


def parse(html: str) -> dict[str, Any]:
    """Channels, client version and API key from the subscriptions page."""
    m = _DATA.search(html)
    if not m:
        raise ValueError("no channel list on the page (YouTube changed it?)")
    out: list[dict[str, Any]] = []

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            c = o.get("channelRenderer")
            if isinstance(c, dict) and c.get("channelId"):
                nav = c.get("navigationEndpoint", {}).get("browseEndpoint", {})
                out.append(
                    {
                        "id": str(c["channelId"]),
                        "title": _text(c.get("title")),
                        "handle": str(nav.get("canonicalBaseUrl") or ""),
                        "description": _text(c.get("descriptionSnippet")),
                        "unsubscribe": _endpoint(c, "unsubscribeEndpoint"),
                        "subscribe": _endpoint(c, "subscribeEndpoint"),
                    }
                )
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(json.loads(m.group(1)))
    v, k = _VERSION.search(html), _KEY.search(html)
    return {
        "channels": out,
        "client_version": v.group(1) if v else "",
        "api_key": k.group(1) if k else "",
    }


def _cookies(home: Path, profile: str = "") -> dict[str, str]:
    # a command you typed, or `talks_unsubscribe` you turned on (rule 3)
    got = cookies.for_host(home, "youtube.com", profile, google=True)
    if not got.get("SAPISID") and not got.get("__Secure-3PAPISID"):
        raise NotSignedIn(
            "not signed in to YouTube in a browser (sign in, then try again)"
        )
    return got


def _get(url: str, headers: dict[str, str]) -> bytes:
    return feeds.fetch(url, headers)


def subscriptions(home: Path, profile: str = "", get: Get = _get) -> dict[str, Any]:
    """Every channel you subscribe to (one page holds them all, measured
    with 915 channels on 2026-12-11)."""
    c = _cookies(home, profile)
    html = get(PAGE, {"Cookie": cookies.header(c)}).decode("utf-8", "replace")
    return parse(html)


def auth_header(sapisid: str, now: int | None = None) -> str:
    ts = int(time.time() if now is None else now)
    digest = hashlib.sha1(f"{ts} {sapisid} {ORIGIN}".encode()).hexdigest()
    return f"SAPISIDHASH {ts}_{digest}"


def _post(url: str, headers: dict[str, str], body: bytes) -> bytes:
    feeds.public_url(url)
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_unredirected_header(k, v)
    with urllib.request.urlopen(req, timeout=feeds.TIMEOUT_S) as resp:
        data: bytes = resp.read(feeds.MAX_BYTES)
    return data


def _call(
    home: Path,
    action: str,
    channel_id: str,
    params: str,
    page: dict[str, Any],
    profile: str = "",
    post: Post = _post,
) -> bool:
    if action not in ("subscribe", "unsubscribe"):
        raise ValueError(action)
    if not re.fullmatch(r"UC[\w-]{22}", channel_id):
        raise ValueError(f"{channel_id!r} is not a channel id")
    c = _cookies(home, profile)
    sapisid = c.get("SAPISID") or c.get("__Secure-3PAPISID") or ""
    body = {
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": page.get("client_version") or "2.20260101.00.00",
                "hl": "en",
            }
        },
        "channelIds": [channel_id],
        "params": params,
    }
    key = page.get("api_key") or ""
    url = f"{ORIGIN}/youtubei/v1/subscription/{action}?prettyPrint=false" + (
        f"&key={key}" if key else ""
    )
    raw = post(
        url,
        {
            "Cookie": cookies.header(c),
            "Authorization": auth_header(sapisid),
            "X-Origin": ORIGIN,
            "Origin": ORIGIN,
            "X-Goog-AuthUser": "0",
            "Content-Type": "application/json",
            "User-Agent": feeds.UA,
        },
        json.dumps(body).encode(),
    )
    try:
        reply = json.loads(raw or b"{}")
    except ValueError:
        return False
    return "error" not in reply


def unsubscribe(
    home: Path, ch: dict[str, Any], page: dict[str, Any], profile: str = "",
    post: Post = _post,
) -> bool:  # fmt: skip
    return _call(home, "unsubscribe", ch["id"], ch.get("unsubscribe") or "CgIIARgA",
                 page, profile, post)  # fmt: skip


def subscribe(
    home: Path, ch: dict[str, Any], page: dict[str, Any], profile: str = "",
    post: Post = _post,
) -> bool:  # fmt: skip
    return _call(home, "subscribe", ch["id"], ch.get("subscribe") or "EgIIARgAUAE%3D",
                 page, profile, post)  # fmt: skip
