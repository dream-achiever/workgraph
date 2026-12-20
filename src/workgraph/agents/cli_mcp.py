# SPDX-License-Identifier: Apache-2.0
"""The `workgraph agents mcp` and `connections` commands

Split out of :mod:`workgraph.agents.cli` (ADR-0105): it reads that module's
names at call time (``_base.X``), so a patch of ``cli.X`` reaches this code
too."""

from __future__ import annotations

import argparse
from typing import Any, cast

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.terminal import print_sync as _print_sync


def _pairs(items: list[str], what: str) -> dict[str, str]:
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ValueError(f"{what} {item!r}: expected KEY=VALUE")
        out[key] = value
    return out


def _cmd_mcp(args: argparse.Namespace, paths: HubPaths) -> int:
    import json

    from workgraph.agents import mcp_admin, mcp_probe, mcp_stage
    from workgraph.agents.mcp_clients import load_registry

    sub = args.mcp_command
    if sub == "run":
        return mcp_admin.run_server(paths, args.name)
    if sub == "wrap":
        from workgraph.agents import mcp_wrap

        return mcp_wrap.cmd_wrap(args, paths)
    if sub == "profile":
        from workgraph.agents import mcp_profiles

        return mcp_profiles.cmd_profile(args, paths)
    if sub == "result":
        from workgraph.agents import result_shaping

        return result_shaping.cmd_result(args, paths)
    if sub == "auth":
        from workgraph.agents import mcp_auth

        return mcp_auth.cmd_auth(args, paths)
    if sub == "list":
        servers = load_registry(paths).servers
        health = mcp_probe.load_health(paths)
        rows = []
        for name, entry in sorted(servers.items()):
            block = mcp_admin.risk(entry)
            record = health.get(name, {})
            rows.append(
                {
                    "name": name,
                    "transport": "remote" if "url" in entry else "stdio",
                    "environments": block.get("environments", []),
                    "access": block.get("access", ""),
                    "enforced_by": block.get("enforced_by", ""),
                    "clients": mcp_admin.client_scope(entry),
                    "secrets_at_launch": bool(entry.get("env_from")),
                    "last_test": record.get("status", ""),
                    "tested_at": record.get("checked_at", ""),
                }
            )
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            env = "/".join(r["environments"]) or "-"
            test = f"{r['last_test']} {r['tested_at'][:16]}".strip() or "never tested"
            print(
                f"{r['name']:28} {r['transport']:6} {env:14} "
                f"{r['access'] or '-':10} {test}"
            )
        return 0
    if sub == "test":
        if args.call:
            if len(args.names) != 1:
                raise ValueError("--call needs exactly one server name")
            return cast(
                int,
                _base()._mcp_call(
                    paths, args.names[0], args.call, args.args, args.timeout
                ),
            )
        results = mcp_probe.probe_registry(
            paths, args.names or None, timeout=args.timeout
        )
        bad = 0
        for res in results:
            extra = (
                f" ({res.tools} tools, {res.seconds}s)" if res.status == "ok" else ""
            )
            flaky = " [flaky: answered on retry]" if res.flaky else ""
            error = f": {res.error}" if res.error else ""
            print(f"{res.status:11} {res.name}{extra}{flaky}{error}")
            for line in mcp_probe.describe_tool_changes(res):
                print(f"            {line}")
            if res.status == mcp_probe.FAILED:
                from workgraph.agents.secret_store import check_env_from

                entry = load_registry(paths).servers.get(res.name) or {}
                for var, state in check_env_from(entry.get("env_from") or {}).items():
                    if state != "present":
                        print(f"            secret {var}: {state}")
            bad += res.status == mcp_probe.FAILED
        print(f"results saved to {paths.display(mcp_probe.health_path(paths))}")
        if bad:
            from workgraph import featurelog

            # a server that fails its test is the test's finding (a missing
            # token, a host behind VPN), shown by the mcp doctor check; the
            # test command itself worked
            featurelog.verdict(f"agents mcp test: {bad} server(s) failed")
        return 1 if bad else 0
    staging = sub == "stage"
    if staging:
        sub = args.stage_op
        args.test, args.no_sync = False, True
    if sub == "pending":
        staged = mcp_stage.list_staged(paths)
        if not staged:
            print("no staged changes")
        for rec in staged:
            print(f"{rec['op']:6} {rec['name']:28} staged {rec.get('staged_at', '')} "
                  f"by {rec.get('staged_by', '?')}")  # fmt: skip
        return 0
    if sub == "apply-pending":

        def confirm(rec: dict[str, object], lines: list[str]) -> bool:
            print(f"\n{rec['op']} {rec['name']} (staged by {rec.get('staged_by')})")
            print("\n".join(lines) or "(no difference)")
            return bool(args.yes) or (
                _base()._ask("apply? [y/N] ") or ""
            ).strip().lower() in (
                "y",
                "yes",
            )

        done = mcp_stage.apply_pending(
            SyncContext(paths), args.names or None, confirm=confirm
        )
        print(f"applied: {', '.join(done) or 'nothing'}")
        if done:
            _print_sync(paths)
        return 0
    ctx = SyncContext(paths)
    if sub == "add":
        new_entry: dict[str, object] = {}
        if args.server_command:
            new_entry["command"] = args.server_command
            new_entry["args"] = list(args.arg)
        else:
            new_entry["url"] = args.url
        if args.env:
            new_entry["env"] = _base()._pairs(args.env, "--env")
        if args.header:
            new_entry["headers"] = _base()._pairs(args.header, "--header")
        if args.env_from:
            new_entry["env_from"] = _base()._pairs(args.env_from, "--env-from")
        if args.files_from:
            new_entry["files_from"] = _base()._pairs(args.files_from, "--files-from")
        if args.requires:
            reqs: list[dict[str, str]] = []
            for target in args.requires:
                req = {"tcp": target}
                if args.network:
                    req["network"] = args.network
                reqs.append(req)
            new_entry["requires"] = reqs
        risk_block: dict[str, object] = {}
        if args.environment:
            risk_block["environments"] = list(args.environment)
        for key, value in (
            ("access", args.access),
            ("enforced_by", args.enforced_by),
            ("clients", args.clients),
            ("notes", args.note),
        ):
            if value:
                risk_block[key] = value
        if risk_block:
            new_entry["workgraph"] = risk_block
        if args.skip:
            new_entry["skip"] = list(args.skip)
        if staging:
            staged_file = mcp_stage.stage(
                paths, "add", args.name, new_entry, replace=args.replace
            )
            print(f"staged {args.name} in {paths.display(staged_file)}; the developer "
                  f"applies it with: {mcp_stage.APPLY_COMMAND}")  # fmt: skip
            return 0
        mcp_admin.add_server(ctx, args.name, new_entry, replace=args.replace)
        print(f"added {args.name} to {paths.display(paths.registry)}")
    elif staging:
        staged_file = mcp_stage.stage(paths, "remove", args.name)
        print(f"staged removal of {args.name} in {paths.display(staged_file)}; the "
              f"developer applies it with: {mcp_stage.APPLY_COMMAND}")  # fmt: skip
        return 0
    else:
        touched = mcp_admin.remove_server(ctx, args.name)
        where = ", ".join(touched) if touched else "no client copies"
        print(f"removed {args.name} (from {where}); it will not be re-imported")
    if not args.no_sync:
        _print_sync(paths)
    if sub == "add" and args.test:
        result = mcp_probe.probe_registry(paths, [args.name])[0]
        print(f"test: {result.status} {result.error or f'({result.tools} tools)'}")
        return 0 if result.status != mcp_probe.FAILED else 1
    return 0


