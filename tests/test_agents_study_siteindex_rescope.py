"""Company post roots from evidence (/news, /articles) and the re-scope pass.

Real index 2026-12-25: mistral.ai's sitemap lists 297 posts under /news/ and
artificialanalysis.ai's 148 under /articles/, yet both sites were cut to a
guessed /blog and every page read stayed ``offscope`` (29 and 288) for good.
"""

from __future__ import annotations

import io
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import company_posts, crawl, rescope, store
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


# -- an index built from scratch: no stored sitemap to take the evidence from
def _web(news: int = 6, blog: bool = False) -> tuple[list[str], Any]:
    """(addresses asked, a fake site): robots.txt, a sitemap with ``news``
    posts, their translations and product pages; /blog answers 404."""
    asked: list[str] = []
    locs = [*_news(news), f"{B}/news/private-1", f"{B}/customers/acme"]
    locs += [f"{B}/es/news/model-{i}" for i in range(news)]
    page = "<html><head><title>{t}</title></head><body><main><h1>{t}</h1>{p}</main>"
    para = "<p>" + "How we serve model inference with batching and caching. " * 20

    def get(url: str) -> bytes:
        asked.append(url)
        path = url.removeprefix(B)
        if path == "/robots.txt":
            return (
                f"User-agent: *\nDisallow: /news/private\nSitemap: {B}/map.xml\n"
            ).encode()
        if path == "/map.xml":
            rows = "".join(f"<url><loc>{u}</loc></url>" for u in locs)
            return f"<urlset>{rows}</urlset>".encode()
        if path.startswith("/news") or (blog and path == "/blog"):
            return page.format(t=f"Post {path}", p=para + path).encode()
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b""))

    return asked, get


def _crawl(paths: HubPaths, get: Any, **kw: Any) -> dict[str, Any]:
    return crawl.crawl(
        paths, SITE | {"bookmarks": 0} | kw, max_pages=50, minutes=1, get=get, pause=0
    )


def _pages(paths: HubPaths) -> dict[str, str]:
    with store.connect(paths, H) as con:
        return dict(con.execute("SELECT url, status FROM pages"))


def test_a_fresh_index_finds_the_posts_when_the_guessed_blog_is_dead(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    asked, get = _web()
    _crawl(paths, get)
    st = _pages(paths)
    assert st[f"{B}/blog"] == "gone"
    assert {u for u, s in st.items() if s == "ok"} == {*_news(6), f"{B}/news"}
    # not robots.txt's private page, a translation or a product page
    assert not [u for u in asked if "private" in u or "/es/" in u or "customers" in u]
    with store.connect(paths, H) as con:  # the next crawl knows the sections
        assert rescope.with_roots(con, dict(SITE))["post_roots"] == ("/news/",)
    n = len(asked)
    _crawl(paths, get)
    assert f"{B}/map.xml" not in asked[n:]


def test_an_index_already_stuck_on_the_dead_guess_heals(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, H) as con:  # as mistral.ai was on 2026-12-26
        store.mark(con, f"{B}/blog", "gone", "2026-12-26")
        store.set_meta(con, "seeded", "2026-12-26")
        rescope.run(con, dict(SITE), "2026-12-26")
    _crawl(paths, _web()[1])
    assert _pages(paths)[_news(1)[0]] == "ok"


def test_the_sitemap_is_not_asked_when_the_scope_is_known(tmp_path: Path) -> None:
    for i, (blog, kw) in enumerate(
        [
            (True, {}),  # /blog holds the blog: read as before
            (False, {"triaged": True, "post_roots": ("/blog/",)}),  # your choice
            (False, {"company_posts": False}),  # not a company site
        ]
    ):
        paths = HubPaths(tmp_path / str(i))
        asked, get = _web(blog=blog)
        _crawl(paths, get, **kw)
        assert f"{B}/map.xml" not in asked
        assert not [u for u in _pages(paths) if "/news" in u]


def test_too_few_posts_or_no_sitemap_changes_nothing(tmp_path: Path) -> None:
    few = HubPaths(tmp_path / "few")
    _crawl(few, _web(news=3)[1])
    assert _pages(few) == {f"{B}/blog": "gone"}

    def down(url: str) -> bytes:
        if url.endswith("/robots.txt"):
            return b""
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b""))

    none = HubPaths(tmp_path / "none")
    _crawl(none, down)
    assert _pages(none) == {f"{B}/blog": "gone"}
