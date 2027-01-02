# SPDX-License-Identifier: Apache-2.0
"""Conference talks into the notes index as transcripts (ADR-0093 §4).

Talks from USENIX, QCon/InfoQ, CMU Database Group, Strange Loop and similar
explain distributed systems and incidents the way interviews ask about them.
``study talks add URL`` queues a talk; ``study talks run`` turns each queued
talk into a markdown transcript in ``~/.agents/study/talks/``, a folder the
notes index (``kb``) always reads, so the talks answer notes searches and
ground the daily packs.

Per talk, the cheapest free way first:

1. captions: ``yt-dlp --skip-download --write-subs --write-auto-subs
   --sub-langs en.* --sub-format vtt`` and the VTT cleaned to text
   (``talks_text``). No model involved.
2. no captions: ``yt-dlp -x`` (audio only), ``ffmpeg -ar 16000 -ac 1`` to a
   16 kHz mono WAV, ``whisper-cli -m MODEL -f WAV -otxt -of OUT`` (whisper.cpp,
   on this Mac). That is model work: it runs only when the model hours allow
   (``localmodels.hours``); otherwise the talk stays queued with the reason.

Missing tools leave the talk queued with a ``brew install`` hint. The queue
(``talks-queue.json``) is written atomically; states are ``queued``, ``done``,
``failed`` (after ``MAX_TRIES`` errors) and ``off-goal`` (set aside by
``talks_discover``: found by it and no longer on your goals).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from workgraph import clock, featurelog
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.notes import kb
from workgraph.agents.study.videos import talks_text
from workgraph.state import write_text_atomic

MAX_TRIES = 3
MIN_TEXT = 200  # shorter caption text is treated as no captions
META_TIMEOUT = 120
SUBS_TIMEOUT = 300
AUDIO_TIMEOUT = 3600
WHISPER_TIMEOUT = 4 * 3600
HINT_YTDLP = "install with: brew install yt-dlp"
HINT_AUDIO = (
    "no captions; to transcribe on this Mac install with: brew install ffmpeg "
    "whisper-cpp, and put a whisper model (e.g. ggml-base.en.bin) at "
    "~/.agents/career/whisper.bin or set WORKGRAPH_WHISPER_MODEL"
)

# YouTube asks some Macs to sign in before it serves a video to yt-dlp
# (study-talks, 2026-12-15): retried once with your browser's youtube.com
# cookies, as yt-dlp's own message suggests
BOT_CHECK = re.compile(r"confirm you.{0,3}re not a bot|--cookies-from-browser", re.I)

Run = Callable[..., Any]  # subprocess.run-compatible
Which = Callable[[str], str | None]
Log = Callable[[str], None]


def queue_path(paths: HubPaths) -> Path:
    return cfgmod.study_dir(paths) / "talks-queue.json"


def talk_id(url: str) -> str:
    return hashlib.sha1(url.strip().encode()).hexdigest()[:10]


def load(paths: HubPaths) -> list[dict[str, Any]]:
    rows = cfgmod.read_obj(queue_path(paths)).get("talks")
    return (
        [r for r in rows if isinstance(r, dict) and r.get("url")]
        if isinstance(rows, list)
        else []
    )


def save(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    cfgmod.write_json(queue_path(paths), {"talks": rows})


def _now() -> str:
    return clock.local().isoformat(timespec="seconds")


def add(
    paths: HubPaths, url: str, title: str = "", source: str = "", channel: str = ""
) -> tuple[dict[str, Any], bool]:
    """Queue ``url``; (row, True) when new. A failed talk added again is retried.

    ``source``: who queued it; ``"channel"`` marks a talk ``talks_discover``
    found, the only kind it may set aside later (yours stay as you added them).
    ``channel``: the followed channel it came from (``study talks progress``).
    """
    url = url.strip()
    if not re.match(r"^https?://", url):
        raise ValueError(f"{url!r}: give the talk's http(s) URL")
    rows = load(paths)
    for row in rows:
        if row["url"] == url:
            changed = False
            if row.get("state") == "failed":
                row.update(state="queued", tries=0, reason="", updated=_now())
                changed = True
            if channel and not row.get("channel"):
                row["channel"], changed = channel, True
            if changed:
                save(paths, rows)
            return row, False
    row = {
        "id": talk_id(url),
        "url": url,
        "title": title.strip(),
        "state": "queued",
        "reason": "",
        "tries": 0,
        "added": _now(),
        "updated": _now(),
        "file": "",
        **({"source": source} if source else {}),
        **({"channel": channel} if channel else {}),
    }
    rows.append(row)
    save(paths, rows)
    return row, True


def set_channels(paths: HubPaths, by_url: dict[str, str]) -> int:
    """Record the channel of queued talks that have none yet (talks queued
    before channels were kept); one save. How many rows changed."""
    if not by_url:
        return 0
    rows = load(paths)
    n = 0
    for row in rows:
        ch = by_url.get(row["url"])
        if ch and not row.get("channel"):
            row["channel"] = ch
            n += 1
    if n:
        save(paths, rows)
    return n


@dataclass
class Tools:
    """What the pipeline calls; tests pass fakes."""

    run: Run = subprocess.run
    which: Which = shutil.which
    whisper_model: Callable[[], Path | None] = field(default=lambda: _whisper_model())
    closed: Callable[[], str] = field(default=lambda: "")  # "" = model work allowed
    # youtube.com cookies of your signed-in browser ({}: none); only read
    # after a bot check, written to a private file that is deleted after
    cookies: Callable[[], dict[str, str]] = field(default=lambda: {})


def _whisper_model() -> Path | None:
    voice = feature_hooks.load("career.voice")

    return cast("Path | None", voice.model_file())


def default_tools(paths: HubPaths) -> Tools:
    from workgraph.agents.hub import model_hours as hours

    def closed() -> str:
        return "" if hours.allowed(paths) else hours.closed_reason(paths) or "closed"

    def youtube_cookies() -> dict[str, str]:
        from workgraph.agents.study.core import cookies

        if not cfgmod.load(paths).site_google_auto:
            return {}  # your Google session stays in your browser
        return cookies.for_host(paths.home, "youtube.com", google=True)

    return Tools(closed=closed, cookies=youtube_cookies)


class Wait(Exception):
    """The talk stays queued: a tool is missing or model hours are closed."""


def _call(t: Tools, argv: list[str], timeout: int, cwd: Path | None = None) -> str:
    done = t.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        cwd=str(cwd) if cwd else None,
    )
    if getattr(done, "returncode", 1) != 0:
        err = str(getattr(done, "stderr", "") or "").strip().splitlines()
        raise RuntimeError(f"{Path(argv[0]).name} failed: {(err or ['?'])[-1][:200]}")
    return str(getattr(done, "stdout", "") or "")


def _info(
    t: Tools, ytdlp: str, url: str, extra: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Title, channel, upload date and duration from ``yt-dlp -J`` (best effort)."""
    try:
        out = _call(
            t,
            [ytdlp, *extra, "-J", "--no-playlist", "--no-warnings", url],
            META_TIMEOUT,
        )
        data = json.loads(out)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        "title": data.get("title") or "",
        "channel": data.get("channel") or data.get("uploader") or "",
        "upload_date": data.get("upload_date") or "",
        "duration": data.get("duration") or "",
    }


