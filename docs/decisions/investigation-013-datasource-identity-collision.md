# Investigation 013 — Datasource identity-key collision risk (ADR-0032 Surface B)

| Field | Value |
|-------|-------|
| Status | Findings + decision — resolved by amending [ADR-0032](../architecture/adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md) directly (no code shipped yet; no superseding ADR needed) |
| Date | 2026-07-23 |
| Scope | Before any `datasources`/`datasource_references` schema or scanner code is written, decide whether `datasources.identity_key` should be the raw collection/topic **name alone**, or **qualified** by which cluster/connection it lives on — and confirm with a reproduction, not just argument, following the Investigation 010 pattern |
| Related | [ADR-0032](../architecture/adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md) (Surface B, `datasources` table); [Investigation 010](investigation-010-same-origin-worktree-group-pollution.md) (the precedent failure class: exact-token collision producing false cross-repo edges); `src/workgraph/graph/config_refs.py` (existing config-scan pattern this investigation extends conceptually, not in shipped code) |
| Method | Synthetic fixture (two pairs of `application.properties`, matching `config_refs.py`'s supported suffix and flat `key=value` shape); a throwaway extraction probe script (not committed — no `datasources` scanner exists yet to run) computing two candidate `identity_key` schemes over the fixture; one negative-control pair (unrelated services, coincidentally same collection name, different clusters) and one positive-control pair (genuinely shared cluster) |
| Next free IDs at start | Investigation **013** (after 012); architecture ADR **0032** already exists as the amendment target — no new ADR number consumed |

## Why this matters before schema exists

ADR-0032 Surface B sketched:

```sql
CREATE TABLE datasources (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    identity_key TEXT NOT NULL UNIQUE,  -- normalized so both repos resolve to one row
    created_at TEXT NOT NULL
);
```

"Normalized so both repos resolve to one row" was left unspecified. Investigation
010 already demonstrated this exact failure class once: `config_reference`
edges matched the literal token `campaign-dps` appearing in a sibling
worktree's own config (self-name pollution, 615/857 edges). A `UNIQUE
identity_key` on raw collection/topic name has the same shape of risk: two
**unrelated** services that both happen to declare a collection named
`users` (a common name) would collide into one `datasources` row, and Surface
B's blast-radius traversal would then report a false cross-repo edge between
them — the exact opposite of what Surface B exists to prevent.

## Fixture / corpus (synthetic, ephemeral — not committed to the repo, `tmp_path`-style per Investigation 012 Part 2)

| Item | Path / value |
|------|----------------|
| Negative control — unrelated services, same collection name, different clusters | `service-a/src/main/resources/application.properties` (`mongodb://mongo-cluster-a.internal:27017`, `database=serviceA`, `collection.users=users`); `service-b/…` (`mongodb://mongo-cluster-b.internal:27017`, `database=serviceB`, `collection.users=users`) |
| Positive control — genuinely shared cluster (the EM scenario) | `binder-mtv/…` and `campaign-dps-mtv/…`, both `mongodb://mongo-prod.internal:27017`, `database=campaign`, `collection.campaigns=campaigns` |
| Probe script | Ad hoc Python (this session only, not committed): scans `*.properties` files for `spring.data.mongodb.{uri,database,collection.<name>}` keys — a Mongo-specific extension of `config_refs.py`'s existing structured-file, exact-key-match scan pattern — and computes two candidate `identity_key` values per hit |

## Candidate schemes probed

1. **Name-only**: `identity_key = collection_name` (e.g. `"users"`).
2. **Cluster/database-qualified**: `identity_key = f"{host(uri)}/{database}::{collection_name}"`.

## Result — negative control (unrelated services)

```text
--- per-service extraction ---
service-a: uri=mongodb://mongo-cluster-a.internal:27017 database=serviceA collection='users'
  identity_key_name_only  = 'users'
  identity_key_qualified  = 'mongo-cluster-a.internal/serviceA::users'
service-b: uri=mongodb://mongo-cluster-b.internal:27017 database=serviceB collection='users'
  identity_key_name_only  = 'users'
  identity_key_qualified  = 'mongo-cluster-b.internal/serviceB::users'

--- collision check ---
name-only keys:  {'service-a': 'users', 'service-b': 'users'}
  COLLIDE (same value across unrelated services)? True
qualified keys:  {'service-a': 'mongo-cluster-a.internal/serviceA::users', 'service-b': 'mongo-cluster-b.internal/serviceB::users'}
  COLLIDE (same value across unrelated services)? False
```

## Result — positive control (genuinely shared cluster, e.g. `binder-mtv` ↔ `campaign-dps-mtv`)

```text
binder-mtv: uri=mongodb://mongo-prod.internal:27017 database=campaign collection='campaigns' -> identity_key_qualified='mongo-prod.internal/campaign::campaigns'
campaign-dps-mtv: uri=mongodb://mongo-prod.internal:27017 database=campaign collection='campaigns' -> identity_key_qualified='mongo-prod.internal/campaign::campaigns'
qualified keys MATCH (correctly recognized as shared infra)? True
```

## Hit / miss summary

| Check | Observed? | Notes |
|-------|-----------|-------|
| Name-only `identity_key` collides two unrelated services with a common collection name | **Hit** — confirmed | Same failure class as Investigation 010's self-name `config_reference` pollution |
| Cluster/database-qualified `identity_key` avoids that collision | **Hit** — confirmed | Distinct keys for `service-a` vs `service-b` |
| Cluster/database-qualified `identity_key` still matches for a *genuinely* shared cluster (the actual EM scenario: `binder-mtv` ↔ `campaign-dps-mtv` on one Mongo) | **Hit** — confirmed | Qualification does not over-suppress real sharing |

## Verdict

Name-only `identity_key` is confirmed unsafe — it reproduces Investigation
010's collision failure class one layer up (datasource identity instead of
repo name), and would need the same kind of reactive suppression fix ADR-0029
had to add after the fact. Cluster/database-qualified `identity_key`
resolves both directions: it separates unrelated services with an
accidentally-shared collection name, and correctly unifies genuinely shared
infrastructure into one row.

