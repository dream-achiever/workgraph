# SPDX-License-Identifier: Apache-2.0
"""Safe incident stories: a local redactor with readable pseudonyms
(ADR-0093 §9).

An incident story or a brag entry that leaves the private store (an
export, a cheat sheet, a public profile) must not name the employer, a
customer, a colleague, an internal host or a secret. ``stories.sanitise``
already strips the worst of it with fixed tags (``[host]``); this module is
the last gate before anything is shown or written outside
``~/.agents/career``, and it keeps the text readable: the same value gets
the same pseudonym throughout one document ("Company A" stays "Company A",
the second internal host is ``<host-2>``).

Detectors, all local regular expressions, no required dependency:

- e-mails, phone numbers, IPv4/IPv6 addresses;
- URLs and host names: a host on a well-known public site
  (``PUBLIC_DOMAINS``: github.com, wikipedia.org, ...) is kept, every other
  host is replaced (internal-looking ones such as ``*.internal``,
  ``*.corp``, ``*.local``, ``*.lan`` and private IPs always; the developer's
  ``redact_domains`` always, even when public);
- AWS ARNs and 12-digit account ids, UUIDs, long hex ids, ticket keys
  (``ABC-1234``);
- API keys and tokens (``AKIA...``, ``ghp_...``, ``xox...``, JWTs, private
  key blocks) and long high-entropy strings;
- names from the career config: ``redact_terms`` (``company:Acme``,
  ``person:Jane Doe``, ``service:orion``...) become "Company A", "Person
  A", "Service A"; ``private_terms`` keep their own replacement words.

If ``presidio_analyzer`` happens to be installed its PERSON, ORGANIZATION
and LOCATION findings are added (optional; never required).

The report says what was replaced as kind and count only: an original
value is never logged, printed or stored.
"""

from __future__ import annotations

import functools
import ipaddress
import math
import re
import urllib.parse
from collections.abc import Callable, Iterable
from typing import Any

# kind of a configured term -> its pseudonym word ("Company A")
KINDS: dict[str, str] = {
    "company": "Company",
    "customer": "Customer",
    "person": "Person",
    "service": "Service",
    "team": "Team",
    "product": "Product",
    "project": "Project",
    "location": "Location",
    "name": "Name",
}
# Well-known public sites a story may cite (their subdomains too). Anything
# else is treated as possibly private and replaced.
PUBLIC_DOMAINS = frozenset(
    {
        "github.com", "gitlab.com", "codeberg.org", "bitbucket.org",
        "wikipedia.org", "stackoverflow.com", "stackexchange.com",
        "python.org", "kubernetes.io", "docker.com", "apache.org",
        "postgresql.org", "mysql.com", "mongodb.com", "redis.io", "nginx.org",
        "mozilla.org", "w3.org", "ietf.org", "rfc-editor.org", "owasp.org",
        "arxiv.org", "acm.org", "usenix.org", "youtube.com", "medium.com",
        "martinfowler.com", "go.dev", "rust-lang.org", "nodejs.org",
        "npmjs.com", "pypi.org", "readthedocs.io", "example.com", "example.org",
        "aws.amazon.com", "cloud.google.com", "learn.microsoft.com",
    }
)  # fmt: skip
INTERNAL_SUFFIXES = (
    "internal", "corp", "local", "lan", "intranet", "localdomain", "home.arpa",
    "svc", "cluster.local", "private",
)  # fmt: skip
_TLDS = frozenset(
    ["com", "net", "org", "io", "dev", "ai", "app", "co", "de", "uk", "us",
     "eu", "in", "fr", "nl", "jp", "cn", "ru", "br", "au", "ca", "ch", "se",
     "no", "es", "it", "pl", "at", "be", "dk", "fi", "ie", "sg", "cloud",
     "info", "biz", "me", "tech", "xyz", "gov", "edu", "mil", "int", "site",
     "online"]
)  # fmt: skip
_TLDS |= frozenset(s.rsplit(".", 1)[-1] for s in INTERNAL_SUFFIXES)
# "UTF-8", "SHA-256", "CVE-2021-44228": public names shaped like ticket keys
_NOT_TICKETS = frozenset(
    ["UTF", "SHA", "ISO", "RFC", "CVE", "TLS", "SSL", "HTTP", "MD", "AES",
     "RSA", "IPV", "COVID", "GPT", "ECMA", "IEEE", "PEP", "ADR", "OWASP", "ES",
     "PCI", "SOC", "GDPR", "DDR", "LPDDR", "USB", "HDMI", "WCAG", "CWE", "TCP",
     "UDP", "P", "EC2", "S3", "X"]
)  # fmt: skip

