# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Curated mutants for run_mutations.py: scope/tenant gates, the source-IP gate,
token verification, blueprint validation bounds, resolution, the apply route."""

PYTEST_ENV = {}
PYTEST_ARGS = []

T = "tests/"
AU = "src/provisioning_service/auth.py"
NU = "src/provisioning_service/netutil.py"
BP = "src/provisioning_service/blueprint.py"
API = "src/provisioning_service/api.py"
EN = "src/provisioning_service/engine.py"

CASES = [
    # (Dropping this branch entirely is an EQUIVALENT mutant: "*" then matches
    # as an empty-prefix glob in the loop below. Inverting it is not.)
    dict(id="P01", file=AU, why="tenant_allowed: '*' wildcard denies instead of admitting",
         find='        if "*" in pats:\n            return True\n', replace='        if "*" in pats:\n            return False\n',
         tests=[T + "test_auth.py", T + "test_fuzz.py::test_fuzz_tenant_and_action_scopes"]),
    dict(id="P02", file=AU, why="tenant_allowed: prefix glob compares with the '*' kept",
         find="tenant.startswith(p[:-1])", replace="tenant.startswith(p)",
         tests=[T + "test_auth.py"]),
    dict(id="P03", file=AU, why="is_integration: and -> or (a delegated token with the capability passes)",
         find='        return "integration" in self.amr and "provisioning" in self.capabilities\n',
         replace='        return "integration" in self.amr or "provisioning" in self.capabilities\n',
         tests=[T + "test_auth.py", T + "test_auth_integration.py", T + "test_hardening_units.py"]),
    dict(id="P04", file=AU, why="authorize_integration: token aip gate dropped",
         find="        if not netutil.ip_allowed(client_ip, ctx.aip):\n", replace="        if False:\n",
         tests=[T + "test_auth.py", T + "test_auth_integration.py"]),
    dict(id="P05", file=AU, why="authorize_integration: deployment backstop allow-list dropped",
         find="        if extra_ip_allowlist and not netutil.ip_allowed(client_ip, extra_ip_allowlist):\n",
         replace="        if False:\n", tests=[T + "test_auth.py"]),
    dict(id="P06", file=NU, why="derive_client_ip: XFF trusted from ANY peer",
         find="    if not xff or not ip_in(remote_addr, trusted):\n", replace="    if not xff:\n",
         tests=[T + "test_netutil.py", T + "test_fuzz.py::test_fuzz_derive_client_ip_never_trusts_an_untrusted_peer"]),
    dict(id="P07", file=NU, why="derive_client_ip: left-most (spoofable) hop instead of right-most untrusted",
         find="    for ip in reversed(hops):\n", replace="    for ip in hops:\n",
         tests=[T + "test_netutil.py", T + "test_hardening_units.py"]),
    dict(id="P08", file=NU, why="ip_allowed: empty allow-list closes instead of disabling the gate",
         find="    if not allow:\n        return True\n", replace="    if not allow:\n        return False\n",
         tests=[T + "test_netutil.py"]),
    dict(id="P09", file=NU, why="ip_in: CIDR membership via strict=False dropped to equality",
         find="                if addr in ipaddress.ip_network(n, strict=False):\n",
         replace="                if str(addr) == n.split('/')[0]:\n",
         tests=[T + "test_netutil.py"]),
    dict(id="P10", file="src/provisioning_service/jwt_verify.py", why="verify: exp no longer required",
         find='            options={"require": ["exp"], "verify_exp": True},\n',
         replace='            options={"require": [], "verify_exp": True},\n',
         tests=[T + "test_auth.py"]),
    dict(id="P11", file=BP, why="validate: node cap > -> >= (exactly max_nodes refused)",
         find="    if count > max_nodes:\n", replace="    if count >= max_nodes:\n",
         tests=[T + "test_blueprint.py", T + "test_hardening_units.py"]),
    dict(id="P12", file=BP, why="validate: depth cap > -> >= (exactly max_depth refused)",
         find="    if depth > max_depth:\n", replace="    if depth >= max_depth:\n",
         tests=[T + "test_blueprint.py", T + "test_hardening_units.py"]),
    dict(id="P13", file=BP, why="validate: CULL_VERSIONS token no longer accepted",
         find='                    if p not in PERM_LETTERS and p != "CULL_VERSIONS":\n',
         replace='                    if p not in PERM_LETTERS:\n',
         tests=[T + "test_blueprint.py", T + "test_hardening_units.py"]),
    dict(id="P14", file=BP, why="validate: action folder outside the tree accepted",
         find="        if folder is None or folder not in addrs:\n", replace="        if folder is None:\n",
         tests=[T + "test_blueprint.py"]),
    dict(id="P15", file=BP, why="validate: dangling ${node:...} accepted",
         find="        if kind == \"node\" and target not in addrs:\n", replace="        if False:\n",
         tests=[T + "test_blueprint.py"]),
    dict(id="P16", file=BP, why="resolve_params: structured whole-value injection stringified",
         find="                return values[target]\n", replace="                return str(values[target])\n",
         tests=[T + "test_blueprint.py"]),
    dict(id="P17", file=BP, why="missing_required_params: a declared default no longer satisfies 'required'",
         find='        if ps.get("required") and name not in values and "default" not in ps:\n',
         replace='        if ps.get("required") and name not in values:\n',
         tests=[T + "test_blueprint.py", T + "test_space_config_api.py", T + "test_hardening_units.py"]),
    dict(id="P18", file=API, why="apply route: action scope check dropped",
         find='        if not ctx.action_allowed(a.get("type", "")):\n            raise HTTPException(403, {"code": "action_not_allowed", "type": a.get("type")})\n    for r in',
         replace='        if False:\n            raise HTTPException(403, {"code": "action_not_allowed", "type": a.get("type")})\n    for r in',
         tests=[T + "test_api.py"]),
    dict(id="P19", file=API, why="apply route: create-mode conflict check dropped",
         find='    if body.mode == "create" and existing and not body.dry_run:\n', replace="    if False:\n",
         tests=[T + "test_api.py"]),
    dict(id="P20", file=API, why="apply route: tenant LDAP validation skipped",
         find="        if not providers.tenant_validator.is_valid(body.tenant):\n", replace="        if False:\n",
         tests=[T + "test_api.py"]),
    dict(id="P21", file=API, why="inspect: another integration's space is returned",
         find='''    rec = request.app.state.providers.store.get_space_by_uid(tenant, space_uid)
    if not rec or rec.get("integration_id") not in (None, ctx.integration_id):
        raise HTTPException(404, {"code": "not_found"})
    return rec
''', replace='''    rec = request.app.state.providers.store.get_space_by_uid(tenant, space_uid)
    if not rec:
        raise HTTPException(404, {"code": "not_found"})
    return rec
''', tests=[T + "test_api.py", T + "test_hardening_units.py"]),
    dict(id="P22", file=EN, why="engine: a dry run stamps existing folders",
         find="        if not dry and uid:\n", replace="        if uid:\n",
         tests=[T + "test_engine.py", T + "test_hardening_units.py"]),
    dict(id="P23", file="src/provisioning_service/orchestrators.py",
         why="classifier-set lookup no longer filtered by managed_by",
         find='        r = c.get("/classifier-sets", params={"managed_by": managed_by}, headers=hdr)\n',
         replace='        r = c.get("/classifier-sets", headers=hdr)\n',
         tests=[T + "test_orchestrators.py"]),
    dict(id="P24", file="src/provisioning_service/reconcile.py", why="reconcile: ownership drift on child nodes ignored",
         find='        elif meta.get("managed_by") != integration_id:\n', replace="        elif False:\n",
         tests=[T + "test_reconcile.py"]),
]
