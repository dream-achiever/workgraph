# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Seeded messy customer datasets for the FDE simulator (ADR-0093 §8).

A forward deployed engineer's first week is mostly reading a customer's
export and finding what is wrong with it. This writes such an export: pure
Python (``random.Random(seed)``, no Faker), the same bytes for the same seed,
with known problems planted on purpose: exact duplicate rows, blank values,
mixed date formats, mixed timezones, inconsistent ids, out-of-range numbers
and one row in Latin-1 instead of UTF-8. Some datasets add a scenario issue
(PII in free text, a fake partner API spec with cursor pagination and 429
rate limits plus a call log that shows them).

``generate`` returns the planted issues with the keywords that count as
"found" when the developer lists them at ``/done``. The list is never written
into the work folder; grading regenerates it from the seed.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import random
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

BASE = dt.datetime(2026, 3, 2, 8, 0)  # fixed, so a seed always gives the same file
ROWS = 60


@dataclass(frozen=True)
class Issue:
    id: str
    file: str
    what: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class Spec:
    """How a dataset looks: its file, columns and which column gets which mess."""

    file: str
    columns: tuple[str, ...]
    id_col: str
    id_prefix: str
    date_col: str
    num_col: str
    num_bad: tuple[float, ...]  # out-of-range values planted in ``num_col``
    null_cols: tuple[str, ...]
    text_col: str  # gets the Latin-1 row
    row: Callable[[random.Random, int], dict[str, str]]


GENERIC = {
    "duplicates": (
        "exact duplicate rows",
        ("duplicate", "duplicates", "dedup", "deduplicate", "dupe", "repeated"),
    ),
    "nulls": (
        "blank / missing values",
        ("null", "nulls", "missing", "empty", "blank", "nan"),
    ),
    "date-formats": (
        "dates in several formats (ISO, dd/mm/yyyy, 'Mar 4 2026', epoch)",
        (
            "date format",
            "date formats",
            "mixed date",
            "dd/mm",
            "epoch",
            "parse date",
            "date parsing",
            "inconsistent date",
            "inconsistent dates",
        ),
    ),
    "timezones": (
        "mixed timezones (Z, +01:00, +05:30, naive)",
        (
            "timezone",
            "timezones",
            "time zone",
            "time zones",
            "utc",
            "offset",
            "offsets",
            "tz",
        ),
    ),
    "ids": (
        "inconsistent ids (prefix, case, zero padding, spaces)",
        (
            "id format",
            "inconsistent id",
            "inconsistent ids",
            "normalise id",
            "normalize id",
            "prefix",
            "zero padding",
            "leading zero",
            "whitespace",
        ),
    ),
    "out-of-range": (
        "out-of-range numbers (negative, impossible)",
        (
            "out of range",
            "out-of-range",
            "negative",
            "outlier",
            "outliers",
            "impossible",
            "invalid value",
            "range check",
        ),
    ),
    "encoding": (
        "one row not in UTF-8 (Latin-1)",
        (
            "encoding",
            "utf-8",
            "utf8",
            "latin-1",
            "latin1",
            "mojibake",
            "decode",
            "unicode",
        ),
    ),
}

_WORDS = ("order", "refund", "late", "broken", "size", "invoice", "account", "login")
_TEAMS = ("billing", "shipping", "returns", "tech", "account")


def _tickets(rng: random.Random, i: int) -> dict[str, str]:
    w = rng.sample(_WORDS, 2)
    body = f"Hello, my {w[0]} is {w[1]}. Please help."
    if i % 9 == 0:  # PII planted in free text
        body += f" Card ending {rng.randint(1000, 9999)}, deliver to {rng.randint(1, 99)} Elm Street."
    return {
        "customer_id": f"C{rng.randint(1000, 9999)}",
        "channel": rng.choice(("email", "chat", "web", "phone")),
        "subject": f"{w[0].title()} {w[1]}",
        "body": body,
        "team": rng.choice(_TEAMS),
        "order_total": f"{rng.uniform(5, 900):.2f}",
    }


def _shipments(rng: random.Random, i: int) -> dict[str, str]:
    return {
        "warehouse": rng.choice(("north", "south", "east")),
        "partner_ref": f"PR{rng.randint(100000, 999999)}",
        "status": rng.choice(("created", "picked", "in_transit", "delivered")),
        "weight_kg": f"{rng.uniform(0.2, 40):.1f}",
        "destination": rng.choice(("Lyon", "Porto", "Graz", "Malmo", "Turin")),
    }


