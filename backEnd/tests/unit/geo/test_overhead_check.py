"""The lidar roof draft checked against the roof outline the overhead picture shows at the pin
(EVAL_REPORT 175; ``MEASURE_DRAFTS_OVERHEAD_CHECK``, :mod:`basis.geo.overhead`,
:func:`basis.domain.measure_drafts.overhead_verdict`).

**The outline** (:func:`basis.geo.overhead.outline_at`): with a stand-in segmenter whose masks
are known by hand, the roof under the pin is traced and placed on the ground; a pin just off the
roof takes the nearest roof within reach and no farther; a neighbour's separate roof, a tree
and a hole in the roof do not change it; a picture too coarse, a picture that does not decode,
a pin outside it, no roof, a small roof, a roof that runs off the square read and a segmenter
that fails each give the reason and no outline.

**The measures**: the draft against an outline that is its roof, the roof moved (the picture's
registration), the roof with a neighbour's strip added, a quarter left out; nothing to compare.

**The check** (:func:`exterior_drafts`): ``off`` leaves every row byte for byte what it was
whatever is stored; ``flag`` drafts the same quantities and marks each row where the draft
lies off the picture's roof; ``refuse`` drafts none there; no outline stands and says why; the
shape check's flag and this one stand side by side.

**The gather**: on, the roof at the pin is outlined on the current view and kept beside the
shell; off, nothing is made and the record is what it was; no segmenter or no view leaves the
reason.
"""

from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.catalogue import code_for_reason
from basis.errors.codes import E
from basis.geo import overhead as ov
from basis.geo.gather import GatherConfig
from basis.geo.geometry import from_mercator, to_mercator

from .recorded_settings import DRAFT_SETTINGS, lidar_differs_only_in
from .test_draft_shape_check import moved, widened
from .test_gather import servers, setup
from .test_structures_and_size_check import house_record, lidar_stubs

LABELS = {"siding", "roof", "gutter"}
PIN = (-93.6, 41.6)  # lon, lat (a made-up point)


# ------------------------------------------------------------------ the outline


