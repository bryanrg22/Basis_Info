"""The street panorama reader and geometry (``evals.street_pano``, EVAL_REPORT 145), on
synthetic metadata, depth maps and panoramas whose answers are known exactly."""

from __future__ import annotations

import base64
import json
import math
import struct

import numpy as np
import pytest

from evals import street_pano as sp


def _depth_blob(planes: list[tuple[float, float, float, float]], index: np.ndarray) -> str:
    h, w = index.shape
    head = struct.pack("<BHHHB", 8, len(planes), w, h, 8)
    body = index.astype(np.uint8).tobytes() + np.asarray(planes, np.float32).tobytes()
    return base64.b64encode(head + body).decode().replace("+", "-").replace("/", "_").rstrip("=")


def _meta_json(
    *,
    heading: float = 90.0,
    tilt: float = 90.0,
    roll: float = 0.0,
    depth: str | None = None,
    date: list[int] | None = None,
) -> bytes:
    place: list[object] = [None] * 13
    place[1] = [[None, None, 39.0, -94.0], [310.5, None, 277.4], [heading, tilt, roll]]
    place[3] = [
        [
            [
                [2, "ID_A"],
                None,
                [[None, None, 39.0, -94.0], [310.5, None, 277.4], [heading, tilt, roll]],
            ],
            [
                [2, "ID_B"],
                None,
                [[None, None, 39.0, -94.0001], [310.6, None, 277.5], [91.0, 89.0, 0.2]],
            ],
        ]
    ]
    if depth is not None:
        place[5] = [[2], [[], 1, depth], [[1]], [[256, 512], 1, ""]]
    place[8] = [[1, [2019, 5], None, None, None, 2], [1, [2011, 8], None, None, None, 2]]
    root: list[object] = [None] * 8
    root[1] = [2, "ID_A"]
    root[2] = [2, 2, [8192, 16384]]
    root[3] = [None, None, [["600 Main St", "en"]]]
    root[5] = [place]
    root[6] = [3, 4, 1, None, None, None, None, date if date is not None else [2026, 9]]
    return (")]}'\n" + json.dumps([[], [root]])).encode()


def test_read_meta_reads_position_orientation_date_and_neighbours() -> None:
    m = sp.read_meta(_meta_json(heading=91.5, tilt=87.2, roll=0.8))
    assert (m.pano_id, m.width, m.height) == ("ID_A", 16384, 8192)
    assert (m.lat, m.lon, m.elevation_m, m.ellipsoid_m) == (39.0, -94.0, 310.5, 277.4)
    assert (m.heading, m.tilt, m.roll) == (91.5, 87.2, 0.8)
    assert m.date == (2026, 9)
    assert m.address == "600 Main St"
    assert [n.id for n in m.neighbours] == ["ID_A", "ID_B"]
    assert m.history_dates() == [(2019, 5), (2011, 8)]
    assert m.depth is None


def test_read_meta_refuses_an_answer_without_a_position() -> None:
    with pytest.raises(sp.MetaError):
        sp.read_meta(b')]}\'\n[[], [[null, [2, "X"]]]]')
    with pytest.raises(sp.MetaError):
        sp.read_meta(b"not json at all")


def test_read_meta_without_a_date_keeps_none() -> None:
    raw = _meta_json()
    data = json.loads(raw.decode()[5:])
    data[1][0][6] = [3, 4]
    assert sp.read_meta((")]}'\n" + json.dumps(data)).encode()).date is None


