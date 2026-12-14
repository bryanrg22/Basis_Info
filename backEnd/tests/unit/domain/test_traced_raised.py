"""``basis.domain.traced``: a trace on a raised plane (EVAL_REPORT 128.1 and 129.4).

The length factor by hand; a line, an area, SY and a wall face scaled by the factor (areas by
its square) against the same body without ``raised``; the expected error in percent unchanged;
the points stored exactly as traced; every refusal with its message; an original with its own
plane; the record and the formula; a body without ``raised`` stored, recorded and read exactly
as before; and the decision route's check (``MEASURE_RAISED_PLANE`` off refuses it, an
original's included; on, the body is checked by ``traced``)."""

from __future__ import annotations

import copy
import math
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.exceptions import RequestValidationError

from basis.api.routes.decisions import check_correction_values
from basis.api.schemas.reviews import CorrectionIn
from basis.domain import traced
from basis.domain.traced import MeasurementError, measure, problems, raised_factor

H, D = 4.09, 165.29  # the eave above the ground and the camera above the ground, metres
F = (D - H) / D
VIEW = {"kind": "capture", "id": "aerial-close", "width": 1280, "height": 1280}
PATH = [[-88.9, 43.8], [-88.8995, 43.8], [-88.8995, 43.8004]]
RING = [[-88.9, 43.8], [-88.8995, 43.8], [-88.8995, 43.8004], [-88.9, 43.8004]]
IMAGE = {"source": "Property capture, close aerial", "pixel_size_m": 0.05}


def line(**extra: Any) -> dict[str, Any]:
    return {
        "unit": "LF",
        "space": "lonlat",
        "shapes": [{"kind": "line", "path": copy.deepcopy(PATH)}],
        "image": dict(IMAGE),
        "view": dict(VIEW),
        **extra,
    }


def area(unit: str = "SF", **extra: Any) -> dict[str, Any]:
    return {
        "unit": unit,
        "space": "lonlat",
        "shapes": [{"kind": "area", "ring": copy.deepcopy(RING)}],
        "image": dict(IMAGE),
        "view": dict(VIEW),
        **extra,
    }


def raised(height: Any = H, camera: Any = D) -> dict[str, Any]:
    return {"height_m": height, "camera_m": camera}


def refused(value: Any) -> list[str]:
    with pytest.raises(MeasurementError) as caught:
        measure(value)
    assert caught.value.problems == problems(value)
    return caught.value.problems


# --------------------------------------------------------------------------- the factor


def test_the_factor_by_hand() -> None:
    # (165.29 - 4.09) / 165.29 = 161.2 / 165.29
    assert raised_factor(H, D) == pytest.approx(161.2 / 165.29, abs=1e-15)
    assert raised_factor(4.09, 80.0) == pytest.approx(0.948875, abs=1e-6)
    assert raised_factor(4.09, 640.0) == pytest.approx(0.99360938, abs=1e-8)
    assert raised_factor(1000, 100_000) == pytest.approx(0.99)
    assert raised_factor(1, 2) == 0.5


@pytest.mark.parametrize(
    ("height", "camera"),
    [
        (0, 100),
        (-1, 100),
        (1001, 100_000),
        (math.nan, 100),
        (math.inf, 100),
        (True, 100),
        (5, 0),
        (5, -100),
        (5, 100_001),
        (5, math.inf),
        (5, False),
        (100, 100),
        (150, 100),
        ("4", 100),
        (10**400, 100),
        (5, 10**400),
    ],
)
def test_the_factor_refuses_what_measure_refuses(height: Any, camera: Any) -> None:
    with pytest.raises(ValueError):
        raised_factor(height, camera)


# --------------------------------------------------------------------------- what it computes


def test_a_line_is_its_ground_length_times_the_factor() -> None:
    ground, plane = measure(line()), measure(line(raised=raised()))
    assert ground.length_ft is not None and plane.length_ft is not None
    assert float(plane.length_ft) == pytest.approx(float(ground.length_ft) * F, abs=0.01)
    assert float(plane.quantity) == pytest.approx(float(ground.quantity) * F, abs=0.01)
    assert plane.quantity < ground.quantity
    assert plane.expected_error_pct == ground.expected_error_pct
    assert plane.raised_factor == pytest.approx(F)
    assert plane.pixel_size_m == ground.pixel_size_m == 0.05


