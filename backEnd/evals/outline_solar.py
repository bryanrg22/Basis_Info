"""``python -m evals.outline_solar``: Google's Solar API as a source of a house's roof outline,
roof area, pitch and heights, on the same houses as :mod:`evals.outline_eval`.

Two calls a house, both **paid** above a free monthly allowance (list prices of 2026-12-10:
``buildingInsights:findClosest`` $0.01, 10,000 a month free; ``dataLayers:get`` $0.075, 1,000 a
month free). ``fetch`` makes them once and stores what came back under ``--store`` (never in the
repository); ``score`` is free and can be repeated. The service's terms allow its content to be
kept 30 days.

What is read from the service:

* ``buildingInsights``: every roof segment's pitch, azimuth, sloped area and ground area, the
  whole roof's and the building's totals, the imagery's quality tier and date. No outline (a
  bounding box only).
* ``dataLayers`` (``IMAGERY_LAYERS``, 0.1 m pixels): the **mask** (one bit a pixel: rooftop or
  not) and the **DSM** (surface height in metres), as GeoTIFFs on the UTM grid.

The candidates, each a ring in the harness's ground metres (east, north of the pin):

``solar-mask``
    The mask's patch under the pin (the nearest within :data:`REACH_M` when the pin is on a
    gap), holes filled, traced and simplified exactly as production simplifies its own cells.
``solar-mask-fine``
    The same at a 0.2 m tolerance (the mask's pixels are a fifth of the lidar cells).
``solar-mask+square``
    ``solar-mask-fine`` with its edges put on the building's two directions.
``solar-lines``
    Straight lines fitted to the raw trace (:func:`basis.geo.outline.fit_lines`).
``today-on-solar`` and ``alpha-on-solar``
    The lidar outline (today's; the alpha shape at 1.5 spacings) moved, not reshaped, to where
    it overlaps the mask best: the lidar's shape at the picture's position.

On the measured houses (drawings, quantities only): the mask's ring with the lidar's heights
(``solar-mask``, through :func:`evals.outline_eval.downstream`), and the service alone
(``solar-alone``): eave and ridge read off the DSM (:func:`dsm_heights`), so the houses the
lidar does not cover can be drafted.

Usage (from ``backEnd/``)::

    uv run python -m evals.outline_solar fetch --store "$BASIS_EVAL_DATA_DIR/site_truth/solar" \\
        --max-calls 90
    uv run python -m evals.outline_solar score --store ... --out "$BASIS_EVAL_DATA_DIR/..."
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image
from scipy import ndimage

from basis.geo import lidar, shell
from basis.geo import outline as ol
from basis.geo.geometry import to_mercator
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import site_truth as st
from evals.outline_points import house_outline, interior_point

COMPONENT: Final = "outline_solar"
VERSION: Final = "v1"
SOLAR: Final = "https://solar.googleapis.com/v1"
PRICE_USD: Final = {"insights": 0.01, "layers": 0.075}  # list price a call, before the allowance
RADIUS_M: Final = 40.0
PIXEL_M: Final = 0.1
REACH_M: Final = 5.0
FINE_TOLERANCE_M: Final = 0.2
MIN_WALL_M: Final = 2.0
KEY_ENV: Final = "GOOGLE_SOLAR_API_KEY"

Array = NDArray[np.float64]
Ring = list[tuple[float, float]]


# ------------------------------------------------------------------ the UTM grid

_A: Final = 6378137.0
_F: Final = 1 / 298.257223563
_K0: Final = 0.9996


def utm_to_lonlat(
    easting: float, northing: float, zone: int, north: bool = True
) -> tuple[float, float]:
    """Longitude and latitude (WGS84 degrees) of a point of the UTM grid, by the Krueger series
    to the third order of the third flattening (Karney 2011, equations 35 and 36; a millimetre
    inside a zone)."""
    n = _F / (2 - _F)
    a_bar = _A / (1 + n) * (1 + n * n / 4 + n**4 / 64)
    b1 = n / 2 - 2 * n * n / 3 + 37 * n**3 / 96
    b2 = n * n / 48 + n**3 / 15
    b3 = 17 * n**3 / 480
    xi = (northing - (0.0 if north else 10_000_000.0)) / (_K0 * a_bar)
    eta = (easting - 500_000.0) / (_K0 * a_bar)
    xi_p, eta_p = xi, eta
    for j, b in ((1, b1), (2, b2), (3, b3)):
        xi_p -= b * math.sin(2 * j * xi) * math.cosh(2 * j * eta)
        eta_p -= b * math.cos(2 * j * xi) * math.sinh(2 * j * eta)
    chi = math.asin(math.sin(xi_p) / math.cosh(eta_p))
    e2 = _F * (2 - _F)
    # the conformal latitude back to the geodetic one, by iteration
    lat = chi
    e = math.sqrt(e2)
    for _ in range(8):
        lat = (
            2
            * math.atan(
                math.tan(math.pi / 4 + chi / 2)
                * ((1 + e * math.sin(lat)) / (1 - e * math.sin(lat))) ** (e / 2)
            )
            - math.pi / 2
        )
    lon0 = math.radians(zone * 6 - 183)
    lon = lon0 + math.atan2(math.sinh(eta_p), math.cos(xi_p))
    return math.degrees(lon), math.degrees(lat)


# ------------------------------------------------------------------ the service's GeoTIFFs


class Grid:
    """A north-up raster of the service: ``values[row, col]``, row 0 the northernmost; the
    outer corner of pixel (0, 0) at (``west``, ``north``) on UTM ``zone``."""

    def __init__(
        self,
        values: NDArray[Any],
        west: float,
        north: float,
        pixel: float,
        zone: int,
        is_north: bool,
    ) -> None:
        self.values = values
        self.west = west
        self.north = north
        self.pixel = pixel
        self.zone = zone
        self.is_north = is_north

    def lonlat(self, col: float, row: float) -> tuple[float, float]:
        """Of a pixel corner (fractions allowed)."""
        return utm_to_lonlat(
            self.west + col * self.pixel, self.north - row * self.pixel, self.zone, self.is_north
        )


def read_geotiff(path: Path) -> Grid:
    """One band of a GeoTIFF with a pixel-to-grid matrix (or a tiepoint and a pixel scale) and
    the projected EPSG code of a
    WGS84 UTM zone (326xx north, 327xx south): what the service returns."""
    with Image.open(path) as im:
        tags = im.tag_v2  # type: ignore[attr-defined]
        scale = tags.get(33550)
        tie = tags.get(33922)
        matrix = tags.get(34264)
        keys = tags.get(34735)
        if keys is None or (matrix is None and (scale is None or tie is None)):
            raise ValueError(f"{path.name}: not a georeferenced TIFF")
        epsg = None
        for k in range(4, len(keys), 4):
            if keys[k] == 3072:
                epsg = int(keys[k + 3])
        if epsg is None or epsg // 100 not in (326, 327):
            raise ValueError(f"{path.name}: projection {epsg} is not a WGS84 UTM zone")
        width, height = int(tags[256]), int(tags[257])
        bits, fmt = int(tags[258][0]), int(tags.get(339, (1,))[0])
        tiled = (tags.get(322), tags.get(323), tags.get(324), tags.get(325))
        compression = int(tags.get(259, 1))
        plain = np.asarray(im) if bits == 8 else None
    values: NDArray[Any]
    if plain is not None:
        values = plain[..., 0] if plain.ndim == 3 else plain
    else:  # 32-bit floats: read here, in the file's own byte order (the image library does not)
        tw, th, offsets, counts = tiled
        if bits != 32 or fmt != 3 or tw is None or compression not in (8, 32946):
            raise ValueError(f"{path.name}: only deflated 32-bit float tiles are read")
        raw = path.read_bytes()
        dtype = np.dtype(">f4" if raw[:2] == b"MM" else "<f4")
        values = np.empty((height, width), dtype=np.float32)
        across = math.ceil(width / tw)
        for k, (offset, count) in enumerate(zip(offsets, counts, strict=True)):
            tile = np.frombuffer(zlib.decompress(raw[offset : offset + count]), dtype=dtype)
            r, c = (k // across) * th, (k % across) * tw
            block = tile.reshape(th, tw)[: height - r, : width - c]
            values[r : r + block.shape[0], c : c + block.shape[1]] = block
    if matrix is not None:  # the 4 x 4 pixel-to-grid matrix (what the service writes)
        if matrix[1] or matrix[4] or abs(matrix[0] + matrix[5]) > 1e-9:
            raise ValueError(f"{path.name}: the raster is turned or its pixels are not square")
        west, north, pixel = float(matrix[3]), float(matrix[7]), float(matrix[0])
    else:
        pixel = float(scale[0])
        west = float(tie[3]) - float(tie[0]) * pixel
        north = float(tie[4]) + float(tie[1]) * float(scale[1])
    return Grid(values, west, north, pixel, epsg % 100, epsg // 100 == 326)


def pin_pixel(grid: Grid, lon: float, lat: float) -> tuple[int, int]:
    """The (row, col) of the pixel holding a point, by bisection on the grid's own mapping
    (the grid is small, the mapping smooth)."""
    rows, cols = grid.values.shape
    best = (0, 0)
    best_d = math.inf
    k = math.cos(math.radians(lat))
    # two passes: a coarse lattice, then every pixel around the best coarse one
    for step, span in ((20, None), (1, 22)):
        r0, r1, c0, c1 = 0, rows, 0, cols
        if span is not None:
            r0, r1 = max(0, best[0] - span), min(rows, best[0] + span)
            c0, c1 = max(0, best[1] - span), min(cols, best[1] + span)
        for r in range(r0, r1, step):
            for c in range(c0, c1, step):
                lo, la = grid.lonlat(c + 0.5, r + 0.5)
                d = math.hypot((lo - lon) * k, la - lat)
                if d < best_d:
                    best_d, best = d, (r, c)
    return best


def roof_patch(
    mask: NDArray[np.bool_], row: int, col: int, pixel: float
) -> NDArray[np.bool_] | None:
    """The mask's connected patch under a pixel, holes filled; the nearest patch within
    :data:`REACH_M` when the pixel itself is not roof; None when there is none."""
    labels, count = ndimage.label(mask)
    if count == 0:
        return None
    label = int(labels[row, col])
    if label == 0:
        distance, nearest = ndimage.distance_transform_edt(labels == 0, return_indices=True)
        if float(distance[row, col]) * pixel > REACH_M:
            return None
        label = int(labels[nearest[0][row, col], nearest[1][row, col]])
    filled: NDArray[np.bool_] = ndimage.binary_fill_holes(labels == label)
    return filled


def patch_ring(
    patch: NDArray[np.bool_], grid: Grid, lon: float, lat: float, tolerance: float | None
) -> Ring:
    """The patch's outline in the harness's ground metres east and north of (lon, lat):
    traced as production traces its cells (indexed east then north there, so the patch is
    flipped and transposed),
    every corner taken through the grid to a longitude and latitude."""
    rows = patch.shape[0]
    traced = ol.trace_cells(patch[::-1].T, west=0.0, south=0.0, cell=1.0, tolerance=tolerance)
    if len(traced) < 3:
        return []
    lonlat = [grid.lonlat(x, rows - y) for x, y in traced]
    return oe.local_ring(lonlat, lon, lat)


def dsm_heights(
    dsm: NDArray[np.float64], patch: NDArray[np.bool_], mask: NDArray[np.bool_], pixel: float
) -> dict[str, float] | None:
    """Ground, eave and ridge off the service's surface model: the ground the 10th percentile
    of the surface 2 to 8 m outside the patch where the mask shows no roof; the eave the 10th
    percentile of the surface 0.5 to 1.5 m inside the patch's edge, pixels under 2 m left
    out; the ridge the 99th
    percentile on the patch. Heights above that ground, in metres."""
    inside = ndimage.distance_transform_edt(patch) * pixel
    outside = ndimage.distance_transform_edt(~patch) * pixel
    valid = np.isfinite(dsm) & (dsm > -1000)
    ground_zone = (outside >= 2.0) & (outside <= 8.0) & ~mask & valid
    edge_zone = (inside > 0.5) & (inside <= 1.5) & valid
    roof_zone = patch & valid
    if ground_zone.sum() < 50 or edge_zone.sum() < 20:
        return None
    ground = float(np.percentile(dsm[ground_zone], 10))
    edge = dsm[edge_zone]
    edge = edge[edge > ground + MIN_WALL_M]  # the model smears a roof's edge down to the ground
    if edge.size < 20:
        return None
    return {
        "ground_m": ground,
        "eave_m": float(np.percentile(edge, 10)) - ground,
        "ridge_m": float(np.percentile(dsm[roof_zone], 99)) - ground,
    }


# ------------------------------------------------------------------ the houses


def houses(
    fairfax_truth: Path, fairfax_points: Path, habs_truth: Path
) -> list[tuple[str, str, float, float]]:
    """(set, id, lon, lat) of every house asked about: the pin :mod:`evals.outline_eval` uses
    (a point inside the county's outline; the drawings' own location)."""
    out: list[tuple[str, str, float, float]] = []
    for parcel in st.load_all(fairfax_truth):
        sub = fairfax_points / parcel.id
        found = house_outline(parcel, sub) if (sub / "points.npz").is_file() else None
        if found is not None:
            lon, lat = interior_point(found[1])
            out.append(("fairfax", parcel.id, lon, lat))
    for house in mt.load_all(habs_truth):
        out.append(("habs", house.id, house.location.lon, house.location.lat))
    return out


# ------------------------------------------------------------------ fetch (paid)


def _get(url: str, timeout: float = 90.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 (fixed https host)
        data: bytes = response.read()
    return data


def _call(job: tuple[str, str, float, float, str, Path], key: str) -> dict[str, Any]:
    """One paid call and its files; the row for the ledger."""
    group, hid, lon, lat, kind, target = job
    query: dict[str, Any] = {
        "location.latitude": f"{lat:.7f}",
        "location.longitude": f"{lon:.7f}",
        "requiredQuality": "BASE",
        "key": key,
    }
    if kind == "insights":
        url = f"{SOLAR}/buildingInsights:findClosest?" + urllib.parse.urlencode(query)
    else:
        query.update(radiusMeters=RADIUS_M, view="IMAGERY_LAYERS", pixelSizeMeters=PIXEL_M)
        url = f"{SOLAR}/dataLayers:get?" + urllib.parse.urlencode(query)
    t0 = time.monotonic()
    status = "ok"
    try:
        body = json.loads(_get(url))
    except urllib.error.HTTPError as exc:
        status = f"http {exc.code}"
        body = {"error": exc.read().decode("utf-8", "replace").replace(key, "<key>")[:600]}
    except (OSError, TimeoutError, http.client.HTTPException) as exc:
        status = f"no answer: {type(exc).__name__}"
        body = {"error": status}
    answered = time.monotonic() - t0
    if kind == "layers" and status == "ok":
        # the links live an hour and the files are slow to come: three tries each, and a file
        # that never came is said so in the stored answer (the next fetch asks again)
        for name in ("mask", "dsm"):
            link = body.get(f"{name}Url")
            for attempt in range(3):
                if not link:
                    break
                try:
                    (target.parent / f"{name}.tif").write_bytes(_get(f"{link}&key={key}", 300.0))
                    break
                except (OSError, TimeoutError, http.client.HTTPException) as exc:
                    if attempt == 2:
                        status = f"{name} file: {type(exc).__name__}"
        body = {k: v for k, v in body.items() if not k.endswith("Url")}
    # an answer is kept (a refusal too: "no building here" is a result); no answer is not
    if status == "ok" or (kind == "insights" and status.startswith("http")):
        target.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
    return {
        "house": hid,
        "set": group,
        "call": kind,
        "status": status,
        "seconds_to_answer": round(answered, 2),
        "seconds": round(time.monotonic() - t0, 2),
        "list_price_usd": PRICE_USD[kind],
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def fetch(args: argparse.Namespace) -> int:
    key = os.environ.get(KEY_ENV, "")
    if not key:
        print(f"error: {KEY_ENV} is not set", file=sys.stderr)
        return 2
    layers_for = set(args.layers_for.split(",")) if args.layers_for else None
    skip = set(args.skip.split(",")) if args.skip else set()
    args.store.mkdir(parents=True, exist_ok=True)
    jobs: list[tuple[str, str, float, float, str, Path]] = []
    for group, hid, lon, lat in houses(args.fairfax_truth, args.fairfax, args.habs_truth):
        if hid in skip:
            continue
        sub = args.store / hid
        sub.mkdir(exist_ok=True)
        kinds = ["insights"]
        if group == "fairfax" or layers_for is None or hid in layers_for:
            kinds.append("layers")
        jobs += [
            (group, hid, lon, lat, kind, sub / f"{kind}.json")
            for kind in kinds
            if not (sub / f"{kind}.json").is_file()
        ]
    stopped = len(jobs) > args.max_calls
    jobs = jobs[: args.max_calls]
    ledger = args.store / "calls.jsonl"
    lock = threading.Lock()

    def one(job: tuple[str, str, float, float, str, Path]) -> dict[str, Any]:
        row = _call(job, key)
        with lock, ledger.open("a", encoding="utf-8") as fh:  # written as each call ends
            fh.write(json.dumps(row) + "\n")
        return row

    with ThreadPoolExecutor(max_workers=4) as pool:
        for row in pool.map(one, jobs):
            print(f"{row['house']} {row['call']} {row['status']} {row['seconds']:.1f}s")
    spent = sum(PRICE_USD[j[4]] for j in jobs)
    print(f"calls {len(jobs)}, list price ${spent:.2f} before the free monthly allowance")
    if stopped:
        print(f"stopped at --max-calls {args.max_calls}", file=sys.stderr)
    return 1 if stopped else 0


# ------------------------------------------------------------------ score (free)


def best_shift(
    ring: Ring, target: Ring, reach: float = 3.0, step: float = 0.1
) -> tuple[float, float]:
    """The translation (east, north) of ``ring`` that overlaps ``target`` best: the centroids'
    difference, then a search of ``reach`` metres around it on ``step`` (coarse first)."""
    cr, ct = oe.centroid(ring), oe.centroid(target)
    base = (ct[0] - cr[0], ct[1] - cr[1])
    best = base
    best_iou = oe.iou(oe.shifted(ring, *base), target)
    for span, st_ in ((reach, 0.5), (0.5, step)):
        centre = best
        k = round(span / st_)
        for i in range(-k, k + 1):
            for j in range(-k, k + 1):
                cand = (centre[0] + i * st_, centre[1] + j * st_)
                v = oe.iou(oe.shifted(ring, *cand), target)
                if v > best_iou:
                    best_iou, best = v, cand
    return best


def solar_rings(sub: Path, lon: float, lat: float) -> tuple[dict[str, Ring], dict[str, Any]]:
    """Every mask candidate of one house and what the service said about it."""
    info: dict[str, Any] = {}
    rings: dict[str, Ring] = {}
    ins = sub / "insights.json"
    if ins.is_file():
        d = json.loads(ins.read_text(encoding="utf-8"))
        if "solarPotential" in d:
            sp = d["solarPotential"]
            segs = sp.get("roofSegmentStats", [])
            area = sum(s["stats"]["areaMeters2"] for s in segs)
            info.update(
                quality=d.get("imageryQuality"),
                imagery_date=d.get("imageryDate"),
                whole_roof_m2=sp["wholeRoofStats"]["areaMeters2"],
                whole_roof_ground_m2=sp["wholeRoofStats"]["groundAreaMeters2"],
                building_m2=sp["buildingStats"]["areaMeters2"],
                building_ground_m2=sp["buildingStats"]["groundAreaMeters2"],
                segments=len(segs),
                pitch_deg=(
                    sum(s["pitchDegrees"] * s["stats"]["areaMeters2"] for s in segs) / area
                    if area
                    else None
                ),
            )
        else:
            info["insights_error"] = str(d.get("error", ""))[:200]
    if not (sub / "mask.tif").is_file() or not (sub / "dsm.tif").is_file():
        return rings, info
    grid = read_geotiff(sub / "mask.tif")
    mask = grid.values.astype(bool)
    row, col = pin_pixel(grid, lon, lat)
    patch = roof_patch(mask, row, col, grid.pixel)
    layers = sub / "layers.json"
    if layers.is_file():
        info["layers_quality"] = json.loads(layers.read_text(encoding="utf-8")).get(
            "imageryQuality"
        )
    if patch is None:
        info["mask"] = "no roof within reach of the pin"
        return rings, info
    info["mask_m2"] = float(patch.sum()) * grid.pixel**2
    cells = lidar.OUTLINE_TOLERANCE_M / grid.pixel
    rings["solar-mask"] = patch_ring(patch, grid, lon, lat, cells)
    fine = patch_ring(patch, grid, lon, lat, FINE_TOLERANCE_M / grid.pixel)
    rings["solar-mask-fine"] = fine
    raw = patch_ring(patch, grid, lon, lat, 0.0)
    if len(raw) >= 3:
        lines = ol.fit_lines(raw)
        rings["solar-lines"] = lines
        if len(lines) >= 3 and len(fine) >= 3:
            rings["solar-mask+square"] = ol.regularize(fine, ol.dominant_direction(lines))
    if (sub / "dsm.tif").is_file():
        dsm = read_geotiff(sub / "dsm.tif").values.astype(np.float64)
        if dsm.shape == patch.shape:
            got = dsm_heights(dsm, patch, mask, grid.pixel)
            if got is not None:
                info.update(got)
    return rings, info


SOLAR_IDS: Final = ("solar-mask", "solar-mask-fine", "solar-mask+square", "solar-lines")
COMBO_IDS: Final = ("today-on-solar", "alpha-on-solar")
LIDAR_IDS: Final = ("grid-0.5", "alpha-1.5L")


def _row(
    name: str, scores: Sequence[Mapping[str, float]], base: Sequence[Mapping[str, float]]
) -> dict[str, Any]:
    ious = [s["iou"] for s in scores]
    worst = min(range(len(ious)), key=ious.__getitem__)
    return {
        "candidate": name,
        "n": len(scores),
        "iou_mean": statistics.fmean(ious),
        "iou_median": statistics.median(ious),
        "iou_worst": ious[worst],
        "dist_mean_m": statistics.fmean(s["dist_mean_m"] for s in scores),
        "dist_p95_m": statistics.fmean(s["dist_p95_m"] for s in scores),
        "area_signed_pct": statistics.fmean(s["area_pct"] for s in scores),
        "area_abs_pct": statistics.fmean(abs(s["area_pct"]) for s in scores),
        "perimeter_abs_pct": statistics.fmean(abs(s["perimeter_pct"]) for s in scores),
        "corner_ratio": statistics.fmean(s["corner_ratio"] for s in scores),
        "centroid_east_m": statistics.median(s["centroid_east_m"] for s in scores),
        "centroid_north_m": statistics.median(s["centroid_north_m"] for s in scores),
        "iou_vs_today": oe.paired([b["iou"] for b in base], ious),  # candidate less today
        "dist_vs_today": oe.paired(
            [b["dist_mean_m"] for b in base], [x["dist_mean_m"] for x in scores]
        ),
    }


def render(rows: Sequence[Mapping[str, Any]], title: str) -> str:
    out = [
        f"## {title}\n",
        "| Candidate | n | IoU mean / median / worst | Boundary dist mean / p95 (m) | Area signed "
        "/ "
        "abs % | Perimeter abs % | Corners ratio | Centroid E / N median (m) | IoU diff vs today "
        "(95 %) | Dist diff vs today (m) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        pi, pd = r["iou_vs_today"], r["dist_vs_today"]
        out.append(
            f"| {r['candidate']} | {r['n']} | {r['iou_mean']:.3f} / {r['iou_median']:.3f} / "
            f"{r['iou_worst']:.3f} | {r['dist_mean_m']:.2f} / {r['dist_p95_m']:.2f} | "
            f"{r['area_signed_pct']:+.1f} / {r['area_abs_pct']:.1f} | "
            f"{r['perimeter_abs_pct']:.1f} | "
            f"{r['corner_ratio']:.2f} | {r['centroid_east_m']:+.2f} / "
            f"{r['centroid_north_m']:+.2f} | "
            f"{pi['mean']:+.3f} (+-{pi['ci95']:.3f}) | {pd['mean']:+.3f} (+-{pd['ci95']:.3f}) |"
        )
    return "\n".join(out) + "\n"


def score(args: argparse.Namespace) -> int:
    run = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    try:
        text = "# Google Solar as a roof outline and heights source\n\n"
        result: dict[str, Any] = {}
        pins = {
            hid: (lon, lat)
            for _, hid, lon, lat in houses(args.fairfax_truth, args.fairfax, args.habs_truth)
        }
        cases, _left = oe.fairfax_cases(args.fairfax, args.fairfax_truth)
        per: list[dict[str, Any]] = []
        for c in cases:
            lon, lat = pins[c.id]
            rings, info = solar_rings(args.store / c.id, lon, lat)
            entry: dict[str, Any] = {"id": c.id, "info": info, "scores": {}}
            for cid, ring in rings.items():
                if len(ring) >= 3:
                    entry["scores"][cid] = oe.shape_metrics(ring, c.truth)
            target = rings.get("solar-mask-fine", [])
            if len(target) >= 3:
                for cid, src in (("today-on-solar", "grid-0.5"), ("alpha-on-solar", "alpha-1.5L")):
                    ring = c.rings[src][0]
                    if len(ring) >= 3:
                        de, dn = best_shift(ring, target)
                        entry["scores"][cid] = oe.shape_metrics(oe.shifted(ring, de, dn), c.truth)
                        entry.setdefault("shift_m", {})[cid] = [de, dn]
                lid = oe.centroid(c.rings["grid-0.5"][0])
                sol = oe.centroid(target)
                entry["solar_minus_lidar_m"] = [sol[0] - lid[0], sol[1] - lid[1]]
            for cid in LIDAR_IDS:
                entry["scores"][cid] = c.scores[cid]
            entry["truth_area_m2"] = c.scores["grid-0.5"]["truth_area_m2"]
            per.append(entry)
            run.case(
                f"fairfax/{c.id}/answered",
                "passed" if "solar-mask" in entry["scores"] else "failed",
            )
        every = (*LIDAR_IDS, *SOLAR_IDS, *COMBO_IDS)
        common = [e for e in per if all(i in e["scores"] for i in every)]
        rows = [
            _row(i, [e["scores"][i] for e in common], [e["scores"]["grid-0.5"] for e in common])
            for i in every
        ]
        text += render(
            rows,
            f"Fairfax county roof outlines, as placed ({len(common)} of {len(per)} houses the "
            "service answered)",
        )
        # each candidate moved by its own median offset from the truth, fitted on the other houses
        moved_rows = []
        by_id = {c.id: c for c in cases}
        for i in every:
            scores = []
            for e in common:
                others = [o for o in common if o is not e]
                de = statistics.median(o["scores"][i]["centroid_east_m"] for o in others)
                dn = statistics.median(o["scores"][i]["centroid_north_m"] for o in others)
                ring = _ring_of(i, e, by_id[e["id"]], args.store, pins)
                scores.append(oe.shape_metrics(oe.shifted(ring, -de, -dn), by_id[e["id"]].truth))
            moved_rows.append((i, scores))
        base = dict(moved_rows)["grid-0.5"]
        rows_moved = [_row(i, s, base) for i, s in moved_rows]
        text += "\n" + render(
            rows_moved,
            "The same, each candidate moved by its own median offset from the county outlines "
            "(fitted on the other houses): shape without position",
        )
        offs = [e["solar_minus_lidar_m"] for e in per if "solar_minus_lidar_m" in e]
        text += (
            f"\nSolar mask centre less the lidar outline's centre, median over {len(offs)} houses: "
            f"east {statistics.median(o[0] for o in offs):+.2f} m, north "
            f"{statistics.median(o[1] for o in offs):+.2f} m.\n"
        )
        # the service's own area figures (no outline)
        area_rows = []
        for name, key in (
            ("buildingInsights whole roof, ground area", "whole_roof_ground_m2"),
            ("buildingInsights building, ground area", "building_ground_m2"),
            ("mask patch area", "mask_m2"),
        ):
            errs = [
                (e["info"][key] - e["truth_area_m2"]) / e["truth_area_m2"] * 100
                for e in per
                if e["info"].get(key) is not None
            ]
            if errs:
                area_rows.append(
                    {
                        "figure": name,
                        "n": len(errs),
                        "signed_pct": statistics.fmean(errs),
                        "abs_pct": statistics.fmean(abs(x) for x in errs),
                        "median_abs_pct": statistics.median(abs(x) for x in errs),
                        "worst_pct": max(errs, key=abs),
                    }
                )
        text += (
            "\n## The service's own plan-area figures against the county outline's area\n\n"
            "| Figure | n | Signed % | Abs % | Median abs % | Worst % |\n"
            "|---|---|---|---|---|---|\n"
        )
        for r in area_rows:
            text += (
                f"| {r['figure']} | {r['n']} | {r['signed_pct']:+.1f} | {r['abs_pct']:.1f} | "
                f"{r['median_abs_pct']:.1f} | {r['worst_pct']:+.1f} |\n"
            )
        quality = sorted(
            {str(e["info"].get("quality") or e["info"].get("layers_quality")) for e in per}
        )
        text += f"\nImagery quality tiers answered: {', '.join(quality)}.\n"
        result["fairfax"] = {
            "rows": rows,
            "rows_moved": rows_moved,
            "areas": area_rows,
            "houses": per,
        }
        # ---- the measured houses
        habs_rows = habs(args, pins)
        text += "\n" + render_habs(habs_rows)
        result["habs"] = habs_rows
        ledger = args.store / "calls.jsonl"
        calls = (
            [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines()]
            if ledger.is_file()
            else []
        )
        by_kind: dict[str, list[float]] = {}
        answered = [c_ for c_ in calls if not str(c_["status"]).startswith("no answer")]
        for c_ in answered:  # a call the service never answered is not billed
            by_kind.setdefault(c_["call"], []).append(c_.get("seconds_to_answer", c_["seconds"]))
        text += (
            "\n## Calls the service answered, by this store's ledger (a fetch that was cut "
            "short lost its rows: the provider's request count is the bill)\n\n"
            "| Call | n | Median seconds to answer | List price each | List price total |\n"
            "|---|---|---|---|---|\n"
        )
        for kind, secs in by_kind.items():
            text += (
                f"| {kind} | {len(secs)} | {statistics.median(secs):.1f} | "
                f"${PRICE_USD[kind]:.3f} | ${PRICE_USD[kind] * len(secs):.2f} |\n"
            )
        result["calls"] = {
            k: {"n": len(v), "median_s": statistics.median(v)} for k, v in by_kind.items()
        }
        (args.out / "outline_solar.md").write_text(text, encoding="utf-8")
        (args.out / "outline_solar.json").write_text(
            json.dumps(result, indent=1, default=float) + "\n", encoding="utf-8"
        )
        print(text)
        run.finish(
            {
                "fairfax_houses": len(per),
                "answered": len(common),
                "list_price_usd": sum(PRICE_USD[c_["call"]] for c_ in answered),
            }
        )
    except (ValueError, OSError, ArithmeticError, LookupError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        run.finish(None, status=record.STATUS_FAILED, exit_code=2, error=str(exc))
        return 2
    return 0


def _ring_of(
    cid: str,
    entry: Mapping[str, Any],
    case: oe.Case,
    store: Path,
    pins: Mapping[str, tuple[float, float]],
) -> Ring:
    if cid in LIDAR_IDS:
        return case.rings[cid][0]
    lon, lat = pins[case.id]
    rings, _ = solar_rings(store / case.id, lon, lat)
    if cid in rings:
        return rings[cid]
    src = "grid-0.5" if cid == "today-on-solar" else "alpha-1.5L"
    de, dn = entry["shift_m"][cid]
    return oe.shifted(case.rings[src][0], de, dn)


def habs(args: argparse.Namespace, pins: Mapping[str, tuple[float, float]]) -> list[dict[str, Any]]:
    """Per measured house: the drawings' figures, today's lidar shell, the mask's ring with the
    lidar's heights, and the service alone."""
    rows: list[dict[str, Any]] = []
    for house in mt.load_all(args.habs_truth):
        truth = {k: v.value for k, v in mt.truths(house).items()}
        lon, lat = pins[house.id]
        rings, info = solar_rings(args.store / house.id, lon, lat)
        row: dict[str, Any] = {
            "id": house.id,
            "standing": house.standing.status,
            "truth": truth,
            "info": info,
        }
        sub = args.habs / house.id
        b = None
        if (sub / "points.npz").is_file():
            meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
            x0, y0 = to_mercator(meta["box_lonlat"][0], meta["box_lonlat"][1])
            x1, y1 = to_mercator(meta["box_lonlat"][2], meta["box_lonlat"][3])
            b = oe.rebuild(measure_points.load_points(sub), lon, lat, (x0, y0, x1, y1))
        if b is not None:
            row["today"] = oe.downstream(b, list(b.shell.roof_outline_m))
            row["lidar_eave_m"] = b.shell.eave_m
        ring = rings.get("solar-mask-fine", [])
        if len(ring) >= 3:
            if b is not None:
                row["solar_mask_lidar_heights"] = oe.downstream(b, ring)
            walls = shell.offset_inward_mitre(
                ring, shell.OVERHANG_PRIOR_M
            ) or shell.offset_inward_raster(ring, shell.OVERHANG_PRIOR_M)
            alone: dict[str, float | None] = {
                "roof_plan_drawn_m2": ol.signed_area(ring),
                "perimeter_m": shell.ring_perimeter(walls) if walls else None,
                "long_side_m": shell.long_side(walls) if walls else None,
                "eave_m": info.get("eave_m"),
                "ridge_m": info.get("ridge_m"),
            }
            alone["wall_face_m2"] = (
                alone["perimeter_m"] * alone["eave_m"]
                if alone["perimeter_m"] is not None and alone["eave_m"] is not None
                else None
            )
            row["solar_alone"] = alone
        rows.append(row)
    return rows


