# SPDX-License-Identifier: Apache-2.0
"""Rules on request: ``~/.agents/rules/*.md`` beside the always-on core ``AGENTS.md``.

``AGENTS.md`` is loaded by every agent on every turn, so it keeps only the core.
Each other rule lives in ``~/.agents/rules/<slug>.md`` with front matter
``description:`` (when to read it). ``workgraph agents sync`` then:

- writes the ``RULES-INDEX`` block into ``AGENTS.md``: one line per rule,
  trigger then path, so every client (import, block or link) can reach it;
- for clients whose instructions are a rule file (Cursor ``cursor-rule``,
  VS Code ``vscode-prompt``), writes one on-request rule per file next to the
  central one: ``central-rule-<slug>.mdc`` with ``alwaysApply: false`` and the
  description (Cursor attaches it when relevant), or
  ``central-rule-<slug>.instructions.md`` with a description and no ``applyTo``.

No ``rules`` folder (or an empty one) = no change: today's behaviour.
Files are never deleted; a generated rule whose source is gone is reported.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.client_table import load_clients
from workgraph.agents.context import HubPaths, SyncContext

START = "<!-- RULES-INDEX:START (managed by `workgraph agents sync`) -->"
END = "<!-- RULES-INDEX:END -->"
_BLOCK_RE = re.compile(
    r"<!-- RULES-INDEX:START[^>]*-->.*?<!-- RULES-INDEX:END -->\n?", re.S
)
_FM_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
GENERATED = (
    "generated from ~/.agents/rules/{slug}.md by `workgraph agents sync`; "
    "edit that file instead"
)
PREFIX = "central-rule-"


@dataclass(frozen=True)
class Rule:
    slug: str
    description: str
    body: str


def _description(front: str) -> str:
    for line in front.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() == "description":
            value = value.strip()
            if value.startswith('"'):
                try:
                    return str(json.loads(value))
                except ValueError:
                    return value.strip('"')
            return value.strip("'")
    return ""


def load_rules(paths: HubPaths) -> list[Rule]:
    folder = paths.agents_dir / "rules"
    out: list[Rule] = []
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        text = path.read_text(encoding="utf-8")
        match = _FM_RE.match(text)
        desc = _description(match.group(1)) if match else ""
        body = text[match.end() :].lstrip("\n") if match else text
        # a rule without a trigger is unreachable on request: index it by its heading
        if not desc:
            first = next((ln for ln in body.splitlines() if ln.strip()), path.stem)
            desc = first.lstrip("# ").removeprefix("Rule: ")
        out.append(Rule(path.stem, desc, body.rstrip() + "\n"))
    return out


def index_block(rules: list[Rule]) -> str:
    lines = [
        START,
        "## Rules on request",
        "",
        "Read the file when its trigger matches "
        "(Cursor and VS Code attach them by description):",
        "",
    ]
    lines += [f"- {r.description} → `~/.agents/rules/{r.slug}.md`" for r in rules]
    return "\n".join([*lines, END]) + "\n"


def _yaml(value: str) -> str:
    return json.dumps(
        value, ensure_ascii=False
    )  # a JSON string is a valid YAML double-quoted scalar


def cursor_rule(rule: Rule) -> str:
    desc = f"{rule.description} ({GENERATED.format(slug=rule.slug)})"
    return f"---\ndescription: {_yaml(desc)}\nalwaysApply: false\n---\n\n{rule.body}"


def vscode_rule(rule: Rule) -> str:
    desc = f"{rule.description} ({GENERATED.format(slug=rule.slug)})"
    return f"---\ndescription: {_yaml(desc)}\n---\n\n{rule.body}"


def _write_index(ctx: SyncContext, rules: list[Rule]) -> None:
    source = ctx.paths.instructions
    if not source.is_file() or source.is_symlink():
        return
    old = source.read_text(encoding="utf-8")
    block = index_block(rules)
    if _BLOCK_RE.search(old):
        new = _BLOCK_RE.sub(lambda _m: block, old, count=1)
    else:
        new = old.rstrip("\n") + "\n\n" + block
    if ctx.write_text(source, new):
        ctx.change("rules: index in ~/.agents/AGENTS.md")


def _client_files(ctx: SyncContext, rules: list[Rule]) -> None:
    kinds = {
        "cursor-rule": (".mdc", cursor_rule),
        "vscode-prompt": (".instructions.md", vscode_rule),
    }
    slugs = {r.slug for r in rules}
    for client in load_clients(ctx.paths).values():
        kind, rel = client.instructions_kind, client.instructions_path
        if kind not in kinds or rel is None or not ctx.manages(client.name):
            continue
        suffix, render = kinds[kind]
        folder: Path = (ctx.paths.home / rel).parent
        changed = sum(
            ctx.write_text(folder / f"{PREFIX}{r.slug}{suffix}", render(r))
            for r in rules
        )
        if changed:
            ctx.change(
                f"rules: {changed} on-request rule(s) in {ctx.paths.display(folder)}"
            )
        for stale in (
            sorted(folder.glob(f"{PREFIX}*{suffix}")) if folder.is_dir() else []
        ):
            if stale.name[len(PREFIX) : -len(suffix)] not in slugs:
                ctx.warn(
                    f"rules: {ctx.paths.display(stale)} has no source in "
                    "~/.agents/rules; remove it by hand"
                )
        ctx.log(f"{'rules':10} {ctx.paths.display(folder)}: {len(rules)} on request")


def sync_rules(ctx: SyncContext) -> None:
    rules = load_rules(ctx.paths)
    if not rules:
        return
    _write_index(ctx, rules)
    _client_files(ctx, rules)
