# SPDX-License-Identifier: Apache-2.0
"""Sign-in cookies for a learning site, read fresh from your browser.

Most sites keep your sign-in in a cookie. Rather than store a copy that
expires, every sync reads the site's current cookies from the cookie store of
your Chromium browsers (Chrome, Brave, Edge, Arc, Chromium; every profile, or
the one you name) and uses the profile that touched them last. When a session
expires, sign in to the site again in your browser: the next sync sends the
new cookies. Nothing is saved; the cookies go to that one site only.

On macOS the cookie values are encrypted with a key kept in the login Keychain
("Chrome Safe Storage" and so on). The first read shows a Keychain prompt;
choose "Always Allow" so the daily run can read it unattended. Decryption is
AES-128-CBC (PBKDF2-SHA1 key, salt ``saltysalt``, 1003 rounds), done with the
system ``openssl``; cookie stores from version 24 on prefix each value with
the SHA-256 of its domain, which is dropped.
"""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from workgraph import state as _state
from workgraph.agents.study.core import google as google_rules
from workgraph.agents.study.core import signin

Log = Callable[[str], None]
SAFE_STORAGE = {
    "Chrome": "Chrome Safe Storage",
    "Brave": "Brave Safe Storage",
    "Edge": "Microsoft Edge Safe Storage",
    "Arc": "Arc Safe Storage",
    "Chromium": "Chromium Safe Storage",
}
EPOCH_DELTA_US = 11_644_473_600 * 1_000_000  # 1601-01-01 to 1970-01-01


STUDY = "study"  # workgraph's own Chrome, in a ``stores`` profile name


def stores(home: Path, profile: str = "") -> list[tuple[str, Path]]:
    """``(browser, Cookies file)`` of every profile, or only ``profile``
    (a folder name such as ``Default``, or the signed-in email). One exact
    profile is ``<browser>:<folder>`` (``Chrome:Profile 3``), and
    ``study:<folder>`` is one of workgraph's own study Chrome."""
    out = []
    only, sep, folder_ = profile.partition(":")
    if sep:
        profile = folder_
    if only == STUDY and sep:
        return _study_stores(home, folder_)
    for browser, rel in signin.BROWSERS.items():
        if sep and browser != only:
            continue
        root = home / rel
        if not root.is_dir():
            continue
        for folder, who in signin._profiles(root).items():
            if (
                profile
                and profile not in (folder, who)
                and profile.lower() != who.lower()
            ):
                continue
            for f in (root / folder / "Cookies", root / folder / "Network" / "Cookies"):
                if f.is_file():
                    out.append((browser, f))
                    break
    if not profile:  # workgraph's own study profile (auto sign-in, ADR-0077 §39.1)
        out += _study_stores(home, "Default")
    return out


def _study_stores(home: Path, folder: str) -> list[tuple[str, Path]]:
    from workgraph.agents.context import HubPaths
    from workgraph.agents.study.core import upcall

    siteindex_store = upcall.module("workgraph.agents.study.siteindex.store")

    study = siteindex_store.root(HubPaths(home)) / "browser" / folder
    for f in (study / "Cookies", study / "Network" / "Cookies"):
        if f.is_file():
            return [("Chrome", f)]
    return []


def google_host(host: str) -> bool:
    """Does a request to ``host`` (or a cookie of that domain) carry your
    Google session? Sent by a script, Google may report a suspicious sign-in."""
    return google_rules.session_host(host)


def applies(host_key: str, host: str) -> bool:
    """Cookie domain matching: ``.ex.com`` covers ``ex.com`` and ``a.ex.com``."""
    domain = host_key.lstrip(".").lower()
    return host == domain or host.endswith("." + domain)


