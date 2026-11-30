# SPDX-License-Identifier: Apache-2.0
"""Self-hosted SVG graphics for the profile README (ADR-0091)."""

from __future__ import annotations

import xml.dom.minidom
from pathlib import Path

import pytest

from workgraph.agents.career.presence import graphics, icons, model, render

ROLES = [
    {"title": "Engineer II", "company": "Delta", "start": "Jun 2026", "end": ""},
    {"title": "Engineer", "company": "Acme", "start": "Jan 2024", "end": "May 2026"},
]
PATH = '<svg viewBox="0 0 24 24"><title>X</title><path d="M0 0h24v24H0z"/></svg>'


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(url: str) -> bytes:
        raise OSError(url)

    monkeypatch.setattr(icons, "_download", refuse)


def _prof() -> model.Profile:
    return model.Profile(
        name="Asha Rao",
        headline="Backend engineer",
        title="Engineer II",
        company="Delta",
        pitch="Backend engineer with 6+ years building payments at 10K+ TPS.",
        open_to="Senior roles, remote",
        skills=["Java", "Kafka", "Microservices", "SQL"],
        positions=ROLES,
    )


def _art(tmp_path: Path) -> graphics.Art:
    repo = {
        "name": "ledger",
        "description": "A ledger & more",
        "html_url": "https://github.com/a/ledger",
        "language": "Go",
        "stargazers_count": 3,
    }
    proj = [{"name": "tool", "description": "Private tool", "stack": "Python"}]
    return graphics.build(_prof(), [repo], proj, [], tmp_path)


def test_every_graphic_is_valid_svg_in_both_themes(tmp_path: Path) -> None:
    art = _art(tmp_path)
    bases = {"header", "metrics", "stack", "timeline", "card-tool", "card-ledger"}
    assert set(art.files) == {
        f"assets/{b}-{t}.svg" for b in bases for t in ("light", "dark")
    }
    for text in art.files.values():
        xml.dom.minidom.parseString(text)  # raises on broken XML
        assert "prefers-reduced-motion" in text and "<title>" in text


def test_same_profile_draws_the_same_files(tmp_path: Path) -> None:
    assert _art(tmp_path).files == _art(tmp_path).files


def test_nothing_starts_invisible_without_animation(tmp_path: Path) -> None:
    art = _art(tmp_path)
    assert "from{opacity:0" not in "".join(art.files.values())
    assert ".p0{opacity:1}" in art.files["assets/header-dark.svg"]


def test_metrics_from_settings_else_from_the_text() -> None:
    assert graphics.metrics(_prof(), ["5M|users", "|skipped"]) == [("5M", "users")]
    assert graphics.metrics(_prof(), []) == [("6+", "years building"), ("10K+", "TPS")]


def test_practices_and_sql_get_no_borrowed_logo(tmp_path: Path) -> None:
    stack = _art(tmp_path).files["assets/stack-dark.svg"]
    assert "Microservices" not in stack and ">SQL</text>" in stack


def test_logo_is_cached_and_used(tmp_path: Path) -> None:
    calls: list[str] = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        return PATH.encode()

    assert icons.path_data("openjdk", tmp_path, fetch) == "M0 0h24v24H0z"
    assert icons.path_data("openjdk", tmp_path, fetch) == "M0 0h24v24H0z"
    assert len(calls) == 1 and icons.VERSION in calls[0]
    assert icons.path_data("../x", tmp_path, fetch) == ""


def test_short_last_row_is_centred(tmp_path: Path) -> None:
    svg = graphics.stack_svg(
        [f"T{i}" for i in range(9)], graphics.THEMES["dark"], tmp_path
    )
    assert svg.count("<g>") == 9 and 'height="232"' in svg


def test_wrap_cuts_at_a_word() -> None:
    rows = graphics._wrap("alpha beta gamma delta epsilon zeta", 60, 10, 2)
    assert rows[-1].endswith("…") and " " not in rows[-1][-3:-1]


def test_readme_uses_pictures_with_dark_and_light(tmp_path: Path) -> None:
    art = _art(tmp_path)
    text = render.block(_prof(), [], [], art)
    assert 'srcset="assets/header-dark.svg"' in text
    assert 'src="assets/header-light.svg"' in text
    assert '<a href="https://github.com/a/ledger"><picture>' in text
    assert 'alt="ledger: A ledger &amp; more"' in text
    assert "Also: Microservices" in text
