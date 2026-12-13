# SPDX-License-Identifier: Apache-2.0
"""career presence: LinkedIn export -> GitHub profile and back (ADR-0091).

No network: ``gh`` is a fake that keeps GitHub's state in a dict.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import brag, cli_presence
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career import profile as facts
from workgraph.agents.career.presence import (
    github,
    icons,
    linkedin,
    model,
    render,
    settings,
    sync,
)
from workgraph.agents.career.presence import score as score_mod
from workgraph.agents.career.presence.github import GitHub

NOW = dt.datetime.now(dt.UTC)
RECENT = (NOW - dt.timedelta(days=3)).isoformat().replace("+00:00", "Z")
OLD = (NOW - dt.timedelta(days=900)).isoformat().replace("+00:00", "Z")

PROFILE_CSV = (
    "First Name,Last Name,Maiden Name,Address,Birth Date,Headline,Summary,Industry,"
    "Zip Code,Geo Location,Twitter Handles,Websites,Instant Messengers\n"
    'Asha,Rao,,,,"Senior Backend Engineer | Distributed systems, Java, Kafka",'
    '"I build event-driven systems that stay up. I led a migration to Kafka. '
    'I mentor engineers.",Software,,"Pune, India",,"[PORTFOLIO:https://asha.dev]",\n'
)
POSITIONS_CSV = (
    "Company Name,Title,Description,Location,Started On,Finished On\n"
    "Acme Corp,Senior Engineer,Payments platform,Pune,Mar 2022,\n"
    "Beta Ltd,Engineer,Search,Pune,Jan 2018,Feb 2022\n"
)
SKILLS_CSV = "Name\nJava\nKafka\nSpring Boot\n"
PROJECTS_CSV = "Title,Description,Url,Started On,Finished On\nold-thing,x,,,\n"


def _export(
    folder: Path, name: str = "Basic_LinkedInDataExport_11-30-2026.zip"
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    z = folder / name
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Profile.csv", PROFILE_CSV)
        zf.writestr("Positions.csv", POSITIONS_CSV)
        zf.writestr("Skills.csv", SKILLS_CSV)
        zf.writestr("Projects.csv", PROJECTS_CSV)
    return z


def _repo(name: str, **kw: Any) -> dict[str, Any]:
    base = {
        "name": name,
        "full_name": f"asha/{name}",
        "html_url": f"https://github.com/asha/{name}",
        "description": f"{name} does a thing",
        "language": "Python",
        "topics": ["cli"],
        "stargazers_count": 1,
        "forks_count": 0,
        "fork": False,
        "archived": False,
        "private": False,
        "license": {"key": "mit"},
        "pushed_at": RECENT,
    }
    base.update(kw)
    return base


class FakeGh:
    """GitHub state behind the ``gh api`` calls GitHub() makes."""

    def __init__(self, signed_in: bool = True) -> None:
        self.signed_in = signed_in
        self.user: dict[str, Any] = {"login": "asha", "name": None, "bio": None}
        self.socials: list[str] = []
        self.repos = [
            _repo("ledger", stargazers_count=12),
            _repo("tinyq", language="Go"),
            _repo("forked", fork=True),
            _repo("secret", private=True),
            _repo("notes", description=None, topics=[], license=None, pushed_at=OLD),
        ]
        self.files: dict[str, tuple[str, str]] = {}  # repo -> (readme, sha)
        self.profile_repo = False
        self.writes: list[tuple[str, Any]] = []
        self.assets: dict[str, str] = {}  # path -> sha

    def __call__(self, args: list[str], stdin: str | None) -> tuple[int, str, str]:
        assert args[0] == "api"
        body = json.loads(stdin) if stdin else None
        if not self.signed_in:
            return (
                1,
                "",
                "gh: To get started with GitHub CLI, please run: gh auth login",
            )
        a = [x for x in args[1:] if x not in ("--input", "-")]
        if a[:2] == ["user", "--jq"]:
            return 0, "asha\n", ""
        if a == ["user"]:
            return 0, json.dumps(self.user), ""
        if a == ["user/social_accounts"]:
            return (
                0,
                json.dumps([{"provider": "x", "url": u} for u in self.socials]),
                "",
            )
        if a[0] == "--paginate":
            return 0, "\n".join(json.dumps(r) for r in self.repos), ""
        if a == ["repos/asha/asha"]:
            return (
                (0, "{}", "")
                if self.profile_repo
                else (1, "", "gh: Not Found (HTTP 404)")
            )
        if a == ["repos/asha/asha/contents/README.md"]:
            if "asha" not in self.files:
                return 1, "", "gh: Not Found (HTTP 404)"
            text, sha = self.files["asha"]
            enc = base64.b64encode(text.encode()).decode()
            return 0, json.dumps({"content": enc, "sha": sha}), ""
        if a == ["repos/asha/asha/contents/assets"]:
            if not self.assets:
                return 1, "", "gh: Not Found (HTTP 404)"
            rows = [
                {"path": k, "sha": v, "type": "file"} for k, v in self.assets.items()
            ]
            return 0, json.dumps(rows), ""
        if a[:2] == ["-X", "PUT"] and "/contents/assets/" in a[2]:
            assert body is not None
            path = a[2].split("/contents/", 1)[1]
            assert body.get("sha", "") == self.assets.get(path, ""), "asset sha"
            self.writes.append(("asset", path))
            text = base64.b64decode(body["content"]).decode()
            self.assets[path] = github.blob_sha(text)
            return 0, "{}", ""
        if a[0].endswith("/readme"):
            name = a[0].split("/")[2]
            return (0, "README.md", "") if name != "notes" else (1, "", "HTTP 404")
        if a[:3] == ["-X", "PATCH", "user"]:
            self.writes.append(("user", body))
            self.user.update(body or {})
            return 0, "{}", ""
        if a[:3] == ["-X", "POST", "user/social_accounts"]:
            self.writes.append(("social", body))
            self.socials += (body or {})["account_urls"]
            return 0, "[]", ""
        if a[:3] == ["-X", "POST", "user/repos"]:
            self.writes.append(("repo", body))
            self.profile_repo = True
            return 0, "{}", ""
        if a[:2] == ["-X", "PUT"]:
            assert body is not None
            self.writes.append(("readme", body))
            old_sha = self.files.get("asha", ("", ""))[1]
            assert body.get("sha", "") == old_sha, "PUT must carry the current sha"
            text = base64.b64decode(body["content"]).decode()
            self.files["asha"] = (text, f"sha{len(self.writes)}")
            return 0, "{}", ""
        raise AssertionError(f"unexpected gh call {args}")


@pytest.fixture(autouse=True)
def _offline_icons(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(url: str) -> bytes:
        raise OSError(f"no network in tests: {url}")

    monkeypatch.setattr(icons, "_download", refuse)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    from workgraph.agents.career.presence import watch

    # the job watcher never asks this Mac's launchd during tests
    monkeypatch.setattr(
        watch, "_dispatcher", lambda _p: {"installed": True, "loaded": True}
    )
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    settings.set_value(hub, "linkedin_dir", str(tmp_path / "dl"))
    facts.save(
        hub,
        {
            "name": "Asha R",
            "linkedin": "https://www.linkedin.com/in/asha",
            "email": "a@x.io",
        },
    )
    return hub


def _args(**kw: Any) -> argparse.Namespace:
    base = {"presence_command": "sync", "apply": False, "auto": False}
    base.update(kw)
    return argparse.Namespace(**base)


def _run(paths: HubPaths, gh: FakeGh, **kw: Any) -> int:
    return cli_presence.cmd_presence(
        _args(**kw), paths, cfgmod.CareerConfig(), GitHub(gh)
    )


# ------------------------------------------------------------ LinkedIn export


def test_parse_export_reads_profile_positions_skills(tmp_path: Path) -> None:
    data = linkedin.parse(_export(tmp_path / "dl"))
    assert data["name"] == "Asha Rao"
    assert data["headline"].startswith("Senior Backend Engineer")
    assert data["location"] == "Pune, India"
    assert data["websites"] == ["https://asha.dev"]
    assert [p["company"] for p in data["positions"]] == ["Acme Corp", "Beta Ltd"]
    assert data["positions"][0]["end"] == ""
    assert data["skills"] == ["Java", "Kafka", "Spring Boot"]


def test_parse_unpacked_folder_and_notes_before_header(tmp_path: Path) -> None:
    d = tmp_path / "x"
    d.mkdir()
    (d / "Profile.csv").write_text(PROFILE_CSV)
    (d / "Skills.csv").write_text("Notes:\nsome note\n\nName\nRust\n")
    assert linkedin.parse(d)["skills"] == ["Rust"]


def test_parse_refuses_a_zip_that_is_not_an_export(tmp_path: Path) -> None:
    z = tmp_path / "LinkedIn.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("x.txt", "hi")
    with pytest.raises(ValueError, match=r"Profile\.csv"):
        linkedin.parse(z)
    bad = tmp_path / "LinkedIn2.zip"
    bad.write_text("not a zip")
    with pytest.raises(ValueError, match="not a LinkedIn export"):
        linkedin.parse(bad)


def test_newest_export_picks_latest_linkedin_zip(tmp_path: Path) -> None:
    old = _export(tmp_path, "Basic_LinkedInDataExport_old.zip")
    new = _export(tmp_path, "Complete_LinkedInDataExport_new.zip")
    (tmp_path / "other.zip").write_text("")
    planted = _export(tmp_path, "linkedin-profile-update.zip")
    os.utime(planted, None)
    os.utime(old, (1, 1))
    assert linkedin.newest_export(tmp_path) == new  # never the planted look-alike
    second = _export(tmp_path, "Basic_LinkedInDataExport_11-30-2026 (1).zip")
    assert linkedin.newest_export(tmp_path) == second
    assert linkedin.newest_export(tmp_path / "missing") is None


# ------------------------------------------------------------- model, render


def test_featured_skips_forks_private_profile_hidden_and_respects_order() -> None:
    gh = FakeGh()
    repos = [*gh.repos, _repo("asha")]
    names = [r["name"] for r in model.featured(repos, "asha", settings.DEFAULTS, 6)]
    assert names[0] == "ledger"
    assert not {"forked", "secret", "asha"} & set(names)
    conf = dict(settings.DEFAULTS, featured=["notes"], hide=["tinyq"])
    names = [r["name"] for r in model.featured(repos, "asha", conf, 6)]
    assert names == ["notes", "ledger"]


def test_readme_block_puts_pitch_first_and_merge_keeps_own_text(tmp_path: Path) -> None:
    li = linkedin.parse(_export(tmp_path / "dl"))
    prof = model.build(
        li, {"linkedin": "https://linkedin.com/in/a"}, settings.DEFAULTS, []
    )
    text = render.block(prof, [_repo("ledger", language="Go", topics=["db", "raft"])])
    assert (
        text.index("# Hi, I'm Asha 👋")
        < text.index("Senior Backend")
        < text.index("## Right now")
        < text.index("## Featured")
    )
    assert "- 💼 Senior Engineer at **Acme Corp**" in text
    assert "- 💬 Ask me about: Java, Kafka, Spring Boot" in text
    assert "[![LinkedIn](https://img.shields.io/badge/LinkedIn-0A66C2" in text
    assert (
        "- **[ledger](https://github.com/asha/ledger)**: ledger does a thing "
        "· _Go, db, raft_ · ★ 1" in text
    )
    assert "- 🔭 Building **ledger** (see below)" in text
    assert text.count("[![LinkedIn]") == 1  # links once, at the top
    assert (
        "![Java](https://img.shields.io/badge/Java-ED8B00?style=flat&logo=openjdk"
        in text
    )
    assert "![Spring Boot](https://img.shields.io/badge/Spring%20Boot-6DB33F" in text
    assert text.index("![Kafka]") < text.index("![Go]")
    assert "a@x.io" not in text  # show_email is off by default
    bare = render.block(prof, [_repo("ledger"), _repo("blank", description=None)])
    assert "[ledger]" in bare and "[blank]" not in bare  # no empty table cells
    merged = render.merge("# mine\nhand text\n", text)
    assert merged.startswith(render.START) and merged.endswith("hand text\n")
    again = render.merge("intro\n" + merged, render.block(prof, []))
    assert again.startswith("intro\n" + render.START)
    assert "## Featured" not in again and again.endswith("hand text\n")


def test_user_fields_cut_bio_to_github_limit() -> None:
    prof = model.Profile(name="A", headline="x" * 300, location="Pune")
    f = render.user_fields(prof, hireable=True)
    assert len(f["bio"]) == 160 and f["bio"].endswith("…")
    assert f["hireable"] is True and "company" not in f


def test_highlights_only_chosen_confirmed_entries_and_redacted() -> None:
    entries = [
        {
            "id": "b1",
            "status": "confirmed",
            "title": "Cut Acme checkout p99",
            "result": "p99 fell 40%",
        },
        {"id": "b2", "status": "draft", "title": "draft"},
        {"id": "b3", "status": "confirmed", "title": "not chosen"},
    ]
    out = model.public_highlights(entries, ["b2", "b1"], ["Acme=a retailer"])
    assert len(out) == 1
    assert "Acme" not in out[0]["title"] and "a retailer" in out[0]["title"]


# ------------------------------------------------------------------- sync


def test_sync_without_apply_publishes_nothing_and_writes_previews(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    assert _run(paths, gh) == 0
    out = capsys.readouterr().out
    assert "imported LinkedIn export" in out
    assert "GitHub bio: None -> 'Senior Backend Engineer" in out
    assert "Profile README: create asha/asha/README.md" in out
    assert gh.writes == []
    pre = settings.presence_dir(paths)
    preview = (pre / "README.preview.md").read_text()
    assert 'srcset="assets/header-dark.svg"><img alt="Asha Rao: ' in preview
    assert "Asha Rao" in (pre / "assets" / "header-dark.svg").read_text()
    kit = (pre / "linkedin-kit.md").read_text()
    assert "https://github.com/asha" in kit and "### ledger" in kit and "- Go" in kit
    assert oct((pre / "README.preview.md").stat().st_mode)[-3:] == "600"


def test_apply_publishes_then_second_run_is_a_no_op(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 0
    kinds = [k for k, _ in gh.writes]
    n = len(gh.assets)  # light + dark of each graphic, before the README
    assert kinds == ["user", "social", "repo", *["asset"] * n, "readme"]
    assert "assets/header-dark.svg" in gh.assets and n % 2 == 0
    assert gh.user["company"] == "Acme Corp" and gh.user["blog"] == "https://asha.dev"
    assert gh.socials == ["https://www.linkedin.com/in/asha"]
    gh.writes.clear()
    capsys.readouterr()
    assert _run(paths, gh, apply=True) == 0
    assert gh.writes == []
    assert "nothing to publish" in capsys.readouterr().out


def test_existing_readme_keeps_hand_text_and_uses_sha(
    paths: HubPaths, tmp_path: Path
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    gh.profile_repo = True
    gh.files["asha"] = ("## My own section\nkeep me\n", "abc")
    assert _run(paths, gh, apply=True) == 0
    text = gh.files["asha"][0]
    assert text.startswith(render.START) and text.endswith("keep me\n")


def test_auto_without_auto_apply_notifies_once_and_never_writes(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _export(tmp_path / "dl")
    posted: list[str] = []
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: posted.append(t))
    gh = FakeGh()
    assert _run(paths, gh, auto=True) == 0
    assert _run(paths, gh, auto=True) == 0
    assert gh.writes == [] and len(posted) == 1 and "sync --apply" in posted[0]
    settings.set_value(paths, "auto_apply", "on")
    # an export the developer never reviewed is not published, even with auto_apply
    assert _run(paths, gh, auto=True) == 0
    assert gh.writes == []
    z = sorted((tmp_path / "dl").glob("*.zip"))[0]
    cli_presence.cmd_presence(
        _args(presence_command="import", path=str(z)), paths, cfgmod.CareerConfig()
    )
    assert _run(paths, gh, auto=True) == 0
    assert [k for k, _ in gh.writes][-1] == "readme"
    assert posted[-1] == "GitHub profile updated (numbers, activity or LinkedIn)"


def test_auto_never_publishes_a_new_unreviewed_export(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[str] = []
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: posted.append(t))
    first = _export(tmp_path / "dl")
    os.utime(first, (1, 1))
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 0  # reviewed by hand: confirmed
    settings.set_value(paths, "auto_apply", "on")
    gh.writes.clear()
    global PROFILE_CSV
    keep = PROFILE_CSV
    PROFILE_CSV = PROFILE_CSV.replace("Senior Backend Engineer", "Planted Headline")
    try:
        _export(tmp_path / "dl", "Complete_LinkedInDataExport_12-01-2026.zip")
    finally:
        PROFILE_CSV = keep
    assert _run(paths, gh, auto=True) == 0
    assert gh.writes == [] and "new LinkedIn export to review" in posted[-1]
    assert "Planted" not in str(gh.user.get("bio"))


def test_not_signed_in_says_how_and_auto_does_not_fail(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGh(signed_in=False)
    assert _run(paths, gh) == 2
    assert "gh auth login" in capsys.readouterr().out
    assert _run(paths, gh, auto=True) == 0


def test_status_scores_and_never_writes(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    assert _run(paths, gh, presence_command="status") == 0
    out = capsys.readouterr().out
    assert "GitHub profile score: 10/100" in out  # only the recent push
    assert "[FIX] profile README exists (15)" in out
    assert "Pin these on https://github.com/asha" in out
    assert gh.writes == []
    _run(paths, gh, apply=True)
    capsys.readouterr()
    _run(paths, gh, presence_command="status")
    out = capsys.readouterr().out
    # notes lacks description/topics/licence/README; still under 4 featured repos
    assert "GitHub profile score: 60/100" in out
    assert "add description to: notes" in out


def test_score_points_add_to_100() -> None:
    from workgraph.agents.career.presence.github import Live

    live = Live({"login": "a"}, [], [], None, "", False)
    assert sum(c.points for c in score_mod.checks(live, [], lambda _: True, "")) == 100
    assert (
        sum(c.points for c in score_mod.checks(live, [_repo("x")], lambda _: True, ""))
        == 100
    )


def test_highlight_add_needs_confirmed_entry(paths: HubPaths) -> None:
    data = brag.load(paths)
    data["entries"] = [{"id": "e1", "status": "confirmed", "title": "t"}]
    brag.save(paths, data)
    assert (
        cli_presence.cmd_presence(
            _args(presence_command="highlight", action="add", id="e1"),
            paths,
            cfgmod.CareerConfig(),
        )
        == 0
    )
    assert settings.load(paths)["highlights"] == ["e1"]
    with pytest.raises(ValueError):
        cli_presence.cmd_presence(
            _args(presence_command="highlight", action="add", id="nope"),
            paths,
            cfgmod.CareerConfig(),
        )


def test_settings_validate_and_job_needs_no_model(paths: HubPaths) -> None:
    with pytest.raises(ValueError):
        settings.set_value(paths, "nope", "x")
    with pytest.raises(ValueError):
        settings.set_value(paths, "auto_apply", "maybe")
    assert settings.set_value(paths, "featured", "a, b")["featured"] == ["a", "b"]
    job = cli_presence.presence_job()
    job.validate()
    assert job.models is False and "network" in job.requires


def test_plan_digest_stable(paths: HubPaths, tmp_path: Path) -> None:
    _export(tmp_path / "dl")
    li, _ = sync.refresh_linkedin(paths, settings.load(paths))
    a = sync.plan(paths, GitHub(FakeGh()), [], li).digest()
    b = sync.plan(paths, GitHub(FakeGh()), [], li).digest()
    assert a == b


def test_github_field_edits_are_never_reverted(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _export(tmp_path / "dl")
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: None)
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 0
    gh.user["bio"] = "My own words"  # edited on github.com
    settings.set_value(paths, "auto_apply", "on")
    settings.set_value(paths, "location", "Mumbai")  # a settings change
    gh.writes.clear()
    z = sorted((tmp_path / "dl").glob("*.zip"))[0]
    cli_presence.cmd_presence(
        _args(presence_command="import", path=str(z)), paths, cfgmod.CareerConfig()
    )
    assert _run(paths, gh, auto=True) == 0
    assert gh.user["bio"] == "My own words" and gh.user["location"] == "Mumbai"
    assert _run(paths, gh, apply=True) == 0
    assert gh.user["bio"] == "My own words"
    assert _run(paths, gh, apply=True, force=True) == 0
    assert gh.user["bio"].startswith("Senior Backend Engineer")


def test_auto_force_lets_the_daily_job_replace_github_edits(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _export(tmp_path / "dl")
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: None)
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 0  # reviewed by hand: confirmed
    assert settings.load(paths)["auto_force"] is False  # default: edits kept
    settings.set_value(paths, "auto_apply", "on")
    gh.user["bio"] = "My own words"  # edited on github.com
    assert _run(paths, gh, auto=True) == 0
    assert gh.user["bio"] == "My own words"
    settings.set_value(paths, "auto_force", "on")
    assert _run(paths, gh, auto=True) == 0
    assert gh.user["bio"].startswith("Senior Backend Engineer")
    # auto_force alone never publishes: auto_apply still decides
    gh.user["bio"] = "Edited again"
    settings.set_value(paths, "auto_apply", "off")
    assert _run(paths, gh, auto=True) == 0
    assert gh.user["bio"] == "Edited again"
