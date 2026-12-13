# SPDX-License-Identifier: Apache-2.0
"""Study notifications from their own small app; a click opens the study page.

A banner needs an app of its own, or a click opens whatever app sent it. This
module builds a tiny native app (Swift, ``UserNotifications``; source in
``notifier_swift``) with ``swiftc`` in ``~/Applications``. No AppleScript:
``osascript`` / ``osacompile`` hang or are blocked on company-managed Macs.
workgraph writes the cards to a queue file and starts the app in the
background; the app posts them under its own name. When a notification is
clicked, or the app is opened from Spotlight or the Dock, macOS starts (or
reopens) the app; with an empty queue it opens the files listed in
``open-target`` (the day's large-print PDF, else the card images, one per
line) in Preview to scroll through all cards.

The app also owns the ``workgraph-study://`` link scheme: a "Got it / Shaky /
Missed" link in the PDF or page runs ``study rate-url <link>``, which accepts
only a rating of an existing question (``learn.parse_rate_url``), and the app
shows the result as a notification.

The app is rebuilt when ``APP_VERSION`` changes or the hub moves. macOS asks
once to allow its notifications. Without a Swift compiler (no Xcode Command
Line Tools) banners go through ``terminal-notifier`` when it is installed,
else they are appended to ``notify/inbox.log`` so nothing is lost.

Quiet hours (study ``config.json`` ``quiet``, 11:00-18:00 on weekdays by
default) hold every notification posted here: study and career (job leads,
reminders) alike. A held notification is kept in ``notify/held.json`` and
posted after quiet hours end, by the next ``post`` or ``flush_held`` (the
study jobs call it every few minutes).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.config import study_dir

APP_NAME = "Workgraph Study"
BUNDLE_ID = "dev.workgraph.study-notifier"
APP_VERSION = "5"  # 4: native Swift app (was AppleScript); 5: per-banner click link
URL_SCHEME = "workgraph-study"  # rating links in the PDF and page (learn.rate_url)
LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)
EXE = "WorkgraphStudy"
Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
HOLD_MAX = 10  # held notifications kept; older ones are dropped


class NoNativeApp(RuntimeError):
    """No Swift compiler on this Mac: the native app cannot be built."""


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """A hung tool is a failed run (exit 124); the first ``swiftc`` build
    can take a minute."""
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=300, check=False
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "timed out after 300 s")


def app_path(paths: HubPaths) -> Path:
    return paths.home / "Applications" / f"{APP_NAME}.app"


def _dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "notify"


def inbox_file(paths: HubPaths) -> Path:
    return _dir(paths) / "inbox.log"


def queue_file(paths: HubPaths) -> Path:
    return _dir(paths) / "queue.tsv"


def target_file(paths: HubPaths) -> Path:
    return _dir(paths) / "open-target"


def held_file(paths: HubPaths) -> Path:
    return _dir(paths) / "held.json"


def in_quiet(paths: HubPaths, now: dt.datetime | None = None) -> bool:
    """Inside the developer's quiet hours (``config.quiet_now``)?"""
    return cfgmod.quiet_now(paths, now)


def workgraph_bin() -> str:
    """The workgraph executable the app calls for a rating link."""
    # the PATH entry as found, not resolved: a resolved path points into the
    # tool's versioned install and breaks on a self-update (RISKS.md R28)
    found = shutil.which("workgraph")
    return found or str(Path(sys.argv[0]).absolute())


def _stamp(paths: HubPaths) -> str:
    return f"{APP_VERSION}|{study_dir(paths)}|{workgraph_bin()}"


def ensure_app(paths: HubPaths, run: Run | None = None) -> Path:
    """Build (or rebuild) the notifier app; returns its path.

    Raises ``NoNativeApp`` when this Mac has no Swift compiler."""
    from workgraph.agents.study import notifier_swift

    run = run or _run
    app = app_path(paths)
    info = app / "Contents" / "Info.plist"
    try:
        current = plistlib.loads(info.read_bytes()).get("WorkgraphStamp")
    except (OSError, ValueError):
        current = None
    if current == _stamp(paths):
        return app
    if run(["/usr/bin/xcode-select", "-p"]).returncode != 0:
        raise NoNativeApp("no Swift compiler (xcode-select --install adds it)")
    shutil.rmtree(app, ignore_errors=True)  # our own build; an old AppleScript one too
    (_dir(paths) / "notifier.applescript").unlink(missing_ok=True)  # its old source
    exe_dir = app / "Contents" / "MacOS"
    exe_dir.mkdir(parents=True, exist_ok=True)
    src = _dir(paths) / "notifier.swift"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(notifier_swift.SOURCE, encoding="utf-8")
    done = run(["/usr/bin/swiftc", "-O", "-o", str(exe_dir / EXE), str(src)])
    if done.returncode != 0:
        raise RuntimeError(f"swiftc failed: {(done.stderr or '').strip()[:200]}")
    data = {
        "CFBundleExecutable": EXE,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "LSUIElement": True,  # no Dock icon, no menu bar
        "NSHighResolutionCapable": True,
        "CFBundleURLTypes": [
            {
                "CFBundleURLName": "Workgraph Study rating",
                "CFBundleURLSchemes": [URL_SCHEME],
            }
        ],
        "WorkgraphQueue": str(queue_file(paths)),
        "WorkgraphTarget": str(target_file(paths)),
        "WorkgraphHome": str(paths.home),
        "WorkgraphRate": [workgraph_bin(), "agents", "study", "rate-url"],
        "WorkgraphStamp": _stamp(paths),
    }
    info.write_bytes(plistlib.dumps(data))
    run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)])  # ad hoc
    run([LSREGISTER, "-f", str(app)])  # so rating links open this app
    return app