def _captions(
    t: Tools, ytdlp: str, url: str, tmp: Path, extra: tuple[str, ...] = ()
) -> str:
    _call(
        t,
        [ytdlp, *extra, "--skip-download", "--write-subs", "--write-auto-subs",
         "--sub-langs", "en.*", "--sub-format", "vtt", "--no-playlist",
         "-o", str(tmp / "talk.%(ext)s"), url],
        SUBS_TIMEOUT,
    )  # fmt: skip
    subs = sorted(tmp.glob("*.vtt"), key=lambda p: (p.name != "talk.en.vtt", p.name))
    if not subs:
        return ""
    return talks_text.vtt_to_text(subs[0].read_text(encoding="utf-8", errors="replace"))


def _whisper(
    t: Tools, ytdlp: str, url: str, tmp: Path, extra: tuple[str, ...] = ()
) -> str:
    ffmpeg, whisper = t.which("ffmpeg"), t.which("whisper-cli")
    model = t.whisper_model()
    if not ffmpeg or not whisper or model is None:
        raise Wait(HINT_AUDIO)
    why = t.closed()
    if why:
        raise Wait(f"transcription waits for model hours: {why}")
    _call(
        t,
        [ytdlp, *extra, "-x", "--no-playlist", "-o", str(tmp / "audio.%(ext)s"), url],
        AUDIO_TIMEOUT,
    )
    audio = [p for p in sorted(tmp.glob("audio.*")) if p.suffix != ".part"]
    if not audio:
        raise RuntimeError("yt-dlp wrote no audio file")
    wav = tmp / "talk16k.wav"
    _call(
        t,
        [ffmpeg, "-y", "-i", str(audio[0]), "-ar", "16000", "-ac", "1", str(wav)],
        AUDIO_TIMEOUT,
    )
    out = tmp / "whisper"
    _call(
        t,
        [whisper, "-m", str(model), "-f", str(wav), "-otxt", "-of", str(out), "-np"],
        WHISPER_TIMEOUT,
    )
    txt = out.with_suffix(".txt")
    if not txt.is_file():
        raise RuntimeError("whisper-cli wrote no transcript")
    return " ".join(txt.read_text(encoding="utf-8", errors="replace").split())


