"""``python -m evals.combine_sources``: the outside of a house measured three ways on the same
houses: the laser alone, Google Earth alone, and both (EVAL_REPORT 171).

The founder's question: where a house has both the public lidar and Google Earth, which does
Basis believe; and where it has only Google Earth (about 6 % of US addresses have no lidar),
what is still measured. Three setups, scored side by side on houses whose true measurements are
known:

1. **Laser only** (today's default): the lidar shell through the product's own code
   (:func:`basis.geo.shell.derive_kept` with the arguments the product's settings pass:
   :data:`PRODUCT_HOW`, the footprint on record, nine re-reads of the wall height) and the rows
   :func:`basis.domain.measure_drafts.exterior_drafts` drafts from it under the product's
   settings.
2. **Google Earth only** (as if the address had no lidar): the roof outline from SAM 3's stored
   answers on the overhead picture (the phrase "roof", the instance under the same pin the
   laser is read at), scaled by the picture's own ground size; the wall height from the street
   panorama with its depth map and no lidar (:func:`street_height`); the siding their product;
   the Earth ruler where a stored reading exists. What an overhead picture cannot give (the
   roof's slope; which edges are eaves) is counted as blank.
3. **Both**: the laser's numbers, checked against the overhead outline and the footprint on
   record and the laser's wall height against the street's, with named rules
   (:data:`AGREE_IOU`, :data:`HEIGHT_AGREE`) set before the scores were read; and the rules that
   change a number (the footprint as referee, the mean of two wall heights) scored against the
   laser alone, house by house (paired bootstrap).

**Truth sets.** 33 Fairfax houses (the county's surveyed roof outlines; outline shape only),
the six HABS houses standing unchanged (measured drawings: wall perimeter, long side, eave
height, wall face; roof plan, roof surface and gutters on two), and the 199 houses drawn by
population (no measured truth: each drafted roof read on a picture, section 159) for how often
the footprint on record would flag a wrong laser draft.

Free: stored points, stored SAM 3 answers, stored street measurements, stored readings. The
only requests are the footprint on record at each Fairfax pin (the product's own reader, one
public request a house, kept in the run folder and read from there on a second run). The
Fairfax houses are private homes: every file this writes goes under the private data folder.

Usage (from ``backEnd/``)::

    uv run python -m evals.combine_sources \\
        --out "$BASIS_EVAL_DATA_DIR/verification/combine_sources/v1/<run>"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.domain import measure_drafts as md
from basis.geo import datum, shell, structures
from basis.geo import outline as ol
from basis.geo.http import PoliteClient, SourceError
from basis.vision import site_items as si
from basis.vision.localize import Instance
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import outline_product as op
from evals import outline_sam as osam
from evals import site_truth as st

COMPONENT: Final = "combine_sources"
VERSION: Final = "v1"
Ring = list[tuple[float, float]]
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT

#: The arguments the gather passes :func:`basis.geo.shell.derive` under the product's default
#: settings when this was measured (``GEO_LIDAR_OUTLINE`` grid, the default until EVAL_REPORT
#: 194 made it squared, ``GEO_SHELL_PIECES`` one, ``GEO_SHELL_OLD_CLASSES``
#: read, ``GEO_SHELL_WALL_PLANES`` drop; the datum move is added per house). A test holds the
#: others to ``Settings``' defaults.
PRODUCT_HOW: Final[dict[str, Any]] = {
    "outline": "grid",
    "pieces": "one",
    "old_classes": "read",
    "wall_planes": "drop",
}
PRODUCT_KEEP: Final = "larger"  # GEO_SHELL_KEEP
PRODUCT_HEIGHT_READS: Final = 9  # GEO_SHELL_HEIGHT_READS
PRODUCT_CUT_ROOF: Final = "refuse"  # MEASURE_DRAFTS_CUT_ROOF
PRODUCT_SIZE_CHECK: Final = "refuse"  # MEASURE_DRAFTS_SIZE_CHECK
PRODUCT_WALL_HEIGHT: Final = "reread"  # MEASURE_DRAFTS_WALL_HEIGHT

#: The SAM 3 phrase the overhead outline is taken from (section 128.3: "roof" and "house" are
#: the two phrases within each other's interval; "roof" is the one the site-item drafts use).
PHRASE: Final = "roof"
#: The outline check: below this overlap the laser and the overhead outline are not the same
#: roof (the ISPRS benchmark's correspondence is 50 % overlap each way; set before scoring).
AGREE_IOU: Final = 0.5
#: Also reported, not used by the rules: how the flag count moves with the line.
FLAG_LINES: Final = (0.5, 0.6, 0.7)
#: The wall height check: the street's height more than this share from the laser's.
HEIGHT_AGREE: Final = 0.10
#: Street heights that use no lidar, best first (section 145.5): the depth map's distance with
#: the depth map's own foot, else with the foot placed on the picture. The road datum is never
#: used (9 to 23 % high against the drawings).
STREET_NO_LIDAR: Final = ("depth / depth foot", "depth / foot")
BOOT: Final = 10_000
SEED: Final = 171


# ------------------------------------------------------------------ the laser, as the product


def product_how(lat: float, lon: float) -> dict[str, Any]:
    """:data:`PRODUCT_HOW` with the datum move at the house (``GEO_LIDAR_DATUM`` nad83)."""
    return {**PRODUCT_HOW, "shift_m": datum.lidar_shift_m(lat, lon)}


@dataclass
class Laser:
    """The laser setup at one house: the shell as the gather keeps it and the rows drafted."""

    shell: shell.Shell
    stored: dict[str, Any]
    drafts: dict[str, md.Draft]
    skipped: dict[str, str]

    @property
    def ring(self) -> Ring:
        return [(float(x), float(y)) for x, y in self.shell.roof_outline_m]

    def quantities(self) -> dict[str, float | None]:
        """The drafted quantities in feet: a row that was not drafted is ``None``."""
        s = self.drafts.get("siding")
        roof = self.drafts.get("roof")
        gutter = self.drafts.get("gutter")
        out: dict[str, float | None] = dict.fromkeys(QUANTITIES)
        if s is not None and s.shape is not None and s.shape.length_ft:
            out["perimeter_ft"] = float(s.shape.length_ft)
            out["wall_area_gross_sf"] = float(s.shape.quantity)  # before the openings share
            out["eave_height_ft"] = float(s.shape.quantity) / float(s.shape.length_ft)
        if roof is not None and roof.shape is not None and roof.shape.area_sf is not None:
            out["roof_plan_sf"] = float(roof.shape.area_sf)
            out["roof_area_sf"] = float(roof.quantity)
        if gutter is not None:
            out["gutter_ft"] = float(gutter.quantity)
        if self.shell.long_side_m is not None and s is not None:
            out["long_side_ft"] = self.shell.long_side_m * M_TO_FT
        return out


def laser(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    structure: Mapping[str, Any] | None,
) -> Laser:
    """The shell and its rows as the gather and ``process_assets`` make them under the
    product's default settings (the read area is the stored one: the gather would widen it to
    a footprint larger than it, ``GEO_LIDAR_AREA``)."""
    how = product_how(lat, lon)
    kept = shell.derive_kept(points, lon, lat, box, structure, when=PRODUCT_KEEP, **how)
    s, how = kept.shell, kept.how
    stored = shell.as_record(s)
    if kept.note is not None:
        stored["kept_to_footprint"] = kept.note
    if s.eave_main_m is not None:
        again = shell.reread_wall_height(points, lon, lat, box, reads=PRODUCT_HEIGHT_READS, **how)
        stored["wall_height"] = shell.wall_height_record(again)
    source = md.ShellSource("combine_sources", None, None, stored, structure)
    drafts, skipped = md.exterior_drafts(
        source,
        {},
        {},
        cut_roof=PRODUCT_CUT_ROOF,
        size_check=PRODUCT_SIZE_CHECK,
        wall_height=PRODUCT_WALL_HEIGHT,
    )
    return Laser(s, stored, drafts, skipped)


# ------------------------------------------------------------------ the overhead picture


@dataclass
class Overhead:
    """SAM 3's outline of the roof under a point on one picture, in the pin's metres."""

    ring: Ring
    index: int | None
    returned: int
    why: str = ""
    pixel_m: float = 0.0


def overhead_outline(folder: Path, at: tuple[float, float], phrase: str = PHRASE) -> Overhead:
    """The phrase's instance whose mask covers ``at`` (metres east and north of the pin) on
    the stored answer in ``folder`` (``sam.json``, ``view.json``), the highest score where
    several do, traced at production's 0.3 m (:func:`basis.vision.site_items.mask_to_ring`).

    A mask is placed at the picture's top-left and never resized (a mask may be smaller than
    the picture SAM 3 saw: what lies beyond it is not covered). No lidar is used: the pin is
    the one the laser setup is read at, the address where there is no lidar."""
    sam = json.loads((folder / "sam.json").read_text(encoding="utf-8"))
    view = json.loads((folder / "view.json").read_text(encoding="utf-8"))
    frame = osam.Frame(**view["frame_prepared"])
    want = f"phrase:{phrase}"
    group = next(
        (g for a, g in zip(sam["asks"], sam["instances"], strict=True) if a["id"] == want), None
    )
    if group is None:
        return Overhead([], None, 0, f"no {want} asked", frame.pixel_m)
    px, py = frame.to_px(*at)
    col, row = int(math.floor(px)), int(math.floor(py))
    best: tuple[float, int, np.ndarray] | None = None
    for i, raw in enumerate(group):
        inst = Instance.model_validate(raw)
        if inst.mask is None:
            continue
        mask = inst.mask.decode().astype(bool)
        if not (0 <= row < mask.shape[0] and 0 <= col < mask.shape[1]) or not mask[row, col]:
            continue
        if best is None or inst.score > best[0]:
            best = (inst.score, i, mask)
    if best is None:
        return Overhead([], None, len(group), "no instance under the pin", frame.pixel_m)
    _, index, mask = best
    area = float(si.largest_part(mask).sum()) * frame.pixel_m**2
    if area < osam.MIN_ROOF_M2:
        return Overhead([], None, len(group), f"under {osam.MIN_ROOF_M2:g} m2", frame.pixel_m)
    ring_px = si.mask_to_ring(mask, si.TOLERANCE_M / frame.pixel_m)
    ring = ol.ccw([frame.to_local(x, y) for x, y in ring_px])
    return Overhead(ring, index, len(group), "", frame.pixel_m)


def scaled_about(ring: Sequence[tuple[float, float]], f: float, c: tuple[float, float]) -> Ring:
    """The ring scaled by ``f`` about ``c`` (a picture's scale is about its centre)."""
    return [(c[0] + (x - c[0]) * f, c[1] + (y - c[1]) * f) for x, y in ring]


def ring_quantities(ring: Sequence[tuple[float, float]]) -> dict[str, float | None]:
    """A roof ring's plan area and perimeter, and the walls 18 in inside it (the shell's
    overhang prior, production's offset) with their perimeter and long side, in feet."""
    q = osam.quantities(ring, 1.0)
    return {
        "roof_plan_sf": q["roof_plan_sf"],
        "roof_perimeter_ft": q["roof_perimeter_ft"],
        "perimeter_ft": q["perimeter_ft"],
        "long_side_ft": q["long_side_ft"],
    }


# ------------------------------------------------------------------ the street


def street_height(case: Mapping[str, Any]) -> tuple[float, str] | None:
    """The seen wall's height (metres) from the panorama with no lidar (:data:`STREET_NO_LIDAR`),
    and the method; ``None`` where neither is possible. ``case`` is one house of section 145's
    ``scores.json``: the eave and foot points there were placed on the picture by one labeller
    (section 158.4), which the product would need an engineer's click or a model for."""
    methods = case.get("methods") or {}
    for name in STREET_NO_LIDAR:
        v = methods.get(name)
        if isinstance(v, (int, float)):
            return float(v), name
    return None


# ------------------------------------------------------------------ scoring helpers


QUANTITIES: Final = (
    "roof_plan_sf",
    "perimeter_ft",
    "long_side_ft",
    "eave_height_ft",
    "wall_area_gross_sf",
    "gutter_ft",
    "roof_area_sf",
)
QUANTITY_NAMES: Final = {
    "roof_plan_sf": "Roof outline (plan area)",
    "perimeter_ft": "Wall perimeter",
    "long_side_ft": "Long side",
    "eave_height_ft": "Wall height (eave)",
    "wall_area_gross_sf": "Siding (wall face, before openings)",
    "gutter_ft": "Gutters",
    "roof_area_sf": "Roof surface (sloped)",
}


def pct(value: float | None, truth: float | None) -> float | None:
    if value is None or truth is None or truth == 0:
        return None
    return (value - truth) / truth * 100.0


def spread(errs: Sequence[float]) -> dict[str, Any]:
    """n, mean absolute, median absolute, mean signed, worst (largest absolute, signed)."""
    if not errs:
        return {"n": 0}
    worst = max(errs, key=abs)
    return {
        "n": len(errs),
        "mean_abs": statistics.fmean(abs(e) for e in errs),
        "median_abs": statistics.median(abs(e) for e in errs),
        "mean_signed": statistics.fmean(errs),
        "worst": worst,
    }


def paired_bootstrap(
    a: Sequence[float], b: Sequence[float], *, n: int = BOOT, seed: int = SEED
) -> dict[str, Any]:
    """The mean of ``b - a`` over paired houses with a percentile 95 % interval from ``n``
    resamples of the houses (fixed seed), and the houses better / worse / equal."""
    d = np.asarray(b, dtype=float) - np.asarray(a, dtype=float)
    if d.size == 0:
        return {"n": 0}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, d.size, size=(n, d.size))
    means = d[idx].mean(axis=1)
    return {
        "n": int(d.size),
        "mean": float(d.mean()),
        "low": float(np.percentile(means, 2.5)),
        "high": float(np.percentile(means, 97.5)),
        "lower_in": int((d < -1e-9).sum()),
        "higher_in": int((d > 1e-9).sum()),
        "equal_in": int((np.abs(d) <= 1e-9).sum()),
    }


