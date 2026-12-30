# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Per-tenant DDL generation (SPEC §4)."""
from provisioning_service import schema


import pytest


def test_schema_name_of_a_tenant_name():
    assert schema.schema_name("default") == "tenant_default"
    assert schema.schema_name("ACME_1") == "tenant_acme_1"      # case variant lower-cased
    assert schema.schema_name("") == "tenant_default"
    assert schema.schema_name(None) == "tenant_default"


@pytest.mark.parametrize("bad", ["Acme Corp!", "Acme-1", "acme.1", "acme\n", " acme", "é",
                                 "\u212acme", 'a"; DROP SCHEMA x; --'])
def test_schema_name_refuses_what_is_not_a_tenant_name(bad):
    """Decision 1 (2026-12-30). It used to slugify, so `Acme-1` and `acme_1`
    (and `Acme Corp!` / `acme corp?`) shared one schema."""
    with pytest.raises(ValueError):
        schema.schema_name(bad)


def test_tenant_ddl_has_all_tables_and_schema():
    ddl = schema.tenant_ddl("filenginetest")
    assert 'CREATE SCHEMA IF NOT EXISTS "tenant_filenginetest"' in ddl
    for tbl in ("provisioned_space", "provisioned_node", "provisioned_binding",
                "provisioned_resource", "apply_run"):
        assert f'"tenant_filenginetest".{tbl}' in ddl
    # idempotency + resource keys present
    assert "UNIQUE (integration_id, external_id)" in ddl
    assert "UNIQUE (namespace, type, name)" in ddl


def test_ddl_has_no_stray_format_braces():
    # every '{' must have been consumed by .format (else .format would have raised,
    # but double-check no literal braces leaked into the SQL).
    ddl = schema.tenant_ddl("t")
    assert "{" not in ddl and "}" not in ddl
