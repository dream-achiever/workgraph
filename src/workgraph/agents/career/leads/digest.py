# SPDX-License-Identifier: Apache-2.0
"""The day's list as Markdown, a small HTML page and one notification line.

Every lead links the board's own URL and names the board ("via Remotive"),
as the public APIs ask. Post text is escaped in HTML.
"""

from __future__ import annotations

import html
from typing import Any

from workgraph.agents.career.leads.config import LeadsConfig
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.leads.rank import AI_TIER

NIGHT_LABEL = {
    "async": "async",
    "fit": "in your hours",
    "partial": "partly in your hours",
    "unknown": "hours not posted",
}


def is_ai(lead: Lead) -> bool:
    return lead.ai >= AI_TIER


def line(lead: Lead) -> str:
    bits = [NIGHT_LABEL.get(lead.night, lead.night)]
    if lead.engagement:
        bits.append("/".join(lead.engagement))
    if lead.pay:
        bits.append(lead.pay)
    return " · ".join(bits)


def markdown(
    day: str, cfg: LeadsConfig, leads: list[Lead], data: dict[str, Any]
) -> str:
    ai = sum(1 for x in leads if is_ai(x))
    out = [
        f"# Job leads {day}",
        "",
        f"Your window {cfg.window} ({cfg.zone_name()}), types {', '.join(cfg.types)}. "
        f"{len(leads)} new, {ai} AI. Fetched {data.get('fetched', 0)}, "
        f"{data.get('unique', 0)} unique, {len(data.get('leads') or [])} kept.",
        "",
    ]
    if not leads:
        out.append("No new leads today.")
    for i, x in enumerate(leads, 1):
        tag = " **AI**" if is_ai(x) else ""
        out += [
            f"{i}. [{x.title}]({x.url}) — {x.company}{tag}  ",
            f"   {line(x)} · score {x.score:g} · via {x.label} · `{x.id}`  ",
            f"   why: {'; '.join(x.reasons) or 'matches your filters'}",
        ]
    dropped = data.get("dropped") or {}
    if dropped:
        out += [
            "",
            "Dropped: "
            + ", ".join(
                f"{k} {v}" for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])
            ),
        ]
    errors = {
        k: v
        for k, v in (data.get("status") or {}).items()
        if str(v).startswith("error")
    }
    if errors:
        out += [
            "",
            "Sources with errors: "
            + "; ".join(f"{k} ({v[7:80]})" for k, v in errors.items()),
        ]
    out += [
        "",
        "Next: `workgraph agents career leads promote <id>` · "
        "`leads vote <id> up|down` · `leads open`",
    ]
    return "\n".join(out) + "\n"


_CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--mut:#6e6e73;--line:#e5e5ea;--ai:#5e5ce6;--ok:#248a3d}
@media (prefers-color-scheme:dark){:root{--bg:#1c1c1e;--fg:#f2f2f7;--mut:#a1a1a6;
--line:#38383a;--ai:#7d7aff;--ok:#30d158}}
body{background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,system-ui,
sans-serif;margin:0 auto;max-width:860px;padding:24px 16px}
h1{font-size:22px;margin:0 0 4px}.sub{color:var(--mut);margin:0 0 20px}
ol{padding-left:22px}li{border-bottom:1px solid var(--line);padding:12px 0}
a{color:inherit;font-weight:600}.co{color:var(--mut)}
.ai{background:var(--ai);color:#fff;border-radius:4px;font-size:11px;padding:1px 6px;
margin-left:6px}
.meta{color:var(--mut);font-size:13px}.fit{color:var(--ok)}code{font-size:12px}
"""


def page(day: str, cfg: LeadsConfig, leads: list[Lead], data: dict[str, Any]) -> str:
    e = html.escape
    items = []
    for x in leads:
        ai = '<span class="ai">AI</span>' if is_ai(x) else ""
        fit = ' class="fit"' if x.night in ("async", "fit") else ""
        items.append(
            f'<li><a href="{e(x.url, quote=True)}" rel="noopener noreferrer" '
            f'target="_blank">{e(x.title)}</a> '
            f'<span class="co">— {e(x.company)}</span>{ai}'
            f'<div class="meta"><span{fit}>{e(line(x))}</span> · '
            f"score {x.score:g} · via {e(x.label)} · <code>{e(x.id)}</code></div>"
            f'<div class="meta">{e("; ".join(x.reasons))}</div></li>'
        )
    body = "\n".join(items) or "<p>No new leads today.</p>"
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f"<title>Job leads {e(day)}</title><style>{_CSS}</style></head><body>"
        f"<h1>Job leads {e(day)}</h1>"
        f"<p class=sub>Window {e(cfg.window)} ({e(cfg.zone_name())}) · "
        f"{len(leads)} new · {sum(1 for x in leads if is_ai(x))} AI · "
        f"{data.get('fetched', 0)} fetched</p><ol>{body}</ol></body></html>\n"
    )


def notification(leads: list[Lead]) -> tuple[str, str] | None:
    if not leads:
        return None
    ai = sum(1 for x in leads if is_ai(x))
    top = leads[0]
    return (
        f"Job leads: {len(leads)} new ({ai} AI)",
        f"Top: {top.title} — {top.company} ({NIGHT_LABEL.get(top.night, top.night)})",
    )
