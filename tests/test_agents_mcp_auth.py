# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents mcp auth``: OAuth / WAG discovery of remote MCP servers."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from workgraph.agents import mcp_auth
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_auth import (
    FAIL,
    JWT_BEARER,
    OK,
    WAG_PROFILE,
    WARN,
    Response,
    as_metadata_urls,
    audit,
    bearer_params,
    check_url,
)

MCP = "https://mcp.example.com/mcp"
AS = "https://auth.example.com"
PRM_URL = "https://mcp.example.com/.well-known/oauth-protected-resource/mcp"


def _web(pages: dict[str, Response]):  # type: ignore[no-untyped-def]
    seen: list[str] = []

    def get(url: str, timeout: float) -> Response:
        seen.append(url)
        return pages.get(url, Response(404, {}, b""))

    get.seen = seen  # type: ignore[attr-defined]
    return get


def _j(data: dict) -> Response:  # type: ignore[type-arg]
    return Response(
        200, {"content-type": "application/json"}, json.dumps(data).encode()
    )


def _challenge(link: str = PRM_URL) -> Response:
    return Response(
        401,
        {"www-authenticate": f'Bearer realm="mcp", resource_metadata="{link}"'},
        b"",
    )


def _as_meta(**extra: object) -> dict:  # type: ignore[type-arg]
    meta = {
        "issuer": AS,
        "authorization_endpoint": f"{AS}/authorize",
        "token_endpoint": f"{AS}/token",
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "registration_endpoint": f"{AS}/register",
    }
    meta.update(extra)
    return meta


def _site(prm: dict | None = None, meta: dict | None = None) -> dict[str, Response]:  # type: ignore[type-arg]
    return {
        MCP: _challenge(),
        PRM_URL: _j(prm or {"resource": MCP, "authorization_servers": [AS]}),
        f"{AS}/.well-known/oauth-authorization-server": _j(meta or _as_meta()),
    }


def _codes(report, level: str) -> set[str]:  # type: ignore[no-untyped-def]
    return {f.code for f in report.findings if f.level == level}


def test_bearer_params_reads_quoted_and_bare_values_and_stops_at_next_challenge() -> (
    None
):
    header = (
        'Basic realm="x", Bearer error=invalid_token, '
        'resource_metadata="https://a/b", Negotiate abc=1'
    )
    assert bearer_params(header) == {
        "error": "invalid_token",
        "resource_metadata": "https://a/b",
    }
    assert bearer_params('Basic realm="x"') is None
    assert bearer_params("Bearer") == {}


def test_as_metadata_urls_follow_mcp_spec_order() -> None:
    assert as_metadata_urls("https://a.example") == [
        "https://a.example/.well-known/oauth-authorization-server",
        "https://a.example/.well-known/openid-configuration",
    ]
    assert as_metadata_urls("https://a.example/tenant1") == [
        "https://a.example/.well-known/oauth-authorization-server/tenant1",
        "https://a.example/.well-known/openid-configuration/tenant1",
        "https://a.example/tenant1/.well-known/openid-configuration",
    ]


def test_wag_server_is_reported_and_conformant() -> None:
    meta = _as_meta(
        grant_types_supported=["authorization_code", JWT_BEARER],
        authorization_grant_profiles_supported=[WAG_PROFILE],
        client_id_metadata_document_supported=True,
    )
    r = audit("x", MCP, _web(_site(meta=meta)))
    assert r.auth == "oauth" and r.wag is True
    assert r.registration == ["client-id-metadata-document", "dynamic"]
    assert r.status == OK
    assert {"wag", "pkce", "resource"} <= _codes(r, OK)


def test_wag_without_jwt_bearer_grant_fails() -> None:
    meta = _as_meta(authorization_grant_profiles_supported=[WAG_PROFILE])
    r = audit("x", MCP, _web(_site(meta=meta)))
    assert r.wag is True and "wag" in _codes(r, FAIL)


def test_plain_oauth_server_without_wag_is_ok_with_info() -> None:
    r = audit("x", MCP, _web(_site()))
    assert r.wag is False and r.status == OK
    assert r.registration == ["dynamic"]


def test_missing_pkce_s256_fails_and_plain_and_implicit_warn() -> None:
    meta = _as_meta(
        code_challenge_methods_supported=["plain"],
        grant_types_supported=["authorization_code", "implicit"],
    )
    r = audit("x", MCP, _web(_site(meta=meta)))
    assert "pkce" in _codes(r, FAIL)
    assert {"pkce", "grant"} <= _codes(r, WARN)


def test_issuer_mismatch_and_foreign_resource_fail() -> None:
    prm = {"resource": "https://evil.example/mcp", "authorization_servers": [AS]}
    meta = _as_meta(issuer="https://other.example")
    r = audit("x", MCP, _web(_site(prm=prm, meta=meta)))
    assert {"issuer", "resource"} <= _codes(r, FAIL)