class Painted:
    """A stand-in segmenter: each class's mask drawn by a function of the cut's pixel grid
    (columns, rows, measured from the pin's pixel), so the answers are known by hand."""

    name = "test:painted"

    def __init__(self, at_pin: tuple[int, int] | None = None, **classes: Any) -> None:
        self.classes = classes
        self.at_pin = at_pin
        self.seen: list[tuple[int, int]] = []

    def segments_sync(self, image: Any) -> list[tuple[str, Any]]:
        w, h = image.size
        self.seen.append((w, h))
        cols, rows = np.meshgrid(np.arange(w), np.arange(h))
        c0, r0 = self.at_pin if self.at_pin is not None else (w // 2, h // 2)
        out = []
        for name, draw in self.classes.items():
            out.append((name.replace("_", " "), np.asarray(draw(cols - c0, rows - r0), dtype=bool)))
        return out


class Broken:
    name = "test:broken"

    def segments_sync(self, image: Any) -> list[tuple[str, Any]]:
        raise RuntimeError("weights missing")


def picture(pixel_m: float = 0.1, side_px: int = 1000, *, lon: float = PIN[0]) -> ov.View:
    """A grey picture of ``side_px`` square, ``pixel_m`` on the ground, centred on the pin."""
    img = Image.new("RGB", (side_px, side_px), (120, 120, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(lon, PIN[1])
    half = side_px * pixel_m / 2 / k
    return ov.View(buf.getvalue(), cx - half, cy - half, cx + half, cy + half, "current-test")


def rect(c0: int, c1: int, r0: int, r1: int) -> Any:
    return lambda c, r: (c >= c0) & (c < c1) & (r >= r0) & (r < r1)


def ground(ring: list[list[float]]) -> list[tuple[float, float]]:
    """A lon/lat ring in metres east and north of the pin."""
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    out = []
    for lon, lat in ring:
        x, y = to_mercator(lon, lat)
        out.append(((x - cx) * k, (y - cy) * k))
    return out


def area(ring: list[tuple[float, float]]) -> float:
    return abs(
        sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, [*ring[1:], ring[0]], strict=True)) / 2
    )


def test_the_roof_under_the_pin_is_traced_and_placed_on_the_ground() -> None:
    # A 12 x 8 m roof (120 x 80 pixels at 0.1 m), its south-west corner 4 m west, 3 m south of
    # the pin; north is up, so rows grow southwards.
    seg = Painted(building=rect(-40, 80, -50, 30))
    got = ov.outline_at(picture(), *PIN, seg)
    assert got["code"] is None and got["segmenter"] == "test:painted"
    assert got["picture"] == "current-test" and got["pixel_size_m"] == pytest.approx(0.1)
    assert got["area_m2"] == pytest.approx(96.0, abs=0.5)
    assert got["pin_to_roof_m"] == 0.0
    ring = ground(got["outline"])
    assert area(ring) == pytest.approx(96.0, rel=0.01)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    assert (min(xs), max(xs)) == (pytest.approx(-4.0, abs=0.06), pytest.approx(8.0, abs=0.06))
    assert (min(ys), max(ys)) == (pytest.approx(-3.0, abs=0.06), pytest.approx(5.0, abs=0.06))
    # The cut was the 80 m square (800 pixels a side, rounded out to whole pixels).
    ((w, h),) = seg.seen
    assert 800 <= w <= 802 and 800 <= h <= 802


def test_a_neighbours_roof_a_tree_and_a_hole_do_not_change_the_outline() -> None:
    plain = ov.outline_at(picture(), *PIN, Painted(building=rect(-40, 80, -50, 30)))
    hole = rect(-40, 80, -50, 30)
    busy = Painted(
        building=lambda c, r: (
            (hole(c, r) & ~rect(0, 20, -10, 10)(c, r))  # a skylight-sized hole
            | rect(100, 200, -50, 30)(c, r)
        ),  # the neighbour's roof, 2 m east, not touching
        tree=rect(-80, 0, -60, 0),  # a crown over the corner: not a roof class
        house=rect(-200, -150, 0, 40),  # another house, apart
    )
    got = ov.outline_at(picture(), *PIN, busy)
    assert got["outline"] == plain["outline"] and got["area_m2"] == plain["area_m2"]


def test_a_neighbours_roof_that_touches_is_taken_in() -> None:
    """The segmenter's building class is one segment over every roof: roofs that touch in the
    picture are one part. The check then compares with both (EVAL_REPORT 175 says how often)."""
    touching = Painted(
        building=lambda c, r: rect(-40, 80, -50, 30)(c, r) | rect(80, 180, -50, 30)(c, r)
    )
    got = ov.outline_at(picture(), *PIN, touching)
    assert got["area_m2"] == pytest.approx(176.0, abs=0.5)


def test_a_pin_just_off_the_roof_takes_the_nearest_within_reach_and_no_farther() -> None:
    near = ov.outline_at(picture(), *PIN, Painted(building=rect(20, 140, -40, 40)))
    assert near["code"] is None and near["pin_to_roof_m"] == pytest.approx(2.0, abs=0.11)
    far = ov.outline_at(picture(), *PIN, Painted(building=rect(40, 160, -40, 40)))
    assert far["code"] == E.GEO_NO_OVERHEAD_OUTLINE and "outline" not in far
    assert far["why"] == "no roof in the picture within 3 m of the pin"
    # The reach is a circle: a corner 2.5 m east and 2.5 m south (3.5 m away) is too far,
    # though it lies inside the 3 m square round the pin.
    corner = ov.outline_at(picture(), *PIN, Painted(building=rect(25, 145, 25, 105)))
    assert corner["why"] == "no roof in the picture within 3 m of the pin"


def test_the_house_class_is_a_roof_too() -> None:
    """ADE20K has a ``house`` class beside ``building``; either is a roof seen from above."""
    got = ov.outline_at(picture(), *PIN, Painted(house=rect(-40, 80, -50, 30)))
    assert got["code"] is None and got["area_m2"] == pytest.approx(96.0, abs=0.5)


@pytest.mark.parametrize(
    ("view", "seg", "why"),
    [
        (picture(0.6, 300), Painted(building=rect(-40, 80, -50, 30)), "the picture is 0.60 m"),
        (picture(), Painted(tree=rect(-40, 80, -50, 30)), "no roof in the picture"),
        (picture(), Painted(building=lambda c, r: c > 10_000), "no roof in the picture"),
        (picture(), Painted(building=rect(-20, 20, -20, 20)), "the roof at the pin is 16 m2"),
        (picture(), Painted(building=rect(-40, 600, -50, 30)), "the roof at the pin runs off"),
        (picture(), Broken(), "the segmenter failed: RuntimeError: weights missing"),
        (
            picture(lon=PIN[0] + 0.01),
            Painted(building=rect(-40, 80, -50, 30)),
            "the pin is outside",
        ),
    ],
)
def test_each_way_there_is_no_outline_says_why(view: ov.View, seg: Any, why: str) -> None:
    got = ov.outline_at(view, *PIN, seg)
    assert got["code"] == E.GEO_NO_OVERHEAD_OUTLINE and "outline" not in got
    assert got["why"].startswith(why)
    assert got["picture"] == "current-test" and got["segmenter"] == seg.name


def test_a_picture_that_does_not_decode_says_so() -> None:
    bad = ov.View(b"not an image", 0.0, 0.0, 10.0, 10.0, "current-test")
    got = ov.outline_at(bad, *PIN, Painted(building=rect(-40, 80, -50, 30)))
    assert got["why"].startswith("the picture does not decode")


def test_a_coarse_picture_is_read_only_when_the_limit_is_lifted() -> None:
    """The evaluation reads the 0.6 m picture to measure the limit; the product never does."""
    seg = Painted(building=rect(-10, 15, -10, 8))  # 15 x 11 m at 0.6 m
    assert "outline" not in ov.outline_at(picture(0.6, 300), *PIN, seg)
    got = ov.outline_at(picture(0.6, 300), *PIN, seg, max_pixel_m=1.0)
    assert got["area_m2"] == pytest.approx(25 * 18 * 0.36, abs=0.5)


def test_unequal_pixels_are_placed_by_each_axis() -> None:
    img = Image.new("RGB", (1000, 500), (120, 120, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    # 0.1 m east, 0.12 m north a pixel: a 100 x 60 m picture.
    view = ov.View(buf.getvalue(), cx - 50 / k, cy - 30 / k, cx + 50 / k, cy + 30 / k, "v")
    seg = Painted(building=rect(-40, 80, -25, 25))  # 12 m east-west, 50 rows north-south
    got = ov.outline_at(view, *PIN, seg)
    ys = [p[1] for p in ground(got["outline"])]
    assert max(ys) - min(ys) == pytest.approx(6.0, abs=0.13)


# ------------------------------------------------------------------ the measures


@pytest.fixture(scope="module")
def rec() -> dict[str, Any]:
    return house_record()  # a 17 x 11 m roof


def seen(outline: list[list[float]] | None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"picture": "current-test", "segmenter": "test:painted", "code": None}
    if outline is not None:
        out["outline"] = outline
    return {**out, **extra}


def with_roof(rec: dict[str, Any], ring: list[list[float]]) -> dict[str, Any]:
    return {**rec, "roof_outline": ring}


def test_a_picture_roof_that_is_the_draft_agrees_on_every_measure(rec: dict[str, Any]) -> None:
    m = md.overhead_measures(rec, seen(rec["roof_outline"]))
    assert m is not None and m.picture == "current-test"
    assert m.iou == pytest.approx(1.0) and m.aligned_iou == pytest.approx(1.0)
    assert m.draft_outside == pytest.approx(0.0, abs=1e-9)
    assert m.picture_missed == pytest.approx(0.0, abs=1e-9)
    assert m.move_m == 0.0 and m.hausdorff_m == pytest.approx(0.0, abs=1e-6)
    assert md.OVERHEAD_RULE.problems(m) == ()


def test_the_pictures_registration_is_moved_out_before_the_shares_are_read(
    rec: dict[str, Any],
) -> None:
    m = md.overhead_measures(rec, seen(moved(rec["roof_outline"], 1.5, -1.0)))
    assert m is not None and m.iou < 0.85
    assert m.aligned_iou > 0.97 and m.move_m == pytest.approx(math.hypot(1.5, 1.0), abs=0.3)
    assert m.draft_outside < 0.02 and md.OVERHEAD_RULE.problems(m) == ()
    # Beyond the reach the move stops at it, and what is left counts.
    far = md.overhead_measures(rec, seen(moved(rec["roof_outline"], 8.0, 0.0)))
    assert far is not None and far.move_m <= md.OVERHEAD_REACH_M + 1e-9
    assert far.draft_outside == pytest.approx(6.0 / 17.0, abs=0.03)


def test_a_neighbours_strip_raises_the_share_outside_the_pictures_roof(
    rec: dict[str, Any],
) -> None:
    """The draft takes in 7 m more to the east; the picture shows this roof alone. The share is
    one-sided: the picture's roof that also took in a patio would not lower it."""
    strip = with_roof(rec, widened(rec["roof_outline"], 7.0))
    m = md.overhead_measures(strip, seen(rec["roof_outline"]))
    assert m is not None
    assert m.draft_outside == pytest.approx(7.0 / 24.0, abs=0.02)
    assert m.picture_missed == pytest.approx(0.0, abs=0.02)
    (problem,) = md.OVERHEAD_RULE.problems(m)
    assert problem == (
        f"{m.draft_outside:.0%} of the drafted roof lies where the picture shows no roof "
        "(at most 20% expected)"
    )
    # The picture's roof that runs onto a patio does not flag the true draft.
    patio = md.overhead_measures(rec, seen(widened(rec["roof_outline"], 7.0)))
    assert patio is not None and patio.draft_outside < 0.02 and patio.picture_missed > 0.25
    assert md.OVERHEAD_RULE.problems(patio) == ()


def test_a_quarter_left_out_is_the_pictures_share_the_draft_misses(rec: dict[str, Any]) -> None:
    short = with_roof(rec, widened(rec["roof_outline"], -4.25))  # 17 m long cut to 12.75 m
    m = md.overhead_measures(short, seen(rec["roof_outline"]))
    assert m is not None and m.draft_outside < 0.02
    assert m.picture_missed == pytest.approx(0.25, abs=0.02)
    rule = md.OverheadRule(missed_max=0.2)
    assert rule.problems(m) and not md.OVERHEAD_RULE.problems(m)


def test_nothing_to_compare_is_no_measure(rec: dict[str, Any]) -> None:
    for overhead in (
        None,
        {"code": E.GEO_NO_OVERHEAD_OUTLINE, "why": "no roof in the picture"},
        seen([[1.0, 2.0], [3.0, 4.0]]),  # not a ring
        seen([[1.0, 2.0], ["x", 4.0], [5.0, 6.0]]),
        seen([[1.0, 2.0], [1.0, 2.0], [1.0, 2.0]]),  # no area
        "outline",
    ):
        assert md.overhead_measures(rec, overhead) is None  # type: ignore[arg-type]
    assert md.overhead_measures({**rec, "roof_outline": None}, seen(rec["roof_outline"])) is None


def test_each_rule_names_what_fails_in_words(rec: dict[str, Any]) -> None:
    strip = with_roof(rec, widened(rec["roof_outline"], 12.0))
    m = md.overhead_measures(strip, seen(rec["roof_outline"]))
    assert m is not None
    every = md.OverheadRule(
        iou_min=0.99, aligned_iou_min=0.99, outside_max=0.01, missed_max=-1.0, hausdorff_max_m=1.0
    )
    problems = every.problems(m)
    assert len(problems) == 5
    assert problems[0].startswith("the drafted roof and the picture's roof share 0.")
    assert problems[1].startswith("moved onto the drafted roof by up to 2 m, the picture's roof")
    assert problems[3].startswith("the drafted roof leaves out 0% of the roof the picture shows")
    assert (
        problems[4]
        == f"an edge of one lies {m.hausdorff_m:.1f} m from the other (at most 1 m expected)"
    )


def test_the_rule_in_force_is_the_one_section_175_chose() -> None:
    assert md.OVERHEAD_RULE == md.OverheadRule(outside_max=0.2)
    assert md.OVERHEAD_REACH_M == 2.0


# ------------------------------------------------------------------ the check on the drafts


def drafts(
    rec: dict[str, Any], overhead: dict[str, Any] | None, structure: Any = None, **kw: Any
) -> tuple[dict[str, md.Draft], dict[str, str]]:
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, rec, structure, overhead=overhead)
    return md.exterior_drafts(source, {}, {}, **kw)


def strip_of(rec: dict[str, Any]) -> dict[str, Any]:
    """The draft with a neighbour's 7 m strip: what the picture's roof (``rec``'s) disagrees
    with."""
    return with_roof(rec, widened(rec["roof_outline"], 7.0))


def test_off_the_drafts_are_what_they_were_whatever_is_stored(rec: dict[str, Any]) -> None:
    bad = strip_of(rec)
    plain = md.exterior_drafts(
        md.ShellSource("g-1", "IA_Test_2020", 2020, bad, None), {}, {}, size_check="refuse"
    )
    for overhead in (None, seen(rec["roof_outline"]), {"code": "x", "why": "no roof"}):
        for kw in ({}, {"overhead_check": "off"}):
            got = drafts(bad, overhead, size_check="refuse", **kw)
            assert got[1] == plain[1]
            assert set(got[0]) == set(plain[0]) == LABELS
            for label, draft in plain[0].items():
                other = got[0][label]
                assert other.flags == () and "overhead_check" not in other.inputs
                assert "MEASURE_DRAFTS_OVERHEAD_CHECK" not in other.inputs
                assert set(other.record[md.SETTINGS]) == set(DRAFT_SETTINGS)
                assert other.record == draft.record
                assert other.measurement == draft.measurement
                assert (other.quantity, other.formula) == (draft.quantity, draft.formula)
                assert other.inputs == draft.inputs
    assert md.draft_settings("refuse", "refuse", "reread") == md.draft_settings(
        "refuse", "refuse", "reread", "off", "off"
    )


def test_flag_drafts_the_same_rows_and_marks_each_with_the_reason(rec: dict[str, Any]) -> None:
    bad = strip_of(rec)
    plain, _ = drafts(bad, None)
    got, skipped = drafts(bad, seen(rec["roof_outline"]), overhead_check="flag")
    verdict = md.overhead_verdict(bad, seen(rec["roof_outline"]), md.OVERHEAD_RULE)
    assert verdict is not None and not verdict.agrees
    assert skipped == {} and set(got) == LABELS
    for label, draft in got.items():
        assert draft.flags == (md.OVERHEAD_FLAG,)
        assert draft.quantity == plain[label].quantity  # nothing in dollars changes
        assert draft.measurement == plain[label].measurement
        assert draft.inputs["overhead_check"] == verdict.text
        assert draft.inputs["MEASURE_DRAFTS_OVERHEAD_CHECK"] == "flag"
        assert draft.record[md.SETTINGS]["MEASURE_DRAFTS_OVERHEAD_CHECK"] == "flag"
        assert draft.takeoff("area").inputs["overhead_check"] == verdict.text
    text = verdict.text
    assert text.startswith(
        "the drafted roof does not match the roof the overhead picture shows at the pin "
        "(current-test): 29% of the drafted roof lies where the picture shows no roof"
    )
    assert text.endswith("check the outline on the picture")
    for word in ("basis.", "iou", "IoU", "Hausdorff", "BASIS-", "lidar", "Mask2Former", "SAM"):
        assert word not in text


def test_flag_on_a_roof_that_agrees_marks_nothing_and_says_it_agrees(rec: dict[str, Any]) -> None:
    near = seen(moved(rec["roof_outline"], 1.0, -0.5))
    got, skipped = drafts(rec, near, overhead_check="flag")
    verdict = md.overhead_verdict(rec, near, md.OVERHEAD_RULE)
    assert verdict is not None and verdict.agrees and skipped == {}
    assert {d.flags for d in got.values()} == {()}
    assert {d.inputs["overhead_check"] for d in got.values()} == {verdict.text}
    assert verdict.text.startswith(
        "the drafted roof agrees with the roof the overhead picture shows at the pin"
    )


def test_refuse_drafts_nothing_where_they_disagree_and_each_row_says_why(
    rec: dict[str, Any],
) -> None:
    bad = strip_of(rec)
    got, skipped = drafts(bad, seen(rec["roof_outline"]), overhead_check="refuse")
    verdict = md.overhead_verdict(bad, seen(rec["roof_outline"]), md.OVERHEAD_RULE)
    assert verdict is not None
    assert got == {} and skipped == dict.fromkeys(LABELS, verdict.text)
    walls = md.building_walls(
        md.ShellSource("g-1", None, None, bad, None, overhead=seen(rec["roof_outline"])),
        overhead_check="refuse",
    )
    assert walls == verdict.text
    # Where they agree, refuse drafts exactly what flag drafts.
    a = drafts(rec, seen(rec["roof_outline"]), overhead_check="refuse")
    b = drafts(rec, seen(rec["roof_outline"]), overhead_check="flag")
    assert a[1] == b[1] == {}
    for label in LABELS:
        assert a[0][label].quantity == b[0][label].quantity and a[0][label].flags == ()


@pytest.mark.parametrize("check", ["flag", "refuse"])
def test_with_no_outline_the_drafts_stand_and_say_why(rec: dict[str, Any], check: str) -> None:
    plain, _ = drafts(rec, None)
    for overhead, text in (
        (None, md.OVERHEAD_UNCHECKED),
        (
            {"code": E.GEO_NO_OVERHEAD_OUTLINE, "why": "the picture is 0.60 m a pixel"},
            "not checked: the picture is 0.60 m a pixel",
        ),
        ({"code": E.GEO_NO_OVERHEAD_OUTLINE}, md.OVERHEAD_UNCHECKED),
    ):
        got, skipped = drafts(rec, overhead, overhead_check=check)
        assert skipped == {} and set(got) == LABELS
        for label, d in got.items():
            assert d.flags == () and d.quantity == plain[label].quantity
            assert d.inputs["overhead_check"] == text


def test_the_shape_check_and_this_one_mark_side_by_side(rec: dict[str, Any]) -> None:
    bad = strip_of(rec)
    far_footprint = {
        "source": "us-usa-structures",
        "name": "USA Structures",
        "outline": moved(rec["roof_outline"], 30.0, 0.0),
        "area_m2": float(md._ring_m2(rec["roof_outline"])),
    }
    got, _ = drafts(
        bad, seen(rec["roof_outline"]), far_footprint, shape_check="flag", overhead_check="flag"
    )
    assert {d.flags for d in got.values()} == {(md.SHAPE_FLAG, md.OVERHEAD_FLAG)}
    # The size check runs first and keeps its own reason.
    tiny = {**far_footprint, "area_m2": 20.0}
    got, skipped = drafts(
        bad, seen(rec["roof_outline"]), tiny, size_check="refuse", overhead_check="refuse"
    )
    assert got == {} and all("times the building footprint" in v for v in skipped.values())


def test_the_shell_source_reads_the_stored_outline() -> None:
    from basis.activities.draft_inputs import shell_source

    rec = {"roof_outline": [[0, 0], [1, 0], [1, 1]]}
    stored = {"code": None, "outline": [[0, 0], [1, 0], [1, 1]]}
    assert shell_source("g", {"overhead": stored}, rec).overhead == stored
    assert shell_source("g", {}, rec).overhead is None
    assert shell_source("g", {"overhead": "x"}, rec).overhead is None


def test_the_setting_its_flag_and_its_codes() -> None:
    plain = Settings(_env_file=None, env="test")
    assert plain.measure_drafts_overhead_check == "off"
    for value in ("flag", "refuse", "off"):
        got = Settings(_env_file=None, env="test", measure_drafts_overhead_check=value)  # type: ignore[arg-type]
        assert got.measure_drafts_overhead_check == value
        assert GatherConfig.of(got).overhead is (value != "off")
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", measure_drafts_overhead_check="on")  # type: ignore[arg-type]
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nMEASURE_DRAFTS_OVERHEAD_CHECK=\n" in text
    assert code_for_reason(md.OVERHEAD_FLAG) == E.MEASURE_DRAFT_OVERHEAD_DIFFERS
    assert E.GEO_NO_OVERHEAD_OUTLINE == "BASIS-GEO-033"


# ------------------------------------------------------------------ the gather


BASE: dict[str, Any] = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)


async def test_on_the_gather_outlines_the_roof_on_its_current_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    seg = Painted(building=rect(-20, 20, -15, 15))  # 6 x 4.5 m at the test view's 0.15 m
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**BASE, overhead=True))
    gatherer._segmenter = seg
    assert await gatherer.run(gid) == "succeeded"
    stored = store.finished[gid]["lidar"]
    got = stored["overhead"]
    assert got["code"] is None and got["picture"] == "current-state-2020"
    assert got["area_m2"] == pytest.approx(27.0, abs=1.5) and len(got["outline"]) >= 4
    assert stored["settings"]["MEASURE_DRAFTS_OVERHEAD_CHECK"] is True
    # The cut is the whole 9.6 m view: smaller than the 80 m square.
    assert seg.seen == [(64, 64)]
    lon, lat = from_mercator(*to_mercator(*got["outline"][0]))
    assert (lon, lat) == pytest.approx(tuple(got["outline"][0]))


