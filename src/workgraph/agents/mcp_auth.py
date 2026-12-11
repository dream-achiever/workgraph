# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents mcp auth``: how does each remote MCP server authorize?

``mcp test`` skips remote (``url``) servers because their clients own the
sign-in. This command looks at that sign-in from the outside, without any
credential, the way an MCP client discovers it:

1. GET the server URL. A protected server answers 401 with a
   ``WWW-Authenticate: Bearer resource_metadata="..."`` challenge.
2. Read its OAuth Protected Resource Metadata (RFC 9728), from the challenge
   or the ``/.well-known/oauth-protected-resource`` URL.
3. Read its authorization server's metadata (RFC 8414, OpenID Connect
   Discovery as the fallback), in the order the MCP authorization spec gives.

It then reports whether the server accepts a **Workload Authorization Grant**
(WAG, draft-carleton-workload-authz-grant: an agent platform signs a
short-lived JWT naming one agent; the agent swaps it for an access token, with
no shared API key and no per-agent registration), how a client registers, and
where the server departs from the standards MCP clients rely on: ``resource``
must name the server (RFC 9728 §3.3), ``issuer`` must match (RFC 8414 §3.3,
mix-up protection), PKCE ``S256`` (RFC 7636, required by MCP), HTTPS only,
no implicit or password grant (removed in OAuth 2.1), and a WAG server must
also list the JWT bearer grant (RFC 7523; WAG draft §8).

Read-only by design: GET requests only, nothing is saved, and the registry's
``headers`` (which can hold tokens) are never sent. Redirects and metadata
links are followed only to http(s) hosts that are not link-local (no cloud
metadata address), and plain http only to this Mac (loopback).
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_clients import load_registry
from workgraph.agents.mcp_probe import redact

WAG_PROFILE = "urn:ietf:params:oauth:grant-profile:wag"
JWT_BEARER = "urn:ietf:params:oauth:grant-type:jwt-bearer"
DEFAULT_TIMEOUT = 10.0
MAX_BODY = 256_000
UA = "workgraph-mcp-auth/1"

OK, INFO, WARN, FAIL = "ok", "info", "warn", "fail"
_RANK = {OK: 0, INFO: 0, WARN: 1, FAIL: 2}


@dataclass
class Response:
    status: int
    headers: dict[str, str]  # lower-case names
    body: bytes


Get = Callable[[str, float], Response]


@dataclass
class Finding:
    level: str
    code: str
    message: str


@dataclass
class AuthReport:
    name: str
    url: str
    auth: str = "unknown"  # oauth | none | unknown | unreachable
    wag: bool | None = None
    registration: list[str] = field(default_factory=list)
    authorization_server: str = ""
    scopes: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    @property
    def status(self) -> str:
        worst = max((_RANK[f.level] for f in self.findings), default=0)
        return {0: OK, 1: WARN, 2: FAIL}[worst]

    def add(self, level: str, code: str, message: str) -> None:
        self.findings.append(Finding(level, code, message))

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["status"] = self.status
        return out


# ---- safe GET ----------------------------------------------------------------------
def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> str:
    """``url`` when discovery may fetch it, else ValueError.

    Corporate servers live on private addresses, so those stay allowed; a
    link-local address (169.254.169.254, the cloud metadata service) never
    is, because a metadata document chosen by the server could point there.
    """
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("https", "http") or not host:
        raise ValueError(f"not an http(s) URL: {url[:80]}")
    if parts.scheme == "http" and not _loopback(host):
        raise ValueError(f"plain http to {host}: only https leaves this Mac")
    try:
        infos = socket.getaddrinfo(host, parts.port or None)
    except OSError as exc:
        raise ValueError(f"cannot resolve {host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"{host} resolves to a disallowed address ({ip})")
    return url


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirect)


