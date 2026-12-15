"""``python -m evals.street_coverage``: how often a house has a street-level panorama, how old,
how far and at what angle (EVAL_REPORT 145.1), from :mod:`evals.street_metadata`'s lookups.

The houses are the 199 of EVAL_REPORT 130 (block groups drawn in proportion to population,
the residential building nearest each centre of population in the federal USA Structures
layer), so every share here is a share of people's houses, with a Wilson 95 % interval. Per
house, from the official lookup (``sources`` ``GOOGLE``):

* whether a panorama is within 50 m of the footprint's centre, within 100 m, or none;
* its age: years from its month to the run's month;
* the camera's distance to the nearest point of the footprint, and to its centre;
* the angle between the camera's ray to the footprint's centre and the outward normal of the
  footprint wall that ray meets (0: square on; 90: along the wall);
* whether the panorama is older than the lidar project the shell was drawn from (the picture
  may show a house the lidar does not, or the other way round);
* whether the nearest panorama of any kind (``DEFAULT``) is a visitor's photo sphere (an id the
  official lookup did not return, or a copyright line that is not the service's).

Usage (from ``backEnd/``)::

    uv run python -m evals.street_coverage --metadata "$W/metadata/metadata.jsonl" \\
        --coverage "$LIDAR_RUN/houses" --out "$RUN" --month 2026-12
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from evals import street_pano as sp
from evals.street_measure import centroid, ring_local, seen_wall


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """The Wilson score interval of k successes in n (0 to 1)."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, mid - half), min(1.0, mid + half))


def age_years(image_date: str | None, month: tuple[int, int]) -> float | None:
    if not image_date:
        return None
    try:
        y, m = (int(v) for v in image_date.split("-")[:2])
    except ValueError:
        return None
    return (month[0] - y) + (month[1] - m) / 12.0


def nearest_distance(cam: tuple[float, float], ring: Sequence[tuple[float, float]]) -> float:
    pts = list(ring[:-1]) if ring[0] == ring[-1] else list(ring)
    best = math.inf
    for i, a in enumerate(pts):
        b = pts[(i + 1) % len(pts)]
        ex, ey = b[0] - a[0], b[1] - a[1]
        L = ex * ex + ey * ey
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((cam[0] - a[0]) * ex + (cam[1] - a[1]) * ey) / L))
        px, py = a[0] + t * ex, a[1] + t * ey
        best = min(best, math.hypot(cam[0] - px, cam[1] - py))
    return best


