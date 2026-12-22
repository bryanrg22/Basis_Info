"""``GEO_SHELL_KEEP`` (EVAL_REPORT 154): a roof the lidar joins to a neighbour's or to a tree is
read again with its points kept to the building footprint on record. Synthetic clouds whose
roofs are known; no network."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from basis.api.routes.property_public import _lidar_out
from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig
from basis.geo.geometry import from_mercator

from .recorded_settings import lidar_differs_only_in
from .test_gather import LAT as G_LAT
from .test_gather import LON as G_LON
from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import CX, CY, K, cloud, points, stack, tree
from .test_structures_and_size_check import K_LAT, feature

ROOF_M2 = 17.0 * 11.0  # the default house: 16 x 10 m walls and 0.5 m of eave all round
WALLS = (-8.0, -5.0, 8.0, 5.0)


def ring(west: float, south: float, east: float, north: float) -> list[list[float]]:
    """A rectangle in metres east and north of the pin, as ``[lon, lat]`` corners."""
    return [
        list(from_mercator(CX + e / K, CY + n / K))
        for e, n in ((west, south), (east, south), (east, north), (west, north))
    ]


def on_record(*box: float, area: float | None = None) -> dict[str, Any]:
    w, s, e, n = box or WALLS
    return {"outline": ring(w, s, e, n), "area_m2": area if area is not None else (e - w) * (n - s)}


def ground(*roofs: tuple[float, float, float, float], seed: int = 9) -> list[np.ndarray]:
    """Level ground at elevation 100 everywhere but under the roofs (west, south, east, north)."""
    rng = np.random.default_rng(seed)
    e, n = rng.uniform(-40, 40, 25600), rng.uniform(-40, 40, 25600)
    keep = np.ones(e.size, dtype=bool)
    for w, s, x, y in roofs:
        keep &= ~((e >= w) & (e <= x) & (n >= s) & (n <= y))
    e, n = e[keep], n[keep]
    ones = np.ones(e.size, dtype=np.int64)
    return [e, n, 100.0 + rng.normal(0, 0.02, e.size), ones * lidar.GROUND, ones, ones]


def joined(roof_class: int = lidar.BUILDING) -> list[np.ndarray]:
    """The default house and a neighbour's roof of the same size touching its east eave."""
    return stack(
        cloud(ground=False, roof_class=roof_class),
        cloud(ground=False, roof_class=roof_class, centre=(17.0, 0.0), seed=2),
        ground((-8.5, -5.5, 25.5, 5.5)),
    )


def alone() -> list[np.ndarray]:
    return stack(cloud(ground=False), ground((-8.5, -5.5, 8.5, 5.5)))


def read(cols: list[np.ndarray], **kw: Any) -> shell.Shell:
    return shell.derive(points(cols), LON, LAT, box_m(40), overhang_m=0.5, **kw)


def east_edge(s: shell.Shell) -> float:
    return max(x for x, _ in s.roof_outline_m)


# ------------------------------------------------------------------ the cells


def test_the_footprints_cells_are_its_area_on_the_grid() -> None:
    cells = shell.footprint_cells(
        ring(*WALLS), (CX, CY), K, west=-40.0, south=-40.0, nx=160, ny=160
    )
    assert cells is not None and cells.shape == (160, 160)
    assert cells.sum() * shell.CELL_M**2 == pytest.approx(160.0, rel=0.02)
    ii, jj = np.nonzero(cells)
    assert (-40 + (ii.min() + 0.5) * 0.5, -40 + (ii.max() + 0.5) * 0.5) == pytest.approx(
        (-7.75, 7.75), abs=0.26
    )
    assert (-40 + (jj.min() + 0.5) * 0.5, -40 + (jj.max() + 0.5) * 0.5) == pytest.approx(
        (-4.75, 4.75), abs=0.26
    )


@pytest.mark.parametrize(
    "corners",
    [[], [[LON, LAT]], [[LON, LAT], [LON + 1e-4, LAT]], [[LON], [LON], [LON]]],
)
def test_a_ring_of_under_three_corners_has_no_cells(corners: list[list[float]]) -> None:
    assert (
        shell.footprint_cells(corners, (CX, CY), K, west=-40.0, south=-40.0, nx=160, ny=160) is None
    )


def test_a_footprint_outside_the_area_read_has_no_cells() -> None:
    far = ring(200.0, 200.0, 216.0, 210.0)
    assert shell.footprint_cells(far, (CX, CY), K, west=-40.0, south=-40.0, nx=160, ny=160) is None


def test_cells_move_and_what_leaves_the_grid_is_lost() -> None:
    mask = np.zeros((6, 5), dtype=bool)
    mask[1, 1] = mask[4, 3] = True
    assert (shell.shift_cells(mask, 0, 0) == mask).all()
    moved = shell.shift_cells(mask, 1, -1)
    assert moved[2, 0] and moved[5, 2] and moved.sum() == 2
    assert shell.shift_cells(mask, 2, 0).sum() == 1  # (4, 3) left the grid
    assert shell.shift_cells(mask, -2, 0)[2, 3] and shell.shift_cells(mask, -2, 0).sum() == 1
    assert not shell.shift_cells(mask, 6, 0).any() and not shell.shift_cells(mask, 0, -5).any()


