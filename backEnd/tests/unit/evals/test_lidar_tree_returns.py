"""evals.lidar_tree_returns (EVAL_REPORT 190), on small synthetic point clouds: a flat roof
reads clean on every measure; a draft over a yard reads ground; a draft over a crown reads
canopy, roughness and no roof; an eave's double return is not a tree; roof under a crown just
outside the draft is (d), a crown's flat layer above the roof is d_hidden but not d_coplanar;
a share needs its data (no vegetation class, no multi-return pulse: not read); the planted
lobe takes real canopy only; (c) drops vegetation and earlier returns; the choice keeps the
quiet rules and the held-out houses are scored once."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo.geometry import to_mercator
from basis.geo.shell import ShellPoints
from evals import combine_sources as cs
from evals import lidar_tree_returns as tr

LON, LAT = -77.0, 38.9
K = math.cos(math.radians(LAT))
CX, CY = to_mercator(LON, LAT)
GROUND_Z = 100.0
ROOF_Z = 106.0
STEP = 0.5  # four points a square metre


def grid(e0: float, e1: float, n0: float, n1: float, step: float = STEP) -> np.ndarray:
    es = np.arange(e0 + step / 2, e1, step)
    ns = np.arange(n0 + step / 2, n1, step)
    a, b = np.meshgrid(es, ns, indexing="ij")
    return np.column_stack([a.ravel(), b.ravel()])


class Cloud:
    """Points built part by part in metres east and north of the pin."""

    def __init__(self) -> None:
        self.parts: list[tuple[np.ndarray, np.ndarray, int, int, int]] = []

    def add(
        self, en: np.ndarray, z: np.ndarray | float, cls: int, rn: int = 1, nr: int = 1
    ) -> Cloud:
        zz = np.broadcast_to(np.asarray(z, dtype=float), (len(en),)).copy()
        self.parts.append((en, zz, cls, rn, nr))
        return self

    def points(self) -> ShellPoints:
        en = np.concatenate([p[0] for p in self.parts])
        z = np.concatenate([p[1] for p in self.parts])
        cls = np.concatenate([np.full(len(p[0]), p[2]) for p in self.parts]).astype(np.int64)
        rn = np.concatenate([np.full(len(p[0]), p[3]) for p in self.parts]).astype(np.int64)
        nr = np.concatenate([np.full(len(p[0]), p[4]) for p in self.parts]).astype(np.int64)
        return ShellPoints(CX + en[:, 0] / K, CY + en[:, 1] / K, z, cls, rn, nr, "synthetic")


ROOF = (-5.0, 5.0, -4.0, 4.0)  # a 10 x 8 m flat roof round the pin


def inside(xy: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    return (xy[:, 0] >= box[0]) & (xy[:, 0] < box[1]) & (xy[:, 1] >= box[2]) & (xy[:, 1] < box[3])


def scene(
    crown: tuple[float, float, float, float] | None = None,
    roof_under: tuple[float, float, float, float] | None = None,
    crown_layer: tuple[float, float, float, float] | None = None,
    multi: bool = True,
    veg_class: bool = False,
    roof: tuple[float, float, float, float] = ROOF,
    roof_z: float = ROOF_Z,
) -> ShellPoints:
    """Ground over 40 x 40 m; a flat roof; optionally a crown over the yard (earlier returns at
    104 to 110 m, last returns on the ground), roof continuing under a crown (the roof's plane
    as last returns, a crown 3 m above it as earlier ones), or a crown's flat top layer 4 m over
    the roof's height with nothing under it but ground."""
    rng = np.random.default_rng(190)
    c = Cloud()
    allxy = grid(-20, 20, -20, 20)
    built = inside(allxy, roof)
    if roof_under is not None:
        built |= inside(allxy, roof_under)
    if crown_layer is not None:
        built |= inside(allxy, crown_layer)
    c.add(allxy[~built], GROUND_Z, 2)
    c.add(allxy[inside(allxy, roof)], roof_z, 1)
    if roof_under is not None:
        under = allxy[inside(allxy, roof_under) & ~inside(allxy, roof)]
        c.add(under, roof_z, 1, 2 if multi else 1, 2 if multi else 1)
        c.add(
            under,
            roof_z + 3.0 + rng.uniform(0, 2, len(under)),
            5 if veg_class else 1,
            1,
            2 if multi else 1,
        )
    if crown is not None:
        cxy = allxy[inside(allxy, crown) & ~inside(allxy, roof)]
        c.add(
            cxy,
            GROUND_Z + 4 + rng.uniform(0, 6, len(cxy)),
            5 if veg_class else 1,
            1,
            2 if multi else 1,
        )
    if crown_layer is not None:
        lxy = allxy[inside(allxy, crown_layer) & ~inside(allxy, roof)]
        c.add(lxy, roof_z + 4.0, 1, 2 if multi else 1, 2 if multi else 1)
        c.add(lxy, roof_z + 7.0 + rng.uniform(0, 1, len(lxy)), 1, 1, 2 if multi else 1)
    return c.points()


