"""Which wall of the measured building an outside photo shows, and what the lidar's measured
wall then gives the photo (EVAL_REPORT 180). No model is called and nothing is paid: the street
pictures, the lidar points, the engineer's clicks and the models' answers are all stored.

Three stages, each a table of the section:

``street``
    The side of the lidar outline that faces the street, from where the street picture's camera
    stood (section 145's nine captured houses), three ways side by side: the bearing from the
    outline's centre to the camera (:func:`basis.geo.photo_walls.street_side`, what the product
    runs), the bearing from the pin to the camera, and the edge the camera's central ray meets
    (section 145's ``seen`` edge), each against the hand labels.
``client``
    The client study's thirteen outside photos tied to a side: by the engineer's file names
    (:func:`basis.geo.photo_walls.view_of` and :func:`~basis.geo.photo_walls.tie`, the product's
    rule) and by the four stored outside take-offs of section 121 (``outside_elevations/v1``:
    every elevation names a building, a relative side and its images), with the front given by
    the labels. The client property has no street picture (its capture holds none), so the
    product would tie none of the relative names there: that is a row too.
``rulers``
    The wall photos of section 152 (the HABS facades with measured drawings, the engineer's
    clicks and the models' recorded corners) sized by what the tie carries: the side's own
    height from grade to the eave (section 153), its width, both, against the building's one
    eave height of section 152; and the photo's length checked against the tied side's width.

``python -m evals.photo_walls --out <dir> [--labels FILE] [--street DIR] [--points DIR]
[--clicks DIR] [--replay DIR] [--elevations DIR] [--client-points DIR]`` writes
``photo_walls.json`` and ``photo_walls.md`` and the run's record. ``--dry-run`` runs every stage
on synthetic inputs (what CI runs).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from basis.geo import facade as fc
from basis.geo import photo_walls as pw
from basis.geo import shell
from evals import lidar_setups, measure_eval, measure_points, record
from evals import measure_facade_rulers as mr
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import measure_truth as mt

COMPONENT: Final = "photo_walls"
VERSION: Final = "v1"

STREET_METHODS: Final[dict[str, str]] = {
    "none": "No street picture (what a study has today): the front is not known",
    "centre": "The camera's bearing from the outline's centre (the product's rule)",
    "pin": "The camera's bearing from the pin",
    "ray": "The outline edge the camera's central ray meets (section 145's seen edge)",
}
RULERS: Final[dict[str, str]] = {
    "eave": "The building's one lidar eave height; the lens from the photo's file (section 152)",
    "eave.nolens": "The building's one lidar eave height; no lens",
    "tied.height": "The tied side's own height (section 153); the lens from the file",
    "tied.height.nolens": "The tied side's own height; no lens",
    "tied.width": "The tied side's lidar width; the lens from the file",
    "tied.both.nolens": "The tied side's width and own height together; no lens",
}
_FILE_NUMBER: Final = re.compile(r"^(\d+)_")


# ------------------------------------------------------------------ street


@dataclass(frozen=True, slots=True)
class StreetRow:
    house: str
    method: str
    side: str | None
    truth: str | None
    outcome: str  # right, wrong, refused, no truth
    off_deg: float | None = None
    distance_m: float | None = None
    code: str | None = None
    seconds: float = 0.0


def _outcome(side: str | None, truth: str | None) -> str:
    if truth is None:
        return "no truth" if side is None else "tied, no truth"
    if side is None:
        return "refused"
    return "right" if side == truth else "wrong"


def _nearest_side(ring: Sequence[pw.Point], azimuth: float) -> tuple[str, float]:
    sides = fc.sides(ring)
    name, az, _, _ = min(sides, key=lambda s: abs((azimuth - s[1] + 180.0) % 360.0 - 180.0))
    return name, abs((azimuth - az + 180.0) % 360.0 - 180.0)


def street_rows(case: Mapping[str, Any], truth: Mapping[str, Any] | None) -> list[StreetRow]:
    """One street case (``work/street_measure/run1/<house>/case.json``) under every method."""
    house = str(case["house"])
    want = None if truth is None else truth.get("side")
    shell_rec = case.get("shell") or {}
    ring_raw = shell_rec.get("roof_outline_m") or case.get("footprint_local_m") or []
    ring = [(float(x), float(y)) for x, y in ring_raw]
    camera_raw = case.get("camera_local_m")
    camera = None if camera_raw is None else (float(camera_raw[0]), float(camera_raw[1]))
    out = [StreetRow(house, "none", None, want, _outcome(None, want), code="no street picture")]
    if len(ring) < 3 or camera is None:
        for m in ("centre", "pin", "ray"):
            out.append(StreetRow(house, m, None, want, _outcome(None, want), code="no outline"))
        return out
    t0 = time.perf_counter()
    s = pw.street_side(ring, camera)
    out.append(
        StreetRow(
            house, "centre", s.side, want, _outcome(s.side, want), s.off_deg, s.distance_m,
            s.code, time.perf_counter() - t0,
        )
    )  # fmt: skip
    t0 = time.perf_counter()
    bearing = math.degrees(math.atan2(camera[0], camera[1])) % 360.0
    name, off = _nearest_side(ring, bearing)
    pin_side = None if off > 45.0 - pw.CORNER_MARGIN_DEG else name
    out.append(
        StreetRow(
            house, "pin", pin_side, want, _outcome(pin_side, want), off, math.hypot(*camera),
            None if pin_side else "corner", time.perf_counter() - t0,
        )
    )  # fmt: skip
    seen = case.get("seen") or {}
    facing = seen.get("facing_deg")
    if isinstance(facing, (int, float)):
        t0 = time.perf_counter()
        name, off = _nearest_side(ring, float(facing))
        out.append(
            StreetRow(
                house, "ray", name, want, _outcome(name, want), off,
                seen.get("distance_m"), None, time.perf_counter() - t0,
            )
        )  # fmt: skip
    else:
        out.append(StreetRow(house, "ray", None, want, _outcome(None, want), code="no seen edge"))
    return out


def street_summary(rows: Sequence[StreetRow]) -> list[dict[str, Any]]:
    out = []
    for method in STREET_METHODS:
        mine = [r for r in rows if r.method == method]
        labelled = [r for r in mine if r.truth is not None]
        out.append(
            {
                "method": method,
                "houses": len(mine),
                "labelled": len(labelled),
                "right": sum(1 for r in labelled if r.outcome == "right"),
                "wrong": sum(1 for r in labelled if r.outcome == "wrong"),
                "refused": sum(1 for r in labelled if r.outcome == "refused"),
                "tied_unlabelled": sum(1 for r in mine if r.outcome == "tied, no truth"),
                "seconds_mean": statistics.fmean(r.seconds for r in mine) if mine else 0.0,
            }
        )
    return out


SHIFTS_M: Final = (3.0, 6.0)  # the panorama's published position error: 4 to 6 m (145.1)


def street_shift(case: Mapping[str, Any], truth: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The product's rule with the camera moved ``SHIFTS_M`` in eight directions: how often
    the side stays right, turns to a refusal, or turns wrong."""
    want = None if truth is None else truth.get("side")
    ring_raw = (case.get("shell") or {}).get("roof_outline_m") or case.get("footprint_local_m")
    camera_raw = case.get("camera_local_m")
    if want is None or not ring_raw or camera_raw is None:
        return []
    ring = [(float(x), float(y)) for x, y in ring_raw]
    out = []
    for metres in SHIFTS_M:
        counts = {"right": 0, "refused": 0, "wrong": 0}
        for k in range(8):
            t = math.radians(45.0 * k)
            moved = (
                float(camera_raw[0]) + metres * math.sin(t),
                float(camera_raw[1]) + metres * math.cos(t),
            )
            counts[_outcome(pw.street_side(ring, moved).side, want)] += 1
        out.append({"house": str(case["house"]), "shift_m": metres, **counts})
    return out


