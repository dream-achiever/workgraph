# SPDX-License-Identifier: Apache-2.0
"""Tests for Phase 3 contract_match (OpenAPI x CodeGraph call sites)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph import (
    CONTRACT_MATCH_CONFIDENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    CrossRepoEdgeStore,
    correlate_group,
)
from workgraph.graph.codegraph_routes import (
    CodeGraphRouteClient,
    _parse_routes_from_codegraph_text,
)
from workgraph.graph.contracts import match_contracts
from workgraph.graph.openapi_paths import extract_openapi_routes
from workgraph.graph.route_match import methods_compatible, paths_match


def test_openapi_paths_indentation_extract(tmp_path: Path) -> None:
    spec = tmp_path / "openapi.yaml"
    spec.write_text(
        """
openapi: 3.0.0
info:
  title: demo
paths:
  /recommendation/datasnack:
    post:
      summary: snack
  /users/{id}:
    get:
      summary: user
    delete:
      summary: rm
  /token:
    post:
      summary: tok
components:
  schemas: {}
""",
        encoding="utf-8",
    )
    routes = extract_openapi_routes(tmp_path)
    keys = {(r.method, r.path_template) for r in routes}
    assert ("post", "/recommendation/datasnack") in keys
    assert ("get", "/users/{id}") in keys
    assert ("delete", "/users/{id}") in keys
    assert ("post", "/token") in keys


def test_openapi_malformed_under_extracts(tmp_path: Path) -> None:
    (tmp_path / "swagger.yml").write_text(
        "paths:\nnot-a-path\n  /x:\n",
        encoding="utf-8",
    )
    assert extract_openapi_routes(tmp_path) == []


def test_paths_match_templates() -> None:
    assert paths_match("/users/42", "/users/{id}")
    assert paths_match("/users/42", "/users/:id")
    assert paths_match("/users/42", "/users/<id>")
    assert not paths_match("/users/42/extra", "/users/{id}")
    assert not paths_match("/users/42", "/orders/{id}")
    assert methods_compatible("POST", "post")
    assert methods_compatible("POST", "*")
    assert not methods_compatible("GET", "post")


def test_parse_requestline_from_codegraph_dump() -> None:
    dump = """
**RecommendationApiFeignClient.java**

```java
16	    @RequestLine("POST /recommendation/datasnack")
17	    @Headers({"Content-Type: application/json"})
18	    Response getDataSnackRecommendation(
19	            @HeaderMap Map<String, String> headerMap
20	    );
```
"""
    routes = _parse_routes_from_codegraph_text(
        dump, "feign_clients/RecommendationApiFeignClient.java"
    )
    assert len(routes) == 1
    assert routes[0].method == "POST"
    assert routes[0].path == "/recommendation/datasnack"
    assert routes[0].symbol == "getDataSnackRecommendation"


class _FakeRunner:
    def __init__(self, responses: dict[tuple[str, ...], str]) -> None:
        self.responses = responses

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        # argv[0]=binary; match on remaining tokens loosely
        key = tuple(argv[1:])
        for pattern, out in self.responses.items():
            if all(p in key for p in pattern):
                return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 1, "", "nope")


def test_match_contracts_consumer_to_provider(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("g")

    consumer = make_git_repo(tmp_path / "consumer")
    provider = make_git_repo(tmp_path / "provider")
    (provider.path / "openapi.yaml").write_text(
        """
openapi: 3.0.0
paths:
  /recommendation/{name}:
    post:
      summary: x
""",
        encoding="utf-8",
    )
    # Fake .codegraph so client doesn't refuse
    (consumer.path / ".codegraph").mkdir()
    feign_rel = "src/FeignClient.java"
    feign_body = (
        '1\t@RequestLine("POST /recommendation/datasnack")\n'
        "2\tResponse getDataSnackRecommendation();\n"
    )
    runner = _FakeRunner(
        {
            ("query", "RequestLine"): json.dumps(
                [
                    {
                        "node": {
                            "kind": "import",
                            "filePath": feign_rel,
                            "name": "feign.RequestLine",
                        }
                    }
                ]
            ),
            ("node", "-f", feign_rel): feign_body,
            ("callers",): json.dumps(
                {
                    "symbol": "getDataSnackRecommendation",
                    "callers": [
                        {
                            "name": "svc",
                            "filePath": "Svc.java",
                            "startLine": 10,
                        }
                    ],
                }
            ),
        }
    )
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=runner,  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    groups.add_member("g", repo_key_for_path(consumer.path))
    groups.add_member("g", repo_key_for_path(provider.path))

    summary = correlate_group(
        groups, edges, "g", codegraph_client=client
    )
    assert summary["contract_match"] == 1
    assert summary["errors"] == [] or all(
        "skipped" not in str(e) for e in summary["errors"]  # type: ignore[operator]
    )
    rows = [
        e
        for e in edges.list_for_group(str(summary["group_id"]))
        if e.edge_type == EDGE_TYPE_CONTRACT_MATCH
    ]
    assert len(rows) == 1
    assert rows[0].confidence == CONTRACT_MATCH_CONFIDENCE
    assert "recommendation/datasnack" in rows[0].src_ref
    assert "/recommendation/{name}" in rows[0].dst_ref
    db.close()


def test_match_contracts_unit_direct() -> None:
    from workgraph.graph.codegraph_routes import CallSiteRoute
    from workgraph.graph.openapi_paths import OpenApiRoute

    sites = {
        "a": [
            CallSiteRoute(
                method="GET",
                path="/users/1",
                file_path="A.java",
                line=1,
                symbol="f",
                callers=(),
            )
        ]
    }
    providers = {
        "b": [
            OpenApiRoute(
                path_template="/users/{id}",
                method="get",
                file_path="openapi.yaml",
                line=4,
            )
        ]
    }
    rows = match_contracts(
        call_sites=sites,
        providers=providers,
        member_keys={"a": "/tmp/a", "b": "/tmp/b"},
    )
    assert len(rows) == 1
    assert rows[0][0] == EDGE_TYPE_CONTRACT_MATCH
    assert rows[0][5] == CONTRACT_MATCH_CONFIDENCE