# ------------------------------------------------------------------ kept to the footprint


def test_two_joined_roofs_are_one_building_to_the_lidar() -> None:
    s = read(joined())
    assert s.code is None and not s.kept_to_footprint
    assert s.roof_plan_m2 == pytest.approx(2 * ROOF_M2, rel=0.03)
    assert east_edge(s) == pytest.approx(25.5, abs=0.6)


@pytest.mark.parametrize("margin", [1.0, 2.0, 3.0])
def test_kept_to_the_footprint_the_neighbours_roof_is_left_out(margin: float) -> None:
    s = read(joined(), keep_to=ring(*WALLS), keep_margin_m=margin)
    assert s.code is None and s.kept_to_footprint and s.footprint_moved_m == (0.0, 0.0)
    # The walls end 8 m east of the pin: nothing farther than the margin beyond them is kept.
    assert east_edge(s) == pytest.approx(8.0 + margin, abs=0.6)
    assert s.roof_plan_m2 == pytest.approx(ROOF_M2 + (margin - 0.5) * 11.0, rel=0.05)
    # The other three sides are the house's own eaves, untouched.
    assert min(x for x, _ in s.roof_outline_m) == pytest.approx(-8.5, abs=0.6)
    assert max(y for _, y in s.roof_outline_m) == pytest.approx(5.5, abs=0.6)
    # The strip of the neighbour's roof inside the margin is part of the eave read: 3.0 m
    # alone, up to 3.16 m with 1.5 m of the neighbour's gable end in it.
    assert s.eave_main_m == pytest.approx(3.0, abs=0.2)


def test_a_roof_that_fits_its_footprint_is_the_roof_it_was() -> None:
    first = read(alone())
    kept = read(alone(), keep_to=ring(*WALLS))
    assert kept.kept_to_footprint and not first.kept_to_footprint
    assert kept.roof_outline_m == first.roof_outline_m
    assert (kept.roof_plan_m2, kept.perimeter_m, kept.gutter_m, kept.eave_main_m) == (
        first.roof_plan_m2,
        first.perimeter_m,
        first.gutter_m,
        first.eave_main_m,
    )
    assert shell.as_record(kept) == shell.as_record(first)  # the stored shell has no new key


def test_a_footprint_smaller_than_the_roof_cuts_the_roof() -> None:
    """Why the roof is not kept to the footprint on every building: a footprint drawn too
    small takes real roof away (EVAL_REPORT 154: the measured houses read worse)."""
    s = read(alone(), keep_to=ring(-5.0, -3.0, 5.0, 3.0), keep_margin_m=1.0)
    assert s.kept_to_footprint and s.roof_plan_m2 is not None
    assert s.roof_plan_m2 == pytest.approx(12.0 * 8.0, rel=0.08)
    assert s.roof_plan_m2 < 0.6 * ROOF_M2


def test_a_footprint_with_no_roof_in_it_finds_no_building() -> None:
    s = read(alone(), keep_to=ring(20.0, 20.0, 30.0, 30.0))
    assert s.code == E.GEO_SHELL_NO_BUILDING and s.roof_plan_m2 is None
    assert not s.kept_to_footprint


@pytest.mark.parametrize(
    "footprint", [[], [[LON, LAT], [LON + 1e-4, LAT]], ring(200.0, 200.0, 216.0, 210.0)]
)
def test_a_footprint_that_cannot_be_used_keeps_nothing_out(footprint: list[list[float]]) -> None:
    first = read(joined())
    got = read(joined(), keep_to=footprint)
    assert not got.kept_to_footprint and got.roof_outline_m == first.roof_outline_m


def test_the_shells_own_classification_is_kept_to_the_footprint_too() -> None:
    """A project with no building class: the roof found here, and the edge grown back on its
    planes, stay inside the footprint's margin."""
    first = read(joined(roof_class=1))
    assert first.classification == "own"
    assert first.roof_plan_m2 == pytest.approx(2 * ROOF_M2, rel=0.06)
    kept = read(joined(roof_class=1), keep_to=ring(*WALLS))
    assert kept.classification == "own" and kept.kept_to_footprint
    assert east_edge(kept) == pytest.approx(10.0, abs=0.8)
    assert kept.roof_plan_m2 == pytest.approx(ROOF_M2 + 1.5 * 11.0, rel=0.08)


def test_a_tree_classed_as_building_beside_the_roof_is_left_out() -> None:
    rng = np.random.default_rng(5)
    crown = tree(rng, (-12.0, 0.0), 4.0)
    crown[3] = np.full(crown[3].size, lidar.BUILDING)  # a vendor's mistake: classed as roof
    cols = stack(cloud(ground=False), crown, ground((-16.0, -5.5, 8.5, 5.5)))
    first = read(cols)
    assert min(x for x, _ in first.roof_outline_m) < -14.0  # the crown is in the outline
    kept = read(cols, keep_to=ring(*WALLS))
    assert min(x for x, _ in kept.roof_outline_m) == pytest.approx(-10.0, abs=0.8)
    assert kept.roof_plan_m2 is not None and first.roof_plan_m2 is not None
    assert kept.roof_plan_m2 < first.roof_plan_m2 - 20.0


