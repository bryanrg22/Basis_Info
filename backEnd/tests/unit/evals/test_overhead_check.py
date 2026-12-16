"""evals.overhead_check (EVAL_REPORT 175): the candidates are the product's rules under plain
unique names and the chosen one is among them; the ground plane round trip is exact; a centred
view and a framed view are placed where the pin is; a house is scored on the product's measures
with the planted mistakes; the table counts a reading once, only on drafted roofs, and counts a
roof with no outline as not compared; the report has a line for each picture."""

from __future__ import annotations

import io
import json
import math
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from basis.domain import measure_drafts as md
from basis.geo import overhead as ov
from evals import combine_sources as cs
from evals import overhead_check as oc

PIN = (-93.6, 41.6)


def test_the_candidates_have_unique_plain_names_and_include_the_chosen_rule() -> None:
    cands = oc.candidates()
    names = [c.name for c in cands]
    assert len(names) == len(set(names))
    assert oc.CHOSEN == md.OVERHEAD_RULE
    assert md.OVERHEAD_RULE in [c.rule for c in cands]
    for c in cands:
        assert "iou" not in c.name.lower() and "sam" not in c.name.lower()


def test_the_ground_plane_round_trip_is_exact() -> None:
    ring = [[PIN[0] + 0.0001 * i, PIN[1] + 0.00007 * (i % 2)] for i in range(5)]
    back = oc.lonlat(oc.local(ring, *PIN), *PIN)
    for a, b in zip(ring, back, strict=True):
        assert a == pytest.approx(b, abs=1e-12)
    # A metre east is a metre on the ground.
    east = oc.lonlat([(1.0, 0.0)], *PIN)
    assert oc.local(east, *PIN)[0] == pytest.approx((1.0, 0.0), abs=1e-9)


def blank(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h)).save(buf, format="PNG")
    return buf.getvalue()


def test_a_centred_view_puts_the_pin_in_the_middle_at_its_pixel_size() -> None:
    view = oc.centred_view(blank(1440, 900), PIN[1], PIN[0], 0.084, 1440, 900, "g")
    cut = ov.cut_square(view, *PIN)
    assert not isinstance(cut, str)
    assert cut.ground_px == pytest.approx(0.084, rel=1e-6)
    assert (cut.col, cut.row) == (
        pytest.approx(cut.image.width / 2, abs=1.0),
        pytest.approx(450, abs=1.0),
    )


def test_a_framed_view_reads_the_stored_frame(tmp_path: Path) -> None:
    (tmp_path / "prepared.jpg").write_bytes(blank(400, 300))
    frame = {"ox": -20.0, "oy": 15.0, "sx": 0.1, "sy": -0.1}
    (tmp_path / "view.json").write_text(
        json.dumps({"frame_prepared": frame, "prepared": [400, 300]})
    )
    view = oc.framed_view(tmp_path, *PIN, "county")
    cut = ov.cut_square(view, *PIN)
    assert not isinstance(cut, str)
    assert cut.ground_px == pytest.approx(0.1, rel=1e-6)
    assert (cut.col, cut.row) == (pytest.approx(200, abs=1.0), pytest.approx(150, abs=1.0))
    k = math.cos(math.radians(PIN[1]))
    assert view.xmax - view.xmin == pytest.approx(40.0 / k)


def square(side: float, east: float = 0.0) -> list[list[float]]:
    pts = [(east, 0.0), (east + side, 0.0), (east + side, side), (east, side)]
    return oc.lonlat(pts, *PIN)


