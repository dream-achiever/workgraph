# SPDX-License-Identifier: Apache-2.0
"""The computer's clock goes into every local-model chat (ADR-0078)."""

from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

import pytest

from workgraph.agents.localmodels import clock
from workgraph.agents.localmodels.runtime import Ollama

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
NOW = dt.datetime(2026, 11, 20, 7, 30, tzinfo=IST)


def test_now_line_names_date_time_and_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    """The line is this computer's time: pin the computer to India, so the
    test holds on a Mac set to any zone (TZ=Europe/Berlin failed before)."""
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        line = clock.now_line(NOW)
    finally:
        monkeypatch.undo()
        time.tzset()
    assert "Friday 2026-11-20 07:30 IST (UTC+05:30)" in line
    assert "not your training data" in line


def test_stamp_prepends_once() -> None:
    once = clock.stamp("You are a reviewer.", NOW)
    assert once.endswith("\n\nYou are a reviewer.")
    assert clock.stamp(once, NOW) == once
    assert clock.stamp("", NOW) == clock.now_line(NOW)


def test_naive_now_uses_the_local_zone() -> None:
    line = clock.now_line(dt.datetime(2026, 1, 2, 3, 4))
    assert "2026-01-02 03:04" in line and "(UTC" in line


class _Resp:
    def __init__(self, body: dict[str, Any]) -> None:
        self.body = json.dumps(body).encode()

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def test_ollama_chat_sends_the_clock() -> None:
    sent: list[dict[str, Any]] = []

    def opener(req: Any, timeout: float) -> _Resp:
        sent.append(json.loads(req.data))
        return _Resp({"message": {"content": "ok"}, "eval_count": 1})

    Ollama(url="http://127.0.0.1:11434", opener=opener).chat(
        "m", "sys", "hi", max_tokens=5, num_ctx=512, timeout=5
    )
    system = sent[0]["messages"][0]["content"]
    today = dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    assert system.startswith("Current date and time on this computer:")
    assert today in system and system.endswith("\n\nsys")
