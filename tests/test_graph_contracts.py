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
from workgraph.graph.contracts import collect_provider_routes, match_contracts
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


# --- R40: provider routes via CodeGraph's native `route` node kind ---
#
# Live-probed shape (campaign-admin-be, Investigation 046 + this session's
# re-verification): `codegraph query "" -p <root> -k route -l <n> -j`
# returns a JSON array of `{"node": {...}, "score": ...}` — NESTED under
# `"node"`, the same shape `_candidate_files`'s import queries use, NOT the
# flat shape the investigation's example initially suggested. Method casing
# in `name` is uppercase ("GET", "POST", ...); `OpenApiRoute.method` is
# lowercase, so the client lowercases on parse.


class _FakeProviderRunner:
    """Fake CodeGraph runner responding only to the `route`-kind query,
    shaped exactly like the live-probed campaign-admin-be response: a list
    of `{"node": {...}}` items. Raises on any other invocation so tests
    using it double as a structural assertion that `discover_provider_routes`
    no longer calls `_candidate_files`/`_file_source` (any `query <Mapping>`
    or `node -f` call would fail the test, not silently pass)."""

    def __init__(self, route_nodes: list[dict[str, object]]) -> None:
        self.route_nodes = route_nodes

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        key = tuple(argv[1:])
        if "query" in key and "-k" in key and "route" in key:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps([{"node": n, "score": 1} for n in self.route_nodes]),
                "",
            )
        raise AssertionError(f"unexpected codegraph invocation: {argv}")


def test_discover_provider_routes_via_codegraph_route_kind(tmp_path: Path) -> None:
    """The `route`-kind query resolves method+path directly from `name`
    (space-separated), no local regex parsing of source text."""
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / ".codegraph").mkdir()
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_FakeProviderRunner(
            [
                {
                    "kind": "route",
                    "name": "GET /versionHistory/{campaignId}",
                    "filePath": "src/VersionHistoryController.java",
                    "startLine": 3,
                }
            ]
        ),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    routes = client.discover_provider_routes(repo)
    assert len(routes) == 1
    assert routes[0].method == "get"  # lowercased from "GET"
    assert routes[0].path_template == "/versionHistory/{campaignId}"
    assert routes[0].file_path == "src/VersionHistoryController.java"
    assert routes[0].line == 3


def test_discover_provider_routes_includes_class_level_prefix(
    tmp_path: Path,
) -> None:
    """R40 also fixes a base-path-prefixing accuracy gap found alongside the
    discovery gap (Investigation 046): a real `CampaignVersionController`
    has a class-level `@RequestMapping("/campaign")` plus a method-level
    `@GetMapping("/fetchEligibleFields")`. CodeGraph's `route` node already
    resolves the full prefixed path in `name` — assert the resolved route
    carries the whole `/campaign/fetchEligibleFields`, not just the
    method-level `/fetchEligibleFields` fragment the old regex approach
    would have produced."""
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / ".codegraph").mkdir()
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_FakeProviderRunner(
            [
                {
                    "kind": "route",
                    "name": "GET /campaign/fetchEligibleFields",
                    "filePath": (
                        "campaign-admin-core/src/main/java/com/dt/cms/"
                        "flow/version/CampaignVersionController.java"
                    ),
                    "startLine": 48,
                }
            ]
        ),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    routes = client.discover_provider_routes(repo)
    assert len(routes) == 1
    assert routes[0].path_template == "/campaign/fetchEligibleFields"


def test_discover_provider_routes_wildcard_import_file_now_discovered(
    tmp_path: Path,
) -> None:
    """The actual R40 fix: a file using `import ...annotation.*;` (no
    explicit per-annotation import) previously vanished entirely from
    `_candidate_files`'s import-name queries. The `route`-kind query has no
    import dependency at all — `_FakeProviderRunner` raises on any `query
    GetMapping`/`query PostMapping`/etc. call, so this test only passes if
    `discover_provider_routes` never attempts import-based discovery and
    the route is returned regardless."""
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / ".codegraph").mkdir()
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_FakeProviderRunner(
            [
                {
                    "kind": "route",
                    "name": "GET /campaign/versionHistory/{versionType}/{campaignId}",
                    "filePath": (
                        "campaign-admin-core/src/main/java/com/dt/cms/"
                        "flow/version/CampaignVersionController.java"
                    ),
                    "startLine": 58,
                }
            ]
        ),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    routes = client.discover_provider_routes(repo)
    assert len(routes) == 1
    assert routes[0].path_template == (
        "/campaign/versionHistory/{versionType}/{campaignId}"
    )


def test_discover_provider_routes_malformed_json_degrades_empty(
    tmp_path: Path,
) -> None:
    """Malformed query output degrades to an empty list, no crash — same
    posture `_candidate_files` already has for its own JSON parsing."""
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / ".codegraph").mkdir()

    class _BadRunner:
        def run(
            self, argv: list[str], *, timeout: float, cwd: Path | None = None
        ) -> subprocess.CompletedProcess[str]:
            del cwd
            return subprocess.CompletedProcess(argv, 0, "not json", "")

    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_BadRunner(),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    assert client.discover_provider_routes(repo) == []


def test_discover_provider_routes_empty_result_degrades_empty(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / ".codegraph").mkdir()
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_FakeProviderRunner([]),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    assert client.discover_provider_routes(repo) == []