def test_a_house_is_scored_on_the_products_measures_with_the_planted_mistakes() -> None:
    roof = square(12.0)
    got = oc.score_draft(roof, {"code": None, "outline": roof, "picture": "p"})
    assert got is not None and got["draft_outside"] == pytest.approx(0.0, abs=1e-6)
    planted = oc.planted_rings(roof, *PIN)
    assert set(planted) == set(cs.BREAKS)
    strip = oc.score_draft(planted[cs.BREAKS[0]], {"code": None, "outline": roof, "picture": "p"})
    assert strip is not None and strip["draft_outside"] > 0.15
    assert oc.score_draft(roof, None) is None
    assert oc.flags(md.OverheadRule(outside_max=0.1), strip) is True
    assert oc.flags(md.OverheadRule(outside_max=0.1), got) is False
    assert oc.flags(md.OverheadRule(outside_max=0.1), None) is None


def row(measures: dict[str, Any] | None, drafted: bool = True, why: str | None = None) -> dict:
    entry: dict[str, Any] = {"why": why, "seconds": 0.5, "pixel_size_m": 0.15}
    if measures is not None:
        entry["measures"] = {**measures, "measure_seconds": 0.001}
        entry["planted"] = dict.fromkeys(cs.BREAKS, {**measures, "draft_outside": 0.5})
    return {"drafted": drafted, "pictures": {"public": entry}, "shape_173_flags": False}


GOOD = {"iou": 0.9, "aligned_iou": 0.9, "move_m": 0.0, "draft_outside": 0.05}
GOOD |= {"picture_missed": 0.05, "hausdorff_m": 1.0}
BAD = {**GOOD, "draft_outside": 0.4}


def test_the_table_counts_only_drafted_roofs_and_says_what_was_not_compared() -> None:
    rows = {
        "h1": row(BAD),  # wrong, caught
        "h2": row(GOOD),  # wrong, missed
        "h3": row(None, why="the picture is 0.60 m a pixel"),  # wrong, not compared
        "h4": row(GOOD),  # fits
        "h5": row(BAD),  # fits, flagged
        "h6": row(BAD, drafted=False),  # refused by the size check: not counted
        "h7": row(BAD),  # unclear, flagged
    }
    read = {"h1": "wrong", "h2": "wrong", "h3": "wrong", "h4": "fits", "h5": "fits"}
    read |= {"h6": "fits", "h7": "unclear"}
    tab = {e["rule"]: e for e in oc.table(rows, "public", read)}
    e = tab["draft outside the picture's roof <= 20%"]
    assert e["compared"] == 5 and e["not_compared"] == 1
    assert e["wrong_caught[looks 173]"] == ["h1"] and e["wrong_of[looks 173]"] == 3
    assert e["wrong_compared[looks 173]"] == 2
    assert e["fits_flagged"] == ["h5"] and (e["fits_compared"], e["fits_of"]) == (2, 2)
    assert e["unclear_flagged"] == ["h7"]
    # The planted mistakes are made on the good drafts read as fitting and compared.
    assert e["planted_of"] == 2 and e[f"planted[{cs.BREAKS[0]}]"] == 2
    assert oc.not_compared(rows, "public") == {"the picture is coarser than 0.16 m": 1}
    # With section 173's rule a flag from either counts.
    rows["h4"]["shape_173_flags"] = True
    both = {x["rule"]: x for x in oc.table(rows, "public", read, with_173=True)}
    assert both["draft outside the picture's roof <= 20%"]["fits_flagged"] == ["h4", "h5"]


def test_the_report_has_a_table_per_picture() -> None:
    rows = {"h1": row(BAD), "h4": row(GOOD)}
    read = {"h1": "wrong", "h4": "fits"}
    doc = {
        "tables": {"public": oc.table(rows, "public", read)},
        "seconds": {"public": oc.seconds(rows, "public")},
        "not_compared": {"public": oc.not_compared(rows, "public")},
        "product": {
            "rows_drafted": 6,
            "flag": [{"house": "h1", "rows": ["roof"]}],
            "refuse": [],
            "same_quantities": True,
            "unchecked": [],
        },
    }
    text = oc.markdown(doc)
    assert "## public view, 0.16 m or finer (the product)" in text
    assert "flag marks 1 rows on 1 houses (h1)" in text
    assert doc["seconds"]["public"]["outline_median_s"] == 0.5
