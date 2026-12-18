"""basis.geo.facade without a lens (EVAL_REPORT 187): a wall photo whose file has no lens,
sized by one known dimension near square-on within a bound that holds for every lens up to
:data:`basis.geo.facade.NO_LENS_MAX_FOCAL_35MM`, or refused as too oblique
(``GEO_FACADE_NO_LENS_OBLIQUE``); by the four corners of a known rectangle when both dimensions
are known. Synthetic walls photographed by a pinhole camera, so the truth is exact."""

from __future__ import annotations

import math

import pytest

from basis.errors.codes import E
from basis.geo import facade as fc
from evals.wall_photo_no_lens import photographed

L_M, H_M = 12.0, 6.0
WINDOW = (3.0, 1.0, 1.2, 1.5)  # left, sill, width, height (m)


def shot(
    yaw: float, pitch: float = 0.0, lens_35mm: float = 26.0
) -> tuple[fc.Quad, list[fc.Opening], fc.Camera, fc.Camera]:
    """The wall and its window photographed: corners, openings, the camera with its lens and
    the same camera with none."""
    project, camera = photographed(L_M, H_M, yaw, pitch, lens_35mm)

    def quad(x0: float, y0: float, x1: float, y1: float) -> fc.Quad:
        return fc.Quad(project(x0, y0), project(x1, y0), project(x1, y1), project(x0, y1))

    left, sill, w, h = WINDOW
    openings = [fc.Opening("window", quad(left, sill, left + w, sill + h))]
    none = fc.Camera(camera.width_px, camera.height_px, None)
    return quad(0, 0, L_M, H_M), openings, camera, none


def test_a_level_square_on_photo_has_no_vanishing_point_and_today_refuses_it() -> None:
    """The client's north and south walls (EVAL_REPORT 186): level, nearly square-on, no lens.
    The verticals are parallel, so the focal length cannot be solved: GEO-024."""
    wall, openings, _, none = shot(yaw=3.0)
    got = fc.measure(none, wall, None, openings, wall_height_m=H_M)
    assert got.code == E.GEO_FACADE_NO_FOCAL


def test_without_a_lens_the_same_photo_is_sized_square_on_within_its_bound() -> None:
    wall, openings, _, none = shot(yaw=3.0)
    got = fc.measure(none, wall, None, openings, wall_height_m=H_M, no_lens=True)
    assert got.code is None
    assert got.focal_from == "no lens, near square-on"
    assert got.no_lens_bound_pct is not None and got.no_lens_bound_pct < 1.0
    # A pure turn: the square-on length is the true one times cos(turn).
    assert got.wall_length_m == pytest.approx(L_M * math.cos(math.radians(3.0)), rel=1e-6)
    assert got.height_m == H_M
    assert got.openings_m2 == pytest.approx(1.2 * 1.5, rel=0.01)
    # The bound is added to every expected error.
    corners_only = fc._expected(none, wall, (None, H_M), openings, 3.0, no_lens=True)
    for key, value in got.expected_error_pct.items():
        assert value == pytest.approx(corners_only[key] + got.no_lens_bound_pct)


@pytest.mark.parametrize("lens", [13.0, 26.0, 35.0, 50.0])
@pytest.mark.parametrize(("yaw", "pitch"), [(0, 0), (4, 0), (8, 0), (0, 6), (6, 4), (12, 9)])
def test_the_truth_is_inside_the_bound_for_every_lens_up_to_the_longest(
    lens: float, yaw: float, pitch: float
) -> None:
    wall, openings, _, none = shot(yaw, pitch, lens)
    got = fc.measure(none, wall, None, openings, wall_height_m=H_M, no_lens=True)
    shape = fc.no_lens_shape(none, wall, "height")
    error_pct = 100 * abs(H_M * shape.length_over_height / L_M - 1)
    assert error_pct <= shape.bound_pct + 1e-6
    if shape.bound_pct > fc.NO_LENS_TOLERANCE_PCT:
        assert got.code == E.GEO_FACADE_NO_LENS_OBLIQUE
    else:
        assert got.code is None and got.wall_length_m is not None
        assert 100 * abs(got.wall_length_m / L_M - 1) <= fc.NO_LENS_TOLERANCE_PCT


def test_a_lens_longer_than_the_bound_assumes_can_break_it() -> None:
    """The bound is stated for lenses up to 50 mm: a 200 mm photo of a turned wall shows almost
    no convergence, and its square-on length is short by more than the bound says. Recorded so
    the assumption is visible (a cropped photo is a longer lens)."""
    wall, _, _, none = shot(yaw=12.0, lens_35mm=200.0)
    shape = fc.no_lens_shape(none, wall, "height")
    error_pct = 100 * abs(H_M * shape.length_over_height / L_M - 1)
    assert error_pct > shape.bound_pct


