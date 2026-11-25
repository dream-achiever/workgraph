# SPDX-License-Identifier: Apache-2.0
"""Study notifications from their own small app; a click opens the study page.

``osascript -e 'display notification …'`` posts as Script Editor, so clicking
a card on the lock screen opened an empty Script Editor document. This module
builds a tiny AppleScript app (``osacompile``, part of macOS, nothing to
install) in ``~/Applications``. workgraph writes the cards to a queue file
and starts the app in the background; the app posts them under its own name.
When a notification is clicked, or the app is opened from Spotlight or the
Dock, macOS starts (or reopens) the app; with an empty queue it opens the
files listed in ``open-target`` (the day's large-print PDF, else the card
images, one per line) in Preview to scroll through all cards.

The app also owns the ``workgraph-study://`` link scheme: a "Got it / Shaky /
Missed" link in the PDF or page runs ``study rate-url <link>``, which accepts
only a rating of an existing question (``learn.parse_rate_url``), and the app
shows the result as a notification.

The app is rebuilt when ``APP_VERSION`` changes or the hub moves. macOS asks
once to allow its notifications.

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
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.config import study_dir

APP_NAME = "Workgraph Study"
BUNDLE_ID = "dev.workgraph.study-notifier"
APP_VERSION = "3"
URL_SCHEME = "workgraph-study"  # rating links in the PDF and page (learn.rate_url)
LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)
Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
HOLD_MAX = 10  # held notifications kept; older ones are dropped


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)


def app_path(paths: HubPaths) -> Path:
    return paths.home / "Applications" / f"{APP_NAME}.app"


def _dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "notify"


def queue_file(paths: HubPaths) -> Path:
    return _dir(paths) / "queue.tsv"


def target_file(paths: HubPaths) -> Path:
    return _dir(paths) / "open-target"


def held_file(paths: HubPaths) -> Path:
    return _dir(paths) / "held.json"


def in_quiet(paths: HubPaths, now: dt.datetime | None = None) -> bool:
    """Inside the developer's quiet hours? A broken config uses the default
    hours, so a typo never turns notifications back on during work."""
    now = now or dt.datetime.now()
    try:
        cfg = cfgmod.load(paths)
    except (ValueError, OSError):
        cfg = cfgmod.StudyConfig()
    return cfg.in_quiet(now)


def _osa(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def workgraph_bin() -> str:
    """The workgraph executable the app calls for a rating link."""
    import shutil

    # the PATH entry as found, not resolved: a resolved path points into the
    # tool's versioned install and breaks on a self-update (RISKS.md R28)
    found = shutil.which("workgraph")
    return found or str(Path(sys.argv[0]).absolute())


def script(paths: HubPaths) -> str:
    q, t = _osa(str(queue_file(paths))), _osa(str(target_file(paths)))
    rate = _osa(
        f"WORKGRAPH_HUB_HOME={_shq(str(paths.home))} {_shq(workgraph_bin())} "
        "agents study rate-url "
    )
    return f"""-- workgraph study notifier {APP_VERSION}
on openTarget()
	try
		set cmd to "/usr/bin/open -a Preview"
		set n to 0
		repeat with p in paragraphs of (read (POSIX file {t}) as «class utf8»)
			if (p as text) is not "" then
				set cmd to cmd & " " & quoted form of (p as text)
				set n to n + 1
			end if
		end repeat
		if n > 0 then do shell script cmd
	end try
end openTarget

on run
	set txt to ""
	try
		set txt to read (POSIX file {q}) as «class utf8»
		do shell script "/bin/rm -f " & quoted form of {q}
	end try
	if txt is "" then
		openTarget()
		return
	end if
	set AppleScript's text item delimiters to tab
	repeat with ln in paragraphs of txt
		set parts to text items of (ln as text)
		if (count of parts) ≥ 2 then
			display notification (item 2 of parts) with title (item 1 of parts)
			delay 0.4
		end if
	end repeat
	set AppleScript's text item delimiters to ""
end run

on reopen
	openTarget()
end reopen

on open location theURL
	try
		set msg to do shell script {rate} & quoted form of theURL
		display notification msg with title "Study rating saved"
	on error errText
		display notification errText with title "Study rating not saved"
	end try
