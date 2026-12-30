# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Per-tenant Postgres schema (SPEC §4).

Owns its own database; each tenant gets an isolated schema ``tenant_<slug>`` created
idempotently via ``ensure_tenant_schema``. The DDL is a pure ``.format``-templated
string (no braces in comments — they would break ``str.format``)."""
from __future__ import annotations

import re

# --- tenant names taken from a request ------------------------------------------
#
# A tenant name that arrives on a request -- a Host label (after the
# ``<tenant>-<interface>`` hyphen split), an ``X-Tenant`` header, a tenant query
# or body field -- names a tenant only if it FULLY matches ``[a-z0-9_]+``: the
# console's tenant-id rule (admin_master_control ``TENANT_ID``), as
# webdav_bridge's ``extractTenantFromHostname`` applies it. The name goes into an
# LDAP DN, a schema name and the core, so anything else fails closed at the door
# and is never passed through. A value that is only a case variant is
# lower-cased first. ASCII only: ``str.lower`` folds some non-ASCII letters onto
# ASCII ones (KELVIN SIGN U+212A becomes ``k``), which would turn a different
# string into a valid tenant. ``fullmatch``, never ``match``: ``$`` also matches
# just before a trailing newline.
TENANT_NAME = re.compile(r"[a-z0-9_]+")


def valid_tenant_name(value) -> str:
    """``value`` lower-cased if it is a usable tenant name, else ``""``.

    ``""`` means "no usable tenant"; each door keeps its own fail-closed answer
    for it (no tenant / the default for a Host label, a 4xx for an explicit
    header). None may fall back to the raw value."""
    if not isinstance(value, str) or not value.isascii():
        return ""
    name = value.lower()
    return name if TENANT_NAME.fullmatch(name) else ""


def schema_name(tenant: str) -> str:
    """The Postgres schema for a tenant (mirrors the platform lanes).

    The tenant must be a tenant name (``valid_tenant_name``; a case variant is
    lower-cased). Anything else raises ``ValueError`` rather than being rewritten:
    replacing each run of other characters with ``_`` is what mapped distinct
    tenants (``Acme-1``, ``acme_1``) onto one schema. No tenant at all is
    ``default``, as before."""
    if tenant is None or tenant == "":
        return "tenant_default"
    name = valid_tenant_name(tenant)
    if not name:
        raise ValueError(f"not a tenant name: {str(tenant)[:80]!r}")
    return f"tenant_{name}"


_TENANT_DDL = """
CREATE SCHEMA IF NOT EXISTS "{schema}";

-- One row per provisioned space; idempotency + provenance (SPEC 4).
CREATE TABLE IF NOT EXISTS "{schema}".provisioned_space (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    external_id    TEXT NOT NULL,
    integration_id TEXT NOT NULL,
    tenant         TEXT NOT NULL,
    space_uid      TEXT,
    blueprint_name TEXT,
    version        TEXT,
    last_blueprint JSONB,
    params         JSONB,
    status         TEXT NOT NULL DEFAULT 'created',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_applied_at TIMESTAMPTZ,
    UNIQUE (integration_id, external_id)
);

-- Blueprint-path to core uid map for a space; stable across reconciles, and how
-- node:<path> references resolve (SPEC 4 / 7.1).
CREATE TABLE IF NOT EXISTS "{schema}".provisioned_node (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    space_id   BIGINT NOT NULL REFERENCES "{schema}".provisioned_space (id) ON DELETE CASCADE,
    path       TEXT NOT NULL,
    uid        TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'directory',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (space_id, path)
);

-- The space automation map: ref to folder_actions binding id (SPEC 4). No raw secrets.
CREATE TABLE IF NOT EXISTS "{schema}".provisioned_binding (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    space_id      BIGINT NOT NULL REFERENCES "{schema}".provisioned_space (id) ON DELETE CASCADE,
    ref           TEXT NOT NULL,
    folder_uid    TEXT NOT NULL,
    fa_binding_id TEXT,
    type          TEXT NOT NULL,
    config_hash   TEXT,
    secret_refs   JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (space_id, ref)
);

-- Tenant-scoped dependent resources; keyed (namespace, type, name) (SPEC 5.8).
CREATE TABLE IF NOT EXISTS "{schema}".provisioned_resource (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant            TEXT NOT NULL,
    namespace         TEXT NOT NULL,
    type              TEXT NOT NULL,
    name              TEXT NOT NULL,
    owning_service    TEXT NOT NULL DEFAULT 'folder_actions',
    service_object_id TEXT,
    config_hash       TEXT,
    managed_by        TEXT,
    ref_count         INTEGER NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (namespace, type, name)
);

-- Per-apply log; audit companion (SPEC 4).
CREATE TABLE IF NOT EXISTS "{schema}".apply_run (
    id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    space_id BIGINT,
    mode     TEXT,
    dry_run  BOOLEAN NOT NULL DEFAULT false,
    outcome  TEXT,
    report   JSONB,
    actor    TEXT,
    ts       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_apply_run_space ON "{schema}".apply_run (space_id, ts DESC);
"""


def tenant_ddl(tenant: str) -> str:
    """Idempotent DDL that provisions a tenant's schema + tables."""
    return _TENANT_DDL.format(schema=schema_name(tenant))


_PROVISION_LOCK_CLASS = 0x0D15C


def ensure_tenant_schema(conn, tenant: str) -> str:
    """Execute the tenant DDL on ``conn`` (a psycopg connection). Returns the
    schema name. Idempotent."""
    name = schema_name(tenant)
    with conn.cursor() as cur:
        # Serialised across processes: idempotent DDL is not concurrency-safe
        # DDL. Transaction-scoped, released by the commit below.
        cur.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                    (_PROVISION_LOCK_CLASS, name))
        cur.execute(tenant_ddl(tenant))
    conn.commit()
    return name