def ring_iou(a: Sequence[tuple[float, float]], b: Sequence[tuple[float, float]]) -> float | None:
    if len(a) < 3 or len(b) < 3:
        return None
    return oe.iou(list(a), list(b))


def both_ring(a: Sequence[tuple[float, float]], b: Sequence[tuple[float, float]]) -> Ring:
    """Where both outlines see roof (the overlap, traced on a 0.1 m grid)."""
    grid = osam.Grid.around([list(a), list(b)], osam.GRID_M, 1.0)
    return osam.trace(osam.rasterize(list(a), grid) & osam.rasterize(list(b), grid), grid)


# ------------------------------------------------------------------ Fairfax: the outline


async def fairfax_structures(
    pins: Mapping[str, tuple[float, float]], path: Path, interval_s: float
) -> dict[str, dict[str, Any] | None]:
    """The footprint on record at each pin through the product's reader, kept in ``path``;
    only the pins not yet kept are asked. A pin the source failed for is left out."""
    kept: dict[str, dict[str, Any] | None] = (
        json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    )
    missing = {h: p for h, p in pins.items() if h not in kept}
    if missing:
        client = PoliteClient(host_interval_s=interval_s)
        try:
            for h, (lon, lat) in missing.items():
                try:
                    found = await structures.structure_at(client, lon, lat)
                except SourceError as exc:
                    print(f"{h}: the structures source failed ({exc.code})", file=sys.stderr)
                    continue
                kept[h] = None if found is None else structures.as_record(found)
        finally:
            await client.aclose()
        path.write_text(json.dumps(kept, indent=1) + "\n", encoding="utf-8")
    return kept


