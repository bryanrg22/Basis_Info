"""``python -m evals.overhead_check``: the lidar roof draft checked against the roof outline an
overhead picture shows at the pin, candidate rules side by side (EVAL_REPORT 175).

Section 173 checked the draft against the footprint on record and caught only drafts of the
wrong building: the footprint is too coarse for a strip or a lobe. Section 171 showed the
overhead picture's own roof outline (SAM 3 on a 3-inch photo) catching planted strips 28 of 33
at an overlap of 0.7. This harness builds that check from what a study has for free and scores
it on the real wrong drafts:

* **Pictures.** ``views``: each coverage house's current public view, ranked as the gather
  ranks them (:func:`basis.geo.registry.rank`, the registry's years: the gather's per-point
  year query is not made), fetched by the product's :func:`basis.geo.imagery.fetch`.
  Google's close top view (8.4 cm) where section 174's run captured the house
  (``google_views.json``, exported from that run's database; no new capture is taken). The
  Fairfax county 3-inch photos stored by section 128's run.
* **Outline.** ``outlines``: the product's :func:`basis.geo.overhead.outline_at` with the local
  Mask2Former (no paid call) on every picture; the public view also read past the product's
  0.16 m limit, to measure the limit. On Fairfax, SAM 3's stored "roof" outline beside it
  (section 171's, from the stored answers; no new call).
* **Drafts.** The coverage houses' grid roofs as section 159's re-run gathers stored them
  (:func:`evals.draft_shape_check.load_houses`), the Fairfax laser drafts of section 171's
  run 3. Each fitting draft is also made wrong on purpose in section 171's three ways
  (:func:`evals.combine_sources.broken`).
* **Score.** ``score``: every measure is the product's
  (:func:`basis.domain.measure_drafts.overhead_measures`), every candidate a
  :class:`basis.domain.measure_drafts.OverheadRule`, alone and with section 173's footprint
  rule; the readings are section 173's (``looks_173.json``) over section 159's.

The candidate rules were written down before any picture of an outline was opened. Public
data and stored answers only; nothing paid. The houses are private homes: every file this
writes goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.overhead_check views --out OUT
    uv run python -m evals.overhead_check outlines --out OUT
    uv run python -m evals.overhead_check score --out OUT
    uv run python -m evals.overhead_check pictures --out OUT --houses h171,h120
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Final

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import overhead as ov
from basis.geo import polygons
from basis.geo.geometry import from_mercator, to_mercator
from evals import combine_sources as cs
from evals import draft_shape_check as dsc
from evals import lidar_coverage as lc
from evals import record

COMPONENT: Final = "overhead_check"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
SAM_RUN: Final = DATA / "predictions" / "outline_sam_2026-12-10" / "fairfax"
COMBINE_RUN: Final = DATA / "verification" / "combine_sources" / "v1" / "run3"
LOOKS_173: Final = DATA / "verification" / "draft_shape_check" / "v1" / "run1" / "looks_173.json"
FETCH_DEADLINE_S: Final = 60.0
#: A Fairfax laser draft with more than this share outside its surveyed roof is a lobe (the
#: typical draft is 4 to 17 % outside: the eaves and the survey's registration). Set after the
#: distribution was looked at (EVAL_REPORT 175.4), not before.
LOBE_LINE: Final = 0.2
#: The pictures an outline is read from, in the order the tables give them.
PICTURES: Final = ("public", "public_any", "google")
PICTURE_NAMES: Final = {
    "public": "public view, 0.16 m or finer (the product)",
    "public_any": "public view, any pixel (the 0.6 m federal one read too)",
    "google": "Google's close top view (section 174's captures)",
    "county_m2f": "county 3-inch photo, Mask2Former (the product's segmenter)",
    "county_sam3": "county 3-inch photo, SAM 3 'roof' (section 171's stored answers)",
}
#: Section 173's wrong set (the author's look) and section 159's readers' and author's.
WRONG_SETS: Final = {
    "readers 159": frozenset({"h171", "h188", "h090"}),
    "author 159": frozenset({"h171", "h188", "h096", "h120"}),
}

Ring = list[tuple[float, float]]


# ------------------------------------------------------------------ the candidate rules


@dataclass(frozen=True, slots=True)
class Candidate:
    family: str
    name: str
    rule: md.OverheadRule


def candidates() -> list[Candidate]:
    """Every rule scored, set before any outline was looked at: the overlap as placed and
    after the move (section 171's lines), the one-sided shares (the ISPRS benchmark's
    correctness and completeness per object: a strip raises the draft's share outside the
    picture's roof, a missing quarter the picture's share outside the draft), Hausdorff for
    comparison, and one pair."""
    out: list[Candidate] = []
    for line in (0.5, 0.6, 0.7):
        out.append(Candidate("overlap", f"overlap >= {line}", md.OverheadRule(iou_min=line)))
    for line in (0.5, 0.6, 0.7):
        out.append(
            Candidate(
                "aligned",
                f"overlap after the move >= {line}",
                md.OverheadRule(aligned_iou_min=line),
            )
        )
    for line in (0.15, 0.2, 0.25, 0.3, 0.35):
        out.append(
            Candidate(
                "outside",
                f"draft outside the picture's roof <= {line:.0%}",
                md.OverheadRule(outside_max=line),
            )
        )
    for line in (0.3, 0.4):
        out.append(
            Candidate(
                "missed",
                f"picture's roof left out <= {line:.0%}",
                md.OverheadRule(missed_max=line),
            )
        )
    out.append(
        Candidate(
            "pair",
            "outside <= 25% and left out <= 40%",
            md.OverheadRule(outside_max=0.25, missed_max=0.4),
        )
    )
    for metres in (4.0, 6.0):
        out.append(
            Candidate(
                "hausdorff", f"Hausdorff <= {metres:g} m", md.OverheadRule(hausdorff_max_m=metres)
            )
        )
    return out


# ------------------------------------------------------------------ rings


def local(ring: Sequence[Sequence[float]], lon: float, lat: float) -> Ring:
    """A lon/lat ring in ground metres east and north of (lon, lat) (Mercator metres x
    cos(lat), the shell's own mapping)."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    out = []
    for p in ring:
        x, y = to_mercator(float(p[0]), float(p[1]))
        out.append(((x - cx) * k, (y - cy) * k))
    return out


def lonlat(ring: Sequence[tuple[float, float]], lon: float, lat: float) -> list[list[float]]:
    """The inverse of :func:`local`."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return [list(from_mercator(cx + x / k, cy + y / k)) for x, y in ring]


def centred_view(
    data: bytes, lat: float, lon: float, pixel_m: float, width: int, height: int, label: str
) -> ov.View:
    """A view centred on (lat, lon) with a ground pixel of ``pixel_m`` (a property capture's
    top view, heading 0) as the Mercator box :func:`basis.geo.overhead.outline_at` reads: the
    sphere's scale at the centre (the capture's own ellipsoid frame differs by 0.1 to 0.3 % in
    length, a few centimetres over the cut square)."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    hw, hh = width * pixel_m / 2 / k, height * pixel_m / 2 / k
    return ov.View(data, cx - hw, cy - hh, cx + hw, cy + hh, label)