def test_collect_provider_routes_merges_openapi_and_codegraph(
    tmp_path: Path,
) -> None:
    """A repo declaring routes via both OpenAPI YAML and @RestController
    annotations gets both sources merged, not one replacing the other."""
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / ".codegraph").mkdir()
    (repo / "openapi.yaml").write_text(
        "paths:\n  /token:\n    post:\n      summary: t\n",
        encoding="utf-8",
    )
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_FakeProviderRunner(
            [
                {
                    "kind": "route",
                    "name": "GET /versionHistory/{campaignId}",
                    "filePath": "src/VersionHistoryController.java",
                    "startLine": 3,
                }
            ]
        ),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    providers, errors = collect_provider_routes({"provider": repo}, client)
    assert errors == []
    keys = {(r.method, r.path_template) for r in providers["provider"]}
    assert ("post", "/token") in keys  # from OpenAPI
    assert ("get", "/versionHistory/{campaignId}") in keys  # from CodeGraph


def test_collect_provider_routes_client_none_no_error(tmp_path: Path) -> None:
    """`client=None` (CodeGraph unavailable, or explicit `codegraph_client=
    False`) is OpenAPI-only, not an error state — unlike `collect_call_sites`,
    which has no fallback and always errors on `None`."""
    repo = tmp_path / "provider-repo"
    repo.mkdir()
    (repo / "openapi.yaml").write_text(
        "paths:\n  /token:\n    post:\n      summary: t\n",
        encoding="utf-8",
    )
    providers, errors = collect_provider_routes({"provider": repo}, None)
    assert errors == []
    assert [(r.method, r.path_template) for r in providers["provider"]] == [
        ("post", "/token")
    ]


def test_collect_provider_routes_isolates_missing_codegraph_index(
    tmp_path: Path,
) -> None:
    """A repo with no `.codegraph/` index (client present, precondition
    unmet) isolates that repo's failure rather than crashing/propagating —
    same posture as `collect_call_sites`'s existing error isolation."""
    repo_no_index = tmp_path / "no-index"
    repo_no_index.mkdir()
    repo_with_index = tmp_path / "with-index"
    repo_with_index.mkdir()
    (repo_with_index / ".codegraph").mkdir()
    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_FakeProviderRunner(
            [
                {
                    "kind": "route",
                    "name": "GET /x",
                    "filePath": "src/C.java",
                    "startLine": 2,
                }
            ]
        ),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    providers, errors = collect_provider_routes(
        {"a": repo_no_index, "b": repo_with_index}, client
    )
    assert providers["a"] == []
    assert any("no .codegraph index" in e for e in errors)
    assert providers["b"] != []


def test_correlate_restcontroller_provider_produces_contract_match_edge(
    tmp_path: Path,
) -> None:
    """End-to-end: a Feign consumer call matching a @RestController-declared
    provider route (not OpenAPI YAML) produces a real contract_match edge
    via a real `correlate_group` run, confidence unchanged at 0.85. Consumer
    discovery is untouched by R40 (still import-query + `node -f` + regex);
    provider discovery now goes through the `route`-kind query."""
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("g")

    consumer = make_git_repo(tmp_path / "consumer")
    provider = make_git_repo(tmp_path / "provider")
    (consumer.path / ".codegraph").mkdir()
    (provider.path / ".codegraph").mkdir()

    feign_rel = "src/FeignClient.java"
    feign_body = (
        '1\t@RequestLine("GET /versionHistory/{campaignId}")\n'
        "2\tResponse getVersionHistory();\n"
    )

    class _CombinedRunner:
        def run(
            self, argv: list[str], *, timeout: float, cwd: Path | None = None
        ) -> subprocess.CompletedProcess[str]:
            del cwd
            key = tuple(argv[1:])
            root = str(argv[argv.index("-p") + 1]) if "-p" in argv else ""
            if "query" in key and "RequestLine" in key and "consumer" in root:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        [{"node": {"kind": "import", "filePath": feign_rel}}]
                    ),
                    "",
                )
            if "node" in key and "-f" in key and feign_rel in key:
                return subprocess.CompletedProcess(argv, 0, feign_body, "")
            if (
                "query" in key
                and "-k" in key
                and "route" in key
                and "provider" in root
            ):
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        [
                            {
                                "node": {
                                    "kind": "route",
                                    "name": "GET /versionHistory/{campaignId}",
                                    "filePath": (
                                        "src/VersionHistoryController.java"
                                    ),
                                    "startLine": 3,
                                }
                            }
                        ]
                    ),
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "[]", "")

    client = CodeGraphRouteClient(
        binary=Path("/usr/bin/true"),
        runner=_CombinedRunner(),  # type: ignore[arg-type]
        timeout_seconds=5.0,
    )
    groups.add_member("g", repo_key_for_path(consumer.path))
    groups.add_member("g", repo_key_for_path(provider.path))

    summary = correlate_group(groups, edges, "g", codegraph_client=client)
    assert summary["contract_match"] == 1
    rows = [
        e
        for e in edges.list_for_group(str(summary["group_id"]))
        if e.edge_type == EDGE_TYPE_CONTRACT_MATCH
    ]
    assert len(rows) == 1
    assert rows[0].confidence == CONTRACT_MATCH_CONFIDENCE  # unchanged, 0.85
    assert "versionHistory" in rows[0].src_ref
    assert "versionHistory" in rows[0].dst_ref
    db.close()
