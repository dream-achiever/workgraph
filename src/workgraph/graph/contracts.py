# SPDX-License-Identifier: Apache-2.0
"""Cross-repo contract_match correlation (OpenAPI x CodeGraph call sites)."""

from __future__ import annotations

from pathlib import Path

from workgraph.graph.codegraph_routes import (
    CallSiteRoute,
    CodeGraphRouteClient,
)
from workgraph.graph.models import (
    CONTRACT_MATCH_CONFIDENCE,
    EDGE_TYPE_CONTRACT_MATCH,
)
from workgraph.graph.openapi_paths import OpenApiRoute, extract_openapi_routes
from workgraph.graph.route_match import methods_compatible, paths_match
from workgraph.log import get_logger

logger = get_logger(__name__)


def collect_provider_routes(
    member_paths: dict[str, Path],
    client: CodeGraphRouteClient | None = None,
) -> tuple[dict[str, list[OpenApiRoute]], list[str]]:
    """OpenAPI/Swagger routes per repo name, merged with CodeGraph-discovered
    ``@RestController`` routes when ``client`` is available (R39) — isolates
    per-repo failures for both sources.

    Unlike :func:`collect_call_sites`, a ``None`` client is **not** an error
    state here: OpenAPI/Swagger scanning never needed CodeGraph and always
    runs; ``client=None`` (CodeGraph unavailable, or the caller explicitly
    passed ``codegraph_client=False``) means "OpenAPI-only," a normal mode,
    not a degraded one — no per-repo error is appended, matching every
    existing ``codegraph_client=False`` caller's expectation of zero
    provider-side error noise.
    """
    out: dict[str, list[OpenApiRoute]] = {}
    errors: list[str] = []
    for name, path in member_paths.items():
        try:
            out[name] = extract_openapi_routes(path)
        except Exception as exc:
            errors.append(
                f"{name}: openapi extract failed: {type(exc).__name__}: {exc}"
            )
            logger.exception("openapi extract failed repo=%s", name)
            out[name] = []
    if client is None:
        return out, errors
    for name, path in member_paths.items():
        try:
            discovered = client.discover_provider_routes(path)
        except FileNotFoundError as exc:
            errors.append(f"{name}: {exc}")
            continue
        except Exception as exc:
            errors.append(
                f"{name}: provider route discovery failed: "
                f"{type(exc).__name__}: {exc}"
            )
            logger.exception("provider route discovery failed repo=%s", name)
            continue
        out[name] = out[name] + discovered
    return out, errors


def collect_call_sites(
    member_paths: dict[str, Path],
    client: CodeGraphRouteClient | None,
) -> tuple[dict[str, list[CallSiteRoute]], list[str]]:
    """CodeGraph call sites per repo; returns (sites, errors)."""
    errors: list[str] = []
    out: dict[str, list[CallSiteRoute]] = {}
    if client is None:
        for name in member_paths:
            out[name] = []
            errors.append(f"{name}: codegraph unavailable; skipped call sites")
        return out, errors
    for name, path in member_paths.items():
        try:
            out[name] = client.discover_call_sites(path)
        except FileNotFoundError as exc:
            errors.append(f"{name}: {exc}")
            out[name] = []
        except Exception as exc:
            errors.append(
                f"{name}: call-site discovery failed: {type(exc).__name__}: {exc}"
            )
            logger.exception("call-site discovery failed repo=%s", name)
            out[name] = []
    return out, errors


def match_contracts(
    *,
    call_sites: dict[str, list[CallSiteRoute]],
    providers: dict[str, list[OpenApiRoute]],
    member_keys: dict[str, str],
) -> list[tuple[str, str, str, str, str, float, dict[str, object]]]:
    """Build ``contract_match`` edge tuples (consumer → provider)."""
    rows: list[tuple[str, str, str, str, str, float, dict[str, object]]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for src_name, sites in call_sites.items():
        if src_name not in member_keys:
            continue
        for site in sites:
            for dst_name, routes in providers.items():
                if dst_name == src_name:
                    continue
                if dst_name not in member_keys:
                    continue
                for route in routes:
                    if not methods_compatible(site.method, route.method):
                        continue
                    if not paths_match(site.path, route.path_template):
                        continue
                    src_ref = (
                        f"{site.file_path}:{site.line}:"
                        f"{site.method} {site.path}"
                    )
                    dst_ref = (
                        f"{route.file_path}:{route.line}:"
                        f"{route.method.upper()} {route.path_template}"
                    )
                    dedupe = (src_name, src_ref, dst_name, dst_ref)
                    if dedupe in seen:
                        continue
                    seen.add(dedupe)
                    rows.append(
                        (
                            EDGE_TYPE_CONTRACT_MATCH,
                            member_keys[src_name],
                            src_ref,
                            member_keys[dst_name],
                            dst_ref,
                            CONTRACT_MATCH_CONFIDENCE,
                            {
                                "src_repo": src_name,
                                "dst_repo": dst_name,
                                "call_method": site.method,
                                "call_path": site.path,
                                "call_symbol": site.symbol,
                                "call_callers": list(site.callers),
                                "provider_method": route.method,
                                "provider_path": route.path_template,
                                "provider_file": route.file_path,
                                "provider_line": route.line,
                                "confidence_reason": (
                                    "segment-aware path template match "
                                    f"(confidence={CONTRACT_MATCH_CONFIDENCE})"
                                ),
                            },
                        )
                    )
    return rows
