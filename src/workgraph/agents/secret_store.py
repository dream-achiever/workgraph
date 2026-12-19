# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents secret set|check``: put a secret into the macOS Keychain
and check that a reference resolves to an item (B3.5).

``set keychain:<service>/<account>`` runs ``security add-generic-password -U
-s S -a A -w`` with ``-w`` as the last argument, so ``security`` itself asks
for the value on the terminal (typed twice, hidden). The value never passes
through workgraph, a shell, the process list (``ps``) or a log. It runs only on
an interactive terminal, so an agent cannot use it. It then confirms the item
exists. ``check`` asks ``security
find-generic-password`` *without* ``-w``, so the value is never read. No
function here prints, logs or returns a secret value.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable, Mapping
from typing import Any

from workgraph.agents.context import HubPaths

PRESENT = "present"
MISSING = "missing"
NOT_CHECKED = "not checked"

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
Interactive = Callable[[list[str]], int]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)


def _run_on_terminal(argv: list[str]) -> int:
    """Run with the terminal attached (``security`` prompts for the value)."""
    if not sys.stdin.isatty():
        raise ValueError("secret set needs an interactive terminal; run it yourself")
    # no limit: `security` waits for the developer to type the secret
    return subprocess.run(argv, check=False, timeout=None).returncode


def parse_keychain_ref(ref: str) -> tuple[str, str]:
    """``keychain:<service>/<account>`` -> (service, account)."""
    if not ref.startswith("keychain:"):
        raise ValueError(
            f"not a keychain reference: {ref!r} (keychain:<service>/<account>)"
        )
    service, _, account = ref[len("keychain:") :].partition("/")
    if not service or not account:
        raise ValueError("a keychain reference needs keychain:<service>/<account>")
    return service, account


def _scrub(text: str, value: str) -> str:
    return text.replace(value, "[redacted]") if value else text


def set_keychain(
    service: str,
    account: str,
    *,
    interactive: Interactive = _run_on_terminal,
    run: Runner = _run,
) -> str:
    """Let ``security`` prompt for the value, store it, confirm. Returns PRESENT.

    The command ends with a bare ``-w``, so the value is typed into
    ``security`` directly and never appears in an argv list (where ``ps``
    could show it), in workgraph's memory or in a log.
    """
    argv = ["security", "add-generic-password", "-U", "-s", service, "-a", account]
    code = interactive([*argv, "-w"])
    if code != 0:
        raise ValueError(f"keychain: could not store {service}/{account} (exit {code})")
    if check_keychain(service, account, run=run) != PRESENT:
        raise ValueError(f"keychain: {service}/{account} not found after storing it")
    return PRESENT


def check_keychain(service: str, account: str, *, run: Runner = _run) -> str:
    done = run(["security", "find-generic-password", "-s", service, "-a", account])
    return PRESENT if done.returncode == 0 else MISSING


def check(ref: str, *, run: Runner = _run) -> str:
    """:data:`PRESENT` or :data:`MISSING` for a ``keychain:`` reference."""
    service, account = parse_keychain_ref(ref)
    return check_keychain(service, account, run=run)


def check_env_from(
    env_from: Mapping[str, Any], *, run: Runner = _run
) -> dict[str, str]:
    """Status of each ``env_from`` reference. ``cmd:`` providers are not run
    here (they may reach a network service); they report "not checked"."""
    out: dict[str, str] = {}
    for var, spec in env_from.items():
        source = spec if isinstance(spec, str) else str(spec.get("from", ""))
        if source.startswith("keychain:"):
            try:
                out[var] = check(source, run=run)
            except ValueError:
                out[var] = MISSING
        else:
            out[var] = NOT_CHECKED
    return out


# ---- CLI -------------------------------------------------------------------------
def cmd_secret_set(args: argparse.Namespace, paths: HubPaths) -> int:
    del paths  # the Keychain is per user, not per hub
    service, account = parse_keychain_ref(args.ref)
    set_keychain(service, account)
    print(f"stored {args.ref} (item present; value not shown)")
    return 0


def cmd_secret_check(args: argparse.Namespace, paths: HubPaths) -> int:
    del paths
    missing = 0
    for ref in args.refs:
        status = check(ref)
        missing += status != PRESENT
        print(f"{status:8} {ref}")
    return 1 if missing else 0
