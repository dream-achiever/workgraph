# SPDX-License-Identifier: Apache-2.0
"""Fetch and parse study sources: RSS, Atom, sitemaps, HF daily papers (§13).

Everything fetched is untrusted: only http(s), at most ``MAX_BYTES``, gzip
handled, and XML with a DTD or entity declaration is refused before parsing
(no entity-expansion bombs). Text is whitespace-collapsed and HTML-stripped;
it is shown escaped and only ever reaches local models as data.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import http.client
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_BYTES = 3_000_000
TIMEOUT_S = 20
# one body, start to end: TIMEOUT_S is per read, so a server that sends a few
# bytes every few seconds never trips it (the study job hung 45 min on one
# page three runs in a row, 2026-12-11)
BODY_TIMEOUT_S = 60.0
_CHUNK = 65_536
UA = "Mozilla/5.0 (Macintosh) workgraph-study/1.0"

Fetch = Callable[[str], bytes]


def read_body(
    resp: Any,
    limit: int,
    total_s: float = BODY_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """At most ``limit`` bytes of ``resp`` in at most ``total_s`` seconds,
    else ``TimeoutError`` (an ``OSError``: "network, try again later"). A
    response without ``read1`` (a test double) is read in one call, as before."""
    read1 = getattr(resp, "read1", None)
    if read1 is None:
        return bytes(resp.read(limit))
    end = clock() + total_s
    parts: list[bytes] = []
    size = 0
    while size < limit:
        chunk = read1(min(_CHUNK, limit - size))  # returns what has arrived
        if not chunk:
            break
        parts.append(chunk)
        size += len(chunk)
        if clock() > end:
            raise TimeoutError(f"response body took over {total_s:.0f} s")
    return b"".join(parts)


@dataclass
class Item:
    source: str
    tier: str
    title: str
    url: str
    date: dt.date
    summary: str = ""
    content: str = ""  # full text when the feed carries it
    extra: dict[str, Any] = field(default_factory=dict)


def public_url(url: str) -> str:
    """``url`` when it is http(s) to a public internet host, else ValueError.

    Feed items (Hacker News, Medium) name URLs chosen by strangers; without
    this a link to localhost, the LAN or a cloud metadata address
    (169.254.169.254) would be fetched from the developer's Mac (SSRF).
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError(f"not an http(s) URL: {url[:60]}")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or None)
    except OSError as exc:
        raise ValueError(f"cannot resolve {parts.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError(f"{parts.hostname} is not a public address")
    return url


# characters a URL path or query may carry as they are; "%" keeps escapes
_URL_SAFE = "/%:@!$&'()*+,;=-._~?#[]"


def wire_url(url: str) -> str:
    """``url`` with non-ASCII characters percent-encoded (UTF-8), as a browser
    sends it. urllib refuses them with UnicodeEncodeError, saved as a
    "network" failure: genai.owasp.org's translated pages (2026-12-12)."""
    if url.isascii():
        return url
    p = urllib.parse.urlsplit(url)
    netloc = p.netloc
    if not netloc.isascii():
        # encode the host name alone: IDNA over "user@host:port" could send
        # the request to another host than public_url checked
        user, _, hostport = netloc.rpartition("@")
        host = p.hostname or ""
        port = f":{p.port}" if p.port else ""
        if not hostport.isascii():
            hostport = host.encode("idna").decode("ascii") + port
        if user:
            hostport = urllib.parse.quote(user, safe=_URL_SAFE) + "@" + hostport
        netloc = hostport
    return urllib.parse.urlunsplit(
        (
            p.scheme,
            netloc,
            urllib.parse.quote(p.path, safe=_URL_SAFE),
            urllib.parse.quote(p.query, safe=_URL_SAFE),
            urllib.parse.quote(p.fragment, safe=_URL_SAFE),
        )
    )


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        public_url(newurl)  # every hop must be public too
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirect)