def test_an_oblique_photo_is_refused_with_its_bound() -> None:
    wall, openings, _, none = shot(yaw=30.0)
    got = fc.measure(none, wall, None, openings, wall_height_m=H_M, no_lens=True)
    assert got.code == E.GEO_FACADE_NO_LENS_OBLIQUE
    assert got.no_lens_bound_pct is not None and got.no_lens_bound_pct > 30
    assert got.height_m is None and got.net_m2 is None
    (part, code, why) = got.refusals[0]
    assert part == "wall" and code == E.GEO_FACADE_NO_LENS_OBLIQUE
    assert "too far from square-on to size without its lens" in why
    assert "50 mm" in why


def test_a_typed_length_gives_the_height_square_on() -> None:
    wall, openings, _, none = shot(yaw=0.0, pitch=4.0)
    got = fc.measure(none, wall, L_M, openings, no_lens=True)
    assert got.code is None and got.ruler == "length"
    shape = fc.no_lens_shape(none, wall, "length")
    assert got.height_m == pytest.approx(L_M / shape.length_over_height)
    # A pure pitch: the square-on height is short by cos(pitch).
    assert got.height_m == pytest.approx(H_M * math.cos(math.radians(4.0)), rel=1e-6)
    assert 100 * abs(got.height_m / H_M - 1) <= got.no_lens_bound_pct + 1e-6


def test_four_corners_of_a_known_rectangle_need_no_lens_at_any_turn() -> None:
    for yaw in (0.0, 20.0, 45.0):
        wall, openings, _, none = shot(yaw, 7.0)
        got = fc.measure(none, wall, L_M, openings, wall_height_m=H_M, no_lens=True)
        assert got.code is None and got.ruler == "both"
        assert got.no_lens_bound_pct is None  # nothing assumed
        assert got.openings[0].width_m == pytest.approx(1.2, rel=1e-6)
        assert got.openings[0].height_m == pytest.approx(1.5, rel=1e-6)


def test_no_lens_changes_nothing_where_a_lens_is_given() -> None:
    wall, openings, lens, _ = shot(yaw=25.0, pitch=5.0)
    a = fc.measure(lens, wall, None, openings, wall_height_m=H_M)
    b = fc.measure(lens, wall, None, openings, wall_height_m=H_M, no_lens=True)
    assert a == b


def test_no_lens_changes_nothing_with_both_rulers() -> None:
    wall, openings, _, none = shot(yaw=25.0, pitch=5.0)
    a = fc.measure(none, wall, L_M, openings, wall_height_m=H_M)
    b = fc.measure(none, wall, L_M, openings, wall_height_m=H_M, no_lens=True)
    assert a == b


def test_off_by_default_the_path_is_unchanged() -> None:
    """Regression: without ``no_lens`` every outcome is what it was (the vanishing points)."""
    for yaw, pitch in ((3.0, 0.0), (25.0, 8.0)):
        wall, openings, _, none = shot(yaw, pitch)
        got = fc.measure(none, wall, None, openings, wall_height_m=H_M)
        assert got.no_lens_bound_pct is None
        assert got.focal_from != "no lens, near square-on"


def test_a_sliver_is_still_unreadable_before_any_lens_question() -> None:
    """The client's west wall (EVAL_REPORT 186): under 120 px wide is GEO-023, lens or not."""
    wall = fc.Quad((494, 440), (604, 428), (604, 235), (494, 200))
    got = fc.measure(fc.Camera(800, 600), wall, None, wall_height_m=3.2, no_lens=True)
    assert got.code == E.GEO_FACADE_UNREADABLE


def test_corners_that_are_not_a_quadrilateral_are_unreadable() -> None:
    wall = fc.Quad((100, 500), (600, 500), (100, 100), (600, 100))  # crossed
    got = fc.measure(fc.Camera(800, 600), wall, None, wall_height_m=3.2, no_lens=True)
    assert got.code == E.GEO_FACADE_UNREADABLE


def test_the_longest_lens_in_pixels_is_on_the_frame_diagonal() -> None:
    # A 36 x 24 proportioned frame of 3600 x 2400 px: 50 mm is 5000 px.
    assert fc.max_focal_px(fc.Camera(3600, 2400)) == pytest.approx(5000.0)
    # Orientation does not matter (the diagonal).
    assert fc.max_focal_px(fc.Camera(2400, 3600)) == pytest.approx(5000.0)


def test_the_shape_is_the_lens_methods_under_the_true_lens() -> None:
    """At the photo's own focal length the no-lens shape is the lens method's exactly (the same
    equation), which is why the bound brackets the truth."""
    wall, _, lens, none = shot(yaw=20.0, pitch=6.0)
    focal = lens.width_px / 2 / math.tan(math.radians(lens.hfov_deg or 0) / 2)
    gc = fc._centred(fc.square_to_quad(wall), none)
    assert H_M * fc.shape_at_focal(gc, focal) == pytest.approx(L_M, rel=1e-6)
