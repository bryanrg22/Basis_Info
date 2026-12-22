"""The wall height a siding row is drafted on against the appraisal's storeys
(:func:`basis.domain.measure_drafts.stories_verdict`, ``MEASURE_DRAFTS_STORIES_CHECK``,
EVAL_REPORT 207): what is compared, where the line is, what the row says, and that nothing
else on any row changes."""

from __future__ import annotations

import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.catalogue import code_for_reason
from basis.errors.codes import E
from basis.geo import shell

from ..geo.test_shell import cloud, derive, stack
from ..geo.test_shell_keep import ground, on_record
from ..geo.test_shell_upper_roof import block_between_wings

D = Decimal


def test_the_line_is_the_shell_s_own_storey_estimate() -> None:
    assert shell.STOREY_EAVE_M == (5.0, 8.0)
    for eave in (0.5, 2.7, 4.99, 5.0, 7.99, 8.0, 12.0):
        assert shell.stories_at(eave) == shell._stories(eave)
    assert [shell.stories_at(e) for e in (4.99, 5.0, 7.99, 8.0)] == [1, 2, 2, 3]


@pytest.mark.parametrize(
    ("eave", "stories", "reads", "agrees"),
    [
        ("3.03", "2", 1, False),  # the study house of section 206
        ("4.99", "2", 1, False),
        ("5.00", "2", 2, True),  # the line is the first height that reads as two
        ("6.5", "2", 2, True),
        ("3.0", "1", 1, True),
        ("6.5", "1", 2, True),  # read over the record: a walk-out, not this check's business
        ("3.9", "1.5", 1, True),  # whole storeys: a storey and a half is one
        ("3.9", "2.5", 1, False),
        ("6.0", "2.5", 2, True),
        ("7.99", "3", 2, False),
        ("8.0", "3", 3, True),
        ("9.0", "5", 3, True),  # past three a wall height cannot tell them apart
        ("7.0", "4", 2, False),
    ],
)
def test_a_wall_height_is_under_when_it_reads_fewer_whole_storeys(
    eave: str, stories: str, reads: int, agrees: bool
) -> None:
    got = md.stories_verdict(D(eave), D(stories))
    assert got is not None and (got.reads, got.agrees) == (reads, agrees)


@pytest.mark.parametrize(
    ("eave", "stories"),
    [
        (None, D(2)),
        (D(0), D(2)),
        (D(-1), D(2)),
        (D("3.0"), None),
        (D("3.0"), D("0.5")),
        (D("3.0"), D("NaN")),
        (D("3.0"), D("Infinity")),
    ],
)
def test_nothing_to_compare_gives_no_verdict(eave: Decimal | None, stories: Decimal | None) -> None:
    assert md.stories_verdict(eave, stories) is None


def test_the_verdict_holds_the_whole_storeys_and_the_line_they_read_from() -> None:
    got = {s: md.stories_verdict(D("3.0"), D(s)) for s in ("1", "1.5", "2", "2.5", "3", "7")}
    assert [(v.whole, v.line_m) for v in got.values() if v is not None] == [
        (1, None),
        (1, None),
        (2, D("5.0")),
        (2, D("5.0")),
        (3, D("8.0")),
        (3, D("8.0")),
    ]