def render_habs(rows: Sequence[Mapping[str, Any]]) -> str:
    def pct(value: float | None, truth: float | None, factor: float) -> str:
        if value is None or truth is None:
            return ""
        return f"{(value * factor - truth) / truth * 100:+.1f}"

    out = [
        "## The measured houses (signed % against the drawings; blank: no figure)\n",
        "| House | Standing | Quality | Source | Roof plan | Wall perimeter | Long side | Wall "
        "face "
        "| "
        "Eave height | Ridge height | Roof area (sloped) |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        t, info = r["truth"], r["info"]
        for name, key in (
            ("today's lidar shell", "today"),
            ("Solar mask + lidar heights", "solar_mask_lidar_heights"),
            ("Solar alone", "solar_alone"),
        ):
            d = r.get(key)
            if d is None:
                continue
            eave = (
                d.get("eave_m")
                if key == "solar_alone"
                else (d.get("eave_main_m") or r.get("lidar_eave_m"))
            )
            sloped = info.get("whole_roof_m2") if key == "solar_alone" else None
            tier = info.get("quality") or info.get("layers_quality") or ""
            out.append(
                f"| {r['id']} | {r['standing']} | {tier} | {name} | "
                f"{pct(d.get('roof_plan_drawn_m2'), t.get('roof_plan_sf'), oe.SQM_TO_SF)} | "
                f"{pct(d.get('perimeter_m'), t.get('perimeter_ft'), oe.M_TO_FT)} | "
                f"{pct(d.get('long_side_m'), t.get('long_side_ft'), oe.M_TO_FT)} | "
                f"{pct(d.get('wall_face_m2'), t.get('wall_area_gross_sf'), oe.SQM_TO_SF)} | "
                f"{pct(eave, t.get('eave_height_ft'), oe.M_TO_FT)} | "
                f"{pct(d.get('ridge_m'), t.get('ridge_height_ft'), oe.M_TO_FT)} | "
                f"{pct(sloped, t.get('roof_area_sf'), oe.SQM_TO_SF)} |"
            )
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ the command line


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    root = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "."))
    here = Path(__file__).parent / "fixtures"
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=("fetch", "score"))
    parser.add_argument("--store", type=Path, default=root / "site_truth" / "solar")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--fairfax", type=Path, default=root / "site_truth" / "lidar")
    parser.add_argument("--fairfax-truth", type=Path, default=here / "site_truth")
    parser.add_argument("--habs", type=Path, default=root / "measure_truth" / "geo")
    parser.add_argument("--habs-truth", type=Path, default=here / "measure_truth")
    parser.add_argument("--skip", default="", help="fetch: houses not to ask about")
    parser.add_argument("--max-calls", type=int, default=0, help="fetch: the most paid calls")
    parser.add_argument(
        "--layers-for",
        default="",
        help="fetch: the measured houses to get layers for (comma separated; all when empty)",
    )
    args = parser.parse_args(argv)
    if args.mode == "score" and args.out is None:
        parser.error("score needs --out")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    return fetch(args) if args.mode == "fetch" else score(args)


if __name__ == "__main__":
    sys.exit(main())
