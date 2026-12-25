# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/career/presence.json``: how the public profile is built.

Every value is the developer's own; defaults publish nothing extra:

- ``pitch``: one or two sentences under the headline (default: the start of
  the LinkedIn About text).
- ``headline``: GitHub bio and README headline (default: LinkedIn's).
- ``skills``: the tech stack to show, in order (default: LinkedIn's skills;
  its profile PDF lists only three "Top Skills").
- ``building``: the "Building ..." line under Right now (default: the first
  featured project's name).
- ``open_to``: what you look for, e.g. "Senior backend roles, remote".
- ``featured``: repo names to feature in this order (default: picked by
  stars, forks and recent pushes).
- ``hide``: repo names never featured.
- ``highlights``: brag entry ids you chose to show publicly (redacted with
  the career ``private_terms``). Empty = no Impact section.
- ``show_email``: put the profile email on the README (default off).
- ``hireable``: GitHub's "Available for hire" flag (default on).
- ``auto_apply``: the daily job publishes changes without asking (default
  off: it only tells you what changed).
- ``auto_force``: with ``auto_apply`` on, the daily job publishes as
  ``sync --apply --force`` does: a README or fields edited on GitHub are
  replaced by the settings (default off: GitHub edits are kept).
- ``roles``: jobs LinkedIn does not show yet, or corrections (same company
  and title replace LinkedIn's), set with ``career presence role add``.
- ``projects``: work to feature that is not a public repo (a private repo,
  an employer product): name, description, stack, optional link; shown
  first under Featured work. Set with ``career presence project add``.
- ``linkedin_dir``: where LinkedIn exports land (default ``~/Downloads``).
- ``graphics``: draw the README's header, impact numbers, project cards,
  stack and timeline as SVG files in the profile repo (default on; off
  gives the plain-markdown README).
- ``metrics``: impact numbers for the graphics as ``value|label``, e.g.
  ``10K+|payments TPS at Acme`` (default: found in the pitch and impact).
- ``journey``: dated milestones for the Progress section as ``when|what``,
  e.g. ``Jul 2026|Started workgraph``, oldest first (``set`` splits on ";").
- ``journey_title``: the Progress section heading (default "Progress").
- ``activity``: local repo paths whose commits make the weekly/monthly/yearly
  activity chart (paths stay local; only totals are published).
- ``activity_authors``: your git author emails or names to count there
  (local only, never published).
- ``counters``: live numbers as ``name|kind|arg`` (``commits|<repo>``,
  ``files|<glob>``, ``dirs|<glob>``, ``json|<file>|<key>``); any text field
  may say ``{name}`` or ``{name+}`` (see ``counters``; ``set`` splits on ";").
- ``x_handle``: your X (Twitter) handle; empty = no X kit. workgraph never
  signs in to X and never writes to it: it writes a paste kit (``xprofile``).
- ``x_bio``: the X bio (default: the headline, shortened to 160 characters).
- ``x_reader``: a public, sign-in-free reader of the X profile, ``{handle}``
  replaced (default the open-source FxTwitter API); ``off`` = never read X.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph.agents.career.store import career_dir, read_obj, write_obj
from workgraph.agents.context import HubPaths

DEFAULTS: dict[str, Any] = {
    "pitch": "",
    "headline": "",
    "location": "",
    "skills": [],
    "open_to": "",
    "building": "",
    "featured": [],
    "hide": [],
    "highlights": [],
    "show_email": False,
    "hireable": True,
    "auto_apply": False,
    "auto_force": False,
    "linkedin_dir": "~/Downloads",
    "roles": [],
    "projects": [],
    "graphics": True,
    "metrics": [],
    "journey": [],
    "journey_title": "",
    "activity": [],
    "activity_authors": [],
    "counters": [],
    "x_handle": "",
    "x_bio": "",
    "x_reader": "https://api.fxtwitter.com/{handle}",
}
LISTS = (
    "featured", "hide", "highlights", "skills", "metrics",
    "journey", "activity", "activity_authors", "counters",
)  # fmt: skip
SEMICOLON_LISTS = ("journey", "counters")  # entries may hold commas
ROLE_KEYS = ("company", "title", "start", "end", "location", "description")
PROJECT_KEYS = ("name", "description", "stack", "link")
FLAGS = ("show_email", "hireable", "auto_apply", "auto_force", "graphics")
MAX_FEATURED = 6


def presence_dir(paths: HubPaths) -> Path:
    return career_dir(paths) / "presence"


def settings_path(paths: HubPaths) -> Path:
    return career_dir(paths) / "presence.json"


def load(paths: HubPaths) -> dict[str, Any]:
    raw = read_obj(settings_path(paths))
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = raw.get(key, default)
        if key == "roles":
            out[key] = [
                {k: str(v) for k, v in r.items() if k in ROLE_KEYS}
                for r in (value if isinstance(value, list) else [])
                if isinstance(r, dict) and r.get("company") and r.get("title")
            ]
        elif key == "projects":
            out[key] = [
                {k: str(v) for k, v in r.items() if k in PROJECT_KEYS}
                for r in (value if isinstance(value, list) else [])
                if isinstance(r, dict) and r.get("name") and r.get("description")
            ]
        elif key in LISTS:
            out[key] = (
                [str(v).strip() for v in value if str(v).strip()]
                if isinstance(value, list)
                else []
            )
        elif key in FLAGS:
            out[key] = bool(value)
        else:
            out[key] = str(value or "").strip()
    return out


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    write_obj(settings_path(paths), {k: data.get(k, v) for k, v in DEFAULTS.items()})


def set_value(paths: HubPaths, key: str, value: str) -> dict[str, Any]:
    if key in ("roles", "projects"):
        raise ValueError(f"{key}: use `career presence {key[:-1]} add|remove`")
    if key not in DEFAULTS:
        raise ValueError(f"no presence setting {key!r}; one of {', '.join(DEFAULTS)}")
    data = load(paths)
    if key == "counters":
        from workgraph.agents.career.presence import counters

        for entry in value.split(";"):
            if entry.strip():
                counters.parse(entry)  # refuse a bad entry before saving
    if key in LISTS:
        sep = ";" if key in SEMICOLON_LISTS else ","
        data[key] = [v.strip() for v in value.split(sep) if v.strip()]
    elif key in FLAGS:
        if value.lower() not in ("on", "off", "true", "false", "yes", "no"):
            raise ValueError(f"{key}: on or off")
        data[key] = value.lower() in ("on", "true", "yes")
    else:
        data[key] = value.strip()
    save(paths, data)
    return data


def linkedin_cache(paths: HubPaths) -> Path:
    return presence_dir(paths) / "linkedin.json"
