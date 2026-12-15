"""``python -m evals.address_pins``: where a typed address puts the pin, and which building the
product then measures (EVAL_REPORT 140).

Every measuring test before this one (sections 105, 128 to 135) put the pin at the building's
centre. In the product the pin comes from the address the engineer types: the capture's
search places it (``source: search``), the engineer confirms it, and the public-records gather
reads the parcel and the lidar around wherever it is. This harness scores that link, on the
houses of the lidar coverage run (section 130: 199 houses drawn by population, each with its
federal footprint and a pin inside it), in stages that can each be run alone:

``label``
    The truth. A house's building is its USA Structures footprint (section 130 chose it). Its
    street address is the address on record *for that footprint*, from two sources that are
    not geocoders: the USDOT National Address Database (NAD) points that lie inside the
    footprint, and the address USA Structures itself attaches to the footprint (``PROP_ADDR``:
    ORNL conflated it from NAD's 2023 points, OpenAddresses and state sources, so it is not
    independent of NAD, and the two are reported apart). Where the product's registry has an
    open parcel layer, the parcel under the footprint gives a third reading (its site
    address), from the county's own roll. A house whose footprint has no address on record is
    not labelled: that share is itself a result (no source can type it). The typed line is
    ``<number> <street>, <city>, <state> <zip>`` as the source spells it.

``geocode``
    Each free geocoder's pin for the typed line: the US Census geocoder (street-range
    interpolation, one batch), Nominatim (OpenStreetMap; one request a second, as its policy
    asks) and the NAD address point found for the typed number and street near the first
    geocoder's pin (NAD cannot be searched by street alone: such a query runs 55 s and fails).
    Seconds and answers are kept per source; nothing is paid.

``earth``
    The product's own search: the capture's search page (:func:`basis.capture.camera.
    search_address`) loaded in the capture's browser, the camera it lands on read exactly as
    :meth:`basis.capture.runner.CaptureRunner._locate` reads it. It runs at the capture's own
    caps (``CAPTURE_LOADS_PER_HOUR`` 6, ``CAPTURE_LOADS_PER_DAY`` 30), so it covers a sample.

``product``
    From every pin (each source's, and the centre pin as the baseline): the parcel the gather
    finds there, the area it reads (the parcel plus 10 m, else 80 m square), the lidar read and
    shell derived with the product's defaults, the footprint the size check compares with, and
    the rows :func:`basis.domain.measure_drafts.exterior_drafts` drafts. The drafted roof is
    then named: the house (overlap with its footprint 0.5 or more, the ISPRS rule), another
    building (0.5 or more with a neighbour's footprint), or no building on record.

``fixes``
    Ways to tie a typed address to one building, each scored from the same pins: the pin as
    geocoded; snapped to the footprint that holds it or is nearest within a radius; snapped
    through the parcel whose site address is the typed one; the address point first with the
    geocoder as fallback; and combinations. A pin that cannot be tied to one building is
    refused with a reason, never guessed.

``variants``
    The edge cases a typed line brings: the street type abbreviated, a letter wrong, the
    direction dropped, a unit added, no ZIP, a rural route and a post office box.

``pictures`` draws the pins, the footprints and the drafted roofs; ``report`` writes
``address_pins.md`` and ``.json`` with an eval-run record.

Public data only. The houses are private homes, so their addresses, pins, footprints and points
are written under the private data directory and never to the repository; parcel owners are
never kept. Requests carry a generic User-Agent with no name, e-mail or project.

Usage (from ``backEnd/``)::

    uv run python -m evals.address_pins label --out DIR --coverage RUN
    uv run python -m evals.address_pins geocode --out DIR
    uv run python -m evals.address_pins earth --out DIR --n 30
    uv run python -m evals.address_pins product --out DIR --coverage RUN
    uv run python -m evals.address_pins fixes --out DIR
    uv run python -m evals.address_pins variants --out DIR
    uv run python -m evals.address_pins pictures --out DIR
    uv run python -m evals.address_pins report --out DIR
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import math
import os
import random
import re
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx
import numpy as np

from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import datum, lidar, parcels, registry, shell, structures
from basis.geo import pin_check as pc
from basis.geo.gather import LIDAR_MARGIN_M, LIDAR_NO_PARCEL_HALF_M
from basis.geo.geometry import ellipsoid_area_m2, geojson_bounds, point_in_ring, to_mercator
from basis.geo.http import PoliteClient, SourceError
from evals import measure_points, record
from evals import outline_eval as oe
from evals import site_truth as st

COMPONENT: Final = "address_pins"
VERSION: Final = "v1"
SEED: Final = 140
#: Generic: no name, e-mail or project (the brief's rule for every public request).
USER_AGENT: Final = "address-pin-eval/1.0"
CENSUS_BATCH: Final = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
CENSUS_ONE: Final = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
CENSUS_BENCHMARK: Final = "Public_AR_Current"
NOMINATIM: Final = "https://nominatim.openstreetmap.org/search"
STRUCTURES_URL: Final = structures.URL
STRUCTURE_LABEL_FIELDS: Final = "OCC_CLS,PRIM_OCC,PROP_ADDR,PROP_CITY,PROP_ST,PROP_ZIP,OUTBLDG"
NEIGHBOUR_RADIUS_M: Final = 150
SAME_BUILDING_IOU: Final = 0.5
LABELS: Final = ("siding", "roof", "gutter")
MAX_NODES: Final = 64  # Settings.geo_lidar_max_nodes' default
#: The sources scored, in report order. ``centre`` is the baseline the earlier sections used.
SOURCES: Final = ("centre", "earth", "census", "nominatim", "nad")
LonLat = tuple[float, float]

#: Full state names (USA Structures' ``PROP_ST``) to postal abbreviations.
STATE_ABBR: Final[dict[str, str]] = {
    name.upper(): code
    for code, name in (
        pair.split(":")
        for pair in (
            "AL:Alabama AK:Alaska AZ:Arizona AR:Arkansas CA:California CO:Colorado "
            "CT:Connecticut DE:Delaware DC:District_of_Columbia FL:Florida GA:Georgia HI:Hawaii "
            "ID:Idaho IL:Illinois IN:Indiana IA:Iowa KS:Kansas KY:Kentucky LA:Louisiana ME:Maine "
            "MD:Maryland MA:Massachusetts MI:Michigan MN:Minnesota MS:Mississippi MO:Missouri "
            "MT:Montana NE:Nebraska NV:Nevada NH:New_Hampshire NJ:New_Jersey NM:New_Mexico "
            "NY:New_York NC:North_Carolina ND:North_Dakota OH:Ohio OK:Oklahoma OR:Oregon "
            "PA:Pennsylvania RI:Rhode_Island SC:South_Carolina SD:South_Dakota TN:Tennessee "
            "TX:Texas UT:Utah VT:Vermont VA:Virginia WA:Washington WV:West_Virginia "
            "WI:Wisconsin WY:Wyoming PR:Puerto_Rico"
        ).split()
    )
    for name in [name.replace("_", " ")]
}


class EvalClient(PoliteClient):
    """The product's polite client (one request a second per host, timeouts, retries), with a
    generic User-Agent in place of the product's own."""

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self.transport,
                timeout=httpx.Timeout(self.timeout_s, connect=min(10.0, self.timeout_s)),
                headers={"User-Agent": USER_AGENT},
                follow_redirects=True,
            )
        return self._client


# ------------------------------------------------------------------ small geometry


def ground_m(a: LonLat, b: LonLat) -> float:
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    east = math.radians(b[0] - a[0]) * 6_371_008.8 * k
    north = math.radians(b[1] - a[1]) * 6_371_008.8
    return math.hypot(east, north)


def ring_of(value: Sequence[Sequence[float]]) -> list[LonLat]:
    ring = [(float(p[0]), float(p[1])) for p in value]
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring = ring[:-1]
    return ring


def iou(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]], at: LonLat) -> float:
    return oe.iou(oe.local_ring(a, at[0], at[1]), oe.local_ring(b, at[0], at[1]))


# ------------------------------------------------------------------ the typed line


def typed_line(number: str, street: str, city: str | None, state: str, zip_code: str | None) -> str:
    """``<number> <street>, <city>, <state> <zip>``: what an engineer types."""
    head = f"{number} {street}".strip()
    parts = [head]
    if city:
        parts.append(city)
    parts.append(f"{state} {zip_code}".strip() if zip_code else state)
    return ", ".join(p for p in parts if p)


def nad_line(props: Mapping[str, Any]) -> dict[str, Any] | None:
    """The typed line of one NAD point, from NAD's own fields, or ``None`` without a number
    and a street."""
    number = str(props.get("AddNo_Full") or "").strip()
    street = str(props.get("StNam_Full") or "").strip()
    if not number or not street:
        return None
    city = str(props.get("Post_City") or "").strip()
    if not city or city.upper() == "NOT STATED":
        city = str(props.get("Inc_Muni") or "").strip()
    if city.upper() == "NOT STATED":
        city = ""
    state = str(props.get("State") or "").strip().upper()
    zip_code = str(props.get("Zip_Code") or "").strip() or None
    unit = str(props.get("Unit") or "").strip() or None
    return {
        "number": number,
        "street": street,
        "city": city.title() if city.isupper() else city,
        "state": state,
        "zip": zip_code,
        "unit": unit,
        "line": typed_line(
            number, street, city.title() if city.isupper() else city, state, zip_code
        ),
        "key": pc.address_key(number, street),
        "placement": props.get("Placement"),
    }


def structure_line(props: Mapping[str, Any]) -> dict[str, Any] | None:
    """The typed line of a USA Structures footprint's ``PROP_*`` fields, or ``None``."""
    address = str(props.get("PROP_ADDR") or "").strip()
    found = re.match(r"^(\d+[A-Z]?(?:-\d+)?)\s+(.+)$", address, re.IGNORECASE)
    if found is None:
        return None
    number, street = found[1], found[2].strip()
    city = str(props.get("PROP_CITY") or "").strip().title()
    state_name = str(props.get("PROP_ST") or "").strip().upper()
    state = STATE_ABBR.get(state_name, state_name[:2])
    zip_code = str(props.get("PROP_ZIP") or "").strip()[:5] or None
    street = street.title()
    return {
        "number": number,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "unit": None,
        "line": typed_line(number, street, city, state, zip_code),
        "key": pc.address_key(number, street),
    }


