"""The error-code catalogue: what every code means, where it occurs, and what to do.

One :class:`Entry` per code of :class:`basis.errors.codes.E`. The document
``docs/ERROR_CODES.md`` is rendered from this module (``python -m basis.errors.catalogue
--write``; a test fails while it is stale, like ``docs/api/openapi.json``) so the tables and
the code can never disagree.

``kind``:

* ``refusal``: the API refused a request (a 4xx problem response carries the code as its
  ``code`` member next to RFC 9457's ``type``);
* ``error``: a step of the workflow failed (the code is inside the activity's error message,
  ``... [BASIS-...]``, so it is in ``activity_results.error``, in the study's ``failure`` /
  ``failure_reason`` and ``failure_code``, in the ``study_events`` row and in the logs);
* ``flag``: a check that did not fail anything but put a row in front of the engineer (the
  ``review_reasons`` of an asset or extraction, a photo's or room's ``needs_review``);
  ``signal`` is the string stored on the row, and :func:`code_for_reason` maps it back;
* ``outcome``: a recorded, non-error state worth knowing (a skipped localization).

``retry``: ``no`` (the input or configuration must change first), ``automatic`` (Temporal
retries it; nothing to do unless it keeps failing), ``after fix`` (``POST
/v1/studies/{id}/retry`` once the cause is fixed), ``yes`` (repeat the request).

Numbering follows SQLSTATE's rule (a class, then a member; numbers are never reused) and the
format of Stripe's error-code table (one row per identifier with meaning and next step) and
Google's AIP-193 ``ErrorInfo`` (a stable identifier beside the human text). Standard library
only, like :mod:`basis.errors.codes`.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from basis.errors.codes import CODE_PATTERN, E, all_codes

Kind = Literal["refusal", "error", "flag", "outcome"]
Retry = Literal["no", "automatic", "after fix", "yes"]

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
DOCUMENT_PATH: Final = REPO_ROOT / "docs" / "ERROR_CODES.md"

AREA_TITLES: Final[dict[str, str]] = {
    "API": "API: request plumbing (authentication, idempotency, limits, dependencies)",
    "FIRM": "Firms and membership",
    "UPLOAD": "Uploads and documents",
    "STUDY": "Study lifecycle (start, decisions, retry, outputs)",
    "OBJECT": "Photo objects (an engineer's selections)",
    "WF": "Workflow and Temporal",
    "PROVIDER": "Model providers, Azure Document Intelligence, SAM 3",
    "BUDGET": "The study's spend budget",
    "INGEST": "ingest_appraisal",
    "EXTRACT": "extract_fields",
    "PHOTO": "analyze_photo",
    "LOCALIZE": "localize_photo",
    "ROOMS": "reconcile_rooms",
    "CORRECT": "Corrections (apply_corrections and the shared checks)",
    "ASSETS": "process_assets",
    "EXPORT": "export_report",
    "CHECK": "Checks that flag a row for review",
    "COST": "The cost index store: the missing-year rule, conversions, acquisition",
    "REPORT": "The study report and the preparer's schedule (basis.report)",
    "INF": "Infrastructure: worker start-up and the outbox relay",
    "RETENTION": "Client-data retention: the purge job (basis.retention)",
    "ALERT": "Operator alerts: a failed study, a stale heartbeat (basis.notify)",
    "CLIENT": "Browser error capture: `POST /v1/client-errors` (docs/api/CLIENT_ERRORS.md)",
    "DEMO": "Demo requests from the public site: `POST /v1/demo-requests` "
    "(docs/api/DEMO_REQUESTS.md)",
    "CAPTURE": "Property pictures: the capture worker and `/v1/studies/{id}/property` "
    "(docs/api/PROPERTY_CAPTURE.md)",
    "GEO": "Public geographic sources: the geo worker and `/v1/studies/{id}/property/public` "
    "(docs/api/PUBLIC_GEO.md)",
    "SITE": "AI-drafted site-item outlines on a top-down view (basis.vision.site_items, "
    "EVAL_REPORT 106; off by default, not wired into the pipeline)",
    "MEASURE": "AI-drafted measurements: the drafts in the priced path (the lidar shell, room "
    "photos, the verify rule; EVAL_REPORT 110) and the measure tool's routes (`POST "
    "/v1/studies/{id}/property/site-drafts`; EVAL_REPORT 111); docs/api/MEASURE_DRAFTS.md",
    "PICTURE": "Step pictures: a picture of every measuring step kept with the study "
    "(basis.pictures, EVAL_REPORT 170; docs/api/STUDY_TRACE.md section 12)",
    "AERIAL": "The outside read from the aerial 3D surface where there is no lidar: the "
    "capture's surface heights and the drafts on them (basis.geo.earth_surface, EVAL_REPORT "
    "176; docs/api/MEASURE_DRAFTS.md)",
}


@dataclass(frozen=True, slots=True)
class Entry:
    code: str
    kind: Kind
    step: str
    component: str
    what: str
    seen: str
    fix: str
    retry: Retry
    problem: str | None = None  # the RFC 9457 type suffix (refusals)
    temporal_type: str | None = None  # the ApplicationError / TimeoutError type (errors)
    signal: str | None = None  # the review-reason string or prefix on the row (flags)

    @property
    def area(self) -> str:
        return self.code.split("-")[1]

    @property
    def name(self) -> str:
        return _NAMES[self.code]


_NAMES: Final = {code: name for name, code in all_codes().items()}


def _e(
    code: str,
    kind: Kind,
    step: str,
    component: str,
    what: str,
    seen: str,
    fix: str,
    retry: Retry,
    *,
    problem: str | None = None,
    temporal_type: str | None = None,
    signal: str | None = None,
) -> Entry:
    return Entry(
        code, kind, step, component, what, seen, fix, retry, problem, temporal_type, signal
    )


RETRY_ROUTE: Final = "`POST /v1/studies/{id}/retry`"
STEP_AERIAL: Final = "the surface read (`basis.geo.earth_surface.derive`, in process_assets)"
API_ERRORS: Final = "basis.api.errors"
PROBLEM: Final = "a problem response"

ENTRIES: Final[tuple[Entry, ...]] = (
    # ------------------------------------------------------------------ API
    _e(
        E.API_AUTH_MISSING,
        "refusal",
        "any request",
        "basis.api.auth",
        "No `Authorization: Bearer` header.",
        "401 `unauthorized`, `WWW-Authenticate: Bearer`.",
        "Send a Firebase ID token.",
        "yes",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_MALFORMED,
        "refusal",
        "any request",
        "basis.api.auth",
        "The header is not `Bearer <token>`.",
        "401 `unauthorized`.",
        "Fix the header format.",
        "yes",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_EXPIRED,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "The ID token has expired.",
        '401 `unauthorized`, `error="invalid_token"`.',
        "Refresh the token and repeat.",
        "yes",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_REVOKED,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "The ID token was revoked (production checks revocation).",
        "401 `unauthorized`.",
        "Sign in again.",
        "yes",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_DISABLED,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "The Firebase user is disabled.",
        "401 `unauthorized`.",
        "An administrator must re-enable the account.",
        "no",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_DELETED,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "The Firebase user was deleted; the token is still signed.",
        "401 `unauthorized`.",
        "Create or restore the account.",
        "no",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_INVALID,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "The token does not verify (wrong project, tampered, not an ID token).",
        "401 `unauthorized`.",
        "Send a token for this project.",
        "yes",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_NO_UID,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "The token verified but carries no `uid`/`sub` claim.",
        "401 `unauthorized`.",
        "Report to the operator: the identity provider's claims changed.",
        "no",
        problem="unauthorized",
    ),
    _e(
        E.API_AUTH_CERTIFICATES_UNAVAILABLE,
        "refusal",
        "any request",
        "basis.auth.firebase",
        "Google's public signing keys could not be fetched.",
        "503 `service-unavailable`.",
        "Retry; check the server's egress to Google if it persists.",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.API_FORBIDDEN,
        "refusal",
        "a route with a role requirement",
        "basis.api.users",
        "The caller's role in the study's or firm's organization is too low (viewer < engineer "
        "< owner).",
        "403 `forbidden` naming the role needed.",
        "Ask an owner to raise the role, or have someone with the role act.",
        "no",
        problem="forbidden",
    ),
    _e(
        E.API_NOT_FOUND,
        "refusal",
        "any route with an id",
        API_ERRORS,
        "The row does not exist or is not visible to the caller (the two are "
        "indistinguishable on purpose).",
        "404 `not-found`.",
        "Check the id; check the caller is a member of the study's firm.",
        "no",
        problem="not-found",
    ),
    _e(
        E.API_CONFLICT,
        "refusal",
        "a write",
        API_ERRORS,
        "A repository conflict with no more specific type.",
        "409 `conflict`.",
        "Read the current state and repeat with it.",
        "yes",
        problem="conflict",
    ),
    _e(
        E.API_VALIDATION,
        "refusal",
        "any request with a body or query",
        API_ERRORS,
        "The request did not validate: a field is missing, out of range, the wrong type, or "
        "(intake) violates a rule such as a non-capitalizable cost category.",
        "422 `validation` with one `errors[]` entry per field (`loc`, `detail`, `type`).",
        "Fix the fields named in `errors`.",
        "yes",
        problem="validation",
    ),
    _e(
        E.API_UNPROCESSABLE,
        "refusal",
        "a write",
        API_ERRORS,
        "Unprocessable with no more specific type.",
        "422 `unprocessable`.",
        "Read `detail`.",
        "no",
        problem="unprocessable",
    ),
    _e(
        E.API_BAD_REQUEST,
        "refusal",
        "a write",
        API_ERRORS,
        "Bad request with no more specific type.",
        "400 `bad-request`.",
        "Read `detail`.",
        "no",
        problem="bad-request",
    ),
    _e(
        E.API_PAYLOAD_TOO_LARGE,
        "refusal",
        "any `/v1` request",
        "basis.api.bodylimit",
        "The JSON body is larger than 1 MiB.",
        "413 `payload-too-large`.",
        "Files never go to the API: request a signed URL and upload there.",
        "no",
        problem="payload-too-large",
    ),
    _e(
        E.API_RATE_LIMITED,
        "refusal",
        "any request",
        "basis.api.ratelimit",
        "The caller exceeded the per-user limit (240 reads or 60 mutations per minute by default).",
        "429 `rate-limited` with `Retry-After`.",
        "Wait `Retry-After` seconds.",
        "yes",
        problem="rate-limited",
    ),
    _e(
        E.API_DATABASE_BUSY,
        "refusal",
        "any request",
        API_ERRORS,
        "Every pooled database connection was busy for `pool_timeout`.",
        "503 `service-unavailable`, `Retry-After: 2`.",
        "Retry; if it persists the API is under-provisioned (docs/perf/LOAD_TESTING.md).",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.API_DATABASE_UNAVAILABLE,
        "refusal",
        "any request",
        API_ERRORS,
        "A new database connection could not be opened (server down, network, "
        '"cannot accept connections now").',
        "503 `service-unavailable`, `Retry-After: 5`.",
        "Retry; check Cloud SQL and the connector.",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.API_NO_DATABASE,
        "refusal",
        "any `/v1` request",
        "basis.api.users",
        "The API started with neither `DATABASE_URL` nor `CLOUD_SQL_INSTANCE`.",
        "503 `service-unavailable`.",
        "Configure the database and restart the API.",
        "no",
        problem="service-unavailable",
    ),
    _e(
        E.API_TEMPORAL_NOT_CONFIGURED,
        "refusal",
        "start, workflow, cancel, retry",
        "basis.api.routes.workflow",
        "`TEMPORAL_ADDRESS` is empty: the API has no workflow service.",
        "503 `service-unavailable`.",
        "Configure Temporal and restart the API.",
        "no",
        problem="service-unavailable",
    ),
    _e(
        E.API_TEMPORAL_UNAVAILABLE,
        "refusal",
        "start, workflow, cancel, retry",
        "basis.api.routes.workflow",
        "Temporal did not answer within the call timeout or refused the connection.",
        "503 `service-unavailable`, `Retry-After: 5`.",
        "Retry; a start that got this far already moved the study to `extracting`, and the "
        "repeat converges.",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.API_SERVICE_UNAVAILABLE,
        "refusal",
        "any request",
        API_ERRORS,
        "A dependency is unavailable with no more specific code.",
        "503 `service-unavailable`.",
        "Retry after `Retry-After`.",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.API_INTERNAL_ERROR,
        "refusal",
        "any request",
        API_ERRORS,
        "An unexpected exception escaped a route; the stack trace is in the API log under the "
        "request id.",
        "500 (`about:blank`) with `request_id`.",
        "Search the API logs for the `request_id`; file the defect.",
        "yes",
    ),
    _e(
        E.API_HTTP_ERROR,
        "refusal",
        "any request",
        API_ERRORS,
        "A plain HTTP error: an unknown path (404) or a method the path does not serve (405, "
        "with `Allow`).",
        "4xx `about:blank`.",
        "Check the path and method against docs/api/openapi.json.",
        "no",
    ),
    _e(
        E.API_IDEMPOTENCY_KEY_MISSING,
        "refusal",
        "POST, DELETE",
        "basis.api.idempotency",
        "No `Idempotency-Key` header.",
        "400 `idempotency-key-missing`.",
        "Send a fresh key (a UUID) per request.",
        "yes",
        problem="idempotency-key-missing",
    ),
    _e(
        E.API_IDEMPOTENCY_KEY_INVALID,
        "refusal",
        "POST, DELETE",
        "basis.api.idempotency",
        "The key has a character outside the documented class or is too long.",
        "400 `idempotency-key-invalid`.",
        "Use visible ASCII (a UUID).",
        "yes",
        problem="idempotency-key-invalid",
    ),
    _e(
        E.API_IDEMPOTENCY_KEY_REUSED,
        "refusal",
        "POST, DELETE",
        "basis.api.idempotency",
        "The key was used within 24 hours for a different route or body.",
        "422 `idempotency-key-reused`.",
        "Use a new key for a new request.",
        "yes",
        problem="idempotency-key-reused",
    ),
    _e(
        E.API_IDEMPOTENCY_KEY_IN_FLIGHT,
        "refusal",
        "POST, DELETE",
        "basis.api.idempotency",
        "The first request with this key is still running.",
        "409 `idempotency-key-in-flight`.",
        "Wait for it, then repeat with the same key to get its stored answer.",
        "yes",
        problem="idempotency-key-in-flight",
    ),
    _e(
        E.API_INVALID_CURSOR,
        "refusal",
        "paginated reads",
        API_ERRORS,
        "The `cursor` does not decode (it is an opaque token the server issued).",
        "422 `invalid-cursor`.",
        "Pass a `next_cursor` from the previous page unchanged.",
        "yes",
        problem="invalid-cursor",
    ),
    _e(
        E.API_ORG_NOT_FOUND,
        "refusal",
        "firm routes, `POST /studies` with `org_id`",
        "basis.api.users",
        "The caller is not a member of that firm (firms are not enumerable).",
        "404 `not-found`.",
        "Check `GET /v1/me` for the caller's firms.",
        "no",
        problem="not-found",
    ),
    _e(
        E.API_REPRICE_INPUTS_CHANGED,
        "refusal",
        "`POST /studies/{id}/assets/reprice`",
        "basis.costs.reprice",
        "The `fingerprint` sent is not the current one: the intake, the cost index store, "
        "the square-foot model or a pricing setting changed since the preview.",
        "409 `reprice-inputs-changed`.",
        "Preview again (`GET .../assets/reprice`), review the new impact, send its fingerprint.",
        "yes",
        problem="reprice-inputs-changed",
    ),
    _e(
        E.API_REPRICE_RECLASSIFY,
        "refusal",
        "`GET`/`POST /studies/{id}/assets/reprice`",
        "basis.costs.reprice",
        "The intake's property use changed since the assets were classified (27.5- or "
        "39-year building, the rules table's class): carrying the classifications would be "
        "wrong.",
        "409 `reprice-reclassify`; the preview's `blocked_code`.",
        "Reject the assets review so the assets are classified again.",
        "no",
        problem="reprice-reclassify",
    ),
    _e(
        E.API_REPRICE_NOT_AT_REVIEW,
        "refusal",
        "`GET`/`POST /studies/{id}/assets/reprice`",
        "basis.costs.reprice",
        "The study is not waiting at the assets review of that revision.",
        "409 `gate-not-open`; the preview's `blocked_code`.",
        "Wait for the assets review to open, or use the current revision.",
        "yes",
        problem="gate-not-open",
    ),
    _e(
        E.API_NOT_OPERATOR,
        "refusal",
        "`GET /v1/ops/health`",
        "basis.api.routes.ops",
        "The signed-in account is not a platform operator (its uid is not in "
        "`OPS_OPERATOR_UIDS`); a firm role never grants it.",
        "403 `not-operator`, with no diagnostics.",
        "An operator with deployment access adds the uid to `OPS_OPERATOR_UIDS`.",
        "no",
        problem="not-operator",
    ),
    _e(
        E.API_RATE_LIMIT_STORE_UNAVAILABLE,
        "error",
        "any request",
        "basis.api.ratelimit_pg",
        "The Postgres-backed rate limiter (`RATE_LIMIT_STORE=postgres`, the default in "
        "staging and prod) could not reach the database; the request was counted against "
        "a per-process budget instead, so the published limit holds per API instance until "
        "the database is back.",
        "A warning log line, at most one per minute per process, with `fallbacks` (how many "
        "requests used the per-process budget); requests are not refused for it.",
        "Restore the database (the same cause makes every `/v1` route answer 503 "
        "`BASIS-API-0xx`); nothing to reset, the shared log resumes on the next request.",
        "yes",
    ),
    _e(
        E.API_CLIENT_ERROR_BATCH_TOO_LARGE,
        "refusal",
        "`POST /v1/client-errors`",
        "basis.api.routes.client_errors",
        "A batch of browser error events is larger than `MAX_BATCH_BYTES` (256 KiB), the "
        "route's own cap under the API's 1 MiB body limit; the batch was not read.",
        "413 `payload-too-large`.",
        "The web app's capture module caps each event (stack 16,000 characters, 50 "
        "breadcrumbs) and sends at most 20 per batch, so this means a client outside it; "
        "send smaller batches.",
        "no",
        problem="payload-too-large",
    ),
    _e(
        E.API_EVAL_DATA_UNAVAILABLE,
        "refusal",
        "`GET /v1/ops/eval-runs`",
        "basis.api.routes.eval_runs",
        "This host has no evaluation run records to list: `BASIS_EVAL_DATA_DIR` is unset "
        "(the default on every deployed host), names a directory that does not exist, or the "
        "evaluation tooling (`evals`) is not installed in this image. The answer is explicit "
        'so that it is never read as "no runs".',
        "404 `eval-data-unavailable`; the detail says which of the three it is.",
        "Run the API where the evaluation data lives, with `BASIS_EVAL_DATA_DIR` set; the "
        "data never enters a deployment.",
        "no",
        problem="eval-data-unavailable",
    ),
    _e(
        E.API_EVAL_RUN_FILE_TOO_LARGE,
        "refusal",
        "`GET /v1/ops/eval-runs/{run_id}/files/{name}`",
        "basis.api.routes.eval_runs",
        "The run file (a console log, a ledger) is larger than the route serves "
        "(`MAX_FILE_BYTES`, 8 MiB): the file is redacted in memory before it is sent, so "
        "the size is bounded.",
        "413 `payload-too-large`.",
        "Read the file from the run directory on the host.",
        "no",
        problem="payload-too-large",
    ),
    # ------------------------------------------------------------------ FIRM
    _e(
        E.FIRM_NO_FIRM,
        "refusal",
        "`GET /studies`, `POST /studies`",
        "basis.api.users",
        "The caller belongs to no firm: firms are invite-only.",
        "403 `no-firm`.",
        "Accept an invitation (`GET /v1/me` lists the ones waiting for the verified email).",
        "no",
        problem="no-firm",
    ),
    _e(
        E.FIRM_ORG_REQUIRED,
        "refusal",
        "`POST /studies`",
        "basis.api.routes.studies",
        "The caller may create studies in several firms and gave no `org_id`.",
        "422 `org-required`.",
        "Set `org_id`.",
        "yes",
        problem="org-required",
    ),
    _e(
        E.FIRM_EMAIL_UNVERIFIED,
        "refusal",
        "accept or decline an invitation; `POST /orgs`",
        "basis.db.repositories.invitation, basis.api.routes.orgs",
        "The token does not assert a verified email, which an invitation is bound to and a "
        "firm's first owner must have.",
        "403 `email-unverified`.",
        "Verify the email with the identity provider, sign in again.",
        "no",
        problem="email-unverified",
    ),
    _e(
        E.FIRM_LAST_OWNER,
        "refusal",
        "change a role, remove a member",
        "basis.db.repositories.org",
        "The change would leave the firm without an owner.",
        "409 `last-owner`.",
        "Make another member owner first.",
        "no",
        problem="last-owner",
    ),
    _e(
        E.FIRM_ALREADY_MEMBER,
        "refusal",
        "invite",
        "basis.db.repositories.invitation",
        "The email already belongs to a member of the firm.",
        "409 `already-member`.",
        "Nothing to do; change their role instead.",
        "no",
        problem="already-member",
    ),
    _e(
        E.FIRM_INVITATION_PENDING,
        "refusal",
        "invite",
        "basis.db.repositories.invitation",
        "The firm already has an open invitation for this email.",
        "409 `invitation-pending`.",
        "Revoke it first, or wait for the answer.",
        "no",
        problem="invitation-pending",
    ),
    _e(
        E.FIRM_INVITATION_ACCEPTED,
        "refusal",
        "answer or revoke an invitation",
        "basis.db.repositories.invitation",
        "The invitation was already accepted.",
        "409 `invitation-accepted`.",
        "Nothing to do.",
        "no",
        problem="invitation-accepted",
    ),
    _e(
        E.FIRM_INVITATION_DECLINED,
        "refusal",
        "answer or revoke an invitation",
        "basis.db.repositories.invitation",
        "The invitation was declined.",
        "409 `invitation-declined`.",
        "Invite again.",
        "no",
        problem="invitation-declined",
    ),
    _e(
        E.FIRM_INVITATION_REVOKED,
        "refusal",
        "answer an invitation",
        "basis.db.repositories.invitation",
        "The invitation was revoked.",
        "409 `invitation-revoked`.",
        "Ask for a new invitation.",
        "no",
        problem="invitation-revoked",
    ),
    _e(
        E.FIRM_INVITATION_EXPIRED,
        "refusal",
        "answer an invitation",
        "basis.db.repositories.invitation",
        "The invitation expired.",
        "409 `invitation-expired`.",
        "Ask for a new invitation.",
        "no",
        problem="invitation-expired",
    ),
    _e(
        E.FIRM_SELF_SERVE_OFF,
        "refusal",
        "`POST /orgs`",
        "basis.api.routes.orgs",
        "Firms are set up by Basis (`FIRM_SELF_SERVE` off, the default): a signed-in user cannot "
        "create one.",
        "403 `firm-self-serve-off`.",
        "Ask Basis to set up the firm (`python -m basis.admin create-firm`), then accept the "
        "owner invitation that appears after sign-in.",
        "no",
        problem="firm-self-serve-off",
    ),
    # ------------------------------------------------------------------ UPLOAD
    _e(
        E.UPLOAD_DUPLICATE_DOCUMENT,
        "refusal",
        "register a document",
        "basis.api.routes.documents",
        "The study already has a document with this sha256.",
        "409 `duplicate-document` naming the existing document.",
        "Use the existing document.",
        "no",
        problem="duplicate-document",
    ),
    _e(
        E.UPLOAD_MISSING,
        "refusal",
        "confirm, read or render a document",
        "basis.api.routes.documents",
        "No object was uploaded to the signed URL yet (confirm), "
        "or the upload was never confirmed (read).",
        "409 `upload-missing`.",
        "Upload the bytes to the signed URL, then `POST .../complete`.",
        "yes",
        problem="upload-missing",
    ),
    _e(
        E.UPLOAD_MISMATCH,
        "refusal",
        "confirm an upload",
        "basis.api.routes.documents",
        "The stored object's size, content type or sha256 differs from what was registered. "
        "The object was deleted.",
        "422 `upload-mismatch` saying which differed.",
        "Upload the registered file again.",
        "yes",
        problem="upload-mismatch",
    ),
    _e(
        E.UPLOAD_INVALID_APPRAISAL,
        "refusal",
        "confirm an appraisal upload",
        "basis.extraction.package",
        "The appraisal is not a PDF, a MISMO 3.6 XML or a safe UAD "
        "3.6 ZIP of its declared type. The object was deleted.",
        "422 `invalid-appraisal` with the reason.",
        "Upload the report PDF, the XML or the delivery ZIP (docs/api/UAD36_INTAKE.md).",
        "no",
        problem="invalid-appraisal",
    ),
    _e(
        E.UPLOAD_NO_REPORT_PDF,
        "refusal",
        "render a document's PDF",
        "basis.api.routes.documents",
        "The document has no report PDF to render: a bare XML with no companion, or a package "
        "that is not usable.",
        "409 `no-report-pdf`.",
        "Upload the report PDF as another appraisal document.",
        "no",
        problem="no-report-pdf",
    ),
    _e(
        E.UPLOAD_DOCUMENT_NOT_FOUND,
        "refusal",
        "document routes",
        "basis.api.routes.documents",
        "No document with that id in the study.",
        "404 `not-found`.",
        "Check the id.",
        "no",
        problem="not-found",
    ),
    _e(
        E.UPLOAD_BYTES_MISSING,
        "refusal",
        "read a document",
        "basis.api.routes.documents",
        "The row says uploaded but the object is gone from storage.",
        "404 `not-found`.",
        "Operator: check the bucket's lifecycle rules; re-upload the file.",
        "no",
        problem="not-found",
    ),
    _e(
        E.UPLOAD_LOCAL_DISABLED,
        "refusal",
        "dev upload route",
        "basis.api.local_uploads",
        "The dev upload route was called on a deployment that uses GCS.",
        "403 `forbidden`.",
        "Upload to the signed GCS URL.",
        "no",
        problem="forbidden",
    ),
    _e(
        E.UPLOAD_LOCAL_TOO_LARGE,
        "refusal",
        "dev upload route",
        "basis.api.local_uploads",
        "The upload is larger than the maximum.",
        "413 `payload-too-large`.",
        "Upload a smaller file.",
        "no",
        problem="payload-too-large",
    ),
    _e(
        E.UPLOAD_LOCAL_REJECTED,
        "refusal",
        "dev upload route",
        "basis.api.local_uploads",
        "The signed token is unknown, expired, or the headers differ from the ticket.",
        "403 `forbidden`.",
        "Request a new upload ticket.",
        "yes",
        problem="forbidden",
    ),
    # ------------------------------------------------------------------ STUDY
    _e(
        E.UPLOAD_ALREADY_CONFIRMED,
        "refusal",
        "`POST .../documents/{id}/upload-url`",
        "basis.api.routes.documents",
        "A new signed upload URL was asked for a document whose upload is already confirmed; "
        "its bytes are immutable (they hash to the registered sha256).",
        "409 `upload-complete`.",
        "Nothing to resume for this document. To replace the file, register the new bytes as a "
        "new document.",
        "no",
        problem="upload-complete",
    ),
    _e(
        E.UPLOAD_NOT_A_PHOTO,
        "refusal",
        "`GET .../documents/{id}/image`",
        "basis.api.routes.documents",
        "A browser copy was asked for a document that is not a photo (a PDF, a ZIP, a text file).",
        "409 `not-a-photo`.",
        "Use `.../content` for the document's bytes, or `.../pdf` for an appraisal.",
        "no",
        problem="not-a-photo",
    ),
    _e(
        E.UPLOAD_UNREADABLE_PHOTO,
        "refusal",
        "`GET .../documents/{id}/image`",
        "basis.api.routes.documents (`basis.vision.display`)",
        "A HEIC or HEIF photo's bytes cannot be decoded (damaged, cut short, or over the "
        "pixel limit); the analysis flags the same photo as not readable.",
        "409 `unreadable-photo` with the reason.",
        "Export the photo again from the phone (or as a JPEG) and upload it as a new document.",
        "no",
        problem="unreadable-photo",
    ),
    _e(
        E.STUDY_INTAKE_REQUIRED,
        "refusal",
        "`POST /studies/{id}/start`",
        "basis.api.routes.workflow (`basis.domain.intake.missing_for_start`)",
        "The study's intake lacks a field the output cannot be produced without (price, "
        "acquisition costs, land source and value, use, placed-in-service date, state).",
        "422 `intake-required` with one `errors[]` entry per missing field "
        '(`loc` `["intake", <field>]`).',
        "`PUT /v1/studies/{id}/intake` with the fields "
        "named (docs/api/STUDY_RESULT.md), then start again.",
        "yes",
        problem="intake-required",
    ),
    _e(
        E.STUDY_APPRAISAL_REQUIRED,
        "refusal",
        "`POST /studies/{id}/start`",
        "basis.api.routes.workflow",
        "No appraisal document has a confirmed upload.",
        "409 `appraisal-required`.",
        "Upload and confirm the appraisal, then start again.",
        "yes",
        problem="appraisal-required",
    ),
    _e(
        E.STUDY_ARCHIVED,
        "refusal",
        "any write to a study",
        "basis.api.routes.*",
        "The study is archived (soft deleted).",
        "409 `study-archived`.",
        "Nothing: archived studies are read-only.",
        "no",
        problem="study-archived",
    ),
    _e(
        E.STUDY_STALE_STATE,
        "refusal",
        "decisions, intake, transitions",
        "basis.db.repositories.study",
        "A compare-and-set lost: the study is not at the stage "
        "and revision the request assumed (another decision landed first, or the decision "
        "names an old revision).",
        "409 `stale-state` with the current stage and revision.",
        "`GET /v1/studies/{id}` and decide on the current stage and revision.",
        "yes",
        problem="stale-state",
    ),
    _e(
        E.STUDY_GATE_NOT_OPEN,
        "refusal",
        "`POST .../decisions`",
        "basis.db.repositories.review",
        "The study is at the review stage but the workflow has not opened the gate: the work "
        "it reviews is still running (`processing`) or a stage failed (`failed`).",
        "409 `gate-not-open` with the status.",
        "Wait for `waiting_review` (poll `GET .../workflow`), or retry the failed stage first.",
        "yes",
        problem="gate-not-open",
    ),
    _e(
        E.STUDY_WORKFLOW_MISSING,
        "refusal",
        "`POST .../start` on a started study",
        "basis.api.routes.workflow",
        "Temporal has no record of `study-{id}` although the study "
        "progressed past its first stage (namespace retention, a different namespace).",
        "409 `workflow-missing`.",
        "Operator: the execution is gone; the study cannot be "
        "resumed automatically. Start a new study, or restore the namespace.",
        "no",
        problem="workflow-missing",
    ),
    _e(
        E.STUDY_WORKFLOW_CLOSED,
        "refusal",
        "cancel, retry, start",
        "basis.api.routes.workflow",
        "The execution has closed (completed, failed, cancelled, terminated, timed out).",
        "409 `workflow-closed` naming the status.",
        "A failed or terminated execution cannot "
        "be resumed; its run is kept for investigation (`GET .../workflow`, "
        "`GET .../timeline`).",
        "no",
        problem="workflow-closed",
    ),
    _e(
        E.STUDY_NOT_FAILED,
        "refusal",
        "`POST .../retry`",
        "basis.api.routes.workflow",
        "No stage has failed, or the study was cancelled: the workflow's `retry` validator "
        "refused.",
        "409 `study-not-failed` with the workflow's reason.",
        "Nothing to retry; check `GET .../workflow` `failed_stage`.",
        "no",
        problem="study-not-failed",
    ),
    _e(
        E.STUDY_NO_WORKFLOW,
        "refusal",
        "workflow, cancel, retry",
        "basis.api.routes.workflow",
        "The study has no workflow yet.",
        "404 `not-found`.",
        "Start the study first.",
        "yes",
        problem="not-found",
    ),
    _e(
        E.STUDY_NO_SUCH_REVISION,
        "refusal",
        "outputs with `?revision=`",
        "basis.api.routes.outputs",
        "The revision asked for is above the study's current one.",
        "404 `not-found`.",
        "Ask for a revision up to `revision` of `GET /v1/studies/{id}`.",
        "no",
        problem="not-found",
    ),
    _e(
        E.STUDY_NO_EXTRACTION,
        "refusal",
        "`GET .../extraction`",
        "basis.api.routes.outputs",
        "The revision has no appraisal extraction (only the first revision and appraisal "
        "rejections extract).",
        "404 `not-found`.",
        "Read the extraction of the revision that "
        "extracted (the fields of this revision were carried from it).",
        "no",
        problem="not-found",
    ),
    _e(
        E.STUDY_DECISION_KEY_REUSED,
        "refusal",
        "`POST .../decisions`",
        "basis.db.repositories.review",
        "The `Idempotency-Key` was already used for another "
        "decision (the review row's second guard).",
        "409 `duplicate-key`.",
        "Use a fresh key.",
        "yes",
        problem="duplicate-key",
    ),
    _e(
        E.STUDY_CORRECTION_TYPE,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "A correction's `entity_type` is not one the decided stage accepts.",
        '422 `validation`, `errors[].type` `correction_type` at `["body", "corrections", '
        '<i>, "entity_type"]`.',
        "Use the types the operation description lists for the stage.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_CORRECTION_TARGET,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "A correction's `entity_id` (or a `photo_room` "
        "`after.room_id`) is not in the decided revision of this study.",
        "422 `validation`, `errors[].type` `correction_target`.",
        "Use the ids the output routes return for that revision.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_CORRECTION_VALUE,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "A `component` `count`, a `room_component`, a "
        "`photo_room`, a `component_remove` or an `extraction_field_add` value the workflow "
        "would refuse (not a whole number from 1, an unknown label, not exactly a `room_id`, "
        "a removal with fields, an unknown field key, a value of the wrong type, a page past "
        "the appraisal PDF, blank evidence).",
        "422 `validation`, `errors[].type` `correction_value` at `after`.",
        "Fix the value.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_APPROVAL_WITH_CORRECTIONS,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "An approval carried corrections (the workflow would "
        "refuse the decision after the API recorded it).",
        '422 `validation` at `["body", "corrections"]`.',
        "Reject with the corrections instead.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_NOT_FOUND,
        "refusal",
        "any study route",
        "basis.api.users",
        "No study with that id is visible to the caller.",
        "404 `not-found`.",
        "Check the id and the caller's firm.",
        "no",
        problem="not-found",
    ),
    _e(
        E.STUDY_INTAKE_PRECONDITION_FAILED,
        "refusal",
        "`PUT .../intake`",
        "basis.api.routes.studies",
        "The `If-Match` entity tag is not the intake's current one (someone saved the intake "
        "since the client read it), or `If-Match: *` on a study with no intake.",
        "412 `precondition-failed`; the response's `ETag` is the current tag. Nothing was written.",
        "Read the intake again (`GET .../intake`), reapply the change, and send the new "
        "`ETag` as `If-Match`.",
        "yes",
        problem="precondition-failed",
    ),
    _e(
        E.STUDY_INTAKE_PRECONDITION_REQUIRED,
        "refusal",
        "`PUT .../intake`",
        "basis.api.routes.studies",
        "The deployment requires `If-Match` on intake writes (`INTAKE_REQUIRE_IF_MATCH=true`) "
        "and the request had none.",
        "428 `precondition-required`.",
        "Read the intake (`GET .../intake`) and send its `ETag` as `If-Match`.",
        "yes",
        problem="precondition-required",
    ),
    _e(
        E.STUDY_CORRECTION_REASON,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "A `component_remove` or `extraction_field_add` correction has no reason (or a blank "
        "one): removing or adding a row is engineer evidence and must say why.",
        '422 `validation`, `errors[].type` `correction_reason` at `["body", "corrections", '
        '<i>, "reason"]`.',
        "Give the reason.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_CORRECTION_DUPLICATE,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "One decision removes the same component twice, removes a component and also corrects "
        "it, or adds the same appraisal field twice.",
        "422 `validation`, `errors[].type` `correction_duplicate` at the later correction.",
        "Send one correction per row (or field).",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_CORRECTION_REBUILT,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "A `component_remove` names a row the rejection rebuilds anyway: an inventory row of a "
        "room with a photo flagged for re-analysis (or a merged room), or a row of a flagged "
        "photo; corrections of rebuilt rows are not carried.",
        "422 `validation`, `errors[].type` `correction_rebuilt` at the removal's `entity_id`.",
        "Drop the removal (or the re-analysis) and remove the row from the next revision.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_CORRECTION_LAST_INVENTORY,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "The decision removes every inventory row of a reconciled room: the room would fall "
        "back to its per-photo rows and the room step would rebuild the inventory.",
        "422 `validation`, `errors[].type` `correction_last_inventory` at each removal of that "
        "room.",
        "Keep at least one inventory row (correct it), or flag the room's photos for re-analysis.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_CORRECTION_FIELD_EXISTS,
        "refusal",
        "`POST .../decisions`",
        "basis.api.routes.decisions",
        "An `extraction_field_add` names a key the extraction already has.",
        "422 `validation`, `errors[].type` `correction_field_exists` at `after`.",
        "Correct the existing field with an `extraction_field` correction.",
        "yes",
        problem="validation",
    ),
    _e(
        E.STUDY_NOT_COMPLETED,
        "refusal",
        "`POST .../reopen`, `POST .../revisions/{n}/restore`",
        "basis.api.routes.revisions",
        "The study is not `completed`: only a completed study is reopened at a gate or has a "
        "revision restored (docs/api/REVISIONS.md).",
        "409 `study-not-completed`.",
        "Reject at the gate the study waits at; `retry` a failed stage; `restart` a cancelled "
        "study.",
        "no",
        problem="study-not-completed",
    ),
    _e(
        E.STUDY_EXECUTION_RUNNING,
        "refusal",
        "`POST .../reopen`, `POST .../revisions/{n}/restore`",
        "basis.api.routes.revisions",
        "An execution of the study's workflow is running: the completed one is still closing, "
        "or a concurrent reopen or restore won the start.",
        "409 `workflow-running`.",
        "Wait for `GET .../workflow` to report the execution closed, or for the gate the other "
        "request opened.",
        "yes",
        problem="workflow-running",
    ),
    _e(
        E.STUDY_REVISION_NOT_FOUND,
        "refusal",
        "`POST .../revisions/{n}/restore`, `GET .../revisions/{a}/diff/{b}`",
        "basis.api.routes.revisions",
        "The revision number is not one of the study's (1 to its current revision).",
        "404 `revision-not-found`.",
        "Read `GET .../revisions` for the numbers the study has.",
        "no",
        problem="revision-not-found",
    ),
    _e(
        E.STUDY_REVISION_CURRENT,
        "refusal",
        "`POST .../revisions/{n}/restore`",
        "basis.api.routes.revisions",
        "The revision to restore is the study's current one; restoring it would copy the "
        "current state onto itself.",
        "409 `revision-current`.",
        "Reopen the study at a gate instead (`POST .../reopen`).",
        "no",
        problem="revision-current",
    ),
    _e(
        E.STUDY_REVISION_NOT_RESTORABLE,
        "refusal",
        "`POST .../revisions/{n}/restore`",
        "basis.api.routes.revisions",
        "The revision never reached a review gate (the execution was cancelled or restarted "
        "during extraction), so there is no reviewed state to restore.",
        "409 `revision-not-restorable`.",
        "Restore a revision whose `stage_reached` in `GET .../revisions` is a review gate or "
        "later.",
        "no",
        problem="revision-not-restorable",
    ),
    _e(
        E.STUDY_ARCHIVE_WHILE_RUNNING,
        "refusal",
        "`DELETE /v1/studies/{id}`",
        "basis.api.routes.studies",
        "The study's workflow execution is running (in progress, waiting at a review gate, or "
        "holding a failed stage for a retry), or the study was started while the archive was "
        "being decided. Archiving it would leave an execution working on a study its "
        "activities may no longer move (every transition refuses an archived study), so the "
        "archive is refused rather than silently stopping or failing the run.",
        "409 `workflow-running`; the study is unchanged.",
        "Cancel the study first (`POST /v1/studies/{id}/cancel`); once its execution has "
        "closed (`GET .../workflow` `execution_status` not `RUNNING`), archive it.",
        "after fix",
        problem="workflow-running",
    ),
    _e(
        E.STUDY_INTAKE_LOCKED,
        "refusal",
        "`PUT /v1/studies/{id}/intake`",
        "basis.db.repositories.study",
        "The study has started: the run read its intake, and the result and the report are "
        "priced from it (the cost year, the location factor, the property class, the basis). "
        "Replacing it in place would change a result, an export or a signed report after the "
        "fact with nothing marking them stale.",
        "409 `intake-locked`; nothing is written, no event.",
        "Changing the inputs of a started study is a reopen with new inputs (a new revision), "
        "not an edit in place; the intake can be replaced while the study is `uploading`. The "
        "reopen and restart that exist keep the intake (docs/api/STUDY_RESULT.md, Open).",
        "no",
        problem="intake-locked",
    ),
    _e(
        E.STUDY_RENOVATIONS_LOCKED,
        "refusal",
        "`PUT /v1/studies/{id}/renovations`",
        "basis.db.repositories.study",
        "The study's current revision has been exported (the assets review was approved): its "
        "export, report and schedule were computed with the renovation projects as they were, "
        "so replacing them in place would leave those out of date (docs/api/RENOVATIONS.md).",
        "409 `renovations-locked`; nothing is written, no event.",
        "Reopen the study at the assets review (docs/api/REVISIONS.md), change the projects, "
        "reprice and approve again.",
        "no",
        problem="renovations-locked",
    ),
    _e(
        E.STUDY_RENOVATIONS_PRECONDITION_FAILED,
        "refusal",
        "`PUT /v1/studies/{id}/renovations`",
        "basis.db.repositories.study",
        "`If-Match` does not name the renovations' current version (someone saved since).",
        "412 `precondition-failed` with the current `ETag`; nothing written.",
        "Read the renovations again, reapply the change, retry with the new tag.",
        "after fix",
    ),
    _e(
        E.STUDY_RENOVATIONS_DOCUMENT,
        "refusal",
        "`PUT /v1/studies/{id}/renovations`",
        "basis.api.routes.renovations",
        "The document names a file that is not one of the study's uploads, a photograph tagged "
        "after a project that is not a photo, or an invoice that is not a document of kind "
        "`other`; or a project's dates contradict the intake's (an after-service project placed "
        "in service on or before the building, a before-service project started before the "
        "acquisition).",
        "422 `validation` naming the member (`errors[].loc`).",
        "Upload the file first, or correct the document.",
        "after fix",
    ),
    _e(
        E.STUDY_INPUT_MISSING,
        "outcome",
        "`process_assets`; `GET /v1/ops/client-errors` (kind `study_input`)",
        "basis.evidence.input_records",
        "A dollar the study's report would show stands on something missing (EVAL_REPORT 78): "
        "an appraisal field (the GLA, the stories, a garage or basement area, the quality "
        "rating, the cost-data date), a measured quantity, a count, a cost-table row, a "
        "classification, the location or the cost year's index. The rows it holds are "
        "written unpriced and the allocation, the report and the signature are withheld.",
        "`GET .../result` lists each under `blockers` with its fix; one `client_errors` record "
        "(kind `study_input`, this code) per blocker per revision, grouped per firm and blocker, "
        "with the study, the person whose decision started the run and the study's files.",
        "The engineer supplies what the blocker names (the appraisal review, the components "
        "review, the assets review's measured quantity), or an operator adds the cost-table "
        "row; the next revision prices it.",
        "after fix",
    ),
    # ------------------------------------------------------------------ OBJECT
    _e(
        E.STUDY_DRAFT_PRECONDITION_FAILED,
        "refusal",
        "`PUT`/`DELETE .../drafts/{stage}`",
        "basis.api.routes.drafts",
        "The `If-Match` entity tag is not the draft's current version (this user's draft on the "
        "stage was saved since the client read it, or `If-Match: *` with no draft).",
        "412 `precondition-failed`; the response's `ETag` is the current tag. Nothing was written.",
        "Read the draft again (`GET .../drafts/{stage}`), merge, and send the new `ETag` as "
        "`If-Match` (docs/api/GATE_DRAFTS_AND_RESUME.md).",
        "yes",
        problem="precondition-failed",
    ),
    _e(
        E.STUDY_DRAFT_STALE,
        "refusal",
        "`PUT .../drafts/{stage}`",
        "basis.api.routes.drafts",
        "The draft names a `revision` that is not the study's current one, or the stage has "
        "already been decided at that revision: its corrections could never be submitted.",
        "409 `draft-stale`; `detail` names the study's current revision.",
        "Reload the gate at the current revision and draft against it; discard the stale draft "
        "(`DELETE`) if it is still stored.",
        "no",
        problem="draft-stale",
    ),
    _e(
        E.STUDY_DRAFT_NOT_FOUND,
        "refusal",
        "`DELETE .../drafts/{stage}`",
        "basis.api.routes.drafts",
        "The caller has no draft on that stage of the study (never saved, already submitted "
        "with a decision, or already discarded).",
        "404 `not-found`.",
        "Nothing to discard; `GET .../drafts/{stage}` lists what exists.",
        "no",
        problem="not-found",
    ),
    _e(
        E.STUDY_RESTART_RUNNING,
        "refusal",
        "`POST .../restart`",
        "basis.api.routes.workflow",
        "The study's execution is still running (or waiting for a retry): there is nothing to "
        "restart from.",
        "409 `workflow-running`.",
        "Use `POST .../retry` for a failed stage, or `POST .../cancel` first, then restart.",
        "no",
        problem="workflow-running",
    ),
    _e(
        E.STUDY_RESTART_COMPLETED,
        "refusal",
        "`POST .../restart`",
        "basis.api.routes.workflow",
        "The study's execution completed: its outputs and report exist and are not redone.",
        "409 `study-completed`.",
        "Reject a review stage to rework a revision, or create a new study.",
        "no",
        problem="study-completed",
    ),
    _e(
        E.OBJECT_LOCALIZATION_PENDING,
        "refusal",
        "`POST .../objects`",
        "basis.api.routes.objects",
        "The photo's SAM 3 localization is not recorded yet (it runs behind the review).",
        "409 `localization-pending`.",
        "Wait for `GET .../objects` to show a `localization`, then add.",
        "yes",
        problem="localization-pending",
    ),
    _e(
        E.OBJECT_NOTHING_AT_POINT,
        "refusal",
        "`POST .../objects` (a tap)",
        "basis.api.routes.objects",
        "No stored instance of the label is under the point.",
        "422 `nothing-at-point`.",
        "Draw a box around the object instead.",
        "no",
        problem="nothing-at-point",
    ),
    _e(
        E.OBJECT_NOT_MANUAL,
        "refusal",
        "`DELETE .../objects/{id}`",
        "basis.api.routes.objects",
        "The instance is the model's: evidence of what it found, never deleted.",
        "409 `not-manual`.",
        "Only manual instances can be deleted.",
        "no",
        problem="not-manual",
    ),
    _e(
        E.OBJECT_NOT_FOUND,
        "refusal",
        "objects routes",
        "basis.api.routes.objects",
        "No active instance with that id on this photo at the current revision.",
        "404 `not-found`.",
        "Read `GET .../objects` for the current ids.",
        "no",
        problem="not-found",
    ),
    _e(
        E.OBJECT_PHOTO_NOT_FOUND,
        "refusal",
        "objects routes",
        "basis.api.routes.objects",
        "The document is not a photo of the study.",
        "404 `not-found`.",
        "Check the id.",
        "no",
        problem="not-found",
    ),
    _e(
        E.OBJECT_REVISION_MOVED,
        "refusal",
        "`POST .../objects`",
        "basis.api.routes.objects",
        "A decision moved the study to another revision while SAM 3 outlined the box.",
        "409 `stale-state`.",
        "Repeat on the current revision.",
        "yes",
        problem="stale-state",
    ),
    _e(
        E.OBJECT_WRONG_STAGE,
        "refusal",
        "objects writes",
        "basis.api.routes.objects",
        "Objects are edited only while the study waits at its edit stage "
        "(`components_review`, or `rooms_review` without the components gate).",
        "409 `stale-state` naming both stages.",
        "Edit at the components review.",
        "no",
        problem="stale-state",
    ),
    _e(
        E.OBJECT_GATE_NOT_OPEN,
        "refusal",
        "objects writes",
        "basis.api.routes.objects",
        "The study is at the edit stage but the photos are still being prepared for it "
        "(or a stage failed).",
        "409 `gate-not-open`.",
        "Wait for `waiting_review`.",
        "yes",
        problem="gate-not-open",
    ),
    _e(
        E.OBJECT_PROMPT_FAILED,
        "outcome",
        "`POST .../objects` (a box)",
        "basis.api.routes.objects",
        "SAM 3 could not outline the engineer's box (no localizer, file missing, the call "
        "failed or timed out, nothing overlapped). The box was stored without an outline.",
        '201 with `mask_source: "none"` and `mask_reason`; an `object_prompts` row with '
        "`status: failed`.",
        "Nothing required; delete the box and draw it again to try another outline.",
        "yes",
    ),
    _e(
        E.OBJECT_NOT_COUNTED,
        "refusal",
        "`PATCH .../objects/{id}` (`counted: false`)",
        "basis.api.routes.objects",
        "The instance is an uncounted candidate (a model instance under its class's count "
        "threshold): it is not counted, so there is nothing to exclude (EVAL_REPORT 90).",
        "409 `not-counted`.",
        "Nothing required; to count a candidate, add it (`POST .../objects`, `candidate`).",
        "no",
        problem="not-counted",
    ),
    _e(
        E.OBJECT_NOT_EXCLUDED,
        "refusal",
        "`PATCH .../objects/{id}` (`counted: true`)",
        "basis.api.routes.objects",
        "The instance is an uncounted candidate that was never excluded: restoring counts "
        "back only what an engineer excluded (EVAL_REPORT 90).",
        "409 `not-excluded`.",
        "To count a candidate, add it (`POST .../objects`, `candidate`).",
        "no",
        problem="not-excluded",
    ),
    _e(
        E.OBJECT_EXCLUSION_OFF,
        "refusal",
        "`PATCH .../objects/{id}`",
        "basis.api.routes.objects",
        "Marking a photo object Not counted is turned off on this deployment "
        "(`OBJECT_EXCLUSION=false`; `GET /v1/capabilities` says `object_exclusion: false`).",
        "409 `object-exclusion-off`.",
        "An operator turns the setting on; until then the app does not offer it.",
        "no",
        problem="object-exclusion-off",
    ),
    # ------------------------------------------------------------------ WF
    _e(
        E.WF_HEARTBEAT_TIMEOUT,
        "error",
        "any heartbeating activity",
        "Temporal",
        "The worker running the activity stopped heartbeating for `heartbeat_timeout` (30 s): "
        "the worker died, was killed, or a long step did not heartbeat (EVAL_REPORT 38: "
        "`ingest_appraisal` embedding on a cold model).",
        "`failure` "
        "`<activity>: activity Heartbeat timeout [BASIS-WF-001]`; study `failed` once the "
        "retries are exhausted; `study_events` `activity.failed`.",
        "Check the worker is alive (Cloud Run logs around the time); retry the stage. If one "
        "step always times out, it needs heartbeats (`basis.activities._support.heartbeat`).",
        "after fix",
        temporal_type="HEARTBEAT",
    ),
    _e(
        E.WF_START_TO_CLOSE_TIMEOUT,
        "error",
        "any activity",
        "Temporal",
        "One attempt ran longer than its `start_to_close_timeout` "
        "(`basis.workflow.activity_options`).",
        "`activity StartToClose timeout [BASIS-WF-002]` in `failure`.",
        "Retry; if a step is always this slow, raise its timeout with a measurement.",
        "automatic",
        temporal_type="START_TO_CLOSE",
    ),
    _e(
        E.WF_SCHEDULE_TO_CLOSE_TIMEOUT,
        "error",
        "any activity",
        "Temporal",
        "The activity's attempts together exceeded `schedule_to_close_timeout`: it kept "
        "failing or waiting.",
        "`activity ScheduleToClose timeout [BASIS-WF-003]`.",
        "Look at the earlier attempts' `activity.failed` events for the real cause; then "
        + RETRY_ROUTE
        + ".",
        "after fix",
        temporal_type="SCHEDULE_TO_CLOSE",
    ),
    _e(
        E.WF_SCHEDULE_TO_START_TIMEOUT,
        "error",
        "any activity",
        "Temporal",
        "No worker picked the activity up in time (not set by this workflow; listed for "
        "completeness).",
        "`activity ScheduleToStart timeout [BASIS-WF-004]`.",
        "Check that a worker polls the task queue.",
        "after fix",
        temporal_type="SCHEDULE_TO_START",
    ),
    _e(
        E.WF_ACTIVITY_CANCELLED,
        "error",
        "any activity",
        "Temporal",
        "The activity was cancelled: the study was cancelled or the worker drained on shutdown.",
        "`[BASIS-WF-005]` on the `activity.cancelled` event.",
        "Nothing for a cancelled study; a drained activity is re-run by the next worker.",
        "automatic",
    ),
    _e(
        E.WF_ACTIVITY_FAILED,
        "error",
        "any activity",
        "basis.workflow.study_workflow",
        "An activity failed with an error type that carries no code of its own "
        "(a test fake, a type from before the catalogue).",
        "`<activity>: <type>: <message> [BASIS-WF-006]`.",
        "Read the message; the type says which class it is.",
        "after fix",
    ),
    _e(
        E.WF_UNEXPECTED_ERROR,
        "error",
        "any activity",
        "basis.activities._support",
        "An exception that is not an `ApplicationError` escaped an activity (a database "
        "error on an established connection, a bug).",
        "`activity_results.error` "
        "`<ExceptionType>: <message> [BASIS-WF-007]`; Temporal retries it up to the "
        "activity's attempts, then the stage fails.",
        "Read the worker log for the stack trace; fix; " + RETRY_ROUTE + ".",
        "automatic",
    ),
    _e(
        E.WF_INVALID_DECISION,
        "error",
        "the `decide` update",
        "basis.workflow.study_workflow",
        "The workflow refused a decision: not waiting, wrong stage, stale revision, already "
        "decided, unknown decision, a correction type the gate does not take, a bad "
        "`entity_id`, an approval with corrections. The API checks the same rules first, so "
        "this reaches only the outbox relay (which logs it as final).",
        "Relay log `outbox message refused by its consumer` with the reason; the review row "
        "stays recorded but is never applied.",
        "Decide again on the current stage and revision.",
        "no",
        temporal_type="InvalidDecision",
    ),
    _e(
        E.WF_INVALID_RETRY,
        "error",
        "the `retry` update",
        "basis.workflow.study_workflow",
        "No stage has failed, or the study was cancelled.",
        "409 `study-not-failed` (" + E.STUDY_NOT_FAILED + ").",
        "Nothing to retry.",
        "no",
        temporal_type="InvalidRetry",
    ),
    _e(
        E.WF_STUDY_CANCELLED,
        "outcome",
        "the study",
        "basis.workflow.study_workflow",
        "The owner cancelled the study (`POST .../cancel`): every activity stopped, the run "
        "ended `cancelled`.",
        "`runs.outcome = cancelled`; `study.cancel_requested` and `run.ended` events.",
        "Start a new study.",
        "no",
    ),
    _e(
        E.WF_REVIEW_STALLED,
        "outcome",
        "a review gate",
        "basis.workflow.study_workflow",
        "No decision for `review_deadline_days`; the study is `stalled` and the reminder "
        "keeps going.",
        "`status: stalled`; `study.stalled` event.",
        "Decide; the study resumes.",
        "yes",
    ),
    _e(
        E.WF_NO_RUN_ROW,
        "error",
        "any activity",
        "basis.activities._support",
        "The `runs` row of this execution does not exist: `record_run_start` did not run first.",
        "`ValidationError: no runs row ... [BASIS-WF-012]`.",
        "A workflow ordering defect; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.WF_NOT_IN_WORKFLOW,
        "error",
        "any activity",
        "basis.activities._support",
        "An activity was invoked outside a workflow (no workflow id on the activity).",
        "`ValidationError: ... [BASIS-WF-013]`.",
        "Run the activities through the StudyWorkflow.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.WF_BAD_UUID,
        "error",
        "any activity",
        "basis.activities._support",
        "An input id is missing or not a UUID.",
        "`ValidationError: <what> ... is not a UUID [BASIS-WF-014]`.",
        "A contract defect between the workflow and the activity; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.WF_STUDY_GONE,
        "error",
        "any activity",
        "basis.activities._support",
        "The study (or a row it needs) is gone from the database while the workflow runs.",
        "`ValidationError: <repository message> [BASIS-WF-015]`.",
        "Operator: the study was deleted outside the API; the execution cannot continue.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.WF_STALE_TRANSITION,
        "error",
        "`transition`",
        "basis.db.repositories.workflow_state",
        "The study row is not at the stage the workflow expects and not at the target either "
        "(moved by hand, or archived).",
        "`ValidationError: study ... is at ...; expected ... [BASIS-WF-016]`.",
        "Operator: put the row back at the expected stage, then "
        + RETRY_ROUTE
        + "; never edit study rows by hand while a workflow runs.",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.WF_SIMULATED_FAILURE,
        "error",
        "`analyze_photo` (dev and test only)",
        "basis.activities.analyze_photo",
        "A `SimulateFault` asked for the failure.",
        "`SimulatedFailure: simulated ... [BASIS-WF-017]`.",
        "Test only.",
        "no",
        temporal_type="SimulatedFailure",
    ),
    # ------------------------------------------------------------------ PROVIDER
    _e(
        E.PROVIDER_ACCOUNT,
        "error",
        "analyze_photo, extract_fields, reconcile_rooms, process_assets",
        "basis.llm.errors (`ProviderAccountError`)",
        "The provider refused the account: out of credit or quota, a missing, invalid or "
        "revoked key, no permission (OpenAI `insufficient_quota`, Anthropic "
        "`billing_error`, Azure 401/403). Every later call fails the same way, so the stage "
        "stops at once and nothing is retried.",
        "Study `failed` at its stage with "
        "`<activity>: ProviderAccountError: <provider> account error "
        "(HTTP <n>, <code>): <provider's message>; fix the account, then retry the study [BASIS-PROVIDER-001]`.",
        "Top up or fix the account or key; then " + RETRY_ROUTE + " (the photos the error "
        "stopped run again, the rest is kept).",
        "after fix",
        temporal_type="ProviderAccountError",
    ),
    _e(
        E.PROVIDER_CONFIG,
        "error",
        "analyze_photo, extract_fields, reconcile_rooms, process_assets",
        "basis.llm.errors (`ProviderConfigError`)",
        "The provider refused the request as configured: unknown model or deployment, a "
        "parameter or value the model does not take, a schema it rejects. The same template "
        "fails for every input, so it stops the stage like an account error.",
        "`ProviderAccountError: <provider> rejected the request (HTTP "
        "<n>, <code>): ...; check the model and deployment settings, then retry the study [BASIS-PROVIDER-002]`.",
        "Fix the model or deployment setting named; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ProviderAccountError",
    ),
    _e(
        E.PROVIDER_NOT_CONFIGURED_VISION,
        "error",
        "analyze_photo",
        "basis.activities.analyze_photo",
        "No vision provider is configured at all "
        "(dev and test only: the worker refuses to start that way elsewhere).",
        "`ProviderNotConfigured: ... [BASIS-PROVIDER-003]`; the photo is flagged.",
        "Set `OPENAI_API_KEY` or the Azure OpenAI variables.",
        "no",
        temporal_type="ProviderNotConfigured",
    ),
    _e(
        E.PROVIDER_NOT_CONFIGURED_ROOMS,
        "error",
        "reconcile_rooms",
        "basis.activities.reconcile_rooms",
        "No model provider for the room step.",
        "`ProviderNotConfigured: ... [BASIS-PROVIDER-004]`; the rooms review is flagged and "
        "the per-photo rows stand.",
        "Configure a provider.",
        "no",
        temporal_type="ProviderNotConfigured",
    ),
    _e(
        E.PROVIDER_REQUEST_REJECTED,
        "error",
        "analyze_photo, extract_fields, reconcile_rooms",
        "basis.llm.errors (`ProviderRequestRejected`)",
        "The provider refused this request's "
        "content: an image it cannot process, a request too large, a content-policy block. "
        "Another input may work, so only this item fails.",
        "`ValidationError: "
        "<what>: <provider> rejected the input (...) [BASIS-PROVIDER-005]`; a photo is "
        "flagged, an extraction stops the stage.",
        "Replace the file (a photo: re-encode or "
        "crop it; the appraisal: a clean PDF); for an extraction " + RETRY_ROUTE + ".",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.PROVIDER_BAD_RESPONSE,
        "error",
        "analyze_photo, extract_fields, reconcile_rooms",
        "basis.llm.errors (`ProviderBadResponse`)",
        "The call completed but its output cannot "
        "be used (invalid JSON for the schema after the retry, a refusal, truncation; Azure "
        "DI 4xx). Charged, not retried elsewhere.",
        "`ValidationError: <what>: <provider> rejected the input: ... [BASIS-PROVIDER-006]`.",
        "Retry the stage; if it repeats, the prompt or the model setting needs a change.",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.PROVIDER_UNAVAILABLE,
        "error",
        "analyze_photo, extract_fields, reconcile_rooms, process_assets",
        "basis.llm.errors (`ProviderRateLimited`, `ProviderUnavailable`)",
        "429, 5xx, 408/409, a timeout or a connection failure after the provider's own retry "
        "and the pool's secondary provider.",
        "`ProviderUnavailable: "
        "... [BASIS-PROVIDER-007]`; Temporal retries the activity (3 attempts), then the stage fails.",
        "Usually transient. If the stage failed, " + RETRY_ROUTE + " once the provider is healthy.",
        "automatic",
        temporal_type="ProviderUnavailable",
    ),
    _e(
        E.PROVIDER_LOCALIZER_UNAVAILABLE,
        "error",
        "localize_photo",
        "basis.vision.localize (`LocalizerUnavailable`)",
        "SAM 3 (Replicate or the Cog "
        "server) answered 429/5xx or timed out after the localizer's own backoff.",
        "`LocalizerUnavailable: ... [BASIS-PROVIDER-008]` while attempts remain; on the last "
        "attempt the photo's localization is recorded `failed` and nothing else fails.",
        "Nothing: the engineer can still draw boxes; a failed localization never fails the study.",
        "automatic",
        temporal_type="LocalizerUnavailable",
    ),
    _e(
        E.PROVIDER_LOCALIZER_FAILED,
        "outcome",
        "localize_photo",
        "basis.activities.localize_photo",
        "The localizer returned an error a retry cannot fix (a rejected request, a failed "
        "prediction, an unreadable result).",
        "`photo_localizations.status = failed` with `reason` `... [BASIS-PROVIDER-009]`.",
        "Check the localizer deployment "
        "(docs/review_2026-10-15/SAM3_HOSTING.md); boxes can still be drawn by hand.",
        "no",
    ),
    _e(
        E.PROVIDER_NO_LOCALIZER,
        "outcome",
        "localize_photo",
        "basis.activities.localize_photo",
        "Neither `LOCALIZER_URL` nor `REPLICATE_API_TOKEN` is set.",
        "`photo_localizations.status = skipped`, `reason` `no localizer "
        "configured ... [BASIS-PROVIDER-010]`.",
        "Configure a localizer for outlines and counts.",
        "no",
    ),
    # ------------------------------------------------------------------ BUDGET
    _e(
        E.BUDGET_PHOTO,
        "error",
        "analyze_photo",
        "basis.activities.analyze_photo",
        "The study's remaining budget cannot cover the photo's model call(s).",
        "`BudgetExceededError: photo ... [BASIS-BUDGET-001]`; the photo is flagged and the "
        "components review marked `needs_review`.",
        "Raise `STUDY_BUDGET_USD` (or the photo "
        "step's cost) for later studies; this photo stays flagged.",
        "no",
        temporal_type="BudgetExceededError",
    ),
    _e(
        E.BUDGET_ROOMS,
        "error",
        "reconcile_rooms",
        "basis.activities.reconcile_rooms",
        "The room step's calls would exceed the remaining budget.",
        "`BudgetExceededError: "
        "room step ... [BASIS-BUDGET-002]`; the rooms review is flagged, the per-photo rows "
        "stand.",
        "Raise the budget; the review shows per-photo rows.",
        "no",
        temporal_type="BudgetExceededError",
    ),
    _e(
        E.BUDGET_CLASSIFY,
        "error",
        "process_assets",
        "basis.activities.process_assets",
        "The worst case of the residual classifier's calls does not fit the remaining budget "
        "(checked before any call).",
        "`BudgetExceededError: N components "
        "need the model (up to $x); $y remains [BASIS-BUDGET-003]`; the assets review is flagged and no asset "
        "is written until the engineer decides.",
        "Raise the budget and retry, or approve the review as is.",
        "no",
        temporal_type="BudgetExceededError",
    ),
    _e(
        E.BUDGET_LOCALIZE_SKIPPED,
        "outcome",
        "localize_photo",
        "basis.activities.localize_photo",
        "No budget left when the photo reached SAM 3.",
        "`photo_localizations.status = "
        "skipped`, `reason` `the study budget is exhausted [BASIS-BUDGET-004]`.",
        "Raise the budget for later studies.",
        "no",
    ),
    _e(
        E.BUDGET_PHOTO_SKIPPED,
        "outcome",
        "analyze_photo (scheduling)",
        "basis.workflow.study_workflow",
        "The budget reached zero before the photo's analysis was scheduled; it was not analyzed.",
        "The photo is in `flagged_photos` and the components review is `needs_review`.",
        "Raise the budget; the photo has no rows.",
        "no",
    ),
    # ------------------------------------------------------------------ INGEST
    _e(
        E.INGEST_STUDY_NOT_FOUND,
        "error",
        "ingest_appraisal",
        "basis.activities.ingest_appraisal",
        "The study row is gone.",
        "`ValidationError: study ... not found [BASIS-INGEST-001]`.",
        "Operator: the study was deleted outside the API.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.INGEST_FILE_MISSING,
        "error",
        "ingest_appraisal",
        "basis.activities.ingest_appraisal",
        "The appraisal row says uploaded but the object is gone from storage.",
        "`ValidationError: appraisal ... is missing from storage [BASIS-INGEST-002]`.",
        "Re-upload the appraisal as a new document; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.INGEST_INVALID_PACKAGE,
        "error",
        "ingest_appraisal",
        "basis.extraction.package",
        "The UAD 3.6 ZIP or XML cannot be read (size limits, not a safe ZIP, no XML, bad XML).",
        "`ValidationError: appraisal ...: <reason> [BASIS-INGEST-003]`.",
        "Upload a valid delivery (docs/api/UAD36_INTAKE.md); " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.INGEST_COMPANION_NOT_PDF,
        "error",
        "ingest_appraisal",
        "basis.activities.ingest_appraisal",
        "The companion document chosen as a bare XML's report PDF is not a PDF.",
        "`ValidationError: ... [BASIS-INGEST-004]`.",
        "Upload the real report PDF; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.INGEST_PDF_UNREADABLE,
        "error",
        "ingest_appraisal",
        "basis.retrieval.parse",
        "The report PDF cannot be parsed (corrupt, encrypted, not a PDF).",
        "`ValidationError: appraisal ...: <PdfError> [BASIS-INGEST-005]`.",
        "Export the appraisal to a clean PDF and upload it; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.INGEST_CORPUS_DISCARD_FAILED,
        "error",
        "ingest_appraisal",
        "basis.retrieval.store",
        "An unpublished study corpus version from an earlier attempt could not be discarded.",
        "`ValidationError: ... [BASIS-INGEST-006]`.",
        "Operator: inspect `corpus_versions` for the study; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    # ------------------------------------------------------------------ EXTRACT
    _e(
        E.EXTRACT_APPRAISAL_NOT_FOUND,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "The document the workflow named is not an appraisal of the study.",
        "`ValidationError: ... [BASIS-EXTRACT-001]`.",
        "Operator: a workflow contract defect; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_FILE_MISSING,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "The appraisal's object is gone from storage.",
        "`ValidationError: appraisal file ... is missing from storage [BASIS-EXTRACT-002]`.",
        "Re-upload; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_REPORT_PDF_MISSING,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "A bare XML's report PDF is gone from storage.",
        "`ValidationError: ... [BASIS-EXTRACT-003]`.",
        "Re-upload the report PDF; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_REPORT_PDF_NOT_PDF,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "The report PDF of a bare XML is not a PDF.",
        "`ValidationError: ... [BASIS-EXTRACT-004]`.",
        "Upload the real report PDF; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_REPORT_PDF_NOT_CONFIRMED,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "The report PDF `ingest_appraisal` chose is not a "
        "confirmed appraisal of the study any more.",
        "`ValidationError: ... [BASIS-EXTRACT-005]`.",
        "Operator: check the document rows; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_INVALID_DOCUMENT,
        "error",
        "extract_fields",
        "basis.extraction.pipeline",
        "The appraisal cannot be read as a document (not a PDF/XML/ZIP, empty, corrupt).",
        "`ValidationError: appraisal ...: <reason> [BASIS-EXTRACT-006]`.",
        "Upload a readable appraisal; " + RETRY_ROUTE + ".",
        "after fix",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_CORRECTION_TYPE,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "A correction of another type than `extraction_field` reached the extraction.",
        "`ValidationError: ... [BASIS-EXTRACT-007]`.",
        "A workflow defect; the API refuses such a decision first. Report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.EXTRACT_FIELD_NOT_FOUND,
        "error",
        "extract_fields",
        "basis.activities.extract_fields",
        "A corrected field id does not exist in the study.",
        "`ValidationError: extraction field ... not found [BASIS-EXTRACT-008]`.",
        "Decide again with the ids `GET .../fields` returns.",
        "no",
        temporal_type="ValidationError",
    ),
    # ------------------------------------------------------------------ PHOTO
    _e(
        E.PHOTO_NOT_FOUND,
        "error",
        "analyze_photo",
        "basis.activities.analyze_photo",
        "The document is not a photo of the study.",
        "`ValidationError: ... [BASIS-PHOTO-001]`; the photo is flagged.",
        "Operator: a contract defect; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.PHOTO_FILE_MISSING,
        "error",
        "analyze_photo",
        "basis.activities.analyze_photo",
        "The photo's object is gone from storage.",
        "`ValidationError: photo "
        "file ... is missing from storage [BASIS-PHOTO-002]`; the photo is flagged.",
        "Re-upload the photo (a new document) and flag the old one as re-analyze, or ignore it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.PHOTO_IMAGE_REJECTED,
        "error",
        "analyze_photo",
        "basis.vision.prep",
        "The image cannot be analyzed: empty, not an image, too small, too many pixels.",
        "`ValidationError: photo ... cannot be analyzed: <reason> [BASIS-PHOTO-003]`; the "
        "photo is flagged.",
        "Replace the photo with a readable JPEG or PNG.",
        "no",
        temporal_type="ValidationError",
    ),
    # ------------------------------------------------------------------ LOCALIZE
    _e(
        E.LOCALIZE_PHOTO_NOT_FOUND,
        "error",
        "localize_photo",
        "basis.activities.localize_photo",
        "The document is not a photo of the study.",
        "`ValidationError: ... [BASIS-LOCALIZE-001]`; logged, the photo is not localized.",
        "Operator: a contract defect.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.LOCALIZE_FILE_MISSING,
        "outcome",
        "localize_photo",
        "basis.activities.localize_photo",
        "The photo's object is gone from storage.",
        "`photo_localizations.status = failed`, `reason` `... [BASIS-LOCALIZE-002]`.",
        "Re-upload the photo.",
        "no",
    ),
    _e(
        E.LOCALIZE_IMAGE_REJECTED,
        "outcome",
        "localize_photo",
        "basis.activities.localize_photo",
        "The photo cannot be prepared for SAM 3.",
        "`status = failed`, `reason` `the photo cannot be prepared: ... [BASIS-LOCALIZE-003]`.",
        "Replace the photo.",
        "no",
    ),
    # ------------------------------------------------------------------ ROOMS
    _e(
        E.ROOMS_FILE_MISSING,
        "error",
        "reconcile_rooms",
        "basis.activities.reconcile_rooms",
        "A photo of the room is gone from storage.",
        "`ValidationError: photo "
        "file ... is missing [BASIS-ROOMS-001]`; the rooms/components review is flagged, per-photo rows stand.",
        "Re-upload the photo.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.ROOMS_IMAGE_REJECTED,
        "error",
        "reconcile_rooms",
        "basis.activities.reconcile_rooms",
        "A photo of the room cannot be prepared (it was analyzed before, so this is rare).",
        "`ValidationError: ... [BASIS-ROOMS-002]`; the review is flagged.",
        "Replace the photo.",
        "no",
        temporal_type="ValidationError",
    ),
    # ------------------------------------------------------------------ CORRECT
    _e(
        E.CORRECT_UNKNOWN_FIELDS,
        "error",
        "apply_corrections, extract_fields, process_assets",
        "basis.activities.corrections",
        "A correction names a field the entity type does not "
        "have (room: name, room_type, floor, merge_into; component: label, material, "
        "attachment, count; asset: category, bucket, recovery_period, irs_section; "
        "extraction_field: value_text, value_num, value_date).",
        "`ValidationError: "
        "unknown <kind> fields: ... [BASIS-CORRECT-001]`; the revision starts without any of "
        "the rejection's corrections and the gate asks again (`needs_review_stages`).",
        "Reject again with the field names listed.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_NOT_A_NUMBER,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A `value_num` or `recovery_period` is not a finite number.",
        "`ValidationError: ... [BASIS-CORRECT-002]`.",
        "Reject again with a number.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_NOT_A_DATE,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A `value_date` is not an ISO date.",
        "`ValidationError: ... [BASIS-CORRECT-003]`.",
        "Use `YYYY-MM-DD`.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_UNKNOWN_BUCKET,
        "error",
        "corrections",
        "basis.activities.corrections",
        "An asset `bucket` is not y5, y7, y15, y27_5, y39 or land.",
        "`ValidationError: unknown bucket ... [BASIS-CORRECT-004]`.",
        "Use a known bucket.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_RECOVERY_PERIOD,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A `recovery_period` is not a positive number of years below 1000.",
        "`ValidationError: ... [BASIS-CORRECT-005]`.",
        "Use the bucket's years (5, 7, 15, 27.5, 39).",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_COUNT,
        "error",
        "corrections",
        "basis.domain.counts",
        "A component `count` is not a whole number from 1.",
        "`ValidationError: ... [BASIS-CORRECT-006]`.",
        "Use a whole number from 1.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_PHOTO_ROOM_SHAPE,
        "error",
        "corrections",
        "basis.activities.corrections",
        'A `photo_room` correction is not exactly `{"room_id": <uuid>}`.',
        "`ValidationError: ... [BASIS-CORRECT-007]`.",
        "Send only `room_id`.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_ROOM_COMPONENT,
        "error",
        "corrections",
        "basis.domain.counts",
        "A `room_component` is not a taxonomy label with a count (and known material and "
        "attachment).",
        "`ValidationError: <problems> [BASIS-CORRECT-008]`.",
        "Use a label from the component taxonomy with `count`.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_QUANTITY,
        "error",
        "corrections",
        "basis.activities.corrections",
        "An asset correction's measured quantity is incomplete or invalid: `quantity`, "
        "`quantity_unit` and `quantity_source` go together, the quantity is a positive number, "
        "the unit one the cost table prices in (EA, SF, LF, SY), the source says where it was "
        "measured (EVAL_REPORT 78).",
        "`ValidationError: ... [BASIS-CORRECT-043]`.",
        "Send all three: the measured quantity, its unit and where it was measured.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_UNIT_COST,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A unit price override on an `asset` or `component` correction is invalid: "
        "`unit_cost` is dollars to the cent above 0 and at most 10,000,000 per takeoff unit "
        "(or null to clear an override), `unit_cost_source` (1 to 300 characters) says where "
        "the price comes from and goes with a number only, and the correction's `reason` is "
        "required (EVAL_REPORT 90). The decision route refuses the same with a 422.",
        "`ValidationError: ... [BASIS-CORRECT-044]`; the rejection's corrections are refused.",
        "Send the price, its source and a reason together.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_COMPONENT_AGE,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A component age on an `asset` correction is invalid: exactly one of `effective_age` "
        "(years from 0, below 200) and `year_installed` (a calendar year), an `economic_life` "
        "above the age, an `age_source` from the list, an `age_source_detail` (1 to 300 "
        "characters) and the correction's `reason`; or `effective_age: null` alone to clear "
        "(EVAL_REPORT 102, docs/api/OVERRIDES.md section 7). The decision route refuses the "
        "same with a 422.",
        "`ValidationError: ... [BASIS-CORRECT-047]`; the rejection's corrections are refused.",
        "Send the age, the life, the source and a reason together.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REMOVAL,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A removal on an `asset` correction is invalid: `removed_by_project` (a project key of "
        "the study's renovations) with a `disposition_date` (ISO date) and an optional "
        "`removed_share` (above 0, at most 1), and the correction's `reason`; or "
        "`removed_by_project: null` alone to clear (EVAL_REPORT 102, docs/api/RENOVATIONS.md). "
        "The decision route refuses the same, and a key the renovations do not list, with a "
        "422.",
        "`ValidationError: ... [BASIS-CORRECT-048]`; the rejection's corrections are refused.",
        "Name a project of the study's renovations, the disposition date and a reason.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_COMPONENT_MATERIAL,
        "error",
        "corrections",
        "basis.domain.counts",
        "A `component` correction's `material` is not a value of the material vocabulary (or "
        "null). The cost table prices a component by its material (EVAL_REPORT 117, "
        "docs/api/COST_MATERIALS.md), so free text would name no cost row. The decision route "
        "refuses the same with a 422 that lists the values.",
        "`ValidationError: unknown material '<text>': one of <values> [BASIS-CORRECT-049]`; "
        "the rejection's corrections are refused.",
        "Send one of the listed materials (`unknown` when it cannot be told).",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_ITEM_LINK,
        "error",
        "corrections",
        "basis.activities.corrections",
        "The link on an `asset` correction is invalid (EVAL_REPORT 119, "
        "docs/api/REVIEW_RULES.md section 7.6): `same_item_as` is the asset id of another row "
        "of the decided revision (a component row, not a row of the building model, not the "
        "row itself) or `null`; `own_item` is `true`, `false` or `null`; the two are not sent "
        "together as a link and a split; and a row linked to another states no quantity or "
        "measurement in the same correction. The decision route refuses the same with a 422.",
        "`ValidationError: ... [BASIS-CORRECT-050]`; the rejection's corrections are refused.",
        "Name another row of the same revision, or send `own_item` alone; state the quantity "
        "on the row that carries the item.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_UNIT_COST_CONCEALED,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A unit price override names a concealed row of the structure model (an asset with no "
        "component): its total is a share of the building's replacement cost new, not a unit "
        "price, so a unit price cannot set it (EVAL_REPORT 90). The decision route refuses "
        "the same with a 422.",
        "`ValidationError: ... [BASIS-CORRECT-045]`; the rejection's corrections are refused.",
        "Correct the square-foot model instead (`structure_model` through "
        "`POST .../assets/reprice`).",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_MEASUREMENT,
        "error",
        "corrections",
        "basis.domain.traced",
        "An asset correction's traced `measurement` is invalid (an unknown key, a unit other "
        "than SF, SY or LF, a shape that crosses itself, a cutout outside its ring, a scale "
        "missing on an image, a quantity out of range, ...), or comes with `quantity`, "
        "`quantity_unit` or `quantity_source` (one way to state a quantity). The message names "
        "what is wrong and where; the decision route refuses the same with a 422 (EVAL_REPORT "
        "97, docs/api/OVERRIDES.md section 4).",
        "`ValidationError: measurement... [BASIS-CORRECT-046]`; the rejection's corrections are "
        "refused.",
        "Fix what the message names, or send a typed quantity instead.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_IRS_SECTION,
        "error",
        "corrections",
        "basis.activities.corrections",
        "An `irs_section` is not 1245 or 1250.",
        "`ValidationError: ... [BASIS-CORRECT-009]`.",
        "Use 1245 or 1250.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_BUCKET_PERIOD_MISMATCH,
        "error",
        "corrections",
        "basis.domain.validators",
        "A bucket and a recovery period given together disagree (y5 is 5 years).",
        "`ValidationError: bucket ... recovers over ... years, not ... [BASIS-CORRECT-010]`.",
        "Give the bucket's years or leave the period out.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_SECTION_BUCKET_MISMATCH,
        "error",
        "corrections",
        "basis.domain.validators",
        "A section given with a bucket does not allow it (1245: 5/7/15; 1250: 15/27.5/39).",
        "`ValidationError: section ... cannot have bucket ... [BASIS-CORRECT-011]`.",
        "Fix the section or the bucket.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REVISION_STEP,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "`to_revision` is not `from_revision + 1`.",
        "`ValidationError: ... [BASIS-CORRECT-012]`.",
        "A workflow defect; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_STAGE_TYPE,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "The rejected stage does not accept a correction type in the batch.",
        "`ValidationError: <stage> does not accept ... corrections [BASIS-CORRECT-013]`.",
        "Reject with the types the stage accepts (the API lists them).",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_NOT_IN_REVISION,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "An `extraction_field` target is not in the rejected revision.",
        "`ValidationError: ... [BASIS-CORRECT-014]`.",
        "Use the ids of the decided revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_ASSET_NOT_IN_REVISION,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "An `asset` target is not in the rejected revision.",
        "`ValidationError: ... [BASIS-CORRECT-015]`.",
        "Use the ids of the decided revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_NOT_A_PHOTO,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A `photo` or `photo_room` target is not a photo document of the study.",
        "`ValidationError: ... [BASIS-CORRECT-016]`.",
        "Use a photo document id.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_PHOTO_HAS_NO_ROOM,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A moved photo has no room in the rejected revision (its analysis failed).",
        "`ValidationError: ... [BASIS-CORRECT-017]`.",
        "Flag the photo for re-analysis instead of moving it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_MOVE_TARGET_UNKNOWN,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A `photo_room` `room_id` is not a room of the rejected revision.",
        "`ValidationError: ... [BASIS-CORRECT-018]`.",
        "Use a room id of that revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_ROOM_NOT_IN_REVISION,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A `room_component` names a room that is not in the rejected revision.",
        "`ValidationError: ... [BASIS-CORRECT-019]`.",
        "Use a room id of that revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_MERGE_WITH_OTHER_FIELDS,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A `merge_into` correction also carries other fields.",
        "`ValidationError: ... [BASIS-CORRECT-020]`.",
        "Send `merge_into` alone.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_MERGE_TARGET_UNKNOWN,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "The `merge_into` target is not a room of the rejected revision.",
        "`ValidationError: ... [BASIS-CORRECT-021]`.",
        "Use a room id of that revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_MERGE_INTO_SELF,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A room is merged into itself.",
        "`ValidationError: ... [BASIS-CORRECT-022]`.",
        "Name another room.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_MERGE_LOOP,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "The merges form a loop (a into b, b into a).",
        "`ValidationError: room merges loop: ... [BASIS-CORRECT-023]`.",
        "Merge every room into one target.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_STUDY_NOT_FOUND,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "The study is gone while merges are recorded.",
        "`ValidationError: ... [BASIS-CORRECT-024]`.",
        "Operator: the study was deleted.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_TARGET_NOT_IN_REVISION,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A `room` or `component` target is not in the rejected revision.",
        "`ValidationError: <kind> ... is not in the rejected revision [BASIS-CORRECT-025]`.",
        "Use the ids of the decided revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REFUSED,
        "outcome",
        "a rejection",
        "basis.workflow.study_workflow",
        "`apply_corrections` refused the batch (one of the CORRECT errors above): the "
        "revision started without any correction and the gate asks again.",
        "`needs_review_stages` names the gate; the `corrections.refused` event carries the "
        "code of the refusal.",
        "Decide again with the corrections fixed.",
        "yes",
    ),
    _e(
        E.CORRECT_ROOM_FIELD,
        "error",
        "corrections",
        "basis.domain.rooms",
        "A `room` correction's `name` or `room_type` is not non-empty text, or its `floor` "
        "is neither text, a whole number nor null.",
        "`ValidationError: <problems> [BASIS-CORRECT-027]`.",
        'Send text (`"Guest Bedroom"`, `"bedroom"`), a floor as `"2"`, `2` or null.',
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REMOVE_SHAPE,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A `component_remove` correction carries fields (its `after` must be `{}`).",
        "`ValidationError: ... [BASIS-CORRECT-028]`.",
        "Send `after: {}`.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REASON_REQUIRED,
        "error",
        "corrections",
        "basis.activities.corrections",
        "A `component_remove` or `extraction_field_add` correction has no reason.",
        "`ValidationError: ... [BASIS-CORRECT-029]`.",
        "Give the reason.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REMOVE_CONFLICT,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A component is removed twice, or removed and corrected, in one rejection.",
        "`ValidationError: ... [BASIS-CORRECT-030]`.",
        "Send one correction per row.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REMOVE_REBUILT,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "A removed row is one the rejection rebuilds anyway (an inventory row of a room with a "
        "flagged photo or a merge, a row of a flagged photo).",
        "`ValidationError: ... [BASIS-CORRECT-031]`.",
        "Remove the row from the next revision instead.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REMOVE_LAST_INVENTORY,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "The rejection removes every inventory row of a reconciled room.",
        "`ValidationError: ... [BASIS-CORRECT-032]`.",
        "Keep one inventory row, or flag the room's photos for re-analysis.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_ADD_SHAPE,
        "error",
        "corrections",
        "basis.extraction.added_fields",
        "An `extraction_field_add` `after` is not a key, exactly one value, a page from 1 and "
        "non-blank evidence of at most 1000 characters (and nothing else).",
        "`ValidationError: ... [BASIS-CORRECT-033]`.",
        "Fix the correction's `after`.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_ADD_UNKNOWN_KEY,
        "error",
        "corrections",
        "basis.extraction.added_fields",
        "An `extraction_field_add` key is not in the URAR field catalogue.",
        "`ValidationError: ... [BASIS-CORRECT-034]`.",
        "Use a `<section>.<field>` key of the catalogue (`basis.extraction.field_mappings`).",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_ADD_TYPE,
        "error",
        "corrections",
        "basis.extraction.added_fields",
        "An added value does not match the field's catalogue type (a date in `value_date`, a "
        "number in `value_num`, a whole number for an integer field, Yes/No for a check box).",
        "`ValidationError: ... [BASIS-CORRECT-035]`.",
        "Send the value in its type's member.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_ADD_EXISTS,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "An `extraction_field_add` names a key the extraction already has.",
        "`ValidationError: ... [BASIS-CORRECT-036]`.",
        "Correct the existing field (`extraction_field`).",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_ADD_PAGE,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "An added field's page is past the appraisal PDF's page count.",
        "`ValidationError: ... [BASIS-CORRECT-037]`.",
        "Give the page the value is printed on.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_FIELD_ADD_DUPLICATE,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "The same field is added twice to one extraction in one rejection.",
        "`ValidationError: ... [BASIS-CORRECT-038]`.",
        "Add each field once.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_EXTRACTION_NOT_IN_REVISION,
        "error",
        "apply_corrections",
        "basis.activities.apply_corrections",
        "An `extraction_field_add` target is not an extraction of the rejected revision.",
        "`ValidationError: ... [BASIS-CORRECT-039]`.",
        "Use the extraction id of the decided revision.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_REPRICE_SHAPE,
        "error",
        "apply_corrections, process_assets",
        "basis.activities.reprice_corrections",
        'A `reprice` correction is not exactly `{"fingerprint": <64 hex>}`.',
        "`ValidationError: ... [BASIS-CORRECT-040]`.",
        "Request the rebuild with `POST /studies/{id}/assets/reprice`, which writes it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_STRUCTURE_MODEL,
        "error",
        "apply_corrections, process_assets",
        "basis.activities.reprice_corrections",
        "A `structure_model` correction has an unknown member, no member, a class or type "
        "outside the RSMeans vocabularies, or a living area outside (0, 100,000] SF.",
        "`ValidationError: ... [BASIS-CORRECT-041]`.",
        "Send `model_class` (economy, average, custom, luxury), `building_type` (1 story ... "
        "3 story) and/or `living_area_sf`.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.CORRECT_STUDY_TARGET,
        "error",
        "apply_corrections, process_assets",
        "basis.activities.reprice_corrections",
        "A study-level correction (`reprice`, `structure_model`) names another entity than "
        "its own study.",
        "`ValidationError: ... [BASIS-CORRECT-042]`.",
        "Its `entity_id` is the study id.",
        "no",
        temporal_type="ValidationError",
    ),
    # ------------------------------------------------------------------ ASSETS
    _e(
        E.ASSETS_CORRECTION_TYPE,
        "error",
        "process_assets",
        "basis.activities.process_assets",
        "A correction of another type than `asset` reached the assets step.",
        "`ValidationError: ... [BASIS-ASSETS-001]`.",
        "A workflow defect; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.ASSETS_ASSET_NOT_FOUND,
        "error",
        "process_assets",
        "basis.activities.process_assets",
        "A corrected asset id is not in the study (or has no component).",
        "`ValidationError: ... [BASIS-ASSETS-002]`.",
        "Decide again with the ids `GET .../assets` returns.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.ASSETS_NO_COMPONENT,
        "error",
        "process_assets",
        "basis.activities.process_assets",
        "The corrected asset's component was not carried into this revision.",
        "`ValidationError: ... [BASIS-ASSETS-003]`.",
        "A workflow defect; report it.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.ASSETS_BUCKET_NEEDS_PERIOD,
        "error",
        "process_assets",
        "basis.activities.process_assets",
        "An asset correction changes the bucket to one with no standard recovery period "
        "(land) without giving `recovery_period`.",
        "`ValidationError: ... [BASIS-ASSETS-004]`.",
        "Give `recovery_period` with the bucket.",
        "no",
        temporal_type="ValidationError",
    ),
    _e(
        E.ASSETS_RULE_CONTESTED,
        "flag",
        "process_assets",
        "basis.classify.router",
        "The rules-table row that classified the component is marked contested (the "
        "authorities disagree).",
        "`review_reasons` `rule_contested:<key>`.",
        "The engineer confirms or corrects the bucket at the assets review.",
        "no",
        signal="rule_contested:",
    ),
    _e(
        E.ASSETS_CLASSIFIER_UNAVAILABLE,
        "flag",
        "process_assets",
        "basis.classify.router",
        "No chat provider is wired for the residual classifier; the component got a "
        "fallback classification.",
        "`review_reasons` `classifier_unavailable`.",
        "Configure the classifier provider; the engineer classifies by hand meanwhile.",
        "no",
        signal="classifier_unavailable",
    ),
    _e(
        E.ASSETS_CITATION_UNVERIFIED,
        "flag",
        "process_assets",
        "basis.classify.router",
        "A citation could not be verified against the reference text, or the model path "
        "produced none.",
        "`review_reasons` `citation_unverified`.",
        "The engineer checks the authority by hand.",
        "no",
        signal="citation_unverified",
    ),
    _e(
        E.ASSETS_MISSING_EVIDENCE,
        "flag",
        "process_assets",
        "basis.classify.router",
        "The model answered without any search result to cite.",
        "`review_reasons` `missing_evidence`.",
        "The engineer supplies the authority.",
        "no",
        signal="missing_evidence",
    ),
    _e(
        E.ASSETS_MODEL_REQUESTED_REVIEW,
        "flag",
        "process_assets",
        "basis.classify.router",
        "The model itself asked for review and said why.",
        "`review_reasons` `model:<reason>`.",
        "Read the reason.",
        "no",
        signal="model:",
    ),
    _e(
        E.ASSETS_TAKEOFF_UPPER_BOUND,
        "flag",
        "process_assets",
        "basis.activities.process_assets",
        "The quantity is an upper bound (landscaping: the whole unbuilt lot).",
        "`review_reasons` `takeoff:upper_bound`.",
        "Measure or confirm the quantity.",
        "no",
        signal="takeoff:upper_bound",
    ),
    _e(
        E.ASSETS_MEASURE_IMAGE_UNDATED,
        "flag",
        "process_assets",
        "basis.domain.traced",
        "The engineer's traced measurement names no capture date for its image: undated "
        "imagery cannot show the property as it was placed in service (EVAL_REPORT 97).",
        "`review_reasons` `measure:IMAGE_UNDATED`.",
        "Confirm the image shows the property as placed in service, or trace on a dated one.",
        "no",
        signal="measure:IMAGE_UNDATED",
    ),
    _e(
        E.ASSETS_MEASURE_IMAGE_AFTER_SERVICE,
        "flag",
        "process_assets",
        "basis.domain.traced",
        "The traced measurement's image was captured more than "
        "`MEASURE_IMAGE_AFTER_SERVICE_DAYS` after the placed-in-service date: it may show "
        "improvements made after the purchase (EVAL_REPORT 97).",
        "`review_reasons` `measure:IMAGE_AFTER_SERVICE`.",
        "Check that the traced item existed at the placed-in-service date.",
        "no",
        signal="measure:IMAGE_AFTER_SERVICE",
    ),
    _e(
        E.ASSETS_MEASURE_ERROR_UNKNOWN,
        "flag",
        "process_assets",
        "basis.domain.traced",
        "A measurement traced on lon/lat imagery names no pixel size, so its expected error "
        "is unknown (EVAL_REPORT 97).",
        "`review_reasons` `measure:ERROR_UNKNOWN`.",
        "Give the imagery's pixel size, or confirm the quantity another way.",
        "no",
        signal="measure:ERROR_UNKNOWN",
    ),
    _e(
        E.ASSETS_MEASURE_COARSE,
        "flag",
        "process_assets",
        "basis.domain.traced",
        "A traced measurement's expected error (one pixel on every edge, plus the scale's) is "
        "above `MEASURE_ERROR_FLAG_PCT` (EVAL_REPORT 97).",
        "`review_reasons` `measure:COARSE`.",
        "Trace on sharper imagery or a plan, or confirm the quantity another way.",
        "no",
        signal="measure:COARSE",
    ),
    _e(
        E.ASSETS_MEASURE_SIDE_DISAGREES,
        "flag",
        "process_assets",
        "basis.domain.traced",
        "A wall photo sized by the side of the building it is tied to measured a length more "
        "than 10 % from that side's width: the photo shows part of the side (a wing, a wall "
        "behind a porch), or the side's height is not this wall's (EVAL_REPORT 186).",
        "`review_reasons` `measure:SIDE_DISAGREES`; the measurement's `facade.side` has "
        "`whole_side` false and the gap.",
        "Check the wall's corners and its side; give the wall's own length or height where "
        "the side's is not this wall's.",
        "no",
        signal="measure:SIDE_DISAGREES",
    ),
    _e(
        E.ASSETS_MEASURE_SIDE_NOT_PHOTOGRAPHED,
        "flag",
        "process_assets",
        "basis.domain.opening_sides",
        "With `COUNTED_SIDES=max`, a window, exterior door or garage door counted from outside "
        "is counted side by side, the largest count of any one photo of each side, and no "
        "photo group is named for one or more sides of the building (front, left, right, rear "
        "or north, east, south, west): those sides' openings are not in the count, which is "
        "not filled with a guess (EVAL_REPORT 191).",
        "`review_reasons` `measure:SIDE_NOT_PHOTOGRAPHED:<sides>` on the row that carries the "
        "opening's count; `takeoff.inputs.counted_once.by_side.missing` names the sides.",
        "Count the side's openings (from a photo of it, the sketch or a visit) and type the "
        "property's count on the row (`quantity`), or upload a photo of the side in a group "
        "named for it.",
        "no",
        signal="measure:SIDE_NOT_PHOTOGRAPHED",
    ),
    _e(
        E.ASSETS_BUDGET_FLAGGED,
        "outcome",
        "process_assets",
        "basis.workflow.study_workflow",
        "The assets step did not run for want of budget (" + E.BUDGET_CLASSIFY + ").",
        "`needs_review_stages` has `assets_review` and the revision has no assets.",
        "Raise the budget and retry, or approve as is.",
        "no",
    ),
    _e(
        E.ASSETS_CONVENTION_PROMOTION_FAILED,
        "outcome",
        "promote_conventions",
        "basis.workflow.study_workflow",
        "The approved assets could not be promoted to the firm's conventions; the study "
        "continued to the export (its result does not depend on the conventions).",
        "A worker-log warning with this code and the `promote_conventions` "
        "`activity.failed` events; no `convention.promoted` events for the revision.",
        "Fix the cause (the activity's error code). This study's rulings stay unpromoted; "
        "a later approved study with the same components seeds them.",
        "no",
    ),
    _e(
        E.ASSETS_CONVENTION_REPLACED,
        "outcome",
        "promote_conventions",
        "basis.activities.promote_conventions",
        "An approved answer for a context key differed from the firm's convention for it, "
        "so the convention was replaced (approvals back to 1).",
        "A `convention.replaced` timeline event with this code: `before` the replaced "
        "convention, `after` the new one.",
        "None if the new ruling is intended; otherwise correct the asset in a later study.",
        "no",
    ),
    _e(
        E.ASSETS_CONVENTION_CONFLICT,
        "flag",
        "process_assets",
        "basis.classify.router",
        "The firm's rulings for the component's label disagree with equal weight at the "
        "tier that would have served it (CLASSIFICATION_CONVENTIONS.md section 9.3), so "
        "the rules table or the model classified it instead.",
        "`review_reasons` `convention_conflict:<tier>` (`label_room` or `label`).",
        "The engineer rules on the asset at the assets review; the approved ruling becomes "
        "the exact convention, which wins next time.",
        "no",
        signal="convention_conflict:",
    ),
    _e(
        E.ASSETS_REPRICE_CLASS_CHANGED,
        "outcome",
        "process_assets",
        "basis.activities.process_assets",
        "A reprice found the property class changed since the revision was classified (the "
        "intake changed between the request and the rebuild): nothing was carried and every "
        "asset was classified again.",
        "Timeline event `assets.reprice_reclassified` with the old and new class.",
        "Review the reclassified assets at the assets review.",
        "no",
    ),
    # ------------------------------------------------------------------ EXPORT
    _e(
        E.EXPORT_STUDY_NOT_FOUND,
        "error",
        "export_report",
        "basis.activities.export_report",
        "The study is gone at export time.",
        "`ValidationError: ... [BASIS-EXPORT-001]`.",
        "Operator: the study was deleted.",
        "no",
        temporal_type="ValidationError",
    ),
    # ------------------------------------------------------------------ CHECK (validators)
    _e(
        E.CHECK_SECTION_BUCKET_MISMATCH,
        "flag",
        "process_assets, asset corrections",
        "basis.domain.validators",
        "The IRS section does not allow the bucket (1245: 5/7/15; 1250: 15/27.5/39).",
        "`review_reasons` `validation:SECTION_BUCKET_MISMATCH`.",
        "Correct the section or the bucket.",
        "no",
        signal="validation:SECTION_BUCKET_MISMATCH",
    ),
    _e(
        E.CHECK_LAND_NOT_DEPRECIABLE,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "An asset is in the `land` bucket.",
        "`validation:LAND_NOT_DEPRECIABLE`.",
        "Land is not depreciable; move the cost out of the schedule.",
        "no",
        signal="validation:LAND_NOT_DEPRECIABLE",
    ),
    _e(
        E.CHECK_SECTION_MISSING,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "No IRS section recorded.",
        "`validation:SECTION_MISSING`.",
        "Set 1245 or 1250.",
        "no",
        signal="validation:SECTION_MISSING",
    ),
    _e(
        E.CHECK_SECTION_UNKNOWN,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "The IRS section is neither 1245 nor 1250.",
        "`validation:SECTION_UNKNOWN`.",
        "Set 1245 or 1250.",
        "no",
        signal="validation:SECTION_UNKNOWN",
    ),
    _e(
        E.CHECK_RECOVERY_PERIOD_MISMATCH,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "The recovery period is not the bucket's.",
        "`validation:RECOVERY_PERIOD_MISMATCH`.",
        "Correct the period.",
        "no",
        signal="validation:RECOVERY_PERIOD_MISMATCH",
    ),
    _e(
        E.CHECK_BUILDING_BUCKET_PROPERTY_CLASS,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "A building bucket does not match the property class "
        "(27.5 residential rental, 39 nonresidential).",
        "`validation:BUILDING_BUCKET_PROPERTY_CLASS`.",
        "Correct the bucket or the intake's `property_use`.",
        "no",
        signal="validation:BUILDING_BUCKET_PROPERTY_CLASS",
    ),
    _e(
        E.CHECK_STRUCTURAL_AS_PERSONAL,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "A structural-looking label is classified section 1245.",
        "`validation:STRUCTURAL_AS_PERSONAL`.",
        "Confirm it is really personal property.",
        "no",
        signal="validation:STRUCTURAL_AS_PERSONAL",
    ),
    _e(
        E.CHECK_PERSONAL_AS_BUILDING,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "A personal-property-looking label is in a building bucket.",
        "`validation:PERSONAL_AS_BUILDING`.",
        "Confirm the classification.",
        "no",
        signal="validation:PERSONAL_AS_BUILDING",
    ),
    _e(
        E.CHECK_ROOM_CONTEXT,
        "flag",
        "process_assets",
        "basis.domain.validators",
        "A room-context note (mechanical room items are often 1245). Informational: it never "
        "flags by itself.",
        "Issue code `ROOM_CONTEXT` (info).",
        "None.",
        "no",
        signal="ROOM_CONTEXT",
    ),
    _e(
        E.CHECK_CROSS_SECTION_1245_SF_LARGE,
        "flag",
        "process_assets",
        "basis.domain.cross_validation",
        "A section 1245 asset measured in square feet is implausibly large.",
        "`cross:SECTION_1245_SF_LARGE`.",
        "Check the takeoff.",
        "no",
        signal="cross:SECTION_1245_SF_LARGE",
    ),
    _e(
        E.CHECK_CROSS_COST_NEEDS_QUANTITY,
        "flag",
        "process_assets",
        "basis.domain.cross_validation",
        "The cost row needs a quantity the takeoff could not produce.",
        "`cross:COST_NEEDS_QUANTITY`.",
        "Measure the item.",
        "no",
        signal="cross:COST_NEEDS_QUANTITY",
    ),
    _e(
        E.CHECK_CROSS_COST_ROW_MISSING,
        "flag",
        "process_assets",
        "basis.domain.cross_validation",
        "No cost row prices the component's label.",
        "`cross:COST_ROW_MISSING`; the cost estimate has no amounts.",
        "Price it by hand, or add the row to the cost table.",
        "no",
        signal="cross:COST_ROW_MISSING",
    ),
    _e(
        E.CHECK_CROSS_COST_BELOW_RANGE,
        "flag",
        "process_assets",
        "basis.domain.cross_validation",
        "The unit cost is below the row's plausible range.",
        "`cross:COST_BELOW_RANGE`.",
        "Check the row and the quantity.",
        "no",
        signal="cross:COST_BELOW_RANGE",
    ),
    _e(
        E.CHECK_CROSS_COST_ABOVE_RANGE,
        "flag",
        "process_assets",
        "basis.domain.cross_validation",
        "The unit cost is above the row's plausible range.",
        "`cross:COST_ABOVE_RANGE`.",
        "Check the row and the quantity.",
        "no",
        signal="cross:COST_ABOVE_RANGE",
    ),
    _e(
        E.CHECK_CROSS_COST_TOTAL_MISMATCH,
        "flag",
        "process_assets",
        "basis.domain.cross_validation",
        "The total is not quantity times unit cost.",
        "`cross:COST_TOTAL_MISMATCH`.",
        "Report it: a pricing defect.",
        "no",
        signal="cross:COST_TOTAL_MISMATCH",
    ),
    _e(
        E.CHECK_EXTRACTION_MISSING,
        "flag",
        "extract_fields",
        "basis.extraction.confidence",
        "A critical field is empty.",
        "`review_reasons` `missing:<key>`.",
        "Fill it at the appraisal review (an `extraction_field` correction).",
        "no",
        signal="missing:",
    ),
    _e(
        E.CHECK_EXTRACTION_LOW_CONFIDENCE,
        "flag",
        "extract_fields",
        "basis.extraction.confidence",
        "A critical field is below the review threshold.",
        "`low_confidence:<key>=<c><<t>`.",
        "Confirm or correct the value.",
        "no",
        signal="low_confidence:",
    ),
    _e(
        E.CHECK_EXTRACTION_MISSING_CRITICAL,
        "flag",
        "extract_fields",
        "basis.extraction.validation",
        "The validator found a critical field missing.",
        "issue `missing_critical`.",
        "Fill it.",
        "no",
        signal="missing_critical",
    ),
    _e(
        E.CHECK_EXTRACTION_TYPE,
        "flag",
        "extract_fields",
        "basis.extraction.validation",
        "A value does not parse as its type (a number, a date).",
        "issue `type:<key>`.",
        "Correct the value.",
        "no",
        signal="type",
    ),
    _e(
        E.CHECK_EXTRACTION_RANGE,
        "flag",
        "extract_fields",
        "basis.extraction.validation",
        "A value is implausible (a date out of range).",
        "issue `range:<key>`.",
        "Correct the value.",
        "no",
        signal="range",
    ),
    _e(
        E.CHECK_EXTRACTION_BASEMENT_VS_GLA,
        "flag",
        "extract_fields",
        "basis.extraction.validation",
        "The basement area exceeds the gross living area.",
        "issue `basement_vs_gla`.",
        "Check both fields.",
        "no",
        signal="basement_vs_gla",
    ),
    _e(
        E.CHECK_EXTRACTION_VALUE_VS_CONTRACT,
        "flag",
        "extract_fields",
        "basis.extraction.validation",
        "The appraised value is far from the contract price.",
        "issue `value_vs_contract`.",
        "Check both fields.",
        "no",
        signal="value_vs_contract",
    ),
    _e(
        E.CHECK_EXTRACTION_GLA_VS_SKETCH,
        "flag",
        "extract_fields",
        "basis.extraction.validation",
        "The living area on the appraisal's sketch and the gross living area box differ by "
        "more than the tolerance (`TAKEOFF_SKETCH_GLA_TOLERANCE`, read only with "
        "`TAKEOFF_SKETCH=on`). One of them is wrong, and the takeoff does not use the sketch "
        "until they agree.",
        "issue `gla_vs_sketch`.",
        "Correct the gross living area if the sketch is right, or the sketch's living area "
        "if the box is.",
        "no",
        signal="gla_vs_sketch",
    ),
    _e(
        E.CHECK_EXTRACTION_SOURCES_DISAGREE,
        "flag",
        "extract_fields",
        "basis.extraction.sections",
        "Two readers (Azure DI, the text layer, the model) disagree on a field.",
        "issue `sources_disagree:<keys>`.",
        "Pick the right value.",
        "no",
        signal="sources_disagree",
    ),
    _e(
        E.CHECK_EXTRACTION_AZURE_DI_REJECTED,
        "flag",
        "extract_fields",
        "basis.extraction.pipeline",
        "Azure Document Intelligence refused the PDF; only the text layer was read.",
        "issue `azure_di_rejected`.",
        "Check the values; a clean PDF may read better.",
        "no",
        signal="azure_di_rejected",
    ),
    _e(
        E.CHECK_EXTRACTION_XML_PDF_MISMATCH,
        "flag",
        "extract_fields",
        "basis.extraction.mismo36",
        "A UAD 3.6 XML value is not printed where its caption is on the report PDF.",
        "issue `xml_pdf_mismatch:<keys>` (warning).",
        "Check the XML against the PDF.",
        "no",
        signal="xml_pdf_mismatch",
    ),
    _e(
        E.CHECK_EXTRACTION_NO_REPORT_PDF,
        "flag",
        "extract_fields",
        "basis.activities.appraisal_sources",
        "A bare XML with no report PDF: no regions, no study corpus.",
        "issue `no_report_pdf` (warning).",
        "Upload the report PDF as another appraisal document.",
        "no",
        signal="no_report_pdf",
    ),
    _e(
        E.CHECK_PHOTO_AMBIGUOUS,
        "flag",
        "analyze_photo",
        "basis.vision.analyze",
        "The model could not tell the room or found nothing usable.",
        "photo `review_reason` `ambiguous`; the photo is in `flagged_photos`.",
        "Assign the room and add components by hand.",
        "no",
        signal="ambiguous",
    ),
    _e(
        E.CHECK_PHOTO_LOW_ROOM_CONFIDENCE,
        "flag",
        "analyze_photo",
        "basis.vision.analyze",
        "The room identity is below the confidence floor.",
        "`low_room_confidence:<c>`.",
        "Confirm the room.",
        "no",
        signal="low_room_confidence:",
    ),
    _e(
        E.CHECK_PHOTO_INVALID_MODEL_OUTPUT,
        "flag",
        "analyze_photo",
        "basis.vision.analyze",
        "The model's answer stayed invalid after one retry; the photo got an `ambiguous` analysis.",
        "`invalid_model_output[:calls]`.",
        "Re-analyze the photo (a `photo` correction) or add by hand.",
        "no",
        signal="invalid_model_output",
    ),
    _e(
        E.CHECK_PHOTO_COUNT_FUSION_FALLBACK,
        "flag",
        "analyze_photo",
        "basis.vision.analyze",
        "The second counting model failed; the base counts stand.",
        "`count_fusion_fallback:<why>`.",
        "Check the counts.",
        "no",
        signal="count_fusion_fallback:",
    ),
    _e(
        E.CHECK_ROOM_DROPPED_OBJECTS,
        "flag",
        "reconcile_rooms",
        "basis.vision.room_step",
        "The room step dropped objects it could not reconcile.",
        "room `review_reason` `dropped_objects:<n>`.",
        "Check the room's inventory against its photos.",
        "no",
        signal="dropped_objects:",
    ),
    _e(
        E.CHECK_ROOM_SINGLE_PHOTO,
        "flag",
        "reconcile_rooms",
        "basis.vision.room_step",
        "A one-photo room's inventory is the per-photo analysis (configured so).",
        "`single_photo`.",
        "None unless the counts look wrong.",
        "no",
        signal="single_photo",
    ),
    _e(
        E.CHECK_ROOM_INVALID_MODEL_OUTPUT,
        "flag",
        "reconcile_rooms",
        "basis.vision.reconcile",
        "The reconciliation model's answer was unusable; the heuristic merge was used.",
        "`invalid_model_output`.",
        "Check the inventory.",
        "no",
        signal="invalid_model_output",
    ),
    _e(
        E.CHECK_ROOM_TOO_MANY_PHOTOS,
        "flag",
        "reconcile_rooms",
        "basis.vision.room_step",
        "The room has more photos than one call can take.",
        "`too_many_photos`.",
        "Split the room or check the inventory.",
        "no",
        signal="too_many_photos",
    ),
    _e(
        E.CHECK_CLASSIFY_TOOL_CAP,
        "flag",
        "process_assets",
        "basis.classify.residual",
        "The classifier hit its tool-call cap without an answer.",
        "`tool_cap_exceeded`.",
        "Classify by hand.",
        "no",
        signal="tool_cap_exceeded",
    ),
    _e(
        E.CHECK_CLASSIFY_ITERATION_CAP,
        "flag",
        "process_assets",
        "basis.classify.residual",
        "The classifier hit its iteration cap.",
        "`iteration_cap`.",
        "Classify by hand.",
        "no",
        signal="iteration_cap",
    ),
    _e(
        E.CHECK_CLASSIFY_INVALID_OUTPUT,
        "flag",
        "process_assets",
        "basis.classify.residual",
        "The classifier's final answer did not parse.",
        "`invalid_output`.",
        "Classify by hand.",
        "no",
        signal="invalid_output",
    ),
    _e(
        E.CHECK_CLASSIFY_TIMEOUT,
        "flag",
        "process_assets",
        "basis.classify.residual",
        "The classifier timed out.",
        "`timeout`.",
        "Classify by hand or retry.",
        "no",
        signal="timeout",
    ),
    _e(
        E.CHECK_CLASSIFY_BUDGET,
        "flag",
        "process_assets",
        "basis.classify.residual",
        "The classifier's reservation ran out mid-component.",
        "`budget_exceeded`.",
        "Raise the budget.",
        "no",
        signal="budget_exceeded",
    ),
    _e(
        E.CHECK_CLASSIFY_PROVIDER_ERROR,
        "flag",
        "process_assets",
        "basis.classify.residual",
        "A provider error on the classifier's call (not an account error, which stops the stage).",
        "`provider_error:<Type>`.",
        "Classify by hand or retry.",
        "no",
        signal="provider_error:",
    ),
    _e(
        E.CHECK_CLASSIFY_NO_ANSWER,
        "flag",
        "process_assets",
        "basis.classify.router",
        "The classifier produced no classification and no reason.",
        "`no_answer`.",
        "Classify by hand.",
        "no",
        signal="no_answer",
    ),
    _e(
        E.CHECK_RENOVATION_ROOM_MIXED,
        "flag",
        "process_assets",
        "basis.domain.renovations",
        "A room's photographs mix the acquisition and a renovation project (some tagged after a "
        "project, some not, or two projects): its room-level rows (the reconciled inventory, an "
        "engineer's added rows) cannot follow one tag, so they stay in the acquisition "
        "(docs/api/RENOVATIONS.md).",
        "`renovation:ROOM_MIXED` on each of the room's room-level rows.",
        "Move the project's photographs to a room of their own at the rooms review, or tag "
        "every photograph of the room alike.",
        "after fix",
        signal="renovation:ROOM_MIXED",
    ),
    _e(
        E.CHECK_SAME_ITEM_SUGGESTED,
        "flag",
        "process_assets",
        "basis.domain.site_items",
        "Another row of the study has the same site label (a driveway, a parking lot, a "
        "sidewalk, a fence, a patio, a pad, a deck, a porch, a retaining wall): the two may be "
        "one item seen in two photograph groups. Basis does not fold them (`SITE_ITEMS=suggest`, "
        "the default; under `once` the first four are folded and flagged instead); "
        "`takeoff.inputs.same_item_suggested` names the row it would fold this one onto "
        "(EVAL_REPORT 119). Also, under `COUNTED_ITEMS` (EVAL_REPORT 123): the same piece of "
        "outside equipment in another outside photograph group (an air conditioner, an "
        "electrical panel, a sign, a shed, a pool), priced as it stands until the engineer "
        "says; a window or door in a group whose type does not say which side of the wall it "
        "was taken from, beside an opening counted once; and with `COUNTED_ITEMS=suggest`, a "
        "window or door seen from the other side of the wall. A row holding anything an "
        "engineer set is never suggested.",
        "`site:SAME_ITEM_SUGGESTED` on the second and later rows of the label.",
        "At the assets review, send `same_item_as` (the two are one item) or `own_item: true` "
        "(they are two) on the row; a quantity or a price stated on the row also settles it.",
        "after fix",
        signal="site:SAME_ITEM_SUGGESTED",
    ),
    _e(
        E.CHECK_SAME_ITEM_FOLDED,
        "flag",
        "process_assets",
        "basis.domain.site_items",
        "Basis folded this row onto another row of the same label (`SITE_ITEMS=once`: a "
        "driveway, parking lot, sidewalk or fence is one item per property; "
        "`COUNTED_ITEMS=once`: a window, an exterior door or a garage door seen from both "
        "sides of the wall is counted once, EVAL_REPORT 123): it is written at quantity 0 and "
        "$0.00, and nothing waits for it. If it is a second item (a back fence nobody "
        "measured, a room's windows no outside photograph shows), its measurement or count is "
        "missing from the schedule until the engineer splits it (EVAL_REPORT 119.8).",
        "`site:SAME_ITEM_FOLDED:<the carrying row's photo group>` on the folded row; "
        '`takeoff.inputs.same_item` `{role: "with", by: "basis"}`.',
        "Look at the photograph: leave it (the same item), or send `own_item: true` on the row "
        "(its own item, to be measured).",
        "after fix",
        signal="site:SAME_ITEM_FOLDED",
    ),
    _e(
        E.CHECK_SAME_ITEM_CARRIER,
        "flag",
        "process_assets",
        "basis.domain.site_items",
        "Basis folded other rows of the same label onto this row (`SITE_ITEMS=once`, or "
        "`COUNTED_ITEMS=once` for an opening seen from both sides of the wall): its "
        "quantity is the whole item's, for every photo group named (EVAL_REPORT 119.8). For "
        "an opening the message also gives what the photographs count from outside and from "
        "inside, and `takeoff.inputs.counted_once` has both and the rows of each (EVAL_REPORT "
        "123).",
        "`site:SAME_ITEM_CARRIER:<the photo groups folded into it>` on the carrying row; "
        '`takeoff.inputs.same_item` `{role: "carrier"}`.',
        "Measure the whole item on this row, or split a folded row off with `own_item: true`.",
        "after fix",
        signal="site:SAME_ITEM_CARRIER",
    ),
    _e(
        E.CHECK_COUNT_SUMMED_OVER_VIEWS,
        "flag",
        "process_assets",
        "basis.domain.counted_items",
        "A window, an exterior door or a garage door is counted once for the property "
        "(`COUNTED_ITEMS=once`, EVAL_REPORT 123), and the count on this row is the sum of "
        "several photograph groups of the side that was counted. Two views of one wall, or of "
        "a corner, show some of the same openings, so the sum can be over the property's "
        "count; the rows cannot say by how much. `takeoff.inputs.counted_once` has the count "
        "from outside, the count from inside and the number of rows of each.",
        "`site:COUNT_SUMMED_OVER_VIEWS` on the row that carries the label's count.",
        "At the assets review, confirm the count or type the right number on this row "
        "(`quantity`, `quantity_unit` `EA`, `quantity_source`): what is typed there is what "
        "the row is priced at.",
        "after fix",
        signal="site:COUNT_SUMMED_OVER_VIEWS",
    ),
    _e(
        E.CHECK_COUNT_BELOW_OTHER_SIDE,
        "flag",
        "process_assets",
        "basis.domain.counted_items",
        "An engineer's count on the row that carries an opening's count leaves the opening (this "
        "row and the rows standing apart) with fewer than the photographs of the side that "
        "counts fewer show by themselves (`COUNTED_ITEMS`, EVAL_REPORT 123). The side that "
        "counts fewer is the floor: no two rooms share a window.",
        "`site:COUNT_BELOW_OTHER_SIDE` on the carrying row; `takeoff.inputs.counted_once` has "
        "the engineer's count and the photographs' count from each side.",
        "Check the count against the photographs of both sides and correct it, or leave it "
        "(the photographs counted something twice).",
        "after fix",
        signal="site:COUNT_BELOW_OTHER_SIDE",
    ),
    _e(
        E.CHECK_ROWS_COUNT_OVER_PROPERTY,
        "flag",
        "process_assets",
        "basis.domain.counted_items",
        "Rows of one opening that an engineer decided something about (a quantity, a class, a "
        "unit price, an age, a removal, a material) stand on their own counts, and together "
        "they count more than the property's count for the label (`COUNTED_ITEMS`, "
        "EVAL_REPORT 123): some may show the same windows or doors from the two sides of the "
        "wall. Nothing the engineer set is changed; the carrying row, if any, holds none.",
        "`site:ROWS_COUNT_OVER_PROPERTY` on each such row and on the carrying row.",
        "Link the rows that show the same openings (`same_item_as`), or correct their counts.",
        "after fix",
        signal="site:ROWS_COUNT_OVER_PROPERTY",
    ),
    _e(
        E.CHECK_COUNT_NOT_SUBTRACTED,
        "flag",
        "process_assets",
        "basis.domain.counted_items",
        "A row of a window, exterior door or garage door holds an engineer's quantity that is "
        "not a count (square feet, a traced shape, a fraction of a unit), so nothing could be "
        "taken out of the property's count for it (`COUNTED_ITEMS`, EVAL_REPORT 123): the "
        "openings it measures may be counted again on the row that carries the count.",
        "`site:COUNT_NOT_SUBTRACTED` on that row and on the carrying row; the carrying row's "
        "`takeoff.inputs.counted_once.not_subtracted` lists it.",
        "Correct the carrying row's count, or state the row's quantity as a count (`EA`).",
        "after fix",
        signal="site:COUNT_NOT_SUBTRACTED",
    ),
    _e(
        E.CHECK_COUNT_ROW_APART,
        "flag",
        "process_assets",
        "basis.domain.counted_items",
        "A window, exterior door or garage door row that an engineer decided something about "
        "(a quantity, a class, a unit price, an age, a removal, a material) stands on its own "
        "line with its own count, and the row that carries the property's count holds the rest "
        "(`COUNTED_ITEMS`, EVAL_REPORT 123). That rest assumes the row's openings are among "
        "those counted from the side the property is counted on; the carrying row's formula "
        "says so in words.",
        "`site:COUNT_ROW_APART:<the other row's photo group(s)>` on the row standing apart "
        "(naming the carrying row's group) and on the carrying row (naming the rows apart); "
        "`takeoff.inputs.counted_once.apart` on the carrying row lists each with its count and "
        "what the engineer decided.",
        "Leave it, or send `same_item_as` on the row standing apart if its decision is meant "
        "for every opening (put the decision on the carrying row instead), or `own_item: true` "
        "if its openings are not among the property's count.",
        "after fix",
        signal="site:COUNT_ROW_APART",
    ),
    _e(
        E.CHECK_FOLDED_ROW_DIFFERS,
        "flag",
        "process_assets",
        "basis.domain.counted_items",
        "A window, exterior door or garage door row Basis folded onto the row that carries the "
        "property's count reads another material or another class than that row "
        "(`COUNTED_ITEMS=once`, EVAL_REPORT 123): the opening is priced and classed as the "
        "carrying row reads it. The same window is often read as wood from inside and vinyl "
        "from outside; a row that is really other windows is priced wrong.",
        "`site:FOLDED_ROW_DIFFERS:<the other row's photo group(s)>` on the folded row and on "
        "the carrying row; `takeoff.inputs.folded_row_differs` on the folded row has each "
        "reading.",
        "Leave it (the same openings), correct the carrying row's material or class, or send "
        "`own_item: true` on the folded row (other openings, counted and priced on their own).",
        "after fix",
        signal="site:FOLDED_ROW_DIFFERS",
    ),
    _e(
        E.CHECK_OUTSIDE_ROOM_IN_SLICES,
        "flag",
        "reconcile_rooms; process_assets",
        "basis.vision.room_step; basis.domain.counted_items",
        "A room photographed from outside had more photographs than one call takes (ten; "
        "twenty with `ROOM_OUTSIDE_MODEL`), so the room step read it in `<n>` slices and kept, "
        "for each label, the largest slice's count. Outside, the slices are different walls "
        "of the building, so a count can be low by a whole wall's windows, doors or lights "
        "(EVAL_REPORT 121). The count is not changed.",
        "room `review_reason` `outside_slices:<n>`; at the assets review the same reason on "
        "every counted row of that room that holds a count of its own, and on the row that "
        "carries the count of a window, exterior door or garage door any of whose rows came "
        "from such a room, whichever side was counted (`takeoff.inputs.outside_slices` names "
        "the rows, groups and sides).",
        "Count the label against the room's photographs and type the count on the row "
        "(`quantity`) at the assets review: an engineer's count answers the flag (the record "
        "stays, the reason goes; a reset brings it back). Or correct the room's inventory at "
        "the rooms review.",
        "no",
        signal="outside_slices:",
    ),
    _e(
        E.CHECK_COUNT_UNTIED_VIEWS,
        "flag",
        "process_assets",
        "basis.domain.opening_sides",
        "With `COUNTED_SIDES=max`, an outside photo group named for no side of the building (a "
        "meter, a parking lot, a corner) shows a window, exterior door or garage door. Its "
        "count is not added: its openings are taken to be on the sides counted, which is wrong "
        "where it shows a wall no side's photo shows (EVAL_REPORT 191).",
        "`review_reasons` `site:COUNT_UNTIED_VIEWS:<groups>` on the row that carries the "
        "opening's count; `takeoff.inputs.counted_once.by_side.untied` names each group and "
        "the largest count of its photos.",
        "Check the named groups' photos against the sides counted; type the property's count "
        "on the row (`quantity`) if they show openings no side's photo shows.",
        "no",
        signal="site:COUNT_UNTIED_VIEWS",
    ),
    _e(
        E.CHECK_COUNT_VIEW_TIED,
        "flag",
        "process_assets",
        "basis.domain.opening_sides",
        "With `COUNTED_SIDES=max` and `COUNTED_SIDES_TIE=image_match`, a photo of an outside "
        "group named for no side (a parking lot, a meter) matched one side's photos by local "
        "image features (one side at the threshold of inliers, no other) and its count joins "
        "that side's largest count. Image matching cannot tell two identical walls apart "
        "(EVAL_REPORT 192).",
        "`review_reasons` `site:COUNT_VIEW_TIED:<group> -> <side>` on the row that carries the "
        "opening's count; `takeoff.inputs.counted_once.by_side.sides[].photos[]` marks the photo "
        "`tied_by: image_match` with its score and the named photo it matched, and "
        "`by_side.ties` keeps every photo asked about (tied, two sides or refused).",
        "Open the named group's photo beside the matched one; if it shows another side or two "
        "sides, type the property's count on the row (`quantity`).",
        "no",
        signal="site:COUNT_VIEW_TIED",
    ),
    # ------------------------------------------------------------------ COST
    _e(
        E.COST_YEAR_INDEX_MISSING,
        "flag",
        "process_assets",
        "basis.domain.cost_indices",
        "No cost index is loaded for the study's cost year (the store holds none and no "
        "fetcher supplied one); every priced row takes the latest loaded index with the "
        "assumption recorded (COST_INDICES.md section 4), and `summary.basis.cost_index` "
        "names the value to enter.",
        "`cost:YEAR_INDEX_MISSING` on every priced row; the takeoff inputs' "
        "`cost_year_assumption`; `summary.basis.cost_index.status` `missing`.",
        "Enter the year's RSMeans Historical Cost Index (`POST /v1/cost-indices`, or "
        "`python -m basis.costs.refresh enter`) or run the refresh job, then rerun the "
        "assets step.",
        "no",
        signal="cost:YEAR_INDEX_MISSING",
    ),
    _e(
        E.COST_YEAR_INDEX_CONVERTED,
        "flag",
        "process_assets",
        "basis.costs.indices",
        "The cost year's index is not a published RSMeans value but one converted from a "
        "public series (the BLS Producer Price Index) with the error band recorded "
        "(COST_INDICES.md section 11).",
        "`cost:YEAR_INDEX_CONVERTED` on every priced row; the takeoff inputs' "
        "`cost_year_conversion`; `summary.basis.cost_index.status` `converted`.",
        "Enter the year's published RSMeans Historical Cost Index; a manual entry outranks "
        "the converted value.",
        "no",
        signal="cost:YEAR_INDEX_CONVERTED",
    ),
    _e(
        E.COST_INDEX_DUPLICATE,
        "refusal",
        "POST /v1/cost-indices",
        "basis.api.routes.cost_indices",
        "The store's latest version of this source, series, year and region already "
        "carries the same value and citation; nothing is written twice.",
        PROBLEM,
        "Nothing to do; to revise a value, send the new value or citation (it becomes the "
        "next version).",
        "no",
        problem="duplicate-value",
    ),
    _e(
        E.COST_INDEX_SOURCE_UNAVAILABLE,
        "outcome",
        "python -m basis.costs.refresh",
        "basis.costs.refresh",
        "A configured source was not asked: fetching is off (`COST_INDEX_FETCH`) or the "
        "source lacks its credentials (the RSMeans API without a subscription).",
        "A `cost_index_runs` row with status `skipped` and the reason in `detail.reason`.",
        "Turn fetching on or configure the source; or enter the value manually.",
        "no",
    ),
    _e(
        E.COST_INDEX_FETCH_FAILED,
        "outcome",
        "python -m basis.costs.refresh",
        "basis.costs.refresh",
        "A fetcher raised or returned no value for a wanted year (network, timeout, an "
        "unexpected document); the store is unchanged for that source.",
        "A `cost_index_runs` row with status `failed` and the errors in `failures`; the "
        "job's exit status 1.",
        "Retry (the next scheduled run does); the failures name the year and the cause.",
        "yes",
    ),
    _e(
        E.COST_LOCATION_STATE_MISMATCH,
        "flag",
        "process_assets",
        "basis.domain.measurements",
        "The study's ZIP (intake or appraisal) has a city row in the location table, but under "
        "another state than the subject's; the row is not used and the next candidate (the "
        "state's mean) prices the study (EVAL_REPORT 86, 89).",
        "`cost:LOCATION_STATE_MISMATCH` on every priced row; the takeoff's location source "
        "names the ZIP, the table's state and the subject's.",
        "Check the property's ZIP and state on the intake; correct the one that is wrong and "
        "rerun the assets step.",
        "no",
        signal="cost:LOCATION_STATE_MISMATCH",
    ),
    _e(
        E.COST_MATERIAL_ASSUMED,
        "flag",
        "process_assets",
        "basis.domain.cost_table",
        "The cost table prices the component's label by material (its row lists the materials "
        "its cost line is for) and the component's material was not identified (none, "
        "`unknown` or `other`); the row is priced on the label's row and the material that row "
        "assumes (EVAL_REPORT 117, docs/api/COST_MATERIALS.md).",
        "`cost:MATERIAL_ASSUMED` on the asset; the cost trail's `base.material_match` "
        "`assumed` with `base.materials` (what was assumed) and `base.assumption`.",
        "Confirm the material: correct it at the components review (the next revision prices "
        "the row for it), or set the unit price at the assets review; approving the assets "
        "review as it is accepts the assumption.",
        "no",
        signal="cost:MATERIAL_ASSUMED",
    ),
    _e(
        E.COST_MATERIAL_ROW_MISSING,
        "flag",
        "process_assets",
        "basis.domain.cost_table",
        "The component's material is identified and the cost table has no row for its label "
        "in that material (the table prices the label in other materials only). Another "
        "material's price is a substitute value, so the row is left unpriced "
        "(`COST_MATERIALS=strict`, the default; EVAL_REPORT 117).",
        "`cost:MATERIAL_ROW_MISSING` on the asset; the cost row has no amounts and its source "
        "names the material and the materials the table prices; the result's `blockers` list "
        "`cost_material` and the allocation is withheld.",
        "Set the unit price at the assets review (the cost book's line for the material), or "
        "correct the material at the components review; an operator can add the material's "
        "row to the cost table for the studies that follow.",
        "after fix",
        signal="cost:MATERIAL_ROW_MISSING",
    ),
    _e(
        E.COST_MATERIAL_MISMATCH,
        "flag",
        "process_assets",
        "basis.domain.cost_table",
        "`COST_MATERIALS=flag` only: the component's material is identified, the cost table "
        "has no row for its label in that material, and the label's row (another material's "
        "cost line) priced it (EVAL_REPORT 117).",
        "`cost:MATERIAL_MISMATCH` on the asset; the cost trail's `base.material_match` `other` "
        "with `base.material` (the component's) and `base.materials` (the row's).",
        "Set the unit price at the assets review, or correct the material at the components "
        "review.",
        "no",
        signal="cost:MATERIAL_MISMATCH",
    ),
    _e(
        E.COST_ENGINEER_MATERIAL_NOT_PRICED,
        "flag",
        "process_assets",
        "basis.activities.process_assets",
        "One item is seen in several rows that share one quantity (the roof in three photo "
        "groups). An engineer set the material on one of them, another row carries the "
        "quantity (it holds an engineer's quantity, or an engineer's decision and the carry "
        "from the revision before), and that row's material is a different one. The item is "
        "priced and printed as the carrying row's material, so the engineer's material on the "
        "other row changes neither (`ROW_ORDER=stable`; EVAL_REPORT 118.10, "
        "docs/api/REVISIONS.md section 8).",
        "`cost:ENGINEER_MATERIAL_NOT_PRICED` on both assets; each row's takeoff inputs "
        "`material_not_priced` names the other row's photo group and the two materials in "
        "words.",
        "Decide what the item is: correct the material of the carrying row at the components "
        "review, or clear or change it on the other row. The flag goes when the two agree or "
        "the other row's material is no longer an engineer's; approving the assets review as "
        "it is accepts the carrying row's material.",
        "no",
        signal="cost:ENGINEER_MATERIAL_NOT_PRICED",
    ),
    # ------------------------------------------------------------------ REPORT
    _e(
        E.REPORT_NOT_AN_EXPORT,
        "error",
        "export_report",
        "basis.report.model",
        "The document given to the report is not a study export (`format` is not "
        "`basis-export/2`).",
        "`ReportError: not a study export: ... [BASIS-REPORT-001]`.",
        "Pass the export JSON the export step wrote (`rev-<n>.json`).",
        "no",
        temporal_type="ReportError",
    ),
    _e(
        E.REPORT_NOT_PRODUCED,
        "error",
        "export_report",
        "basis.report.model",
        "The export's allocation was withheld (`summary.basis.allocation` is null; "
        "`summary.basis.missing` names why: the intake, the cost index, repricing, an "
        "unreconciled replacement cost): there is nothing to report.",
        "`ReportError: the allocation was withheld (missing: ...) [BASIS-REPORT-002]`; no PDF and "
        "no schedule are written, and `export.written` records the skip.",
        "Resolve what `missing` names (the intake, a reprice, the reconciliation), approve "
        "again, export again.",
        "after fix",
        temporal_type="ReportError",
    ),
    _e(
        E.REPORT_TOTALS_DO_NOT_TIE,
        "error",
        "export_report",
        "basis.report.model",
        "A report total does not tie to the cent: the items, classes, categories or schedule "
        "against the depreciable basis, or price plus capitalized costs less land against it.",
        "`ReportError: ... [BASIS-REPORT-003]`; nothing is written, so a schedule with a broken "
        "total never ships.",
        "A defect in the allocation or the report: file it with the export JSON.",
        "no",
        temporal_type="ReportError",
    ),
    _e(
        E.REPORT_ASSET_UNACCOUNTED,
        "error",
        "export_report",
        "basis.report.model",
        "An export asset is on no report line or on two (or an allocated asset is not in the "
        "export).",
        "`ReportError: assets not on exactly one line ... [BASIS-REPORT-004]`.",
        "A defect: file it with the export JSON.",
        "no",
        temporal_type="ReportError",
    ),
    _e(
        E.REPORT_RENDER_FAILED,
        "error",
        "export_report",
        "basis.report.render",
        "The PDF template did not compile (Typst raised).",
        "`ReportError: the report did not render: ... [BASIS-REPORT-005]`.",
        "A template defect: file it with the export JSON and the template version.",
        "no",
        temporal_type="ReportError",
    ),
    _e(
        E.REPORT_NOT_FOUND,
        "refusal",
        "GET /v1/studies/{id}/report",
        "basis.api.routes.report",
        "No report for the study and revision: nothing exported yet, or the files are missing "
        "from storage. (An export that skipped the report answers with the skip's own code, "
        "usually BASIS-REPORT-002.)",
        "404 `not-found` with the code.",
        "Approve the assets review so the export runs; for missing bytes, export again.",
        "after fix",
        problem="not-found",
    ),
    _e(
        E.REPORT_NOT_SIGNABLE,
        "refusal",
        "`POST .../report/sign`, `GET .../report/preview`",
        "basis.api.routes.report",
        "The study's current revision has no report to sign or preview: it was not exported "
        "yet, its export skipped the report, or the study is archived.",
        "409 `conflict` with the code and the reason; nothing is written.",
        "Approve the assets review so the export runs (or resolve what the skip names), then "
        "preview and sign.",
        "after fix",
        problem="conflict",
    ),
    _e(
        E.REPORT_INPUTS_MISSING,
        "refusal",
        "`POST .../report/sign`",
        "basis.api.routes.report",
        "A final report needs the firm profile and the study's report answers; one or both are "
        "not saved.",
        "409 `conflict` naming the missing inputs (`firm`, `study`); nothing is written.",
        "An owner saves the firm profile (`PUT /v1/orgs/{id}/profile`), an engineer the "
        "answers (`PUT .../report-answers`); preview again and sign.",
        "after fix",
        problem="conflict",
    ),
    _e(
        E.REPORT_ALREADY_SIGNED,
        "refusal",
        "`POST .../report/sign`",
        "basis.api.routes.report",
        "The revision's report is already signed; a signature is never replaced.",
        "409 `conflict`; the existing signature stands (`GET .../report/state`).",
        "None for this revision. Reopening the study makes a new revision, which is signed on "
        "its own.",
        "no",
        problem="conflict",
    ),
    _e(
        E.REPORT_CHANGED,
        "refusal",
        "`POST .../report/sign`",
        "basis.api.routes.report",
        "The report rendered now differs from the preview the engineer reviewed "
        "(`reviewed_sha256`): an input or the export changed since.",
        "412 `precondition-failed`; the response's `ETag` is the current preview's sha256. "
        "Nothing is signed.",
        "Open the preview again, review it, and sign with its `ETag`.",
        "yes",
        problem="precondition-failed",
    ),
    _e(
        E.REPORT_PROFILE_PRECONDITION_FAILED,
        "refusal",
        "`PUT /v1/orgs/{id}/profile`",
        "basis.api.routes.report",
        "The `If-Match` entity tag is not the profile's current one, or `If-Match: *` on a "
        "firm with no profile.",
        "412 `precondition-failed`; the response's `ETag` is the current tag. Nothing was written.",
        "Read the profile again, reapply the change, and send the new `ETag` as `If-Match`.",
        "yes",
        problem="precondition-failed",
    ),
    _e(
        E.REPORT_ANSWERS_PRECONDITION_FAILED,
        "refusal",
        "`PUT .../report-answers`",
        "basis.api.routes.report",
        "The `If-Match` entity tag is not the answers' current one, or `If-Match: *` on a "
        "study with no answers.",
        "412 `precondition-failed`; the response's `ETag` is the current tag. Nothing was written.",
        "Read the answers again, reapply the change, and send the new `ETag` as `If-Match`.",
        "yes",
        problem="precondition-failed",
    ),
    _e(
        E.REPORT_PROFILE_NOT_FOUND,
        "refusal",
        "`GET /v1/orgs/{id}/profile`",
        "basis.api.routes.report",
        "The firm has no profile yet.",
        "404 `not-found` with the code.",
        "An owner saves it with `PUT /v1/orgs/{id}/profile`.",
        "after fix",
        problem="not-found",
    ),
    _e(
        E.REPORT_SIGNER_DETAILS_MISSING,
        "refusal",
        "`POST .../report/sign`",
        "basis.api.routes.report",
        "The signer has saved no signer details (their name, credentials and license) and the "
        "signing names none, or the deployment requires saved details "
        "(`REPORT_SIGNER_DETAILS_REQUIRED`). A report is signed with the signer's own details, "
        "never the firm's.",
        "409 `conflict` with the code; nothing is signed.",
        "The signer saves their details once in their account (`PUT /v1/me/signer`), opens "
        "the preview again (it now names them) and signs.",
        "after fix",
        problem="conflict",
    ),
    _e(
        E.REPORT_SIGNER_DETAILS_MISMATCH,
        "refusal",
        "`POST .../report/sign`",
        "basis.api.routes.report",
        "The signing sent an `engineer` whose name, credentials or license differ from the "
        "signer's saved details, which are what the report prints.",
        "409 `conflict` with the code; nothing is signed.",
        "Sign with the saved details (send them, or leave `engineer` out), or change the saved "
        "details first (`PUT /v1/me/signer`), open the preview again and sign.",
        "after fix",
        problem="conflict",
    ),
    _e(
        E.REPORT_SIGNER_PRECONDITION_FAILED,
        "refusal",
        "`PUT /v1/me/signer`",
        "basis.api.routes.signer",
        "The `If-Match` entity tag is not the signer details' current one, or `If-Match: *` "
        "while none are saved.",
        "412 `precondition-failed`; the response's `ETag` is the current tag. Nothing was written.",
        "Read the details again, reapply the change, and send the new `ETag` as `If-Match`.",
        "yes",
        problem="precondition-failed",
    ),
    # ------------------------------------------------------------------ INF
    _e(
        E.INF_WORKER_CONFIG,
        "error",
        "worker start-up",
        "basis.worker.main",
        "A model the configured pipeline calls has no configured provider, or the embedding "
        "model cannot load: the worker refuses to start.",
        "The worker exits; its last log "
        "line names the models and the settings (`[BASIS-INF-001]`).",
        "Configure the provider or the model setting named, redeploy.",
        "no",
    ),
    _e(
        E.INF_RELAY_REFUSED,
        "error",
        "the outbox relay",
        "basis.relay.delivery",
        "The workflow's validator refused a decision the API had recorded ("
        + E.WF_INVALID_DECISION
        + "); the refusal is final.",
        "Relay log `outbox message refused by its consumer` "
        "with `error_code`; the outbox row is `delivered` with `last_error`.",
        "Decide again on the current stage and revision.",
        "no",
    ),
    _e(
        E.INF_RELAY_DEAD,
        "error",
        "the outbox relay",
        "basis.relay.delivery",
        "A message failed `RELAY_MAX_ATTEMPTS` deliveries (Temporal unreachable for long).",
        "Outbox row `status = dead` with `last_error`; relay log with `error_code`.",
        "Operator: re-arm the row (`python -m basis.admin`) once Temporal is back.",
        "after fix",
    ),
    _e(
        E.INF_HEARTBEAT_WRITE,
        "error",
        "the worker and the relay, every heartbeat",
        "basis.ops.heartbeat",
        "The process could not write its `service_heartbeats` row (database unreachable, or "
        "migration 0019 not applied). The process keeps running and retries on the next beat.",
        "Log line with `error_code`; `GET /v1/ops/health` reports the worker or relay "
        "`down` once the last heartbeat is older than its validity.",
        "Check the database and run `alembic upgrade head`.",
        "yes",
    ),
    # ------------------------------------------------------------------ RETENTION
    _e(
        E.RETENTION_PURGED,
        "outcome",
        "`python -m basis.retention purge`",
        "basis.retention.purge",
        "A completed or archived study older than its firm's `retention_days` had its uploaded "
        "files, pages, analyses and model payloads deleted from storage; the export, the signed "
        "report, every database row and the timeline were kept.",
        "`study.purged` on the timeline (`detail`: objects deleted and kept, bytes); "
        "`studies.purged_at`; the job's JSON line.",
        "Nothing: the rule worked. To undo within the bucket's noncurrent-version window, "
        "copy the versions back (infra/staging/RUNBOOK.md 2.4).",
        "no",
    ),
    _e(
        E.RETENTION_OBJECT_MISSING,
        "outcome",
        "`python -m basis.retention purge`",
        "basis.retention.purge",
        "A document or page row of a purged study named an object that was already gone from "
        "storage (deleted by hand, or by a lifecycle rule) before the purge ran.",
        "Log line with `error_code` and the URI; `detail.missing` on the `study.purged` event.",
        "Nothing for the purge (its outcome is the same). Check who deleted the object if it "
        "should have been there.",
        "no",
    ),
    _e(
        E.RETENTION_DELETE_FAILED,
        "error",
        "`python -m basis.retention purge`",
        "basis.retention.purge",
        "Storage refused or failed to delete one of the study's objects (permissions, an outage). "
        "The study is not marked purged; nothing is recorded on its timeline.",
        "Log line with `error_code`, the study and the URI; the job's JSON line `status: "
        "failed`; exit status 1.",
        "Fix the storage access and run the job again: it lists the remaining objects and "
        "finishes the study.",
        "yes",
    ),
    # ------------------------------------------------------------------ ALERT
    _e(
        E.ALERT_STUDY_FAILED,
        "outcome",
        "`record_failure`",
        "basis.db.repositories.alert",
        "A stage failed (`stage.failed`) and an alert for the operator was enqueued in the same "
        "transaction: one `alerts` row keyed by the failure, one `notification` outbox row of "
        "`type: alert`, which the relay renders and hands to the email sender.",
        "`alerts` row (`kind = study_failed`); the relay's log when it is sent; the email.",
        "Read the study's timeline (`event_type=stage.failed`), fix the cause, `POST "
        "/v1/studies/{id}/retry`.",
        "no",
    ),
    _e(
        E.ALERT_HEARTBEAT_STALE,
        "error",
        "the relay's heartbeat check (`ALERT_CHECK_SECONDS`)",
        "basis.notify.heartbeats",
        "No heartbeat of a service (worker, relay) is younger than `ALERT_HEARTBEAT_STALE_SECONDS`: "
        "the process died, hangs, or cannot reach the database. One alert per stale period "
        "(keyed by the last heartbeat seen); a new one only after the service came back and "
        "went stale again.",
        "`alerts` row (`kind = heartbeat_stale`, `service`); the relay's log with `error_code`; "
        "the email; `GET /v1/ops/health` reports the service `down`.",
        "Check the process (Cloud Run worker pool instances, container logs) and the database; "
        "restart it. Nothing to reset: the next stale period raises its own alert.",
        "no",
    ),
    _e(
        E.ALERT_EMAIL_FAILED,
        "error",
        "the outbox relay (an `alert` notification)",
        "basis.relay.delivery",
        "The email sender failed to send an alert: transient (the relay retries with backoff) "
        "or final (the recipient was refused; the outbox row is `dead`).",
        "Relay log with `error_code`; the outbox row's `last_error` and `status`.",
        "Fix the sender's configuration or the recipient (`ALERT_EMAIL_TO`) and requeue the dead "
        "row (S2_RUNBOOK section 5); the alert itself is still in `alerts`.",
        "automatic",
    ),
    _e(
        E.ALERT_NO_RECIPIENT,
        "outcome",
        "the outbox relay (an `alert` notification)",
        "basis.relay.delivery",
        "`ALERT_EMAIL_TO` is not set: the rendered alert was written to the relay's log at WARNING "
        "and the outbox row marked delivered. Nobody was emailed.",
        "Relay log line `alert (no ALERT_EMAIL_TO)` with the subject and text.",
        "Set `ALERT_EMAIL_TO` on the relay so alerts reach someone.",
        "no",
    ),
    _e(
        E.ALERT_CAPTURE_BLOCKED,
        "outcome",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.runner",
        "A block signal (BASIS-CAPTURE-001 to 004) opened the capture breaker: every capture "
        "waits until the breaker's time and resumes on its own. One alert per trip, keyed by the "
        "trip number and the time it opened; a second signal while it is open raises none.",
        "`alerts` row (`kind = capture_blocked`); the email; `GET /v1/ops/health` "
        "`property_capture.breaker`.",
        "Open the incident's evidence (`GET /v1/ops/capture-incidents`) and read what the page "
        "said. Nothing to reset: the breaker closes after its wait, which doubles on each "
        "consecutive trip. Set `PROPERTY_CAPTURE=false` to stop captures altogether.",
        "no",
    ),
    # ------------------------------------------------------------------ CLIENT
    _e(
        E.CLIENT_ERROR_RECORDED,
        "outcome",
        "`POST /v1/client-errors`",
        "basis.api.routes.client_errors",
        "The web app reported an error a user hit in the browser (an uncaught exception, a "
        "rejected promise, a failed API call, a `console.error`, an explicit report) and the "
        "API stored it with everything the client knew: the user, firm, study, screen, the "
        "last actions, the stack, the failed request's status, code and request id, the build "
        "and the browser (docs/api/CLIENT_ERRORS.md).",
        "A `client_errors` row (`GET /v1/ops/client-errors`, operators); a `client.error` "
        "timeline event when the error names a study the reporter can see; the API log line "
        "`client error recorded` with `client_error_id`, `kind`, the client's `error_code` and "
        "`client_request_id`.",
        "Diagnose from the record: the event's `http.request_id` finds the server log of the "
        "failed request, the breadcrumbs say what the user did, the stack says where. Fix the "
        "bug; the record stays until the client-error retention purge.",
        "no",
    ),
    _e(
        E.CLIENT_ERROR_PURGED,
        "outcome",
        "`python -m basis.retention purge-client-errors`",
        "basis.retention.client_errors",
        "Browser error records older than `CLIENT_ERRORS_RETENTION_DAYS` (180) were deleted: "
        "they are operational data about the application, kept long enough to diagnose a bug "
        "a firm reports late, not client files, so the firm's retention rule does not apply.",
        "The purge's JSON summary line (`deleted`, `cutoff`); the `client.error` timeline "
        "events stay (the timeline is append-only).",
        "Nothing; raise `CLIENT_ERRORS_RETENTION_DAYS` on the job if records are needed longer.",
        "no",
    ),
    _e(
        E.INF_EMAIL_FAILED,
        "error",
        "the outbox relay, sending an invitation email",
        "basis.relay.delivery",
        "The email sender (`EMAIL_PROVIDER`) failed or refused the invitation email: SMTP "
        "unreachable, authentication refused, the recipient rejected (docs/api/FIRMS.md).",
        "Relay log `invitation email failed` with `error_code`; the invitation's `email_error` "
        "and `delivery: failed` in `GET /v1/orgs/{org_id}/invitations`; the outbox row retried "
        "with backoff, `dead` after `RELAY_MAX_ATTEMPTS` or at once for a rejected recipient.",
        "Fix the sender configuration or the address; revoke and invite again (a new "
        "invitation is a new email). The invitee can still accept in the app meanwhile.",
        "yes",
    ),
    # ------------------------------------------------------------------ DEMO
    _e(
        E.DEMO_REQUEST_RECORDED,
        "outcome",
        "`POST /v1/demo-requests`",
        "basis.api.routes.demo_requests",
        "A visitor to the public site asked for a demo (name, work email, company, role, an "
        "optional note) and the API stored it and queued one notification email "
        "(docs/api/DEMO_REQUESTS.md).",
        "A `demo_requests` row (`GET /v1/ops/demo-requests`, operators); a `notification` "
        "outbox row of `type: demo_request`; the API log line `demo request recorded` with "
        "`demo_request_id` and the role (no name, email or note in the log).",
        "Follow up with the visitor; the row stays until the demo-request retention purge.",
        "no",
    ),
    _e(
        E.DEMO_REQUEST_DUPLICATE,
        "outcome",
        "`POST /v1/demo-requests`",
        "basis.api.routes.demo_requests",
        "The same email asked for a demo again within ten minutes (a double click, a resubmit, "
        "a retry after a lost response): the API answered with the first request's id, "
        "stored nothing new and queued no second email.",
        "202 with the first request's `id`; the API log line `demo request duplicate` with "
        "`demo_request_id`.",
        "Nothing. A request after the window is stored and emailed as a new one.",
        "no",
    ),
    _e(
        E.DEMO_REQUEST_TRAPPED,
        "outcome",
        "`POST /v1/demo-requests`",
        "basis.api.routes.demo_requests",
        "The form's hidden `website` field (a spam trap people never see) was filled in: the "
        "API answered exactly as for a stored request and stored nothing.",
        "202 with an id that names no row; the API log line `demo request trapped` with the "
        "client address (nothing the sender typed).",
        "Nothing for a bot. If a real visitor reports a lost request, their browser filled the "
        "hidden field: ask them to send it again.",
        "no",
    ),
    _e(
        E.DEMO_REQUEST_NO_RECIPIENT,
        "outcome",
        "the outbox relay (a `demo_request` notification)",
        "basis.relay.delivery",
        "`DEMO_REQUEST_NOTIFY_EMAIL` is not set on the relay: the demo request was stored but "
        "nobody was emailed, and the outbox row was marked delivered.",
        "Relay log line `demo request not emailed` at WARNING with `demo_request_id`; the "
        "request's `notify_error` in `GET /v1/ops/demo-requests`.",
        "Set `DEMO_REQUEST_NOTIFY_EMAIL` on the relay; read the requests stored meanwhile in "
        "`GET /v1/ops/demo-requests`.",
        "no",
    ),
    _e(
        E.DEMO_REQUEST_EMAIL_FAILED,
        "error",
        "the outbox relay, sending a demo request's email",
        "basis.relay.delivery",
        "The email sender (`EMAIL_PROVIDER`) failed or refused the demo request's notification: "
        "SMTP unreachable, authentication refused, the recipient rejected. The visitor's "
        "request was answered and stored before; only the email is late.",
        "Relay log `demo request email failed` with `error_code`; the request's `notify_error` "
        "in `GET /v1/ops/demo-requests`; the outbox row retried with backoff, `dead` after 50 "
        "attempts or at once for a rejected recipient.",
        "Fix the sender configuration or `DEMO_REQUEST_NOTIFY_EMAIL`; the request is in "
        "`GET /v1/ops/demo-requests` meanwhile.",
        "automatic",
    ),
    _e(
        E.DEMO_REQUEST_PURGED,
        "outcome",
        "`python -m basis.retention purge-demo-requests`",
        "basis.retention.demo_requests",
        "Demo requests older than `DEMO_REQUESTS_RETENTION_DAYS` (365) were deleted: they are "
        "a visitor's contact details, kept long enough to follow up and to recognise a "
        "returning firm, and no longer.",
        "The purge's JSON summary line (`deleted`, `cutoff`).",
        "Nothing; a firm that became a customer is in the firm records, not here.",
        "no",
    ),
    # ------------------------------------------------------------------ CAPTURE
    _e(
        E.CAPTURE_UNUSUAL_TRAFFIC,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.signals",
        "The imagery site answered with its unusual-traffic page (a `/sorry/` address or the page text) instead of the map: it believes the traffic is automated. A block signal: the breaker opens.",
        "The capture's `study_events` row `capture.paused` (`code`, `detail.evidence` the screenshot, HTML and page record under the capture's files); the `capture_incidents` row for the code (count, first and last seen, last study, last evidence); the capture worker's log line `capture signal` with `error_code`; one `capture_blocked` alert per breaker trip.",
        "Nothing for the engineer: the capture waits and resumes when the breaker closes. Operator: read the evidence; if it repeats after each wait, lower the caps or turn `PROPERTY_CAPTURE` off.",
        "automatic",
    ),
    _e(
        E.CAPTURE_RECAPTCHA,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.signals",
        "The page carries a reCAPTCHA challenge. Basis never answers one. A block signal: the breaker opens.",
        "The capture's `study_events` row `capture.paused` (`code`, `detail.evidence` the screenshot, HTML and page record under the capture's files); the `capture_incidents` row for the code (count, first and last seen, last study, last evidence); the capture worker's log line `capture signal` with `error_code`; one `capture_blocked` alert per breaker trip.",
        "Nothing for the engineer: the capture waits and resumes when the breaker closes. Operator: read the evidence; if it repeats after each wait, lower the caps or turn `PROPERTY_CAPTURE` off.",
        "automatic",
    ),
    _e(
        E.CAPTURE_WALL,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.signals",
        "The page went to a consent or sign-in wall (`consent.` or `accounts.` host, or the page asks to sign in or accept) instead of the map. A block signal: the breaker opens.",
        "The capture's `study_events` row `capture.paused` (`code`, `detail.evidence` the screenshot, HTML and page record under the capture's files); the `capture_incidents` row for the code (count, first and last seen, last study, last evidence); the capture worker's log line `capture signal` with `error_code`; one `capture_blocked` alert per breaker trip.",
        "Nothing for the engineer: the capture waits and resumes when the breaker closes. Operator: read the evidence; if it repeats after each wait, lower the caps or turn `PROPERTY_CAPTURE` off.",
        "automatic",
    ),
    _e(
        E.CAPTURE_RATE_LIMITED,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.signals",
        "HTTP 429 on the main document or on an imagery or data host. A 429 from the site's feedback or survey endpoints is ignored (EVAL_REPORT 98: their quota is shared by every anonymous visitor). A block signal: the breaker opens.",
        "The capture's `study_events` row `capture.paused` (`code`, `detail.evidence` the screenshot, HTML and page record under the capture's files); the `capture_incidents` row for the code (count, first and last seen, last study, last evidence); the capture worker's log line `capture signal` with `error_code`; one `capture_blocked` alert per breaker trip.",
        "Nothing for the engineer: the capture waits and resumes when the breaker closes. Operator: read the evidence; if it repeats after each wait, lower the caps or turn `PROPERTY_CAPTURE` off.",
        "automatic",
    ),
    _e(
        E.CAPTURE_BLANK_RENDER,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.signals",
        "The view rendered blank or black (almost one colour) after the wait for imagery: the GPU or WebGL failed, or the imagery did not stream. Not a block signal; the capture fails and the engineer may start it again.",
        "The capture's status `failed` with this `code`; the `capture.failed` timeline event; the `capture_incidents` row; the worker's log line with `error_code`; the evidence beside the capture's files.",
        "Run it again; if every view is blank, check the worker's Chromium flags (`CAPTURE_CHROMIUM_ARGS`) and that WebGL is available.",
        "after fix",
    ),
    _e(
        E.CAPTURE_NO_PLACE,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.runner",
        "The address search found no place: the page did not move to a place (no `@lat,lon` in its address) within the wait, or it moved to the no-place spot at latitude 0 near longitude 0 (open ocean), where a search that finds nothing leaves the camera.",
        "The capture's status `failed` with this `code`; the `capture.failed` timeline event; the `capture_incidents` row; the worker's log line with `error_code`; the evidence beside the capture's files.",
        "The engineer corrects the address or drops the pin on the house (`PUT .../property/pin` with `lat`/`lon`) and starts the capture again.",
        "after fix",
    ),
    _e(
        E.CAPTURE_TIMEOUT,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.runner",
        "A page load or the wait for imagery took longer than its limit (`CAPTURE_PAGE_TIMEOUT_S`).",
        "The capture's status `failed` with this `code`; the `capture.failed` timeline event; the `capture_incidents` row; the worker's log line with `error_code`; the evidence beside the capture's files.",
        "Run it again; if it repeats, read the evidence: a slow network or a page that changed.",
        "after fix",
    ),
    _e(
        E.CAPTURE_BROWSER_CRASH,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.runner",
        "The browser closed or crashed during the capture (a renderer crash, out of memory, a killed process).",
        "The capture's status `failed` with this `code`; the `capture.failed` timeline event; the `capture_incidents` row; the worker's log line with `error_code`; the evidence beside the capture's files.",
        "Run it again; if it repeats, check the worker's memory and the browser log.",
        "after fix",
    ),
    _e(
        E.CAPTURE_BREAKER_OPEN,
        "outcome",
        "the capture worker, or `POST .../property/captures`",
        "basis.capture.governor",
        "A capture was due while the breaker is open after a block signal: it waits until the "
        "breaker's time (a durable timer in its workflow) and resumes on its own.",
        "The capture's status `waiting` with `resume_at`; `capture.paused` on the timeline; the "
        "`capture_incidents` row; `GET /v1/ops/health` `property_capture.breaker`.",
        "Nothing; it resumes. The engineer sees that pictures are paused and when they resume.",
        "automatic",
    ),
    _e(
        E.CAPTURE_CAPS_SPENT,
        "outcome",
        "the capture worker",
        "basis.capture.governor",
        "The hourly or daily cap on page loads or camera moves is spent "
        "(`CAPTURE_LOADS_PER_HOUR`, `CAPTURE_LOADS_PER_DAY`, `CAPTURE_MOVES_PER_HOUR`): the "
        "capture waits until the oldest navigation in the window ages out.",
        "The capture's status `waiting` with `resume_at`; `capture.paused`; the incident row; "
        "`GET /v1/ops/health` `property_capture.used`.",
        "Nothing; it resumes. Raise a cap only with a measurement behind it.",
        "automatic",
    ),
    _e(
        E.CAPTURE_GAVE_UP,
        "error",
        "the capture workflow",
        "basis.capture.workflow",
        "The capture waited longer than `CAPTURE_MAX_WAIT_HOURS` in all (breaker or caps) and "
        "stopped waiting.",
        "The capture's status `failed` with this code; `capture.failed`; the incident row.",
        "Start the capture again once `GET /v1/ops/health` shows the breaker closed.",
        "after fix",
    ),
    _e(
        E.CAPTURE_COMPLETED,
        "outcome",
        "the capture worker",
        "basis.capture.runner",
        "Every planned view was taken and stored with its camera, date and pixel size.",
        "The capture's status `succeeded`; `capture.completed` on the timeline; the views.",
        "Nothing.",
        "no",
    ),
    _e(
        E.CAPTURE_OFF,
        "refusal",
        "`POST .../property/captures`",
        "basis.api.routes.property",
        "Property pictures are turned off on this deployment (`PROPERTY_CAPTURE=false`; "
        "`GET /v1/capabilities` says `property_capture: false`).",
        "409 `capture-off`.",
        "An operator turns the setting on; until then the app does not offer it.",
        "no",
        problem="capture-off",
    ),
    _e(
        E.CAPTURE_IN_PROGRESS,
        "refusal",
        "`POST .../property/captures`",
        "basis.api.routes.property",
        "A capture of this study is already queued, waiting or running (one at a time per study).",
        "409 `capture-in-progress` naming the capture.",
        "Wait for it; its status says when it resumes.",
        "yes",
        problem="capture-in-progress",
    ),
    _e(
        E.CAPTURE_NO_ADDRESS,
        "refusal",
        "`POST .../property/captures`",
        "basis.api.routes.property",
        "The study has no property pin: neither an address nor a point to look at.",
        "422 `capture-no-address`.",
        "`PUT .../property/pin` with the address (or `lat`/`lon`), then start the capture.",
        "after fix",
        problem="capture-no-address",
    ),
    _e(
        E.CAPTURE_PIN_PRECONDITION_FAILED,
        "refusal",
        "`PUT .../property/pin`",
        "basis.api.routes.property",
        "`If-Match` names a version of the pin that is no longer current: someone else moved or "
        "confirmed it.",
        "412 `precondition-failed` with the current `ETag`.",
        "Read the pin again, reapply the change and send the new `ETag`.",
        "yes",
        problem="precondition-failed",
    ),
    _e(
        E.CAPTURE_UNAVAILABLE,
        "refusal",
        "`POST .../property/captures`",
        "basis.api.routes.property",
        "The capture's workflow could not be started: the workflow service did not answer. The "
        "capture row is marked failed with this code so nothing is left queued.",
        "503 `service-unavailable` with `Retry-After`.",
        "Retry after `Retry-After`.",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.CAPTURE_HISTORY_UNAVAILABLE,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.runner",
        "The historical views could not be taken: the viewer showed no history control, or "
        "stepping through its dates read no date. The capture still completes with today's "
        "views; nothing else is lost.",
        "A note on the capture (`notes`, part `history`); the `capture.part_failed` timeline "
        "event; the `capture_incidents` row; the worker's log line with `error_code`; the "
        "evidence beside the capture's files.",
        "If it repeats on every capture, the viewer's history control changed: read the "
        "evidence's page record and adjust `basis.capture.playwright_browser`.",
        "after fix",
    ),
    _e(
        E.CAPTURE_STREET_NO_COVERAGE,
        "outcome",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.street",
        "Street-level pictures were asked for (`CAPTURE_STREET_VIEW`) and the page named no "
        "panorama near the property. The capture still completes with its other views.",
        "A note on the capture (`notes`, part `street`); the `capture.part_failed` timeline "
        "event; the `capture_incidents` row; the worker's log line with `error_code`; the "
        "evidence beside the capture's files.",
        "Nothing to fix where there is no coverage. If it happens where coverage exists, read "
        "the evidence's failed responses: the panorama lookup answered an error "
        "(EVAL_REPORT 99).",
        "no",
    ),
    _e(
        E.CAPTURE_STREET_REFUSED,
        "error",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.street",
        "The street-level panorama was refused or rendered black: its imagery tiles answered "
        "HTTP 401/403 or its lookup a server error (5xx), or the frame was black (EVAL_REPORT "
        "99: every headless attempt; 99.1: a headed browser renders it, so street level needs "
        "CAPTURE_HEADLESS=false). Not a block signal, no retry; the capture still "
        "completes with its other views.",
        "A note on the capture (`notes`, part `street`); the `capture.part_failed` timeline "
        "event; the `capture_incidents` row; the worker's log line with `error_code`; the "
        "evidence beside the capture's files.",
        "Leave `CAPTURE_STREET_VIEW` off until a headless approach is shown to render "
        "(EVAL_REPORT 99).",
        "no",
    ),
    _e(
        E.CAPTURE_DATE_UNREAD,
        "outcome",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.imagery_date",
        "A view's imagery date could not be read from the viewer's status bar (no text "
        "reader installed, the reader failed, or no date in what it read). The view is "
        "stored with `imagery_date` null and the reason in `imagery_date_note`; a measurement "
        "on it is then undated.",
        "`imagery_date_note` on the view; the `capture_incidents` row (one per capture); the "
        "worker's log line with `error_code`.",
        "Install tesseract on the capture worker or set `CAPTURE_TESSERACT`; if it is "
        "installed, read the stored status strip (`<label>.status.png`) beside the view.",
        "after fix",
    ),
    _e(
        E.STREET_VIEW_OFF,
        "refusal",
        "`POST .../property/street-views`",
        "basis.api.routes.property_capture",
        "The street-level viewer on the Property page is turned off on this deployment "
        "(`STREET_VIEW_PANEL=false` or no `STREET_VIEW_BROWSER_KEY`; `GET /v1/capabilities` "
        "says `street_view: false`). Views saved earlier can still be read and removed.",
        "409 `street-view-off`.",
        "An operator sets the key and turns the setting on; until then the app does not offer it.",
        "no",
        problem="street-view-off",
    ),
    _e(
        E.STREET_VIEW_LIMIT,
        "refusal",
        "`POST .../property/street-views`",
        "basis.api.routes.property_capture",
        "The study already has `STREET_VIEW_MAX_SAVED` saved street views; nothing was saved.",
        "409 `street-view-limit`.",
        "Remove a saved view you no longer need, then save again.",
        "no",
        problem="street-view-limit",
    ),
    _e(
        E.STREET_VIEW_VISITOR_PHOTO,
        "refusal",
        "`POST .../property/street-views`",
        "basis.api.routes.property_capture",
        "The panorama is a visitor's own photo sphere (its id starts `CIHM0og` or `AF1Qip`, or, "
        "under `STREET_VIEW_VISITOR_RULE=id_shape`, is not the service's 22-character shape), "
        "not the street-level service's own imagery: its date and position are the visitor's "
        "and it is not saved as evidence (the capture worker refuses the same ids, "
        "EVAL_REPORT 99.1).",
        "422 `street-view-visitor-photo`.",
        "Step to a panorama taken from the street (the viewer offers only those) and save "
        "that one.",
        "no",
        problem="street-view-visitor-photo",
    ),
    _e(
        E.STREET_VIEW_LABEL_UNKNOWN,
        "refusal",
        "`POST .../property/street-views`",
        "basis.api.routes.property_capture",
        "The view was saved for a component `label` that no component of the study carries, "
        "in any revision, so it could never show on a row (EVAL_REPORT 127). Nothing was saved.",
        "422 `street-view-label-unknown`.",
        'Save the view from the row it is for ("Check from the street" at the assets '
        "review sends that row's label), or without a label from the Property page.",
        "no",
        problem="street-view-label-unknown",
    ),
    _e(
        E.CAPTURE_TERRAIN_UNREAD,
        "outcome",
        "the capture worker (`python -m basis.capture`)",
        "basis.capture.terrain",
        "With `CAPTURE_TERRAIN_ALTITUDE` on, the viewer's measure tool gave no terrain height "
        "under the place, or one that cannot be the ground there (more than 5 m above or 200 m "
        "below the altitude the search landed on). The capture goes on with the search's "
        "altitude, as it does with the setting off: each view's `ground_alt_m` is then the top "
        "of whatever stands at the place, and ground lengths on the close view read a median "
        "2.2 % short (EVAL_REPORT 128.1, 129.3). Nothing is estimated in its place.",
        "A note on the capture (`notes`, part `terrain`); the `capture.part_failed` timeline "
        "event; the `capture_incidents` row with the reading in `detail`; the worker's log "
        "line with `error_code`; the page's evidence beside the capture's files.",
        "Take the pictures again. If it repeats, open the evidence: the viewer may have "
        "renamed its measure tool (`MEASURE_SWITCH` in `basis.capture.playwright_browser`) or "
        "changed the reading's wording (`basis.capture.terrain`).",
        "after fix",
    ),
    _e(
        E.GEO_OFF,
        "refusal",
        "`POST .../property/public`",
        "basis.api.routes.property_public",
        "Public geographic sources are turned off on this deployment (`PUBLIC_GEO=false`, the default).",
        "409 `geo-off`.",
        "An operator turns `PUBLIC_GEO` on and runs the geo worker.",
        "after fix",
        problem="geo-off",
    ),
    _e(
        E.GEO_NO_POINT,
        "refusal",
        "`POST .../property/public`",
        "basis.api.routes.property_public",
        "The study's pin has no point yet (no pin, or an address the capture has not placed): the public sources are looked up by point.",
        "422 `geo-no-point`.",
        "Drop the pin on the house (`PUT .../property/pin` with `lat`/`lon`) or let the capture place it, then ask again.",
        "after fix",
        problem="geo-no-point",
    ),
    _e(
        E.GEO_IN_PROGRESS,
        "refusal",
        "`POST .../property/public`",
        "basis.api.routes.property_public",
        "A gather of the public sources for this study is already queued or running (one at a time per study).",
        "409 `geo-in-progress`.",
        "Wait for it; poll `GET .../property/public`.",
        "yes",
        problem="geo-in-progress",
    ),
    _e(
        E.GEO_UNAVAILABLE,
        "refusal",
        "`POST .../property/public`, `POST .../property/captures`",
        "basis.api.routes.property_public",
        "The gather's workflow could not be started: the workflow service did not answer. The gather row is marked failed with this code so nothing is left queued.",
        "503 `service-unavailable` with `Retry-After` (from `POST .../property/public`); a log line only when the capture route started it.",
        "Retry after `Retry-After`.",
        "yes",
        problem="service-unavailable",
    ),
    _e(
        E.GEO_SOURCE_HTTP,
        "error",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.http",
        "A public source answered an HTTP error (after the retries for 429 and 5xx) or the connection failed. Also recorded, with the status and the count, when the lidar tile server refuses a further connection (429 or 503) while a tile is read over several (`GEO_LIDAR_TILE_CONNECTIONS`): the connection is asked for again after a wait, up to three refusals a tile, and that read does not fail.",
        "The source's outcome in the gather's `sources` with this `code`; a `geo.source_failed` timeline event; the `geo_incidents` row for the code and the source; the worker's log line with `error_code`.",
        "Nothing for the engineer: the other sources go on. Operators read the incident; a source failing for days is marked unavailable in `basis/geo/sources.json`.",
        "automatic",
    ),
    _e(
        E.GEO_SOURCE_TIMEOUT,
        "error",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.http",
        "A public source did not answer within `GEO_REQUEST_TIMEOUT_S`, after the retries.",
        "The source's outcome in the gather's `sources` with this `code`; a `geo.source_failed` timeline event; the `geo_incidents` row for the code and the source; the worker's log line with `error_code`.",
        "As for `BASIS-GEO-005`.",
        "automatic",
    ),
    _e(
        E.GEO_SOURCE_BAD_RESPONSE,
        "error",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.imagery, basis.geo.parcels, basis.geo.http",
        "A public source answered 200 with something unusable: an error document instead of an image, an image that does not decode, JSON that is not a feature collection. Also a lidar tile that changed on the server while it was read over several connections: parts of two versions are never joined.",
        "The source's outcome in the gather's `sources` with this `code`; a `geo.source_failed` timeline event; the `geo_incidents` row for the code and the source; the worker's log line with `error_code`.",
        "As for `BASIS-GEO-005`.",
        "automatic",
    ),
    _e(
        E.GEO_NO_IMAGERY,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.gather",
        "No registry source with imagery covers the point, or every one that should answered a blank image there.",
        "The gather's `sources`; no current public view; the gather still succeeds with what it found.",
        "Nothing: the property pictures (if on) or an uploaded site plan are the fallback.",
        "no",
    ),
    _e(
        E.GEO_NO_PARCEL,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.parcels",
        "The state's parcel layer returned no parcel under the point, or the registry has no open parcel layer for the state.",
        "The gather's `sources`; `parcels` empty; the site check says `no_parcel`.",
        "Check the pin is on the lot; otherwise nothing.",
        "no",
    ),
    _e(
        E.GEO_NO_LIDAR,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.lidar",
        "No federal 3DEP point cloud project covers the point.",
        "The gather's `sources`; `lidar` null.",
        "Nothing.",
        "no",
    ),
    _e(
        E.GEO_LIDAR_UNREADABLE,
        "error",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.lidar",
        "A lidar point tile or the project's metadata could not be read (not LAZ, a schema without classification, a truncated download).",
        "The source's outcome in the gather's `sources` with this `code`; a `geo.source_failed` timeline event; the `geo_incidents` row for the code and the source; the worker's log line with `error_code`.",
        "As for `BASIS-GEO-005`.",
        "automatic",
    ),
    _e(
        E.GEO_SITE_AREA_MISMATCH,
        "flag",
        "`GET .../property/public`",
        "basis.geo.site_check",
        "The parcel's area under the pin and the appraisal's site area (`site.area_sqft`) differ by more than `GEO_SITE_TOLERANCE_PCT` (and no set of the owner's adjacent parcels matches).",
        "`site_check.status` `disagree`, `flag` true, this `code`; a `geo.site_area_checked` timeline event when the gather ran.",
        "The engineer checks the appraisal's site area and the lot: a lot of several parcels, a wrong pin, or a misread area.",
        "no",
        signal="geo:SITE_AREA_MISMATCH",
    ),
    _e(
        E.GEO_SITE_AREA_ADJACENT,
        "flag",
        "`GET .../property/public`",
        "basis.geo.site_check",
        "The parcel under the pin alone does not match the appraisal's site area, but it and the owner's adjacent parcels together do (within `GEO_SITE_TOLERANCE_PCT`).",
        "`site_check.status` `adjacent_match`, `flag` false, this `code`, the parcels that sum to it.",
        "The engineer confirms the site is the listed parcels.",
        "no",
        signal="geo:SITE_AREA_ADJACENT",
    ),
    _e(
        E.GEO_COMPLETED,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.gather",
        "The gather ran every source the registry has for the point; each source's outcome is in `sources`.",
        "The gather's status `succeeded`; `geo.completed` on the timeline.",
        "Nothing.",
        "no",
    ),
    _e(
        E.GEO_GATHER_FAILED,
        "error",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.workflow",
        "The gather step itself failed after its retries (a timeout, a dead worker, an error it did not classify).",
        "The gather's status `failed` with this `code`; `geo.failed` on the timeline; the `geo_incidents` row.",
        "Ask again (`POST .../property/public`).",
        "yes",
    ),
    _e(
        E.GEO_NO_BUILDING,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.lidar",
        "The lidar covers the point but has no building-classified points (class 6) near the pin, so no heights or footprint are read; the project and its density are still reported.",
        "`lidar.building` null with this `code`.",
        "Nothing; the project may not classify buildings.",
        "no",
    ),
    _e(
        E.GEO_LIDAR_FOOTPRINT_UNCERTAIN,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.lidar",
        "The building under the pin comes within 1 m of the edge of the area read, so its footprint may be cut there or be a block of attached roofs running to it, and its heights may be a neighbour's (EVAL_REPORT 101.5). Cautious: a building that just fits is flagged too; attached roofs merged well inside the area are not.",
        "`lidar.building.reaches_box_edge` true with this `code`.",
        "Measure the building another way (the sketch or a traced outline); do not take this footprint as the building's.",
        "no",
    ),
    _e(
        E.SITE_NOT_TOP_DOWN,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The view carries no pixel size, so it is not a top-down view and nothing on it can be measured.",
        "No draft for the prompt: a `Refused` with this code.",
        "Draft on a straight-down capture or a public ortho.",
        "no",
    ),
    _e(
        E.SITE_VIEW_TOO_COARSE,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The view's pixel is coarser than the drafter's limit (`SITE_DRAFT_MAX_PIXEL_M`, 0.16 m by default): on the 0.6 m federal view the drafts were off by a median 30 % and the one-pixel bound alone is 41 % (EVAL_REPORT 106.3).",
        "No draft for the prompt: a `Refused` with this code.",
        "Draft on a sharper view (a state or county ortho, or the straight-down capture), or trace by hand.",
        "no",
    ),
    _e(
        E.SITE_NOTHING_FOUND,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "SAM 3 returned no instance at the prompt: none overlapping the box at box IoU 0.5 or more, none under the point, or an instance without a mask.",
        "No draft for the prompt: a `Refused` with this code.",
        "Move the box or point onto the item, or trace it by hand.",
        "no",
    ),
    _e(
        E.SITE_AT_EDGE,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The outline reaches the edge of the picture, so the item runs out of it and its area would be short.",
        "No draft for the prompt: a `Refused` with this code.",
        "Draft on a view that holds the whole item, or trace it by hand.",
        "no",
    ),
    _e(
        E.SITE_TOO_SMALL,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The outline covers less ground than the drafter's floor (`MIN_AREA_M2`, 3 m2, a small stoop): too small to outline from above.",
        "No draft for the prompt: a `Refused` with this code.",
        "Type the quantity or trace it by hand.",
        "no",
    ),
    _e(
        E.SITE_SHAPE_INVALID,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The outline is not a shape `basis.domain.traced.measure` accepts (the reasons are in the refusal).",
        "No draft for the prompt: a `Refused` with this code and the measurement's problems.",
        "Trace it by hand.",
        "no",
    ),
    _e(
        E.SITE_SEGMENTER_FAILED,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The call to SAM 3 (Replicate or the self-hosted Cog server) failed after the localizer's own retries.",
        "No draft for any prompt of the view: a `Refused` with this code and the error.",
        "Try again later, or trace by hand.",
        "no",
    ),
    _e(
        E.SITE_NOT_DRAFTED,
        "outcome",
        "the site-item drafter (`basis.vision.site_items`, `SITE_DRAFTS`)",
        "basis.vision.site_items",
        "The family is not drafted from above: a fence (1 to 3 pixels wide, often under trees; EVAL_REPORT 106 found no line method that holds).",
        "No draft for the prompt: a `Refused` with this code.",
        "Trace the fence on the picture or from the lot line.",
        "no",
    ),
    _e(
        E.GEO_SHELL_NO_BUILDING,
        "outcome",
        "the building shell (`basis.geo.shell.derive`)",
        "basis.geo.shell",
        "No building was found under the pin or within 15 m of it: neither the project's building class (6) nor the roof points classified from the heights and planarity (EVAL_REPORT 105), or what was found covers under 20 m2. No shell quantity is drafted.",
        "`Shell.code` with this code and every quantity empty.",
        "Check the pin is on the building; measure the shell another way (the sketch or a traced outline).",
        "no",
    ),
    _e(
        E.GEO_SHELL_NO_GROUND,
        "outcome",
        "the building shell (`basis.geo.shell.derive`)",
        "basis.geo.shell",
        "The lidar project has no ground-classified points (class 2) around the building, so no height above ground can be read and the roof points cannot be classified (EVAL_REPORT 105).",
        "`Shell.code` with this code and every quantity empty.",
        "Measure the heights another way (the elevations, the photos).",
        "no",
    ),
    _e(
        E.GEO_SHELL_WALLS_UNREAD,
        "outcome",
        "the building shell (`basis.geo.shell.derive`)",
        "basis.geo.shell",
        "The roof outline does not survive being moved inward by the eave overhang (it is too narrow for it), so no wall footprint, perimeter or wall face is drafted; the heights and the roof are (EVAL_REPORT 105).",
        "`Shell.refusals` names the walls with this code; `perimeter_m`, `footprint_m2` and `wall_face_m2` empty.",
        "Measure the walls another way (the sketch or a traced outline).",
        "no",
    ),
    _e(
        E.GEO_SHELL_NO_PLANES,
        "outcome",
        "the building shell (`basis.geo.shell.derive`)",
        "basis.geo.shell",
        "No roof plane of at least 12 points was found on the building's points, so the roof surface, pitch and gutter are not drafted; the walls and heights are (EVAL_REPORT 105).",
        "`Shell.refusals` names the roof with this code; `roof_area_m2`, `pitch_deg` and `gutter_m` empty.",
        "Measure the roof another way (the elevations, a traced outline with a typed pitch).",
        "no",
    ),
    _e(
        E.GEO_SHELL_UNDER_TREES,
        "outcome",
        "the building shell (`basis.geo.shell.derive`)",
        "basis.geo.shell",
        "Trees stand over more than a quarter of the roof (pulses that came back several times, their first return over 0.5 m above the roof), so the roof's points cannot be told from the trees' and no shell quantity is drafted (EVAL_REPORT 105).",
        "`Shell.code` with this code, `canopy_share` and the roof outline as found; no quantity.",
        "Measure the shell another way (the sketch, the elevations, a traced outline on a leaf-off view).",
        "no",
    ),
    _e(
        E.GEO_FACADE_UNREADABLE,
        "outcome",
        "a facade measured from a photo (`basis.geo.facade.measure`)",
        "basis.geo.facade",
        "The wall's four corners on the photo are not a convex quadrilateral, or the wall is narrower than 120 px in the photo, so nothing is measured (EVAL_REPORT 109).",
        "`Facade.code` with this code and every quantity empty.",
        "Draw the wall's corners again, or use a closer photo of that side.",
        "no",
    ),
    _e(
        E.GEO_FACADE_NO_FOCAL,
        "outcome",
        "a facade measured from a photo (`basis.geo.facade.measure`)",
        "basis.geo.facade",
        "The photo's field of view is not known and the wall's corners cannot give it (a vanishing point at infinity, or a field of view outside 15 to 130 degrees), so the wall's height cannot be told from its width (EVAL_REPORT 109).",
        "`Facade.code` with this code and every quantity empty.",
        "Give the photo's field of view (its EXIF focal length), or use a photo that shows the wall's horizontal and vertical edges converging.",
        "no",
    ),
    _e(
        E.GEO_FACADE_OBLIQUE,
        "outcome",
        "a facade measured from a photo (`basis.geo.facade.measure`)",
        "basis.geo.facade",
        "The wall is seen more than 70 degrees off square, or its corners are more than 12 degrees from a rectangle under the photo's camera (a corner misplaced, a wrong field of view, or not one plane), so nothing is measured (EVAL_REPORT 109).",
        "`Facade.code` with this code, the view angle and the skew; every quantity empty.",
        "Use a photo taken more squarely to the wall, or check the corners and the field of view.",
        "no",
    ),
    _e(
        E.GEO_FACADE_NO_LENS_OBLIQUE,
        "outcome",
        "a facade measured from a photo without its lens (`basis.geo.facade.measure` with "
        "`no_lens`, setting `GEO_FACADE_NO_LENS`)",
        "basis.geo.facade",
        "The photo has no lens and its wall is sized by one known dimension near square-on; "
        "for some lens up to the longest a photo is taken to have (50 mm, 35 mm equivalent) "
        "the other dimension could be off by more than 5 %, so the photo is too far from "
        "square-on to size without its lens (EVAL_REPORT 187).",
        "`Facade.code` with this code and `no_lens_bound_pct`; every quantity empty.",
        "Give the photo's lens, give the wall's length and height both, or use a photo taken "
        "more squarely to the wall.",
        "no",
    ),
    _e(
        E.GEO_FACADE_OCCLUDED,
        "outcome",
        "a facade measured from a photo (`basis.geo.facade.measure`)",
        "basis.geo.facade",
        "More than half of the wall is hidden (trees, a porch, a car), so its openings are not counted; the wall's height and gross face are (EVAL_REPORT 109).",
        "`Facade.refusals` names the openings with this code; the openings, net face and trim empty.",
        "Use another photo of that side, or count the openings by hand.",
        "no",
    ),
    _e(
        E.GEO_NO_STRUCTURE,
        "outcome",
        "the geo worker (`python -m basis.geo`)",
        "basis.geo.structures",
        "With `GEO_STRUCTURE`: the national building-footprint layer has no footprint at the pin or within 10 m of it, so the lidar shell's drafts have no second source to be checked against (EVAL_REPORT 133).",
        "The gather's `sources` (`kind` `structure`, `status` `none`); the stored `lidar.structure` holds only this code; a drafted row's `size_check` input says it was not checked.",
        "Check the pin is on the building; otherwise nothing: the drafts stand unchecked.",
        "no",
    ),
    _e(
        E.GEO_NO_OVERHEAD_OUTLINE,
        "outcome",
        "the geo worker (`python -m basis.geo`), with `MEASURE_DRAFTS_OVERHEAD_CHECK` on",
        "basis.geo.overhead, basis.geo.gather",
        "No roof outline was read from the gather's current straight-down picture at the pin: "
        "the picture is coarser than 0.16 m a pixel (the 0.6 m federal one, where the state "
        "publishes nothing sharper), there is no current view, the segmenter shows no roof "
        "within 3 m of the pin, the roof there is under 20 m2 or runs off the 80 m square read "
        "(joined to other roofs), or the segmenter failed (EVAL_REPORT 175).",
        "The stored `lidar.overhead` holds this `code` and `why` in words; the gather's "
        "`overhead outline` step; a drafted row's `overhead_check` input says it was not checked "
        "and why.",
        "Nothing: the drafts stand unchecked against the picture. Check the pin is on the "
        "building if the reason is that no roof is near it.",
        "no",
    ),
    _e(
        E.GEO_PHOTO_NO_STREET,
        "outcome",
        "the API (`GET /v1/studies/{id}/property/public`), with `GEO_PHOTO_WALLS` on",
        "basis.geo.photo_walls",
        "The side of the lidar outline that faces the street is not known: the property "
        "capture has no street picture with a camera position, or its camera stands inside the "
        "outline. Outside photos named front, left, right or rear are then tied to no side "
        "(a photo named for a compass side still is) (EVAL_REPORT 180).",
        "`lidar.shell.street` holds this `code` and `why` in words; no side has `faces_street`.",
        "Take a property capture with a street picture, or measure each wall with the side "
        "chosen by hand.",
        "no",
    ),
    _e(
        E.GEO_PHOTO_CORNER,
        "outcome",
        "the API (`GET /v1/studies/{id}/property/public`), with `GEO_PHOTO_WALLS` on",
        "basis.geo.photo_walls",
        "The street picture's camera stands within 10 degrees of the line between two sides of "
        "the lidar outline (it looks at a corner), so it names no one side as the front and "
        "outside photos named front, left, right or rear are tied to no side (EVAL_REPORT 180).",
        "`lidar.shell.street` holds this `code`, the camera's bearing and the reason in words.",
        "Measure each wall with the side chosen by hand.",
        "no",
    ),
    _e(
        E.GEO_PIN_NO_ADDRESS_POINT,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_CHECK`",
        "basis.geo.pin_check",
        "The national address points hold no point for the typed house number and street "
        "within 1 km of the search's pin (the state has none, the house is new, or the typed "
        "street is spelled differently), so only a building footprint that records the typed "
        "address could tie it; when none does either, the check is refused even if the pin is "
        "on a building, because the pin alone is not taken as proof (EVAL_REPORT 140).",
        "The pin's `placement_check` (`address_point.found` false; `status` `refused` and this "
        "`code` when nothing on record tied the address to a building).",
        "Check that the pin is on the right building before confirming it.",
        "no",
    ),
    _e(
        E.GEO_PIN_AMBIGUOUS,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_CHECK`",
        "basis.geo.pin_check",
        "No single building answers for the typed address near the search's pin: two places "
        "carry the typed number and street (a street with East and West halves typed without "
        "its direction, one name in two towns), or two buildings are about as near the pin, "
        "so the pin was left where the search put it (EVAL_REPORT 140).",
        "The pin's `placement_check` (`status` `refused`, `code`, `why`).",
        "Type the address with its direction or ZIP, or place the pin on the building by hand.",
        "no",
    ),
    _e(
        E.GEO_PIN_OFF_BUILDING,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_CHECK`",
        "basis.geo.pin_check",
        "The search's pin is on no building on record and nothing on record ties the typed "
        "address to one near it (no building within the check's reach, or none at all), so "
        "the pin was left where the search put it (EVAL_REPORT 140).",
        "The pin's `placement_check` (`status` `refused`, `code`, `why`).",
        "Move the pin onto the building before confirming it.",
        "no",
    ),
    _e(
        E.GEO_PIN_UNCHECKED,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_CHECK`",
        "basis.capture.runner",
        "The placement check could not run (the building footprints did not answer, or the "
        "check failed), so the pin is where the search put it, unchecked; the capture went "
        "on (EVAL_REPORT 140).",
        "The pin's `placement_check` (`status` `unchecked` and the failed source's code), or "
        "no `placement_check` and a worker log line with this code.",
        "Check that the pin is on the building before confirming it.",
        "no",
    ),
    _e(
        E.GEO_PIN_DWELLING_CLOSE,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_DWELLING`",
        "basis.geo.pin_dwelling",
        "Several buildings on record carry the typed address (a house and its garage, a "
        "complex, two homes on one lot) and the largest is not enough larger than the next to "
        "be taken for the dwelling, so the pin was left where the search put it "
        "(EVAL_REPORT 182).",
        "The pin's `placement_check.dwelling` (`code`, `ratio`, `areas_m2`, `why`); the check's "
        "own `code` stays 028 or 030.",
        "Place the pin on the house by hand before confirming it.",
        "no",
    ),
    _e(
        E.GEO_PIN_DWELLING_SPREAD,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_DWELLING`",
        "basis.geo.pin_dwelling",
        "Buildings carrying the typed address stand farther apart than one lot's address can "
        "reach, so they are two places carrying it, not one lot's buildings; the pin was left "
        "where the search put it (EVAL_REPORT 182).",
        "The pin's `placement_check.dwelling` (`code`, `spread_m`, `why`).",
        "Type the address with its ZIP, or place the pin on the house by hand.",
        "no",
    ),
    _e(
        E.GEO_PIN_DWELLING_UNREAD,
        "outcome",
        "the capture worker (`python -m basis.capture`), with `CAPTURE_PIN_DWELLING`",
        "basis.geo.pin_dwelling",
        "Several buildings carry the typed address and the footprints round them could not be "
        "read again to make sure none was missed, so none was taken for the house and the pin "
        "was left where the search put it (EVAL_REPORT 182).",
        "The pin's `placement_check.dwelling` (`code`) and the failed read in its `sources`.",
        "Place the pin on the house by hand, or capture again later.",
        "no",
    ),
    _e(
        E.GEO_SOURCE_TOO_LARGE,
        "refusal",
        "the geo worker (`python -m basis.geo`), with `GEO_LIDAR_FALLBACK=noaa+usgs`",
        "basis.geo.http, basis.geo.usgs_tiles",
        "A public source's answer, or the lidar tiles one address needs, would exceed the "
        "bytes allowed (`GEO_LIDAR_TILE_MAX_MB` for the third lidar source's tiles): nothing past "
        "the cap was fetched and the source was not read (EVAL_REPORT 155).",
        "The source's outcome in the gather's `sources` with this `code`; a "
        "`geo.source_failed` timeline event; the `geo_incidents` row for the code and the "
        "source.",
        "Nothing for the engineer: the outside quantities come from the appraisal as before. "
        "An operator may raise `GEO_LIDAR_TILE_MAX_MB` if many addresses hit it.",
        "no",
    ),
    _e(
        E.MEASURE_SITE_DRAFTS_OFF,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "Drafting site items is turned off on this deployment (`SITE_DRAFTS=off`, the default; "
        "`GET /v1/capabilities` says `site_drafts: false`).",
        "409 `site-drafts-off`; nothing is called or spent.",
        "An operator turns the setting on; until then the app does not offer Draft it.",
        "no",
        problem="site-drafts-off",
    ),
    _e(
        E.MEASURE_VIEW_NOT_FOUND,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "The view named is not a property capture view or a public view of this study.",
        "404 `not-found`; nothing is called or spent.",
        "Name a view from `GET .../property` or `GET .../property/public`.",
        "no",
        problem="not-found",
    ),
    _e(
        E.MEASURE_ASSET_NOT_FOUND,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "The asset named is not an asset of the study's current revision.",
        "404 `not-found`; nothing is called or spent.",
        "Name an asset from `GET .../assets` at the study's revision.",
        "no",
        problem="not-found",
    ),
    _e(
        E.MEASURE_GATE_NOT_OPEN,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "The study is not waiting at the assets review, so a draft could not be sent as a "
        "correction (measurements go with the assets review's corrections).",
        "409 `gate-not-open`; nothing is called or spent.",
        "Draft while the assets review is open.",
        "no",
        problem="gate-not-open",
    ),
    _e(
        E.MEASURE_BUDGET_EXHAUSTED,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "The study's recorded spend leaves less than `SITE_DRAFT_RESERVE_USD` of "
        "`STUDY_BUDGET_USD`, so no paid drafting call is made.",
        "409 `budget-exhausted`; nothing is called or spent.",
        "Trace the item by hand, or an operator raises the study budget.",
        "no",
        problem="budget-exhausted",
    ),
    _e(
        E.MEASURE_DRAFTING_UNAVAILABLE,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "No segmentation model is configured on this deployment (`LOCALIZER_URL` or "
        "`REPLICATE_API_TOKEN` unset), so nothing can be drafted.",
        "503 `service-unavailable` with `Retry-After`; the engineer reads that drafting is "
        "unavailable (no provider is named).",
        "An operator configures the localizer; meanwhile trace by hand.",
        "after fix",
        problem="service-unavailable",
    ),
    _e(
        E.MEASURE_DRAFTS_RATE_LIMITED,
        "refusal",
        "`POST .../property/site-drafts`",
        "basis.api.routes.site_drafts",
        "More than `SITE_DRAFTS_PER_MIN` drafts by one person in a minute (each is a paid "
        "call), besides the mutation limit every write has.",
        "429 with `Retry-After`; nothing is called or spent.",
        "Wait the seconds `Retry-After` gives, then draft again.",
        "yes",
        problem="rate-limited",
    ),
    # ------------------------------------------------------------------ MEASURE
    _e(
        E.MEASURE_DRAFT_UNVERIFIED,
        "flag",
        "process_assets",
        "basis.domain.measure_drafts",
        "The row is priced on a measurement Basis drafted (the lidar shell's walls, roof or "
        "gutters with `MEASURE_DRAFTS_EXTERIOR`, a room's photos with "
        "`MEASURE_DRAFTS_INTERIOR`) that the engineer has not verified (EVAL_REPORT 110). "
        "While its exposure (its expected error times its price) is above "
        "`MEASURE_DRAFT_VERIFY_USD`, the result's `blockers` carry `measure:draft_unverified` "
        "and no report is rendered or signed.",
        "`review_reasons` `measure:DRAFT_UNVERIFIED`; `takeoff.inputs.draft` (`verified` "
        "false, `exposure_usd`, `blocks`); the blocker `measure:draft_unverified` when it holds "
        "the report.",
        "Verify or edit this measurement in the measure tool (or enter the measured quantity) "
        "at the assets review.",
        "no",
        signal="measure:DRAFT_UNVERIFIED",
    ),
    _e(
        E.MEASURE_ROOM_NOT_DRAFTED,
        "outcome",
        "measure_rooms",
        "basis.activities.measure_rooms",
        "A room's photos could not be measured: the provider refused them, or no usable "
        "answer came back after one retry. The room's rows keep today's formulas (a failed "
        "call never becomes a number, EVAL_REPORT 78).",
        "The room's `room_drafts` entry has `status` `refused` or `failed` with this code; "
        "the assets review is flagged.",
        "Nothing to do: measure the room's quantities by hand if they matter.",
        "no",
    ),
    _e(
        E.MEASURE_INTERIOR_FAILED,
        "outcome",
        "measure_rooms",
        "basis.workflow.study_workflow",
        "The room measurements step failed (a provider error after its retries, an account "
        "or configuration error, the budget), so no room is drafted and the assets are built "
        "on today's formulas (patch `measure-drafts-v1`, EVAL_REPORT 110).",
        "A workflow warning with this code; `needs_review_stages` has `assets_review`.",
        "Fix the cause; the next reopen of the study measures the rooms again.",
        "no",
    ),
    _e(
        E.MEASURE_EXTERIOR_NOT_DRAFTED,
        "outcome",
        "process_assets",
        "basis.domain.measure_drafts",
        "`MEASURE_DRAFTS_EXTERIOR` is on but a shell quantity was not drafted: no gather "
        "was made or none asked for the lidar, the newest one read the lidar but stored no "
        "shell (`GEO_SHELL` off), the pin is not confirmed or moved since, the shell "
        "refused that part (EVAL_REPORT 110), with `MEASURE_DRAFTS_CUT_ROOF=refuse` its "
        "roof reaches the edge of the area read (EVAL_REPORT 131), or, with "
        "`MEASURE_DRAFTS_SIZE_CHECK=refuse`, its roof is under half or over twice the "
        "building footprint on record at the pin (EVAL_REPORT 133), or, with "
        "`MEASURE_DRAFTS_SHAPE_CHECK=refuse`, its roof does not match that footprint in shape "
        "or place (EVAL_REPORT 173, `BASIS-MEASURE-013`). The row waits for the "
        "engineer, unpriced (`input:roof_area`, `input:siding_area`, `input:gutter_length`; "
        "EVAL_REPORT 169); with `MEASURE_FORMULA_FALLBACK=true` it keeps the formula from "
        "the appraisal. A cause the catalogue has its own code for is written with that code "
        "instead (EVAL_REPORT 161): no lidar at the address (`BASIS-GEO-010`), a lidar read "
        "or a shell that failed (`BASIS-GEO-005`, `-006`, `-011`), a gather that failed "
        "(`BASIS-GEO-004`, `-015`).",
        "`takeoff.inputs.draft_not_used` names the reason on the roof, siding or gutter row "
        "and `draft_not_used_code` its code.",
        "Confirm the pin and gather the public records again with `GEO_SHELL` on, or measure "
        "the quantity in the measure tool.",
        "no",
    ),
    _e(
        E.MEASURE_DRAFT_SHAPE_DIFFERS,
        "flag",
        "process_assets",
        "basis.domain.measure_drafts",
        "With `MEASURE_DRAFTS_SHAPE_CHECK=flag`, the lidar shell's drafted roof does not match "
        "the building footprint on record at the pin in shape or place: moved onto the roof by "
        "up to 4 m, the footprint shares under 0.6 of the area the two cover together "
        "(EVAL_REPORT 173). The roof, siding and gutter rows are drafted and priced as before, "
        "and each is marked for the engineer. On the coverage houses the mark fell mostly on "
        "drafts of a roof that is not the one at the pin; it misses a strip or lobe of a "
        "neighbour's roof or a tree. With `refuse` the rows are not drafted and wait for the "
        "engineer instead (`BASIS-MEASURE-004`).",
        "`review_reasons` `measure:DRAFT_SHAPE_DIFFERS` on the roof, siding and gutter rows; "
        "`takeoff.inputs.shape_check` says what was compared and what failed, in words.",
        "Open the roof outline on the picture in the measure tool at the assets review: "
        "verify it if it is this building's roof, or draw or enter the measurement.",
        "no",
        signal="measure:DRAFT_SHAPE_DIFFERS",
    ),
    _e(
        E.MEASURE_DRAFT_OVERHEAD_DIFFERS,
        "flag",
        "process_assets",
        "basis.domain.measure_drafts",
        "With `MEASURE_DRAFTS_OVERHEAD_CHECK=flag`, the lidar shell's drafted roof does not "
        "match the roof the gather's straight-down picture shows at the pin: once the picture's "
        "outline is moved onto the roof by up to 2 m, more than a fifth of the drafted roof "
        "lies where the picture shows no roof (a strip of a neighbour's roof, a lobe into a "
        "tree; EVAL_REPORT 175). The roof, siding and gutter rows are drafted and priced as "
        "before, and each is marked for the engineer. With `refuse` the rows are not drafted "
        "and wait for the engineer instead (`BASIS-MEASURE-004`).",
        "`review_reasons` `measure:DRAFT_OVERHEAD_DIFFERS` on the roof, siding and gutter rows; "
        "`takeoff.inputs.overhead_check` says what was compared and what failed, in words.",
        "Open the roof outline on the picture in the measure tool at the assets review: "
        "verify it if it is this building's roof alone, or draw or enter the measurement.",
        "no",
        signal="measure:DRAFT_OVERHEAD_DIFFERS",
    ),
    _e(
        E.MEASURE_DRAFT_KEPT_LEFT_OUT,
        "flag",
        "process_assets",
        "basis.domain.measure_drafts",
        "With `GEO_SHELL_KEEP_LEFT_OUT=flag` at the gather, the lidar roof was read a second "
        "time from the points within 2 m of the building footprint on record (`GEO_SHELL_KEEP`) "
        "and what that second read left out looks like a part of this building and not a "
        "neighbour's roof or a tree: 10 m2 or more of roof, lying on roof planes, and no more "
        "than 35 % of the first roof's points (EVAL_REPORT 202). A footprint that does not show "
        "a porch roof, a lean-to, an attached garage or an addition leaves it out. The roof, "
        "siding and gutter rows are drafted and priced as before, without that part, and each "
        "is marked for the engineer. On the stored houses the mark fell on 4 of the 6 second "
        "reads that left out the building's own roof and on 4 of the 15 that did not.",
        "`review_reasons` `measure:DRAFT_KEPT_LEFT_OUT` on the roof, siding and gutter rows; "
        "`takeoff.inputs.kept_left_out` says how much roof was left out, in words, and the "
        "gather's lidar record holds the measures (`shell.kept_to_footprint.left_out`).",
        "Open the roof outline on the picture in the measure tool at the assets review: if the "
        "roof beside the outline is this building's, draw or enter the measurement with it; if "
        "it is a neighbour's, a tree or a deck, verify the row as drafted.",
        "no",
        signal="measure:DRAFT_KEPT_LEFT_OUT",
    ),
    _e(
        E.MEASURE_DRAFT_UPPER_ROOF,
        "flag",
        "process_assets",
        "basis.domain.measure_drafts",
        "With `GEO_SHELL_UPPER_ROOF=flag` at the gather, a fifth or more of the lidar roof sits "
        "on sloped planes that start 1.5 m or more above the wall height the siding row uses "
        "(EVAL_REPORT 206). That wall height is read from the eave edges of the roof's outline, "
        "so a taller block whose own eaves are not on the outline is not in it: a two-storey "
        "block inside a wrap-around porch, or between lower wings with its gable ends on the "
        "outline. The siding row is drafted and priced as before, on the lower height, and is "
        "marked for the engineer. On stored houses the mark fell on the study house that "
        "showed the case, on none of the 7 houses with a measured wall height, on 5 of 166 "
        "stored houses and on 7 of 34 held-out houses, each of the 7 read as taller.",
        "`review_reasons` `measure:DRAFT_UPPER_ROOF` on the siding row; "
        "`takeoff.inputs.upper_roof` says how much of the roof starts higher and where, in "
        "words, and the gather's lidar record holds the measures (`shell.upper_roof`).",
        "Open a photo of the house and the siding row in the measure tool at the assets "
        "review: if a part of the building is taller than the wall height shown, enter the "
        "wall height (or measure the taller walls apart); if it is one storey with dormers or "
        "a steep upper roof, verify the row as drafted.",
        "no",
        signal="measure:DRAFT_UPPER_ROOF",
    ),
    _e(
        E.MEASURE_DRAFT_UNDER_STORIES,
        "flag",
        "process_assets",
        "basis.domain.measure_drafts",
        "With `MEASURE_DRAFTS_STORIES_CHECK=flag`: the wall height the siding row is drafted "
        "on reads as fewer storeys than the appraisal prints (EVAL_REPORT 207). The lidar "
        "reads a wall height as one storey under 5 m and two under 8 m; the appraisal's "
        "storeys are the second source. The usual cause is a wall height read at the edge of "
        "a porch roof, a garage or a lower wing, where the taller block has no roof edge of "
        "its own on the outline (EVAL_REPORT 206). The siding row is drafted and priced as "
        "before, on the height read, and is marked for the engineer. Against a county's own "
        "dwelling records the mark fell on 5 of 27 houses on record as two storeys, each "
        "drafted on a wall height of 3.3 to 4.0 m, and on none of the 22 drafted at 5.3 m or "
        "more; the roof planes mark 4 of the 5 as well.",
        "`review_reasons` `measure:DRAFT_UNDER_STORIES` on the siding row; "
        "`takeoff.inputs.stories_check` gives the appraisal's storeys, the wall height read "
        "and the storeys it reads as, in words.",
        "Open a photo of the house and the siding row in the measure tool at the assets "
        "review: if the main walls are taller than the wall height shown, enter the wall "
        "height (or measure the taller walls apart); if the upper storey is inside the roof "
        "(dormers over a low eave), or the appraisal's storey count is wrong, verify the row "
        "as drafted.",
        "no",
        signal="measure:DRAFT_UNDER_STORIES",
    ),
    _e(
        E.MEASURE_INTERIOR_BUDGET,
        "error",
        "measure_rooms",
        "basis.activities.measure_rooms",
        "The room measurement calls would exceed the study's remaining budget.",
        "`BudgetExceededError: room measurements ... ["
        + E.MEASURE_INTERIOR_BUDGET
        + "]`; the assets review "
        "is flagged and the assets are built on today's formulas.",
        "Raise the budget; the next reopen measures the rooms.",
        "no",
        temporal_type="BudgetExceededError",
    ),
    # ------------------------------------------------------------------ AERIAL
    _e(
        E.AERIAL_SURFACE_UNREAD,
        "outcome",
        STEP_AERIAL,
        "basis.geo.earth_surface",
        "With `CAPTURE_EARTH_SURFACE` on, the capture hovers the pointer over a grid round the "
        "pin and reads the 3D surface's height from the viewer's status bar (EVAL_REPORT 176). "
        "Fewer than 90 % of the points were read (the status bar could not be read, or the "
        "pointer was not over the map), or the stored grid cannot be read. Nothing is drafted "
        "from it; the roof, siding and gutter rows wait for the engineer.",
        "`takeoff.inputs.draft_not_used` on the roof, siding and gutter rows names the reason; "
        "the capture's `surface` record (`points`, `read`) and its `surface/heights` step "
        "picture; the capture's note (part `surface`) when the step itself failed.",
        "Take the pictures again; if it repeats, open the step picture: the viewer may have "
        "moved its status bar (`STRIP_WIDTH`, `STRIP_HEIGHT` in `basis.capture.surface`).",
        "after fix",
    ),
    _e(
        E.AERIAL_NO_BUILDING,
        "outcome",
        STEP_AERIAL,
        "basis.geo.earth_surface",
        "On the 3D surface nothing stands 2 m above the ground within 3 m of the pin, or what "
        "stands there covers under 40 m2 (EVAL_REPORT 176). The pin may be off the building, "
        "or the viewer has no 3D surface here (the pictures are draped flat on the terrain). "
        "Nothing is drafted.",
        "`takeoff.inputs.draft_not_used` on the roof, siding and gutter rows, with this code.",
        "Check the pin is on the building; measure the outside in the measure tool.",
        "no",
    ),
    _e(
        E.AERIAL_CUT,
        "outcome",
        STEP_AERIAL,
        "basis.geo.earth_surface",
        "The raised surface under the pin still runs to the edge of the grid read round it "
        "after the grid was grown to 21 m and the building kept to the footprint on record "
        "(where there is one): the building is larger than that, or its roof joins a "
        "neighbour's or a tree's on the 3D surface and no footprint is on record to keep it to "
        "(EVAL_REPORT 176). Nothing is drafted.",
        "`takeoff.inputs.draft_not_used` on the roof, siding and gutter rows, the code in its "
        "sentence.",
        "Measure the outside in the measure tool.",
        "no",
    ),
    _e(
        E.AERIAL_ROOF_UNFIT,
        "outcome",
        STEP_AERIAL,
        "basis.geo.earth_surface",
        "No simple roof (one gable, hip or flat block, nor two or three rectangular wings of "
        "them) fits the 3D surface inside the outline within 0.9 m, or the one that fits has an "
        "eave outside 2 to 15 m or a pitch over 55 degrees, or (gutters) the roof is flat "
        "(EVAL_REPORT 176). The part it names is not drafted; a part that does not need the "
        "roof's shape may still be.",
        "`takeoff.inputs.draft_not_used` on the rows of that part, the code in its sentence.",
        "Measure the part in the measure tool.",
        "no",
    ),
    _e(
        E.AERIAL_NO_SURFACE,
        "outcome",
        "process_assets",
        "basis.activities.draft_inputs",
        "With `MEASURE_DRAFTS_EARTH` on and no lidar shell to draft from, the study has no "
        "capture of the pin's current point that read the 3D surface (`CAPTURE_EARTH_SURFACE` "
        "off when it was taken, the capture failed, or the pin moved since). The roof, siding "
        "and gutter rows wait for the engineer (EVAL_REPORT 176).",
        "`takeoff.inputs.draft_not_used` on the roof, siding and gutter rows, with this code.",
        "Take the pictures again with `CAPTURE_EARTH_SURFACE` on, or measure in the measure tool.",
        "after fix",
    ),
    # ------------------------------------------------------------------ PICTURE
    _e(
        E.PICTURE_RENDER_FAILED,
        "outcome",
        "a step picture (`basis.pictures`, `STEP_PICTURES`)",
        "basis.pictures.record",
        "Drawing the picture of a measuring step raised (a lidar step, a photo's marks): the "
        "data it is drawn from did not hold what the drawing needs. The step itself, its "
        "numbers and the study go on; only the picture is not kept.",
        "A `step_pictures` row with `status` `missing`, this code and the error in `detail`; "
        "the study trace lists it under the gap `picture_not_saved`; the worker's log line "
        "with `error_code`.",
        "A developer reads the error and the step's data; the next gather, capture or change "
        "draws it again.",
        "no",
    ),
    _e(
        E.PICTURE_STORE_FAILED,
        "outcome",
        "a step picture (`basis.pictures`, `STEP_PICTURES`)",
        "basis.pictures.record",
        "The picture was drawn but writing it to storage failed. The step and the study go "
        "on; only the picture is not kept.",
        "A `step_pictures` row with `status` `missing`, this code and the storage error in "
        "`detail`; the trace's gap `picture_not_saved`; a log line with `error_code`.",
        "Check the storage the worker writes to; the next run of the step saves it again.",
        "no",
    ),
    _e(
        E.PICTURE_INPUT_MISSING,
        "outcome",
        "a step picture (`basis.pictures`, `STEP_PICTURES`)",
        "basis.pictures.record",
        "What the picture is drawn on is not there: no aerial view was gathered to put the "
        "lidar's pin and outline on, a photo's file could not be read, or the step produced "
        "nothing to draw. Nothing is drawn in its place.",
        "A `step_pictures` row with `status` `missing`, this code and the reason in "
        "`detail`; the trace's gap `picture_not_saved`.",
        "None needed when the input is truly absent (no imagery at the point); otherwise "
        "find why the input is missing.",
        "no",
    ),
    _e(
        E.PICTURE_NOT_RECORDED,
        "outcome",
        "a step picture (`basis.pictures`, `STEP_PICTURES`)",
        "basis.pictures.pg_store",
        "The picture's `step_pictures` row could not be written. The file may be in storage, "
        "but the trace does not list it (the trace lists rows, never guesses from storage).",
        "Only the worker's or the API's log line with `error_code`, the study and the URI.",
        "Check the database the worker writes to.",
        "no",
    ),
)

BY_CODE: Final[dict[str, Entry]] = {entry.code: entry for entry in ENTRIES}

# The code a problem type suffix means when the raise site passes none. A suffix several
# entries share (``not-found``, ``service-unavailable``, ``stale-state`` ...) names its generic
# here; the specific sites pass their code explicitly. :func:`check_consistent` refuses a
# shared suffix that has no generic.
GENERIC_FOR_PROBLEM: Final[dict[str, str]] = {
    "unauthorized": E.API_AUTH_INVALID,
    "forbidden": E.API_FORBIDDEN,
    "not-found": E.API_NOT_FOUND,
    "conflict": E.API_CONFLICT,
    "validation": E.API_VALIDATION,
    "unprocessable": E.API_UNPROCESSABLE,
    "bad-request": E.API_BAD_REQUEST,
    "payload-too-large": E.API_PAYLOAD_TOO_LARGE,
    "rate-limited": E.API_RATE_LIMITED,
    "service-unavailable": E.API_SERVICE_UNAVAILABLE,
    "stale-state": E.STUDY_STALE_STATE,
    "gate-not-open": E.STUDY_GATE_NOT_OPEN,
    # Shared by the restart (docs/api/GATE_DRAFTS_AND_RESUME.md), the reopen/restore
    # (docs/api/REVISIONS.md) and the archive (docs/api/STUDY_LIBRARY.md) refusals, each raised
    # with its own code; the earliest, the restart's, is generic.
    "workflow-running": E.STUDY_RESTART_RUNNING,
    # The intake's was the only 412 before the report's (signing, profile, answers), which
    # pass their codes explicitly; a bare 412 keeps the meaning it had.
    "precondition-failed": E.STUDY_INTAKE_PRECONDITION_FAILED,
}


def _by_problem() -> dict[str, str]:
    counts: dict[str, list[str]] = {}
    for entry in ENTRIES:
        if entry.problem is not None:
            counts.setdefault(entry.problem, []).append(entry.code)
    table = dict(GENERIC_FOR_PROBLEM)
    for suffix, codes in counts.items():
        if suffix not in table and len(codes) == 1:
            table[suffix] = codes[0]
    return table


BY_PROBLEM: Final[dict[str, str]] = _by_problem()

# The fallback code for an ApplicationError type that carries no code of its own.
BY_TEMPORAL_TYPE: Final[dict[str, str]] = {
    "ProviderAccountError": E.PROVIDER_ACCOUNT,
    "ProviderUnavailable": E.PROVIDER_UNAVAILABLE,
    "ProviderNotConfigured": E.PROVIDER_NOT_CONFIGURED_VISION,
    "LocalizerUnavailable": E.PROVIDER_LOCALIZER_UNAVAILABLE,
    "BudgetExceededError": E.BUDGET_PHOTO,
    "SimulatedFailure": E.WF_SIMULATED_FAILURE,
    "InvalidDecision": E.WF_INVALID_DECISION,
    "InvalidRetry": E.WF_INVALID_RETRY,
}
TIMEOUT_CODES: Final[dict[str, str]] = {
    "HEARTBEAT": E.WF_HEARTBEAT_TIMEOUT,
    "START_TO_CLOSE": E.WF_START_TO_CLOSE_TIMEOUT,
    "SCHEDULE_TO_CLOSE": E.WF_SCHEDULE_TO_CLOSE_TIMEOUT,
    "SCHEDULE_TO_START": E.WF_SCHEDULE_TO_START_TIMEOUT,
}

# Review-reason strings, longest prefix first, so ``validation:X`` wins over a bare word.
_SIGNALS: Final[tuple[tuple[str, str], ...]] = tuple(
    sorted(
        ((entry.signal, entry.code) for entry in ENTRIES if entry.signal is not None),
        key=lambda item: -len(item[0]),
    )
)
_ROOM_SIGNALS: Final = frozenset(
    {E.CHECK_ROOM_INVALID_MODEL_OUTPUT, E.CHECK_ROOM_DROPPED_OBJECTS, E.CHECK_ROOM_SINGLE_PHOTO}
)


def code_for_problem(type_suffix: str | None) -> str | None:
    """The generic code of an RFC 9457 type suffix (``None`` for an unknown one)."""
    return None if type_suffix is None else BY_PROBLEM.get(type_suffix)


def code_for_reason(reason: str, *, room: bool = False) -> str | None:
    """The code behind a stored review reason (``validation:SECTION_MISSING``,
    ``rule_contested:kitchen_cabinet``, ``missing:subject.gla``, ``cross:COST_ROW_MISSING``,
    ``ambiguous`` ...), or ``None`` for text the catalogue does not know. ``room`` picks the
    room step's reading of a word both steps use (``invalid_model_output``)."""
    text = reason.strip()
    for signal, code in _SIGNALS:
        if signal.endswith(":"):
            matched = text.startswith(signal)
        else:
            matched = text == signal or text.startswith(signal + ":")
        if not matched:
            continue
        if text.startswith("invalid_model_output"):
            return E.CHECK_ROOM_INVALID_MODEL_OUTPUT if room else E.CHECK_PHOTO_INVALID_MODEL_OUTPUT
        return code
    return None


