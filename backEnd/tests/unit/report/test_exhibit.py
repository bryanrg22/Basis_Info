"""``basis.report.exhibit``: Exhibit A photographs with the objects a report line counts
outlined and numbered, captioned with the lines they support (STUDY_REPORT_SPEC 11.3;
EVAL_REPORT 115: an outlined object the schedule does not count is not marked)."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image

from basis.report.exhibit import (
    LONG_SIDE,
    PALETTE,
    PhotoObjectView,
    caption,
    compose,
    exhibit_photo,
    line_index,
    lines_of,
    supported,
)
from basis.report.model import build_report
from basis.vision.localize import Rle

from .support import export


def jpeg(
    width: int = 400, height: int = 300, color: tuple[int, int, int] = (230, 230, 230)
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "JPEG", quality=95)
    return buffer.getvalue()


def pixels(data: bytes) -> np.ndarray:
    return np.array(Image.open(io.BytesIO(data)).convert("RGB")).astype(int)


def near(rgb: np.ndarray, color: tuple[int, int, int], tolerance: int = 40) -> np.ndarray:
    return (np.abs(rgb - np.array(color)) <= tolerance).all(axis=-1)


def test_a_mask_is_outlined_at_its_edge_not_filled() -> None:
    mask = np.zeros((60, 80), dtype=np.uint8)
    mask[15:45, 20:60] = 1  # a rectangle in the middle of the 80 x 60 mask
    obj = PhotoObjectView("window", (0.25, 0.25, 0.75, 0.75), Rle.encode(mask).model_dump())
    out = pixels(compose(jpeg(), [obj]))
    color = near(out, PALETTE[0])
    # The mask scales to the 400 x 300 photograph: x 100-300, y 75-225.
    assert color[72:79, 130:280].any(axis=0).mean() > 0.9  # the top edge
    assert color[221:228, 130:280].any(axis=0).mean() > 0.9  # the bottom edge
    assert color[110:200, 97:104].any(axis=1).mean() > 0.9  # the left edge
    assert color[110:200, 296:303].any(axis=1).mean() > 0.9  # the right edge
    assert not color[100:200, 130:270].any()  # the inside stays the photograph


def test_without_a_mask_the_box_is_outlined() -> None:
    obj = PhotoObjectView("door", (0.1, 0.2, 0.5, 0.9), None)
    out = pixels(compose(jpeg(), [obj]))
    color = near(out, PALETTE[0])
    left_edge = color[100:250, 38:43]
    assert left_edge.any() and not color[150, 120:180].any()


def test_a_malformed_mask_falls_back_to_the_box() -> None:
    obj = PhotoObjectView("door", (0.1, 0.2, 0.5, 0.9), {"height": 2, "width": 2, "counts": [9]})
    assert near(pixels(compose(jpeg(), [obj])), PALETTE[0]).any()


def test_large_photographs_are_scaled_and_the_bytes_are_stable() -> None:
    big = jpeg(3000, 2000)
    objects = [PhotoObjectView("window", (0.1, 0.1, 0.3, 0.3), None)]
    out = compose(big, objects)
    assert max(Image.open(io.BytesIO(out)).size) == LONG_SIDE
    assert out == compose(big, objects)


def test_captions_name_each_number_and_its_report_lines() -> None:
    report = build_report(export())
    room_of = {"a1": "room-bed", "a3": "room-front", "a4": "room-rear", "a5": "room-side"}
    lines = line_index(report, room_of)
    objects = [
        PhotoObjectView("carpet", (0, 0, 1, 1), None),
        PhotoObjectView("landscaping", (0, 0, 1, 1), None),
        PhotoObjectView("chandelier", (0, 0, 1, 1), None),
    ]
    # The bedroom has a carpet line; it has no landscaping or chandelier line, so those
    # two outlines are not numbered and not named.
    assert caption("IMG_1.jpg (Bedroom)", "room-bed", objects, lines) == (
        "IMG_1.jpg (Bedroom): 1 carpet (line 1)"
    )
    rear = caption("IMG_2.jpg (Rear)", "room-rear", objects[1:2], lines)
    assert rear == "IMG_2.jpg (Rear): 1 landscaping (line 3)"  # the folded site line
    repeated = [PhotoObjectView("carpet", (0, 0, 1, 1), None)] * 3 + objects[1:2] + objects[:1]
    # The landscaping between the carpets is dropped, so the carpets are one run of four.
    assert caption("y", "room-bed", repeated, lines) == "y: 1-4 carpet (line 1)"
    photo = exhibit_photo(7, "IMG_1.jpg", jpeg(), "room-bed", objects[:1], lines)
    assert photo.name == "photo-007.jpg" and photo.caption.endswith("1 carpet (line 1)")


# Every asset of the fixture in a room, as an export has them (a concealed row has none).
ROOMS = {
    "a1": "room-bed",
    "a2": "room-kitchen",
    "a3": "room-front",
    "a4": "room-rear",
    "a5": "room-side",
    "a7": "room-front",
    "a8": "room-bed",
}


def test_a_photograph_with_nothing_the_schedule_counts_has_its_title_alone() -> None:
    lines = line_index(build_report(export()), ROOMS)
    assert caption("x", None, [], lines) == "x"
    # Windows on the neighbour's house, seen from the driveway: outlined by the localizer,
    # and the driveway's photo group has no window line (live run 8, 01_Ingress-Egress).
    neighbours = [PhotoObjectView("window", (0.1, 0.4, 0.15, 0.45), None)] * 9
    assert supported(neighbours, "room-drive", lines) == []
    assert lines_of("window", "room-drive", lines) == []
    assert caption("01_Ingress.JPG (Ingress)", "room-drive", neighbours, lines) == (
        "01_Ingress.JPG (Ingress)"
    )
    # The same outlines on a photograph of the room whose windows the study counts.
    assert caption("04_Front.JPG (Front)", "room-front", neighbours, lines) == (
        "04_Front.JPG (Front): 1-9 window (line 5)"
    )
    # A row the engineer removed has no line: its outlines go with it ("other" never had one).
    other = [PhotoObjectView("other", (0, 0, 1, 1), None)]
    assert caption("y (Bedroom)", "room-bed", other, lines) == "y (Bedroom)"


def test_only_an_object_a_report_line_counts_is_drawn_and_numbered() -> None:
    lines = line_index(build_report(export()), ROOMS)
    blue, red = PALETTE[0], PALETTE[1]
    stray = PhotoObjectView("furniture", (0.05, 0.1, 0.4, 0.8), None)  # no furniture line
    carpet = PhotoObjectView("carpet", (0.55, 0.1, 0.9, 0.8), None)
    photo = exhibit_photo(0, "IMG.jpg (Bedroom)", jpeg(), "room-bed", [stray, carpet], lines)
    rgb = pixels(photo.jpeg)
    h, w = rgb.shape[:2]
    left, right = rgb[:, : w // 2], rgb[:, w // 2 :]
    # The carpet is object 1 (the first colour) although it came second; nothing is drawn
    # where the furniture is, in either colour.
    assert near(right, blue).sum() > 200
    assert near(left, blue).sum() == 0 and near(rgb, red).sum() == 0
    assert photo.caption == "IMG.jpg (Bedroom): 1 carpet (line 1)"
    # The same photograph in a room with no carpet line: the picture is left as it was.
    bare = exhibit_photo(0, "IMG.jpg (Hall)", jpeg(), "room-hall", [stray, carpet], lines)
    assert near(pixels(bare.jpeg), blue).sum() == 0 and bare.caption == "IMG.jpg (Hall)"


def test_a_line_with_no_room_supports_its_category_in_any_photograph() -> None:
    # A line whose asset has no room (the export gives a concealed row none) is the fallback
    # after the room's own line of that category, as the caption has always read it.
    report = build_report(export())
    lines = line_index(report, {**ROOMS, "a7": None})
    window = [PhotoObjectView("window", (0, 0, 1, 1), None)]
    assert lines_of("window", "any-room", lines) == [5]
    assert caption("z", "any-room", window, lines) == "z: 1 window (line 5)"
    assert lines_of("carpet", "any-room", lines) == []  # the carpet line is the bedroom's


# ------------------------------------------------ what a photograph shows and never outlines


def test_a_surface_the_photograph_shows_is_named_with_its_line() -> None:
    lines = line_index(build_report(export()), ROOMS)
    # Nothing outlined: the bedroom photograph still documents the carpet's line.
    assert caption("IMG.jpg (Bedroom)", "room-bed", [], lines, ["carpet"]) == (
        "IMG.jpg (Bedroom): shown: carpet (line 1)"
    )
    # Beside outlines, after the numbers.
    window = [PhotoObjectView("window", (0, 0, 1, 1), None)] * 2
    assert caption("F.jpg (Front)", "room-front", window, lines, ["landscaping"]) == (
        "F.jpg (Front): 1-2 window (line 5); also shown: landscaping (line 3)"
    )


def test_what_is_shown_is_named_once_in_order_and_only_with_a_line_in_its_room() -> None:
    lines = line_index(build_report(export()), ROOMS)
    window = [PhotoObjectView("window", (0, 0, 1, 1), None)]
    shown = ["window", "landscaping", "landscaping", "carpet", "furniture", "other", "roof"]
    # window: already cited by its number; carpet: the bedroom's line, not this room's;
    # furniture, other, roof: no line (a removed row, a thing never priced).
    assert caption("F.jpg (Front)", "room-front", window, lines, shown) == (
        "F.jpg (Front): 1 window (line 5); also shown: landscaping (line 3)"
    )
    # A room none of whose lines the photograph shows: the title alone, as before.
    assert caption("D.jpg (Drive)", "room-drive", [], lines, shown) == "D.jpg (Drive)"
    assert caption("D.jpg (Drive)", "room-drive", [], lines, []) == "D.jpg (Drive)"
    # The same labels in any order give the same caption.
    assert caption("F", "room-front", [], lines, ["landscaping", "window"]) == caption(
        "F", "room-front", [], lines, ["window", "landscaping"]
    )


def test_the_exhibit_photo_carries_what_is_shown_and_draws_nothing_for_it() -> None:
    lines = line_index(build_report(export()), ROOMS)
    photo = exhibit_photo(3, "IMG.jpg (Bedroom)", jpeg(), "room-bed", [], lines, ["carpet"])
    assert photo.caption == "IMG.jpg (Bedroom): shown: carpet (line 1)"
    # Naming a surface draws nothing: the picture is the photograph, re-encoded only.
    bare = exhibit_photo(3, "IMG.jpg (Bedroom)", jpeg(), "room-bed", [], lines)
    assert photo.jpeg == bare.jpeg and bare.caption == "IMG.jpg (Bedroom)"
