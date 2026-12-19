# SPDX-License-Identifier: Apache-2.0
"""stdio MCP server — context, blast/coupled, affected-tests, search/files tools."""

from __future__ import annotations

import os
import time
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.config import AppConfig
from workgraph.db import Database, Migrator
from workgraph.discovery.environments import EnvironmentStore
from workgraph.discovery.groups import RepoGroupStore
from workgraph.framework import resolve_data_dir
from workgraph.graph.affected_tests import build_affected_tests
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    build_blast_radius,
    build_coupled_repos,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore
from workgraph.log import get_logger
from workgraph.mcp.context import ContextError, ContextRequest, build_context
from workgraph.mcp.files import FilesRequest, build_files
from workgraph.mcp.refs import RefsRequest, build_refs
from workgraph.mcp.search import SearchRequest, build_search
from workgraph.platform import Platform, get_platform
from workgraph.stats import ToolCallLogStore
from workgraph.watch import load_watch_config

logger = get_logger(__name__)

# ADR-0033: literal markers `format_coupled_repos`/`_format_blast`
# (graph/blast_radius.py) and `_format_snippet_header` (mcp/merge.py) emit
# for a *real* cross-repo hop item line — deliberately distinct from the
# section headers/provenance banners those same functions always print
# (e.g. "## Coupled repos (source=edge_store)"), which contain the bare
# substring "source=edge_store" even when the section is empty. Checking
# for the bracket-prefixed item tag, not the bare "source=edge_store"
# substring, is what makes this a real per-call signal instead of a
# false positive on every call.
_CROSS_REPO_HIT_MARKERS = (
    "[cross_repo_edge source=edge_store",
    "[datasource_hop source=edge_store",
)


def _detect_cross_repo_hit(result: str) -> bool:
    return any(marker in result for marker in _CROSS_REPO_HIT_MARKERS)


def resolve_mcp_config_path(config_path: Path | None = None) -> Path | None:
    """Config path the MCP surface would load: explicit override, else the
    ``WORKGRAPH_CONFIG`` env var, else ``None`` (``load_watch_config`` then
    falls back to cwd ``.workgraph.toml`` or defaults). Mirrors
    ``create_mcp_server``'s own ``_cfg()`` exactly — pulled out to a public
    function so ``workgraph doctor`` (R17) can reuse the real resolution
    logic instead of reimplementing it and risking drift.
    """
    if config_path is not None:
        return config_path
    env_cfg = os.environ.get("WORKGRAPH_CONFIG")
    return Path(env_cfg) if env_cfg else None


def resolve_mcp_data_dir(
    config_path: Path | None = None,
    *,
    platform: Platform | None = None,
) -> tuple[AppConfig, Path | None, Path]:
    """Resolve ``(config, effective_config_path, data_dir)`` exactly as the
    MCP server's ``_open()`` does: config-file/env resolution, then the
    ``WORKGRAPH_DATA_DIR`` env override on top. Shared with ``workgraph
    doctor`` for the same reason as :func:`resolve_mcp_config_path`.

    ``platform`` defaults to :func:`get_platform` (production). Callers that
    already hold an injected :class:`Platform` (notably ``run_doctor``) must
    pass it through so the MCP surface resolves the same default ``data_dir``
    as CLI/daemon — otherwise an injected non-host OS produces a spurious
    split-brain (R23).
    """
    cfg = resolve_mcp_config_path(config_path)
    config = load_watch_config(cfg)
    data_dir = resolve_data_dir(config, platform or get_platform())
    env_data = os.environ.get("WORKGRAPH_DATA_DIR")
    if env_data:
        data_dir = Path(env_data).expanduser().resolve()
    return config, cfg, data_dir


