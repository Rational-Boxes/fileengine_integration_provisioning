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
