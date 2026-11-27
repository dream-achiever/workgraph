# SPDX-License-Identifier: Apache-2.0
"""Spoken mocks: the interviewer talks, you answer out loud (ADR-0081 §9).

Real rounds are spoken; a typed answer hides rambling, fillers and pace.
``career mock KIND --voice`` and ``career stories drill --voice``:

- the interviewer's lines are read aloud with macOS ``say`` (built in,
  offline);
- you answer out loud. With ``whisper-cli`` (whisper.cpp) and ``ffmpeg``
  installed and a model file (``WORKGRAPH_WHISPER_MODEL`` or
  ``~/.agents/career/whisper.bin``), your answer is recorded from the
  microphone until you press Enter and transcribed on this Mac. Without
  them, dictate into the terminal (macOS Dictation, press the microphone
  key twice) and press Enter on an empty line;
- every answer is timed: words per minute, fillers, and too long.

Nothing leaves the Mac: ``say`` and whisper.cpp both run locally.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Ask = Callable[[str], str]
Say = Callable[[str], None]
RATE = 185  # words per minute for ``say``: a calm interviewer
WPM_FAST = 170  # above this you are rushing
WPM_SLOW = 100  # below this you are searching for words
ANSWER_SECONDS = 180  # one spoken answer longer than this loses the room


def model_file() -> Path | None:
    env = os.environ.get("WORKGRAPH_WHISPER_MODEL", "")
    for p in [Path(env).expanduser()] if env else []:
        if p.is_file():
            return p
    p = Path.home() / ".agents" / "career" / "whisper.bin"
    return p if p.is_file() else None


def status() -> dict[str, Any]:
    """What this Mac can do: speak, record and transcribe."""
    return {
        "speak": shutil.which("say") is not None,
        "record": shutil.which("ffmpeg") is not None,
        "transcribe": shutil.which("whisper-cli") is not None
        and model_file() is not None,
    }


def setup_hint(st: dict[str, Any]) -> str:
    if st["record"] and st["transcribe"]:
        return ""
    return (
        "to record and transcribe answers: brew install whisper-cpp ffmpeg, then "
        "download a model (e.g. ggml-base.en.bin) to ~/.agents/career/whisper.bin; "
        "until then dictate (press the microphone key twice) and press Enter"
    )


_SPOKEN = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?(?:Q|Interviewer):\s*(.+)$", re.S)


def spoken_part(line: str) -> str:
    """The interviewer's words in a printed line, or ""."""
    m = _SPOKEN.match(line)
    return m[1].strip() if m else ""


def speak(text: str, run: Callable[..., Any] = subprocess.run) -> bool:
    if not text or shutil.which("say") is None:
        return False
    try:
        run(["say", "-r", str(RATE), text], check=False, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def say_aloud(base: Say, run: Callable[..., Any] = subprocess.run) -> Say:
    """``base`` (print) that also reads the interviewer's lines aloud."""

    def _say(line: str) -> None:
        base(line)
        words = spoken_part(line)
        if words:
            speak(words, run)

    return _say


def record_and_transcribe(prompt: str) -> str:
    """Record from the default microphone until Enter, transcribe locally."""
    model = model_file()
    if model is None:
        raise RuntimeError("no whisper model")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "answer.wav"
        print(f"{prompt}\n(recording: speak, then press Enter)")
        proc = subprocess.Popen(
            ["ffmpeg", "-loglevel", "quiet", "-f", "avfoundation", "-i", ":0",
             "-ac", "1", "-ar", "16000", "-y", str(wav)],
            stdin=subprocess.PIPE,
        )  # fmt: skip
        with contextlib.suppress(EOFError):
            input()
        if proc.stdin:
            proc.stdin.write(b"q")
            proc.stdin.close()
        proc.wait(timeout=30)
        out = subprocess.run(
            ["whisper-cli", "-m", str(model), "-f", str(wav), "-nt", "-np"],
            capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        text = " ".join(out.stdout.split())
    print(f"(heard) {text}")
    return text


@dataclass
class Timed:
    """An ``ask`` that times every answer (and records it when it can)."""

    base: Ask
    record: bool = False
    clock: Callable[[], float] = time.monotonic
    answers: list[tuple[float, str]] = field(default_factory=list)

    def __call__(self, prompt: str) -> str:
        start = self.clock()
        if self.record:
            try:
                text = record_and_transcribe(prompt)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"(recording failed: {str(exc)[:100]}; type or dictate)")
                text = self.base(prompt)
        else:
            text = self.base(prompt)
        if text.strip():
            self.answers.append((self.clock() - start, text))
        return text


def delivery_report(answers: list[tuple[float, str]]) -> list[str]:
    """One line per answer and one summary line with what to fix."""
    from workgraph.agents.career.stories_drill import delivery

    out = []
    tips: set[str] = set()
    for n, (secs, text) in enumerate(answers, 1):
        d = delivery(text, secs)
        out.append(
            f"  answer {n}: {d['words']} words in {d['seconds']} s"
            + (f", {d['wpm']} wpm" if d["wpm"] else "")
            + f", fillers {d['fillers']}"
        )
        if d["wpm"] and d["wpm"] > WPM_FAST:
            tips.add(f"slow down (over {WPM_FAST} wpm): pause after each decision")
        if d["wpm"] and d["wpm"] < WPM_SLOW:
            tips.add("long silences: say what you are weighing while you think")
        if d["fillers"] >= 3:
            tips.add("fillers: replace 'um/basically' with a short pause")
        if secs > ANSWER_SECONDS:
            tips.add(f"one answer ran past {ANSWER_SECONDS // 60} minutes: lead with "
                     "the answer, then the detail")  # fmt: skip
    return ["Delivery:", *out, *(f"  fix: {t}" for t in sorted(tips))]
