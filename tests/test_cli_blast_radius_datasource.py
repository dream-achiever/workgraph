# SPDX-License-Identifier: Apache-2.0
"""``workgraph graph blast-radius`` (text + ``--json``) datasource-hop wiring.

Confirms the gap flagged in the prior session's follow-up note was real for
the CLI specifically: ``_cmd_blast_radius`` called ``build_blast_radius`` /
``blast_radius_json`` without ever constructing a ``DatasourceStore`` /
``EnvironmentStore``, so the datasource-hop data ``build_blast_radius``
already knew how to render simply never reached the CLI's output. This
proves the CLI now constructs and threads both stores through, for both
output modes.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
from pathlib import Path

from helpers_tools import requires_codegraph
from workgraph.__main__ import main
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.correlate import correlate_group
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore


def _real_git(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"], cwd=path, check=True, capture_output=True
    )
    (path / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True
    )
    return path.resolve()


_MONGO_PROPS = (
    "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017\n"
    "spring.data.mongodb.database=campaign\n"
    "spring.data.mongodb.collection-name=campaigns\n"
)


def _setup_datasource_only_group(tmp_path: Path) -> Path:
    """Two repos coupled *only* via a shared datasource — no cross_repo_edges
    row (no shared manifest/config-name/contract signal between them)."""
    binder = _real_git(tmp_path / "binder")
    dps = _real_git(tmp_path / "campaign-dps")
    for repo in (binder, dps):
        (repo / "application.properties").write_text(_MONGO_PROPS, encoding="utf-8")

    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("campaign")
    groups.add_member("campaign", repo_key_for_path(binder))
    groups.add_member("campaign", repo_key_for_path(dps))
    # Populate datasources/datasource_references the same way real usage
    # does (a prior `graph deps` / daemon correlate cycle) — blast-radius
    # itself never scans, only reads what correlate_group already wrote.
    edges = CrossRepoEdgeStore(db)
    datasources = DatasourceStore(db)
    correlate_group(
        groups, edges, "campaign", codegraph_client=False, datasources=datasources
    )
    db.close()

    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8"
    )
    return config


@requires_codegraph
def test_cli_blast_radius_json_includes_datasource_hops(tmp_path: Path) -> None:
    config = _setup_datasource_only_group(tmp_path)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(
            [
                "graph",
                "blast-radius",
                "binder:CampaignDocument",
                "--group",
                "campaign",
                "--json",
                "--config",
                str(config),
            ]
        )
    assert rc == 0
    payload = json.loads(buf.getvalue())
    assert "datasource_hops" in payload
    hops = payload["datasource_hops"]
    assert len(hops) == 1
    hop = hops[0]
    assert hop["neighbor"] == "campaign-dps"
    assert hop["datasource_kind"] == "mongo_collection"
    assert hop["datasource_name"] == "campaigns"
    assert hop["source"] == "edge_store"
    # No environments declared in this fixture: not ENV-PAIRED.
    assert hop["env_paired"] is False
    assert hop["label"] == "SHARED RESOURCE - different environment pairing"


@requires_codegraph
def test_cli_blast_radius_text_includes_shared_datasource_section(
    tmp_path: Path,
) -> None:
    config = _setup_datasource_only_group(tmp_path)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(
            [
                "graph",
                "blast-radius",
                "binder:CampaignDocument",
                "--group",
                "campaign",
                "--config",
                str(config),
            ]
        )
    assert rc == 0
    text = buf.getvalue()
    assert "## Shared-datasource hops (source=edge_store, ADR-0032 Surface B)" in text
    assert "### campaign-dps" in text
    assert "SHARED RESOURCE - different environment pairing" in text