def shape(candidate: Sequence[tuple[float, float]], truth: Ring) -> dict[str, float] | None:
    if len(candidate) < 3:
        return None
    m = oe.shape_metrics(list(candidate), truth)
    return {k: float(m[k]) for k in ("iou", "dist_mean_m", "area_pct", "perimeter_pct")}


def referee(laser_ring: Ring, earth_ring: Ring, federal: Ring | None) -> tuple[Ring, str]:
    """The rule "the laser unless the overhead outline disagrees; then the one the footprint
    on record sides with": the laser where the two overlap at :data:`AGREE_IOU` or more, or
    where there is no overhead outline or no footprint to decide; otherwise whichever overlaps
    the footprint more (the laser on a tie)."""
    agree = ring_iou(laser_ring, earth_ring)
    if agree is None or agree >= AGREE_IOU:
        return laser_ring, "agree" if agree is not None else "no overhead outline"
    if federal is None or len(federal) < 3:
        return laser_ring, "disagree, no footprint: laser kept, flagged"
    to_laser = ring_iou(laser_ring, federal) or 0.0
    to_earth = ring_iou(earth_ring, federal) or 0.0
    if to_earth > to_laser:
        return earth_ring, "disagree: the footprint sides with the overhead outline"
    return laser_ring, "disagree: the footprint sides with the laser"


def fairfax(args: argparse.Namespace) -> dict[str, Any]:
    cases, left = oe.fairfax_cases(args.fairfax, args.fairfax_truth)
    by_id = {c.id: c for c in cases}
    inputs = list(op.fairfax_inputs(args.fairfax, args.fairfax_truth, set(by_id)))
    pins = {pid: (lon, lat) for pid, _, lon, lat, _ in inputs}
    found = asyncio.run(
        fairfax_structures(pins, args.out / "structures_fairfax.json", args.interval_s)
    )
    houses: dict[str, dict[str, Any]] = {}
    for pid, points, lon, lat, box in inputs:
        case = by_id[pid]
        truth = case.truth
        sam_house = json.loads(
            (args.sam / "fairfax" / pid / "house.json").read_text(encoding="utf-8")
        )
        # The stored answers are in the same pin's metres as the truth: checked, not assumed.
        same_pin = math.isclose(sam_house["lon"], lon, abs_tol=1e-9) and math.isclose(
            sam_house["lat"], lat, abs_tol=1e-9
        )
        structure = found.get(pid)
        las = laser(points, lon, lat, box, structure)
        federal = (
            oe.local_ring(structure["outline"], lon, lat)
            if structure and structure.get("outline")
            else None
        )
        county = overhead_outline(args.sam / "fairfax" / pid / "county", (0.0, 0.0))
        house_ph = overhead_outline(args.sam / "fairfax" / pid / "county", (0.0, 0.0), "house")
        naip = overhead_outline(args.sam / "fairfax" / pid / "naip", (0.0, 0.0))
        agree = ring_iou(las.ring, county.ring)
        ref_ring, ref_why = referee(las.ring, county.ring, federal)
        both = both_ring(las.ring, county.ring) if county.ring and las.ring else []
        houses[pid] = {
            "same_pin_as_sam": same_pin,
            "laser_code": las.shell.code,
            "laser_rows": sorted(las.drafts),
            "laser_kept_to_footprint": "kept_to_footprint" in las.stored,
            "federal_area_m2": None if structure is None else structure.get("area_m2"),
            "earth_county_why": county.why,
            "earth_naip_why": naip.why,
            "earth_naip_pixel_m": naip.pixel_m,
            "laser_vs_earth_iou": agree,
            "laser_vs_federal_iou": ring_iou(las.ring, federal or []),
            "earth_vs_federal_iou": ring_iou(county.ring, federal or []),
            "referee": ref_why,
            "scores": {
                "laser": shape(las.ring, truth),
                "earth_county": shape(county.ring, truth),
                "earth_county_house": shape(house_ph.ring, truth),
                "earth_naip": shape(naip.ring, truth),
                "federal": shape(federal or [], truth),
                "both_referee": shape(ref_ring, truth),
                "both_overlap": shape(both, truth) if both else shape(las.ring, truth),
            },
            "rings": {
                "truth": truth,
                "laser": las.ring,
                "earth_county": county.ring,
                "federal": federal,
            },
        }
    return {"houses": houses, "left_out": left}


