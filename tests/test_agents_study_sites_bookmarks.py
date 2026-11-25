# SPDX-License-Identifier: Apache-2.0
"""``study sites bookmarks``: learning sites found in browser bookmarks."""

from __future__ import annotations

import json
from pathlib import Path

from workgraph.agents.study import sites_bookmarks as bm
from workgraph.agents.study import sites_catalog as cat


def _bookmarks(home: Path, items: list[tuple[str, str, str]]) -> Path:
    root = home / "Library/Application Support/Google/Chrome"
    prof = root / "Default"
    prof.mkdir(parents=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": "me@x"}}}})
    )
    folders: dict[str, list[dict[str, str]]] = {}
    for title, url, folder in items:
        folders.setdefault(folder, []).append(
            {"type": "url", "name": title, "url": url}
        )
    bar = {
        "type": "folder", "name": "Bookmarks bar",
        "children": [
            {"type": "folder", "name": f, "children": kids}
            for f, kids in folders.items()
        ],
    }  # fmt: skip
    f = prof / "Bookmarks"
    f.write_text(
        json.dumps({"roots": {"bookmark_bar": bar, "other": {"children": []}}})
    )
    return f


B = "https://smallblog.dev/blog/"
MARKS = [
    ("Consistent hashing explained", B + "consistent-hashing", "Interview"),
    ("Raft consensus in practice", B + "raft-consensus", "Interview"),
    ("Leader election", B + "leader-election", "Interview"),
    ("Pasta recipe", "https://cooking.example.com/pasta", "Food"),
    ("Some repo", "https://github.com/a/b", "Interview"),
    ("Local thing", "http://localhost:8080/db", "Dev"),
    ("Team raft notes", "https://wiki.corp.example/raft-consensus", "Work"),
    ("Search raft consensus", "https://www.google.co.in/search?q=raft", "Work"),
    ("Brooker queues", "https://brooker.co.za/blog/queues", "Interview"),
]  # fmt: skip


def test_files_and_read_walk_nested_folders(tmp_path: Path) -> None:
    _bookmarks(tmp_path, MARKS)
    found = bm.files(tmp_path)
    assert [b for b, _ in found] == ["Chrome"]
    marks = bm.read(found[0][1])
    assert len(marks) == len(MARKS)
    assert (
        "Pasta recipe",
        "https://cooking.example.com/pasta",
        "Bookmarks bar/Food",
    ) in marks
    assert bm.files(tmp_path, profile="nobody") == []
    assert bm.files(tmp_path, profile="ME@X")  # by email, any case


def test_read_survives_a_broken_file(tmp_path: Path) -> None:
    f = tmp_path / "Bookmarks"
    f.write_text("{not json")
    assert bm.read(f) == []


def test_suggest_scores_fields_and_skips_known_and_platforms(tmp_path: Path) -> None:
    _bookmarks(tmp_path, MARKS)
    marks = bm.read(bm.files(tmp_path)[0][1])
    known = {"brooker.co.za"}  # already in the catalog
    out = bm.suggest(marks, cat.fields(), known)
    hosts = [s.host for s in out]
    assert hosts == ["smallblog.dev"]  # no cooking, github, localhost or catalog site
    s = out[0]
    assert "distributed-systems" in s.fields
    assert s.paths == ["/blog/"] and s.url == "https://smallblog.dev/"
    assert s.bookmarks == 3 and s.row()["topics"][0] == "distributed-systems"


def test_readable_finds_an_article_and_gives_up_on_shells() -> None:
    article = "<html><title>T</title><main>" + "word " * 500 + "</main></html>"
    pages = {
        "https://good.dev/robots.txt": b"Sitemap: https://good.dev/sitemap.xml",
        "https://good.dev/sitemap.xml": (
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + b"".join(
                f"<url><loc>https://good.dev/blog/post-{i}</loc></url>".encode()
                for i in range(6)
            )
            + b"</urlset>"
        ),
        **{f"https://good.dev/blog/post-{i}": article.encode() for i in range(6)},
    }

    def get(url: str) -> bytes:
        if url in pages:
            return pages[url]
        raise OSError(url)

    good = bm.Suggestion("good.dev", "https://good.dev/", ["/blog/"], {"x": 2}, 3)
    assert bm.readable(good, get, pause=0).startswith("https://good.dev/blog/post-")
    bad = bm.Suggestion("bad.dev", "https://bad.dev/", [], {"x": 2}, 3)
    assert bm.readable(bad, get, pause=0) == ""


def test_catalog_includes_the_bookmark_sites_once() -> None:
    rows = cat.load()
    hosts = [r["url"] for r in rows]
    assert "https://thita.ai/" in hosts
    assert len(hosts) == len(set(hosts))
    assert all(r["topics"] for r in rows)


def test_check_all_keeps_readable_in_order() -> None:
    a = bm.Suggestion("a.dev", "https://a.dev/", [], {"x": 2}, 1)
    b = bm.Suggestion("b.dev", "https://b.dev/", [], {"x": 2}, 1)

    def get(url: str) -> bytes:
        raise OSError(url)  # nothing reachable

    assert bm.check_all([a, b], get) == []
    assert a.readable == "" and b.readable == ""


def test_article_like_skips_index_and_legal_pages() -> None:
    under = ["/guides/"]
    assert bm.article_like("https://x.dev/guides/how-raft-works", under)
    assert bm.article_like("https://x.dev/dsa/arrays/two-pointers", [])
    assert not bm.article_like("https://x.dev/guides", under)
    assert not bm.article_like("https://x.dev/", [])
    assert not bm.article_like("https://x.dev/privacy", [])
    assert not bm.article_like("https://x.dev/terms_and_conditions.html", [])
    assert not bm.article_like("https://x.dev/index.html", [])
    assert not bm.article_like("https://x.dev/author/david/", [])  # no slug
