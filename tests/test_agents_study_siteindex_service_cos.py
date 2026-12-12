# SPDX-License-Identifier: Apache-2.0
"""Service-based companies are never indexed (ADR-0077 §39)."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_discard as discard
from workgraph.agents.study import siteindex_left_out as left_out
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_service_cos import is_service, registrable


def test_matches_any_subdomain_and_country_suffix() -> None:
    assert registrable("business4.tcs.co.in") == "tcs"
    for h in ("tcs.com", "www.infosys.com", "careers.wipro.com", "tcs.co.in",
              "indiacampus.accenture.com", "ey.com", "globaleysurvey.ey.com",
              "work.turing.com", "www.toptal.com", "randstad.in"):  # fmt: skip
        assert is_service(h), h


def test_product_sites_and_lookalikes_are_not_service() -> None:
    for h in ("rust-lang.org", "turing.ac.uk", "sapient.ai", "martinfowler.com",
              "engineering.atspotify.com", "baeldung.com", "key.com",
              "stripe.com", "localhost", ""):  # fmt: skip
        assert not is_service(h), h


def test_candidates_never_list_a_service_company(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for h in ("pwc.com", "baeldung.com"):
        sources.set_daily(paths, h)  # approved sources
    assert "pwc.com" in {s["host"] for s in crawl.candidates(paths, alive=False)}
    assert {s["host"] for s in crawl.candidates(paths)} == {"baeldung.com"}
    reasons = dict(left_out.left_out(paths, {"baeldung.com"}))
    assert reasons["pwc.com"] == "service company: never indexed"


def test_service_company_is_never_a_source() -> None:
    assert sources.not_source("www.pwc.com")
    assert not sources.not_source("jepsen.io")


def test_sweep_drops_existing_service_company_indexes(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    (tmp_path / ".Trash").mkdir()
    for h in ("careers.infosys.com", "thoughtworks.com", "jepsen.io"):
        with store.connect(paths, h) as con:
            store.save_page(con, {"url": f"https://{h}/", "status": "ok", "text": "t"})
    assert discard.leftovers(paths) == ["careers.infosys.com", "thoughtworks.com"]
    discard.sweep(paths)
    assert store.hosts(paths) == ["jepsen.io"]