FAIRFAX_SETUPS: Final = (
    ("laser", "Laser only (product defaults)"),
    ("earth_county", 'Google Earth only: SAM 3 "roof" on a 3-inch overhead photo'),
    ("earth_county_house", 'Google Earth only: SAM 3 "house", same photo'),
    ("earth_naip", 'Google Earth only: SAM 3 "roof" on the public 0.6 m aerial (NAIP)'),
    ("federal", "Footprint on record alone (USA Structures)"),
    (
        "both_referee",
        "Both: laser; where it and the overhead outline disagree, the footprint decides",
    ),
    ("both_overlap", "Both: where laser and overhead outline both see roof"),
)


def fairfax_table(fx: Mapping[str, Any]) -> list[dict[str, Any]]:
    houses = fx["houses"]
    rows: list[dict[str, Any]] = []
    for key, name in FAIRFAX_SETUPS:
        got = {h: v["scores"][key] for h, v in houses.items() if v["scores"][key] is not None}
        ious = [g["iou"] for g in got.values()]
        dists = [g["dist_mean_m"] for g in got.values()]
        row: dict[str, Any] = {
            "setup": key,
            "name": name,
            "n": len(got),
            "not_measured": len(houses) - len(got),
            "iou": spread(ious) | {"mean": statistics.fmean(ious) if ious else None},
            "iou_median": statistics.median(ious) if ious else None,
            "iou_worst": min(ious) if ious else None,
            "dist_mean_m": statistics.fmean(dists) if dists else None,
            "dist_median_m": statistics.median(dists) if dists else None,
            "dist_worst_m": max(dists) if dists else None,
            "area": spread([g["area_pct"] for g in got.values()]),
            "perimeter": spread([g["perimeter_pct"] for g in got.values()]),
        }
        if key != "laser":
            common = [h for h in got if houses[h]["scores"]["laser"] is not None]
            row["iou_vs_laser"] = paired_bootstrap(
                [houses[h]["scores"]["laser"]["iou"] for h in common],
                [got[h]["iou"] for h in common],
            )
            row["dist_vs_laser"] = paired_bootstrap(
                [houses[h]["scores"]["laser"]["dist_mean_m"] for h in common],
                [got[h]["dist_mean_m"] for h in common],
            )
        rows.append(row)
    return rows


def fairfax_flags(fx: Mapping[str, Any]) -> dict[str, Any]:
    """How often the overhead outline flags the laser's outline, and whether the flagged ones
    are the laser's worst (the laser's own overlap with the county's outline)."""
    houses = fx["houses"]
    laser_iou = {h: v["scores"]["laser"]["iou"] for h, v in houses.items() if v["scores"]["laser"]}
    worst5 = sorted(laser_iou, key=lambda h: laser_iou[h])[:5]
    out: dict[str, Any] = {"laser_worst_5": {h: laser_iou[h] for h in worst5}, "lines": []}
    for line in FLAG_LINES:
        flagged = sorted(
            h
            for h, v in houses.items()
            if v["laser_vs_earth_iou"] is not None and v["laser_vs_earth_iou"] < line
        )
        out["lines"].append(
            {
                "line": line,
                "flagged": flagged,
                "flagged_laser_iou": {h: laser_iou.get(h) for h in flagged},
                "of_the_worst_5": sorted(set(flagged) & set(worst5)),
            }
        )
    out["referee"] = {
        why: sorted(h for h, v in houses.items() if v["referee"] == why)
        for why in sorted({v["referee"] for v in houses.values()})
    }
    out["no_overhead_outline"] = sorted(h for h, v in houses.items() if v["earth_county_why"])
    return out


#: The ways section 159's wrong laser drafts were wrong, made on purpose on a good draft so
#: the checks can be scored on drafts known to be wrong (none of the 33 Fairfax drafts is).
BREAKS: Final = (
    "a strip of the neighbour's roof",  # h171: 3 to 4 m along one side
    "a third of the roof left out",  # h188, h096: the part under a tree, half the width
    "another building",  # the pin's building missed: the draft moved off the house
)
STRIP_M: Final = 3.5
#: The product's size check (``MEASURE_DRAFTS_SIZE_CHECK``): the drafted roof's plan area
#: over the footprint on record outside this range refuses the draft.
SIZE_RANGE: Final = (0.5, 2.0)


def broken(ring: Sequence[tuple[float, float]], kind: str) -> Ring:
    """A good outline made wrong in one of the :data:`BREAKS` ways: a :data:`STRIP_M` strip
    added along its west side over its whole north-south extent; the third of it farthest
    along its own long axis taken away; or the whole outline moved east by its own east-west
    extent and 3 m (onto the ground or building beside it)."""
    r = list(ring)
    xs = [p[0] for p in r]
    ys = [p[1] for p in r]
    if kind == BREAKS[2]:
        de = max(xs) - min(xs) + 3.0
        return [(x + de, y) for x, y in r]
    grid = osam.Grid.around([r], osam.GRID_M, STRIP_M + 1.0)
    m = osam.rasterize(r, grid)
    c = grid.centres().reshape(grid.nx, grid.ny, 2)
    if kind == BREAKS[0]:
        west = min(xs)
        strip = (
            (c[..., 0] >= west - STRIP_M)
            & (c[..., 0] < west)
            & (c[..., 1] >= min(ys))
            & (c[..., 1] <= max(ys))
        )
        m = m | strip
    elif kind == BREAKS[1]:
        a = ol.dominant_direction(r)
        u = (math.cos(a), math.sin(a))
        along = c[..., 0] * u[0] + c[..., 1] * u[1]
        ext = [x * u[0] + y * u[1] for x, y in r]
        other = (-u[1], u[0])
        ext2 = [x * other[0] + y * other[1] for x, y in r]
        if max(ext2) - min(ext2) > max(ext) - min(ext):  # the long axis is the other one
            along = c[..., 0] * other[0] + c[..., 1] * other[1]
            ext = ext2
        lo, hi = min(ext), max(ext)
        m = m & (along <= lo + (hi - lo) * 2.0 / 3.0)
    else:
        raise ValueError(f"unknown break: {kind}")
    return osam.trace(m, grid)


