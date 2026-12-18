"""evals.wall_photo_no_lens (EVAL_REPORT 187): every way of sizing a wall photo without its
lens, side by side. The dry run must size a square-on wall by every method and, turned 30
degrees, refuse the square-on methods and today's vanishing points while the lens and the four
corners still measure; the obliqueness sweep must find the truth on an exact view and refuse
past the bound; the tables must compare methods on the same placings only. No photo file, no
model, no lidar file."""

from __future__ import annotations

import math

import pytest

from basis.errors.codes import E
from evals import measure_facade_truth as ft
from evals import wall_photo_no_lens as wnl


def test_dry_run_square_on_every_method_measures_the_truth() -> None:
    out = wnl.dry_run()["turned 0"]
    for method, got in out.items():
        assert got["code"] is None, method
        assert got["length_m"] == pytest.approx(12.0, abs=0.01), method
        assert got["height_m"] == pytest.approx(6.0, abs=0.01), method
        assert got["openings_m2"] == pytest.approx(1.8, abs=0.01), method


def test_dry_run_turned_30_degrees_only_the_lens_and_the_four_corners_measure() -> None:
    out = wnl.dry_run()["turned 30"]
    assert out["lens"]["code"] is None and out["four_corners"]["code"] is None
    assert out["four_corners"]["openings_m2"] == pytest.approx(1.8, abs=0.01)
    assert out["vanishing"]["code"] == E.GEO_FACADE_NO_FOCAL  # level: no vertical vanishing point
    assert out["square_on"]["code"] == E.GEO_FACADE_NO_LENS_OBLIQUE
    assert out["typed_length"]["code"] == E.GEO_FACADE_NO_LENS_OBLIQUE
    assert out["square_on"]["bound_pct"] > 30


def test_main_dry_run_returns_zero(capsys) -> None:  # type: ignore[no-untyped-def]
    assert wnl.main(["--dry-run"]) == 0
    assert '"turned 30"' in capsys.readouterr().out


def test_the_pinhole_camera_puts_the_middle_of_the_wall_in_the_middle() -> None:
    project, camera = wnl.photographed(12.0, 6.0, 20.0, 5.0, 26.0)
    x, y = project(6.0, 3.0)
    assert (x, y) == pytest.approx((camera.width_px / 2, camera.height_px / 2), abs=1e-6)
    assert camera.hfov_deg is not None and 60 < camera.hfov_deg < 75


def test_the_sweep_on_one_wall() -> None:
    walls = ft.load_all()[:1]
    cells = wnl.sweep(walls, repeats=2)
    keyed = {(c.lens_35mm, c.yaw, c.pitch, c.method): c for c in cells}
    square = keyed[(26.0, 0, 0, "square_on")]
    assert square.measured == square.tries == 2
    assert square.dim_abs_pct is not None and square.dim_abs_pct < 5
    turned = keyed[(26.0, 40, 0, "square_on")]
    assert turned.measured == 0 and turned.bound_pct is not None and turned.bound_pct > 30
    four = keyed[(26.0, 40, 0, "four_corners")]
    assert four.measured == four.tries and four.dim_abs_pct == 0.0
    # refusals_only falls back to square-on only where the vanishing points refuse.
    assert keyed[(26.0, 0, 0, "refusals_only")].measured == 2


def _row(method: str, facade: str, net: float | None, refused: str | None = None) -> wnl.Row:
    return wnl.Row(
        source="engineer",
        facade=facade,
        photo="p",
        method=method,
        lens_in_file=True,
        refused=refused,
        pct={} if net is None else {"net_sf": net, "length_ft": net},
    )


def test_head_to_head_scores_only_the_placings_both_measured() -> None:
    rows = [
        _row("lens", "a", 2.0),
        _row("square_on", "a", -4.0),
        _row("lens", "b", 10.0),
        _row("square_on", "b", None, refused="BASIS-GEO-039"),
    ]
    got = wnl.head_to_head(rows, "lens", "square_on")
    assert got["placings"] == 1
    assert got["a_net_pct"] == 2.0 and got["b_net_pct"] == 4.0


def test_compare_counts_each_methods_own_measured_placings() -> None:
    rows = [
        _row(m, "a", 1.0 if m != "vanishing" else None, refused="x" if m == "vanishing" else None)
        for m in wnl.METHODS
    ]
    lines = [
        c for c in wnl.compare(rows) if c["scope"] == "all placings" and c["who"] == "engineer"
    ]
    measured = {c["method"]: c["measured"] for c in lines}
    assert measured["vanishing"] == 0 and measured["square_on"] == 1
    assert all(math.isclose(c["net_sf"], 1.0) for c in lines if c["measured"])
