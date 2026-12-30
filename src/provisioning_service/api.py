# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Provisioning API router (SPEC §6). ``POST /v1/provisioning/spaces`` applies an
inline blueprint via the engine, persists the result, and returns the report."""
from __future__ import annotations

import dataclasses
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from . import audit as au
from . import blueprint as bp
from . import space_config as sc
from .auth import IntegrationContext
from .config import Config
from .deps import get_config, request_client_ip, require_integration
from .engine import ApplyRequest, Engine
from .schema import valid_tenant_name

router = APIRouter(prefix="/v1/provisioning", tags=["provisioning"])


def _storable_strings(data: Any) -> Any:
    """Refuse (422) any string, key or value, that Postgres cannot store or the
    response cannot render: a lone surrogate (not UTF-8) or a NUL. Without this
    they reached psycopg / the JSON encoder and came back as a 500."""
    stack = [data]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            stack.extend(v.keys())
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, str):
            if "\x00" in v:
                raise ValueError("strings may not contain NUL")
            try:
                v.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("strings must be valid Unicode (no lone surrogates)") from None
    return data


def _tenant_name(value: Any) -> str:
    """A body ``tenant`` under the tenant-name rule: ``[a-z0-9_]+``, a case
    variant lower-cased. Anything else is a 422, never passed on to the scope
    check, the LDAP OU check or a schema name."""
    name = valid_tenant_name(value)
    if not name:
        raise ValueError("tenant must be a tenant name: [a-z0-9_]+")
    return name


def tenant_query(tenant: str) -> str:
    """The ``tenant`` query parameter under the same rule (422 otherwise)."""
    name = valid_tenant_name(tenant)
    if not name:
        raise HTTPException(422, {"code": "invalid_tenant"})
    return name


class _StorableBody(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def _check_strings(cls, data: Any) -> Any:
        return _storable_strings(data)


class ApplySpaceBody(_StorableBody):
    tenant: str
    external_id: str
    version: str = ""
    blueprint: dict
    params: dict = Field(default_factory=dict)
    parent_uid: Optional[str] = None
    mode: Literal["create", "reconcile", "enforce"] = "reconcile"
    dry_run: bool = False

    @field_validator("tenant", mode="before")
    @classmethod
    def _tenant_rule(cls, v: Any) -> str:
        return _tenant_name(v)


def _listed_dicts(value) -> list:
    """The object entries of a blueprint list part; anything mistyped is left
    to blueprint.validate to report as a 422."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _scope_check(ctx: IntegrationContext, body: ApplySpaceBody, default_root: str) -> None:
    if not ctx.tenant_allowed(body.tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed", "tenant": body.tenant})
    # SPEC §6.1: parent_uid defaults to the integration's scoped root, which
    # must itself be within prov_roots — omitting it is not a way around them.
    parent = body.parent_uid or default_root
    if ctx.prov_roots and parent not in ctx.prov_roots:
        raise HTTPException(403, {"code": "root_not_allowed", "parent_uid": parent})
    for a in _listed_dicts(body.blueprint.get("actions")):
        if not ctx.action_allowed(a.get("type", "")):
            raise HTTPException(403, {"code": "action_not_allowed", "type": a.get("type")})
    for r in _listed_dicts(body.blueprint.get("resources")):
        if not ctx.resource_allowed(r.get("type", "")):
            raise HTTPException(403, {"code": "resource_not_allowed", "type": r.get("type")})


def _principal_check(ctx: IntegrationContext, blueprint: dict, params: dict,
                     cfg: Config) -> None:
    """SPEC §3.1/§5.5: every principal the tree grants must be within
    prov_principals (and never system_admin). Raises 422 for an invalid
    blueprint (the checks need its shape) and 403 for an out-of-scope grant."""
    errs = bp.validate(blueprint, max_nodes=cfg.max_tree_nodes, max_depth=cfg.max_tree_depth)
    if errs:
        raise HTTPException(422, {"code": "invalid_blueprint", "errors": errs})
    for principal in bp.granted_principals(blueprint, bp.with_defaults(blueprint, params)):
        if not ctx.principal_allowed(principal):
            raise HTTPException(403, {"code": "principal_not_allowed",
                                      "principal": principal if isinstance(principal, str) else None})


@router.post("/spaces")
def apply_space(
    body: ApplySpaceBody,
    request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    cfg: Config = Depends(get_config),
) -> dict[str, Any]:
    providers = request.app.state.providers
    src_ip = request_client_ip(request, cfg)

    def _reject(status: int, detail: dict):
        providers.audit.emit(au.REJECTED, integration_id=ctx.integration_id,
                             tenant=body.tenant, external_id=body.external_id,
                             outcome=detail.get("code"), source_ip=src_ip)
        raise HTTPException(status, detail)

    core = providers.make_core(ctx.integration_id, body.tenant)
    try:
        _scope_check(ctx, body, core.root_uid())
        _principal_check(ctx, body.blueprint, body.params, cfg)
    except HTTPException as e:
        _reject(e.status_code, e.detail)

    # Tenant model (§3.2): the tenant's LDAP OU must exist (external app inits it first);
    # the core materializes the schema/storage lazily on the first write.
    if not body.dry_run:
        if not providers.tenant_validator.is_valid(body.tenant):
            _reject(409, {"code": "tenant_not_initialized", "tenant": body.tenant})
        providers.store.ensure_tenant(body.tenant)

    existing = providers.store.find_space(body.tenant, ctx.integration_id, body.external_id)
    if body.mode == "create" and existing and not body.dry_run:
        _reject(409, {"code": "already_exists", "external_id": body.external_id})

    engine = Engine(
        core, providers.resources, providers.actions,
        max_nodes=cfg.max_tree_nodes, max_depth=cfg.max_tree_depth)
    req = ApplyRequest(
        tenant=body.tenant, external_id=body.external_id, version=body.version,
        blueprint=body.blueprint, params=body.params, parent_uid=body.parent_uid,
        mode=body.mode, dry_run=body.dry_run,
        integration_id=ctx.integration_id, namespace=ctx.prov_namespace)

    try:
        result = engine.apply(req)
    except bp.BlueprintError as e:
        _reject(422, {"code": "invalid_blueprint", "errors": e.errors})

    if not body.dry_run:
        providers.store.persist(body.tenant, req, result)
        providers.audit.emit(
            au.space_event(result.status), integration_id=ctx.integration_id,
            tenant=body.tenant, blueprint_name=result.blueprint_name,
            version=result.version, space_uid=result.space_uid,
            external_id=body.external_id, mode=body.mode, outcome=result.status,
            source_ip=src_ip)

    return dataclasses.asdict(result)


@router.get("/spaces")
def list_spaces(
    request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    tenant: str = Depends(tenant_query),
    external_id: Optional[str] = None,
) -> dict[str, Any]:
    if not ctx.tenant_allowed(tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    store = request.app.state.providers.store
    if external_id:
        rec = store.find_space(tenant, ctx.integration_id, external_id)
        return {"spaces": [rec] if rec else []}
    # full listing is a stores concern (later); for now filter by external_id only.
    return {"spaces": []}


@router.get("/spaces/{space_uid}")
def inspect_space(
    space_uid: str, request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    tenant: str = Depends(tenant_query),
) -> dict[str, Any]:
    if not ctx.tenant_allowed(tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    rec = request.app.state.providers.store.get_space_by_uid(tenant, space_uid)
    if not rec or rec.get("integration_id") not in (None, ctx.integration_id):
        raise HTTPException(404, {"code": "not_found"})
    return rec


@router.get("/spaces/{space_uid}/config")
def get_space_config(
    space_uid: str, request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    tenant: str = Depends(tenant_query),
) -> dict[str, Any]:
    """§6.3: the space's resolved automation config (bindings + params, secrets redacted)."""
    if not ctx.tenant_allowed(tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    rec = request.app.state.providers.store.get_space_by_uid(tenant, space_uid)
    if not rec or rec.get("integration_id") not in (None, ctx.integration_id):
        raise HTTPException(404, {"code": "not_found"})
    return sc.resolved_config(rec, rec.get("blueprint") or {})


class ConfigPatchBody(_StorableBody):
    tenant: str
    params: dict = Field(default_factory=dict)

    @field_validator("tenant", mode="before")
    @classmethod
    def _tenant_rule(cls, v: Any) -> str:
        return _tenant_name(v)


@router.patch("/spaces/{space_uid}/config")
def patch_space_config(
    space_uid: str, body: ConfigPatchBody, request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    cfg: Config = Depends(get_config),
) -> dict[str, Any]:
    """§6.3: update per-space param values (webhook context, notify recipients, …) and
    re-render the affected bindings via an idempotent reconcile of the stored blueprint."""
    if not ctx.tenant_allowed(body.tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    providers = request.app.state.providers
    rec = providers.store.get_space_by_uid(body.tenant, space_uid)
    if not rec or rec.get("integration_id") != ctx.integration_id:
        raise HTTPException(404, {"code": "not_found"})
    if rec.get("status") == "deleted":
        raise HTTPException(409, {"code": "space_deleted"})
    blueprint = rec.get("blueprint")
    if not blueprint:
        raise HTTPException(409, {"code": "no_blueprint", "detail": "space has no stored blueprint to re-render"})
    # Action scope still applies to the re-render.
    for a in _listed_dicts(blueprint.get("actions")):
        if not ctx.action_allowed(a.get("type", "")):
            raise HTTPException(403, {"code": "action_not_allowed", "type": a.get("type")})

    merged = sc.merge_params(rec.get("params"), body.params)
    # ...and so does the principal ceiling: a param change can re-point a grant.
    _principal_check(ctx, blueprint, merged, cfg)
    engine = Engine(
        providers.make_core(ctx.integration_id, body.tenant),
        providers.resources, providers.actions,
        max_nodes=cfg.max_tree_nodes, max_depth=cfg.max_tree_depth)
    req = ApplyRequest(
        tenant=body.tenant, external_id=rec["external_id"], version=rec.get("version", ""),
        blueprint=blueprint, params=merged, parent_uid=None,
        mode="reconcile", dry_run=False,
        integration_id=ctx.integration_id, namespace=ctx.prov_namespace)
    try:
        result = engine.apply(req)
    except bp.BlueprintError as e:
        raise HTTPException(422, {"code": "invalid_blueprint", "errors": e.errors})

    providers.store.persist(body.tenant, req, result)
    providers.audit.emit(
        au.space_event(result.status), integration_id=ctx.integration_id,
        tenant=body.tenant, blueprint_name=result.blueprint_name, version=result.version,
        space_uid=result.space_uid, external_id=rec["external_id"], mode="reconcile",
        outcome=result.status, source_ip=request_client_ip(request, cfg))

    return {"space_uid": result.space_uid, "version": result.version,
            "params": sc.redact_params(merged, blueprint),
            "actions": result.actions, "warnings": result.warnings}


@router.delete("/spaces/{space_uid}")
def delete_space(
    space_uid: str, request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    tenant: str = Depends(tenant_query),
    cfg: Config = Depends(get_config),
) -> dict[str, Any]:
    if not cfg.allow_space_delete:
        raise HTTPException(403, {"code": "delete_disabled"})
    if not ctx.tenant_allowed(tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    providers = request.app.state.providers
    ok = providers.store.soft_delete_space(tenant, space_uid)
    if not ok:
        raise HTTPException(404, {"code": "not_found"})
    providers.audit.emit(au.SPACE_DELETED, integration_id=ctx.integration_id,
                        tenant=tenant, space_uid=space_uid,
                        source_ip=request_client_ip(request, cfg))
    return {"status": "deleted", "space_uid": space_uid}


class ResourceBody(_StorableBody):
    tenant: str
    type: str
    name: str
    body: dict = Field(default_factory=dict)

    @field_validator("tenant", mode="before")
    @classmethod
    def _tenant_rule(cls, v: Any) -> str:
        return _tenant_name(v)


@router.post("/resources")
def apply_resource(
    rb: ResourceBody, request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    cfg: Config = Depends(get_config),
) -> dict[str, Any]:
    if not ctx.tenant_allowed(rb.tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    if not ctx.resource_allowed(rb.type):
        raise HTTPException(403, {"code": "resource_not_allowed", "type": rb.type})
    providers = request.app.state.providers
    providers.store.ensure_tenant(rb.tenant)
    oid = providers.resources.apply(
        tenant=rb.tenant, namespace=ctx.prov_namespace, rtype=rb.type,
        name=rb.name, body=rb.body, managed_by=ctx.integration_id)
    providers.store.apply_resource(rb.tenant, ctx.prov_namespace, rb.type, rb.name,
                                   oid, ctx.integration_id)
    providers.audit.emit(au.RESOURCE_APPLIED, integration_id=ctx.integration_id,
                        tenant=rb.tenant, type=rb.type, name=rb.name,
                        source_ip=request_client_ip(request, cfg))
    return {"type": rb.type, "name": rb.name, "service_object_id": oid, "status": "applied"}


@router.delete("/resources/{rtype}/{name}")
def delete_resource(
    rtype: str, name: str, request: Request,
    ctx: IntegrationContext = Depends(require_integration),
    tenant: str = Depends(tenant_query),
    force: bool = False,
) -> dict[str, Any]:
    if not ctx.tenant_allowed(tenant):
        raise HTTPException(403, {"code": "tenant_not_allowed"})
    store = request.app.state.providers.store
    ok = store.delete_resource(tenant, ctx.prov_namespace, rtype, name, force=force)
    if not ok:
        rec = store.find_resource(tenant, ctx.prov_namespace, rtype, name)
        if rec is None:
            raise HTTPException(404, {"code": "not_found"})
        raise HTTPException(409, {"code": "resource_in_use",
                                  "ref_count": rec.get("ref_count")})
    return {"status": "deleted", "type": rtype, "name": name}