def size_refuses(ring: Sequence[tuple[float, float]], footprint_m2: float) -> bool:
    """The product's size rule (:func:`basis.domain.measure_drafts.size_verdict`): the ring's
    plan area over the footprint on record's area outside :data:`SIZE_RANGE`."""
    ratio = abs(ol.signed_area(list(ring))) / footprint_m2
    return not (SIZE_RANGE[0] <= ratio <= SIZE_RANGE[1])


def fairfax_broken(fx: Mapping[str, Any]) -> dict[str, Any]:
    """Every Fairfax laser draft made wrong each way (:func:`broken`), and how often each check
    flags it: the overhead outline below each of :data:`FLAG_LINES`, the footprint on record's
    overlap below 0.3 and 0.5, the product's size check. The same checks on the drafts as
    drafted are the false alarms."""
    houses = fx["houses"]
    kinds: tuple[str, ...] = ("as drafted", *BREAKS)
    rows: list[dict[str, Any]] = []
    for kind in kinds:
        per: dict[str, dict[str, Any]] = {}
        for h, v in houses.items():
            rings = v["rings"]
            lring = rings["laser"]
            if len(lring) < 3:
                continue
            ring = lring if kind == "as drafted" else broken(lring, kind)
            earth = rings["earth_county"] or []
            fed = rings["federal"] or []
            per[h] = {
                "truth_iou": ring_iou(ring, rings["truth"]),
                "earth_iou": ring_iou(ring, earth),
                "federal_iou": ring_iou(ring, fed),
                "size_refused": size_refuses(ring, float(v["federal_area_m2"]))
                if v.get("federal_area_m2")
                else None,
            }
        n = len(per)
        row: dict[str, Any] = {
            "kind": kind,
            "n": n,
            "truth_iou_mean": statistics.fmean(p["truth_iou"] for p in per.values()),
            "truth_iou_worst": min(p["truth_iou"] for p in per.values()),
        }
        for line in FLAG_LINES:
            row[f"earth_below_{line}"] = sum(
                p["earth_iou"] is not None and p["earth_iou"] < line for p in per.values()
            )
        row["earth_missing"] = sum(p["earth_iou"] is None for p in per.values())
        for floor in (0.3, 0.5):
            row[f"federal_below_{floor}"] = sum(
                p["federal_iou"] is not None and p["federal_iou"] < floor for p in per.values()
            )
        row["federal_missing"] = sum(p["federal_iou"] is None for p in per.values())
        row["size_refused"] = sum(bool(p["size_refused"]) for p in per.values())
        row["per_house"] = per
        rows.append(row)
    return {"rows": rows}


# ------------------------------------------------------------------ HABS: the quantities


def habs(args: argparse.Namespace) -> dict[str, Any]:
    street_cases = {
        r["house"]: r
        for r in json.loads((args.street / "scores.json").read_text(encoding="utf-8"))
        if isinstance(r, dict)
    }
    ruler = earth_ruler(args.earth_ruler)
    out: dict[str, dict[str, Any]] = {}
    for house in mt.load_all(args.habs_truth):
        sub = args.habs / house.id
        if house.standing.status != "unchanged" or not (sub / "points.npz").is_file():
            continue
        lon, lat = house.location.lon, house.location.lat
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        points = measure_points.load_points(sub)
        structure = None
        if (sub / "structures.json").is_file():
            feats = json.loads((sub / "structures.json").read_text(encoding="utf-8"))
            picked = structures.pick(feats.get("features") or [], (lon, lat))
            structure = None if picked is None else structures.as_record(picked)
        las = laser(points, lon, lat, op._box(meta), structure)
        truths: dict[str, float] = {k: v.value for k, v in mt.truths(house).items()}
        # Google Earth only: the overhead outline on the stored straight-down capture.
        earth: dict[str, Any] = {"why": []}
        street = street_cases.get(house.id)
        sh = street_height(street) if street else None
        if sh is None:
            earth["why"].append(
                "no street panorama stored" if street is None else "no street height without lidar"
            )
        g = args.sam / "habs" / house.id
        ring: Ring = []
        if (g / "google" / "sam.json").is_file():
            sam_house = json.loads((g / "house.json").read_text(encoding="utf-8"))
            cap = sam_house["meta"]["capture"]
            terrain = sam_house["meta"].get("terrain_m")
            # The capture's centre: where the search for the address put the camera.
            addr = sam_house["points"]["address"]
            centre = (float(addr[0]), float(addr[1]))
            # The same pin the laser is read at (the building's centre), as on the Fairfax
            # houses; the capture's centre is kept beside it (a search can land beside the
            # house: section 140).
            got = overhead_outline(g / "google", (0.0, 0.0))
            at_address = overhead_outline(g / "google", centre)
            if got.ring and terrain is not None:
                # The capture's recorded pixel size is the scale at the search's altitude; put
                # it on Google's terrain and, where the street gives one, on the eave's plane.
                eave = sh[0] if sh is not None else 0.0
                f = osam.height_factor(cap["range_m"], cap["ground_alt_m"], terrain, eave)
                ring = scaled_about(got.ring, f, centre)
                earth["scale_factor"] = f
                earth["scale_on"] = "the street's eave" if sh is not None else "the terrain"
                earth["same_instance_at_the_address"] = at_address.index == got.index
                earth["address_from_pin_m"] = math.hypot(*centre)
                if at_address.ring:
                    addr_ring = scaled_about(at_address.ring, f, centre)
                    earth["at_address_roof_plan_pct"] = pct(
                        ring_quantities(addr_ring)["roof_plan_sf"], truths.get("roof_plan_sf")
                    )
                    earth["at_address_iou_with_pin_pick"] = ring_iou(addr_ring, ring)
            elif not got.ring:
                earth["why"].append(f"no overhead outline ({got.why})")
            else:
                earth["why"].append("no terrain reading for the capture")
        else:
            earth["why"].append("no overhead capture stored")
        eq: dict[str, float | None] = dict.fromkeys(QUANTITIES)
        if ring:
            rq = ring_quantities(ring)
            eq["roof_plan_sf"] = rq["roof_plan_sf"]
            eq["perimeter_ft"] = rq["perimeter_ft"]
            eq["long_side_ft"] = rq["long_side_ft"]
            earth["roof_perimeter_ft"] = rq["roof_perimeter_ft"]
        if sh is not None:
            street_ft = sh[0] * M_TO_FT
            eq["eave_height_ft"] = street_ft
            earth["street_method"] = sh[1]
            if eq["perimeter_ft"] is not None:
                eq["wall_area_gross_sf"] = eq["perimeter_ft"] * street_ft
        lq = las.quantities()
        # Both: the laser's numbers, the checks, and the two rules that change a number.
        lh = lq["eave_height_ft"]
        sh_ft = None if sh is None else sh[0] * M_TO_FT
        height_off = None if lh is None or sh_ft is None else (sh_ft - lh) / lh
        mean_h = None if lh is None else (lh if sh_ft is None else (lh + sh_ft) / 2)
        both_mean = dict(lq)
        both_mean["eave_height_ft"] = mean_h
        both_mean["wall_area_gross_sf"] = (
            None if mean_h is None or lq["perimeter_ft"] is None else lq["perimeter_ft"] * mean_h
        )
        federal = (
            oe.local_ring(structure["outline"], lon, lat)
            if structure and structure.get("outline")
            else None
        )
        out[house.id] = {
            "truth": {k: truths.get(k) for k in QUANTITIES},
            "laser": lq,
            "laser_skipped": las.skipped,
            "laser_kept_to_footprint": "kept_to_footprint" in las.stored,
            "earth": eq,
            "earth_notes": earth,
            "both_mean_height": both_mean,
            "checks": {
                "laser_vs_earth_iou": ring_iou(las.ring, ring),
                "laser_vs_federal_iou": ring_iou(las.ring, federal or []),
                "earth_vs_federal_iou": ring_iou(ring, federal or []),
                "street_height_m": None if sh is None else sh[0],
                "street_method": None if sh is None else sh[1],
                "laser_height_m": None if lh is None else lh / M_TO_FT,
                "height_off": height_off,
                "height_flag": height_off is not None and abs(height_off) > HEIGHT_AGREE,
                "outline_flag": (ring_iou(las.ring, ring) or 1.0) < AGREE_IOU if ring else None,
            },
            "rings": {"laser": las.ring, "earth": ring, "federal": federal},
        }
        if house.id in ruler and house.roof.outline is not None:
            long_edge_m = max(mt.extent_ft(house.roof.outline)) / M_TO_FT
            out[house.id]["ruler"] = {
                "truth_roof_long_edge_m": long_edge_m,
                "readings": ruler_scores(
                    ruler[house.id],
                    long_edge_m,
                    {
                        "street_eave": None if sh is None else sh[0],
                        "laser_eave": None if lh is None else lh / M_TO_FT,
                    },
                ),
            }
    return out


