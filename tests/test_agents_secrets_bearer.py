# SPDX-License-Identifier: Apache-2.0
"""BEARER_RE: a scheme word followed by a value, not by a prose label."""

from __future__ import annotations

import pytest

from workgraph.agents.secrets import BEARER_RE, secret_value


@pytest.mark.parametrize(
    "text",
    [
        "Bearer eyJhbGciOiJIUzI1NiJ9.abc",
        "Basic dXNlcjpwYXNz",
        "token ghp_abcdefgh12345678",
        "Bearer abc123def456,",
        "Bearer ghp_abcdefgh1234\nmore",
    ],
)
def test_real_values_still_match(text: str) -> None:
    assert BEARER_RE.match(text)


@pytest.mark.parametrize(
    "text",
    [
        "Token refresh: signin.py reads the Keychain",
        "Token refreshing: later",
        "Bearer ${TOKEN}",
        "Bearer <token>",
        "token short",
    ],
)
def test_labels_and_references_do_not_match(text: str) -> None:
    assert not BEARER_RE.match(text)


def test_prose_note_is_not_a_secret_value() -> None:
    assert not secret_value("text", "Token refresh: signin.py (Keychain -> browser)")
