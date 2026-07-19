# SPDX-License-Identifier: Apache-2.0
"""Route template matching for contract_match edges."""

from __future__ import annotations

import re

_TEMPLATE_SEG = re.compile(r"^\{[^}]+\}$|^:[^/]+$|^<[^>]+>$")


def normalize_path(path: str) -> str:
    """Strip query/fragment, ensure leading slash, drop trailing slash (except /)."""
    p = path.strip()
    if not p:
        return ""
    if "?" in p:
        p = p.split("?", 1)[0]
    if "#" in p:
        p = p.split("#", 1)[0]
    if not p.startswith("/"):
        p = "/" + p
    if len(p) > 1 and p.endswith("/"):
        p = p.rstrip("/")
    return p


def paths_match(call_path: str, template: str) -> bool:
    """True when a literal call path matches an OpenAPI-style path template."""
    call = normalize_path(call_path)
    tmpl = normalize_path(template)
    if not call or not tmpl:
        return False
    c_segs = [s for s in call.split("/") if s != ""]
    t_segs = [s for s in tmpl.split("/") if s != ""]
    if len(c_segs) != len(t_segs):
        return False
    for c, t in zip(c_segs, t_segs, strict=True):
        if _TEMPLATE_SEG.match(t):
            if not c:
                return False
            continue
        if c != t:
            return False
    return True


def methods_compatible(call_method: str, provider_method: str) -> bool:
    """HTTP methods must agree when both are concrete; ``*`` wildcards either side."""
    a = (call_method or "*").strip().lower() or "*"
    b = (provider_method or "*").strip().lower() or "*"
    if a == "*" or b == "*":
        return True
    return a == b