# ------------------------------------------------------------------ client


@dataclass(frozen=True, slots=True)
class PhotoTie:
    reader: str
    repeat: int | None
    photo: str
    sides: tuple[str, ...]  # the compass sides the reader ties the photo to
    truth: str | None
    outcome: (
        str  # right, corner (truth among several), wrong, untied, untied (right), tied a detail
    )


def _photo_outcome(sides: Sequence[str], truth: str | None) -> str:
    if truth is None:
        return "untied (right)" if not sides else "tied a detail view"
    if not sides:
        return "untied"
    if list(sides) == [truth]:
        return "right"
    return "corner" if truth in sides else "wrong"


def name_ties(
    walls: Sequence[pw.Point], photos: Mapping[str, str | None], front: pw.StreetSide | None
) -> list[PhotoTie]:
    """The product's rule on the engineer's file names: each photo's name (less its number
    and extension, as the room step names the group) tied with ``front``."""
    out = []
    for photo, truth in photos.items():
        name = _FILE_NUMBER.sub("", Path(photo).stem)
        got = pw.tie(name, walls, front)
        sides = () if got is None else (got.side,)
        out.append(PhotoTie("file names", None, photo, sides, truth, _photo_outcome(sides, truth)))
    return out


def elevation_ties(
    reader: str,
    answer: Mapping[str, Any],
    walls: Sequence[pw.Point],
    photos: Mapping[str, str | None],
    front: pw.StreetSide,
    main_building: str,
) -> list[PhotoTie]:
    """One stored outside take-off (``room_raw.jsonl`` row): each photo tied to the compass
    side of every elevation of the main building it is in (the rule relative to the house's
    front); elevations of another building or of side ``other`` tie nothing."""
    files = list(answer.get("files") or [])
    by_photo: dict[str, set[str]] = {f: set() for f in files}
    for e in answer.get("elevations") or []:
        if main_building not in str(e.get("building") or "").lower():
            continue
        side = str(e.get("side") or "")
        if side not in pw.TURN:
            continue
        got = pw.tie(side, walls, front)
        if got is None:
            continue
        for i in e.get("image_indices") or []:
            if 1 <= int(i) <= len(files):
                by_photo[files[int(i) - 1]].add(got.side)
    out = []
    for photo, truth in photos.items():
        sides = tuple(sorted(by_photo.get(photo, set())))
        out.append(
            PhotoTie(
                reader, int(answer.get("repeat") or 0), photo, sides, truth,
                _photo_outcome(sides, truth),
            )
        )  # fmt: skip
    return out


