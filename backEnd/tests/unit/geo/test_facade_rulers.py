"""basis.geo.facade, the rulers (EVAL_REPORT 152): a wall on a photo sized by its length, by
its height from grade to the eave, or by both. Synthetic walls of known geometry photographed
by a pinhole camera must come back under each ruler; the wall's length must come back from the
height alone; both together must need no lens; and a measured length must find the outline's
sides it agrees with, and only those."""

from __future__ import annotations

import math

import numpy as np
import pytest

from basis.errors.codes import E
from basis.geo import facade as fc

from .test_facade import DOOR, WINDOWS, H, W, photograph, true_openings_m2

TRIM_M = sum(2 * (w + h) for _, _, w, h in WINDOWS) + 2 * (DOOR[2] + DOOR[3])


def blind(camera: fc.Camera) -> fc.Camera:
    return fc.Camera(camera.width_px, camera.height_px, None)


# ------------------------------------------------------------------ the height as the ruler


@pytest.mark.parametrize("yaw", [0.0, 15.0, 35.0, -40.0, 55.0])
@pytest.mark.parametrize("pitch", [0.0, 10.0])
def test_the_height_alone_gives_the_wall_back(yaw: float, pitch: float) -> None:
    camera, wall, openings = photograph(yaw=yaw, pitch=pitch)
    got = fc.measure(camera, wall, None, openings, wall_height_m=H)
    assert got.code is None and got.ruler == "height"
    assert got.wall_length_m == pytest.approx(W, rel=1e-6)
    assert got.height_m == H
    assert got.gross_m2 == pytest.approx(W * H, rel=1e-6)
    assert got.openings_m2 == pytest.approx(true_openings_m2(), rel=1e-6)
    assert got.net_m2 == pytest.approx(W * H - true_openings_m2(), rel=1e-6)
    assert got.trim_m == pytest.approx(TRIM_M, rel=1e-6)
    assert (got.windows, got.doors) == (3, 1)
    assert got.ruler_gap_pct is None


def test_the_scale_is_the_known_height() -> None:
    camera, wall, openings = photograph()
    got = fc.measure(camera, wall, None, openings, wall_height_m=2 * H)
    assert got.wall_length_m == pytest.approx(2 * W, rel=1e-6)
    assert got.openings_m2 == pytest.approx(4 * true_openings_m2(), rel=1e-6)
    assert got.trim_m == pytest.approx(2 * TRIM_M, rel=1e-6)


def test_the_height_alone_needs_a_lens_as_the_length_alone_does() -> None:
    # Tilted and turned: the wall's own vanishing points give the focal length.
    camera, wall, _ = photograph(yaw=30.0, pitch=12.0, hfov=60.0)
    got = fc.measure(blind(camera), wall, None, wall_height_m=H)
    assert got.focal_from == "vanishing points"
    assert got.wall_length_m == pytest.approx(W, rel=1e-5)
    # Turned, not tilted: one vanishing point at infinity, so no lens can be solved.
    camera, wall, _ = photograph(yaw=30.0, pitch=0.0)
    refused = fc.measure(blind(camera), wall, None, wall_height_m=H)
    assert refused.code == E.GEO_FACADE_NO_FOCAL
    assert refused.wall_length_m is None and refused.height_m is None
    assert refused.ruler == "height"


def test_the_height_alone_keeps_the_refusals() -> None:
    camera, wall, _ = photograph(yaw=75.0, pitch=0.0, distance=14.0, hfov=90.0)
    assert fc.measure(camera, wall, None, wall_height_m=H).code == E.GEO_FACADE_OBLIQUE
    camera, wall, _ = photograph(distance=200.0)
    assert fc.measure(camera, wall, None, wall_height_m=H).code == E.GEO_FACADE_UNREADABLE
    camera, wall, _ = photograph()
    crossed = fc.Quad(wall.bl, wall.tr, wall.br, wall.tl)
    assert fc.measure(camera, crossed, None, wall_height_m=H).code == E.GEO_FACADE_UNREADABLE
    camera, wall, _ = photograph(yaw=45.0, pitch=20.0, hfov=60.0)
    wrong = fc.Camera(camera.width_px, camera.height_px, 20.0)
    assert fc.measure(wrong, wall, None, wall_height_m=H).code == E.GEO_FACADE_OBLIQUE


