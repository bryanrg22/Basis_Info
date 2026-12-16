"""The demo page's street figure: the picture's crop and the dimensions drawn on it.

    python3 web/site/landing/tools/street_measure.py <close.png> <framing.png>

writes web/assets/street-house.webp (the crop; not in the repository, like the room photos) and
web/site/landing/src/data/street.json (what src/street.js draws).

The house is the Frank Wallace House, 601 West Truman Road, Independence, Missouri: a 1915
bungalow in the Harry S Truman National Historic Site (a public property, not a family's home),
and one of the houses the measurement evaluations already use, because the Historic American
Buildings Survey drew it to scale (backEnd/evals/fixtures/measure_truth/mo1222.json and
measure_facades/mo1222-north.json). So the figure's readings can be checked against printed
dimensions.

The two captures are street-level screenshots of the same panorama (id below), taken the way
basis.capture.street takes one: a headed Chromium, signed out, turned to face the house, the
camera level, 1600 x 1310 CSS px at 2x. <close.png> has a 40 degree vertical field of view (the
brick is large enough to read its courses), <framing.png> 52 degrees (the whole house fits).
Every position in this file is in CSS pixels of the capture it names, read under a 10 px grid.

How the dimensions are made (no dimension is typed in; change a position and they move):

1. Scale, on the close capture. The porch piers are brick, about three courses to 8 in (one
   course 2 2/3 in). The vertical period of the mortar joints is read by autocorrelation in
   three strips on each pier (STRIPS); the median period gives inches per pixel in the plane of
   the porch's front. The camera faces the porch square on (the four piers are the same width
   in the picture to a pixel), so one scale serves the whole front.
2. The framing capture shows the same plane smaller by tan(20 deg) / tan(26 deg), the ratio of
   the two fields of view; its scale is the close one divided by that.
3. Each dimension is the pixels between two points in the porch's front, times the scale.

The check: the survey's plan prints the porch front as four 1'-5 1/2" piers and bays of 7'-3",
5'-7 3/4" and 7'-3" (311.75 in in all). The script prints its readings beside those.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from statistics import median

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
WEB = HERE.parents[2]
PHOTO = WEB / "assets" / "street-house.webp"
DATA = HERE.parent / "src" / "data" / "street.json"

VIEW = (1600, 1310)  # each screenshot, CSS px
CLOSE_FOV_DEG, FRAMING_FOV_DEG = 40.0, 52.0
COURSE_IN = 8 / 3
# close capture: three columns on each pier's brick, between its cap and the rail
STRIPS = [(x, 452, 602) for x in (195, 205, 215, 474, 484, 494, 704, 714, 724, 987, 997, 1007)]
# framing capture: the band the figure shows, and the porch front's points
CROP = (150, 232, 1130, 690)
PIER_EDGES = [(340, 376), (546, 582), (717, 754), (929, 966)]  # each pier's brick, left and right
BEAM_BOTTOM, RAIL_TOP = 493, 617  # the piers' caps meet the beam; the rail's cap
SURVEY_IN = {"front": 311.75, "bay": 87.0, "pier": 17.5}  # the plan's printed strings

ADDRESS = "601 W Truman Rd, Independence, MO 64050"
PANORAMA = {"id": "fUvhOXZciJOhTERy2VJqxQ", "heading_deg": 177.9, "captured": "Sep 2026"}


def course_period(grey: np.ndarray, x: int, top: int, bottom: int, half: int = 14) -> float:
    """The joints' vertical period at column x, in CSS pixels (the capture is 2x)."""
    strip = grey[top * 2 : bottom * 2, x * 2 - half : x * 2 + half].mean(axis=1)
    strip = strip - np.convolve(strip, np.ones(61) / 61, mode="same")
    strip = strip[30:-30]
    ac = np.correlate(strip, strip, mode="full")[len(strip) - 1 :]
    first = 10 + int(np.argmax(ac[10:21]))  # a course is 14 to 15 capture px here
    n = 6  # the sixth repeat, for a sixth of a pixel
    lo, hi = int(n * first - n * 0.9), int(n * first + n * 0.9) + 1
    return (lo + int(np.argmax(ac[lo:hi]))) / n / 2


def feet_inches(inches: float) -> str:
    whole = round(inches)
    return f"{whole // 12}{chr(0x2032)} {whole % 12}{chr(0x2033)}"  # prime and double prime


def load(path: str) -> Image.Image:
    image = Image.open(path).convert("RGB")
    if image.size != (VIEW[0] * 2, VIEW[1] * 2):
        raise SystemExit(
            f"{path}: expected a {VIEW[0] * 2} x {VIEW[1] * 2} capture, got {image.size}"
        )
    return image