class BotChallenge(urllib.error.HTTPError):
    """A bot check instead of the page (AWS WAF ``x-amzn-waf-action:
    challenge``: 202 with an empty body). A 403 to callers: the page is
    blocked, not empty; a browser may still pass the check."""

    def __init__(self, url: str, action: str) -> None:
        super().__init__(url, 403, f"bot check ({action})", None, None)  # type: ignore[arg-type]
        self.close()  # no body to read: never left open when it is caught


def bot_check(url: str, headers: Any, data: bytes) -> None:
    """Raise :class:`BotChallenge` when the answer is a bot check."""
    action = str(headers.get("x-amzn-waf-action", "") or "").strip().lower()
    if action in ("challenge", "captcha") or (action and not data):
        raise BotChallenge(url, action)


def too_large(data: bytes, content_type: str, cut: bool) -> bytes:
    """``data`` read with a limit of ``MAX_BYTES + 1``: over the limit, a web
    page is cut to ``MAX_BYTES`` when ``cut`` (its text comes first; the rest
    is mostly inlined pictures: transformer-circuits.pub papers are 3-42 MB,
    2026-12-12), anything else raises ``ValueError`` as before."""
    if len(data) <= MAX_BYTES:
        return data
    if cut and "html" in content_type.lower():
        return data[:MAX_BYTES]
    raise ValueError("response too large")


def fetch(url: str, private: dict[str, str] | None = None, cut: bool = False) -> bytes:
    """GET a public URL. ``private`` headers (a sign-in cookie) are sent to
    this URL only: a redirect never carries them to the next hop. ``cut``: a
    web page over ``MAX_BYTES`` is cut, not refused (``too_large``)."""
    wire = public_url(wire_url(url))  # check the URL that is sent
    req = urllib.request.Request(
        wire,
        headers={
            "User-Agent": UA,
            "Accept": "application/rss+xml, application/atom+xml, "
            "application/xml, text/xml, application/json, text/html;q=0.8, */*;q=0.5",
            "Accept-Encoding": "gzip",
        },
    )
    for name, value in (private or {}).items():
        req.add_unredirected_header(name, value)
    try:
        with _OPENER.open(req, timeout=TIMEOUT_S) as resp:
            data: bytes = read_body(resp, MAX_BYTES + 1)
            encoding = resp.headers.get("Content-Encoding", "")
            ctype = str(resp.headers.get("Content-Type", "") or "")
            bot_check(url, resp.headers, data)
    except http.client.HTTPException as exc:  # IncompleteRead, bad status line
        raise OSError(f"{url}: {type(exc).__name__}") from exc
    data = too_large(data, ctype, cut)
    if encoding == "gzip" or data[:2] == b"\x1f\x8b":
        data = gunzip(data, MAX_BYTES * 4)
    return data


def gunzip(data: bytes, limit: int) -> bytes:
    """At most ``limit`` bytes of a gzip body (no decompression bomb); a
    truncated body gives what arrived, a corrupt one a ValueError."""
    try:
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, limit)
    except zlib.error as exc:
        raise ValueError(f"bad gzip body: {exc}") from exc


_TAG = re.compile(r"<[^>]+>")


def text_of(fragment: str) -> str:
    """HTML fragment -> plain text."""
    no_code = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", fragment)
    return " ".join(html.unescape(_TAG.sub(" ", no_code)).split())


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


# a DOCTYPE before the root element (a "<!DOCTYPE html>" inside an article's
# escaped content is text, not a declaration)
_PROLOG_DTD = re.compile(rb"^\s*(?:<\?.*?\?>\s*|<!--.*?-->\s*)*<!doctype", re.S)


def safe_xml(data: bytes) -> ET.Element:
    """Parse untrusted XML. Entity attacks (billion laughs, XXE) need a DTD or
    an entity declaration; any document carrying one is refused first, and
    expat never fetches external entities, so stdlib parsing is safe here."""
    low = data.lower()
    if _PROLOG_DTD.match(low[:8192]) or b"<!entity" in low:
        raise ValueError("XML with a DTD or entities is refused")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:  # a SyntaxError, not a ValueError
        raise ValueError(f"not XML: {exc}") from exc


def parse_date(text: str) -> dt.date | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return email.utils.parsedate_to_datetime(text).date()
    except (TypeError, ValueError, IndexError):
        return None