def test_the_footprint_is_placed_on_the_pins_datum_not_the_tiles() -> None:
    """The points are in the tiles' frame, ``shift_m`` from the pin's; the footprint is on the
    pin's. The same roof is kept whichever frame the points came in."""
    shift = (1.5, -1.0)
    cols = joined()
    moved = [cols[0] - shift[0], cols[1] - shift[1], *cols[2:]]
    plain = read(cols, keep_to=ring(*WALLS))
    shifted = read(moved, keep_to=ring(*WALLS), shift_m=shift)
    assert shifted.datum_shift_m == shift and shifted.kept_to_footprint
    assert east_edge(shifted) == pytest.approx(east_edge(plain), abs=0.6)
    assert shifted.roof_plan_m2 == pytest.approx(plain.roof_plan_m2, rel=0.04)


# ------------------------------------------------------------------ moving the footprint


def cells_of(*box: float) -> np.ndarray:
    found = shell.footprint_cells(ring(*box), (CX, CY), K, west=-40.0, south=-40.0, nx=160, ny=160)
    assert found is not None
    return found


@pytest.mark.parametrize("by", ["edges", "overlap", "clear"])
def test_a_footprint_drawn_to_one_side_is_moved_onto_the_roof(by: shell.KeepAlign) -> None:
    roof = cells_of(-8.5, -5.5, 8.5, 5.5)
    drawn = cells_of(-11.5, -4.5, 5.5, 6.5)  # the same size, 3 m west and 1 m north
    di, dj = shell.align_cells(drawn, roof, 8, by)
    if by == "edges":
        # The rims are matched one cell thick each way, and the shortest of the near-best
        # moves is taken: within one cell (0.5 m) of the true move.
        assert abs(di - 6) <= 1 and abs(dj + 2) <= 1
    else:
        assert (di, dj) == (6, -2)  # 0.5 m cells: 3 m east, 1 m south


@pytest.mark.parametrize("by", ["edges", "overlap", "clear"])
def test_a_footprint_where_the_roof_is_stays(by: shell.KeepAlign) -> None:
    roof = cells_of(-8.5, -5.5, 8.5, 5.5)
    assert shell.align_cells(cells_of(-8.5, -5.5, 8.5, 5.5), roof, 8, by) == (0, 0)
    assert shell.align_cells(cells_of(*WALLS), roof, 8, by) == (0, 0)  # the walls inside it


def test_only_a_clear_gain_moves_the_footprint_under_clear() -> None:
    roof = cells_of(-8.5, -5.5, 8.5, 5.5)
    near = cells_of(-9.0, -5.5, 8.0, 5.5)  # half a metre west: 3 % of its cells off the roof
    assert shell.align_cells(near, roof, 8, "overlap") == (1, 0)
    assert shell.align_cells(near, roof, 8, "clear") == (0, 0)


def test_the_free_sides_place_a_footprint_beside_a_joined_roof() -> None:
    both = cells_of(-8.5, -5.5, 25.5, 5.5)  # the house and the neighbour's roof as one
    drawn = cells_of(-11.5, -5.5, 5.5, 5.5)  # the house's footprint, 3 m west
    di, dj = shell.align_cells(drawn, both, 8, "edges")
    assert abs(di - 6) <= 1 and dj == 0
    # Covering most roof cannot tell where along the joined roofs the house is: the shortest
    # of the equal moves is taken, which is the right one here.
    assert shell.align_cells(drawn, both, 8, "overlap") == (6, 0)
    assert shell.align_cells(drawn, both, 8, "clear") == (6, 0)  # 19 % of it was off the roof


def test_nothing_is_moved_with_no_reach_no_roof_or_off() -> None:
    roof, drawn = cells_of(-8.5, -5.5, 8.5, 5.5), cells_of(-11.5, -5.5, 5.5, 5.5)
    assert shell.align_cells(drawn, roof, 0, "edges") == (0, 0)
    assert shell.align_cells(drawn, np.zeros_like(roof), 8, "edges") == (0, 0)
    assert shell.align_cells(drawn, roof, 8, "off") == (0, 0)
    assert shell.align_cells(drawn, roof, 2, "overlap") == (2, 0)  # as far as it may look


def test_derive_moves_the_footprint_when_asked_and_says_how_far() -> None:
    drawn = ring(-11.0, -5.0, 5.0, 5.0)  # the walls, 3 m west of where they are
    as_drawn = read(joined(), keep_to=drawn, keep_margin_m=1.0)
    assert as_drawn.footprint_moved_m == (0.0, 0.0)
    assert east_edge(as_drawn) == pytest.approx(6.0, abs=0.6)  # the house's east end is cut
    moved = read(joined(), keep_to=drawn, keep_margin_m=1.0, keep_align="edges")
    assert moved.footprint_moved_m == pytest.approx((3.0, 0.0), abs=0.51)
    assert east_edge(moved) == pytest.approx(9.0, abs=0.8)
    assert min(x for x, _ in moved.roof_outline_m) == pytest.approx(-8.5, abs=0.6)


# ------------------------------------------------------------------ the rule