def create_mcp_server(*, config_path: Path | None = None) -> FastMCP:
    """Build the FastMCP app with Phase 5-9 tools."""
    mcp = FastMCP(
        "workgraph",
        instructions=(
            "Cross-repo workgraph tools for a Phase 1 repo_group. "
            "Uses PluginHost query verbs (ADR-0024) over codegraph/graphify "
            "for ranked context/blast, plus in-process workgraph_search / "
            "workgraph_files / workgraph_refs for exhaustive pattern matches, "
            "glob-only file listing, and structural symbol references "
            "(source=local_scan). No embeddings "
            "or LLM ranking. Provenance: source=cli | source=edge_store | "
            "source=local_scan (VISION Principle 7 / ADR-0030)."
        ),
    )

    def _cfg() -> Path | None:
        return resolve_mcp_config_path(config_path)

    def _open() -> tuple[
        Database,
        RepoGroupStore,
        CrossRepoEdgeStore,
        DatasourceStore,
        EnvironmentStore,
    ]:
        _config, _cfg_path, data_dir = resolve_mcp_data_dir(config_path)
        db = Database(data_dir / "workgraph.sqlite3")
        Migrator(db).migrate()
        return (
            db,
            RepoGroupStore(db),
            CrossRepoEdgeStore(db),
            DatasourceStore(db),
            EnvironmentStore(db),
        )

    def _log_call(
        *,
        tool: str,
        started_at: float,
        group_name: str | None,
        ok: bool,
        result: str,
        cross_repo_aware: bool,
    ) -> None:
        """Best-effort ``tool_call_log`` write (ADR-0033) — never breaks the
        caller's response. Uses its own short-lived DB connection, entirely
        separate from whatever connection(s) the wrapped handler used, so a
        logging failure can never interfere with a handler's own generation-
        pinned ``db.read_transaction()`` semantics (ADR-0032).
        """
        try:
            config, _cfg_path, data_dir = resolve_mcp_data_dir(config_path)
            if not config.stats.enabled:
                return
            duration_ms = (time.monotonic() - started_at) * 1000
            log_db = Database(data_dir / "workgraph.sqlite3")
            try:
                Migrator(log_db).migrate()
                ToolCallLogStore(log_db).record(
                    tool=tool,
                    group_name=group_name,
                    duration_ms=duration_ms,
                    ok=ok,
                    response_bytes=len(result.encode("utf-8")),
                    cross_repo_hit=(
                        _detect_cross_repo_hit(result) if cross_repo_aware else None
                    ),
                    retention_days=config.stats.retention_days,
                )
            finally:
                log_db.close()
        except Exception:
            report.exception("mcp", "_log_call")
            logger.warning("tool_call_log write failed", exc_info=True)

    @mcp.tool()
    def workgraph_context(
        query: str,
        active_file: str | None = None,
        role: str | None = None,
    ) -> str:
        """Cross-repo context for the caller's repo_group (edge-aware merge).

        Resolves the Phase 1 group from ``active_file`` (or cwd / WORKGRAPH_GROUP).
        Fans out via PluginHost verbs to coupled members. Freshness stamps and
        ``source=cli`` / ``source=edge_store`` provenance on every snippet.
        Every hit carries ``role=`` (developer | release | deployed) of the
        checkout it came from; ``role`` keeps only hits from checkouts with
        that role (unregistered checkouts are developer checkouts).
        """
        started_at = time.monotonic()
        try:
            result = build_context(
                ContextRequest(
                    query=query,
                    active_file=active_file,
                    config_path=_cfg(),
                    role=role,
                )
            )
            ok = True
        except ContextError as exc:
            result = f"error: {exc}"
            ok = False
        _log_call(
            tool="workgraph_context",
            started_at=started_at,
            group_name=None,
            ok=ok,
            result=result,
            cross_repo_aware=True,
        )
        return result

    @mcp.tool()
    def workgraph_blast_radius(
        repo: str,
        symbol: str,
        group: str | None = None,
        role: str | None = None,
    ) -> str:
        """In-repo CodeGraph impact plus cross_repo_edges hops for ``repo``:``symbol``.

        Marks in-repo results ``source=cli`` and edge hops ``source=edge_store``.
        Every hop carries ``role=`` of its checkout; ``role`` (developer |
        release | deployed) keeps only hops into checkouts with that role.
        """
        started_at = time.monotonic()
        group_name = group or os.environ.get("WORKGRAPH_GROUP") or None
        db, groups, edges, datasources, environments = _open()
        try:
            # ADR-0032 "generation pinning" (mechanism a): pin every DB read
            # in this call to one point-in-time snapshot, so a concurrent
            # correlate_group publish mid-call cannot mix generations across
            # the group/edges reads inside build_blast_radius. datasources/
            # environments carry no generation column (Surface B), but
            # reading them inside the same block keeps the whole response
            # to one point-in-time view regardless.
            with db.read_transaction():
                result = build_blast_radius(
                    BlastRadiusRequest(
                        repo=repo,
                        symbol=symbol,
                        group_name=group_name,
                        config_path=_cfg(),
                        role=role,
                    ),
                    groups=groups,
                    edges_store=edges,
                    datasource_store=datasources,
                    environment_store=environments,
                )
            ok = True
        except (KeyError, ValueError, OSError) as exc:
            result = f"error: {exc}"
            ok = False
        finally:
            db.close()
        _log_call(
            tool="workgraph_blast_radius",
            started_at=started_at,
            group_name=group_name,
            ok=ok,
            result=result,
            cross_repo_aware=True,
        )
        return result

    @mcp.tool()
    def workgraph_coupled_repos(
        repo: str,
        group: str | None = None,
    ) -> str:
        """List repos coupled to ``repo`` via cross_repo_edges or a shared
        datasource (source=edge_store either way; ADR-0032 Surface B).
        """
        started_at = time.monotonic()
        group_name = group or os.environ.get("WORKGRAPH_GROUP") or None
        db, groups, edges, datasources, environments = _open()
        try:
            # ADR-0032 "generation pinning" (mechanism a): pin every DB read
            # in this call to one point-in-time snapshot, so a concurrent
            # correlate_group publish mid-call cannot mix generations across
            # the two cross_repo_edges reads inside build_coupled_repos.
            # datasources/environments carry no generation column, but
            # reading them inside the same block keeps the whole response
            # to one point-in-time view regardless (same reasoning as
            # workgraph_blast_radius).
            with db.read_transaction():
                result = build_coupled_repos(
                    repo=repo,
                    group_name=group_name,
                    groups=groups,
                    edges_store=edges,
                    datasource_store=datasources,
                    environment_store=environments,
                )
            ok = True
        except (KeyError, ValueError, OSError) as exc:
            result = f"error: {exc}"
            ok = False
        finally:
            db.close()
        _log_call(
            tool="workgraph_coupled_repos",
            started_at=started_at,
            group_name=group_name,
            ok=ok,
            result=result,
            cross_repo_aware=True,
        )
        return result

    @mcp.tool()
    def workgraph_affected_tests(
        repo: str,
        symbol: str,
        group: str | None = None,
    ) -> str:
        """Recommend in-repo tests affected by changing ``repo``:``symbol``.

        Uses CodeGraph ``impact`` (source=cli). Does not run tests.
        """
        started_at = time.monotonic()
        group_name = group or os.environ.get("WORKGRAPH_GROUP") or None
        db, groups, _edges, _datasources, _environments = _open()
        try:
            result = build_affected_tests(
                BlastRadiusRequest(
                    repo=repo,
                    symbol=symbol,
                    group_name=group_name,
                    config_path=_cfg(),
                ),
                groups=groups,
            )
            ok = True
        except (KeyError, ValueError, OSError) as exc:
            result = f"error: {exc}"
            ok = False
        finally:
            db.close()
        _log_call(
            tool="workgraph_affected_tests",
            started_at=started_at,
            group_name=group_name,
            ok=ok,
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_search(
        pattern: str,
        regex: bool = False,
        active_file: str | None = None,
        file_glob: str | None = None,
        repos: list[str] | None = None,
        max_matches_per_repo: int = 50,
        context_lines: int = 0,
        corpus: str = "repos",
    ) -> str:
        """Exhaustive, deterministic pattern search across the caller's repo_group.

        In-process walk (not PluginHost). Does not rank or budget-merge hits —
        returns line-numbered matches up to ``max_matches_per_repo`` with an
        explicit omitted count. Provenance: ``source=local_scan`` (ADR-0030).

        ``corpus="hub"`` searches the agent hub's own knowledge instead (skills,
        memory, guides, lessons and folders in ``~/.agents/search.json``): the
        best-matching sections by query words, each named by file and heading,
        at most ``max_matches_per_repo`` of them. A hit is a lead, not evidence.
        """
        started_at = time.monotonic()
        if corpus == "hub":
            from workgraph.agents import hub_search
            from workgraph.agents.context import HubPaths

            try:
                hits = hub_search.search(
                    HubPaths.default(), pattern, limit=max_matches_per_repo
                )
                result = hub_search.format_hits(pattern, hits)
                ok = True
            except ValueError as exc:
                result, ok = f"error: {exc}", False
            _log_call(
                tool="workgraph_search",
                started_at=started_at,
                group_name=None,
                ok=ok,
                result=result,
                cross_repo_aware=False,
            )
            return result
        if corpus != "repos":
            return f"error: corpus must be 'repos' or 'hub', got {corpus!r}"
        try:
            result = build_search(
                SearchRequest(
                    pattern=pattern,
                    regex=regex,
                    active_file=active_file,
                    file_glob=file_glob,
                    repos=tuple(repos) if repos else None,
                    max_matches_per_repo=max_matches_per_repo,
                    context_lines=context_lines,
                    config_path=_cfg(),
                )
            )
            ok = True
        except ContextError as exc:
            result = f"error: {exc}"
            ok = False
        _log_call(
            tool="workgraph_search",
            started_at=started_at,
            group_name=None,
            ok=ok,
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_files(
        file_glob: str,
        active_file: str | None = None,
        repos: list[str] | None = None,
        max_matches_per_repo: int = 50,
    ) -> str:
        """Bounded, deterministic file-glob listing across the caller's repo_group.

        Path/glob comparison only — no file content is read for matching (the
        file-listing complement to ``workgraph_search``'s content scan).
        Returns matched relative paths up to ``max_matches_per_repo`` with an
        explicit omitted count. Provenance: ``source=local_scan`` (ADR-0030).
        """
        started_at = time.monotonic()
        try:
            result = build_files(
                FilesRequest(
                    file_glob=file_glob,
                    active_file=active_file,
                    repos=tuple(repos) if repos else None,
                    max_matches_per_repo=max_matches_per_repo,
                    config_path=_cfg(),
                )
            )
            ok = True
        except ContextError as exc:
            result = f"error: {exc}"
            ok = False
        _log_call(
            tool="workgraph_files",
            started_at=started_at,
            group_name=None,
            ok=ok,
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_checkouts(
        repo: str | None = None,
        role: str | None = None,
    ) -> str:
        """Checkouts with a role (developer | release | deployed) and pinned ref.

        Ask this before reading code to answer "what runs in production?":
        a ``deployed`` checkout is pinned to the ref the developer recorded,
        with their evidence. ``drifted=true`` means its HEAD moved away from
        the pin. Checkouts not listed here are developer checkouts. ADR-0052.
        """
        import json as _json

        from workgraph.checkouts import CheckoutStore, describe

        started_at = time.monotonic()
        db, *_stores = _open()
        try:
            rows = [describe(c) for c in CheckoutStore(db).list(repo=repo, role=role)]
            result = (
                _json.dumps(rows, indent=2)
                if rows
                else "no checkouts with a role yet (all are developer checkouts); "
                "pin one with `workgraph worktree pin REPO NAME --ref TAG`"
            )
            ok = True
        finally:
            db.close()
        _log_call(
            tool="workgraph_checkouts",
            started_at=started_at,
            group_name=None,
            ok=ok,
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_refs(
        symbol: str,
        active_file: str | None = None,
        repos: list[str] | None = None,
        max_matches_per_repo: int = 50,
        role: str | None = None,
    ) -> str:
        """Exhaustive same-file/structural references to ``symbol`` across the group.

        Each repo section is headed ``### <repo> role=<role>``; ``role``
        (developer | release | deployed) scans only checkouts with that role.

        Reuses the same structural config scanner behind ``config_reference``
        edges (ADR-0035 Option (a)) — docker-compose ``services:``, GitHub
        Actions workflow ``uses:``, Kubernetes ``containers:``/``image:``, and
        the generic per-line config token scan. Whole-token, case-sensitive
        match; structured config files only (not source code, not prose); a
        repo named exactly ``symbol`` never matches inside its own files. Not
        a cross-file call-graph lookup — for that use CodeGraph/Graphify.
        Provenance: ``source=local_scan`` (ADR-0030).
        """
        started_at = time.monotonic()
        try:
            result = build_refs(
                RefsRequest(
                    symbol=symbol,
                    active_file=active_file,
                    repos=tuple(repos) if repos else None,
                    max_matches_per_repo=max_matches_per_repo,
                    config_path=_cfg(),
                    role=role,
                )
            )
            ok = True
        except ContextError as exc:
            result = f"error: {exc}"
            ok = False
        _log_call(
            tool="workgraph_refs",
            started_at=started_at,
            group_name=None,
            ok=ok,
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_worklog(
        project: str | None = None,
        everywhere: bool = False,
    ) -> str:
        """Open work items from the shared agent work log (read-only).

        Lets a client without a shell see what another agent left open: id,
        project, status, owner, title, next steps, gaps and last update.
        ``project`` defaults to the git repository name of the server's
        working directory; ``everywhere=true`` lists every project. Continue
        an item with ``workgraph agents work claim <id>``. Provenance:
        ``source=worklog`` (files under ``~/.agents/worklog``).
        """
        started_at = time.monotonic()
        result = build_worklog(project=project, everywhere=everywhere)
        _log_call(
            tool="workgraph_worklog",
            started_at=started_at,
            group_name=None,
            ok=not result.startswith("error:"),
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_delegate(
        kind: str,
        text: str,
        sources: str = "",
        labels: list[str] | None = None,
        fields: list[str] | None = None,
        instruction: str = "",
    ) -> str:
        """Hand a simple task to a free local model on this machine.

        Use it for work that does not need you: ``summarise``, ``classify``
        (give ``labels``), ``commit-msg`` (text = a diff), ``extract`` (give
        ``fields``; returns JSON), ``rewrite`` (plain English), ``explain``
        (code or a log) and ``draft``. The answer is a ``local-draft``: ids,
        paths, versions and numbers not found in ``text`` + ``sources`` are
        marked with a warning sign, so read it before you use it. If no local
        model fits (none installed, battery rule, disabled kind) it says so;
        then do the task yourself. Data never leaves 127.0.0.1.
        Provenance: ``source=local-model`` (a loopback runtime via workgraph, ADR-0061).
        """
        started_at = time.monotonic()
        result = build_delegate(
            kind, text, sources=sources, labels=labels, fields=fields,
            instruction=instruction,
        )  # fmt: skip
        _log_call(
            tool="workgraph_delegate",
            started_at=started_at,
            group_name=None,
            ok=not result.startswith("error:"),
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_local_models() -> str:
        """Local models you can delegate to, and the model each task kind uses.

        Read-only: runtime version, power state, installed models with
        capabilities and licence, and the route per kind (summarise, classify,
        commit-msg, extract, rewrite, explain, draft, embed, autocomplete,
        vision). Call it once before delegating with ``workgraph_delegate``.
        Provenance: ``source=local-model``.
        """
        started_at = time.monotonic()
        result = build_local_models()
        _log_call(
            tool="workgraph_local_models",
            started_at=started_at,
            group_name=None,
            ok=not result.startswith("error:"),
            result=result,
            cross_repo_aware=False,
        )
        return result

    @mcp.tool()
    def workgraph_site_explore(
        query: str, host: str = "", k: int = 8, goal: str = ""
    ) -> str:
        """Search the websites you bookmarked, indexed on this Mac like repos.

        Returns the best passages (page title, URL, kind such as course,
        lesson, cheatsheet, interview or problem, level, the course it
        belongs to and the next lesson). Use it to ground study answers in
        your own sites; ``host`` limits it to one site. ``goal`` keeps only
        pages relevant to that learning goal (``*`` = any of your goals) and
        adds how completely your sites cover it. Read-only.
        Provenance: ``source=site-index``.
        """
        started_at = time.monotonic()
        result = build_site_explore(query, host=host, k=k, goal=goal)
        _log_call(
            tool="workgraph_site_explore",
            started_at=started_at,
            group_name=None,
            ok=not result.startswith("error:"),
            result=result,
            cross_repo_aware=False,
        )
        return result

    return mcp


def build_site_explore(
    query: str,
    *,
    host: str = "",
    k: int = 8,
    goal: str = "",
    paths: HubPaths | None = None,
) -> str:
    """Render ``workgraph_site_explore``: one block per passage."""
    import sqlite3

    from workgraph.agents.study import siteindex_query

    paths = paths or HubPaths.default()
    k = max(1, min(k, 25))
    cover = ""
    if not goal:
        goal = "*" if _goal_only(paths) else ""
    try:
        rows = siteindex_query.explore(paths, query, host, k * (4 if goal else 1))
        if goal:
            from workgraph.agents.study import siteindex_coverage as cov

            rows = cov.rank(paths, rows, goal)[:k]
            cover = _goal_cover(paths, goal, host)
    except (OSError, ValueError, sqlite3.Error) as exc:
        return f"error: {exc}"
    if not rows:
        return (
            "workgraph_site_explore source=site-index\nno match in your websites\n"
            + cover
        )
    out = [f"workgraph_site_explore source=site-index matches={len(rows)}"]
    if cover:
        out.append(cover.rstrip("\n"))
    for r in rows:
        score = f" goal={r['goal_score']}" if "goal_score" in r else ""
        out.append(
            f"## {r['title'] or r['url']} [{r['kind']}, {r['tier']}]{score} {r['url']}"
        )
        if r.get("in"):
            out.append(f"in: {r['in']['title']} {r['in']['url']}")
        if r.get("next"):
            out.append(f"next: {r['next']['title']} {r['next']['url']}")
        out.append(str(r["snip"]))
    return "\n".join(out) + "\n"


def _goal_only(paths: HubPaths) -> bool:
    """The study config's ``goal_only``: search shows only goal pages."""
    from workgraph.agents.study import config as cfgmod

    try:
        return bool(cfgmod.load(paths).goal_only)
    except (OSError, ValueError):
        return False


def _goal_cover(paths: HubPaths, goal: str, host: str) -> str:
    """One line per goal: topics covered and per-site recall."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import siteindex_coverage as cov
    from workgraph.agents.study import siteindex_frontier as frontier

    goals = [
        g
        for g in frontier.for_run(paths, cfgmod.load(paths))
        if goal == "*" or g.name == goal
    ]
    if not goals:
        return f"goal {goal!r}: no such goal (study site goal)\n"
    got = cov.coverage(paths, goals, host)
    lines = [
        f"goal {g['name']}: {g['covered']}/{g['of']} topics covered"
        for g in got["goals"]
    ]
    for h, s in got["sites"].items():
        if s["recall"] is not None:
            lines.append(
                f"recall {h}: {s['recall']:.0%} ({s['relevant_unread']} unread)"
            )
    return "\n".join(lines) + "\n"


def build_delegate(
    kind: str,
    text: str,
    *,
    sources: str = "",
    labels: list[str] | None = None,
    fields: list[str] | None = None,
    instruction: str = "",
    paths: HubPaths | None = None,
) -> str:
    """Render ``workgraph_delegate``: a provenance banner, then the draft."""
    from workgraph.agents.localmodels.delegate import run
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    try:
        r = run(
            paths or HubPaths.default(), kind, text, sources=sources,
            labels=labels, fields=fields, instruction=instruction,
        )  # fmt: skip
    except (ModelRuntimeError, ValueError, OSError) as exc:
        return f"error: {exc}"
    banner = (
        f"workgraph_delegate kind={kind} model={r.model or '-'} source=local-model "
        f"label={r.label} unverified={len(r.unverified)}"
    )
    return f"{banner}\n{r.render()}"


def build_local_models(paths: HubPaths | None = None) -> str:
    import json as _json

    from workgraph.agents.localmodels import manage
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    hub = paths or HubPaths.default()
    try:
        st = manage.status(hub, make_runtime(hub))
    except (ModelRuntimeError, ValueError, OSError) as exc:
        return f"error: {exc}"
    return f"workgraph_local_models source=local-model\n{_json.dumps(st, indent=2)}\n"


def build_worklog(
    *,
    project: str | None = None,
    everywhere: bool = False,
    paths: HubPaths | None = None,
    cwd: Path | None = None,
) -> str:
    """Render ``workgraph_worklog``: a provenance banner, then JSON items.

    Read-only: it never claims, renders ``OPEN.md`` or creates folders.
    """
    import json as _json

    from workgraph.agents.worklog import (
        open_item_summaries,
        project_name,
        worklog_root,
    )

    hub = paths or HubPaths.default()
    try:
        scope = (
            None
            if everywhere and not project
            else project_name(cwd or Path.cwd(), project)
        )
        items = open_item_summaries(hub, scope, everywhere=scope is None)
    except (OSError, ValueError) as exc:
        return f"error: {exc}"
    banner = (
        f"workgraph_worklog project={scope or '*'} source=worklog "
        f"root={worklog_root(hub)} open_items={len(items)}"
    )
    if not items:
        where = "any project" if scope is None else f"project {scope}"
        return f"{banner}\n(no open work items in {where})\n"
    return f"{banner}\n{_json.dumps(items, indent=2)}\n"


def run_stdio(*, config_path: Path | None = None) -> None:
    """Run the MCP server on stdio (Cursor / Claude Code transport)."""
    from workgraph import featurelog

    featurelog.serving()  # its client ends it (often SIGKILL): not a stall
    create_mcp_server(config_path=config_path).run(transport="stdio")
