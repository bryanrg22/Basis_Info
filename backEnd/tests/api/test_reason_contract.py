"""A reason that must not be blank, through the API and through the committed OpenAPI
document (EVAL_REPORT 124): what the document calls valid the API accepts, and what the API
refuses the document calls invalid, for every character ``str.strip()`` removes and for NUL.

The three routes that take such a reason:

* ``POST /v1/studies/{id}/assets/reprice`` (``RepriceIn.reason``). The reproduction of the
  contract-test flake: the document said "1 to 4,000 characters, no NUL", the API answered
  422 to a reason of one space or one vertical tab. Schemathesis reported it whenever it
  drew one; here every such character is sent, so nothing is left to the draw.
* ``PATCH .../objects/{object_id}`` to mark an instance Not counted (``ExcludeIn.reason``),
  published as ``\\S``: a reason of U+001C to U+001F passed the server's engine, was trimmed
  to nothing and answered 500; a NUL beside a letter reached PostgreSQL and answered 500.
* ``GET /v1/ops/studies/{id}/documents/{document_id}/content`` (an operator opens a firm's
  file): a reason of three spaces was recorded on the firm's timeline as an empty reason,
  and a NUL answered 500.

The document is read with jsonschema-rs, the validator the contract test itself uses. The
characters come from ``str.strip()`` here, not from the pattern's own table, so this file
states the rule independently (and runs against a tree without the fix: it fails there).
Real Postgres; synthetic rows.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Final

import httpx
import jsonschema_rs
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, build_api_app
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_engineer_overrides import one, patch
from test_objects import seeded_photo
from test_ops_documents import OPERATOR, accesses, content, firm_study
from test_reprice import at_assets_review, counts, preview

from basis.api.openapi import OPENAPI_PATH
from basis.db.models import Correction, PhotoObject
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

DOCUMENT: Final[dict[str, Any]] = json.loads(Path(OPENAPI_PATH).read_text(encoding="utf-8"))
NUL: Final = chr(0)
# The 29 characters strip() removes (Unicode 15.0): the tab to the carriage return, U+001C
# to the space, U+0085, U+00A0, U+1680, U+2000 to U+200A, U+2028, U+2029, U+202F, U+205F,
# U+3000.
BLANKS: Final = [chr(cp) for cp in range(0x110000) if chr(cp).strip() == ""]
# Not whitespace to strip(), so they count as text: the zero-width space, the byte order mark.
ZERO_WIDTH_SPACE: Final = chr(0x200B)
BYTE_ORDER_MARK: Final = chr(0xFEFF)
FILE_SEPARATOR: Final = chr(0x1C)
UNIT_SEPARATOR: Final = chr(0x1F)

REPRICE: Final = "/v1/studies/{study_id}/assets/reprice"
OBJECT: Final = "/v1/studies/{study_id}/photos/{document_id}/objects/{object_id}"
OPEN: Final = "/v1/ops/studies/{study_id}/documents/{document_id}/content"

BLANK_ERROR: Final = {
    "loc": ["body"],
    "detail": "Value error, reason must not be blank",
    "type": "value_error",
}


def body_validator(method: str, template: str) -> Any:
    """The committed document's schema of the operation's JSON body."""
    body = DOCUMENT["paths"][template][method]["requestBody"]["content"]["application/json"]
    return jsonschema_rs.validator_for({**body["schema"], "components": DOCUMENT["components"]})


def query_validator(method: str, template: str, name: str) -> Any:
    (parameter,) = [
        p
        for p in DOCUMENT["paths"][template][method]["parameters"]
        if p["name"] == name and p["in"] == "query"
    ]
    return jsonschema_rs.validator_for(parameter["schema"])


def refused_reasons(length: int = 1) -> list[str]:
    """Reasons no route may accept: each stripped character alone (``length`` times), all of
    them together, and a NUL alone and beside text."""
    blank = [char * length for char in BLANKS]
    return [*blank, "".join(BLANKS), NUL * length, f"abc{NUL}", f"{NUL}abc", f"   {NUL}"]


def test_strip_removes_the_29_characters_this_file_sends() -> None:
    assert len(BLANKS) == 29
    assert {chr(0x0B), FILE_SEPARATOR, UNIT_SEPARATOR, chr(0x85), chr(0xA0), chr(0x3000)} <= set(
        BLANKS
    )
    assert ZERO_WIDTH_SPACE not in BLANKS and BYTE_ORDER_MARK not in BLANKS


# --------------------------------------------------------------------------- reprice


async def test_a_blank_reprice_reason_is_invalid_by_the_document_and_refused_by_the_api(
    api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await at_assets_review(api, seed, sessionmaker)
    shown = await preview(api, sid)
    document = body_validator("post", REPRICE)
    before = await counts(sessionmaker, sid)
    disagreements = []
    for reason in ["", *refused_reasons()]:
        body = {"revision": 1, "fingerprint": shown["fingerprint"], "reason": reason}
        response = await api.post("alice", f"/v1/studies/{sid}/assets/reprice", body)
        if document.is_valid(body) or response.status_code != 422:
            disagreements.append((ascii(reason), document.is_valid(body), response.status_code))
        if response.status_code == 422:
            # The 422 a client has always had: blank is the model's message at the body, an
            # empty reason or a NUL is the field's.
            errors = response.json()["errors"]
            if reason and NUL not in reason:
                assert errors == [BLANK_ERROR], ascii(reason)
            else:
                assert [e["loc"] for e in errors] == [["body", "reason"]], ascii(reason)
    assert disagreements == []
    assert await counts(sessionmaker, sid) == before


@pytest.mark.parametrize(
    "reason",
    [
        "r",
        "  July 2024 HCI entered  ",
        f"{FILE_SEPARATOR}r{UNIT_SEPARATOR}",
        f"{chr(0x0B)}r{chr(0x3000)}",
        ZERO_WIDTH_SPACE,
        BYTE_ORDER_MARK,
    ],
    ids=ascii,
)
async def test_a_reprice_reason_with_text_is_valid_by_the_document_and_accepted(
    api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession], reason: str
) -> None:
    sid = await at_assets_review(api, seed, sessionmaker)
    shown = await preview(api, sid)
    body = {"revision": 1, "fingerprint": shown["fingerprint"], "reason": reason}
    assert body_validator("post", REPRICE).is_valid(body)
    response = await api.post("alice", f"/v1/studies/{sid}/assets/reprice", body)
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        stored = (
            await session.scalars(select(Correction).where(Correction.study_id == uuid.UUID(sid)))
        ).all()
    # Recorded as written, as before.
    assert stored and all(row.reason == reason for row in stored)


# --------------------------------------------------------------------------- Not counted


async def test_a_blank_exclusion_reason_is_invalid_by_the_document_and_refused_by_the_api(
    api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid, photo, ids = await seeded_photo(api, seed, sessionmaker)
    document = body_validator("patch", OBJECT)
    disagreements = []
    for reason in ["", *refused_reasons()]:
        body = {"counted": False, "reason": reason}
        response = await patch(api, "alice", one(sid, photo, ids["window"]), body)
        located = response.status_code == 422 and ["body", "not_counted", "reason"] in [
            e["loc"] for e in response.json()["errors"]
        ]
        if document.is_valid(body) or not located:
            disagreements.append((ascii(reason), document.is_valid(body), response.status_code))
    assert disagreements == []
    async with sessionmaker() as session:
        row = await session.get(PhotoObject, ids["window"])
    assert row is not None and row.counted and row.excluded_at is None


@pytest.mark.parametrize(
    ("reason", "stored"),
    [
        ("a mirror image", "a mirror image"),
        (f"{FILE_SEPARATOR} a mirror image {UNIT_SEPARATOR}", "a mirror image"),
        (f"{chr(0xA0)}drawn twice{chr(0x0B)}", "drawn twice"),
        (ZERO_WIDTH_SPACE, ZERO_WIDTH_SPACE),
    ],
    ids=ascii,
)
async def test_an_exclusion_reason_with_text_is_valid_by_the_document_and_stored_trimmed(
    api: Api,
    seed: Seed,
    sessionmaker: async_sessionmaker[AsyncSession],
    reason: str,
    stored: str,
) -> None:
    sid, photo, ids = await seeded_photo(api, seed, sessionmaker)
    body = {"counted": False, "reason": reason}
    assert body_validator("patch", OBJECT).is_valid(body)
    response = await patch(api, "alice", one(sid, photo, ids["window"]), body)
    assert response.status_code == 200, response.text
    assert response.json()["exclusion"]["reason"] == stored


# --------------------------------------------------------------------------- the operator's open


@pytest.fixture
async def operator_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    """The app with one platform operator (as ``test_ops_documents.py`` builds it)."""
    app = build_api_app(
        api_settings(database_url, ops_operator_uids=(OPERATOR,)), sessionmaker, storage, verifier
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


async def test_a_blank_reason_to_open_a_file_is_invalid_by_the_document_and_records_nothing(
    api: Api,
    operator_api: Api,
    storage: LocalStorage,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    sid, document_row = await firm_study(api, operator_api, storage)
    document = query_validator("get", OPEN, "reason")
    disagreements = []
    # Three of each: the reason's own minimum length, so only blankness refuses them.
    for reason in refused_reasons(length=3):
        response = await operator_api.get(
            OPERATOR, content(sid, document_row["id"]), params={"reason": reason}
        )
        if document.is_valid(reason) or response.status_code != 422:
            disagreements.append((ascii(reason), document.is_valid(reason), response.status_code))
    assert disagreements == []
    assert await accesses(sessionmaker, sid) == []


async def test_a_reason_with_text_opens_the_file_and_is_recorded_trimmed(
    api: Api,
    operator_api: Api,
    storage: LocalStorage,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    sid, document_row = await firm_study(api, operator_api, storage)
    reason = f"{FILE_SEPARATOR} support: a stuck study {chr(0x3000)}"
    assert query_validator("get", OPEN, "reason").is_valid(reason)
    response = await operator_api.get(
        OPERATOR, content(sid, document_row["id"]), params={"reason": reason}
    )
    assert response.status_code == 200, response.text
    (recorded,) = await accesses(sessionmaker, sid)
    assert recorded.detail["reason"] == "support: a stuck study"
