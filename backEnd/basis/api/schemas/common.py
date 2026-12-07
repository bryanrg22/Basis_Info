"""Shared request/response building blocks.

Text that reaches PostgreSQL must not contain NUL: ``TEXT`` columns and ``JSONB`` strings
reject it, which would surface as a 500. Request strings therefore carry
:data:`NO_NUL_PATTERN`, so the OpenAPI contract states the rule and clients get a 422.
Integers that reach an ``INT`` column are bounded to int32 for the same reason.

Numbers must be JSON numbers: :data:`JSON_NUMBER` refuses strings and booleans that
pydantic's lax mode would otherwise coerce (``"1"`` -> 1, ``true`` -> 1), so a value the
schema calls invalid is never accepted.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

NO_NUL_PATTERN: Final = r"^[^\x00]*$"
INT32_MAX: Final = 2**31 - 1

# The characters Python's ``str.strip()`` removes (``str.isspace()``, Unicode 15.0), as
# inclusive code point ranges. They are written out because ``\s`` is a different set in
# every regex dialect that reads the OpenAPI document (EVAL_REPORT 124): the server's engine
# leaves out U+001C to U+001F, ECMA-262 and the contract test's validator leave out those and
# U+0085 and add U+FEFF. A pattern with ``\s`` therefore says one thing to the server and
# another to a client; a class of code points says the same thing to all of them, and JSON
# Schema asks schema authors to keep to such classes (core, section 6.4).
STRIPPED_RANGES: Final = (
    (0x09, 0x0D),
    (0x1C, 0x20),
    (0x85, 0x85),
    (0xA0, 0xA0),
    (0x1680, 0x1680),
    (0x2000, 0x200A),
    (0x2028, 0x2029),
    (0x202F, 0x202F),
    (0x205F, 0x205F),
    (0x3000, 0x3000),
)


# The control characters a one-line value never carries: C0, DEL and C1.
CONTROL_RANGES: Final = ((0x00, 0x1F), (0x7F, 0x9F))


def _escaped(code_point: int) -> str:
    """The escape every dialect reads: two hex digits below U+0100, four from there on."""
    return f"\\x{code_point:02x}" if code_point < 0x100 else f"\\u{code_point:04x}"


def char_class(*ranges: tuple[int, int]) -> str:
    """The inside of a character class for the union of ``ranges`` (inclusive code points):
    sorted, with overlapping and adjacent ranges written as one."""
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return "".join(
        _escaped(first) if first == last else f"{_escaped(first)}-{_escaped(last)}"
        for first, last in merged
    )


# The inside of a character class: ``[{STRIPPED_CHARS}]`` is one character strip() removes.
STRIPPED_CHARS: Final = char_class(*STRIPPED_RANGES)
# A control character or one strip() removes: what "a visible character" is not.
CONTROL_OR_STRIPPED_CHARS: Final = char_class(*CONTROL_RANGES, *STRIPPED_RANGES)
# Text that is not blank: no NUL, and at least one character ``str.strip()`` keeps. The
# leading class and the one after it share no character, so the match never backtracks.
# ``tests/unit/api/test_not_blank_pattern.py`` checks it against strip() for every code point.
NOT_BLANK_PATTERN: Final = rf"^[{STRIPPED_CHARS}]*[^\x00{STRIPPED_CHARS}][^\x00]*$"
# One-line text with at least one visible character: no control characters (C0, DEL, C1)
# and not only characters strip() removes. Values are trimmed after validation, and what the
# pattern accepts never trims to nothing. The visible character was written
# ``[^\x00-\x1f\x7f-\x9f\s]`` until EVAL_REPORT 125: the same set to the server (its ``\s``
# differs from strip() only inside the control characters, already refused), but ECMA-262 and
# jsonschema-rs count U+FEFF as ``\s``, so they refused a value of only byte order marks that
# the server accepts. ``tests/unit/api/test_one_line_patterns.py`` holds the released patterns
# and checks every code point against them.
_LINE_CHAR: Final = rf"[^{char_class(*CONTROL_RANGES)}]"
_VISIBLE_CHAR: Final = rf"[^{CONTROL_OR_STRIPPED_CHARS}]"
LINE_PATTERN: Final = rf"^{_LINE_CHAR}*{_VISIBLE_CHAR}{_LINE_CHAR}*$"


def _json_number(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("must be a JSON number, not a string or boolean")
    return value


# The validator comes after the constraints in the metadata so the constraints stay on
# the integer schema and appear in the JSON schema as minimum/maximum.
JSON_NUMBER: Final = BeforeValidator(_json_number)
# A rejection stores revision + 1 in an INT column, so the largest decidable revision is
# one below the int32 maximum (found by the Schemathesis contract test: INT32_MAX
# overflowed the transition's bind parameter and answered 500).
MAX_REVISION: Final = INT32_MAX - 1
Revision = Annotated[
    int,
    Field(ge=1, le=MAX_REVISION, description="Output revision (>= 1)."),
    JSON_NUMBER,
]


class RequestModel(BaseModel):
    """Base for request bodies: unknown fields are rejected, not silently dropped.

    Strings are not stripped before validation: the patterns in the schema are what the
    server enforces, character for character, so the OpenAPI contract is exact.
    """

    model_config = ConfigDict(extra="forbid")


class ResponseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)
