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
        pixels = re.search(r"Resolution:\s*(\d+)\s*x\s*(\d+)", out)
        looks = re.search(r"UI Looks like:\s*(\d+)\s*x\s*(\d+)", out)
        if pixels and looks:
            w, h = int(looks.group(1)), int(looks.group(2))
            return Screen(w, h, max(1, round(int(pixels.group(1)) / w)))
        if pixels:
            pw, ph = int(pixels.group(1)), int(pixels.group(2))
            scale = 2 if "Retina" in out else 1
            return Screen(pw // scale, ph // scale, scale)
    return Screen(1512, 982, 2)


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
    done = subprocess.run(argv, capture_output=True, text=True, timeout=90, check=False)
    if not png.is_file():
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:]
        raise RuntimeError(f"browser wrote no screenshot ({' '.join(tail)[:200]})")


def print_pdf(browser: Path, html_file: Path, pdf: Path, profile: Path) -> None:
    """Print ``html_file`` to ``pdf``; the page size comes from its ``@page`` rule."""
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.unlink(missing_ok=True)
    argv = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        f"--user-data-dir={profile}",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf}",
        html_file.resolve().as_uri(),
    ]
    done = subprocess.run(
        argv, capture_output=True, text=True, timeout=120, check=False
    )
    if not pdf.is_file():
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:]
        raise RuntimeError(f"browser wrote no PDF ({' '.join(tail)[:200]})")
