# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Seeded random-input fuzzing of the provisioning boundaries (no new deps).

Each target checks a PROPERTY against an independent oracle. Out-of-range
inputs (negatives, zero, max+1, 2**63/2**64, NaN, empty, 100k chars, NUL,
invalid UTF-8, traversal, wrong types, deep nesting, homoglyphs) are mixed into
every target. FUZZ_ITERATIONS / FUZZ_SEED: see _fuzz.py. The product bugs these
found are fixed and kept as regression tests in test_fuzz_found_bugs.py.
"""
import ipaddress
import json
import re
import time

import pytest

pytest.importorskip("fastapi")
jwt = pytest.importorskip("jwt")
from fastapi.testclient import TestClient  # noqa: E402

import _fuzz as F  # noqa: E402
from provisioning_service import auth, blueprint as bp, netutil, schema  # noqa: E402
from provisioning_service.jwt_verify import TokenError, verify_bridge_token  # noqa: E402
from test_api import _body, _doc, _harness, _tok  # noqa: E402


# --- blueprint.validate on well-typed random trees ---------------------------

LETTERS = sorted(bp.PERM_LETTERS)


def _tree(r, depth, budget):
    """A random, well-typed node tree. Returns (node, count, max_depth)."""
    node = {"name": r.choice(["A", "B", "Incoming", "x" * r.randint(1, 3), "${code}",
                              # no "$"/"{"/"}" in random names: a token there is a
                              # (correctly reported) undeclared param, not noise
                              re.sub(r"[${}]", "", F.hostile_string(r)[:40]) or "n"])}
    count, deepest = 1, depth
    if depth < 15 and budget[0] > 0 and r.random() < 0.7:
        kids = []
        for _ in range(r.randint(1, 3)):
            if budget[0] <= 0:
                break
            budget[0] -= 1
            child, c, d = _tree(r, depth + 1, budget)
            kids.append(child)
            count += c
            deepest = max(deepest, d)
        # Unique sibling names keep addresses unambiguous for the oracle.
        for j, k in enumerate(kids):
            k["name"] = f"{k['name']}-{j}"
        node["children"] = kids
    return node, count, deepest


def test_fuzz_validate_bounds_and_permission_letters_are_exact():
    r = F.rng("validate_tree")
    for i in range(F.iterations()):
        root, count, depth = _tree(r, 0, [r.choice([0, 3, 20, 80, 400])])
        root["name"] = "Root"
        bad_perm = None
        if r.random() < 0.4:
            bad_perm = r.choice(["ZZ", "", "R", "rw", "\x00", "CULL", F.hostile_string(r)[:20]])
            if bad_perm in bp.PERM_LETTERS or bad_perm == "CULL_VERSIONS":
                bad_perm = None
        perms = [r.choice(LETTERS) for _ in range(r.randint(0, 4))] + (["CULL_VERSIONS"] if r.random() < 0.2 else [])
        if bad_perm is not None:
            perms.append(bad_perm)
        root["acls"] = [{"principal": "role:eng", r.choice(["allow", "deny"]): perms}]
        max_nodes = r.choice([1, count - 1, count, count + 1, 500, 0, -1])
        max_depth = r.choice([0, depth - 1, depth, depth + 1, 12, -1])
        errs = bp.validate({"name": "n", "params": {"code": {"type": "string"}}, "root": root},
                           max_nodes=max_nodes, max_depth=max_depth)
        case = (count, depth, max_nodes, max_depth, bad_perm)
        assert all(isinstance(e, str) for e in errs), F.where(i, case)
        assert any("too large" in e for e in errs) == (count > max_nodes), F.where(i, case)
        assert any("too deep" in e for e in errs) == (depth > max_depth), F.where(i, case)
        assert any("unknown permission" in e for e in errs) == (bad_perm is not None), F.where(i, case)
        if count <= max_nodes and depth <= max_depth and bad_perm is None:
            assert errs == [], F.where(i, (case, errs))


def test_fuzz_validate_reports_every_dangling_reference():
    r = F.rng("validate_refs")
    for i in range(F.iterations()):
        doc = _doc()
        # The root by "." / "/" (${node:${code}} cannot be written; see
        # test_fuzz_found_bugs.test_the_root_can_be_referenced_by_a_node_token).
        good_nodes = ["Incoming", "Approved", ".", "/"]
        targets = []
        for _ in range(r.randint(1, 4)):
            kind = r.choice(["node", "resource", "param"])
            if r.random() < 0.5:
                tgt = {"node": r.choice(good_nodes), "resource": "cs", "param": r.choice(["code", "role"])}[kind]
                dangling = False
            else:
                tgt = r.choice(["Ghost", "incoming", "Incoming/", "../Approved", "", " ", "\x00",
                                "Ιncoming", F.hostile_string(r)[:30]]).replace("}", "")
                dangling = True
            token = {"node": f"${{node:{tgt}}}", "resource": f"${{resource:{tgt}}}", "param": f"${{{tgt}}}"}[kind]
            doc["actions"][0]["config"][f"k{len(targets)}"] = token
            targets.append((kind, tgt, dangling))
        errs = bp.validate(doc)
        for kind, tgt, dangling in targets:
            if not tgt and kind == "param":
                continue  # "${}" is not a token at all (the pattern needs one char)
            hit = any(tgt in e and ("resolve" in e or "declared" in e) for e in errs)
            if dangling and tgt:
                assert hit, F.where(i, (targets, errs))
        if not any(d for _k, _t, d in targets):
            assert errs == [], F.where(i, (targets, errs))


# --- blueprint.resolve_params --------------------------------------------------

def test_fuzz_resolve_params_substitutes_params_and_only_params():
    r = F.rng("resolve_params")
    for i in range(F.iterations()):
        values = {f"p{j}": r.choice(["V", "", "x" * 50, F.hostile_string(r)[:60], 0, -1, 2**64,
                                     {"k": [1, None]}, [1, 2], None])
                  for j in range(r.randint(0, 4))}
        pieces = []
        for _ in range(r.randint(0, 5)):
            pieces.append(r.choice([f"${{p{r.randint(0, 5)}}}", "${node:A/B}", "${resource:cs}",
                                    "plain", "$", "${", "}", "$${p0}", F.hostile_string(r)[:20]]))
        text = "".join(pieces)
        out = bp.resolve_params(text, values)
        if bp._TOKEN.fullmatch(text):
            kind, target = bp._classify(bp._TOKEN.fullmatch(text).group(1))
            if kind == "param" and target in values:
                assert out == values[target], F.where(i, (text, values))
                continue
        assert isinstance(out, str), F.where(i, (text, values))
        # Inline: each supplied ${param} becomes str(value); node/resource and
        # unknown tokens survive untouched (single pass, no re-expansion).
        expected = bp._TOKEN.sub(
            lambda m: (str(values[m.group(1)]) if bp._classify(m.group(1))[0] == "param"
                       and m.group(1) in values else m.group(0)), text)
        assert out == expected, F.where(i, (text, values))
        # Containers: structure preserved, recursion reaches every leaf.
        wrapped = bp.resolve_params({"a": [text, {"b": text}], "n": 5, "z": None}, values)
        assert wrapped == {"a": [out, {"b": out}], "n": 5, "z": None}, F.where(i, (text, values))


# --- netutil -------------------------------------------------------------------

def _rand_ip(r):
    if r.random() < 0.6:
        return str(ipaddress.IPv4Address(r.getrandbits(32)))
    if r.random() < 0.5:
        return str(ipaddress.IPv6Address(r.getrandbits(128)))
    return r.choice(["", " ", "garbage", "256.1.1.1", "1.2.3", "::ffff:10.0.0.1", "\x00",
                     "1.2.3.4/33", "-1", "fe80::1%eth0", F.LONG[:5000], "0.0.0.0", "::"])


def _rand_net(r):
    if r.random() < 0.7:
        ip = ipaddress.IPv4Address(r.getrandbits(32))
        return f"{ip}/{r.choice([0, 1, 8, 16, 24, 31, 32])}"
    return r.choice(["", "  ", "not-a-net", "10.0.0.0/33", "10.0.0.0/-1", "::/0", "::1",
                     "1.2.3.4", "10.0.0.0/8/8", F.hostile_string(r)[:40]])


def _oracle_in(ip, nets):
    try:
        a = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    for n in nets:
        n = n.strip()
        if not n:
            continue
        try:
            if "/" in n:
                net = ipaddress.ip_network(n, strict=False)
                if a.version == net.version and a in net:
                    return True
            elif a == ipaddress.ip_address(n):
                return True
        except ValueError:
            continue
    return False


def test_fuzz_ip_allowlist_matches_the_ipaddress_oracle():
    r = F.rng("ip_in")
    for i in range(F.iterations()):
        ip = _rand_ip(r)
        nets = [_rand_net(r) for _ in range(r.randint(0, 4))]
        if r.random() < 0.3 and nets and "/" in nets[0] and _oracle_in(ip, [ip]):
            nets.append(ip)                                   # guarantee some hits
        case = (ip[:60], nets)
        assert netutil.ip_in(ip, nets) == _oracle_in(ip, nets), F.where(i, case)
        allow = [a for a in nets if a and a.strip()]
        assert netutil.ip_allowed(ip, nets) == (not allow or _oracle_in(ip, allow)), F.where(i, case)


def test_fuzz_derive_client_ip_never_trusts_an_untrusted_peer():
    r = F.rng("derive_ip")
    for i in range(F.iterations()):
        trusted = [r.choice(["127.0.0.1", "::1", "10.0.0.0/8", "", "bogus"]) for _ in range(r.randint(0, 3))]
        peer = r.choice(["127.0.0.1", "10.1.2.3", "203.0.113.9", "garbage", "", "::1"])
        hops = [_rand_ip(r) for _ in range(r.randint(0, 5))]
        xff = r.choice([None, "", ", ".join(hops), ",,,", F.LONG[:2000], "\x00, 1.2.3.4"])
        got = netutil.derive_client_ip(peer, xff, trusted)
        case = (peer, xff and xff[:80], trusted)
        if not xff or not _oracle_in(peer, trusted):
            assert got == peer, F.where(i, case)          # XFF ignored
        else:
            parts = [h.strip() for h in xff.split(",") if h.strip()]
            assert got in parts or (not parts and got == peer), F.where(i, case)
            untrusted = [h for h in parts if not _oracle_in(h, trusted)]
            if untrusted:
                assert got == untrusted[-1], F.where(i, case)   # right-most untrusted hop


# --- auth: token verify + scope predicates ---------------------------------------

SECRET = "fuzz-shared-secret-of-sufficient-length!"


def test_fuzz_token_verify_refuses_with_tokenerror_only():
    r = F.rng("verify_token")
    for i in range(F.iterations()):
        claims = {"sub": "acme"}
        # [1] / {"a": 1}: PyJWT's TypeError used to escape (fixed; see
        # test_fuzz_found_bugs.test_a_signed_token_with_a_non_numeric_exp_is_a_tokenerror).
        exp = r.choice([int(time.time()) + 300, int(time.time()) - 1, 0, -1, 2**31, 2**63, "soon",
                        None, 1.5, float("nan"), "", [1], {"a": 1}])
        if exp is not None:
            claims["exp"] = exp
        secret = r.choice([SECRET, SECRET + "x", "short", SECRET.upper()])
        mode = r.random()
        if mode < 0.5:
            try:
                tok = jwt.encode(claims, secret, algorithm=r.choice(["HS256", "HS384", "HS512"]))
            except Exception:  # noqa: BLE001 - an unencodable claim set is not the test
                continue
        elif mode < 0.6:
            tok = jwt.encode(claims, None, algorithm="none")
        else:
            # Raw garbage, as a header would deliver it: bytes decoded latin-1, so
            # invalid UTF-8 arrives as mojibake, never as a lone surrogate.
            raw = bytes(r.getrandbits(8) for _ in range(r.choice([0, 1, 10, 200, 5000])))
            tok = r.choice([raw.decode("latin-1"), "a.b.c", "..", "e30.e30.", F.LONG,
                            ".".join(["eyJhbGciOiJIUzI1NiJ9"] * 3)])
        try:
            got = verify_bridge_token(tok, SECRET)
        except TokenError:
            continue
        # Accepted: only an HS256 token, signed with THE secret, with a future
        # integer exp.
        header = jwt.get_unverified_header(tok)
        assert header["alg"] == "HS256" and secret == SECRET, F.where(i, (claims, secret))
        assert isinstance(got["exp"], int) and got["exp"] > time.time() - 1, F.where(i, claims)


def _oracle_tenant(pats, tenant):
    pats = pats or ["*"]
    return "*" in pats or any(p == tenant or (p.endswith("*") and tenant.startswith(p[:-1])) for p in pats)


def test_fuzz_tenant_and_action_scopes():
    r = F.rng("scopes")
    names = ["t1", "acme", "acme-1", "acme", "", "ACME", "аcme", "acme\x00", "a" * 1000, "*"]
    for i in range(F.iterations()):
        pats = r.sample(["*", "acme*", "acme", "t1", "", "*acme", "a*", "аcme"], r.randint(0, 3))
        tenant = r.choice(names + [F.hostile_string(r)[:50]])
        ctx = auth.context_from_claims({"sub": "i", "prov_tenants": pats,
                                        "prov_actions": r.choice(["*", None, [], ["webhook"], ["webhook", "sorter"]]),
                                        "prov_resources": r.choice(["*", ["classifier_set"], []])})
        assert ctx.tenant_allowed(tenant) == _oracle_tenant(pats, tenant), F.where(i, (pats, tenant))
        for action in ("webhook", "sorter", "move_review", "", "hook", "webhook "):
            acts = ctx.prov_actions
            want = acts in ("*", None) or acts == ["*"] or action in acts
            assert ctx.action_allowed(action) == want, F.where(i, (acts, action))
        if ctx.prov_resources == []:
            assert not ctx.resource_allowed("classifier_set")


def _oracle_principal(claim, principal):
    """Decision 3: only a listed pattern (exact, ``*``, or trailing-``*`` glob)
    admits a principal; an absent/empty claim admits none; system_admin never."""
    if not isinstance(principal, str):
        return False
    name = principal.split(":", 1)[1] if principal.startswith("role:") else principal
    if name.strip().lower() == "system_admin":
        return False
    pats = claim if isinstance(claim, list) else ([] if claim is None else [claim])
    return any(isinstance(p, str) and (p == "*" or p == principal
                                       or (p.endswith("*") and principal.startswith(p[:-1])))
               for p in pats)


def test_fuzz_prov_principals_admits_only_listed_patterns():
    r = F.rng("prov_principals")
    principals = ["role:eng", "role:project:x", "role:project", "role:finance", "role:system_admin",
                  "role: SYSTEM_ADMIN ", "system_admin", "user:bob", "", "*", "role:", "rоle:eng",
                  "role:eng\x00", "a" * 1000, None, 5]
    for i in range(F.iterations()):
        claim = r.choice([None, [], "", [""], [None], [5], "role:*",
                          r.sample(["*", "role:*", "role:project:*", "role:eng", "user:*", "",
                                    "role:project", "*x", "role:eng "], r.randint(0, 3))])
        claims = {"sub": "i"} if claim is None else {"sub": "i", "prov_principals": claim}
        ctx = auth.context_from_claims(claims)
        for principal in principals + [F.hostile_string(r)[:40]]:
            assert ctx.principal_allowed(principal) == _oracle_principal(claim, principal), \
                F.where(i, (claim, principal))
        if claim is None or claim in ([], [None], [5]):
            assert not any(ctx.principal_allowed(p) for p in principals), F.where(i, claim)


# --- schema naming -------------------------------------------------------------

def test_fuzz_schema_name_is_always_a_safe_identifier():
    r = F.rng("schema_name")
    for i in range(F.iterations()):
        tenant = r.choice([F.hostile_string(r), "", None, "Acme", "a\"; DROP SCHEMA x; --",
                           "Acme-1", "acme_1", "\u212acme", "a" * 5000, "acme\n"])
        if tenant not in (None, "") and not _tenant_name_oracle(tenant):
            # decision 1: refused, never slugified onto another tenant's schema
            with pytest.raises(ValueError):
                schema.schema_name(tenant)
            continue
        name = schema.schema_name(tenant)
        assert re.fullmatch(r"tenant_[a-z0-9_]+", name), F.where(i, tenant)
        assert name == "tenant_" + ((tenant or "default").lower()), F.where(i, tenant)
        assert '"' not in schema.tenant_ddl(tenant or "").split('"', 2)[1], F.where(i, tenant)


def _tenant_name_oracle(v) -> bool:
    """Decision 1, written independently of schema.valid_tenant_name."""
    return (isinstance(v, str) and v.isascii() and len(v) > 0
            and all(c in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in v.lower()))


def test_fuzz_request_tenant_fields_follow_the_rule():
    """Every body ``tenant`` and ``tenant`` query parameter: a tenant name is
    accepted lower-cased, anything else is a 422, never passed on."""
    from fastapi import HTTPException

    from provisioning_service import api
    r = F.rng("request_tenant")
    alphabet = "abcXYZ019_-.,= +\\\x00\n\té\u212a\u0130аK*"
    for i in range(F.iterations()):
        k = r.randrange(3)
        v = ("".join(r.choice(alphabet) for _ in range(r.randint(0, 12))) if k == 0
             else F.hostile_string(r) if k == 1
             else r.choice([None, 1, ["acme"], {"a": 1}, b"acme", "ACME", "Acme-1", "x" * 5000]))
        ctx = F.where(i, v)
        ok = _tenant_name_oracle(v)
        try:
            got = api.ResourceBody(tenant=v, type="t", name="n").tenant
        except ValueError:                      # pydantic ValidationError is one
            got = None
        assert got == (v.lower() if ok else None), ctx
        if isinstance(v, str):
            try:
                got = api.tenant_query(v)
            except HTTPException as e:
                assert e.status_code == 422, ctx
                got = None
            assert got == (v.lower() if ok else None), ctx


# --- the apply route: random bodies ---------------------------------------------

def _shape_break(r, doc):
    """Put one wrong-typed value somewhere in the blueprint. Returns a label."""
    where = r.choice(["actions", "action", "children", "child_name", "acl_perm", "resource_ref",
                      "folder", "params", "root"])
    if where == "actions":
        doc["actions"] = r.choice(["abc", 5, {"a": 1}, [None], ["x"]])
    elif where == "action":
        doc["actions"][0] = r.choice([None, 1, "x", []])
    elif where == "children":
        doc["root"]["children"] = r.choice(["x", 5, [None], [1], {"name": "A"}])
    elif where == "child_name":
        doc["root"]["children"][0]["name"] = r.choice([5, None, ["A"], {"a": 1}, 1.5])
    elif where == "acl_perm":
        doc["root"]["acls"] = r.choice([[{"principal": "r", "allow": [["r"]]}], ["r"], [None], "rw"])
    elif where == "resource_ref":
        doc["resources"][0]["ref"] = r.choice([["cs"], {"a": 1}])
    elif where == "folder":
        doc["actions"][0]["folder"] = r.choice([["Incoming"], {"a": 1}])
    elif where == "params":
        doc["params"] = r.choice([["code"], "code", 5, {"code": "string"}, {"code": None}])
    else:
        doc["root"] = r.choice([None, "root", [], {"name": ""}, {"name": None}, {}])
    return where


def test_fuzz_apply_space_bodies_never_500():
    client, _prov, _core = _harness()
    client = TestClient(client.app, raise_server_exceptions=False)
    r = F.rng("apply_space")
    ok = 0
    for i in range(F.iterations()):
        doc = _doc()
        broke = _shape_break(r, doc) if r.random() < 0.5 else None
        body = _body(blueprint=doc)
        for _ in range(r.randint(0, 3)):
            # parent_uid is left out: an unknown parent is a core error the route
            # does not map (500 — see TESTING_REPORT.md; the fake core cannot say
            # what the real one answers).
            field = r.choice(["tenant", "external_id", "version", "params", "mode", "dry_run"])
            body[field] = F.hostile_json(r) if r.random() < 0.5 else F.hostile_string(r)
        resp = client.post("/v1/provisioning/spaces", content=json.dumps(body),
                           headers={**_tok(), "Content-Type": "application/json"})
        case = (broke, {k: (str(v)[:60]) for k, v in body.items() if k != "blueprint"})
        assert resp.status_code in (200, 403, 409, 422), F.where(i, (case, resp.status_code, resp.text[:200]))
        if resp.status_code == 200:
            ok += 1
            data = resp.json()
            assert data["status"] in ("reconciled", "planned"), F.where(i, case)
            assert data["external_id"] == body["external_id"], F.where(i, case)
    if F.iterations() >= 100:
        assert ok >= 3, f"only {ok} bodies were applied (FUZZ_SEED={F.seed()})"


def _unrenderable(body) -> bool:
    text = json.dumps(body)
    return bool(re.search(r"\bNaN\b|-?Infinity", text) or re.search(r"\\ud[89a-f][0-9a-f]{2}", text))