def _documents(rng: random.Random, i: int) -> dict[str, str]:
    notes = f"{rng.choice(('loan', 'mortgage', 'overdraft'))} application, checked"
    if i % 7 == 0:  # PII planted in free text (obviously fake numbers)
        notes += f", IBAN XX00 0000 {rng.randint(1000, 9999)} 0000, phone +00 555 {rng.randint(1000, 9999)}"
    return {
        "customer_ref": f"K{rng.randint(10000, 99999)}",
        "doc_type": rng.choice(("payslip", "id_card", "bank_statement", "contract")),
        "pages": str(rng.randint(1, 12)),
        "ocr_confidence": f"{rng.uniform(0.55, 0.99):.2f}",
        "notes": notes,
    }


SPECS = {
    "tickets": Spec(
        "tickets.csv",
        (
            "ticket_id",
            "customer_id",
            "created_at",
            "channel",
            "subject",
            "body",
            "team",
            "order_total",
        ),
        "ticket_id",
        "T",
        "created_at",
        "order_total",
        (-49.0, 999999.0),
        ("customer_id", "body"),
        "subject",
        _tickets,
    ),
    "shipments": Spec(
        "shipments.csv",
        (
            "shipment_id",
            "warehouse",
            "partner_ref",
            "updated_at",
            "status",
            "weight_kg",
            "destination",
        ),
        "shipment_id",
        "SHP",
        "updated_at",
        "weight_kg",
        (-5.0, 99999.0),
        ("partner_ref", "weight_kg"),
        "destination",
        _shipments,
    ),
    "documents": Spec(
        "documents.csv",
        (
            "doc_id",
            "customer_ref",
            "received_at",
            "doc_type",
            "pages",
            "ocr_confidence",
            "notes",
        ),
        "doc_id",
        "DOC",
        "received_at",
        "ocr_confidence",
        (1.7, -0.2),
        ("customer_ref", "doc_type"),
        "notes",
        _documents,
    ),
}

EXTRA = {
    "tickets": [
        Issue(
            "pii-in-text",
            "tickets.csv",
            "card digits and home addresses in ticket bodies",
            ("pii", "card", "address", "addresses", "personal data", "redact", "mask"),
        )
    ],
    "documents": [
        Issue(
            "pii-in-text",
            "documents.csv",
            "IBANs and phone numbers in the notes column",
            ("pii", "iban", "phone", "personal data", "redact", "mask"),
        )
    ],
    "shipments": [
        Issue(
            "rate-limit-429",
            "sync_log.csv",
            "HTTP 429 responses with Retry-After in the sync log",
            (
                "429",
                "rate limit",
                "rate-limit",
                "throttle",
                "throttling",
                "retry-after",
                "backoff",
            ),
        ),
        Issue(
            "top-of-hour",
            "sync_log.csv",
            "failures cluster in the first minutes of each hour",
            (
                "top of the hour",
                "top of every hour",
                "every hour",
                "hourly",
                "first minutes",
                "on the hour",
            ),
        ),
        Issue(
            "pagination",
            "partner_api.yaml",
            "results are cursor-paginated (500 per page); reading one page loses data",
            (
                "pagination",
                "paginated",
                "cursor",
                "next_cursor",
                "next page",
                "first page",
            ),
        ),
    ],
}


def _date(rng: random.Random, when: dt.datetime, k: int) -> str:
    """Rotate formats and zones so every kind appears (ISO naive first)."""
    fmt = k % 6
    if fmt == 0:
        return when.isoformat(timespec="seconds")
    if fmt == 1:
        return when.isoformat(timespec="seconds") + "Z"
    if fmt == 2:
        return when.isoformat(timespec="seconds") + rng.choice(("+01:00", "+05:30"))
    if fmt == 3:
        return when.strftime("%d/%m/%Y %H:%M")
    if fmt == 4:
        return when.strftime("%b %d %Y %I:%M%p")
    return str(int(when.replace(tzinfo=dt.UTC).timestamp()))


def _ident(prefix: str, n: int, k: int) -> str:
    style = k % 5
    if style == 0 or style == 3:
        return f"{prefix}-{n:06d}"
    if style == 1:
        return str(n)
    if style == 2:
        return f"{prefix.lower()}{n}"
    return f" {prefix}-{n:06d} "