def codes_for_reasons(reasons: Iterable[str], *, room: bool = False) -> list[str]:
    """The distinct codes behind ``reasons``, in order, unknown reasons skipped."""
    found: list[str] = []
    for reason in reasons:
        code = code_for_reason(reason, room=room)
        if code is not None and code not in found:
            found.append(code)
    return found


# --------------------------------------------------------------------------- the document

_HEADER: Final = """\
# Error codes

Every failure, refusal or review flag a study can hit has a stable code `BASIS-<area>-<nnn>`.
Look the code up here from wherever you saw it:

| Where you saw it | How it got there |
|---|---|
| a problem response (`application/problem+json`) | the `code` member, next to RFC 9457's `type` |
| `GET /v1/studies/{id}/workflow` → `status.failure` / `failure_code`, `GET /v1/studies/{id}` → `failure_reason` | the workflow's failure reason `<activity>: <type>: <message> [BASIS-...]` and the code alone |
| `GET /v1/studies/{id}/timeline` → an `activity.failed`, `stage.failed` or `corrections.refused` event | its `code` member (docs/api/TIMELINE_AND_AUDIT.md) |
| `activity_results.error`, the worker log, Temporal's failure message | `[BASIS-...]` at the end of the message |
| `review_reasons` on an asset or extraction, `review_codes` beside it | `review_codes` (the codes behind each reason) |
| the API log | `error_code` on the problem's log line |

`kind`: **refusal** (the API refused the request: a 4xx), **error** (a step failed),
**flag** (a check put a row in front of the engineer; nothing failed), **outcome** (a recorded
state worth knowing). `retry`: **no** (change the input or configuration first),
**automatic** (Temporal retries; act only if it keeps failing), **after fix** (`POST
/v1/studies/{id}/retry` once the cause is fixed), **yes** (repeat the request).

Numbers are never reused. Source of truth: `backEnd/basis/errors/catalogue.py` (this file is
rendered from it: `uv run python -m basis.errors.catalogue --write`; a test fails while it is
stale).

"""


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render(entries: Iterable[Entry] = ENTRIES) -> str:
    """The Markdown document, one table per area, in area order."""
    by_area: dict[str, list[Entry]] = {}
    for entry in entries:
        by_area.setdefault(entry.area, []).append(entry)
    parts = [_HEADER]
    total = sum(len(rows) for rows in by_area.values())
    parts.append(f"{total} codes in {len(by_area)} areas.\n\n")
    for area, title in AREA_TITLES.items():
        rows = by_area.get(area)
        if not rows:
            continue
        parts.append(f"## {area}: {title}\n\n")
        parts.append(
            "| Code | Kind | Where (step; component) | What happened | What you see | "
            "How to fix | Retry |\n|---|---|---|---|---|---|---|\n"
        )
        for row in sorted(rows, key=lambda r: r.code):
            where = f"{row.step}; `{row.component}`"
            identifiers = []
            if row.problem:
                identifiers.append(f"type `{row.problem}`")
            if row.temporal_type:
                identifiers.append(f"Temporal `{row.temporal_type}`")
            if row.signal:
                identifiers.append(f"reason `{row.signal}`")
            seen = row.seen + (f" ({'; '.join(identifiers)})" if identifiers else "")
            parts.append(
                f"| `{row.code}` | {row.kind} | {_cell(where)} | {_cell(row.what)} | "
                f"{_cell(seen)} | {_cell(row.fix)} | {row.retry} |\n"
            )
        parts.append("\n")
    return "".join(parts)