def main(close_path: str, framing_path: str) -> None:
    grey = np.asarray(load(close_path).convert("L"), dtype=float)
    periods = [course_period(grey, x, top, bottom) for x, top, bottom in STRIPS]
    close_scale = COURSE_IN / median(periods)  # inches per CSS px, close capture
    ratio = math.tan(math.radians(CLOSE_FOV_DEG / 2)) / math.tan(math.radians(FRAMING_FOV_DEG / 2))
    scale = close_scale / ratio  # inches per CSS px, framing capture

    left, right = PIER_EDGES[0][0], PIER_EDGES[-1][1]
    bay = (PIER_EDGES[2][1], PIER_EDGES[3][0])  # the bay right of the door
    tall = (PIER_EDGES[0][1] + PIER_EDGES[1][0]) / 2  # the bay left of the door, its middle
    front_in, bay_in = (right - left) * scale, (bay[1] - bay[0]) * scale
    height_in = (RAIL_TOP - BEAM_BOTTOM) * scale
    pier_in = median(b - a for a, b in PIER_EDGES) * scale

    x0, y0, x1, y1 = CROP
    cw, ch = x1 - x0, y1 - y0

    def at(x: float, y: float) -> list[float]:
        return [round(x - x0, 1), round(y - y0, 1)]

    below = RAIL_TOP + 44  # the overall dimension stands off below the rail
    lines = [
        {
            "id": "front",
            "name": "Porch front",
            "inches": round(front_in),
            "text": feet_inches(front_in),
            "from": at(left, below),
            "to": at(right, below),
            "reach": [
                [at(left, RAIL_TOP + 10), at(left, below + 8)],
                [at(right, RAIL_TOP + 10), at(right, below + 8)],
            ],
        },
        {
            "id": "bay",
            "name": "Bay width",
            "inches": round(bay_in),
            "text": feet_inches(bay_in),
            "from": at(bay[0], 560),
            "to": at(bay[1], 560),
            "reach": [],
        },
        {
            "id": "height",
            "name": "Bay height",
            "inches": round(height_in),
            "text": feet_inches(height_in),
            "from": at(tall, RAIL_TOP),
            "to": at(tall, BEAM_BOTTOM),
            "reach": [],
        },
    ]
    checks = {
        "front": {
            "picture_in": round(front_in, 1),
            "survey_in": SURVEY_IN["front"],
            "difference": round(front_in / SURVEY_IN["front"] - 1, 4),
        },
        "bay": {
            "picture_in": round(bay_in, 1),
            "survey_in": SURVEY_IN["bay"],
            "difference": round(bay_in / SURVEY_IN["bay"] - 1, 4),
        },
        "pier": {
            "picture_in": round(pier_in, 1),
            "survey_in": SURVEY_IN["pier"],
            "difference": round(pier_in / SURVEY_IN["pier"] - 1, 4),
        },
    }
    worst = max(abs(c["difference"]) for k, c in checks.items() if k != "pier")
    record = {
        "address": ADDRESS,
        "photo": {
            "src": "../../assets/street-house.webp",
            "width": cw,
            "height": ch,
            "source": "Google Street View",
            "captured": PANORAMA["captured"],
            "panorama": PANORAMA["id"],
            "heading_deg": PANORAMA["heading_deg"],
            "vertical_fov_deg": FRAMING_FOV_DEG,
            "crop": list(CROP),
        },
        "scale": {
            "method": "brick coursing on the porch piers, three courses to 8 in",
            "course_in": round(COURSE_IN, 4),
            "periods_px": [round(p, 3) for p in periods],
            "close_in_per_px": round(close_scale, 4),
            "framing_over_close": round(ratio, 4),
            "in_per_px": round(scale, 4),
        },
        "check": {
            "against": "the Historic American Buildings Survey's measured plan of the house (the porch's printed strings)",
            "readings": checks,
            "worst_width_difference": round(worst, 4),
        },
        "lines": lines,
        "note": f"Scale read from the brick coursing. Both widths within {math.ceil(worst * 100)} % of the house{chr(0x2019)}s measured drawings.",
    }
    DATA.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    crop = load(framing_path).crop((x0 * 2, y0 * 2, x1 * 2, y1 * 2))
    crop = crop.resize((1680, round(1680 * ch / cw)), Image.LANCZOS)
    PHOTO.parent.mkdir(parents=True, exist_ok=True)
    crop.save(PHOTO, "WEBP", quality=80, method=6)

    print(
        f"course period, close capture: {min(periods):.3f} to {max(periods):.3f} px, median {median(periods):.3f}; scale {close_scale:.4f} in/px close, {scale:.4f} framing"
    )
    for key, c in checks.items():
        print(
            f"  {key:5} picture {c['picture_in']:6.1f} in   survey {c['survey_in']:6.2f} in   {c['difference']:+.1%}"
        )
    print(
        f"  shown: {', '.join(line['name'] + ' ' + line['text'] for line in lines)} (the bay's height is not printed on the survey's sheets)"
    )
    print(
        f"wrote {DATA.relative_to(WEB.parent)} and {PHOTO.relative_to(WEB.parent)} ({PHOTO.stat().st_size // 1024} KB, {crop.size[0]} x {crop.size[1]})"
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