def _csv_line(columns: tuple[str, ...], row: dict[str, str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow([row.get(c, "") for c in columns])
    return buf.getvalue()


def _table(spec: Spec, rng: random.Random) -> bytes:
    rows: list[dict[str, str]] = []
    for i in range(ROWS):
        row = spec.row(rng, i)
        when = BASE + dt.timedelta(minutes=rng.randint(0, 60 * 24 * 20))
        row[spec.date_col] = _date(rng, when, i)
        row[spec.id_col] = _ident(spec.id_prefix, 100 + i, i)
        rows.append(row)
    for k, bad in enumerate(spec.num_bad):
        rows[7 + 11 * k][spec.num_col] = f"{bad:g}"
    for k in range(6):
        rows[3 + 8 * k][spec.null_cols[k % len(spec.null_cols)]] = ""
    latin = rows[13]  # this row is written in Latin-1, not UTF-8
    latin[spec.text_col] = "Café Müller réclamation"
    for src in (5, 21, 40):  # exact duplicates, appended later in the file
        rows.insert(rng.randint(src + 1, len(rows)), dict(rows[src]))
    out = io.BytesIO()
    out.write(
        _csv_line(
            spec.columns, dict(zip(spec.columns, spec.columns, strict=True))
        ).encode()
    )
    for row in rows:
        line = _csv_line(spec.columns, row)
        out.write(line.encode("latin-1" if row is latin else "utf-8"))
    return out.getvalue()


API_SPEC = """openapi: 3.0.3
info:
  title: Partner Shipments API (synthetic, for practice)
  version: "2.1"
paths:
  /v2/shipments:
    get:
      summary: List shipment updates since a time
      parameters:
        - {name: since, in: query, required: true, schema: {type: string, format: date-time}}
        - {name: cursor, in: query, required: false, schema: {type: string}}
        - {name: limit, in: query, required: false, schema: {type: integer, maximum: 500, default: 500}}
      responses:
        "200":
          description: One page of updates; follow next_cursor until it is null.
          content:
            application/json:
              schema:
                type: object
                properties:
                  items: {type: array, items: {$ref: "#/components/schemas/Shipment"}}
                  next_cursor: {type: string, nullable: true}
        "429":
          description: Too many requests (100 per minute per API key).
          headers:
            Retry-After: {schema: {type: integer}, description: seconds to wait}
        "504":
          description: Upstream timeout during the partner's hourly batch window.
  /v2/shipments/{id}:
    put:
      summary: Create or update a shipment
      parameters:
        - {name: id, in: path, required: true, schema: {type: string}}
        - {name: Idempotency-Key, in: header, required: false, schema: {type: string}}
      responses:
        "200": {description: updated}
        "201": {description: created (a retry without Idempotency-Key creates another)}
        "429": {description: Too many requests}
components:
  schemas:
    Shipment:
      type: object
      properties:
        id: {type: string}
        status: {type: string}
        updated_at: {type: string, format: date-time}
"""


def _sync_log(rng: random.Random) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["at_utc", "request", "status", "latency_ms", "retry_after"])
    for k in range(120):
        when = BASE + dt.timedelta(minutes=13 * k + rng.randint(0, 3))
        burst = when.minute < 4
        status = rng.choice((429, 429, 504)) if burst else 200
        w.writerow(
            [
                when.isoformat(timespec="seconds") + "Z",
                (
                    "GET /v2/shipments"
                    if k % 3
                    else f"PUT /v2/shipments/SHP-{100 + k:06d}"
                ),
                status,
                rng.randint(2000, 9000) if status == 504 else rng.randint(40, 400),
                rng.randint(5, 30) if status == 429 else "",
            ]
        )
    return buf.getvalue().encode()


def generate(
    kind: str, seed: int, dest: Path | None = None
) -> tuple[dict[str, bytes], list[Issue]]:
    """Files (name -> bytes) and planted issues; written to ``dest`` if given."""
    if kind not in SPECS:
        raise ValueError(f"no dataset {kind!r} (have: {', '.join(SPECS)})")
    rng = random.Random(f"{kind}:{seed}")
    spec = SPECS[kind]
    files = {spec.file: _table(spec, rng)}
    issues = [Issue(i, spec.file, what, kw) for i, (what, kw) in GENERIC.items()]
    if kind == "shipments":
        files["partner_api.yaml"] = API_SPEC.encode()
        files["sync_log.csv"] = _sync_log(rng)
    issues += EXTRA.get(kind, [])
    if dest is not None:
        dest.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (dest / name).write_bytes(data)
    return files, issues
