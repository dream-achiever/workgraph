# SPDX-License-Identifier: Apache-2.0
"""Rules for ``siteindex_review``: which bookmarked websites do not help with
software or AI engineering, interview prep, computer science or engineering
blogs (ADR-0077 §39).

Data only. Known hosts are well-known public websites, the same for everyone;
a person's own decisions live in ``siteindex/review-kept.json`` and
``choices.json``, never here.
"""

from __future__ import annotations

import re

# (key, heading, known hosts, host-name pattern or None, title pattern or None)
# Order matters: the first category that matches a site wins.
CATEGORIES: list[tuple[str, str, frozenset[str], str | None, str | None]] = [
    (
        "closed",
        "Service closed, outdated or a joke page",
        frozenset(
            [
                "katacoda.com",
                "kite.com",
                "commonlounge.com",
                "binarysearch.com",
                "a2oj.herokuapp.com",
                "leetfree.com",
                "line-mode.cern.ch",
                "vanilla-js.com",
                "actionsongoogle.libsyn.com",
            ]
        ),
        r"^\d{4}\.stateof",
        None,
    ),
    (
        "offtopic",
        "Not about software or AI (lifestyle, business, money, music, shopping, legal)",
        frozenset(
            [
                "artofmanliness.com",
                "hbr.org",
                "hercampus.com",
                "marvel.com",
                "open.spotify.com",
                "telegra.ph",
                "dmca.com",
                "mailchimp.com",
                "shopee.sg",
                "help.shopee.sg",
            ]
        ),
        r"(recipe|fashion|travel|lyrics|horoscope|coupon|deals?\b|shop\b)",
        r"\b(recipes?|fashion|travel|hotels?|flights?|movies?|lyrics|songs?|cricket"
        r"|football|horoscope|dating|mutual funds?|stock market|insurance|loans?"
        r"|real estate|property|diet|fitness|yoga|weight loss|coupons?|discount"
        r"|shopping|wedding|makeup|skincare|astrology)\b",
    ),
    (
        "marketing",
        "Marketing, SEO, hosting and agency sales pages",
        frozenset(
            [
                "whoishostingthis.com",
                "thehoth.com",
                "reliablesoft.net",
                "hostinger.com",
                "siteground.com",
                "liquidweb.com",
                "cloudcone.com",
                "oderland.se",
                "virtuozzo.com",
                "solodev.com",
                "rapidpurple.com",
                "probytes.net",
                "appinventiv.com",
                "mobilunity.com",
                "rubygarage.org",
                "dnsstuff.com",
                "upwork.com",
                "usebraintrust.com",
                "fiverr.com",
                "godaddy.com",
                "bluehost.com",
                "namecheap.com",
            ]
        ),
        r"(hosting|seo|marketing|outsourc)",
        r"\b(web hosting|seo|digital marketing|hire (?:dedicated )?developers"
        r"|outsourcing|app development company|backlinks?|affiliate)\b",
    ),
    (
        "tools",
        "Tools, package registries, downloads and code playgrounds (nothing to read)",
        frozenset(
            [
                "npmjs.com",
                "mvnrepository.com",
                "search.maven.org",
                "hub.docker.com",
                "bundlephobia.com",
                "npm.anvaka.com",
                "js.libhunt.com",
                "bootstrapcdn.com",
                "start.spring.io",
                "jsonplaceholder.typicode.com",
                "jsontest.com",
                "jsonschema2pojo.org",
                "ideone.com",
                "codepen.io",
                "codesandbox.io",
                "stackblitz.com",
                "labs.play-with-docker.com",
                "excalidraw.com",
                "whimsical.com",
                "slides.com",
                "slidesgo.com",
                "storage.googleapis.com",
                "pdfhost.io",
                "eversql.com",
                "sourceforge.net",
                "gumroad.com",
                "jsfiddle.net",
                "replit.com",
                "pastebin.com",
                "draw.io",
                "app.diagrams.net",
            ]
        ),
        r"^(marketplace|plugins|downloads?|repo|registry|cdn)\.",
        None,
    ),
    (
        "paid",
        "Paid bootcamps, course marketplaces and coaching sales pages",
        frozenset(
            [
                "springboard.com",
                "thisismetis.com",
                "careerfoundry.com",
                "brainstation.io",
                "codingdojo.com",
                "fullstackacademy.com",
                "switchup.org",
                "coursesity.com",
                "upgrad.com",
                "kraftshala.com",
                "meetapro.com",
                "mentorcruise.com",
                "academia.edu",
                "link.springer.com",
            ]
        ),
        None,
        None,
    ),
    (
        "lowquality",
        "Low-quality, copied or student-project-download sites",
        frozenset(
            [
                "sourcecodester.com",
                "phpgurukul.com",
                "roseindia.net",
                "codingcyber.org",
                "form.guide",
                "formget.com",
                "wikitechy.com",
                "techgeekbuzz.com",
                "technotification.com",
                "way2tutorial.com",
                "w3tweaks.com",
                "webdevtrick.com",
                "vuzs.info",
                "ubiq.co",
                "mcqstop.com",
                "titanwolf.org",
                "coderoad.ru",
            ]
        ),
        None,
        None,
    ),
    (
        "offtopic_tech",
        "Off-topic areas (crypto, WordPress, visual/UX design)",
        frozenset(
            [
                "cryptozombies.io",
                "ethereum.stackexchange.com",
                "wordpress.stackexchange.com",
                "ux.stackexchange.com",
                "uxplanet.org",
                "medium.muz.li",
                "creativebloq.com",
                "design.google",
                "dribbble.com",
                "behance.net",
            ]
        ),
        None,
        r"\b(nft|wordpress (?:theme|plugin)|logo design|photoshop)\b",
    ),
    (
        "podcast",
        "Podcasts (audio, almost no text to index)",
        frozenset(
            [
                "syntax.fm",
                "shoptalkshow.com",
                "frontendhappyhour.com",
                "creators.spotify.com",
                "anchor.fm",
            ]
        ),
        r"(podcast|libsyn\.com$|simplecast\.com$|podbean\.com$)",
        None,
    ),
]