def test_the_draft_module_does_not_load_the_lidar_reader_until_asked() -> None:
    code = (
        "import sys; import basis.domain.measure_drafts as md; "
        "assert 'basis.geo.shell' not in sys.modules; "
        "from decimal import Decimal as D; md.stories_verdict(D(3), D(2)); "
        "assert 'basis.geo.shell' in sys.modules"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_the_sentences_say_both_numbers_and_what_to_do() -> None:
    under = md.stories_verdict(D("3.034"), D(2))
    assert under is not None
    assert under.text == (
        "the appraisal gives 2 storeys, and the wall height read is 10.0 ft, which reads as 1 "
        "storey (2 storeys read from 16.4 ft): the lidar may have read the edge of a porch roof "
        "or a lower wing and not the main walls; check the wall height against a photo of the "
        "house; this row was drafted on the height read and is not changed"
    )
    fine = md.stories_verdict(D("6.2"), D(2))
    assert fine is not None
    assert fine.text == (
        "the wall height read is 20.3 ft, which reads as 2 storeys; the appraisal gives 2 storeys"
    )
    one = md.stories_verdict(D("3.0"), D("1.00"))
    assert one is not None and one.text.endswith("the appraisal gives 1 storey")
    half = md.stories_verdict(D("3.9"), D("1.50"))
    assert half is not None and half.text.endswith("the appraisal gives 1.5 storeys")
    three = md.stories_verdict(D("6.0"), D(3))
    assert three is not None and "(3 storeys read from 26.2 ft)" in three.text
    for text in (under.text, fine.text):
        assert "EVAL" not in text and "shell" not in text  # nothing internal reaches a row


# ------------------------------------------------------------------ the rows

STRUCTURE = {"source": "us-usa-structures", "name": "USA Structures"}


def rows(cols: Any, footprint: tuple[float, ...], **kw: Any) -> dict[str, md.Draft]:
    stored = shell.as_record(derive(cols, overhang_m=0.5))
    source = md.ShellSource(
        "g-1", "IA_Test_2020", 2020, stored, {**STRUCTURE, **on_record(*footprint)}
    )
    got, _ = md.exterior_drafts(source, {}, {}, **kw)
    return got


def low() -> dict[str, Any]:
    """A two-storey block between one-storey wings: drafted on the wings' 3 m (section 206)."""
    return {"cols": block_between_wings(), "footprint": (-12.0, -4.5, 12.0, 4.5)}


def tall() -> dict[str, Any]:
    """A plain house with its eave at 6 m."""
    cols = stack(cloud(ground=False, eave=6.0), ground((-8.5, -5.5, 8.5, 5.5)))
    return {"cols": cols, "footprint": (-8.0, -5.0, 8.0, 5.0)}


def test_off_is_the_rows_as_they_were_whatever_the_appraisal_says() -> None:
    plain = rows(**low())
    for stories in (None, D(1), D(2), D(3)):
        got = rows(**low(), stories=stories)  # the default, and named
        named = rows(**low(), stories=stories, stories_check="off")
        assert got == plain and named == plain
    assert all("stories_check" not in r.inputs for r in plain.values())
    assert all("MEASURE_DRAFTS_STORIES_CHECK" not in r.inputs for r in plain.values())


def test_a_two_storey_appraisal_marks_the_siding_row_drafted_on_one_storey() -> None:
    plain = rows(**low())
    got = rows(**low(), stories_check="flag", stories=D(2))
    assert set(got) == set(plain) == {"roof", "siding", "gutter"}
    for label, row in got.items():
        before = plain[label]
        assert (row.quantity, row.unit, row.formula) == (
            before.quantity,
            before.unit,
            before.formula,
        )
        assert row.measurement == before.measurement
        # every row says the check was in force; nothing else is new on the roof and gutter
        assert row.inputs["MEASURE_DRAFTS_STORIES_CHECK"] == "flag"
        new = set(row.inputs) - set(before.inputs)
        assert new == (
            {"MEASURE_DRAFTS_STORIES_CHECK", "stories_check"}
            if label == "siding"
            else {"MEASURE_DRAFTS_STORIES_CHECK"}
        )
        assert {k: v for k, v in row.inputs.items() if k not in new and k != "draft"} == {
            k: v for k, v in before.inputs.items() if k != "draft"
        }
    assert got["siding"].flags == (md.STORIES_FLAG,)
    assert got["roof"].flags == () and got["gutter"].flags == ()
    text = got["siding"].inputs["stories_check"]
    assert isinstance(text, str) and text.startswith("the appraisal gives 2 storeys, and the wall")
    assert "which reads as 1 storey" in text
    # the settings on the row's own record say so too
    assert got["siding"].record["settings"]["MEASURE_DRAFTS_STORIES_CHECK"] == "flag"


def test_a_wall_height_that_reads_as_the_appraisal_s_storeys_is_said_and_not_marked() -> None:
    got = rows(**tall(), stories_check="flag", stories=D(2))
    assert got["siding"].flags == ()
    assert str(got["siding"].inputs["stories_check"]).startswith("the wall height read is ")
    one = rows(**low(), stories_check="flag", stories=D(1))
    assert one["siding"].flags == ()
    assert str(one["siding"].inputs["stories_check"]).endswith("the appraisal gives 1 storey")


def test_an_appraisal_without_storeys_is_said_and_not_marked() -> None:
    got = rows(**low(), stories_check="flag", stories=None)
    assert got["siding"].flags == ()
    assert got["siding"].inputs["stories_check"] == md.STORIES_UNCHECKED
    assert "stories_check" not in got["roof"].inputs and "stories_check" not in got["gutter"].inputs


def test_the_mark_stands_beside_the_roof_planes_mark() -> None:
    stored = shell.as_record(derive(block_between_wings(), overhang_m=0.5))
    stored["upper_roof"] = {
        "share": 0.33,
        "height_m": 6.0,
        "planes": 2,
        "returns": 900,
        "marked": True,
    }
    source = md.ShellSource(
        "g-1", "IA_Test_2020", 2020, stored, {**STRUCTURE, **on_record(-12.0, -4.5, 12.0, 4.5)}
    )
    got, _ = md.exterior_drafts(source, {}, {}, stories_check="flag", stories=D(2))
    assert got["siding"].flags == (md.UPPER_ROOF_FLAG, md.STORIES_FLAG)
    assert {"upper_roof", "stories_check"} <= set(got["siding"].inputs)


def test_the_flag_has_its_code_and_the_setting_ships_off_and_is_documented() -> None:
    assert md.STORIES_FLAG == "measure:DRAFT_UNDER_STORIES"
    assert code_for_reason(md.STORIES_FLAG) == E.MEASURE_DRAFT_UNDER_STORIES
    assert E.MEASURE_DRAFT_UNDER_STORIES == "BASIS-MEASURE-017"
    plain = Settings(_env_file=None, env="test")
    assert plain.measure_drafts_stories_check == "off"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", measure_drafts_stories_check="refuse")  # type: ignore[arg-type]
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nMEASURE_DRAFTS_STORIES_CHECK=\n" in text
    assert "MEASURE_DRAFTS_STORIES_CHECK" not in md.draft_settings("draft", "off", "eave")
    on = md.draft_settings("draft", "off", "eave", stories_check="flag")
    assert on["MEASURE_DRAFTS_STORIES_CHECK"] == "flag"
