"""``NOT_BLANK_PATTERN`` (``basis/api/schemas/common.py``, EVAL_REPORT 124): the pattern the
OpenAPI document publishes for a reason that must not be blank says exactly what the server
enforces, to every program that reads it.

The defect it closes: ``RepriceIn.reason`` was published as "1 to 4,000 characters, no NUL"
while the model refused a reason that is empty after ``str.strip()``, so a reason of one
space was valid by the document and answered 422, which the Schemathesis contract test
reports whenever it draws one. Writing ``\\S`` in the pattern does not close it: ``\\s`` is
another set of characters in each regex dialect (the server's engine leaves out U+001C to
U+001F, which ``strip()`` removes), so the pattern lists the characters instead.

What is checked, for every Unicode code point (surrogates cannot be sent in JSON):

* the listed ranges are the characters ``str.strip()`` removes, no more and no fewer;
* the pattern accepts a one-character string exactly when it is not NUL and ``strip()``
  keeps it, in the three engines available here: Python's ``re`` (Schemathesis generates
  strings with it), the server's (pydantic), and jsonschema-rs (the contract test's
  validator). ECMA-262 was measured once with Node (section 124), not in this suite;
* ``RepriceIn`` accepts a reason exactly when the published pattern does, with the 422 for a
  blank reason and for a NUL worded as before;
* the three fields that carry the rule publish this pattern in the committed document;
* the one-line patterns (``LINE_PATTERN``, the intake's, the file name's) mean the same to
  the server and to Python, and never accept text that trims to nothing. They were written
  with ``\\s`` when this file was added and list their characters since EVAL_REPORT 125
  (``test_one_line_patterns.py`` has the checks against every reader).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Final

import jsonschema_rs
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import Field, TypeAdapter, ValidationError

from basis.api.openapi import OPENAPI_PATH
from basis.api.schemas.common import (
    LINE_PATTERN,
    NO_NUL_PATTERN,
    NOT_BLANK_PATTERN,
    STRIPPED_CHARS,
    STRIPPED_RANGES,
)
from basis.api.schemas.documents import FILENAME_PATTERN
from basis.api.schemas.objects import ExcludeIn
from basis.api.schemas.reprice import MAX_REASON, RepriceIn
from basis.domain.intake import TEXT_PATTERN

NUL: Final = "\x00"
# Every character a JSON string can carry: all code points but the surrogates.
CHARS: Final = [chr(cp) for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF]
STRIPPED: Final = frozenset(
    chr(cp) for first, last in STRIPPED_RANGES for cp in range(first, last + 1)
)
FINGERPRINT: Final = "0" * 64


def kept(char: str) -> bool:
    """What the server's rule says of one character: not NUL, and strip() keeps it."""
    return char != NUL and char.strip() != ""


def python_re(pattern: str) -> Callable[[str], bool]:
    compiled = re.compile(pattern)
    # JSON Schema patterns are not anchored: a validator searches.
    return lambda text: compiled.search(text) is not None


def server(pattern: str) -> Callable[[str], bool]:
    adapter = TypeAdapter(Annotated[str, Field(pattern=pattern)])

    def accepts(text: str) -> bool:
        try:
            adapter.validate_python(text)
        except ValidationError:
            return False
        return True

    return accepts


def jsonschema(pattern: str) -> Callable[[str], bool]:
    validator = jsonschema_rs.validator_for({"type": "string", "pattern": pattern})
    return lambda text: bool(validator.is_valid(text))


ENGINES: Final = {"python-re": python_re, "server": server, "jsonschema-rs": jsonschema}


def reprice(reason: str) -> RepriceIn:
    return RepriceIn.model_validate({"revision": 1, "fingerprint": FINGERPRINT, "reason": reason})


def reprice_accepts(reason: str) -> bool:
    try:
        reprice(reason)
    except ValidationError:
        return False
    return True


# --------------------------------------------------------------------------- the characters


def test_the_listed_ranges_are_exactly_what_strip_removes() -> None:
    removed = {char for char in CHARS if char.strip() == ""}
    assert removed == STRIPPED
    assert removed == {char for char in CHARS if char.isspace()}
    assert len(STRIPPED) == 29
    # The ones a shorthand class misses or adds, by dialect (section 124).
    assert {"\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\xa0", "\u3000"} <= STRIPPED
    assert "\ufeff" not in STRIPPED and "\u200b" not in STRIPPED


