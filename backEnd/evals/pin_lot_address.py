"""``python -m evals.pin_lot_address``: would the lot's own address catch a pin placed on the
wrong house? (EVAL_REPORT 197). A measurement; nothing here is in the product.

Section 196.7 found a typed address where the placement check named a neighbour's house and
said nothing: the address point stood on the wrong lot. The county roll disagreed: the lot under
the named building records a different number. The parcel tier (``basis.geo.pin_parcel``) is
asked only after a refusal, so the roll was never read there. This harness reads it for every
check that names a building in sections 195 and 196 (478 checks, 441 naming one) and scores
candidate flags against the labels those sections already carry.

**One reading per check** (:func:`read_lots`): the lots within :data:`RADIUS_M` of the named
building's interior point, from the first open parcel layer covering it that answers with lots
and carries a site address. One request per named building and layer. Which lots the building
stands on is read two ways, side by side:

``footprint`` (the candidates below)
    the building's outline is sampled on a :data:`GRID` by :data:`GRID` grid; a lot holding
    :data:`SHARE` of the samples or more is *under* the building, a lot holding any sample is
    *touched*. One footprint on record often covers two attached houses or a whole row, each on
    its own lot (the development half: 3 of the 8 buildings a point reading flags).
``point`` (the first idea, kept as the baseline: ``flags_point``)
    only the lot holding the outline's interior point.

**How two addresses are compared** (:func:`compare`): the product's own comparison. The typed
line and the lot's site address are split by :func:`basis.geo.pin_check.split_line` and matched
by :func:`basis.geo.pin_parcel.match_lots` (USPS Publication 28 forms; a dropped directional
where one side names none; a number range holding the typed number), then the placement
check's own allowance for one typing slip in a street name of
:data:`basis.geo.pin_check.CLOSE_SPELLING_MIN` letters or more (``close_spelling``). What does
not match is classed, never guessed: ``no_address`` (blank, no leading number, or the number 0
that rolls write for an unnumbered lot), ``other_number`` (the typed street, another number),
``other_direction`` (the same number and street, opposite directionals), ``other_street``.

**The candidates** (:data:`CANDIDATES`, :func:`flags`), each a flag on a named building, never
a move and never a refusal:

``differs``
    no lot the building touches records the typed address, and a lot under it records
    another one;
``other_number``
    ``differs``, and each such address is on the typed street with another number (the
    neighbour's house; a corner lot recorded on its side street is not flagged);
``elsewhere``
    ``differs``, and a lot the building does not touch, within :data:`RADIUS_M`, records the
    typed address: the roll puts the address on another lot;
``other_number_elsewhere``
    both.

A lot with no usable address, no lot under the building and a layer that does not answer are
all silent: a missing record is not a disagreement.

**The split, frozen before the held-out half is read** (:func:`half`): a house is in the
development half when the SHA-256 of its id is even, else held out; every check of a house is
in one half. ``freeze`` writes the rule (:data:`RULE`), its hash and the commit; ``run --half
heldout`` refuses without a freeze whose hash is the code's.

**Truth** (:func:`truth_of`): each check's result as sections 195 and 196 judged it (``house``
or ``another building``), and beside it section 196.7's public-record verdicts where the check
names the building the verdict is about: "check is on the house" reads ``house``, "label is on
the house" reads ``another building``, "cannot say" is set apart as ``unsettled``. No label is
changed.

Stages: ``run`` (one half, or ``all`` for the repeat from stored answers; resumable; the
remembered answers mean a public server is asked once per question), ``freeze``, ``compare``
(two runs member for member), ``report``.

Nothing paid; no Google page load; only site-address and lot-id fields are requested, never an
owner. Addresses, points and lot ids stay in ``--out``.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

COMPONENT: Final = "pin_lot_address"
VERSION: Final = "v1"
#: How far round the named building's interior point lots are read.
RADIUS_M: Final = 100.0
#: The outline is sampled on a GRID x GRID grid over its bounding box (the points inside it).
GRID: Final = 15
#: The share of an outline's samples a lot must hold to be under the building.
SHARE: Final = 0.10
HOUSE: Final = "house"
OTHER: Final = "another building"
UNSETTLED: Final = "unsettled"
NAMED: Final = ("on_building", "moved")
CANDIDATES: Final = ("differs", "other_number", "elsewhere", "other_number_elsewhere")
SAME: Final = "same"
NO_ADDRESS: Final = "no_address"
NO_LOT: Final = "no_lot"
OTHER_NUMBER: Final = "other_number"
OTHER_DIRECTION: Final = "other_direction"
OTHER_STREET: Final = "other_street"
MIXED: Final = "mixed"
DIFFERING: Final = (OTHER_NUMBER, OTHER_DIRECTION, OTHER_STREET)
HALVES: Final = ("dev", "heldout")
VERDICTS: Final = {
    "check is on the house": HOUSE,
    "label is on the house": OTHER,
    "cannot say": UNSETTLED,
}
#: Everything the held-out half must be scored with, frozen by ``freeze``.
RULE: Final[dict[str, Any]] = {
    "radius_m": RADIUS_M,
    "grid": GRID,
    "share": SHARE,
    "under": "lots holding SHARE of the outline's grid samples; touched: any sample; "
    "baseline: the lot holding the outline's interior point",
    "compare": "pin_check.split_line + pin_parcel.match_lots (exact, direction_dropped, "
    "number_range), then one typing slip (close_spelling); else no_address / other_number / "
    "other_direction / other_street",
    "same_when": "any touched lot records the typed address",
    "elsewhere": "untouched lots within the radius recording the typed address",
    "zero_number_is_no_address": True,
    "candidates": list(CANDIDATES),
    "silent": ["no_lot", "no_address", "layer failed", "typed line without a number"],
    "split": "sha256(house id) even: dev; odd: heldout",
    "truth": "sections 195/196 judged result; 196.7 verdicts beside it where the outline is "
    "the verdict's",
}


def rule_hash() -> str:
    return hashlib.sha256(json.dumps(RULE, sort_keys=True).encode()).hexdigest()


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ the split


def half(house_id: str) -> str:
    """``dev`` or ``heldout`` by the parity of the SHA-256 of the house id."""
    return HALVES[int(hashlib.sha256(house_id.encode()).hexdigest(), 16) % 2]


# ------------------------------------------------------------------ layers


@dataclass(frozen=True, slots=True)
class Layer:
    """An open parcel layer whose lots carry a site address, in one or several fields."""

    id: str
    url: str
    id_field: str
    address_fields: tuple[str, ...]
    bbox: tuple[float, float, float, float]
    registry: bool

    def covers(self, lon: float, lat: float) -> bool:
        west, south, east, north = self.bbox
        return west <= lon <= east and south <= lat <= north


def registry_layers(sources: Sequence[Any]) -> list[Layer]:
    """The layers the product's parcel tier would ask (``pin_parcel.layers_for``'s rule)."""
    return [
        Layer(s.id, s.url, s.fields.id, (s.fields.address,), tuple(s.bbox), True)
        for s in sources
        if s.kind == "parcels"
        and s.status == "available"
        and s.protocol == "arcgis-feature"
        and s.fields is not None
        and s.fields.address
    ]


def extra_layers(doc: Sequence[Mapping[str, Any]]) -> list[Layer]:
    """Public layers outside the registry (a private file: a county's layer names a place)."""
    out = []
    for d in doc:
        west, south, east, north = (float(v) for v in d["bbox"])
        out.append(
            Layer(
                str(d["id"]),
                str(d["url"]),
                str(d["id_field"]),
                tuple(str(f) for f in d["address_fields"]),
                (west, south, east, north),
                False,
            )
        )
    return out


def covering(layers: Sequence[Layer], lon: float, lat: float) -> list[Layer]:
    """The layers whose box holds the point, the registry's first."""
    return sorted((x for x in layers if x.covers(lon, lat)), key=lambda x: not x.registry)


# ------------------------------------------------------------------ comparing addresses


def site_line(props: Mapping[str, Any], fields: Sequence[str]) -> str:
    """A lot's site address as one line: its address field, or its number, prefix, street and
    suffix fields joined. A number stored as 123.0 reads 123."""
    parts = []
    for name in fields:
        value = props.get(name)
        if value is None:
            continue
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        text = str(value).strip()
        if text:
            parts.append(text)
    return " ".join(parts)


def _name_and_type(street: str) -> tuple[str, str | None]:
    """A street in its one spelling as its name and its USPS street type, when it ends in one
    and has a name before it ("EXAMPLE RD": EXAMPLE, RD; "EXAMPLE": EXAMPLE, None)."""
    from basis.geo import pin_check as pc

    tokens = street.split()
    if len(tokens) > 1 and tokens[-1] in set(pc.SUFFIXES.values()):
        return " ".join(tokens[:-1]), tokens[-1]
    return street, None


def compare(typed: str, site: str, *, type_dropped: bool = False) -> dict[str, Any]:
    """How a lot's site address stands against the typed line (module docstring):
    ``{"class", "how"}``; ``class`` is ``typed_unusable`` when the typed line has no number.
    ``type_dropped`` is the what-if of section 197.6, not part of the frozen rule: a roll that
    writes the street without its type ("10 EXAMPLE" for Example Road) is the typed street where
    exactly one of the two names a type and the names are equal."""
    from basis.geo import pin_check as pc
    from basis.geo import pin_parcel as pp

    typed_parts = pc.split_line(typed)
    if typed_parts is None:
        return {"class": "typed_unusable", "how": None}
    key = pc.address_key(*typed_parts)
    lot = {"properties": {"line": site}, "geometry": {"coordinates": 0}}
    matched, how = pp.match_lots([lot], "line", key)
    if matched:
        return {"class": SAME, "how": how}
    parts = pc.split_line(site)
    if parts is None or not pc.number_key(parts[0]).strip("0"):
        return {"class": NO_ADDRESS, "how": None}
    loose_typed = pc.street_key(typed_parts[1], directions=False)
    loose_site = pc.street_key(parts[1], directions=False)
    same_number = pc.number_key(parts[0]) == pc.number_key(typed_parts[0])
    if loose_site != loose_typed:
        slip = len(loose_typed) >= pc.CLOSE_SPELLING_MIN and pc.one_edit_apart(
            loose_site, loose_typed
        )
        if slip and same_number:
            return {"class": SAME, "how": "close_spelling"}
        if type_dropped:
            (typed_name, typed_type), (site_name, site_type) = (
                _name_and_type(loose_typed),
                _name_and_type(loose_site),
            )
            if typed_name == site_name and (typed_type is None) != (site_type is None):
                if same_number:
                    return {"class": SAME, "how": "type_dropped"}
                return {"class": OTHER_NUMBER, "how": None}
        return {"class": OTHER_STREET, "how": None}
    if same_number:
        return {"class": OTHER_DIRECTION, "how": None}
    return {"class": OTHER_NUMBER, "how": None}


def lot_class(classes: Sequence[str]) -> str:
    """The lots under one building as one class: ``same`` when any lot records the typed
    address; ``no_lot``; ``no_address`` when none records a usable one; else the one differing
    class they share, or ``mixed``."""
    if not classes:
        return NO_LOT
    if SAME in classes:
        return SAME
    differing = sorted({c for c in classes if c in DIFFERING})
    if not differing:
        return NO_ADDRESS
    return differing[0] if len(differing) == 1 else MIXED


def flags(under: str, elsewhere: int) -> dict[str, bool]:
    """Each candidate's flag from the class of the lots under the building and the number of
    other lots near that record the typed address."""
    differs = under in DIFFERING or under == MIXED
    number = under == OTHER_NUMBER
    return {
        "differs": differs,
        "other_number": number,
        "elsewhere": differs and elsewhere > 0,
        "other_number_elsewhere": number and elsewhere > 0,
    }


# ------------------------------------------------------------------ one reading


def _distinct(features: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Each lot once: a layer that returns one polygon twice is one lot."""
    seen: set[str] = set()
    out = []
    for f in features:
        geometry = f.get("geometry")
        if not isinstance(geometry, dict):
            continue
        ident = json.dumps(geometry.get("coordinates"))
        if ident not in seen:
            seen.add(ident)
            out.append(f)
    return out


def footprint_samples(
    outline: Sequence[Sequence[float]] | None, at: Sequence[float], grid: int = GRID
) -> list[tuple[float, float]]:
    """The points of a ``grid`` by ``grid`` grid over the outline's bounding box that fall
    inside it; the interior point alone when there is no outline or no grid point falls in."""
    from basis.geo import pin_check as pc

    here = (float(at[0]), float(at[1]))
    if not outline or len(outline) < 3:
        return [here]
    ring = [(float(p[0]), float(p[1])) for p in outline]
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    west, south, wide, high = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    out = []
    for i in range(grid):
        for j in range(grid):
            point = (west + (i + 0.5) / grid * wide, south + (j + 0.5) / grid * high)
            if pc.inside(point, ring):
                out.append(point)
    return out or [here]


def _holds(lot: Mapping[str, Any], points: Sequence[Sequence[float]]) -> int:
    """How many of ``points`` the lot's polygon holds (its bounding box is tried first)."""
    from basis.geo.geometry import geojson_bounds, point_in_geojson

    west, south, east, north = geojson_bounds(dict(lot["geometry"]))
    return sum(
        west <= p[0] <= east
        and south <= p[1] <= north
        and point_in_geojson(p[0], p[1], lot["geometry"])
        for p in points
    )


def reading(
    features: Sequence[Mapping[str, Any]],
    layer: Layer,
    typed: str,
    at: Sequence[float],
    outline: Sequence[Sequence[float]] | None = None,
    label_at: Sequence[float] | None = None,
    *,
    type_dropped: bool = False,
) -> dict[str, Any]:
    """The lots a layer returned, read for one named building (pure; module docstring).

    ``under``: the class of the lots the building stands on by its footprint
    (:func:`lot_class`; ``same`` when any touched lot records the typed address);
    ``elsewhere``: how many untouched lots record the typed address; ``under_point`` and
    ``elsewhere_point``: the same by the interior point ``at`` alone; ``label_same_lot``:
    whether the labelled building's point ``label_at`` is on a lot the building touches (None
    when it is on no lot read, or not given)."""
    from basis.geo import pin_check as pc

    lots = _distinct(features)
    samples = footprint_samples(outline, at)
    share = [_holds(f, samples) / len(samples) for f in lots]
    holds = [_holds(f, [at]) == 1 for f in lots]
    lines = [site_line(f.get("properties") or {}, layer.address_fields) for f in lots]
    compared = [compare(typed, line, type_dropped=type_dropped) for line in lines]
    classes = [c["class"] for c in compared]
    hows = [c["how"] for c in compared]
    touched = [s > 0 for s in share]
    under = [c for c, s in zip(classes, share, strict=True) if s >= SHARE]
    if any(c == SAME and t for c, t in zip(classes, touched, strict=True)):
        cls = SAME
    else:
        cls = lot_class(under)
    cls_point = lot_class([c for c, h in zip(classes, holds, strict=True) if h])
    elsewhere = sum(c == SAME and not t for c, t in zip(classes, touched, strict=True))
    elsewhere_point = sum(c == SAME and not h for c, h in zip(classes, holds, strict=True))
    if pc.split_line(typed) is None:
        cls = cls_point = "typed_unusable"
    label_same: bool | None = None
    if label_at is not None:
        on = [_holds(f, [label_at]) == 1 for f in lots]
        if any(on):
            label_same = any(a and t for a, t in zip(on, touched, strict=True))
    return {
        "layer": layer.id,
        "lots": len(lots),
        "samples": len(samples),
        "touched_lots": sum(touched),
        "under_lots": len(under),
        "under": cls,
        "under_how": next(
            (h for c, h, t in zip(classes, hows, touched, strict=True) if c == SAME and t), None
        ),
        "under_point": cls_point,
        "with_address": sum(c != NO_ADDRESS for c in classes),
        "elsewhere": elsewhere,
        "elsewhere_point": elsewhere_point,
        "label_same_lot": label_same,
        "flags": flags(cls, elsewhere),
        "flags_point": flags(cls_point, elsewhere_point),
    }


def silent(layer: str | None, why: str) -> dict[str, Any]:
    """A check with no lot record to read: every candidate stays silent."""
    return {
        "layer": layer,
        "lots": 0,
        "samples": 0,
        "touched_lots": 0,
        "under_lots": 0,
        "under": why,
        "under_how": None,
        "under_point": why,
        "with_address": 0,
        "elsewhere": 0,
        "elsewhere_point": 0,
        "label_same_lot": None,
        "flags": dict.fromkeys(CANDIDATES, False),
        "flags_point": dict.fromkeys(CANDIDATES, False),
    }


def lot_query(layer: Layer, at: Sequence[float], radius_m: float = RADIUS_M) -> dict[str, str]:
    """The layer query for the lots round ``at``: lot id and site-address fields only."""
    return {
        "geometry": f"{at[0]},{at[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": ",".join(dict.fromkeys([layer.id_field, *layer.address_fields])),
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "geojson",
    }


async def read_lots(
    client: Any,
    layers: Sequence[Layer],
    typed: str,
    at: Sequence[float],
    outline: Sequence[Sequence[float]] | None,
    label_at: Sequence[float] | None,
    timing: dict[str, float],
    *,
    type_dropped: bool = False,
) -> dict[str, Any]:
    """The reading from the first covering layer that answers with lots; ``silent`` when no
    layer covers the point, none answers, or none has a lot within reach."""
    cover = covering(layers, at[0], at[1])
    if not cover:
        return silent(None, "no_layer")
    failed = None
    for layer in cover:
        url = f"{layer.url.rstrip('/')}/query"
        params = lot_query(layer, at)
        started, before = time.monotonic(), getattr(client, "asked", 0)
        try:
            answer = (await client.get(url, params)).json()
        except Exception as exc:  # the harness records any failure and goes on
            failed = (layer.id, type(exc).__name__)
            continue
        if getattr(client, "asked", 0) > before:
            timing[f"{layer.id}|{params['geometry']}"] = round(time.monotonic() - started, 2)
        features = answer.get("features") if isinstance(answer, dict) else None
        if not isinstance(answer, dict) or "error" in answer or not isinstance(features, list):
            failed = (layer.id, "bad answer")
            continue
        if not features:
            continue
        lots = [f for f in features if isinstance(f, dict)]
        got = reading(lots, layer, typed, at, outline, label_at, type_dropped=type_dropped)
        props = answer.get("properties")
        got["truncated"] = bool(
            answer.get("exceededTransferLimit")
            or (isinstance(props, dict) and props.get("exceededTransferLimit"))
        )
        return got
    if failed is not None:
        return silent(failed[0], "layer_failed")
    return silent(cover[0].id, "no_lots_in_reach")


# ------------------------------------------------------------------ the checks


def truth_of(
    row: Mapping[str, Any], verdicts: Mapping[str, Any], verdict_rings: Mapping[str, Any]
) -> dict[str, Any]:
    """The check's result as judged, and section 196.7's verdict beside it where the check
    names the building the verdict is about (the outline section 196's typed check named)."""
    from evals import address_pins as ap

    judged = row["shipped"]["judged"]["result"]
    out: dict[str, Any] = {"judged": judged, "verdict": None, "with_verdicts": judged}
    house = verdicts.get(row["id"])
    ring = verdict_rings.get(row["id"])
    outline = row["shipped"]["check"].get("outline")
    if house is not None and ring is not None and outline is not None:
        if ap.same_ring(outline, ring):
            out["verdict"] = house
            out["with_verdicts"] = VERDICTS[house]
    return out


def load_checks(args: argparse.Namespace) -> list[dict[str, Any]]:
    """Every check of sections 195 and 196 in one list: key, house, set, first pin, typed line,
    the shipped check and its judged result, and where the label is."""
    from basis.geo import pin_check as pc

    out = []
    for prefix, checks_path, cases_path in (
        ("195", args.checks195, args.cases195),
        ("196", args.checks196, args.cases196),
    ):
        cases = {(c["set"], c["id"]): c for c in _read(cases_path)}
        for key, row in sorted(_read(checks_path).items()):
            case = cases[(row["set"], row["id"])]
            truth = case.get("truth") or {}
            label_at = None
            if truth.get("ring"):
                try:
                    label_at = list(pc.interior_point([(p[0], p[1]) for p in truth["ring"]]))
                except ValueError:
                    label_at = None
            if label_at is None and truth.get("point") and not truth.get("from_search"):
                label_at = [float(truth["point"][0]), float(truth["point"][1])]
            out.append(
                {
                    "key": f"{prefix}:{key}",
                    "section": prefix,
                    "id": row["id"],
                    "set": row["set"],
                    "start": row["start"],
                    "half": half(row["id"]),
                    "line": case["line"],
                    "state": case.get("state"),
                    "shipped": row["shipped"],
                    "label_at": label_at,
                }
            )
    return out


def building_point(check: Mapping[str, Any]) -> list[float] | None:
    """The named building's interior point (its outline's), else the check's own point."""
    from basis.geo import pin_check as pc

    outline = check.get("outline")
    if outline:
        try:
            x, y = pc.interior_point([(float(p[0]), float(p[1])) for p in outline])
            return [round(x, 7), round(y, 7)]
        except ValueError:
            pass
    point = check.get("point")
    return None if not point else [float(point[0]), float(point[1])]


def load_layers(args: argparse.Namespace) -> list[Layer]:
    from basis.geo import registry

    layers = registry_layers(registry.load())
    if args.extra_sources:
        layers += extra_layers(_read(args.extra_sources))
    return layers


def load_verdicts(args: argparse.Namespace, checks: Sequence[Mapping[str, Any]]) -> tuple[Any, Any]:
    """Section 196.7's verdicts by house, and the outline each is about: the one section 196's
    typed check named at that house."""
    if not args.verdicts:
        return {}, {}
    verdicts = {h: d["verdict"] for h, d in _read(args.verdicts)["houses"].items()}
    rings = {
        c["id"]: c["shipped"]["check"].get("outline")
        for c in checks
        if c["section"] == "196" and c["id"] in verdicts
    }
    return verdicts, rings


async def run_run(args: argparse.Namespace) -> int:
    from evals import pin_dwelling as pd

    if args.half != "dev":
        frozen = args.out / "frozen.json"
        if not frozen.is_file() or _read(frozen)["rule_sha256"] != rule_hash():
            print("refused: the held-out half is read only after `freeze` on this rule")
            return 2
    checks = load_checks(args)
    layers = load_layers(args)
    verdicts, rings = load_verdicts(args, checks)
    whatif = getattr(args, "whatif", None)
    if whatif is not None and not all((args.out / f"rows_{h}.json").is_file() for h in HALVES):
        print("refused: a what-if is read only after both halves are scored on the frozen rule")
        return 2
    path = args.out / (f"rows_{args.half}.json" if whatif is None else f"rows_whatif_{whatif}.json")
    done: dict[str, Any] = _read(path) if path.is_file() and not args.again else {}
    timing_path = args.out / "timing.json"
    timing: dict[str, float] = _read(timing_path) if timing_path.is_file() else {}
    client = pd.disk_client(args.answers)
    todo = [c for c in checks if whatif is not None or args.half in ("all", c["half"])]
    try:
        for n, c in enumerate(todo):
            if c["key"] in done:
                continue
            check = c["shipped"]["check"]
            base = {
                "id": c["id"],
                "set": c["set"],
                "start": c["start"],
                "section": c["section"],
                "half": c["half"],
                "state": c["state"],
                "status": check["status"],
                "by": check.get("by"),
            }
            if check["status"] not in NAMED:
                done[c["key"]] = {**base, "truth": None, "lot": None}
                continue
            at = building_point(check)
            lot = (
                silent(None, "no_point")
                if at is None
                else await read_lots(
                    client,
                    layers,
                    c["line"],
                    at,
                    check.get("outline"),
                    c["label_at"],
                    timing,
                    type_dropped=whatif == "type_dropped",
                )
            )
            done[c["key"]] = {**base, "truth": truth_of(c, verdicts, rings), "lot": lot}
            print(n, c["key"], lot["layer"], lot["under"], lot["elsewhere"], flush=True)
            if n % 25 == 0:
                _write(path, done)
                _write(timing_path, timing)
    finally:
        asked, seconds = client.asked, round(client.seconds, 1)
        await client.aclose()
        _write(path, done)
        _write(timing_path, timing)
    meta_path = args.out / "run_meta.json"
    meta = _read(meta_path) if meta_path.is_file() else {}
    name = args.half if whatif is None else f"whatif_{whatif}"
    was = meta.get(name, {"asked": 0, "seconds": 0.0})
    meta[name] = {
        "asked": was["asked"] + asked,
        "seconds": round(was["seconds"] + seconds, 1),
        "checks": len(done),
    }
    _write(meta_path, meta)
    print("requests made of the public servers:", asked, "in", seconds, "s", flush=True)
    return 0


def run_freeze(args: argparse.Namespace) -> int:
    """Write the rule, its hash and the commit; refuses a dirty tree or an existing freeze."""
    path = args.out / "frozen.json"
    if path.is_file():
        print("refused: already frozen")
        return 2
    here = Path(__file__).resolve().parent
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "."], cwd=here, capture_output=True, text=True
    ).stdout.strip()
    if dirty and not args.allow_dirty:
        print("refused: commit the harness before freezing")
        return 2
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True
    ).stdout.strip()
    _write(
        path,
        {
            "rule": RULE,
            "rule_sha256": rule_hash(),
            "commit": sha,
            "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "note": args.note,
        },
    )
    print("frozen", rule_hash()[:16], sha[:8])
    return 0


