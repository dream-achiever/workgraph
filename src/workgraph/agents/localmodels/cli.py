# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents models ...`` and ``workgraph agents delegate`` (ADR-0061)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths


def add_models_parsers(asub: Any) -> None:
    models = asub.add_parser(
        "models", help="Install, update and route free local models"
    )
    msub = models.add_subparsers(dest="models_command", required=True)
    for name, text in (
        ("list", "Installed models, capabilities and licence"),
        ("status", "Runtime, power, budget and the route for every task kind"),
    ):
        msub.add_parser(name, help=text).add_argument("--json", action="store_true")
    rt = msub.add_parser("route", help="Which model a task kind would use, and why")
    rt.add_argument("kind")
    ck = msub.add_parser("check", help="Licence, size and disk check without pulling")
    ck.add_argument("names", nargs="+")
    ins = msub.add_parser("install", help="Pull free models that pass the check")
    ins.add_argument("names", nargs="+")
    ins.add_argument(
        "--licence-after-pull",
        action="store_true",
        help="Registry lists no licence: pull, then keep only if the runtime "
        "reports a free one",
    )
    rm = msub.add_parser("uninstall", help="Remove installed models (asks first)")
    rm.add_argument("names", nargs="+")
    rm.add_argument("--yes", action="store_true")
    up = msub.add_parser(
        "update", help="Re-pull installed models (changed layers only)"
    )
    up.add_argument("names", nargs="*", help="Default: every installed model")

    dg = asub.add_parser("delegate", help="Hand a simple task to a local model")
    dg.add_argument(
        "kind", help="summarise, classify, commit-msg, extract, rewrite, explain, draft"
    )
    src = dg.add_mutually_exclusive_group()
    src.add_argument("--input", help="File to work on, or - for stdin")
    src.add_argument("--text", help="Text to work on")
    dg.add_argument(
        "--sources",
        nargs="*",
        default=[],
        metavar="FILE",
        help="Extra files the answer must agree with",
    )
    dg.add_argument("--labels", default="", help="classify: comma-separated labels")
    dg.add_argument("--fields", default="", help="extract: comma-separated field names")
    dg.add_argument("--instruction", default="", help="One line on what you want")
    dg.add_argument("--model", help="Use this installed model instead of the route")
    dg.add_argument("--timeout", type=float, default=180)
    dg.add_argument("--json", action="store_true")


def _split(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).expanduser().read_text(encoding="utf-8", errors="replace")


def cmd_delegate(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels.delegate import run

    text = _read(args.input) if args.input else (args.text or "")
    sources = "\n".join(_read(s) for s in args.sources)
    result = run(
        paths,
        args.kind,
        text,
        sources=sources,
        labels=_split(args.labels),
        fields=_split(args.fields),
        instruction=args.instruction,
        model=args.model,
        timeout=args.timeout,
    )
    if args.json:
        print(json.dumps(result.to_json(), indent=2))
    else:
        print(result.render(), end="" if result.render().endswith("\n") else "\n")
    if result.model is None:
        return 3
    return 4 if result.unverified else 0


def _print_models(st: dict[str, Any]) -> None:
    for m in st["models"]:
        flag = "" if m["allowed"] else "  (not allowed: licence or budget)"
        caps = ",".join(c for c in m["capabilities"] if c != "completion")
        print(
            f"{m['name']:32} {m['gb']:>5} GB  {m['params_b']:>5}B  "
            f"{m['licence']:12} {caps}{flag}"
        )


def cmd_models(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels import manage, policy
    from workgraph.agents.localmodels.router import route
    from workgraph.agents.localmodels.runtime import Ollama

    rt, sub = Ollama(), args.models_command
    if sub in ("list", "status"):
        st = manage.status(paths, rt)
        if args.json:
            print(json.dumps(st if sub == "status" else st["models"], indent=2))
            return 0 if st["runtime"]["reachable"] else 1
        if not st["runtime"]["reachable"]:
            print(st["runtime"].get("error", "runtime down"))
            return 1
        if sub == "status":
            p = st["power"]
            print(
                f"Ollama {st['runtime']['version']} at {st['runtime']['url']}; "
                f"{'AC' if p['ac'] else 'battery ' + p['battery'] + '%'}"
                f"{', Low Power Mode' if p['low_power'] else ''}; "
                f"budget {st['budget_gb']} GB; "
                f"loaded: {', '.join(st['loaded']) or 'none'}"
            )
        _print_models(st)
        if sub == "status":
            print("\nroutes:")
            for kind, r in st["routes"].items():
                how = "" if r["delegable"] else " (editor/agent setting, not delegate)"
                print(f"  {kind:13} {r['model'] or '-':28} {r['reason']}{how}")
        return 0
    settings = policy.load_settings(paths)
    if sub == "route":
        r = route(args.kind, manage.inventory(rt), settings, policy.power_state())
        print(f"{r.kind}: {r.model or 'none'} ({r.reason})")
        return 0 if r.model else 3
    if sub == "check":
        bad = 0
        for name in args.names:
            g = manage.check(rt, name, settings)
            print(f"{name}: {'ok' if g.ok else 'refused'}  {g.size_gb} GB, {g.licence}")
            for p in g.problems:
                print(f"  - {p}")
            bad += not g.ok
        return 1 if bad else 0
    if sub == "install":
        for name in args.names:
            m = manage.install(
                paths,
                rt,
                name,
                settings,
                progress=lambda s: print(f"  {s}"),
                licence_after_pull=args.licence_after_pull,
            )
            print(
                f"installed {m.name}: {m.gb} GB, {m.licence}, "
                f"{', '.join(sorted(m.capabilities - {'completion'}))}"
            )
        return 0
    if sub == "uninstall":
        from workgraph.agents.cli import _ask

        for name in args.names:
            ok = args.yes or (
                _ask(f"remove {name} from disk? [y/N] ") or ""
            ).strip().lower() in ("y", "yes")
            if ok:
                manage.uninstall(paths, rt, name)
                print(
                    f"removed {name} (install again with "
                    f"`workgraph agents models install {name}`)"
                )
        return 0
    results = manage.update(
        paths, rt, settings, args.names, progress=lambda s: print(f"  {s}")
    )
    for u in results:
        print(f"{u.model:32} {u.status}{'  ' + u.detail if u.detail else ''}")
    return 1 if any(u.status == "failed" for u in results) else 0
