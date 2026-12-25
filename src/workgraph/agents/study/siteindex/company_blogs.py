# SPDX-License-Identifier: Apache-2.0
"""Product companies and their engineering blogs (ADR-0077 §39).

Two uses: siteindex_companies swaps a bookmarked company or career
website for its blog, and the eng-blogs seed pack indexes every product
company's blog (product_blogs) even when you bookmarked none of it. The
goal crawl then reads only the posts that score for your goals (system design
at scale, incidents, AI engineering), so a big blog costs little.
"""

from __future__ import annotations

import re
import urllib.parse

# brand -> (its own domains, engineering blog URL). Checked live 2026-11-28;
# Medium and some company blogs answer bots with 403 but serve browsers.
BLOGS: dict[str, tuple[tuple[str, ...], str]] = {
    "airbnb": (("airbnb.com",), "https://medium.com/airbnb-engineering"),
    "agoda": (("agoda.com",), "https://medium.com/agoda-engineering"),
    "amazon": (
        ("amazon.com", "amazon.in", "amazon.jobs"),
        "https://www.amazon.science/blog",
    ),
    "atlassian": (("atlassian.com",), "https://www.atlassian.com/blog/development"),
    "booking": (("booking.com",), "https://blog.booking.com/"),
    "browserstack": (("browserstack.com",), "https://www.browserstack.com/blog/"),
    "cloudflare": (("cloudflare.com",), "https://blog.cloudflare.com/"),
    "coinbase": (
        ("coinbase.com",),
        "https://www.coinbase.com/blog/landing/engineering",
    ),
    "cred": (("cred.club",), "https://engineering.cred.club/"),
    "discord": (("discord.com",), "https://discord.com/category/engineering"),
    "doordash": (("doordash.com",), "https://careersatdoordash.com/engineering-blog/"),
    "dropbox": (("dropbox.com",), "https://dropbox.tech/"),
    "expedia": (
        ("expedia.com", "expediagroup.com"),
        "https://medium.com/expedia-group-tech",
    ),
    "facebook": (
        ("facebook.com", "meta.com", "metacareers.com"),
        "https://engineering.fb.com/",
    ),
    "figma": (("figma.com",), "https://www.figma.com/blog/engineering/"),
    "flipkart": (("flipkart.com",), "https://blog.flipkart.tech/"),
    "goldmansachs": (
        ("goldmansachs.com", "gs.com"),
        "https://www.goldmansachs.com/insights/technology",
    ),
    "google": (("google.com", "about.google"), "https://developers.googleblog.com/"),
    "grab": (("grab.com",), "https://engineering.grab.com/"),
    "grammarly": (("grammarly.com",), "https://www.grammarly.com/blog/engineering/"),
    "groww": (("groww.in",), "https://tech.groww.in/"),  # left medium.com
    "hotstar": (("hotstar.com",), "https://blog.hotstar.com/"),
    "ibm": (("ibm.com",), "https://research.ibm.com/blog"),
    "linkedin": (("linkedin.com",), "https://www.linkedin.com/blog/engineering"),
    "lyft": (("lyft.com",), "https://eng.lyft.com/"),
    "meesho": (("meesho.com",), "https://medium.com/meesho-tech"),
    "microsoft": (("microsoft.com",), "https://devblogs.microsoft.com/"),
    "myntra": (("myntra.com",), "https://medium.com/myntra-engineering"),
    "netflix": (("netflix.com",), "https://netflixtechblog.com/"),
    "nvidia": (("nvidia.com",), "https://developer.nvidia.com/blog"),
    "oracle": (("oracle.com",), "https://blogs.oracle.com/"),
    "paypal": (("paypal.com",), "https://medium.com/paypal-tech"),
    "phonepe": (("phonepe.com",), "https://tech.phonepe.com/"),
    "pinterest": (("pinterest.com",), "https://medium.com/pinterest-engineering"),
    "rakuten": (("rakuten.com", "rakuten.co.jp"), "https://engineering.rakuten.today/"),
    "razorpay": (("razorpay.com",), "https://engineering.razorpay.com/"),
    "salesforce": (("salesforce.com",), "https://engineering.salesforce.com/"),
    "shopify": (("shopify.com",), "https://shopify.engineering/"),
    "slack": (("slack.com",), "https://slack.engineering/"),
    "spotify": (
        ("spotify.com", "lifeatspotify.com"),
        "https://engineering.atspotify.com/",
    ),
    "stripe": (
        ("stripe.com", "stripe.dev"),
        "https://stripe.dev/blog/topic/engineering",
    ),
    "thoughtworks": (
        ("thoughtworks.com",),
        "https://www.thoughtworks.com/insights/blog",
    ),
    "twilio": (("twilio.com",), "https://www.twilio.com/en-us/blog/developers"),
    "uber": (("uber.com",), "https://www.uber.com/blog/engineering/"),
    "walmart": (("walmart.com",), "https://medium.com/walmartglobaltech"),
    "zerodha": (("zerodha.com",), "https://zerodha.tech/"),
    "zomato": (("zomato.com",), "https://www.zomato.com/blog/"),
    # product companies whose blog you never bookmarked: checked live
    # 2026-12-01 (403 = blocks bots, alive); used by the eng-blogs seed pack
    "anthropic": (("anthropic.com",), "https://www.anthropic.com/engineering"),
    "canva": (("canva.com",), "https://www.canva.dev/blog/engineering/"),
    "cockroachlabs": (
        ("cockroachlabs.com",),
        "https://www.cockroachlabs.com/blog/engineering/",
    ),
    "confluent": (("confluent.io",), "https://www.confluent.io/blog/"),
    "databricks": (
        ("databricks.com",),
        "https://www.databricks.com/blog/category/engineering",
    ),
    "datadog": (("datadoghq.com",), "https://www.datadoghq.com/blog/engineering/"),
    "dream11": (("dream11.com",), "https://blog.dream11engineering.com/"),
    "duolingo": (("duolingo.com",), "https://blog.duolingo.com/tag/engineering/"),
    "etsy": (("etsy.com",), "https://www.etsy.com/codeascraft"),
    "github": (("github.com",), "https://github.blog/engineering/"),
    "googleresearch": (("research.google",), "https://research.google/blog/"),
    "heroku": (("heroku.com",), "https://www.heroku.com/blog/category/engineering/"),
    "instacart": (("instacart.com",), "https://tech.instacart.com/"),
    "klarna": (("klarna.com",), "https://engineering.klarna.com/"),
    "line": (("linecorp.com", "line.me"), "https://engineering.linecorp.com/en/blog"),
    "monzo": (("monzo.com",), "https://monzo.com/blog/topic/technology"),
    "notion": (("notion.so", "notion.com"), "https://www.notion.com/blog/topic/tech"),
    "nubank": (("nubank.com.br", "nu.com"), "https://building.nu.com/"),
    "openai": (("openai.com",), "https://openai.com/news/engineering/"),
    "paytm": (("paytm.com",), "https://paytm.com/blog/engineering/"),
    "planetscale": (("planetscale.com",), "https://planetscale.com/blog"),
    "practo": (("practo.com",), "https://medium.com/practo-engineering"),
    "reddit": (("reddit.com", "redditinc.com"), "https://www.reddit.com/r/RedditEng/"),
    "sentry": (("sentry.io",), "https://blog.sentry.io/"),
    "snowflake": (("snowflake.com",), "https://www.snowflake.com/en/blog/engineering/"),
    "square": (("squareup.com", "block.xyz"), "https://developer.squareup.com/blog/"),
    "tailscale": (("tailscale.com",), "https://tailscale.com/blog"),
    "temporal": (("temporal.io",), "https://temporal.io/blog"),
    "twitch": (("twitch.tv",), "https://blog.twitch.tv/en/tags/engineering/"),
    "twitter": (("twitter.com", "x.com"), "https://blog.x.com/engineering/en_us"),
    "vercel": (("vercel.com",), "https://vercel.com/blog/category/engineering"),
    "yelp": (("yelp.com",), "https://engineeringblog.yelp.com/"),
    "zalando": (("zalando.com",), "https://engineering.zalando.com/"),
}

