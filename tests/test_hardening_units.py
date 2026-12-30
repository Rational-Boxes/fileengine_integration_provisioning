# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Exact-boundary tests added to kill mutants the existing suite let survive
(tests/mutation/cases.py). Each names the boundary it pins."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jwt")

from provisioning_service import auth, blueprint as bp, netutil  # noqa: E402
from provisioning_service.engine import Engine  # noqa: E402

from fakes import FakeActions, FakeCore, FakeResources  # noqa: E402
from test_api import _body, _harness, _tok  # noqa: E402
from test_engine import _req  # noqa: E402


# --- identity -------------------------------------------------------------------

def test_the_provisioning_capability_alone_is_not_an_integration():
    ctx = auth.context_from_claims({"sub": "i", "amr": ["pwd"], "capabilities": ["provisioning"]})
    assert not ctx.is_integration()
    ctx = auth.context_from_claims({"sub": "i", "amr": ["integration"], "capabilities": []})
    assert not ctx.is_integration()
    with pytest.raises(auth.AuthError) as e:
        auth.authorize_integration(ctx, client_ip="198.51.100.7", enforce_aip=False)
    assert e.value.code == "not_integration"


# --- validation bounds are inclusive ----------------------------------------------

def _chain(n):
    root = {"name": "R"}
    cur = root
    for i in range(n):
        child = {"name": f"c{i}"}
        cur["children"] = [child]
        cur = child
    return root


def test_exactly_max_nodes_and_max_depth_are_accepted():
    doc = {"root": _chain(4)}                     # 5 nodes, depth 4
    assert bp.validate(doc, max_nodes=5, max_depth=4) == []
    errs = bp.validate(doc, max_nodes=4, max_depth=3)
    assert any("too large" in e for e in errs) and any("too deep" in e for e in errs)


def test_the_cull_versions_token_is_a_valid_permission():
    doc = {"root": {"name": "R", "acls": [{"principal": "role:x", "allow": ["r", "CULL_VERSIONS"]}]}}
    assert bp.validate(doc) == []


def test_a_required_param_with_a_default_is_not_missing():
    doc = {"params": {"a": {"type": "string", "required": True, "default": "D"},
                      "b": {"type": "string", "required": True}}}
    assert bp.missing_required_params(doc, {}) == ["b"]


# --- the API: ownership --------------------------------------------------------------

def test_another_integration_cannot_inspect_the_space():
    client, _prov, _core = _harness()
    uid = client.post("/v1/provisioning/spaces", json=_body(), headers=_tok()).json()["space_uid"]
    r = client.get(f"/v1/provisioning/spaces/{uid}", params={"tenant": "t1"},
                   headers=_tok(sub="other-crm"))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    r = client.get(f"/v1/provisioning/spaces/{uid}/config", params={"tenant": "t1"},
                   headers=_tok(sub="other-crm"))
    assert r.status_code == 404


# --- the engine: a dry run over an existing space ------------------------------------

def test_a_dry_run_over_an_existing_space_writes_nothing():
    core = FakeCore()
    eng = Engine(core, FakeResources(), FakeActions())
    eng.apply(_req())                                  # the space exists now
    before = list(core.calls)
    r = eng.apply(_req(dry_run=True))
    assert r.status == "planned"
    assert core.calls == before                        # no metadata, ACL or mkdir
    assert {n["action"] for n in r.nodes} == {"existing"}


# --- client IP: a spoofed left-most hop ----------------------------------------------

def test_a_client_supplied_xff_hop_is_not_believed():
    """The client can write anything at the LEFT of X-Forwarded-For; only the
    hop our trusted proxy appended (the right-most untrusted one) is real."""
    ip = netutil.derive_client_ip("127.0.0.1", "6.6.6.6, 198.51.100.7, 10.0.0.2",
                                  trusted_proxies=["127.0.0.1", "10.0.0.0/24"])
    assert ip == "198.51.100.7"
