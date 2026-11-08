# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 Surface B: datasource_refs scanner, identity_key, DatasourceStore.

Reproduces Investigation 013's negative/positive controls and all four
addendum cases as real, committed regression tests (the investigation itself
only ran an ad hoc, uncommitted probe script) — this is the code that closes
that loop.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.graph.config_refs import (
    datasource_identity_key,
    extract_hosts,
    find_datasource_references,
    normalized_host,
)
from workgraph.graph.store import DatasourceStore

# --- identity_key: Investigation 013 negative/positive controls -----------


def test_name_only_would_collide_but_qualified_key_does_not() -> None:
    """Investigation 013 negative control: two unrelated services sharing a
    collection name on different clusters must not collide."""
    a = datasource_identity_key(
        kind="mongo_collection",
        host_value="mongodb://mongo-cluster-a.internal:27017",
        database_or_namespace="serviceA",
        resource_name="users",
    )
    b = datasource_identity_key(
        kind="mongo_collection",
        host_value="mongodb://mongo-cluster-b.internal:27017",
        database_or_namespace="serviceB",
        resource_name="users",
    )
    assert a != b
    assert a == "mongo-cluster-a.internal/serviceA::users"
    assert b == "mongo-cluster-b.internal/serviceB::users"


def test_genuinely_shared_cluster_unifies_to_one_key() -> None:
    """Investigation 013 positive control: the actual EM scenario
    (binder-mtv <-> campaign-dps-mtv on one Mongo) must unify."""
    binder = datasource_identity_key(
        kind="mongo_collection",
        host_value="mongodb://mongo-prod.internal:27017",
        database_or_namespace="campaign",
        resource_name="campaigns",
    )
    dps = datasource_identity_key(
        kind="mongo_collection",
        host_value="mongodb://mongo-prod.internal:27017",
        database_or_namespace="campaign",
        resource_name="campaigns",
    )
    assert binder == dps == "mongo-prod.internal/campaign::campaigns"


# --- extract_hosts: Investigation 013 addenda ------------------------------


def test_host_list_order_independent() -> None:
    """Addendum case (a): same replica set, different host order, same key."""
    h1 = extract_hosts("mongodb://host1:27017,host2:27017,host3:27017/mydb")
    h2 = extract_hosts("mongodb://host3:27017,host1:27017,host2:27017/mydb")
    assert h1 == h2 == ["host1", "host2", "host3"]


def test_partial_host_subset_differs_from_full_list() -> None:
    """Addendum case (b): documented limitation, left unfixed by design —
    a partial seed-host config is a different (false-negative) datasource
    from the full replica-set list, never a false-positive collision."""
    full = extract_hosts("mongodb://host1:27017,host2:27017,host3:27017/mydb")
    partial = extract_hosts("mongodb://host1:27017,host2:27017/mydb")
    assert partial != full
    assert partial == ["host1", "host2"]


def test_mongodb_srv_uri_round_trips() -> None:
    """Addendum case (c): single stable DNS host, no comma, no port."""
    assert extract_hosts("mongodb+srv://cluster0.mongodb.net/mydb") == [
        "cluster0.mongodb.net"
    ]


def test_kafka_bare_authority_same_logic_no_special_case() -> None:
    """Addendum case (d): Kafka's bare bootstrap.servers shares the same
    comma-authority shape once the "no scheme://" fallback applies."""
    k1 = extract_hosts("host1:9092,host2:9092")
    k2 = extract_hosts("host2:9092,host1:9092")
    assert k1 == k2 == ["host1", "host2"]


def test_bracketed_ipv6_host_not_truncated() -> None:
    """Addendum 2: naive first-colon split truncates '[::1]:27017' to '['."""
    assert extract_hosts("mongodb://[::1]:27017/mydb") == ["[::1]"]
    assert extract_hosts("mongodb://[2001:db8::2]:27017,[::1]:27017/mydb") == [
        "[2001:db8::2]",
        "[::1]",
    ]


def test_kafka_identity_key_has_no_database_segment() -> None:
    key = datasource_identity_key(
        kind="kafka_topic",
        host_value="broker.internal:9092",
        database_or_namespace="",
        resource_name="campaign-events",
    )
    assert key == "broker.internal::campaign-events"


def test_normalized_host_joins_sorted_deduped_list() -> None:
    assert normalized_host("mongodb://b:1,a:1,a:1/x") == "a,b"


# --- find_datasource_references: scanner -----------------------------------