def http_get(url: str, timeout: float) -> Response:
    """Unauthenticated GET; HTTP error statuses are returned, not raised."""
    check_url(url)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Accept": "application/json, text/event-stream"},
    )
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            # a GET on an MCP endpoint may open an endless event stream
            body = (
                b""
                if "event-stream" in (r.headers.get("Content-Type") or "")
                else r.read(MAX_BODY)
            )
            return Response(
                r.status, {k.lower(): v for k, v in r.headers.items()}, body
            )
    except urllib.error.HTTPError as exc:
        body = exc.read(MAX_BODY) if exc.fp else b""
        headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
        return Response(exc.code, headers, body)


# ---- parsing -----------------------------------------------------------------------
_PARAM = re.compile(r'([A-Za-z_][\w-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))')


def bearer_params(header: str) -> dict[str, str] | None:
    """Parameters of the Bearer challenge in a WWW-Authenticate value."""
    m = re.search(r"(?i)(?:^|,)\s*bearer(?:\s+|$)", header)
    if not m:
        return None
    rest = header[m.end() :]
    # stop at the next challenge ("Basic realm=...")
    nxt = re.search(r",\s*[A-Za-z][\w-]*\s+[A-Za-z_][\w-]*\s*=", rest)
    rest = rest[: nxt.start()] if nxt else rest
    return {k.lower(): (q if q or not b else b) for k, q, b in _PARAM.findall(rest)}


def _json(resp: Response) -> dict[str, Any] | None:
    if resp.status != 200:
        return None
    try:
        data = json.loads(resp.body)
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _well_known(url: str, suffix: str) -> list[str]:
    """RFC 8414/9728 style: the well-known part goes between host and path."""
    p = urllib.parse.urlsplit(url)
    origin = f"{p.scheme}://{p.netloc}"
    path = p.path.rstrip("/")
    out = [f"{origin}/.well-known/{suffix}{path}"] if path else []
    return [*out, f"{origin}/.well-known/{suffix}"]


def as_metadata_urls(issuer: str) -> list[str]:
    """Discovery order from the MCP authorization spec."""
    p = urllib.parse.urlsplit(issuer)
    origin, path = f"{p.scheme}://{p.netloc}", p.path.rstrip("/")
    if not path:
        return [
            f"{origin}/.well-known/oauth-authorization-server",
            f"{origin}/.well-known/openid-configuration",
        ]
    return [
        f"{origin}/.well-known/oauth-authorization-server{path}",
        f"{origin}/.well-known/openid-configuration{path}",
        f"{origin}{path}/.well-known/openid-configuration",
    ]