OUTCOMES: Final = (
    "right",
    "corner",
    "wrong",
    "untied",
    "untied (right)",
    "tied a detail view",
)


def tie_summary(ties: Sequence[PhotoTie]) -> list[dict[str, Any]]:
    out = []
    for reader in dict.fromkeys(t.reader for t in ties):
        for repeat in sorted({t.repeat or 0 for t in ties if t.reader == reader}):
            mine = [t for t in ties if t.reader == reader and (t.repeat or 0) == repeat]
            out.append(
                {
                    "reader": reader,
                    "repeat": repeat,
                    "photos": len(mine),
                    "named_sides": sum(1 for t in mine if t.truth is not None),
                    **{o: sum(1 for t in mine if t.outcome == o) for o in OUTCOMES},
                }
            )
    return out


# ------------------------------------------------------------------ rulers


@dataclass(frozen=True, slots=True)
class TiedHouse:
    eave_m: float | None
    walls: tuple[pw.Point, ...]
    grades: dict[str, float | None] = field(default_factory=dict)
    note: str = ""


def tied_houses(geo: Path | None, facades: Sequence[ft.Facade]) -> dict[str, TiedHouse]:
    """Each facade's house: the lidar shell as the product derives it (section 152's setup)
    and each side's ground against the building's (section 153)."""
    known = {h.id: h for h in mt.load_all()}
    out: dict[str, TiedHouse] = {}
    for house in dict.fromkeys(f.house for f in facades):
        got = None if geo is None else measure_eval.house_points(geo, house)
        if got is None:
            out[house] = TiedHouse(None, (), note="no lidar points")
            continue
        points, meta = got
        h = known[house]
        s = shell.derive(
            points,
            h.location.lon,
            h.location.lat,
            measure_eval.mercator_box(meta["box_lonlat"]),
            **lidar_setups.SETUPS[mr.SHELL_SETUP].derive,
        )
        walls = tuple(s.wall_outline_m)
        grades: dict[str, float | None] = {}
        if len(walls) >= 3 and s.eave_main_m is not None:
            found = shell.side_grades(
                points, h.location.lon, h.location.lat, s,
                [(n, a) for n, a, _, _ in fc.sides(walls)],
            )  # fmt: skip
            grades = {g.side: g.grade_m for g in found}
        out[house] = TiedHouse(s.eave_main_m, walls, grades, s.code or "")
    return out


