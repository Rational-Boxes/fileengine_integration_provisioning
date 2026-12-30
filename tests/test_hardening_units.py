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
from test_api import ABSENT, _body, _doc, _harness, _tok  # noqa: E402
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


# --- fix/hardening-findings: the scope ceilings, exactly ---------------------------

def _post(client, body, **claims):
    from fastapi.testclient import TestClient
    c = TestClient(client.app, raise_server_exceptions=False)
    return c.post("/v1/provisioning/spaces", json=body, headers=_tok(**claims))


def test_prov_principals_admits_a_matching_grant_and_its_glob():
    client, _prov, core = _harness()
    r = _post(client, _body(params={"code": "X", "role": "project:x"}),
              prov_principals=["role:project:*"])
    assert r.status_code == 200, r.text
    assert any(c[0] == "grant" and c[2] == "role:project:x" for c in core.calls), core.calls


def test_prov_principals_refusal_names_the_principal_and_grants_nothing():
    client, _prov, core = _harness()
    r = _post(client, _body(params={"code": "X", "role": "project"}),   # "role:project" ≠ "role:project:*"
              prov_principals=["role:project:*"])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "principal_not_allowed"
    assert r.json()["detail"]["principal"] == "role:project"
    assert [c for c in core.calls if c[0] in ("grant", "make_dir")] == []


@pytest.mark.parametrize("scope", [None, [], ["*"], ["role:*"]])
def test_system_admin_is_never_grantable(scope):
    client, _prov, core = _harness()
    claims = {"prov_principals": ABSENT if scope is None else scope}
    r = _post(client, _body(params={"code": "X", "role": "system_admin"}), **claims)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "principal_not_allowed"
    assert not [c for c in core.calls if c[0] == "grant"]


@pytest.mark.parametrize("scope", [None, [], [""], [5], ""])
def test_an_absent_or_empty_prov_principals_claim_grants_nothing(scope):
    # Decision 3 (2026-12-30): no claim, an empty list, or a claim with no usable
    # pattern admits NO grant, on POST /spaces and PATCH .../config alike.
    client, _prov, core = _harness()
    r = _post(client, _body(params={"code": "X", "role": "eng"}),
              prov_principals=ABSENT if scope is None else scope)
    assert r.status_code == 403 and r.json()["detail"] == {"code": "principal_not_allowed",
                                                          "principal": "role:eng"}, r.text
    assert [c for c in core.calls if c[0] in ("grant", "make_dir")] == []


def test_an_absent_prov_principals_claim_still_applies_a_tree_with_no_grants():
    client, _prov, core = _harness()
    doc = _doc()
    doc["params"].pop("role")
    doc["root"].pop("acls")
    r = _post(client, _body(blueprint=doc, params={"code": "X"}), prov_principals=ABSENT)
    assert r.status_code == 200, r.text
    assert not [c for c in core.calls if c[0] == "grant"]


def test_patch_config_with_an_absent_prov_principals_claim_grants_nothing():
    client, _prov, core = _harness()
    uid = _post(client, _body(params={"code": "X", "role": "eng"})).json()["space_uid"]
    from fastapi.testclient import TestClient
    c = TestClient(client.app, raise_server_exceptions=False)
    before = len([x for x in core.calls if x[0] == "grant"])
    r = c.patch(f"/v1/provisioning/spaces/{uid}/config", json={"tenant": "t1", "params": {"role": "eng"}},
                headers=_tok(prov_principals=ABSENT))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "principal_not_allowed", r.text
    assert len([x for x in core.calls if x[0] == "grant"]) == before


def test_patching_params_cannot_repoint_a_grant_outside_prov_principals():
    client, _prov, core = _harness()
    r = _post(client, _body(params={"code": "X", "role": "project:x"}), prov_principals=["role:project:*"])
    uid = r.json()["space_uid"]
    from fastapi.testclient import TestClient
    c = TestClient(client.app, raise_server_exceptions=False)
    before = len([x for x in core.calls if x[0] == "grant"])
    r = c.patch(f"/v1/provisioning/spaces/{uid}/config", json={"tenant": "t1", "params": {"role": "finance"}},
                headers=_tok(prov_principals=["role:project:*"]))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "principal_not_allowed"
    assert len([x for x in core.calls if x[0] == "grant"]) == before


def test_prov_roots_admits_the_default_root_when_listed_and_an_explicit_listed_parent():
    client, _prov, core = _harness()
    assert _post(client, _body(), prov_roots=[core.root_uid()]).status_code == 200
    r = _post(client, _body(parent_uid="elsewhere", external_id="p2"), prov_roots=[core.root_uid()])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "root_not_allowed"


def test_a_list_scope_is_exact_too():
    ctx = auth.context_from_claims({"sub": "i", "prov_actions": ["move_review"],
                                    "prov_resources": ["classifier_set"]})
    assert ctx.action_allowed("move_review") and not ctx.action_allowed("move")
    assert ctx.resource_allowed("classifier_set") and not ctx.resource_allowed("classifier")
    ctx = auth.context_from_claims({"sub": "i", "prov_actions": "move_review", "prov_resources": 5})
    assert ctx.action_allowed("move_review") and not ctx.resource_allowed("classifier_set")


@pytest.mark.parametrize("field,value", [
    ("external_id", "p\x00"), ("version", "\ud800"), ("tenant", "t1\x00"),
])
def test_unstorable_strings_are_a_422(field, value):
    import json as _json
    from fastapi.testclient import TestClient
    client, _prov, core = _harness()
    c = TestClient(client.app, raise_server_exceptions=False)
    body = _body(**{field: value})
    r = c.post("/v1/provisioning/spaces", content=_json.dumps(body),
               headers={**_tok(), "Content-Type": "application/json"})
    assert r.status_code == 422, (r.status_code, r.text[:200])
    assert all("input" not in e for e in r.json()["detail"])
    assert not [x for x in core.calls if x[0] == "make_dir"]


@pytest.mark.parametrize("mode", ["create", "reconcile", "enforce"])
def test_every_documented_mode_is_accepted(mode):
    client, _prov, _core = _harness()
    assert _post(client, _body(mode=mode)).status_code == 200


def test_the_root_dot_address_resolves_to_the_space_root():
    client, prov, core = _harness()
    doc = _body()["blueprint"]
    doc["actions"][0]["config"]["root"] = "${node:.}"
    assert _post(client, _body(blueprint=doc)).status_code == 200
    assert prov.actions.by_ref("route")["config"]["root"] == core.path_uid("ACME")
