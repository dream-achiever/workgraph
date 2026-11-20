"""doctor.check_skills skips installer-owned skill stores (no SKILL.md by design)."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents import HubPaths
from workgraph.agents import doctor as hub_doctor


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.skills_dir.mkdir(parents=True)
    return paths


def _skill_messages(paths: HubPaths) -> list[str]:
    return [f.message for f in hub_doctor.check_skills(paths)]


def test_installer_store_without_skill_md_is_not_flagged(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    (paths.skills_dir / "synced" / "bucket-1" / "pdf").mkdir(parents=True)
    assert not any("synced" in m for m in _skill_messages(paths))


def test_user_folder_without_skill_md_is_still_flagged(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    (paths.skills_dir / "my-half-done-skill").mkdir()
    assert "my-half-done-skill: no SKILL.md" in _skill_messages(paths)


def test_yaml_client_config_loads_without_extras(tmp_path: Path) -> None:
    """Continue's config.yaml must parse with the runtime deps only (PyYAML)."""
    from workgraph.agents.localmodels.clients import load_config

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "models:\n  - name: local\n    model: qwen3.5:4b\n", encoding="utf-8"
    )
    assert load_config(cfg)["models"][0]["model"] == "qwen3.5:4b"
