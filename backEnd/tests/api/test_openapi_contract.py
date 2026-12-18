"""The OpenAPI contract (S1_SPEC sections 7 and 8, BUILD_PLAN 6.4).

1. ``docs/api/openapi.json`` is exactly what the app generates (fails when stale; fix with
   ``uv run python -m basis.api.openapi --write``).
2. The document states the error contract: every 4xx/5xx is ``application/problem+json``
   with the ``ProblemDetail`` schema, and ``Idempotency-Key`` is required on POST/DELETE.
3. Schemathesis generates requests for every operation of the committed document (valid
   and invalid data) and runs them against the real app with a real PostgreSQL database:
   no 5xx, every status and body conforms to the document, invalid data is rejected and
   valid data is not.

Schemathesis setup, and why:

* The app runs with a bearer token for a seeded user (registered as a Schemathesis auth
  provider, so its auth checks can also probe without it), a study at
  ``appraisal_review`` owned by that user, and rate limits out of the way. Generated
  ``study_id`` values are replaced by that study's id in valid-data cases (``DELETE`` gets
  a second study, since it archives), so the routes run past the 404; the random-id 404
  path is still exercised by invalid-data cases and the other API tests.
* Generated ``org_id`` values are replaced by the seeded user's firm (the user is its
  owner) in valid-data cases, so the firm administration routes run past the 404.
* ``Idempotency-Key`` is replaced by a fresh UUID in valid-data cases: the generator
  reuses short values across operations, and a reused key with a different body is
  (correctly) 422, which is not what the case is testing.
* ``cursor`` is dropped from valid-data cases: it is an opaque token the server issues;
  no schema can describe which strings decode, and an undecodable one is (correctly) 422.
  Cursor behavior is tested in ``test_studies.py``.
* ``corrections`` is emptied in valid-data cases (S2-C): a correction must name an
  existing row of the decided revision, of a type the decided stage accepts, which the
  schema cannot describe (existence is state; the type depends on ``stage``), so a
  generated correction is (correctly) 422. Correction targets are tested in
  ``test_decisions.py``.
* ``room_aliases`` is emptied in valid-data cases (v0.9): an alias map must not loop
  (``{"a": "b", "b": "a"}`` or ``{"a": "a"}``), a relation between keys and values that
  JSON Schema cannot express, so a generated map can be schema-valid and (correctly) 422.
  Loops, self-aliases and the accepted forms are tested in ``test_studies.py``.
* The ``main`` study is seeded with a complete intake (EVAL_REPORT 37: ``start`` refuses a
  study without one with 422 ``intake-required``, which Schemathesis's positive-data check
  does not accept for a well-formed request; the 422 is the route tests'), so a positive
  ``start`` answers 409 ``appraisal-required`` as before.
* ``intake`` is dropped from ``POST /studies`` bodies and the ``PUT .../intake`` body is
  replaced by one valid intake in valid-data cases: the intake's rules relate fields (a land
  method to its input, the use to the 80 % test), which JSON Schema cannot express, so a
  generated body is (correctly) 422. The rules are tested in ``test_studies.py`` and
  ``tests/unit/domain/test_intake.py``.
* ``PUT .../drafts/{stage}`` (gate drafts, docs/api/GATE_DRAFTS_AND_RESUME.md) gets the
  intake's treatment: ``If-Match`` dropped (a generated tag is rightly 412) and
  ``corrections`` emptied (a correction must name a row of the revision, as on the decision);
  the generated ``revision`` stays, since a wrong one is the documented 409 ``draft-stale``.
  The rules are tested in ``test_drafts.py``.
* ``If-Match`` is dropped from ``PUT .../report-answers`` and ``PUT /orgs/{id}/profile``,
  ``logo_png`` from the profile and ``prior_depreciation`` from the answers, as on the
  intake: a generated tag is rightly 412, a base64 string that is not a PNG or a money
  string that is not a number rightly 422 (``test_report_signing.py``).
* ``PUT .../renovations`` (EVAL_REPORT 102): ``If-Match`` dropped as above and the body replaced
  by a valid document (``{"projects": []}``): a project names the study's uploads and dates its
  intake must agree with, which the schema cannot say (``test_renovations.py``).
* ``PUT /me/signer`` (EVAL_REPORT 91): ``If-Match`` dropped as above, and a license number
  without its state (or a state without its number) cleared: the pair is a rule between two
  fields, which the schema cannot say, so the half is rightly 422 (``test_signer_details.py``).
* ``POST .../property/site-drafts`` (EVAL_REPORT 111): a box that does not run left to right
  and top to bottom by 4 pixels a side is replaced by a valid one, a rule between its fields
  the schema cannot say (``test_site_drafts_api.py`` covers the 422).
* The negative-data check is off for the two ``/activity`` operations: their repeatable
  ``event_type`` is negated into a number that a query string carries as a valid string,
  which the API rightly accepts (seen once in 64 runs; ``test_activity.py`` covers the
  parameters' rules).
* 413 counts as rejecting invalid data: a generated negative body can exceed the API's
  1 MiB limit (the profile's ``logo_png`` is any string in that mode), and the size
  middleware refuses it before validation (``test_errors.py`` covers the limit itself).
* The engine uses ``NullPool``: Schemathesis's ASGI client runs the app on its own event
  loop, and pooled asyncpg connections cannot move between loops.

Defects this test found when it was written (each fixed, with a targeted test): ``Allow``
on 405 listed only the first route's methods (``test_errors.py``); a rejection at revision
2**31 - 1 overflowed the INT bind parameter and answered 500 (``test_decisions.py``);
correction field-name rules were published as ``patternProperties``, which admits other
keys (``test_decisions.py``).

Found later, by one draw in a full run (2026-12-01, EVAL_REPORT 124): the reprice reason was
published as "no NUL" while the API refuses a blank one, so a generated reason of one
vertical tab was valid data answered with 422. The document now states the rule
(``NOT_BLANK_PATTERN``); ``test_reason_contract.py`` sends every such character, so the rule
no longer waits for a draw.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
import schemathesis
from apitest_support import FakeVerifier, Seed, api_settings, build_api_app, token_for
from dbtest_support import truncate_all
from fastapi import FastAPI
from hypothesis import HealthCheck
from hypothesis import settings as hypothesis_settings
from schemathesis.config._operations import OperationConfig
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from workflowtest_support import FakeWorkflowService

from basis.api.app import create_app
from basis.api.errors import PROBLEM_JSON
from basis.api.idempotency import ENFORCED_METHODS, IDEMPOTENCY_HEADER
from basis.api.openapi import IDEMPOTENCY_KEY_PATTERN, OPENAPI_PATH, render
from basis.config import Settings
from basis.db.engine import async_database_url
from basis.db.enums import Stage
from basis.db.repositories import StudyRepository
from basis.db.session import create_sessionmaker
from basis.domain.intake import StudyIntakeIn, with_location
from basis.storage import LocalStorage

COMMITTED = json.loads(Path(OPENAPI_PATH).read_text(encoding="utf-8"))
# Loaded from the running app's /openapi.json, which test_committed_document_is_current
# proves identical to the committed file.
LIVE_SCHEMA = schemathesis.pytest.from_fixture("contract_schema")
PROBLEM_REF = "#/components/schemas/ProblemDetail"
USER = "contract-user"


# --------------------------------------------------------------------------- the file


def test_committed_document_is_current(settings: Settings) -> None:
    generated = render(create_app(settings))
    committed = Path(OPENAPI_PATH).read_text(encoding="utf-8")
    assert committed == generated, (
        "docs/api/openapi.json is stale; run: uv run python -m basis.api.openapi --write"
    )


def operations() -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, methods in COMMITTED["paths"].items():
        for method, operation in methods.items():
            yield method.upper(), path, operation


# Its 503 is the health document itself, like /health's (docs/api/OPS_HEALTH.md section 2).
HEALTH_DOCUMENT_503 = {("GET", "/v1/ops/health")}
# The public site's demo form (docs/api/DEMO_REQUESTS.md): no token, so no 401, and no
# Idempotency-Key (a visitor has no user to scope keys by; the duplicate window stands in).
PUBLIC_WRITES = {("POST", "/v1/demo-requests")}


@pytest.mark.parametrize(("method", "path", "operation"), list(operations()))
def test_every_error_response_is_a_problem(
    method: str, path: str, operation: dict[str, Any]
) -> None:
    errors = {code: spec for code, spec in operation["responses"].items() if code[0] in "45"}
    if (method, path) in PUBLIC_WRITES:
        assert {"422", "429", "503"} <= set(errors), f"{method} {path}"
        assert "401" not in errors, f"{method} {path} needs no token"
    elif path.startswith("/v1/"):
        assert {"401", "422", "429", "503"} <= set(errors), f"{method} {path}"
    for code, spec in errors.items():
        if code == "503" and (method, path) in HEALTH_DOCUMENT_503:
            assert spec["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/OpsHealthOut"
            }
            continue
        assert spec["content"] == {PROBLEM_JSON: {"schema": {"$ref": PROBLEM_REF}}}, code
    assert "HTTPValidationError" not in json.dumps(operation)


@pytest.mark.parametrize(("method", "path", "operation"), list(operations()))
def test_idempotency_key_is_required_on_mutations(
    method: str, path: str, operation: dict[str, Any]
) -> None:
    headers = {p["name"]: p for p in operation.get("parameters", []) if p["in"] == "header"}
    if (method, path) in PUBLIC_WRITES:
        assert IDEMPOTENCY_HEADER not in headers
    elif method in ENFORCED_METHODS:
        key = headers[IDEMPOTENCY_HEADER]
        assert key["required"] is True
        assert key["schema"]["maxLength"] == 130  # 128 characters, or 128 in double quotes
        assert key["schema"]["pattern"] == IDEMPOTENCY_KEY_PATTERN
        assert {"400", "409"} <= set(operation["responses"])
    else:
        assert IDEMPOTENCY_HEADER not in headers


def test_problem_schema_has_the_rfc_9457_members() -> None:
    problem = COMMITTED["components"]["schemas"]["ProblemDetail"]
    assert {"type", "title", "status", "detail", "instance", "request_id", "errors"} <= set(
        problem["properties"]
    )
    assert set(problem["required"]) == {"title", "status"}


# --------------------------------------------------------------------------- fuzzing


@pytest.fixture(scope="module")
def contract_app(database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[FastAPI]:
    engine = create_async_engine(async_database_url(database_url), poolclass=NullPool)
    sessionmaker = create_sessionmaker(engine)

    async def prepare() -> dict[str, str]:
        await truncate_all(engine)
        seed = Seed(sessionmaker)
        user = await seed.user(USER)
        org = await seed.personal_org(USER)
        intake = with_location(
            StudyIntakeIn.model_validate(VALID_INTAKE), appraisal_state=None, appraisal_zip=None
        )
        async with sessionmaker() as session, session.begin():
            studies = StudyRepository(session)
            main = await studies.create(org, user.id, "Contract test", intake=intake)
            archivable = await studies.create(org, user.id, "Contract test (DELETE)")
        await seed.stage(main.id, Stage.APPRAISAL_REVIEW)
        return {"main": str(main.id), "archivable": str(archivable.id), "org": str(org)}

    study_ids = asyncio.run(prepare())
    app = build_api_app(
        # The property pictures and public records off, as this test was written for: on (the
        # default since EVAL_REPORT 194) their POSTs need a pin with a point and a worker this
        # app has none of, and answer 422 and 503 by design (tests/api/test_property_capture.py
        # and test_public_geo.py run them on, with fake starters).
        api_settings(database_url, property_capture=False, public_geo=False),
        sessionmaker,
        LocalStorage(tmp_path_factory.mktemp("contract-objects")),
        FakeVerifier(),
        # S2: an in-memory Temporal, so the workflow routes run instead of answering 503.
        FakeWorkflowService(),
    )
    app.state.contract_study_ids = study_ids
    try:
        yield app
    finally:
        asyncio.run(truncate_all(engine))
        asyncio.run(engine.dispose())


@pytest.fixture(scope="module")
def contract_schema(contract_app: FastAPI) -> Any:
    schema = schemathesis.openapi.from_asgi("/openapi.json", contract_app)

    class BearerToken:
        """Registered as the auth provider (not sent as a fixed header) so Schemathesis
        knows the credentials are valid and its auth checks can probe without them."""

        def get(self, case: Any, ctx: Any) -> str:
            return token_for(USER)

        def set(self, case: Any, data: str, ctx: Any) -> None:
            case.headers = {**(case.headers or {}), "Authorization": f"Bearer {data}"}

    schema.auth()(BearerToken)
    # A negative body may be generated far past the API's 1 MiB limit (a `logo_png` of
    # arbitrary text): the 413 the body-size middleware answers is a rejection too, which
    # Schemathesis's default list (400, 401, 403, 404, 405, 406, 409, 415, 422, 428, 429, 5xx)
    # does not include.
    rejection = schema.config.checks.negative_data_rejection
    rejection.expected_statuses = [*rejection.expected_statuses, "413"]
    # The activity routes take `event_type` as a repeatable string parameter (`list[str]`).
    # Schemathesis's negative data turns the array into a number, which a query string
    # cannot carry: it arrives as the string "1.0e-107", valid under the item schema, and the
    # API rightly answers 200. The guard for that case does not fire for array parameters,
    # so the negative-data check is off for these two operations; their parameter rules
    # (`since`/`until` as RFC 3339, `limit`, the cursor) are tested in test_activity.py.
    schema.config.operations.operations.append(
        OperationConfig.from_dict(
            {
                "include-path-regex": r"/activity$",
                "checks": {"negative_data_rejection": {"enabled": False}},
            }
        )
    )
    return schema


VALID_COST_INDEX: Final[dict[str, Any]] = {
    "series": "historical",
    "year": 2024,
    "region": "US",
    "value": "294.8",
    "as_of": "2024-07-01",
    "citation": "RSMeans data from Gordian, 2024 cost index page (July 2024 = 294.8)",
}

VALID_INTAKE: Final[dict[str, Any]] = {
    "purchase_price": "650000.00",
    "acquisition_costs": [{"category": "recording_fees", "amount": "180.00"}],
    "land_method": "appraisal_site_value",
    "appraisal_site_value": "90000.00",
    "property_use": "nonresidential",
    "transient_lodging": True,
    "placed_in_service_date": "2025-05-01",
    "state": "NY",
}


def prepare_case(case: Any, study_ids: dict[str, str]) -> None:
    if case.meta is None or not case.meta.generation.mode.is_positive:
        return
    if case.path_parameters and "study_id" in case.path_parameters:
        # DELETE archives; it gets its own study so the others keep accepting writes.
        which = "archivable" if case.method.upper() == "DELETE" else "main"
        case.path_parameters["study_id"] = study_ids[which]
    if case.path_parameters and "org_id" in case.path_parameters:
        case.path_parameters["org_id"] = study_ids["org"]
    if case.headers and IDEMPOTENCY_HEADER in case.headers:
        case.headers[IDEMPOTENCY_HEADER] = str(uuid.uuid4())
    if case.query and "cursor" in case.query:
        del case.query["cursor"]
    if isinstance(case.body, dict) and case.body.get("corrections"):
        case.body["corrections"] = []
    if isinstance(case.body, dict) and case.body.get("room_aliases"):
        case.body["room_aliases"] = {}
    if isinstance(case.body, dict) and "intake" in case.body:
        case.body["intake"] = None
    if case.path.endswith("/intake") and case.method.upper() == "PUT":
        case.body = dict(VALID_INTAKE)
        # A generated If-Match is any string: one that is not the current ETag is rightly
        # 412 (tests/api/test_studies.py covers the precondition).
        if case.headers:
            case.headers.pop("If-Match", None)
    if case.path.endswith("/drafts/{stage}") and case.method.upper() in ("PUT", "DELETE"):
        # The draft's If-Match as on the intake (tests/api/test_drafts.py covers it); its
        # corrections name rows of the revision, as a decision's do.
        if case.headers:
            case.headers.pop("If-Match", None)
    if case.method.upper() == "PUT" and (
        case.path.endswith("/report-answers") or case.path.endswith("/profile")
    ):
        # The report's inputs (docs/api/REPORT.md): If-Match as on the intake; a logo must be
        # a PNG, and a money amount's string form a number, which the schema cannot say
        # (tests/api/test_report_signing.py and the intake's tests cover them).
        if case.headers:
            case.headers.pop("If-Match", None)
        if isinstance(case.body, dict):
            case.body.pop("logo_png", None)
            if "photographs" in case.body:
                case.body["prior_depreciation"] = None
    if case.path.endswith("/me/signer") and case.method.upper() == "PUT":
        # The signer's details (docs/api/SIGNERS.md): If-Match as on the intake; a license
        # number comes with its state and only with it, a relation between two fields the
        # schema cannot say (tests/api/test_signer_details.py covers it).
        if case.headers:
            case.headers.pop("If-Match", None)
        if isinstance(case.body, dict) and (case.body.get("license_number") is None) != (
            case.body.get("license_state") is None
        ):
            case.body["license_number"] = case.body["license_state"] = None
    if case.path.endswith("/property/pin") and case.method.upper() == "PUT":
        # The property pin (docs/api/PROPERTY_CAPTURE.md): If-Match as on the intake; a
        # generated tag is rightly 412 (tests/api/test_property_capture.py covers it). lat and
        # lon come together or not at all, a relation between two fields the schema cannot say
        # (the same test covers the refusal).
        if case.headers:
            case.headers.pop("If-Match", None)
        # The pin's cross-field rules (a point or an address; lat with lon; a confirmation
        # needs a point): a generated body that breaks one is replaced by a valid pin.
        if isinstance(case.body, dict):
            lat, lon = case.body.get("lat"), case.body.get("lon")
            if (
                (lat is None) != (lon is None)
                or (case.body.get("address") is None and lat is None)
                or (case.body.get("confirmed") and lat is None)
            ):
                case.body = {"address": "1 Main St", "lat": 41.61, "lon": -93.60}
    if case.path.endswith("/renovations") and case.method.upper() == "PUT":
        # The renovation projects (docs/api/RENOVATIONS.md): If-Match as on the intake; a
        # project names uploads of the study and dates the study's intake must agree with
        # (the schema's own example contradicts this study's intake), which the schema cannot
        # say, so a generated project is rightly 422; one valid document, like the intake's
        # (tests/api/test_renovations.py and tests/unit/domain/test_renovations.py cover them).
        if case.headers:
            case.headers.pop("If-Match", None)
        case.body = {"projects": []}
    if case.path.endswith("/assets/reprice") and case.method.upper() == "POST":
        # "At least one member" of the square-foot model is not in the schema.
        if isinstance(case.body, dict) and case.body.get("structure_model") is not None:
            case.body["structure_model"] = {"model_class": "average"}
    if case.path.endswith("/property/site-drafts") and case.method.upper() == "POST":
        # Draft it (docs/api/MEASURE_DRAFTS.md): the box runs left to right and top to bottom,
        # at least 4 pixels a side, a relation between its fields the schema cannot say, so a
        # generated box that breaks it is rightly 422; a valid box instead
        # (tests/api/test_site_drafts_api.py covers the refusal).
        box = case.body.get("box") if isinstance(case.body, dict) else None
        if isinstance(box, dict) and not (
            box.get("x2", 0) - box.get("x1", 0) >= 4 and box.get("y2", 0) - box.get("y1", 0) >= 4
        ):
            case.body["box"] = {"x1": 1, "y1": 1, "x2": 50, "y2": 50}
    if case.path.endswith("/cost-indices") and case.method.upper() == "POST":
        # Cross-field rules (a historical value is national, as_of in the year, a city row
        # names its city, the value above zero) are not in the schema; a valid body, like
        # the intake's.
        case.body = dict(VALID_COST_INDEX)


@pytest.mark.integration
@pytest.mark.slow
# One test for every operation (40 examples each): its run time grows with the API. With
# the v0.9 routes (retry, fields, rooms, assets) it no longer fits the suite's 120 s; with
# the gate drafts, upload-url and restart operations (59 in all) it takes 254 s alone and
# timed out at 300 s on a loaded machine (2026-11-01).
@pytest.mark.timeout(600)
@LIVE_SCHEMA.parametrize()
@hypothesis_settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
def test_api_conforms_to_its_openapi_document(case: Any, contract_app: FastAPI) -> None:
    prepare_case(case, contract_app.state.contract_study_ids)
    case.call_and_validate()
