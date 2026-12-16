"""``python -m evals.pin_geocoder``: the placement check with a second, independent pin source
(the geocoder tier, ``CAPTURE_PIN_GEOCODER``) and the parcel tier, side by side (EVAL_REPORT 177).

Section 174 ran 30 typed addresses through the product: the check refused 7, and a refused pin
leaves the engineer to place it. This harness asks, on the same labelled houses and on section
140's, what each tier adds to the check, through the product's own
:func:`basis.geo.pin_check.check_pin`, from the same first pin:

* ``alone``: the check as it ships (``CAPTURE_PIN_CHECK=move``, both tiers off);
* ``geocoder``: with the Census Geocoder's point as the second place to read the records;
* ``parcel``: with the parcel tier (section 174);
* ``both``: both tiers;
* ``geocoder_nominatim``: the alternative measured beside it, Nominatim's point in place of
  the Census Geocoder's (section 140's recorded answers; not built in the product).

The tiers are asked only when the check refused for want of a record, so on every other check
the four configurations must be identical: the harness runs ``both`` on every check that did
not refuse and records any difference as a regression.

Stages, each resumable from its files under ``--out``:

``cases``
    The labelled cases: section 174's 30 typed addresses, first pin = the capture's own search
    point (stored on the pin), truth = the house's footprint (private) or the measured point
    (HABS); and section 140's 400-house run, first pins = the Census and Nominatim pins and, on
    its 29-house sample, the product's search, truth = the labelled footprint.
``geocode``
    The Census Geocoder's answer for every typed line, through the product's own
    :func:`basis.geo.pin_geocode.census` (one request a second; only the line is sent), and
    Nominatim's for the 30 typed lines (one a second, its usage policy's limit).
``checks``
    :func:`check_pin` per case and first pin, in every configuration that can differ.
``layers``
    Every registry parcel layer with a site address asked at a public house in its state.
``pictures``
    Every case a tier changed (or ``--only``): the search's pin, the geocoder's point, the
    building tied and the house, on the public aerial image.
``report``
    ``pin_geocoder.md`` / ``.json`` and an eval-run record.

Nothing paid: every source is free and keyless. Private addresses and points stay in ``--out``.

Usage (from ``backEnd/``)::

    uv run python -m evals.pin_geocoder cases --out DIR --typed T --pins P --first F --coverage C
    uv run python -m evals.pin_geocoder geocode --out DIR
    uv run python -m evals.pin_geocoder checks --out DIR
    uv run python -m evals.pin_geocoder report --out DIR
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

COMPONENT: Final = "pin_geocoder"
VERSION: Final = "v1"
CONFIGS: Final = ("alone", "geocoder", "parcel", "both", "geocoder_nominatim")
#: The outcome names of a check against the house.
HOUSE: Final = "house"
OTHER: Final = "another building"
REFUSED: Final = "refused"
UNCHECKED: Final = "unchecked"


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


def _count(items: Sequence[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        out[str(item)] = out.get(str(item), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


# ------------------------------------------------------------------ cases


def typed_cases(typed_run: Path) -> list[dict[str, Any]]:
    """Section 174's 30 typed addresses: the first pin is where the capture's search put it (the
    check's ``searched``), the truth the house's footprint or the HABS measured point."""
    addresses = {r["id"]: r for r in _read(typed_run / "addresses.json")}
    collected = _read(typed_run / "collected.json")
    judged_path = typed_run / "judged.json"
    judged = _read(judged_path) if judged_path.is_file() else {}
    out = []
    for hid, row in addresses.items():
        check = ((collected.get(hid) or {}).get("pin") or {}).get("placement_check") or {}
        searched = check.get("searched")
        truth = row["truth"]
        out.append(
            {
                "id": hid,
                "set": "typed30",
                "kind": row["kind"],
                "line": row["line"],
                "starts": {} if searched is None else {"earth": [float(v) for v in searched]},
                "truth": {
                    "ring": truth.get("ring"),
                    "point": truth.get("point") if row["kind"] == "habs" else None,
                    "from_search": bool(truth.get("from_search")),
                },
                "state": truth.get("state"),
                "before_174": {
                    "status": check.get("status"),
                    "by": check.get("by"),
                    "code": check.get("code"),
                    "point": check.get("point"),
                    "judged": judged.get(hid),
                },
            }
        )
    return out


def pins140_cases(pins_run: Path, first_run: Path | None, coverage: Path) -> list[dict[str, Any]]:
    """Section 140's 400-house run: every labelled house with its typed line, the Census and
    Nominatim pins (and the product's search on the first run's 29-house sample), and the
    labelled footprint as truth."""
    from evals import address_pins as ap

    rings = {hid: h["ring"] for hid, h in ap.houses_of(coverage)}
    pins = _read(pins_run / "pins.json")
    earth: dict[str, Any] = {}
    if first_run is not None and (first_run / "pins.json").is_file():
        earth = {
            hid: v["earth"]
            for hid, v in _read(first_run / "pins.json").items()
            if (v.get("earth") or {}).get("match")
        }
    out = []
    for hid, doc in ap.labelled(pins_run):
        ring = rings.get(hid)
        if ring is None:
            continue
        got = pins.get(hid) or {}
        starts = {
            name: [float(v) for v in got[name]["lonlat"]]
            for name in ("census", "nominatim")
            if (got.get(name) or {}).get("match")
        }
        if hid in earth:
            e = [float(v) for v in earth[hid]["lonlat"]]
            # The first run's ids are the 400 run's first 199: the same house, checked.
            if min(ap.ground_m((e[0], e[1]), (p[0], p[1])) for p in ring) < 2000:
                starts["earth"] = e
        nominatim = got.get("nominatim") or {}
        out.append(
            {
                "id": hid,
                "set": "s140",
                "kind": "private",
                "line": ap.typed(doc["label"]),
                "starts": starts,
                "truth": {"ring": ring, "point": None, "from_search": False},
                "state": doc.get("state") or (doc.get("label") or {}).get("state"),
                "nominatim": nominatim if nominatim.get("match") else None,
            }
        )
    return out


def run_cases(args: argparse.Namespace) -> int:
    cases = typed_cases(args.typed) + pins140_cases(args.pins, args.first, args.coverage)
    _write(args.out / "cases.json", cases)
    print(
        f"{len(cases)} cases: "
        + ", ".join(f"{k} {v}" for k, v in _count([c["set"] for c in cases]).items())
        + "; starts "
        + ", ".join(f"{k} {v}" for k, v in _count([s for c in cases for s in c["starts"]]).items())
    )
    return 0


# ------------------------------------------------------------------ geocode


async def run_geocode(args: argparse.Namespace) -> int:
    from basis.geo import pin_geocode as pg
    from basis.geo.http import SourceError
    from evals import address_pins as ap

    cases = _read(args.out / "cases.json")
    path = args.out / "census.json"
    census: dict[str, Any] = _read(path) if path.is_file() else {}
    npath = args.out / "nominatim.json"
    nominatim: dict[str, Any] = _read(npath) if npath.is_file() else {}
    client = ap.EvalClient(host_interval_s=1.0, timeout_s=30.0, retries=2)
    try:
        for case in cases:
            line = case["line"]
            if line not in census or args.again:
                started = time.monotonic()
                try:
                    got = await pg.census(client, line)
                except SourceError as exc:
                    census[line] = {"failed": exc.code}
                else:
                    census[line] = {
                        "point": None if got.point is None else list(got.point),
                        "matched": got.matched,
                        "state": got.state,
                        "zip": got.zip,
                        "why": got.why,
                    }
                census[line]["seconds"] = round(time.monotonic() - started, 2)
                print(case["id"], "census", census[line].get("point") is not None, flush=True)
                _write(path, census)
            if case["set"] == "typed30" and (line not in nominatim or args.again):
                try:
                    nominatim[line] = await ap.nominatim(client, line)
                except SourceError as exc:
                    nominatim[line] = {"match": False, "failed": exc.code}
                print(case["id"], "nominatim", nominatim[line].get("match"), flush=True)
                _write(npath, nominatim)
    finally:
        await client.aclose()
    return 0


def recorded_geocoder(answer: Mapping[str, Any] | None) -> Any:
    """A geocoder that gives the recorded answer (the ``geocode`` stage's), so every
    configuration of a case sees the same point; ``None`` answers like a geocoder that failed."""
    from basis.geo import pin_geocode as pg
    from basis.geo.http import SourceError

    async def geocode(_line: str) -> pg.Geocoded:
        if answer is None or answer.get("failed"):
            raise SourceError(
                str((answer or {}).get("failed") or "BASIS-GEO-005"), "recorded as failed"
            )
        point = answer.get("point") or answer.get("lonlat")
        if point is None or answer.get("match") is False:
            return pg.Geocoded(None, why=answer.get("why") or "no match")
        return pg.Geocoded(
            (float(point[0]), float(point[1])),
            matched=answer.get("matched") or answer.get("display"),
            state=answer.get("state"),
            zip=answer.get("zip"),
        )

    return geocode


# ------------------------------------------------------------------ judging


def judge(
    check: Mapping[str, Any], truth: Mapping[str, Any], start: Sequence[float]
) -> dict[str, Any]:
    """The check against the house: ``house`` (the building it named is the house's footprint,
    or holds the HABS point), ``another building``, ``refused`` or ``unchecked``; the distance
    from where the pin ends to the house (the start when refused: the pin stays there)."""
    from basis.geo import pin_check as pc
    from evals import address_pins as ap

    status = str(check.get("status"))
    building = check.get("building")
    ring = truth.get("ring")
    point = truth.get("point")
    end = check.get("point") if status in ("on_building", "moved") else None
    end_t = (float((end or start)[0]), float((end or start)[1]))
    if ring:
        to_house = pc.outline_distance_m(end_t, [tuple(p) for p in ring])
    elif point:
        to_house = pc.ground_m(end_t, (float(point[0]), float(point[1])))
    else:
        to_house = None
    if status in ("refused", "unchecked") or building is None:
        result = REFUSED if status == "refused" else UNCHECKED
    elif ring:
        result = HOUSE if ap.same_ring(building["outline"], ring) else OTHER
    elif point:
        outline = [tuple(p) for p in building["outline"]]
        result = HOUSE if pc.inside((float(point[0]), float(point[1])), outline) else OTHER
    else:
        result = OTHER
    return {
        "result": result,
        "to_house_m": None if to_house is None else round(to_house, 1),
        "status": status,
        "by": check.get("by"),
        "code": check.get("code"),
    }


def kept(check: Mapping[str, Any]) -> dict[str, Any]:
    """What the harness keeps of a check: no outline over 40 points, the tiers' records."""
    building = check.get("building")
    return {
        "status": check.get("status"),
        "by": check.get("by"),
        "code": check.get("code"),
        "why": check.get("why"),
        "point": check.get("point"),
        "moved_m": check.get("moved_m"),
        "outline": None if building is None else building["outline"],
        "disagreement": check.get("disagreement"),
        "address_point": check.get("address_point"),
        "geocoder": check.get("geocoder"),
        "parcel": check.get("parcel"),
        "sources": check.get("sources"),
    }


def same_decision(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Two checks decided the same: status, record, code and the building's outline."""
    return all(a.get(k) == b.get(k) for k in ("status", "by", "code", "point", "outline"))


# ------------------------------------------------------------------ checks


def caching_client() -> Any:
    """The harness's polite client, remembering each answer for the run: the configurations of
    one case ask the same footprints and address points, and the public servers are asked
    once. A configuration's seconds are then the base check's (``alone``, asked first, never
    from the remembered answers) plus what the tier itself asked."""
    from evals import address_pins as ap

    class Caching(ap.EvalClient):
        remembered: dict[str, Any]

        async def get(self, url: str, params: Any = None, **kw: Any) -> Any:
            if kw:
                return await super().get(url, params, **kw)
            key = url + "?" + json.dumps(sorted((params or {}).items()), default=str)
            if not hasattr(self, "remembered"):
                self.remembered = {}
            if key not in self.remembered:
                self.remembered[key] = await super().get(url, params)
            return self.remembered[key]

    return Caching(host_interval_s=1.0)


async def one_check(
    client: Any,
    line: str,
    start: Sequence[float],
    config: str,
    *,
    census: Mapping[str, Any] | None,
    nominatim: Mapping[str, Any] | None,
    layers: Sequence[Any],
) -> tuple[dict[str, Any], float]:
    from basis.geo import pin_check as pc

    geocoder = None
    extra_s = 0.0
    if config in ("geocoder", "both"):
        geocoder = recorded_geocoder(census)
        extra_s = float((census or {}).get("seconds") or 0.0)
    elif config == "geocoder_nominatim":
        geocoder = recorded_geocoder(nominatim)
        extra_s = float((nominatim or {}).get("seconds") or 0.0)
    started = time.monotonic()
    check = await pc.check_pin(
        client,
        line,
        (float(start[0]), float(start[1])),
        radius_m=pc.PIN_RADIUS_M,
        margin_m=pc.PIN_MARGIN_M,
        use_pin=pc.PIN_DECIDES,
        parcels=layers if config in ("parcel", "both") else None,
        geocoder=geocoder,
    )
    return check, round(time.monotonic() - started + extra_s, 2)


async def run_checks(args: argparse.Namespace) -> int:
    from basis.errors.codes import E
    from basis.geo import registry

    cases = _read(args.out / "cases.json")
    census = _read(args.out / "census.json")
    npath = args.out / "nominatim.json"
    nominatim_typed = _read(npath) if npath.is_file() else {}
    path = args.out / "checks.json"
    done: dict[str, Any] = _read(path) if path.is_file() else {}
    layers = list(registry.load())
    # The first configuration of a case (``alone``) is asked of the servers; the others reuse
    # its answers and ask only what their tier adds.
    cached = caching_client()
    only = set(args.only.split(",")) if args.only else None
    regression_every = max(1, int(args.regression_every))
    seen = 0
    try:
        for case in cases:
            if only is not None and case["id"] not in only:
                continue
            line = case["line"]
            nom = case.get("nominatim") or nominatim_typed.get(line)
            for start_name, start in case["starts"].items():
                key = f"{case['set']}:{case['id']}:{start_name}"
                row = done.setdefault(
                    key, {"set": case["set"], "id": case["id"], "start": start_name}
                )
                for config in CONFIGS:
                    again = args.again and (not args.configs or config in args.configs.split(","))
                    if config in row and not again:
                        continue
                    alone = row.get("alone")
                    if config != "alone":
                        if alone is None:
                            break
                        refused = alone["check"]["code"] in (
                            E.GEO_PIN_NO_ADDRESS_POINT,
                            E.GEO_PIN_OFF_BUILDING,
                        )
                        # A check that did not refuse for want of a record: one run with both
                        # tiers on, which must decide the same (the regression), on every
                        # ``--regression-every``-th such check.
                        if not refused and (config != "both" or seen % regression_every):
                            continue
                        if config == "geocoder_nominatim" and not nom:
                            continue
                    try:
                        check, seconds = await one_check(
                            cached,
                            line,
                            start,
                            config,
                            census=census.get(line),
                            nominatim=nom,
                            layers=layers,
                        )
                    except Exception as exc:  # recorded, never silent
                        row[config] = {"error": repr(exc)[:300]}
                        print(key, config, "error", exc, flush=True)
                        continue
                    if config != "alone":
                        seconds = round(seconds + float(row["alone"]["seconds"]), 2)
                    row[config] = {
                        "check": kept(check),
                        "judged": judge(check, case["truth"], start),
                        "seconds": seconds,
                    }
                    print(
                        key,
                        config,
                        row[config]["judged"]["result"],
                        check.get("by"),
                        check.get("code"),
                        (check.get("geocoder") or {}).get("why"),
                        flush=True,
                    )
                seen += 1
                _write(path, done)
    finally:
        await cached.aclose()
    return 0


# ------------------------------------------------------------------ the parcel layers


async def run_layers(args: argparse.Namespace) -> int:
    """Every registry parcel layer that carries a site address, asked at a public house in its
    state through the parcel tier's own functions (:mod:`basis.geo.pin_parcel`): the lots within
    200 m of the Census Geocoder's point, those carrying the typed address, the buildings on the
    one lot, and the tie; then :func:`check_pin` from that point with each tier. The houses
    (``--publics``, a list of ``{id, state, line}``) stay in ``--out``."""
    from basis.errors.codes import E
    from basis.geo import pin_check as pc
    from basis.geo import pin_geocode as pg
    from basis.geo import pin_parcel, registry
    from basis.geo.http import SourceError
    from evals import address_pins as ap

    publics = _read(args.publics)
    path = args.out / "layers.json"
    done: dict[str, Any] = _read(path) if path.is_file() else {}
    sources = list(registry.load())
    client = ap.EvalClient(host_interval_s=1.0)
    try:
        for house in publics:
            if house["id"] in done and not args.again:
                continue
            row: dict[str, Any] = {"state": house["state"]}
            done[house["id"]] = row
            started = time.monotonic()
            try:
                got = await pg.census(client, house["line"])
            except SourceError as exc:
                row["census"] = {"failed": exc.code}
                _write(path, done)
                continue
            row["census"] = {
                "point": None if got.point is None else list(got.point),
                "matched": got.matched,
                "state": got.state,
                "zip": got.zip,
                "seconds": round(time.monotonic() - started, 2),
            }
            if got.point is None:
                _write(path, done)
                continue
            g = got.point
            parts = pc.split_line(house["line"])
            assert parts is not None
            key = pc.address_key(*parts)
            footprints = await pc.footprints_near(client, g)
            row["layers"] = {}
            for source in pin_parcel.layers_for(sources, g[0], g[1]):
                assert source.fields is not None and source.fields.address is not None
                t0 = time.monotonic()
                entry: dict[str, Any] = {}
                try:
                    features = await pin_parcel.lots_near(
                        client, source, g, pin_parcel.PARCEL_RADIUS_M
                    )
                except SourceError as exc:
                    entry = {"failed": exc.code}
                else:
                    carrying, how = pin_parcel.match_lots(features, source.fields.address, key)
                    entry = {
                        "lots_within_200m": len(features),
                        "with_an_address": sum(
                            bool(
                                pin_parcel.lot_key(
                                    (f.get("properties") or {}).get(source.fields.address)
                                )
                            )
                            for f in features
                        ),
                        "carrying_typed": len(carrying),
                        "match": how,
                    }
                    outcomes: list[dict[str, Any]] = []
                    tie = await pin_parcel.parcel_tie(
                        client, [source], key, g, footprints, outcomes
                    )
                    entry["tie"] = pin_parcel.record(tie)
                    entry["tied_outline"] = (
                        None if tie.footprint is None else [list(p) for p in tie.footprint.ring]
                    )
                    entry["on_lot_m2"] = [round(f.area_m2, 1) for f in tie.on_lot]
                entry["seconds"] = round(time.monotonic() - t0, 2)
                row["layers"][source.id] = entry
                print(house["id"], source.id, json.dumps(entry)[:300], flush=True)
            row["checks"] = {}
            for config in ("alone", "parcel"):
                check = await pc.check_pin(
                    client,
                    house["line"],
                    g,
                    radius_m=pc.PIN_RADIUS_M,
                    margin_m=pc.PIN_MARGIN_M,
                    use_pin=pc.PIN_DECIDES,
                    parcels=sources if config == "parcel" else None,
                )
                row["checks"][config] = kept(check)
                print(house["id"], config, check["status"], check["by"], check["code"], flush=True)
            row["refused_for_want"] = row["checks"]["alone"]["code"] in (
                E.GEO_PIN_NO_ADDRESS_POINT,
                E.GEO_PIN_OFF_BUILDING,
            )
            _write(path, done)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ pictures


def _panel(
    picture: Any,
    centre: tuple[float, float],
    extent_m: float,
    marks: Sequence[tuple[str, Any, tuple[int, int, int]]],
    title: str,
    size: int = 900,
) -> Any:
    """One aerial panel (north up, a scale bar) with ``marks``: ``("point", [lon, lat], colour)``
    as a cross named by its colour's legend (left out when off the panel), ``("ring", [[lon,
    lat] ...], colour)`` as an outline."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    from basis.geo.geometry import to_mercator

    if picture is not None:
        img, box = picture
        img = img.resize((size, size))
        xmin, ymin, xmax, ymax = box.bbox
    else:
        img = PILImage.new("RGB", (size, size), (25, 25, 28))
        cx, cy = to_mercator(centre[0], centre[1])
        half = extent_m / 2 / math.cos(math.radians(centre[1]))
        xmin, ymin, xmax, ymax = cx - half, cy - half, cx + half, cy + half
    canvas = PILImage.new("RGB", (size, size + 40), (20, 20, 22))
    canvas.paste(img, (0, 40))
    d = ImageDraw.Draw(canvas)
    d.text((10, 12), title, fill=(240, 240, 240))

    def xy(p: Sequence[float]) -> tuple[float, float]:
        x, y = to_mercator(float(p[0]), float(p[1]))
        return ((x - xmin) / (xmax - xmin) * size, 40 + (ymax - y) / (ymax - ymin) * size)

    for kind, value, colour in marks:
        if value is None:
            continue
        if kind == "ring":
            pts = [xy(p) for p in value]
            if len(pts) >= 3:
                d.line([*pts, pts[0]], fill=colour, width=3)
        else:
            x, y = xy(value)
            if not (0 <= x <= size and 40 <= y <= size + 40):
                continue  # off this panel: the wide panel shows it
            d.line((x - 11, y - 11, x + 11, y + 11), fill=colour, width=4)
            d.line((x - 11, y + 11, x + 11, y - 11), fill=colour, width=4)
    metres_px = (xmax - xmin) * math.cos(math.radians(centre[1])) / size
    bar_m = next(m for m in (10, 20, 50, 100, 200, 500, 1000, 2000, 5000) if m / metres_px > 80)
    bar = bar_m / metres_px
    d.line((20, size + 20, 20 + bar, size + 20), fill=(255, 255, 255), width=4)
    d.text((20, size), f"{bar_m} m", fill=(255, 255, 255))
    return canvas


#: The colours of the pictures' marks, and what each is.
MARKS: Final = {
    "search": ((80, 200, 255), "blue cross: where the address search put the pin"),
    "geocoder": (
        (255, 90, 90),
        "red cross: the Census Geocoder's point (interpolated along the street's numbers)",
    ),
    "tied": ((255, 170, 0), "orange: the building the records tie to the address"),
    "final": ((120, 230, 120), "green cross: where the pin ends"),
    "house": ((255, 220, 0), "yellow: the house (labelled footprint or measured point)"),
}


async def run_pictures(args: argparse.Namespace) -> int:
    """Every case whose outcome a tier changed, and every refusal it did not: a wide panel (the
    search's pin, the geocoder's point, the house) and a close one (the records round the
    house), on the public aerial image the gather ranks first. The pictures stay in ``--out``."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    from basis.geo import registry
    from evals import address_pins as ap

    cases = {(c["set"], c["id"]): c for c in _read(args.out / "cases.json")}
    done = _read(args.out / "checks.json")
    census = _read(args.out / "census.json")
    sources = list(registry.load())
    client = ap.EvalClient(host_interval_s=1.0)
    wanted = set(args.only.split(",")) if args.only else None
    try:
        for _key, row in sorted(done.items()):
            alone = row.get("alone") or {}
            if "judged" not in alone:
                continue
            tier = row.get(args.config) or {}
            changed = "judged" in tier and tier["judged"]["result"] != alone["judged"]["result"]
            if wanted is not None and row["id"] not in wanted:
                continue
            if wanted is None and not changed:
                continue
            case = cases[(row["set"], row["id"])]
            truth = case["truth"]
            start = case["starts"][row["start"]]
            ring = truth.get("ring")
            house_pt = truth.get("point") or (
                [sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)]
                if ring
                else None
            )
            check = (tier or alone).get("check") or {}
            g = (check.get("geocoder") or {}).get("point") or (census.get(case["line"]) or {}).get(
                "point"
            )
            final = check.get("point") if check.get("status") in ("on_building", "moved") else None
            marks: list[tuple[str, Any, tuple[int, int, int]]] = [
                ("ring", ring, MARKS["house"][0]),
                ("point", None if ring else house_pt, MARKS["house"][0]),
                ("ring", check.get("outline"), MARKS["tied"][0]),
                ("point", start, MARKS["search"][0]),
                ("point", g, MARKS["geocoder"][0]),
                ("point", final, MARKS["final"][0]),
            ]
            pts = [p for p in (start, g, house_pt) if p is not None]
            span = max(ap.ground_m((a[0], a[1]), (b[0], b[1])) for a in pts for b in pts)
            wide_extent = min(max(span * 1.4, 150.0), 8000.0)
            wide_centre = (
                sum(p[0] for p in pts) / len(pts),
                sum(p[1] for p in pts) / len(pts),
            )
            assert house_pt is not None
            close_centre = (float(house_pt[0]), float(house_pt[1]))
            wide = await ap.background(client, sources, wide_centre, wide_extent)
            close = await ap.background(client, sources, close_centre, 90.0)
            a = _panel(wide, wide_centre, wide_extent, marks, f"{row['id']}: the whole picture")
            b = _panel(close, close_centre, 90.0, marks, f"{row['id']}: at the house")
            legend = [
                f"{row['id']} ({row['set']}, first pin: {row['start']}): alone "
                f"{alone['judged']['result']} ({alone['check'].get('code')}); with "
                f"{args.config}: {(tier.get('judged') or {}).get('result')} by "
                f"{(tier.get('judged') or {}).get('by')}, moved {check.get('moved_m')} m; "
                f"geocoder {((check.get('geocoder') or {}).get('to_search_m'))} m from the search",
                *(text for _, text in MARKS.values()),
            ]
            sheet = PILImage.new("RGB", (1800, 940 + 22 * len(legend) + 10), (20, 20, 22))
            sheet.paste(a, (0, 0))
            sheet.paste(b, (900, 0))
            d = ImageDraw.Draw(sheet)
            for i, text in enumerate(legend):
                d.text((10, 950 + 22 * i), text, fill=(230, 230, 230))
            path = args.out / "pictures" / f"{row['id']}_{row['set']}_{row['start']}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            sheet.save(path)
            print(path, flush=True)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ report


def pictured(check: Mapping[str, Any], judged: Mapping[str, Any], case: Mapping[str, Any]) -> str:
    """The result of a check, by section 174's pictures where they saw the same decision.

    A typed address whose check here decided exactly as the live capture's did in section 174
    (status, record, code and point) takes the judgment made by looking at that capture's
    pictures over the footprint rule: a HABS house's truth is a point, which can fall in a wing
    the footprints on record draw as another building (mo1223). A refusal stays refused."""
    before = case.get("before_174") or {}
    final = (before.get("judged") or {}).get("final")
    result = str(judged["result"])
    if result in (REFUSED, UNCHECKED) or final is None:
        return result
    if all(check.get(k) == before.get(k) for k in ("status", "by", "code", "point")):
        return HOUSE if final == "house" else OTHER
    return result


def summarize(cases: Sequence[Mapping[str, Any]], done: Mapping[str, Any]) -> dict[str, Any]:
    """Per set and first pin, per configuration: house / another building / refused /
    unchecked, the distance to the house, the seconds; the regression on the checks that did
    not refuse; and every row whose outcome a tier changed."""
    by_case = {(c["set"], c["id"]): c for c in cases}
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in done.values():
        groups.setdefault(f"{row['set']}:{row['start']}", []).append(row)
    out: dict[str, Any] = {"groups": {}, "changed": [], "regression": {}}
    for name, rows in sorted(groups.items()):
        table: dict[str, Any] = {}
        for config in CONFIGS:
            results, dist, secs = [], [], []
            for row in rows:
                case = by_case.get((row["set"], row["id"])) or {}
                got = row.get(config)
                alone = row.get("alone")
                if alone is None or "judged" not in alone:
                    continue
                if got is None:
                    if config == "geocoder_nominatim":
                        continue
                    got = alone  # not asked: the tier cannot change a check that did not refuse
                if "judged" not in got:
                    results.append("error")
                    continue
                results.append(pictured(got["check"], got["judged"], case))
                if got["judged"]["to_house_m"] is not None:
                    dist.append(float(got["judged"]["to_house_m"]))
                secs.append(float(got["seconds"]))
            table[config] = {
                "checks": len(results),
                "results": _count(results),
                "to_house_m_median": _median(dist),
                "seconds_median": _median(secs),
                "seconds_max": max(secs, default=None),
            }
        out["groups"][name] = table
        regress = [
            row
            for row in rows
            if "both" in row
            and "alone" in row
            and "check" in row["both"]
            and row["alone"]["check"]["code"] not in ("BASIS-GEO-028", "BASIS-GEO-030")
        ]
        out["regression"][name] = {
            "checked": len(regress),
            "same": sum(same_decision(r["alone"]["check"], r["both"]["check"]) for r in regress),
            "tier_asked": sum(
                bool(r["both"]["check"].get("geocoder") or r["both"]["check"].get("parcel"))
                for r in regress
            ),
        }
        for row in rows:
            alone = row.get("alone") or {}
            if "judged" not in alone:
                continue
            case = by_case.get((row["set"], row["id"])) or {}
            before = pictured(alone["check"], alone["judged"], case)
            for config in CONFIGS[1:]:
                got = row.get(config) or {}
                if "judged" not in got:
                    continue
                after = pictured(got["check"], got["judged"], case)
                if after != before:
                    out["changed"].append(
                        {
                            "id": row["id"],
                            "set": row["set"],
                            "start": row["start"],
                            "config": config,
                            "state": case.get("state"),
                            "before": before,
                            "after": after,
                            "by": got["judged"]["by"],
                            "parcel_match": (got["check"].get("parcel") or {}).get("match"),
                            "moved_m": got["check"].get("moved_m"),
                            "to_house_m": got["judged"]["to_house_m"],
                            "geocoder_to_search_m": (got["check"].get("geocoder") or {}).get(
                                "to_search_m"
                            ),
                        }
                    )
    out["tier_why"] = _why_counts(done)
    return out


def _why_counts(done: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """Why each tier tied nothing on the refusals, per configuration."""
    out: dict[str, list[str]] = {}
    for row in done.values():
        for config in ("geocoder", "geocoder_nominatim", "parcel", "both"):
            got = (row.get(config) or {}).get("check")
            if not got or got.get("status") != "refused":
                continue
            g = got.get("geocoder") or {}
            p = got.get("parcel") or {}
            why = g.get("why") if config.startswith("geocoder") else p.get("why")
            if config == "both":
                why = f"geocoder: {g.get('why')} | parcel: {p.get('why')}"
            out.setdefault(config, []).append(str(why))
    return {k: _count(v) for k, v in out.items()}


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# The geocoder tier and the parcel tier, side by side (EVAL_REPORT 177)", ""]
    for name, table in doc["groups"].items():
        lines += [
            f"## {name}",
            "",
            "| Configuration | Checks | House | Another | Refused | Unchecked | "
            "Median to house m | Median s | Max s |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for config, t in table.items():
            r = t["results"]
            lines.append(
                f"| {config} | {t['checks']} | {r.get(HOUSE, 0)} | {r.get(OTHER, 0)} | "
                f"{r.get(REFUSED, 0)} | {r.get(UNCHECKED, 0)} | {t['to_house_m_median']} | "
                f"{t['seconds_median']} | {t['seconds_max']} |"
            )
        reg = doc["regression"][name]
        lines += ["", f"Regression (checks that did not refuse, both tiers on): {reg}", ""]
    lines += [
        "## Changed outcomes",
        "",
        "| Id | Set | Start | State | Config | Before | After | By | Lot match | Moved m | "
        "To house m | Geocoder to search m |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in doc["changed"]:
        lines.append(
            f"| {c['id']} | {c['set']} | {c['start']} | {c['state']} | {c['config']} | "
            f"{c['before']} | {c['after']} | {c['by']} | {c['parcel_match']} | {c['moved_m']} | "
            f"{c['to_house_m']} | {c['geocoder_to_search_m']} |"
        )
    lines += ["", "## Why the tiers tied nothing", ""]
    for config, whys in doc["tier_why"].items():
        lines.append(f"* {config}: {whys}")
    return "\n".join(lines) + "\n"


def run_report(args: argparse.Namespace) -> int:
    from evals import record

    rec = record.EvalRun.begin(
        args.out / "report", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    cases = _read(args.out / "cases.json")
    done = _read(args.out / "checks.json")
    doc = summarize(cases, done)
    for key, row in sorted(done.items()):
        alone = row.get("alone") or {}
        errors = [c for c in CONFIGS if "error" in (row.get(c) or {})]
        rec.case(
            key,
            "test_error" if errors or "judged" not in alone else "passed",
            detail={
                c: (row.get(c) or {}).get("judged", {}).get("result") for c in CONFIGS if c in row
            },
        )
    _write(args.out / "pin_geocoder.json", doc)
    (args.out / "pin_geocoder.md").write_text(markdown(doc), encoding="utf-8")
    print(markdown(doc))
    rec.finish({"checks": len(done), "changed": len(doc["changed"])})
    return 0


# ------------------------------------------------------------------ main


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="evals.pin_geocoder", description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)
    c = sub.add_parser("cases")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--typed", type=Path, required=True, help="section 174's run directory")
    c.add_argument("--pins", type=Path, required=True, help="section 140's 400-house run")
    c.add_argument("--first", type=Path, default=None, help="section 140's first run (search)")
    c.add_argument("--coverage", type=Path, required=True, help="section 130's 400-house run")
    g = sub.add_parser("geocode")
    g.add_argument("--out", type=Path, required=True)
    g.add_argument("--again", action="store_true")
    k = sub.add_parser("checks")
    k.add_argument("--out", type=Path, required=True)
    k.add_argument("--only", default="")
    k.add_argument("--again", action="store_true")
    k.add_argument("--configs", default="", help="with --again, only these configurations")
    k.add_argument(
        "--regression-every",
        type=int,
        default=1,
        help="run both tiers on every n-th check that did not refuse (1: every one)",
    )
    la = sub.add_parser("layers")
    la.add_argument("--out", type=Path, required=True)
    la.add_argument("--publics", type=Path, required=True)
    la.add_argument("--again", action="store_true")
    pi = sub.add_parser("pictures")
    pi.add_argument("--out", type=Path, required=True)
    pi.add_argument("--config", default="both", choices=CONFIGS[1:])
    pi.add_argument("--only", default="", help="these ids, changed or not")
    r = sub.add_parser("report")
    r.add_argument("--out", type=Path, required=True)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.stage == "cases":
        return run_cases(args)
    if args.stage == "geocode":
        return asyncio.run(run_geocode(args))
    if args.stage == "checks":
        return asyncio.run(run_checks(args))
    if args.stage == "layers":
        return asyncio.run(run_layers(args))
    if args.stage == "pictures":
        return asyncio.run(run_pictures(args))
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