def ring(box: tuple[float, float, float, float]) -> list[list[float]]:
    e0, e1, n0, n1 = box
    return tr.ring_lonlat([(e0, n0), (e1, n0), (e1, n1), (e0, n1)], LON, LAT)


def measures(pts: ShellPoints, box: tuple[float, float, float, float] = ROOF) -> dict[str, Any]:
    got = tr.tree_measures(pts, ring(box), LON, LAT, (0.0, 0.0))
    assert got is not None
    return got


# ------------------------------------------------------------------ the measures


def test_a_flat_roof_drafted_right_reads_clean() -> None:
    m = measures(scene(crown=(-18.0, -12.0, -4.0, 4.0)))  # a tree in the next yard
    for k in ("a_multi", "b_rough", "b_offplane", "e_ground", "e_open", "d_hidden", "d_coplanar"):
        assert m[k] == 0.0, k
    assert m["a_veg"] is None  # the project has no vegetation class
    assert m["main_planes"] >= 1


def test_a_draft_with_a_strip_over_the_yard_reads_ground() -> None:
    m = measures(scene(crown=(-18.0, -12.0, -4.0, 4.0)), (-9.0, 5.0, -4.0, 4.0))  # 4 m of yard
    assert m["e_ground"] > 0.2 and m["e_open"] > 0.2
    assert m["a_multi"] == 0.0


def test_a_draft_with_a_lobe_into_a_crown_reads_canopy_roughness_and_no_roof() -> None:
    pts = scene(crown=(-11.0, -5.0, -4.0, 4.0))
    m = measures(pts, (-10.0, 5.0, -4.0, 4.0))
    assert m["a_multi"] > 0.2
    assert m["e_ground"] > 0.2  # the crown's last returns are the ground
    assert m["e_open"] > 0.2


def test_the_draft_edge_band_is_opened_away() -> None:
    # The draft one cell larger than the roof all round: ground in a band of one cell only.
    m = measures(scene(), (-6.0, 6.0, -5.0, 5.0))
    assert m["e_ground"] == 0.0 and m["e_open"] == 0.0


def test_an_eaves_double_return_is_not_a_tree() -> None:
    c = Cloud()
    allxy = grid(-20, 20, -20, 20)
    roof = inside(allxy, ROOF)
    c.add(allxy[~roof], GROUND_Z, 2)
    c.add(allxy[roof], ROOF_Z, 1)
    edge = allxy[roof & ~inside(allxy, (-4.5, 4.5, -3.5, 3.5))]
    c.add(edge, ROOF_Z, 1, 1, 2)  # the eave hit first, the ground last
    c.add(edge, GROUND_Z, 2, 2, 2)
    m = measures(c.points())
    assert m["a_multi"] == 0.0 and m["d_hidden"] == 0.0


def test_a_pulse_split_on_the_roof_itself_is_not_a_tree() -> None:
    c = Cloud()
    allxy = grid(-20, 20, -20, 20)
    roof = inside(allxy, ROOF)
    c.add(allxy[~roof], GROUND_Z, 2)
    split = roof & inside(allxy, (-3.0, 3.0, -2.0, 2.0))
    c.add(allxy[roof & ~split], ROOF_Z, 1)
    c.add(allxy[split], ROOF_Z + 0.5, 1, 1, 2)  # an antenna, a chimney cap: 0.5 m over the roof
    c.add(allxy[split], ROOF_Z, 1, 2, 2)
    m = measures(c.points())
    assert m["a_multi"] == 0.0