def test_the_class_matches_those_characters_and_no_others() -> None:
    one = re.compile(f"[{STRIPPED_CHARS}]")
    assert {char for char in CHARS if one.fullmatch(char)} == STRIPPED


def test_the_pattern_is_written_for_every_dialect() -> None:
    """ASCII only, anchored, and no shorthand class: JSON Schema (core, 6.4) asks authors to
    keep to literal characters, classes, ranges, quantifiers and anchors."""
    assert NOT_BLANK_PATTERN.isascii()
    assert NOT_BLANK_PATTERN.startswith("^") and NOT_BLANK_PATTERN.endswith("$")
    assert not re.search(r"\\[sSdDwWbBpP]", NOT_BLANK_PATTERN)
    # Every escape is \xhh or \uhhhh, which Python, Rust and ECMA-262 read alike.
    assert set(re.findall(r"\\(.)", NOT_BLANK_PATTERN)) == {"x", "u"}


# --------------------------------------------------------------------------- every reader


@pytest.mark.parametrize("engine", sorted(ENGINES))
def test_a_single_character_is_accepted_exactly_when_strip_keeps_it(engine: str) -> None:
    accepts = ENGINES[engine](NOT_BLANK_PATTERN)
    wrong = [f"U+{ord(char):04X}" for char in CHARS if accepts(char) != kept(char)]
    assert wrong == []


@pytest.mark.parametrize("engine", sorted(ENGINES))
def test_a_character_beside_text_is_refused_only_when_it_is_nul(engine: str) -> None:
    """Around a visible character anything but NUL may stand, before or after it."""
    accepts = ENGINES[engine](NOT_BLANK_PATTERN)
    wrong = [
        f"U+{ord(char):04X}"
        for char in CHARS
        if accepts(f"a{char}") != (char != NUL) or accepts(f"{char}a") != (char != NUL)
    ]
    assert wrong == []


CASES: Final = [
    ("", False),
    (" ", False),
    ("\t\n\x0b\x0c\r", False),
    ("\x1c\x1d\x1e\x1f", False),
    ("\x85\xa0\u1680\u2000\u200a\u2028\u2029\u202f\u205f\u3000", False),
    ("".join(sorted(STRIPPED)), False),
    (" " * MAX_REASON, False),
    (NUL, False),
    (f"a{NUL}", False),
    (f"{NUL}a", False),
    (f" {NUL} ", False),
    (f"{' ' * 10}a{NUL}", False),
    ("a" * (MAX_REASON - 1) + NUL, False),
    ("r", True),
    ("  r  ", True),
    ("\x1cr\x1f", True),
    ("\x0br\x0b", True),
    ("\u3000r\u3000", True),
    ("two\nlines", True),
    ("July 2024 HCI entered", True),
    # Not whitespace to strip(), so a reason: the zero-width space and the byte order mark
    # (which ECMA-262's \s would call whitespace).
    ("\u200b", True),
    ("\ufeff", True),
    (" " * (MAX_REASON - 1) + "r", True),
]


@pytest.mark.parametrize("engine", sorted(ENGINES))
@pytest.mark.parametrize(("text", "valid"), CASES, ids=[ascii(text)[:24] for text, _ in CASES])
def test_longer_strings(engine: str, text: str, valid: bool) -> None:
    assert ENGINES[engine](NOT_BLANK_PATTERN)(text) is valid
    # The rule the pattern stands for, said in Python.
    assert valid is (NUL not in text and text.strip() != "")


# --------------------------------------------------------------------------- the reprice reason


def test_reprice_publishes_the_pattern_and_keeps_its_bounds() -> None:
    reason = RepriceIn.model_json_schema()["properties"]["reason"]
    assert reason["pattern"] == NOT_BLANK_PATTERN
    assert (reason["minLength"], reason["maxLength"]) == (1, MAX_REASON)


def test_reprice_accepts_a_one_character_reason_exactly_when_the_document_does() -> None:
    """The published pattern is not the one pydantic runs for this field (the blank check is
    the model's validator, so its 422 keeps its wording): the two must be the same set."""
    published = python_re(RepriceIn.model_json_schema()["properties"]["reason"]["pattern"])
    wrong = [f"U+{ord(char):04X}" for char in CHARS if reprice_accepts(char) != published(char)]
    assert wrong == []


@pytest.mark.parametrize(("text", "valid"), CASES, ids=[ascii(text)[:24] for text, _ in CASES])
def test_reprice_agrees_on_longer_strings(text: str, valid: bool) -> None:
    # The empty reason is refused by minLength, which the document also states.
    assert reprice_accepts(text) is valid


