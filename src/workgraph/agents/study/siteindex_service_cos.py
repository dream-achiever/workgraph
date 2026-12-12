# SPDX-License-Identifier: Apache-2.0
"""Service-based companies: never indexed (ADR-0077 §39).

IT services, consulting, outsourcing and staffing firms sell people's time,
not a product built at scale, so their sites (corporate pages, campus
hiring, "insights" posts) do not help a product-company interview. The
site index leaves them out whatever brought them in: a bookmark, a seed
pack, an approved discovered source or a company-blog swap, and the next
index run drops pages already indexed (``siteindex_discard.leftovers``).

A host matches by its registrable name (the label before the public
suffix), so ``business4.tcs.com`` and ``tcs.co.in`` match ``tcs`` while
``rust-lang.org`` never matches ``ust``.
"""

from __future__ import annotations

# registrable names (``tcs`` for tcs.com, tcs.co.in, careers.tcs.com)
SERVICE: frozenset[str] = frozenset(
    {
        # Indian IT services
        "tcs", "infosys", "wipro", "hcltech", "hcl", "techmahindra",
        "ltimindtree", "mindtree", "lntinfotech", "ltts", "mphasis",
        "hexaware", "persistent", "zensar", "coforge", "birlasoft", "cyient",
        "mastek", "sonata-software", "kpit", "tataelxsi", "xoriant",
        "happiestminds", "tavant", "kellton", "niit", "igate", "syntel",
        "mastech", "3i-infotech", "intellectdesign", "sasken",
        # global IT services and consulting
        "accenture", "cognizant", "capgemini", "ibm", "deloitte", "pwc",
        "kpmg", "mckinsey", "thoughtworks", "epam", "globant", "luxoft",
        "nttdata", "fujitsu", "unisys", "nagarro", "publicissapient",
        "virtusa", "endava", "softserve", "ciklum", "genpact", "exlservice",
        "concentrix", "teleperformance", "sutherlandglobal", "firstsource",
        "tigeranalytics", "mu-sigma", "slalom",
        # outsourcing agencies and developer staffing
        "toptal", "andela", "simform", "appinventiv", "geekyants",
        "bacancytechnology", "bacancy", "scnsoft", "itransition",
        "altexsoft", "netguru", "innowise", "intellias", "mobidev",
        "cleveroad", "randstad", "adecco",
    }
)  # fmt: skip

# short or common names matched only on their exact domain (turing.ac.uk,
# the Alan Turing Institute, is not turing.com; sapient.ai is not Sapient)
SERVICE_DOMAINS: frozenset[str] = frozenset(
    {
        "ey.com", "bcg.com", "bain.com", "cgi.com", "ust.com", "dxc.com",
        "atos.net", "wns.com", "ness.com", "turing.com", "fractal.ai",
        "persistent.com", "niit.com", "quesscorp.com", "sapient.com",
    }
)  # fmt: skip

# second-level labels under a country code (``co`` in tcs.co.in)
_SECOND = frozenset({"co", "com", "org", "net", "ac", "gov", "edu", "ltd"})


def registrable_domain(host: str) -> str:
    """The registered domain (``tcs.co.in`` for business4.tcs.co.in)."""
    labels = host.lower().strip(".").removeprefix("www.").split(".")
    cc = len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND
    keep = 3 if cc else 2
    return ".".join(labels[-keep:])


def registrable(host: str) -> str:
    """The label before the public suffix (``tcs`` for business4.tcs.co.in)."""
    return registrable_domain(host).split(".")[0]


def is_service(host: str) -> bool:
    """A website of a service-based company."""
    if not host or "." not in host:
        return False
    return registrable(host) in SERVICE or registrable_domain(host) in SERVICE_DOMAINS
