"""The two shell defects EVAL_REPORT 130.4 found, fixed behind settings (EVAL_REPORT 131).

**A roof in pieces** (``GEO_SHELL_PIECES``). The neck split gives each cell of the mask to the
nearest eroded part in a straight line, so cells beyond a neighbour can come back with the
pin's part, in a piece of their own; the outline was then drawn round the southernmost piece
while the roof's area was read from them all. The synthetic case: the gable house of
``test_shell.cloud`` (a 17 x 11 m roof), a neighbour joined to it at a corner (the neck the
split cuts) and the neighbour's 1 m wide canopy, which runs down the house's east side and
along its south side 2 m clear of it. With ``pieces="one"`` the shell is the house; with the
default it is the shell as it was, wrong outline included (the regression line).

**A roof at the edge of the area read** (``MEASURE_DRAFTS_CUT_ROOF``). Its walls were never
drafted; ``refuse`` drafts no roof and no gutter either."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scipy import ndimage

from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig

from .recorded_settings import draft_differs_only_in, inputs_without_settings
from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, derive, points, stack

CELL_M2 = shell.CELL_M * shell.CELL_M


# ------------------------------------------------------------------ the split, on masks


def spur_mask() -> np.ndarray:
    """Two 10 m squares joined by a 1 m neck, and a one-cell spur from the second that runs
    back under the first, two cells clear of it."""
    mask = np.zeros((60, 30), dtype=bool)
    mask[5:25, 5:25] = True  # the pin's building
    mask[25:27, 14:16] = True  # the neck
    mask[27:50, 5:25] = True  # the neighbour
    mask[40, 2:5] = True  # the spur leaves the neighbour's south side
    mask[10:41, 2] = True  # and runs west under the pin's building
    return mask


def pieces_of(mask: np.ndarray) -> int:
    return int(ndimage.label(mask)[1])


def test_the_pins_part_can_come_back_in_two_pieces_and_one_keeps_the_building() -> None:
    mask = spur_mask()
    both = shell.split_necks(mask, (10, 10), 2)
    one = shell.split_necks(mask, (10, 10), 2, pieces="one")
    assert pieces_of(both) == 2 and pieces_of(one) == 1
    assert one[10, 10] and one[5:25, 5:25].all()  # the whole building
    assert not one[:, 2].any()  # none of the spur
    assert both[10:25, 2].all()  # which the straight-line split had given to it
    assert not (one & ~both).any()  # nothing is added
    # The defect: the outline of the part in pieces is the spur's, not the building's.
    wrong = lidar.trace_outline(both)
    right = lidar.trace_outline(one)
    assert abs(shell.ring_area([(float(i), float(j)) for i, j in wrong])) < 20
    assert abs(shell.ring_area([(float(i), float(j)) for i, j in right])) == one.sum()


def test_the_default_is_the_split_as_it_was() -> None:
    mask = spur_mask()
    assert (shell.split_necks(mask, (10, 10), 2, pieces="all") == _split_before(mask, 10)).all()
    assert (shell.split_necks(mask, (10, 10), 2) == _split_before(mask, 10)).all()


def _split_before(mask: np.ndarray, pin_i: int) -> np.ndarray:
    """The split as main has it (b5d30f3f), written out."""
    eroded = ndimage.binary_erosion(mask, structure=shell._disk(2), border_value=0)
    labels, _ = ndimage.label(eroded)
    _, (ii, jj) = ndimage.distance_transform_edt(labels == 0, return_indices=True)
    nearest = labels[ii, jj]
    return np.asarray(mask & (nearest == nearest[pin_i, 10]))


def test_the_neighbours_part_is_one_piece_either_way() -> None:
    # From the neighbour the spur's near end is its own, joined to it: nothing to drop.
    mask = spur_mask()
    both = shell.split_necks(mask, (40, 10), 2)
    one = shell.split_necks(mask, (40, 10), 2, pieces="one")
    assert pieces_of(both) == 1 and (one == both).all() and one[40, 2]


@pytest.mark.parametrize("pin", [(10, 10), (40, 10)])
def test_a_part_already_in_one_piece_is_unchanged(pin: tuple[int, int]) -> None:
    mask = np.zeros((60, 30), dtype=bool)
    mask[5:25, 5:25] = True
    mask[25:27, 14:16] = True
    mask[27:50, 5:25] = True
    assert (shell.split_necks(mask, pin, 2, pieces="one") == shell.split_necks(mask, pin, 2)).all()


def test_a_mask_with_no_neck_or_no_split_comes_back_whole() -> None:
    porch = np.zeros((60, 60), dtype=bool)
    porch[10:40, 10:30] = True
    porch[40:43, 12:28] = True
    assert (shell.split_necks(porch, (20, 20), 2, pieces="one") == porch).all()
    assert (shell.split_necks(spur_mask(), (10, 10), 0, pieces="one") == spur_mask()).all()


def test_a_pin_on_the_stray_piece_still_gets_the_building_it_was_split_to() -> None:
    # The pin's cell is on the spur under the first building: the split gives it to that
    # building's eroded part, and the piece kept is the one holding that part.
    one = shell.split_necks(spur_mask(), (12, 2), 2, pieces="one")
    assert pieces_of(one) == 1 and one[10, 10] and not one[12, 2]


def test_three_parts_and_strays_on_both_sides_keep_one_piece() -> None:
    mask = np.zeros((90, 30), dtype=bool)
    for start in (5, 32, 59):
        mask[start : start + 20, 5:25] = True
    mask[25:32, 14:16] = True
    mask[52:59, 14:16] = True
    mask[5, 2:5] = True  # a spur from the first under the middle one
    mask[5:50, 2] = True
    mask[78, 25:28] = True  # and one from the third over it
    mask[36:79, 27] = True
    both = shell.split_necks(mask, (40, 10), 2)
    one = shell.split_necks(mask, (40, 10), 2, pieces="one")
    assert pieces_of(both) == 3 and pieces_of(one) == 1
    assert one[32:52, 5:25].all() and not one[:, 2].any() and not one[:, 27].any()


# ------------------------------------------------------------------ the shell, on points


def house_neighbour_and_canopy() -> list[np.ndarray]:
    """The gable house under the pin; a neighbour 0.5 m east of its roof and 8 m north (the
    1 m neck of ``test_shell``); and the neighbour's 1 m canopy: south from its roof down the
    house's east side, then west along the house's south side, 2 m clear of the house."""
    neighbour = cloud(centre=(17.5, 8.0), walls=(16.0, 6.0), ground=False, seed=2)
    flat = dict(overhang=0.0, roof="flat", eave=2.5, density=40.0, ground=False)
    south = cloud(centre=(11.0, -2.0), walls=(1.0, 13.0), seed=3, **flat)  # type: ignore[arg-type]
    west = cloud(centre=(2.75, -8.0), walls=(16.5, 1.0), seed=4, **flat)  # type: ignore[arg-type]
    return stack(cloud(), neighbour, south, west)


def test_a_roof_in_pieces_is_outlined_round_the_wrong_piece_today() -> None:
    """The regression line and the defect: the default shell is the shell as it was."""
    s = derive(house_neighbour_and_canopy(), overhang_m=0.5)
    assert s.code is None and s.refusals == ()  # nothing says it is wrong
    assert s.roof_plan_m2 is not None and s.roof_plan_m2 > 17 * 11 + 15  # house and canopy
    assert abs(shell.ring_area(s.roof_outline_m)) < 30  # the outline: the canopy alone
    assert s.perimeter_m is not None and s.perimeter_m < 5  # "walls" inside a 1 m canopy
    assert s.eave_main_m == pytest.approx(2.5, abs=0.1)  # the canopy's height


def test_one_piece_reads_the_house() -> None:
    s = derive(house_neighbour_and_canopy(), overhang_m=0.5, pieces="one")
    assert s.code is None and s.refusals == ()
    assert s.roof_plan_m2 == pytest.approx(17 * 11, rel=0.03)
    assert abs(shell.ring_area(s.roof_outline_m)) == pytest.approx(s.roof_plan_m2, rel=0.02)
    assert s.perimeter_m == pytest.approx(52, rel=0.03)
    assert s.eave_main_m == pytest.approx(3.0, abs=0.3)  # not the canopy's 2.5 m
    assert s.gutter_m == pytest.approx(2 * 17, rel=0.06)
    # And it is exactly the shell of the house and its neighbour with no canopy there: the
    # pieces left out change nothing else (the neck cut itself reads the main eave 0.15 m
    # high, with or without them).
    neighbour = cloud(centre=(17.5, 8.0), walls=(16.0, 6.0), ground=False, seed=2)
    assert shell.as_record(s) == shell.as_record(derive(stack(cloud(), neighbour), overhang_m=0.5))


@pytest.mark.parametrize(
    "kw",
    [
        dict(),
        dict(roof="hip"),
        dict(roof="flat"),
        dict(roof_class=1),  # the own classification
        dict(walls=(24.0, 8.0), pitch_deg=20.0),
    ],
)
def test_a_house_in_one_piece_is_the_same_shell_with_either_setting(kw: dict[str, Any]) -> None:
    cols = cloud(**kw)
    assert shell.as_record(derive(cols, overhang_m=0.5, pieces="one")) == shell.as_record(
        derive(cols, overhang_m=0.5)
    )


def test_a_neighbour_cut_at_the_neck_is_the_same_shell_with_either_setting() -> None:
    neighbour = cloud(centre=(17.5, 8.0), walls=(16.0, 6.0), ground=False, seed=2)
    cols = stack(cloud(), neighbour)
    assert shell.as_record(derive(cols, overhang_m=0.5, pieces="one")) == shell.as_record(
        derive(cols, overhang_m=0.5)
    )


def test_one_piece_with_the_alpha_outline_and_no_neck_split() -> None:
    cols = house_neighbour_and_canopy()
    alpha = derive(cols, overhang_m=0.5, pieces="one", outline="alpha")
    assert alpha.roof_plan_m2 == pytest.approx(17 * 11, rel=0.03)
    assert abs(shell.ring_area(alpha.roof_outline_m)) == pytest.approx(17 * 11, rel=0.08)
    # With no neck split there is one part, in one piece: the setting changes nothing.
    assert shell.as_record(derive(cols, neck_m=0.0, pieces="one")) == shell.as_record(
        derive(cols, neck_m=0.0)
    )


# ------------------------------------------------------------------ the gather


async def test_the_gather_passes_the_pieces_setting_and_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **kw: Any) -> shell.Shell:
        seen.append(kw)
        return real(*a, **kw)

    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    monkeypatch.setattr(shell, "derive", spy)
    base = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)

    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**base))  # type: ignore[arg-type]
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]["shell"]
    assert seen[-1]["pieces"] == "all" and "pieces" not in plain

    on = GatherConfig(**base, shell_pieces="one")  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    assert await gatherer.run(gid) == "succeeded"
    got = store.finished[gid]["lidar"]["shell"]
    assert seen[-1]["pieces"] == "one" and got["pieces"] == "one"
    # A house in one piece: the stored shell is the same, the new key and the timing apart.
    drop = {"pieces", "seconds"}
    assert {k: v for k, v in got.items() if k not in drop} == {
        k: v for k, v in plain.items() if k not in drop
    }
    # The route still reads the stored record with its new key.
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(store.finished[gid]["lidar"])
    assert out is not None and out.shell is not None


def test_the_settings_reach_the_gather_and_are_on_by_default() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    # On since 2026-12-15 (EVAL_REPORT 132); a config built with no setting keeps the old path.
    assert (plain.geo_shell_pieces, plain.measure_drafts_cut_roof) == ("one", "refuse")
    assert GatherConfig.of(plain).shell_pieces == "one" and GatherConfig().shell_pieces == "all"
    off = Settings(
        _env_file=None, env="test", geo_shell_pieces="all", measure_drafts_cut_roof="draft"
    )
    assert GatherConfig.of(off).shell_pieces == "all" and off.measure_drafts_cut_roof == "draft"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_pieces="largest")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", measure_drafts_cut_roof="no")  # type: ignore[arg-type]


def test_both_settings_are_in_the_example_environment_file() -> None:
    text = (Path(__file__).resolve().parents[3] / ".env.example").read_text()
    assert "\nGEO_SHELL_PIECES=\n" in text and "\nMEASURE_DRAFTS_CUT_ROOF=\n" in text


# ------------------------------------------------------------------ a roof at the edge


def cut_record() -> dict[str, Any]:
    """The gable house read in a 16 m square: the area cuts its 17 m roof east and west."""
    s = shell.derive(points(cloud()), LON, LAT, box_m(8.0), overhang_m=0.5)
    assert s.reaches_box_edge and s.code == E.GEO_LIDAR_FOOTPRINT_UNCERTAIN
    return shell.as_record(s)


def drafts(rec: dict[str, Any], **kw: Any) -> tuple[dict[str, md.Draft], dict[str, str]]:
    return md.exterior_drafts(md.ShellSource("g-1", "IA_Test_2020", 2020, rec), {}, {}, **kw)


def test_a_cut_roof_is_drafted_today() -> None:
    """The regression line and the defect: a 16 m piece of a 17 m roof is drafted."""
    for kw in ({}, {"cut_roof": "draft"}):
        got, skipped = drafts(cut_record(), **kw)
        assert set(got) == {"roof", "gutter"} and set(skipped) == {"siding"}
        assert float(got["roof"].shape.area_sf or 0) < 17 * 11 / 0.3048**2 * 0.97


def test_refuse_drafts_nothing_from_a_cut_roof_and_says_why() -> None:
    got, skipped = drafts(cut_record(), cut_roof="refuse")
    assert got == {} and set(skipped) == {"siding", "roof", "gutter"}
    assert skipped["roof"] == skipped["gutter"]
    assert skipped["roof"] == f"{md.CUT_ROOF_REASON} ({E.GEO_LIDAR_FOOTPRINT_UNCERTAIN})"
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in skipped["siding"]  # as before


def test_a_roof_inside_the_area_is_drafted_the_same_with_either_setting() -> None:
    rec = shell.as_record(derive(cloud(), overhang_m=0.5))
    assert rec["reaches_box_edge"] is False
    plain, refuse = drafts(rec), drafts(rec, cut_roof="refuse")
    assert set(plain[0]) == {"siding", "roof", "gutter"} and plain[1] == refuse[1] == {}
    for label, draft in plain[0].items():
        other = refuse[0][label]
        # The same row but for the setting it says it was drafted under (EVAL_REPORT 161).
        draft_differs_only_in(draft, other, measure_drafts_cut_roof=("draft", "refuse"))
        assert inputs_without_settings(draft.inputs) == inputs_without_settings(other.inputs)


def test_refuse_reads_only_the_flag_the_shell_stored() -> None:
    whole = shell.as_record(derive(cloud(), overhang_m=0.5))
    # A shell stored without the flag, or with anything but true, is not taken for cut.
    for value in (None, False, "true", 1):
        rec = dict(whole, reaches_box_edge=value)
        assert set(drafts(rec, cut_roof="refuse")[0]) == {"siding", "roof", "gutter"}
    rec = dict(whole)
    del rec["reaches_box_edge"]
    assert set(drafts(rec, cut_roof="refuse")[0]) == {"siding", "roof", "gutter"}
    # The flag alone refuses the roof and the gutters, with no code to name when the shell
    # stored no refusal for the walls.
    rec = dict(whole, reaches_box_edge=True)
    got, skipped = drafts(rec, cut_roof="refuse")
    assert set(got) == {"siding"} and skipped == dict.fromkeys(
        ("roof", "gutter"), md.CUT_ROOF_REASON
    )


def test_a_refused_building_reads_the_same_with_either_setting() -> None:
    rec = shell.as_record(derive(cloud(roof_class=lidar.GROUND), overhang_m=0.5))
    assert drafts(rec, cut_roof="refuse") == drafts(rec)
    assert drafts(rec)[0] == {}


def test_the_reason_names_no_internal_module_or_provider() -> None:
    low = md.CUT_ROOF_REASON.lower()
    assert not any(word in low for word in ("lidar", "3dep", "usgs", "shell", "basis."))
