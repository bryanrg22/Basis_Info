"""Tenant isolation across every scoped route (OWASP API Security Top 10, API1: broken
object-level authorization).

Two firms, each with an owner, a study and its outputs. ``mallory`` owns a firm of her own
and asks for ``alice``'s resources:

* every operation of the OpenAPI document whose path names a study, a firm or an
  invitation (``{study_id}``, ``{org_id}``, ``{invitation_id}``) answers 404 to a member of
  another firm, with a body identical to the one for an id that does not exist, so ids
  cannot be probed. The walk reads the document, and :data:`BODIES` must name every such
  operation: a new scoped route fails this test until it is listed (with a valid body, so a
  422 cannot stand in for the missing check);
* a member's own study or firm in the path does not reach another firm's rows named by
  the second id (a document, a photo, an object, a member, an invitation): 404, and a
  filter by another study's asset returns nothing;
* the platform operator routes (``/v1/ops/``) cross firms by design (Basis support,
  docs/api/OPS_DOCUMENTS.md), so they are outside the 404 walk: every firm member, the study's
  owner included, gets the same 403 for an existing and a missing id, so ids cannot be probed
  there either.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Final

import httpx
import pytest
from apitest_support import (
    BASE_URL,
    COMPLETE_INTAKE,
    Api,
    FakeVerifier,
    Seed,
    api_settings,
    bearer,
    build_api_app,
    fill_path,
    new_key,
    operations,
)
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from workflowtest_support import FakeWorkflowService

from basis.api.idempotency import IDEMPOTENCY_HEADER
from basis.db.enums import Stage
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

UPLOAD: Final = {
    "filename": "a.pdf",
    "content_type": "application/pdf",
    "bytes": 3,
    "sha256": "a" * 64,
    "kind": "appraisal",
}
# Every scoped operation and a body that passes validation (None: no body).
BODIES: Final[dict[str, Any]] = {
    "GET /v1/studies/{study_id}": None,
    "DELETE /v1/studies/{study_id}": None,
    "POST /v1/studies/{study_id}/unarchive": None,
    "POST /v1/studies/{study_id}/documents": UPLOAD,
    "POST /v1/studies/{study_id}/documents/{document_id}/complete": None,
    "POST /v1/studies/{study_id}/documents/{document_id}/upload-url": None,
    "GET /v1/studies/{study_id}/documents/{document_id}/content": None,
    "GET /v1/studies/{study_id}/documents/{document_id}/pdf": None,
    "GET /v1/studies/{study_id}/documents/{document_id}/image": None,
    "GET /v1/studies/{study_id}/extraction": None,
    "POST /v1/studies/{study_id}/decisions": {
        "stage": "appraisal_review",
        "revision": 1,
        "decision": "approve",
    },
    # Gate drafts (docs/api/GATE_DRAFTS_AND_RESUME.md): ``{stage}`` is a review stage (FIXED).
    "GET /v1/studies/{study_id}/drafts/{stage}": None,
    "PUT /v1/studies/{study_id}/drafts/{stage}": {"revision": 1, "comment": "x", "corrections": []},
    "DELETE /v1/studies/{study_id}/drafts/{stage}": None,
    "GET /v1/studies/{study_id}/evidence": None,
    "GET /v1/studies/{study_id}/photos/{document_id}/objects": None,
    "POST /v1/studies/{study_id}/photos/{document_id}/objects": {
        "kind": "point",
        "label": "window",
        "point": {"x": 0.5, "y": 0.5},
    },
    "DELETE /v1/studies/{study_id}/photos/{document_id}/objects/{object_id}": None,
    "PATCH /v1/studies/{study_id}/photos/{document_id}/objects/{object_id}": {
        "counted": False,
        "reason": "x",
    },
    "POST /v1/studies/{study_id}/start": None,
    "GET /v1/studies/{study_id}/workflow": None,
    "POST /v1/studies/{study_id}/cancel": None,
    "POST /v1/studies/{study_id}/retry": None,
    "POST /v1/studies/{study_id}/restart": None,
    "GET /v1/studies/{study_id}/fields": None,
    "GET /v1/studies/{study_id}/rooms": None,
    "GET /v1/studies/{study_id}/assets": None,
    "PUT /v1/studies/{study_id}/intake": COMPLETE_INTAKE,
    "GET /v1/studies/{study_id}/intake": None,
    "GET /v1/studies/{study_id}/property": None,
    "PUT /v1/studies/{study_id}/property/pin": {
        "address": "1 Main St",
        "lat": 41.61,
        "lon": -93.60,
    },
    # public geographic sources (tests/api/test_public_geo.py, docs/api/PUBLIC_GEO.md)
    "GET /v1/studies/{study_id}/property/public": None,
    "POST /v1/studies/{study_id}/property/public": None,
    "POST /v1/studies/{study_id}/property/site-drafts": {
        "asset_id": "00000000-0000-4000-8000-000000000001",
        "view": {"kind": "capture", "id": "00000000-0000-4000-8000-000000000002"},
        "box": {"x1": 1, "y1": 1, "x2": 50, "y2": 50},
        "family": "driveway",
    },
    "GET /v1/studies/{study_id}/property/public/views/{view_id}/image": None,
    "POST /v1/studies/{study_id}/property/captures": None,
    "GET /v1/studies/{study_id}/property/captures": None,
    "GET /v1/studies/{study_id}/property/captures/{capture_id}": None,
    "GET /v1/studies/{study_id}/property/views/{view_id}/image": None,
    "GET /v1/studies/{study_id}/property/street-views": None,
    "POST /v1/studies/{study_id}/property/street-views": {
        "pano_id": "tu510ie_z4ptBZYo2BGEJg",
        "heading_deg": 90,
        "pitch_deg": 0,
        "zoom": 1,
    },
    "DELETE /v1/studies/{study_id}/property/street-views/{view_id}": None,
    "GET /v1/studies/{study_id}/result": None,
    "GET /v1/studies/{study_id}/report": None,
    "GET /v1/studies/{study_id}/report/state": None,
    "GET /v1/studies/{study_id}/report/preview": None,
    "POST /v1/studies/{study_id}/report/sign": {
        "revision": 1,
        "reviewed_sha256": "0" * 64,
        "engineer": {"name": "A. Engineer", "credentials": "PE"},
        "attest": True,
    },
    "GET /v1/studies/{study_id}/report-answers": None,
    "PUT /v1/studies/{study_id}/report-answers": {
        "taxpayer_name": "T. Payer",
        "photographs": "engineer_site_visit",
        "photographed_by": "A. Engineer",
        "photographed_on": "2025-05-01",
    },
    "GET /v1/studies/{study_id}/renovations": None,
    "PUT /v1/studies/{study_id}/renovations": {"projects": []},
    "GET /v1/studies/{study_id}/spend": None,
    "GET /v1/studies/{study_id}/calls": None,
    "GET /v1/studies/{study_id}/timeline": None,
    "GET /v1/studies/{study_id}/timeline/steps": None,
    "GET /v1/studies/{study_id}/audit": None,
    "POST /v1/studies/{study_id}/reopen": {"stage": "rooms_review"},
    "GET /v1/studies/{study_id}/revisions": None,
    "GET /v1/studies/{study_id}/revisions/{from_revision}/diff/{to_revision}": None,
    "POST /v1/studies/{study_id}/revisions/{revision}/restore": None,
    "GET /v1/studies/{study_id}/assets/reprice": None,
    "POST /v1/studies/{study_id}/assets/reprice": {
        "revision": 1,
        "fingerprint": "0" * 64,
        "reason": "cross-firm probe",
    },
    "GET /v1/orgs/{org_id}/profile": None,
    "PATCH /v1/orgs/{org_id}": {"name": "Other Firm"},
    "PUT /v1/orgs/{org_id}/profile": {"name": "Other Firm"},
    "GET /v1/orgs/{org_id}/members": None,
    "GET /v1/orgs/{org_id}/activity": None,
    "GET /v1/orgs/{org_id}/retention": None,
    "PUT /v1/orgs/{org_id}/retention": {"retention_days": 30},
    "POST /v1/orgs/{org_id}/members/{user_id}/role": {"role": "engineer"},
    "DELETE /v1/orgs/{org_id}/members/{user_id}": None,
    "GET /v1/orgs/{org_id}/invitations": None,
    "POST /v1/orgs/{org_id}/invitations": {"email": "probe@example.test", "role": "engineer"},
    "DELETE /v1/orgs/{org_id}/invitations/{invitation_id}": None,
    "POST /v1/invitations/{invitation_id}/accept": None,
    "POST /v1/invitations/{invitation_id}/decline": None,
}
SCOPE_PARAMS: Final = ("{study_id}", "{org_id}", "{invitation_id}")
# Path parameters that are not ids: a random UUID would be a 422 before the access check.
# Path values that are not ids: the drafts' stage and the revision numbers of the revision
# routes (docs/api/REVISIONS.md), which a random UUID would make 422 instead of the 404.
FIXED: Final = {
    "stage": "appraisal_review",
    "revision": "1",
    "from_revision": "1",
    "to_revision": "1",
}


@dataclass(frozen=True, slots=True)
class Firm:
    """One firm's owner and the ids of what they own."""

    uid: str
    ids: dict[str, str]  # path parameter name -> id