def test_a_hidden_wall_keeps_its_length_but_not_its_openings() -> None:
    camera, wall, openings = photograph()
    got = fc.measure(camera, wall, None, openings, wall_height_m=H, occluded_share=0.7)
    assert got.code is None
    assert got.wall_length_m == pytest.approx(W, rel=1e-6)
    assert got.openings_m2 is None and got.net_m2 is None
    assert got.refusals[0][1] == E.GEO_FACADE_OCCLUDED
    assert set(got.expected_error_pct) == {"length"}


def test_an_opening_outside_the_wall_is_left_out_under_every_ruler() -> None:
    camera, wall, openings = photograph()
    stray = fc.Opening("window", fc.Quad((5, 5), (40, 5), (40, 40), (5, 40)))
    for rulers in ((None, H), (W, H)):
        got = fc.measure(camera, wall, rulers[0], [*openings, stray], wall_height_m=rulers[1])
        assert got.left_out == ("opening 5 (window): outside the wall",)
        assert got.openings_m2 == pytest.approx(true_openings_m2(), rel=1e-6)


# ------------------------------------------------------------------ both known


@pytest.mark.parametrize("yaw", [15.0, 35.0, -40.0, 55.0])
@pytest.mark.parametrize("pitch", [6.0, 14.0])
def test_both_rulers_need_no_lens(yaw: float, pitch: float) -> None:
    camera, wall, openings = photograph(yaw=yaw, pitch=pitch, hfov=60.0)
    got = fc.measure(blind(camera), wall, W, openings, wall_height_m=H)
    assert got.code is None and got.ruler == "both"
    assert (got.wall_length_m, got.height_m) == (W, H)
    assert got.openings_m2 == pytest.approx(true_openings_m2(), rel=1e-6)
    assert got.net_m2 == pytest.approx(W * H - true_openings_m2(), rel=1e-6)
    assert got.trim_m == pytest.approx(TRIM_M, rel=1e-6)
    # The two rulers imply the lens the photo was taken with, and so the view angle.
    true_f = camera.width_px / 2 / math.tan(math.radians(60.0) / 2)
    assert got.focal_from == "the two rulers"
    assert got.focal_px == pytest.approx(true_f, rel=1e-5)
    with_lens = fc.measure(camera, wall, W, openings, wall_height_m=H)
    assert got.view_deg == pytest.approx(with_lens.view_deg, abs=1e-4)
    assert got.ruler_gap_pct is None  # no lens given: nothing to compare the rulers with


def test_both_rulers_measure_what_one_ruler_and_no_lens_refuses() -> None:
    # Turned, not tilted (verticals parallel): EVAL 109's refusal for a photo with no lens.
    camera, wall, openings = photograph(yaw=30.0, pitch=0.0)
    assert fc.measure(blind(camera), wall, W, openings).code == E.GEO_FACADE_NO_FOCAL
    got = fc.measure(blind(camera), wall, W, openings, wall_height_m=H)
    assert got.code is None
    assert got.openings_m2 == pytest.approx(true_openings_m2(), rel=1e-6)
    assert got.trim_m == pytest.approx(TRIM_M, rel=1e-6)


def test_both_rulers_square_on() -> None:
    camera, wall, openings = photograph(yaw=0.0, pitch=0.0)
    got = fc.measure(blind(camera), wall, W, openings, wall_height_m=H)
    assert got.focal_from == "square-on"
    assert got.view_deg == pytest.approx(0.0, abs=1e-6)
    assert got.openings_m2 == pytest.approx(true_openings_m2(), rel=1e-6)


def test_with_a_lens_the_photo_checks_the_two_rulers() -> None:
    camera, wall, openings = photograph(yaw=25.0, pitch=8.0)
    right = fc.measure(camera, wall, W, openings, wall_height_m=H)
    assert right.focal_from == "field of view"
    assert right.ruler_gap_pct == pytest.approx(0.0, abs=1e-6)
    # A length 10 % too long (another wall's): the photo gives that length a height 10 % over
    # the one given, and the openings follow the rulers, not the photo.
    long = fc.measure(camera, wall, 1.1 * W, openings, wall_height_m=H)
    assert long.ruler_gap_pct == pytest.approx(10.0, abs=1e-6)
    assert long.openings_m2 == pytest.approx(1.1 * true_openings_m2(), rel=1e-6)
    assert long.height_m == H and long.wall_length_m == 1.1 * W
    short = fc.measure(camera, wall, W, openings, wall_height_m=1.25 * H)
    assert short.ruler_gap_pct == pytest.approx(-20.0, abs=1e-6)