# Written as "# KEEP": removed only when the person deletes the prefix.
BORDERLINE = (
    "borderline",
    "BORDERLINE - kept unless you delete the '# KEEP ' prefix (link lists, news)",
    frozenset(
        [
            "theregister.com",
            "producthunt.com",
            "techbeacon.com",
            "news.ycombinator.com",
            "quora.com",
            "udemy.com",
        ]
    ),
    r"(weekly|statuscode\.com$|frontendfoc\.us$)",
)

# A bookmark title with one of these words is about software, AI or CS.
TECH = re.compile(
    r"\b(code|coding|coder|program\w*|software|develop\w*|engineer\w*|computer"
    r"|algorithm\w*|data ?structures?|dsa|leetcode|interview\w*|system design"
    r"|design patterns?|architecture|api|apis|sdk|cli|framework|library|debug\w*"
    r"|python|java|javascript|typescript|js|node|react|angular|vue|html|css"
    r"|golang|go|rust|c\+\+|cpp|c#|kotlin|swift|php|ruby|scala|sql|nosql|mysql"
    r"|postgres\w*|mongo\w*|redis|kafka|linux|unix|bash|shell|git|github|docker"
    r"|kubernetes|k8s|cloud|aws|azure|gcp|devops|ci/cd|microservices?|backend"
    r"|frontend|full ?stack|web|server|database|network\w*|security|tutorial"
    r"|course|learn\w*|guide|docs?|documentation|reference|blog|tech\w*"
    r"|ai|ml|llm\w*|gpt|machine learning|deep learning|neural|nlp|rag|agents?"
    r"|prompt\w*|model|data|analytics|math\w*|graph|tree|array|string|dynamic"
    r"|recursion|complexity|competitive|contest|problems?|practice|hackathon"
    r"|compiler|operating systems?|os|testing|test|spring|hibernate|jvm)\b",
    re.I,
)

# Letters that are not Latin: Chinese/Japanese/Korean, Cyrillic, etc.
NON_LATIN = re.compile(r"[Ѐ-ӿ぀-ヿ㐀-鿿가-힯]")