def _child(el: ET.Element, *names: str) -> ET.Element | None:
    for c in el:
        if _local(c.tag) in names:
            return c
    return None


def _text(el: ET.Element | None) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def parse_feed(data: bytes, source: str, tier: str) -> list[Item]:
    """RSS 2.0 or Atom entries with a title, a link and a date."""
    root = safe_xml(data)
    out: list[Item] = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = " ".join(_text(_child(el, "title")).split())
        link_el = _child(el, "link")
        link = _text(link_el) or (
            link_el.get("href", "") if link_el is not None else ""
        )
        for c in el:  # Atom: prefer rel="alternate"
            if _local(c.tag) == "link" and c.get("rel", "alternate") == "alternate":
                link = c.get("href") or link
                break
        date = parse_date(_text(_child(el, "pubdate", "published", "updated", "date")))
        if not title or not link.startswith(("https://", "http://")) or not date:
            continue
        summary = text_of(_text(_child(el, "description", "summary")))[:800]
        content = text_of(_text(_child(el, "encoded", "content")))
        out.append(Item(source, tier, title, link, date, summary, content))
    return out


def parse_sitemap(data: bytes, source: str, tier: str, paths: list[str]) -> list[Item]:
    """Dated URLs under ``paths``; the title comes from the URL slug."""
    root = safe_xml(data)
    out: list[Item] = []
    for el in root.iter():
        if _local(el.tag) != "url":
            continue
        loc = _text(_child(el, "loc"))
        date = parse_date(_text(_child(el, "lastmod")))
        if not loc or not date or not any(p in loc for p in paths):
            continue
        slug = loc.rstrip("/").rsplit("/", 1)[-1]
        title = slug.replace("-", " ").strip().capitalize()
        if title:
            out.append(Item(source, tier, title, loc, date))
    return out


def parse_hf_papers(data: bytes, source: str, tier: str) -> list[Item]:
    rows = json.loads(data.decode("utf-8"))
    out: list[Item] = []
    for row in rows if isinstance(rows, list) else []:
        p = row.get("paper") if isinstance(row, dict) else None
        if not isinstance(p, dict) or not p.get("id") or not p.get("title"):
            continue
        date = parse_date(str(p.get("publishedAt") or ""))
        if date is None:
            continue
        out.append(
            Item(
                source,
                tier,
                " ".join(str(p["title"]).split()),
                f"https://huggingface.co/papers/{p['id']}",
                date,
                " ".join(str(p.get("summary") or "").split())[:800],
                " ".join(str(p.get("summary") or "").split()),
                {"upvotes": int(p.get("upvotes") or 0)},
            )
        )
    return out


def read_source(
    src: dict[str, Any], today: dt.date, days: int, get: Fetch = fetch
) -> list[Item]:
    """Items of one registry source from the last ``days`` days."""
    kind, name, tier = src.get("kind", "rss"), src["name"], src["tier"]
    since = today - dt.timedelta(days=days)
    items: list[Item] = []
    if kind == "hf-papers":
        for back in range(min(days, 14)):  # one request per day
            day = today - dt.timedelta(days=back)
            try:
                raw = get(str(src["url"]).format(day=day.isoformat()))
            except (OSError, ValueError):
                continue
            items += parse_hf_papers(raw, name, tier)
    elif kind == "sitemap":
        items = parse_sitemap(get(src["url"]), name, tier, list(src.get("paths") or []))
    else:
        items = parse_feed(get(src["url"]), name, tier)
    return [i for i in items if since <= i.date <= today]


_ALT = re.compile(r"<link[^>]+type=[\"']application/(?:rss|atom)\+xml[\"'][^>]*>", re.I)
_HREF = re.compile(r"href=[\"']([^\"']+)[\"']", re.I)


def discover_feed(site: str, get: Fetch = fetch) -> str:
    """The feed a site's home page advertises (``<link rel=alternate>``), or ""."""
    try:
        page = get(site).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""
    for tag in _ALT.findall(page):
        m = _HREF.search(tag)
        if m:
            href = html.unescape(m.group(1))
            return urllib.parse.urljoin(site, href)
    return ""