def test_both_rulers_keep_the_view_refusals() -> None:
    camera, wall, _ = photograph(yaw=75.0, pitch=4.0, distance=14.0, hfov=90.0)
    assert fc.measure(camera, wall, W, wall_height_m=H).code == E.GEO_FACADE_OBLIQUE
    no_lens = fc.measure(blind(camera), wall, W, wall_height_m=H)
    assert no_lens.focal_from == "the two rulers"
    assert no_lens.code == E.GEO_FACADE_OBLIQUE
    # A wrong lens still shows as skew and is refused, as with one ruler.
    camera, wall, _ = photograph(yaw=45.0, pitch=20.0, hfov=60.0)
    wrong = fc.Camera(camera.width_px, camera.height_px, 20.0)
    assert fc.measure(wrong, wall, W, wall_height_m=H).code == E.GEO_FACADE_OBLIQUE
    camera, wall, _ = photograph(distance=200.0)
    assert fc.measure(blind(camera), wall, W, wall_height_m=H).code == E.GEO_FACADE_UNREADABLE


def test_rulers_no_lens_can_explain_are_still_measured() -> None:
    """Corners that cannot be a rectangle of the given shape under any lens: no view angle,
    and the wall is measured on the rectangle given (nothing is solved, nothing refused)."""
    camera, wall, openings = photograph(yaw=30.0, pitch=10.0)
    got = fc.measure(blind(camera), wall, 40 * W, openings, wall_height_m=H)
    assert got.code is None and got.focal_from is None and got.view_deg is None
    assert got.wall_length_m == 40 * W
    assert got.openings_m2 == pytest.approx(40 * true_openings_m2(), rel=1e-6)


# ------------------------------------------------------------------ the focal length


def test_focal_from_rulers_recovers_the_lens() -> None:
    for hfov in (40.0, 65.0, 90.0):
        camera, wall, _ = photograph(yaw=35.0, pitch=10.0, hfov=hfov)
        gc = fc._centred(fc.square_to_quad(wall), camera)
        true_f = camera.width_px / 2 / math.tan(math.radians(hfov) / 2)
        assert fc.focal_from_rulers(gc, H / W) == pytest.approx(true_f, rel=1e-6)


def test_focal_from_rulers_is_none_where_the_view_holds_no_lens() -> None:
    camera, wall, _ = photograph(yaw=0.0, pitch=0.0)
    gc = fc._centred(fc.square_to_quad(wall), camera)
    assert fc.focal_from_rulers(gc, H / W) is None  # affine: any lens gives this picture
    camera, wall, _ = photograph(yaw=30.0, pitch=10.0)
    gc = fc._centred(fc.square_to_quad(wall), camera)
    assert fc.focal_from_rulers(gc, H / (40 * W)) is None  # no lens makes it that rectangle


# ------------------------------------------------------------------ the expected error


def test_the_expected_error_names_what_the_corners_decide() -> None:
    camera, wall, openings = photograph()
    by_length = fc.measure(camera, wall, W, openings)
    by_height = fc.measure(camera, wall, None, openings, wall_height_m=H)
    both = fc.measure(camera, wall, W, openings, wall_height_m=H)
    assert set(by_length.expected_error_pct) == {"height", "openings", "net"}
    assert set(by_height.expected_error_pct) == {"length", "openings", "net"}
    assert set(both.expected_error_pct) == {"openings", "net"}
    # One dimension less to find: both rulers leave the net face the least to the corners.
    assert both.expected_error_pct["net"] < by_length.expected_error_pct["net"]
    assert both.expected_error_pct["net"] < by_height.expected_error_pct["net"]
    assert fc.measure(camera, wall, W, wall_height_m=H).expected_error_pct == {}


