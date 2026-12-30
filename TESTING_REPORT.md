# commercial_provisioning — testing report (branch `test/hardening-mutation-fuzz`, 2026-12-30)

Scope: a review of every test file for tests that cannot fail, a curated mutation
harness, seeded fuzzing of the input boundaries, first tests of the production
`PgStore`, and strict pins for the product bugs found. **No product code was
changed** (`git diff main -- src` is empty).

## How to run

```bash
python3 -m pytest                                    # pytest.ini_options: pythonpath=src, testpaths=tests
# PgStore tests (skip, naming the DSN, without a reachable Postgres)
PROV_PG_HOST=... PROV_PG_PORT=... PROV_PG_USER=... PROV_PG_PASSWORD=... PROV_PG_DATABASE=... python3 -m pytest tests/test_pgstore.py
# mutation harness (refuses to start if a target source file has uncommitted changes)
python3 tests/mutation/run_mutations.py              # all, or: ... P07 P21 / --list
MUTATION_EXCLUDE_TESTS='test_hardening_units|test_fuzz' python3 tests/mutation/run_mutations.py
# fuzz knobs (defaults: 200 iterations per target, seed 20261230; printed in every failure)
FUZZ_ITERATIONS=1000 FUZZ_SEED=7 python3 -m pytest tests/test_fuzz.py
```

Postgres was **not** available on the documented :5434 on the day (nothing
listening). `test_pgstore.py` was run against a throwaway `postgres:16-alpine`
container on loopback :55434 (database `provisioning_hardening`), started for this
work and removed at the end. Everything else here is in-process (fakes); no live
core, LDAP or folder_actions is needed or was used.

## Baseline vs after

| run | passed | failed | skipped | xfailed |
|---|---|---|---|---|
| baseline | 130 | 0 | 0 | – |
| after, no Postgres | 147 | 0 | 5 (`test_pgstore.py`, reason names the DSN) | 17 |
| after, throwaway Postgres | 150 | 0 | 0 | 19 |

## Short-circuit / mismeasurement findings

| file:line (before) | problem | fix |
|---|---|---|
| `tests/test_stores.py:3` | Docstring: "PgStore is integration-tested separately." **Nothing tested PgStore anywhere** — the production store had zero tests, and its behaviour differs from `InMemoryStore` (bug 6 below). | Docstring corrected; new `tests/test_pgstore.py` (5 tests, 2 of them strict pins). |
| `tests/test_orchestrators.py:89` `test_lookup_filters_by_managed_by` | Named for a filter, asserted only that *some* GET happened; dropping the `managed_by` query parameter survived (mutant P23). | The fake records query params; the test asserts every lookup carries `managed_by=<marker>`. Verified: P23 survived the old test, is killed by the new. |
| `tests/test_space_config_api.py:33` | 403/404 asserted without the error code, so any 403 (e.g. a different gate) passed. | Asserts `tenant_not_allowed` / `not_found`. |

Reviewed and judged sound (no change): `test_core.py`'s `test_fakecore_*` tests
exercise the test double (`FakeCore`) rather than product code — legitimate as
conformance tests of the fake every engine/API test relies on, but they are not
product coverage; the no-assert tests in `test_auth.py`/`test_audit.py` assert
"does not raise"; loop asserts over literal tuples in `test_core.py`,
`test_engine.py`, `test_schema.py`.

## Mutation results

Harness: `tests/mutation/run_mutations.py`, cases in `tests/mutation/cases.py`.
One mutant at a time, only the selected tests run, original bytes restored in a
`finally` (plus atexit/signal handlers; stale `.pyc` removed, sha256 re-checked);
a skipped-only run is NO-VERDICT, never "killed".

**Before** (original tests only, whole suite): 16/24 killed; **survivors P07, P11,
P12, P13, P17, P21, P22, P23**. **After**: 24/24 killed. (P01 was first written as
"drop the `*` branch", which is an **equivalent** mutant — `*` then matches as an
empty-prefix glob in the loop — and was replaced by "`*` denies".)

