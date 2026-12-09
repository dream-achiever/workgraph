# SPDX-License-Identifier: Apache-2.0
"""graphify's always-on rule, once, in the central instructions.

``graphify <ide> install`` writes the same rule into *each repo* for *each IDE*
(``CLAUDE.md``/``AGENTS.md`` section, ``.cursor/rules/graphify.mdc``, ...).
workgraph centralises a repo's local agent files (``projects.py``), so those
copies left the repo and the developer had to run the install again, in every
repo, for every IDE. The rule is the same text everywhere and already says
"when ``graphify-out/graph.json`` exists", so it belongs in
``~/.agents/AGENTS.md``, which every client reads: this step writes it there
from the installed graphify package (it follows graphify upgrades) and removes
the block when graphify is not installed. ``projects.py`` drops graphify's
per-repo copies from the merged project instructions (``is_graphify_file`` and
``strip_graphify_section``), so nothing is said twice.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from workgraph.agents.context import SyncContext

START = "<!-- GRAPHIFY:START (managed by `workgraph agents sync`) -->"
END = "<!-- GRAPHIFY:END -->"
_BLOCK_RE = re.compile(r"<!-- GRAPHIFY:START.*?<!-- GRAPHIFY:END -->\n?", re.S)
RULE_FILE = "graphify/always_on/agents-md.md"
# Per-IDE rule files ``graphify <ide> install`` writes into a repo.
REPO_FILES = frozenset(
    {".cursor/rules/graphify.mdc", ".kiro/steering/graphify.md",
     ".agents/rules/graphify.md", ".github/instructions/graphify.instructions.md"}
)  # fmt: skip
# graphify's section in a shared file: "## graphify" up to the next "## " heading.
_SECTION_RE = re.compile(r"^## graphify[ \t]*\n.*?(?=^## |\Z)", re.S | re.M)
ROUTING = (
    "workgraph keeps this rule here for every repo and IDE: never run "
    "`graphify <ide> install` in a repo. Where the repo also has `.codegraph/`, "
    "use CodeGraph first for a precise symbol, caller or call-path question and "
    "graphify for a broad one.\n\n"
)


def _site_packages_roots(exe: Path) -> list[Path]:
    """Tool environments the ``graphify`` command may run from."""
    roots = [exe.resolve().parent.parent]
    try:
        first = exe.read_text(encoding="utf-8", errors="replace").split("\n", 1)[0]
    except OSError:
        first = ""
    if first.startswith("#!") and " " not in first.strip():
        roots.append(Path(first[2:].strip()).parent.parent)
    return list(dict.fromkeys(roots))


def packaged_rule(which: str | None = None) -> str | None:
    """graphify's own always-on text from the installed package, or None."""
    exe = which if which is not None else shutil.which("graphify")
    if not exe:
        return None
    for root in _site_packages_roots(Path(exe)):
        for path in sorted(root.glob(f"lib/python*/site-packages/{RULE_FILE}")):
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                return text
    return None


def block(rule: str) -> str:
    """graphify's text verbatim, with workgraph's routing line under its heading."""
    head, sep, rest = rule.partition("\n")
    if not sep:
        return f"{START}\n{rule}\n\n{ROUTING.rstrip()}\n{END}\n"
    return f"{START}\n{head}\n\n{ROUTING}{rest.lstrip()}\n{END}\n"


def sync_graphify_rule(ctx: SyncContext, which: str | None = None) -> None:
    source = ctx.paths.instructions
    if not source.is_file() or source.is_symlink():
        return
    old = source.read_text(encoding="utf-8")
    rule = packaged_rule(which)
    if rule is None:
        new = _BLOCK_RE.sub("", old)
        state = "graphify not installed: no rule"
    else:
        text = block(rule)
        if _BLOCK_RE.search(old):
            new = _BLOCK_RE.sub(lambda _m: text, old, count=1)
        else:
            new = old.rstrip("\n") + "\n\n" + text
        state = "rule in ~/.agents/AGENTS.md"
    if new != old and ctx.write_text(source, new):
        ctx.change("graphify: always-on rule in ~/.agents/AGENTS.md")
    ctx.log(f"{'graphify':10} {state}")


def is_graphify_file(rel: str, text: str) -> bool:
    """A per-repo rule file ``graphify <ide> install`` wrote (covered centrally)."""
    return rel in REPO_FILES and "graphify-out" in text


def strip_graphify_section(text: str) -> str:
    """``text`` without graphify's ``## graphify`` section (covered centrally)."""
    return _SECTION_RE.sub("", text)
