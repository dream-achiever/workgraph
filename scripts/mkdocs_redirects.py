# SPDX-License-Identifier: Apache-2.0
"""MkDocs hook: keep the old ``decisions/`` URLs working (ADR-0105).

ADR-0105 merged ``docs/decisions/`` into ``docs/architecture/``: decision
``NNN-x.md`` is now ``architecture/adr/legacy-NNN-x.md`` and
``investigation-x.md`` is ``architecture/investigations/investigation-x.md``.
After a build this hook writes a small HTML page at every old URL that sends
the reader to the new one. It needs no plugin (nothing to install, ADR-0090).
"""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any

INDEX = "decisions/index.md"


def redirect_map(docs_dir: Path) -> dict[str, str]:
    """Old page (``decisions/…md``) -> its page now, both under ``docs_dir``."""
    out = {INDEX: "architecture/adr/README.md"}
    adr, inv = "architecture/adr", "architecture/investigations"
    for p in sorted((docs_dir / adr).glob("legacy-*.md")):
        out[f"decisions/{p.name.removeprefix('legacy-')}"] = f"{adr}/{p.name}"
    for p in sorted((docs_dir / inv).glob("investigation-*.md")):
        out[f"decisions/{p.name}"] = f"{inv}/{p.name}"
    return out


def _url(page: str, directory_urls: bool) -> str:
    """Site path of a page, as MkDocs writes it (README.md is the folder index)."""
    stem = page.removesuffix(".md")
    if stem.endswith(("/README", "/index")):
        return stem.rsplit("/", 1)[0] + "/"
    return stem + "/" if directory_urls else stem + ".html"


def _page(target: str) -> str:
    t = html.escape(target, quote=True)
    return (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8">\n'
        f'<meta http-equiv="refresh" content="0; url={t}">\n'
        f'<link rel="canonical" href="{t}">\n<title>Moved</title></head>\n'
        f'<body>This page moved to <a href="{t}">{t}</a>.</body></html>\n'
    )


def on_post_build(config: Any, **_: Any) -> None:
    site = Path(config["site_dir"])
    directory_urls = bool(config.get("use_directory_urls", True))
    for old, new in redirect_map(Path(config["docs_dir"])).items():
        src = _url(old, directory_urls)
        out = site / (src + "index.html" if src.endswith("/") else src)
        out.parent.mkdir(parents=True, exist_ok=True)
        rel = os.path.relpath(site / _url(new, directory_urls), out.parent)
        if _url(new, directory_urls).endswith("/"):
            rel += "/"
        out.write_text(_page(rel), encoding="utf-8")
