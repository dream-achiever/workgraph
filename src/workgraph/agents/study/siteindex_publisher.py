# SPDX-License-Identifier: Apache-2.0
"""Who published a post on a blog platform many writers share (ADR-0077 §39).

medium.com, dev.to, Substack and Hashnode carry posts by anyone. A post a
product or AI company published there (medium.com/airbnb-engineering,
medium.com/@openai, netflix.substack.com) is read before a post by one
writer: ``bonus`` is added to its place in the crawl queue. The goal score
still decides whether a post is read at all; this only decides which first.
"""

from __future__ import annotations

import re
import urllib.parse

from workgraph.agents.study.siteindex_company_blogs import BLOGS, NOT_PRODUCT

BONUS = 0.3  # the thin-topic bonus: a company post goes before a writer's

# AI companies and labs (a brand in BLOGS counts too: anthropic, openai ...)
AI_COMPANIES = frozenset(
    {
        "ai21", "anthropic", "anyscale", "cerebras", "cohere", "deepmind",
        "deepseek", "elevenlabs", "groq", "huggingface", "langchain",
        "llamaindex", "midjourney", "mistral", "mistralai", "modal", "nvidia",
        "openai", "perplexity", "pinecone", "qdrant", "replicate", "runway",
        "runwayml", "scaleai", "stabilityai", "togetherai", "wandb",
        "weaviate", "xai",
    }
)  # fmt: skip
# words that make a slug a company's account, not a person who shares a name
_ORG = frozenset(
    {
        "ai", "blog", "dev", "developers", "eng", "engineering", "labs",
        "research", "tech", "techblog", "team", "global", "globaltech",
    }
)  # fmt: skip
_SPLIT = re.compile(r"[-_.@]+")


def _brands() -> frozenset[str]:
    return frozenset(b for b in BLOGS if b not in NOT_PRODUCT) | AI_COMPANIES


def _medium_paths() -> frozenset[str]:
    """medium.com publication slugs the company list names exactly."""
    out = set()
    for brand, (_, url) in BLOGS.items():
        p = urllib.parse.urlsplit(url)
        if brand not in NOT_PRODUCT and p.netloc.lower() == "medium.com":
            seg = [s for s in p.path.split("/") if s]
            if seg:
                out.add(seg[0].lower())
    return frozenset(out)


def publisher(url: str) -> str:
    """The account a platform post sits under ('' off a shared platform):
    the medium.com publication or @user, the dev.to user or organisation,
    the Substack or Hashnode subdomain."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower().split(":")[0].removeprefix("www.")
    segs = [s for s in p.path.split("/") if s]
    if host in ("medium.com", "dev.to"):
        return segs[0].lower() if segs else ""
    for base in (".medium.com", ".substack.com", ".hashnode.dev"):
        if host.endswith(base):
            return host[: -len(base)]
    return ""


def company(url: str) -> str:
    """The product or AI company that published ``url`` on a shared blog
    platform ('' when a writer did, or the page is not on one)."""
    slug = publisher(url)
    if not slug:
        return ""
    if slug in _medium_paths():
        return slug
    words = [w for w in _SPLIT.split(slug) if w]
    brands = _brands()
    joined = "".join(words)
    if joined in brands:  # medium.com/@openai, huggingface.substack.com
        return joined
    for i, w in enumerate(words):
        rest = words[:i] + words[i + 1 :]
        if w in brands and any(r in _ORG for r in rest):
            return w  # airbnb-engineering, netflix-techblog
    for b in brands:  # one word: walmartglobaltech, uberengineering
        tail = joined[len(b) :]
        if len(b) >= 4 and joined.startswith(b) and tail in _ORG:
            return b
    return ""


def bonus(url: str) -> float:
    """Queue bonus of ``url``: ``BONUS`` for a company post, else 0."""
    return BONUS if company(url) else 0.0
