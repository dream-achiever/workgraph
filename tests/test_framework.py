# SPDX-License-Identifier: Apache-2.0
"""Tests for framework composition root."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from workgraph.config import AppConfig, PluginConfig
from workgraph.db import Database, JobStore
from workgraph.di import Container
from workgraph.events import EventBus
from workgraph.framework import build_container, resolve_data_dir
from workgraph.platform import get_platform
from workgraph.plugins import PluginManager
from workgraph.scheduler import Scheduler
from workgraph.workers import WorkerPool


@pytest.mark.skipif(
    shutil.which("graphify") is None,
    reason="graphify CLI not installed (enabled plugin requires binary on PATH)",
)
def test_build_container(tmp_path: Path) -> None:
    config = AppConfig(
        data_dir=tmp_path,
        plugins=(PluginConfig(name="graphify", command=("graphify",)),),
    )
    container = build_container(config=config, database_path=tmp_path / "db.sqlite3")
    assert isinstance(container, Container)
    assert container.resolve(JobStore).list_jobs() == []
    assert container.resolve(PluginManager).get("graphify").name == "graphify"
    assert container.resolve(EventBus) is not None
    assert container.resolve(Scheduler) is not None
    container.resolve(WorkerPool).shutdown(wait=False)
    container.resolve(Database).close()


def test_build_container_without_plugins(tmp_path: Path) -> None:
    """Composition root stays usable when provider CLIs are not installed."""
    config = AppConfig(data_dir=tmp_path, plugins=())
    container = build_container(
        config=config,
        database_path=tmp_path / "db.sqlite3",
        configure_logs=False,
    )
    assert isinstance(container, Container)
    assert container.resolve(JobStore).list_jobs() == []
    assert container.resolve(EventBus) is not None
    container.resolve(WorkerPool).shutdown(wait=False)
    container.resolve(Database).close()


def test_resolve_data_dir_override(tmp_path: Path) -> None:
    plat = get_platform("linux", env={"HOME": str(tmp_path)})
    custom = tmp_path / "custom"
    assert resolve_data_dir(AppConfig(data_dir=custom), plat) == custom
    assert "workgraph" in str(resolve_data_dir(AppConfig(), plat))