# consulting and banks: their blogs are not product engineering at scale
NOT_PRODUCT = frozenset({"thoughtworks", "goldmansachs", "ibm"})

# A blog URL above that is a listing page whose posts live outside its path
# (checked live 2026-12-25): uber.com/blog/engineering/ lists 765 posts at
# /blog/<slug>/, openai.com/news/engineering/ at /index/<slug>/. The page-by-
# page scope (``seed._in_scope``) took only pages under the listing's path,
# so each of these blogs read its listing and nothing else ("100%", 0 posts).
# Key: host (no www) + path (no trailing slash) of the BLOGS URL.
POST_ROOTS: dict[str, tuple[str, ...]] = {
    "anthropic.com/engineering": ("/research/",),
    "cockroachlabs.com/blog/engineering": ("/blog/",),
    "discord.com/category/engineering": ("/blog/",),
    "figma.com/blog/engineering": ("/blog/",),
    "openai.com/news/engineering": ("/index/",),
    "uber.com/blog/engineering": ("/blog/",),
}
# a path segment that makes the rest of the path a listing of posts
# (stripe.dev/blog/topic/engineering lists /blog/<slug>)
_LISTING = frozenset(
    {"tag", "tags", "tagged", "category", "categories", "topic", "topics", "landing"}
)
# a locale before the post root: uber.com/en-IN/blog/<slug>/ and, as its
# listing links them, uber.com/in/en/blog/<slug>/ (country, then language)
_LOCALE = re.compile(r"^(?:/[a-z]{2}(?:[-_][a-z]{2,4})?){1,2}(?=/)", re.I)


