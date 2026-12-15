"""``python -m evals.outline_datum``: is the lidar outline's offset from the pictures the datum?

The public lidar (USGS 3DEP) is collected on NAD 83; the tiles :mod:`basis.geo.lidar` reads are
the same points re-projected to Web Mercator, and a re-projection that treats NAD 83 as WGS 84
(the usual "ballpark" step) leaves every point where NAD 83 put it. Google's pictures, the
Solar service's rasters and (to the precision that matters here) a county's web outlines are on
WGS 84, which follows ITRF. One physical point has different numbers in the two frames: about
a metre across the conterminous United States, and the direction changes with longitude.

:func:`basis.geo.datum.nad83_minus_itrf_m` is the published 14-parameter transformation
ITRF2008 -> NAD 83(2011) (Pearson and Snay 2013, the one NGS's HTDP applies), evaluated at a
place and an epoch: the east and north metres by which the NAD 83 numbers of a point exceed its
ITRF numbers. Points plotted with their NAD 83 numbers on a WGS 84 picture sit that far from the
truth, so the correction is the negative (``GEO_LIDAR_DATUM``, EVAL_REPORT 129.1).

The run (free; the cached points and the county outlines only) scores today's outline and the
alpha shape on the Fairfax houses three ways: as placed, moved by the published difference
(no fitting), and moved by the median offset fitted on the other houses (the most a single
shift can give). It writes ``outline_datum.md`` and ``.json`` and an eval-run record.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from basis.geo.datum import EPOCH, nad83_minus_itrf_m
from evals import outline_eval as oe
from evals import record

COMPONENT: Final = "outline_datum"
VERSION: Final = "v1"


def _summary(scores: Sequence[dict[str, float]]) -> dict[str, float]:
    return {
        "n": len(scores),
        "iou_mean": statistics.fmean(s["iou"] for s in scores),
        "iou_median": statistics.median(s["iou"] for s in scores),
        "iou_worst": min(s["iou"] for s in scores),
        "dist_mean_m": statistics.fmean(s["dist_mean_m"] for s in scores),
        "east_median_m": statistics.median(s["centroid_east_m"] for s in scores),
        "north_median_m": statistics.median(s["centroid_north_m"] for s in scores),
    }


def run(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    cases, _ = oe.fairfax_cases(args.fairfax, args.fairfax_truth)
    de, dn = nad83_minus_itrf_m(args.lat, args.lon, args.epoch)
    rows: list[dict[str, Any]] = []
    for cid in ("grid-0.5", "alpha-1.5L"):
        placed = [oe.shape_metrics(c.rings[cid][0], c.truth) for c in cases]
        datum = [oe.shape_metrics(oe.shifted(c.rings[cid][0], -de, -dn), c.truth) for c in cases]
        fitted = []
        for k, c in enumerate(cases):
            others = [p for j, p in enumerate(placed) if j != k]
            fe = statistics.median(p["centroid_east_m"] for p in others)
            fn = statistics.median(p["centroid_north_m"] for p in others)
            fitted.append(oe.shape_metrics(oe.shifted(c.rings[cid][0], -fe, -fn), c.truth))
        for name, scores in (
            ("as placed", placed),
            ("published datum difference", datum),
            ("fitted shift", fitted),
        ):
            row: dict[str, Any] = {"candidate": cid, "placement": name, **_summary(scores)}
            row["iou_vs_placed"] = oe.paired([p["iou"] for p in placed], [s["iou"] for s in scores])
            rows.append(row)
            rec.case(f"{cid}/{name}", "passed", detail={"iou_mean": row["iou_mean"]})
    text = (
        f"# Lidar outline placement and the datum\n\nPublished NAD 83(2011) less ITRF2008 at "
        f"{args.lat:.2f}, {args.lon:.2f}, epoch {args.epoch:.1f}: east {de:+.2f} m, "
        f"north {dn:+.2f} m "
        f"(the outline is moved by the negative). {len(cases)} houses.\n\n"
        "| Outline | Placement | IoU mean / median / worst | Boundary distance mean (m) | "
        "Centre offset E / N median (m) | IoU gain over as placed (95 %) |\n"
        "|---|---|---|---|---|---|\n"
    )
    for r in rows:
        g = r["iou_vs_placed"]
        text += (
            f"| {r['candidate']} | {r['placement']} | {r['iou_mean']:.3f} / "
            f"{r['iou_median']:.3f} / {r['iou_worst']:.3f} | {r['dist_mean_m']:.2f} | "
            f"{r['east_median_m']:+.2f} / "
            f"{r['north_median_m']:+.2f} | {g['mean']:+.3f} (+-{g['ci95']:.3f}) |\n"
        )
    (args.out / "outline_datum.md").write_text(text, encoding="utf-8")
    (args.out / "outline_datum.json").write_text(
        json.dumps({"shift_m": [de, dn], "epoch": args.epoch, "rows": rows}, indent=1) + "\n",
        encoding="utf-8",
    )
    print(text)
    rec.finish({"houses": len(cases), "east_m": de, "north_m": dn})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    here = Path(__file__).parent / "fixtures"
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fairfax", type=Path, default=data / "site_truth/lidar")
    parser.add_argument("--fairfax-truth", type=Path, default=here / "site_truth")
    parser.add_argument("--lat", type=float, default=38.85)
    parser.add_argument("--lon", type=float, default=-77.30)
    parser.add_argument("--epoch", type=float, default=EPOCH)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
