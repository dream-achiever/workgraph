# SPDX-License-Identifier: Apache-2.0
"""Manifest parsers for shared_dependency edges (structured files only)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from workgraph.graph.models import DeclaredDependency

# Mirror config_refs._SKIP_DIR_NAMES (local duplicate; keep in sync by eye).
_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        "target",
        "node_modules",
        "graphify-out",
        ".codegraph",
        ".venv",
        "dist",
        "build",
        "__pycache__",
    }
)

_TF_PROVIDER_NAME = re.compile(r"([A-Za-z0-9_-]+)\s*=\s*\{")
_TF_SOURCE = re.compile(r'source\s*=\s*"([^"]+)"')
_TF_VERSION = re.compile(r'version\s*=\s*"([^"]+)"')


def parse_repo_dependencies(repo_path: Path) -> list[DeclaredDependency]:
    """Parse all recognized manifests under ``repo_path`` (non-recursive nest).

    Fixed-filename parsers only look at the repo root. Terraform
    ``required_providers`` is the exception: it walks ``*.tf`` anywhere under
    the tree (Terraform has no single manifest filename).
    """
    root = repo_path.resolve()
    found: list[DeclaredDependency] = []
    for name, parser in (
        ("pom.xml", parse_pom_xml),
        ("package.json", parse_package_json),
        ("pyproject.toml", parse_pyproject_toml),
        ("go.mod", parse_go_mod),
        ("Cargo.toml", parse_cargo_toml),
    ):
        path = root / name
        if path.is_file():
            found.extend(parser(path))
    found.extend(find_terraform_provider_dependencies(root))
    return found


def parse_pom_xml(path: Path) -> list[DeclaredDependency]:
    """Extract parent + dependency coordinates from a Maven ``pom.xml``."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    text_nc = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    props = _pom_properties(text_nc)
    rel = path.name
    out: list[DeclaredDependency] = []

    parent = re.search(
        r"<parent>\s*"
        r"<groupId>([^<]+)</groupId>\s*"
        r"<artifactId>([^<]+)</artifactId>\s*"
        r"<version>([^<]+)</version>",
        text_nc,
        re.DOTALL,
    )
    if parent:
        g, a, v = (
            parent.group(1).strip(),
            parent.group(2).strip(),
            _resolve_pom_version(parent.group(3).strip(), props),
        )
        out.append(
            DeclaredDependency(
                coordinate=f"{g}:{a}",
                version=v,
                manifest_path=rel,
                kind="parent",
            )
        )

    for m in re.finditer(
        r"<dependency>\s*"
        r"<groupId>([^<]+)</groupId>\s*"
        r"<artifactId>([^<]+)</artifactId>"
        r"(?:\s*<version>([^<]+)</version>)?",
        text_nc,
        re.DOTALL,
    ):
        g, a = m.group(1).strip(), m.group(2).strip()
        raw_v = m.group(3).strip() if m.group(3) else None
        version = _resolve_pom_version(raw_v, props) if raw_v else "(managed)"
        block = m.group(0)
        kind = "dependency"
        if "<scope>import</scope>" in block and "<type>pom</type>" in block:
            kind = "bom-import"
        out.append(
            DeclaredDependency(
                coordinate=f"{g}:{a}",
                version=version,
                manifest_path=rel,
                kind=kind,
            )
        )
    # Last declaration wins per coordinate (matches typical Maven override).
    by_coord: dict[str, DeclaredDependency] = {}
    for dep in out:
        by_coord[dep.coordinate] = dep
    return list(by_coord.values())


def parse_package_json(path: Path) -> list[DeclaredDependency]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    out: list[DeclaredDependency] = []
    for section in (
        "dependencies",
        "devDependencies",
        "peerDependencies",
        "optionalDependencies",
    ):
        block = data.get(section)
        if not isinstance(block, dict):
            continue
        for name, ver in block.items():
            if not isinstance(name, str):
                continue
            version = str(ver).strip() if ver is not None else "(unspecified)"
            out.append(
                DeclaredDependency(
                    coordinate=name,
                    version=version,
                    manifest_path=path.name,
                    kind=section,
                )
            )
    return out


