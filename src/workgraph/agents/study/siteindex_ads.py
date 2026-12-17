# SPDX-License-Identifier: Apache-2.0
"""Ads and marketing inside a page that fits the goal: never indexed.

A goal page (a system design post, an interview guide) often carries ad
slots, sponsor notes, newsletter boxes, discount codes, "book a demo" and
"follow us" lines. They are not the lesson: they used to reach the index,
search, the daily pack's reference passages and the grounding checker (which
then found nothing a claim could cite). Deterministic, no model.

- ``ad_element(tag, attrs)``: an HTML element that is an ad or promo box
  (class/id/data/aria words such as ``adsbygoogle``, ``sponsored``,
  ``newsletter``, ``promo``, ``cta``); ``kb.html_to_text(.., drop_ads=True)``
  skips its whole subtree.
- ``drop_lines(text)``: the text without short marketing lines (call to
  action, sponsor, discount, social follow); code blocks are kept.
- Both keep the text as it was when the strip would take half of it (a page
  that is all marketing is a marketing page: ``siteindex_review`` judges it).
"""

from __future__ import annotations

import re

KEEP_SHARE = 0.5  # a page keeps at least this share of its text
LINE_MAX = 180  # a marketing line is short; a long line is prose
# words in class/id/data/aria values that name an ad or promo box
AD_WORDS = frozenset(
    {
        "ad",
        "ads",
        "adv",
        "advert",
        "adverts",
        "advertisement",
        "advertising",
        "adsbygoogle",
        "adsense",
        "adslot",
        "adunit",
        "adbox",
        "adblock",
        "adcontainer",
        "adwrapper",
        "dfp",
        "doubleclick",
        "carbonads",
        "sponsor",
        "sponsors",
        "sponsored",
        "sponsorship",
        "promo",
        "promos",
        "promoted",
        "promotion",
        "promotional",
        "newsletter",
        "subscribe",
        "subscription",
        "optin",
        "upsell",
        "paywall",
        "cta",
        "affiliate",
        "outbrain",
        "taboola",
    }
)
_SPLIT = re.compile(r"[^a-z0-9]+")
# a value glued in camel case (adSlot, sponsoredPost): split before a capital
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_ATTRS = ("class", "id", "aria-label", "data-testid", "data-component", "role")
# elements never skipped whole: the page itself
_NEVER = frozenset({"html", "body", "main", "article"})
_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


def _words(value: str) -> set[str]:
    return {w for w in _SPLIT.split(_CAMEL.sub(" ", value).lower()) if w}


def ad_element(tag: str, attrs: list[tuple[str, str | None]]) -> bool:
    """``tag`` with ``attrs`` is an ad or promo box (skip it whole)."""
    if tag in _NEVER or tag in _VOID:
        return False
    for name, value in attrs:
        name = (name or "").lower()
        if name.startswith(("data-ad-", "data-ad_", "data-google-query")):
            return True  # AdSense slot attributes
        if name in _ATTRS and value and _words(value) & AD_WORDS:
            return True
    return False


