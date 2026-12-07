"""The one-line patterns (``LINE_PATTERN``, the intake's ``TEXT_PATTERN``, the upload's
``FILENAME_PATTERN``) list their characters instead of writing ``\\s`` (EVAL_REPORT 125).

``\\s`` is another set of characters in each regex dialect (EVAL_REPORT 124.1). In these
patterns the server and Python agreed all the same, because the control characters they
differ on are refused first; ECMA-262 and jsonschema-rs (the contract test's validator) count
U+FEFF as ``\\s``, so to them a value of only byte order marks was invalid, and the server
accepted it. The patterns now name the characters ``str.strip()`` removes, by code point.

What is checked, for every Unicode code point (surrogates cannot be sent in JSON), alone and
beside a letter:

* the server accepts exactly what it accepted with the released patterns, kept here as
  literals: the rewrite changes what the document says, not what the API does;
* the released patterns differed between the server and jsonschema-rs on U+FEFF and nothing
  else, which is the difference the rewrite closes;
* the new patterns mean the same in Python's ``re`` (Schemathesis generates strings with
  it), on the server (pydantic) and in jsonschema-rs, and that meaning is the rule written
  here without a regex. ECMA-262 was measured once with Node (section 125), not in this suite;
* what a pattern accepts is never trimmed to nothing;
* the committed document publishes the new patterns and no ``\\s`` anywhere.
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
    CONTROL_OR_STRIPPED_CHARS,
    CONTROL_RANGES,
    LINE_PATTERN,
    STRIPPED_RANGES,
    char_class,
)
from basis.api.schemas.documents import FILENAME_PATTERN
from basis.domain.intake import TEXT_PATTERN

# As released before EVAL_REPORT 125 (main at ef177ca9).
RELEASED: Final = {
    "line": r"^[^\x00-\x1f\x7f-\x9f]*[^\x00-\x1f\x7f-\x9f\s][^\x00-\x1f\x7f-\x9f]*$",
    "filename": (
        r"^[^\x00-\x1f\x7f-\x9f/\\]*[^\x00-\x1f\x7f-\x9f/\\.\s][^\x00-\x1f\x7f-\x9f/\\]*$"
    ),
}
NOW: Final = {"line": LINE_PATTERN, "filename": FILENAME_PATTERN}
# Every character a JSON string can carry: all code points but the surrogates.
CHARS: Final = [chr(cp) for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF]
BYTE_ORDER_MARK: Final = "\ufeff"
# Not allowed anywhere in the value / not enough on its own, beyond the shared rule.
NEVER: Final = {"line": "", "filename": "/\\"}
NOT_ENOUGH: Final = {"line": "", "filename": "/\\."}
FORMS: Final[dict[str, Callable[[str], str]]] = {
    "alone": lambda char: char,
    "after a letter": lambda char: f"a{char}",
    "before a letter": lambda char: f"{char}a",
}


def control(char: str) -> bool:
    return ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F


def rule(name: str, form: str, char: str) -> bool:
    """The rule without a regex: no control character (nor a path separator in a file name),
    and at least one character that ``strip()`` keeps (and is not a dot in a file name)."""
    if control(char) or char in NEVER[name]:
        return False
    return form != "alone" or (char.strip() != "" and char not in NOT_ENOUGH[name])


def python_re(pattern: str, texts: list[str]) -> list[bool]:
    compiled = re.compile(pattern)
    # JSON Schema patterns are not anchored: a validator searches.
    return [compiled.search(text) is not None for text in texts]


def server(pattern: str, texts: list[str]) -> list[bool]:
    """pydantic's verdict on each text (one validation of the whole list: its error names
    every refused index)."""
    adapter = TypeAdapter(list[Annotated[str, Field(pattern=pattern)]])
    try:
        adapter.validate_python(texts)
    except ValidationError as refused:
        bad = {error["loc"][0] for error in refused.errors(include_input=False)}
        return [index not in bad for index in range(len(texts))]
    return [True] * len(texts)


def jsonschema(pattern: str, texts: list[str]) -> list[bool]:
    validator = jsonschema_rs.validator_for({"type": "string", "pattern": pattern})
    return [bool(validator.is_valid(text)) for text in texts]


ENGINES: Final = {"python-re": python_re, "server": server, "jsonschema-rs": jsonschema}
LINE_FEED: Final = "\n"


def except_pythons_dollar(engine: str, texts: list[str], verdicts: list[bool]) -> list[bool]:
    """Python's ``$`` also matches before a line feed that ends the string, so ``re`` alone
    calls ``"a\\n"`` a match of any pattern here; Rust's and ECMA-262's ``$`` do not. That is
    Python's anchor, not these patterns' classes, the same before and after the rewrite, and
    pinned by ``test_pythons_dollar_matches_before_a_final_line_feed``: for ``re`` such a
    text is read without that line feed's help, as refused."""
    if engine != "python-re":
        return verdicts
    return [ok and not text.endswith(LINE_FEED) for text, ok in zip(texts, verdicts, strict=True)]


