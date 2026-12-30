# Copyright (C) 2026 James Hickman
# AGPL-3.0-or-later — see package header.
"""FolderActionsResources against an in-memory folder_actions over httpx.MockTransport.

Pins the F2 fix (PLAN_security_and_function_gaps.md): a provisioned classifier set
carries the blueprint's classifiers, and re-provisioning updates the same set in
place (same id, no second POST) instead of minting a duplicate. A stale revision
gets one re-read and one retry, then fails loudly. Notify templates — whose POST
is a plain insert — are found again by exact name + managed_by and updated."""
import json
from types import SimpleNamespace

import httpx
import pytest

from provisioning_service.orchestrators import FolderActionsResources

MARKER = "acme-crm"


class FakeFolderActions:
    """Just enough of folder_actions' /classifier-sets and /notify-templates."""

    def __init__(self):
        self.sets: dict[str, dict] = {}
        self.templates: dict[str, dict] = {}
        self.requests: list[tuple[str, str, dict]] = []
        self.params: list[tuple[str, str, dict]] = []
        self._n = 0
        # Number of upcoming classifier-set PUTs to answer 409 (someone else saved).
        self.conflicts = 0

    def _id(self, prefix):
        self._n += 1
        return f"{prefix}-{self._n}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        path, method = request.url.path, request.method
        self.requests.append((method, path, body))
        self.params.append((method, path, dict(request.url.params)))
        assert request.headers.get("x-tenant") == "t1"
        if path == "/classifier-sets" and method == "GET":
            want = request.url.params.get("managed_by")
            rows = [{k: s[k] for k in ("id", "name", "managed_by", "revision")}
                    for s in self.sets.values()
                    if want is None or s["managed_by"] == want]
            return httpx.Response(200, json=rows)
        if path == "/classifier-sets" and method == "POST":
            sid = self._id("set")
            self.sets[sid] = {"id": sid, "name": body["name"],
                              "managed_by": body.get("managed_by"),
                              "classifiers": body.get("classifiers") or [], "revision": 1}
            return httpx.Response(200, json={"id": sid, "name": body["name"],
                                             "managed_by": body.get("managed_by"),
                                             "revision": 1})
        if path.startswith("/classifier-sets/"):
            sid = path.rsplit("/", 1)[1]
            s = self.sets.get(sid)
            if s is None:
                return httpx.Response(404, json={"detail": "Classifier set not found"})
            if method == "GET":
                return httpx.Response(200, json=dict(s))
            if method == "PUT":
                if self.conflicts:
                    self.conflicts -= 1
                    s["revision"] += 1          # another writer got there first
                if "revision" in body and body["revision"] != s["revision"]:
                    return httpx.Response(409, json={"detail": {
                        "code": "revision_conflict", "current_revision": s["revision"]}})
                s["name"] = body.get("name", s["name"])
                if body.get("classifiers") is not None:
                    s["classifiers"] = body["classifiers"]
                s["revision"] += 1
                return httpx.Response(200, json=dict(s))
        if path == "/notify-templates" and method == "GET":
            return httpx.Response(200, json=[
                {k: t[k] for k in ("id", "name", "subject", "managed_by")}
                for t in self.templates.values()])
        if path == "/notify-templates" and method == "POST":
            tid = self._id("tpl")
            self.templates[tid] = {"id": tid, "name": body["name"],
                                   "subject": body.get("subject", ""),
                                   "body_text": body.get("body_text", ""),
                                   "body_html": body.get("body_html", ""),
                                   "managed_by": body.get("managed_by")}
            return httpx.Response(200, json=dict(self.templates[tid]))
        if path.startswith("/notify-templates/") and method == "PUT":
            tid = path.rsplit("/", 1)[1]
            t = self.templates.get(tid)
            if t is None:
                return httpx.Response(404, json={"detail": "not found"})
            t.update({k: v for k, v in body.items()
                      if k in ("name", "subject", "body_text", "body_html")})
            return httpx.Response(200, json=dict(t))
        return httpx.Response(404, json={"detail": f"unhandled {method} {path}"})

    def count(self, method, path):
        return sum(1 for m, p, _ in self.requests if m == method and p == path)


CLASSIFIERS = [{"name": "Invoices", "terms": [{"term": "invoice", "distance": 0,
                                                "weight": 1.0}]}]


@pytest.fixture
def fa():
    return FakeFolderActions()


@pytest.fixture
def resources(fa):
    cfg = SimpleNamespace(folder_actions_url="http://fa.test", folder_actions_timeout_s=5)
    return FolderActionsResources(cfg, transport=httpx.MockTransport(fa.handler))