## Decision — resolved by direct amendment, not a new ADR

Judgment call: the two candidate schemes are a **parameter of one already-open
decision** (ADR-0032 Surface B's `datasources` table shape), not an
independent architectural fork — ADR-0032 has **shipped no code**, its
`identity_key` column was explicitly left underspecified pending exactly this
check, and the resolution changes zero other part of Surface A or Surface B.
Filing ADR-0033 for a single column's normalization rule would fragment the
decision record without adding traceability a direct amendment note doesn't
already give (this investigation is the traceability). ADR-0032 is amended in
place (see next commit) to define:

```text
identity_key = f"{normalized_host}/{database_or_namespace}::{resource_name}"
```

where `normalized_host` is the lowercased host component parsed from the
connection URI/config (matching the existing `normalize_origin_url` precedent
in `discovery/groups.py` for host normalization), and `database_or_namespace`
is the declared database/keyspace (Mongo) or cluster/namespace identifier
(Kafka) — never the resource name alone.

## Follow-up

Implemented as an amendment to
[ADR-0032](../architecture/adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md)
Surface B (`identity_key` definition). No source code changed by this
investigation — the `datasources`/`datasource_references` scanner remains
future Phase 8 implementation work.

---

## Addendum (same day) — host-list normalization gap

The `identity_key` definition above used `host(uri)` loosely. Before Phase 8
schema work started, four more cases were probed against the **same** still-open
`identity_key` parameter (companion check, not a new investigation number —
same fixture family, same decision).

**Method:** `urlparse(uri).hostname` (the literal function named in the
original Decision above) only returns the **first** host of a comma-separated
multi-host authority, and returns nothing usable for a bare (no-scheme) Kafka
`bootstrap.servers` value. Probed directly, not assumed:

```text
urlparse("mongodb://host1:27017,host2:27017,host3:27017/mydb").hostname -> 'host1'
urlparse("mongodb://host3:27017,host1:27017,host2:27017/mydb").hostname -> 'host3'
urlparse("mongodb+srv://cluster0.mongodb.net/mydb").hostname            -> 'cluster0.mongodb.net'
urlparse("host1:9092,host2:9092").hostname                              -> None  (scheme='host1' — misparsed)
```

### Case (a) — replica-set hosts in different order

`.hostname` alone returns the **first listed host**, so `"host1,host2,host3"`
and `"host3,host1,host2"` produced `identity_key`s that **did not match**
(`host1` vs `host3`) despite being the same cluster. **Confirmed failure** —
this is a false-negative direction (same infra treated as two unrelated
datasources), the acceptable direction per ADR-0032's existing posture, but
avoidable here with a small fix, so fixed rather than merely documented (see
below).

### Case (b) — partial host subset vs. full host list

With the fix applied (host list sorted before joining — see Fix below),
`{host1,host2}` vs. `{host1,host2,host3}` produced **different** `identity_key`s
(`'host1,host2'` vs. `'host1,host2,host3'`) regardless of which two hosts the
partial config lists — verified both `{host1,host2}` and `{host2,host3}`
against the full three-host list; both mismatch. **Decision: leave as a
documented limitation, not fixed.** A config that lists only a subset of a
replica set's seed hosts will be treated as a *different* datasource from a
config listing the full set, producing a false negative (missed blast-radius
hop) rather than a false positive (bogus cross-repo edge). This is the same
posture ADR-0032 already chose for cross-environment datasource hits
(annotate/accept imperfection rather than suppress or over-engineer) — stated
explicitly here rather than left implicit. The real fix is **cluster
identity**, not host-list matching: Mongo connection strings carry a
`replicaSet=<name>` query parameter that is authoritative regardless of which
seed hosts are listed, and is a strictly better qualifier than any host list.
Out of scope for this pass; flagged for whoever implements the
`datasource_refs` scanner to prefer `replicaSet=` when present, falling back
to the sorted host list only when absent.

### Case (c) — `mongodb+srv://` URI

Single stable DNS host, no comma, no port. Confirmed clean round-trip through
both the old (`.hostname`) and new (sorted host-list) extraction — a
single-element list normalizes identically to a bare hostname.

### Case (d) — Kafka `bootstrap.servers=host1:9092,host2:9092`

Confirmed `urlparse(...).hostname` **does not apply** — there is no `scheme://`,
so `urlparse` misparses the first host as a URL scheme and returns
`hostname=None`. This is not a Mongo-only quirk to special-case; Kafka's
`bootstrap.servers` value has the **same comma-separated `host:port` authority
shape** as Mongo's multi-host URI once the (optional) `scheme://` prefix is
stripped, so the fixed extraction function (below) treats "no `://` present"
as "the whole string is the authority" and applies the identical comma-split
/ sort logic — no Kafka-specific branch needed.

### Fix applied to the `identity_key` normalization

Old: `normalized_host = urlparse(uri).hostname` (first host only, scheme-only
parseable).

New (`extract_hosts` → `normalized_host`):

1. If `"://"` is present, take `urlparse(value).netloc`; else treat the whole
   value as the authority string (covers Kafka's bare `bootstrap.servers`).
2. Strip `user:pass@` userinfo if present.
3. Split the remaining authority on `,`; for each token, take the part before
   `:` as the host; lowercase.
4. **Sort and dedupe** the resulting host list; join with `,`.

```text
extract_hosts("mongodb://host1:27017,host2:27017,host3:27017/mydb") -> ['host1','host2','host3']
extract_hosts("mongodb://host3:27017,host1:27017,host2:27017/mydb") -> ['host1','host2','host3']   # order-independent now
extract_hosts("mongodb://host1:27017,host2:27017/mydb")             -> ['host1','host2']            # partial, correctly ≠ full
extract_hosts("mongodb+srv://cluster0.mongodb.net/mydb")            -> ['cluster0.mongodb.net']
extract_hosts("host1:9092,host2:9092")                               -> ['host1','host2']            # Kafka, same logic
extract_hosts("host2:9092,host1:9092")                               -> ['host1','host2']            # Kafka, order-independent

# regression against the original fixture (unchanged outcome):
normalized_host(service-a uri) != normalized_host(service-b uri)   # True — still no false collision
normalized_host(binder-mtv uri) == normalized_host(campaign-dps-mtv uri)  # True — still unifies real sharing
```

### Updated hit/miss summary (addendum)

| Check | Observed? | Resolution |
|-------|-----------|------------|
| Host-list order affects `identity_key` (a) | **Hit** — confirmed bug in the original `.hostname`-only definition | **Fixed** — sort hosts before joining |
| Partial vs. full host subset produces a mismatch (b) | **Hit** — confirmed, both before and after the fix | **Left as documented limitation** (false-negative direction; real fix is `replicaSet=` cluster identity, flagged for the scanner implementation) |
| `mongodb+srv://` round-trips cleanly (c) | **Hit** — clean before and after the fix | No change needed |
| Kafka `bootstrap.servers` shares the same comma-authority shape (d) | **Hit** — confirmed same function applies with no Kafka-specific branch, once the "no `://`" fallback is added | Covered by the same fix as (a) |

### Amended `identity_key` definition

```text
identity_key = f"{normalized_host}/{database_or_namespace}::{resource_name}"
```

unchanged in shape from the original Decision; `normalized_host` is now
explicitly the **sorted, deduped, comma-joined host list** (via `extract_hosts`
above), not `urlparse(...).hostname`. For `kind='kafka_topic'` entries where no
database/namespace equivalent is declared in config, `database_or_namespace`
is empty (`identity_key = f"{normalized_host}::{resource_name}"`) — Kafka
topics don't have a Mongo-style database segment; the host-list segment
already scopes them to a cluster.

No new ADR filed for this addendum either — same reasoning as the original
Decision (ADR-0032 has shipped no code; this refines, not forks, the same open
parameter). ADR-0032 Surface B is amended again in place.

---

## Addendum 2 (2026-07-24) — bracketed IPv6 host literal

Flagged separately from the order/partial-subset/srv/Kafka checks above: does
`extract_hosts` handle a bracketed IPv6 literal (`[::1]:27017`,
`mongodb://[2001:db8::2]:27017/mydb`)? Probed directly — not assumed safe by
extension of the comma-split fix.

**Confirmed broken**, and worse than the other gaps: splitting each token on
the *first* `:` (correct for `host:port`) truncates an IPv6 literal at its
*first internal* colon, since the literal itself is colon-delimited:

```text
extract_hosts("mongodb://[::1]:27017/mydb")                      -> ['[']
extract_hosts("mongodb://[2001:db8::2]:27017/mydb")               -> ['[2001']
```

`'['` and `'[2001'` are near-meaningless fragments — worse than the
name-only collision this whole investigation exists to prevent, since
**every** bracketed-IPv6 config would collapse toward the same one- or
two-character prefix, colliding services that don't even share a resource
name in common. Unlike the partial-host-subset case (b), this is not a
defensible false-negative-direction limitation — it produces false
*positives* between arbitrarily unrelated IPv6-addressed services and was
fixed rather than documented.

**Fix:** detect a token starting with `[`, find the matching `]`, and take
everything through the closing bracket as the host (skip the `:port`-style
split entirely for that token):

```python
if token.startswith("["):
    end = token.find("]")
    host = token[: end + 1].lower() if end != -1 else token.lower()
else:
    host = token.split(":", 1)[0].strip().lower()
```

```text
extract_hosts("mongodb://[::1]:27017/mydb")                                    -> ['[::1]']
extract_hosts("mongodb://[2001:db8::2]:27017,[::1]:27017/mydb")                -> ['[2001:db8::2]', '[::1]']
extract_hosts("mongodb://[::1]:27017,[2001:db8::2]:27017/mydb")                -> ['[2001:db8::2]', '[::1]']  # order-independent, matches previous
```

Regression-checked against every case from the original addendum (host
order, partial subset, `mongodb+srv://`, Kafka `bootstrap.servers`) — all
unchanged. `identity_key`'s shape and the rest of its definition are
unaffected; only the per-token host-extraction step inside `extract_hosts`
changes. ADR-0032 Surface B amended again in place; no new ADR (same
reasoning as both prior amendments).
