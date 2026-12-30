# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""PgStore — the production store — against a real Postgres.

Until 2026-12-30 nothing tested PgStore at all, although test_stores.py said
it was "integration-tested separately". These run against PROV_PG_* (the
service's own config; defaults localhost:5434 / provisioning) and skip, naming
the DSN, when that Postgres is unreachable. Each test uses its own throwaway
tenant schema and drops it afterwards, so they are safe on a shared database.
"""
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from provisioning_service import schema  # noqa: E402
from provisioning_service.config import Config  # noqa: E402
from provisioning_service.engine import ApplyRequest, ApplyResult  # noqa: E402
from provisioning_service.stores import PgStore  # noqa: E402


@pytest.fixture
def store():
    cfg = Config()
    try:
        psycopg.connect(host=cfg.pg_host, port=cfg.pg_port, user=cfg.pg_user,
                        password=cfg.pg_password, dbname=cfg.pg_database,
                        connect_timeout=2).close()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"provisioning Postgres not reachable at {cfg.pg_host}:{cfg.pg_port}"
                    f"/{cfg.pg_database} as {cfg.pg_user} (set PROV_PG_*): {type(e).__name__}")
    s = PgStore(cfg)
    tenant = f"hardening{uuid.uuid4().hex[:10]}"
    s.tenant = tenant
    s.ensure_tenant(tenant)
    yield s
    conn = s._conn()
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema.schema_name(tenant)}" CASCADE')
    conn.commit()
    conn.close()


def _req(tenant, external_id="p1", **over):
    base = dict(tenant=tenant, external_id=external_id, version="1",
                blueprint={"name": "bp", "root": {"name": "X"}}, params={"a": 1},
                integration_id="acme", namespace="acme")
    base.update(over)
    return ApplyRequest(**base)


def _result(space_uid="uid-1", resources=None):
    return ApplyResult(external_id="p1", blueprint_name="bp", version="1",
                       status="reconciled", space_uid=space_uid,
                       nodes=[{"path": ".", "uid": space_uid, "action": "created"},
                              {"path": "A", "uid": space_uid + "-a", "action": "created"}],
                       actions=[{"ref": "r1", "folder_uid": space_uid, "binding_id": "b1",
                                 "type": "sorter"}],
                       resources=resources or [])


def test_persist_find_inspect_and_soft_delete_round_trip(store):
    t = store.tenant
    assert store.find_space(t, "acme", "p1") is None
    row = store.persist(t, _req(t), _result())
    again = store.persist(t, _req(t, version="2"), _result())
    assert again["id"] == row["id"]                      # idempotent by external_id
    got = store.get_space_by_uid(t, "uid-1")
    assert got["external_id"] == "p1" and got["integration_id"] == "acme"
    assert {n["path"] for n in got["nodes"]} == {".", "A"}
    assert got["bindings"][0]["binding_id"] == "b1"
    assert got["blueprint"] == {"name": "bp", "root": {"name": "X"}}
    assert got["params"] == {"a": 1}
    assert store.find_space(t, "acme", "p1")["status"] == "reconciled"
    assert store.soft_delete_space(t, "uid-1") is True
    assert store.find_space(t, "acme", "p1")["status"] == "deleted"
    assert store.soft_delete_space(t, "nope") is False
    assert store.get_space_by_uid(t, "nope") is None


def test_another_integration_does_not_see_the_space_by_external_id(store):
    t = store.tenant
    store.persist(t, _req(t), _result())
    assert store.find_space(t, "someone-else", "p1") is None


def test_resource_apply_find_and_forced_delete(store):
    t = store.tenant
    store.apply_resource(t, "acme", "classifier_set", "shared", "cs:1", "acme")
    store.apply_resource(t, "acme", "classifier_set", "shared", "cs:2", "acme")   # upsert
    assert store.find_resource(t, "acme", "classifier_set", "shared")["service_object_id"] == "cs:2"
    assert store.delete_resource(t, "acme", "classifier_set", "shared", force=True) is True
    assert store.find_resource(t, "acme", "classifier_set", "shared") is None


def test_a_resource_used_by_a_space_is_counted_and_not_deletable(store):
    """Was a bug: PgStore never maintained ref_count, so the resource_in_use
    guard on DELETE /resources was dead code in production."""
    t = store.tenant
    used = [{"ref": "r", "type": "classifier_set", "name": "acme/x", "id": "cs:1", "action": "applied"}]
    store.apply_resource(t, "acme", "classifier_set", "acme/x", "cs:1", "acme")
    store.persist(t, _req(t), _result(resources=used))
    assert store.find_resource(t, "acme", "classifier_set", "acme/x")["ref_count"] == 1
    store.persist(t, _req(t, version="2"), _result(resources=used))   # a reconcile is not a new user
    assert store.find_resource(t, "acme", "classifier_set", "acme/x")["ref_count"] == 1
    store.persist(t, _req(t, external_id="p2"), _result(space_uid="uid-2", resources=used))
    assert store.find_resource(t, "acme", "classifier_set", "acme/x")["ref_count"] == 2
    assert store.delete_resource(t, "acme", "classifier_set", "acme/x") is False
    assert store.delete_resource(t, "acme", "classifier_set", "acme/x", force=True) is True


def test_a_resource_first_seen_in_a_space_is_recorded_and_counted(store):
    """As InMemoryStore does: a space's resource need not have come through
    POST /resources to be counted."""
    t = store.tenant
    store.persist(t, _req(t), _result(resources=[
        {"ref": "r", "type": "notify_template", "name": "acme/n", "id": "nt:1", "action": "applied"}]))
    got = store.find_resource(t, "acme", "notify_template", "acme/n")
    assert got == {"service_object_id": "nt:1", "ref_count": 1}


def test_one_failed_statement_does_not_poison_the_store(store):
    """Was a bug: one shared connection, no rollback, so a single failed
    statement aborted the transaction for every later request."""
    t = store.tenant
    with pytest.raises(psycopg.errors.UndefinedTable):
        store.find_space(f"neverprovisioned{uuid.uuid4().hex[:8]}", "acme", "p1")
    assert store.find_space(t, "acme", "p1") is None        # the next request must work