end open location
"""


def _shq(text: str) -> str:
    """Single-quoted for /bin/sh."""
    return "'" + text.replace("'", "'\\''") + "'"


def _stamp(paths: HubPaths) -> str:
    return f"{APP_VERSION}|{study_dir(paths)}|{workgraph_bin()}"


def ensure_app(paths: HubPaths, run: Run = _run) -> Path:
    """Build (or rebuild) the notifier app; returns its path."""
    app = app_path(paths)
    info = app / "Contents" / "Info.plist"
    try:
        current = plistlib.loads(info.read_bytes()).get("WorkgraphStamp")
    except (OSError, ValueError):
        current = None
    if current == _stamp(paths):
        return app
    app.parent.mkdir(parents=True, exist_ok=True)
    src = _dir(paths) / "notifier.applescript"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(script(paths), encoding="utf-8")
    done = run(["/usr/bin/osacompile", "-o", str(app), str(src)])
    if done.returncode != 0:
        raise RuntimeError(f"osacompile failed: {(done.stderr or '').strip()[:200]}")
    data = plistlib.loads(info.read_bytes())
    data.update(
        {
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleName": APP_NAME,
            "LSUIElement": True,  # no Dock icon, no menu bar
            "CFBundleURLTypes": [
                {
                    "CFBundleURLName": "Workgraph Study rating",
                    "CFBundleURLSchemes": [URL_SCHEME],
                }
            ],
            "WorkgraphStamp": _stamp(paths),
        }
    )
    info.write_bytes(plistlib.dumps(data))
    run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)])  # ad hoc
    run([LSREGISTER, "-f", str(app)])  # so rating links open this app
    return app


def _clean(text: str) -> str:
    return " ".join(text.replace("\t", " ").split())


def _load_held(paths: HubPaths) -> tuple[list[tuple[str, str]], list[Path]]:
    try:
        raw = json.loads(held_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    if not isinstance(raw, dict):
        return [], []
    items = [
        (str(x[0]), str(x[1]))
        for x in raw.get("items") or []
        if isinstance(x, list) and len(x) == 2
    ]
    return items, [Path(str(p)) for p in raw.get("target") or []]


def _kind(title: str) -> str:
    """ "Job leads: 3 new (1 AI)" -> "job leads"; the title without its details."""
    return title.split(":", 1)[0].strip().lower()


def hold(
    paths: HubPaths, items: list[tuple[str, str]], open_target: list[Path] | None
) -> None:
    """Keep notifications for after quiet hours; a newer one with the same
    kind replaces the older (one "Job leads: ..." note, not one per run)."""
    held, target = _load_held(paths)
    kinds = {_kind(t) for t, _ in items}
    merged = [x for x in held if _kind(x[0]) not in kinds] + list(items)
    data = {
        "items": [list(x) for x in merged[-HOLD_MAX:]],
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
    run: Run = _run,
    now: dt.datetime | None = None,
    respect_quiet: bool = True,
) -> int:
    """Post notifications in order (the last one ends on top); returns how many.

    In quiet hours nothing is posted: the items are held (0 is returned) and
    go out with the first post after quiet hours. ``respect_quiet`` False is
    for a command the developer typed (``study lockscreen --now``)."""
    if sys.platform != "darwin" or not items:
        return 0
    if respect_quiet and in_quiet(paths, now):
        with contextlib.suppress(OSError):  # never post instead, in quiet hours
            hold(paths, items, open_target)
        return 0
    held, held_target = _load_held(paths)
    sent = _send(paths, held + list(items), open_target or held_target, run)
    if held:
        held_file(paths).unlink(missing_ok=True)
    return sent


def flush_held(paths: HubPaths, now: dt.datetime | None = None, run: Run = _run) -> int:
    """Post what quiet hours held, once they are over; returns how many."""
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
    items: list[tuple[str, str]],
    open_target: list[Path] | None,
    run: Run,
) -> int:
    app = ensure_app(paths, run)
    queue_file(paths).parent.mkdir(parents=True, exist_ok=True)  # may be deleted
    if open_target:
        target_file(paths).write_text(
            "\n".join(str(p) for p in open_target) + "\n", encoding="utf-8"
        )
    lines = [f"{_clean(t)[:120]}\t{_clean(b)[:400]}" for t, b in items]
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