def kept_of(cols: list[np.ndarray], footprint: object, **kw: Any) -> shell.Kept:
    return shell.derive_kept(points(cols), LON, LAT, box_m(40), footprint, overhang_m=0.5, **kw)


def test_the_defaults_are_the_ones_section_154_chose() -> None:
    assert (shell.KEEP_OVER, shell.KEEP_MARGIN_M, shell.KEEP_ALIGN) == (1.5, 2.0, "clear")
    assert (shell.KEEP_ALIGN_M, shell.KEEP_CLEAR_GAIN) == (4.0, 0.10)


def test_a_roof_within_one_and_a_half_times_its_footprint_is_read_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    real = shell.derive

    def counted(*args: Any, **kw: Any) -> shell.Shell:
        calls.append(kw)
        return real(*args, **kw)

    monkeypatch.setattr(shell, "derive", counted)
    got = kept_of(alone(), on_record())  # 187 m2 of roof over 160 m2 of footprint: 1.17 times
    assert len(calls) == 1 and "keep_to" not in calls[0]
    assert got.note is None and got.how == {"overhang_m": 0.5}
    assert not got.shell.kept_to_footprint


def test_a_roof_over_one_and_a_half_times_its_footprint_is_read_again_kept_to_it() -> None:
    first = read(joined())
    got = kept_of(joined(), on_record())
    assert got.shell.kept_to_footprint and east_edge(got.shell) == pytest.approx(10.0, abs=0.6)
    assert got.note == {
        "method": "basis.geo.shell.derive_kept (EVAL_REPORT 154)",
        "why": "larger",
        "roof_before_m2": round(shell.ring_area(first.roof_outline_m), 1),
        "footprint_m2": 160.0,
        "over": 1.5,
        "margin_m": 2.0,
        "align": "clear",
        "moved_m": [0.0, 0.0],
    }
    assert got.how["keep_to"] == tuple(tuple(c) for c in on_record()["outline"])
    assert got.how["keep_margin_m"] == 2.0 and got.how["overhang_m"] == 0.5
    # The wall height is read again on the kept building, not on the two roofs.
    again = shell.reread_wall_height(points(joined()), LON, LAT, box_m(40), reads=3, **got.how)
    assert again.steady and again.median_m == pytest.approx(3.0, abs=0.2)
    assert again.median_m == pytest.approx(got.shell.eave_main_m, abs=0.02)


def test_a_footprint_drawn_three_metres_off_is_moved_before_the_roof_is_kept_to_it() -> None:
    drawn = on_record(-11.0, -5.0, 5.0, 5.0)  # the walls, 3 m west of where they are
    got = kept_of(joined(), drawn)
    # The shortest move that lays the walls on the roof: 2.5 m, to the roof's west eave (the
    # roof is half a metre wider than the walls all round).
    assert got.note is not None and got.note["moved_m"] == pytest.approx([2.5, 0.0], abs=0.01)
    assert got.shell.footprint_moved_m == pytest.approx((2.5, 0.0), abs=0.01)
    # The house's own east end is kept (not cut at the drawn footprint's 5 m + 2 m), and its
    # west eave is where it is.
    assert east_edge(got.shell) == pytest.approx(9.5, abs=0.6)
    assert east_edge(got.shell) > 8.4  # the whole of its own roof
    assert min(x for x, _ in got.shell.roof_outline_m) == pytest.approx(-8.5, abs=0.6)
    # Kept to it as drawn, the house loses 1.5 m of its east end.
    as_drawn = kept_of(joined(), drawn, align="off")
    assert as_drawn.note is not None and as_drawn.note["moved_m"] == [0.0, 0.0]
    assert east_edge(as_drawn.shell) == pytest.approx(7.0, abs=0.6)
    # A footprint half a metre off stays where it is drawn.
    near = kept_of(joined(), on_record(-8.5, -5.0, 7.5, 5.0))
    assert near.note is not None and near.note["moved_m"] == [0.0, 0.0]


@pytest.mark.parametrize(("over", "again"), [(2.2, True), (2.5, False)])
def test_the_line_is_the_roofs_outline_over_the_footprints_area(over: float, again: bool) -> None:
    """The two roofs' outline holds about 374 m2, 2.34 times the 160 m2 footprint."""
    got = kept_of(joined(), on_record(), over=over)
    assert (got.note is not None) is again and got.shell.kept_to_footprint is again


# ------------------------------------------------------------------ which area the line is put to

#: EVAL_REPORT 201. A footprint area the lone house's own outline (the grid outline, 187.0 m2)
#: is under 1.5 times of and its squared outline (190.2 m2, drawn half a point spacing
#: outward) is over.
BETWEEN = 125.8