@pytest.mark.parametrize("unit", ["SF", "SY"])
def test_an_area_is_its_ground_area_times_the_factor_squared(unit: str) -> None:
    ground, plane = measure(area(unit)), measure(area(unit, raised=raised()))
    assert ground.area_sf is not None and plane.area_sf is not None
    assert float(plane.area_sf) == pytest.approx(float(ground.area_sf) * F * F, abs=0.01)
    assert float(plane.quantity) == pytest.approx(float(ground.quantity) * F * F, abs=0.01)
    assert plane.expected_error_pct == ground.expected_error_pct
    if unit == "SY":
        assert float(plane.quantity) == pytest.approx(float(plane.area_sf) / 9, abs=0.01)


@pytest.mark.parametrize("unit", ["SF", "SY"])
def test_a_wall_face_scales_its_traced_length_not_its_typed_height(unit: str) -> None:
    ground = measure(line(unit=unit, height_ft=9))
    plane = measure(line(unit=unit, height_ft=9, raised=raised()))
    assert ground.length_ft is not None and plane.length_ft is not None
    assert float(plane.length_ft) == pytest.approx(float(ground.length_ft) * F, abs=0.01)
    per = 9 if unit == "SY" else 1
    assert float(plane.quantity) == pytest.approx(float(plane.length_ft) * 9 / per, abs=0.01)
    assert float(plane.quantity) == pytest.approx(float(ground.quantity) * F, abs=0.01)
    assert plane.height_ft == 9


def test_without_a_pixel_size_the_error_stays_unknown() -> None:
    body = line(raised=raised())
    del body["image"]["pixel_size_m"]
    t = measure(body)
    assert t.expected_error_pct is None and t.raised_factor == pytest.approx(F)


def test_the_points_are_stored_exactly_as_traced() -> None:
    ground, plane = measure(area()), measure(area(raised=raised()))
    assert plane.stored["shapes"] == ground.stored["shapes"]
    assert plane.stored["raised"] == {"height_m": H, "camera_m": D}
    assert {k: v for k, v in plane.stored.items() if k != "raised"} == ground.stored


def test_integer_heights_are_accepted_and_stored_as_numbers() -> None:
    t = measure(line(raised=raised(4, 165)))
    assert t.stored["raised"] == {"height_m": 4.0, "camera_m": 165.0}
    assert t.raised_factor == pytest.approx(161 / 165)


# --------------------------------------------------------------------------- the record and formula


def test_the_record_adds_the_plane_and_its_factor() -> None:
    plane = measure(line(raised=raised()))
    ground = measure(line())
    record = plane.record()
    assert record["raised"] == {"height_m": H, "camera_m": D}
    assert record["raised_factor"] == round(F, 6) == 0.975256
    assert set(record) - set(ground.record()) == {"raised", "raised_factor"}
    # A record read back is a body again (the measure tool's Draft it does this with BODY_KEYS).
    body = {k: v for k, v in record.items() if k in traced.BODY_KEYS}
    assert measure(body).record() == record


def test_the_formula_says_where_the_plane_is_in_feet() -> None:
    plane = measure(line(raised=raised()))
    ground = measure(line())
    text = traced.formula(plane)
    assert ", on a plane 13.42 ft above the ground seen from 542.3 ft (lengths x 0.9753); " in text
    assert text == traced.formula(ground).replace(
        f"{ground.quantity:,} LF", f"{plane.quantity:,} LF"
    ).replace(
        "; expected error",
        ", on a plane 13.42 ft above the ground seen from 542.3 ft (lengths x 0.9753); "
        "expected error",
    )


# --------------------------------------------------------------------------- the regression


def test_a_body_without_raised_is_stored_recorded_and_read_exactly_as_before() -> None:
    for body in (line(), area(), area("SY"), line(unit="SF", height_ft=9)):
        t = measure(body)
        assert (t.raised, t.raised_factor) == (None, None)
        assert "raised" not in t.stored and "raised" not in t.record()
        assert "raised_factor" not in t.record()
        assert "plane" not in traced.formula(t)
    # A null raised is absent, as every optional key of the body is.
    assert measure(line(raised=None)).record() == measure(line()).record()


# --------------------------------------------------------------------------- refusals


