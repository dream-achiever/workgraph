# SPDX-License-Identifier: Apache-2.0
"""Sign-in tokens for course sites: the Keychain first, your browser second.

A site that keeps its sign-in in the browser's local storage (``localStorage.
token``) gives workgraph nothing to refresh with when the token expires. So:
when the Keychain copy is missing, expired (JWT ``exp``) or refused by the
site, read the same key from the local storage of your Chromium browsers
(Chrome, Brave, Edge, Arc, Chromium; every profile, or the one you name),
newest first, try each candidate against the site, and save the first that
works back to the Keychain. Sign in to the site again in your browser and the
next sync picks it up. Only the one origin's one key is read; nothing else in
the browser is touched, and the token is never written anywhere but the
Keychain.

Local storage is a LevelDB folder. Recent writes sit in ``*.log`` files as
plain bytes; older ones in ``*.ldb`` tables, sometimes compressed, where a
token may not be readable. A fresh sign-in is in the log, which is enough.
"""

from __future__ import annotations

import base64
import contextlib
import json
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

Log = Callable[[str], None]

BROWSERS = {
    "Chrome": "Library/Application Support/Google/Chrome",
    "Brave": "Library/Application Support/BraveSoftware/Brave-Browser",
    "Edge": "Library/Application Support/Microsoft Edge",
    "Arc": "Library/Application Support/Arc/User Data",
    "Chromium": "Library/Application Support/Chromium",
}


# ------------------------------------------------------------------ keychain
def keychain_get(service: str, account: str = "token") -> str:
    try:
        out = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service,
             "-a", account, "-w"],
            capture_output=True, text=True, timeout=10, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip().strip("\"'") if out.returncode == 0 else ""


def keychain_set(service: str, value: str, account: str = "token") -> bool:
    """Save (or replace, ``-U``) the token; the value goes on stdin, not argv."""
    try:
        out = subprocess.run(
            ["/usr/bin/security", "add-generic-password", "-U", "-s", service,
             "-a", account, "-w"],
            input=f"{value}\n{value}\n", capture_output=True, text=True,
            timeout=10, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


# --------------------------------------------------------------------- tokens
def jwt_expired(tok: str, now: float | None = None) -> bool:
    """True when ``tok`` is a JWT whose ``exp`` has passed (False otherwise)."""
    parts = tok.split(".")
    if len(parts) != 3:
        return False
    try:
        pad = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(pad))
        exp = float(claims.get("exp"))
    except (ValueError, TypeError, AttributeError):
        return False
    return exp <= (now if now is not None else time.time())


def storage_dirs(home: Path, profile: str = "") -> list[Path]:
    """Local Storage folders of every Chromium profile (or only ``profile``:
    a folder name such as ``Default``, or the signed-in email)."""
    out = []
    for root_rel in BROWSERS.values():
        root = home / root_rel
        if not root.is_dir():
            continue
        names = _profiles(root)
        for folder, who in names.items():
            if (
                profile
                and profile not in (folder, who)
                and profile.lower() != who.lower()
            ):
                continue
            d = root / folder / "Local Storage" / "leveldb"
            if d.is_dir():
                out.append(d)
    return out


def _profiles(root: Path) -> dict[str, str]:
    """Profile folder -> signed-in email (or name); folders on disk as a fallback."""
    names: dict[str, str] = {}
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((root / "Local State").read_text(encoding="utf-8"))
        cache = (data.get("profile") or {}).get("info_cache") or {}
        for k, v in cache.items():
            if isinstance(v, dict):
                names[str(k)] = str(v.get("user_name") or v.get("name") or "")
    for d in ("Default", *(p.name for p in root.glob("Profile *"))):
        names.setdefault(d, "")
    return names


def candidates(dirs: list[Path], origin: str, key: str) -> Iterator[str]:
    """Values stored under ``origin``'s ``key``, newest write first (LevelDB
    sequence numbers), duplicates dropped. ``origin`` like
    ``https://example.com``."""
    from workgraph.agents.study.core import leveldb

    needle = b"_" + origin.rstrip("/").encode() + b"\x00\x01" + key.encode()
    found: list[tuple[int, float, str]] = []
    for d in dirs:
        for k, value, seq in leveldb.entries(d):
            if k == needle and (text := _decode(value)):
                found.append((seq, d.stat().st_mtime, text))
    found.sort(reverse=True)  # per profile, then the most recently used profile
    seen: set[str] = set()
    for _, _, text in found:
        if text not in seen:
            seen.add(text)
            yield text


def _decode(value: bytes) -> str:
    """A local-storage value: ``\\x01`` + Latin-1 or ``\\x00`` + UTF-16-LE."""
    if value[:1] == b"\x01":
        text = value[1:].decode("latin-1")
    elif value[:1] == b"\x00":
        text = value[1:].decode("utf-16-le", errors="replace")
    else:
        return ""
    text = text.strip().strip('"')
    return (
        text
        if 16 <= len(text) <= 8192 and text.isprintable() and " " not in text
        else ""
    )


def refresh(
    home: Path,
    origin: str,
    key: str,
    works: Callable[[str], bool],
    profile: str = "",
    log: Log = lambda m: None,
) -> str:
    """The newest browser-stored token that is not expired and ``works``;
    "" when there is none (sign in to the site in your browser first)."""
    tried = 0
    for tok in candidates(storage_dirs(home, profile), origin, key):
        if jwt_expired(tok):
            continue
        tried += 1
        if works(tok):
            return tok
        if tried >= 5:
            break
    log(f"sign-in: no working token for {origin} in your browsers ({tried} tried)")
    return ""


def get_token(
    home: Path,
    service: str,
    origin: str,
    key: str,
    works: Callable[[str], bool],
    profile: str = "",
    log: Log = lambda m: None,
) -> str:
    """The Keychain token when it still works, else a fresh one from the
    browser (saved back to the Keychain); "" when neither works."""
    tok = keychain_get(service)
    if tok and not jwt_expired(tok) and works(tok):
        return tok
    log(f"sign-in: the saved token for {origin} is "
        + ("missing" if not tok else "expired or refused")
        + "; reading your browser")  # fmt: skip
    new = refresh(home, origin, key, works, profile, log)
    if new and new != tok:
        saved = keychain_set(service, new)
        where = "saved to the Keychain" if saved else "Keychain save failed"
        log(f"sign-in: new token for {origin} found ({where})")
    return new