async def test_off_nothing_is_made_and_the_record_is_what_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    records = []
    for config in (GatherConfig(**BASE), GatherConfig(**BASE, overhead=False)):
        store, gatherer, gid, _ = setup(tmp_path, servers(), config)
        gatherer._segmenter = Painted(building=rect(-20, 20, -15, 15))
        assert await gatherer.run(gid) == "succeeded"
        stored = store.finished[gid]["lidar"]
        assert "overhead" not in stored
        assert "MEASURE_DRAFTS_OVERHEAD_CHECK" not in stored["settings"]
        stored["shell"].pop("seconds")
        records.append(stored)
    assert records[0] == records[1]
    on_store, on, gid, _ = setup(tmp_path, servers(), GatherConfig(**BASE, overhead=True))
    on._segmenter = Painted(building=rect(-20, 20, -15, 15))
    assert await on.run(gid) == "succeeded"
    with_on = on_store.finished[gid]["lidar"]
    with_on["shell"].pop("seconds")
    with_on.pop("overhead")
    lidar_differs_only_in(
        {
            **records[0],
            "settings": {**records[0]["settings"], "MEASURE_DRAFTS_OVERHEAD_CHECK": None},
        },
        {**with_on, "settings": {**with_on["settings"]}},
        MEASURE_DRAFTS_OVERHEAD_CHECK=(None, True),
    )


