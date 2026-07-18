# SPDX-License-Identifier: Apache-2.0
"""Tests for the DI container."""

from __future__ import annotations

import pytest

from workgraph.di import Container, ResolutionError


class Token:
    """Simple resolvable type."""


def test_singleton_resolved_once() -> None:
    container = Container()
    calls = {"n": 0}

    def make_token() -> Token:
        calls["n"] += 1
        return Token()

    container.register(Token, make_token, singleton=True)
    assert container.resolve(Token) is container.resolve(Token)
    assert calls["n"] == 1


def test_transient_creates_new_instances() -> None:
    container = Container()
    container.register(Token, Token, singleton=False)
    assert container.resolve(Token) is not container.resolve(Token)


def test_register_instance_and_has() -> None:
    token = Token()
    container = Container()
    container.register_instance(Token, token)
    assert container.has(Token)
    assert container.resolve(Token) is token


def test_missing_provider_raises() -> None:
    with pytest.raises(ResolutionError):
        Container().resolve(Token)