# Platform operator routes cross firms by design (support opens a firm's files,
# docs/api/OPS_DOCUMENTS.md): a firm member, owner included, is refused by the operator check
# before any id is read, with the same 403 for an existing and a missing id
# (test_operator_routes_refuse_every_firm_member_the_same_way).
OPERATOR_PREFIX: Final = "/v1/ops/"


def scoped_operations(app: FastAPI, *, operator: bool = False) -> list[tuple[str, str]]:
    return [
        (method, template)
        for method, template in operations(app)
        if any(param in template for param in SCOPE_PARAMS)
        and template.startswith(OPERATOR_PREFIX) is operator
    ]


async def firm_of(api: Api, seed: Seed, uid: str) -> Firm:
    study = await api.create_study(uid, f"{uid}'s property")
    await seed.stage(study["id"], Stage.APPRAISAL_REVIEW)
    outputs = await seed.outputs(study["id"])
    org_id = study["org_id"]
    invitation = await api.post(
        uid,
        f"/v1/orgs/{org_id}/invitations",
        {"email": f"{uid}-guest@example.test", "role": "viewer"},
    )
    assert invitation.status_code == 201, invitation.text
    me = await api.get(uid, "/v1/me")
    return Firm(
        uid,
        {
            "study_id": study["id"],
            "org_id": org_id,
            "document_id": outputs["photo"],
            "object_id": str(uuid.uuid4()),
            "user_id": me.json()["user"]["id"],
            "invitation_id": invitation.json()["id"],
            "asset_id": outputs["asset"],
        },
    )


