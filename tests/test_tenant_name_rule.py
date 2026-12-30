# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Decision 1 (2026-12-30): a tenant name taken from a request is a tenant only
if it FULLY matches ``[a-z0-9_]+`` (a case variant lower-cased, ASCII only).

Here: the ``tenant`` of every body (apply, config patch, resource) and every
``tenant`` query parameter. Anything else is a 422 -- before the scope check,
the LDAP OU check or a schema name, and after authentication."""
import pytest

pytest.importorskip("fastapi")

from provisioning_service import schema  # noqa: E402

from test_api import _body, _harness, _tok  # noqa: E402

BAD = ["Acme-1", "acme.1", "acme\n", " acme", "a b", "a,ou=x", "é", "Kcme", "*", "",
       "x" * 0]


@pytest.mark.parametrize("bad", BAD + [None, 7, ["t1"]])
def test_an_unusable_body_tenant_is_a_422_before_anything_else(bad):
    client, _, _ = _harness()
    r = client.post("/v1/provisioning/spaces", json=_body(tenant=bad), headers=_tok())
    assert r.status_code == 422, r.text


def test_a_case_variant_body_tenant_is_lower_cased_before_the_scope_check():
    client, prov, _ = _harness()
    # The claim scopes the integration to `t1`; `T1` is the same tenant.
    r = client.post("/v1/provisioning/spaces", json=_body(tenant="T1"),
                    headers=_tok(prov_tenants=["t1"]))
    assert r.status_code == 200, r.text
    assert prov.store.find_space("t1", "acme-crm", "proj-1") is not None


def test_a_scope_prefix_cannot_be_met_by_a_non_tenant_name():
    client, _, _ = _harness()
    r = client.post("/v1/provisioning/spaces", json=_body(tenant="t1-other"),
                    headers=_tok(prov_tenants=["t1*"]))
    assert r.status_code == 422


QUERY_ROUTES = [("get", "/v1/provisioning/spaces"), ("get", "/v1/provisioning/spaces/u1"),
                ("get", "/v1/provisioning/spaces/u1/config"),
                ("delete", "/v1/provisioning/spaces/u1"),
                ("delete", "/v1/provisioning/resources/classifier_set/n")]


@pytest.mark.parametrize("bad", ["Acme-1", "a.b", "a\n", "é", "Kcme", "a,ou=x"])
@pytest.mark.parametrize("method,path", QUERY_ROUTES)
def test_an_unusable_tenant_query_is_a_422(method, path, bad):
    client, _, _ = _harness()
    r = getattr(client, method)(path, params={"tenant": bad}, headers=_tok())
    assert r.status_code == 422, (path, r.status_code, r.text)
    assert r.json()["detail"] == {"code": "invalid_tenant"}


@pytest.mark.parametrize("method,path", QUERY_ROUTES)
def test_an_unauthenticated_bad_tenant_is_still_401(method, path):
    client, _, _ = _harness()
    assert getattr(client, method)(path, params={"tenant": "a.b"}).status_code == 401


@pytest.mark.parametrize("bad", ["Acme-1", "a b", "é"])
def test_patch_and_resource_bodies_refuse_an_unusable_tenant(bad):
    client, _, _ = _harness()
    r = client.patch("/v1/provisioning/spaces/u1/config", json={"tenant": bad, "params": {}},
                     headers=_tok())
    assert r.status_code == 422
    r = client.post("/v1/provisioning/resources",
                    json={"tenant": bad, "type": "classifier_set", "name": "n"}, headers=_tok())
    assert r.status_code == 422


def test_distinct_tenants_no_longer_share_a_schema():
    """The recorded collision: `Acme-1` and `acme_1` both became tenant_acme_1."""
    assert schema.schema_name("acme_1") == "tenant_acme_1"
    with pytest.raises(ValueError):
        schema.schema_name("Acme-1")