def framed_view(folder: Path, lon: float, lat: float, label: str) -> ov.View:
    """A stored Fairfax picture (``prepared.jpg``, ``view.json``'s frame in metres of the pin)
    as a Mercator box."""
    v = json.loads((folder / "view.json").read_text(encoding="utf-8"))
    fr = v["frame_prepared"]
    width, height = v["prepared"]
    k = math.cos(math.radians(lat))
    px, py = to_mercator(lon, lat)
    xmin = px + fr["ox"] / k
    ymax = py + fr["oy"] / k
    return ov.View(
        (folder / "prepared.jpg").read_bytes(),
        xmin,
        ymax - height * abs(fr["sy"]) / k,
        xmin + width * fr["sx"] / k,
        ymax,
        label,
    )


# ------------------------------------------------------------------ views (free fetches)


async def _fetch_views(out: Path, houses: Mapping[str, dsc.House]) -> dict[str, Any]:
    from basis.geo import imagery, registry
    from basis.geo.http import PoliteClient, SourceError

    settings = Settings()
    sources = registry.load()
    client = PoliteClient(host_interval_s=1.0, timeout_s=60.0, retries=2)
    done: dict[str, Any] = {}
    try:
        for h, house in houses.items():
            folder = out / "views" / h
            meta = folder / "view.json"
            if meta.is_file() or (folder / "none.json").is_file():
                done[h] = "kept"
                continue
            lon, lat = house.pin
            tried: list[dict[str, Any]] = []
            for src in registry.rank(registry.covering(sources, lat, lon, "imagery")):
                # A federal year the server does not answer for (no flight there) can hang
                # for minutes: three federal years tried and failed are enough, and each
                # fetch has a minute.
                if (
                    src.id.startswith("us-naip")
                    and sum(t["source"].startswith("us-naip") for t in tried) >= 3
                ):
                    tried.append(
                        {"source": src.id, "status": "skipped: three federal years failed"}
                    )
                    continue
                started = time.perf_counter()
                try:
                    img = await asyncio.wait_for(
                        imagery.fetch(
                            client,
                            src,
                            lat,
                            lon,
                            extent_m=settings.geo_extent_m,
                            max_px=settings.geo_max_image_px,
                        ),
                        FETCH_DEADLINE_S,
                    )
                except SourceError as exc:
                    tried.append({"source": src.id, "status": "error", "code": exc.code})
                    continue
                except TimeoutError:
                    tried.append({"source": src.id, "status": f"timeout {FETCH_DEADLINE_S:g} s"})
                    continue
                if img.blank:
                    tried.append({"source": src.id, "status": "blank"})
                    continue
                folder.mkdir(parents=True, exist_ok=True)
                ext = "png" if img.content_type == "image/png" else "jpg"
                (folder / f"current.{ext}").write_bytes(img.data)
                lc._write(
                    meta,
                    {
                        "house": h,
                        "source": src.id,
                        "year": src.year,
                        "native_pixel_m": src.native_pixel_m,
                        "pixel_size_m": img.box.pixel_size_m,
                        "bbox": list(img.box.bbox),
                        "width": img.box.width,
                        "height": img.box.height,
                        "file": f"current.{ext}",
                        "seconds": round(time.perf_counter() - started, 2),
                        "tried": tried,
                    },
                )
                done[h] = src.id
                break
            else:
                folder.mkdir(parents=True, exist_ok=True)
                lc._write(folder / "none.json", {"house": h, "tried": tried})
                done[h] = None
    finally:
        await client.aclose()
    return done