def earth_ruler(folder: Path) -> dict[str, list[dict[str, Any]]]:
    """The stored Earth ruler readings of a roof's long edge (``r2-out.json``: mo1222, the
    camera's target on Google's terrain, section 128.1), as ``{house: [reading]}``."""
    path = folder / "2026-12-10" / "r2-out.json"
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {"mo1222": [r for r in rows if r["shot"] == "roof N-S"]}


def ruler_scores(
    readings: Sequence[Mapping[str, Any]],
    truth_m: float,
    heights: Mapping[str, float | None],
) -> list[dict[str, Any]]:
    """Each ruler reading of a roof edge against the drawing, as read (on the terrain) and on
    the roof's plane with each named eave height: a length read at ``range`` above the terrain
    on a plane ``h`` up is too long by ``range / (range - h)`` (section 128.1)."""
    out = []
    for r in readings:
        length = float(str(r["length"]).split()[0])
        rng = float(r["range"])
        row: dict[str, Any] = {"range_m": rng, "read_m": length, "read_pct": pct(length, truth_m)}
        for name, h in heights.items():
            if h is not None:
                row[f"on_{name}_m"] = length * (rng - h) / rng
                row[f"on_{name}_pct"] = pct(row[f"on_{name}_m"], truth_m)
        out.append(row)
    return out


HABS_SETUPS: Final = (
    ("laser", "Laser only"),
    ("earth", "Google Earth only"),
    ("both_mean_height", "Both: wall height the mean of laser and street"),
)


