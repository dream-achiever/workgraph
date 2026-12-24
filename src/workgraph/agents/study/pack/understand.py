# SPDX-License-Identifier: Apache-2.0
""" "Understand it first": the two-minute core every concept opens with.

Long, dense explanations are hard to follow and are forgotten by the next day.
Each pack therefore starts with a short core built for understanding:

- the big idea in one plain sentence;
- the story that makes the concept necessary: the problem, the obvious fix a
  smart beginner tries, why that fix breaks, and the idea that removes the break
  (a learner who keeps this story can re-invent the concept instead of
  recalling it);
- one everyday picture, with where the picture stops being true;
- exactly three things to keep, each a cause and its effect, not a fact;
- one "explain it back" question to answer aloud without looking.

Local models drift from any prompt, so a deterministic gate (:func:`problems`)
checks the core: every field present, short sentences, abbreviations spelled
out, few numbers and only numbers the checked explanation already gives. The
writer gets one retry with the gate's complaints; when it still fails, the
missing parts come from the checked primer (:func:`fallback`), so a pack never
opens with an empty or unreadable summary.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any

from workgraph.agents.hub.llm import MODEL_ERRORS, Chat, Log, _json_call, strs
from workgraph.agents.study.pack.check import failed

TITLE = "Understand it first"
TUTOR_LINE = (
    "**Reason it out:** `workgraph agents study tutor` asks you the questions "
    "behind this story, one at a time, with hints instead of answers."
)
STORY = ("problem", "naive", "breaks", "fix")
TEXT_FIELDS = ("big_idea", *STORY, "analogy", "analogy_limit", "explain_back")
LIMITS = {  # words per field
    "big_idea": 30,
    "problem": 40,
    "naive": 30,
    "breaks": 40,
    "fix": 40,
    "analogy": 40,
    "analogy_limit": 30,
    "explain_back": 35,
}
KEEP = 3
KEEP_WORDS = 18
KEEP_MIN_WORDS = 7  # a cause and its effect is a sentence, not a noun phrase
SENTENCE_WORDS = 25
MAX_NUMBERS = 2
SOURCE_CHARS = 5000
# Abbreviations a programmer reads without a definition.
KNOWN = frozenset(
    {
        *("AI", "API", "CPU", "GPU", "RAM", "ID", "HTTP", "HTTPS", "URL", "JSON"),
        *("SQL", "UI", "OS", "IO", "PDF", "CSV", "XML", "HTML", "CSS", "TCP"),
        *("UDP", "IP", "DNS", "SSD", "HDD", "OK"),
    }
)
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{1,6}s?\b")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_CAUSE = re.compile(r"\b(so|because|therefore|which means|that is why)\b", re.I)
_WHY = re.compile(
    r"\b(why|what (happens|breaks|would|goes wrong)|how would|when would)\b", re.I
)

CORE = """Concept: {concept}

A learner read the explanation below and could not follow it, and by the next
day remembered nothing. Rewrite its heart so they UNDERSTAND it in two minutes
and could re-invent it tomorrow from the problem alone, without notes.

Write for a programmer who has never met this topic:
- plain words; sentences under 20 words; one idea per sentence;
- spell out every abbreviation on first use, like "KV (key-value)";
- when a technical word is unavoidable, say what it means in plain words the
  first time, like "prefill (reading the whole history again)";
- at most 2 different numbers in total, only numbers the explanation gives;
- no new facts beyond the explanation; fix anything in it that is wrong.