def _write_properties(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_scanner_extracts_mongo_and_kafka_from_same_file(tmp_path: Path) -> None:
    repo = tmp_path / "binder-mtv"
    _write_properties(
        repo / "src" / "main" / "resources" / "application.properties",
        "\n".join(
            [
                "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017",
                "spring.data.mongodb.database=campaign",
                "spring.data.mongodb.collection-name=campaigns",
                "kafka.bootstrap-servers=broker.internal:9092",
                "kafka.topics.campaign-events=campaign-events",
                "# a comment line=ignored",
            ]
        ),
    )
    hits = find_datasource_references(repo, repo_name="binder-mtv")
    by_kind = {h.kind: h for h in hits}
    assert by_kind["mongo_collection"].name == "campaigns"
    assert (
        by_kind["mongo_collection"].identity_key
        == "mongo-prod.internal/campaign::campaigns"
    )
    assert by_kind["kafka_topic"].name == "campaign-events"
    assert by_kind["kafka_topic"].identity_key == "broker.internal::campaign-events"


def test_scanner_pairs_within_one_file_only(tmp_path: Path) -> None:
    """A collection key in a file with no uri key in that same file yields
    nothing — one file is one config context, no cross-file pairing."""
    repo = tmp_path / "svc"
    _write_properties(
        repo / "a.properties", "spring.data.mongodb.collection-name=orphan\n"
    )
    _write_properties(
        repo / "b.properties", "spring.data.mongodb.uri=mongodb://host:27017/db\n"
    )
    assert find_datasource_references(repo, repo_name="svc") == []


def test_scanner_two_repos_same_cluster_produce_matching_identity_keys(
    tmp_path: Path,
) -> None:
    """The actual EM scenario reproduced via the scanner end-to-end."""
    for repo_name in ("binder-mtv", "campaign-dps-mtv"):
        _write_properties(
            tmp_path / repo_name / "application.properties",
            "\n".join(
                [
                    "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017",
                    "spring.data.mongodb.database=campaign",
                    "spring.data.mongodb.collection-name=campaigns",
                ]
            ),
        )
    binder_hits = find_datasource_references(
        tmp_path / "binder-mtv", repo_name="binder-mtv"
    )
    dps_hits = find_datasource_references(
        tmp_path / "campaign-dps-mtv", repo_name="campaign-dps-mtv"
    )
    assert len(binder_hits) == len(dps_hits) == 1
    assert binder_hits[0].identity_key == dps_hits[0].identity_key


def test_scanner_no_hit_without_uri_or_bootstrap(tmp_path: Path) -> None:
    repo = tmp_path / "svc"
    _write_properties(
        repo / "application.properties",
        "spring.data.mongodb.collection-name=orphan\nkafka.topics.x=x\n",
    )
    assert find_datasource_references(repo, repo_name="svc") == []


# --- Investigation 022: key-suffix widening (real Campaign config shapes) --


def test_scanner_matches_real_campaign_dps_kafka_topic_singular_suffix(
    tmp_path: Path,
) -> None:
    """Investigation 022 Step 1: campaign-dps's real ledger stream file uses
    a singular `.kafka.topic` suffix on an app-specific prefix, not the
    `kafka.topics.<name>` prefix/namespace form the scanner originally only
    matched. Real key/value pair (line content verbatim from the checkout,
    minus unrelated surrounding lines)."""
    repo = tmp_path / "campaign-dps"
    _write_properties(
        repo
        / "src"
        / "main"
        / "resources"
        / "stream"
        / "application-ledger-nonprod.properties",
        "\n".join(
            [
                "cable.configuration.ledger.bootstrap.servers="
                "kafka1-nco.sandbox.analytics.example.internal:9092,"
                "kafka2-nco.sandbox.analytics.example.internal:9092,"
                "kafka3-nco.sandbox.analytics.example.internal:9092",
                "cable.configuration.ledger.kafka.topic=campaign_process_step_ledger",
            ]
        ),
    )
    hits = find_datasource_references(repo, repo_name="campaign-dps")
    assert len(hits) == 1
    hit = hits[0]
    assert hit.kind == "kafka_topic"
    assert hit.name == "campaign_process_step_ledger"
    assert hit.identity_key.endswith("::campaign_process_step_ledger")
    assert "kafka1-nco.sandbox.analytics.example.internal" in hit.identity_key


def test_scanner_matches_real_tasker_bare_and_camelcase_collection_keys(
    tmp_path: Path,
) -> None:
    """Investigation 022 Step 2: tasker's real application-prod.properties
    uses a bare `.collection` suffix and camelCase `*Collection` compounds,
    neither matched by the original `.collection-name`/`.collection.<x>`
    patterns. Real key shapes from the checkout (password placeholder
    simplified; irrelevant to host/database extraction)."""
    repo = tmp_path / "tasker"
    _write_properties(
        repo
        / "tasker-core"
        / "src"
        / "main"
        / "resources"
        / "application-prod.properties",
        "\n".join(
            [
                "spring.data.mongodb.database=engagement",
                "spring.data.mongodb.uri=mongodb://engagement:pw@"
                "oa-lm1-mongo.intra.oa.example.internal:27017/engagement"
                "?authSource=admin",
                "mongo.configuration.oneapp.gdc.collection=meta_data",
                "mongo.configuration.oneapp.gdc.usersCollection=users",
                "coupon.mongo.configuration.gdc.usersCouponCollection="
                "users_coupon_usage",
            ]
        ),
    )
    hits = find_datasource_references(repo, repo_name="tasker")
    by_name = {h.name: h for h in hits}
    assert set(by_name) == {"meta_data", "users", "users_coupon_usage"}
    for hit in hits:
        assert hit.kind == "mongo_collection"
        assert hit.identity_key.startswith(
            "oa-lm1-mongo.intra.oa.example.internal/engagement::"
        )


def test_investigation_022_side_risk_multi_region_collections_share_one_uri(
    tmp_path: Path,
) -> None:
    """Documented limitation (Investigation 022 side-risk, mirrored on
    Investigation 013's partial-host-subset posture): widening the
    collection-key patterns means every matching key in a file is now
    attributed to that file's single (first-found) URI, even when the file
    actually declares several distinct regional clusters (tasker's real
    shape: ~20 `.addresses=`-keyed regional blocks, a signal this scanner
    doesn't recognize as a host at all, sharing one file with one
    `spring.data.mongodb.uri`). Confirms the misattribution is real — every
    region's collection collapses onto the one URI's identity — rather than
    silently assuming it doesn't happen. Still strictly better than the
    prior zero-signal state: no cross-repo false positive is introduced,
    only within-file host precision is lost for this shape."""
    repo = tmp_path / "tasker"
    _write_properties(
        repo
        / "tasker-core"
        / "src"
        / "main"
        / "resources"
        / "application-prod.properties",
        "\n".join(
            [
                "spring.data.mongodb.database=engagement",
                "spring.data.mongodb.uri=mongodb://engagement:pw@"
                "oa-lm1-mongo.intra.oa.example.internal:27017/engagement",
                # Regional blocks: real shape is `.addresses=`-keyed, not
                # recognized as a host signal by this scanner at all.
                "region.in.mongo.addresses=in-mongo.intra.oa.example.internal:27017",
                "region.in.mongo.collection=in_meta_data",
                "region.sg.mongo.addresses=sg-mongo.intra.oa.example.internal:27017",
                "region.sg.mongo.usersCollection=sg_users",
            ]
        ),
    )
    hits = find_datasource_references(repo, repo_name="tasker")
    by_name = {h.name: h for h in hits}
    assert set(by_name) == {"in_meta_data", "sg_users"}
    # Both regions' collections were misattributed to the single file-level
    # URI's host — neither region's own `.addresses=` host was used, since
    # `_mongo_hits` doesn't recognize that key shape and pairs by file only.
    identity_keys = {h.identity_key for h in hits}
    assert all(
        key.startswith("oa-lm1-mongo.intra.oa.example.internal/engagement::")
        for key in identity_keys
    )
    assert "in-mongo.intra.oa.example.internal" not in "".join(identity_keys)
    assert "sg-mongo.intra.oa.example.internal" not in "".join(identity_keys)


# --- DatasourceStore ---------------------------------------------------


def test_datasource_store_get_or_create_unifies_identity_key(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = DatasourceStore(db)

    binder_root = tmp_path / "binder-mtv"
    _write_properties(
        binder_root / "application.properties",
        "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017\n"
        "spring.data.mongodb.database=campaign\n"
        "spring.data.mongodb.collection-name=campaigns\n",
    )
    dps_root = tmp_path / "campaign-dps-mtv"
    _write_properties(
        dps_root / "application.properties",
        "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017\n"
        "spring.data.mongodb.database=campaign\n"
        "spring.data.mongodb.collection-name=campaigns\n",
    )
    binder_hits = find_datasource_references(binder_root, repo_name="binder-mtv")
    dps_hits = find_datasource_references(dps_root, repo_name="campaign-dps-mtv")
    store.replace_repo_references("/repos/binder-mtv", binder_hits)
    store.replace_repo_references("/repos/campaign-dps-mtv", dps_hits)

    ds_ids = store.datasource_ids_for_repo("/repos/binder-mtv")
    assert len(ds_ids) == 1
    assert ds_ids == store.datasource_ids_for_repo("/repos/campaign-dps-mtv")

    refs = store.references_for_datasource(ds_ids[0])
    assert {r.repo_key for r in refs} == {
        "/repos/binder-mtv",
        "/repos/campaign-dps-mtv",
    }
    db.close()


def test_datasource_store_replace_scoped_to_one_repo(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = DatasourceStore(db)
    repo_root = tmp_path / "svc"
    _write_properties(
        repo_root / "application.properties",
        "spring.data.mongodb.uri=mongodb://host:27017/db\n"
        "spring.data.mongodb.collection-name=things\n",
    )
    hits = find_datasource_references(repo_root, repo_name="svc")
    store.replace_repo_references("/repos/a", hits)
    store.replace_repo_references("/repos/b", hits)
    ds_id = store.datasource_ids_for_repo("/repos/a")[0]
    assert len(store.references_for_datasource(ds_id)) == 2

    # Re-scanning "a" with no hits must remove only "a"'s reference.
    store.replace_repo_references("/repos/a", [])
    refs = store.references_for_datasource(ds_id)
    assert [r.repo_key for r in refs] == ["/repos/b"]
    db.close()


def test_datasource_store_unknown_id_raises(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = DatasourceStore(db)
    with pytest.raises(KeyError):
        store.get_datasource("nope")
    db.close()