def check_consistent() -> list[str]:
    """Problems with the catalogue itself: a constant without an entry, an entry without a
    constant, a duplicate code, a code outside the pattern."""
    problems: list[str] = []
    codes = all_codes()
    seen: set[str] = set()
    for entry in ENTRIES:
        if entry.code in seen:
            problems.append(f"duplicate entry {entry.code}")
        seen.add(entry.code)
        if not CODE_PATTERN.fullmatch(entry.code):
            problems.append(f"malformed code {entry.code}")
        if entry.area not in AREA_TITLES:
            problems.append(f"unknown area in {entry.code}")
    for name, code in codes.items():
        if code not in seen:
            problems.append(f"E.{name} = {code} has no catalogue entry")
    constants = set(codes.values())
    for code in seen - constants:
        problems.append(f"entry {code} has no constant on E")
    if len(constants) != len(codes):
        problems.append("two constants share a code")
    suffixes: dict[str, int] = {}
    for entry in ENTRIES:
        if entry.problem is not None:
            suffixes[entry.problem] = suffixes.get(entry.problem, 0) + 1
    for suffix, count in suffixes.items():
        if count > 1 and suffix not in GENERIC_FOR_PROBLEM:
            problems.append(f"problem type {suffix!r} is shared by {count} entries, no generic")
    for suffix, code in GENERIC_FOR_PROBLEM.items():
        if code not in seen or suffix not in suffixes:
            problems.append(f"generic {suffix!r} -> {code} does not match an entry")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render or check docs/ERROR_CODES.md.")
    parser.add_argument("--write", action="store_true", help="write the document")
    parser.add_argument("--check", action="store_true", help="exit 1 when the document is stale")
    args = parser.parse_args(argv)
    problems = check_consistent()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    document = render()
    if args.write:
        DOCUMENT_PATH.write_text(document)
        print(f"wrote {DOCUMENT_PATH} ({len(ENTRIES)} codes)")
        return 0
    current = DOCUMENT_PATH.read_text() if DOCUMENT_PATH.exists() else ""
    if args.check:
        if current != document:
            print(f"{DOCUMENT_PATH} is stale; run --write", file=sys.stderr)
            return 1
        print("up to date")
        return 0
    sys.stdout.write(document)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
