"""The free parts of :mod:`evals.outline_solar`: the UTM grid, the service's GeoTIFFs, the roof
patch under a pin, its ring, the heights off the surface model, and the best shift. No network."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, TiffImagePlugin

from basis.geo import outline as ol
from evals import outline_eval as oe
from evals import outline_solar as osol


def test_utm_central_meridian_and_known_points() -> None:
    lon, lat = osol.utm_to_lonlat(500_000.0, 0.0, 31)
    assert lon == pytest.approx(3.0, abs=1e-9)
    assert lat == pytest.approx(0.0, abs=1e-9)
    # the meridian arc to 42 degrees north is 4,651,637.0 m (x 0.9996 on the grid)
    lon, lat = osol.utm_to_lonlat(500_000.0, 4_649_776.22, 31)
    assert lat == pytest.approx(42.0, abs=1e-6)
    # a published example: 17T 630084 E 4833438 N is 43 38 33.24 N, 79 23 13.7 W (metre rounded)
    lon, lat = osol.utm_to_lonlat(630_084.0, 4_833_438.0, 17)
    assert lat == pytest.approx(43 + 38 / 60 + 33.24 / 3600, abs=1e-5)
    assert lon == pytest.approx(-(79 + 23 / 60 + 13.7 / 3600), abs=1e-5)


def test_utm_grid_metres_are_ground_metres_times_the_scale() -> None:
    """100 m east and north on the grid at the central meridian is 100 / 0.9996 m of ground."""
    lon0, lat0 = osol.utm_to_lonlat(500_000.0, 4_300_000.0, 18)
    lon1, lat1 = osol.utm_to_lonlat(500_100.0, 4_300_100.0, 18)
    north = (lat1 - lat0) * 110_996.0  # metres a degree of latitude near 38.8 north
    east = (lon1 - lon0) * 111_320.0 * math.cos(math.radians(lat0)) * 1.00087  # ellipsoid
    assert north == pytest.approx(100 / 0.9996, rel=2e-3)
    assert east == pytest.approx(100 / 0.9996, rel=2e-3)


def _geotiff(path: Path, values: np.ndarray, west: float, north: float, pixel: float) -> None:
    """A file shaped like the service's: big-endian, deflated 256-pixel tiles, a pixel-to-grid
    matrix and a UTM zone 18 north code."""
    height, width = values.shape
    is_float = values.dtype.kind == "f"
    tile = 256
    across, down = math.ceil(width / tile), math.ceil(height / tile)
    tiles = []
    for r in range(down):
        for c in range(across):
            block = np.zeros((tile, tile), dtype=">f4" if is_float else "u1")
            part = values[r * tile : (r + 1) * tile, c * tile : (c + 1) * tile]
            block[: part.shape[0], : part.shape[1]] = part
            tiles.append(zlib.compress(block.tobytes()))
    matrix = (pixel, 0, 0, west, 0, -pixel, 0, north, 0, 0, 0, 0, 0, 0, 0, 1)
    keys = (1, 1, 2, 3, 1024, 0, 1, 1, 1025, 0, 1, 1, 3072, 0, 1, 32618)
    entries = [
        (256, 4, 1, struct.pack(">I", width)),
        (257, 4, 1, struct.pack(">I", height)),
        (258, 3, 1, struct.pack(">HH", 32 if is_float else 8, 0)),
        (259, 3, 1, struct.pack(">HH", 8, 0)),
        (262, 3, 1, struct.pack(">HH", 1, 0)),
        (277, 3, 1, struct.pack(">HH", 1, 0)),
        (322, 4, 1, struct.pack(">I", tile)),
        (323, 4, 1, struct.pack(">I", tile)),
        (339, 3, 1, struct.pack(">HH", 3 if is_float else 1, 0)),
    ]
    blobs = [
        (324, 4, len(tiles), None),
        (325, 4, len(tiles), struct.pack(f">{len(tiles)}I", *(len(t) for t in tiles))),
        (34264, 12, 16, struct.pack(">16d", *matrix)),
        (34735, 3, 16, struct.pack(">16H", *keys)),
    ]
    count = len(entries) + len(blobs)
    data_at = 8 + 2 + count * 12 + 4
    body = b""
    placed = []
    for tag, kind, n, blob in blobs:
        if blob is None:  # the tile offsets: filled in once the tiles' places are known
            placed.append((tag, kind, n, data_at + len(body)))
            body += b"\0" * (4 * n)
        else:
            placed.append((tag, kind, n, data_at + len(body)))
            body += blob
    tiles_at = data_at + len(body)
    offsets = []
    for t in tiles:
        offsets.append(tiles_at)
        tiles_at += len(t)
    where = placed[0][3] - data_at
    packed = struct.pack(f">{len(tiles)}I", *offsets)
    if len(tiles) == 1:  # one value sits in the entry itself
        placed[0] = (324, 4, 1, offsets[0])
        placed[1] = (325, 4, 1, len(tiles[0]))
    else:
        body = body[:where] + packed + body[where + len(packed) :]
    out = b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", count)
    rows = [(t, k, n, v) for t, k, n, v in entries] + [
        (t, k, n, struct.pack(">I", v)) for t, k, n, v in placed
    ]
    for tag, kind, n, value in sorted(rows, key=lambda r: r[0]):
        out += struct.pack(">HHI", tag, kind, n) + value
    out += struct.pack(">I", 0) + body + b"".join(tiles)
    path.write_bytes(out)


def _house() -> tuple[np.ndarray, np.ndarray]:
    """An L-shaped roof on a 300 x 320 raster of 0.1 m pixels, a shed nearby, and a surface:
    ground at 100 m, eave 4 m up, a ridge 3 m higher along the long arm."""
    mask = np.zeros((300, 320), dtype=np.uint8)
    mask[100:200, 80:240] = 1  # 10 m north-south by 16 m east-west
    mask[200:250, 80:140] = 1  # the L's leg to the south
    mask[130:150, 140:160] = 0  # a hole (a courtyard the patch fills)
    mask[30:50, 280:300] = 1  # a shed
    dsm = np.full(mask.shape, 100.0, dtype=np.float32)
    rows = np.arange(100, 200)
    rise = 3.0 * (1 - np.abs(rows - 149.5) / 50.0)
    dsm[100:200, 80:240] = (104.0 + rise)[:, None]
    dsm[200:250, 80:140] = 104.0
    dsm[30:50, 280:300] = 102.5
    return mask, dsm


def test_reads_the_services_files_and_the_patch_under_the_pin(tmp_path: Path) -> None:
    mask, dsm = _house()
    _geotiff(tmp_path / "mask.tif", mask, 289_000.0, 4_305_000.0, 0.1)
    _geotiff(tmp_path / "dsm.tif", dsm, 289_000.0, 4_305_000.0, 0.1)
    with Image.open(tmp_path / "mask.tif") as im:
        assert isinstance(im, TiffImagePlugin.TiffImageFile)
    grid = osol.read_geotiff(tmp_path / "mask.tif")
    assert grid.values.shape == mask.shape
    assert (grid.values.astype(bool) == mask.astype(bool)).all()
    assert (grid.pixel, grid.zone, grid.is_north) == (0.1, 18, True)
    surface = osol.read_geotiff(tmp_path / "dsm.tif").values
    assert surface.dtype == np.float32
    assert float(np.abs(surface - dsm).max()) == 0.0
    lon, lat = grid.lonlat(120.5, 160.5)  # a pixel on the roof
    assert osol.pin_pixel(grid, lon, lat) == (160, 120)
    patch = osol.roof_patch(mask.astype(bool), 160, 120, 0.1)
    assert patch is not None
    assert int(patch.sum()) == 100 * 160 + 50 * 60  # the hole is filled, the shed is not in it
    # a pin on the lawn 2 m from the roof takes the roof; one 9 m from any roof takes nothing
    near = osol.roof_patch(mask.astype(bool), 160, 60, 0.1)
    assert near is not None and int(near.sum()) == int(patch.sum())
    assert osol.roof_patch(mask.astype(bool), 290, 10, 0.1) is None


def test_patch_ring_is_the_roof_in_ground_metres_north_up(tmp_path: Path) -> None:
    mask, _ = _house()
    _geotiff(tmp_path / "mask.tif", mask, 289_000.0, 4_305_000.0, 0.1)
    grid = osol.read_geotiff(tmp_path / "mask.tif")
    lon, lat = grid.lonlat(160.0, 150.0)  # the centre of the long arm
    patch = osol.roof_patch(mask.astype(bool), 160, 120, 0.1)
    assert patch is not None
    ring = osol.patch_ring(patch, grid, lon, lat, 0.0)
    # 190 m2 on the grid; the grid's scale there makes the ground about 0.03 % larger
    assert ol.signed_area(ring) == pytest.approx(190.0, rel=2e-3)
    xs = [x for x, _ in ring]
    ys = [y for _, y in ring]
    assert (min(xs), max(xs)) == pytest.approx((-8.0, 8.0), abs=0.25)
    # the leg runs SOUTH of the arm: 10 m below the arm's centre, 5 m above it at the eave.
    # Convergence at this longitude turns the grid about 1.5 degrees, hence the tolerance.
    assert (min(ys), max(ys)) == pytest.approx((-10.0, 5.0), abs=0.25)
    west_half = [y for x, y in ring if x < -2.5]
    assert min(west_half) < -9.5  # the leg is on the west


def test_heights_off_the_surface(tmp_path: Path) -> None:
    mask, dsm = _house()
    patch = osol.roof_patch(mask.astype(bool), 160, 120, 0.1)
    assert patch is not None
    got = osol.dsm_heights(dsm.astype(np.float64), patch, mask.astype(bool), 0.1)
    assert got is not None
    assert got["ground_m"] == pytest.approx(100.0)
    assert got["eave_m"] == pytest.approx(4.0, abs=0.1)
    assert got["ridge_m"] == pytest.approx(7.0, abs=0.1)
    # a surface smeared to the ground along the edge does not pull the eave down
    smeared = dsm.astype(np.float64).copy()
    inside = np.zeros_like(patch)
    inside[106:110, 80:240] = True
    smeared[inside] = 100.4
    again = osol.dsm_heights(smeared, patch, mask.astype(bool), 0.1)
    assert again is not None and again["eave_m"] == pytest.approx(4.0, abs=0.2)
    # no ground to read: nothing
    assert (
        osol.dsm_heights(dsm.astype(np.float64), np.ones_like(patch), mask.astype(bool), 0.1)
        is None
    )


def test_best_shift_finds_a_known_move() -> None:
    target = [(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (5.0, 8.0), (5.0, 11.0), (0.0, 11.0)]
    moved = oe.shifted(target, 1.3, -0.9)
    de, dn = osol.best_shift(moved, target)
    assert (de, dn) == pytest.approx((-1.3, 0.9), abs=0.051)
    assert oe.iou(oe.shifted(moved, de, dn), target) > 0.98