def test_the_shell_carries_its_cells_own_outline_area_whichever_outline_is_drawn() -> None:
    grid, squared = read(alone()), read(alone(), outline="squared")
    assert (grid.outline_method, squared.outline_method) == ("grid", "squared")
    assert grid.cells_outline_m2 == shell.ring_area(grid.roof_outline_m) == pytest.approx(187.0)
    assert squared.cells_outline_m2 == grid.cells_outline_m2
    assert shell.ring_area(squared.roof_outline_m) == pytest.approx(190.2, abs=0.1)
    # The keep step reads it; the stored record does not hold it.
    assert "cells_outline_m2" not in shell.as_record(squared)
    assert set(shell.as_record(squared)) == set(shell.as_record(grid))
    assert read(ground()).cells_outline_m2 is None  # no building: no outline
    # A roof refused for the trees over it has an outline, and its cells' own area with it.
    crown = tree(np.random.default_rng(9), (0.0, 0.0), 6.0)
    crown[2] = crown[2] + 3.0
    under = [read(stack(cloud(), crown), outline=o) for o in ("grid", "squared")]
    assert [s.code for s in under] == [E.GEO_SHELL_UNDER_TREES] * 2
    assert under[0].cells_outline_m2 == shell.ring_area(under[0].roof_outline_m) > 150
    assert under[1].cells_outline_m2 == under[0].cells_outline_m2


@pytest.mark.parametrize("outline", ["grid", "squared"])
def test_by_the_outline_drawn_is_the_default_and_the_read_it_was(outline: str) -> None:
    for cols, record in (
        (joined, on_record()),
        (alone, on_record()),
        (alone, on_record(area=BETWEEN)),
    ):
        plain = kept_of(cols(), record, outline=outline)
        named = kept_of(cols(), record, outline=outline, by="outline")
        assert plain == named  # the shell, the keywords of a re-read and the note
        assert plain.note is None or "by" not in plain.note
        first = read(cols(), outline=outline)
        assert (plain.note is not None) is (
            shell.ring_area(first.roof_outline_m) > 1.5 * record["area_m2"]
        )


def test_a_roof_near_the_line_is_kept_under_one_outline_only_by_the_outline_drawn() -> None:
    near = on_record(area=BETWEEN)
    # The grid outline: 187.0 / 125.8 = 1.487, under the line by either area.
    for by in ("outline", "grid"):
        assert kept_of(alone(), near, by=by).note is None
    # The squared outline: 1.512 by the outline drawn, still 1.487 by the cells' own.
    drawn = kept_of(alone(), near, outline="squared")
    assert drawn.note is not None and drawn.shell.kept_to_footprint
    assert drawn.note["roof_before_m2"] == pytest.approx(190.2, abs=0.1)
    own = kept_of(alone(), near, outline="squared", by="grid")
    assert own.note is None and not own.shell.kept_to_footprint and "keep_to" not in own.how
    assert own.shell == read(alone(), outline="squared")
    # So by the cells' own outline the same roof is kept, or not, under every outline.
    for record in (near, on_record(), on_record(area=120.0)):
        kept = {
            outline: kept_of(alone(), record, outline=outline, by="grid").note is not None
            for outline in ("grid", "squared", "alpha", "fitted")
        }
        assert len(set(kept.values())) == 1, kept
    assert kept_of(alone(), on_record(area=120.0), outline="squared", by="grid").note is not None


def test_by_the_cells_own_outline_joined_roofs_are_still_kept_and_the_note_says_so() -> None:
    first = read(joined(), outline="squared")
    drawn = kept_of(joined(), on_record(), outline="squared")
    got = kept_of(joined(), on_record(), outline="squared", by="grid")
    assert got.shell == drawn.shell and got.how == drawn.how and "by" not in got.how
    assert drawn.note is not None and first.cells_outline_m2 is not None
    assert drawn.note["roof_before_m2"] == round(shell.ring_area(first.roof_outline_m), 1)
    assert got.note == {
        **drawn.note,
        "roof_before_m2": round(first.cells_outline_m2, 1),
        "by": "grid",
    }
    assert got.note["roof_before_m2"] != drawn.note["roof_before_m2"]
    # The words a drafted row carries name the area the line was put to.
    record = {**shell.as_record(got.shell), "kept_to_footprint": got.note}
    said = md.kept_text(record, on_record())
    assert said is not None and f"({got.note['roof_before_m2']} m2 against 160.0 m2" in said
    # Every building, kept: the note still says which area it would have compared.
    always = kept_of(alone(), on_record(), when="always", by="grid")
    assert always.note is not None and (always.note["why"], always.note["by"]) == ("always", "grid")
    assert kept_of(joined(), on_record(), when="off", by="grid").note is None


def test_a_first_read_without_its_cells_outline_is_put_to_the_outline_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dataclasses

    real = shell.derive

    def without(*args: Any, **kw: Any) -> shell.Shell:
        return dataclasses.replace(real(*args, **kw), cells_outline_m2=None)

    monkeypatch.setattr(shell, "derive", without)
    got = kept_of(alone(), on_record(area=BETWEEN), outline="squared", by="grid")
    assert got.note is not None and got.note["roof_before_m2"] == pytest.approx(190.2, abs=0.1)


def test_always_keeps_a_fitting_roof_to_its_footprint_and_off_never_does() -> None:
    always = kept_of(alone(), on_record(), when="always")
    assert always.note is not None and always.note["why"] == "always"
    assert always.shell.kept_to_footprint
    off = kept_of(joined(), on_record(), when="off")
    assert off.note is None and not off.shell.kept_to_footprint
    assert off.shell.roof_outline_m == read(joined()).roof_outline_m


