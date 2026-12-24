# SPDX-License-Identifier: Apache-2.0
"""Keep only bookmarked pages and videos that serve your goals (``goal_only``).

With ``goal_only`` on in the study config, the bookmark reader
(``bookmarks_read``) asks ``Judge.verdict`` about each page or video it read:

- ``keep``: the page names a goal topic (word score at least ``RELEVANT``),
  or its meaning is close to a goal topic (``siteindex_semantic``: title and
  start of the text or transcript, mapped similarity at least ``FIT_MIN``);
- ``off-goal``: the meaning is far from every goal: not saved, looked at
  again after ``bookmarks_readers.RETRY['off-goal']`` days (goals change);
- ``goal-check``: the word score is low and no embedding model may run now
  (outside the model hours, or none installed): not saved, tried again the
  next day.

The word score alone is not enough: it reads mostly the title, so "Word Break
Editorial" scored 0.1 for a DSA goal (measured 2026-12-11, 243 of 286 read
bookmarks under 0.1). Without goals, or with ``goal_only`` off, there is no
judge and everything is kept as before.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import score

KEEP, OFF, WAIT = "keep", "off-goal", "goal-check"
# mapped similarity (0 = the median of your indexed pages, 1 = their 95th
# percentile) a page must reach to count as on-goal by meaning
FIT_MIN = 0.3

Embed = Callable[[list[str]], list[list[float]]]


class Judge:
    """Decides one read page at a time; the embedding model starts lazily."""

    def __init__(
        self,
        paths: HubPaths,
        goals: list[Any],
        model: str = "",
        embedder: Callable[..., tuple[Embed | None, str, str]] | None = None,
    ) -> None:
        self.paths = paths
        self.goals = goals
        self.model = model
        self._embedder = embedder
        self._sem: Any = None
        self._embed: Embed | None = None
        self._tried = False
        self.why_not = ""

    def _meaning(self) -> bool:
        if self._tried:
            return self._embed is not None
        self._tried = True
        from workgraph.agents.study.siteindex import semantic

        embed, model, why = (self._embedder or semantic.embedder)(
            self.paths, self.model
        )
        if embed is None:
            self.why_not = why
            return False
        try:
            sem = semantic.Semantic.load(self.paths, model)
            if sem.ensure_topics(self.goals, embed):
                sem.save(self.paths)
        except Exception as exc:  # the model failed: judge by words only
            report.exception("study", "_meaning", exc, expected=report.MODEL_ERRORS)
            self.why_not = f"embedding failed: {type(exc).__name__}"
            return False
        self._sem, self._embed = sem, embed
        return True

    def verdict(self, url: str, title: str, text: str, kind: str = "page") -> str:
        """``keep``, ``off-goal`` or ``goal-check`` for one read page."""
        return str(self.fit(url, title, text, kind)["verdict"])

    def fit(
        self,
        url: str,
        title: str,
        text: str,
        kind: str = "page",
        meaning_only: bool = False,
    ) -> dict[str, Any]:
        """The verdict with its evidence: ``words`` (best word score),
        ``meaning`` (mapped similarity, None when not measured), ``goal``.

        ``meaning_only``: a goal word is not enough to keep it; only the
        meaning check does (``goal-check`` while no model may run). One word
        in a video title ("AI agents" in an advert) scores as high as a real
        talk on the topic (``talks_strict``)."""
        title = score.clean_title(title)
        row = {"url": url, "title": title, "text": text, "kind": kind}
        w = score.best(score.page(self.goals, row))
        out: dict[str, Any] = {
            "verdict": KEEP,
            "words": round(w.content, 2),
            "meaning": None,
            "goal": w.goal,
        }
        if w.content >= score.RELEVANT and not meaning_only:
            return out
        if not self._meaning():
            return out | {"verdict": WAIT}
        from workgraph.agents.study.siteindex import semantic

        assert self._embed is not None and self._sem is not None
        try:
            vec = semantic._norm(
                list(self._embed([semantic.page_text(title, [], text)])[0])
            )
        except Exception as exc:
            report.exception("study", "fit", exc, expected=report.MODEL_ERRORS)
            self.why_not = f"embedding failed: {type(exc).__name__}"
            self._embed = None
            return out | {"verdict": WAIT}
        sims = [(self._sem.best_sim(g, vec), g.name) for g in self.goals]
        got = [(v, n) for v, n in sims if v is not None]
        if not got:
            return out | {"verdict": WAIT}  # no goal topic has a vector yet
        sim, name = max(got)
        m = round(self._sem.mapped(sim), 2)
        return out | {"verdict": KEEP if m >= FIT_MIN else OFF, "meaning": m,
                      "goal": name}  # fmt: skip


def judge(
    paths: HubPaths,
    cfg: Any = None,
    always: bool = False,
    deadline: float | None = None,
) -> Judge | None:
    """The judge for this run, or None when ``goal_only`` is off (unless
    ``always``: a preview) or there are no goals (every page is kept).
    ``deadline`` (``time.monotonic()``): no embedding call waits past it
    (``siteindex_semantic.embedder``); the verdict is then ``goal-check``."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import frontier

    try:
        cfg = cfg or cfgmod.load(paths)
    except (OSError, ValueError):
        return None
    if not (always or getattr(cfg, "goal_only", False)):
        return None
    goals = frontier.for_run(paths, cfg)
    if not goals:
        return None
    models = getattr(cfg, "models", {}) or {}
    embedder = None
    if deadline is not None:
        import functools

        from workgraph.agents.study.siteindex import semantic

        embedder = functools.partial(semantic.embedder, deadline=deadline)
    return Judge(paths, goals, str(models.get("embedder") or ""), embedder)


def preview(paths: HubPaths, j: Judge, limit: int = 0) -> dict[str, Any]:
    """What ``goal_only`` would keep, without changing anything: every read
    bookmark (title and saved text) and every unread bookmarked video (its
    title only: no transcript yet). ``limit`` caps the items (0 = all)."""
    import json as _json

    from workgraph.agents.study.browser import bookmarks, bookmarks_read
    from workgraph.agents.study.learnsites import sites

    state = bookmarks_read.load(paths)["pages"]
    rows: list[dict[str, Any]] = []
    for url, row in bookmarks.items(paths, "study"):
        if row.get("type") not in bookmarks.READ_TYPES:
            continue
        s = state.get(url) or {}
        title, text, src = str(row.get("title") or ""), "", "title"
        if s.get("status") == "ok":
            try:
                saved = _json.loads(sites._file(paths, url).read_text())
            except (OSError, ValueError):
                continue
            title = str(saved.get("title") or title)
            text, src = str(saved.get("text") or ""), "text"
        elif row.get("type") != "video":
            continue  # an unread page is judged when it is read
        f = j.fit(url, title, text, str(row.get("type") or "page"))
        rows.append(f | {"url": url, "title": title[:100], "type": row.get("type"),
                         "from": src})  # fmt: skip
        if limit and len(rows) >= limit:
            break
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return {"counts": counts, "rows": rows, "why_not": j.why_not, "fit_min": FIT_MIN}