def habs_table(hb: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for q in QUANTITIES:
        houses_with_truth = [h for h, v in hb.items() if v["truth"].get(q) is not None]
        for key, name in HABS_SETUPS:
            errs = {
                h: e
                for h in houses_with_truth
                if (e := pct(hb[h][key].get(q), hb[h]["truth"][q])) is not None
            }
            row: dict[str, Any] = {
                "quantity": q,
                "setup": key,
                "name": name,
                "houses_with_truth": len(houses_with_truth),
                "not_measured": sorted(set(houses_with_truth) - set(errs)),
                "per_house_pct": errs,
                **spread(list(errs.values())),
            }
            if key != "laser":
                common = [
                    h for h in errs if pct(hb[h]["laser"].get(q), hb[h]["truth"][q]) is not None
                ]
                row["abs_vs_laser"] = paired_bootstrap(
                    [abs(pct(hb[h]["laser"][q], hb[h]["truth"][q]) or 0.0) for h in common],
                    [abs(errs[h]) for h in common],
                )
            rows.append(row)
    return rows


# ------------------------------------------------------------------ the 199 houses


def coverage(folder: Path) -> dict[str, Any]:
    """The footprint on record as a check of the laser's drafted roof on the 199 houses (the
    run of section 159): how many of the drafts read wrong, and of the others, an overlap
    floor would flag."""
    g = json.loads((folder / "run1" / "gathers.json").read_text(encoding="utf-8"))["houses"]
    rs = json.loads((folder / "readings_summary.json").read_text(encoding="utf-8"))
    by_readers = set(rs["wrong_by_the_readers"])
    by_author = {h for h, w in rs["author"].items() if w.startswith("wrong")}
    wrong_any = by_readers | by_author
    drafted = {h: v for h, v in g.items() if "roof" in (v.get("labels") or [])}
    out: dict[str, Any] = {
        "drafted_roofs": len(drafted),
        "with_overlap": sum("overlap" in v for v in drafted.values()),
        "wrong_by_the_readers": sorted(by_readers),
        "wrong_by_the_author": sorted(by_author),
        "overlap_of_wrong": {h: drafted[h].get("overlap") for h in sorted(wrong_any)},
        "size_ratio_of_wrong": {h: drafted[h].get("size_ratio") for h in sorted(wrong_any)},
        "no_lidar": sorted(h for h, v in g.items() if v.get("outcome") == "no_lidar"),
        "floors": [],
    }
    for floor in (0.2, 0.3, 0.4, 0.5):
        flagged = {
            h for h, v in drafted.items() if v.get("overlap") is not None and v["overlap"] < floor
        }
        out["floors"].append(
            {
                "floor": floor,
                "flagged": len(flagged),
                "wrong_by_readers_flagged": sorted(flagged & by_readers),
                "wrong_by_author_flagged": sorted(flagged & by_author),
                "others_flagged": len(flagged - wrong_any),
                "others": len(set(drafted) - wrong_any),
            }
        )
    return out


# ------------------------------------------------------------------ what stays blank


#: What each setup can give an outside draft, by quantity (the rows the drafts write).
BLANK_ROWS: Final = (
    "roof outline",
    "wall perimeter",
    "wall height",
    "siding",
    "gutters",
    "roof surface (sloped)",
)


def blanks(hb: Mapping[str, Any], street_cases: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per house, which outside quantities each setup leaves for the engineer to enter. An
    overhead picture alone cannot give a slope (the roof surface) or tell an eave from a rake
    (the gutters): both are blank in the Earth-only setup even where the outline is drawn."""
    per: dict[str, dict[str, list[str]]] = {}
    for h, v in hb.items():
        las, ear = v["laser"], v["earth"]
        per[h] = {
            "laser": [
                name
                for name, val in zip(
                    BLANK_ROWS,
                    (
                        las["roof_plan_sf"],
                        las["perimeter_ft"],
                        las["eave_height_ft"],
                        las["wall_area_gross_sf"],
                        las["gutter_ft"],
                        las["roof_area_sf"],
                    ),
                    strict=True,
                )
                if val is None
            ],
            "earth": [
                name
                for name, val in zip(
                    BLANK_ROWS,
                    (
                        ear["roof_plan_sf"],
                        ear["perimeter_ft"],
                        ear["eave_height_ft"],
                        ear["wall_area_gross_sf"],
                        None,
                        None,
                    ),
                    strict=True,
                )
                if val is None
            ],
        }
    # The street's own houses (section 145): how often a height without lidar is possible.
    street = []
    for c in street_cases:
        if "refused" in c and not c.get("methods"):
            continue
        sh = street_height(c)
        street.append(
            {
                "house": c["house"],
                "no_lidar_height": None if sh is None else sh[1],
                "depth_wall": c.get("depth_wall") is None,
            }
        )
    return {"per_house": per, "street_houses": street}


# ------------------------------------------------------------------ the report


def _f(v: Any, d: int = 1, sign: bool = False) -> str:
    if v is None:
        return ""
    return f"{v:+.{d}f}" if sign else f"{v:.{d}f}"


def _boot(b: Mapping[str, Any] | None, d: int = 3) -> str:
    if not b or not b.get("n"):
        return ""
    return (
        f"{b['mean']:+.{d}f} ({b['low']:+.{d}f} to {b['high']:+.{d}f}); "
        f"{b['lower_in']} lower / {b['higher_in']} higher"
    )


def markdown(res: Mapping[str, Any]) -> str:
    fx_rows = res["fairfax_table"]
    text = (
        "# Laser only, Google Earth only, both (EVAL_REPORT 171)\n\n"
        f"## Roof outline against the county's surveyed outline ({len(res['fairfax']['houses'])} "
        "Fairfax houses)\n\n"
        "| Setup | Houses measured | Not measured | IoU mean / median / worst | Boundary distance "
        "mean / median / worst (m) | Area error mean abs / signed | Perimeter error mean abs / "
        "signed | IoU less the laser's (95 %, bootstrap) | Boundary distance less the laser's "
        "(m) |\n|---|---|---|---|---|---|---|---|---|\n"
    )
    for r in fx_rows:
        if not r["n"]:
            continue
        text += (
            f"| {r['name']} | {r['n']} | {r['not_measured']} | {r['iou']['mean']:.3f} / "
            f"{r['iou_median']:.3f} / {r['iou_worst']:.3f} | {r['dist_mean_m']:.2f} / "
            f"{r['dist_median_m']:.2f} / {r['dist_worst_m']:.2f} | "
            f"{r['area']['mean_abs']:.1f} % / {r['area']['mean_signed']:+.1f} % | "
            f"{r['perimeter']['mean_abs']:.1f} % / {r['perimeter']['mean_signed']:+.1f} % | "
            f"{_boot(r.get('iou_vs_laser'))} | {_boot(r.get('dist_vs_laser'), 2)} |\n"
        )
    fl = res["fairfax_flags"]
    text += "\nThe laser's five worst houses (IoU): " + ", ".join(
        f"{h} {v:.3f}" for h, v in fl["laser_worst_5"].items()
    )
    text += (
        "\n\n| Overlap line (laser against the overhead outline) | Flagged | Of the laser's "
        "five worst |\n|---|---|---|\n"
    )
    for line in fl["lines"]:
        text += (
            f"| {line['line']:.1f} | {len(line['flagged'])}: "
            + ", ".join(f"{h} ({line['flagged_laser_iou'][h]:.3f})" for h in line["flagged"])
            + f" | {len(line['of_the_worst_5'])} |\n"
        )
    text += "\nReferee rule outcomes: " + "; ".join(
        f"{k}: {len(v)} ({', '.join(v)})" for k, v in fl["referee"].items()
    )
    text += (
        "\n\n### The checks on laser drafts made wrong on purpose (the same Fairfax houses)\n\n"
        "| Laser draft | Houses | IoU with the county's outline mean / worst | Overhead "
        "outline flags it at 0.5 / 0.6 / 0.7 | No overhead outline | Footprint on record "
        "flags it at 0.3 / 0.5 | Product's size check refuses | No footprint |\n"
        "|---|---|---|---|---|---|---|---|\n"
    )
    for r in res["fairfax_broken"]["rows"]:
        text += (
            f"| {r['kind']} | {r['n']} | {r['truth_iou_mean']:.3f} / {r['truth_iou_worst']:.3f} "
            f"| {r['earth_below_0.5']} / {r['earth_below_0.6']} / {r['earth_below_0.7']} | "
            f"{r['earth_missing']} | {r['federal_below_0.3']} / {r['federal_below_0.5']} | "
            f"{r['size_refused']} | {r['federal_missing']} |\n"
        )
    text += (
        "\n\n## Quantities against the drawings (the HABS houses standing unchanged)\n\n"
        "| Quantity | Setup | Houses with truth | Measured | Not measured | Mean abs | Median abs "
        "| Mean signed | Worst | Abs error less the laser's (bootstrap) | Per house |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    for r in res["habs_table"]:
        text += (
            f"| {QUANTITY_NAMES[r['quantity']]} | {r['name']} | {r['houses_with_truth']} | "
            f"{r['n']} | {', '.join(r['not_measured']) or '0'} | "
            f"{_f(r.get('mean_abs'))} | {_f(r.get('median_abs'))} | "
            f"{_f(r.get('mean_signed'), sign=True)} | {_f(r.get('worst'), sign=True)} | "
            f"{_boot(r.get('abs_vs_laser'), 1)} | "
            + ", ".join(f"{h} {e:+.1f}" for h, e in r["per_house_pct"].items())
            + " |\n"
        )
    text += (
        "\n### Checks on the HABS houses\n\n| House | Laser vs overhead IoU | Laser vs footprint "
        "IoU | Overhead vs footprint IoU | Laser wall height (m) | Street wall height (m), method "
        "| Street less laser | Flags |\n|---|---|---|---|---|---|---|---|\n"
    )
    for h, v in res["habs"].items():
        c = v["checks"]
        named = (("outline", c["outline_flag"]), ("height", c["height_flag"]))
        flags = [n for n, on in named if on]
        text += (
            f"| {h} | {_f(c['laser_vs_earth_iou'], 3)} | {_f(c['laser_vs_federal_iou'], 3)} | "
            f"{_f(c['earth_vs_federal_iou'], 3)} | {_f(c['laser_height_m'], 2)} | "
            f"{_f(c['street_height_m'], 2)} {c['street_method'] or ''} | "
            f"{'' if c['height_off'] is None else _f(100 * c['height_off'], 1, True) + ' %'} | "
            f"{', '.join(flags) or 'none'} |\n"
        )
    text += (
        "\n### Google Earth only: how each overhead outline was made\n\n| House | Scale put on | "
        "Factor | Street method | Capture centre from the pin (m) | Same instance at the capture "
        "centre | Roof plan error picked at the capture centre | Not measured because |\n"
        "|---|---|---|---|---|---|---|---|\n"
    )
    for h, v in res["habs"].items():
        e = v["earth_notes"]
        text += (
            f"| {h} | {e.get('scale_on', '')} | {_f(e.get('scale_factor'), 4)} | "
            f"{e.get('street_method', '')} | {_f(e.get('address_from_pin_m'), 1)} | "
            f"{e.get('same_instance_at_the_address', '')} | "
            f"{_f(e.get('at_address_roof_plan_pct'), 1, True)} | {'; '.join(e['why'])} |\n"
        )
    for h, v in res["habs"].items():
        if "ruler" not in v:
            continue
        ru = v["ruler"]
        text += (
            f"\n### The Earth ruler on {h}'s roof edge (drawing {ru['truth_roof_long_edge_m']:.3f} "
            "m)\n\n| Camera range (m) | Read (m) | Error | On the street's eave plane | Error | On "
            "the laser's eave plane | Error |\n|---|---|---|---|---|---|---|\n"
        )
        for r in ru["readings"]:
            text += (
                f"| {r['range_m']:.0f} | {r['read_m']:.2f} | {r['read_pct']:+.1f} % | "
                f"{_f(r.get('on_street_eave_m'), 2)} | "
                f"{_f(r.get('on_street_eave_pct'), 1, True)} % | "
                f"{_f(r.get('on_laser_eave_m'), 2)} | "
                f"{_f(r.get('on_laser_eave_pct'), 1, True)} % |\n"
            )
    cov = res["coverage"]
    text += (
        f"\n## The 199 houses: the footprint on record as a check ({cov['drafted_roofs']} drafted "
        "roofs)\n\n| Overlap floor | Flagged | Wrong by the readers flagged | Wrong by the author "
        "flagged | Others flagged |\n|---|---|---|---|---|\n"
    )
    for f in cov["floors"]:
        text += (
            f"| {f['floor']:.1f} | {f['flagged']} | {len(f['wrong_by_readers_flagged'])} of "
            f"{len(cov['wrong_by_the_readers'])} | {len(f['wrong_by_author_flagged'])} of "
            f"{len(cov['wrong_by_the_author'])} | {f['others_flagged']} of {f['others']} |\n"
        )
    text += "\nOverlap of the wrong drafts: " + ", ".join(
        f"{h} {v}" for h, v in cov["overlap_of_wrong"].items()
    )
    text += (
        "\n\n## Left for the engineer\n\n| House | Laser only | Google Earth only |\n"
        "|---|---|---|\n"
    )
    for h, v in res["blanks"]["per_house"].items():
        las = ", ".join(v["laser"]) or "nothing"
        ear = ", ".join(v["earth"]) or "nothing"
        text += f"| {h} | {las} | {ear} |\n"
    return text


def run(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    fx = fairfax(args)
    hb = habs(args)
    street_cases = [
        r
        for r in json.loads((args.street / "scores.json").read_text(encoding="utf-8"))
        if isinstance(r, dict)
    ]
    res: dict[str, Any] = {
        "settings": {
            "product_how": PRODUCT_HOW,
            "keep": PRODUCT_KEEP,
            "height_reads": PRODUCT_HEIGHT_READS,
            "cut_roof": PRODUCT_CUT_ROOF,
            "size_check": PRODUCT_SIZE_CHECK,
            "wall_height": PRODUCT_WALL_HEIGHT,
            "phrase": PHRASE,
            "agree_iou": AGREE_IOU,
            "height_agree": HEIGHT_AGREE,
            "street_no_lidar": STREET_NO_LIDAR,
            "bootstrap": {"resamples": BOOT, "seed": SEED},
        },
        "fairfax": fx,
        "fairfax_table": fairfax_table(fx),
        "fairfax_flags": fairfax_flags(fx),
        "fairfax_broken": fairfax_broken(fx),
        "habs": hb,
        "habs_table": habs_table(hb),
        "coverage": coverage(args.coverage),
        "blanks": blanks(hb, street_cases),
    }
    text = markdown(res)
    # The run record writes its own report.md and results.json.
    (args.out / "combine_sources.md").write_text(text, encoding="utf-8")
    (args.out / "combine_sources.json").write_text(
        json.dumps(res, indent=1) + "\n", encoding="utf-8"
    )
    for r in res["fairfax_table"]:
        rec.case(f"fairfax/{r['setup']}", "passed", detail={"n": r["n"]})
    for r in res["habs_table"]:
        rec.case(f"habs/{r['quantity']}/{r['setup']}", "passed", detail={"n": r["n"]})
    print(text)
    rec.finish(
        {
            "fairfax_houses": len(fx["houses"]),
            "habs_houses": len(hb),
            "coverage_drafted_roofs": res["coverage"]["drafted_roofs"],
        }
    )
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--fairfax", type=Path, default=data / "site_truth/lidar")
    p.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    p.add_argument("--habs", type=Path, default=data / "measure_truth/geo")
    p.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    p.add_argument("--sam", type=Path, default=data / "predictions/outline_sam_2026-12-10")
    p.add_argument(
        "--street",
        type=Path,
        default=data / "verification/street_measure/v1/measure_2026-12-15/run1",
    )
    p.add_argument("--earth-ruler", type=Path, default=data / "verification/earth_ruler")
    p.add_argument("--coverage", type=Path, default=data / "lidar_coverage/rerun_keep_2026-12-15")
    p.add_argument("--interval-s", type=float, default=1.0)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