def _same(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


def _origin(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _secure(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" or (p.scheme == "http" and _loopback(p.hostname or ""))


# ---- audit -------------------------------------------------------------------------
def _first_json(
    urls: list[str], get: Get, timeout: float, report: AuthReport
) -> tuple[str, dict[str, Any]] | None:
    for url in urls:
        try:
            data = _json(get(url, timeout))
        except (OSError, ValueError) as exc:
            report.add(INFO, "fetch", f"{url}: {redact(str(exc))}")
            continue
        if data is not None:
            return url, data
    return None


def audit(
    name: str, url: str, get: Get = http_get, timeout: float = DEFAULT_TIMEOUT
) -> AuthReport:
    """Discover and check one remote server's authorization. Never raises."""
    report = AuthReport(name, redact(url))
    if not _secure(url):
        report.add(
            FAIL,
            "transport",
            "the server URL is not https: tokens would travel in clear text",
        )
    try:
        first = get(url, timeout)
    except (OSError, ValueError) as exc:
        report.auth = "unreachable"
        report.add(FAIL, "unreachable", redact(str(exc)))
        return report

    challenge = bearer_params(first.headers.get("www-authenticate", ""))
    candidates = _well_known(url, "oauth-protected-resource")
    if challenge and challenge.get("resource_metadata"):
        candidates = [challenge["resource_metadata"], *candidates]
    elif first.status == 401:
        report.add(
            WARN,
            "challenge",
            "401 without a Bearer resource_metadata link (RFC 9728 §5.1); clients "
            "must guess the well-known URL",
        )

    found = _first_json(candidates, get, timeout, report)
    if found is None and first.status == 401:
        # MCP 2025-03-26 layout: no RFC 9728 document, the authorization
        # server's metadata sits on the MCP server's own origin
        origin = _origin(url)
        legacy = _first_json(as_metadata_urls(origin), get, timeout, report)
        if legacy is not None:
            report.auth = "oauth"
            report.add(
                WARN,
                "resource-metadata",
                "no protected resource metadata (RFC 9728); uses the older MCP "
                "layout with authorization server metadata on its own origin",
            )
            _check_as(report, origin, get, timeout, legacy[1])
            return report
    if found is None:
        if first.status == 401:
            report.auth = "oauth"
            report.add(
                FAIL,
                "resource-metadata",
                "asks for a token but publishes no protected resource metadata (RFC "
                "9728): MCP clients cannot find where to sign in",
            )
        elif 200 <= first.status < 300:
            report.auth = "none"
            report.add(
                WARN,
                "open",
                f"answered HTTP {first.status} without a token and publishes no OAuth "
                "metadata: anyone who reaches it can call it, "
                "or it uses a non-standard key",
            )
        else:
            report.add(
                INFO,
                "unknown",
                f"HTTP {first.status} and no OAuth metadata: auth scheme unknown "
                "(maybe an API key header)",
            )
        return report

    report.auth = "oauth"
    _check_resource(report, url, found[1])
    servers = [
        s for s in found[1].get("authorization_servers") or [] if isinstance(s, str)
    ]
    if not servers:
        report.add(
            FAIL,
            "authorization-servers",
            "protected resource metadata lists no authorization_servers",
        )
        return report
    if len(servers) > 1:
        report.add(
            INFO,
            "authorization-servers",
            f"{len(servers)} authorization servers; checked the first",
        )
    _check_as(report, servers[0], get, timeout)
    return report


def _check_resource(report: AuthReport, url: str, prm: dict[str, Any]) -> None:
    resource = str(prm.get("resource") or "")
    if not resource:
        report.add(
            FAIL,
            "resource",
            "protected resource metadata has no 'resource' (RFC 9728 §2)",
        )
    elif _same(resource, url):
        report.add(
            OK, "resource", "metadata 'resource' names this server (RFC 9728 §3.3)"
        )
    elif _origin(resource) == _origin(url):
        report.add(
            WARN,
            "resource",
            f"metadata 'resource' is {resource}, not the server URL: strict clients "
            "reject it (RFC 9728 §3.3)",
        )
    else:
        report.add(
            FAIL,
            "resource",
            f"metadata 'resource' {resource} is another host: a client must not trust "
            "it (RFC 9728 §7.3)",
        )
    report.scopes = [str(s) for s in prm.get("scopes_supported") or []][:20]


def _check_as(
    report: AuthReport,
    issuer: str,
    get: Get,
    timeout: float,
    meta: dict[str, Any] | None = None,
) -> None:
    report.authorization_server = redact(issuer)
    if not _secure(issuer):
        report.add(FAIL, "transport", f"authorization server {issuer} is not https")
    if meta is None:
        found = _first_json(as_metadata_urls(issuer), get, timeout, report)
        if found is None:
            report.add(
                FAIL,
                "as-metadata",
                "no authorization server metadata (RFC 8414 or OpenID Connect "
                "Discovery)",
            )
            return
        meta = found[1]
    if not _same(str(meta.get("issuer") or ""), issuer):
        report.add(
            FAIL,
            "issuer",
            f"metadata issuer {meta.get('issuer')!r} differs from {issuer} (RFC 8414 "
            "§3.3, mix-up attack)",
        )
    for key in (
        "authorization_endpoint",
        "token_endpoint",
        "registration_endpoint",
        "jwks_uri",
    ):
        value = meta.get(key)
        if isinstance(value, str) and not _secure(value):
            report.add(FAIL, "transport", f"{key} is not https: {value}")

    grants = [str(g) for g in meta.get("grant_types_supported") or []]
    code_flow = "authorization_code" in grants or (
        not grants and meta.get("authorization_endpoint")
    )
    pkce = [str(m) for m in meta.get("code_challenge_methods_supported") or []]
    if code_flow:
        if "S256" in pkce:
            report.add(OK, "pkce", "PKCE S256 advertised (RFC 7636)")
        else:
            report.add(
                FAIL,
                "pkce",
                "no PKCE S256 in code_challenge_methods_supported: MCP clients must "
                "refuse to sign in",
            )
        if "plain" in pkce:
            report.add(
                WARN, "pkce", "PKCE 'plain' is offered; only S256 protects the code"
            )
    for weak in ("implicit", "password"):
        if weak in grants:
            report.add(WARN, "grant", f"'{weak}' grant offered: removed in OAuth 2.1")

    if meta.get("client_id_metadata_document_supported") is True:
        report.registration.append("client-id-metadata-document")
    if meta.get("registration_endpoint"):
        report.registration.append("dynamic")
    if not report.registration and code_flow:
        report.registration.append("pre-registered")
        report.add(
            INFO,
            "registration",
            "no dynamic registration or client ID metadata documents: each client "
            "needs a client_id from an admin",
        )

    profiles = [
        str(p) for p in meta.get("authorization_grant_profiles_supported") or []
    ]
    report.wag = WAG_PROFILE in profiles
    if report.wag:
        if JWT_BEARER in grants:
            report.add(
                OK,
                "wag",
                "accepts Workload Authorization Grants: agents get their own "
                "short-lived token, no shared key",
            )
        else:
            report.add(
                FAIL,
                "wag",
                f"advertises WAG but not {JWT_BEARER} in grant_types_supported (WAG "
                "draft §8)",
            )
    else:
        report.add(
            INFO,
            "wag",
            "no Workload Authorization Grant: an agent needs a person's sign-in or a "
            "shared credential",
        )


# ---- registry and CLI --------------------------------------------------------------
def audit_registry(
    paths: HubPaths,
    names: list[str] | None = None,
    get: Get = http_get,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[AuthReport]:
    servers = load_registry(paths).servers
    unknown = [n for n in names or [] if n not in servers]
    if unknown:
        raise ValueError(f"not in the registry: {', '.join(unknown)}")
    chosen = names or sorted(n for n, e in servers.items() if "url" in e)
    out = []
    for name in chosen:  # one at a time: some hosts sit behind a rate gate
        url = servers[name].get("url")
        if not isinstance(url, str):
            report = AuthReport(name, "", auth="stdio")
            report.add(INFO, "stdio", "local stdio server: no network sign-in to check")
            out.append(report)
            continue
        out.append(audit(name, url, get, timeout))
    return out


def render(report: AuthReport) -> list[str]:
    wag = {True: "yes", False: "no", None: "-"}[report.wag]
    reg = ",".join(report.registration) or "-"
    lines = [
        f"{report.status:5} {report.name:22} auth:{report.auth:11} wag:{wag:3} "
        f"register:{reg}"
    ]
    if report.authorization_server:
        lines.append(f"      authorization server: {report.authorization_server}")
    for f in report.findings:
        if f.level in (WARN, FAIL):
            lines.append(f"      {f.level}: {f.message}")
    return lines


def cmd_auth(args: Any, paths: HubPaths, get: Get = http_get) -> int:
    reports = audit_registry(paths, args.names or None, get, args.timeout)
    if args.json:
        print(json.dumps([r.as_dict() for r in reports], indent=2))
    else:
        if not reports:
            print("no remote MCP servers in the registry")
        for r in reports:
            print("\n".join(render(r)))
    failed = any(r.status == FAIL for r in reports)
    return 1 if failed and args.strict else 0