| id | file | mutation | killing tests | result |
|---|---|---|---|---|
| P01 | `auth.py` | tenant_allowed: `*` denies instead of admitting | `test_auth.py`, fuzz | killed |
| P02 | `auth.py` | prefix glob compares with the `*` kept | `test_auth.py` | killed |
| P03 | `auth.py` | is_integration: and -> or | `test_auth.py`, `test_auth_integration.py` | killed |
| P04 | `auth.py` | token aip gate dropped | `test_auth.py`, `test_auth_integration.py` | killed |
| P05 | `auth.py` | deployment backstop allow-list dropped | `test_auth.py` | killed |
| P06 | `netutil.py` | XFF trusted from any peer | `test_netutil.py`, fuzz | killed |
| P07 | `netutil.py` | left-most (spoofable) XFF hop used | `test_hardening_units.py` (new), fuzz | killed (survived before) |
| P08 | `netutil.py` | empty allow-list closes the gate | `test_netutil.py` | killed |
| P09 | `netutil.py` | CIDR membership reduced to equality | `test_netutil.py` | killed |
| P10 | `jwt_verify.py` | exp no longer required | `test_auth.py` | killed |
| P11 | `blueprint.py` | node cap > -> >= | `test_hardening_units.py` (new) | killed (survived before) |
| P12 | `blueprint.py` | depth cap > -> >= | `test_hardening_units.py` (new) | killed (survived before) |
| P13 | `blueprint.py` | CULL_VERSIONS no longer accepted | `test_hardening_units.py` (new) | killed (survived before) |
| P14 | `blueprint.py` | action folder outside the tree accepted | `test_blueprint.py` | killed |
| P15 | `blueprint.py` | dangling `${node:…}` accepted | `test_blueprint.py` | killed |
| P16 | `blueprint.py` | whole-value injection stringified | `test_blueprint.py` | killed |
| P17 | `blueprint.py` | a default no longer satisfies `required` | `test_hardening_units.py` (new) | killed (survived before) |
| P18 | `api.py` | action scope check dropped | `test_api.py` | killed |
| P19 | `api.py` | create-mode conflict check dropped | `test_api.py` | killed |
| P20 | `api.py` | tenant LDAP validation skipped | `test_api.py` | killed |
| P21 | `api.py` | another integration's space returned by inspect | `test_hardening_units.py` (new) | killed (survived before) |
| P22 | `engine.py` | a dry run stamps existing folders | `test_hardening_units.py` (new) | killed (survived before) |
| P23 | `orchestrators.py` | classifier-set lookup not filtered by managed_by | `test_orchestrators.py` (strengthened) | killed (survived before) |
| P24 | `reconcile.py` | child ownership drift ignored | `test_reconcile.py` | killed |

Tests added to kill survivors: `tests/test_hardening_units.py`.

## Fuzz targets (`tests/test_fuzz.py`, helpers `tests/_fuzz.py`)

| target | iterations (default) | out-of-range classes | property | result |
|---|---|---|---|---|
| `blueprint.validate` — random trees | 200 | up to 400 nodes / depth 15, caps 0, -1, n-1, n, n+1, hostile names (NUL, 100k-safe, homoglyph, RTL), bad perms (`""`, `\x00`, `R`, `rw`) | "too large"/"too deep"/"unknown permission" reported **iff** true; otherwise `[]` | pass |
| `blueprint.validate` — references | 200 | dangling `${node/resource/param}` targets: case-changed, trailing `/`, `../`, empty, space, NUL, Greek-Iota homoglyph | every dangling target reported; none when all resolve | pass |
| `blueprint.resolve_params` | 200 | values `""`, 50-char, hostile, 0, -1, 2**64, None, map, list; broken tokens `$`, `${`, `}` | equals an independent single-pass oracle; whole-value injection; containers preserved | pass |
| `netutil.ip_in` / `ip_allowed` | 200 | random v4/v6, `256.1.1.1`, `1.2.3`, mapped v6, `/33`, `/-1`, NUL, 5000-char, scoped `%eth0` | equals an `ipaddress` oracle; empty list = gate off | pass |
| `netutil.derive_client_ip` | 200 | untrusted/garbage peers, empty/`,,,`/2000-char XFF, NUL hops | untrusted peer ⇒ XFF ignored; else right-most untrusted hop | pass |
| `verify_bridge_token` | 200 | exp past/0/-1/2**31/2**63/"soon"/NaN/missing, wrong secret, HS384/512, alg none, random bytes (latin-1, i.e. invalid UTF-8), 100k | TokenError only; accepted ⇒ HS256, the secret, future int exp | pass (bug pinned) |
| scope predicates | 200 | patterns `*acme`, `a*`, `""`, homoglyph tenant, NUL, 1000 chars | `tenant_allowed`/`action_allowed` equal an oracle | pass (bug pinned) |
| `schema.schema_name` | 200 | hostile strings, None, quote-injection | always `tenant_[a-z0-9_]+`, no quote in DDL identifier | pass |
| `POST /v1/provisioning/spaces` | 200 | one wrong-typed blueprint part; hostile tenant/external_id/version/params/mode/dry_run | never 500 except the pinned shape bug; 200 ⇒ sane report; ≥3 must apply | pass (bug pinned) |