@pytest.fixture
def api_app(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> FastAPI:
    """The conftest app plus a workflow service, so the workflow routes reach their access
    check instead of answering 503 ``temporal-not-configured`` first."""
    return build_api_app(
        api_settings(database_url), sessionmaker, storage, verifier, FakeWorkflowService()
    )


@pytest.fixture
async def http(api_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=api_app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        yield client


@pytest.fixture
async def alice(api: Api, seed: Seed) -> Firm:
    return await firm_of(api, seed, "alice")


@pytest.fixture
async def mallory(api: Api, seed: Seed) -> Firm:
    return await firm_of(api, seed, "mallory")


async def send(
    http: httpx.AsyncClient, uid: str, method: str, path: str, body: Any
) -> httpx.Response:
    headers = {**bearer(uid), IDEMPOTENCY_HEADER: new_key()}
    return await http.request(method, path, json=body, headers=headers)


def comparable(response: httpx.Response) -> dict[str, Any]:
    problem = response.json()
    problem.pop("request_id", None)
    problem.pop("instance", None)
    return dict(problem)


async def test_every_scoped_operation_is_listed_with_a_body(api_app: FastAPI) -> None:
    documented = {f"{m} {t}" for m, t in scoped_operations(api_app)}
    assert documented == set(BODIES), {
        "undocumented in BODIES": sorted(documented - set(BODIES)),
        "not in the OpenAPI document": sorted(set(BODIES) - documented),
    }


async def test_another_firms_ids_are_404_exactly_like_missing_ones(
    api_app: FastAPI, http: httpx.AsyncClient, alice: Firm, mallory: Firm
) -> None:
    for method, template in scoped_operations(api_app):
        body = BODIES[f"{method} {template}"]
        hidden = await send(
            http, mallory.uid, method, fill_path(template, {**FIXED, **alice.ids}), body
        )
        missing = await send(http, mallory.uid, method, fill_path(template, FIXED), body)
        assert hidden.status_code == 404, (method, template, hidden.text)
        assert missing.status_code == 404, (method, template, missing.text)
        assert comparable(hidden) == comparable(missing), (method, template)


async def test_operator_routes_refuse_every_firm_member_the_same_way(
    api_app: FastAPI, http: httpx.AsyncClient, alice: Firm, mallory: Firm
) -> None:
    operator_routes = scoped_operations(api_app, operator=True)
    assert operator_routes  # the support routes exist and are checked here
    for method, template in operator_routes:
        for uid in (mallory.uid, alice.uid):  # another firm's owner, and the study's own owner
            hidden = await send(
                http, uid, method, fill_path(template, {**FIXED, **alice.ids}), None
            )
            missing = await send(http, uid, method, fill_path(template, FIXED), None)
            assert hidden.status_code == missing.status_code == 403, (method, template, uid)
            assert comparable(hidden) == comparable(missing), (method, template, uid)


async def test_own_scope_does_not_reach_another_firms_rows(
    http: httpx.AsyncClient, alice: Firm, mallory: Firm
) -> None:
    """Mallory's own study or firm in the path, Alice's ids after it."""
    mine = {**alice.ids, "study_id": mallory.ids["study_id"], "org_id": mallory.ids["org_id"]}
    for method, template in (
        ("POST", "/v1/studies/{study_id}/documents/{document_id}/complete"),
        ("POST", "/v1/studies/{study_id}/documents/{document_id}/upload-url"),
        ("GET", "/v1/studies/{study_id}/documents/{document_id}/content"),
        ("GET", "/v1/studies/{study_id}/documents/{document_id}/pdf"),
        ("GET", "/v1/studies/{study_id}/documents/{document_id}/image"),
        ("GET", "/v1/studies/{study_id}/photos/{document_id}/objects"),
        ("POST", "/v1/studies/{study_id}/photos/{document_id}/objects"),
        ("DELETE", "/v1/studies/{study_id}/photos/{document_id}/objects/{object_id}"),
        ("PATCH", "/v1/studies/{study_id}/photos/{document_id}/objects/{object_id}"),
        ("POST", "/v1/orgs/{org_id}/members/{user_id}/role"),
        ("DELETE", "/v1/orgs/{org_id}/members/{user_id}"),
        ("DELETE", "/v1/orgs/{org_id}/invitations/{invitation_id}"),
    ):
        body = BODIES[f"{method} {template}"]
        response = await send(http, mallory.uid, method, fill_path(template, mine), body)
        assert response.status_code == 404, (method, template, response.text)
    # A filter by another study's asset: nothing, not that asset.
    evidence = await http.get(
        f"/v1/studies/{mallory.ids['study_id']}/evidence",
        params={"asset_id": alice.ids["asset_id"]},
        headers=bearer(mallory.uid),
    )
    assert evidence.status_code == 200, evidence.text
    assert evidence.json()["items"] == []
    # And Alice still sees her own study and firm.
    assert (
        await http.get(f"/v1/studies/{alice.ids['study_id']}", headers=bearer("alice"))
    ).status_code == 200
    members = await http.get(f"/v1/orgs/{alice.ids['org_id']}/members", headers=bearer("alice"))
    assert [m["user_id"] for m in members.json()["items"]] == [alice.ids["user_id"]]
