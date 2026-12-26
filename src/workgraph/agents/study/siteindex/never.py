# SPDX-License-Identifier: Apache-2.0
"""Kinds of websites never indexed, whatever brought them in (ADR-0077 §39).

News sites, ethical-hacking companies and blogs, government sites, package
and download repositories (Maven, npm, PyPI, ...) and service-based
companies, bug trackers and affiliate or redirect links do not teach
software/AI engineering for a product-company
interview. A bookmark, a seed pack, an approved discovered source or a
company-blog swap never puts them in the index, and the next index run drops
pages already indexed (``siteindex_discard.leftovers``).

Names match on the registrable name (``ndtv`` for doctor.ndtv.com), domains
and hosts match exactly, so ``spring.io`` docs stay while ``repo.spring.io``
goes and ``maven.apache.org`` stays while ``search.maven.org`` goes.
"""

from __future__ import annotations

import re

from workgraph.agents.study.siteindex.service_cos import (
    is_service,
    registrable,
    registrable_domain,
)

NEWS_NAMES: frozenset[str] = frozenset(
    {
        "bloomberg", "reuters", "cnbc", "forbes", "businessinsider", "wsj",
        "nytimes", "washingtonpost", "theguardian", "bbc", "cnn", "economist",
        "techcrunch", "theverge", "wired", "venturebeat", "zdnet", "cnet",
        "engadget", "gizmodo", "mashable", "arstechnica", "theregister",
        "thenextweb", "siliconangle", "techradar", "axios", "fastcompany",
        "theinformation", "betanews", "windowsreport", "qz", "hbr",
        "prnewswire", "businesswire", "globenewswire", "channelnewsasia",
        "thehackernews", "analyticsindiamag",
        # India
        "indiatimes", "timesnownews", "ndtv", "hindustantimes", "livemint",
        "thehindu", "indianexpress", "business-standard", "financialexpress",
        "moneycontrol", "news18", "firstpost", "indiatoday", "indiatvnews",
        "dnaindia", "zeenews", "outlookindia", "deccanherald", "theprint",
        "thequint", "tribuneindia", "telegraphindia", "yourstory", "inc42",
        "entrackr", "medianama", "thebetterindia",
        # tech trade press and tech-culture news (2026-12-25: 404media.co,
        # anandtech.com, computerworld.com came in as discovered sources)
        "404media", "anandtech", "computerworld", "infoworld", "networkworld",
        "csoonline", "tomshardware", "pcmag", "pcworld", "macrumors",
        "9to5mac", "9to5google", "neowin", "bleepingcomputer", "darkreading",
        "securityweek", "sdtimes", "theinquirer", "techspot",
        "digitaltrends", "slashgear", "androidauthority", "vice",
    }
)  # fmt: skip
NEWS_DOMAINS: frozenset[str] = frozenset({"ft.com", "scroll.in"})

# affiliate networks and link shorteners: a link through them is an ad or a
# hop to another site, never a page to read (coursera.pxf.io, 2026-12-25)
REDIRECT_DOMAINS: frozenset[str] = frozenset(
    {
        # impact.com, CJ, Rakuten, Awin, ShareASale, Partnerize, Skimlinks ...
        "pxf.io", "sjv.io", "7eer.net", "evyy.net", "ojrq.net", "anrdoezrs.net",
        "jdoqocy.com", "tkqlhce.com", "dpbolvw.net", "kqzyfj.com",
        "linksynergy.com", "awin1.com", "shareasale.com", "avantlink.com",
        "prf.hn", "skimresources.com", "go2cloud.org", "partnerlinks.io",
        "pntra.com", "pjtra.com", "pjatr.com", "lduhtrp.net",
        # link shorteners
        "bit.ly", "tinyurl.com", "t.co", "ow.ly", "buff.ly", "lnkd.in",
        "goo.gl", "rb.gy", "cutt.ly", "shorturl.at", "is.gd", "rebrand.ly",
        "dub.sh", "amzn.to", "tiny.cc", "bl.ink",
    }
)  # fmt: skip
# click and tracking servers of any company (click.example.com)
REDIRECT_PREFIX = re.compile(r"^(clicks?|track(ing)?|trk|redirect|email\.mg)\.")

# bug and issue trackers: threads of one bug, not a lesson
# (bugzilla.mozilla.org, bugs.openjdk.org, 2026-12-25)
TRACKER_HOSTS: frozenset[str] = frozenset(
    {
        "issuetracker.google.com", "crbug.com", "youtrack.jetbrains.com",
        "developercommunity.visualstudio.com", "feedbackassistant.apple.com",
    }
)  # fmt: skip
TRACKER_PREFIX = re.compile(
    r"^(bugzilla|bugs|bugreport|issues|issuetracker|youtrack|jira)\."
)

# copies of other sites' pages: archive.is showed 4,916 "goal pages" to read,
# every one another site's address (2026-12-26). Reading a blocked page from an
# archive (``siteindex_seed.WAYBACK``) is not indexing the archive.
ARCHIVE_HOSTS: frozenset[str] = frozenset(
    {
        "archive.is", "archive.ph", "archive.today", "archive.li", "archive.vn",
        "archive.fo", "archive.md", "web.archive.org",
        "webcache.googleusercontent.com",
    }
)  # fmt: skip