Reply with one JSON object and nothing else:
{{
 "big_idea": "one sentence: what it does and which problem it removes",
 "problem": "a concrete situation where the pain shows (who waits for what)",
 "naive": "the obvious fix a smart beginner would try first",
 "breaks": "exactly why that obvious fix fails",
 "fix": "how {concept} removes that failure",
 "analogy": "one everyday picture of the idea",
 "analogy_limit": "where that picture stops being true",
 "keep": ["exactly 3 full sentences, 7-15 words each, each a cause and its
          effect joined by 'so' or 'because', like 'An index is sorted, so a
          lookup skips most rows.'"],
 "explain_back": "one question to answer aloud without looking that asks WHY, not what"
}}

The explanation:
{source}
"""

FIX = """
Your last reply broke these rules; keep what was right and fix only these:
{problems}
"""

MIN_CHARS = 12  # a story step is a sentence: Ollama's grammar refuses less

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{f: {"type": "string", "minLength": MIN_CHARS} for f in TEXT_FIELDS},
        "keep": {
            "type": "array",
            "items": {"type": "string", "minLength": MIN_CHARS},
            "minItems": 1,
        },
    },
    "required": [*TEXT_FIELDS, "keep"],
}


def _words(text: str) -> int:
    return len(text.split())


def _numbers(text: str) -> set[str]:
    # "64 000" and "64,000" are the same number as "64000"
    text = re.sub("(?<=\\d)[ ,\u00a0\u202f\u2009](?=\\d{3}\\b)", "", text)
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def _text(core: dict[str, Any]) -> str:
    return " ".join(
        [*(str(core.get(f) or "") for f in TEXT_FIELDS), *strs(core.get("keep"))]
    )


def _unspelled(text: str, concept: str = "") -> list[str]:
    spelled = text + " " + concept
    return [
        acr
        for acr in sorted({a.rstrip("s") for a in _ACRONYM.findall(text)})
        if acr not in KNOWN and not re.search(rf"\b{acr}s? \(|\({acr}s?\)", spelled)
    ]


def _initials(words: list[str], acr: str) -> bool:
    return len(words) == len(acr) and all(
        w[0].lower() == c.lower() for w, c in zip(words, acr, strict=True)
    )


def expansions(source: str) -> dict[str, str]:
    """Abbreviations the source spells out: "key-value (KV)" or "KV (key-value)"
    (the words' initials must match the letters)."""
    out: dict[str, str] = {}
    split = re.compile(r"[\s\-\u2011]+")
    pairs = [
        (m.group(2), [w for w in split.split(m.group(1)) if w][-len(m.group(2)) :])
        for m in re.finditer(
            r"((?:[A-Za-z]+[\s\-\u2011]+){1,6})\(([A-Z][A-Z0-9]{1,6})s?\)", source
        )
    ] + [
        (m.group(1), [w for w in split.split(m.group(2)) if w])
        for m in re.finditer(
            r"\b([A-Z][A-Z0-9]{1,6})s? \(([A-Za-z][^()]{2,40})\)", source
        )
    ]
    for acr, words in pairs:
        if _initials(words, acr):
            out.setdefault(acr, " ".join(words))
    return out


def spell_out(core: dict[str, Any], source: str, concept: str = "") -> dict[str, Any]:
    """Spell out, on first use, each abbreviation the source explains (the
    writer often ignores this rule; the source already has the words)."""
    known = expansions(source)
    out = dict(core)
    for acr in _unspelled(_text(core), concept):
        if acr not in known:
            continue
        for f in TEXT_FIELDS:  # the order a reader meets them
            value = str(out.get(f) or "")
            if re.search(rf"\b{acr}\b", value):
                out[f] = re.sub(
                    rf"\b{acr}(s?)\b", rf"{acr}\1 ({known[acr]})", value, count=1
                )
                break
    return out


def problems(core: dict[str, Any], source: str = "", concept: str = "") -> list[str]:
    """Why ``core`` is not yet easy to understand; empty when it passes."""
    out = []
    for f in TEXT_FIELDS:
        value = str(core.get(f) or "").strip()
        if not value:
            out.append(f'"{f}" is missing')
        elif _words(value) > LIMITS[f]:
            out.append(f'"{f}" has {_words(value)} words; at most {LIMITS[f]}')
        for sentence in _SENTENCE.split(value):
            if _words(sentence) > SENTENCE_WORDS:
                out.append(
                    f'"{f}" has a {_words(sentence)}-word sentence; split it '
                    f"(at most {SENTENCE_WORDS} words)"
                )
                break
    keep = strs(core.get("keep"))
    if len(keep) != KEEP:
        out.append(f'"keep" has {len(keep)} items; exactly {KEEP}')
    for i, k in enumerate(keep, 1):
        if _words(k) > KEEP_WORDS:
            out.append(f"keep item {i} has {_words(k)} words; at most {KEEP_WORDS}")
        elif _words(k) < KEEP_MIN_WORDS or not _CAUSE.search(k):
            out.append(
                f"keep item {i} must be a full sentence ({KEEP_MIN_WORDS}+ words): "
                "a cause and its effect joined by 'so' or 'because'"
            )
    back = str(core.get("explain_back") or "")
    if back and not (back.rstrip().endswith("?") and _WHY.search(back)):
        out.append('"explain_back" must be a question that asks why (ends with "?")')
    text = _text(core)
    out += [
        f'spell out "{acr}" on first use, like "{acr} (...)"'
        for acr in _unspelled(text, concept)
    ]
    nums = _numbers(text)
    if len(nums) > MAX_NUMBERS:
        out.append(f"{len(nums)} different numbers; at most {MAX_NUMBERS}")
    if source:
        unknown = sorted(nums - _numbers(source + " " + concept) - {"1", "2", "3"})
        if unknown:
            out.append("numbers the explanation does not give: " + ", ".join(unknown))
    return out


def _block(md: str, name: str) -> str:
    """The raw text under the heading ``name`` (lines kept)."""
    m = re.search(
        rf"^#{{2,4}}\s+{name}\s*$(.*?)(?=^#{{2,4}}\s|\Z)", md, re.M | re.S | re.I
    )
    return m.group(1) if m else ""


def _section(md: str, name: str) -> str:
    return " ".join(_block(md, name).split())


def _first(text: str, n: int = 1) -> str:
    text = re.sub(r"[*_`]", "", text)
    parts = [p for p in _SENTENCE.split(text.strip()) if p]
    return " ".join(parts[:n])


def fallback(pack: dict[str, Any]) -> dict[str, Any]:
    """A core cut from the checked primer and outline (no model).

    Used to fill what the writer could not produce, so the core is never empty
    when the pack has any explanation at all.
    """
    md = checked_primer(pack)
    problem = _section(md, "The problem")
    idea = _section(md, "The idea")
    analogy = re.search(r"\*\*Analogy:?\*\*:?\s*([^*]+?)(?:\*|$)", idea)
    limit = re.search(r"(?:\*Stops being true\*|stops being true)[^.]*\.", idea, re.I)
    steps = re.findall(r"^\s*\d+[.)]\s+(.+)$", _block(md, "Mental model"), re.M)
    keep = (
        strs(pack.get("key_points"))[:KEEP]
        or [_first(x) for x in strs(pack.get("pitfalls"))[:KEEP]]
        or [_first(re.sub(r"[*_`]", "", x)) for x in steps[:KEEP]]
    )
    sentences = [s for s in _SENTENCE.split(re.sub(r"[*_`]", "", problem).strip()) if s]

    used = sentences[:2]  # the problem's own sentences never tell another step

    def pick(pattern: str) -> str:
        return next(
            (s for s in sentences if s not in used and re.search(pattern, s, re.I)),
            "",
        )

    core = {
        "big_idea": str(pack.get("one_liner") or "") or _first(idea),
        "problem": " ".join(used),
        "naive": pick(r"naive|obvious|simple (fix|solution)|first try"),
        "breaks": pick(r"break|fail|drop|miss|not shared|cannot|can't|only if"),
        "fix": _first(re.sub(r"\*\*Analogy.*", "", idea, flags=re.S), 2),
        "analogy": _first(analogy.group(1)) if analogy else "",
        "analogy_limit": limit.group(0).strip(" *") if limit else "",
        "keep": keep,
        "explain_back": f"Why does {pack.get('title') or pack.get('concept')} "
        "need to exist? What would break without it?",
    }
    return core


def _merge(best: dict[str, Any], spare: dict[str, Any]) -> dict[str, Any]:
    out = dict(best)
    for f in TEXT_FIELDS:
        if not str(out.get(f) or "").strip() and spare.get(f):
            out[f] = spare[f]
    if len(strs(out.get("keep"))) < KEEP:
        have = strs(out.get("keep"))
        out["keep"] = (have + [k for k in strs(spare.get("keep")) if k not in have])[
            :KEEP
        ]
    return out


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    core: dict[str, Any] = {
        f: " ".join(str(data.get(f) or "").split()) for f in TEXT_FIELDS
    }
    core["keep"] = strs(data.get("keep"))[: KEEP + 2]
    return core


def checked_primer(pack: dict[str, Any]) -> str:
    """The primer's text, or "" when it failed checking: the core is never
    cut from a primer whose errors are still open."""
    primer = pack.get("primer")
    if not isinstance(primer, dict) or failed(primer):
        return ""
    return str(primer.get("answer_md") or "")


def primer_sha(pack: dict[str, Any]) -> str:
    """Fingerprint of the primer text a core may use ("" = none usable)."""
    md = checked_primer(pack)
    return hashlib.sha256(md.encode("utf-8")).hexdigest()[:16] if md else ""


def stale(pack: dict[str, Any]) -> bool:
    """The pack's core was cut from a primer that has since changed or failed
    checking. A core written before the fingerprint was recorded is stale only
    when its primer now fails (it was cut from that primer)."""
    core = pack.get("understand")
    if not isinstance(core, dict) or not core:
        return False
    if "primer_sha" not in core:
        primer = pack.get("primer")
        return (
            isinstance(primer, dict)
            and bool(primer.get("answer_md"))
            and failed(primer)
        )
    return core.get("primer_sha") != primer_sha(pack)


def source_of(pack: dict[str, Any]) -> str:
    """The checked text the core is cut from: the primer, else the outline
    (only answers that passed checking)."""
    md = checked_primer(pack)
    if not md:
        md = "\n".join(
            [
                str(pack.get("one_liner") or ""),
                str(pack.get("why_it_matters") or ""),
                *(f"- {p}" for p in strs(pack.get("key_points"))),
                *(
                    f"Q: {q.get('q', '')}\nA: {q.get('tldr', '')}"
                    for q in pack.get("questions") or []
                    if isinstance(q, dict) and not failed(q)
                ),
            ]
        )
    return md.strip()[:SOURCE_CHARS]


SCAFFOLD = ("problem", "naive", "breaks", "fix", "analogy", "analogy_limit")
MAX_TRIES = 3  # background attempts at a core whose story is still incomplete

FILL = """Concept: {concept}

A two-minute explanation of this concept is missing some parts. Write ONLY
these parts, for a programmer who has never met the topic; plain words,
sentences under 20 words, no numbers and no facts beyond the explanation:
{wanted}

What is already written (do not repeat it in other words):
{have}

The explanation:
{source}

Reply with one JSON object with exactly these keys and nothing else.
"""

WANT = {
    "problem": "a concrete situation where the pain shows (who waits for what)",
    "naive": "the obvious fix a smart beginner would try first",
    "breaks": "exactly why that obvious fix fails (a cause, not the problem again)",
    "fix": "how the concept removes that failure",
    "analogy": "one everyday picture of the idea",
    "analogy_limit": "where that picture stops being true",
}


def missing(core: dict[str, Any]) -> list[str]:
    """Story fields that are empty or only repeat another field."""
    out = [f for f in SCAFFOLD if not str(core.get(f) or "").strip()]
    for a, b in (("breaks", "problem"), ("fix", "naive"), ("analogy", "fix")):
        if a not in out and _same(str(core.get(a) or ""), str(core.get(b) or "")):
            out.append(a)
    return out


def fill(
    chat: Chat,
    models: Sequence[str],
    system: str,
    core: dict[str, Any],
    concept: str,
    source: str,
    log: Log,
) -> dict[str, Any]:
    """``core`` with its missing story fields written by the first model of
    ``models`` that can; a field that breaks the rules on its own is not kept."""
    core = dict(core)
    for model in models:
        want = missing(core)
        if not want:
            break
        have = "\n".join(
            f"- {f}: {core[f]}" for f in TEXT_FIELDS if str(core.get(f) or "").strip()
        )
        schema = {
            "type": "object",
            "properties": {f: {"type": "string", "minLength": MIN_CHARS} for f in want},
            "required": want,
        }
        user = FILL.format(
            concept=concept,
            wanted="\n".join(f'- "{f}": {WANT[f]}' for f in want),
            have=have or "(nothing yet)",
            source=source,
        )
        try:
            data = _json_call(chat, model, system, user, 600, schema)
        except MODEL_ERRORS as exc:
            log(f"  understand: {model} could not fill {', '.join(want)} ({exc})")
            continue
        for f in want:
            value = " ".join(str(data.get(f) or "").split())
            trial = {**core, f: value}
            broken = _field_broken(trial, f, source)
            if value and f not in missing(trial) and not broken:
                core[f] = value
        log(f"  understand: {model} filled {len(want) - len(missing(core))} part(s)")
    return core


def _field_broken(core: dict[str, Any], field: str, source: str) -> bool:
    return any(p.startswith(f'"{field}"') for p in problems(core, source)) or bool(
        _numbers(str(core.get(field) or "")) - _numbers(source) - {"1", "2", "3"}
    )


def write(
    chat: Chat,
    writer: str,
    system: str,
    pack: dict[str, Any],
    log: Log,
    helpers: Sequence[str] = (),
) -> dict[str, Any]:
    """The pack's core: written, gated, retried once, gaps filled by the
    ``helpers`` (other local models), then from the primer.

    The result carries ``problems`` (what still fails the gate, usually empty),
    ``from`` ("model", "model+primer" or "primer") and ``tries`` (how often a
    core with an incomplete story was attempted).
    """
    concept = str(pack.get("concept") or pack.get("title") or "")
    source = source_of(pack)
    spare = fallback(pack)
    if not source:
        return {}
    user = CORE.format(concept=concept, source=source)
    best: dict[str, Any] | None = None
    best_issues: list[str] = []
    for model in [writer, *[h for h in helpers if h != writer][:1]]:
        for attempt in range(2):
            try:
                data = _json_call(chat, model, system, user, 1200, SCHEMA)
            except MODEL_ERRORS as exc:
                log(f"  understand: {model} failed ({str(exc)[:80]})")
                break
            core = spell_out(_clean(data), source, concept)
            issues = problems(core, source, concept)
            if best is None or len(issues) < len(best_issues):
                best, best_issues = core, issues
            if not issues:
                break
            log(
                f"  understand: {len(issues)} rule(s) broken; asking once more"
                if not attempt
                else f"  understand: still {len(issues)} rule(s) broken"
            )
            user = CORE.format(concept=concept, source=source) + FIX.format(
                problems="\n".join(f"- {p}" for p in issues)
            )
        if best is not None:
            break
    if best is not None and missing(best):
        best = fill(chat, [writer, *helpers], system, best, concept, source, log)
    if best is None:
        core, origin = spare, "primer"
    else:
        merged = _merge(best, spare)
        origin = "model" if merged == best else "model+primer"
        core = merged
    # an item that breaks the rules alone (an invented number, a bare fact) is
    # left out: "keep" is what you remember, so it must be true and a reason
    core["keep"] = [k for k in strs(core.get("keep")) if keep_ok(k, source, concept)][
        :KEEP
    ]
    core["problems"] = problems(core, source, concept)
    core["from"] = origin
    core["primer_sha"] = primer_sha(pack)
    old = pack.get("understand") if isinstance(pack.get("understand"), dict) else {}
    core["tries"] = int((old or {}).get("tries", 0)) + 1 if missing(core) else 0
    return core


def needs_retry(pack: dict[str, Any]) -> bool:
    """The core's story is incomplete and it was tried fewer than MAX_TRIES times."""
    core = pack.get("understand")
    return (
        isinstance(core, dict)
        and ("tries" in core or "from" in core)  # written by ``write``
        and bool(missing(core))
        and int(core.get("tries", 1)) < MAX_TRIES
    )


def keep_ok(item: str, source: str = "", concept: str = "") -> bool:
    """One "keep" item passes the gate on its own: a cause and its effect, of
    a sane length, and no number the explanation does not give."""
    n = _words(item)
    if n > KEEP_WORDS or n < KEEP_MIN_WORDS or not _CAUSE.search(item):
        return False
    if source:
        known = _numbers(source + " " + concept) | {"1", "2", "3"}
        if _numbers(item) - known:
            return False
    return True


def _same(a: str, b: str) -> bool:
    norm = [re.sub(r"[^a-z0-9]+", " ", x.lower()).strip() for x in (a, b)]
    return bool(norm[0] and norm[1]) and (norm[0] in norm[1] or norm[1] in norm[0])


def usable(core: object) -> bool:
    """Enough of the core to show it instead of the old overview: the big idea
    and something to hold on to (items to keep, or the story's problem and
    idea)."""
    if not isinstance(core, dict) or not str(core.get("big_idea") or "").strip():
        return False
    story = all(str(core.get(f) or "").strip() for f in ("problem", "fix"))
    return bool(strs(core.get("keep"))) or story


def markdown(core: dict[str, Any]) -> str:
    """The core as Markdown (no heading): notes, page, cards and reader use it."""
    if not usable(core):
        return ""
    c = {f: str(core.get(f) or "").strip() for f in TEXT_FIELDS}
    lines = [f"**The big idea:** {c['big_idea']}", ""]
    story = [
        (label, c[f])
        for label, f in (
            ("The problem", "problem"),
            ("The obvious fix", "naive"),
            ("Why it breaks", "breaks"),
            ("The idea", "fix"),
        )
        if c[f]
    ]
    kept: list[tuple[str, str]] = []
    for label, text in story:  # a step that repeats one before it says nothing
        if not any(_same(text, t) for _, t in kept):
            kept.append((label, text))
    story = kept
    if story:
        lines += ["**The story** (keep this, and you can rebuild the rest):", ""]
        lines += [
            f"{i}. **{label}:** {text}" for i, (label, text) in enumerate(story, 1)
        ]
        lines.append("")
    if c["analogy"]:
        lines.append(
            f"**Picture it:** {c['analogy']}"
            + (
                f" *Where the picture stops working:* {c['analogy_limit']}"
                if c["analogy_limit"]
                else ""
            )
        )
        lines.append("")
    keep = strs(core.get("keep"))[:KEEP]
    if keep:
        n = f"these {len(keep)}" if len(keep) > 1 else "this"
        lines += [f"**Keep {n}:**", ""]
        lines += [f"{i}. {k}" for i, k in enumerate(keep, 1)]
        lines.append("")
    if c["explain_back"]:
        lines += [
            f"**Explain it back** (aloud, without looking, before you read on): "
            f"{c['explain_back']}",
            "",
        ]
    lines.append(TUTOR_LINE)
    return "\n".join(lines).rstrip() + "\n"


COVERED = ("The problem", "The idea")  # the core's story already tells these


_DANGLING = re.compile(
    r"(?:\b(?:and|or|but|the|a|an|to|of|with|for|that|which|because|so|is|are)"
    r"|[,(:;\u2013\u2014-])\s*$",
    re.I,
)


def trim_dangling(md: str) -> str:
    """``md`` without a sentence the writer stopped in the middle of (the model
    ran out of tokens): "...target <5 min for critical alerts) and" is cut
    back to its last full stop, or the line is dropped. Code is left alone."""
    text = md.rstrip()
    if not text or text.count("```") % 2 or text.endswith("```"):
        return md
    head, _, last = text.rpartition("\n")
    if not _DANGLING.search(last):
        return md
    stop = max(last.rfind(". "), last.rfind("? "), last.rfind("! "))
    kept = last[: stop + 1] if stop > 0 else ""
    out = (head + ("\n" + kept if kept else "")).rstrip()
    return out + "\n" if out else ""


def primer_text(pack: dict[str, Any]) -> str:
    """The primer as shown: without the parts the core already tells (no
    repeats inside a pack); the whole primer when the pack has no core."""
    md = trim_dangling(str((pack.get("primer") or {}).get("answer_md") or ""))
    if not usable(pack.get("understand")):
        return md
    for name in COVERED:
        md = re.sub(
            rf"^#{{2,4}}\s+{name}\s*$.*?(?=^#{{2,4}}\s|\Z)", "", md, flags=re.M | re.S
        )
    return md.strip() + "\n" if md.strip() else ""