def official(row: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("google_50", "google_100"):
        got = row.get(key) or {}
        if got.get("status") == "OK":
            return {**got, "within": 50 if key == "google_50" else 100}
    return None


def visitors(row: dict[str, Any]) -> bool | None:
    """Whether the nearest panorama of any kind is not the service's own."""
    nearest = row.get("default_50") or row.get("default_100") or {}
    if nearest.get("status") != "OK":
        return None
    copyright_line = str(nearest.get("copyright") or "")
    own = official(row)
    return (
        own is None or nearest.get("pano") != own.get("pano")
    ) and "Google" not in copyright_line


def house_row(row: dict[str, Any], coverage: Path, month: tuple[int, int]) -> dict[str, Any]:
    out: dict[str, Any] = {"id": row["id"]}
    pano = official(row)
    out["within_m"] = None if pano is None else pano["within"]
    out["visitor_nearest"] = visitors(row)
    hj = coverage / row["id"] / "house.json"
    rj = coverage / row["id"] / "result.json"
    if rj.is_file():
        r = json.loads(rj.read_text())
        out["lidar_year"] = r.get("year")
        out["lidar_outcome"] = r.get("outcome")
        out["state"] = r.get("state")
    if pano is None:
        return out
    out["image_date"] = pano.get("imageDate")
    out["age_years"] = age_years(pano.get("imageDate"), month)
    out["width"] = (pano.get("worldSize") or [None])[0]
    if hj.is_file():
        ring_ll = json.loads(hj.read_text())["ring"]
        lat0, lon0 = row["lat"], row["lon"]
        ring = ring_local(ring_ll, lat0, lon0)
        cam = sp.local_m(lat0, lon0, pano["lat"], pano["lng"])
        out["to_centre_m"] = math.hypot(*(a - b for a, b in zip(cam, centroid(ring), strict=True)))
        out["to_footprint_m"] = nearest_distance(cam, ring)
        seen = seen_wall(cam, ring)
        out["obliquity_deg"] = None if seen is None else seen.obliquity_deg
    if out.get("lidar_year") and pano.get("imageDate"):
        out["older_than_lidar"] = int(pano["imageDate"][:4]) < int(out["lidar_year"])
    return out


def rise_row(row: dict[str, Any], coverage: Path) -> dict[str, Any] | None:
    """The lot's rise from the road under the official panorama's camera to the grade in
    front of the wall it sees, from the house's cached lidar ground points (145.2): what a
    street-only method that puts the wall's foot on the road's level gets wrong. None without
    a panorama, points or a footprint."""
    from basis.geo import datum
    from evals.measure_points import load_points
    from evals.street_measure import _box, lidar_ground_at, lidar_ground_by_edge

    own = official(row)
    folder = coverage / row["id"]
    if (
        own is None
        or not (folder / "points.npz").is_file()
        or not (folder / "house.json").is_file()
    ):
        return None
    lat0, lon0 = row["lat"], row["lon"]
    ring = ring_local(json.loads((folder / "house.json").read_text())["ring"], lat0, lon0)
    cam = sp.local_m(lat0, lon0, own["lat"], own["lng"])
    seen = seen_wall(cam, ring)
    if seen is None:
        return None
    points = load_points(folder)
    shift = datum.lidar_shift_m(lat0, lon0)
    under = lidar_ground_at(points, lat0, lon0, cam, shift)
    wall = lidar_ground_by_edge(points, lat0, lon0, seen, shift)
    shell_ground = None
    box = _box(folder)
    if box is not None:
        from basis.geo import shell

        got = shell.derive(points, lon0, lat0, box, shift_m=shift, pieces="one", old_classes="read")
        shell_ground = got.ground_elevation_m
    return {
        "shell_ground_m": shell_ground,
        "wall_below_shell_ground_m": None
        if shell_ground is None or wall is None
        else shell_ground - wall,
        "id": row["id"],
        "camera_ground_m": under,
        "wall_ground_m": wall,
        "rise_m": None if under is None or wall is None else wall - under,
        "distance_m": seen.distance_m,
    }


def summarise_rise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    rises = sorted(abs(r["rise_m"]) for r in rows if r.get("rise_m") is not None)
    out: dict[str, Any] = {
        "houses": len(rows),
        "with_both_grounds": len(rises),
        "no_ground_under_camera": sum(1 for r in rows if r.get("camera_ground_m") is None),
        "no_ground_at_wall": sum(1 for r in rows if r.get("wall_ground_m") is None),
    }
    if rises:
        out["abs_rise_m"] = {
            "p10": rises[int(0.1 * (len(rises) - 1))],
            "median": statistics.median(rises),
            "p90": rises[int(0.9 * (len(rises) - 1))],
            "max": rises[-1],
        }
        for t in (0.25, 0.5, 1.0, 2.0):
            k = sum(1 for v in rises if v > t)
            lo, hi = wilson(k, len(rises))
            out[f"over_{t}_m"] = {"k": k, "n": len(rises), "low": lo, "high": hi}
    # how far the seen wall's own grade is below the shell's ground (the lidar eave's datum)
    below = [
        r["wall_below_shell_ground_m"]
        for r in rows
        if r.get("wall_below_shell_ground_m") is not None
    ]
    if below:
        ordered = sorted(below)
        out["wall_below_shell_ground_m"] = {
            "n": len(ordered),
            "p10": ordered[int(0.1 * (len(ordered) - 1))],
            "median": statistics.median(ordered),
            "p90": ordered[int(0.9 * (len(ordered) - 1))],
        }
        for t in (0.25, 0.5, 1.0):
            k = sum(1 for v in below if abs(v) > t)
            lo, hi = wilson(k, len(below))
            out[f"wall_grade_off_shell_over_{t}_m"] = {
                "k": k,
                "n": len(below),
                "low": lo,
                "high": hi,
            }
    return out


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)

    def share(pred: Any, among: Sequence[dict[str, Any]] | None = None) -> dict[str, Any]:
        pool = rows if among is None else among
        k = sum(1 for r in pool if pred(r))
        lo, hi = wilson(k, len(pool))
        return {
            "k": k,
            "n": len(pool),
            "share": k / len(pool) if pool else None,
            "low": lo,
            "high": hi,
        }

    have = [r for r in rows if r.get("within_m")]
    ages = [r["age_years"] for r in have if r.get("age_years") is not None]
    dist = [r["to_footprint_m"] for r in have if r.get("to_footprint_m") is not None]
    obl = [r["obliquity_deg"] for r in have if r.get("obliquity_deg") is not None]

    def q(v: Sequence[float]) -> dict[str, float] | None:
        if not v:
            return None
        s = sorted(v)
        return {
            "p10": s[int(0.1 * (len(s) - 1))],
            "median": statistics.median(s),
            "p90": s[int(0.9 * (len(s) - 1))],
        }

    return {
        "houses": n,
        "within_50": share(lambda r: r.get("within_m") == 50),
        "within_100": share(lambda r: r.get("within_m") in (50, 100)),
        "none": share(lambda r: not r.get("within_m")),
        "age_years": q(ages),
        "older_than_5": share(lambda r: (r.get("age_years") or 0) > 5, have),
        "older_than_10": share(lambda r: (r.get("age_years") or 0) > 10, have),
        "to_footprint_m": q(dist),
        "farther_than_30": share(lambda r: (r.get("to_footprint_m") or 0) > 30, have),
        "obliquity_deg": q(obl),
        "oblique_over_60": share(lambda r: (r.get("obliquity_deg") or 0) > 60, have),
        "older_than_lidar": share(
            lambda r: r.get("older_than_lidar") is True,
            [r for r in have if "older_than_lidar" in r],
        ),
        "visitor_nearest": share(
            lambda r: r.get("visitor_nearest") is True,
            [r for r in rows if r.get("visitor_nearest") is not None],
        ),
        "low_resolution": share(lambda r: (r.get("width") or 16384) < 13312, have),
        "no_lidar_draft_and_panorama": share(
            lambda r: (
                r.get("lidar_outcome") in ("refused", "no_points", "no_project", "partial")
                and bool(r.get("within_m"))
            ),
            [
                r
                for r in rows
                if r.get("lidar_outcome") in ("refused", "no_points", "no_project", "partial")
            ],
        ),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata", required=True)
    parser.add_argument("--coverage", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--month", default="2026-12")
    parser.add_argument("--prefix", default="h", help="only houses whose id starts with this")
    parser.add_argument("--rise", action="store_true", help="also the lot's rise (lidar points)")
    args = parser.parse_args(argv)
    month = tuple(int(v) for v in args.month.split("-"))
    rows = []
    raw = []
    for line in Path(args.metadata).read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if not r["id"].startswith(args.prefix):
            continue
        raw.append(r)
        rows.append(house_row(r, Path(args.coverage), (month[0], month[1])))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = summarise(rows)
    (out / "coverage_houses.json").write_text(json.dumps(rows, indent=1))
    (out / "coverage_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    if args.rise:
        rises = [x for x in (rise_row(r, Path(args.coverage)) for r in raw) if x is not None]
        (out / "rise_houses.json").write_text(json.dumps(rises, indent=1))
        rise_summary = summarise_rise(rises)
        (out / "rise_summary.json").write_text(json.dumps(rise_summary, indent=1))
        print(json.dumps(rise_summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
