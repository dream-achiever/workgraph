# SPDX-License-Identifier: Apache-2.0
"""praxistao.com courses: your progress picks the chapter, its text grounds it.

Kind ``praxistao`` in ``sites.json`` (``study sites add praxistao.com --kind
praxistao``). Your progress (chapters done, last visited) needs your sign-in:
the token the site keeps in the browser (``localStorage.token``), saved by you
in the macOS Keychain (service ``workgraph-study-praxistao``, account
``token``). The token is only sent to the site's own API and never written to
disk. Chapter texts are public: the web app ships each chapter's Markdown as a
script file named in its main bundle, so a changed file name means a changed
chapter.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, write_json
from workgraph.agents.study.feeds import UA, Fetch, fetch, public_url

SITE = "https://praxistao.com/"
API = "https://praxistao-backend-production.up.railway.app/api/v1"
KEYCHAIN = "workgraph-study-praxistao"
TIMEOUT_S = 20
_SCRIPT = re.compile(r'<script[^>]+src="(/assets/[^"]+\.js)"')
_CHAPTER = re.compile(
    r'"\.\./\.\./\.\./([a-z0-9-]+)/([a-z0-9-]+)\.md":\(\)=>\w+\(\(\)=>import\(`\./([^`]+\.js)`\)'
)
_MODULE = re.compile(
    r"^\s*(?:var|const|let)\s+\w+\s*=\s*`(.*)`\s*;\s*export\s*\{", re.S
)

Log = Callable[[str], None]
Api = Callable[[str], dict[str, Any]]


def token(service: str = KEYCHAIN) -> str:
    """Your praxistao sign-in token from the Keychain ("" when not saved)."""
    from workgraph.agents.study.core import signin

    return signin.keychain_get(service)


def signed_in(site: dict[str, Any], log: Log, home: Path | None = None) -> Api:
    """An API caller with a working token: the Keychain's, or a fresh one from
    your browser after you sign in again (saved back to the Keychain)."""
    from workgraph.agents.study.core import signin

    def works(tok: str) -> bool:
        try:
            progress(api(tok))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return False
            raise
        except ValueError:
            return False
        return True

    tok = signin.get_token(
        home or Path.home(),
        str(site.get("keychain") or KEYCHAIN),
        SITE.rstrip("/"),
        "token",
        works,
        str(site.get("browser_profile") or ""),
        log,
    )
    if not tok:
        raise ValueError(
            "praxistao: no working sign-in token; sign in at praxistao.com in "
            "your browser and sync again (or save one: in praxistao.com run "
            "localStorage.token in the DevTools console, then: security "
            f"add-generic-password -s {KEYCHAIN} -a token -w)"
        )
    return api(tok)


def api(tok: str) -> Api:
    def call(path: str) -> dict[str, Any]:
        url = public_url(API + path)
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {tok}", "User-Agent": UA}
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            data = json.loads(r.read(2_000_000))
        if not isinstance(data, dict) or not data.get("success"):
            raise ValueError(f"praxistao {path}: {str(data)[:120]}")
        out = data.get("data")
        return out if isinstance(out, dict) else {}

    return call


def progress(call: Api) -> dict[str, Any]:
    """``{"done": {course: [chapter, ...]}, "last": {course: chapter}}``."""
    raw = call("/progress/courses")
    done: dict[str, list[str]] = {}
    for row in raw.get("completions") or []:
        if isinstance(row, dict) and row.get("course_id") and row.get("chapter_id"):
            done.setdefault(str(row["course_id"]), []).append(str(row["chapter_id"]))
    last = {
        str(r["course_id"]): str(r["chapter_id"])
        for r in raw.get("last_visited") or []
        if isinstance(r, dict) and r.get("course_id") and r.get("chapter_id")
    }
    return {"done": done, "last": last}


def chapter_files(get: Fetch = fetch) -> dict[str, list[tuple[str, str]]]:
    """``course -> [(chapter, script URL)]`` in chapter order, from the app."""
    page = get(SITE).decode("utf-8", errors="replace")
    out: dict[str, list[tuple[str, str]]] = {}
    for src in _SCRIPT.findall(page):
        bundle = get(SITE.rstrip("/") + src).decode("utf-8", errors="replace")
        for course, chapter, file in _CHAPTER.findall(bundle):
            out.setdefault(course, []).append((chapter, f"{SITE}assets/{file}"))
    for rows in out.values():
        rows.sort()
    return out


def markdown_of(script: str) -> str:
    """The chapter Markdown inside its ``var e=`...`;export{...}`` module."""
    m = _MODULE.match(script)
    if not m:
        return ""
    esc = {"n": "\n", "t": "\t", "r": ""}
    # one pass, so an escaped backslash before "n" stays a backslash and an n
    return re.sub(
        r"\\(.)", lambda x: esc.get(x.group(1), x.group(1)), m.group(1), flags=re.S
    )


def title_of(md: str, chapter: str) -> str:
    for line in md.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return chapter.split("-", 1)[-1].replace("-", " ").capitalize()


def current(
    prog: dict[str, Any], files: dict[str, list[tuple[str, str]]]
) -> list[dict[str, str]]:
    """The chapter you are on per course: the last visited one when not done,
    else the first chapter after it that is not done."""
    out = []
    for course, last in prog["last"].items():
        order = [c for c, _ in files.get(course, [])]
        done = set(prog["done"].get(course, []))
        if last not in order:
            continue
        nxt = next((c for c in order[order.index(last) :] if c not in done), "")
        if nxt:
            out.append({"course": course, "chapter": nxt})
    return out


def page_url(course: str, chapter: str) -> str:
    return f"{SITE}course/{course}/{chapter}"


def sync(
    paths: HubPaths,
    site: dict[str, Any],
    save_page: Callable[[str, str, str, str], Path],
    known: Callable[[str], dict[str, Any]],
    log: Log,
    max_pages: int,
    get: Fetch = fetch,
    call: Api | None = None,
) -> dict[str, int]:
    """Save every chapter of the courses you are taking; write ``progress.json``
    next to them. ``save_page(url, title, change_key, text)`` stores a page."""
    counts = {"listed": 0, "fetched": 0, "kept": 0, "unchanged": 0, "skipped": 0}
    if call is None:
        call = signed_in(site, log)
    prog = progress(call)
    files = chapter_files(get)
    courses = sorted(
        set(prog["last"]) | set(prog["done"]) | set(site.get("courses") or [])
    )
    titles: dict[str, str] = {}
    for course in courses:
        for chapter, file in files.get(course, []):
            counts["listed"] += 1
            url = page_url(course, chapter)
            old = known(url)
            if old.get("lastmod") == file:
                counts["unchanged"] += 1
                titles[url] = str(old.get("title") or "")
                continue
            if counts["fetched"] >= max_pages:
                continue
            counts["fetched"] += 1
            try:
                md = markdown_of(get(file).decode("utf-8", errors="replace"))
            except Exception as exc:
                report.exception(
                    "study",
                    "sync",
                    exc,
                    handled=report.Handled.ISOLATE,
                    expected=report.READ_ERRORS,
                )
                log(f"praxistao: {course}/{chapter}: {type(exc).__name__}: {exc}")
                continue
            if len(md) < 600:
                counts["skipped"] += 1
                continue
            titles[url] = title_of(md, chapter)
            save_page(url, titles[url], file, md)
            counts["kept"] += 1
    now = [
        {**c, "url": page_url(c["course"], c["chapter"]),
         "title": titles.get(page_url(c["course"], c["chapter"]), "")}
        for c in current(prog, files)
    ]  # fmt: skip
    write_json(progress_path(paths), {"current": now, **prog})
    return counts


def progress_path(paths: HubPaths) -> Path:
    from workgraph.agents.study.learnsites.sites import library_dir

    return library_dir(paths) / "praxistao.com" / "progress.json"


def in_progress(paths: HubPaths) -> list[dict[str, str]]:
    """Chapters you are on (from the last sync), with a title and saved text."""
    rows = read_obj(progress_path(paths)).get("current") or []
    return [r for r in rows if isinstance(r, dict) and r.get("url") and r.get("title")]