def test_a_plain_roof_joined_outside_is_roof_out_but_not_hidden() -> None:
    # An attached roof with no tree over it: d_roof_out, not d_hidden.
    m = measures(scene(), (-5.0, 1.0, -4.0, 4.0))
    assert m["d_roof_out"] > 0.2 and m["d_hidden"] == 0.0


def test_roof_under_a_crown_just_outside_is_hidden_and_coplanar() -> None:
    pts = scene(roof_under=(5.0, 9.0, -4.0, 4.0))
    m = measures(pts)
    assert m["d_hidden"] > 0.2 and m["d_coplanar"] > 0.2
    assert m["e_ground"] == 0.0  # the draft itself is clean


def test_a_crowns_flat_layer_above_the_roof_is_hidden_but_not_coplanar() -> None:
    pts = scene(crown_layer=(5.0, 9.0, -4.0, 4.0))
    m = measures(pts)
    assert m["d_hidden"] > 0.2
    assert m["d_coplanar"] == 0.0


def test_a_lower_roof_beside_the_house_under_a_crown_is_not_coplanar() -> None:
    c = Cloud()
    allxy = grid(-20, 20, -20, 20)
    main = inside(allxy, ROOF)
    shed = inside(allxy, (5.0, 9.0, -4.0, 4.0))
    c.add(allxy[~main & ~shed], GROUND_Z, 2)
    c.add(allxy[main], ROOF_Z, 1)
    c.add(allxy[shed], GROUND_Z + 3.0, 1, 2, 2)
    c.add(allxy[shed], GROUND_Z + 9.0, 1, 1, 2)
    m = measures(c.points())
    assert m["d_hidden"] > 0.2 and m["d_coplanar"] == 0.0


def test_roof_under_a_crown_across_a_side_yard_is_not_joined() -> None:
    # The neighbour's roof under a crown 3 m away, ground between: not this draft's roof.
    pts = scene(roof_under=(8.0, 12.0, -4.0, 4.0))
    m = measures(pts)
    assert m["d_hidden"] == 0.0 and m["d_roof_out"] == 0.0


def test_no_multi_return_pulse_leaves_the_return_share_unread() -> None:
    m = measures(scene(crown=(-11.0, -5.0, -4.0, 4.0), multi=False), (-10.0, 5.0, -4.0, 4.0))
    assert m["a_multi"] is None and m["a_veg"] is None and m["a_either"] is None
    assert m["e_open"] > 0.2  # planarity still reads the crown
    assert tr.flagged(m, "a_multi", 0.1, None) is None


def test_vegetation_classes_are_read_where_the_project_has_them() -> None:
    m = measures(scene(crown=(-11.0, -5.0, -4.0, 4.0), veg_class=True), (-10.0, 5.0, -4.0, 4.0))
    assert m["a_veg"] is not None and m["a_veg"] > 0.2


def test_the_datum_shift_places_the_points() -> None:
    pts = scene()
    shifted = ShellPoints(
        pts.x - 3.0 / K, pts.y, pts.z, pts.cls, pts.return_number, pts.number_of_returns
    )
    clean = tr.tree_measures(shifted, ring(ROOF), LON, LAT, (3.0, 0.0))
    off = tr.tree_measures(shifted, ring(ROOF), LON, LAT, (0.0, 0.0))
    assert clean is not None and off is not None
    assert clean["e_ground"] == 0.0 and off["e_ground"] > 0.0


def test_no_ground_class_is_no_measure() -> None:
    c = Cloud().add(grid(-5, 5, -4, 4), ROOF_Z, 1)
    assert tr.tree_measures(c.points(), ring(ROOF), LON, LAT, (0.0, 0.0)) is None