def test_an_image_in_pixels_cannot_be_raised() -> None:
    body = {
        "unit": "SF",
        "space": "image",
        "shapes": [{"kind": "area", "ring": [[0, 0], [100, 0], [100, 200], [0, 200]]}],
        "scale": {"points": [[0, 0], [100, 0]], "length": 20, "unit": "ft"},
        "image": {"source": "site plan sheet C1"},
        "view": dict(VIEW),
        "raised": raised(),
    }
    assert refused(body) == [
        "measurement.raised goes with space lonlat only (a trace on a property capture's "
        "straight-down view)"
    ]


def test_a_facade_cannot_be_raised() -> None:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_traced_facade import body as facade_body

    found = refused(facade_body(raised=raised()))
    assert (
        "measurement.raised goes with space lonlat only (a trace on a property capture's "
        "straight-down view)"
    ) in found


NOT_A_CAPTURE = (
    "measurement.raised needs a view of kind capture: only a property capture's view has a "
    "known camera height (a public orthophoto or an uploaded image does not)"
)


@pytest.mark.parametrize("kind", ["public", "document"])
def test_a_public_or_document_view_cannot_be_raised(kind: str) -> None:
    assert refused(line(view={**VIEW, "kind": kind}, raised=raised())) == [NOT_A_CAPTURE]


def test_no_view_cannot_be_raised() -> None:
    body = line(raised=raised())
    del body["view"]
    assert refused(body) == [NOT_A_CAPTURE]


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ([4.09, 165.29], "measurement.raised must be an object with height_m and camera_m"),
        ("4.09", "measurement.raised must be an object with height_m and camera_m"),
        (
            {**raised(), "tilt_deg": 0},
            "measurement.raised has unknown keys: tilt_deg",
        ),
        ({"camera_m": D}, "measurement.raised.height_m must be a number, got None"),
        ({"height_m": H}, "measurement.raised.camera_m must be a number, got None"),
        (raised(0), "measurement.raised.height_m must be above 0 and at most 1000, got 0"),
        (raised(-1.5), "measurement.raised.height_m must be above 0 and at most 1000, got -1.5"),
        (
            raised(1000.5),
            "measurement.raised.height_m must be above 0 and at most 1000, got 1000.5",
        ),
        (raised(True), "measurement.raised.height_m must be a number, got True"),
        (raised("4.09"), "measurement.raised.height_m must be a number, got '4.09'"),
        (raised(math.nan), "measurement.raised.height_m must be a finite number, got nan"),
        (raised(math.inf), "measurement.raised.height_m must be a finite number, got inf"),
        (raised(camera=0), "measurement.raised.camera_m must be above 0 and at most 100000, got 0"),
        (
            raised(camera=-165),
            "measurement.raised.camera_m must be above 0 and at most 100000, got -165",
        ),
        (
            raised(camera=100_001),
            "measurement.raised.camera_m must be above 0 and at most 100000, got 100001",
        ),
        (raised(camera=False), "measurement.raised.camera_m must be a number, got False"),
        (raised(camera=-math.inf), "measurement.raised.camera_m must be a finite number, got -inf"),
        (
            raised(10, 10),
            "measurement.raised.height_m must be below camera_m (the camera looks down on the "
            "plane), got 10 m with the camera at 10 m",
        ),
        (
            raised(20, 10),
            "measurement.raised.height_m must be below camera_m (the camera looks down on the "
            "plane), got 20 m with the camera at 10 m",
        ),
        (raised(10**400, D), "measurement.raised.height_m must be a finite number, got 1"),
    ],
)
def test_each_bad_plane_is_refused_with_its_message(value: Any, message: str) -> None:
    found = refused(line(raised=value))
    assert len(found) == 1 and found[0].startswith(message), found


def test_the_caps_themselves_are_accepted() -> None:
    measure(line(raised=raised(1000, 100_000)))
    measure(line(raised=raised(1e-9, 100)))


def test_a_plane_and_its_view_problems_are_named_together() -> None:
    body = line(view={**VIEW, "kind": "public"}, raised={"height_m": 0, "camera_m": D, "x": 1})
    assert refused(body) == [
        "measurement.raised has unknown keys: x",
        NOT_A_CAPTURE,
        "measurement.raised.height_m must be above 0 and at most 1000, got 0",
    ]


# --------------------------------------------------------------------------- the original


