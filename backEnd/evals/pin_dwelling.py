"""``python -m evals.pin_dwelling``: which building on a lot is the dwelling, when several
buildings on record carry the typed address (EVAL_REPORT 182).

The placement check (:mod:`basis.geo.pin_check`, EVAL_REPORT 140) refuses when two or more
footprints near the search's pin record the typed address: the federal footprint layer gives
every building on a lot the lot's address, so a house with a garage, a shed or a second unit is
two buildings carrying one address, and nothing said which is the house. Section 177 counted
these among its 48 refusals. This harness labels the dwelling on each of them from the
overhead picture, and scores candidate rules side by side on the same cases:

* ``largest``: the largest footprint carrying the address;
* ``largest_ratio``: the largest, when it is at least a ratio larger than the next (a sweep);
* ``residential_floor``: the only one above a residential size (a sweep of floors);
* ``nearest_address_point``: the one nearest the national address point (where one was found,
  off every building), with a margin;
* ``nearest_geocoder``: the one nearest the Census Geocoder's interpolated point, with a margin;
* ``nearest_street``: the one nearest the typed street's centre line (TIGER roads), with a
  margin;
* ``occupancy``: the only one USA Structures calls a dwelling (``PRIM_OCC``, ``OUTBLDG``);
* combinations (two rules agreeing).

A wrong building is worse than a refusal: the default must name no wrong building.

Stages, each resumable from its files under ``--out``:

``cases``
    Every check section 177 refused (``alone``), with its first pin, typed line and the
    Census Geocoder's answer, from ``--from`` (section 177's run directory).
``records``
    Per case, through a disk cache (public servers asked once): the product's own
    :func:`basis.geo.pin_check.check_pin` as it ships, then the footprints round the pin with
    every occupancy field, the address point, and the TIGER roads round the candidates.
``pictures``
    Each case with two or more candidates: the aerial picture with every candidate numbered,
    for the labeller. The labels are written by hand into ``labels.json``
    (``{"<house id>": {"dwelling": <candidate number> | null, "note": "..."}}``; ``null`` is
    ambiguous and left out of the score).
``rules``
    Every rule on every labelled case: right, wrong, refused and seconds; the margin sweeps.
``product``
    The product's check with ``CAPTURE_PIN_DWELLING`` on, end to end on every refused case,
    and the regression (the tier off: identical to ``alone``).
``report``
    ``pin_dwelling.md`` / ``.json`` and an eval-run record.

Nothing paid: every source is free and keyless. Private addresses and points stay in ``--out``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

COMPONENT: Final = "pin_dwelling"
VERSION: Final = "v1"
#: Every footprint field that could say which building is the dwelling.
DWELLING_FIELDS: Final = (
    "OCC_CLS,PRIM_OCC,SEC_OCC,OUTBLDG,PROP_ADDR,HEIGHT,SQMETERS,POP_MEDIAN,BUILD_ID"
)
TIGER_URL: Final = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Transportation/MapServer"
)
#: Primary roads, secondary roads at full detail, local roads.
TIGER_LAYERS: Final = (2, 6, 8)
ROADS_RADIUS_M: Final = 150.0
RIGHT: Final = "right"
WRONG: Final = "wrong"
REFUSED: Final = "refused"


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _median(values: Sequence[float]) -> float | None:
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


# ------------------------------------------------------------------ a remembering client


class _Answer:
    def __init__(self, doc: Any) -> None:
        self._doc = doc

    def json(self) -> Any:
        return self._doc


def disk_client(path: Path) -> Any:
    """The harness's polite client, remembering every answer in ``path`` across runs: the
    public servers are asked once per question, and every later stage replays the answers.
    ``asked`` counts the real requests, ``seconds`` their time."""
    from evals import address_pins as ap

    class Remembering(ap.EvalClient):
        remembered: dict[str, Any]
        asked: int = 0
        seconds: float = 0.0

        async def get(self, url: str, params: Any = None, **kw: Any) -> Any:
            if not hasattr(self, "remembered"):
                self.remembered = _read(path) if path.is_file() else {}
            key = url + "?" + json.dumps(sorted((params or {}).items()), default=str)
            if key not in self.remembered:
                started = time.monotonic()
                got = await super().get(url, params, **kw)
                self.seconds += time.monotonic() - started
                self.asked += 1
                self.remembered[key] = got.json()
                if self.asked % FLUSH_EVERY == 0:
                    _write(path, self.remembered)
            return _Answer(self.remembered[key])

        async def aclose(self) -> None:
            if self.asked and hasattr(self, "remembered"):
                _write(path, self.remembered)
            await super().aclose()

    return Remembering(host_interval_s=1.0)


#: How many new answers the disk client gathers before it writes the file again.
FLUSH_EVERY: Final = 25


# ------------------------------------------------------------------ cases


def refused_cases(run: Path) -> list[dict[str, Any]]:
    """Every check section 177 refused as the check ships (``alone``), one per first pin."""
    cases = {(c["set"], c["id"]): c for c in _read(run / "cases.json")}
    checks = _read(run / "checks.json")
    census = _read(run / "census.json")
    out = []
    for key, row in checks.items():
        alone = (row.get("alone") or {}).get("check") or {}
        if alone.get("status") != "refused":
            continue
        case = cases[(row["set"], row["id"])]
        out.append(
            {
                "key": key,
                "id": row["id"],
                "set": row["set"],
                "start_name": row["start"],
                "start": case["starts"][row["start"]],
                "line": case["line"],
                "truth": case["truth"],
                "census": census.get(case["line"]),
                "refused_177": {k: alone.get(k) for k in ("code", "why")},
            }
        )
    return out


def run_cases(args: argparse.Namespace) -> int:
    cases = refused_cases(args.source)
    _write(args.out / "cases.json", cases)
    print(f"{len(cases)} refused checks, {len({c['id'] for c in cases})} houses")
    return 0


# ------------------------------------------------------------------ records


async def footprint_features(
    client: Any, at: Sequence[float], radius_m: float, *, where: str | None = None
) -> list[dict[str, Any]]:
    from basis.geo import structures

    params = {
        "geometry": f"{at[0]},{at[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": DWELLING_FIELDS,
        "outSR": "4326",
        "f": "geojson",
    }
    if where is not None:
        params["where"] = where
    answer = (await client.get(structures.URL, params)).json()
    return [f for f in (answer.get("features") or []) if isinstance(f, dict)]


async def road_features(client: Any, at: Sequence[float]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for layer in TIGER_LAYERS:
        answer = (
            await client.get(
                f"{TIGER_URL}/{layer}/query",
                {
                    "geometry": f"{at[0]},{at[1]}",
                    "geometryType": "esriGeometryPoint",
                    "inSR": "4326",
                    "spatialRel": "esriSpatialRelIntersects",
                    "distance": str(ROADS_RADIUS_M),
                    "units": "esriSRUnit_Meter",
                    "outFields": "NAME,MTFCC",
                    "outSR": "4326",
                    "f": "geojson",
                },
            )
        ).json()
        if isinstance(answer, dict):
            out.extend(f for f in (answer.get("features") or []) if isinstance(f, dict))
    return out


def candidates_from(features: Sequence[Mapping[str, Any]], key: str | None) -> list[dict[str, Any]]:
    """Every footprint (each outer ring once) with its fields, marked when it carries the typed
    address; the candidates are those that do, 40 m2 or larger (the check's own floor)."""
    from basis.geo import pin_check as pc
    from basis.geo import structures
    from basis.geo.geometry import ellipsoid_area_m2

    seen: set[tuple[tuple[float, float], ...]] = set()
    out = []
    for f in features:
        props = f.get("properties") or {}
        for ring in structures.outer_rings(f.get("geometry")):
            t = tuple(ring)
            if t in seen:
                continue
            seen.add(t)
            area = ellipsoid_area_m2([ring])
            out.append(
                {
                    "ring": [list(p) for p in ring],
                    "area_m2": round(area, 1),
                    "carries": key is not None and pc.footprint_key(props.get("PROP_ADDR")) == key,
                    "props": {k: props.get(k) for k in DWELLING_FIELDS.split(",")},
                }
            )
    return out


async def run_records(args: argparse.Namespace) -> int:
    from basis.geo import pin_check as pc

    cases = _read(args.out / "cases.json")
    path = args.out / "records.json"
    done: dict[str, Any] = _read(path) if path.is_file() else {}
    client = disk_client(args.out / "answers.json")
    try:
        for case in cases:
            if case["key"] in done and not args.again:
                continue
            start = (float(case["start"][0]), float(case["start"][1]))
            started = time.monotonic()
            check = await pc.check_pin(
                client,
                case["line"],
                start,
                radius_m=pc.PIN_RADIUS_M,
                margin_m=pc.PIN_MARGIN_M,
                use_pin=pc.PIN_DECIDES,
            )
            check_s = round(time.monotonic() - started, 2)
            parts = pc.split_line(case["line"])
            key = None if parts is None else pc.address_key(*parts)
            features = await footprint_features(client, start, pc.NEAR_M)
            ap_point = None
            found = None
            if parts is not None:
                found = await pc.address_point(client, parts[0], parts[1], start)
                ap_point = found.point
                if ap_point is not None and pc.ground_m(start, ap_point) > pc.NEAR_M - 10:
                    features += await footprint_features(client, ap_point, pc.NEAR_M)
            cands = candidates_from(features, key)
            carrying = [c for c in cands if c["carries"] and c["area_m2"] >= pc.MIN_BUILDING_M2]
            roads: list[dict[str, Any]] = []
            if len(carrying) >= 2:
                xs = [p[0] for c in carrying for p in c["ring"]]
                ys = [p[1] for c in carrying for p in c["ring"]]
                roads = await road_features(
                    client, ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
                )
            done[case["key"]] = {
                "check": {k: check.get(k) for k in ("status", "by", "code", "why", "point")},
                "check_seconds": check_s,
                "key": key,
                "address_point": None
                if found is None
                else {
                    "point": None if ap_point is None else list(ap_point),
                    "code": found.code,
                    "placement": found.placement,
                    "places": found.candidates,
                },
                "footprints": cands,
                "carrying": len(carrying),
                "roads": roads,
            }
            print(case["key"], check.get("code"), "carrying", len(carrying), flush=True)
            _write(path, done)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ the held-out set


async def run_extend(args: argparse.Namespace) -> int:
    """The held-out set: every house of section 177 whose check named a building by its
    address point (the record the rules never see), where two or more footprints round that
    building carry the typed address. The building the address point named is the label,
    confirmed by eye on each picture (``labels.json`` overrides it). The rules then choose as
    if the address point were missing: Florida's case, where the layer has none."""
    from basis.geo import pin_check as pc

    run = args.source
    cases = {(c["set"], c["id"]): c for c in _read(run / "cases.json")}
    checks = _read(run / "checks.json")
    census = _read(run / "census.json")
    path = args.out / "extend.json"
    done: dict[str, Any] = _read(path) if path.is_file() else {}
    client = disk_client(args.out / "answers.json")
    seen: set[str] = {v["id"] for v in done.values()}
    try:
        for key, row in checks.items():
            alone = (row.get("alone") or {}).get("check") or {}
            if alone.get("by") != "address_point" or alone.get("status") not in (
                "on_building",
                "moved",
            ):
                continue
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            case = cases[(row["set"], row["id"])]
            outline = alone["outline"]
            at = pc.interior_point([tuple(p) for p in outline])
            parts = pc.split_line(case["line"])
            assert parts is not None
            akey = pc.address_key(*parts)
            features = await footprint_features(client, at, EXTEND_RADIUS_M)
            cands = candidates_from(features, akey)
            carrying = [c for c in cands if c["carries"] and c["area_m2"] >= pc.MIN_BUILDING_M2]
            roads: list[dict[str, Any]] = []
            if len(carrying) >= 2:
                roads = await road_features(client, at)
            done[key] = {
                "key": key,
                "id": row["id"],
                "set": row["set"],
                "line": case["line"],
                "start": case["starts"][row["start"]],
                "census": census.get(case["line"]),
                "truth": case["truth"],
                "tied": outline,
                "address_point": {"point": None},  # hidden from the rules: it made the label
                "footprints": cands,
                "carrying": len(carrying),
                "roads": roads,
            }
            print(key, "carrying", len(carrying), flush=True)
            _write(path, done)
    finally:
        await client.aclose()
    return 0


#: How far round the building the address point named the held-out set reads footprints: USA
#: Structures gives a building an address within 350 ft (107 m) of its point on the same lot.
EXTEND_RADIUS_M: Final = 150.0


# ------------------------------------------------------------------ the second read


async def run_complete(args: argparse.Namespace) -> int:
    """For every case with two or more candidates (refused and held-out), the product's second
    read (:func:`basis.geo.pin_dwelling.second_read`): the footprints round the candidates out to
    the layer's address reach, merged into ``completed`` so every rule sees the set the product
    would."""
    from basis.geo import pin_check as pc
    from basis.geo import pin_dwelling as pd

    client = disk_client(args.out / "answers.json")
    lines = {c["key"]: c["line"] for c in _read(args.out / "cases.json")}
    try:
        for name in ("records.json", "extend.json"):
            path = args.out / name
            docs = _read(path)
            for key, rec in docs.items():
                if rec["carrying"] < 2:
                    continue
                line = lines[key] if name == "records.json" else rec["line"]
                cands = [
                    pc.Footprint(tuple(tuple(p) for p in c["ring"]), c["area_m2"], "k")
                    for c in rec["footprints"]
                    if c["carries"] and c["area_m2"] >= pc.MIN_BUILDING_M2
                ]
                centre, radius = pd.second_read(cands)
                parts = pc.split_line(line)
                assert parts is not None
                features = await footprint_features(
                    client, centre, radius, where=pd.number_where(parts[0])
                )
                more = candidates_from(features, pc.address_key(*parts))
                rings = {tuple(map(tuple, f["ring"])) for f in rec["footprints"]}
                added = [f for f in more if tuple(map(tuple, f["ring"])) not in rings]
                rec["completed"] = rec["footprints"] + added
                rec["second_read"] = {"centre": list(centre), "radius_m": round(radius, 1)}
                n = sum(
                    f["carries"] and f["area_m2"] >= pc.MIN_BUILDING_M2 for f in rec["completed"]
                )
                print(key, "carrying", rec["carrying"], "->", n, flush=True)
            _write(path, docs)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ pictures


def house_candidates(
    cases: Sequence[Mapping[str, Any]], records: Mapping[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    """Per house, the candidates of all its refused checks together (one first pin may read
    fewer than another), numbered from 1 by area, largest first: the numbers the labels use."""
    from basis.geo import pin_check as pc

    out: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        rec = records.get(case["key"])
        if rec is None or rec["carrying"] < 2:
            continue
        have = out.setdefault(case["id"], [])
        rings = {tuple(map(tuple, c["ring"])) for c in have}
        for c in rec.get("completed") or rec["footprints"]:
            if c["carries"] and c["area_m2"] >= pc.MIN_BUILDING_M2:
                if tuple(map(tuple, c["ring"])) not in rings:
                    have.append(dict(c))
                    rings.add(tuple(map(tuple, c["ring"])))
    for cands in out.values():
        cands.sort(key=lambda f: -f["area_m2"])
        for i, c in enumerate(cands, 1):
            c["n"] = i
            c["centre"] = list(pc.interior_point([tuple(p) for p in c["ring"]]))
    return out


def _sheet_panel(
    picture: Any,
    centre: tuple[float, float],
    span: float,
    rec_footprints: Sequence[Mapping[str, Any]],
    cands: Sequence[Mapping[str, Any]],
    points: Sequence[tuple[Any, tuple[int, int, int]]],
    roads: Sequence[Any],
    truth: Sequence[Any] | None,
    size: int,
) -> Any:
    from PIL import Image as PILImage
    from PIL import ImageDraw

    from basis.geo.geometry import to_mercator

    if picture is not None:
        img, box = picture
        img = img.resize((size, size))
        xmin, ymin, xmax, ymax = box.bbox
    else:
        img = PILImage.new("RGB", (size, size), (25, 25, 28))
        cx, cy = to_mercator(*centre)
        half = span / 2 / math.cos(math.radians(centre[1]))
        xmin, ymin, xmax, ymax = cx - half, cy - half, cx + half, cy + half
    d = ImageDraw.Draw(img)

    def xy(p: Sequence[float]) -> tuple[float, float]:
        x, y = to_mercator(float(p[0]), float(p[1]))
        return ((x - xmin) / (xmax - xmin) * size, (ymax - y) / (ymax - ymin) * size)

    for f in rec_footprints:
        pts = [xy(p) for p in f["ring"]]
        d.line([*pts, pts[0]], fill=(170, 170, 170), width=1)
    for road in roads:
        for line in road:
            pts = [xy(p) for p in line]
            if len(pts) >= 2:
                d.line(pts, fill=(0, 230, 230), width=2)
    if truth:
        pts = [xy(p) for p in truth]
        d.line([*pts, pts[0]], fill=(255, 235, 0), width=1)
    for c in cands:
        pts = [xy(p) for p in c["ring"]]
        d.line([*pts, pts[0]], fill=(255, 150, 0), width=3)
        cx_, cy_ = xy(c["centre"])
        d.rectangle((cx_ - 9, cy_ - 9, cx_ + 13, cy_ + 13), fill=(0, 0, 0))
        d.text((cx_ - 5, cy_ - 6), str(c["n"]), fill=(255, 255, 0))
    for point, colour in points:
        if point is None:
            continue
        x, y = xy(point)
        if 0 <= x <= size and 0 <= y <= size:
            d.line((x - 10, y - 10, x + 10, y + 10), fill=colour, width=4)
            d.line((x - 10, y + 10, x + 10, y - 10), fill=colour, width=4)
    metres_px = span / size
    bar_m = next(m for m in (5, 10, 20, 50, 100, 200, 500) if m / metres_px > 80)
    d.line((20, size - 20, 20 + bar_m / metres_px, size - 20), fill=(255, 255, 255), width=4)
    d.text((20, size - 38), f"{bar_m} m", fill=(255, 255, 255))
    return img


async def run_pictures(args: argparse.Namespace) -> int:
    """One sheet per house with two or more candidates, for the labeller: a wide panel (the
    lot and every pin) and a close one; every candidate outlined and numbered (orange), the
    other footprints grey, the search's pins (blue), the Census point (red), the address point
    (magenta), the typed street (cyan) and section 140's label (thin yellow). The numbers and
    each candidate's interior point are written to ``pictures/index.json``."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    from basis.geo import registry
    from evals import address_pins as ap

    if args.heldout:
        # The held-out set: the building the address point named drawn in place of the label.
        records = _read(args.out / "extend.json")
        cases = [{**v, "key": k, "truth": {"ring": v["tied"]}} for k, v in records.items()]
        folder, what = "pictures_heldout", "the building the address point named"
    else:
        cases = _read(args.out / "cases.json")
        records = _read(args.out / "records.json")
        folder, what = "pictures", "section 140's label"
    by_house = house_candidates(cases, records)
    sources = list(registry.load())
    client = ap.EvalClient(host_interval_s=1.0)
    index: dict[str, Any] = {}
    try:
        for hid, cands in sorted(by_house.items()):
            index[hid] = {
                str(c["n"]): {"centre": c["centre"], "area_m2": c["area_m2"], "ring": c["ring"]}
                for c in cands
            }
            if args.only and hid not in args.only.split(","):
                continue
            mine = [c for c in cases if c["id"] == hid and records[c["key"]]["carrying"] >= 2]
            rec = records[mine[0]["key"]]
            footprints = [
                f for c in mine for f in records[c["key"]]["footprints"] if not f["carries"]
            ]
            roads = typed_roads(rec, mine[0]["line"])
            points = [(c["start"], (80, 200, 255)) for c in mine]
            points += [((mine[0].get("census") or {}).get("point"), (255, 80, 80))]
            points += [((rec.get("address_point") or {}).get("point"), (230, 120, 255))]
            truth = mine[0]["truth"].get("ring")
            xs = [p[0] for c in cands for p in c["ring"]]
            ys = [p[1] for c in cands for p in c["ring"]]
            close_c = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
            close_span = max(ap.ground_m((min(xs), min(ys)), (max(xs), max(ys))) * 1.3, 60.0)
            allp = [p for p, _ in points if p is not None] + [c["centre"] for c in cands]
            wx = [p[0] for p in allp]
            wy = [p[1] for p in allp]
            wide_c = ((min(wx) + max(wx)) / 2, (min(wy) + max(wy)) / 2)
            wide_span = min(
                max(ap.ground_m((min(wx), min(wy)), (max(wx), max(wy))) * 1.3, 160.0), 1500.0
            )
            size = 800
            panels = []
            for centre, span in ((wide_c, wide_span), (close_c, close_span)):
                got = await ap.background(client, sources, centre, span)
                panels.append(
                    _sheet_panel(got, centre, span, footprints, cands, points, roads, truth, size)
                )
            sheet = PILImage.new("RGB", (2 * size, size + 110), (20, 20, 22))
            sheet.paste(panels[0], (0, 0))
            sheet.paste(panels[1], (size, 0))
            d = ImageDraw.Draw(sheet)
            legend = [
                f"{hid}: {len(cands)} buildings carry the typed address "
                f"(orange, numbered by area); grey: other footprints; thin yellow: {what}",
                "blue x: the search's pins; red x: Census point; magenta x: address point; "
                "cyan: the typed street (TIGER)",
                "  ".join(f"#{c['n']} {c['area_m2']:.0f} m2" for c in cands[:12]),
            ]
            for i, text in enumerate(legend):
                d.text((10, size + 10 + 26 * i), text, fill=(230, 230, 230))
            path = args.out / folder / f"{hid}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            sheet.save(path)
            print(path, flush=True)
    finally:
        await client.aclose()
    _write(args.out / folder / "index.json", index)
    return 0


# ------------------------------------------------------------------ the candidates


def numbered(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The candidates (footprints carrying the address, 40 m2 or more), numbered from 1 by
    area, largest first, with their interior point: the numbers the labels use."""
    from basis.geo import pin_check as pc

    cands = [
        dict(f)
        for f in rec.get("completed") or rec["footprints"]
        if f["carries"] and f["area_m2"] >= pc.MIN_BUILDING_M2
    ]
    cands.sort(key=lambda f: -f["area_m2"])
    for i, c in enumerate(cands, 1):
        c["n"] = i
        c["centre"] = list(pc.interior_point([tuple(p) for p in c["ring"]]))
    return cands


def typed_roads(rec: Mapping[str, Any], line: str) -> list[list[list[list[float]]]]:
    """The TIGER road lines whose name is the typed street (the check's spelling key, the
    directions left out), each as a list of polylines."""
    from basis.geo import pin_check as pc

    parts = pc.split_line(line)
    if parts is None:
        return []
    want = pc.street_key(parts[1], directions=False)
    out = []
    for f in rec.get("roads") or []:
        name = str((f.get("properties") or {}).get("NAME") or "")
        if not name or pc.street_key(name, directions=False) != want:
            continue
        geometry = f.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        if geometry.get("type") == "LineString":
            out.append([coords])
        elif geometry.get("type") == "MultiLineString":
            out.append(list(coords))
    return out


def line_distance_m(at: Sequence[float], lines: Sequence[Sequence[Sequence[float]]]) -> float:
    from basis.geo import pin_check as pc

    best = math.inf
    for line in lines:
        local = [pc._local(p, at) for p in line]
        for (ax, ay), (bx, by) in zip(local, local[1:], strict=False):
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            t = 0.0 if length == 0 else max(0.0, min(1.0, (-ax * dx - ay * dy) / length))
            best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def ring_to_point_m(ring: Sequence[Sequence[float]], at: Sequence[float]) -> float:
    from basis.geo import pin_check as pc

    return pc.outline_distance_m(at, [tuple(p) for p in ring])


def ring_to_lines_m(ring: Sequence[Sequence[float]], lines: Sequence[Any]) -> float:
    """Ground metres from a footprint to the nearest of the road lines: the least distance
    from any of its corners (the outline's nearest approach is at a corner or on a road
    vertex; road vertices against the outline are taken too)."""
    from basis.geo import pin_check as pc

    flat = [line for road in lines for line in road]
    best = min((line_distance_m(p, flat) for p in ring), default=math.inf)
    for line in flat:
        for p in line:
            best = min(best, pc.outline_distance_m(p, [tuple(q) for q in ring]))
    return best


# ------------------------------------------------------------------ the rules

#: A rule takes the case and its numbered candidates and returns the candidate number it
#: names, or None (refused), with the margin it decided on.
Rule = Callable[
    [Mapping[str, Any], Mapping[str, Any], list[dict[str, Any]]], tuple[int | None, float | None]
]


def by_largest(ratio: float = 1.0, floor_m2: float = 0.0) -> Rule:
    def rule(
        case: Mapping[str, Any], rec: Mapping[str, Any], cands: list[dict[str, Any]]
    ) -> tuple[int | None, float | None]:
        big = [c for c in cands if c["area_m2"] >= floor_m2]
        if not big:
            return None, None
        if len(cands) == 1:
            return cands[0]["n"], None
        first, second = cands[0], cands[1]
        r = first["area_m2"] / second["area_m2"]
        if first["area_m2"] < floor_m2 or r < ratio:
            return None, r
        return first["n"], r

    return rule


def by_floor(floor_m2: float) -> Rule:
    """The only candidate at or above a residential size."""

    def rule(
        case: Mapping[str, Any], rec: Mapping[str, Any], cands: list[dict[str, Any]]
    ) -> tuple[int | None, float | None]:
        big = [c for c in cands if c["area_m2"] >= floor_m2]
        return (big[0]["n"] if len(big) == 1 else None), float(len(big))

    return rule


def by_nearest(where: str, margin_m: float) -> Rule:
    """The candidate nearest a point (the address point, the Census point) or the typed
    street, when the next is at least ``margin_m`` farther."""

    def rule(
        case: Mapping[str, Any], rec: Mapping[str, Any], cands: list[dict[str, Any]]
    ) -> tuple[int | None, float | None]:
        if where == "street":
            roads = typed_roads(rec, case["line"])
            if not roads:
                return None, None
            dist = [(ring_to_lines_m(c["ring"], roads), c["n"]) for c in cands]
        else:
            point = (
                (rec.get("address_point") or {}).get("point")
                if where == "address_point"
                else (case.get("census") or {}).get("point")
            )
            if point is None:
                return None, None
            dist = [(ring_to_point_m(c["ring"], point), c["n"]) for c in cands]
        dist.sort()
        gap = dist[1][0] - dist[0][0]
        return (dist[0][1] if gap >= margin_m else None), round(gap, 1)

    return rule


DWELLING_OCC: Final = frozenset(
    {"Single Family Dwelling", "Multi - Family Dwelling", "Manufactured Home"}
)


def by_occupancy(
    case: Mapping[str, Any], rec: Mapping[str, Any], cands: list[dict[str, Any]]
) -> tuple[int | None, float | None]:
    """The only candidate USA Structures calls a dwelling and no outbuilding."""
    homes = [
        c
        for c in cands
        if c["props"].get("PRIM_OCC") in DWELLING_OCC
        and str(c["props"].get("OUTBLDG") or "").strip().upper() not in ("Y", "YES", "1", "TRUE")
    ]
    return (homes[0]["n"] if len(homes) == 1 else None), float(len(homes))


def both(a: Rule, b: Rule) -> Rule:
    """Two rules that name the same building; else refused."""

    def rule(
        case: Mapping[str, Any], rec: Mapping[str, Any], cands: list[dict[str, Any]]
    ) -> tuple[int | None, float | None]:
        x, mx = a(case, rec, cands)
        y, _ = b(case, rec, cands)
        return (x if x is not None and x == y else None), mx

    return rule


def by_largest_near_street(ratio: float, within_m: float) -> Rule:
    """The largest by ``ratio``, only where it stands within ``within_m`` of the typed street
    (TIGER): a house fronts its street, a farmstead's barn can outgrow the house."""
    largest = by_largest(ratio)

    def rule(
        case: Mapping[str, Any], rec: Mapping[str, Any], cands: list[dict[str, Any]]
    ) -> tuple[int | None, float | None]:
        got, margin = largest(case, rec, cands)
        if got is None:
            return None, margin
        roads = typed_roads(rec, case["line"])
        if not roads:
            return None, margin
        first = next(c for c in cands if c["n"] == got)
        return (got if ring_to_lines_m(first["ring"], roads) <= within_m else None), margin

    return rule


RATIOS: Final = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0)
FLOORS: Final = (60.0, 80.0, 100.0, 120.0)
MARGINS_M: Final = (0.0, 2.0, 5.0, 10.0, 15.0, 20.0)


def rules() -> dict[str, Rule]:
    out: dict[str, Rule] = {"largest": by_largest()}
    for r in RATIOS[1:]:
        out[f"largest_ratio_{r:g}"] = by_largest(r)
    for f in FLOORS:
        out[f"residential_floor_{f:g}"] = by_floor(f)
        out[f"largest_floor_{f:g}_ratio_2"] = by_largest(2.0, f)
    for where in ("address_point", "geocoder", "street"):
        for m in MARGINS_M:
            out[f"nearest_{where}_{m:g}m"] = by_nearest(where, m)
    out["occupancy"] = by_occupancy
    for r in (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0):
        for m in (0.0, 2.0, 5.0, 10.0):
            out[f"largest_ratio_{r:g}+nearest_street_{m:g}m"] = both(
                by_largest(r), by_nearest("street", m)
            )
        out[f"largest_ratio_{r:g}+nearest_geocoder_0m"] = both(
            by_largest(r), by_nearest("geocoder", 0.0)
        )
    for r in (1.25, 1.5, 2.0, 2.5):
        for d in (30.0, 50.0, 75.0, 100.0):
            out[f"largest_ratio_{r:g}_street_{d:g}m"] = by_largest_near_street(r, d)
    out["nearest_street_0m+nearest_geocoder_0m"] = both(
        by_nearest("street", 0.0), by_nearest("geocoder", 0.0)
    )
    return out


def scored_cases(out: Path) -> list[dict[str, Any]]:
    """Every case with two or more candidates, with what the rules are scored against:
    ``want`` the dwelling's ring, ``"none"`` (a complex: any one building is wrong) or None
    (ambiguous: left out of the score). ``refused``: section 177's refusals, labelled by hand
    (``labels.json``, numbers of ``pictures/index.json``); ``heldout``: the houses whose address
    point named the building (``extend.json``), that building the label unless
    ``labels_heldout.json`` says otherwise after its picture was read."""
    cases = _read(out / "cases.json")
    records = _read(out / "records.json")
    labels = _read(out / "labels.json")
    index = _read(out / "pictures" / "index.json")
    held_path = out / "extend.json"
    held = _read(held_path) if held_path.is_file() else {}
    hl_path = out / "labels_heldout.json"
    held_labels = _read(hl_path) if hl_path.is_file() else {}
    hi_path = out / "pictures_heldout" / "index.json"
    held_index = _read(hi_path) if hi_path.is_file() else {}
    rows: list[dict[str, Any]] = []
    for case in cases:
        rec = records.get(case["key"])
        if rec is None or rec["carrying"] < 2:
            continue
        label = labels.get(case["id"]) or {}
        dwelling = label.get("dwelling")
        want: Any = None
        if dwelling == "none":
            want = "none"
        elif dwelling is not None:
            want = index[case["id"]][str(dwelling)]["ring"]
        rows.append(
            {
                **case,
                **rec,
                "group": "refused",
                "want": want,
                "confidence": label.get("confidence"),
                "line": case["line"],
            }
        )
    for key, rec in held.items():
        if rec["carrying"] < 2:
            continue
        label = held_labels.get(rec["id"], {})
        want = rec["tied"]
        if "dwelling" in label:
            d = label["dwelling"]
            want = (
                None
                if d is None
                else "none"
                if d == "none"
                else held_index[rec["id"]][str(d)]["ring"]
            )
        rows.append(
            {
                **rec,
                "key": key,
                "group": "heldout",
                "want": want,
                "confidence": label.get("confidence", "address point"),
            }
        )
    return rows


def judge(named: Mapping[str, Any] | None, want: Any) -> str:
    from evals import address_pins as ap

    if named is None:
        return REFUSED
    if want == "none":
        return WRONG
    return RIGHT if ap.same_ring(named["ring"], want) else WRONG


def score(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Every rule on every labelled case: right, wrong, refused, and what it did on the
    ambiguous ones (``named_ambiguous``: a building named where the labeller could not say)."""
    out: dict[str, Any] = {}
    for name, rule in rules().items():
        groups: dict[str, dict[str, int]] = {}
        per: dict[str, Any] = {}
        seconds: list[float] = []
        for row in rows:
            cands = numbered(row)
            started = time.perf_counter()
            got, margin = rule(row, row, cands)
            seconds.append(time.perf_counter() - started)
            named = next((c for c in cands if c["n"] == got), None)
            g = groups.setdefault(
                row["group"], {RIGHT: 0, WRONG: 0, REFUSED: 0, "named_ambiguous": 0, "ambiguous": 0}
            )
            if row["want"] is None:
                g["ambiguous"] += 1
                g["named_ambiguous"] += named is not None
                result = "ambiguous"
            else:
                result = judge(named, row["want"])
                g[result] += 1
            per[row["key"]] = {"named": got, "margin": margin, "result": result}
        out[name] = {
            "groups": groups,
            "ms_median": round(1000 * (_median(seconds) or 0.0), 3),
            "cases": per,
        }
    return out


def run_rules(args: argparse.Namespace) -> int:
    rows = scored_cases(args.out)
    doc = score(rows)
    _write(args.out / "rules.json", doc)
    for name, row in doc.items():
        cells = "  ".join(
            f"{g}: {v[RIGHT]}/{v[WRONG]}/{v[REFUSED]} "
            f"(amb named {v['named_ambiguous']}/{v['ambiguous']})"
            for g, v in sorted(row["groups"].items())
        )
        print(f"{name:42s} {cells}")
    return 0


# ------------------------------------------------------------------ the product, end to end


def _kept(check: Mapping[str, Any], seconds: float) -> dict[str, Any]:
    return {
        "status": check["status"],
        "by": check["by"],
        "code": check["code"],
        "why": check["why"],
        "point": check["point"],
        "outline": (check.get("building") or {}).get("outline"),
        "dwelling": check.get("dwelling"),
        "parcel": check.get("parcel"),
        "geocoder": check.get("geocoder"),
        "seconds": seconds,
    }


#: The members of a check the regression compares (the decision and every tier's record).
SAME_KEYS: Final = ("status", "by", "code", "why", "point", "outline", "parcel", "geocoder")


async def _check(client: Any, line: str, start: Sequence[float], **kw: Any) -> dict[str, Any]:
    from basis.geo import pin_check as pc

    started = time.monotonic()
    check = await pc.check_pin(
        client,
        line,
        (float(start[0]), float(start[1])),
        radius_m=pc.PIN_RADIUS_M,
        margin_m=pc.PIN_MARGIN_M,
        use_pin=pc.PIN_DECIDES,
        **kw,
    )
    return _kept(check, round(time.monotonic() - started, 3))


def _wants(out: Path) -> dict[tuple[str, str], Any]:
    """The label of each scored house: ``(group, id)`` to the dwelling's ring, ``"none"`` or
    None (ambiguous)."""
    return {(r["group"], r["id"]): r["want"] for r in scored_cases(out)}


def judge_check(check: Mapping[str, Any], want: Any) -> str:
    """The product's answer against the label: right, wrong, refused, or unlabelled (a house
    marked ambiguous)."""
    from evals import address_pins as ap

    if check["status"] in ("refused", "unchecked"):
        return REFUSED
    if want is None:
        return "unlabelled"
    if want == "none":
        return WRONG
    return RIGHT if check.get("outline") and ap.same_ring(check["outline"], want) else WRONG


async def run_product(args: argparse.Namespace) -> int:
    """The product's :func:`check_pin` with the dwelling tier off and on, the public answers
    kept in ``answers.json``:

    * ``refused``: the 48 checks section 177 refused, as the check ships (``alone``), judged
      against the labels;
    * ``heldout``: the 31 houses where an address point tied one of several carrying buildings,
      checked without the address point (``use_address_point=False``), so the tier answers
      where the address point did, judged against the labels (the address point's building
      unless the pictures said otherwise);
    * ``regression``: every check section 177 made (``--source``), alone and with the parcel and
      geocoder tiers on (``both``, the geocoder's recorded answers), tier off and on: where the
      tier was not asked the two must be identical in every member, and the tier-off check is
      compared with section 177's own record.
    """
    from basis.geo import pin_dwelling as pdw
    from basis.geo import registry
    from evals import pin_geocoder as pg

    wants = _wants(args.out)
    path = args.out / "product.json"
    out: dict[str, Any] = _read(path) if path.is_file() and not args.again else {}
    client = disk_client(args.out / "answers.json")
    parts = set(args.parts.split(",")) if args.parts else {"refused", "heldout", "regression"}
    try:
        if "refused" in parts:
            got = out.setdefault("refused", {})
            for case in _read(args.out / "cases.json"):
                if case["key"] in got:
                    continue
                off = await _check(client, case["line"], case["start"])
                on = await _check(client, case["line"], case["start"], dwelling=pdw.DEFAULT)
                want = wants.get(("refused", case["id"]), None)
                labelled = ("refused", case["id"]) in wants
                got[case["key"]] = {
                    "id": case["id"],
                    "off": off,
                    "on": on,
                    "judged": judge_check(on, want) if labelled else "not_scored",
                    "off_as_177": off["code"] == case["refused_177"]["code"],
                }
                print("refused", case["key"], on["status"], got[case["key"]]["judged"], flush=True)
            _write(path, out)
        if "heldout" in parts:
            got = out.setdefault("heldout", {})
            for rec in _read(args.out / "extend.json").values():
                if rec.get("carrying", 0) < 2 or rec["key"] in got:
                    continue
                on = await _check(
                    client, rec["line"], rec["start"], use_address_point=False, dwelling=pdw.DEFAULT
                )
                got[rec["key"]] = {
                    "id": rec["id"],
                    "on": on,
                    "judged": judge_check(on, wants.get(("heldout", rec["id"]))),
                }
                print("heldout", rec["key"], on["status"], got[rec["key"]]["judged"], flush=True)
            _write(path, out)
        if "regression" in parts:
            if args.source is None:
                raise SystemExit("--source (section 177's run) is needed for the regression")
            got = out.setdefault("regression", {})
            cases = {(c["set"], c["id"]): c for c in _read(args.source / "cases.json")}
            census = _read(args.source / "census.json")
            checks = _read(args.source / "checks.json")
            layers = list(registry.load())
            for n, (key, row) in enumerate(checks.items()):
                if key in got:
                    continue
                case = cases[(row["set"], row["id"])]
                start = case["starts"][row["start"]]
                line = case["line"]
                entry: dict[str, Any] = {}
                for config in ("alone", "both"):
                    kw: dict[str, Any] = {}
                    if config == "both":
                        kw = {
                            "parcels": layers,
                            "geocoder": pg.recorded_geocoder(census.get(line)),
                        }
                    off = await _check(client, line, start, **kw)
                    on = await _check(client, line, start, dwelling=pdw.DEFAULT, **kw)
                    recorded = ((row.get(config) or {}).get("check")) or None
                    entry[config] = {
                        "asked": on.get("dwelling") is not None,
                        "tied": bool((on.get("dwelling") or {}).get("tied")),
                        "same": {k: off[k] == on[k] for k in SAME_KEYS},
                        "as_177": None
                        if recorded is None
                        else {
                            k: off[k] == recorded.get(k) for k in ("status", "by", "code", "point")
                        },
                        "off": {k: off[k] for k in ("status", "by", "code", "seconds")},
                        "on": {k: on[k] for k in ("status", "by", "code", "dwelling", "seconds")},
                    }
                got[key] = entry
                print(
                    "regression",
                    n,
                    key,
                    entry["alone"]["asked"],
                    entry["both"]["asked"],
                    flush=True,
                )
                if n % 20 == 0:
                    _write(path, out)
            _write(path, out)
    finally:
        await client.aclose()
    _write(path, out)
    return 0


#: The product's rule swept on the same checks (the tier as it ships, :func:`check_pin`). The
#: street condition was swept with the tier of commit a61cc3a4 (``sweep_with_street.json``).
SWEEP_RATIOS: Final = (1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5, 4.0, 5.0)


async def run_sweep(args: argparse.Namespace) -> int:
    """The product's tier with each ratio of the grid on the refused checks (as the check
    ships) and the held-out houses (no address point), judged where the tier was asked."""
    from basis.geo import pin_dwelling as pdw

    wants = _wants(args.out)
    cases = _read(args.out / "cases.json")
    held = [r for r in _read(args.out / "extend.json").values() if r.get("carrying", 0) >= 2]
    client = disk_client(args.out / "answers.json")
    out: dict[str, Any] = {}
    try:
        for ratio in SWEEP_RATIOS:
            rule = pdw.DwellingRule(min_ratio=ratio)
            name = f"largest, {ratio:g} times the next"
            rows: dict[str, list[dict[str, Any]]] = {"refused": [], "heldout": []}
            for case in cases:
                on = await _check(client, case["line"], case["start"], dwelling=rule)
                if on["dwelling"] is None:
                    continue
                key = ("refused", case["id"])
                rows["refused"].append(
                    {
                        "key": case["key"],
                        "id": case["id"],
                        "judged": judge_check(on, wants[key]) if key in wants else "not_scored",
                        "code": on["dwelling"]["code"],
                        "seconds": on["seconds"],
                    }
                )
            for rec in held:
                on = await _check(
                    client, rec["line"], rec["start"], use_address_point=False, dwelling=rule
                )
                if on["dwelling"] is None:
                    continue
                rows["heldout"].append(
                    {
                        "key": rec["key"],
                        "id": rec["id"],
                        "judged": judge_check(on, wants.get(("heldout", rec["id"]))),
                        "code": on["dwelling"]["code"],
                        "seconds": on["seconds"],
                    }
                )
            out[name] = {
                "min_ratio": ratio,
                **{g: {**_tally([r["judged"] for r in rs]), "rows": rs} for g, rs in rows.items()},
            }
            print(
                f"{name:42s}",
                *(f"{g}: {_tally([r['judged'] for r in rs])}" for g, rs in rows.items()),
                flush=True,
            )
    finally:
        await client.aclose()
    _write(args.out / "sweep.json", out)
    return 0


async def run_timing(args: argparse.Namespace) -> int:
    """The tier's cost, live: every refused check the tier was asked on (``product.json``) run
    against the public servers with no remembered answers, tier off then on, so the difference
    is the second read's own time (the servers' caches may favour the second run)."""
    from basis.geo import pin_dwelling as pdw
    from evals import address_pins as ap

    product = _read(args.out / "product.json")
    cases = {c["key"]: c for c in _read(args.out / "cases.json")}
    asked = [k for k, r in (product.get("refused") or {}).items() if r["on"]["dwelling"]]
    out: dict[str, Any] = {}
    client = ap.EvalClient(host_interval_s=1.0)
    try:
        for key in asked:
            case = cases[key]
            off = await _check(client, case["line"], case["start"])
            on = await _check(client, case["line"], case["start"], dwelling=pdw.DEFAULT)
            out[key] = {"off_s": off["seconds"], "on_s": on["seconds"]}
            print(key, off["seconds"], on["seconds"], flush=True)
    finally:
        await client.aclose()
    _write(args.out / "timing.json", out)
    return 0


# ------------------------------------------------------------------ report


def _rows_of(sweep_entry: Mapping[str, Any], group: str) -> Mapping[str, Any]:
    return sweep_entry.get(group) or {}


def summarize(out: Path) -> dict[str, Any]:
    """Everything the EVAL section quotes, from the stages' files."""
    rules_doc = _read(out / "rules.json")
    sweep_path = out / "sweep.json"
    sweep = _read(sweep_path) if sweep_path.is_file() else {}
    product_path = out / "product.json"
    product = _read(product_path) if product_path.is_file() else {}
    rows = scored_cases(out)
    houses: dict[str, set[str]] = {"refused": set(), "heldout": set()}
    ambiguous: dict[str, set[str]] = {"refused": set(), "heldout": set()}
    for r in rows:
        houses[r["group"]].add(r["id"])
        if r["want"] is None:
            ambiguous[r["group"]].add(r["id"])
    harness = {
        name: {
            g: {k: v[k] for k in (RIGHT, WRONG, REFUSED, "ambiguous", "named_ambiguous")}
            for g, v in row["groups"].items()
        }
        for name, row in rules_doc.items()
    }
    product_sweep = {
        name: {
            g: {k: _rows_of(entry, g).get(k, 0) for k in (RIGHT, WRONG, REFUSED, "unlabelled")}
            for g in ("refused", "heldout")
        }
        for name, entry in sweep.items()
    }
    regression = product.get("regression") or {}
    reg: dict[str, Any] = {}
    for config in ("alone", "both"):
        entries = [e[config] for e in regression.values() if config in e]
        not_asked = [e for e in entries if not e["asked"]]
        reg[config] = {
            "checks": len(entries),
            "asked": len(entries) - len(not_asked),
            "tied": sum(1 for e in entries if e["tied"]),
            "not_asked_identical": sum(1 for e in not_asked if all(e["same"].values())),
            "not_asked": len(not_asked),
            "off_as_177": sum(1 for e in entries if e["as_177"] and all(e["as_177"].values())),
            "with_177": sum(1 for e in entries if e["as_177"]),
            "off_ms_median": _ms([e["off"]["seconds"] for e in entries]),
            "on_ms_median_asked": _ms([e["on"]["seconds"] for e in entries if e["asked"]]),
            "off_ms_median_asked": _ms([e["off"]["seconds"] for e in entries if e["asked"]]),
        }
    final: dict[str, Any] = {}
    for part in ("refused", "heldout"):
        got = product.get(part) or {}
        final[part] = {
            "checks": len(got),
            "asked": sum(1 for r in got.values() if r["on"]["dwelling"] is not None),
            **_tally([r["judged"] for r in got.values() if r["on"]["dwelling"] is not None]),
            "codes": _tally(
                [
                    str(r["on"]["dwelling"]["code"])
                    for r in got.values()
                    if r["on"]["dwelling"] is not None
                ]
            ),
        }
    return {
        "houses": {g: len(v) for g, v in houses.items()},
        "ambiguous_houses": {g: sorted(v) for g, v in ambiguous.items()},
        "harness_rules": harness,
        "product_sweep": product_sweep,
        "product": final,
        "regression": reg,
    }


def _ms(seconds: Sequence[float]) -> float | None:
    got = _median([s * 1000 for s in seconds])
    return None if got is None else round(got)


def run_report(args: argparse.Namespace) -> int:
    from evals import record

    rec = record.EvalRun.begin(
        args.out / "report", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    doc = summarize(args.out)
    product_path = args.out / "product.json"
    product = _read(product_path) if product_path.is_file() else {}
    for part in ("refused", "heldout"):
        for key, row in sorted((product.get(part) or {}).items()):
            rec.case(
                f"{part}:{key}",
                record.FAILED if row["judged"] == WRONG else record.PASSED,
                detail={"judged": row["judged"], "dwelling": row["on"]["dwelling"]},
            )
    for key, row in sorted((product.get("regression") or {}).items()):
        changed = [c for c, e in row.items() if not e["asked"] and not all(e["same"].values())]
        rec.case(
            f"regression:{key}",
            record.FAILED if changed else record.PASSED,
            kind="regression",
            detail={c: {"asked": e["asked"], "tied": e["tied"]} for c, e in row.items()},
        )
    _write(args.out / "pin_dwelling.json", doc)
    print(json.dumps(doc, indent=1))
    rec.finish(
        {
            "houses": doc["houses"],
            "product": doc["product"],
            "regression": doc["regression"],
        }
    )
    return 0


def _tally(items: Sequence[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals.pin_dwelling", description=__doc__)
    p.add_argument(
        "stage",
        choices=(
            "cases",
            "records",
            "extend",
            "complete",
            "pictures",
            "rules",
            "product",
            "sweep",
            "timing",
            "report",
        ),
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source", type=Path, help="section 177's run directory (cases)")
    p.add_argument("--only", default="", help="house ids, comma-separated (pictures)")
    p.add_argument("--again", action="store_true")
    p.add_argument("--heldout", action="store_true", help="pictures of the held-out set")
    p.add_argument("--parts", default="", help="product: refused,heldout,regression")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.stage == "cases":
        return run_cases(args)
    if args.stage == "records":
        return asyncio.run(run_records(args))
    if args.stage == "extend":
        return asyncio.run(run_extend(args))
    if args.stage == "complete":
        return asyncio.run(run_complete(args))
    if args.stage == "pictures":
        return asyncio.run(run_pictures(args))
    if args.stage == "rules":
        return run_rules(args)
    if args.stage == "timing":
        return asyncio.run(run_timing(args))
    if args.stage == "sweep":
        return asyncio.run(run_sweep(args))
    if args.stage == "product":
        return asyncio.run(run_product(args))
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