@dataclass(frozen=True, slots=True)
class RulerRow:
    source: str
    ruler: str
    facade: str
    house: str
    photo: str
    whole_side: bool
    refused: str | None
    pct: dict[str, float] = field(default_factory=dict)
    tied_side: str | None = None
    tied_width_ft: float | None = None
    tied_height_ft: float | None = None
    photo_length_ft: float | None = None
    agrees: bool | None = None  # the photo's length within 10 % of the tied side's width
    gap_pct: float | None = None
    matched_sides: tuple[str, ...] = ()  # every side it agrees with, untied (section 157)


def _side_word(facade_id: str) -> str:
    return facade_id.rsplit("-", 1)[1]


def ruler_row(ruler: str, pair: mr.Pair, house: TiedHouse) -> RulerRow:
    """One placing under one ruler, the photo tied to its side by the facade's compass name
    (what a group named "North Elevation" ties, or a relative name with the front known)."""
    f, photo = pair.facade, pair.photo
    base: dict[str, Any] = {
        "source": pair.source,
        "ruler": ruler,
        "facade": f.id,
        "house": f.house,
        "photo": photo.id,
        "whole_side": f.id in mf.WHOLE_SIDE,
    }
    if house.eave_m is None or len(house.walls) < 3:
        return RulerRow(**base, refused=f"no lidar ({house.note or 'no shell'})")
    wall = pw.tie(
        _side_word(f.id), house.walls, None, eave_main_m=house.eave_m, grades=house.grades
    )
    if wall is None or wall.wall_height_m is None:
        return RulerRow(**base, refused="the outline has no side by that name")
    width_ft = wall.width_m * mf.M_FT
    height_ft = wall.wall_height_m * mf.M_FT
    tied: dict[str, Any] = {
        "tied_side": wall.side,
        "tied_width_ft": width_ft,
        "tied_height_ft": height_ft,
    }
    lens = not ruler.endswith(".nolens")
    kind = ruler.removesuffix(".nolens")
    eave_ft = house.eave_m * mf.M_FT
    if kind == "eave":
        got = mr._measure(pair, length_ft=None, eave_ft=eave_ft, lens=lens)
    elif kind == "tied.height":
        got = mr._measure(pair, length_ft=None, eave_ft=height_ft, lens=lens)
    elif kind == "tied.width":
        got = mr._measure(pair, length_ft=width_ft, eave_ft=None, lens=lens)
    else:
        got = mr._measure(pair, length_ft=width_ft, eave_ft=height_ft, lens=lens)
    if isinstance(got, str):
        return RulerRow(**base, refused=got, **tied)
    measured = mf.from_facade(got)
    if measured.refused is not None or got.wall_length_m is None:
        return RulerRow(**base, refused=measured.refused or "refused", **tied)
    scores, _ = mf.score(ruler, f, photo.id, measured)
    pct = {s.quantity: s.signed_pct for s in scores}
    length_ft = got.wall_length_m * mf.M_FT
    pct["length_ft"] = 100.0 * (length_ft - f.length.ft) / f.length.ft
    check: dict[str, Any] = {}
    if kind == "tied.height":
        gap = 100.0 * (length_ft - width_ft) / width_ft
        check = {
            "photo_length_ft": length_ft,
            "gap_pct": gap,
            "agrees": abs(gap) <= fc.SIDE_MATCH_PCT,
            "matched_sides": tuple(m[0] for m in fc.matching_sides(got.wall_length_m, house.walls)),
        }
    return RulerRow(**base, refused=None, pct=pct, **tied, **check)


def ruler_rows(pairs: Sequence[mr.Pair], houses: Mapping[str, TiedHouse]) -> list[RulerRow]:
    return [ruler_row(r, p, houses[p.facade.house]) for p in pairs for r in RULERS]


