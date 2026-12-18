"""Each side of a stored lidar shell as the ruler of a wall photo
(:func:`basis.domain.measure_drafts.side_rulers`, EVAL_REPORT 186).

A side's width is the outline's (``basis.geo.facade.sides``, what ``GET .../property/public``
shows as ``width_m``) and its height the siding draft's own wall height, less the side's ground
on a sloping lot (EVAL_REPORT 153). The ruler is refused wherever the siding draft is, carries
the lidar's date as the gather knows it, and :meth:`SideRuler.differs` names any member a sender
changed."""

from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from basis.domain import measure_drafts as md
from basis.geo import facade, source_dates

from .test_facade_building import FT, GATHER, record, source


def test_each_side_is_the_outlines_width_at_the_siding_drafts_height() -> None:
    rec = record()
    rulers = md.side_rulers(source(rec))
    walls = md.building_walls(source(rec))
    assert isinstance(rulers, dict) and isinstance(walls, md.BuildingWalls)
    assert sorted(rulers) == ["east", "north", "south", "west"]
    sides = {n: w for n, _, w, _ in facade.sides(md.wall_ring_m(rec["wall_outline"]))}
    for name, ruler in rulers.items():
        assert ruler.side == name and ruler.gather_id == GATHER
        assert float(ruler.width_ft) == pytest.approx(sides[name] * FT, abs=0.006)
        assert ruler.height_ft == walls.height_ft  # level ground: the building's own
        assert ruler.grade_m is None
    # The synthetic house is 16 m east-west and 10 m north-south.
    assert float(rulers["south"].width_ft) / FT == pytest.approx(16.0, rel=0.02)
    assert float(rulers["east"].width_ft) / FT == pytest.approx(10.0, rel=0.02)
    # The four widths together are the draft's walls: one outline.
    total = sum(r.width_ft for r in rulers.values())
    assert abs(total - walls.walls_ft) / walls.walls_ft < Decimal("0.02")
    south = rulers["south"]
    assert south.source == (
        "the lidar shell's south side (the building's wall height), USGS 3DEP lidar "
        "IA_Test_2020 (2020)"
    )


def test_the_ring_in_metres_is_the_public_pages_own() -> None:
    from basis.api.routes.property_public import _ring_metres

    ring = record()["wall_outline"]
    assert md.wall_ring_m(ring) == _ring_metres(ring)
    camera = (ring[0][0] + 0.0001, ring[0][1] - 0.0002)
    assert md.wall_ring_m(ring, camera) == _ring_metres(ring, camera)


def test_a_sloping_side_has_its_own_height() -> None:
    rec = record()
    rec["side_grades"] = {
        "sides": [
            {"side": "south", "grade_m": -1.2},  # the ground falls away: a taller wall
            {"side": "north", "grade_m": 0.3},  # under 0.5 m: the building's height
            {"side": "east", "grade_m": None},
        ]
    }
    rulers = md.side_rulers(source(rec))
    walls = md.building_walls(source(rec))
    assert isinstance(rulers, dict) and isinstance(walls, md.BuildingWalls)
    own = facade.side_height_m(float(walls.height_ft) * 0.3048, -1.2)
    assert float(rulers["south"].height_ft) == pytest.approx(own * FT, abs=0.006)
    assert rulers["south"].height_ft > walls.height_ft
    assert rulers["south"].grade_m == -1.2
    assert "its own height on a sloping lot" in rulers["south"].source
    for name in ("north", "east", "west"):
        assert rulers[name].height_ft == walls.height_ft
    # The same sides stored for the ramp (EVAL_REPORT 200): 0.3 m is a fifth of the way up it.
    rec["side_grades"] = {**rec["side_grades"], "rule": "ramp"}
    ramp = md.side_rulers(source(rec))
    assert isinstance(ramp, dict)
    metres = float(walls.height_ft) * 0.3048
    assert float(ramp["north"].height_ft) == pytest.approx((metres - 0.2 * 0.3) * FT, abs=0.006)
    assert "its own height on a sloping lot" in ramp["north"].source
    assert ramp["south"].height_ft == rulers["south"].height_ft  # past the ramp: as the line
    for name in ("east", "west"):
        assert ramp[name].height_ft == walls.height_ft
    # The siding draft's own wall is the building's one height under either rule, and with no
    # sides' ground stored at all.
    assert md.building_walls(source(rec)) == walls == md.building_walls(source(record()))


def test_the_ruler_is_refused_wherever_the_siding_draft_is() -> None:
    rec = record()
    no_walls = copy.deepcopy(rec)
    del no_walls["wall_outline"]
    assert md.side_rulers(source(no_walls)) == md.building_walls(source(no_walls))
    flat = copy.deepcopy(rec)
    flat["eave_main_m"] = None
    assert md.side_rulers(source(flat)) == "no main eave height (no roof plane)"


def test_the_lidars_date_is_the_gathers_most_direct() -> None:
    rec = record()
    flown = source_dates.span(
        "USGS 3DEP lidar", source_dates.LIDAR, date(2020, 4, 15), date(2020, 5, 2), "data", "x"
    )
    dated = md.side_rulers(source(rec, dates=(flown,)))
    assert isinstance(dated, dict) and dated["west"].captured == flown
    # A gather made before the dates were stored: the survey's year, known by its name.
    old = md.side_rulers(source(rec))
    assert isinstance(old, dict)
    assert old["west"].captured.precision == "year" and old["west"].captured.how == "name"
    assert old["west"].captured.text == "2020"
    unknown = md.lidar_captured(md.ShellSource(GATHER, None, None, rec))
    assert unknown.precision == "unknown" and unknown.how == "unknown"


def test_differs_names_what_a_sender_changed() -> None:
    rulers = md.side_rulers(source(record()))
    assert isinstance(rulers, dict)
    west = rulers["west"]
    body: dict[str, Any] = west.body() | {"tied_by": "street side"}
    assert west.differs(body) is None
    # Planted: a width a cent and a half off, a height from another source, another date.
    assert (west.differs(body | {"width_ft": body["width_ft"] + 0.015}) or "").startswith(
        "width_ft must be"
    )
    assert (west.differs(body | {"height_ft": 21.0}) or "").startswith("height_ft must be")
    other = source_dates.year("x", source_dates.LIDAR, 2015, "name", "y").record()
    assert (west.differs(body | {"captured": other}) or "").startswith("captured must be")
    assert (west.differs(body | {"width_ft": "wide"}) or "").startswith("width_ft must be")