def test_the_expected_error_of_the_length_matches_a_perturbation() -> None:
    camera, wall, openings = photograph(yaw=30.0, distance=16.0)
    got = fc.measure(camera, wall, None, openings, wall_height_m=H, corner_sigma_px=2.0)
    rng = np.random.default_rng(152)
    lengths = []
    for _ in range(400):
        pts = [(x + rng.normal(0, 2.0), y + rng.normal(0, 2.0)) for x, y in wall.points()]
        m = fc.measure(camera, fc.Quad(*pts), None, wall_height_m=H)
        if m.wall_length_m is not None:
            lengths.append(m.wall_length_m)
    spread = 100 * float(np.std(lengths)) / W
    assert got.expected_error_pct["length"] == pytest.approx(spread, rel=0.25)


# ------------------------------------------------------------------ the regression


def test_the_length_alone_is_what_it_was() -> None:
    """EVAL 109's path: the same numbers whether or not the new argument is named."""
    camera, wall, openings = photograph(yaw=35.0, pitch=10.0)
    old = fc.measure(camera, wall, W, openings)
    named = fc.measure(camera, wall, W, openings, wall_height_m=None)
    assert old == named
    assert old.ruler == "length" and old.ruler_gap_pct is None and old.wall_length_m == W
    assert old.height_m == pytest.approx(H, rel=1e-6)
    assert old.focal_from == "field of view"


@pytest.mark.parametrize(
    ("length", "height"),
    [(None, None), (0.0, None), (None, 0.0), (-1.0, H), (W, math.inf), (math.nan, None)],
)
def test_bad_rulers_raise(length: float | None, height: float | None) -> None:
    camera, wall, _ = photograph()
    with pytest.raises(ValueError):
        fc.measure(camera, wall, length, wall_height_m=height)


# ------------------------------------------------------------------ the outline's sides


def rectangle(long: float, short: float, turn_deg: float = 0.0) -> list[tuple[float, float]]:
    """A rectangle ``long`` east-west by ``short`` north-south, turned clockwise."""
    t = math.radians(turn_deg)
    corners = [(0.0, 0.0), (long, 0.0), (long, short), (0.0, short)]
    return [
        (x * math.cos(t) + y * math.sin(t), -x * math.sin(t) + y * math.cos(t)) for x, y in corners
    ]


def test_a_measured_length_finds_the_sides_it_agrees_with() -> None:
    walls = rectangle(12.0, 8.0)
    found = fc.matching_sides(12.3, walls)
    assert [m[0] for m in found] == ["north", "south"] or [m[0] for m in found] == [
        "south",
        "north",
    ]
    assert all(m[2] == pytest.approx(12.0) and m[3] == pytest.approx(2.5) for m in found)
    short = fc.matching_sides(7.6, walls)
    assert {m[0] for m in short} == {"east", "west"}
    assert short[0][3] == pytest.approx(-5.0)


def test_a_length_no_side_has_matches_none() -> None:
    walls = rectangle(12.0, 8.0)
    assert fc.matching_sides(10.0, walls) == []  # 17 % from one, 25 % from the other
    assert fc.matching_sides(4.0, walls) == []  # a wing, a bay: no whole side
    # At the tolerance, in; just past it, out.
    assert len(fc.matching_sides(12.0 * 1.0999, walls)) == 2
    assert fc.matching_sides(12.0 * 1.1001, walls) == []
    assert len(fc.matching_sides(10.0, walls, tolerance_pct=20.0)) == 2


def test_the_nearest_side_comes_first() -> None:
    walls = [(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (1.0, 8.0), (0.0, 7.0)]  # a cut corner
    found = fc.matching_sides(11.6, walls, tolerance_pct=50.0)
    gaps = [abs(m[3]) for m in found]
    assert gaps == sorted(gaps) and len(found) == 4


def test_a_turned_house_is_matched_along_its_own_walls() -> None:
    found = fc.matching_sides(12.0, rectangle(12.0, 8.0, turn_deg=25.0))
    assert len(found) == 2 and all(m[2] == pytest.approx(12.0, rel=1e-6) for m in found)


def test_matching_needs_an_outline_and_a_length() -> None:
    assert fc.matching_sides(12.0, []) == []
    assert fc.matching_sides(12.0, [(0.0, 0.0), (1.0, 0.0)]) == []
    for bad in (0.0, -3.0, math.inf, math.nan):
        with pytest.raises(ValueError):
            fc.matching_sides(bad, rectangle(12.0, 8.0))
