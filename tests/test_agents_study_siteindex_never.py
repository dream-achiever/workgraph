# SPDX-License-Identifier: Apache-2.0
"""News, ethical hacking, government and package-repository sites are never
indexed (ADR-0077 §39)."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_discard as discard
from workgraph.agents.study import siteindex_left_out as left_out
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_never import kind, reason


@pytest.mark.parametrize(
    ("host", "want"),
    [
        ("timesofindia.indiatimes.com", "news"),
        ("doctor.ndtv.com", "news"),
        ("www.bloomberg.com", "news"),
        ("news.ycombinator.com", "news"),
        ("ft.com", "news"),
        ("kali.org", "hacking"),
        ("forums.kali.org", "hacking"),
        ("ethicalhackingfreeblog.wordpress.com", "hacking"),
        ("kali4hackers.blogspot.com", "hacking"),
        ("www.kali.org", "hacking"),
        ("kalilinuxtutorials.com", "hacking"),
        ("kali-linux.example.net", "hacking"),
        ("tryhackme.com", "hacking"),
        ("digilocker.gov.in", "government"),
        ("educationusa.state.gov", "government"),
        ("myskillsfuture.gov.sg", "government"),
        ("www.gov.uk", "government"),
        ("indiacode.nic.in", "government"),
        ("mvnrepository.com", "repository"),
        ("search.maven.org", "repository"),
        ("repo.spring.io", "repository"),
        ("www.npmjs.com", "repository"),
        ("registry.npmjs.org", "repository"),
        ("pypi.org", "repository"),
        ("crates.io", "repository"),
        ("hub.docker.com", "repository"),
        ("downloads.sonarsource.com", "repository"),
        ("tcs.com", "service"),
        # not a website: an address, a file/image server, a link farm
        ("127.0.0.1:47615", "not_web"),
        ("localhost", "not_web"),
        ("localhost:8080", "not_web"),
        ("1.bp.blogspot.com", "not_web"),
        ("lh3.googleusercontent.com", "not_web"),
        ("cdn.example.com", "not_web"),
        ("921243.myvasedecor.com", "not_web"),
    ],
)
def test_kind(host: str, want: str) -> None:
    assert kind(host) == want


@pytest.mark.parametrize(
    "host",
    [
        "maven.apache.org", "spring.io", "docs.docker.com", "go.dev",
        "nodejs.org", "hackerrank.com", "hackerearth.com", "hackernoon.com",
        "hacks.mozilla.org", "newsletter.pragmaticengineer.com",
        "webplatform.news", "infoq.com", "security.stackexchange.com",
        "nptel.ac.in", "jepsen.io", "kalibrr.com", "",
        # look-alikes of not_web that are real sites
        "15445.courses.cs.cmu.edu", "staticcheck.dev", "blogspot.com",
        "2012.33degree.org", "450dsa.com", "e-maxx.ru",
    ],
)  # fmt: skip
def test_learning_sites_and_lookalikes_stay(host: str) -> None:
    assert kind(host) == "", host


def test_reason_names_the_kind() -> None:
    assert reason("livemint.com") == "news site: never indexed"
    assert reason("pwc.com") == "service company: never indexed"
    assert reason("jepsen.io") == ""


def test_never_a_candidate_or_source(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for h in ("moneycontrol.com", "kali.org", "swayam.gov.in", "npmjs.com",
              "baeldung.com"):  # fmt: skip
        sources.set_daily(paths, h)
    assert {s["host"] for s in crawl.candidates(paths)} == {"baeldung.com"}
    reasons = dict(left_out.left_out(paths, {"baeldung.com"}))
    assert reasons["swayam.gov.in"] == "government site: never indexed"
    assert sources.not_source("mvnrepository.com")


def test_sweep_drops_existing_indexes(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    (tmp_path / ".Trash").mkdir()
    for h in ("economictimes.indiatimes.com", "hackingdna.com", "uidai.gov.in",
              "mvnrepository.com", "jepsen.io"):  # fmt: skip
        with store.connect(paths, h) as con:
            store.save_page(con, {"url": f"https://{h}/", "status": "ok", "text": "t"})
    assert discard.leftovers(paths) == [
        "economictimes.indiatimes.com", "hackingdna.com", "mvnrepository.com",
        "uidai.gov.in",
    ]  # fmt: skip
    discard.sweep(paths)
    assert store.hosts(paths) == ["jepsen.io"]