def code_points(differing: list[bool]) -> list[str]:
    return [f"U+{ord(char):04X}" for char, differs in zip(CHARS, differing, strict=True) if differs]


def test_the_server_helper_reports_each_refused_text() -> None:
    assert server(LINE_PATTERN, ["a", " ", "b", "\t", ""]) == [True, False, True, False, False]
    assert server(LINE_PATTERN, ["a", "b"]) == [True, True]


# --------------------------------------------------------------------------- how they are written


def test_the_intake_pattern_is_the_api_pattern() -> None:
    assert TEXT_PATTERN == LINE_PATTERN


def test_the_class_lists_the_control_and_the_stripped_characters() -> None:
    listed = re.compile(f"[{CONTROL_OR_STRIPPED_CHARS}]")
    assert {char for char in CHARS if listed.fullmatch(char)} == {
        char for char in CHARS if control(char) or char.strip() == ""
    }
    # 65 control characters and 29 stripped ones, 10 of them both.
    assert len([char for char in CHARS if listed.fullmatch(char)]) == 84
    assert CONTROL_OR_STRIPPED_CHARS == (
        r"\x00-\x20\x7f-\xa0\u1680\u2000-\u200a\u2028-\u2029\u202f\u205f\u3000"
    )


def test_ranges_are_merged_when_they_overlap_or_touch() -> None:
    assert char_class((0x41, 0x43), (0x42, 0x45), (0x46, 0x46), (0x50, 0x50)) == (r"\x41-\x46\x50")
    assert char_class((0x3000, 0x3000), (0x09, 0x0D)) == r"\x09-\x0d\u3000"
    assert char_class(*CONTROL_RANGES) == r"\x00-\x1f\x7f-\x9f"
    # Unchanged by the merge: the not-blank pattern's class (EVAL_REPORT 124).
    assert char_class(*STRIPPED_RANGES) == (
        r"\x09-\x0d\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028-\u2029\u202f\u205f\u3000"
    )


@pytest.mark.parametrize("name", sorted(NOW))
def test_the_pattern_is_written_for_every_dialect(name: str) -> None:
    """ASCII only, anchored, and no shorthand class: JSON Schema (core, 6.4) asks authors to
    keep to literal characters, classes, ranges, quantifiers and anchors."""
    pattern = NOW[name]
    assert pattern.isascii()
    assert pattern.startswith("^") and pattern.endswith("$")
    assert not re.search(r"\\[sSdDwWbBpP]", pattern)
    # \xhh and \uhhhh, which Python, Rust and ECMA-262 read alike; the file name also
    # escapes the backslash.
    assert set(re.findall(r"\\(.)", pattern)) == {"x", "u"} | set(NEVER[name][1:])
    assert re.search(r"\\s", RELEASED[name])


# --------------------------------------------------------------------------- the server, unchanged


@pytest.mark.parametrize("form", sorted(FORMS))
@pytest.mark.parametrize("name", sorted(NOW))
def test_the_server_accepts_what_it_accepted_with_the_released_pattern(
    name: str, form: str
) -> None:
    texts = [FORMS[form](char) for char in CHARS]
    before, after = server(RELEASED[name], texts), server(NOW[name], texts)
    assert code_points([b != a for b, a in zip(before, after, strict=True)]) == []


@pytest.mark.parametrize("name", sorted(NOW))
def test_the_released_pattern_differed_on_the_byte_order_mark_alone(name: str) -> None:
    """The difference this change closes: the document's reader refused a value of only
    U+FEFF, the server accepted it."""
    on_server, in_document = server(RELEASED[name], CHARS), jsonschema(RELEASED[name], CHARS)
    differing = code_points([s != d for s, d in zip(on_server, in_document, strict=True)])
    assert differing == ["U+FEFF"]
    assert on_server[CHARS.index(BYTE_ORDER_MARK)]
    assert not in_document[CHARS.index(BYTE_ORDER_MARK)]


# --------------------------------------------------------------------------- every reader