# ------------------------------------------------------------------ compare, report


def differing(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    """The check keys two runs do not agree on, member for member."""
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def run_compare(args: argparse.Namespace) -> int:
    mine: dict[str, Any] = {}
    for name in HALVES:
        mine.update(_read(args.out / f"rows_{name}.json"))
    diff = differing(mine, _read(args.other / "rows_all.json"))
    print(json.dumps({"differing": len(diff), "keys": diff[:20]}))
    return 1 if diff else 0


def tally(
    rows: Sequence[Mapping[str, Any]], truth: str = "judged", by: str = "footprint"
) -> dict[str, Any]:
    """Coverage and, per candidate, the flags on checks that are the house (false flags) and on
    checks that are another building (catches), by ``truth`` (``judged`` or
    ``with_verdicts``) and by how the lots under the building are read (``footprint`` or
    ``point``). ``readable``: the check has a lot under the building with a usable address
    (``same`` or a differing class)."""
    under_key, flags_key = (
        ("under", "flags") if by == "footprint" else ("under_point", "flags_point")
    )
    named = [r for r in rows if r["lot"] is not None]
    readable = [r for r in named if r["lot"][under_key] in (SAME, MIXED, *DIFFERING)]
    out: dict[str, Any] = {
        "checks": len(rows),
        "named": len(named),
        "layer": sum(r["lot"]["layer"] is not None for r in named),
        "lots_read": sum(r["lot"]["lots"] > 0 for r in named),
        "readable": len(readable),
        "under": {
            c: sum(r["lot"][under_key] == c for r in named)
            for c in sorted({r["lot"][under_key] for r in named})
        },
        "truth": truth,
        "by": by,
        "house": sum(r["truth"][truth] == HOUSE for r in named),
        "other": sum(r["truth"][truth] == OTHER for r in named),
        "unsettled": sum(r["truth"][truth] == UNSETTLED for r in named),
        "readable_house": sum(r["truth"][truth] == HOUSE for r in readable),
        "readable_other": sum(r["truth"][truth] == OTHER for r in readable),
        "candidates": {},
    }
    for name in CANDIDATES:
        flagged = [r for r in named if r["lot"][flags_key][name]]
        out["candidates"][name] = {
            "flagged": len(flagged),
            "false_flags": sum(r["truth"][truth] == HOUSE for r in flagged),
            "catches": sum(r["truth"][truth] == OTHER for r in flagged),
            "unsettled": sum(r["truth"][truth] == UNSETTLED for r in flagged),
            "false_flag_houses": sorted({r["id"] for r in flagged if r["truth"][truth] == HOUSE}),
            "catch_houses": sorted({r["id"] for r in flagged if r["truth"][truth] == OTHER}),
        }
    return out


def by_layer(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Coverage per layer: named checks it answered, those with a lot under the building, and
    those whose lot records a usable address."""
    named = [r for r in rows if r["lot"] is not None]
    out: dict[str, Any] = {}
    for layer in sorted({str(r["lot"]["layer"]) for r in named}):
        mine = [r for r in named if str(r["lot"]["layer"]) == layer]
        out[layer] = {
            "checks": len(mine),
            "houses": len({r["id"] for r in mine}),
            "lots_read": sum(r["lot"]["lots"] > 0 for r in mine),
            "lot_under": sum(r["lot"]["under_lots"] > 0 for r in mine),
            "readable": sum(r["lot"]["under"] in (SAME, MIXED, *DIFFERING) for r in mine),
            "no_address": sum(r["lot"]["under"] == NO_ADDRESS for r in mine),
            "truncated": sum(bool(r["lot"].get("truncated")) for r in mine),
        }
    return out


def other_checks(rows: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every named check judged ``another building``, with what the lots say."""
    out = []
    for key, r in sorted(rows.items()):
        if r["lot"] is None or r["truth"]["judged"] != OTHER:
            continue
        lot = r["lot"]
        out.append(
            {
                "key": key,
                "id": r["id"],
                "half": r["half"],
                "state": r["state"],
                "layer": lot["layer"],
                "under": lot["under"],
                "under_point": lot["under_point"],
                "touched_lots": lot["touched_lots"],
                "elsewhere": lot["elsewhere"],
                "label_same_lot": lot["label_same_lot"],
                "verdict": r["truth"]["verdict"],
                "flags": [c for c in CANDIDATES if lot["flags"][c]],
                "flags_point": [c for c in CANDIDATES if lot["flags_point"][c]],
            }
        )
    return out


def summarize(rows: Mapping[str, Mapping[str, Any]], timing: Mapping[str, float]) -> dict[str, Any]:
    groups = {
        "dev": [r for r in rows.values() if r["half"] == "dev"],
        "heldout": [r for r in rows.values() if r["half"] == "heldout"],
        "all": list(rows.values()),
        "registry layers only": [
            r
            for r in rows.values()
            if r["lot"] is None
            or r["lot"]["layer"] is None
            or not str(r["lot"]["layer"]).startswith("x-")
        ],
        "typed": [r for r in rows.values() if r["start"] == "earth" and r["set"] != "s140"],
    }
    seconds = sorted(timing.values())
    return {
        "rule_sha256": rule_hash(),
        "tables": {
            name: {
                f"{t}:{by}": tally(rs, t, by)
                for t in ("judged", "with_verdicts")
                for by in ("footprint", "point")
            }
            for name, rs in groups.items()
        },
        "by_layer": by_layer(list(rows.values())),
        "another_building": other_checks(rows),
        "verdict_houses": {
            key: {"verdict": r["truth"]["verdict"], "under": r["lot"]["under"],
                  "elsewhere": r["lot"]["elsewhere"],
                  "flags": [c for c in CANDIDATES if r["lot"]["flags"][c]]}
            for key, r in sorted(rows.items())
            if r["lot"] is not None and r["truth"]["verdict"] is not None
        },
        "timing": {
            "requests": len(seconds),
            "total_s": round(sum(seconds), 1),
            "median_s": seconds[len(seconds) // 2] if seconds else None,
            "p90_s": seconds[int(len(seconds) * 0.9)] if seconds else None,
            "max_s": seconds[-1] if seconds else None,
        },
    }  # fmt: skip


def run_report(args: argparse.Namespace) -> int:
    from evals import record

    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rows: dict[str, Any] = {}
    for name in HALVES:
        rows.update(_read(args.out / f"rows_{name}.json"))
    timing_path = args.out / "timing.json"
    doc = summarize(rows, _read(timing_path) if timing_path.is_file() else {})
    doc["frozen"] = _read(args.out / "frozen.json")
    whatif_path = args.out / "rows_whatif_type_dropped.json"
    if whatif_path.is_file():
        after = _read(whatif_path)
        doc["whatif_type_dropped"] = {
            "not_frozen": "seen after the held-out half was scored; no fresh house tests it",
            "tables": summarize(after, {})["tables"],
            "changed": {
                key: {
                    "before": [rows[key]["lot"]["under"], rows[key]["lot"]["elsewhere"]],
                    "after": [r["lot"]["under"], r["lot"]["elsewhere"]],
                    "truth": r["truth"]["with_verdicts"],
                    "flags": [c for c in CANDIDATES if r["lot"]["flags"][c]],
                }
                for key, r in sorted(after.items())
                if r["lot"] is not None
                and (r["lot"]["under"], r["lot"]["elsewhere"])
                != (rows[key]["lot"]["under"], rows[key]["lot"]["elsewhere"])
            },
        }
    meta_path = args.out / "run_meta.json"
    doc["requests"] = _read(meta_path) if meta_path.is_file() else None
    for key, row in sorted(rows.items()):
        if row["lot"] is None:
            continue
        flagged = row["lot"]["flags"]["other_number"]
        wrong = row["truth"]["with_verdicts"] == OTHER
        ok = not flagged if row["truth"]["with_verdicts"] == HOUSE else True
        rec.case(
            key,
            record.PASSED if ok else record.FAILED,
            kind="catch" if wrong else "regression",
            detail={"under": row["lot"]["under"], "flags": row["lot"]["flags"],
                    "truth": row["truth"]},
        )  # fmt: skip
    _write(args.out / "pin_lot_address.json", doc)
    print(json.dumps(doc, indent=1))
    rec.finish(
        {"tables": {k: doc["tables"][k]["with_verdicts:footprint"] for k in ("dev", "heldout")}}
    )
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals.pin_lot_address", description=__doc__)
    p.add_argument("stage", choices=("run", "freeze", "compare", "report"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--half", choices=(*HALVES, "all"), default="dev")
    p.add_argument("--whatif", choices=("type_dropped",), help="section 197.6; not frozen")
    p.add_argument("--checks195", type=Path, help="section 195's checks.json")
    p.add_argument("--cases195", type=Path, help="section 177's cases.json")
    p.add_argument("--checks196", type=Path, help="section 196's checks.json")
    p.add_argument("--cases196", type=Path, help="section 196's cases.json")
    p.add_argument("--verdicts", type=Path, help="section 196.7's verdicts.json")
    p.add_argument("--extra-sources", type=Path, help="public layers outside the registry")
    p.add_argument("--answers", type=Path, help="the remembered public answers (run)")
    p.add_argument("--other", type=Path, help="the repeat run's directory (compare)")
    p.add_argument("--note", default="", help="what was seen before the freeze (freeze)")
    p.add_argument("--allow-dirty", action="store_true")
    p.add_argument("--again", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.stage == "run":
        return asyncio.run(run_run(args))
    if args.stage == "freeze":
        return run_freeze(args)
    if args.stage == "compare":
        return run_compare(args)
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
