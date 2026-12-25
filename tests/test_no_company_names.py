# SPDX-License-Identifier: Apache-2.0
"""Shared code names no company, team or private repo (AGENTS.md: workgraph is for
any developer). A developer's own names belong in their config, for example the
guard rule pack (docs/guard-pack.md).

The names are kept as hashes so this test does not put them in the repo itself.
To add a name, append what this prints (lower case; keep a name's hyphens)::

    python3 -c "import hashlib;print(hashlib.sha256(b'name').hexdigest()[:16])"

A name that is also a common lower-case word goes in ``CASED`` instead, hashed with
its capitals (``b'Name'``): only that exact spelling is refused, so the generic word
stays usable.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

BANNED = frozenset({
    "ad954419e17a945c", "3ed9243dad7b839d", "ecddf9a511a725f5", "3483350bb511b92a",
    "855d87588742d270", "2b1da9c840074a35", "6c74e4925b801df1", "81673a9b806892d3",
    "ff6fc7f1e4e2a732", "3f2952616a60ef2f", "0240f57ef80d39dd",
})  # fmt: skip

# Proper nouns matched with their exact case: the lower-case word is generic
# (a regex word in career/stories.py, prose elsewhere) and stays allowed.
CASED = frozenset({"268286d2ef7573e0"})  # fmt: skip

# (file under src/, hashed name): a public catalog entry, not a private name.
ALLOWED = frozenset({
    # study/siteindex/company_blogs.py: a public engineering blog in the catalog
    ("workgraph/agents/study/siteindex/company_blogs.py", "2b1da9c840074a35"),
})  # fmt: skip

_TOKEN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
_WORD = re.compile(r"[A-Za-z0-9]+")


def _digest(word: str) -> str:
    return hashlib.sha256(word.encode()).hexdigest()[:16]


def _hits(text: str) -> set[str]:
    """Banned hashes of every word and run of up to 3 joined words in ``text``."""
    found: set[str] = set()
    for token in _TOKEN.findall(text.lower()):
        parts = re.split(r"[-_]", token)
        for i in range(len(parts)):
            for j in range(i + 1, min(i + 3, len(parts)) + 1):
                h = _digest("-".join(parts[i:j]))
                if h in BANNED:
                    found.add(h)
    found.update(h for h in map(_digest, _WORD.findall(text)) if h in CASED)
    return found


def test_the_matcher_finds_words_and_joined_names() -> None:
    assert _hits("x " + "f" + "mp" + "-mongo-prod y") == {"ad954419e17a945c"}
    assert _hits("CAMPAIGN_AI_DLC".replace("_", "-")) == {"3ed9243dad7b839d"}
    assert _hits("acme-mongo-prod tmp fmpx") == set()
    word = "camp" + "aign"
    assert _hits(f"x {word}-dps y") == {"3f2952616a60ef2f"}
    assert _hits(f"{word}_type_skills") == {"0240f57ef80d39dd"}
    assert _hits(f"the {word.title()}'s config") == {"268286d2ef7573e0"}
    assert _hits(f"a {word} id, {word} tools") == set()


def test_no_company_names_in_src() -> None:
    bad = []
    for path in sorted(SRC.rglob("*")):
        if not path.is_file() or path.suffix in {".pyc", ".png", ".icns", ".ico"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(SRC).as_posix()
        for h in _hits(text):
            if (rel, h) not in ALLOWED:
                bad.append(f"{rel}: name {h}")
    assert bad == [], "company names in shared code (move them to user config):\n" + (
        "\n".join(bad)
    )


def test_allowlist_entries_are_still_needed() -> None:
    for rel, h in ALLOWED:
        assert h in _hits((SRC / rel).read_text(encoding="utf-8")), rel