def _apply_set(resources, classifiers=CLASSIFIERS, name="P1-mfg"):
    return resources.apply(tenant="t1", namespace="acme", rtype="classifier_set",
                           name=name, body={"classifiers": classifiers},
                           managed_by=MARKER)


def test_first_provision_creates_the_set_with_its_classifiers(fa, resources):
    sid = _apply_set(resources)
    assert fa.count("POST", "/classifier-sets") == 1
    _, _, posted = [r for r in fa.requests if r[0] == "POST"][0]
    assert posted["name"] == "acme/P1-mfg"
    assert posted["managed_by"] == MARKER
    assert posted["classifiers"] == CLASSIFIERS
    assert fa.sets[sid]["classifiers"] == CLASSIFIERS


def test_lookup_filters_by_managed_by(fa, resources):
    _apply_set(resources)
    gets = [p for m, path, p in fa.params if m == "GET" and path == "/classifier-sets"]
    assert gets, "looks the set up before creating"
    # The name promises a FILTER: the lookup must ask for this marker's sets
    # only (it used to assert merely that some GET happened).
    assert all(p.get("managed_by") == MARKER for p in gets), gets


def test_second_provision_updates_in_place(fa, resources):
    sid = _apply_set(resources)
    changed = [{"name": "Invoices", "terms": [{"term": "inv*", "distance": 1,
                                               "weight": 2.0}]}]
    again = _apply_set(resources, classifiers=changed)
    assert again == sid                       # stable id across re-provisioning
    assert fa.count("POST", "/classifier-sets") == 1   # no duplicate
    assert len(fa.sets) == 1
    puts = [b for m, p, b in fa.requests if m == "PUT"]
    assert puts[-1]["revision"] == 1          # sent the revision it read
    assert puts[-1]["name"] == "acme/P1-mfg"
    assert puts[-1]["classifiers"] == changed
    assert fa.sets[sid]["classifiers"] == changed


def test_other_marker_or_other_name_is_not_reused(fa, resources):
    fa.sets["set-x"] = {"id": "set-x", "name": "acme/P1-mfg", "managed_by": "someone-else",
                        "classifiers": [], "revision": 4}
    fa.sets["set-y"] = {"id": "set-y", "name": "acme/OTHER", "managed_by": MARKER,
                        "classifiers": [], "revision": 1}
    sid = _apply_set(resources)
    assert sid not in ("set-x", "set-y")
    assert fa.count("PUT", "/classifier-sets/set-x") == 0
    assert fa.count("PUT", "/classifier-sets/set-y") == 0


def test_stale_revision_rereads_once_and_retries(fa, resources):
    sid = _apply_set(resources)
    fa.conflicts = 1
    assert _apply_set(resources) == sid
    assert fa.count("PUT", f"/classifier-sets/{sid}") == 2
    assert fa.count("GET", f"/classifier-sets/{sid}") == 1      # the one re-read
    assert fa.sets[sid]["classifiers"] == CLASSIFIERS


def test_stale_revision_twice_is_an_error(fa, resources):
    sid = _apply_set(resources)
    fa.conflicts = 2
    with pytest.raises(httpx.HTTPStatusError) as ei:
        _apply_set(resources)
    assert ei.value.response.status_code == 409
    assert fa.count("PUT", f"/classifier-sets/{sid}") == 2      # no third attempt


def _apply_tpl(resources, subject="New file"):
    return resources.apply(tenant="t1", namespace="acme", rtype="notify_template",
                           name="arrivals", body={"subject": subject, "body_text": "{name}"},
                           managed_by=MARKER)


def test_notify_template_is_idempotent(fa, resources):
    tid = _apply_tpl(resources)
    again = _apply_tpl(resources, subject="New file arrived")
    assert again == tid
    assert fa.count("POST", "/notify-templates") == 1
    assert len(fa.templates) == 1
    assert fa.templates[tid]["subject"] == "New file arrived"
    assert fa.templates[tid]["name"] == "acme/arrivals"
    assert fa.templates[tid]["managed_by"] == MARKER


def test_notify_template_not_hijacked_from_another_owner(fa, resources):
    fa.templates["tpl-x"] = {"id": "tpl-x", "name": "acme/arrivals", "subject": "theirs",
                             "body_text": "", "body_html": "", "managed_by": None}
    tid = _apply_tpl(resources)
    assert tid != "tpl-x"
    assert fa.templates["tpl-x"]["subject"] == "theirs"
