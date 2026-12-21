# Investigation 022 — Why `datasources`/`datasource_references` is still 0 on real Campaign config

| Field | Value |
|-------|-------|
| Status | **Root cause confirmed with real file evidence.** Not the same-file-vs-cross-file assumption per se — same-file co-occurrence *does* happen — the scanner's key-suffix patterns don't match this codebase's actual naming conventions. Design question + concrete proposal presented, **not implemented** (needs review) |
| Date | 2026-07-26 |
| Scope | `find_datasource_references` (`src/workgraph/graph/config_refs.py`), specifically `_mongo_hits`/`_kafka_hits`'s key-suffix matching, validated against real `.properties` files in `binder`, `campaign-dps`, `tasker`, `offer-selector-service` |
| Related | Investigation 019 (`datasources=0`, `datasource_references=0` on the live daemon DB after a real 978-edge correlate) |
| Method | Read (did not modify) real config files in the Campaign checkout; grepped repo-wide for the scanner's four key shapes; inspected two full files line-by-line where a same-file candidate existed, checking comment status and exact key text against the scanner's regexes |
| Next free ID at start | Investigation 022 |

## Cheaper explanation ruled out first

Before anything else: do any of the 11 correlated repos have Mongo/Kafka config at all? **Yes, extensively.** Repo-wide counts of files containing any of the four scanner-relevant key shapes:

| Repo | `.mongodb.uri`/`.mongodb.url`-ending keys | `.collection-name` / `.collection.<x>` | `.bootstrap-servers`/`.bootstrap.servers` | `kafka.topics.*` |
|---|---|---|---|---|
| binder | 1 file | 0 | many (dozens of profile files) | 0 |
| campaign-dps | 0 | 0 | many (dozens of profile files) | 0 |
| tasker | 7 files | 0 | 0 | 0 |
| campaign-ai-dlc | 6 files (topology YAML, not app config) | 0 | 0 | 0 |
| offer-selector-service | 0 | 0 | 0 | 0 |
| avengers, campaign-admin-be, datasnack, datasnack-batch, dt-lambda, user_survey | 0 | 0 | 0 | 0 |

So the cheap explanation ("none of these repos declare Mongo/Kafka") is **false** — `campaign-dps` and `binder` alone have dozens of Kafka broker configs; `tasker` has real, live Mongo URIs. The zero count needs a real explanation.

## Step 1 — Kafka: same file, but the topic-key convention doesn't match

`campaign-dps/src/main/resources/stream/application-ledger-nonprod.properties` (the same file Investigation 017 already cited for `cable.configuration.ledger.supported.clients=binder`) has, uncommented, in the same file:

```properties
cable.configuration.ledger.bootstrap.servers=kafka1-nco.sandbox.analytics.example.internal:9092,kafka2-nco.sandbox.analytics.example.internal:9092,kafka3-nco.sandbox.analytics.example.internal:9092
...
cable.configuration.ledger.kafka.topic=campaign_process_step_ledger
```