def views(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out / "logs" / "views", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    got = asyncio.run(_fetch_views(out, dsc.load_houses()))
    for h, src in got.items():
        rec.case(h, "passed" if src else "failed", detail={"source": src})
    rec.finish({"houses": len(got), "with_view": sum(1 for v in got.values() if v)})
    return 0


def public_view(out: Path, h: str) -> ov.View | None:
    meta = out / "views" / h / "view.json"
    if not meta.is_file():
        return None
    v = lc._read(meta)
    xmin, ymin, xmax, ymax = v["bbox"]
    data = (out / "views" / h / v["file"]).read_bytes()
    return ov.View(data, xmin, ymin, xmax, ymax, f"current-{v['source']}")


def google_view(out: Path, h: str, google: Mapping[str, Any]) -> ov.View | None:
    g = google.get(h)
    if not g or not Path(g["file"]).is_file():
        return None
    return centred_view(
        Path(g["file"]).read_bytes(),
        g["lat"],
        g["lon"],
        g["pixel_size_m"],
        g["width"],
        g["height"],
        "google-aerial-close",
    )


# ------------------------------------------------------------------ outlines


def outlines(args: argparse.Namespace) -> int:
    """Every picture's overhead outline record, per house (``outlines/<house>.json``)."""
    from basis.vision.surface_segmenter import LocalMask2Former

    out: Path = args.out
    rec = record.EvalRun.begin(
        out / "logs" / "outlines",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    seg = LocalMask2Former()
    folder = out / "outlines"
    folder.mkdir(parents=True, exist_ok=True)
    google = lc._read(out / "google_views.json") if (out / "google_views.json").is_file() else {}
    for h, house in dsc.load_houses().items() if args.only in ("all", "coverage") else ():
        path = folder / f"{h}.json"
        fetched = (out / "views" / h / "view.json").is_file() or (out / "views" / h / "none.json")
        if path.is_file() or not (fetched is True or Path(fetched).is_file()):
            continue  # done, or its view not fetched yet
        lon, lat = house.pin
        doc: dict[str, Any] = {}
        pv = public_view(out, h)
        if pv is not None:
            doc["public"] = ov.outline_at(pv, lon, lat, seg)
            doc["public_any"] = (
                doc["public"]
                if doc["public"].get("code") is None
                or not str(doc["public"].get("why", "")).startswith("the picture is")
                else ov.outline_at(pv, lon, lat, seg, max_pixel_m=10.0)
            )
        gv = google_view(out, h, google)
        if gv is not None:
            doc["google"] = ov.outline_at(gv, lon, lat, seg)
        lc._write(path, doc)
        rec.case(h, "passed", detail={k: v.get("code") for k, v in doc.items()})
    if args.only == "coverage":
        rec.finish({"houses": len(list(folder.glob("h*.json")))})
        return 0
    # Fairfax: the county photo through the product's path, and SAM 3's stored outline.
    fx = lc._read(COMBINE_RUN / "combine_sources.json")["fairfax"]["houses"]
    fair: dict[str, Any] = {}
    path = folder / "fairfax.json"
    if path.is_file():
        fair = lc._read(path)
    for h in sorted(fx):
        if h in fair:
            continue
        hj = lc._read(SAM_RUN / h / "house.json")
        lon, lat = hj["lon"], hj["lat"]
        m2f = ov.outline_at(framed_view(SAM_RUN / h / "county", lon, lat, "county"), lon, lat, seg)
        sam = fx[h]["rings"]["earth_county"] or []
        fair[h] = {
            "lon": lon,
            "lat": lat,
            "county_m2f": m2f,
            "county_sam3": (
                {
                    "code": None,
                    "outline": lonlat(sam, lon, lat),
                    "picture": "county",
                    "seconds": None,
                }
                if len(sam) >= 3
                else {"code": "none", "why": fx[h]["earth_county_why"] or "no outline"}
            ),
        }
        rec.case(h, "passed", detail={"m2f": m2f.get("code")})
    lc._write(path, fair)
    rec.finish({"houses": len(list(folder.glob("h*.json"))), "fairfax": len(fair)})
    return 0


# ------------------------------------------------------------------ scoring


def measures_dict(m: md.OverheadMeasures | None) -> dict[str, float] | None:
    if m is None:
        return None
    return {k: round(v, 4) for k, v in asdict(m).items() if isinstance(v, float)}


def flags(rule: md.OverheadRule, measures: Mapping[str, float] | None) -> bool | None:
    if measures is None:
        return None
    names = [f.name for f in fields(md.OverheadMeasures) if f.name != "picture"]
    return bool(rule.problems(md.OverheadMeasures(**{k: measures[k] for k in names}, picture="")))


def score_draft(
    roof: Sequence[Sequence[float]], overhead: Mapping[str, Any] | None
) -> dict[str, float] | None:
    t0 = time.perf_counter()
    m = md.overhead_measures({"roof_outline": [list(p) for p in roof]}, overhead)
    got = measures_dict(m)
    if got is not None:
        got["measure_seconds"] = round(time.perf_counter() - t0, 4)
    return got


def planted_rings(roof: Sequence[Sequence[float]], lon: float, lat: float) -> dict[str, Any]:
    ring = local(roof, lon, lat)
    return {kind: lonlat(cs.broken(ring, kind), lon, lat) for kind in cs.BREAKS}


def coverage_rows(out: Path) -> dict[str, dict[str, Any]]:
    """Per coverage house: the grid roof's measures against each picture's outline, the
    planted mistakes' measures, section 173's verdict, and why there is no comparison."""
    rows: dict[str, dict[str, Any]] = {}
    for h, house in dsc.load_houses().items():
        shell = house.shell
        path = out / "outlines" / f"{h}.json"
        got = lc._read(path) if path.is_file() else {}
        drafts, _ = dsc.drafts_of(shell, house.structure) if shell is not None else ({}, {})
        roof = (shell or {}).get("roof_outline")
        row: dict[str, Any] = {"drafted": "roof" in drafts, "pictures": {}}
        shaped = md.shape_verdict(shell, house.structure, md.SHAPE_RULE) if shell else None
        row["shape_173_flags"] = None if shaped is None else not shaped.agrees
        lon, lat = house.pin
        planted = planted_rings(roof, lon, lat) if roof and "roof" in drafts else {}
        for pic in PICTURES:
            rec = got.get(pic)
            if rec is None:
                row["pictures"][pic] = {"why": "no picture"}
                continue
            entry: dict[str, Any] = {
                "why": rec.get("why"),
                "seconds": rec.get("seconds"),
                "pixel_size_m": rec.get("pixel_size_m"),
                "picture": rec.get("picture"),
            }
            if roof and rec.get("outline"):
                entry["measures"] = score_draft(roof, rec)
                entry["planted"] = {k: score_draft(r, rec) for k, r in planted.items()}
            row["pictures"][pic] = entry
        rows[h] = row
    return rows


def fairfax_rows(out: Path) -> dict[str, dict[str, Any]]:
    fx = lc._read(COMBINE_RUN / "combine_sources.json")["fairfax"]["houses"]
    fair = lc._read(out / "outlines" / "fairfax.json")
    structures = lc._read(COMBINE_RUN / "structures_fairfax.json")
    rows: dict[str, dict[str, Any]] = {}
    for h, v in fx.items():
        f = fair[h]
        lon, lat = f["lon"], f["lat"]
        laser = lonlat(v["rings"]["laser"], lon, lat)
        truth = lonlat(v["rings"]["truth"], lon, lat)
        planted = planted_rings(laser, lon, lat)
        structure = structures.get(h) if isinstance(structures, dict) else None
        shaped = md.shape_verdict({"roof_outline": laser}, structure, md.SHAPE_RULE)
        # The laser draft's own error, read on the survey: its share outside the surveyed roof
        # once the survey is moved onto it by up to 2 m (the same measure the check uses).
        own = md.overhead_measures({"roof_outline": laser}, {"outline": truth, "picture": "s"})
        row: dict[str, Any] = {
            "pictures": {},
            "shape_173_flags": None,
            "truth_outside": None if own is None else round(own.draft_outside, 4),
        }
        row["shape_173_flags"] = None if shaped is None else not shaped.agrees
        row["shape_173_planted"] = {}
        for kind, ring in planted.items():
            sv = md.shape_verdict({"roof_outline": ring}, structure, md.SHAPE_RULE)
            row["shape_173_planted"][kind] = None if sv is None else not sv.agrees
        for pic in ("county_m2f", "county_sam3"):
            rec = f[pic]
            entry: dict[str, Any] = {
                "why": rec.get("why"),
                "seconds": rec.get("seconds"),
                "pixel_size_m": rec.get("pixel_size_m"),
            }
            if rec.get("outline"):
                entry["measures"] = score_draft(laser, rec)
                entry["planted"] = {k: score_draft(r, rec) for k, r in planted.items()}
                ring = local(rec["outline"], lon, lat)
                entry["iou_survey"] = round(polygons.iou(ring, local(truth, lon, lat)), 4)
            row["pictures"][pic] = entry
        rows[h] = row
    return rows


def readings() -> dict[str, str]:
    """Section 159's readings with section 173's own looks over them (grid)."""
    out = dsc.readings_159()
    out.update({h: v["reading"] for h, v in lc._read(LOOKS_173)["grid"].items()})
    return out


def table(
    rows: Mapping[str, Mapping[str, Any]],
    pic: str,
    read: Mapping[str, str] | None,
    with_173: bool = False,
) -> list[dict[str, Any]]:
    """Per candidate, on one picture: the houses compared and not, wrong caught, fitting and
    unclear flagged (coverage), every good draft flagged (Fairfax: ``read`` None), the planted
    mistakes caught, and the seconds."""
    if read is not None:
        pool = {h: r for h, r in rows.items() if r.get("drafted")}
    else:
        pool = dict(rows)
    compared = {h: r for h, r in pool.items() if r["pictures"].get(pic, {}).get("measures")}
    wrong_all = {h for h, v in (read or {}).items() if v == "wrong"}
    out = []

    def hit(
        rule: md.OverheadRule, r: Mapping[str, Any], m: Mapping[str, float] | None, kind: str | None
    ) -> bool:
        mine = bool(flags(rule, m))
        if not with_173:
            return mine
        if kind is None:
            return mine or bool(r.get("shape_173_flags"))
        return mine or bool((r.get("shape_173_planted") or {}).get(kind))

    for c in candidates():
        flagged = {
            h for h, r in compared.items() if hit(c.rule, r, r["pictures"][pic]["measures"], None)
        }
        entry: dict[str, Any] = {
            "family": c.family,
            "rule": c.name,
            "compared": len(compared),
            "not_compared": len(pool) - len(compared),
            "flagged": sorted(flagged),
        }
        if read is not None:
            for name, wrong in {**WRONG_SETS, "looks 173": frozenset(wrong_all)}.items():
                here = wrong & set(pool)
                entry[f"wrong_of[{name}]"] = len(here)
                entry[f"wrong_compared[{name}]"] = len(here & set(compared))
                entry[f"wrong_caught[{name}]"] = sorted(flagged & here)
            for reading in ("fits", "unclear"):
                those = {h for h in pool if read.get(h) == reading} - wrong_all
                entry[f"{reading}_of"] = len(those)
                entry[f"{reading}_compared"] = len(those & set(compared))
                entry[f"{reading}_flagged"] = sorted(flagged & those)
            good = {h for h in compared if read.get(h) == "fits"}
        else:
            # Fairfax: a draft more than LOBE_LINE outside the surveyed roof is a lobe (read on
            # the survey, not on the picture); the rest are good.
            lobed = {h for h in compared if (rows[h].get("truth_outside") or 0) > LOBE_LINE}
            good = set(compared) - lobed
            entry["good_of"] = len(good)
            entry["good_flagged"] = sorted(flagged & good)
            entry["lobed_of"] = len(lobed)
            entry["lobed_caught"] = sorted(flagged & lobed)
        for kind in cs.BREAKS:
            caught = 0
            for h in good:
                p = (rows[h]["pictures"][pic].get("planted") or {}).get(kind)
                if p is not None and hit(c.rule, rows[h], p, kind):
                    caught += 1
            entry[f"planted[{kind}]"] = caught
        entry["planted_of"] = len(good)
        out.append(entry)
    return out


def seconds(rows: Mapping[str, Mapping[str, Any]], pic: str) -> dict[str, float | None]:
    # The segmenter's seconds where it ran (a picture refused for its pixel never reaches it);
    # the first house of a run also loads the model (about 9 s), so the median is the figure.
    s = [
        float(r["pictures"][pic]["seconds"])
        for r in rows.values()
        if r["pictures"].get(pic, {}).get("seconds") is not None
        and r["pictures"][pic].get("pixel_size_m") is not None
    ]
    m = [
        float(r["pictures"][pic]["measures"]["measure_seconds"])
        for r in rows.values()
        if r["pictures"].get(pic, {}).get("measures")
    ]
    return {
        "outline_median_s": round(statistics.median(s), 2) if s else None,
        "outline_max_s": round(max(s), 2) if s else None,
        "measure_median_s": round(statistics.median(m), 4) if m else None,
    }


def not_compared(rows: Mapping[str, Mapping[str, Any]], pic: str) -> dict[str, int]:
    """Why a drafted roof had no comparison on this picture, counted."""
    out: dict[str, int] = {}
    for r in rows.values():
        if not r.get("drafted", True):
            continue
        e = r["pictures"].get(pic, {})
        if e.get("measures"):
            continue
        why = str(e.get("why") or "no outline")
        key = why.split(":")[0] if why.startswith("the picture is") else why
        if why.startswith("the picture is"):
            key = "the picture is coarser than 0.16 m"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def product_rows(out: Path, rule: md.OverheadRule) -> dict[str, Any]:
    """The chosen rule through :func:`basis.domain.measure_drafts.exterior_drafts` on every
    drafted coverage house with the product's picture (``public``): the rows marked under
    ``flag`` (quantities unchanged?), the rows held under ``refuse``, and the rows not
    checked."""
    res: dict[str, Any] = {"flag": [], "refuse": [], "unchecked": [], "same_quantities": True}
    rows = 0
    for h, house in dsc.load_houses().items():
        if house.shell is None:
            continue
        path = out / "outlines" / f"{h}.json"
        got = lc._read(path) if path.is_file() else {}
        source = md.ShellSource(
            "coverage", None, None, house.shell, house.structure, overhead=got.get("public")
        )
        s = Settings()
        common: dict[str, Any] = {
            "cut_roof": s.measure_drafts_cut_roof,
            "size_check": s.measure_drafts_size_check,
            "wall_height": s.measure_drafts_wall_height,
        }
        off, _ = md.exterior_drafts(source, {}, {}, **common)
        if not off:
            continue
        rows += len(off)
        flagged, _ = md.exterior_drafts(
            source, {}, {}, **common, overhead_check="flag", overhead_rule=rule
        )
        refused, _ = md.exterior_drafts(
            source, {}, {}, **common, overhead_check="refuse", overhead_rule=rule
        )
        marked = sorted(k for k, d in flagged.items() if md.OVERHEAD_FLAG in d.flags)
        if marked:
            res["flag"].append({"house": h, "rows": marked})
        if sorted(flagged) != sorted(off) or any(
            flagged[k].quantity != off[k].quantity for k in off
        ):
            res["same_quantities"] = False
        if len(refused) < len(off):
            res["refuse"].append({"house": h, "rows": sorted(set(off) - set(refused))})
        if md.overhead_measures(house.shell, got.get("public")) is None:
            res["unchecked"].append(h)
    res["rows_drafted"] = rows
    return res


#: The rule the product ships (set from the tables: EVAL_REPORT 175.5).
CHOSEN: Final = md.OVERHEAD_RULE


def score(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out / "score", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    read = readings()
    cov = coverage_rows(out)
    fx = fairfax_rows(out)
    doc: dict[str, Any] = {
        "readings": read,
        "coverage": cov,
        "fairfax": fx,
        "tables": {},
        "seconds": {},
        "not_compared": {},
    }
    for pic in PICTURES:
        doc["tables"][pic] = table(cov, pic, read)
        doc["tables"][f"{pic}+173"] = table(cov, pic, read, with_173=True)
        doc["seconds"][pic] = seconds(cov, pic)
        doc["not_compared"][pic] = not_compared(cov, pic)
    for pic in ("county_m2f", "county_sam3"):
        doc["tables"][pic] = table(fx, pic, None)
        doc["tables"][f"{pic}+173"] = table(fx, pic, None, with_173=True)
        doc["seconds"][pic] = seconds(fx, pic)
        ious = [
            r["pictures"][pic]["iou_survey"]
            for r in fx.values()
            if r["pictures"][pic].get("iou_survey") is not None
        ]
        doc["seconds"][pic]["iou_survey_mean"] = round(statistics.fmean(ious), 3) if ious else None
        doc["seconds"][pic]["iou_survey_median"] = (
            round(statistics.median(ious), 3) if ious else None
        )
        doc["seconds"][pic]["iou_survey_n"] = len(ious)
    doc["product"] = product_rows(out, CHOSEN)
    lc._write(out / "score.json", doc)
    text = markdown(doc)
    (out / "score.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": len(cov), "fairfax": len(fx)})
    return 0


def _names(hs: Iterable[str]) -> str:
    hs = list(hs)
    return ", ".join(hs) if hs else "none"


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# Overhead outline check: candidates side by side", ""]
    for key, tab in doc["tables"].items():
        pic = key.removesuffix("+173")
        both = " (or section 173's footprint rule)" if key.endswith("+173") else ""
        lines += [f"## {PICTURE_NAMES[pic]}{both}", ""]
        if "good_of" in tab[0]:
            head = [
                "Rule",
                "compared",
                "lobed caught (survey)",
                "good flagged",
                "strip",
                "third",
                "other building",
            ]
            body = [
                [
                    e["rule"],
                    str(e["compared"]),
                    f"{len(e['lobed_caught'])}/{e['lobed_of']} ({_names(e['lobed_caught'])})",
                    f"{len(e['good_flagged'])}/{e['good_of']} ({_names(e['good_flagged'])})",
                    *(f"{e[f'planted[{k}]']}/{e['planted_of']}" for k in cs.BREAKS),
                ]
                for e in tab
            ]
        else:
            head = [
                "Rule",
                "compared",
                "wrong caught (looks 173)",
                "of them compared",
                "fits flagged",
                "unclear flagged",
                "strip",
                "third",
                "other building",
            ]
            lk = "looks 173"
            body = [
                [
                    e["rule"],
                    f"{e['compared']} (not {e['not_compared']})",
                    f"{len(e[f'wrong_caught[{lk}]'])}/{e[f'wrong_of[{lk}]']}"
                    + f" ({_names(e[f'wrong_caught[{lk}]'])})",
                    str(e[f"wrong_compared[{lk}]"]),
                    f"{len(e['fits_flagged'])}/{e['fits_compared']} (of {e['fits_of']})",
                    f"{len(e['unclear_flagged'])}/{e['unclear_compared']}",
                    *(f"{e[f'planted[{k}]']}/{e['planted_of']}" for k in cs.BREAKS),
                ]
                for e in tab
            ]
        lines += lc._table(head, body)
        lines += [f"Seconds: {doc['seconds'].get(pic)}", ""]
        if pic in doc["not_compared"] and not key.endswith("+173"):
            lines += [f"Not compared: {doc['not_compared'][pic]}", ""]
    p = doc["product"]
    lines += [
        f"Chosen rule through the drafts: {p['rows_drafted']} rows drafted; flag marks "
        f"{sum(len(x['rows']) for x in p['flag'])} rows on {len(p['flag'])} houses "
        f"({_names(x['house'] for x in p['flag'])}); quantities unchanged: "
        f"{p['same_quantities']}; refuse holds {sum(len(x['rows']) for x in p['refuse'])} "
        f"rows on {len(p['refuse'])} houses; not checked: {len(p['unchecked'])} houses.",
        "",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ pictures


def picture(out: Path, h: str, pic: str, rows: Mapping[str, Any], to: Path, numbers: bool) -> bool:
    """The picture cut round the pin with the drafted roof (cyan), the picture's roof outline
    (red) and the footprint on record (yellow); the numbers at the foot when asked."""
    from PIL import ImageDraw

    houses = dsc.load_houses()
    house = houses[h]
    google = lc._read(out / "google_views.json") if (out / "google_views.json").is_file() else {}
    view = public_view(out, h) if pic.startswith("public") else google_view(out, h, google)
    if view is None or house.shell is None:
        return False
    lon, lat = house.pin
    cut = ov.cut_square(view, lon, lat, max_pixel_m=10.0)
    if isinstance(cut, str):
        return False
    img = cut.image.copy()
    scale = 900 / max(img.size)
    img = img.resize((int(img.width * scale), int(img.height * scale)))
    pen = ImageDraw.Draw(img)

    def px(ring: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
        res = []
        for p in ring:
            x, y = to_mercator(float(p[0]), float(p[1]))
            res.append(((x - cut.x0) / cut.merc_px * scale, (cut.y0 - y) / cut.merc_py * scale))
        return res

    foot = (house.structure or {}).get("outline")
    if foot:
        pen.line([*px(foot), px(foot)[0]], fill="yellow", width=3)
    got = lc._read(out / "outlines" / f"{h}.json")
    seen = (got.get(pic) or {}).get("outline")
    if seen:
        pen.line([*px(seen), px(seen)[0]], fill="red", width=3)
    roof = house.shell.get("roof_outline")
    if roof:
        pen.line([*px(roof), px(roof)[0]], fill="cyan", width=3)
    cx, cy = cut.col * scale, cut.row * scale
    pen.line([(cx - 9, cy), (cx + 9, cy)], fill="white", width=2)
    pen.line([(cx, cy - 9), (cx, cy + 9)], fill="white", width=2)
    if numbers:
        m = (rows.get(h, {}).get("pictures", {}).get(pic) or {}).get("measures")
        text = (
            f"{h} {pic}: outside {m['draft_outside']:.2f}, left out {m['picture_missed']:.2f}, "
            f"overlap {m['iou']:.2f} (moved {m['move_m']:.1f} m: {m['aligned_iou']:.2f})"
            if m
            else f"{h} {pic}: no comparison"
        )
        pen.rectangle([0, img.height - 24, img.width, img.height], fill="black")
        pen.text((8, img.height - 20), text, fill="white")
    to.parent.mkdir(parents=True, exist_ok=True)
    img.save(to)
    return True


def founder(args: argparse.Namespace) -> int:
    """A numbered walk for one house, input to output, on real data: the picture at the pin,
    the laser's drafted roof, what the segmenter calls building, the part under the pin
    outlined, the drafted roof's share outside it, and the sentence the engineer reads. With
    ``--planted`` the drafted roof is section 171's strip made on purpose (said on every
    step)."""
    import numpy as np
    from PIL import Image, ImageDraw
    from PIL.Image import Resampling

    from basis.vision.surface_segmenter import LocalMask2Former

    out: Path = args.out
    h, pic = args.house, args.picture
    house = dsc.load_houses()[h]
    assert house.shell is not None
    lon, lat = house.pin
    google = lc._read(out / "google_views.json") if (out / "google_views.json").is_file() else {}
    view = public_view(out, h) if pic == "public" else google_view(out, h, google)
    assert view is not None
    cut = ov.cut_square(view, lon, lat)
    assert not isinstance(cut, str)
    seg = LocalMask2Former()
    mask = ov.roof_mask(seg.segments_sync(cut.image))
    got = ov.outline_at(view, lon, lat, seg)
    roof = house.shell["roof_outline"]
    note = ""
    if args.planted:
        roof = planted_rings(roof, lon, lat)[cs.BREAKS[0]]
        note = " (the strip planted on purpose)"
    shell = {**house.shell, "roof_outline": roof}
    verdict = md.overhead_verdict(shell, got, md.OVERHEAD_RULE)
    to = out / "founder"
    to.mkdir(parents=True, exist_ok=True)
    scale = 900 / max(cut.image.size)

    def base() -> Any:
        return cut.image.convert("RGB").resize(
            (int(cut.image.width * scale), int(cut.image.height * scale)), Resampling.LANCZOS
        )

    def px(ring: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
        res = []
        for p in ring:
            x, y = to_mercator(float(p[0]), float(p[1]))
            res.append(((x - cut.x0) / cut.merc_px * scale, (cut.y0 - y) / cut.merc_py * scale))
        return res

    def save(n: int, name: str, img: Any, caption: str) -> None:
        pen = ImageDraw.Draw(img)
        pen.rectangle([0, img.height - 30, img.width, img.height], fill="black")
        pen.text((10, img.height - 24), f"{n}. {caption}", fill="white")
        img.save(to / f"{h}_{n}_{name}.png")

    def pin(pen: Any) -> None:
        cx, cy = cut.col * scale, cut.row * scale
        pen.ellipse([cx - 7, cy - 7, cx + 7, cy + 7], outline="white", width=3)

    img = base()
    pin(ImageDraw.Draw(img))
    save(
        1,
        "picture",
        img,
        f"The free overhead picture at the address ({view.label}); the circle is the pin",
    )
    img = base()
    pen = ImageDraw.Draw(img)
    pin(pen)
    pen.line([*px(roof), px(roof)[0]], fill="cyan", width=4)
    save(2, "laser_draft", img, f"The roof the laser drafted{note}: the cyan line")
    img = base()
    if mask is not None:
        tint = Image.new("RGB", img.size, (255, 120, 0))
        m = Image.fromarray(np.asarray(mask, dtype=np.uint8) * 140).resize(img.size)
        img.paste(tint, (0, 0), m)
    pin(ImageDraw.Draw(img))
    save(3, "building_pixels", img, "Every pixel the free segmenter calls building (orange)")
    img = base()
    pen = ImageDraw.Draw(img)
    pin(pen)
    if got.get("outline"):
        pen.line([*px(got["outline"]), px(got["outline"])[0]], fill="red", width=4)
    save(4, "roof_at_pin", img, "Only the building under the pin kept, its edge traced (red)")
    img = base()
    pen = ImageDraw.Draw(img)
    pin(pen)
    if got.get("outline"):
        pen.line([*px(got["outline"]), px(got["outline"])[0]], fill="red", width=4)
    pen.line([*px(roof), px(roof)[0]], fill="cyan", width=4)
    got_m = verdict.measures if verdict else None
    share = (
        f"{got_m.draft_outside:.0%} of the draft lies off the picture's roof"
        if got_m
        else "no comparison"
    )
    limit = md.OVERHEAD_RULE.outside_max or 0.0
    save(5, "compared", img, f"Both lines together: {share} (more than {limit:.0%} is marked)")
    img = Image.new("RGB", (900, 260), "white")
    pen = ImageDraw.Draw(img)
    text = verdict.text if verdict else md.overhead_unchecked(got)
    words, line, y = text.split(), "", 20
    for w in words:
        if len(line) + len(w) > 95:
            pen.text((20, y), line, fill="black")
            line, y = "", y + 22
        line = f"{line} {w}".strip()
    pen.text((20, y), line, fill="black")
    save(6, "what_the_engineer_reads", img, "What the engineer reads on the roof row")
    print(text)
    return 0


def pictures(args: argparse.Namespace) -> int:
    out: Path = args.out
    rows = lc._read(out / "score.json")["coverage"] if (out / "score.json").is_file() else {}
    for h in (s.strip() for s in args.houses.split(",") if s.strip()):
        for pic in ("public_any", "google"):
            to = out / "pictures" / f"{h}_{pic}.png"
            print(h, pic, picture(out, h, pic, rows, to, numbers=not args.blind))
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.overhead_check")
    sub = parser.add_subparsers(dest="stage", required=True)
    for name in ("views", "outlines", "score"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True)
        if name == "outlines":
            p.add_argument("--only", choices=("all", "coverage", "fairfax"), default="all")
    p = sub.add_parser("founder")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--house", required=True)
    p.add_argument("--picture", choices=("public", "google"), default="public")
    p.add_argument("--planted", action="store_true")
    p = sub.add_parser("pictures")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--houses", required=True)
    p.add_argument("--blind", action="store_true", help="no numbers on the pictures")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    stages = {
        "views": views,
        "outlines": outlines,
        "score": score,
        "pictures": pictures,
        "founder": founder,
    }
    return stages[args.stage](args)


if __name__ == "__main__":
    raise SystemExit(main())
