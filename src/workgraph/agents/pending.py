# SPDX-License-Identifier: Apache-2.0
"""Stage and apply changes to human-only hub files (product plan v3 D2, ADR-0060).

Agents may not edit ``hooks.json``, ``chains.json``, ``guard.json`` or a
client's own hook settings (the guard asks). Before this module every such
change ended as a hand-written README merge block or an ``apply-*.sh`` script.
Now an agent stages one proposal and the developer reviews and applies it:

- ``agents pending stage KIND NAME --value JSON --why TEXT [--test-file F]``
  validates the change as the real file would need it, writes
  ``~/.agents/pending/proposals/<id>.json`` and adds one todo.
- ``agents pending list|show ID`` shows the diff against the live file and runs
  the proposal's test in a sandbox home (``show`` and ``apply`` only).
- ``agents pending apply [ID ...]`` shows one combined diff, asks once, backs
  each file up (undo: ``agents restore STAMP``), writes it, closes the todo.
- ``agents pending reject ID`` moves the proposal to ``rejected/`` and drops
  the todo. Nothing is deleted.

Kinds and where they land:

========== =============================== =====================================
kind       file                            NAME is
========== =============================== =====================================
hooks      ``~/.agents/hooks.json``        hook name under ``hooks``
triggers   ``~/.agents/hooks.json``        trigger name under ``triggers``
chains     ``~/.agents/chains.json``       chain name under ``chains``
guard      ``~/.agents/guard.json``        ``allow``, ``extra_deny``,
                                           ``extra_prod_words`` or ``enabled``
client-hooks the client's hook settings    the client's own event name
           (``--client claude``)           (``UserPromptSubmit``)
patch      one file in a git repo          optional; default <repo>-<file stem>
           (``--repo --diff --tests``)     (see ``patch_stage``, ADR-0069)
========== =============================== =====================================

List values (guard lists, client hook groups) are merged by appending items not
already present; ``--remove`` takes the given items out again.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.state import write_text_atomic

Record = dict[str, Any]
KINDS = ("hooks", "triggers", "chains", "guard", "client-hooks")
GUARD_LISTS = ("allow", "extra_deny", "extra_prod_words")
APPLY_COMMAND = "workgraph agents pending apply"
TEST_TIMEOUT = 10
_NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
_STEP_RE = re.compile(r"(skill|mcp):[A-Za-z0-9_.:-]+")


def proposals_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "proposals"


# ---- targets and validation ---------------------------------------------------
def _hook_client(paths: HubPaths, client: str | None) -> Any:
    from workgraph.agents.hooks import hook_clients

    for hc in hook_clients(paths):
        if hc.name == client:
            return hc
    names = ", ".join(sorted(h.name for h in hook_clients(paths)))
    raise ValueError(f"client-hooks needs --client, one of: {names}")


def target(paths: HubPaths, record: Record) -> Path:
    kind = record["kind"]
    if kind in ("hooks", "triggers"):
        return paths.agents_dir / "hooks.json"
    if kind == "chains":
        return paths.agents_dir / "chains.json"
    if kind == "guard":
        return paths.agents_dir / "guard.json"
    return Path(_hook_client(paths, record.get("client")).path(paths))


def _check_hook(value: Any) -> None:
    from workgraph.agents.hooks import EVENTS

    if not isinstance(value, dict) or value.get("event") not in EVENTS:
        raise ValueError(f"a hook needs 'event' in {', '.join(EVENTS)}")
    if not str(value.get("command") or "").strip():
        raise ValueError("a hook needs a non-empty 'command'")


def _check_trigger(value: Any) -> None:
    from workgraph.agents.trigger import MAX_MESSAGE

    if not isinstance(value, dict):
        raise ValueError("a trigger is an object with 'message' and 'pattern'/'repos'")
    message = str(value.get("message") or "").strip()
    if not message or len(message) > MAX_MESSAGE:
        raise ValueError(f"trigger message must be 1-{MAX_MESSAGE} characters")
    if value.get("pattern") is None and not value.get("repos"):
        raise ValueError("a trigger needs 'pattern', 'repos', or both")
    if value.get("pattern") is not None:
        re.compile(str(value["pattern"]))


def _check_chain(value: Any) -> None:
    steps = value.get("steps") if isinstance(value, dict) else None
    if not isinstance(steps, list) or not steps:
        raise ValueError("a chain needs a non-empty 'steps' list")
    for i, step in enumerate(steps, 1):
        use = step.get("use") if isinstance(step, dict) else None
        if not isinstance(use, str) or not _STEP_RE.fullmatch(use):
            raise ValueError(f"chain step {i}: 'use' must be skill:NAME or mcp:NAME")


def _check_guard(name: str, value: Any, remove: bool) -> None:
    if name == "enabled":
        if not remove and not isinstance(value, bool):
            raise ValueError("guard 'enabled' takes true or false")
        return
    if name not in GUARD_LISTS:
        raise ValueError(
            f"guard NAME must be enabled or one of {', '.join(GUARD_LISTS)}"
        )
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"guard '{name}' takes a list of strings")
    if name != "extra_prod_words":
        for rx in value:
            re.compile(rx)


def _check_client_hook(paths: HubPaths, record: Record) -> None:
    hc = _hook_client(paths, record.get("client"))
    if record["name"] not in hc.events.values():
        events = ", ".join(sorted(hc.events.values()))
        raise ValueError(f"{hc.name} hook events are: {events}")
    group = record["value"]
    from workgraph.agents.hooks import _commands

    if not isinstance(group, dict) or not _commands(group):
        raise ValueError("a client hook group needs a command ({'hooks': [{...}]})")


def validate(paths: HubPaths, record: Record) -> None:
    from workgraph.agents.secrets import looks_secret

    kind, name, value = record["kind"], record["name"], record.get("value")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if not _NAME_RE.fullmatch(name):
        raise ValueError("NAME may use letters, digits, '.', '_' and '-'")
    if looks_secret(json.dumps(value)):
        raise ValueError("the value looks like it contains a secret")
    remove = record["op"] == "remove"
    if kind == "guard":
        _check_guard(name, value, remove)
    elif kind == "client-hooks":
        _check_client_hook(paths, record)
    elif not remove:
        {"hooks": _check_hook, "triggers": _check_trigger, "chains": _check_chain}[
            kind
        ](value)


# ---- merge ----------------------------------------------------------------------
def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def _merge_list(current: list[Any], items: list[Any], remove: bool) -> list[Any]:
    if remove:
        return [x for x in current if x not in items]
    return current + [x for x in items if x not in current]


def merged(data: dict[str, Any], record: Record) -> dict[str, Any]:
    """``data`` with ``record`` applied. Never mutates ``data``."""
    out: dict[str, Any] = json.loads(json.dumps(data))
    kind, name, value = record["kind"], record["name"], record.get("value")
    remove = record["op"] == "remove"
    if kind == "guard":
        if name == "enabled" and remove:
            out.pop(name, None)
        elif name == "enabled":
            out[name] = value
        else:
            out[name] = _merge_list(
                list(out.get(name) or []), list(value or []), remove
            )
        return out
    section = out.setdefault("hooks" if kind == "client-hooks" else kind, {})
    if not isinstance(section, dict):
        raise ValueError(f"'{kind}' in the target file must be an object")
    if kind == "client-hooks":
        section[name] = _merge_list(list(section.get(name) or []), [value], remove)
    elif remove:
        section.pop(name, None)
    else:
        section[name] = value
    return out


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n" if data else ""


# ---- stage, list, show ------------------------------------------------------------
def proposal_id(kind: str, name: str, client: str | None = None) -> str:
    return "-".join(p for p in (kind, client, name) if p)


def _path(paths: HubPaths, pid: str) -> Path:
    if not _NAME_RE.fullmatch(pid):
        raise ValueError(f"bad proposal id {pid!r}")
    return proposals_dir(paths) / f"{pid}.json"


def stage(
    paths: HubPaths,
    kind: str,
    name: str,
    value: Any,
    *,
    why: str,
    remove: bool = False,
    client: str | None = None,
    test: Any = None,
    agent: str | None = None,
) -> Record:
    from workgraph.agents import todo
    from workgraph.agents.worklog import agent_name

    if not why.strip():
        raise ValueError("say --why the change is needed")
    record: Record = {
        "id": proposal_id(kind, name, client if kind == "client-hooks" else None),
        "kind": kind,
        "name": name,
        "op": "remove" if remove else "set",
        "value": value,
        "client": client if kind == "client-hooks" else None,
        "why": why.strip(),
        "test": test,
        "staged_by": agent or agent_name(),
        "staged_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    validate(paths, record)
    _check_test(kind, test)
    merged(_load_json(target(paths, record)), record)  # the live file must accept it
    iid, _ = todo.add_item(
        paths,
        f"Review staged {kind} change: {record['op']} {name}",
        f"{APPLY_COMMAND} {record['id']}",
        record["why"][:400],
    )
    record["todo"] = iid
    path = _path(paths, record["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(record, indent=2) + "\n", mode=0o600)
    return record


def list_proposals(paths: HubPaths) -> list[Record]:
    folder = proposals_dir(paths)
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("kind") in (*KINDS, "patch"):
            out.append(data)
    return out


def get(paths: HubPaths, pid: str) -> Record:
    for record in list_proposals(paths):
        if record["id"] == pid:
            return record
    raise ValueError(f"no staged proposal {pid!r} (see `agents pending list`)")


def plan(paths: HubPaths, records: list[Record]) -> dict[Path, tuple[str, str]]:
    """Per target file: (text now, text after every record). Records stack."""
    out: dict[Path, tuple[str, str]] = {}
    state: dict[Path, dict[str, Any]] = {}
    for record in records:
        path = target(paths, record)
        if path not in state:
            state[path] = _load_json(path)
            out[path] = (_dump(state[path]), "")
        state[path] = merged(state[path], record)
        out[path] = (out[path][0], _dump(state[path]))
    return out


def diff_lines(paths: HubPaths, changes: dict[Path, tuple[str, str]]) -> list[str]:
    lines: list[str] = []
    for path, (before, after) in changes.items():
        name = paths.display(path)
        lines += difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            name,
            f"{name} (proposed)",
            lineterm="",
        )
    return lines


# ---- tests ------------------------------------------------------------------------
def _check_test(kind: str, test: Any) -> None:
    if test is None:
        return
    if kind == "hooks":
        if not isinstance(test, list) or not all(
            isinstance(c, dict) and "expect" in c for c in test
        ):
            raise ValueError('a hook test is a list of {"input": ..., "expect": ...}')
    elif not isinstance(test, dict) or not str(test.get("command") or "").strip():
        raise ValueError('a test for this kind is {"command": "..."}')


@dataclass(frozen=True, slots=True)
class TestResult:
    ok: bool
    label: str
    detail: str = ""


def _sandbox(paths: HubPaths, record: Record, root: Path) -> dict[str, str]:
    """A throwaway home holding the merged target file; returns the env."""
    path = target(paths, record)
    rel = path.relative_to(paths.home) if path.is_relative_to(paths.home) else None
    if rel is not None:
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(_dump(merged(_load_json(path), record)), encoding="utf-8")
    # A short allow-list, never the caller's environment (tokens, cloud creds).
    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
        "HOME": str(root),
        "WORKGRAPH_HUB_HOME": str(root),
        "TMPDIR": str(root),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }


SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _profile(root: Path) -> str:
    """macOS sandbox: no network, writes only inside the throwaway home."""
    real = str(root.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    return (
        "(version 1)(allow default)(deny network*)(deny file-write*)"
        f'(allow file-write* (subpath "{real}") (literal "/dev/null")'
        ' (literal "/dev/tty") (regex #"^/dev/fd/"))'
    )


def tests_supported() -> bool:
    return Path(SANDBOX_EXEC).is_file()


def test_commands(record: Record) -> list[str]:
    """The exact shell text a test would run, for the developer to read first."""
    test = record.get("test")
    if not test or record["op"] == "remove":
        return []
    if record["kind"] == "hooks":
        return [str(record["value"]["command"])]
    return [str(test["command"])]


def _run(cmd: str, stdin: str, env: dict[str, str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(  # staged shell text, run only in the sandbox below
            [SANDBOX_EXEC, "-p", _profile(cwd), "/bin/sh", "-c", cmd],
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            timeout=TEST_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {TEST_TIMEOUT}s"
    return proc.returncode, proc.stdout


def run_tests(paths: HubPaths, record: Record) -> list[TestResult]:
    test = record.get("test")
    if not test or record["op"] == "remove":
        return []
    if not tests_supported():
        return [TestResult(False, "sandbox", f"{SANDBOX_EXEC} not found; not run")]
    root = Path(tempfile.mkdtemp(prefix="wg-proposal-"))
    try:
        env = _sandbox(paths, record, root)
        if record["kind"] != "hooks":
            code, out = _run(str(test["command"]), "", env, root)
            return [TestResult(code == 0, test["command"], f"exit {code} {out[:200]}")]
        results = []
        for case in test:
            stdin = case.get("input", "")
            stdin = stdin if isinstance(stdin, str) else json.dumps(stdin)
            code, out = _run(record["value"]["command"], stdin, env, root)
            want = case["expect"]
            if isinstance(want, dict):
                ok = (
                    code == want.get("exit", code)
                    and str(want.get("stdout", "")) in out
                )
            else:
                ok = str(want) in out
            results.append(
                TestResult(ok, stdin[:60], f"exit {code}: {out.strip()[:200]}")
            )
        return results
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---- apply and reject ---------------------------------------------------------------
def _archive(paths: HubPaths, record: Record, folder: str, todo_status: str) -> None:
    from workgraph.agents import todo

    src = _path(paths, record["id"])
    dest = (
        proposals_dir(paths)
        / folder
        / f"{record['id']}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.exists():
        src.replace(dest)
    if record.get("todo"):
        with contextlib.suppress(ValueError):  # already closed, or queue reset
            todo.close_item(paths, record["todo"], todo_status)


def apply(
    ctx: SyncContext,
    ids: list[str] | None,
    *,
    confirm: Callable[[list[Record], list[str], dict[str, list[TestResult]]], bool],
    skip_tests: bool = False,
) -> list[str]:
    """Apply the chosen proposals after one confirm; return applied ids.

    Staged test commands run only after the developer said yes (they were
    shown first), and a failing test stops the write.
    """
    from workgraph.agents import patch_stage

    chosen = [r for r in list_proposals(ctx.paths) if not ids or r["id"] in ids]
    missing = set(ids or ()) - {r["id"] for r in chosen}
    if missing:
        raise ValueError(f"no staged proposal: {', '.join(sorted(missing))}")
    if not chosen:
        return []
    patches = [r for r in chosen if r["kind"] == patch_stage.KIND]
    records = [r for r in chosen if r["kind"] != patch_stage.KIND]
    changes = plan(ctx.paths, records)
    shown = diff_lines(ctx.paths, changes)
    for record in patches:
        shown += patch_stage.describe(record)
    if not confirm(chosen, shown, {}):
        return []
    for record in patches:  # checked before anything is written
        patch_stage.apply_patch(record, dry_run=True)
    tests = {} if skip_tests else {r["id"]: run_tests(ctx.paths, r) for r in records}
    failed = [f"{rid}: {t.label} ({t.detail})" for rid, res in tests.items()
              for t in res if not t.ok]  # fmt: skip
    if failed:
        raise ValueError(
            "nothing written: a proposal test failed; fix it, or apply with "
            "--skip-tests: " + "; ".join(failed)
        )
    for path, (_before, after) in changes.items():
        ctx.write_text(path, after)
    if not ctx.dry_run:
        for record in records:
            _archive(ctx.paths, record, "applied", "done")
        for record in patches:
            print(patch_stage.apply_patch(record))
            _archive(ctx.paths, record, "applied", "done")
    return [r["id"] for r in chosen]


def reject(paths: HubPaths, pid: str) -> Record:
    record = get(paths, pid)
    _archive(paths, record, "rejected", "dropped")
    return record


def stray_proposals(paths: HubPaths) -> list[Path]:
    """Hand-written ``apply-*.sh`` scripts and README-only proposals in pending/."""
    root = paths.agents_dir / "pending"
    if not root.is_dir():
        return []
    found = [p for p in root.rglob("apply-*.sh") if "proposals" not in p.parts]
    found += [p for p in root.glob("*proposal*.md")]
    return sorted(found)


# ---- CLI --------------------------------------------------------------------------
def add_pending_parser(asub: Any) -> None:
    parser = asub.add_parser(
        "pending", help="Stage, review and apply changes to human-only hub files"
    )
    psub = parser.add_subparsers(dest="pending_command", required=True)
    st = psub.add_parser("stage", help="Stage a change (agents use this)")
    st.add_argument("kind", choices=(*KINDS, "patch"))
    st.add_argument(
        "name",
        nargs="?",
        help="Entry name, guard key, or client event name (patch: optional)",
    )
    val = st.add_mutually_exclusive_group()
    val.add_argument("--value", help="The entry as JSON")
    val.add_argument("--value-file", type=Path, help="The entry as a JSON file")
    st.add_argument("--remove", action="store_true", help="Stage removing it")
    st.add_argument("--client", help="Client for client-hooks (claude, cursor ...)")
    st.add_argument("--why", required=True, help="Why the change is needed")
    st.add_argument("--test-file", type=Path, help="JSON test (see module help)")
    st.add_argument("--json", action="store_true")
    st.add_argument("--repo", type=Path, help="patch: the git repo")
    st.add_argument("--diff", type=Path, help="patch: a unified diff file")
    st.add_argument("--tests", help="patch: test command run in the sandboxed copy")
    st.add_argument("--only-file", help="patch: the one file the diff may change")
    st.add_argument(
        "--timeout", type=int, default=600, help="patch: test timeout in seconds"
    )
    ls = psub.add_parser("list", help="Staged proposals (and staged MCP changes)")
    ls.add_argument("--json", action="store_true")
    sh = psub.add_parser("show", help="Diff and test result of one proposal")
    sh.add_argument("id")
    sh.add_argument(
        "--run-tests",
        action="store_true",
        help="Also run the staged test in a sandbox (developer only)",
    )
    ap = psub.add_parser("apply", help="Review and apply proposals (developer only)")
    ap.add_argument("ids", nargs="*", help="Only these proposals")
    ap.add_argument("--yes", action="store_true", help="Apply without asking")
    ap.add_argument("--skip-tests", action="store_true")
    rj = psub.add_parser("reject", help="Reject a proposal (developer only)")
    rj.add_argument("id")


def _print_tests(results: list[TestResult]) -> None:
    for t in results:
        print(f"  test {'PASS' if t.ok else 'FAIL'}  {t.label!r}  {t.detail}")


def cmd_pending(args: argparse.Namespace, paths: HubPaths) -> int:
    sub = args.pending_command
    if sub == "stage" and args.kind == "patch":
        from workgraph.agents.patch_stage import stage_patch

        if args.repo is None or args.diff is None or not args.tests:
            raise ValueError("stage patch needs --repo, --diff and --tests")
        rec = stage_patch(
            paths,
            repo=args.repo,
            diff=args.diff.read_text(encoding="utf-8"),
            tests=args.tests,
            why=args.why,
            only_file=args.only_file,
            name=args.name,
            timeout=args.timeout,
        )
        if args.json:
            print(json.dumps({k: v for k, v in rec.items() if k != "diff"}, indent=2))
        else:
            print(
                f"staged {rec['id']} (tests {rec['test_status']}); the developer "
                f"applies it with `{APPLY_COMMAND} {rec['id']}` (todo {rec['todo']})"
            )
        return 0
    if sub == "stage":
        if not args.name:
            raise ValueError("give NAME")
        if args.repo or args.diff or args.tests or args.only_file:
            raise ValueError("--repo, --diff, --tests and --only-file are for patch")
        raw = (
            args.value_file.read_text(encoding="utf-8")
            if args.value_file
            else args.value
        )
        if raw is None and not args.remove:
            raise ValueError("give --value or --value-file")
        value = json.loads(raw) if raw is not None else None
        test = (
            json.loads(args.test_file.read_text(encoding="utf-8"))
            if args.test_file
            else None
        )
        rec = stage(
            paths,
            args.kind,
            args.name,
            value,
            why=args.why,
            remove=args.remove,
            client=args.client,
            test=test,
        )
        if args.json:
            print(json.dumps(rec, indent=2))
        else:
            print(
                f"staged {rec['id']}; the developer applies it with "
                f"`{APPLY_COMMAND} {rec['id']}` (todo {rec['todo']})"
            )
        return 0
    if sub == "list":
        from workgraph.agents.mcp_stage import list_staged

        recs, mcp = list_proposals(paths), list_staged(paths)
        if args.json:
            print(json.dumps({"proposals": recs, "mcp": mcp}, indent=2))
            return 0
        for r in recs:
            extra = f" [tests {r['test_status']}]" if r["kind"] == "patch" else ""
            print(
                f"{r['id']:36} {r['op']:6} by {r.get('staged_by', '?')} "
                f"{r.get('staged_at', '')}  {r['why'][:60]}{extra}"
            )
        for m in mcp:
            print(
                f"{'mcp-' + m['name']:36} {m['op']:6} by {m.get('staged_by', '?')} "
                "(apply: workgraph agents mcp apply-pending)"
            )
        if not recs and not mcp:
            print("nothing staged")
        return 0
    if sub == "show":
        rec = get(paths, args.id)
        if rec["kind"] == "patch":
            from workgraph.agents.patch_stage import describe

            print("\n".join(describe(rec)))
            return 0 if rec["test_status"] != "failed" else 1
        print(f"{rec['id']}: {rec['op']} {rec['kind']} {rec['name']} — {rec['why']}")
        print("\n".join(diff_lines(paths, plan(paths, [rec]))) or "(no difference)")
        for cmd in test_commands(rec):
            print(f"  test runs: {cmd}")
        results = run_tests(paths, rec) if args.run_tests else []
        _print_tests(results)
        return 1 if any(not t.ok for t in results) else 0
    if sub == "reject":
        rec = reject(paths, args.id)
        print(
            f"rejected {rec['id']} (kept in "
            f"{paths.display(proposals_dir(paths) / 'rejected')})"
        )
        return 0
    from workgraph.agents.terminal import ask as _ask
    from workgraph.agents.terminal import print_sync as _print_sync

    def confirm(
        recs: list[Record], lines: list[str], tests: dict[str, list[TestResult]]
    ) -> bool:
        for r in recs:
            print(
                f"{r['id']}: {r['op']} {r['kind']} {r['name']} "
                f"(by {r.get('staged_by')}) — {r['why']}"
            )
            for cmd in (
                [] if args.skip_tests or r["kind"] == "patch" else test_commands(r)
            ):
                print(f"  after yes, test runs in a sandbox: {cmd}")
        print("\n".join(lines) or "(no difference)")
        answer = (
            "y" if args.yes else (_ask(f"apply {len(recs)} proposal(s)? [y/N] ") or "")
        )
        return answer.strip().lower() in ("y", "yes")

    ctx = SyncContext(paths)
    done = apply(ctx, args.ids or None, confirm=confirm, skip_tests=args.skip_tests)
    print(f"applied: {', '.join(done) or 'nothing'}")
    if any(not d.startswith("patch-") for d in done):
        print(f"undo: workgraph agents restore {ctx.stamp} --yes")
        _print_sync(paths)
    return 0