def rows(
    db: Path, host: str, now_us: int
) -> tuple[int, list[tuple[str, bytes, str, int]]]:
    """``(store version, [(name, encrypted, plain, last_access)])`` for ``host``,
    unexpired. Opened read-only and immutable, so a running browser is fine."""
    out: list[tuple[str, bytes, str, int]] = []
    version = 0
    con = _state.connect(db, immutable=True, timeout_s=5)
    try:
        with contextlib.suppress(sqlite3.Error, ValueError, TypeError):
            got = con.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            version = int(got[0]) if got else 0
        bare = host.removeprefix("www.")
        for host_key, name, enc, plain, expires, access in con.execute(
            "SELECT host_key, name, encrypted_value, value, expires_utc, "
            "last_access_utc FROM cookies WHERE host_key LIKE ?",
            (f"%{bare}",),
        ):
            if not (applies(host_key, host) or applies(host_key, bare)):
                continue
            if expires and expires < now_us:
                continue
            out.append(
                (str(name), bytes(enc or b""), str(plain or ""), int(access or 0))
            )
    finally:
        con.close()
    return version, out


def aes_key(password: str) -> bytes:
    return hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, 16)


def decrypt(enc: bytes, key: bytes, version: int) -> str:
    """One ``v10``/``v11`` value; "" when it cannot be read."""
    if enc[:3] not in (b"v10", b"v11"):
        return ""
    try:
        out = subprocess.run(
            ["/usr/bin/openssl", "enc", "-d", "-aes-128-cbc", "-K", key.hex(),
             "-iv", (b" " * 16).hex()],
            input=enc[3:], capture_output=True, timeout=10, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    raw = out.stdout[32:] if version >= 24 else out.stdout
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def for_host(
    home: Path,
    host: str,
    profile: str = "",
    log: Log = lambda m: None,
    password: Callable[[str], str] | None = None,
    google: bool = False,
) -> dict[str, str]:
    """The site's cookies from the profile that used them last and can be
    read; {} when you are not signed in to it in any browser (or the
    Keychain said no). A profile whose cookies this Keychain key cannot
    decrypt (workgraph's own study Chrome keeps its own key) is passed over
    for the next newest one.

    A host that gets your Google session has no cookies to give unless the
    caller says ``google=True`` (``core.google``, rule 3)."""
    if google_rules.session_host(host) and not google:
        log(f"sign-in: {host}: your Google session stays in your browser")
        return {}
    now_us = int(time.time() * 1_000_000) + EPOCH_DELTA_US
    found_in: list[tuple[int, str, int, list[tuple[str, bytes, str, int]]]] = []
    for browser, db in stores(home, profile):
        try:
            version, found = rows(db, host, now_us)
        except sqlite3.Error as exc:
            log(f"sign-in: {browser} cookies unreadable ({exc})")
            continue
        if found:
            found_in.append((max(r[3] for r in found), browser, version, found))
    secrets: dict[str, str] = {}
    for _, browser, version, found in sorted(found_in, key=lambda b: -b[0]):
        if browser not in secrets:
            secrets[browser] = (password or _safe_storage)(browser)
        secret = secrets[browser]
        if not secret and any(enc for _, enc, _, _ in found):
            log(f"sign-in: the Keychain did not give {SAFE_STORAGE[browser]!r}; "
                "allow it once (Always Allow) and sync again")  # fmt: skip
            return {}
        out = _values(found, aes_key(secret) if secret else b"", version)
        if out:
            return out
    return {}


def _values(
    found: list[tuple[str, bytes, str, int]], key: bytes, version: int
) -> dict[str, str]:
    """Plain or decrypted values; {} when no encrypted one could be read
    (a store kept under another key), so its plain leftovers do not stand
    in for a sign-in."""
    out = {}
    readable = False
    for name, enc, plain, _ in found:
        value = plain or (decrypt(enc, key, version) if enc else "")
        readable = readable or bool(enc and value)
        if value and "\n" not in value and "\r" not in value:
            out[name] = value
    if any(enc for _, enc, _, _ in found) and not readable:
        return {}
    return out


def _safe_storage(browser: str) -> str:
    try:
        out = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s",
             SAFE_STORAGE[browser], "-w"],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in sorted(cookies.items()))