def choose_label(
    nad_inside: Sequence[Mapping[str, Any]], prop: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The house's typed address and where it came from.

    One distinct NAD address inside the footprint: that one (``nad``; ``nad+structures`` when
    USA Structures attaches the same number and street). Several: a building with more than one
    address (a duplex, flats): USA Structures' one when it is among them, else the most
    frequent, tagged ``several_addresses``. None: USA Structures' (``structures``). Neither:
    unlabelled."""
    lines = [p for p in nad_inside if p.get("key")]
    keys = Counter(str(p["key"]) for p in lines)
    tags: list[str] = []
    if any(p.get("unit") for p in lines):
        tags.append("units")
    chosen: Mapping[str, Any] | None = None
    source = None
    if len(keys) == 1:
        chosen = (
            next(p for p in lines if p.get("unit") is None)
            if any(p.get("unit") is None for p in lines)
            else lines[0]
        )
        source = "nad"
    elif len(keys) > 1:
        tags.append("several_addresses")
        if prop is not None and prop["key"] in keys:
            chosen = next(p for p in lines if p["key"] == prop["key"])
        else:
            top = keys.most_common(1)[0][0]
            chosen = next(p for p in lines if p["key"] == top)
        source = "nad"
    elif prop is not None:
        chosen, source = prop, "structures"
    if chosen is None:
        return {"source": None, "tags": tags}
    agrees = None
    if prop is not None and source == "nad":
        agrees = prop["key"] == chosen["key"]
        if agrees:
            source = "nad+structures"
        elif pc.address_key(chosen["number"], chosen["street"], directions=False) == (
            pc.address_key(prop["number"], prop["street"], directions=False)
        ):
            tags.append("structures_drops_direction")
    label = {k: chosen.get(k) for k in ("number", "street", "city", "state", "zip", "line", "key")}
    label["unit"] = None  # the typed line is the building's; a unit is a variant (``variants``)
    return {"source": source, "tags": tags, "structures_agrees": agrees, **label}


def nice(text: str | None) -> str:
    """A recorded name as a person types it: ``EXAMPLE Place`` -> ``Example Place``,
    ``26TH`` -> ``26th``."""
    if not text:
        return ""
    words = []
    for w in text.split():
        if re.fullmatch(r"\d+[A-Za-z]+", w):
            words.append(w.lower())
        elif w.isupper() or w.islower():
            words.append(w.capitalize())
        else:
            words.append(w)
    return " ".join(words)


def typed(label: Mapping[str, Any]) -> str:
    """The house's typed line, as an engineer would type it."""
    return typed_line(
        str(label["number"]),
        nice(label["street"]),
        nice(label.get("city")),
        label["state"],
        label.get("zip"),
    )


# ------------------------------------------------------------------ the public queries


async def arcgis(client: PoliteClient, url: str, params: Mapping[str, str | int | float]) -> Any:
    answer = (await client.get(url, {"where": "1=1", "f": "geojson", **params})).json()
    if not isinstance(answer, dict) or "error" in answer or "features" not in answer:
        raise SourceError(E.GEO_SOURCE_BAD_RESPONSE, f"{str(answer)[:200]}", url=url)
    return [f for f in answer["features"] if isinstance(f, dict)]


def point_params(at: LonLat, radius_m: float, fields: str) -> dict[str, str | int | float]:
    return {
        "geometry": f"{at[0]},{at[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": fields,
        "outSR": "4326",
    }


async def nad_near(
    client: PoliteClient, at: LonLat, radius_m: float, *, number: str | None = None
) -> list[dict[str, Any]]:
    """NAD points within ``radius_m`` of ``at`` (only house ``number`` when given)."""
    params = point_params(at, radius_m, "*")
    if number is not None:
        digits = re.sub(r"\D", "", number.split("-")[0])
        if not digits:
            return []
        params["where"] = f"Add_Number = {int(digits)}"
    features = await arcgis(client, pc.NAD_URL, params)
    out = []
    for f in features:
        coords = (f.get("geometry") or {}).get("coordinates")
        line = nad_line(f.get("properties") or {})
        if not coords or line is None:
            continue
        out.append({**line, "lonlat": [float(coords[0]), float(coords[1])]})
    return out


async def structures_near(
    client: PoliteClient, at: LonLat, radius_m: float
) -> list[dict[str, Any]]:
    """USA Structures footprints within ``radius_m``: ring, area, occupancy, address."""
    features = await arcgis(
        client, STRUCTURES_URL, point_params(at, radius_m, STRUCTURE_LABEL_FIELDS)
    )
    out = []
    for f in features:
        props = f.get("properties") or {}
        for ring in structures.outer_rings(f.get("geometry")):
            out.append(
                {
                    "ring": [list(p) for p in ring],
                    "area_m2": round(ellipsoid_area_m2([ring]), 1),
                    "occupancy_class": props.get("OCC_CLS"),
                    "occupancy": props.get("PRIM_OCC"),
                    "outbuilding": props.get("OUTBLDG"),
                    "address": structure_line(props),
                }
            )
    return out


def same_ring(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> bool:
    ra, rb = ring_of(a), ring_of(b)
    if not ra or not rb:
        return False
    at = st.centroid(ra)
    return iou(ra, rb, at) > 0.95


def parcel_record(p: parcels.Parcel) -> dict[str, Any]:
    """A parcel as the harness keeps it: no owner, ever."""
    return {
        "source": p.source_id,
        "parcel_id": p.parcel_id,
        "under_pin": p.under_pin,
        "address": p.address,
        "area_m2": round(p.area_m2, 1),
        "geometry": p.geometry,
    }


async def parcel_at(
    client: PoliteClient, sources: Sequence[registry.Source], at: LonLat
) -> tuple[list[dict[str, Any]], str | None, float]:
    """The gather's parcel step at ``at`` (:meth:`basis.geo.gather.Gatherer._parcels`): the
    first covering layer that answers. ``(parcels, failure code, seconds)``."""
    layers = registry.covering(sources, at[1], at[0], "parcels")
    layers = [s for s in layers if s.protocol == "arcgis-feature"]
    started = time.monotonic()
    failure = None
    for source in layers:
        try:
            got = await parcels.parcels_at(client, source, at[1], at[0])
        except SourceError as exc:
            failure = exc.code
            continue
        if got:
            return [parcel_record(p) for p in got], None, time.monotonic() - started
    return [], failure, time.monotonic() - started


# ------------------------------------------------------------------ files


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def houses_of(coverage: Path) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for folder in sorted((coverage / "houses").glob("h*")):
        if (folder / "house.json").is_file():
            out.append((folder.name, _read(folder / "house.json")))
    return out


# ------------------------------------------------------------------ label


async def label_house(
    client: PoliteClient, sources: Sequence[registry.Source], house: Mapping[str, Any]
) -> dict[str, Any]:
    ring = ring_of(house["ring"])
    centre = (float(house["pin"][0]), float(house["pin"][1]))
    started = time.monotonic()
    radius = max(ground_m(centre, p) for p in ring) + 5
    nad = await nad_near(client, centre, radius)
    inside = [p for p in nad if point_in_ring(p["lonlat"][0], p["lonlat"][1], ring)]
    near = await structures_near(client, centre, NEIGHBOUR_RADIUS_M)
    own = [s for s in near if same_ring(s["ring"], ring)]
    prop = own[0]["address"] if own else None
    label = choose_label(inside, prop)
    found, failure, _ = await parcel_at(client, sources, centre)
    under = next((p for p in found if p["under_pin"]), None)
    parcel_key = None
    if under is not None and under.get("address"):
        parsed = pc.split_line(str(under["address"]))
        parcel_key = None if parsed is None else pc.address_key(*parsed)
    parcel_agrees = (
        None if parcel_key is None or label.get("key") is None else parcel_key == label["key"]
    )
    return {
        "label": label,
        "nad_inside": inside,
        "nad_near": len(nad),
        "structures_address": prop,
        "own_found": bool(own),
        "neighbours": near,
        "parcel": under,
        "parcel_failure": failure,
        "parcel_agrees": parcel_agrees,
        "seconds": round(time.monotonic() - started, 2),
    }


async def run_label(args: argparse.Namespace) -> int:
    client = EvalClient(host_interval_s=args.interval_s)
    sources = registry.load()
    done = 0
    try:
        for hid, house in houses_of(args.coverage):
            path = args.out / "houses" / hid / "label.json"
            if path.is_file() and not args.again:
                continue
            try:
                got = await label_house(client, sources, house)
            except SourceError as exc:
                got = {"failed": exc.code, "detail": exc.detail[:200]}
            _write(path, {"house": hid, "state": house_state(args.coverage, hid), **got})
            done += 1
            lab = got.get("label") or {}
            print(hid, lab.get("source"), lab.get("line"), got.get("parcel_agrees"), flush=True)
    finally:
        await client.aclose()
    print(f"labelled {done}")
    return 0


def house_state(coverage: Path, hid: str) -> str | None:
    path = coverage / "houses" / hid / "result.json"
    return _read(path).get("state") if path.is_file() else None


# ------------------------------------------------------------------ geocode


def labelled(out: Path) -> list[tuple[str, dict[str, Any]]]:
    rows = []
    for path in sorted((out / "houses").glob("h*/label.json")):
        doc = _read(path)
        if (doc.get("label") or {}).get("line"):
            rows.append((path.parent.name, doc))
    return rows


def census_csv(rows: Sequence[tuple[str, Mapping[str, Any]]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    for rid, label in rows:
        street = f"{label['number']} {nice(label['street'])}"
        writer.writerow(
            [rid, street, nice(label.get("city")), label["state"], label.get("zip") or ""]
        )
    return buf.getvalue().encode()


def parse_census_batch(text: str) -> dict[str, dict[str, Any]]:
    """The batch answer: ``id -> {match, exact, matched, lonlat, tiger_line, side}``."""
    out: dict[str, dict[str, Any]] = {}
    for row in csv.reader(io.StringIO(text)):
        if not row:
            continue
        rid = row[0]
        match = row[2] if len(row) > 2 else ""
        item: dict[str, Any] = {"match": match == "Match", "status": match}
        if match == "Match" and len(row) >= 8:
            lon, lat = (float(v) for v in row[5].split(","))
            item.update(
                exact=row[3] == "Exact",
                matched=row[4],
                lonlat=[lon, lat],
                tiger_line=row[6],
                side=row[7],
            )
        out[rid] = item
    return out


async def census_batch(
    rows: Sequence[tuple[str, Mapping[str, Any]]],
) -> tuple[dict[str, Any], float]:
    started = time.monotonic()
    async with httpx.AsyncClient(timeout=600, headers={"User-Agent": USER_AGENT}) as http:
        answer = await http.post(
            CENSUS_BATCH,
            data={"benchmark": CENSUS_BENCHMARK},
            files={"addressFile": ("addresses.csv", census_csv(rows), "text/csv")},
        )
    answer.raise_for_status()
    return parse_census_batch(answer.text), time.monotonic() - started


def nominatim_kind(hit: Mapping[str, Any]) -> str:
    """What a Nominatim answer is: ``building`` (an OSM building carrying the address),
    ``address_point`` (an address node), ``interpolation`` (a TIGER range or an OSM address
    interpolation line), ``street`` (no house number: not a match) or ``other``."""
    category = str(hit.get("category") or hit.get("class") or "")
    kind = str(hit.get("type") or "")
    osm_type = str(hit.get("osm_type") or "")
    address = hit.get("address") or {}
    if category == "building":
        return "building"
    if category == "place" and kind == "house":
        return "address_point" if osm_type == "node" else "interpolation"
    if category == "highway" or not address.get("house_number"):
        return "street"
    return "other"


async def nominatim(client: PoliteClient, line: str) -> dict[str, Any]:
    started = time.monotonic()
    got = (
        await client.get(
            NOMINATIM,
            {
                "q": line,
                "format": "jsonv2",
                "addressdetails": "1",
                "limit": "1",
                "countrycodes": "us",
            },
        )
    ).json()
    seconds = time.monotonic() - started
    if not isinstance(got, list) or not got:
        return {"match": False, "seconds": round(seconds, 2)}
    hit = got[0]
    kind = nominatim_kind(hit)
    return {
        "match": kind != "street",
        "kind": kind,
        "lonlat": [float(hit["lon"]), float(hit["lat"])],
        "display": hit.get("display_name"),
        "seconds": round(seconds, 2),
    }


async def nad_lookup(
    client: PoliteClient, label: Mapping[str, Any], first: LonLat | None
) -> dict[str, Any]:
    """The NAD address point for the typed number and street near a first pin
    (:func:`basis.geo.pin_check.address_point`'s rule, run on the harness' client)."""
    if first is None:
        return {"match": False, "why": "no first pin to look near"}
    started = time.monotonic()
    found = await pc.address_point(client, str(label["number"]), str(label["street"]), first)
    seconds = round(time.monotonic() - started, 2)
    if found.point is None:
        return {
            "match": False,
            "why": found.why,
            "seconds": seconds,
            "candidates": found.candidates,
        }
    return {
        "match": True,
        "lonlat": list(found.point),
        "placement": found.placement,
        "candidates": found.candidates,
        "seconds": seconds,
    }


async def run_geocode(args: argparse.Namespace) -> int:
    rows = labelled(args.out)
    pins_path = args.out / "pins.json"
    pins: dict[str, dict[str, Any]] = _read(pins_path) if pins_path.is_file() else {}
    todo = [(hid, doc) for hid, doc in rows if args.again or "census" not in pins.get(hid, {})]
    if todo:
        answers, seconds = await census_batch([(hid, doc["label"]) for hid, doc in todo])
        per = seconds / len(todo)
        for hid, _ in todo:
            entry = {
                **answers.get(hid, {"match": False}),
                "seconds": round(per, 3),
                "batch": {"rows": len(todo), "seconds": round(seconds, 2)},
            }
            pins.setdefault(hid, {})["census"] = entry
            _write(pins_path, _merge_pins(pins_path, hid, "census", entry))
        matched = sum(1 for hid, _ in todo if answers.get(hid, {}).get("match"))
        print(f"census: {matched} of {len(todo)} in {seconds:.1f} s")
    client = EvalClient(host_interval_s=max(1.05, args.interval_s))
    try:
        for hid, doc in rows:
            entry = pins.setdefault(hid, {})
            if "nominatim" not in entry or args.again:
                try:
                    entry["nominatim"] = await nominatim(client, typed(doc["label"]))
                except SourceError as exc:
                    entry["nominatim"] = {"match": False, "failed": exc.code}
                _write(pins_path, _merge_pins(pins_path, hid, "nominatim", entry["nominatim"]))
            if "nad" not in entry or args.again:
                first = None
                for name in ("census", "nominatim"):
                    if entry.get(name, {}).get("match"):
                        first = tuple(entry[name]["lonlat"])
                        entry["nad_first"] = name
                        break
                try:
                    entry["nad"] = await nad_lookup(client, doc["label"], first)
                except SourceError as exc:
                    entry["nad"] = {"match": False, "failed": exc.code}
                entry["nad"]["first"] = entry.get("nad_first")
                _write(pins_path, _merge_pins(pins_path, hid, "nad", entry["nad"]))
            print(
                hid,
                {k: v.get("match") for k, v in entry.items() if isinstance(v, dict)},
                flush=True,
            )
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ earth (the product's search)


async def run_earth(args: argparse.Namespace) -> int:
    """The product's search, at the capture's caps: one page load at least ``--spacing-s``
    apart (600 s: six an hour), at most ``--n`` loads (``CAPTURE_LOADS_PER_DAY`` is 30)."""
    from basis.capture.camera import found_nothing, parse, search_address
    from basis.capture.playwright_browser import playwright_factory
    from basis.config import Settings

    settings = Settings()
    rows = labelled(args.out)
    pins_path = args.out / "pins.json"
    pins: dict[str, dict[str, Any]] = _read(pins_path) if pins_path.is_file() else {}
    order = sample_for_earth(rows, pins, args.n)
    factory = playwright_factory(settings)
    loads = 0
    for hid in order:
        if "earth" in pins.get(hid, {}):
            continue
        if loads >= args.n:
            break
        doc = dict(rows)[hid]
        started = time.monotonic()
        entry: dict[str, Any]
        try:
            async with factory() as browser:
                await browser.load(search_address(typed(doc["label"])))
                await browser.settle(settings.capture_settle_s)
                landed = await browser.current()
                camera = parse(landed.url)
                label = await browser.place_label()
            if camera is None or found_nothing(camera):
                entry = {"match": False, "why": "the page named no place"}
            else:
                entry = {"match": True, "lonlat": [camera.lon, camera.lat], "place": label}
        except Exception as exc:  # the browser's own failures are recorded, not raised
            entry = {"match": False, "failed": f"{type(exc).__name__}: {str(exc)[:200]}"}
        entry["seconds"] = round(time.monotonic() - started, 1)
        entry["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        pins.setdefault(hid, {})["earth"] = entry
        _write(pins_path, _merge_pins(pins_path, hid, "earth", entry))
        loads += 1
        print(hid, entry, flush=True)
        if loads < args.n:
            await asyncio.sleep(args.spacing_s * (0.9 + 0.2 * random.random()))
    return 0


def _merge_pins(path: Path, hid: str, name: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    """Re-read the pins file before writing one source's entry (another stage may write it)."""
    pins: dict[str, Any] = _read(path) if path.is_file() else {}
    pins.setdefault(hid, {})[name] = dict(entry)
    return pins


def sample_for_earth(
    rows: Sequence[tuple[str, Mapping[str, Any]]], pins: Mapping[str, Any], n: int
) -> list[str]:
    """The labelled houses in a seeded random order: the first ``n`` are a simple random
    sample of them, so the search's rates estimate the whole set's."""
    del pins, n
    ids = [hid for hid, _ in rows]
    rng = random.Random(SEED)
    rng.shuffle(ids)
    return ids


# ------------------------------------------------------------------ product


@dataclass(frozen=True, slots=True)
class Read:
    points: shell.ShellPoints | None
    project: str | None
    seconds: float
    nodes: int
    bytes: int
    code: str | None


def product_box(
    found: Sequence[Mapping[str, Any]], at: LonLat
) -> tuple[float, float, float, float]:
    """The area the gather reads (:meth:`basis.geo.gather.Gatherer._lidar`): the parcel under
    the pin's bounds plus ``LIDAR_MARGIN_M``, else ``LIDAR_NO_PARCEL_HALF_M`` each way."""
    under = [p for p in found if p.get("under_pin")]
    if under:
        w, s, e, n = geojson_bounds(under[0]["geometry"])
        pad = lidar.box_around((w + e) / 2, (s + n) / 2, LIDAR_MARGIN_M)
        grow = (pad[2] - pad[0]) / 2, (pad[3] - pad[1]) / 2
        return (w - grow[0], s - grow[1], e + grow[0], n + grow[1])
    return lidar.box_around(at[0], at[1], LIDAR_NO_PARCEL_HALF_M)


def box_key(box: Sequence[float]) -> str:
    return hashlib.sha1(",".join(f"{v:.7f}" for v in box).encode()).hexdigest()[:16]


async def read_box(client: PoliteClient, cache: Path, at: LonLat, box: Sequence[float]) -> Read:
    """The product's lidar read of ``box`` (:func:`basis.geo.shell.read_points`), cached by the
    box: two pins whose gathers read the same area share it."""
    folder = cache / box_key(box)
    if (folder / "points.json").is_file():
        meta = _read(folder / "points.json")
        if meta.get("code") is not None or meta.get("empty"):
            return Read(None, meta.get("project"), meta["seconds"], 0, 0, meta.get("code"))
        return Read(
            measure_points.load_points(folder),
            meta["project"],
            meta["seconds"],
            meta["nodes"],
            meta["bytes"],
            None,
        )
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        got = await shell.read_points(client, at[0], at[1], tuple(box), max_nodes=MAX_NODES)  # type: ignore[arg-type]
    except SourceError as exc:
        seconds = round(time.monotonic() - started, 2)
        if exc.code not in (E.GEO_SOURCE_HTTP, E.GEO_SOURCE_TIMEOUT):
            _write(folder / "points.json", {"code": exc.code, "seconds": seconds, "box": list(box)})
        return Read(None, None, seconds, 0, 0, exc.code)
    seconds = round(time.monotonic() - started, 2)
    if got is None:
        _write(folder / "points.json", {"empty": True, "seconds": seconds, "box": list(box)})
        return Read(None, None, seconds, 0, 0, E.GEO_NO_LIDAR)
    measure_points.save_points(folder, got)
    _write(
        folder / "points.json",
        {
            "project": got.project,
            "nodes": got.nodes,
            "bytes": got.bytes,
            "seconds": seconds,
            "box": list(box),
        },
    )
    return Read(got.points, got.project, seconds, got.nodes, got.bytes, None)


def name_building(
    roof: Sequence[Sequence[float]] | None,
    house: Sequence[Sequence[float]],
    neighbours: Sequence[Mapping[str, Any]],
    at: LonLat,
) -> tuple[str, float, float]:
    """``(which, overlap with the house, best overlap with another footprint)``: ``house``,
    ``other`` (another footprint on record), ``none`` (no footprint on record matches) or
    ``no_roof``."""
    if not roof or len(roof) < 3:
        return "no_roof", 0.0, 0.0
    own = iou(roof, house, at)
    other = 0.0
    for n in neighbours:
        if same_ring(n["ring"], house):
            continue
        if ground_m(st.centroid(ring_of(n["ring"])), at) > 400:
            continue
        other = max(other, iou(roof, n["ring"], at))
    if own >= SAME_BUILDING_IOU:
        return "house", own, other
    if other >= SAME_BUILDING_IOU:
        return "other", own, other
    return "none", own, other


def pin_place(
    pin: LonLat,
    house: Sequence[Sequence[float]],
    neighbours: Sequence[Mapping[str, Any]],
    parcel: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Where a pin lands: on the house, on another building, on no building; its distance to
    the house's outline and centre; inside the house's parcel or not (where one is known)."""
    ring = ring_of(house)
    on_house = point_in_ring(pin[0], pin[1], ring)
    on_other = False
    if not on_house:
        for n in neighbours:
            if same_ring(n["ring"], ring):
                continue
            if point_in_ring(pin[0], pin[1], ring_of(n["ring"])):
                on_other = True
                break
    place = "house" if on_house else "other_building" if on_other else "no_building"
    out = {
        "place": place,
        "to_outline_m": round(structures.outline_distance_m(pin, ring), 1),
        "to_centre_m": round(ground_m(pin, st.centroid(ring)), 1),
    }
    if parcel is not None:
        from basis.geo.geometry import point_in_geojson

        out["in_parcel"] = point_in_geojson(pin[0], pin[1], parcel["geometry"])
    return out


def score_from(
    points: shell.ShellPoints | None,
    project: str | None,
    pin: LonLat,
    box: Sequence[float],
    structure: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The shell and drafts from one pin, with the product's settings on ``main`` today
    (``GEO_LIDAR_DATUM=nad83``, ``GEO_SHELL_PIECES=one``, ``GEO_SHELL_OLD_CLASSES=read``,
    ``MEASURE_DRAFTS_CUT_ROOF=refuse``, ``MEASURE_DRAFTS_SIZE_CHECK=refuse``)."""
    if points is None:
        return {"outcome": "no_lidar", "labels": []}
    x0, y0 = to_mercator(box[0], box[1])
    x1, y1 = to_mercator(box[2], box[3])
    shift = datum.lidar_shift_m(pin[1], pin[0])
    drafted = shell.derive(
        points, pin[0], pin[1], (x0, y0, x1, y1), shift_m=shift, pieces="one", old_classes="read"
    )
    stored = shell.as_record(drafted)
    year = None if project is None else lidar.project_year(project)
    drafts, skipped = md.exterior_drafts(
        md.ShellSource(
            "address_pins", project, year, stored, dict(structure) if structure else None
        ),
        {},
        {},
        cut_roof="refuse",
        size_check="refuse",
    )
    labels = [label for label in LABELS if label in drafts]
    outcome = "drafted" if len(labels) == len(LABELS) else "partial" if labels else "refused"
    return {
        "outcome": outcome,
        "labels": labels,
        "skipped": {k: skipped[k] for k in LABELS if k in skipped},
        "shell_code": drafted.code,
        "pin_to_building_m": round(drafted.distance_m, 2),
        "roof_plan_m2": drafted.roof_plan_m2,
        "roof": [list(p) for p in drafted.roof_outline_lonlat],
        "reaches_box_edge": drafted.reaches_box_edge,
    }


async def product_from_pin(
    client: PoliteClient,
    sources: Sequence[registry.Source],
    cache: Path,
    pin: LonLat,
    house: Mapping[str, Any],
    label_doc: Mapping[str, Any],
) -> dict[str, Any]:
    started = time.monotonic()
    found, failure, parcel_s = await parcel_at(client, sources, pin)
    box = product_box(found, pin)
    structure: dict[str, Any]
    try:
        structure = (
            structures.as_record(s)
            if (s := await structures.structure_at(client, pin[0], pin[1]))
            else {
                "source": structures.SOURCE,
                "code": E.GEO_NO_STRUCTURE,
            }
        )
    except SourceError as exc:
        structure = {"source": structures.SOURCE, "code": exc.code}
    read = await read_box(client, cache, pin, box)
    scored = await asyncio.to_thread(score_from, read.points, read.project, pin, box, structure)
    which, own, other = name_building(
        scored.get("roof"), house["ring"], label_doc.get("neighbours") or [], pin
    )
    under = next((p for p in found if p["under_pin"]), None)
    house_parcel = label_doc.get("parcel")
    return {
        **scored,
        "pin": list(pin),
        "parcel": None
        if under is None
        else {"parcel_id": under["parcel_id"], "address": under.get("address")},
        "parcel_is_house_parcel": None
        if under is None or house_parcel is None
        else under["parcel_id"] == house_parcel["parcel_id"],
        "parcel_failure": failure,
        "box_lonlat": list(box),
        "box_m": [
            round(ground_m((box[0], box[1]), (box[2], box[1])), 1),
            round(ground_m((box[0], box[1]), (box[0], box[3])), 1),
        ],
        "structure_area_m2": structure.get("area_m2"),
        "structure_is_house": None
        if not isinstance(structure.get("outline"), list)
        else same_ring(list(structure["outline"]), house["ring"]),
        "measured": which,
        "iou_house": round(own, 3),
        "iou_other": round(other, 3),
        "lidar_seconds": read.seconds,
        "parcel_seconds": round(parcel_s, 2),
        "seconds": round(time.monotonic() - started, 2),
        "project": read.project,
        "lidar_code": read.code,
    }


def seed_reads(coverage: Path, cache: Path) -> int:
    """Put the coverage run's own reads (the centre pin's 80 m square) into the read cache,
    keyed by the same box, so the baseline is the very read section 130 scored."""
    seeded = 0
    for folder in sorted((coverage / "houses").glob("h*")):
        house_path, meta_path = folder / "house.json", folder / "points.json"
        result_path = folder / "result.json"
        if not (house_path.is_file() and meta_path.is_file() and (folder / "points.npz").is_file()):
            continue
        house, meta = _read(house_path), _read(meta_path)
        result = _read(result_path) if result_path.is_file() else {}
        target = cache / box_key(house["box_lonlat"])
        if (target / "points.json").is_file():
            continue
        target.mkdir(parents=True, exist_ok=True)
        (target / "points.npz").write_bytes((folder / "points.npz").read_bytes())
        _write(
            target / "points.json",
            {
                "project": meta["project"],
                "nodes": meta.get("nodes", 0),
                "bytes": meta.get("bytes", 0),
                "seconds": result.get("lidar_seconds", 0.0),
                "box": house["box_lonlat"],
                "seeded_from": str(folder),
            },
        )
        seeded += 1
    return seeded


def pins_for(hid: str, house: Mapping[str, Any], pins: Mapping[str, Any]) -> dict[str, LonLat]:
    out: dict[str, LonLat] = {"centre": (float(house["pin"][0]), float(house["pin"][1]))}
    for name in SOURCES[1:]:
        got = (pins.get(hid) or {}).get(name) or {}
        if got.get("match") and got.get("lonlat"):
            out[name] = (float(got["lonlat"][0]), float(got["lonlat"][1]))
    return out


def fix_pins(out: Path) -> dict[str, dict[str, LonLat]]:
    """The pins the fixes moved onto a building that is not the house, by house, named
    ``fix:<start>:<setup>``: the only fix pins whose product result is not the centre's."""
    fixes = _read(out / "fixes.json") if (out / "fixes.json").is_file() else {}
    got: dict[str, dict[str, LonLat]] = {}
    for hid, res in fixes.items():
        for start, per in res.items():
            for name, row in per.items():
                if isinstance(row, dict) and row.get("result") == "other" and row.get("pin"):
                    got.setdefault(hid, {})[f"fix:{start}:{name}"] = (
                        float(row["pin"][0]),
                        float(row["pin"][1]),
                    )
    return got


def check_pins(out: Path) -> dict[str, dict[str, LonLat]]:
    """The points the product's check moved each geocoder's pin to (``checks.json``, status
    ``moved``), by house, named ``check:<start>``: what ``CAPTURE_PIN_CHECK=move`` measures
    from."""
    checks = _read(out / "checks.json") if (out / "checks.json").is_file() else {}
    got: dict[str, dict[str, LonLat]] = {}
    for hid, per in checks.items():
        for start, row in per.items():
            if row.get("status") == "moved" and row.get("point"):
                got.setdefault(hid, {})[f"check:{start}"] = (
                    float(row["point"][0]),
                    float(row["point"][1]),
                )
    return got


async def run_product(
    args: argparse.Namespace, extra: Mapping[str, Mapping[str, LonLat]] | None = None
) -> int:
    """Every source's pin (and the centre) through the product's path. ``extra``: further
    pins by house and setup (the ``fixes`` stage's), scored the same way."""
    client = EvalClient(host_interval_s=args.interval_s)
    sources = registry.load()
    cache = args.out / "reads"
    print(f"seeded {seed_reads(args.coverage, cache)} reads from the coverage run", flush=True)
    pins_doc = _read(args.out / "pins.json") if (args.out / "pins.json").is_file() else {}
    houses = dict(houses_of(args.coverage))
    try:
        for hid, doc in labelled(args.out):
            path = args.out / "houses" / hid / "product.json"
            done: dict[str, Any] = _read(path) if path.is_file() else {}
            asked = dict(pins_for(hid, houses[hid], pins_doc))
            if extra is not None:
                asked = dict(extra.get(hid) or {})
            changed = False
            for name, pin in asked.items():
                if name in done and done[name].get("pin") == list(pin):
                    continue
                if (
                    name in done
                    and done[name].get("pin") is not None
                    and ground_m(tuple(done[name]["pin"]), pin) < 0.01
                ):
                    continue
                try:
                    done[name] = await product_from_pin(
                        client, sources, cache, pin, houses[hid], doc
                    )
                except SourceError as exc:
                    done[name] = {"outcome": "failed", "code": exc.code, "pin": list(pin)}
                done[name]["place"] = pin_place(
                    pin, houses[hid]["ring"], doc.get("neighbours") or [], doc.get("parcel")
                )
                changed = True
                print(
                    hid,
                    name,
                    done[name]["outcome"],
                    done[name].get("measured"),
                    done[name]["place"],
                    flush=True,
                )
            if changed:
                _write(path, done)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ fixes

#: The geocoders a fix starts from (the centre is the baseline, not a typed address).
STARTS: Final = ("earth", "census", "nominatim")
#: Snap radii and the ambiguity margin compared (``pick_building``'s ``radius_m``, ``margin_m``).
RADII: Final = (0.0, 10.0, 20.0, 30.0, 60.0)
MARGINS: Final = (0.0, 3.0)
NEAR_QUERY_M: Final = 100
#: The decision rule (:func:`basis.geo.pin_check.decide`) with each record on or off.
RULES: Final[dict[str, dict[str, Any]]] = {
    # The product's rule (``pin_check.PIN_DECIDES`` false): only a record ties a building.
    "rule_records_only": {"radius_m": 0.0, "margin_m": 3.0, "use_pin": False},
    # The same with the address point inside its building (no 10 m reach off it).
    "rule_records_only_point_inside": {
        "radius_m": 0.0,
        "margin_m": 3.0,
        "use_pin": False,
        "point_radius_m": 0.0,
        "point_margin_m": 0.0,
    },
    "rule_point_record": {"radius_m": 0.0, "margin_m": 3.0},
    "rule_point_record_pin": {"radius_m": 10.0, "margin_m": 3.0},
    "rule_point_pin": {"radius_m": 10.0, "margin_m": 3.0, "use_recorded_address": False},
    "rule_record_pin": {"radius_m": 10.0, "margin_m": 3.0, "use_address_point": False},
    "rule_point_record_pin30": {"radius_m": 30.0, "margin_m": 3.0},
    "rule_point_pin30": {"radius_m": 30.0, "margin_m": 3.0, "use_recorded_address": False},
}


def footprints_of(near: Sequence[Mapping[str, Any]]) -> list[pc.Footprint]:
    out = []
    for n in near:
        ring = tuple(ring_of(n["ring"]))
        if len(ring) < 3:
            continue
        address = n.get("address")
        out.append(
            pc.Footprint(
                ring,
                float(n["area_m2"]),
                address.get("key") if address else None,
                n.get("occupancy_class"),
            )
        )
    return out


def pin_key(pin: LonLat) -> str:
    return f"{pin[0]:.6f},{pin[1]:.6f}"


async def near_pin(
    client: PoliteClient, cache: dict[str, Any], pin: LonLat
) -> tuple[list[dict[str, Any]], float]:
    """USA Structures within :data:`NEAR_QUERY_M` of a pin (cached by the pin)."""
    key = pin_key(pin)
    if key in cache:
        return cache[key]["near"], cache[key]["seconds"]
    started = time.monotonic()
    near = await structures_near(client, pin, NEAR_QUERY_M)
    seconds = round(time.monotonic() - started, 2)
    cache[key] = {"near": near, "seconds": seconds}
    return near, seconds


def judge(pick: pc.BuildingPick, house: Sequence[Sequence[float]]) -> str:
    if pick.footprint is None:
        return "refused"
    return "house" if same_ring(pick.footprint.ring, house) else "other"


def tie_by_address(
    footprints: Sequence[pc.Footprint], key: str, at: LonLat, radius_m: float
) -> pc.BuildingPick:
    """The one footprint within ``radius_m`` whose attached address is the typed one."""
    hits = [
        f
        for f in footprints
        if f.address_key == key and pc.outline_distance_m(at, f.ring) <= radius_m
    ]
    if len(hits) == 1:
        return pc.BuildingPick(hits[0], pc.outline_distance_m(at, hits[0].ring))
    if not hits:
        return pc.BuildingPick(
            None, why="no footprint carries the typed address", code=E.GEO_PIN_NO_ADDRESS_POINT
        )
    return pc.BuildingPick(None, why=f"{len(hits)} footprints carry it", code=E.GEO_PIN_AMBIGUOUS)


def tie_by_parcel(
    footprints: Sequence[pc.Footprint], parcel: Mapping[str, Any] | None, key: str
) -> pc.BuildingPick:
    """The largest footprint inside the parcel under the pin, when that parcel's site address
    is the typed one."""
    from basis.geo.geometry import point_in_geojson

    if parcel is None:
        return pc.BuildingPick(
            None, why="no parcel layer answered at the pin", code=E.GEO_NO_PARCEL
        )
    parsed = pc.split_line(str(parcel.get("address") or ""))
    if parsed is None or pc.address_key(*parsed) != key:
        return pc.BuildingPick(
            None,
            why="the parcel at the pin is not the typed address's",
            code=E.GEO_PIN_OFF_BUILDING,
        )
    inside = [
        f
        for f in footprints
        if f.area_m2 >= pc.MIN_BUILDING_M2
        and point_in_geojson(*pc.interior_point(f.ring), parcel["geometry"])
    ]
    if not inside:
        return pc.BuildingPick(
            None, why="no building footprint inside the parcel", code=E.GEO_PIN_OFF_BUILDING
        )
    return pc.BuildingPick(max(inside, key=lambda f: f.area_m2), 0.0)


async def run_fixes(args: argparse.Namespace) -> int:
    """Every fix from every geocoder's pin, scored against the house; the product is then run
    from each pin a fix moves onto another building (a fix that lands on the house measures
    what the centre pin measured: the same interior point, so the same read)."""
    client = EvalClient(host_interval_s=args.interval_s)
    sources = registry.load()
    pins_doc = _read(args.out / "pins.json")
    houses = dict(houses_of(args.coverage))
    cache_path = args.out / "near_cache.json"
    cache: dict[str, Any] = _read(cache_path) if cache_path.is_file() else {}
    parcel_cache_path = args.out / "parcel_cache.json"
    parcel_cache: dict[str, Any] = _read(parcel_cache_path) if parcel_cache_path.is_file() else {}
    ap_path = args.out / "address_point_cache.json"
    ap_cache: dict[str, Any] = _read(ap_path) if ap_path.is_file() else {}
    rows: dict[str, Any] = {}
    try:
        for hid, doc in labelled(args.out):
            house = houses[hid]["ring"]
            key = doc["label"]["key"]
            got: dict[str, Any] = {}
            for start in STARTS:
                entry = (pins_doc.get(hid) or {}).get(start) or {}
                if not entry.get("match"):
                    got[start] = {"answered": False}
                    continue
                pin = (float(entry["lonlat"][0]), float(entry["lonlat"][1]))
                near, near_s = await near_pin(client, cache, pin)
                fps = footprints_of(near)
                res: dict[str, Any] = {
                    "answered": True,
                    "pin": list(pin),
                    "geocode_seconds": entry.get("seconds"),
                    "near_seconds": near_s,
                }
                res["as_geocoded"] = {
                    "result": "pin",
                    "place": pin_place(
                        pin, house, near + list(doc.get("neighbours") or []), doc.get("parcel")
                    )["place"],
                }
                for radius in RADII:
                    for margin in MARGINS:
                        if radius == 0.0 and margin:
                            continue
                        pick = pc.pick_building(fps, pin, radius_m=radius, margin_m=margin)
                        res[f"snap_{radius:g}_{margin:g}"] = _fix_row(pick, house)
                res["struct_address"] = _fix_row(tie_by_address(fps, key, pin, NEAR_QUERY_M), house)
                pkey = pin_key(pin)
                if pkey not in parcel_cache:
                    found, failure, seconds = await parcel_at(client, sources, pin)
                    under = next((p for p in found if p["under_pin"]), None)
                    parcel_cache[pkey] = {
                        "parcel": under,
                        "failure": failure,
                        "seconds": round(seconds, 2),
                    }
                pc_entry = parcel_cache[pkey]
                covered = bool(registry.covering(sources, pin[1], pin[0], "parcels"))
                res["parcel"] = {
                    **_fix_row(tie_by_parcel(fps, pc_entry["parcel"], key), house),
                    "covered": covered,
                    "seconds": pc_entry["seconds"],
                }
                label = doc["label"]
                apkey = f"{start}:{pin_key(pin)}"
                if apkey not in ap_cache:
                    t0 = time.monotonic()
                    try:
                        found_ap = await pc.address_point(
                            client, str(label["number"]), nice(label["street"]), pin
                        )
                        ap_cache[apkey] = {
                            "point": None if found_ap.point is None else list(found_ap.point),
                            "why": found_ap.why,
                            "code": found_ap.code,
                            "placement": found_ap.placement,
                            "candidates": found_ap.candidates,
                            "direction_dropped": found_ap.direction_dropped,
                            "seconds": round(time.monotonic() - t0, 2),
                        }
                    except SourceError as exc:
                        ap_cache[apkey] = {
                            "point": None,
                            "failed": exc.code,
                            "why": exc.detail[:100],
                        }
                apr = ap_cache[apkey]
                address = pc.AddressPoint(
                    None if apr.get("point") is None else (apr["point"][0], apr["point"][1]),
                    apr.get("why"),
                    apr.get("code"),
                    apr.get("placement"),
                    int(apr.get("candidates") or 0),
                    bool(apr.get("direction_dropped")),
                )
                union = list(fps)
                if address.point is not None:
                    if ground_m(pin, address.point) > NEAR_QUERY_M - 30:
                        far, _ = await near_pin(client, cache, address.point)
                        union = pc.merge_footprints(union, footprints_of(far))
                    res["nad_point"] = {
                        **_fix_row(
                            pc.pick_building(
                                union,
                                address.point,
                                radius_m=pc.POINT_RADIUS_M,
                                margin_m=pc.POINT_MARGIN_M,
                            ),
                            house,
                        ),
                        "placement": address.placement,
                        "to_pin_m": round(ground_m(pin, address.point), 1),
                    }
                    res["nad_point_inside"] = _fix_row(
                        pc.pick_building(union, address.point, radius_m=0.0, margin_m=0.0),
                        house,
                    )
                else:
                    res["nad_point"] = {
                        "result": "refused",
                        "why": apr.get("why") or apr.get("failed"),
                    }
                    res["nad_point_inside"] = dict(res["nad_point"])
                res["address_point_seconds"] = apr.get("seconds")
                for name, kwargs in RULES.items():
                    decision = pc.decide(pin, union, key, address, **kwargs)
                    row = _fix_row(
                        pc.BuildingPick(
                            decision.footprint, decision.moved_m, None, decision.why, decision.code
                        ),
                        house,
                    )
                    row.update(
                        status=decision.status, by=decision.by, disagreement=decision.disagreement
                    )
                    res[name] = row
                got[start] = res
            rows[hid] = got
            _write(cache_path, cache)
            _write(parcel_cache_path, parcel_cache)
            _write(ap_path, ap_cache)
            print(
                hid,
                {
                    s: {k: v.get("result") for k, v in r.items() if isinstance(v, dict)}
                    for s, r in got.items()
                    if r.get("answered")
                },
                flush=True,
            )
    finally:
        await client.aclose()
    _write(args.out / "fixes.json", rows)
    return 0


def _fix_row(pick: pc.BuildingPick, house: Sequence[Sequence[float]]) -> dict[str, Any]:
    out: dict[str, Any] = {"result": judge(pick, house)}
    if pick.footprint is not None:
        out["ring"] = [list(p) for p in pick.footprint.ring]
        out["pin"] = list(pc.interior_point(pick.footprint.ring))
        out["distance_m"] = None if pick.distance_m is None else round(pick.distance_m, 1)
    else:
        out["why"] = pick.why
        out["code"] = pick.code
        if pick.distance_m is not None:
            out["distance_m"] = round(pick.distance_m, 1)
    if pick.runner_up_m is not None:
        out["runner_up_m"] = round(pick.runner_up_m, 1)
    return out


# ------------------------------------------------------------------ variants
# The typed line's edge cases.

VARIANT_HOUSES: Final = 60


def abbreviate(street: str) -> str | None:
    """The street with its suffix in the other form (``Place`` <-> ``Pl``), or ``None``."""
    words = street.split()
    if len(words) < 2:
        return None
    last = words[-1].upper()
    if last in pc.SUFFIXES and pc.SUFFIXES[last] != last:
        return " ".join([*words[:-1], pc.SUFFIXES[last].capitalize()])
    longer = {v: k for k, v in pc.SUFFIXES.items() if len(k) > len(v)}
    if last in longer:
        return " ".join([*words[:-1], longer[last].capitalize()])
    return None


def misspell(street: str) -> str | None:
    """One letter of the street's longest word swapped with its neighbour (a typing slip)."""
    words = street.split()
    longest = max(range(len(words)), key=lambda i: (len(words[i]), -i))
    w = words[longest]
    if len(w) < 5 or not w.isalpha():
        return None
    w = w[:2] + w[3] + w[2] + w[4:]
    return " ".join([*words[:longest], w, *words[longest + 1 :]])


def drop_direction(street: str) -> str | None:
    words = street.split()
    if len(words) > 2 and words[0].upper() in pc.DIRECTIONS:
        return " ".join(words[1:])
    if len(words) > 2 and words[-1].upper() in pc.DIRECTIONS:
        return " ".join(words[:-1])
    return None


def variants_of(label: Mapping[str, Any]) -> dict[str, str]:
    """The typed line written the ways an engineer might write it. Each is ``None``-free."""
    number, street = str(label["number"]), nice(label["street"])
    city, state, zip_code = nice(label.get("city")), label["state"], label.get("zip")
    out = {"as_recorded": typed_line(number, street, city, state, zip_code)}
    if (a := abbreviate(street)) is not None:
        out["suffix_other_form"] = typed_line(number, a, city, state, zip_code)
    if (m := misspell(street)) is not None:
        out["misspelled"] = typed_line(number, m, city, state, zip_code)
    if (d := drop_direction(street)) is not None:
        out["no_direction"] = typed_line(number, d, city, state, zip_code)
    out["unit_added"] = typed_line(f"{number} {street} Apt 2", "", city, state, zip_code).replace(
        "  ", " "
    )
    if zip_code:
        out["no_zip"] = typed_line(number, street, city, state, None)
    out["po_box"] = typed_line("PO Box", "1234", city, state, zip_code)
    out["rural_route"] = typed_line("RR 2 Box", "15", city, state, zip_code)
    return out


async def run_variants(args: argparse.Namespace) -> int:
    rows = labelled(args.out)
    rng = random.Random(SEED)
    chosen = [r for r in rows]
    rng.shuffle(chosen)
    directional = [r for r in rows if drop_direction(nice(r[1]["label"]["street"])) is not None]
    picked = {hid: doc for hid, doc in chosen[:VARIANT_HOUSES]}
    picked.update({hid: doc for hid, doc in directional})
    houses = dict(houses_of(args.coverage))
    out_path = args.out / "variants.json"
    done: dict[str, Any] = _read(out_path) if out_path.is_file() else {}
    lines: list[tuple[str, str, str]] = []
    for hid, doc in picked.items():
        for name, line in variants_of(doc["label"]).items():
            lines.append((hid, name, line))
    todo = [x for x in lines if f"{x[0]}:{x[1]}" not in done or args.again]
    if todo:
        buf = io.StringIO()
        writer = csv.writer(buf)
        for hid, name, line in todo:
            parts = [p.strip() for p in line.split(",")]
            street, city = parts[0], parts[1] if len(parts) > 2 else ""
            tail = parts[-1].split()
            writer.writerow(
                [f"{hid}:{name}", street, city, tail[0], tail[1] if len(tail) > 1 else ""]
            )
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=600, headers={"User-Agent": USER_AGENT}) as http:
            answer = await http.post(
                CENSUS_BATCH,
                data={"benchmark": CENSUS_BENCHMARK},
                files={"addressFile": ("addresses.csv", buf.getvalue().encode(), "text/csv")},
            )
        answer.raise_for_status()
        census = parse_census_batch(answer.text)
        print(f"census variants: {len(todo)} in {time.monotonic() - started:.1f} s", flush=True)
        client = EvalClient(host_interval_s=max(1.05, args.interval_s))
        try:
            for hid, name, line in todo:
                ring = houses[hid]["ring"]
                row: dict[str, Any] = {"house": hid, "variant": name, "line": line}
                for source, got in (("census", census.get(f"{hid}:{name}", {"match": False})),):
                    row[source] = _variant_score(got, ring)
                try:
                    row["nominatim"] = _variant_score(await nominatim(client, line), ring)
                except SourceError as exc:
                    row["nominatim"] = {"match": False, "failed": exc.code}
                done[f"{hid}:{name}"] = row
                _write(out_path, done)
        finally:
            await client.aclose()
    print(f"variants: {len(done)}")
    return 0


def _variant_score(got: Mapping[str, Any], ring: Sequence[Sequence[float]]) -> dict[str, Any]:
    if not got.get("match"):
        return {"match": False, **({"status": got["status"]} if "status" in got else {})}
    pin = (float(got["lonlat"][0]), float(got["lonlat"][1]))
    return {
        "match": True,
        "lonlat": list(pin),
        "kind": got.get("kind"),
        "exact": got.get("exact"),
        "to_outline_m": round(structures.outline_distance_m(pin, ring_of(ring)), 1),
    }


# ------------------------------------------------------------------ checks
# The product's own check, end to end.


def judge_check(check: Mapping[str, Any], house: Sequence[Sequence[float]]) -> str:
    """``house`` / ``other`` (the building the check named), ``refused`` or ``unchecked``.
    A check that names a building is judged by it whether or not it moved the pin."""
    building = check.get("building")
    if building is None:
        return str(check.get("status"))
    return "house" if same_ring(building["outline"], house) else "other"


async def _check(
    client: PoliteClient, line: str, pin: LonLat, house: Sequence[Sequence[float]]
) -> dict[str, Any]:
    started = time.monotonic()
    check = await pc.check_pin(
        client,
        line,
        pin,
        radius_m=pc.PIN_RADIUS_M,
        margin_m=pc.PIN_MARGIN_M,
        use_pin=pc.PIN_DECIDES,
    )
    seconds = round(time.monotonic() - started, 2)
    final = check["point"] if check["status"] == "moved" else list(pin)
    return {
        "result": judge_check(check, house),
        "status": check["status"],
        "by": check["by"],
        "moved_m": check["moved_m"],
        "code": check["code"],
        "why": check["why"],
        "disagreement": check["disagreement"],
        "address_point": check["address_point"],
        "point": check["point"],
        "outline": None if check["building"] is None else check["building"]["outline"],
        "final_on_house": final is not None
        and structures.outline_distance_m(tuple(final), ring_of(house)) == 0.0,
        "sources": check["sources"],
        "seconds": seconds,
    }


def ask_again(stored: Mapping[str, Any] | None, args: argparse.Namespace) -> bool:
    """Whether a stored check is asked again: ``--again`` asks every one, ``--again-unmatched``
    those whose typed address matched no address point (what a change to the matching can
    change), and a row never asked is always asked."""
    if stored is None or args.again:
        return True
    if getattr(args, "again_unmatched", False):
        return not ((stored.get("address_point") or {}).get("found"))
    return False


async def run_checks(args: argparse.Namespace) -> int:
    """:func:`basis.geo.pin_check.check_pin` from every geocoder's pin with the typed line
    (``checks.json``) and from every variant line's pins (``variant_checks.json``)."""
    houses = dict(houses_of(args.coverage))
    pins_doc = _read(args.out / "pins.json")
    out_path = args.out / "checks.json"
    done: dict[str, Any] = _read(out_path) if out_path.is_file() else {}
    client = EvalClient(host_interval_s=args.interval_s)
    try:
        for hid, doc in labelled(args.out):
            ring = houses[hid]["ring"]
            line = typed(doc["label"])
            row = done.setdefault(hid, {})
            for start in STARTS:
                got = (pins_doc.get(hid) or {}).get(start) or {}
                if not got.get("match") or not ask_again(row.get(start), args):
                    continue
                pin = (float(got["lonlat"][0]), float(got["lonlat"][1]))
                try:
                    row[start] = await _check(client, line, pin, ring)
                except Exception as exc:  # recorded, never silent
                    row[start] = {"result": "error", "error": repr(exc)[:200]}
                print(hid, start, row[start]["result"], row[start].get("by"), flush=True)
            _write(out_path, done)
        vpath = args.out / "variants.json"
        variants = _read(vpath) if vpath.is_file() else {}
        cpath = args.out / "variant_checks.json"
        vdone: dict[str, Any] = _read(cpath) if cpath.is_file() else {}
        for key, v in variants.items():
            ring = houses[v["house"]]["ring"]
            for start in ("census", "nominatim"):
                got = v.get(start) or {}
                k = f"{key}:{start}"
                if not got.get("match") or not ask_again(vdone.get(k), args):
                    continue
                pin = (float(got["lonlat"][0]), float(got["lonlat"][1]))
                try:
                    vdone[k] = await _check(client, v["line"], pin, ring)
                except Exception as exc:
                    vdone[k] = {"result": "error", "error": repr(exc)[:200]}
                print(k, vdone[k]["result"], vdone[k].get("by"), flush=True)
            _write(cpath, vdone)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ pictures

COLOURS: Final[dict[str, tuple[int, int, int]]] = {
    "centre": (255, 255, 255),
    "earth": (80, 200, 255),
    "census": (255, 90, 90),
    "nominatim": (120, 230, 120),
    "nad": (230, 120, 255),
    "fix": (255, 170, 0),
}


async def background(
    client: PoliteClient, sources: Sequence[registry.Source], centre: LonLat, extent_m: float
) -> tuple[Any, Any] | None:
    """The best-ranked public aerial image of the square (the gather's own ranking), as a PIL
    image and its view box, or ``None`` when no source answers with a picture."""
    from PIL import Image as PILImage

    from basis.geo import imagery

    for source in registry.rank(registry.covering(sources, centre[1], centre[0], "imagery")):
        try:
            got = await imagery.fetch(
                client, source, centre[1], centre[0], extent_m=extent_m, max_px=1000
            )
        except SourceError:
            continue
        if got.blank:
            continue
        return PILImage.open(io.BytesIO(got.data)).convert("RGB"), got.box
    return None


def draw_case(
    hid: str,
    house: Sequence[Sequence[float]],
    doc: Mapping[str, Any],
    pins: Mapping[str, Any],
    checks: Mapping[str, Any],
    product: Mapping[str, Any],
    picture: tuple[Any, Any] | None,
    centre: LonLat,
    extent_m: float,
    path: Path,
) -> None:
    """One house: the aerial image (north up) with the parcel (blue), every footprint on record
    (grey), the house's (yellow), each geocoder's pin (a cross in its colour), the address
    point (a ring), the building the check named and its pin (orange), and each pin's drafted
    roof (a thin outline in the pin's colour; the centre pin's in white). The caption says
    what each pin did."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    from basis.geo.geometry import to_mercator

    size = 1000
    if picture is not None:
        img, box = picture
        img = img.resize((size, size))
        xmin, ymin, xmax, ymax = box.bbox
    else:
        img = PILImage.new("RGB", (size, size), (25, 25, 28))
        cx, cy = to_mercator(centre[0], centre[1])
        half = extent_m / 2 / math.cos(math.radians(centre[1]))
        xmin, ymin, xmax, ymax = cx - half, cy - half, cx + half, cy + half
    canvas = PILImage.new("RGB", (size, size + 170), (20, 20, 22))
    canvas.paste(img, (0, 0))
    d = ImageDraw.Draw(canvas)

    def xy(p: Sequence[float]) -> tuple[float, float]:
        x, y = to_mercator(float(p[0]), float(p[1]))
        return ((x - xmin) / (xmax - xmin) * size, (ymax - y) / (ymax - ymin) * size)

    def poly(ring: Sequence[Sequence[float]], colour: tuple[int, int, int], width: int) -> None:
        pts = [xy(p) for p in ring]
        if len(pts) >= 3:
            d.line([*pts, pts[0]], fill=colour, width=width)

    def cross(p: Sequence[float], colour: tuple[int, int, int], name: str) -> None:
        x, y = xy(p)
        d.line((x - 10, y - 10, x + 10, y + 10), fill=colour, width=3)
        d.line((x - 10, y + 10, x + 10, y - 10), fill=colour, width=3)
        d.text((x + 12, y - 7), name, fill=colour)

    for lot in structures.outer_rings((doc.get("parcel") or {}).get("geometry")):
        poly(lot, (80, 150, 255), 2)
    for n in doc.get("neighbours") or []:
        poly(ring_of(n["ring"]), (170, 170, 170), 1)
    poly(ring_of(house), (255, 220, 0), 3)
    for name, row in product.items():
        if row.get("roof") and not name.startswith("fix:"):
            poly(row["roof"], COLOURS.get(name, (255, 255, 255)), 1)
    lines = [f"{hid}  {doc['label'].get('line')}  [label from {doc['label'].get('source')}]"]
    for start in STARTS:
        got = pins.get(start) or {}
        if not got.get("match"):
            continue
        pin = got["lonlat"]
        cross(pin, COLOURS[start], start)
        check = checks.get(start) or {}
        if check.get("outline"):
            poly(check["outline"], COLOURS["fix"], 2)
        if check.get("point") and check.get("status") == "moved":
            x, y = xy(check["point"])
            d.ellipse((x - 6, y - 6, x + 6, y + 6), outline=COLOURS["fix"], width=3)
            d.line((*xy(pin), x, y), fill=COLOURS["fix"], width=1)
        ap_ = check.get("address_point") or {}
        prod = product.get(start) or {}
        lines.append(
            f"{start}: pin {round(structures.outline_distance_m(tuple(pin), ring_of(house)), 1)} m "
            f"from the house; measured {prod.get('measured', '-')} "
            f"(overlap {prod.get('iou_house', '-')}); "
            f"check named {check.get('result', '-')} by {check.get('by')}, "
            f"moved {check.get('moved_m')} m; "
            f"address point {ap_.get('placement') if ap_.get('found') else 'none'}"
        )
    nad = (pins.get("nad") or {}).get("lonlat")
    if nad:
        x, y = xy(nad)
        d.ellipse((x - 8, y - 8, x + 8, y + 8), outline=COLOURS["nad"], width=3)
        d.text((x + 10, y + 4), "address point", fill=COLOURS["nad"])
    bar = 20 / ((xmax - xmin) * math.cos(math.radians(centre[1])) / size)
    d.line((20, size - 20, 20 + bar, size - 20), fill=(255, 255, 255), width=4)
    d.text((20, size - 40), "20 m", fill=(255, 255, 255))
    lines.append(
        "yellow: the labelled house; grey: other footprints; blue: parcel; orange: building the "
        "check named; magenta ring: address point; thin outlines: drafted roofs"
    )
    for i, text in enumerate(lines[:9]):
        d.text((10, size + 6 + 18 * i), text, fill=COLOURS.get(text.split(":")[0], (230, 230, 230)))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path)


def wrong_somewhere(
    pins: Mapping[str, Any], checks: Mapping[str, Any], product: Mapping[str, Any]
) -> list[str]:
    """Why a house is drawn: each source whose check named another building or refused, and
    each pin the product measured another building or nothing from."""
    why = []
    for start in STARTS:
        if ((pins.get(start) or {}).get("match")) and (checks.get(start) or {}).get("result") in (
            "other",
            "refused",
            "unchecked",
            "error",
        ):
            why.append(f"check:{start}:{checks[start]['result']}")
    for name, row in product.items():
        if row.get("labels") and row.get("measured") != "house":
            why.append(f"measured:{name}:{row.get('measured')}")
    return why


async def run_pictures(args: argparse.Namespace) -> int:
    """Every house any source got wrong (the check named another building or refused, or the
    product measured another building or nothing from a pin) and a seeded sample of the rest,
    each drawn over the public aerial image; ``pictures/index.json`` lists why each was drawn."""
    houses = dict(houses_of(args.coverage))
    pins_doc = _read(args.out / "pins.json")
    checks_doc = _read(args.out / "checks.json") if (args.out / "checks.json").is_file() else {}
    rows = labelled(args.out)
    rng = random.Random(SEED)
    sample = {hid for hid, _ in rng.sample(rows, min(args.sample, len(rows)))}
    sources = registry.load()
    client = EvalClient(host_interval_s=args.interval_s)
    index: dict[str, Any] = {}
    try:
        for hid, doc in rows:
            pins = pins_doc.get(hid) or {}
            checks = checks_doc.get(hid) or {}
            ppath = args.out / "houses" / hid / "product.json"
            product = _read(ppath) if ppath.is_file() else {}
            why = wrong_somewhere(pins, checks, product)
            if not why and hid not in sample:
                continue
            ring = ring_of(houses[hid]["ring"])
            centre = st.centroid(ring)
            far = [ground_m(centre, tuple(p["lonlat"])) for p in pins.values() if p.get("lonlat")]
            far += [ground_m(centre, tuple(c["point"])) for c in checks.values() if c.get("point")]
            extent = min(max(120.0, 2 * max(far, default=0) + 40), 700.0)
            path = args.out / "pictures" / f"{hid}.png"
            if not path.is_file() or args.again:
                picture = await background(client, sources, centre, extent)
                draw_case(hid, ring, doc, pins, checks, product, picture, centre, extent, path)
            index[hid] = {"why": why or ["sample"], "extent_m": extent}
            print(hid, index[hid], flush=True)
    finally:
        await client.aclose()
    _write(args.out / "pictures" / "index.json", index)
    print(f"drew {len(index)} pictures")
    return 0


# ------------------------------------------------------------------ report


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def share(k: int, n: int) -> dict[str, Any]:
    lo, hi = wilson(k, n)
    return {
        "k": k,
        "n": n,
        "pct": round(100 * k / n, 1) if n else None,
        "ci": [round(100 * lo, 1), round(100 * hi, 1)],
    }


def spread(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    v = sorted(values)

    def q(p: float) -> float:
        return round(float(np.percentile(v, p)), 1)

    return {
        "n": len(v),
        "median": q(50),
        "p75": q(75),
        "p90": q(90),
        "p95": q(95),
        "max": round(v[-1], 1),
    }


def summarize_labels(out: Path) -> dict[str, Any]:
    docs = [_read(p) for p in sorted((out / "houses").glob("h*/label.json"))]
    by_source = Counter((d.get("label") or {}).get("source") or "none" for d in docs)
    tags = Counter(t for d in docs for t in (d.get("label") or {}).get("tags") or [])
    unlabelled_states = Counter(
        d.get("state") for d in docs if not (d.get("label") or {}).get("source")
    )
    labelled_states = Counter(d.get("state") for d in docs if (d.get("label") or {}).get("source"))
    agrees = [d["parcel_agrees"] for d in docs if d.get("parcel_agrees") is not None]
    disagree = [d["house"] for d in docs if d.get("parcel_agrees") is False]
    structures_vs_nad = [
        d["label"]["structures_agrees"]
        for d in docs
        if (d.get("label") or {}).get("structures_agrees") is not None
    ]
    return {
        "houses": len(docs),
        "labelled": share(sum(v for k, v in by_source.items() if k != "none"), len(docs)),
        "by_source": dict(by_source),
        "tags": dict(tags),
        "unlabelled_by_state": dict(unlabelled_states.most_common()),
        "labelled_by_state": dict(labelled_states.most_common()),
        "county_roll_agrees": share(sum(agrees), len(agrees)),
        "county_roll_disagrees": disagree,
        "structures_agrees_with_nad": share(sum(structures_vs_nad), len(structures_vs_nad)),
    }


def summarize_pins(out: Path, coverage: Path) -> dict[str, Any]:
    """Per source: answers, distances, where the pin lands (on the house, another building,
    no building; outside the house's parcel), seconds."""
    pins_doc = _read(out / "pins.json") if (out / "pins.json").is_file() else {}
    houses = dict(houses_of(coverage))
    rows = labelled(out)
    result: dict[str, Any] = {}
    for name in SOURCES:
        asked = 0
        answered = 0
        outline: list[float] = []
        centre: list[float] = []
        places: Counter[str] = Counter()
        in_parcel: list[bool] = []
        seconds: list[float] = []
        kinds: Counter[str] = Counter()
        for hid, doc in rows:
            if name == "centre":
                asked += 1
                answered += 1
                pin = tuple(houses[hid]["pin"])
            else:
                got = (pins_doc.get(hid) or {}).get(name)
                if got is None:
                    continue
                asked += 1
                if got.get("seconds") is not None:
                    seconds.append(float(got["seconds"]))
                if not got.get("match"):
                    if got.get("kind"):
                        kinds[str(got["kind"])] += 1
                    continue
                answered += 1
                if got.get("kind"):
                    kinds[str(got["kind"])] += 1
                pin = tuple(got["lonlat"])
            place = pin_place(
                pin, houses[hid]["ring"], doc.get("neighbours") or [], doc.get("parcel")
            )
            outline.append(place["to_outline_m"])
            centre.append(place["to_centre_m"])
            places[place["place"]] += 1
            if "in_parcel" in place:
                in_parcel.append(bool(place["in_parcel"]))
        if asked == 0:
            continue
        result[name] = {
            "asked": asked,
            "answered": share(answered, asked),
            "on_house": share(places["house"], answered),
            "within_10m": share(sum(1 for d in outline if d <= 10), answered),
            "on_other_building": share(places["other_building"], answered),
            "on_no_building": share(places["no_building"], answered),
            "in_house_parcel": share(sum(in_parcel), len(in_parcel)),
            "to_outline_m": spread(outline),
            "to_centre_m": spread(centre),
            "seconds": spread(seconds),
            "kinds": dict(kinds),
        }
    return result


def summarize_product(out: Path) -> dict[str, Any]:
    """Per source: what the product measured from its pin."""
    result: dict[str, Any] = {}
    docs = {p.parent.name: _read(p) for p in sorted((out / "houses").glob("h*/product.json"))}
    # After the product's check with CAPTURE_PIN_CHECK=move: the moved point's result where
    # the check moved the pin, else the geocoder's own pin's.
    for d in docs.values():
        for start in STARTS:
            if start in d:
                d[f"after_check:{start}"] = d.get(f"check:{start}") or d[start]
    names = [*SOURCES, *(f"after_check:{s}" for s in STARTS)]
    for name in names:
        rows = [d[name] for d in docs.values() if name in d]
        if not rows:
            continue
        measured = Counter(r.get("measured") if r.get("labels") else "no_draft" for r in rows)
        outcome = Counter(r.get("outcome") for r in rows)
        result[name] = {
            "pins": len(rows),
            "drafted_house": share(measured["house"], len(rows)),
            "drafted_other": share(measured["other"], len(rows)),
            "drafted_unnamed": share(measured["none"] + measured["no_roof"], len(rows)),
            "no_draft": share(measured["no_draft"], len(rows)),
            "outcomes": dict(outcome),
            "wrong_houses": sorted(
                h
                for h, d in docs.items()
                if name in d and d[name].get("labels") and d[name].get("measured") == "other"
            ),
            "seconds": spread([float(r["seconds"]) for r in rows if r.get("seconds") is not None]),
        }
    return result


def on_house_parcel(doc: Mapping[str, Any], check: Mapping[str, Any]) -> bool | None:
    """Whether the building the check named stands on the house's parcel (its interior point
    inside the parcel); ``None`` when it named none or the house has no parcel on record."""
    lots = structures.outer_rings((doc.get("parcel") or {}).get("geometry"))
    outline = check.get("outline")
    if not lots or not outline:
        return None
    point = pc.interior_point(tuple(ring_of(outline)))
    return any(pc.inside(point, tuple(ring_of(lot))) for lot in lots)


def summarize_checks(out: Path, name: str = "checks.json") -> dict[str, Any]:
    """Per starting geocoder: what :func:`basis.geo.pin_check.check_pin` named (the house,
    another building, refused, unchecked), whether the final pin is on the house (moved when
    the check moved it, else where the geocoder put it), how far it moved, by what, and the
    seconds; and the same on the houses whose label the county roll confirms (a source
    independent of both records the check reads)."""
    checks = _read(out / name) if (out / name).is_file() else {}
    labels = dict(labelled(out))
    result: dict[str, Any] = {}
    for start in STARTS:
        rows = [(h, r[start]) for h, r in checks.items() if start in r]
        if not rows:
            continue

        def block(sub: Sequence[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
            n = len(sub)
            res = Counter(str(r.get("result")) for _, r in sub)
            on_parcel = [on_house_parcel(labels[h], r) for h, r in sub]
            by = Counter(str(r.get("by")) for _, r in sub)
            moved = [float(r["moved_m"]) for _, r in sub if r.get("status") == "moved"]
            return {
                "n": n,
                "named": {k: share(v, n) for k, v in sorted(res.items())},
                "by": dict(by),
                "final_on_house": share(sum(1 for _, r in sub if r.get("final_on_house")), n),
                "moved_m": spread(moved),
                "seconds": spread([float(r["seconds"]) for _, r in sub if "seconds" in r]),
                "other": [h for h, r in sub if r.get("result") == "other"],
                # A building on the parcel the county roll gives the typed address: on the
                # county-confirmed houses, the one measure that reads neither record the
                # check reads (the roll names a parcel, not a building).
                "named_on_house_parcel": share(
                    sum(1 for x in on_parcel if x), sum(1 for x in on_parcel if x is not None)
                ),
            }

        independent = [
            (h, r) for h, r in rows if (labels.get(h) or {}).get("parcel_agrees") is True
        ]
        by_label: dict[str, Any] = {}
        for src in ("nad", "nad+structures", "structures"):
            sub = [(h, r) for h, r in rows if labels[h]["label"]["source"] == src]
            if sub:
                by_label[src] = block(sub)
        result[start] = {
            "all": block(rows),
            "county_roll_confirms_label": block(independent) if independent else None,
            "by_label_source": by_label,
        }
    return result


def summarize_variant_checks(out: Path) -> dict[str, Any]:
    """Per typed-line variant and geocoder: the geocoder's answer rate and pin on the house,
    and what the check then named."""
    variants = _read(out / "variants.json") if (out / "variants.json").is_file() else {}
    checks = _read(out / "variant_checks.json") if (out / "variant_checks.json").is_file() else {}
    table: dict[str, Any] = {}
    names = sorted({v["variant"] for v in variants.values()})
    for name in names:
        rows = [(k, v) for k, v in variants.items() if v["variant"] == name]
        per: dict[str, Any] = {}
        for start in ("census", "nominatim"):
            n = len(rows)
            answered = [(k, v) for k, v in rows if (v.get(start) or {}).get("match")]
            on = sum(1 for _, v in answered if v[start].get("to_outline_m") == 0.0)
            named = Counter(
                str((checks.get(f"{k}:{start}") or {}).get("result", "not_run"))
                for k, _ in answered
            )
            final = sum(
                1 for k, _ in answered if (checks.get(f"{k}:{start}") or {}).get("final_on_house")
            )
            per[start] = {
                "n": n,
                "answered": share(len(answered), n),
                "pin_on_house": share(on, n),
                "check_named": {k: share(v, n) for k, v in sorted(named.items())},
                "final_on_house": share(final, n),
            }
        table[name] = per
    return table


LARGE_LOT_M2: Final = 8094.0  # two acres


def edge_tags(doc: Mapping[str, Any], house: Sequence[Sequence[float]]) -> list[str]:
    """The edge cases a labelled house is, from its records: a unit or several addresses on the
    building, a street with a direction (East and West halves), the footprint layer dropping
    the direction, and from the county roll where the state has one: a large lot (two acres
    or more), several buildings on the parcel, the house reaching outside its parcel."""
    label = doc["label"]
    tags = list(label.get("tags") or [])
    if pc.street_key(label["street"]) != pc.street_key(label["street"], directions=False):
        tags.append("directional_street")
    parcel = doc.get("parcel")
    lots = structures.outer_rings(parcel.get("geometry")) if parcel else []
    if parcel and lots:

        def on_lot(p: Sequence[float]) -> bool:
            return any(pc.inside(p, lot) for lot in lots)

        if parcel.get("area_m2", 0) >= LARGE_LOT_M2:
            tags.append("large_lot")
        # The stored neighbours hold the house's own footprint, and the layer repeats some
        # footprints: count distinct buildings other than the house.
        seen: list[Sequence[Sequence[float]]] = [ring_of(house)]
        others = 0
        for n in doc.get("neighbours") or []:
            ring = ring_of(n["ring"])
            if len(ring) < 3 or float(n.get("area_m2") or 0) < pc.MIN_BUILDING_M2:
                continue
            if any(same_ring(ring, k) for k in seen):
                continue
            seen.append(ring)
            if on_lot(pc.interior_point(ring)):
                others += 1
        if others >= 1:
            tags.append("several_buildings_on_parcel")
        ring = ring_of(house)
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        grid = [
            (
                min(xs) + (max(xs) - min(xs)) * (i + 0.5) / 12,
                min(ys) + (max(ys) - min(ys)) * (j + 0.5) / 12,
            )
            for i in range(12)
            for j in range(12)
        ]
        inside_house = [q for q in grid if pc.inside(q, ring)]
        if inside_house:
            outside = sum(1 for q in inside_house if not on_lot(q)) / len(inside_house)
            if outside > 0.2:
                tags.append("across_parcels")
    return tags


def summarize_edges(out: Path, coverage: Path) -> dict[str, Any]:
    """Per edge case: how many houses, and per geocoder the pin on the house as geocoded and
    after the check (the final pin)."""
    houses = dict(houses_of(coverage))
    pins = _read(out / "pins.json") if (out / "pins.json").is_file() else {}
    checks = _read(out / "checks.json") if (out / "checks.json").is_file() else {}
    by_tag: dict[str, list[str]] = {}
    for hid, doc in labelled(out):
        for tag in edge_tags(doc, houses[hid]["ring"]):
            by_tag.setdefault(tag, []).append(hid)
    table: dict[str, Any] = {}
    for tag, hids in sorted(by_tag.items()):
        row: dict[str, Any] = {"houses": len(hids), "ids": hids}
        for start in STARTS:
            asked = [h for h in hids if ((pins.get(h) or {}).get(start) or {}).get("match")]
            if not asked:
                continue
            ring = {h: ring_of(houses[h]["ring"]) for h in asked}
            on = sum(
                1
                for h in asked
                if structures.outline_distance_m(tuple(pins[h][start]["lonlat"]), ring[h]) == 0.0
            )
            final = sum(
                1 for h in asked if ((checks.get(h) or {}).get(start) or {}).get("final_on_house")
            )
            other = sum(
                1
                for h in asked
                if ((checks.get(h) or {}).get(start) or {}).get("result") == "other"
            )
            row[start] = {
                "answered": len(asked),
                "pin_on_house": share(on, len(asked)),
                "after_check_on_house": share(final, len(asked)),
                "check_named_other": other,
            }
        table[tag] = row
    return table


def summarize_fixes(out: Path) -> dict[str, Any]:
    """Per starting geocoder and fix: the house, another building, refused; then what the
    product measured from the fix's pin (a fix on the house measures what the centre pin
    measured)."""
    fixes = _read(out / "fixes.json") if (out / "fixes.json").is_file() else {}
    products = {p.parent.name: _read(p) for p in sorted((out / "houses").glob("h*/product.json"))}
    result: dict[str, Any] = {}
    for start in STARTS:
        names: list[str] = []
        for res in fixes.values():
            r = res.get(start) or {}
            if r.get("answered"):
                names = [k for k, v in r.items() if isinstance(v, dict) and "result" in v]
                break
        per: dict[str, Any] = {}
        for name in names:
            counts: Counter[str] = Counter()
            measured: Counter[str] = Counter()
            asked = 0
            for hid, res in fixes.items():
                r = res.get(start) or {}
                asked += 1
                if not r.get("answered"):
                    counts["no_answer"] += 1
                    measured["no_answer"] += 1
                    continue
                row = r[name]
                verdict = row["result"]
                if name == "as_geocoded":
                    prod = (products.get(hid) or {}).get(start) or {}
                    verdict = {"house": "house", "other_building": "other", "no_building": "off"}[
                        row["place"]
                    ]
                    measured[_measured(prod)] += 1
                elif verdict == "house":
                    measured[_measured((products.get(hid) or {}).get("centre") or {})] += 1
                elif verdict == "other":
                    measured[
                        _measured(
                            (products.get(hid) or {}).get(f"fix:{start}:{name}")
                            or {"pending": True}
                        )
                    ] += 1
                else:
                    measured["refused"] += 1
                counts[verdict] += 1
            per[name] = {
                "houses": asked,
                "pin": {k: share(v, asked) for k, v in counts.items()},
                "measured": {k: share(v, asked) for k, v in measured.items()},
            }
        result[start] = per
    return result


def _measured(prod: Mapping[str, Any]) -> str:
    if prod.get("pending"):
        return "not_run"
    if not prod:
        return "not_run"
    if not prod.get("labels"):
        return "no_draft"
    return {"house": "house", "other": "other"}.get(str(prod.get("measured")), "unnamed")


def _pct(x: Mapping[str, Any] | None) -> str:
    if not x or x.get("n") in (None, 0):
        return "-"
    return f"{x['pct']:.0f} % ({x['k']}/{x['n']}; {x['ci'][0]:.0f}-{x['ci'][1]:.0f})"


def _m(x: Mapping[str, Any] | None, key: str = "median") -> str:
    return "-" if not x else f"{x[key]:g}"


def markdown(doc: Mapping[str, Any]) -> str:
    out = ["# Typed addresses to pins (EVAL_REPORT 140)", ""]
    lab = doc.get("labels") or {}
    if lab:
        out += [
            f"Houses: {lab['houses']}; labelled {_pct(lab['labelled'])}; "
            f"by source {lab['by_source']}; "
            f"tags {lab['tags']}.",
            f"Label vs the county roll's site address: agrees {_pct(lab['county_roll_agrees'])}; "
            f"USA Structures' address vs NAD's: agrees {_pct(lab['structures_agrees_with_nad'])}.",
            f"Unlabelled by state: {lab['unlabelled_by_state']}",
            "",
        ]
    pins = doc.get("pins") or {}
    if pins:
        out += [
            "| source | answered | on the house | within 10 m | on another building | "
            "on no building | in the house's parcel | to outline median / p90 / max m | "
            "to centre median m | seconds median |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name, r in pins.items():
            out.append(
                f"| {name} | {_pct(r['answered'])} | {_pct(r['on_house'])} | "
                f"{_pct(r['within_10m'])} | {_pct(r['on_other_building'])} | "
                f"{_pct(r['on_no_building'])} | {_pct(r['in_house_parcel'])} | "
                f"{_m(r['to_outline_m'])} / {_m(r['to_outline_m'], 'p90')} / "
                f"{_m(r['to_outline_m'], 'max')} | "
                f"{_m(r['to_centre_m'])} | {_m(r['seconds'])} |"
            )
        out.append("")
    prod = doc.get("product") or {}
    if prod:
        out += [
            "| pin from | pins | drafted, the house | drafted, another building | "
            "drafted, no footprint matches | nothing drafted |",
            "|---|---|---|---|---|---|",
        ]
        for name, r in prod.items():
            out.append(
                f"| {name} | {r['pins']} | {_pct(r['drafted_house'])} | "
                f"{_pct(r['drafted_other'])} | "
                f"{_pct(r['drafted_unnamed'])} | {_pct(r['no_draft'])} |"
            )
        out.append("")
    for start, per in (doc.get("fixes") or {}).items():
        out += [
            f"### Fixes from the {start} pin",
            "",
            "| fix | pin on the house | on another building | refused / off | "
            "measured the house | measured another | nothing drafted |",
            "|---|---|---|---|---|---|---|",
        ]
        for name, r in per.items():
            p, m = r["pin"], r["measured"]
            refused = {
                "k": (p.get("refused") or {}).get("k", 0)
                + (p.get("off") or {}).get("k", 0)
                + (p.get("no_answer") or {}).get("k", 0),
                "n": r["houses"],
            }
            refused = share(refused["k"], refused["n"])
            nothing = sum(
                (m.get(k) or {}).get("k", 0)
                for k in ("no_draft", "refused", "no_answer", "unnamed")
            )
            out.append(
                f"| {name} | {_pct(p.get('house'))} | {_pct(p.get('other'))} | {_pct(refused)} | "
                f"{_pct(m.get('house'))} | {_pct(m.get('other'))} | "
                f"{_pct(share(nothing, r['houses']))} |"
            )
        out.append("")
    for start, r in (doc.get("checks") or {}).items():
        out += [
            f"### The product's check, end to end, from the {start} pin",
            "",
            "| houses | n | named the house | named another building | refused | unchecked | "
            "final pin on the house | named a building on the house's parcel | "
            "moved median / p90 m | seconds median / p90 |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        groups = [("all", r.get("all"))]
        groups.append(("county roll confirms the label", r.get("county_roll_confirms_label")))
        groups += [(f"label from {k}", v) for k, v in (r.get("by_label_source") or {}).items()]
        for name, g in groups:
            if not g:
                continue
            named = g["named"]
            out.append(
                f"| {name} | {g['n']} | {_pct(named.get('house'))} | {_pct(named.get('other'))} | "
                f"{_pct(named.get('refused'))} | {_pct(named.get('unchecked'))} | "
                f"{_pct(g['final_on_house'])} | {_pct(g['named_on_house_parcel'])} | "
                f"{_m(g['moved_m'])} / {_m(g['moved_m'], 'p90')} | "
                f"{_m(g['seconds'])} / {_m(g['seconds'], 'p90')} |"
            )
        out.append("")
    variants = doc.get("variant_checks") or {}
    if variants:
        out += [
            "### Typed-line variants: answered, pin on the house, check's answer, final pin",
            "",
            "| variant | geocoder | n | answered | pin on the house | check named the house | "
            "named another | refused | final pin on the house |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for name, per in variants.items():
            for start, v in per.items():
                named = v["check_named"]
                out.append(
                    f"| {name} | {start} | {v['n']} | {_pct(v['answered'])} | "
                    f"{_pct(v['pin_on_house'])} | {_pct(named.get('house'))} | "
                    f"{_pct(named.get('other'))} | {_pct(named.get('refused'))} | "
                    f"{_pct(v['final_on_house'])} |"
                )
        out.append("")
    edges = doc.get("edges") or {}
    if edges:
        out += [
            "### Edge cases among the labelled houses",
            "",
            "| case | houses | geocoder | answered | pin on the house | after the check | "
            "check named another |",
            "|---|---|---|---|---|---|---|",
        ]
        for tag, row in edges.items():
            for start in STARTS:
                v = row.get(start)
                if not v:
                    continue
                out.append(
                    f"| {tag} | {row['houses']} | {start} | {v['answered']} | "
                    f"{_pct(v['pin_on_house'])} | {_pct(v['after_check_on_house'])} | "
                    f"{v['check_named_other']} |"
                )
        out.append("")
    return "\n".join(out) + "\n"


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    doc = {
        "labels": summarize_labels(args.out),
        "pins": summarize_pins(args.out, args.coverage),
        "product": summarize_product(args.out),
        "fixes": summarize_fixes(args.out),
        "checks": summarize_checks(args.out),
        "variant_checks": summarize_variant_checks(args.out),
        "edges": summarize_edges(args.out, args.coverage),
    }
    for hid, label in labelled(args.out):
        prod_path = args.out / "houses" / hid / "product.json"
        prod = _read(prod_path) if prod_path.is_file() else {}
        rec.case(
            hid,
            "passed",
            detail={
                "state": label.get("state"),
                "label": label["label"].get("source"),
                "measured": {k: v.get("measured") for k, v in prod.items()},
            },
        )
    text = markdown(doc)
    (args.out / "address_pins.md").write_text(text, encoding="utf-8")
    _write(args.out / "address_pins.json", doc)
    print(text)
    rec.finish({"labelled": doc["labels"]["labelled"]["k"]})
    return 0


# ------------------------------------------------------------------ CLI


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    parser = argparse.ArgumentParser(prog="python -m evals.address_pins")
    parser.add_argument(
        "stage",
        choices=(
            "label",
            "geocode",
            "earth",
            "product",
            "fixes",
            "variants",
            "checks",
            "pictures",
            "report",
        ),
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--coverage",
        type=Path,
        default=data / "verification/lidar_coverage/v1/lidar_coverage_2026-12-14",
    )
    parser.add_argument("--interval-s", type=float, default=1.0)
    parser.add_argument("--n", type=int, default=30, help="earth: page loads at most")
    parser.add_argument("--spacing-s", type=float, default=600.0, help="earth: between loads")
    parser.add_argument("--again", action="store_true", help="ask again for what is stored")
    parser.add_argument(
        "--again-unmatched",
        action="store_true",
        help="checks: ask again where the typed address matched no address point",
    )
    parser.add_argument(
        "--fix-pins", action="store_true", help="product: the fixes' pins on other buildings"
    )
    parser.add_argument(
        "--check-pins", action="store_true", help="product: the points the check moved pins to"
    )
    parser.add_argument("--sample", type=int, default=20, help="pictures: right houses drawn too")
    parser.add_argument("--fix", default="snap_10_3", help="pictures: the fix whose pins are drawn")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.stage == "label":
        return asyncio.run(run_label(args))
    if args.stage == "geocode":
        return asyncio.run(run_geocode(args))
    if args.stage == "earth":
        return asyncio.run(run_earth(args))
    if args.stage == "product":
        extra = (
            fix_pins(args.out)
            if args.fix_pins
            else check_pins(args.out)
            if args.check_pins
            else None
        )
        return asyncio.run(run_product(args, extra))
    if args.stage == "fixes":
        return asyncio.run(run_fixes(args))
    if args.stage == "variants":
        return asyncio.run(run_variants(args))
    if args.stage == "pictures":
        return asyncio.run(run_pictures(args))
    if args.stage == "checks":
        return asyncio.run(run_checks(args))
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