def ruler_summary(rows: Sequence[RulerRow]) -> list[dict[str, Any]]:
    """Per corner source and ruler, on the placings every ruler of that source measured."""
    out = []
    for source in dict.fromkeys(r.source for r in rows):
        mine = [r for r in rows if r.source == source]
        keys = {(r.facade, r.photo) for r in mine}
        common = {
            k
            for k in keys
            if all(
                any(r.ruler == ru and (r.facade, r.photo) == k and r.refused is None for r in mine)
                for ru in RULERS
            )
        }
        for ruler in RULERS:
            chosen = [r for r in mine if r.ruler == ruler]
            ok = [r for r in chosen if r.refused is None]
            shared = [r for r in ok if (r.facade, r.photo) in common]
            out.append(
                {
                    "source": source,
                    "ruler": ruler,
                    "placings": len(chosen),
                    "measured": len(ok),
                    "common_placings": len(shared),
                    "common": {q: _stat(shared, q) for q in mr.QUANTITIES},
                    "all": {q: _stat(ok, q) for q in mr.QUANTITIES},
                }
            )
    return out


def _stat(rows: Sequence[RulerRow], quantity: str) -> dict[str, Any] | None:
    values = [r.pct[quantity] for r in rows if quantity in r.pct]
    if not values:
        return None
    return {
        "n": len(values),
        "mean_abs_pct": statistics.fmean(abs(v) for v in values),
        "mean_signed_pct": statistics.fmean(values),
        "worst_abs_pct": max(abs(v) for v in values),
    }


def check_summary(rows: Sequence[RulerRow]) -> list[dict[str, Any]]:
    """The photo's length (sized by the tied side's own height, the file's lens) against the
    tied side's width: agreement on walls that are a whole side, and on the others."""
    out = []
    for source in dict.fromkeys(r.source for r in rows):
        ok = [
            r for r in rows
            if r.source == source and r.ruler == "tied.height" and r.agrees is not None
        ]  # fmt: skip
        whole = [r for r in ok if r.whole_side]
        part = [r for r in ok if not r.whole_side]
        out.append(
            {
                "source": source,
                "whole_side": len(whole),
                "whole_side_agree": sum(1 for r in whole if r.agrees),
                "whole_side_gaps_pct": sorted(round(r.gap_pct or 0.0, 1) for r in whole),
                "whole_side_any": sum(1 for r in whole if r.matched_sides),
                "whole_side_names_another": sum(
                    1 for r in whole if set(r.matched_sides) - {r.tied_side}
                ),
                "others": len(part),
                "others_agree": sum(1 for r in part if r.agrees),
                "others_any": sum(1 for r in part if r.matched_sides),
                "others_gaps_pct": sorted(round(r.gap_pct or 0.0, 1) for r in part),
            }
        )
    return out


# ------------------------------------------------------------------ the record


