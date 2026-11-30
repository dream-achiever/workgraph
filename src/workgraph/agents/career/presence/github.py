# SPDX-License-Identifier: Apache-2.0
"""GitHub through the ``gh`` CLI (ADR-0091).

``gh`` holds the developer's own sign-in (``gh auth login``), so workgraph
never stores a token. Every call goes through one ``Run`` function so tests
pass a fake. Writes send JSON on stdin (``--input -``): a value starting with
``@`` is then never read as a file name.

GitHub has no API for pinned repositories; ``score`` lists which to pin.
"""

from __future__ import annotations

import base64
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

Run = Callable[[list[str], str | None], tuple[int, str, str]]
TIMEOUT_S = 60
USER_FIELDS = ("name", "bio", "company", "location", "blog", "hireable")
BIO_MAX = 160
README = "README.md"
ASSETS = "assets"


def run_gh(args: list[str], stdin: str | None = None) -> tuple[int, str, str]:
    try:
        done = subprocess.run(
            ["gh", *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        return 127, "", "gh is not installed (brew install gh)"
    except subprocess.TimeoutExpired:
        return 124, "", f"gh {' '.join(args[:2])} timed out"
    return done.returncode, done.stdout, done.stderr


class GhError(RuntimeError):
    pass


@dataclass
class Live:
    """What GitHub shows now."""

    user: dict[str, Any]
    socials: list[str]
    repos: list[dict[str, Any]]
    readme: str | None  # None: no profile repo or no README in it
    readme_sha: str
    profile_repo: bool
    assets: dict[str, str] = field(default_factory=dict)  # path -> git blob sha

    @property
    def login(self) -> str:
        return str(self.user.get("login") or "")


class GitHub:
    def __init__(self, run: Run = run_gh) -> None:
        self.run = run

    def _api(
        self, *args: str, body: dict[str, Any] | None = None
    ) -> tuple[int, str, str]:
        stdin = json.dumps(body) if body is not None else None
        extra = ["--input", "-"] if body is not None else []
        return self.run(["api", *args, *extra], stdin)

    def _json(self, *args: str) -> Any:
        rc, out, err = self._api(*args)
        if rc != 0:
            raise GhError(_why(err))
        return json.loads(out or "null")

    def login(self) -> str:
        """The signed-in login; raises with the fix when ``gh`` is not ready."""
        rc, out, err = self._api("user", "--jq", ".login")
        if rc != 0 or not out.strip():
            why = _why(err)
            hint = "" if "auth login" in why else "; sign in once with: gh auth login"
            raise GhError(why + hint)
        return out.strip()

    def fetch(self) -> Live:
        user = self._json("user")
        login = str(user.get("login") or "")
        socials = [
            str(s.get("url") or "") for s in self._json("user/social_accounts") or []
        ]
        rc, out, err = self._api(
            "--paginate",
            "user/repos?affiliation=owner&per_page=100",
            "--jq",
            ".[] | tojson",
        )
        if rc != 0:
            raise GhError(_why(err))
        repos = [json.loads(ln) for ln in out.splitlines() if ln.strip()]
        rc, out, err = self._api(f"repos/{login}/{login}")
        profile_repo = rc == 0
        readme, sha = None, ""
        if profile_repo:
            rc, out, err = self._api(f"repos/{login}/{login}/contents/{README}")
            if rc == 0:
                data = json.loads(out)
                readme = base64.b64decode(str(data.get("content") or "")).decode(
                    "utf-8", "replace"
                )
                sha = str(data.get("sha") or "")
            elif not _missing(err):
                raise GhError(_why(err))
        elif not _missing(err):
            raise GhError(_why(err))
        assets = self.list_dir(login, ASSETS) if profile_repo else {}
        return Live(user, socials, repos, readme, sha, profile_repo, assets)

    def list_dir(self, login: str, folder: str) -> dict[str, str]:
        """``{path: blob sha}`` of the files in the profile repo's folder;
        empty when it is not there yet."""
        rc, out, err = self._api(f"repos/{login}/{login}/contents/{folder}")
        if rc != 0:
            if _missing(err):
                return {}
            raise GhError(_why(err))
        try:
            rows = json.loads(out or "[]")
        except json.JSONDecodeError:
            return {}
        if not isinstance(rows, list):
            return {}
        return {
            str(r.get("path")): str(r.get("sha"))
            for r in rows
            if isinstance(r, dict) and r.get("type") == "file"
        }

    def has_readme(self, full_name: str) -> bool:
        rc, _, err = self._api(f"repos/{full_name}/readme", "--jq", ".path")
        if rc != 0 and not _missing(err):
            raise GhError(_why(err))
        return rc == 0

    # ------------------------------------------------------------- writes

    def update_user(self, fields: dict[str, Any]) -> None:
        rc, _, err = self._api("-X", "PATCH", "user", body=fields)
        if rc != 0:
            raise GhError(_why(err))

    def add_social(self, url: str) -> None:
        rc, _, err = self._api(
            "-X", "POST", "user/social_accounts", body={"account_urls": [url]}
        )
        if rc != 0:
            raise GhError(_why(err))

    def create_profile_repo(self, login: str, description: str) -> None:
        rc, _, err = self._api(
            "-X",
            "POST",
            "user/repos",
            body={"name": login, "description": description, "private": False},
        )
        if rc != 0:
            raise GhError(_why(err))

    def put_readme(self, login: str, text: str, sha: str, message: str) -> None:
        self.put_file(login, README, text, sha, message)

    def put_file(
        self, login: str, path: str, text: str, sha: str, message: str
    ) -> None:
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        }
        if sha:
            body["sha"] = sha
        rc, _, err = self._api(
            "-X", "PUT", f"repos/{login}/{login}/contents/{path}", body=body
        )
        if rc != 0:
            raise GhError(_why(err))


def blob_sha(text: str) -> str:
    """Git's blob id of ``text``: compare with GitHub without downloading."""
    import hashlib

    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _missing(err: str) -> bool:
    return "404" in err or "Not Found" in err


def _why(err: str) -> str:
    line = next((ln.strip() for ln in err.splitlines() if ln.strip()), "")
    return f"gh: {line or 'failed'}"
