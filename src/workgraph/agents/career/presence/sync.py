# SPDX-License-Identifier: Apache-2.0
"""Plan and apply: LinkedIn export -> GitHub profile, GitHub -> LinkedIn kit.

``plan`` reads only; ``apply`` writes to GitHub and appends a row to
``presence/log.jsonl``. Previews (``README.preview.md``, ``linkedin-kit.md``)
are written on every plan so the developer can read them before applying.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock, featurelog
from workgraph.agents.career import brag, store
from workgraph.agents.career import profile as facts_mod
from workgraph.agents.career.presence import (
    activity,
    counters,
    graphics,
    improve,
    linkedin,
    model,
    render,
    repair,
    settings,
)
from workgraph.agents.career.presence.github import GitHub, Live, blob_sha
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic


@dataclass
class Plan:
    login: str
    live: Live
    prof: model.Profile
    repos: list[dict[str, Any]]
    readme: str
    user_changes: dict[str, Any] = field(default_factory=dict)
    add_social: str = ""
    readme_changed: bool = False
    kit: list[str] = field(default_factory=list)
    kept_fields: dict[str, Any] = field(default_factory=dict)  # edited on GitHub
    hand_edited: bool = False  # the README on GitHub is not what we last wrote
    assets: dict[str, str] = field(default_factory=dict)  # changed graphics only
    problems: list[str] = field(default_factory=list)  # found, maybe self-repaired
    blockers: list[str] = field(default_factory=list)  # never publish with these
    repairs: list[str] = field(default_factory=list)  # done on its own this run
    suggestions: list[str] = field(default_factory=list)  # for the developer

    @property
    def empty(self) -> bool:
        return not (
            self.user_changes or self.add_social or self.readme_changed or self.assets
        )

    def digest(self) -> str:
        raw = json.dumps(
            [
                self.user_changes,
                self.add_social,
                self.readme if self.readme_changed else "",
                sorted(self.assets),
                [blob_sha(v) for _, v in sorted(self.assets.items())],
            ],
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def lines(self) -> list[str]:
        out = []
        for k, v in self.user_changes.items():
            out.append(f"GitHub {k}: {self.live.user.get(k)!r} -> {v!r}")
        if self.add_social:
            out.append(f"GitHub social link: add {self.add_social}")
        if self.readme_changed:
            where = f"{self.login}/{self.login}"
            verb = "update" if self.live.readme else "create"
            out.append(f"Profile README: {verb} {where}/README.md")
        if self.assets:
            out.append(f"Profile graphics: write {len(self.assets)} SVG file(s)")
        return out


def import_export(paths: HubPaths, source: Path) -> dict[str, Any]:
    if source.suffix.lower() == ".pdf":
        from workgraph.agents.career.presence import linkedin_pdf

        data = linkedin_pdf.parse(source)
    else:
        data = linkedin.parse(source)
    data["source"] = linkedin.stamp(source)
    data["imported"] = clock.local().isoformat(timespec="seconds")
    store.write_obj(settings.linkedin_cache(paths), data)
    return data


@featurelog.feature("linkedin")
def refresh_linkedin(
    paths: HubPaths, conf: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    """The cached export, re-imported when a newer one landed. Returns
    (data, message) where message says what happened ("" when nothing)."""
    cached = store.read_obj(settings.linkedin_cache(paths))
    folder = Path(str(conf.get("linkedin_dir") or "~/Downloads")).expanduser()
    newest = linkedin.newest_export(folder)
    if newest and linkedin.stamp(newest) != cached.get("source"):
        try:
            return (
                import_export(paths, newest),
                f"imported LinkedIn export {newest.name}",
            )
        except ValueError as exc:
            return cached, f"skipped {newest.name}: {exc}"
    return cached, ""


@featurelog.feature("plan")
def plan(
    paths: HubPaths, gh: GitHub, private_terms: list[str], li: dict[str, Any]
) -> Plan:
    conf = settings.load(paths)
    repairs = repair.repair_paths(paths, conf)  # moved repos, before measuring
    act: dict[str, Any] = {}
    extra: dict[str, int] = {}
    if conf["activity"]:
        act = activity.summary(
            activity.collect(
                conf["activity"], conf["activity_authors"], home=paths.home
            )
        )
        if act:
            extra = {
                "activity_total": act["total"],
                "activity_weeks": act["active_weeks"],
            }
    last = dict(repair.load(paths).get("counters") or {})
    got = repair.measure(paths, conf, extra)
    missing = counters.fill_settings(conf, got.values)
    blockers = [
        f"{{{m}}} has no value: define it with `presence set counters` "
        "or remove it from the text"
        for m in sorted(missing)
    ]
    live = gh.fetch()
    login = live.login
    repairs += improve.link_public_projects(paths, conf, live.repos)
    highlights = model.public_highlights(
        brag.load(paths)["entries"],
        conf["highlights"],
        private_terms,
        _export_redactor(paths),
    )
    prof = model.build(li, facts_mod.load(paths), conf, highlights)
    prof.activity = act
    grown = {
        k: (int(last[k]), v)
        for k, v in got.values.items()
        if k in last and v > int(last[k]) and k not in extra
    }
    suggest = improve.suggestions(act, prof.journey, conf, grown, home=paths.home)
    repair.record_run(paths, got.problems + blockers, repairs)
    repos = model.featured(live.repos, login, conf, settings.MAX_FEATURED)
    art = None
    if conf["graphics"]:
        art = graphics.build(
            prof,
            repos,
            conf["projects"],
            conf["metrics"],
            settings.presence_dir(paths) / "icons",
        )
    block = render.block(prof, repos, conf["projects"], art)
    readme = render.merge(live.readme, block)
    assets = {
        k: v
        for k, v in (art.files if art else {}).items()
        if live.assets.get(k) != blob_sha(v)
    }
    want = render.user_fields(prof, bool(conf["hireable"]))
    changes, kept = field_changes(paths, live.user, want)
    social = ""
    if prof.linkedin and not any("linkedin.com" in s.lower() for s in live.socials):
        social = prof.linkedin
    p = Plan(
        login=login,
        live=live,
        prof=prof,
        repos=repos,
        readme=readme,
        user_changes=changes,
        kept_fields=kept,
        add_social=social,
        readme_changed=(live.readme or "") != readme,
        hand_edited=hand_edited(paths, live.readme),
        kit=render.linkedin_kit(prof, login, repos),
        assets=assets,
        problems=got.problems,
        blockers=blockers,
        repairs=repairs,
        suggestions=suggest,
    )
    write_previews(paths, p, art.files if art else {})
    return p


@featurelog.feature("previews")
def write_previews(
    paths: HubPaths, p: Plan, files: dict[str, str] | None = None
) -> None:
    """README.preview.md sits next to ``assets/`` so it renders as GitHub will."""
    out = settings.presence_dir(paths)
    out.mkdir(parents=True, exist_ok=True)
    for rel, text in (files or {}).items():
        f = out / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(f, text)
    for name, text in (
        ("README.preview.md", p.readme),
        (
            "linkedin-kit.md",
            "# LinkedIn update kit\n\n"
            + "\n".join(p.kit or ["Nothing to add."])
            + "\n",
        ),
    ):
        f = out / name
        write_text_atomic(f, text)
        f.chmod(0o600)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _published_path(paths: HubPaths) -> Path:
    return settings.presence_dir(paths) / "published.json"


def _blank(key: str, value: Any) -> Any:
    return value if value not in (None, "") else (False if key == "hireable" else "")


def field_changes(
    paths: HubPaths, user: dict[str, Any], want: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fields to write, and fields kept because you changed them on GitHub.
    A field is written only when GitHub shows nothing there or exactly what
    workgraph wrote last time: a manual change is never reverted."""
    last = store.read_obj(_published_path(paths)).get("fields") or {}
    changes: dict[str, Any] = {}
    kept: dict[str, Any] = {}
    same = {k: v for k, v in want.items() if _blank(k, user.get(k)) == v}
    if same:  # GitHub shows our value: ours to update later
        _record(paths, fields=same)
        last = {**last, **same}
    for k, v in want.items():
        now = _blank(k, user.get(k))
        if now == v:
            continue
        ours = k in last and now == _blank(k, last[k])
        if now in ("", False) or ours:
            changes[k] = v
        else:
            kept[k] = v
    return changes, kept