HACKING_NAMES: frozenset[str] = frozenset(
    {
        "kali", "offsec", "offensive-security", "tryhackme", "hackthebox",
        "eccouncil", "sans", "portswigger", "hackerone", "bugcrowd",
        "intigriti", "yeswehack", "pentesterlab", "hacker101", "cybrary",
        "exploit-db", "metasploit", "vulnhub", "overthewire", "root-me",
        "picoctf", "elearnsecurity", "aircrack-ng", "wifislax", "0x00sec",
        "gbhackers", "freedomhacker", "prophethacker", "wirelesshack",
        "hackware", "onehack", "cybergeeksquad",
    }
)  # fmt: skip
# ethical hacking, pentest and cyber-security training anywhere in the host,
# blog-platform subdomains too (hackerrank, hackerearth, hackernoon and
# hackathons are not matched)
HACKING_WORDS = re.compile(
    r"ethicalhack|hacking|pentest|cybersec|kali-?linux|kali4hackers"
)

GOVERNMENT = re.compile(
    r"(^|\.)(gov|mil|gob|gouv|govt|nic)(\.[a-z]{2})?$|(^|\.)(gc\.ca|canada\.ca|europa\.eu)$"
)

REPO_NAMES: frozenset[str] = frozenset(
    {
        "npmjs", "mvnrepository", "pypi", "rubygems", "nuget", "packagist",
        "jitpack", "clojars", "cocoapods", "sourceforge", "libhunt", "jsdelivr",
        "unpkg", "cdnjs", "bitdownload", "worldfree4u",
        "internetdownloadmanager",
    }
)  # fmt: skip
REPO_DOMAINS: frozenset[str] = frozenset(
    {"crates.io", "pub.dev", "hex.pm", "anaconda.org", "npm.anvaka.com"}
)
REPO_HOSTS: frozenset[str] = frozenset(
    {
        "search.maven.org", "repo.maven.apache.org", "repo1.maven.org",
        "central.sonatype.com", "hub.docker.com", "pkg.go.dev",
        "npm.anvaka.com",
    }
)  # fmt: skip
# artifact, package and download servers of any project
REPO_PREFIX = re.compile(
    r"^(repo\d*|registry|packages|artifacts|mirrors?|downloads?)\."
)

# not a website at all: an address (localhost, an IP, with or without a port),
# a file or image server (1.bp.blogspot.com, *.googleusercontent.com, cdn.*),
# or a link-farm host whose first label is a long number
# (921243.myvasedecor.com) (2026-12-20: all three were in `site status`)
_ADDRESS = re.compile(r"^(localhost|\d{1,3}(\.\d{1,3}){3}|\[[0-9a-f:]+\])(:\d+)?$")
_FILE_HOST = re.compile(
    r"^(\d+\.bp\.blogspot\.com|[a-z0-9-]+\.googleusercontent\.com"
    r"|i\.imgur\.com|pbs\.twimg\.com|upload\.wikimedia\.org"
    r"|(miro|cdn-images-\d+)\.medium\.com|i\.ytimg\.com"
    r"|(cdn|img|images?|static|assets?)\d*\.[a-z0-9.-]+)$"
)
_FARM = re.compile(r"^\d{6,}\.[a-z0-9-]+\.[a-z]{2,}$")

WHY: dict[str, str] = {
    "news": "news site",
    "hacking": "ethical hacking site",
    "government": "government site",
    "repository": "package or download repository",
    "service": "service company",
    "not_web": "not a website (an address, file server or link farm)",
    "redirect": "affiliate or redirect link",
    "tracker": "bug tracker",
    "archive": "web archive (copies of other sites)",
}


def kind(host: str) -> str:
    """Why ``host`` is never indexed (a ``WHY`` key), or "" if it may be."""
    host = (host or "").lower().strip(".").removeprefix("www.")
    if _ADDRESS.match(host) or _FILE_HOST.match(host) or _FARM.match(host):
        return "not_web"
    if "." not in host:
        return ""
    name, domain = registrable(host), registrable_domain(host)
    if (
        domain in REDIRECT_DOMAINS
        or host in REDIRECT_DOMAINS
        or REDIRECT_PREFIX.match(host)
    ):
        return "redirect"
    if host in TRACKER_HOSTS or TRACKER_PREFIX.match(host):
        return "tracker"
    if host in ARCHIVE_HOSTS:
        return "archive"
    if name in NEWS_NAMES or domain in NEWS_DOMAINS or host.startswith("news."):
        return "news"
    if name in HACKING_NAMES or HACKING_WORDS.search(host):
        return "hacking"
    if GOVERNMENT.search(host):
        return "government"
    if (name in REPO_NAMES or domain in REPO_DOMAINS or host in REPO_HOSTS
            or REPO_PREFIX.match(host)):  # fmt: skip
        return "repository"
    if is_service(host):
        return "service"
    return ""


def never(host: str) -> bool:
    """A website of a kind that is never indexed."""
    return bool(kind(host))


def reason(host: str) -> str:
    """ "<kind>: never indexed", or "" if the host may be indexed."""
    k = kind(host)
    return f"{WHY[k]}: never indexed" if k else ""
