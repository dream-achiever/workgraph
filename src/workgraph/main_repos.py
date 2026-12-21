# SPDX-License-Identifier: Apache-2.0
"""The `workgraph repos` and `worktree` commands: repo health, environments,
worktree checks and pins

Split out of :mod:`workgraph.__main__` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``__main__.X`` reaches this code too."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Any, cast

from workgraph.db import Database, Migrator
from workgraph.discovery import (
    EnvironmentStore,
    RepoStatus,
    accept_environment_suggestion,
    accept_suggestion,
    find_environment_suggestion,
    find_suggestion,
    repo_key_for_path,
)


def _cmd_repos_health(args: argparse.Namespace) -> int:
    """``workgraph repos health`` (ADR-0051). Read-only."""
    import json as _json

    from workgraph.discovery.models import RepoStatus
    from workgraph.discovery.store import RepoStore
    from workgraph.index_health import missing_extractors, repo_health
    from workgraph.jobs.failures import load_failure_groups

    config, _config_path = _base().load_daemon_cli_config(
        args.config, platform=_base().get_platform()
    )
    db_path = (
        _base().resolve_data_dir(config, _base().get_platform()) / "workgraph.sqlite3"
    )
    failures: dict[str, str] = {}
    paths: list[Path] = [p.expanduser().resolve() for p in args.paths]
    if db_path.is_file():
        db = Database(db_path)
        try:
            if not paths:
                paths = [
                    r.path for r in RepoStore(db).list_repos(status=RepoStatus.ACTIVE)
                ]
            for group in load_failure_groups(db):
                if group.repo_path and group.repo_path not in failures:
                    failures[group.repo_path] = f"{group.cause} ({group.count}x)"
        finally:
            db.close()
    if not paths:
        print("no repos: pass paths, or let the daemon discover some first")
        return 0
    missing = missing_extractors()
    rows = [
        repo_health(
            p,
            missing=missing,
            last_failure=failures.get(str(p), ""),
            probe=not args.fast,
        )
        for p in paths
        if p.is_dir()
    ]
    if args.json:
        print(
            _json.dumps(
                [
                    {
                        "path": str(r.path),
                        "codegraph": r.codegraph,
                        "stale": r.stale,
                        "freshness": r.freshness,
                        "graph_nodes": r.graph_nodes,
                        "graph_bytes": r.graph_bytes,
                        "last_failure": r.last_failure,
                        "problems": r.problems,
                        "notes": r.notes,
                    }
                    for r in rows
                ],
                indent=2,
            )
        )
        return 0
    healthy = 0
    noted = 0
    for r in rows:
        healthy += not r.problems
        noted += bool(r.notes)
        if not r.problems:
            continue
        print(f"{r.path}")
        for problem in r.problems:
            print(f"  - {problem}")
        for note in r.notes:
            print(f"  note: {note}")
    print(f"{healthy}/{len(rows)} repo(s) healthy")
    if noted:
        print(f"{noted} repo(s) with notes (see --json)")
    return 0


def _cmd_worktree(args: argparse.Namespace) -> int:
    """``workgraph worktree pin|list|role`` (ADR-0052)."""
    import json as _json

    from workgraph.checkouts import CheckoutStore, describe, pin_worktree

    config, _config_path = _base().load_daemon_cli_config(
        args.config, platform=_base().get_platform()
    )
    db = Database(
        _base().resolve_data_dir(config, _base().get_platform()) / "workgraph.sqlite3"
    )
    Migrator(db).migrate()
    store = CheckoutStore(db)
    try:
        if args.worktree_command == "pin" and args.check_newer:
            return cast(int, _base()._cmd_worktree_check_newer(args, store))
        if args.worktree_command == "pin" and (
            args.apply or args.proof_command or args.incident or args.work_item
        ):
            raise ValueError(
                "--apply, --proof-command, --incident and --work-item "
                "need --check-newer"
            )
        if args.worktree_command == "pin" and args.from_file is not None:
            return cast(int, _base()._cmd_worktree_pin_from(args, store))
        if args.worktree_command == "pin":
            if args.repo is None or args.name is None or not args.ref:
                raise ValueError("give REPO NAME --ref REF, or --from FILE")
            checkout, action = pin_worktree(
                store,
                args.repo,
                args.name,
                args.ref,
                path=args.path,
                role=args.role,
                evidence=args.evidence,
                fetch=args.fetch,
            )
            print(
                f"{action} {checkout.path} at {args.ref} "
                f"({(checkout.pinned_sha or '')[:12]}), role={checkout.role}"
            )
            print(
                "the daemon indexes it on discovery; check: workgraph repos health "
                f"{checkout.path}"
            )
            return 0
        if args.worktree_command == "role":
            path = args.path.expanduser().resolve()
            existing = store.get(path)
            store.upsert(
                path,
                repo_path=existing.repo_path if existing else path,
                name=existing.name if existing else path.name,
                role=args.role,
                ref=existing.ref if existing else None,
                pinned_sha=existing.pinned_sha if existing else None,
                evidence=existing.evidence if existing else None,
            )
            print(f"{path}: role={args.role}")
            return 0
        rows = [describe(c) for c in store.list(repo=args.repo, role=args.role)]
        if args.json:
            print(_json.dumps(rows, indent=2))
            return 0
        if not rows:
            print("no checkouts with a role (every checkout is a developer checkout)")
        for r in rows:
            state = (
                "missing"
                if not r["present"]
                else (
                    "DRIFTED"
                    if r["drifted"]
                    else "at pin" if r["drifted"] is False else "-"
                )
            )
            print(
                f"{r['role']:9} {r['path']}  ref={r['ref'] or '-'} "
                f"{(r['pinned_sha'] or '')[:12]} [{state}] codegraph={r['codegraph']}"
            )
            if r["evidence"]:
                print(f"          evidence: {r['evidence']}")
        return 0
    except ValueError as exc:
        print(f"worktree {args.worktree_command}: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def _cmd_worktree_check_newer(args: argparse.Namespace, store: object) -> int:
    """``worktree pin --check-newer``: newer-tag candidates, proofs, rollback."""
    import json as _json
    import shlex

    from workgraph.agents.context import HubPaths
    from workgraph.checkouts import CheckoutStore
    from workgraph.drift import apply_proven, check_checkout, record_drift

    assert isinstance(store, CheckoutStore)
    if args.ref or args.from_file is not None:
        raise ValueError("--check-newer takes no --ref or --from")
    repo_filter = str(args.repo) if args.repo is not None else None
    pins = [c for c in store.list(repo=repo_filter) if c.ref and c.pinned_sha]
    if args.name:
        pins = [c for c in pins if c.name == args.name]
    proof = shlex.split(args.proof_command) if args.proof_command else None
    results = []
    for checkout in pins:
        result = check_checkout(
            checkout,
            fetch=not args.no_fetch,
            proof_argv=proof,
            incident=args.incident,
        )
        if args.apply and not result["skipped"]:
            outcome = apply_proven(store, checkout, result)
            moved = store.get(checkout.path)
            if outcome["action"] == "moved" and moved is not None:
                # Drift is now measured from the new pin (local tags, no fetch).
                result = check_checkout(moved, fetch=False, incident=args.incident)
            result["apply"] = outcome
        results.append(result)
    hub = HubPaths.default()
    new = record_drift(hub.agents_dir, results)
    if args.work_item and new:
        from workgraph.agents.worklog import safe_project, start_item

        for r in new:
            item = start_item(
                hub,
                f"Pinned ref drift: {r['name']} at {r['ref']}",
                safe_project(Path(r["repo"]).name),
                next_steps=[
                    "prove a candidate with your own command, then: workgraph "
                    f"worktree pin {r['repo']} {r['name']} --check-newer "
                    "--proof-command ... --apply"
                ],
                gaps=[
                    c["tag"] + " (candidate, not proven)" for c in r["candidates"][:10]
                ],
                title_trim=True,
            )
            r["work_item"] = item["id"]
    if args.json:
        print(_json.dumps(results, indent=2))
        return 0
    if not pins:
        print("no pinned checkouts (workgraph worktree pin REPO NAME --ref TAG)")
    for r in results:
        print(f"{r['path']}  pinned at {r['ref']} ({(r['pinned_sha'] or '')[:12]})")
        if r["evidence"]:
            print(f"  pin evidence: {r['evidence']}")
        if r["skipped"]:
            print(f"  skipped: {r['skipped']}")
            continue
        if r["fetch_error"]:
            print(f"  git fetch failed (local tags only): {r['fetch_error']}")
        if not r["candidates"]:
            print(f"  no newer tag in series {r['series']}")
        for c in r["candidates"]:
            print(f"  candidate {c['tag']} ({(c['sha'] or '')[:12]}): not proven")
        for p in r["proofs"]:
            mark = "PROVEN" if p["proven"] else "not proven"
            why = f" ({p['reason']})" if p["reason"] else ""
            print(f"  proof {p['tag']} [{p['relation']}] {mark}{why}: {p['evidence']}")
        for e in r["proof_errors"]:
            print(f"  proof command failed: {e}")
        if r["rollback"]:
            print(
                f"  ROLLBACK: proven {r['rollback']['tag']} is older than the pin "
                f"{r['ref']}"
            )
        if r["recovery"]:
            print(
                f"  recovery candidates after {args.incident}: "
                + ", ".join(r["recovery"])
            )
        if "apply" in r:
            a = r["apply"]
            print(f"  apply: {a['action']} {a.get('tag', '')} {a.get('reason', '')}")
        if "work_item" in r:
            print(f"  work item {r['work_item']}")
    if new:
        print(f"{len(new)} pin(s) with new drift; listed in the hub review")
    return 0


def _cmd_worktree_pin_from(args: argparse.Namespace, store: object) -> int:
    """``worktree pin --from FILE``: pin each line, report each, keep going."""
    from workgraph.checkouts import CheckoutStore, pin_from_lines

    assert isinstance(store, CheckoutStore)
    if args.repo is not None or args.ref:
        raise ValueError("--from takes no REPO or --ref; put them in the file")
    source = args.from_file
    text = sys.stdin.read() if str(source) == "-" else source.read_text("utf-8")
    known: dict[str, Path] = {}
    try:
        _db, _groups, repos = _base()._open_group_store(args.config)
        try:
            for repo in repos.list_repos():
                known.setdefault(repo.path.name, repo.path)
        finally:
            _db.close()
    except (OSError, ValueError, sqlite3.Error):  # names are optional; paths work
        known = {}
    results = pin_from_lines(
        store,
        text,
        name=args.name or args.role,
        role=args.role,
        fetch=args.fetch,
        base_dir=Path.cwd(),
        resolve_repo=known.get,
    )
    if not results:
        print("worktree pin --from: no 'repo ref evidence' lines found")
        return 1
    failed = 0
    for r in results:
        mark = "ok  " if r.ok else "FAIL"
        print(f"{mark} line {r.line_no}: {r.repo} {r.ref or '-'}: {r.message}")
        failed += 0 if r.ok else 1
    print(
        f"{len(results) - failed} pinned, {failed} failed; "
        "the daemon indexes new worktrees on discovery"
    )
    return 1 if failed else 0


def _cmd_repos(args: argparse.Namespace) -> int:
    if args.repos_command == "health":
        return cast(int, _base()._cmd_repos_health(args))
    if args.repos_command == "environment":
        return cast(int, _base()._cmd_repos_environment(args))
    if args.repos_command != "group":
        print(f"unknown repos command: {args.repos_command}", file=sys.stderr)
        return 2
    cmd = args.group_command
    try:
        if cmd == "create":
            db, store, _repos = _base()._open_group_store(args.config)
            try:
                group = store.create(args.name)
            finally:
                db.close()
            print(f"created group {group.name} ({group.id})")
            return 0
        if cmd == "add":
            db, store, _repos = _base()._open_group_store(args.config)
            try:
                if store.get_by_name(args.name) is None:
                    print(f"unknown group: {args.name}", file=sys.stderr)
                    return 1
                for path in args.paths:
                    key = repo_key_for_path(path)
                    store.add_member(args.name, key)
                    print(f"added {key} to {args.name}")
            finally:
                db.close()
            return 0
        if cmd == "list":
            db, store, _repos = _base()._open_group_store(args.config)
            try:
                rows = store.list_groups_with_members()
            finally:
                db.close()
            if not rows:
                print("(no groups)")
                return 0
            for group, members in rows:
                print(f"{group.name}\t{group.id}\tmembers={len(members)}")
                for m in members:
                    print(f"  {m.repo_key}")
            return 0
        if cmd == "suggest":
            db, store, repos = _base()._open_group_store(args.config)
            try:
                before = {(g.id, g.name) for g in store.list_groups()}
                suggestions = _base().suggest_groups(
                    repos.list_repos(status=RepoStatus.ACTIVE)
                )
                after = {(g.id, g.name) for g in store.list_groups()}
            finally:
                db.close()
            if before != after:
                print(
                    "internal error: suggest mutated groups",
                    file=sys.stderr,
                )
                return 1
            if not suggestions:
                print("(no suggestions)")
                return 0
            for s in suggestions:
                print(f"{s.suggestion_id}\t{s.reason}")
                for path in s.member_paths:
                    print(f"  {path}")
            return 0
        if cmd == "accept":
            if not args.confirm:
                print(
                    "refusing to accept suggestion without --confirm "
                    "(suggestions are never applied silently)",
                    file=sys.stderr,
                )
                return 1
            db, store, repos = _base()._open_group_store(args.config)
            try:
                suggestions = _base().suggest_groups(
                    repos.list_repos(status=RepoStatus.ACTIVE)
                )
                suggestion = find_suggestion(suggestions, args.suggestion)
                if suggestion is None:
                    print(
                        f"unknown suggestion: {args.suggestion}",
                        file=sys.stderr,
                    )
                    return 1
                group = accept_suggestion(store, suggestion, confirm=True)
                sid = suggestion.suggestion_id
            finally:
                db.close()
            print(f"accepted {sid} → group {group.name}")
            return 0
    except (ValueError, KeyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"unknown group command: {cmd}", file=sys.stderr)
    return 2


def _cmd_repos_environment_expect(args: argparse.Namespace) -> int:
    from workgraph.discovery.groups import repo_key_for_path

    key = repo_key_for_path(args.repo)
    db, _groups, _repos = _base()._open_group_store(args.config)
    try:
        envs = EnvironmentStore(db)
        if args.clear:
            gone = envs.clear_expected_ref(args.environment, key)
            print(f"{key}: {'cleared' if gone else 'had no'} expected ref")
            return 0
        kind = "tag" if args.tag else "ref"
        ref = args.tag or args.ref
        envs.set_expected_ref(args.environment, key, ref, kind=kind)
    finally:
        db.close()
    print(f"{args.environment}: {key} expects {kind} {ref}")
    return 0


def _cmd_repos_environment_status(args: argparse.Namespace) -> int:
    import json as _json

    from workgraph.discovery.environments import environment_status

    db, _groups, _repos = _base()._open_group_store(args.config)
    try:
        rows = environment_status(EnvironmentStore(db), args.environment)
    finally:
        db.close()
    if args.json:
        print(_json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("(no environments)")
        return 0
    off = 0
    for r in rows:
        branch_ok = r["on_expected_branch"]
        line = (
            f"{r['environment']}\t{r['repo']}\tbranch={r['current_branch'] or '?'}"
            f" expected={r['expected_branch']}"
            f" [{'ok' if branch_ok else 'unknown' if branch_ok is None else 'OFF'}]"
        )
        if "expect_ref" in r:
            at = r["at_expected_ref"]
            verdict = "at" if at else "unknown" if at is None else "NOT AT"
            line += (
                f" {r['expect_kind']}={r['expect_ref']} [{verdict}; {r['ref_state']}]"
            )
            off += 1 if at is False else 0
        off += 1 if branch_ok is False and "expect_ref" not in r else 0
        print(line)
    return 1 if off else 0


def _cmd_repos_environment(args: argparse.Namespace) -> int:
    cmd = args.environment_command
    try:
        if cmd == "suggest":
            db, _groups, repos = _base()._open_group_store(args.config)
            try:
                envs = EnvironmentStore(db)
                before = {(e.id, e.name) for e in envs.list_environments()}
                suggestions = _base().suggest_environments(repos.list_repos())
                after = {(e.id, e.name) for e in envs.list_environments()}
            finally:
                db.close()
            if before != after:
                print(
                    "internal error: suggest mutated environments",
                    file=sys.stderr,
                )
                return 1
            if not suggestions:
                print("(no suggestions)")
                return 0
            for s in suggestions:
                print(f"{s.suggestion_id}\t{s.reason}")
                for path, branch in zip(s.member_paths, s.branches, strict=True):
                    print(f"  {path} @ {branch}")
            return 0
        if cmd == "add":
            if not args.confirm:
                print(
                    "refusing to add environment from suggestion without --confirm "
                    "(suggestions are never applied silently)",
                    file=sys.stderr,
                )
                return 1
            db, _groups, repos = _base()._open_group_store(args.config)
            try:
                envs = EnvironmentStore(db)
                suggestions = _base().suggest_environments(repos.list_repos())
                suggestion = find_environment_suggestion(suggestions, args.suggestion)
                if suggestion is None:
                    print(
                        f"unknown suggestion: {args.suggestion}",
                        file=sys.stderr,
                    )
                    return 1
                env = accept_environment_suggestion(envs, suggestion, confirm=True)
                sid = suggestion.suggestion_id
            finally:
                db.close()
            print(f"added {sid} → environment {env.name}")
            return 0
        if cmd == "expect":
            return cast(int, _base()._cmd_repos_environment_expect(args))
        if cmd == "status":
            return cast(int, _base()._cmd_repos_environment_status(args))
    except (ValueError, KeyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"unknown environment command: {cmd}", file=sys.stderr)
    return 2


def _base() -> Any:
    from workgraph import __main__ as base

    return base