def _fallback(paths: HubPaths, items: list[tuple[str, str]], run: Run) -> int:
    """No native app: ``terminal-notifier`` if installed, else the inbox file."""
    tn = shutil.which("terminal-notifier")
    if tn:
        sent = 0
        for t, b in items:
            done = run([tn, "-title", _clean(t)[:120], "-message", _clean(b)[:400]])
            sent += done.returncode == 0
        return sent
    inbox = inbox_file(paths)
    inbox.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().isoformat(timespec="seconds")
    with inbox.open("a", encoding="utf-8") as fh:
        for t, b in items:
            fh.write(f"{stamp}\t{_clean(t)[:120]}\t{_clean(b)[:400]}\n")
    return 0


def _clean(text: str) -> str:
    return " ".join(text.replace("\t", " ").split())


Item = tuple[str, str, str]  # title, body, click link ('' = open the target files)


def _link(click: str) -> str:
    """``click`` when it is one of the app's own links, else ''."""
    c = _clean(click)
    return c if c.startswith(f"{URL_SCHEME}://") else ""


def _with(items: list[tuple[str, str]], click: str) -> list[Item]:
    link = _link(click)
    return [(t, b, link) for t, b in items]


def _load_held(paths: HubPaths) -> tuple[list[Item], list[Path]]:
    try:
        raw = json.loads(held_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    if not isinstance(raw, dict):
        return [], []
    items = [
        (str(x[0]), str(x[1]), _link(str(x[2])) if len(x) == 3 else "")
        for x in raw.get("items") or []
        if isinstance(x, list) and len(x) in (2, 3)
    ]
    return items, [Path(str(p)) for p in raw.get("target") or []]


def _kind(title: str) -> str:
    """ "Job leads: 3 new (1 AI)" -> "job leads"; the title without its details."""
    return title.split(":", 1)[0].strip().lower()


def hold(
    paths: HubPaths,
    items: list[tuple[str, str]],
    open_target: list[Path] | None,
    click: str = "",
) -> None:
    """Keep notifications for after quiet hours; a newer one with the same
    kind replaces the older (one "Job leads: ..." note, not one per run)."""
    held, target = _load_held(paths)
    kinds = {_kind(t) for t, _ in items}
    merged = [x for x in held if _kind(x[0]) not in kinds] + _with(items, click)
    data = {
        "items": [list(x) if x[2] else list(x[:2]) for x in merged[-HOLD_MAX:]],
        "target": [str(p) for p in (open_target or target)],
    }
    file = held_file(paths)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(file)


def held_count(paths: HubPaths) -> int:
    return len(_load_held(paths)[0])


def post(
    paths: HubPaths,
    items: list[tuple[str, str]],
    open_target: list[Path] | None = None,
    run: Run | None = None,
    now: dt.datetime | None = None,
    respect_quiet: bool = True,
    click: str = "",
) -> int:
    """Post notifications in order (the last one ends on top); returns how many.

    In quiet hours nothing is posted: the items are held (0 is returned) and
    go out with the first post after quiet hours. ``respect_quiet`` False is
    for a command the developer typed (``study lockscreen --now``). ``click``
    (a ``workgraph-study://`` link) is what a click on these banners runs;
    without one a click opens ``open_target`` as before."""
    run = run or _run  # looked up per call, so tests can replace the real one
    if sys.platform != "darwin" or not items:
        return 0
    if respect_quiet and in_quiet(paths, now):
        with contextlib.suppress(OSError):  # never post instead, in quiet hours
            hold(paths, items, open_target, click)
        return 0
    held, held_target = _load_held(paths)
    sent = _send(paths, held + _with(items, click), open_target or held_target, run)
    if held:
        held_file(paths).unlink(missing_ok=True)
    return sent


def flush_held(
    paths: HubPaths, now: dt.datetime | None = None, run: Run | None = None
) -> int:
    """Post what quiet hours held, once they are over; returns how many."""
    run = run or _run
    if sys.platform != "darwin" or in_quiet(paths, now):
        return 0
    items, target = _load_held(paths)
    if not items:
        held_file(paths).unlink(missing_ok=True)
        return 0
    sent = _send(paths, items, target, run)
    held_file(paths).unlink(missing_ok=True)
    return sent


def _send(
    paths: HubPaths,
    items: list[Item],
    open_target: list[Path] | None,
    run: Run,
) -> int:
    try:
        app = ensure_app(paths, run)
    except NoNativeApp:
        return _fallback(paths, [(t, b) for t, b, _ in items], run)
    queue_file(paths).parent.mkdir(parents=True, exist_ok=True)  # may be deleted
    if open_target:
        target_file(paths).write_text(
            "\n".join(str(p) for p in open_target) + "\n", encoding="utf-8"
        )
    lines = [
        f"{_clean(t)[:120]}\t{_clean(b)[:400]}" + (f"\t{link}" if link else "")
        for t, b, link in items
    ]
    q = queue_file(paths)
    tmp = q.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(q)
    # -g: stay in the background; -W: wait until every notification is posted
    done = run(["/usr/bin/open", "-g", "-W", str(app)])
    if done.returncode != 0:
        raise RuntimeError(
            f"could not start {APP_NAME}: {(done.stderr or '').strip()[:200]}"
        )
    return len(items)