def parse_pyproject_toml(path: Path) -> list[DeclaredDependency]:
    try:
        raw = path.read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    out: list[DeclaredDependency] = []
    project = data.get("project")
    if isinstance(project, dict):
        deps = project.get("dependencies")
        if isinstance(deps, list):
            for item in deps:
                if isinstance(item, str):
                    coord, ver = _split_pep508(item)
                    out.append(
                        DeclaredDependency(
                            coordinate=coord,
                            version=ver,
                            manifest_path=path.name,
                            kind="project.dependencies",
                        )
                    )
        opt = project.get("optional-dependencies")
        if isinstance(opt, dict):
            for group, items in opt.items():
                if not isinstance(items, list):
                    continue
                for item in items:
                    if isinstance(item, str):
                        coord, ver = _split_pep508(item)
                        out.append(
                            DeclaredDependency(
                                coordinate=coord,
                                version=ver,
                                manifest_path=path.name,
                                kind=f"optional:{group}",
                            )
                        )
    # Poetry
    tool = data.get("tool")
    if isinstance(tool, dict):
        poetry = tool.get("poetry")
        if isinstance(poetry, dict):
            for section in ("dependencies", "dev-dependencies"):
                block = poetry.get(section)
                if not isinstance(block, dict):
                    continue
                for name, spec in block.items():
                    if name == "python":
                        continue
                    ver = _poetry_version(spec)
                    out.append(
                        DeclaredDependency(
                            coordinate=str(name),
                            version=ver,
                            manifest_path=path.name,
                            kind=f"poetry.{section}",
                        )
                    )
    return out


def parse_go_mod(path: Path) -> list[DeclaredDependency]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[DeclaredDependency] = []
    in_require = False
    for line in lines:
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        if s.startswith("require ("):
            in_require = True
            continue
        if in_require and s == ")":
            in_require = False
            continue
        if s.startswith("require ") and not s.startswith("require ("):
            parts = s.split()
            if len(parts) >= 3:
                out.append(
                    DeclaredDependency(
                        coordinate=parts[1],
                        version=parts[2],
                        manifest_path=path.name,
                        kind="require",
                    )
                )
            continue
        if in_require:
            parts = s.split()
            if len(parts) >= 2:
                out.append(
                    DeclaredDependency(
                        coordinate=parts[0],
                        version=parts[1],
                        manifest_path=path.name,
                        kind="require",
                    )
                )
    return out


def parse_cargo_toml(path: Path) -> list[DeclaredDependency]:
    """Extract crate deps from root ``Cargo.toml`` dependency tables."""
    try:
        raw = path.read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    out: list[DeclaredDependency] = []
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        block = data.get(section)
        if not isinstance(block, dict):
            continue
        for name, spec in block.items():
            if not isinstance(name, str):
                continue
            out.append(
                DeclaredDependency(
                    coordinate=name,
                    version=_cargo_version(spec),
                    manifest_path=path.name,
                    kind=section,
                )
            )
    return out


def find_terraform_provider_dependencies(repo_path: Path) -> list[DeclaredDependency]:
    """Walk ``*.tf`` for ``required_providers`` blocks (not ``module`` sources)."""
    root = repo_path.resolve()
    out: list[DeclaredDependency] = []
    for path in root.rglob("*.tf"):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIR_NAMES for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        out.extend(_parse_tf_required_providers(text, rel))
    return out