def test_the_verdict_reads_either_side_and_flags_over_the_line_only() -> None:
    m = {"e_ground": 0.10, "d_hidden": 0.20, "d_coplanar": 0.0}
    assert tr.flagged(m, "e_ground", 0.10, None) is False
    assert tr.flagged(m, "e_ground", 0.08, None) is True
    assert tr.flagged(m, "e_ground", 0.20, 0.15) is True
    assert tr.flagged(m, "e_ground", 0.20, 0.15, "d_coplanar") is False
    assert tr.flagged(None, "e_ground", 0.1, None) is None


# ------------------------------------------------------------------ planted lobes and (c)


def test_a_planted_lobe_takes_the_real_canopy_beside_the_draft() -> None:
    pts = scene(crown=(-11.0, -5.0, -4.0, 4.0))
    lobe, why = tr.planted_lobe(pts, ring(ROOF), LON, LAT, (0.0, 0.0))
    assert lobe is not None, why
    area = abs(tr._area(tr.ring_m(lobe, LON, LAT)))
    assert 80 + 10 <= area <= 80 + 6 * 8 + 8  # the roof and up to 5 m of the crown
    m = tr.tree_measures(pts, lobe, LON, LAT, (0.0, 0.0))
    assert m is not None and m["a_multi"] > 0.1


def test_no_canopy_or_no_returns_plants_nothing() -> None:
    assert tr.planted_lobe(scene(), ring(ROOF), LON, LAT, (0.0, 0.0))[0] is None
    no_multi = scene(crown=(-11.0, -5.0, -4.0, 4.0), multi=False)
    lobe, why = tr.planted_lobe(no_multi, ring(ROOF), LON, LAT, (0.0, 0.0))
    assert lobe is None and "neither" in why


def test_a_rough_patch_with_single_returns_is_not_planted_as_canopy() -> None:
    # Rough but no pulse came back twice there (a pile, a rough roof): not canopy by the returns.
    rough = scene(crown=(-11.0, -5.0, -4.0, 4.0), multi=False)
    far = scene(crown=(-18.0, -12.0, -15.0, -9.0))
    keep = far.number_of_returns > 1
    pts = ShellPoints(
        np.concatenate([rough.x, far.x[keep]]),
        np.concatenate([rough.y, far.y[keep]]),
        np.concatenate([rough.z, far.z[keep]]),
        np.concatenate([rough.cls, far.cls[keep]]),
        np.concatenate([rough.return_number, far.return_number[keep]]),
        np.concatenate([rough.number_of_returns, far.number_of_returns[keep]]),
    )
    assert tr.planted_lobe(pts, ring(ROOF), LON, LAT, (0.0, 0.0))[0] is None


def test_a_crown_far_from_the_draft_is_not_planted() -> None:
    pts = scene(crown=(-18.0, -12.0, -4.0, 4.0))  # 7 m west of the roof
    assert tr.planted_lobe(pts, ring(ROOF), LON, LAT, (0.0, 0.0))[0] is None
    near = scene(crown=(-10.0, -7.5, -4.0, 4.0))  # 2.5 m west: within reach, not touching
    assert tr.planted_lobe(near, ring(ROOF), LON, LAT, (0.0, 0.0))[0] is None


def test_redraft_drops_vegetation_and_earlier_returns_only() -> None:
    c = Cloud().add(grid(-11, -5, -4, 4), GROUND_Z + 1.5, 3)  # low vegetation, single returns
    base = scene(crown=(-11.0, -5.0, -4.0, 4.0), veg_class=True)
    extra = c.points()
    pts = ShellPoints(
        np.concatenate([base.x, extra.x]),
        np.concatenate([base.y, extra.y]),
        np.concatenate([base.z, extra.z]),
        np.concatenate([base.cls, extra.cls]),
        np.concatenate([base.return_number, extra.return_number]),
        np.concatenate([base.number_of_returns, extra.number_of_returns]),
    )
    kept = tr.without_tree_returns(pts)
    assert not np.isin(kept.cls, tr.VEG_CLASSES).any()
    assert ((kept.number_of_returns <= 1) | (kept.return_number >= kept.number_of_returns)).all()
    single = (pts.number_of_returns <= 1) & ~np.isin(pts.cls, tr.VEG_CLASSES)
    assert len(kept.x) == int(single.sum()) + int(
        (
            (pts.number_of_returns > 1)
            & (pts.return_number == pts.number_of_returns)
            & ~np.isin(pts.cls, tr.VEG_CLASSES)
        ).sum()
    )


