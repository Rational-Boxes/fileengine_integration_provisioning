# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""Real Resources/Actions orchestrators over folder_actions' HTTP API (SPEC §5.8, §7.1).

Each created object is marked ``managed_by`` (§14a). The engine/API unit tests use the
fakes in ``tests/fakes.py`` via dependency injection (``providers``); these classes are
unit-tested themselves through an injected ``httpx`` transport
(``tests/test_orchestrators.py``, ``httpx.MockTransport``) and integration-tested
against a running folder_actions (:8099).

Applying a resource is an upsert, so re-provisioning keeps the object's id (bindings
and sorter routes reference it by id):

- classifier_set: find by ``GET /classifier-sets?managed_by=<marker>`` + exact name;
  PUT it with the revision just read (one re-read + retry on a 409
  ``revision_conflict``), else POST with its classifiers.
- notify_template: folder_actions' POST is a plain insert and the list has no
  ``managed_by`` filter, so find by exact name among the listed templates carrying
  the same ``managed_by``; PUT it, else POST."""
from __future__ import annotations

from typing import Optional

# resource type -> folder_actions collection path
_RESOURCE_PATH = {
    "classifier_set": "/classifier-sets",
    "notify_template": "/notify-templates",
}


class _FA:
    def __init__(self, config, bearer: Optional[str] = None, transport=None):
        self.base = config.folder_actions_url.rstrip("/")
        self.timeout = config.folder_actions_timeout_s
        self._bearer = bearer
        # Unit seam: tests pass an httpx.MockTransport; production uses the default.
        self._transport = transport

    def _client(self):
        import httpx  # lazy
        headers = {"authorization": f"Bearer {self._bearer}"} if self._bearer else {}
        kw = {"transport": self._transport} if self._transport is not None else {}
        return httpx.Client(base_url=self.base, timeout=self.timeout, headers=headers, **kw)


class FolderActionsResources(_FA):
    """Create/reconcile a tenant-scoped resource (classifier set / notify template)."""

    def apply(self, *, tenant, namespace, rtype, name, body, managed_by) -> str:
        path = _RESOURCE_PATH.get(rtype)
        if path is None:
            raise ValueError(f"no resource handler for type {rtype!r}")
        full_name = f"{namespace}/{name}"
        hdr = {"x-tenant": tenant}
        with self._client() as c:
            if rtype == "classifier_set":
                return self._apply_classifier_set(c, hdr, full_name, body or {}, managed_by)
            return self._apply_notify_template(c, hdr, full_name, body or {}, managed_by)

    @staticmethod
    def _apply_classifier_set(c, hdr, full_name, body, managed_by) -> str:
        r = c.get("/classifier-sets", params={"managed_by": managed_by}, headers=hdr)
        r.raise_for_status()
        found = next((s for s in r.json() or []
                      if s.get("name") == full_name and s.get("managed_by") == managed_by),
                     None)
        if found is None:
            payload = {**body, "name": full_name, "managed_by": managed_by}
            r = c.post("/classifier-sets", json=payload, headers=hdr)
            r.raise_for_status()
            return str(r.json()["id"])

        set_id = str(found["id"])
        update = {k: v for k, v in body.items() if k != "managed_by"}
        update["name"] = full_name
        revision = found.get("revision")
        for attempt in (1, 2):
            payload = dict(update)
            if revision is not None:
                payload["revision"] = revision
            r = c.put(f"/classifier-sets/{set_id}", json=payload, headers=hdr)
            if r.status_code == 409 and attempt == 1:
                # Someone saved it since we read it: re-read once, then retry. A
                # second conflict is raised, not looped on.
                g = c.get(f"/classifier-sets/{set_id}", headers=hdr)
                g.raise_for_status()
                revision = g.json().get("revision")
                continue
            r.raise_for_status()
            break
        return str(r.json().get("id") or set_id)

    @staticmethod
    def _apply_notify_template(c, hdr, full_name, body, managed_by) -> str:
        # The list has no managed_by filter: match exact name and require the same
        # marker, so a same-named template someone else owns is never taken over.
        r = c.get("/notify-templates", headers=hdr)
        r.raise_for_status()
        found = next((t for t in r.json() or []
                      if t.get("name") == full_name and t.get("managed_by") == managed_by),
                     None)
        if found is None:
            payload = {**body, "name": full_name, "managed_by": managed_by}
            r = c.post("/notify-templates", json=payload, headers=hdr)
            r.raise_for_status()
            return str(r.json()["id"])
        update = {k: v for k, v in body.items() if k != "managed_by"}
        update["name"] = full_name
        tid = str(found["id"])
        r = c.put(f"/notify-templates/{tid}", json=update, headers=hdr)
        r.raise_for_status()
        return str(r.json().get("id") or tid)


class FolderActionsActions(_FA):
    """Create/reconcile a folder_actions binding on a folder."""

    def apply(self, *, folder_uid, ref, atype, on_events, mime_types, config, managed_by) -> str:
        payload = {
            "folder_uid": folder_uid, "action_type": atype, "on_events": on_events,
            "mime_types": mime_types, "config": config, "managed_by": managed_by,
        }
        with self._client() as c:
            r = c.post("/actions", json=payload)
            r.raise_for_status()
            data = r.json()
        bid = str(data.get("id") or data.get("binding_id") or "")
        # sorter routes are a sub-resource when the config carries them
        routes = (config or {}).get("routes")
        if bid and routes:
            with self._client() as c:
                c.put(f"/actions/{bid}/routes", json={"routes": routes}).raise_for_status()
        return bid