def test_resource_on_same_origin_only_warns() -> None:
    prm = {"resource": "https://mcp.example.com", "authorization_servers": [AS]}
    r = audit("x", MCP, _web(_site(prm=prm)))
    assert "resource" in _codes(r, WARN)


def test_401_without_link_falls_back_to_well_known() -> None:
    site = _site()
    site[MCP] = Response(401, {"www-authenticate": "Bearer"}, b"")
    get = _web(site)
    r = audit("x", MCP, get)
    assert r.auth == "oauth" and "challenge" in _codes(r, WARN)
    assert PRM_URL in get.seen  # type: ignore[attr-defined]


def test_401_without_any_metadata_fails() -> None:
    r = audit("x", MCP, _web({MCP: Response(401, {}, b"")}))
    assert r.auth == "oauth" and "resource-metadata" in _codes(r, FAIL)


def test_open_server_warns() -> None:
    r = audit("x", MCP, _web({MCP: Response(200, {}, b"")}))
    assert r.auth == "none" and "open" in _codes(r, WARN)


def test_unreachable_never_raises() -> None:
    def down(url: str, timeout: float) -> Response:
        raise OSError("connection refused")

    r = audit("x", MCP, down)
    assert r.auth == "unreachable" and r.status == FAIL


def test_http_endpoints_fail_but_loopback_is_fine() -> None:
    r = audit("x", "http://mcp.example.com/mcp", _web({}))
    assert "transport" in _codes(r, FAIL)
    r = audit("x", "http://127.0.0.1:1/mcp", _web({}))
    assert "transport" not in _codes(r, FAIL)


def test_oidc_fallback_for_issuer_with_path() -> None:
    issuer = "https://auth.example.com/t1"
    prm = {"resource": MCP, "authorization_servers": [issuer]}
    site = {
        MCP: _challenge(),
        PRM_URL: _j(prm),
        f"{issuer}/.well-known/openid-configuration": _j(_as_meta(issuer=issuer)),
    }
    r = audit("x", MCP, _web(site))
    assert "as-metadata" not in _codes(r, FAIL) and r.wag is False


def test_check_url_refuses_metadata_address_and_remote_http() -> None:
    with pytest.raises(ValueError):
        check_url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(ValueError):
        check_url("https://169.254.169.254/x")
    with pytest.raises(ValueError):
        check_url("http://example.com/x")
    with pytest.raises(ValueError):
        check_url("file:///etc/passwd")
    assert check_url("http://127.0.0.1:9/x")


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path)
    paths.mcp_dir.mkdir(parents=True, exist_ok=True)
    servers = {
        "remote": {"url": MCP, "headers": {"Authorization": "Bearer SECRET"}},
        "local": {"command": "true"},
    }
    (paths.mcp_dir / "servers.json").write_text(json.dumps({"servers": servers}))
    return paths


def test_registry_audits_remote_only_and_never_sends_headers(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    calls: list[tuple[str, float]] = []

    def get(url: str, timeout: float) -> Response:
        calls.append((url, timeout))
        return _web(_site())(url, timeout)

    reports = mcp_auth.audit_registry(paths, get=get, timeout=3)
    assert [r.name for r in reports] == ["remote"]
    assert all(t == 3 for _, t in calls)
    assert reports[0].wag is False
    named = mcp_auth.audit_registry(paths, ["local"], get=get)
    assert named[0].auth == "stdio"
    with pytest.raises(ValueError):
        mcp_auth.audit_registry(paths, ["nope"], get=get)


def test_cmd_auth_json_and_strict_exit(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    paths = _hub(tmp_path)
    get = _web({MCP: Response(401, {}, b"")})
    args = SimpleNamespace(names=[], timeout=1.0, json=True, strict=False)
    assert mcp_auth.cmd_auth(args, paths, get) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["status"] == FAIL and "SECRET" not in json.dumps(out)
    args.strict = True
    assert mcp_auth.cmd_auth(args, paths, get) == 1
    args.json = False
    mcp_auth.cmd_auth(args, paths, get)
    assert "auth:oauth" in capsys.readouterr().out


def test_older_mcp_layout_reads_as_metadata_on_server_origin() -> None:
    origin = "https://mcp.example.com"
    meta = _as_meta(issuer=origin, code_challenge_methods_supported=["plain", "S256"])
    site = {
        MCP: Response(401, {"www-authenticate": "Bearer"}, b""),
        f"{origin}/.well-known/oauth-authorization-server": _j(meta),
    }
    r = audit("x", MCP, _web(site))
    assert r.auth == "oauth" and r.authorization_server == origin
    assert "resource-metadata" in _codes(r, WARN)
    assert "resource-metadata" not in _codes(r, FAIL)
    assert r.registration == ["dynamic"] and r.wag is False