_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S
)
_TOKENS = re.compile(
    r"\b(?:(?:AKIA|ASIA)[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|xox[abposr]-[A-Za-z0-9-]{10,}|"
    r"glpat-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
)
_ARN = re.compile(r"\barn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:(?:\d{12})?:[^\s,;\"'`)]+")
_URL = re.compile(r"\b(?:https?|ftp)://[^\s<>()\[\]\"'`]+|\bwww\.[^\s<>()\[\]\"'`]+")
_EMAIL = re.compile(r"\b[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\b")
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?(?!\.?\d)")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_HOST = re.compile(
    r"(?<![\w@.<-])((?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z][A-Za-z0-9-]{1,62})(?::\d{2,5})?(?![\w-])"
)
_HEX = re.compile(r"\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{16,}\b")
_ACCOUNT = re.compile(r"(?<![\w-])\d{12}(?![\w-])")
_PHONE = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[\s.-]?(?:\(\d{1,4}\)[\s.-]?)?\d{2,4}(?:[\s.-]?\d{2,4}){1,3}"
    r"|\(\d{3}\)\s?\d{3}[\s.-]\d{4}|\d{3}-\d{3}-\d{4})(?![\w-])"
)
_TICKET = re.compile(r"\b([A-Z][A-Z0-9]{1,9})-\d{2,7}\b")
_BLOB = re.compile(r"(?<![\w/+=-])[A-Za-z0-9_+/=-]{24,}(?![\w/+=-])")

Analyzer = Callable[[str], list[tuple[str, int, int]]]  # (kind, start, end)
PRESIDIO_KINDS = {
    "PERSON": "person",
    "ORGANIZATION": "company",
    "ORG": "company",
    "LOCATION": "location",
    "GPE": "location",
}


def entropy(s: str) -> float:
    """Shannon entropy in bits per character."""
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in (s.count(x) for x in set(s)))


def _secret_like(s: str) -> bool:
    """A long string that looks random: mixed case and digits, high entropy."""
    digits = sum(c.isdigit() for c in s)
    upper = sum(c.isupper() for c in s)
    lower = sum(c.islower() for c in s)
    return digits >= 2 and upper >= 2 and lower >= 2 and entropy(s) >= 4.0


def parse_term(raw: str) -> tuple[str, str, str]:
    """``kind:term`` or ``term`` (kind ``name``) -> (kind, term, fixed words).
    ``term=words`` (the ``private_terms`` form) keeps its own words."""
    raw, _, words = raw.partition("=")
    kind, sep, term = raw.partition(":")
    if not sep or kind.strip().lower() not in KINDS:
        kind, term = "name", raw
    return kind.strip().lower(), term.strip(), words.strip()