def _record(paths: HubPaths, **values: Any) -> None:
    data = store.read_obj(_published_path(paths))
    for k, v in values.items():
        data[k] = {**data.get(k, {}), **v} if isinstance(v, dict) else v
    store.write_obj(_published_path(paths), data)


def hand_edited(paths: HubPaths, live_readme: str | None) -> bool:
    """True when GitHub's README differs from what workgraph last wrote."""
    last = store.read_obj(_published_path(paths)).get("readme")
    return bool(last and live_readme is not None and _digest(live_readme) != last)


@featurelog.feature("apply")
def apply(paths: HubPaths, gh: GitHub, p: Plan, force: bool = False) -> list[str]:
    done: list[str] = []
    fields = {**p.user_changes, **(p.kept_fields if force else {})}
    if fields:
        gh.update_user(fields)
        _record(paths, fields=fields)
        done.append(f"updated GitHub {', '.join(fields)}")
    if p.add_social:
        gh.add_social(p.add_social)
        done.append("linked LinkedIn on GitHub")
    if p.readme_changed and p.hand_edited and not force:
        done.append(
            "kept the README: it was edited on GitHub since the last publish; "
            "move the edits into settings, then sync --apply --force"
        )
    if p.readme_changed or p.assets:  # graphics go out even when the README is kept
        if not p.live.profile_repo:
            gh.create_profile_repo(p.login, f"{p.prof.name or p.login}: profile")
            done.append(f"created {p.login}/{p.login}")
        for rel, text in sorted(p.assets.items()):  # pictures before the README
            gh.put_file(
                p.login, rel, text, p.live.assets.get(rel, ""), "docs: profile graphics"
            )
        if p.assets:
            done.append(f"published {len(p.assets)} profile graphic(s)")
    if p.readme_changed and not (p.hand_edited and not force):
        gh.put_readme(p.login, p.readme, p.live.readme_sha, "docs: sync profile README")
        _record(paths, readme=_digest(p.readme))
        done.append("published profile README")
    store.append_row(
        settings.presence_dir(paths) / "log.jsonl",
        {
            "at": clock.local().isoformat(timespec="seconds"),
            "done": done,
            "digest": p.digest(),
        },
    )
    return done


@featurelog.feature("verify")
def verify(gh: GitHub, p: Plan, force: bool = False) -> list[str]:
    """After ``apply``: what GitHub serves now against what was written."""
    live = gh.fetch()
    out = [
        f"{rel} on GitHub differs from what was written"
        for rel, text in sorted(p.assets.items())
        if live.assets.get(rel) != blob_sha(text)
    ]
    wrote_readme = p.readme_changed and not (p.hand_edited and not force)
    if wrote_readme and (live.readme or "") != p.readme:
        out.append("README on GitHub differs from what was written")
    for k, v in p.user_changes.items():
        if _blank(k, live.user.get(k)) != v:
            out.append(f"GitHub {k} did not change")
    return out


def _export_redactor(paths: HubPaths) -> Any:
    """The career export redactor (ADR-0093 §9), None when it is off or the
    career config cannot be read."""
    from workgraph.agents.career import redact
    from workgraph.agents.hub import career_config as career_cfg

    try:
        return redact.for_export(career_cfg.load(paths))
    except (OSError, ValueError):
        return None