def _key(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")


_BLOG_KEYS = frozenset(_key(url) for _, url in BLOGS.values())


def post_roots(url: str) -> tuple[str, ...]:
    """The paths where the posts of a known company blog live when its blog
    URL (``url``) is a listing page: ``POST_ROOTS``, else the path before a
    listing segment (``/blog/topic/engineering`` -> ``/blog/``). () for any
    other URL (a bookmark, a blog whose posts sit under its own path)."""
    k = _key(url)
    if k in POST_ROOTS:
        return POST_ROOTS[k]
    if k not in _BLOG_KEYS:
        return ()
    segs = [s for s in urllib.parse.urlsplit(url).path.split("/") if s]
    for i, s in enumerate(segs):
        if s.lower() in _LISTING:
            return ("/" + "".join(f"{x}/" for x in segs[:i]),)
    return ()


def under(path: str, roots: tuple[str, ...]) -> bool:
    """``path`` sits under one of ``roots``, with or without a locale first."""
    if not roots:
        return False
    bare = _LOCALE.sub("", path, count=1)
    return any(path.startswith(r) or bare.startswith(r) for r in roots)


def product_blogs() -> list[tuple[str, bool]]:
    """(blog URL, whole site) of every product company, one per host+path; a
    blog on its own host is read whole, one under a path page by page."""
    from workgraph.agents.study.siteindex.companies import readable_blog

    out: dict[str, tuple[str, bool]] = {}
    for brand, (_, url) in sorted(BLOGS.items()):
        if brand in NOT_PRODUCT or not readable_blog(brand):
            continue  # a blog on a career website is never read
        p = urllib.parse.urlsplit(url)
        whole = p.path in ("", "/")
        out.setdefault(url.rstrip("/").lower(), (url, whole))
    return list(out.values())
