# SPDX-License-Identifier: Apache-2.0
"""Render card HTML to screen-sized PNGs with a local Chromium-based browser.

Any of Chrome, Chromium, Edge, Brave or Arc works (``WORKGRAPH_BROWSER``
overrides). The browser runs headless with its own throwaway profile, so it
never touches the developer's open browser, and loads only local files.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

APPS = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Chromium.app/Contents/MacOS/Chromium",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Brave Browser.app/Contents/MacOS/Brave Browser",
    "Arc.app/Contents/MacOS/Arc",
)


@dataclass(frozen=True)
class Screen:
    width: int  # points (CSS px)
    height: int
    scale: int


def find_browser() -> Path | None:
    env = os.environ.get("WORKGRAPH_BROWSER", "").strip()
    if env:
        return Path(env) if Path(env).is_file() else None
    for root in (Path("/Applications"), Path.home() / "Applications"):
        for rel in APPS:
            if (root / rel).is_file():
                return root / rel
    return None


def screen() -> Screen:
    """Main display size in points and its scale; 1512x982@2 when unknown."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["/usr/sbin/system_profiler", "SPDisplaysDataType"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        found = parse_screen(out)
        if found is not None:
            return found
    return Screen(1512, 982, 2)


def parse_screen(out: str) -> Screen | None:
    """The main display from ``system_profiler SPDisplaysDataType`` output.

    Each display is its own block starting at a ``Resolution:`` line; values
    are read from one block only (the "Main Display: Yes" one, else the first),
    so a second monitor's numbers are never mixed in."""
    starts = [m.start() for m in re.finditer(r"^\s*Resolution:", out, re.M)]
    if not starts:
        return None
    # a display's name line comes just before its Resolution line
    blocks = [out[a:b] for a, b in zip(starts, [*starts[1:], len(out)], strict=True)]
    block = next((b for b in blocks if re.search(r"Main Display:\s*Yes", b)), blocks[0])
    pixels = re.search(r"Resolution:\s*(\d+)\s*x\s*(\d+)", block)
    looks = re.search(r"UI Looks like:\s*(\d+)\s*x\s*(\d+)", block)
    if pixels is None:
        return None
    if looks:
        w, h = int(looks.group(1)), int(looks.group(2))
        return Screen(w, h, max(1, round(int(pixels.group(1)) / w)))
    pw, ph = int(pixels.group(1)), int(pixels.group(2))
    scale = 2 if "Retina" in block else 1
    return Screen(pw // scale, ph // scale, scale)


def _browser(argv: list[str], timeout: int, what: str) -> str:
    """Run headless Chrome; a hang is a RuntimeError, not ``TimeoutExpired``."""
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"browser hung writing the {what} ({timeout} s)") from None
    tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:]
    return " ".join(tail)[:200]


def shoot(
    browser: Path, html_file: Path, png: Path, scr: Screen, profile: Path
) -> None:
    png.parent.mkdir(parents=True, exist_ok=True)
    png.unlink(missing_ok=True)
    argv = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        f"--user-data-dir={profile}",
        f"--window-size={scr.width},{scr.height}",
        f"--force-device-scale-factor={scr.scale}",
        f"--screenshot={png}",
        html_file.resolve().as_uri(),
    ]
    tail = _browser(argv, 90, "screenshot")
    if not png.is_file():
        raise RuntimeError(f"browser wrote no screenshot ({tail})")


def print_pdf(browser: Path, html_file: Path, pdf: Path, profile: Path) -> None:
    """Print ``html_file`` to ``pdf``; the page size comes from its ``@page`` rule.

    Printed to a side file first: a hung or failed print keeps the last good
    PDF (the 2026-11-28 pack lost its only PDF to a 120 s hang, 2026-12-15)."""
    pdf.parent.mkdir(parents=True, exist_ok=True)
    part = pdf.with_name(pdf.stem + ".part.pdf")
    part.unlink(missing_ok=True)
    argv = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        f"--user-data-dir={profile}",
        "--no-pdf-header-footer",
        f"--print-to-pdf={part}",
        html_file.resolve().as_uri(),
    ]
    try:
        tail = _browser(argv, 120, "PDF")
        if not part.is_file() or not part.stat().st_size:
            raise RuntimeError(f"browser wrote no PDF ({tail})")
        part.replace(pdf)
    finally:
        part.unlink(missing_ok=True)