# The alphabet where the rules bite: stripped characters, NUL, look-alikes that are not
# whitespace, and ordinary text.
ALPHABET: Final = st.sampled_from(
    [*sorted(STRIPPED), NUL, "\ufeff", "\u200b", "\x7f", "a", "\u00e9", "\u6f22"]
)


@settings(max_examples=500, derandomize=True, deadline=None)
@given(st.text(alphabet=ALPHABET, min_size=1, max_size=12))
def test_reprice_agrees_with_the_document_on_generated_reasons(text: str) -> None:
    published = RepriceIn.model_json_schema()["properties"]["reason"]["pattern"]
    in_document = all(engine(published)(text) for engine in ENGINES.values())
    assert reprice_accepts(text) is in_document
    assert in_document is (NUL not in text and text.strip() != "")


def test_the_422_for_a_blank_reason_is_worded_as_before() -> None:
    with pytest.raises(ValidationError) as blank:
        reprice("   ")
    (error,) = blank.value.errors()
    assert (error["type"], error["loc"]) == ("value_error", ())
    assert error["msg"] == "Value error, reason must not be blank"
    with pytest.raises(ValidationError) as nul:
        reprice(f"a{NUL}")
    (error,) = nul.value.errors()
    assert (error["type"], error["loc"]) == ("string_pattern_mismatch", ("reason",))
    assert error["ctx"] == {"pattern": NO_NUL_PATTERN}
    with pytest.raises(ValidationError) as empty:
        reprice("")
    (error,) = empty.value.errors()
    assert (error["type"], error["loc"]) == ("string_too_short", ("reason",))


# --------------------------------------------------------------------------- the other reasons


def exclusion_accepts(reason: str) -> bool:
    try:
        ExcludeIn.model_validate({"counted": False, "reason": reason})
    except ValidationError:
        return False
    return True


def test_the_exclusion_reason_is_refused_when_blank_or_with_a_nul() -> None:
    """``\\S`` let U+001C to U+001F through (trimmed to nothing afterwards: a 500) and a NUL
    anywhere beside a visible character (PostgreSQL refuses it: a 500)."""
    assert ExcludeIn.model_json_schema()["properties"]["reason"]["pattern"] == NOT_BLANK_PATTERN
    wrong = [f"U+{ord(char):04X}" for char in CHARS if exclusion_accepts(char) != kept(char)]
    assert wrong == []
    assert not exclusion_accepts(f"a{NUL}") and not exclusion_accepts(f"{NUL}a")
    assert exclusion_accepts("  a reflection  ") and exclusion_accepts("\x1ca\x1c")


def test_the_committed_document_states_the_rule_on_all_three_reasons() -> None:
    document: dict[str, Any] = json.loads(Path(OPENAPI_PATH).read_text(encoding="utf-8"))
    schemas = document["components"]["schemas"]
    assert schemas["RepriceIn"]["properties"]["reason"]["pattern"] == NOT_BLANK_PATTERN
    assert schemas["ExcludeIn"]["properties"]["reason"]["pattern"] == NOT_BLANK_PATTERN
    opened = document["paths"]["/v1/ops/studies/{study_id}/documents/{document_id}/content"]["get"]
    (reason,) = [p for p in opened["parameters"] if p["name"] == "reason"]
    assert reason["schema"]["pattern"] == NOT_BLANK_PATTERN
    assert (reason["schema"]["minLength"], reason["schema"]["maxLength"]) == (3, 300)


# --------------------------------------------------------------------------- the \s patterns


@pytest.mark.parametrize(
    "pattern",
    [LINE_PATTERN, TEXT_PATTERN, FILENAME_PATTERN],
    ids=["line", "intake-text", "filename"],
)
def test_the_one_line_patterns_mean_the_same_to_the_server_and_to_python(pattern: str) -> None:
    """U+001C to U+001F and U+0085, where the server's ``\\s`` and Python's differ, are
    refused as control characters, so this held while the patterns were written with
    ``\\s`` and holds now that they list their characters: the contract test never draws a
    value the server reads differently, and what is accepted always has a character left
    after the trim that follows."""
    in_python, on_server = python_re(pattern), server(pattern)
    wrong = [f"U+{ord(char):04X}" for char in CHARS if in_python(char) != on_server(char)]
    assert wrong == []
    blank = [f"U+{ord(char):04X}" for char in CHARS if on_server(char) and char.strip() == ""]
    assert blank == []
