# SPDX-License-Identifier: Apache-2.0
"""shields.io badges for the profile README (ADR-0091).

Static badges (``img.shields.io/badge/...``) are free, need no account and
send nothing about the viewer; if the service is down the alt text shows.
A known skill gets its brand logo and colour (Simple Icons slugs); any
other skill gets a plain grey badge, so nothing is ever dropped.
"""

from __future__ import annotations

import urllib.parse

SHIELDS = "https://img.shields.io/badge"
# lower-case skill -> (Simple Icons slug, hex colour without #)
KNOWN: dict[str, tuple[str, str]] = {
    "java": ("openjdk", "ED8B00"),
    "spring boot": ("springboot", "6DB33F"),
    "spring": ("spring", "6DB33F"),
    "kafka": ("apachekafka", "231F20"),
    "apache kafka": ("apachekafka", "231F20"),
    "kubernetes": ("kubernetes", "326CE5"),
    "docker": ("docker", "2496ED"),
    "aws": ("", "232F3E"),  # brand icon withdrawn from Simple Icons
    "sql": ("", "336791"),  # a language, not PostgreSQL: no borrowed logo
    "postgresql": ("postgresql", "4169E1"),
    "mysql": ("mysql", "4479A1"),
    "mongodb": ("mongodb", "47A248"),
    "redis": ("redis", "DC382D"),
    "opentelemetry": ("opentelemetry", "000000"),
    "prometheus": ("prometheus", "E6522C"),
    "grafana": ("grafana", "F46800"),
    "jenkins": ("jenkins", "D24939"),
    "react": ("react", "20232A"),
    "javascript": ("javascript", "F7DF1E"),
    "typescript": ("typescript", "3178C6"),
    "python": ("python", "3776AB"),
    "go": ("go", "00ADD8"),
    "node.js": ("nodedotjs", "5FA04E"),
    "git": ("git", "F05032"),
    "gitlab": ("gitlab", "FC6D26"),
    "github actions": ("githubactions", "2088FF"),
    "postman": ("postman", "FF6C37"),
    "linux": ("linux", "FCC624"),
    # AI engineering tools (slugs checked against the pinned Simple Icons)
    "mcp": ("modelcontextprotocol", "000000"),
    "model context protocol": ("modelcontextprotocol", "000000"),
    "claude code": ("claude", "D97757"),
    "claude": ("claude", "D97757"),
    "anthropic": ("anthropic", "191919"),
    "ollama": ("ollama", "000000"),
    "langchain": ("langchain", "1C3C3C"),
    "hugging face": ("huggingface", "FFD21E"),
    "github copilot": ("githubcopilot", "000000"),
    "cursor": ("cursor", "000000"),
    "pytorch": ("pytorch", "EE4C2C"),
    "gemini": ("googlegemini", "8E75B2"),
    "openai": ("", "412991"),  # brand icon withdrawn from Simple Icons
}
# Practices and ideas, not products: shown as words, never with a logo
# borrowed from some other product.
PRACTICES = {
    "microservices",
    "rest apis",
    "rest",
    "multithreading",
    "concurrency",
    "system design",
    "distributed systems",
    "data structures",
    "algorithms",
    "object-oriented programming",
    "oop",
    "design patterns",
    "event-driven architecture",
    "agile",
    "problem solving",
    "agentic ai",
    "ai agents",
    "multi-agent systems",
    "llm evaluation",
    "evals",
    "rag",
    "retrieval-augmented generation",
    "prompt engineering",
    "context engineering",
    "ai-driven sdlc",
}
LINKS: dict[str, tuple[str, str]] = {
    "LinkedIn": ("", "0A66C2"),  # brand icon withdrawn from Simple Icons
    "Website": ("googlechrome", "4285F4"),
    "Email": ("gmail", "EA4335"),
}


def _label(text: str) -> str:
    # shields.io path rules: "-" -> "--", "_" -> "__", then URL-encode
    return urllib.parse.quote(text.replace("-", "--").replace("_", "__"), safe="")


def badge(text: str, logo: str = "", color: str = "4B5563") -> str:
    url = f"{SHIELDS}/{_label(text)}-{color}?style=flat"
    if logo:
        url += f"&logo={logo}&logoColor=white"
    alt = text.replace("[", "").replace("]", "")
    return f"![{alt}]({url})"


def skill(text: str) -> str:
    logo, color = KNOWN.get(text.lower(), ("", "4B5563"))
    return badge(text, logo, color)


def link(kind: str, url: str) -> str:
    logo, color = LINKS.get(kind, ("", "4B5563"))
    return f"[{badge(kind, logo, color)}]({url})"