def _cell(stat: Mapping[str, Any] | None) -> str:
    if stat is None:
        return "-"
    signed = float(stat["mean_signed_pct"])
    signed = 0.0 if abs(signed) < 0.05 else signed
    return f"{stat['mean_abs_pct']:.1f} ({signed:+.1f})"


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# Which wall a photo shows (EVAL_REPORT 180)", ""]
    if doc.get("street"):
        lines += [
            "## The side facing the street",
            "",
            "| Method | Houses | Labelled | Right | Wrong | Refused | Tied, unlabelled | "
            "Seconds a house |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for s in doc["street"]["summary"]:
            lines.append(
                f"| {STREET_METHODS[s['method']]} | {s['houses']} | {s['labelled']} | "
                f"{s['right']} | {s['wrong']} | {s['refused']} | {s['tied_unlabelled']} | "
                f"{s['seconds_mean']:.5f} |"
            )
        lines.append("")
        if doc["street"].get("shift"):
            lines += [
                "Camera moved 8 ways (the product's rule):",
                "",
                "| House | Moved m | Right | Refused | Wrong |",
                "|---|---|---|---|---|",
            ]
            for r in doc["street"]["shift"]:
                lines.append(
                    f"| {r['house']} | {r['shift_m']:.0f} | {r['right']} | {r['refused']} | "
                    f"{r['wrong']} |"
                )
            lines.append("")
        lines += ["| House | Method | Side | Truth | Outcome | Off the side, deg | Camera m |"]
        lines.append("|---|---|---|---|---|---|---|")
        for r in doc["street"]["rows"]:
            off = "" if r["off_deg"] is None else f"{r['off_deg']:.1f}"
            dist = "" if r["distance_m"] is None else f"{r['distance_m']:.1f}"
            lines.append(
                f"| {r['house']} | {r['method']} | {r['side']} | {r['truth']} | "
                f"{r['outcome']} | {off} | {dist} |"
            )
        lines.append("")
    if doc.get("client"):
        lines += [
            "## The client study's outside photos",
            "",
            "| Reader | Repeat | Photos | Named for a side | " + " | ".join(OUTCOMES) + " |",
            "|---|---|---|---|" + "---|" * len(OUTCOMES),
        ]
        for s in doc["client"]["summary"]:
            lines.append(
                f"| {s['reader']} | {s['repeat']} | {s['photos']} | {s['named_sides']} | "
                + " | ".join(str(s[o]) for o in OUTCOMES)
                + " |"
            )
        lines.append("")
    if doc.get("rulers"):
        head = ["Corners placed by", "Ruler", "Measured", "Shared"] + [
            mr.QUANTITY_NAMES[q] for q in mr.QUANTITIES
        ]
        lines += [
            "## The tied side as the photo's ruler (shared placings)",
            "",
            "| " + " | ".join(head) + " |",
            "|" + "---|" * len(head),
        ]
        for s in doc["rulers"]["summary"]:
            cells = [
                s["source"],
                RULERS[s["ruler"]],
                f"{s['measured']} of {s['placings']}",
                str(s["common_placings"]),
            ] + [_cell(s["common"][q]) for q in mr.QUANTITIES]
            lines.append("| " + " | ".join(cells) + " |")
        lines += [
            "",
            "## The photo's length against the tied side's width",
            "",
            "| Corners placed by | Whole-side placings | Agree with the tied side | "
            "Agree with any side (untied) | Also agree with another side | Gaps % | "
            "Other placings | Agree with the tied side anyway | Agree with any side | Gaps % |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for c in doc["rulers"]["check"]:
            lines.append(
                f"| {c['source']} | {c['whole_side']} | {c['whole_side_agree']} | "
                f"{c['whole_side_any']} | {c['whole_side_names_another']} | "
                f"{c['whole_side_gaps_pct']} | {c['others']} | {c['others_agree']} | "
                f"{c['others_any']} | {c['others_gaps_pct']} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def _labels(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "photo_walls/v1":
        raise ValueError(f"{path}: not a photo_walls/v1 label file")
    return dict(data)


def run_street(folder: Path, labels: Mapping[str, Any]) -> dict[str, Any]:
    rows: list[StreetRow] = []
    shifted: list[dict[str, Any]] = []
    truths = labels.get("street") or {}
    for path in sorted(folder.glob("*/case.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        rows += street_rows(case, truths.get(str(case["house"])))
        shifted += street_shift(case, truths.get(str(case["house"])))
    return {"rows": [asdict(r) for r in rows], "summary": street_summary(rows), "shift": shifted}


def run_client(
    labels: Mapping[str, Any], walls: Sequence[pw.Point], elevations: Path | None
) -> dict[str, Any]:
    client = labels["client"]
    photos: dict[str, str | None] = dict(client["photos"])
    front_side = str(client["front"])
    found = next(s for s in fc.sides(walls) if s[0] == front_side)
    front = pw.StreetSide(front_side, found[1], found[1], 0.0, None)
    ties = name_ties(walls, photos, None)
    ties = [replace_reader(t, "file names, no street picture (the product today)") for t in ties]
    ties += name_ties(walls, photos, front)
    if elevations is not None:
        for run in sorted(elevations.glob("s121_elev_v1_*")):
            path = run / "room_raw.jsonl"
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                answer = json.loads(line)
                ties += elevation_ties(
                    run.name.removeprefix("s121_elev_v1_"), answer, walls, photos, front,
                    "main house",
                )  # fmt: skip
    return {"ties": [asdict(t) for t in ties], "summary": tie_summary(ties)}


def replace_reader(t: PhotoTie, reader: str) -> PhotoTie:
    return PhotoTie(reader, t.repeat, t.photo, t.sides, t.truth, t.outcome)


def client_walls(
    points_dir: Path, pin: tuple[float, float], box: Sequence[float]
) -> list[pw.Point]:
    """The client's wall outline from its stored points, as the product derives it."""
    points = measure_points.load_points(points_dir)
    s = shell.derive(
        points, pin[1], pin[0], measure_eval.mercator_box(box),
        **lidar_setups.SETUPS[mr.SHELL_SETUP].derive,
    )  # fmt: skip
    return list(s.wall_outline_m)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    root = mf.data_root()
    parser.add_argument("--out", type=Path, required=True, help="a new folder for the record")
    parser.add_argument("--labels", type=Path, default=root / "labels" / "photo_walls_v1.json")
    parser.add_argument("--street", type=Path, default=root / "work" / "street_measure" / "run1")
    parser.add_argument("--truth", type=Path, default=ft.FIXTURES)
    parser.add_argument("--clicks", type=Path, default=root / "measure_truth/clicks/engineer")
    parser.add_argument("--points", type=Path, default=root / "measure_truth" / "geo")
    parser.add_argument("--replay", type=Path, help="a recorded M3 run (its m3_outcomes.json)")
    parser.add_argument(
        "--elevations", type=Path, default=root / "verification/outside_elevations/v1"
    )
    parser.add_argument(
        "--client",
        type=Path,
        help="a JSON with the client's points folder, pin [lat, lon] and box (private)",
    )
    parser.add_argument("--dry-run", action="store_true", help="synthetic inputs, no data")
    return parser.parse_args(argv)


def dry_run() -> dict[str, Any]:
    """Every stage on synthetic inputs: a 20 x 10 m house, a camera on its south street."""
    walls = [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)]
    case = {"house": "synthetic", "camera_local_m": [10.0, -25.0], "seen": {"facing_deg": 180.0},
            "shell": {"roof_outline_m": walls}}  # fmt: skip
    rows = street_rows(case, {"side": "south"})
    labels = {
        "client": {
            "front": "south",
            "photos": {
                "01_Property Front.JPG": "south",
                "02_Left Side.JPG": "west",
                "03_Gas Meter.JPG": None,
            },  # fmt: skip
        }
    }
    client = run_client(labels, walls, None)
    return {
        "street": {"rows": [asdict(r) for r in rows], "summary": street_summary(rows)},
        "client": client,
    }


def run(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    if args.dry_run:
        doc = dry_run()
    else:
        labels = _labels(args.labels)
        rec.input("labels", args.labels)
        doc = {"street": run_street(args.street, labels)}
        rec.input("street", args.street)
        if args.client is not None:
            spec = json.loads(args.client.read_text(encoding="utf-8"))
            walls = client_walls(Path(spec["points"]), tuple(spec["pin"]), spec["box"])
            doc["client"] = run_client(labels, walls, args.elevations)
            rec.input("elevations", args.elevations)
        facades = ft.load_all(args.truth)
        outcomes: list[dict[str, Any]] = []
        if args.replay is not None:
            outcomes = json.loads((args.replay / mf.OUTCOMES_FILE).read_text(encoding="utf-8"))
            rec.input("m3_replay", args.replay / mf.OUTCOMES_FILE)
        rec.input("clicks", args.clicks)
        houses = tied_houses(args.points, facades)
        placed = mr.pairs(facades, args.clicks, outcomes)
        rows = ruler_rows(placed, houses)
        doc["rulers"] = {
            "rows": [asdict(r) for r in rows],
            "summary": ruler_summary(rows),
            "check": check_summary(rows),
            "houses": {
                k: {"eave_m": v.eave_m, "grades": v.grades, "note": v.note}
                for k, v in houses.items()
            },
        }
    (args.out / "photo_walls.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (args.out / "photo_walls.md").write_text(markdown(doc), encoding="utf-8")
    print(f"written: {args.out / 'photo_walls.md'}")
    rec.finish({k: len(v.get("rows") or v.get("ties") or []) for k, v in doc.items()})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
