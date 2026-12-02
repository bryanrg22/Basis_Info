"""``PUT /v1/me/signer`` through the API and through the committed OpenAPI document
(EVAL_REPORT 125): what the document calls valid the API accepts, and what the document calls
invalid the API refuses, for every character ``str.strip()`` removes, every control
character, the length limits and the license state.

Before this change ``SignerDetails`` trimmed its strings before it validated them, so the API
accepted what the document refuses: a name with a tab or U+001C in front, 500 characters
followed by two spaces, a license state of `` NY ``. Schemathesis's negative-data check would
report "accepted invalid data" on any of them if it drew one; here each is sent, so nothing is
left to the draw.

The document is read with jsonschema-rs, the validator the contract test itself uses. The
characters come from ``str.strip()`` and from the Unicode ranges here, not from the pattern,
so this file states the rule independently (and runs against a tree without the fix: it fails
there). Real Postgres; synthetic rows.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import jsonschema_rs
import pytest
from apitest_support import Api

from basis.api.openapi import OPENAPI_PATH
from basis.report.inputs import US_LICENSING_JURISDICTIONS
from tests.api.test_report_signing import put

pytestmark = pytest.mark.integration

ME: Final = "/v1/me/signer"
DOCUMENT: Final[dict[str, Any]] = json.loads(Path(OPENAPI_PATH).read_text(encoding="utf-8"))
ALICE: Final[dict[str, Any]] = {
    "name": "Alice Licensee",
    "credentials": "PE",
    "license_number": "PE-012345",
    "license_state": "NY",
}
# The 29 characters strip() removes (Unicode 15.0).
BLANKS: Final = [chr(cp) for cp in range(0x110000) if chr(cp).strip() == ""]
# C0, DEL and C1: what "one line, no control characters" refuses. Ten of them are in BLANKS
# (the tab to the carriage return, U+001C to U+001F, U+0085).
CONTROLS: Final = [chr(cp) for cp in (*range(0x00, 0x20), *range(0x7F, 0xA0))]
ZERO_WIDTH_SPACE: Final = chr(0x200B)
BYTE_ORDER_MARK: Final = chr(0xFEFF)
# Every character whose handling could differ between the document and the API, once each.
PROBED: Final = sorted({*BLANKS, *CONTROLS, ZERO_WIDTH_SPACE, BYTE_ORDER_MARK})
MAX_LENGTH: Final = {"name": 500, "credentials": 500, "license_number": 50}
# One difference this file knows of and does not hide: the pattern's `\s` means the byte
# order mark too to jsonschema-rs and to ECMA-262, not to the server (EVAL_REPORT 124.1), so a
# text of only byte order marks is invalid by the document and accepted.
KNOWN: Final = {
    (field, BYTE_ORDER_MARK * count)
    for field in ("name", "credentials", "license_number")
    for count in (1, 3)
}


def body_validator() -> Any:
    """The committed document's schema of the ``PUT``'s JSON body."""
    body = DOCUMENT["paths"][ME]["put"]["requestBody"]["content"]["application/json"]
    return jsonschema_rs.validator_for({**body["schema"], "components": DOCUMENT["components"]})


def text_values(limit: int) -> list[str]:
    """Values of one text field: each probed character alone, in front of text, behind it and
    inside it; the length limit from both sides, with and without padding."""
    around = [
        form
        for char in PROBED
        for form in (char, char * 3, f"{char}Ada", f"Ada{char}", f"Ada{char}Lovelace")
    ]
    lengths = [
        "",
        "x",
        "x" * limit,
        "x" * (limit + 1),
        # Within the limit only once trimmed: the document counts the string as sent.
        "x" * limit + "  ",
        "  " + "x" * limit,
        " " + "x" * (limit - 1) + " ",
        # Within the limit as sent, padded.
        " " + "x" * (limit - 2) + " ",
        " " * limit,
        # One code point each, two UTF-16 units: the limit counts code points.
        chr(0x1F600) * limit,
        chr(0x1F600) * (limit + 1),
    ]
    return [*around, *lengths, "  Alice Licensee ", "Zoë Müller-O'Neil, Jr."]


def state_values() -> list[str]:
    codes = sorted(US_LICENSING_JURISDICTIONS)
    padded = [form for char in BLANKS for form in (f"{char}NY", f"NY{char}", f"{char}NY{char}")]
    return [*codes, *padded, " NY ", "ny", "Ny", "AS", "XX", "N", "NYC", "", " ", "N Y"]


async def disagreements(api: Api, field: str, values: list[str]) -> list[tuple[str, bool, int]]:
    """Each value sent as ``field`` of otherwise valid details: the ones where the document
    and the API differ, as (value, valid by the document, status)."""
    document = body_validator()
    found = []
    for value in values:
        body = {**ALICE, field: value}
        valid = document.is_valid(body)
        response = await put(api, "alice", ME, body)
        assert response.status_code in (200, 422), (ascii(value), response.text)
        if valid != (response.status_code == 200) and (field, value) not in KNOWN:
            found.append((ascii(value), valid, response.status_code))
        if (field, value) in KNOWN:
            # Still true: when it stops being true the entry is removed.
            assert (valid, response.status_code) == (False, 200), ascii(value)
        if response.status_code == 422:
            assert [field] == sorted({e["loc"][-1] for e in response.json()["errors"]}), ascii(
                value
            )
    return found


def listed(found: list[tuple[str, bool, int]]) -> str:
    """Every disagreement on a line of its own (pytest cuts a long list short)."""
    lines = [
        f"{value[:60]} ({len(value)} characters as written): "
        f"{'valid' if valid else 'invalid'} by the document, answered {status}"
        for value, valid, status in found
    ]
    return f"{len(found)} disagreements\n" + "\n".join(lines)


def test_the_characters_this_file_sends() -> None:
    assert len(BLANKS) == 29 and len(CONTROLS) == 65
    assert len(set(BLANKS) & set(CONTROLS)) == 10
    assert ZERO_WIDTH_SPACE not in BLANKS and BYTE_ORDER_MARK not in BLANKS
    assert len(PROBED) == 86
    assert len(state_values()) == 55 + 29 * 3 + 10


def test_the_document_is_valid_for_the_details_this_file_varies() -> None:
    document = body_validator()
    assert document.is_valid(ALICE)
    assert not document.is_valid({**ALICE, "name": None})
    assert not document.is_valid({**ALICE, "seal": "x"})


@pytest.mark.parametrize("field", ["name", "credentials", "license_number"])
async def test_a_text_field_is_accepted_exactly_when_the_document_calls_it_valid(
    api: Api, field: str
) -> None:
    found = await disagreements(api, field, text_values(MAX_LENGTH[field]))
    assert not found, listed(found)


async def test_the_license_state_is_accepted_exactly_when_the_document_calls_it_valid(
    api: Api,
) -> None:
    found = await disagreements(api, "license_state", state_values())
    assert not found, listed(found)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "\tAlice Licensee"),
        ("name", "Alice Licensee\n"),
        ("name", "Alice Licensee\r\n"),
        ("name", f"{chr(0x1C)}Alice Licensee"),
        ("name", f"Alice Licensee{chr(0x85)}"),
        ("name", "x" * 500 + "  "),
        ("credentials", "\tPE"),
        ("credentials", "x" * 500 + " "),
        ("license_number", "PE-012345\n"),
        ("license_number", "1" * 50 + " "),
        ("license_state", " NY "),
        ("license_state", "NY\n"),
    ],
    ids=ascii,
)
async def test_what_the_document_refuses_is_422_and_nothing_is_written(
    api: Api, field: str, value: str
) -> None:
    """The requests ``main`` answered 200 to (EVAL_REPORT 125.2), each on its own."""
    body = {**ALICE, field: value}
    assert not body_validator().is_valid(body)
    refused = await put(api, "alice", ME, body)
    assert refused.status_code == 422, refused.text
    assert [e["loc"] for e in refused.json()["errors"]] == [["body", field]]
    assert (await api.get("alice", ME)).json()["version"] == 0