@pytest.mark.parametrize("form", sorted(FORMS))
@pytest.mark.parametrize("engine", sorted(ENGINES))
@pytest.mark.parametrize("name", sorted(NOW))
def test_every_reader_applies_the_rule(name: str, engine: str, form: str) -> None:
    texts = [FORMS[form](char) for char in CHARS]
    accepted = except_pythons_dollar(engine, texts, ENGINES[engine](NOW[name], texts))
    expected = [rule(name, form, char) for char in CHARS]
    assert code_points([a != e for a, e in zip(accepted, expected, strict=True)]) == []


@pytest.mark.parametrize("name", sorted(NOW))
def test_pythons_dollar_matches_before_a_final_line_feed(name: str) -> None:
    """The one place Python's ``re`` reads these patterns differently, released or new."""
    texts = [f"a{char}" for char in CHARS]
    for pattern in (RELEASED[name], NOW[name]):
        in_python, on_server = python_re(pattern, texts), server(pattern, texts)
        differing = code_points([p != s for p, s in zip(in_python, on_server, strict=True)])
        assert differing == ["U+000A"]
        assert python_re(pattern, ["a\n"]) == [True] and server(pattern, ["a\n"]) == [False]


@pytest.mark.parametrize("name", sorted(NOW))
def test_the_byte_order_mark_is_text_to_every_reader(name: str) -> None:
    for engine, accepts in ENGINES.items():
        assert accepts(NOW[name], [BYTE_ORDER_MARK, BYTE_ORDER_MARK * 3]) == [True, True], engine


@pytest.mark.parametrize("name", sorted(NOW))
def test_what_is_accepted_is_never_trimmed_to_nothing(name: str) -> None:
    accepted = server(NOW[name], CHARS)
    blank = [char for char, ok in zip(CHARS, accepted, strict=True) if ok and not char.strip()]
    assert blank == []


# Longer strings: the characters the dialects disagree about, the separators and a letter.
ALPHABET: Final = "a ./\\\t\n\x0b\x1c\x1f\x7f\x85\xa0\u1680\u2003\u2028\u200b\u3000\ufeff"
CASES: Final = [
    "",
    " ",
    "   ",
    "a",
    " a ",
    "a b",
    "\ufeff",
    " \ufeff ",
    "\u200b",
    "\xa0\u3000",
    "\xa0a\u3000",
    "a\tb",
    "a\nb",
    "a\x85",
    ".",
    "..",
    " . ",
    ".a",
    "a/b",
    "a\\b",
    "report.pdf",
    " report.pdf ",
]


@pytest.mark.parametrize("name", sorted(NOW))
def test_longer_strings_are_read_alike_and_as_before(name: str) -> None:
    before = server(RELEASED[name], CASES)
    for engine, accepts in ENGINES.items():
        assert except_pythons_dollar(engine, CASES, accepts(NOW[name], CASES)) == before, engine
    assert [text for text, ok in zip(CASES, before, strict=True) if ok][:2] == ["a", " a "]


@pytest.mark.parametrize("name", sorted(NOW))
@settings(max_examples=300, derandomize=True, deadline=None)
@given(texts=st.lists(st.text(alphabet=ALPHABET, max_size=12), min_size=1, max_size=20))
def test_generated_strings_are_read_alike_and_as_before(name: str, texts: list[str]) -> None:
    before = server(RELEASED[name], texts)
    for engine, accepts in ENGINES.items():
        assert except_pythons_dollar(engine, texts, accepts(NOW[name], texts)) == before, engine


# --------------------------------------------------------------------------- the document


def published_patterns(node: Any) -> list[str]:
    if isinstance(node, dict):
        own = [node["pattern"]] if isinstance(node.get("pattern"), str) else []
        return own + [found for value in node.values() for found in published_patterns(value)]
    if isinstance(node, list):
        return [found for value in node for found in published_patterns(value)]
    return []


def test_the_committed_document_publishes_the_listed_characters_and_no_whitespace_class() -> None:
    document = json.loads(Path(OPENAPI_PATH).read_text(encoding="utf-8"))
    patterns = published_patterns(document)
    # 43 since EVAL_REPORT 126: a saved street view's `note`; 44 since 127: its `label`.
    assert patterns.count(LINE_PATTERN) == 44
    assert patterns.count(FILENAME_PATTERN) == 3
    assert not [pattern for pattern in patterns if re.search(r"\\[sS]", pattern)]
    assert not [pattern for pattern in patterns if pattern in RELEASED.values()]