async def test_no_segmenter_or_no_view_leaves_the_reason_and_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**BASE, overhead=True))
    assert await gatherer.run(gid) == "succeeded"
    stored = store.finished[gid]["lidar"]
    assert stored["overhead"] == {
        "picture": "current-state-2020",
        "code": E.GEO_NO_OVERHEAD_OUTLINE,
        "why": "no segmenter in this worker",
    }
    assert stored["shell"]["method"] is not None
    # No imagery source answers: no current view to outline on.
    store, gatherer, gid, _ = setup(
        tmp_path, servers(), GatherConfig(**BASE, overhead=True), srcs=[]
    )
    gatherer._segmenter = Painted(building=rect(-20, 20, -15, 15))
    assert await gatherer.run(gid) == "succeeded"
    assert store.finished[gid]["lidar"]["overhead"] == {
        "code": E.GEO_NO_OVERHEAD_OUTLINE,
        "why": "the gather stored no current aerial view",
    }
    # A segmenter that fails leaves its reason; the gather succeeds.
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**BASE, overhead=True))
    gatherer._segmenter = Broken()
    assert await gatherer.run(gid) == "succeeded"
    got = store.finished[gid]["lidar"]["overhead"]
    assert got["why"] == "the segmenter failed: RuntimeError: weights missing"