def _extract_braced_block(text: str, search_from: int) -> tuple[str, int] | None:
    """Return (content, end_index) for the first ``{...}`` at/after search_from.

    ``end_index`` is the index just past the closing ``}``. Nested braces are
    matched. Returns ``None`` if no complete block is found.
    """
    brace_start = text.find("{", search_from)
    if brace_start == -1:
        return None
    depth = 0
    for i in range(brace_start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[brace_start + 1 : i], i + 1
    return None


def _parse_tf_required_providers(
    text: str, manifest_path: str
) -> list[DeclaredDependency]:
    out: list[DeclaredDependency] = []
    search_from = 0
    while True:
        idx = text.find("required_providers", search_from)
        if idx == -1:
            break
        block = _extract_braced_block(text, idx)
        if block is None:
            break
        body, end = block
        out.extend(_parse_tf_provider_entries(body, manifest_path))
        search_from = end
    return out


def _parse_tf_provider_entries(
    body: str, manifest_path: str
) -> list[DeclaredDependency]:
    out: list[DeclaredDependency] = []
    pos = 0
    while True:
        m = _TF_PROVIDER_NAME.search(body, pos)
        if m is None:
            break
        name_end = m.end() - 1  # index of '{'
        sub = _extract_braced_block(body, name_end)
        if sub is None:
            break
        sub_body, sub_end = sub
        source_m = _TF_SOURCE.search(sub_body)
        if source_m is None:
            pos = sub_end
            continue
        version_m = _TF_VERSION.search(sub_body)
        version = version_m.group(1) if version_m else "(unspecified)"
        out.append(
            DeclaredDependency(
                coordinate=source_m.group(1),
                version=version,
                manifest_path=manifest_path,
                kind="required_providers",
            )
        )
        pos = sub_end
    return out


def shared_dependency_pairs(
    by_repo: dict[str, list[DeclaredDependency]],
) -> list[tuple[str, str, DeclaredDependency, DeclaredDependency]]:
    """Return (repo_a, repo_b, dep_a, dep_b) for every shared coordinate.

    ``repo_a`` / ``repo_b`` are sorted lexicographically for stable edge direction.
    """
    coords: dict[str, dict[str, DeclaredDependency]] = {}
    for repo, deps in by_repo.items():
        for dep in deps:
            coords.setdefault(dep.coordinate, {})[repo] = dep
    pairs: list[tuple[str, str, DeclaredDependency, DeclaredDependency]] = []
    for _coord, owners in coords.items():
        names = sorted(owners)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                pairs.append((a, b, owners[a], owners[b]))
    return pairs


def _pom_properties(text_nc: str) -> dict[str, str]:
    prop_map: dict[str, str] = {}
    block = re.search(r"<properties>(.*?)</properties>", text_nc, re.DOTALL)
    if block:
        prop_map.update(
            {
                k: v.strip()
                for k, v in re.findall(
                    r"<([a-zA-Z0-9_.-]+)>([^<]*)</\1>", block.group(1)
                )
            }
        )
    # Multi-pass resolve nested ${...} inside property values.
    for _ in range(8):
        changed = False
        for key, val in list(prop_map.items()):
            new = _resolve_pom_version(val, prop_map)
            if new != val:
                prop_map[key] = new
                changed = True
        if not changed:
            break
    return prop_map


def _resolve_pom_version(raw: str, props: dict[str, str]) -> str:
    value = raw.strip()
    for _ in range(8):
        m = re.fullmatch(r"\$\{([^}]+)\}", value)
        if not m:
            break
        key = m.group(1)
        if key not in props:
            return value
        value = props[key].strip()
    return value


def _split_pep508(req: str) -> tuple[str, str]:
    s = req.strip()
    # name[extra]>=1.0
    m = re.match(r"^([A-Za-z0-9_.-]+)", s)
    name = m.group(1) if m else s
    rest = s[len(name) :].lstrip()
    if rest.startswith("["):
        end = rest.find("]")
        if end >= 0:
            rest = rest[end + 1 :].lstrip()
    version = rest if rest else "(unspecified)"
    return name, version


def _poetry_version(spec: object) -> str:
    if isinstance(spec, str):
        return spec
    if isinstance(spec, dict):
        ver = spec.get("version")
        if isinstance(ver, str):
            return ver
        return json.dumps(spec, sort_keys=True)
    return str(spec)


def _cargo_version(spec: object) -> str:
    """Cargo dep version: string, table ``version``, else ``(unspecified)``.

    Same dict-handling shape as :func:`_poetry_version`, but path/git-only
    tables (no ``version`` key) use ``(unspecified)`` rather than a JSON dump
    — there is no crates.io coordinate to compare across repos.
    """
    if isinstance(spec, str):
        return spec
    if isinstance(spec, dict):
        ver = spec.get("version")
        if isinstance(ver, str):
            return ver
        return "(unspecified)"
    return str(spec)