# ------------------------------------------------------------------ judging


def row(
    split: str, reading: str, value: float, strip: float = 0.0, lobe: float | None = 0.0
) -> dict[str, Any]:
    def m(v: float) -> dict[str, Any]:
        return {k: v if k == "e_ground" else 0.0 for k in tr.MEASURES} | {"a_veg": None}

    planted: dict[str, Any] = {k: m(0.0) for k in tr.PLANTED}
    planted[cs.BREAKS[0]] = m(strip)
    planted[tr.LOBE] = None if lobe is None else m(lobe)
    return {"split": split, "reading": reading, "measures": m(value), "planted": planted}


def test_planted_mistakes_count_on_fitting_drafts_only() -> None:
    rows = {
        "a": row("development", "fits", 0.0, strip=0.5, lobe=0.5),
        "b": row("development", "unclear", 0.0, strip=0.5, lobe=0.5),
        "c": row("development", "wrong", 0.5),
        "d": row("development", "fits", 0.0, strip=0.5, lobe=None),
    }
    t = tr.tally(rows, rows, tr.Rule("e_ground", 0.1, None))
    assert t["wrong"] == ["c"] and t["fits"] == [] and t["n_fits"] == 2
    assert t["planted"][cs.BREAKS[0]] == [2, 2]
    assert t["planted"][tr.LOBE] == [1, 1]


def test_the_choice_keeps_quiet_rules_and_reads_development_only() -> None:
    rows = {f"f{i:02d}": row("development", "fits", 0.0, strip=0.3, lobe=0.3) for i in range(20)}
    rows["noisy"] = row("development", "fits", 0.07, strip=0.3)
    rows["held"] = row("held_out", "fits", 0.9)
    got = tr.choose(rows)["chosen"]
    assert got is not None
    # 1 of 21 fits flagged is under 1 in 20 only when the noisy draft is not flagged.
    assert got["line"] >= 0.07
    assert "held" not in got["dev"]["fits"]
    # Every quiet line catches the same planted mistakes: the tie goes to the higher line.
    assert got["line"] == max(tr.LINES[i] for i in range(len(tr.LINES)) if tr.LINES[i] < 0.3)


def test_the_choice_never_takes_a_noisy_line() -> None:
    rows = {f"f{i:02d}": row("development", "fits", 0.0, strip=0.05) for i in range(20)}
    rows["n1"] = row("development", "fits", 0.07, strip=0.05)
    rows["n2"] = row("development", "fits", 0.07, strip=0.05)
    got = tr.choose(rows)["chosen"]
    assert got is not None and got["line"] >= 0.07
    assert got["dev"]["fits"] == []


def test_the_held_out_houses_are_scored_once_and_refuse_changed_rows(tmp_path: Path) -> None:
    rows = {f"f{i:02d}": row("development", "fits", 0.0, strip=0.3) for i in range(5)}
    rows["h"] = row("held_out", "wrong", 0.5)
    (tmp_path / "rows.json").write_text(json.dumps(rows), encoding="utf-8")
    assert tr.choose_stage(argparse.Namespace(score=tmp_path)) == 0
    args = argparse.Namespace(score=tmp_path)
    assert tr.heldout_stage(args) == 0
    got = json.loads((tmp_path / "heldout.json").read_text(encoding="utf-8"))
    assert got["held_out"]["wrong"] == ["h"]
    assert tr.heldout_stage(args) == 2
    (tmp_path / "heldout.json").unlink()
    rows["h"]["measures"]["e_ground"] = 0.0
    (tmp_path / "rows.json").write_text(json.dumps(rows), encoding="utf-8")
    assert tr.heldout_stage(args) == 2


@pytest.mark.parametrize("first", tr.FIRST_SIDES)
def test_every_first_side_is_a_measure(first: str) -> None:
    assert first in tr.MEASURES