**Same-file co-occurrence genuinely holds here** — a real broker key and a real topic name, both live, both in one file. But `_KAFKA_TOPIC_KEY = re.compile(r"(^|\.)kafka\.topics\.", re.IGNORECASE)` requires the literal substring `kafka.topics.` (plural, as a prefix-style namespace). The real key is `cable.configuration.ledger.kafka.topic` — **singular** `kafka.topic`, used as a **suffix** on an app-specific prefix (`cable.configuration.ledger.*`), not `kafka.topics.<name>` as a standalone namespace. The regex never matches. Repo-wide, `kafka.topics.` (the scanner's assumed shape) appears **zero times** in any of the 11 repos — not because topics aren't configured, but because nothing in this codebase uses that literal shape.

## Step 2 — Mongo: same file, but the collection-key convention doesn't match either

`tasker/tasker-core/src/main/resources/application-prod.properties` has, uncommented:

```properties
spring.data.mongodb.database=engagement
spring.data.mongodb.uri=mongodb://engagement:${prod.mongo.configuration.enagement.lm.password}@oa-lm1-mongo.intra.oa.example.internal:27017,.../engagement?authSource=admin
...
mongo.configuration.oneapp.gdc.collection=meta_data
mongo.configuration.oneapp.gdc.usersCollection=users
...
coupon.mongo.configuration.gdc.usersCouponCollection=users_coupon_usage
```

`_MONGO_URI_SUFFIXES = (".uri", ".url")` matches `spring.data.mongodb.uri` (ends in `.uri`) and `_MONGO_DATABASE_SUFFIX = ".database"` matches `spring.data.mongodb.database` — **same-file co-occurrence again genuinely holds**, and the host/database side of the match works correctly. But the collection-identity side does not: `_MONGO_COLLECTION_NAME_SUFFIX = ".collection-name"` and `_MONGO_COLLECTION_DOTTED = re.compile(r"\.collection\.[A-Za-z0-9_-]+$")` require the key to literally end in `-name` or `.collection.<more-segments>`. The real keys end bare in `.collection` (no suffix at all) or in camelCase compounds (`.usersCollection`, `.usersCouponCollection`) with no separating dot before "Collection" — neither pattern matches. This isn't a one-off: `application-prod.properties` alone has **20+** `<region>.collection`/`<region>.usersCollection` lines, none matching.

(Separately, and not the focus of this investigation but worth flagging: this same file has ~20 *different* logical Mongo clusters, one per country/region, each with its own `.addresses=`-keyed host — a naming convention the scanner doesn't recognize as a host signal at all. Even if the collection-key patterns were widened, `_mongo_hits`'s "one `uri_entry` per file" model would misattribute all of those regional collections to the single unrelated `spring.data.mongodb.uri` it does find, since it doesn't group entries by logical block within a file. Flagging this now so it isn't rediscovered as a surprise later if the key-pattern fix below is picked up.)

## What this means for the original question

The prompt anticipated two outcomes: same-file co-occurrence holds and something else explains zero (investigate further), or same-file co-occurrence doesn't hold (propose dropping it). **Neither is quite right.** Same-file co-occurrence *does* hold in concrete, real, uncommented examples for both Mongo and Kafka — so the "something else" to investigate further, per the prompt's own branching, turned out to be the scanner's key-suffix patterns being written for one specific naming convention (`kafka.topics.<name>`, `*.collection-name`) that doesn't match this codebase's actual conventions (`*.kafka.topic` suffix, `*.collection`/`*.usersCollection` bare/camelCase). The same-file requirement itself is not what's blocking these two concrete cases.

## Concrete recommendation (not a menu) — scoped to what's actually broken

Widen the key-suffix regexes to cover the conventions observed in real config, without touching the same-file architecture at all (it isn't the problem here):

- Kafka topic: also match a bare `.kafka.topic` suffix (singular), not only the `kafka.topics.` prefix form.
- Mongo collection: also match bare `.collection` and camelCase `.<x>Collection` suffixes, not only `.collection-name`/`.collection.<x>`.

This is a narrow, surgical widening of two regexes — it does not require inventing a new identity-matching architecture, dropping the host requirement, or adding a new confidence tier, because the cases found here already have a real host/URI in the same file. **Separately and independently**, the prompt's own proposed fallback (matching collection/topic name alone across members when no same-file host is found, at a lower confidence tier than today's ENV-PAIRED/SHARED RESOURCE) remains a real, valid design question for the cases that *are* genuinely split across files or externalized (this investigation didn't find a concrete same-file-fails case to justify it yet, but didn't rule one out either — the `.addresses=`-keyed regional Mongo blocks above are a candidate if the "one URI per file" grouping problem is tackled). That is a bigger architectural change than the regex widening and deserves its own review, not a decision made here.

## Explicit non-actions

- No change to `src/workgraph/graph/config_refs.py` — read-only investigation, per the brief.
- No change to the real Campaign config files (read-only).
- No fallback identity-matching design implemented — presented as an open question for review, not decided here.

## Hit / miss

| Check | Result |
|-------|--------|
| Cheaper explanation (no Mongo/Kafka config at all in the 11 repos) ruled out first | **Ruled out** — extensive Kafka config in `binder`/`campaign-dps`; live Mongo URIs in `tasker` |
| Same-file co-occurrence holds in at least one real, concrete case per datasource kind | **Hit** — `campaign-dps`'s ledger stream file (Kafka); `tasker`'s `application-prod.properties` (Mongo) |
| Same-file assumption is the reason for the zero count | **Miss** — it holds in both concrete cases found; the key-suffix regexes are the actual blocker |
| Concrete, evidenced recommendation given (not a menu) | **Hit** — widen two specific regexes to the observed real conventions; the prompt's own fallback idea kept separate as an open, bigger design question, not conflated with this narrower fix |