Also run at FUZZ_ITERATIONS=1000 with seeds 7, 8, 9: green.

## Product bugs found (pinned strictly in `tests/test_fuzz_found_bugs.py` / `tests/test_pgstore.py`)

All `xfail(strict=True, raises=<the exception the bug produces>)`.

1. **`prov_principals` is never enforced** (SPEC §3.1 ceiling). Parsed into the
   context and ignored: an integration scoped to `role:project:*` granted
   `role:finance` read+write.
2. **`prov_roots` is bypassed by omitting `parent_uid`** (SPEC §6.1 "defaults to the
   integration's scoped root"): the check runs only when `parent_uid` is given, so
   the space is created at the tenant root.
3. **A string scope is a substring test.** `action_allowed`/`resource_allowed` do
   `name in self.prov_actions`; a single-string claim (`"move_review"`) admits
   `"review"`, `"move"`, `""`.
4. **Wrong-typed blueprint parts are a 500, not 422** (`actions: "abc"`, a non-object
   child, a numeric child name, an unhashable perm/ref/folder): `validate` and the
   route's scope check assume shapes (7 pinned cases).
5. **`mode` is unvalidated**: `"crate"` silently reconciles, skipping the create-mode
   conflict check the caller asked for.
6. **PgStore never maintains `ref_count`** (InMemoryStore does): in production the
   `resource_in_use` guard on `DELETE /resources` is dead code.
7. **One failed statement poisons PgStore for everyone.** One shared connection,
   autocommit off, no rollback: after `find_space` on a never-provisioned tenant
   (`GET /v1/provisioning/spaces?tenant=<new>&external_id=x`, reachable with the
   default `prov_tenants: "*"`), every later call fails `InFailedSqlTransaction`
   until restart. Measured against real Postgres.
8. (gap) **The root cannot be referenced by a node token** when its name is a
   param: `${node:${code}}` cannot be written (the token stops at the first `}`),
   and `.`/`/` — which the engine registers — are not valid addresses for validation.
9. (low) `verify_bridge_token` lets PyJWT's TypeError escape for a *signed* token
   whose `exp` is a list/object (needs the shared secret, so not reachable by an outsider).

## Remaining gaps / recommendations

- **Unknown `parent_uid` / any core error during apply is an unmapped 500.** The
  real `GrpcCore.make_dir` raises on a bad parent and nothing maps it; the fuzz
  leaves `parent_uid` out because the fake core cannot say what the real one
  answers. Needs a live-core test.
- `external_id`/`tenant` with NUL bytes: accepted by the API and InMemoryStore;
  psycopg refuses NUL client-side, so PgStore raises (500). Combined with bug 7 the
  connection is not poisoned in that case (measured), but the request is still a 500.
- `schema_name` maps distinct tenant strings to one schema (`Acme-1`/`acme_1`) and
  does not bound length (Postgres truncates identifiers at 63 bytes → collisions).
- `ip_in` treats `::ffff:198.51.100.7` as outside `198.51.100.0/24`; behind a
  dual-stack listener a legitimate IPv4 client would be refused by `aip` (fails closed).
- Tokens with `exp` = 2**63 verify (never expire): an issuer-side policy question.
- `GET /spaces` lists nothing without `external_id` (documented "later"), and
  `PATCH /spaces/{uid}` (re-apply) from SPEC §6.1 is not implemented — not tested here.

## Resolved (fix/hardening-findings, 2026-12-30)

| bug | fix |
|---|---|
| 1 `prov_principals` not enforced | `api._principal_check` + `auth.IntegrationContext.principal_allowed`: every principal the tree's ACLs grant (after param substitution) must match a pattern (exact or trailing-`*` glob), on `POST /spaces` **and** `PATCH /spaces/{uid}/config`; `system_admin` is never grantable (SPEC §3.1). 403 `principal_not_allowed`. |
| 2 `prov_roots` bypassed by omitting `parent_uid` | `api._scope_check`: the parent checked is `parent_uid or core.root_uid()` — SPEC §6.1 "defaults to the integration's scoped root (must be within prov_roots)". With `prov_roots` set and no `parent_uid`, the default root must itself be listed, else 403 `root_not_allowed`. |
| 3 string scope was a substring test | `auth._named_scope_allows`: a single-string `prov_actions`/`prov_resources` is one exact name; a non-list/non-string claim admits nothing. |
| 4 wrong-typed blueprint parts were a 500 | `blueprint._shape_errors` + list/str checks in `validate` (reported before anything assumes shapes); `api._listed_dicts` keeps the scope check from tripping first. 422 `invalid_blueprint`. |
| 5 `mode` unvalidated | `ApplySpaceBody.mode: Literal["create","reconcile","enforce"]` → 422. |
| 6 PgStore never maintained `ref_count` | `PgStore.persist` upserts each `result.resources` row into `provisioned_resource`, `+1` only when the space row was newly inserted (`xmax = 0`), as `InMemoryStore` does. |
| 7 one failed statement poisoned PgStore | `PgStore._tx()`: every operation runs under one lock and commits, or rolls back on any error; a closed connection is reopened. |
| 8 (gap) root not addressable by a node token | `blueprint.node_addresses` includes `.` and `/`, which the engine already registers for the root. |
| 9 TypeError for a signed non-numeric `exp` | `jwt_verify.verify_bridge_token` maps `TypeError`/`ValueError` to `TokenError`. |
| gap: NUL / lone surrogate strings → 500 | `api._StorableBody` refuses them anywhere in the body (422); app-level `RequestValidationError` handler (`app._safe_validation_errors`) drops the echoed `input` so a 422 can always render. |

Tests: every strict xfail in `tests/test_fuzz_found_bugs.py` and `tests/test_pgstore.py`
is now a normal passing test; the matching tolerances in `tests/test_fuzz.py` were
removed (the token fuzz now includes `[1]`/`{"a":1}` exps, the reference fuzz includes
`.`/`/`). New exact-boundary tests in `tests/test_hardening_units.py`. Mutants
P25–P35 added for the fixes.

**Results after the fixes.** Offline: 179 passed, 6 skipped (`test_pgstore.py`;
the default `provisioning` database does not exist on the dev Postgres). Against
the dev Postgres :5434 (now up) in a throwaway database `prov_fixverify_<hex>`
created for this run and dropped after (no tenant schema left behind): **185
passed, 0 skipped**. Fuzz at FUZZ_ITERATIONS=1000, seeds 20261230/7/8/9: green.
Mutation harness (with that database): **35/35 killed**. No LDAP/Redis/core-backed
suites exist in this repo (everything else is fakes).

## Resolved by decision (2026-12-30)

| item | decision | fix |
|---|---|---|
| absent/empty `prov_principals` claim (was: no ceiling beyond `system_admin`) | 3: an empty or missing claim means NO grants; an integration may grant only principals matching its claim | `src/provisioning_service/auth.py` `IntegrationContext.principal_allowed`: the "empty claim admits anything" branch is gone; only a listed string pattern (exact, `*`, or trailing-`*` glob) admits a principal, so no claim, `[]`, `""`, or a claim with no string pattern refuses every grant (403 `principal_not_allowed`, on `POST /spaces` and `PATCH /spaces/{uid}/config`). A tree with no ACL grants still applies with no claim. SPEC §3.1 and INTEGRATION_GUIDE §claims updated |

Tests: the shared `tests/test_api.py::_tok` fixture now stamps
`prov_principals: ["role:*"]` (every API test whose blueprint grants `role:${role}`
had relied on the old default) and gains an `ABSENT` sentinel to leave a claim out;
`test_hardening_units.py::test_an_absent_or_empty_prov_principals_claim_grants_nothing`
(absent, `[]`, `[""]`, `[5]`, `""`), `::test_an_absent_prov_principals_claim_still_applies_a_tree_with_no_grants`,
`::test_patch_config_with_an_absent_prov_principals_claim_grants_nothing`;
`test_system_admin_is_never_grantable` now really runs its "absent" case (it used
`{}`, which inherited the fixture's claims) and adds `[]`. Fuzz:
`test_fuzz.py::test_fuzz_prov_principals_admits_only_listed_patterns` against an
oracle. Mutants P36 (empty claim admits anything again) and P37 (a claim with no
usable pattern becomes `*`).

Results: offline 188 passed, 6 skipped (PgStore); against the dev Postgres :5434 in
a throwaway database `prov_fixverify_<hex>` (created and dropped for the run):
**194 passed, 0 skipped**. Fuzz at FUZZ_ITERATIONS=1000, seeds 20261230/7/8/9: 10
passed each. Mutation harness (with that database): **37/37 killed**.

## Decisions needed

- Which other roles besides `system_admin` are reserved (e.g. `tenant_admin`,
  `erasure_admins`)? SPEC names only `system_admin`; only that one is refused.

## Still open

- `ref_count` is never decremented (soft-deleting a space keeps its resources
  "in use"; `force=true` is the way out) — same as `InMemoryStore`; SPEC does not say.
- Unknown `parent_uid` / any core error during apply is still an unmapped 500 (needs a live core).
- `schema_name`: the 63-byte truncation collision remains. The tenant name rule has
  no length bound, so two names that share their first 56 characters still share a
  schema. The `Acme-1`/`acme_1` collision is closed (decision 1, below). Also
  unchanged, as listed above: `::ffff:` mapped IPv4 vs `aip`; `exp` = 2**63 tokens;
  `GET /spaces` listing and `PATCH /spaces/{uid}`.
- A NUL in any *query* parameter other than `?tenant=` still reaches psycopg as a 500
  (it no longer poisons the connection). `?tenant=` is now a 422 (decision 1).

## Deploy notes

- **Decision 3 (2026-12-30): a token with no `prov_principals` claim, or an empty one,
  can no longer grant any principal.** Every blueprint with an ACL grant is refused
  403 `principal_not_allowed` until the issuer stamps the patterns the integration
  needs (e.g. `["role:project:*"]`). Check the integration registry / token issuer
  for every provisioning integration before deploying; trees without ACLs are unaffected.
- `prov_principals` is now enforced: a token whose claim is set but does not cover
  every principal its blueprints grant now gets 403 `principal_not_allowed` (also on
  `PATCH .../config`). Any blueprint granting `role:system_admin` is refused.
- A token with `prov_roots` set that omitted `parent_uid` used to create at the tenant
  root; it now gets 403 `root_not_allowed` unless `root` is listed in `prov_roots`.
- A single-string `prov_actions`/`prov_resources` claim is now an exact name.
- `mode` other than create/reconcile/enforce is now 422.
- Check the integration registry / token issuer's `prov_principals`, `prov_roots`,
  `prov_actions`, `prov_resources` values before deploying. No env key changed.

## Resolved by decision 1: the tenant name rule (2026-12-30)

The user's decision: a tenant name taken from a request is a tenant only if it fully
matches `[a-z0-9_]+`. A case variant is lower-cased first, the value must be ASCII,
and anything else fails closed and is never passed through. `schema.valid_tenant_name`
is a verbatim copy of the doors' shared helper. Claim and principal logic (`auth.py`)
was not touched.

| where | change (file: one line) |
|---|---|
| body `tenant` of `POST /spaces`, `PATCH /spaces/{uid}/config`, `POST /resources` | `api.py`: a `field_validator` on each body. A tenant name is lower-cased, anything else is **422**, raised before the `prov_tenants` scope check, the LDAP OU check and any schema name. `T1` now meets a `["t1"]` scope, and `t1-other` can no longer meet a `t1*` glob |
| `?tenant=` on `GET /spaces`, `GET /spaces/{uid}`, `GET /spaces/{uid}/config`, `DELETE /spaces/{uid}`, `DELETE /resources/{type}/{name}` | `api.tenant_query` dependency, declared after `require_integration`, so an unauthenticated call stays 401. Anything else is **422** `{"code": "invalid_tenant"}` |
| `schema.schema_name` | refuses (`ValueError`) a value that is not a tenant name instead of slugifying it. This closes the `Acme-1`/`acme_1` shared-schema gap. Empty or `None` is still `tenant_default` |

Tests: `tests/test_tenant_name_rule.py` (55). `test_schema.py` now asserts refusal.
Two fuzz targets check against an independent oracle:
`test_fuzz_schema_name_is_always_a_safe_identifier` and the new
`test_fuzz_request_tenant_fields_follow_the_rule`. Mutants P38–P43 were added.

Results: offline 252 passed, 6 skipped (PgStore). Against the dev Postgres :5434 in a
throwaway database `fixverify_prov_<ts>`, created and dropped for each run: **258
passed, 0 skipped**. Fuzz at `FUZZ_ITERATIONS=1000` on seeds 7 and 99: 11 passed
each. Mutation harness: **43/43 killed**. P33–P35 (PgStore) gave no verdict without a
database and were killed in a second run against a throwaway database.

Deploy note: an integration that sends a tenant that is not a tenant name (upper
case is fine, since it is lower-cased) now gets 422 instead of being provisioned into a
slugified schema. Before deploying, check the tenant values the integrations send.
Existing `tenant_<slug>` schemas created from such names are not migrated. No env key
changes.
