# SPDX-License-Identifier: Apache-2.0
"""praxistao courses: chapter files from the app bundle, Markdown out of the
script module, progress -> the chapter you are on, sync, and the course day.
No network and no Keychain: the API and the web are fakes."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import curriculum, praxistao, runner, sites

TODAY = dt.date(2026, 11, 24)
GO = "go-programming"
ML = "machine-learning"
BODY = "Packages group Go files; a module is a tree of packages with go.mod. " * 15


def _script(title: str) -> bytes:
    md = f"# {title}\\n\\n{BODY}\\n\\n```go\\nfmt.Println(\\`hi\\\\n\\`)\\n```\\n"
    return f"var e=`{md}`;export{{e as default}};".encode()


BUNDLE = (
    '"../../../go-programming/00-table-of-contents.md":()=>F(()=>Promise.resolve()'
    ".then(()=>eY).then(e=>e.default),void 0),"
    '"../../../go-programming/02-setup.md":()=>F(()=>import(`./02-setup-A1.js`)),'
    '"../../../go-programming/03-hello-world.md":()=>F(()=>import(`./03-hello-B2.js`)),'
    '"../../../go-programming/04-types.md":()=>F(()=>import(`./04-types-C3.js`)),'
    '"../../../machine-learning/32-gen-ai.md":()=>F(()=>import(`./32-gen-ai-D4.js`)),'
    '"../../../physics/01-motion.md":()=>F(()=>import(`./01-motion-E5.js`)),'
)


class Web:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.pages = {
            praxistao.SITE: b'<script type="module" src="/assets/index-X.js"></script>',
            praxistao.SITE + "assets/index-X.js": BUNDLE.encode(),
            praxistao.SITE + "assets/02-setup-A1.js": _script("Chapter 02: Setup"),
            praxistao.SITE + "assets/03-hello-B2.js": _script(
                "Chapter 03: Hello World, Packages, and Modules"
            ),
            praxistao.SITE + "assets/04-types-C3.js": _script("Chapter 04: Types"),
            praxistao.SITE + "assets/32-gen-ai-D4.js": _script(
                "Chapter 32: Generative AI Deep Dive"
            ),
        }

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.pages:
            raise OSError(f"404 {url}")
        return self.pages[url]


def fake_api(path: str) -> dict[str, Any]:
    assert path == "/progress/courses"
    return {
        "completions": [
            {"course_id": GO, "chapter_id": "02-setup"},
            {"course_id": ML, "chapter_id": "32-gen-ai"},
        ],
        "last_visited": [
            {"course_id": GO, "chapter_id": "02-setup"},  # done: the next one
            {"course_id": ML, "chapter_id": "32-gen-ai"},  # done, last chapter
        ],
    }


def test_markdown_of_unescapes_once() -> None:
    md = praxistao.markdown_of(_script("Chapter 03: X").decode())
    assert md.startswith("# Chapter 03: X\n\n")
    assert "fmt.Println(`hi\\n`)" in md  # an escaped backslash stays one
    assert praxistao.markdown_of("export default 1") == ""


def test_chapter_files_and_current() -> None:
    files = praxistao.chapter_files(Web())
    assert [c for c, _ in files[GO]] == ["02-setup", "03-hello-world", "04-types"]
    prog = praxistao.progress(fake_api)
    assert prog["done"][GO] == ["02-setup"]
    # GO: last visited is done -> the next chapter; ML: nothing left
    assert praxistao.current(prog, files) == [
        {"course": GO, "chapter": "03-hello-world"}
    ]


def _sync(tmp_path: Path, web: Web) -> tuple[HubPaths, dict[str, int]]:
    paths = HubPaths(tmp_path)
    sites.add(paths, "praxistao.com", [], "expert", "praxistao")
    site = sites.load(paths)[0]

    def keep(url: str, title: str, key: str, text: str) -> Path:
        return sites._save(paths, site, TODAY, url, title, key, text)

    counts = praxistao.sync(
        paths, site, keep, lambda u: cfgmod.read_obj(sites._file(paths, u)),
        lambda m: None, 50, web, fake_api,
    )  # fmt: skip
    return paths, counts


def test_sync_saves_only_courses_you_take_and_refetches_on_change(
    tmp_path: Path,
) -> None:
    web = Web()
    paths, counts = _sync(tmp_path, web)
    assert counts["listed"] == 4 and counts["kept"] == 4  # not physics
    assert not any("motion" in c for c in web.calls)
    [row] = praxistao.in_progress(paths)
    assert row["title"] == "Chapter 03: Hello World, Packages, and Modules"
    _, again = _sync(tmp_path, Web())
    assert again["unchanged"] == 4 and again["fetched"] == 0
    hits = sites.matching(paths, "Go packages and modules")
    assert hits and hits[0][1]["url"].endswith("/03-hello-world")


def test_no_token_says_how_to_save_it(tmp_path: Path, monkeypatch: Any) -> None:
    from workgraph.agents.study import signin

    monkeypatch.setattr(signin, "keychain_get", lambda service, account="token": "")
    monkeypatch.setattr(signin, "storage_dirs", lambda home, profile="": [])
    paths = HubPaths(tmp_path)
    with pytest.raises(ValueError, match=r"sign in at praxistao\.com"):
        praxistao.sync(paths, {"url": praxistao.SITE}, None, None, print, 5, Web())  # type: ignore[arg-type]


def _roles(paths: HubPaths) -> dict[str, curriculum.Role]:
    return curriculum.load_roles(paths)


def test_course_pick_every_other_day_and_not_twice(tmp_path: Path) -> None:
    paths, _ = _sync(tmp_path, Web())
    cfg = cfgmod.StudyConfig(roles=["ai-engineer", "backend-senior"])
    pick = runner.course_pick(paths, cfg, _roles(paths), [], TODAY)
    assert pick is not None and pick.source == "course"
    # the chapter's own topic, so the core and the source search are about it
    assert pick.concept == "Hello World, Packages, and Modules"
    assert pick.course == "Go programming"
    assert pick.role.id == "backend-senior"  # a Go course: the backend role
    assert pick.sources[0]["url"].endswith("/03-hello-world")
    assert len(pick.sources[0]["abstract"]) > 600
    yesterday = [{"concept": "x", "source": "course"}]
    assert runner.course_pick(paths, cfg, _roles(paths), yesterday, TODAY) is None
    studied = [{"concept": pick.concept, "source": "course"}, {"concept": "y"}]
    assert runner.course_pick(paths, cfg, _roles(paths), studied, TODAY) is None


def test_a_chapter_studied_under_the_old_name_is_not_picked_again(
    tmp_path: Path,
) -> None:
    """History before 2026-12-14 named course days '<course>: <chapter>'."""
    paths, _ = _sync(tmp_path, Web())
    cfg = cfgmod.StudyConfig(roles=["ai-engineer", "backend-senior"])
    old = "Go programming: Hello World, Packages, and Modules"
    studied = [{"concept": old, "source": "course"}, {"concept": "y"}]
    pick = runner.course_pick(paths, cfg, _roles(paths), studied, TODAY)
    assert pick is None or pick.concept != "Hello World, Packages, and Modules"


def test_course_concept_names_the_topic_and_keeps_the_course_for_generic_chapters() -> (
    None
):
    assert runner.course_concept("System design", "Consistent hashing") == (
        "Consistent hashing"
    )
    assert runner.course_concept("System design", "Introduction") == (
        "System design introduction"
    )
    assert runner.course_concept("Go", "Introduction to the course") == (
        "Go introduction to the course"
    )
    assert runner.course_concept("Go", "") == "Go"


def test_course_of_reads_new_and_old_history_rows() -> None:
    assert runner._course_of({"concept": "Topic", "course": "Go"}) == "go"
    assert runner._course_of({"concept": "Go programming: Topic"}) == "go programming"
    assert runner._course_of({"concept": "Topic"}) == ""


def test_no_course_site_no_course_day(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.StudyConfig()
    assert runner.course_pick(paths, cfg, _roles(paths), [], TODAY) is None
    with pytest.raises(ValueError):
        sites.add(paths, "praxistao.com", [], "expert", "magic")
