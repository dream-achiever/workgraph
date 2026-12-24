# SPDX-License-Identifier: Apache-2.0
"""Optional reranker for notes search (ADR-0093 §2); off by default.

After fusion the best few chunks can be re-scored by a model that reads the
query and the chunk together (a cross-encoder), which orders close calls
better than either retriever. Two local ways, chosen with the study config
key ``kb_rerank``:

- ``"server"``: a llama.cpp ``llama-server`` started with a reranker model and
  ``--reranking``. Its README documents ``POST /v1/rerank`` (alias of
  ``/reranking``) taking ``{"model", "query", "documents"}`` and answering
  ``{"results": [{"index", "relevance_score"}, ...]}`` (Jina format). The URL
  comes from ``WORKGRAPH_RERANK_URL`` or ``kb_rerank_url`` and must be on
  loopback (``localmodels.runtime.loopback_url``).
- ``"model"``: the local chat model scores each of the top chunks 0-10 for
  relevance (one call each). Only through ``make_runtime``, so the model
  hours apply.

Ollama has no rerank API, so there is no Ollama mode. Any failure leaves the
fused order unchanged: reranking only ever improves an order, never blocks one.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from workgraph import report
from workgraph.agents.localmodels.runtime import loopback_url

MODES = ("off", "server", "model")
TOP = 10  # chunks re-scored per search
DOC_CHARS = 1500
SERVER_PORT = 8080  # llama-server's default port

# query, documents -> one relevance score per document (higher is better)
Rerank = Callable[[str, Sequence[str]], list[float]]
Post = Callable[[str, dict[str, Any], float], dict[str, Any]]
Chat = Callable[[str, str, str, int], str]


def _post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out = json.loads(resp.read().decode("utf-8", "replace"))
    return out if isinstance(out, dict) else {"results": out}


def server_reranker(
    url: str, model: str = "", post: Post = _post, timeout: float = 60.0
) -> Rerank:
    """A reranker over llama.cpp's ``/v1/rerank``; ``url`` must be loopback."""
    base = loopback_url(url, SERVER_PORT)

    def rerank(query: str, docs: Sequence[str]) -> list[float]:
        body = {
            "model": model,
            "query": query,
            "documents": [d[:DOC_CHARS] for d in docs],
        }
        out = post(f"{base}/v1/rerank", body, timeout)
        scores = [float("-inf")] * len(docs)
        for row in out.get("results") or []:
            if not isinstance(row, dict):
                continue
            i = row.get("index")
            s = row.get("relevance_score", row.get("score"))
            if isinstance(i, int) and 0 <= i < len(docs) and s is not None:
                scores[i] = float(s)
        if all(s == float("-inf") for s in scores):
            raise RuntimeError("rerank server returned no scores")
        return scores

    return rerank


_SYSTEM = (
    "You judge search results. Rate how well the passage answers the query, "
    "0 (unrelated) to 10 (answers it directly). Reply with the number only."
)


def model_reranker(chat: Chat, model: str) -> Rerank:
    """Pointwise 0-10 relevance from a local chat model, one call per passage."""

    def rerank(query: str, docs: Sequence[str]) -> list[float]:
        scores = []
        for d in docs:
            reply = chat(
                model, _SYSTEM, f"Query: {query}\n\nPassage:\n{d[:DOC_CHARS]}", 8
            )
            m = re.search(r"\d+(?:\.\d+)?", reply or "")
            scores.append(min(10.0, float(m.group())) if m else 0.0)
        return scores

    return rerank


def server_url(cfg_url: str) -> str:
    return os.environ.get("WORKGRAPH_RERANK_URL", "").strip() or cfg_url.strip()


def _waking(rerank: Rerank, paths: Any) -> Rerank:
    """``rerank`` that first starts workgraph's own reranker server when it is
    down (``localmodels.reranker.wake``; only in the model hours)."""
    woke: list[bool] = []

    def call(query: str, docs: Sequence[str]) -> list[float]:
        if not woke:
            from workgraph.agents.localmodels import reranker

            woke.append(reranker.wake(paths))
        return rerank(query, docs)

    return call


def from_config(
    mode: str,
    url: str = "",
    chat: Chat | None = None,
    model: str = "",
    paths: Any = None,
) -> Rerank | None:
    """The reranker ``mode`` asks for, or None (off, or not enough to build it).

    ``"model"`` needs ``chat`` (built on ``make_runtime``) and a chat ``model``.
    A non-loopback server URL raises, so the developer sees why.
    """
    if mode == "server":
        target = server_url(url)
        if not target:
            raise ValueError(
                "kb_rerank is 'server' but no URL: set WORKGRAPH_RERANK_URL or "
                "kb_rerank_url (e.g. http://127.0.0.1:8080, llama-server --reranking)"
            )
        from workgraph.agents.localmodels import reranker

        server = server_reranker(target)
        managed = paths is not None and target.rstrip("/") == reranker.URL
        return _waking(server, paths) if managed else server
    if mode == "model" and chat is not None and model:
        return model_reranker(chat, model)
    return None


def apply(
    rerank: Rerank | None, query: str, docs: Sequence[str], log: Callable[[str], None]
) -> list[int]:
    """Positions of ``docs`` in reranked order (best first); unchanged order
    without a reranker or when it fails."""
    order = list(range(len(docs)))
    if rerank is None or len(docs) < 2:
        return order
    try:
        scores = rerank(query, docs)
    except Exception as exc:  # a reranker never blocks a search
        report.exception("study", "apply", exc, expected=report.MODEL_ERRORS)
        log(f"rerank skipped: {type(exc).__name__}: {exc}")
        return order
    if len(scores) != len(docs):
        log("rerank skipped: wrong number of scores")
        return order
    return sorted(order, key=lambda i: (-scores[i], i))
