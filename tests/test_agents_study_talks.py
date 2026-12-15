# SPDX-License-Identifier: Apache-2.0
"""Talk transcripts (ADR-0093 §4): VTT clean-up, queue states, fake tools."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_talks, kb, talks, talks_text
from workgraph.agents.study import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


ROLLING = """WEBVTT
Kind: captions
Language: en

NOTE a comment
spanning lines

1
00:00:00.000 --> 00:00:02.000 align:start
hello <00:00:00.500><c>everyone</c>

00:00:02.000 --> 00:00:04.000
hello everyone
today we talk about raft

00:00:04.000 --> 00:00:06.000
today we talk about raft
leader &amp; followers
"""


def test_vtt_cleaning_drops_timings_tags_and_rolling_repeats() -> None:
    text = talks_text.vtt_to_text(ROLLING)
    assert text == "hello everyone today we talk about raft leader & followers"


def test_markdown_header_and_paragraphs() -> None:
    info = {"title": "Raft  talk", "url": "https://x", "channel": "C",
            "upload_date": "20240102", "duration": 3725}  # fmt: skip
    md = talks_text.markdown(info, "One. " * 400, "captions")
    assert md.startswith("# Raft talk\n")
    assert "- Date: 2024-01-02" in md and "- Duration: 1:02:05" in md
    assert md.count("\n\n") > 3


class _Done:
    def __init__(self, stdout: str = "", rc: int = 0) -> None:
        self.stdout, self.returncode, self.stderr = stdout, rc, "boom"


def _tools(tmp: Path, captions: bool, closed: str = "", have: set[str] | None = None):  # type: ignore[no-untyped-def]
    have = {"yt-dlp", "ffmpeg", "whisper-cli"} if have is None else have
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> _Done:
        calls.append(argv)
        if "-J" in argv:
            meta = {"title": "Talk", "channel": "Ch", "upload_date": "20250101"}
            return _Done(json.dumps({**meta, "duration": 60}))
        if "--write-subs" in argv and captions:
            out = Path(argv[argv.index("-o") + 1]).with_name("talk.en.vtt")
            out.write_text(ROLLING.replace("raft", "raft consensus " * 20))
        if "-x" in argv:
            Path(argv[argv.index("-o") + 1].replace("%(ext)s", "m4a")).write_text("a")
        if argv[0].endswith("whisper-cli"):
            of = Path(argv[argv.index("-of") + 1])
            of.with_suffix(".txt").write_text("spoken words " * 50)
        return _Done()

    t = talks.Tools(
        run=run,
        which=lambda n: f"/bin/{n}" if n in have else None,
        whisper_model=lambda: tmp / "w.bin",
        closed=lambda: closed,
    )
    return t, calls


def test_queue_add_dedupes_and_validates(paths: HubPaths) -> None:
    row, new = talks.add(paths, "https://youtu.be/x")
    assert new and row["state"] == "queued"
    assert talks.add(paths, "https://youtu.be/x")[1] is False
    with pytest.raises(ValueError):
        talks.add(paths, "not a url")


def test_run_with_captions_saves_markdown_in_indexed_folder(
    paths: HubPaths, tmp_path: Path
) -> None:
    talks.add(paths, "https://youtu.be/x")
    t, calls = _tools(tmp_path, captions=True)
    assert talks.run(paths, 5, t, lambda m: None)["done"] == 1
    row = talks.load(paths)[0]
    assert row["state"] == "done"
    f = Path(row["file"])
    assert f.parent == kb.talks_dir(paths) and "- Transcript: captions" in f.read_text()
    assert not any("-x" in c for c in calls)  # no audio download
    assert f in kb.discover(kb.index_roots(paths, []), set())


def test_no_captions_and_closed_hours_stays_queued(
    paths: HubPaths, tmp_path: Path
) -> None:
    talks.add(paths, "https://youtu.be/x")
    t, calls = _tools(tmp_path, captions=False, closed="outside model hours")
    assert talks.run(paths, 5, t, lambda m: None)["waiting"] == 1
    row = talks.load(paths)[0]
    assert row["state"] == "queued" and "model hours" in row["reason"]
    assert not any(c[0].endswith("whisper-cli") for c in calls)


def test_no_captions_whisper_path(paths: HubPaths, tmp_path: Path) -> None:
    talks.add(paths, "https://youtu.be/x")
    t, calls = _tools(tmp_path, captions=False)
    assert talks.run(paths, 5, t, lambda m: None)["done"] == 1
    ff = next(c for c in calls if c[0].endswith("ffmpeg"))
    assert ff[ff.index("-ar") + 1] == "16000" and ff[ff.index("-ac") + 1] == "1"
    assert "whisper.cpp" in Path(talks.load(paths)[0]["file"]).read_text()


def test_missing_tools_give_install_hint(paths: HubPaths, tmp_path: Path) -> None:
    talks.add(paths, "https://youtu.be/x")
    t, _ = _tools(tmp_path, captions=False, have=set())
    talks.run(paths, 5, t, lambda m: None)
    assert "brew install yt-dlp" in talks.load(paths)[0]["reason"]
    t, _ = _tools(tmp_path, captions=False, have={"yt-dlp"})
    talks.run(paths, 5, t, lambda m: None)
    assert "brew install ffmpeg" in talks.load(paths)[0]["reason"]


def test_errors_fail_after_max_tries_and_add_retries(
    paths: HubPaths, tmp_path: Path
) -> None:
    talks.add(paths, "https://youtu.be/x")
    t = talks.Tools(
        run=lambda argv, **kw: _Done(rc=1),
        which=lambda n: f"/bin/{n}",
        whisper_model=lambda: None,
        closed=lambda: "",
    )
    for _ in range(talks.MAX_TRIES):
        talks.run(paths, 5, t, lambda m: None)
    assert talks.load(paths)[0]["state"] == "failed"
    row, new = talks.add(paths, "https://youtu.be/x")
    assert not new and row["state"] == "queued" and row["tries"] == 0


def test_cli_list_and_sources(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = cfgmod.StudyConfig()
    h = cli_talks.HANDLERS["talks"]
    assert h(argparse.Namespace(talks_command="list", json=False), paths, cfg) == 0
    assert "no talks" in capsys.readouterr().out
    assert h(argparse.Namespace(talks_command="sources"), paths, cfg) == 0
    assert "https://www.usenix.org/" in capsys.readouterr().out


BOT = (
    "ERROR: [youtube] x: Sign in to confirm you\u2019re not a bot. "
    "Use --cookies-from-browser"
)


def test_bot_check_is_retried_once_with_browser_cookies(
    paths: HubPaths, tmp_path: Path
) -> None:
    talks.add(paths, "https://youtu.be/x")
    t, calls = _tools(tmp_path, captions=True)
    plain = t.run
    jars: list[str] = []

    def run(argv: list[str], **kw: Any) -> _Done:
        if "--cookies" not in argv:
            calls.append(argv)
            done = _Done(rc=1)
            done.stderr = BOT
            return done
        jar = Path(argv[argv.index("--cookies") + 1])
        jars.append(jar.read_text())
        assert jar.stat().st_mode & 0o777 == 0o600
        return plain(argv, **kw)

    t.run = run
    t.cookies = lambda: {"SAPISID": "s3cret"}
    assert talks.run(paths, 5, t, lambda m: None)["done"] == 1
    assert jars and ".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\ts3cret" in jars[0]
    assert "s3cret" not in json.dumps(talks.load(paths))  # never stored


def test_bot_check_without_a_browser_sign_in_is_an_error(
    paths: HubPaths, tmp_path: Path
) -> None:
    talks.add(paths, "https://youtu.be/x")
    t, _ = _tools(tmp_path, captions=True)

    def run(argv: list[str], **kw: Any) -> _Done:
        assert "--cookies" not in argv
        done = _Done(rc=1)
        done.stderr = BOT
        return done

    t.run = run
    talks.run(paths, 5, t, lambda m: None)
    assert "not a bot" in talks.load(paths)[0]["reason"]