_FENCE = re.compile(r"^\s*(```|~~~)")
# a line that is only an ad label
_LABEL = re.compile(
    r"^\W*(?:advertisement|advertisements|advertising|sponsored(?: content| post)?"
    r"|promoted(?: content)?|paid (?:content|partnership|post)|partner content"
    r"|ads?|ad choices|adchoices|story continues below advertisement)\W*$",
    re.I,
)
# a short line that sells, asks you to sign up or follow, or names a sponsor
# (anywhere in the line; worded so prose about pub/sub, orders or code stays)
_SELL = re.compile(
    r"\b(?:this (?:post|article|video|episode|issue|newsletter|guide) is "
    r"(?:sponsored|brought to you) by"
    r"|thanks to (?:our|today's|this week's) sponsors?|today's sponsor"
    r"|subscribe (?:to|for) (?:our|my) (?:free )?(?:weekly )?"
    r"(?:newsletter|channel|blog|podcast|mailing list|updates)"
    r"|subscribe to the (?:free )?(?:weekly )?newsletter"
    r"|subscribe (?:now|today|for free)\b"
    r"|join (?:over )?\d[\d,.]*\s*k?\+? (?:other )?(?:engineers|developers|readers"
    r"|subscribers|professionals|learners)"
    r"|sign up (?:for (?:free|our newsletter)|now|today)\b"
    r"|get (?:an extra )?\d+\s?% off\b"
    r"|get (?:started for free|a free (?:trial|demo|consultation))"
    r"|use (?:the )?(?:coupon|promo|discount)(?: code)?\b"
    r"|use (?:the |my )?(?:discount )?code [\w-]*\d[\w-]*"
    r"|(?:start|try) (?:your |a |it )?(?:\d+-day )?free trial"
    r"|book a (?:free )?(?:demo|consultation)\b"
    r"|limited[- ]time (?:offer|deal|discount)"
    r"|download (?:our|my) free (?:e-?book|guide|whitepaper|cheat ?sheet|report)"
    r"|follow (?:us|me) on (?:twitter|x|linkedin|facebook|instagram|youtube|medium)"
    r"|share this (?:article|post|story) on (?:twitter|x|linkedin|facebook)"
    r"|upgrade to (?:premium|pro|paid|plus) (?:plan|membership|today|now)"
    r"|get (?:unlimited|lifetime) access"
    r"|become a (?:paid )?(?:member|subscriber|patron) (?:today|now)\b"
    r"|hire (?:us|our team)\b|(?:contact|talk to) our sales\b"
    r"|click here to (?:buy|subscribe|register|sign up))",
    re.I,
)
# a line that opens with a call to action or a sponsor note
_OPENS = re.compile(
    r"^\W*(?:sponsored by|presented by our sponsor|buy now(?!,? pay later)"
    r"|order now|shop now|share on (?:twitter|x|linkedin|facebook)"
    r"|enrol+ now|register now|apply now|subscribe\W*$|sign up\W*$"
    r"|get \d+\s?% off|save \d+\s?%|contact sales\W*$|book a demo"
    r"|become a (?:paid )?(?:member|subscriber|patron))",
    re.I,
)
# a line of code outside a fence (``.subscribe();``, ``client.Subscribe(``)
_CODE = re.compile(r"^[.$]|\w\(|[;{}]\s*$")


def is_marketing(line: str) -> bool:
    """One line of page text that is an ad label or a short sales line."""
    s = " ".join(line.split())
    if not s or s.startswith(("#", "|")) or len(s) > LINE_MAX or _CODE.search(s):
        return False
    return bool(_LABEL.match(s) or _OPENS.match(s) or _SELL.search(s))


# a sentence end inside a long line: the next sentence starts with a capital
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"\u201c(])")


def _unsell(line: str) -> str:
    """A long line (a paragraph) without its sales sentences ("For teams
    evaluating X, book a demo to see ..."); the facts around them stay."""
    parts = _SENTENCE.split(line)
    if len(parts) < 2:
        return line
    keep = [p for p in parts if not is_marketing(p)]
    return line if len(keep) == len(parts) else " ".join(keep)


def drop_lines(text: str) -> str:
    """``text`` without its marketing lines (code blocks kept); the text
    itself, byte for byte, when nothing goes or half of it would go."""
    if not text:
        return text
    out, code, dropped = [], False, False
    for raw in text.split("\n"):  # never splitlines(): U+2028 is text
        if _FENCE.match(raw):
            code = not code
            out.append(raw)
        elif not code and is_marketing(raw):
            dropped = True
        elif not code and len(raw) > LINE_MAX and (cut := _unsell(raw)) != raw:
            dropped = True
            if cut.strip():
                out.append(cut)
        else:
            out.append(raw)
    if not dropped:
        return text
    new = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
    return new if len(new.strip()) >= KEEP_SHARE * len(text.strip()) else text


def has_ads(text: str) -> bool:
    """Stored text that still holds marketing lines ``drop_lines`` removes."""
    return drop_lines(text) != text
