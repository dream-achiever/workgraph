# SPDX-License-Identifier: Apache-2.0
"""Seed packs: well-known public learning sites per goal preset (§39.4).

Your bookmarks rarely cover every track of a wide goal. A seed pack is a
short, editable list of public sites that teach a preset's topics; it is
used only when you add it (``study site sources --pack NAME``), and every
site in it then goes through the same checks as a bookmark (alive, sign-in
gate, review, skip). ``whole=False`` reads only pages under that path (one
book or one blog on a bigger site). Your own additions go in
``siteindex/sources.json`` (``packs_extra``), not in this file.
"""

from __future__ import annotations

from workgraph.agents.study.siteindex.company_blogs import product_blogs
from workgraph.agents.study.siteindex.interview_exp import pack as interview_pack

PACKS: dict[str, list[tuple[str, bool]]] = {
    "dsa": [
        ("https://cp-algorithms.com/", True),
        ("https://www.techinterviewhandbook.org/algorithms/study-cheatsheet/", False),
        ("https://usaco.guide/", True),
    ],
    "system-design": [
        ("https://github.com/donnemartin/system-design-primer", False),
        ("https://highscalability.com/", True),
        ("https://aosabook.org/en/", False),
        ("https://www.allthingsdistributed.com/", True),
        # cheat sheets: the "recall" role of every system-design topic
        ("https://gist.github.com/vasanthk/485d1c25737e8e72759f", False),
        ("https://www.designgurus.io/blog/system-design-cheat-sheet", False),
    ],
    "high-scale": [
        ("https://brooker.co.za/blog/", True),
        ("https://aws.amazon.com/builders-library/", False),
        ("https://muratbuffalo.blogspot.com/", True),
        ("https://martin.kleppmann.com/", True),
        ("https://jepsen.io/analyses", False),
        ("https://highscalability.com/", True),
        ("https://danluu.com/", True),
    ],
    "lld": [
        ("https://refactoring.guru/design-patterns", False),
        ("https://refactoring.guru/refactoring", False),
        ("https://www.baeldung.com/solid-principles", False),
        ("https://martinfowler.com/", True),
    ],
    "backend": [
        ("https://use-the-index-luke.com/", True),
        ("https://martinfowler.com/", True),
    ],
    "ai-engineer": [
        ("https://huyenchip.com/", True),
        ("https://lilianweng.github.io/", True),
        ("https://eugeneyan.com/", True),
        ("https://jalammar.github.io/", True),
        ("https://www.anthropic.com/engineering", False),
    ],
    "cs-fundamentals": [
        ("https://pages.cs.wisc.edu/~remzi/OSTEP/", False),
        ("https://jvns.ca/", True),
        ("https://beej.us/guide/bgnet/", False),
        ("https://hpbn.co/", True),
        ("https://craftinginterpreters.com/", True),
    ],
    "system-design-cases": [
        ("https://github.com/donnemartin/system-design-primer", False),
        ("https://github.com/ashishps1/awesome-low-level-design", False),
        ("https://blog.bytebytego.com/", True),
    ],
    "behavioral": [
        ("https://www.techinterviewhandbook.org/behavioral-interview/", False),
        # "tell me about a time", conflict, impact (checked live 2026-12-01)
        (
            "https://www.techinterviewhandbook.org/behavioral-interview-questions/",
            False,
        ),
        (
            "https://www.amazon.jobs/content/en/our-workplace/leadership-principles",
            False,
        ),
        (
            "https://www.hellointerview.com/learn/behavioral/overview/introduction",
            False,
        ),
    ],
    "fde": [
        ("https://hamel.dev/", True),
        ("https://applied-llms.org/", True),
        ("https://www.latent.space/", True),
        # the customer-facing half: solution architecture, stakeholders
        ("https://learn.microsoft.com/en-us/azure/architecture/", False),
        ("https://lethain.com/", True),
        # what the role is, day to day (checked live 2026-12-01)
        (
            "https://newsletter.pragmaticengineer.com/p/forward-deployed-engineers",
            False,
        ),
        # the field work FDE rounds ask about, which the sites above never
        # teach (3 of 19 FDE curriculum concepts had index pages, 2026-12-13):
        # enterprise SSO/SAML/SCIM and security reviews
        ("https://www.enterpriseready.io/", True),
        ("https://workos.com/blog", False),
        ("https://developer.okta.com/blog/", False),  # OAuth 2.0, OIDC
        # event-driven integration with customer systems
        ("https://webhooks.fyi/", True),
        ("https://www.svix.com/blog/", False),
        # shipping into customer VPCs and on-prem
        ("https://www.replicated.com/blog", False),
        # design docs, buy-in, owning production
        ("https://www.industrialempathy.com/", True),
        ("https://increment.com/", True),
        # customer discovery, stakeholders, presenting to executives
        ("https://review.firstround.com/", True),
    ],
    # serving models fast and cheap: batching, KV cache, quantization,
    # parallelism, GPU kernels (checked live 2026-12-11)
    "inference": [
        ("https://vllm.ai/blog", False),
        ("https://www.lmsys.org/blog/", False),
        ("https://jax-ml.github.io/scaling-book/", False),
        ("https://kipp.ly/", True),  # transformer inference arithmetic
        ("https://horace.io/", True),  # making deep learning go brrrr
        ("https://huggingface.co/blog", False),
        ("https://pytorch.org/blog/", False),
        ("https://magazine.sebastianraschka.com/", True),
    ],
    # building agents: tool use, planning, memory, evals, MCP
    # (checked live 2026-12-11)
    "agentic-ai": [
        ("https://www.anthropic.com/engineering", False),
        ("https://www.anthropic.com/research/building-effective-agents", False),
        ("https://lilianweng.github.io/posts/2023-06-23-agent/", False),
        ("https://huggingface.co/learn/agents-course", False),
        ("https://modelcontextprotocol.io/", True),
        ("https://www.philschmid.de/", True),
        ("https://www.langchain.com/blog", False),
        ("https://cognition.com/blog", False),
    ],
    "ai-era": [
        ("https://simonwillison.net/", True),
        ("https://addyosmani.com/blog/", False),
        ("https://martinfowler.com/articles/exploring-gen-ai.html", False),
    ],
    "eng-blogs": [
        ("https://netflixtechblog.com/", True),
        ("https://engineering.fb.com/", True),
        ("https://blog.cloudflare.com/", True),
        ("https://slack.engineering/", True),
        ("https://dropbox.tech/", True),
        ("https://github.blog/engineering/", False),
        ("https://engineering.atspotify.com/", True),
        ("https://blog.bytebytego.com/", True),
        # postmortems and incident reviews
        ("https://blog.cloudflare.com/tag/post-mortem/", True),
        ("https://sre.google/sre-book/", False),
        ("https://sre.google/workbook/", False),
        ("https://surfingcomplexity.blog/", True),
        ("https://github.com/danluu/post-mortems", False),
        ("https://danluu.com/postmortem-lessons/", False),
        # every product company's engineering blog (siteindex_company_blogs)
        *product_blogs(),
    ],
    # personal blogs of engineers at product and AI companies; like
    # eng-blogs, only the posts that fit a goal are read (checked live
    # 2026-12-12)
    "engineer-blogs": [
        ("https://www.brendangregg.com/blog/", False),  # Netflix, Intel: performance
        ("https://eugeneyan.com/writing/", False),  # Amazon: ML systems, RecSys
        ("https://karpathy.github.io/", True),  # OpenAI, Tesla
        ("https://lilianweng.github.io/", True),  # OpenAI
        ("https://huyenchip.com/blog/", False),  # ML systems design
        ("https://www.allthingsdistributed.com/", True),  # Amazon CTO
        ("https://brooker.co.za/blog/", False),  # AWS: distributed systems
        ("https://muratbuffalo.blogspot.com/", True),  # AWS: databases, papers
        ("https://sirupsen.com/", True),  # Shopify: napkin math
        ("https://jack-vanlightly.com/", True),  # Confluent: distributed logs
        ("https://charity.wtf/", True),  # Honeycomb: observability
        ("https://notes.eatonphil.com/", True),  # databases
        ("https://mitchellh.com/writing", False),  # HashiCorp
        ("https://arpitbhayani.me/blogs", False),  # Google: system design
        ("https://danluu.com/", True),  # Microsoft, Twitter
        ("https://jvns.ca/", True),  # Stripe
        ("https://lethain.com/", True),  # Stripe, Carta: engineering leadership
        ("https://blog.pragmaticengineer.com/", True),  # Uber
        ("https://www.evanjones.ca/", True),  # Google, Bluecore
        ("https://matklad.github.io/", True),  # TigerBeetle, JetBrains
        ("https://samwho.dev/", True),  # visual explainers
    ],
    # how engineers at product and AI companies were interviewed:
    # AmbitionBox company/role pages and LeetCode Discuss posts, engineering
    # roles only (siteindex_interview_exp)
    "interview-experiences": interview_pack(),
    "career": [
        ("https://www.techinterviewhandbook.org/negotiation/", False),
        ("https://haseebq.com/my-ten-rules-for-negotiating-a-job-offer/", False),
        ("https://www.kalzumeus.com/2012/01/23/salary-negotiation/", False),
    ],
}