def _letters(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    out = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _domain_of(host: str) -> str:
    return host.lower().rstrip(".").split(":", 1)[0]


def _under(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


@functools.lru_cache(maxsize=1)
def _presidio() -> Analyzer | None:
    """PERSON/ORG/LOCATION spans from ``presidio_analyzer`` when installed."""
    try:
        from presidio_analyzer import AnalyzerEngine  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        engine = AnalyzerEngine()
    except Exception:  # c) presidio is optional (its NLP model may be missing)
        from workgraph import report

        report.exception(
            "career-redact",
            "start presidio",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return None

    def run(text: str) -> list[tuple[str, int, int]]:
        try:
            found = engine.analyze(
                text=text, language="en", entities=list(PRESIDIO_KINDS)
            )
        except Exception:  # c) the regex rules still redact this text
            from workgraph import report

            report.exception(
                "career-redact",
                "presidio analyze",
                handled=report.Handled.OPTIONAL_DEPENDENCY,
            )
            return []
        return [
            (str(r.entity_type), int(r.start), int(r.end))
            for r in found
            if float(getattr(r, "score", 1.0)) >= 0.6
        ]

    return run


class Redactor:
    """Redacts text with pseudonyms kept for the life of the object: use one
    per document so every mention of a value gets the same name."""

    def __init__(
        self,
        terms: Iterable[str] = (),
        private_terms: Iterable[str] = (),
        domains: Iterable[str] = (),
        analyzer: Analyzer | None = None,
    ) -> None:
        self.domains = [_domain_of(d.strip().lstrip("*.")) for d in domains if d]
        self.analyzer = analyzer
        self.counts: dict[str, int] = {}
        self._names: dict[tuple[str, str], str] = {}
        self._per_kind: dict[str, int] = {}
        self._terms: list[tuple[str, str, str]] = []
        for raw in [*terms, *private_terms]:
            kind, term, words = parse_term(raw)
            if len(term) >= 2:
                self._terms.append((kind, term, words))
        self._terms.sort(key=lambda t: len(t[1]), reverse=True)

    # ------------------------------------------------------------ naming
    def _name(self, kind: str, value: str, word: str = "") -> str:
        self.counts[kind] = self.counts.get(kind, 0) + 1
        key = (kind, value.lower())
        if key not in self._names:
            n = self._per_kind.get(kind, 0)
            self._per_kind[kind] = n + 1
            self._names[key] = f"{word} {_letters(n)}" if word else f"<{kind}-{n + 1}>"
        return self._names[key]

    def distinct(self) -> dict[str, int]:
        return dict(self._per_kind)

    # --------------------------------------------------------- detectors
    def _keep_host(self, host: str) -> bool:
        host = _domain_of(host)
        if _under(host, self.domains):
            return False
        if _under(host, INTERNAL_SUFFIXES):
            return False
        return _under(host, PUBLIC_DOMAINS)

    def _url(self, m: re.Match[str]) -> str:
        raw = m[0]
        tail = ""
        while raw and raw[-1] in ".,;:!?":
            raw, tail = raw[:-1], raw[-1] + tail
        full = raw if "://" in raw else "http://" + raw
        try:
            host = urllib.parse.urlsplit(full).hostname or ""
        except ValueError:
            host = ""
        if host and not _is_ip(host) and self._keep_host(host):
            return raw + tail
        return self._name("url", raw) + tail

    def _host(self, m: re.Match[str]) -> str:
        host = m[1]
        last = host.rsplit(".", 1)[-1].lower()
        mine = _under(host.lower(), self.domains)
        if (last not in _TLDS and not mine) or self._keep_host(host):
            return m[0]
        return self._name("host", m[0])

    def _ip(self, m: re.Match[str]) -> str:
        if not _is_ip(m[0].split(":", 1)[0] if "." in m[0] else m[0]):
            return m[0]
        return self._name("ip", m[0])

    def _ticket(self, m: re.Match[str]) -> str:
        return m[0] if m[1] in _NOT_TICKETS else self._name("ticket", m[0])

    def _blob(self, m: re.Match[str]) -> str:
        return self._name("secret", m[0]) if _secret_like(m[0]) else m[0]

    def _hex(self, m: re.Match[str]) -> str:
        return self._name("hash", m[0])

    def _apply_terms(self, text: str) -> str:
        """All terms in one pass (longest first), so pseudonym letters follow
        the order the names appear in the text."""
        if not self._terms:
            return text
        by_low = {t.lower(): (kind, words) for kind, t, words in self._terms}
        alts = "|".join(re.escape(t) for _, t, _ in self._terms)
        rx = re.compile(rf"(?i)(?<![A-Za-z0-9<])(?:{alts})(?![A-Za-z0-9>])")

        def sub(m: re.Match[str]) -> str:
            kind, words = by_low[m[0].lower()]
            if words:
                self.counts["private-term"] = self.counts.get("private-term", 0) + 1
                return words
            return self._name(kind, m[0], KINDS[kind])

        return rx.sub(sub, text)

    def _apply_analyzer(self, text: str) -> str:
        if self.analyzer is None:
            return text
        found: list[tuple[str, str]] = []
        for etype, start, end in self.analyzer(text):
            kind = PRESIDIO_KINDS.get(etype.upper())
            value = text[start:end].strip()
            if not kind or len(value) < 2 or "<" in value or ">" in value:
                continue
            if re.fullmatch(rf"(?:{'|'.join(KINDS.values())}) [A-Z]+", value):
                continue  # one of our own pseudonyms
            found.append((kind, value))
        for kind, value in sorted(set(found), key=lambda x: -len(x[1])):
            rx = re.compile(rf"(?<![A-Za-z0-9<]){re.escape(value)}(?![A-Za-z0-9>])")

            def sub(m: re.Match[str], kind: str = kind) -> str:
                return self._name(kind, m[0], KINDS[kind])

            text = rx.sub(sub, text)
        return text

    def redact(self, text: str) -> str:
        """``text`` with every finding replaced; ``counts`` grows."""
        name = self._name
        text = _KEY_BLOCK.sub(lambda m: name("secret", m[0]), text)
        text = _TOKENS.sub(lambda m: name("secret", m[0]), text)
        text = _ARN.sub(lambda m: name("arn", m[0]), text)
        text = _EMAIL.sub(lambda m: name("email", m[0]), text)
        text = _URL.sub(self._url, text)
        text = _UUID.sub(lambda m: name("uuid", m[0]), text)
        text = _IPV4.sub(self._ip, text)
        text = _IPV6.sub(self._ip, text)
        text = _HOST.sub(self._host, text)
        text = _HEX.sub(self._hex, text)
        text = _ACCOUNT.sub(lambda m: name("aws-account", m[0]), text)
        text = _PHONE.sub(lambda m: name("phone", m[0]), text)
        text = _TICKET.sub(self._ticket, text)
        text = _BLOB.sub(self._blob, text)
        text = self._apply_terms(text)
        return self._apply_analyzer(text)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    return True


def report_lines(counts: dict[str, int]) -> list[str]:
    """``kind: count`` lines; never the values themselves."""
    return [f"{k}: {n}" for k, n in sorted(counts.items()) if n]


def summary(counts: dict[str, int]) -> str:
    return ", ".join(report_lines(counts)) or "nothing to redact"


def redact(
    text: str,
    terms: Iterable[str] = (),
    private_terms: Iterable[str] = (),
    domains: Iterable[str] = (),
    analyzer: Analyzer | None = None,
) -> tuple[str, dict[str, int]]:
    """One document: (redacted text, replacements per kind)."""
    r = Redactor(terms, private_terms, domains, analyzer)
    out = r.redact(text)
    return out, dict(r.counts)


def from_config(cfg: Any, analyzer: Analyzer | None = None) -> Redactor:
    """A redactor for the developer's career config. ``presidio_analyzer``
    findings are added when the library is installed."""
    return Redactor(
        getattr(cfg, "redact_terms", []) or [],
        getattr(cfg, "private_terms", []) or [],
        getattr(cfg, "redact_domains", []) or [],
        analyzer if analyzer is not None else _presidio(),
    )


def for_export(cfg: Any, analyzer: Analyzer | None = None) -> Redactor | None:
    """A redactor when ``redact_exports`` is on (the default), else None."""
    if not getattr(cfg, "redact_exports", True):
        return None
    return from_config(cfg, analyzer)


def export_text(cfg: Any, text: str, log: Callable[[str], None] | None = None) -> str:
    """``text`` redacted as one document when the config says so; the
    report (kinds and counts only) goes to ``log``."""
    r = for_export(cfg)
    if r is None:
        return text
    out = r.redact(text)
    if log is not None:
        log(f"redacted: {summary(r.counts)}")
    return out
