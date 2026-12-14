"""basis.geo.outline: the roof-outline candidates the outline harness compares.

Point clouds of known shape (a rectangle, an L, a rectangle turned 20 degrees, the same with
noise and at the sparse end of 3DEP, a roof round a courtyard) and degenerate input; each
candidate is checked against the true shape's area, corners and direction, and squaring is
checked to give right angles, merge short jogs and fall back where it cannot."""

from __future__ import annotations

import math

import numpy as np
import pytest

from basis.domain.traced import ring_problem
from basis.geo import lidar
from basis.geo import outline as ol

RECT = [(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (0.0, 8.0)]
L_SHAPE = [(0.0, 0.0), (12.0, 0.0), (12.0, 6.0), (6.0, 6.0), (6.0, 12.0), (0.0, 12.0)]


def fill(ring: list[tuple[float, float]], density: float, seed: int = 1) -> np.ndarray:
    """Uniform random points inside the ring at ``density`` a m2."""
    rng = np.random.default_rng(seed)
    p = np.asarray(ring)
    lo, hi = p.min(axis=0), p.max(axis=0)
    count = int((hi - lo).prod() * density * 1.5)
    q = rng.uniform(lo, hi, (count, 2))
    keep = np.array([_inside(x, y, p) for x, y in q])
    out: np.ndarray = q[keep][: int(abs(ol.signed_area(ring)) * density)]
    return out


def _inside(x: float, y: float, ring: np.ndarray) -> bool:
    hit = False
    n = len(ring)
    for k in range(n):
        (x1, y1), (x2, y2) = ring[k], ring[(k + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def turned(ring: list[tuple[float, float]], deg: float) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y in ol.rotate(np.asarray(ring), math.radians(deg))]


def angle_error_deg(theta: float, truth_deg: float) -> float:
    return abs((math.degrees(theta) - truth_deg + 45.0) % 90.0 - 45.0)


def is_simple_ccw(ring: list[tuple[float, float]]) -> bool:
    return len(ring) >= 3 and ring_problem(ring) is None and ol.signed_area(ring) > 0


# ------------------------------------------------------------------ helpers


def test_signed_area_and_ccw() -> None:
    assert ol.signed_area(RECT) == 96.0
    assert ol.signed_area(RECT[::-1]) == -96.0
    assert ol.ccw(RECT[::-1]) == RECT
    assert ol.signed_area([(0.0, 0.0), (1.0, 1.0)]) == 0.0


def test_mean_spacing() -> None:
    assert ol.mean_spacing(400, 100.0) == 0.5
    with pytest.raises(ValueError):
        ol.mean_spacing(0, 100.0)


def test_dominant_direction_of_exact_rings() -> None:
    assert angle_error_deg(ol.dominant_direction(RECT), 0.0) < 1e-9
    for deg in (2.7, 20.0, 45.0, 71.0):
        assert angle_error_deg(ol.dominant_direction(turned(L_SHAPE, deg)), deg) < 1e-6
    assert ol.dominant_direction([]) == 0.0


# ------------------------------------------------------------------ grid tracing


def test_grid_outline_at_theta_zero_is_productions_trace() -> None:
    xy = fill(RECT, 8.0)
    got = ol.cell_mask(xy, lidar.CELL_M)
    assert got is not None
    mask, west, south = got
    corners = lidar.trace_outline(mask)
    metres = [(west + i * lidar.CELL_M, south + j * lidar.CELL_M) for i, j in corners]
    assert ol.grid_outline(xy) == lidar.simplify_ring(metres, lidar.OUTLINE_TOLERANCE_M)


def test_a_rectangle_traces_to_four_corners_and_its_area() -> None:
    ring = ol.grid_outline(fill(RECT, 8.0))
    assert len(ring) == 4 and is_simple_ccw(ring)
    assert ol.signed_area(ring) == pytest.approx(96.0, rel=0.03)


def test_turned_grid_gives_a_turned_rectangle_four_corners() -> None:
    xy = fill(turned(RECT, 20.0), 8.0)
    north_up = ol.grid_outline(xy)
    along = ol.grid_outline(xy, theta=math.radians(20.0))
    assert len(along) == 4 and is_simple_ccw(along)
    assert len(north_up) > 4  # the staircase of a turned wall on a north-up grid
    assert ol.signed_area(along) == pytest.approx(96.0, rel=0.03)


def test_fine_cells_on_dense_points() -> None:
    ring = ol.grid_outline(fill(RECT, 30.0), cell=0.25)
    assert len(ring) == 4 and ol.signed_area(ring) == pytest.approx(96.0, rel=0.02)


def test_grid_outline_of_nothing_is_empty() -> None:
    assert ol.grid_outline(np.zeros((0, 2))) == []


# ------------------------------------------------------------------ alpha shapes


def test_alpha_shape_of_a_rectangle_and_an_l() -> None:
    spacing = ol.mean_spacing(1, 1 / 8.0)
    rect = ol.alpha_shape(fill(RECT, 8.0), 2 * spacing)
    assert is_simple_ccw(rect)
    # The boundary runs through the outermost points: a little inside the true edge.
    assert 0.9 * 96 < ol.signed_area(rect) < 96
    ell = ol.alpha_shape(fill(L_SHAPE, 8.0), 2 * spacing)
    assert is_simple_ccw(ell) and 0.9 * 108 < ol.signed_area(ell) < 108


def test_alpha_shape_drops_the_courtyard_and_keeps_the_outer_ring() -> None:
    outer = [(0.0, 0.0), (16.0, 0.0), (16.0, 16.0), (0.0, 16.0)]
    xy = fill(outer, 8.0)
    xy = xy[~((xy[:, 0] > 5) & (xy[:, 0] < 11) & (xy[:, 1] > 5) & (xy[:, 1] < 11))]
    ring = ol.alpha_shape(xy, 2 * ol.mean_spacing(1, 1 / 8.0))
    assert is_simple_ccw(ring)
    assert ol.signed_area(ring) > 0.9 * 256  # the outer ring's area, the hole not taken off


def test_alpha_shape_with_a_tiny_radius_or_degenerate_input() -> None:
    xy = fill(RECT, 8.0)
    assert ol.alpha_shape(xy, 0.01) == []
    assert ol.alpha_shape(np.array([[0.0, 0.0], [1.0, 0.0]]), 5.0) == []
    assert ol.alpha_shape(np.array([[0.0, 0.0], [1.0, 0.0], [2.0, 0.0]]), 5.0) == []
    assert ol.alpha_shape(np.zeros((0, 2)), 1.0) == []
    assert ol.alpha_shape(xy, 0.0) == []


def test_a_walk_through_a_pinch_point_is_cut_into_simple_loops() -> None:
    # Found on a real roof: a boundary walk begun where two parts of the shape meet passed
    # that point twice, and the ring touched itself.
    assert ol._split_at_repeats([1, 2, 3, 4, 2, 5, 6]) == [[2, 3, 4], [1, 2, 5, 6]]
    assert ol._split_at_repeats([1, 2, 3]) == [[1, 2, 3]]
    assert ol._split_at_repeats([1, 2, 3, 4, 5, 3, 6, 2, 7]) == [[3, 4, 5], [2, 3, 6], [1, 2, 7]]
    assert ol._split_at_repeats([1, 2, 1]) == []


def test_alpha_shape_of_two_blobs_is_the_larger() -> None:
    a = fill(RECT, 8.0)
    b = fill([(30.0, 0.0), (34.0, 0.0), (34.0, 4.0), (30.0, 4.0)], 8.0, seed=2)
    ring = ol.alpha_shape(np.vstack([a, b]), 1.0)
    assert max(x for x, _ in ring) <= 12.0


# ------------------------------------------------------------------ the box


def test_min_area_rectangle_of_a_turned_rectangle() -> None:
    ring = ol.min_area_rectangle(fill(turned(RECT, 33.0), 8.0))
    assert len(ring) == 4 and is_simple_ccw(ring)
    assert angle_error_deg(ol.dominant_direction(ring), 33.0) < 1.5
    assert ol.signed_area(ring) == pytest.approx(96.0, rel=0.05)


def test_min_area_rectangle_degenerate() -> None:
    assert ol.min_area_rectangle(np.array([[0.0, 0.0], [1.0, 1.0], [2.0, 2.0]])) == []
    assert ol.min_area_rectangle(np.zeros((0, 2))) == []


# ------------------------------------------------------------------ squaring


def right_angled(ring: list[tuple[float, float]]) -> bool:
    p = np.asarray(ring)
    d = np.roll(p, -1, axis=0) - p
    prev = np.roll(d, 1, axis=0)
    cos = (prev * d).sum(axis=1) / (np.hypot(*prev.T) * np.hypot(*d.T))
    return bool(np.all(np.abs(cos) < 1e-9))


def test_squaring_a_kinked_rectangle() -> None:
    # A rectangle at 2.7 degrees drawn with a kink in each long side, as a north-up trace does.
    kinked = turned([(0, 0), (6, 0.3), (12, 0), (12, 8), (6, 7.8), (0, 8)], 2.7)
    ring = ol.regularize(kinked, math.radians(2.7))
    assert len(ring) == 4 and right_angled(ring) and is_simple_ccw(ring)
    assert angle_error_deg(ol.dominant_direction(ring), 2.7) < 1e-6


def test_squaring_keeps_an_l_and_merges_a_short_jog() -> None:
    ring = ol.regularize(turned(L_SHAPE, 30.0), math.radians(30.0))
    assert len(ring) == 6 and right_angled(ring)
    assert ol.signed_area(ring) == pytest.approx(108.0, rel=1e-9)
    jog = [(0.0, 0.0), (6.0, 0.0), (6.0, 0.4), (12.0, 0.4), (12.0, 8.0), (0.0, 8.0)]
    merged = ol.regularize(jog, 0.0, min_edge=1.0)
    assert len(merged) == 4 and right_angled(merged)
    kept = ol.regularize(jog, 0.0, min_edge=0.3)
    assert len(kept) == 6


def test_squaring_a_diagonal_cut_puts_a_step_where_the_offsets_differ() -> None:
    # An L whose inner corner was cut by a diagonal (Douglas-Peucker on cells does this).
    cut = [(0.0, 0.0), (12.0, 0.0), (12.0, 6.0), (7.0, 6.0), (6.0, 7.0), (6.0, 12.0), (0.0, 12.0)]
    ring = ol.regularize(cut, 0.0)
    assert right_angled(ring) and is_simple_ccw(ring)
    assert len(ring) == 6
    assert ol.signed_area(ring) == pytest.approx(108.0, abs=1.5)


def test_a_triangle_squares_to_a_box_and_falls_back_where_it_cannot() -> None:
    tri = [(0.0, 0.0), (10.0, 0.0), (5.0, 8.0)]
    box = ol.regularize(tri, 0.0)
    assert right_angled(box) and ol.signed_area(box) == pytest.approx(40.0)
    # Both slanted sides merge into one line when no step is long enough to keep: two lines
    # make no ring, so the input comes back.
    assert ol.regularize(tri, 0.0, min_edge=100.0) == tri
    assert ol.regularize([], 0.0) == []


# ------------------------------------------------------------------ line fitting


def test_fitted_lines_on_a_turned_rectangle_and_an_l() -> None:
    spacing = ol.mean_spacing(1, 1 / 8.0)
    for shape, corners, area in ((RECT, 4, 96.0), (L_SHAPE, 6, 108.0)):
        loop = ol.alpha_shape(fill(turned(shape, 20.0), 8.0), 2 * spacing)
        ring = ol.fit_lines(loop)
        assert len(ring) == corners and is_simple_ccw(ring)
        assert ol.signed_area(ring) == pytest.approx(area, rel=0.08)
        assert angle_error_deg(ol.dominant_direction(ring), 20.0) < 2.0


def test_fitted_corners_far_off_the_boundary_are_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = ol.alpha_shape(fill(turned(RECT, 20.0), 8.0), 2 * ol.mean_spacing(1, 1 / 8.0))
    fitted = ol.fit_lines(loop)
    monkeypatch.setattr(ol, "MAX_CORNER_OFF_M", 0.0)
    guarded = ol.fit_lines(loop)
    assert guarded != fitted
    assert guarded == lidar.simplify_ring(ol.ccw(loop), lidar.OUTLINE_TOLERANCE_M)


def test_fitted_lines_degenerate() -> None:
    assert ol.fit_lines([]) == []
    assert ol.fit_lines([(0.0, 0.0), (1.0, 0.0)]) == []


# ------------------------------------------------------------------ noise, sparse points


@pytest.mark.parametrize("density", [2.0, 4.0])
def test_noisy_sparse_points_still_give_simple_rings(density: float) -> None:
    rng = np.random.default_rng(7)
    xy = fill(turned(RECT, 12.0), density) + rng.normal(0, 0.1, (int(96 * density), 2))
    spacing = ol.mean_spacing(len(xy), 96.0)
    theta = ol.dominant_direction(ol.min_area_rectangle(xy))
    assert angle_error_deg(theta, 12.0) < 3.0
    rings = {
        "grid": ol.grid_outline(xy),
        "turned": ol.grid_outline(xy, theta=theta),
        "alpha": ol.alpha_shape(xy, 2 * spacing),
        "box": ol.min_area_rectangle(xy),
        "lines": ol.fit_lines(ol.alpha_shape(xy, 2 * spacing)),
    }
    rings["square"] = ol.regularize(rings["turned"], theta)
    for name, ring in rings.items():
        assert is_simple_ccw(ring), name
        assert 0.75 * 96 < ol.signed_area(ring) < 1.25 * 96, name


def test_every_candidate_is_deterministic() -> None:
    xy = fill(turned(L_SHAPE, 8.0), 5.0)
    for _ in range(2):
        a = (
            ol.grid_outline(xy, theta=0.1),
            ol.alpha_shape(xy, 1.0),
            ol.fit_lines(ol.alpha_shape(xy, 1.0)),
        )
        b = (
            ol.grid_outline(xy, theta=0.1),
            ol.alpha_shape(xy, 1.0),
            ol.fit_lines(ol.alpha_shape(xy, 1.0)),
        )
        assert a == b