def test_a_footprint_with_no_roof_in_it_leaves_the_first_read_standing() -> None:
    elsewhere = on_record(20.0, 20.0, 30.0, 30.0)  # 100 m2: the two roofs are 3.7 times it
    got = kept_of(joined(), elsewhere)
    assert got.note is None and "keep_to" not in got.how
    assert got.shell.roof_outline_m == read(joined()).roof_outline_m


@pytest.mark.parametrize(
    "footprint",
    [
        None,
        {},
        "a footprint",
        {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE},
        {"outline": ring(*WALLS)},
        {"outline": ring(*WALLS), "area_m2": 0},
        {"outline": ring(*WALLS), "area_m2": -160.0},
        {"outline": ring(*WALLS), "area_m2": True},
        {"outline": ring(*WALLS), "area_m2": float("nan")},
        {"outline": ring(*WALLS), "area_m2": "160"},
        {"outline": ring(*WALLS)[:2], "area_m2": 160.0},
        {"outline": "a ring", "area_m2": 160.0},
        {"outline": [["a", "b"], [1, 2], [3, 4]], "area_m2": 160.0},
        {"outline": [[LON], [LON], [LON]], "area_m2": 160.0},
    ],
)
def test_a_record_with_no_usable_footprint_is_the_first_read(footprint: object) -> None:
    got = kept_of(joined(), footprint)
    assert got.note is None and got.how == {"overhang_m": 0.5}
    assert got.shell.roof_plan_m2 == pytest.approx(2 * ROOF_M2, rel=0.03)


def test_where_no_building_is_found_nothing_is_read_again() -> None:
    empty = ground()  # ground only
    got = kept_of(empty, on_record())
    assert got.note is None and got.shell.code == E.GEO_SHELL_NO_BUILDING


# ------------------------------------------------------------------ the gather


def joined_at(lon: float, lat: float) -> shell.ShellPoints:
    """:func:`joined` around a gather's own pin."""
    from basis.geo.geometry import to_mercator

    e, n, z, cls, rn, nr = joined()
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return shell.ShellPoints(cx + e / k, cy + n / k, z, cls, rn, nr)


def gather_stubs(monkeypatch: pytest.MonkeyPatch, cloud_at: Any) -> list[dict[str, Any]]:
    """The lidar summary and the points read, stubbed; returns the keywords of every
    :func:`shell.derive` call the gather makes."""

    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read_points(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead:
        return shell.PointsRead(cloud_at(lon, lat), "P_2018", "u", 3, 1234, ())

    calls: list[dict[str, Any]] = []
    real = shell.derive

    def counted(*args: Any, **kw: Any) -> shell.Shell:
        calls.append(kw)
        return real(*args, **kw)

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read_points)
    monkeypatch.setattr(shell, "derive", counted)
    return calls


GATHER: dict[str, Any] = dict(
    extent_m=9.6, max_px=64, history=False, lidar=True, shell=True, structure=True
)


def footprint_feature() -> dict[str, Any]:
    """The house's 16 x 10 m walls as the footprint source answers."""
    k = K_LAT * math.cos(math.radians(G_LAT))
    x0, y0 = G_LON - 8 / k, G_LAT - 5 / K_LAT
    x1, y1 = G_LON + 8 / k, G_LAT + 5 / K_LAT
    return feature([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]])


async def gathered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cloud_at: Any, answer: Any, **config: Any
) -> tuple[dict[str, Any], list[dict[str, Any]], Any, Any]:
    calls = gather_stubs(monkeypatch, cloud_at)
    router = servers()
    router.on("USA_Structures_View", answer)
    store, gatherer, gid, _ = setup(tmp_path, router, GatherConfig(**{**GATHER, **config}))
    assert await gatherer.run(gid) == "succeeded"
    return store.finished[gid]["lidar"], calls, router, store.finished[gid]


async def test_the_gather_keeps_a_joined_roof_to_the_footprint_on_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored, calls, router, finished = await gathered(
        tmp_path,
        monkeypatch,
        joined_at,
        {"features": [footprint_feature()]},
        shell_keep="larger",
        shell_height_reads=3,
    )
    note = stored["shell"]["kept_to_footprint"]
    assert note["why"] == "larger" and note["footprint_m2"] == pytest.approx(160.0, abs=0.5)
    assert note["roof_before_m2"] == pytest.approx(2 * ROOF_M2, rel=0.03)
    assert (note["over"], note["margin_m"], note["align"]) == (1.5, 2.0, "clear")
    assert note["moved_m"] == [0.0, 0.0]  # the footprint sits on the roof: not moved
    # The stored shell is the house and the 2 m margin of the neighbour's roof, not both roofs.
    assert stored["shell"]["roof_plan_m2"] == pytest.approx(ROOF_M2 + 1.5 * 11.0, rel=0.06)
    # One read, one read kept to the footprint, and every wall-height re-read kept to it too.
    assert len(calls) == 2 + 3 and "keep_to" not in calls[0]
    assert all("keep_to" in kw for kw in calls[1:])
    # The footprint was asked for once, before the shell, and is stored as it always is.
    assert sum("USA_Structures_View" in str(r.url) for r in router.requests) == 1
    assert stored["structure"]["area_m2"] == pytest.approx(160.0, abs=0.5)
    assert [o["status"] for o in finished["sources"] if o["kind"] == "structure"] == ["ok"]
    # The draft step's size check now passes: without the rule this building is refused.
    verdict = md.size_verdict(stored["shell"], stored["structure"])
    assert verdict is not None and verdict.agrees and verdict.ratio < 1.5
    # The route says so, so a page can tell the engineer what the outline is.
    out = _lidar_out(stored)
    assert out is not None and out.shell is not None and out.shell.kept_to_footprint is True