def _fetch(
    t: Tools, ytdlp: str, url: str, tmp: Path, extra: tuple[str, ...] = ()
) -> tuple[dict[str, Any], str, str]:
    """(info, transcript, how): captions first, else whisper.cpp."""
    info = _info(t, ytdlp, url, extra)
    text, how = _captions(t, ytdlp, url, tmp, extra), "captions"
    if len(text) < MIN_TEXT:
        text, how = _whisper(t, ytdlp, url, tmp, extra), "whisper.cpp"
    return info, text, how


def _cookie_jar(t: Tools, tmp: Path, exc: Exception) -> str | None:
    """A Netscape cookie file (mode 600, inside ``tmp``) for a retry after
    YouTube's bot check; None for any other error or when you are not signed
    in to YouTube in a browser."""
    if not BOT_CHECK.search(str(exc)):
        return None
    try:
        got = t.cookies()
    except Exception:  # c) Keychain refused, no browser: keep the first error
        from workgraph import report

        report.exception(
            "study-talks",
            "read YouTube cookies for a retry",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return None
    if not got:
        return None
    rows = ["# Netscape HTTP Cookie File"] + [
        f".youtube.com\tTRUE\t/\tTRUE\t0\t{k}\t{v}" for k, v in sorted(got.items())
    ]
    path = tmp / "cookies.txt"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(rows) + "\n")
    return str(path)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:60].rstrip("-") or "talk"


def transcribe(paths: HubPaths, row: dict[str, Any], t: Tools) -> Path:
    """Write ``row``'s transcript; raises :class:`Wait` to keep it queued."""
    ytdlp = t.which("yt-dlp")
    if not ytdlp:
        raise Wait(HINT_YTDLP)
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        try:
            info, text, how = _fetch(t, ytdlp, row["url"], tmp)
        except RuntimeError as exc:
            jar = _cookie_jar(t, tmp, exc)
            if jar is None:
                raise
            info, text, how = _fetch(t, ytdlp, row["url"], tmp, ("--cookies", jar))
    if len(text) < MIN_TEXT:
        raise RuntimeError("the transcript is empty")
    info = {**info, "url": row["url"]}
    if row.get("title"):
        info["title"] = row["title"]
    d = kb.talks_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{_slug(str(info.get('title') or ''))}-{row['id']}.md"
    write_text_atomic(path, talks_text.markdown(info, text, how))
    return path


@featurelog.feature("talks")
def run(paths: HubPaths, limit: int, tools: Tools, log: Log) -> dict[str, int]:
    """Process up to ``limit`` queued talks; counts per outcome."""
    rows = load(paths)
    counts = {"done": 0, "waiting": 0, "failed": 0, "error": 0}
    for row in [r for r in rows if r.get("state") == "queued"][: max(0, limit)]:
        try:
            path = transcribe(paths, row, tools)
        except Wait as w:
            row.update(reason=str(w), updated=_now())
            counts["waiting"] += 1
            log(f"waiting: {row['url']}: {w}")
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            row["tries"] = int(row.get("tries") or 0) + 1
            failed = row["tries"] >= MAX_TRIES
            row.update(
                state="failed" if failed else "queued",
                reason=str(exc)[:300],
                updated=_now(),
            )
            counts["failed" if failed else "error"] += 1
            log(f"{'failed' if failed else 'error'}: {row['url']}: {exc}")
        else:
            row.update(state="done", reason="", file=str(path), updated=_now())
            counts["done"] += 1
            log(f"saved {path}")
        save(paths, rows)  # after each talk: a killed run keeps its progress
    return counts
