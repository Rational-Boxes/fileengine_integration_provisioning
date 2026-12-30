# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Product bugs found by the 2026-12-30 review + fuzz pass — now regression tests.

Each asserts the CORRECT behaviour (per SPECIFICATIONS.md where it says so). They
were strict xfails until fix/hardening-findings fixed them; see TESTING_REPORT.md,
"Resolved".
"""
import copy

import pytest

pytest.importorskip("fastapi")
jwt = pytest.importorskip("jwt")
from fastapi.testclient import TestClient  # noqa: E402

from provisioning_service import auth, blueprint as bp  # noqa: E402
from provisioning_service.jwt_verify import TokenError, verify_bridge_token  # noqa: E402
from test_api import _body, _doc, _harness, _tok  # noqa: E402


def _client():
    client, prov, core = _harness()
    return TestClient(client.app, raise_server_exceptions=False), prov, core


# --- scope ceilings from SPEC §3.1 that are parsed but never enforced ---------

def test_prov_principals_bounds_the_principals_a_blueprint_may_grant():
    client, _prov, core = _client()
    r = client.post("/v1/provisioning/spaces", json=_body(params={"code": "X", "role": "finance"}),
                    headers=_tok(prov_principals=["role:project:*"]))
    granted = [c for c in core.calls if c[0] == "grant"]
    assert r.status_code == 403 and granted == [], (r.status_code, granted)


def test_omitting_parent_uid_still_lands_inside_prov_roots():
    client, _prov, core = _client()
    r = client.post("/v1/provisioning/spaces", json=_body(), headers=_tok(prov_roots=["scoped-root"]))
    made = [c for c in core.calls if c[0] == "make_dir"]
    assert r.status_code == 403 or (made and made[0][1] == "scoped-root"), (r.status_code, made[:1])


@pytest.mark.parametrize("asked", ["review", "move", "", "_"])
def test_a_string_scope_is_an_exact_name_not_a_substring(asked):
    ctx = auth.context_from_claims({"sub": "i", "prov_actions": "move_review",
                                    "prov_resources": "classifier_set"})
    assert not ctx.action_allowed(asked) and not ctx.resource_allowed(asked)


# --- wrong-shaped input is a 500, not a 422 -------------------------------------

def _broken(where):
    doc = _doc()
    if where == "actions-not-a-list":
        doc["actions"] = "abc"
    elif where == "action-not-an-object":
        doc["actions"] = ["x"]
    elif where == "child-not-an-object":
        doc["root"]["children"] = ["x"]
    elif where == "child-name-not-a-string":
        doc["root"]["children"] = [{"name": 5}]
    elif where == "acl-perm-unhashable":
        doc["root"]["acls"] = [{"principal": "role:x", "allow": [["r"]]}]
    elif where == "resource-ref-unhashable":
        doc["resources"][0]["ref"] = ["cs"]
    elif where == "action-folder-unhashable":
        doc["actions"][0]["folder"] = ["Incoming"]
    return doc


@pytest.mark.parametrize("where", [
    "actions-not-a-list", "action-not-an-object", "child-not-an-object",
    "child-name-not-a-string", "acl-perm-unhashable", "resource-ref-unhashable",
    "action-folder-unhashable",
])
def test_a_wrong_typed_blueprint_is_a_422_not_a_500(where):
    client, _prov, _core = _client()
    r = client.post("/v1/provisioning/spaces", json=_body(blueprint=_broken(where)), headers=_tok())
    assert r.status_code == 422, (where, r.status_code, r.text[:200])


def test_an_unknown_mode_is_refused():
    client, _prov, _core = _client()
    client.post("/v1/provisioning/spaces", json=_body(), headers=_tok())
    r = client.post("/v1/provisioning/spaces", json=_body(mode="crate"), headers=_tok())
    assert r.status_code in (400, 422), (r.status_code, r.text[:200])


def test_the_root_can_be_referenced_by_a_node_token():
    accepted = []
    for token in ("${node:${code}}", "${node:.}", "${node:/}"):
        doc = copy.deepcopy(_doc())
        doc["actions"][0]["config"]["root"] = token
        if bp.validate(doc) == []:
            accepted.append(token)
    assert accepted, "no ${node:...} spelling of the root validates"


@pytest.mark.parametrize("exp", [[1], {"a": 1}])
def test_a_signed_token_with_a_non_numeric_exp_is_a_tokenerror(exp):
    secret = "fuzz-shared-secret-of-sufficient-length!"
    tok = jwt.encode({"sub": "i", "exp": exp}, secret, algorithm="HS256")
    with pytest.raises(TokenError):
        verify_bridge_token(tok, secret)


def test_the_pins_above_run_with_a_live_token():
    """Guard for the pins: the harness token is live, so a pinned failure is the
    bug, not a 401."""
    client, _p, _c = _client()
    assert client.get("/v1/provisioning/whoami", headers=_tok()).status_code == 200