def alone_at(lon: float, lat: float) -> shell.ShellPoints:
    """:func:`alone` around a gather's own pin."""
    from basis.geo.geometry import to_mercator

    e, n, z, cls, rn, nr = alone()
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return shell.ShellPoints(cx + e / k, cy + n / k, z, cls, rn, nr)


def near_feature() -> dict[str, Any]:
    """A footprint of 127.9 m2 (15.6 x 8.2 m) inside the lone house's walls, so its roof stays
    whole within 2 m of it. Around a gather's pin the roof's cells fall on the grid so that
    their own outline holds 194.0 m2 (1.516 times the footprint) and the squared outline
    190.2 m2 (1.487 times): the two outlines stand on either side of the line the other way
    round from :data:`BETWEEN`'s house, as on two of the county's houses (EVAL_REPORT 201)."""
    k = K_LAT * math.cos(math.radians(G_LAT))
    x0, y0 = G_LON - 7.8 / k, G_LAT - 4.1 / K_LAT
    x1, y1 = G_LON + 7.8 / k, G_LAT + 4.1 / K_LAT
    return feature([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]])


async def test_the_gather_puts_the_line_to_the_area_the_setting_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EVAL_REPORT 201: under the squared outline a roof over the line by its own outline and
    under it by the squared one is not read again (as it was), and with
    ``GEO_SHELL_KEEP_BY=grid`` it is."""
    stored: dict[str, dict[str, Any]] = {}
    reads: dict[str, int] = {}
    for name, config in (
        ("default", {}),
        ("outline", {"shell_keep_by": "outline"}),
        ("grid", {"shell_keep_by": "grid"}),
    ):
        got, calls, _, _ = await gathered(
            tmp_path,
            monkeypatch,
            alone_at,
            {"features": [near_feature()]},
            shell_keep="larger",
            lidar_outline="squared",
            **config,
        )
        got["shell"].pop("seconds")
        stored[name], reads[name] = got, len(calls)
        monkeypatch.undo()
    assert stored["default"]["structure"]["area_m2"] == pytest.approx(127.9, abs=0.3)
    # Named or not, the outline drawn is the gather it was, to the member: one read.
    assert stored["outline"] == stored["default"] and reads["default"] == reads["outline"] == 1
    assert "kept_to_footprint" not in stored["default"]["shell"]
    assert "GEO_SHELL_KEEP_BY" not in stored["default"]["settings"]
    # By the cells' own outline: read again, and the record says which area and which setting.
    note = stored["grid"]["shell"]["kept_to_footprint"]
    assert reads["grid"] == 2 and (note["why"], note["by"]) == ("larger", "grid")
    assert note["roof_before_m2"] == pytest.approx(194.0, abs=0.2)
    assert note["roof_before_m2"] > 1.5 * note["footprint_m2"] > 190.3
    assert stored["grid"]["settings"]["GEO_SHELL_KEEP_BY"] == "grid"
    assert {k: v for k, v in stored["grid"]["settings"].items() if k != "GEO_SHELL_KEEP_BY"} == (
        stored["default"]["settings"]
    )


async def test_by_the_cells_own_outline_a_joined_roof_is_still_kept_and_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    by: dict[str, dict[str, Any]] = {}
    for name in ("outline", "grid"):
        got, calls, _, _ = await gathered(
            tmp_path,
            monkeypatch,
            joined_at,
            {"features": [footprint_feature()]},
            shell_keep="larger",
            shell_keep_by=name,
            shell_height_reads=3,
        )
        assert len(calls) == 2 + 3 and all("keep_to" in kw for kw in calls[1:])
        assert all("by" not in kw for kw in calls)  # the shell's own read is never told
        got["shell"].pop("seconds")
        by[name] = got
        monkeypatch.undo()
    note = by["grid"]["shell"].pop("kept_to_footprint")
    assert note == {**by["outline"]["shell"].pop("kept_to_footprint"), "by": "grid"}
    assert by["grid"]["shell"] == by["outline"]["shell"]  # the grid outline: one area


async def test_off_the_same_building_is_stored_as_it_was_and_refused_by_the_size_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored, calls, router, _ = await gathered(
        tmp_path, monkeypatch, joined_at, {"features": [footprint_feature()]}
    )
    assert "kept_to_footprint" not in stored["shell"] and len(calls) == 1
    assert "keep_to" not in calls[0]
    out = _lidar_out(stored)
    assert out is not None and out.shell is not None and out.shell.kept_to_footprint is False
    assert stored["shell"]["roof_plan_m2"] == pytest.approx(2 * ROOF_M2, rel=0.05)
    verdict = md.size_verdict(stored["shell"], stored["structure"])
    assert verdict is not None and not verdict.agrees
    assert sum("USA_Structures_View" in str(r.url) for r in router.requests) == 1


async def test_a_roof_that_fits_its_footprint_is_stored_the_same_on_and_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = []
    for keep in ("off", "larger"):
        stored, calls, _, _ = await gathered(
            tmp_path,
            monkeypatch,
            shell_points,
            {"features": [footprint_feature()]},
            shell_keep=keep,
        )
        assert len(calls) == 1 and "kept_to_footprint" not in stored["shell"]
        stored["shell"].pop("seconds")
        records.append(stored)
        monkeypatch.undo()
    # The same record but for the setting each says it ran under (EVAL_REPORT 161): until
    # then a rule that did not fire left no mark, and the two could not be told apart.
    lidar_differs_only_in(records[0], records[1], GEO_SHELL_KEEP=("off", "larger"))


@pytest.mark.parametrize(
    ("answer", "code"),
    [({"features": []}, E.GEO_NO_STRUCTURE), (httpx.Response(503, content=b"busy"), None)],
)
async def test_with_no_footprint_the_shell_is_the_first_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any, code: str | None
) -> None:
    stored, calls, router, _ = await gathered(
        tmp_path, monkeypatch, joined_at, answer, shell_keep="larger"
    )
    assert len(calls) == 1 and "kept_to_footprint" not in stored["shell"]
    assert stored["shell"]["roof_plan_m2"] == pytest.approx(2 * ROOF_M2, rel=0.05)
    assert stored["structure"]["code"] == (code or E.GEO_SOURCE_HTTP)
    assert sum("USA_Structures_View" in str(r.url) for r in router.requests) == 1


async def test_without_the_footprint_source_the_rule_has_nothing_to_keep_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored, calls, router, _ = await gathered(
        tmp_path,
        monkeypatch,
        joined_at,
        {"features": [footprint_feature()]},
        shell_keep="larger",
        structure=False,
    )
    assert len(calls) == 1 and "kept_to_footprint" not in stored["shell"]
    assert "structure" not in stored
    assert sum("USA_Structures_View" in str(r.url) for r in router.requests) == 0


def test_the_setting_reaches_the_gather_and_the_example_file_names_it() -> None:
    plain = Settings(_env_file=None, env="test")
    assert GatherConfig().shell_keep == "off"  # a config built with no setting keeps nothing
    assert plain.geo_shell_keep == "larger" and GatherConfig.of(plain).shell_keep == "larger"
    off = Settings(_env_file=None, env="test", geo_shell_keep="off")
    assert GatherConfig.of(off).shell_keep == "off"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_keep="always")  # type: ignore[arg-type]
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nGEO_SHELL_KEEP=\n" in text
    # EVAL_REPORT 201: the line is put to the outline drawn unless the setting says otherwise.
    assert (
        plain.geo_shell_keep_by == "outline" and GatherConfig.of(plain).shell_keep_by == "outline"
    )
    assert GatherConfig().shell_keep_by == "outline"
    by_grid = Settings(_env_file=None, env="test", geo_shell_keep_by="grid")
    assert GatherConfig.of(by_grid).shell_keep_by == "grid"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_keep_by="cells")  # type: ignore[arg-type]
    assert "\nGEO_SHELL_KEEP_BY=\n" in text


# ------------------------------------------------------------------ the drafts


def drafts_of(stored: dict[str, Any], structure: dict[str, Any]) -> dict[str, md.Draft]:
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, stored, structure)
    got, _ = md.exterior_drafts(source, {}, {}, size_check="refuse")
    return got


def test_every_row_drafted_from_a_kept_roof_says_so_in_plain_words() -> None:
    structure = {"source": "us-usa-structures", "name": "USA Structures", **on_record()}
    got = kept_of(joined(), structure)
    stored = {**shell.as_record(got.shell), "kept_to_footprint": got.note}
    rows = drafts_of(stored, structure)
    assert set(rows) == {"siding", "roof", "gutter"}
    (text,) = {row.inputs["kept_to_footprint"] for row in rows.values()}
    assert isinstance(text, str)
    assert text.startswith("the roof the lidar first gave was 2.3")
    assert "against 160.0 m2, USA Structures" in text and "within 2 m of that footprint" in text
    assert "any part of this building the footprint does not show" in text
    assert "EVAL" not in text and "derive" not in text  # nothing internal reaches a row
    # The same building with no name on the footprint, and a roof that was not kept.
    nameless = drafts_of(stored, {**structure, "name": None})
    assert "a second source" in str(nameless["roof"].inputs["kept_to_footprint"])
    plain = drafts_of(shell.as_record(kept_of(alone(), structure).shell), structure)
    assert all("kept_to_footprint" not in row.inputs for row in plain.values())


@pytest.mark.parametrize(
    "note",
    [
        None,
        "kept",
        {},
        {"roof_before_m2": 374.0, "footprint_m2": 0, "margin_m": 2.0},
        {"roof_before_m2": None, "footprint_m2": 160.0, "margin_m": 2.0},
        {"roof_before_m2": 374.0, "footprint_m2": 160.0},
    ],
)
def test_a_note_that_cannot_be_read_puts_nothing_on_the_rows(note: object) -> None:
    assert md.kept_text({"kept_to_footprint": note}, on_record()) is None
    assert md.kept_text({}, None) is None
