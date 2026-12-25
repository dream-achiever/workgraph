"""Company post roots from evidence (/news, /articles) and the re-scope pass.

Real index 2026-12-25: mistral.ai's sitemap lists 297 posts under /news/ and
artificialanalysis.ai's 148 under /articles/, yet both sites were cut to a
guessed /blog and every page read stayed ``offscope`` (29 and 288) for good.
"""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import company_posts, rescope, store
from workgraph.agents.study.siteindex.seed import _in_scope

H = "maker.example.ai"
B = f"https://{H}"
SITE = {
    "host": H,
    "url": f"{B}/",
    "seeds": [f"{B}/blog"],
    "whole": False,
    "goal_only": True,
    "company_posts": True,
}


def _news(n: int) -> list[str]:
    return [f"{B}/news/model-{i}" for i in range(n)]


def test_post_roots_come_from_the_sites_own_urls() -> None:
    urls = _news(5) + [f"{B}/en/articles/a{i}" for i in range(6)]
    urls += [f"{B}/customers/c{i}" for i in range(9)]  # not a post section
    urls += [f"https://other.example.org/news/x{i}" for i in range(9)]  # other host
    assert company_posts.evidence_roots(urls, H) == ("/articles/", "/news/")
    # too little evidence: a section word alone never widens the scope
    assert company_posts.evidence_roots(_news(4), H) == ()


def test_scope_takes_the_roots_and_their_listing() -> None:
    site = SITE | {"post_roots": ("/news/",)}
    assert _in_scope(f"{B}/news/model-1", site)
    assert _in_scope(f"{B}/news", site)  # the listing links the posts
    assert _in_scope(f"{B}/en/news/model-2", site)  # a locale first
    assert not _in_scope(f"{B}/customers/acme", site)
    assert not _in_scope(f"{B}/news/model-1", SITE)  # old rule, no roots: out


def _index(paths: HubPaths) -> None:
    with store.connect(paths, H) as con:
        store.set_meta(con, "sitemap", dict.fromkeys(_news(6), ""))
        for u in [*_news(3), f"{B}/news", f"{B}/customers/acme", f"{B}/blog/junk"]:
            store.mark(con, u, "offscope", "2026-12-20")


def test_rescope_moves_only_pages_the_new_rule_takes_in(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths)
    with store.connect(paths, H) as con:
        site = rescope.with_roots(con, dict(SITE))
        assert site["post_roots"] == ("/news/",)
        n = rescope.run(con, site, "2026-12-25")
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
        # /blog/junk was in scope before too (dropped for another reason):
        # it stays out; /customers is out under both rules
        assert n == 4 and queued == {*_news(3), f"{B}/news"}
        assert {r[0] for r in con.execute("SELECT via FROM queue")} == {"refresh"}
        # idempotent: the same rule moves nothing
        assert rescope.run(con, site, "2026-12-25") == 0
        log = store.get_meta(con, rescope.LOG_META)
        assert log[-1]["day"] == "2026-12-25" and len(log[-1]["urls"]) == 4


def test_undo_puts_the_days_pages_back_out_of_scope(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths)
    with store.connect(paths, H) as con:
        site = rescope.with_roots(con, dict(SITE))
        rescope.run(con, site, "2026-12-25")
        store.save_page(con, {"url": _news(1)[0], "title": "read", "status": "ok"})
        assert rescope.undo(con, "2026-12-25") == 4
        assert con.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 0
        st = dict(con.execute("SELECT url, status FROM pages"))
        assert st[_news(1)[0]] == "offscope"
        assert rescope.run(con, site, "2026-12-26") == 0  # undo holds


def test_a_site_without_post_roots_moves_nothing(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = {"host": H, "url": f"{B}/", "seeds": [f"{B}/a"], "whole": False}
    with store.connect(paths, H) as con:
        store.mark(con, f"{B}/b/x", "offscope", "2026-12-20")
        assert rescope.run(con, site, "2026-12-25") == 0  # first rule saved
        assert store.get_meta(con, rescope.RULE_META)["post_roots"] == []
