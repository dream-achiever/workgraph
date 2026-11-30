# SPDX-License-Identifier: Apache-2.0
"""The X header image (1500x500): drawn as SVG, turned into PNG locally.

X shows your photo over the lower left corner, so text stays right of it.
PNG comes from headless Chrome (a throw-away profile, never yours) or, when
Chrome is missing, from macOS Quick Look; without either the SVG is kept
and the kit says so. Nothing leaves the Mac.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from workgraph.agents.career.presence import graphics
from workgraph.agents.career.presence.model import Profile

W, H = 1500, 500
LEFT = 430  # clear of the profile photo
CHROME = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)
Run = Callable[[list[str]], int]
_e = graphics._e


def svg(prof: Profile, metrics: list[str]) -> str:
    items = graphics.metrics(prof, metrics)[:3]
    role = re.sub(r"\s*\([^)]*\)", "", prof.title or prof.headline.split(" · ")[0])
    size = graphics._fit(role, W - LEFT - 60, 64, 36)
    sub = f"{prof.company} · {prof.location.split(',')[0]}".strip(" ·")
    body = [
        f'<rect width="{W}" height="{H}" fill="#0d1117"/>',
        f'<rect width="{W}" height="{H}" fill="url(#g)" opacity="0.35"/>',
        f'<text x="{LEFT}" y="150" font-size="{size}" font-weight="700" '
        f'fill="#f0f6fc">{_e(role)}</text>',
        f'<text x="{LEFT}" y="205" font-size="30" fill="#8b949e">{_e(sub)}</text>',
    ]
    x = LEFT
    for value, label in items:
        body.append(
            f'<text x="{x}" y="315" font-size="56" font-weight="700" '
            f'fill="url(#ink)">{_e(value)}</text>'
        )
        for i, part in enumerate(graphics._wrap(label, 300, 22, 2)):
            body.append(
                f'<text x="{x}" y="{352 + 28 * i}" font-size="22" '
                f'fill="#8b949e">{_e(part)}</text>'
            )
        x += 350
    if prof.building:
        line = graphics._wrap(f"Building {prof.building}", W - LEFT - 60, 26, 1)[0]
        body.append(
            f'<text x="{LEFT}" y="455" font-size="26" fill="#c9d1d9">{_e(line)}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}">'
        f"<style>text{{font-family:{graphics.FONT}}}</style><defs>"
        "<linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
        "<stop offset='0' stop-color='#1f6feb'/><stop offset='1' stop-color='#8957e5'/>"
        "</linearGradient><linearGradient id='ink' x1='0' x2='1'>"
        "<stop offset='0' stop-color='#58a6ff'/><stop offset='1' stop-color='#d2a8ff'/>"
        f"</linearGradient></defs>{''.join(body)}</svg>\n"
    )


def _run(argv: list[str]) -> int:
    try:
        return subprocess.run(
            argv, capture_output=True, timeout=60, check=False
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def to_png(src: Path, dest: Path, run: Run = _run) -> str:
    """Write ``dest``; returns the tool used, or "" when none could."""
    dest.unlink(missing_ok=True)
    for exe in CHROME:
        if not Path(exe).is_file():
            continue
        with tempfile.TemporaryDirectory() as prof:
            argv = [exe, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    f"--user-data-dir={prof}", "--no-first-run",
                    f"--window-size={W},{H}", f"--screenshot={dest}"]  # fmt: skip
            run([*argv, src.as_uri()])
        if dest.is_file() and dest.stat().st_size:
            return "chrome"
    if shutil.which("qlmanage"):
        with tempfile.TemporaryDirectory() as out:
            run(["qlmanage", "-t", "-s", str(W), "-o", out, str(src)])
            got = Path(out) / f"{src.name}.png"
            if got.is_file():
                shutil.move(str(got), dest)
                return "quicklook"
    return ""
