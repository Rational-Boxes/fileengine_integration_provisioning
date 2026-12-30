# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Product bugs found by the 2026-12-30 review + fuzz pass, pinned STRICTLY.

Each test asserts the CORRECT behaviour (per SPECIFICATIONS.md where it says
so) and is ``xfail(strict=True, raises=<the exception the bug produces>)`` —
``raises`` so an unrelated error (a fixture break) is a real failure, not a
quiet "expected" one: it fails today, and the day the product is
fixed the strict xfail reports XPASS as a failure, so the marker (and any
matching tolerance in test_fuzz.py) gets removed. No product code was changed
on this branch. See TESTING_REPORT.md.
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

@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "BUG (SPEC §3.1): prov_principals — 'role/claim patterns it may grant' — is "
    "parsed into IntegrationContext and never checked; a blueprint may grant ANY "
    "principal, so an integration scoped to role:project:* can grant role:finance"))
def test_prov_principals_bounds_the_principals_a_blueprint_may_grant():
    client, _prov, core = _client()
    r = client.post("/v1/provisioning/spaces", json=_body(params={"code": "X", "role": "finance"}),
                    headers=_tok(prov_principals=["role:project:*"]))
    granted = [c for c in core.calls if c[0] == "grant"]
    assert r.status_code == 403 and granted == [], (r.status_code, granted)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "BUG (SPEC §6.1): 'parent_uid defaults to the integration's scoped root (must "
    "be within prov_roots)'; the route only checks prov_roots when parent_uid is "
    "GIVEN, so omitting it creates the space at the tenant root"))
def test_omitting_parent_uid_still_lands_inside_prov_roots():
    client, _prov, core = _client()
    r = client.post("/v1/provisioning/spaces", json=_body(), headers=_tok(prov_roots=["scoped-root"]))
    made = [c for c in core.calls if c[0] == "make_dir"]
    assert r.status_code == 403 or (made and made[0][1] == "scoped-root"), (r.status_code, made[:1])


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "BUG: action_allowed/resource_allowed use `name in self.prov_actions`; a "
    "prov_actions claim that is a single STRING (not a list, not '*') becomes a "
    "SUBSTRING test, so 'move_review' admits 'review', 'move' and '' "))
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


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "BUG: blueprint.validate (and the route's scope check before it) assume every "
    "nested part has the right type; a string where a list/object is expected, or "
    "an unhashable value, raises AttributeError/TypeError — a 500 instead of the "
    "422 invalid_blueprint the SPEC promises for an invalid blueprint"))
@pytest.mark.parametrize("where", [
    "actions-not-a-list", "action-not-an-object", "child-not-an-object",
    "child-name-not-a-string", "acl-perm-unhashable", "resource-ref-unhashable",
    "action-folder-unhashable",
])
def test_a_wrong_typed_blueprint_is_a_422_not_a_500(where):
    client, _prov, _core = _client()
    r = client.post("/v1/provisioning/spaces", json=_body(blueprint=_broken(where)), headers=_tok())
    assert r.status_code == 422, (where, r.status_code, r.text[:200])


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "BUG (SPEC §6.1 lists create | reconcile | enforce): `mode` is a free string; "
    "a typo such as 'crate' is silently treated as reconcile, so the create-mode "
    "conflict check the caller asked for never runs"))
def test_an_unknown_mode_is_refused():
    client, _prov, _core = _client()
    client.post("/v1/provisioning/spaces", json=_body(), headers=_tok())
    r = client.post("/v1/provisioning/spaces", json=_body(mode="crate"), headers=_tok())
    assert r.status_code in (400, 422), (r.status_code, r.text[:200])


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "GAP: the root is addressable 'by its written name' (node_addresses), but the "
    "token pattern ${...} stops at the first '}', so ${node:${code}} cannot be "
    "written, and '.'/'/' (which the engine registers) are not valid addresses "
    "for validation — a root whose name is a param cannot be referenced at all"))
def test_the_root_can_be_referenced_by_a_node_token():
    accepted = []
    for token in ("${node:${code}}", "${node:.}", "${node:/}"):
        doc = copy.deepcopy(_doc())
        doc["actions"][0]["config"]["root"] = token
        if bp.validate(doc) == []:
            accepted.append(token)
    assert accepted, "no ${node:...} spelling of the root validates"


@pytest.mark.xfail(strict=True, raises=TypeError, reason=(
    "BUG (low: needs the shared secret to sign): verify_bridge_token promises "
    "TokenError on any problem, but PyJWT raises TypeError for a signed token "
    "whose exp is a list/object, and it escapes to the route as a 500"))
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