def test_an_original_carries_its_own_plane_computed_by_the_same_rules() -> None:
    draft = line(drawn_by="model:sam3@roof-v1", verified=False, raised=raised(5.6, 165.3))
    edit = line(drawn_by="engineer", verified=True, original=draft, raised=raised())
    t = measure(edit)
    assert t.original is not None
    assert t.original.raised_factor == pytest.approx((165.3 - 5.6) / 165.3)
    assert t.original.record() == measure(draft).record()
    assert t.record()["original"]["raised_factor"] == round((165.3 - 5.6) / 165.3, 6)
    assert t.stored["original"]["raised"] == {"height_m": 5.6, "camera_m": 165.3}
    # An edit on the ground of a raised draft: only the original is scaled.
    flat = measure(line(original=draft))
    assert flat.raised is None and flat.original is not None
    assert flat.original.quantity < flat.quantity


def test_an_originals_bad_plane_is_named_under_the_original() -> None:
    draft = line(raised=raised(camera=1), view={**VIEW, "kind": "public"})
    found = refused(line(original=draft))
    assert found == [
        "measurement.original.raised needs a view of kind capture: only a property capture's "
        "view has a known camera height (a public orthophoto or an uploaded image does not)",
        "measurement.original.raised.height_m must be below camera_m (the camera looks down "
        "on the plane), got 4.09 m with the camera at 1 m",
    ]


# --------------------------------------------------------------------------- the API's check


def item(after: dict[str, Any]) -> CorrectionIn:
    return CorrectionIn(entity_type="asset", entity_id=uuid.uuid4(), after=after)


def route_errors(after: dict[str, Any], **kw: bool) -> list[dict[str, Any]]:
    with pytest.raises(RequestValidationError) as caught:
        check_correction_values([item(after)], **kw)
    return list(caught.value.errors())


OFF = (
    "raised-plane measurements are turned off on this deployment (GET /v1/capabilities "
    "raised_measure)"
)


def test_the_route_refuses_a_plane_while_the_setting_is_off() -> None:
    [found] = route_errors({"measurement": line(raised=raised())})
    assert (found["loc"], found["type"], found["msg"]) == (
        ("body", "corrections", 0, "after"),
        "correction_value",
        OFF,
    )
    # An original's plane counts too.
    [found] = route_errors({"measurement": line(original=line(raised=raised()))})
    assert found["msg"] == OFF
    # Explicitly off, and with the facade on.
    [found] = route_errors(
        {"measurement": line(raised=raised())}, raised_measure=False, facade_measure=True
    )
    assert found["msg"] == OFF


def test_the_route_accepts_a_plane_while_the_setting_is_on_and_checks_it() -> None:
    check_correction_values([item({"measurement": line(raised=raised())})], raised_measure=True)
    check_correction_values(
        [item({"measurement": line(original=line(raised=raised()))})], raised_measure=True
    )
    [found] = route_errors({"measurement": line(raised=raised(camera=1))}, raised_measure=True)
    assert found["msg"].startswith("measurement.raised.height_m must be below camera_m")


def test_the_route_is_unchanged_without_a_plane() -> None:
    check_correction_values([item({"measurement": line()})])
    check_correction_values([item({"measurement": line()})], raised_measure=False)
    check_correction_values([item({"measurement": line(raised=None)})])
    # Tracing turned off still says so first.
    [found] = route_errors({"measurement": line(raised=raised())}, traced_measurement=False)
    assert found["msg"].startswith("traced measurements are turned off")


def test_the_route_keeps_the_numbers_as_sent() -> None:
    sent = {"measurement": line(raised=raised())}
    kept = copy.deepcopy(sent)
    check_correction_values([item(sent)], raised_measure=True)
    assert sent == kept
    assert Decimal(str(sent["measurement"]["raised"]["height_m"])) == Decimal("4.09")


def test_the_factor_gives_the_corrected_readings_section_128_1_measured() -> None:
    """One roof edge (eave 4.09 m by lidar) traced on the ground scale read 5.2 % long from
    80 m and 1.1 % long from 640 m; section 128.1 recorded -0.2 % and +0.5 % once corrected."""
    assert (1.052 * raised_factor(4.09, 80.0) - 1) * 100 == pytest.approx(-0.2, abs=0.05)
    assert (1.011 * raised_factor(4.09, 640.0) - 1) * 100 == pytest.approx(0.5, abs=0.05)