def _mcp_call(
    paths: HubPaths, name: str, tool: str, raw_args: str, timeout: float
) -> int:
    """``mcp test NAME --call TOOL``: read tools only, never production."""
    import json

    from workgraph.agents import guard, mcp_admin, mcp_probe
    from workgraph.agents.mcp_clients import load_registry

    entry = load_registry(paths).servers.get(name)
    if entry is None:
        raise ValueError(f"{name} is not in the registry")
    if mcp_admin.is_production(entry):
        raise ValueError(f"{name} is labelled production; --call is refused")
    if guard.classify_mcp(f"mcp__{name}__{tool}") is not None:
        raise ValueError(
            f"{tool} looks like it changes data; --call runs read tools only "
            "(call it from an agent, where the guard asks first)"
        )
    arguments = json.loads(raw_args)
    if not isinstance(arguments, dict):
        raise ValueError("--args must be a JSON object")
    result = mcp_probe.probe_server(
        name, entry, paths, timeout=timeout, call=(tool, arguments)
    )
    if result.status != mcp_probe.OK:
        print(f"{result.status}: {result.error}")
        return 1
    print(result.call_output)
    return 0


def _cmd_connections(args: argparse.Namespace, paths: HubPaths) -> int:
    import json

    from workgraph.agents import connections as cx

    sub = args.conn_command
    from workgraph.agents.connection_matrix import dispatch_connections_part2

    handled = dispatch_connections_part2(args, paths)
    if handled is not None:
        return handled
    conns = cx.load_connections(paths)
    if sub == "list":
        if not conns:
            print("no connections (add one with `workgraph agents connections add`)")
        for name, c in sorted(conns.items()):
            env = "/".join(c.get("environments", [])) or "-"
            n_src = len(c.get("secrets") or ([c["secret"]] if c.get("secret") else []))
            held = f"{n_src} credential source(s)" if n_src else "no secret"
            print(f"{name:28} {c['kind']:8} {env:14} {', '.join(c['hosts'])}  ({held})")
        return 0
    if sub == "add":
        tls = {
            k: v
            for k, v in (
                ("ca", args.tls_ca),
                ("cert", args.tls_cert),
                ("key", args.tls_key),
            )
            if v
        }
        # One value keeps the old 'secret' field (and its error); env:/envfile:
        # sources and several values go to the ordered 'secrets' list.
        one_ref = len(args.secret) == 1 and not args.secret[0].startswith(
            ("env:", "envfile:")
        )
        entry: dict[str, object] = {
            "kind": args.kind,
            "hosts": list(args.host),
            "environments": list(args.environment),
            "access": args.access,
        }
        for key, value in (
            ("port", args.port),
            ("database", args.database),
            ("username", args.username),
            ("secret", args.secret[0] if one_ref else None),
            ("secrets", args.secret if args.secret and not one_ref else None),
            ("region", args.region),
            ("aws_profile", args.aws_profile),
            ("url", args.url),
        ):
            if value:
                entry[key] = value
        if tls:
            entry["tls"] = tls
        elif args.tls:
            entry["tls"] = {"enabled": True}
        conns[args.name] = cx.validate(args.name, entry)
        cx.save_connections(SyncContext(paths), conns)
        print(f"saved {args.name}; next: `workgraph agents connections apply`")
        return 0
    if sub == "remove":
        if conns.pop(args.name, None) is None:
            raise ValueError(f"no connection {args.name!r}")
        cx.save_connections(SyncContext(paths), conns)
        print(f"removed {args.name} (editor entries stay until you delete them)")
        return 0
    if sub == "apply":
        ctx = SyncContext(paths, dry_run=not args.yes)
        lines = cx.apply_settings(ctx, conns, tools=args.tool or None)
        verb = "wrote" if args.yes else "would write"
        for line in lines or ["nothing to write"]:
            print(f"{verb}: {line}")
        if not args.yes:
            print("dry run: add --yes (each file is backed up first)")
        print("other tools: `workgraph agents connections recipe`")
        return 0
    if sub == "recipe":
        names = [args.name] if args.name else sorted(conns)
        for name in names:
            if name not in conns:
                raise ValueError(f"no connection {name!r}")
            print("\n".join(cx.recipe(name, conns[name])))
        return 0
    if sub == "reveal":
        print(cx.reveal(paths, args.name))
        return 0
    if args.name not in conns:
        raise ValueError(f"no connection {args.name!r}")
    suggestion = cx.mcp_suggestion(args.name, conns[args.name])
    if suggestion is None:
        print(
            f"no official MCP server mapping for kind {conns[args.name]['kind']!r} yet"
        )
        return 0
    print(json.dumps({args.name: suggestion}, indent=2))
    print(
        "review it, then add it with `workgraph agents mcp add` (or edit servers.json)"
    )
    return 0


def _cmd_mcp_update(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.mcp_update import update_mcp_packages

    ctx = SyncContext(paths, dry_run=args.check, echo=print)
    update_mcp_packages(ctx, apply=not args.check)
    for line in ctx.warnings:
        print(f"warning: {line}")
    return 0


def _base() -> Any:
    from workgraph.agents import cli as base

    return base