def test_depth_ground_plane_gives_the_camera_height_and_the_distances() -> None:
    # A level ground 2.0 m below the camera (the decoders' frame has z along their ray's
    # cos(theta), which points down at the bottom rows) and sky above the horizon.
    h, w = 256, 512
    index = np.zeros((h, w), np.uint8)
    index[h // 2 :, :] = 1
    blob = _depth_blob([(0, 0, 0, 0), (0.0, 0.0, 1.0, 2.0)], index)
    depth = sp.decode_depth(blob)
    assert depth.shape == (256, 512)
    assert sp.ground_plane_height(depth) == pytest.approx(2.0)
    grid = sp.depth_grid(depth)
    assert math.isinf(grid[10, 10])
    # straight down: 2 m; 45 degrees down: 2 * sqrt(2)
    assert grid[h - 1, 0] == pytest.approx(2.0, rel=1e-3)
    y45 = int(0.75 * h)  # v = 0.75 is 45 degrees below the horizon
    assert grid[y45, 100] == pytest.approx(2.0 / math.cos(math.radians(45 - 0.35)), rel=0.02)
    assert sp.depth_at(depth, 0.3, 0.999) == pytest.approx(2.0, rel=1e-3)


def test_a_written_ground_plane_is_not_a_measured_camera_height() -> None:
    index = np.zeros((256, 512), np.uint8)
    index[128:, :] = 1
    written = sp.decode_depth(_depth_blob([(0, 0, 0, 0), (0.0, 0.0, -1.0, 2.5)], index))
    assert sp.ground_plane(written) == (2.5, False)
    assert sp.ground_plane_height(written) is None
    sphere = sp.decode_depth(_depth_blob([(0, 0, 0, 0), (-0.0104, 0.0548, -0.9984, 3.0)], index))
    assert sp.ground_plane(sphere) == (3.0, False)
    fitted = sp.decode_depth(_depth_blob([(0, 0, 0, 0), (0.0005, 0.0228, -0.9997, 1.8516)], index))
    got = sp.ground_plane(fitted)
    assert got is not None and got[1] and got[0] == pytest.approx(1.8516)
    wall = sp.decode_depth(_depth_blob([(0, 0, 0, 0), (1.0, 0.0, 0.0, 5.0)], index))
    assert sp.ground_plane_height(wall) is None


@pytest.mark.parametrize(
    "blob",
    [
        "",
        base64.b64encode(struct.pack("<BHHHB", 9, 1, 4, 2, 8)).decode(),
        base64.b64encode(struct.pack("<BHHHB", 8, 2, 512, 256, 8) + b"\x00" * 10).decode(),
    ],
)
def test_decode_depth_refuses_a_header_it_does_not_know(blob: str) -> None:
    with pytest.raises(sp.MetaError):
        sp.decode_depth(blob)


def test_decode_depth_refuses_an_index_past_the_planes() -> None:
    index = np.full((256, 512), 3, np.uint8)
    with pytest.raises(sp.MetaError):
        sp.decode_depth(_depth_blob([(0, 0, 0, 0), (0, 0, 1, 2)], index))


@pytest.mark.parametrize(
    ("heading", "tilt", "roll"), [(0, 90, 0), (91.5, 87.2, 0.8), (250, 93, -2)]
)
def test_image_points_and_rays_round_trip(heading: float, tilt: float, roll: float) -> None:
    m = sp.read_meta(_meta_json(heading=heading, tilt=tilt, roll=roll))
    u = np.array([0.1, 0.37, 0.5, 0.81, 0.99])
    v = np.array([0.2, 0.45, 0.5, 0.62, 0.9])
    ray = sp.uv_to_enu(m, u, v)
    assert np.allclose(np.linalg.norm(ray, axis=-1), 1.0)
    u2, v2 = sp.enu_to_uv(m, ray)
    assert np.allclose(u2, u, atol=1e-9) and np.allclose(v2, v, atol=1e-9)


def test_a_level_panoramas_centre_looks_along_its_heading() -> None:
    m = sp.read_meta(_meta_json(heading=90.0, tilt=90.0, roll=0.0))
    ray = sp.uv_to_enu(m, 0.5, 0.5)
    assert sp.azimuth_deg(ray) == pytest.approx(90.0)
    assert sp.elevation_deg(ray) == pytest.approx(0.0, abs=1e-9)
    # a quarter turn right of centre is 180; the top quarter is 45 degrees up
    assert sp.azimuth_deg(sp.uv_to_enu(m, 0.75, 0.5)) == pytest.approx(180.0)
    assert sp.elevation_deg(sp.uv_to_enu(m, 0.5, 0.25)) == pytest.approx(45.0)


def test_tilt_lifts_what_is_ahead_and_roll_lifts_one_side() -> None:
    # tilt below 90 is a camera pitched down: a level target ahead sits above the image's
    # middle row, and the correction brings it back to the horizon.
    m = sp.read_meta(_meta_json(heading=0.0, tilt=87.0, roll=0.0))
    u, v = sp.enu_to_uv(m, np.array([0.0, 1.0, 0.0]))
    assert v < 0.5
    assert (0.5 - v) * 180 == pytest.approx(3.0, abs=1e-6)
    r = sp.read_meta(_meta_json(heading=0.0, tilt=90.0, roll=2.0))
    _, v_right = sp.enu_to_uv(r, np.array([1.0, 0.0, 0.0]))
    _, v_left = sp.enu_to_uv(r, np.array([-1.0, 0.0, 0.0]))
    assert (0.5 - v_right) * 180 == pytest.approx(-(0.5 - v_left) * 180, abs=1e-9)
    assert abs((0.5 - v_right) * 180) == pytest.approx(2.0, abs=1e-6)


def test_a_rendered_view_maps_pixels_and_points_both_ways() -> None:
    view = sp.View(heading=172.0, pitch=8.0, fov_deg=60.0, width=1600, height=1100)
    p = np.array([[3.0, -16.0, 2.5], [-2.0, -15.0, -1.4]])
    px, front = view.pixel(p)
    assert front.all()
    for (x, y), q in zip(px, p, strict=True):
        ray = view.ray(x, y)
        assert np.allclose(ray, q / np.linalg.norm(q), atol=1e-9)
    assert sp.elevation_deg(view.ray(800, 550)) == pytest.approx(8.0, abs=0.05)


def test_render_samples_the_panorama_level() -> None:
    # A panorama whose top half is white and bottom half black, level camera: a level view's
    # top half is white, its bottom half black.
    m = sp.read_meta(_meta_json(heading=0.0, tilt=90.0, roll=0.0))
    pano = np.zeros((256, 512, 3), np.uint8)
    pano[:128] = 255
    out = sp.render(m, pano, sp.View(30.0, 0.0, 60.0, 64, 48))
    assert out[:20].mean() == 255 and out[28:].mean() == 0


def test_ray_hits_ring_and_misses() -> None:
    ring = [(-5.0, 5.0), (5.0, 5.0), (5.0, 15.0), (-5.0, 15.0), (-5.0, 5.0)]
    assert sp.ray_hits_ring((0.0, 0.0), 0.0, ring) == pytest.approx(5.0)
    assert sp.ray_hits_ring((0.0, 0.0), 180.0, ring) is None
    assert sp.ray_hits_ring((0.0, 0.0), 26.0, ring) == pytest.approx(
        5.0 / math.cos(math.radians(26))
    )


def test_triangulate_two_rays() -> None:
    p = sp.triangulate((0.0, 0.0), 45.0, (10.0, 0.0), 315.0)
    assert p is not None
    assert p[0] == pytest.approx(5.0) and p[1] == pytest.approx(5.0)
    assert p[2] == pytest.approx(math.hypot(5, 5))
    assert sp.triangulate((0.0, 0.0), 0.0, (10.0, 0.0), 1.0) is None  # nearly parallel
    assert sp.triangulate((0.0, 0.0), 180.0, (10.0, 0.0), 180.0) is None


def test_local_metres() -> None:
    e, n = sp.local_m(39.0, -94.0, 39.0 + 1e-4, -94.0 + 1e-4)
    assert n == pytest.approx(11.12, abs=0.01)
    assert e == pytest.approx(11.12 * math.cos(math.radians(39.00005)), abs=0.01)
