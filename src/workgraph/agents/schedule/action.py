# SPDX-License-Identifier: Apache-2.0
"""The ``ACTION`` word of every ``<feature> schedule ACTION`` command.

Each feature (evolve, study, career, ...) adds or removes its own job in
``agents schedule`` with ``install|remove|print``. ``agents schedule`` itself
says ``add`` and ``remove``, so ``add`` (and ``uninstall``) are accepted as
the same words instead of failing with "invalid choice"."""

from __future__ import annotations

import argparse

ACTIONS = ("install", "remove", "print")
ALIASES = {"add": "install", "uninstall": "remove"}


def schedule_action(word: str) -> str:
    """``word`` with an alias turned into its action (others unchanged)."""
    return ALIASES.get(word, word)


def add_action_argument(parser: argparse.ArgumentParser) -> None:
    """The positional ``action`` (install|remove|print; add, uninstall)."""
    parser.add_argument(
        "action",
        type=schedule_action,
        choices=ACTIONS,
        help="install (or add), remove (or uninstall), or print the job",
    )
