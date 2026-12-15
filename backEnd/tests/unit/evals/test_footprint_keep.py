"""The footprint-keep harness (:mod:`evals.footprint_keep`, EVAL_REPORT 154): every way of
keeping a roof to the footprint on record, scored on stored houses, and the rule the product
applies. Synthetic clouds only; no network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from basis.domain import measure_drafts as md
from basis.geo import shell, structures
from evals import footprint_keep as fk
from evals import lidar_setups as ls

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import points as as_points
from ..geo.test_shell_keep import WALLS, alone, joined, ring
from ..geo.test_shell_keep import on_record as footprint
from .test_lidar_coverage import box_lonlat, cached_house

PIN = (LON, LAT)
RULE = f"over {shell.KEEP_OVER:g} times: {fk.BUILT}"


def on_record() -> dict[str, Any]:
    return {"source": structures.SOURCE, "name": structures.NAME, **footprint()}


def reads(cols: Any, record: Any) -> dict[str, Any]:
    return fk.read_house(as_points(cols), LON, LAT, box_m(40), record)


# ------------------------------------------------------------------ the candidates


def test_the_built_rule_is_among_the_candidates_and_names_the_products_values() -> None:
    assert fk.BUILT == fk.candidate_name(shell.KEEP_MARGIN_M, shell.KEEP_ALIGN)
    assert (
        fk.BUILT == "margin 2 m, moved by clear" and fk.candidate_name(2.0, "off") == "margin 2 m"
    )
    assert fk.candidate_name(1.0, "edges") == "margin 1 m, moved by edges"
    assert shell.KEEP_MARGIN_M in fk.MARGINS_M and shell.KEEP_OVER in fk.OVERS
    assert shell.KEEP_ALIGN in fk.ALIGNS and len(fk.CANDIDATES) == 12
    names = [name for name, _, _ in fk.rules()]
    assert RULE in names and f"always: {fk.BUILT}" in names
    assert len(names) == len(set(names)) == 12 * (1 + len(fk.OVERS))
    # The bands are the size check's own range.
    assert fk.AGREES == (float(md.SIZE_AGREES[0]), float(md.SIZE_AGREES[1]))
    # And the houses are read with the product's shell settings.
    assert fk.PRODUCT == dict(ls.SETUPS["wall planes"].derive)


def test_a_house_is_read_today_and_under_every_candidate() -> None:
    got = reads(joined(), on_record())
    assert list(got) == [fk.TODAY, *(fk.candidate_name(m, a) for m, a in fk.CANDIDATES)]
    today, kept = got[fk.TODAY], got[fk.BUILT]
    assert today["found"] and not today["kept"] and kept["found"] and kept["kept"]
    assert today["ring_m2"] == pytest.approx(2 * 187.0, rel=0.03)
    assert kept["ring_m2"] == pytest.approx(187.0 + 1.5 * 11.0, rel=0.05)
    assert kept["moved_m"] == [0.0, 0.0] and kept["seconds"] >= 0
    assert got["margin 1 m"]["ring_m2"] < kept["ring_m2"] < got["margin 3 m"]["ring_m2"]


@pytest.mark.parametrize("record", [None, {}, {"code": "x"}, {"outline": [], "area_m2": 160.0}])
def test_with_no_usable_footprint_only_today_is_read(record: Any) -> None:
    assert list(reads(joined(), record)) == [fk.TODAY]


# ------------------------------------------------------------------ the rule


def described(kept: shell.Kept) -> dict[str, Any]:
    return fk.describe(kept.shell)


def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return {k: v for k, v in a.items() if k != "seconds"} == b


@pytest.mark.parametrize(
    ("cols", "pick", "why"),
    [(joined, fk.BUILT, "larger"), (alone, fk.TODAY, None)],
)
def test_the_harness_chooses_as_the_product_does(cols: Any, pick: str, why: str | None) -> None:
    got = reads(cols(), on_record())
    assert fk.choose(got, 160.0, candidate=fk.BUILT, over=shell.KEEP_OVER) == (pick, why)
    product = shell.derive_kept(as_points(cols()), LON, LAT, box_m(40), on_record(), **fk.PRODUCT)
    assert same(got[pick], described(product))
    assert (product.note is not None) is (why is not None)


def test_always_and_every_line_choose_as_the_product_does() -> None:
    got = reads(joined(), on_record())  # the two roofs' outline is 2.34 times the footprint
    for over, again in ((1.25, True), (2.0, True), (2.3, True), (2.4, False), (3.0, False)):
        pick, why = fk.choose(got, 160.0, candidate=fk.BUILT, over=over)
        product = shell.derive_kept(
            as_points(joined()), LON, LAT, box_m(40), on_record(), over=over, **fk.PRODUCT
        )
        assert (why == "larger") is again is (product.note is not None)
        assert same(got[pick], described(product))
    fits = reads(alone(), on_record())
    assert fk.choose(fits, 160.0, candidate=fk.BUILT, over=None) == (fk.BUILT, "always")
    product = shell.derive_kept(
        as_points(alone()), LON, LAT, box_m(40), on_record(), when="always", **fk.PRODUCT
    )
    assert same(fits[fk.BUILT], described(product))
    for name, (margin, align) in zip(list(got)[1:], fk.CANDIDATES, strict=True):
        product = shell.derive_kept(
            as_points(joined()),
            LON,
            LAT,
            box_m(40),
            on_record(),
            margin_m=margin,
            align=align,
            **fk.PRODUCT,
        )
        assert same(got[name], described(product)), name


def test_a_second_read_that_finds_nothing_or_no_footprint_area_leaves_today() -> None:
    got = reads(joined(), on_record())
    assert fk.choose(got, None, candidate=fk.BUILT, over=1.5) == (fk.TODAY, None)
    assert fk.choose(got, 0.0, candidate=fk.BUILT, over=1.5) == (fk.TODAY, None)
    assert fk.choose({fk.TODAY: got[fk.TODAY]}, 160.0, candidate=fk.BUILT, over=1.5) == (
        fk.TODAY,
        None,
    )
    lost = {**got, fk.BUILT: {**got[fk.BUILT], "found": False}}
    assert fk.choose(lost, 160.0, candidate=fk.BUILT, over=None) == (fk.TODAY, None)
    unkept = {**got, fk.BUILT: {**got[fk.BUILT], "kept": False}}
    assert fk.choose(unkept, 160.0, candidate=fk.BUILT, over=1.5) == (fk.TODAY, None)


def test_the_ratio_and_its_band() -> None:
    assert fk.ratio({"ring_m2": 300.0, "roof_plan_m2": 280.0}, 150.0) == 2.0
    assert fk.ratio({"ring_m2": None, "roof_plan_m2": 280.0}, 140.0) == 2.0
    assert fk.ratio({}, 140.0) is None and fk.ratio({"ring_m2": 300.0}, None) is None
    assert [fk.band(r) for r in (None, 0.49, 0.5, 1.0, 2.0, 2.01)] == [
        "no roof",
        "under half",
        "inside",
        "inside",
        "inside",
        "over twice",
    ]


# ------------------------------------------------------------------ the truths


def test_the_true_offset_is_the_move_that_lays_the_footprint_on_the_truth() -> None:
    truth = [(-8.0, -5.0), (8.0, -5.0), (8.0, 5.0), (-8.0, 5.0)]
    drawn = [(x + 2.0, y - 1.0) for x, y in truth]  # 2 m east and 1 m south of where it is
    (east, north), (before, after) = fk.true_offset(drawn, truth)
    assert (east, north) == (-2.0, 1.0) and after == pytest.approx(1.0) and before < 0.75
    (east, north), (before, after) = fk.true_offset(truth, truth)
    assert (east, north) == (0.0, 0.0) and before == after == pytest.approx(1.0)
    # A footprint smaller than the truth, centred in it: every move inside is as good, so none.
    small = [(-6.0, -4.0), (6.0, -4.0), (6.0, 4.0), (-6.0, 4.0)]
    assert fk.true_offset(small, truth)[0] == (0.0, 0.0)


def test_a_read_against_the_county_outline_and_against_the_drawings() -> None:
    truth = [(-8.5, -5.5), (8.5, -5.5), (8.5, 5.5), (-8.5, 5.5)]
    got = reads(joined(), on_record())
    today, kept = fk.against_truth(got[fk.TODAY], truth), fk.against_truth(got[fk.BUILT], truth)
    assert today is not None and kept is not None
    assert today["area_pct"] == pytest.approx(100.0, abs=4.0) and today["iou"] < 0.55
    assert kept["area_pct"] == pytest.approx(8.8, abs=4.0) and kept["iou"] > 0.85
    assert fk.against_truth({"ring": []}, truth) is None
    assert fk.against_truth(got[fk.TODAY], []) is None
    drawn = fk.against_drawings(
        {"perimeter_m": 52.0, "ring_m2": 187.0, "gutter_m": None},
        {"perimeter_ft": 52.0 * 3.28084, "roof_plan_sf": 2 * 187.0 * 10.7639, "gutter_ft": 60.0},
    )
    assert drawn == {"perimeter_m": 0.0, "roof_plan_drawn_m2": -50.0}


# ------------------------------------------------------------------ the tables


def house(today: dict[str, Any], kept: dict[str, Any] | None, area: float | None) -> dict[str, Any]:
    out: dict[str, Any] = {"footprint_m2": area, "reads": {fk.TODAY: today}}
    if kept is not None:
        out["reads"][fk.BUILT] = kept
    return out


def read(m2: float, **more: Any) -> dict[str, Any]:
    return {"found": True, "kept": True, "ring_m2": m2, "moved_m": [0.0, 0.0], "code": None, **more}


def rule(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    (row,) = [r for r in rows if r["rule"] == name]
    return row


def test_the_coverage_table_counts_what_a_rule_rereads_and_where_the_roofs_end() -> None:
    houses = {
        "fits": house(read(110.0), read(105.0), 100.0),
        "joined": house(read(230.0), read(112.0), 100.0),
        "a little large": house(read(160.0), read(120.0), 100.0),
        "no footprint": house(read(230.0), None, None),
        "nothing kept": house(read(260.0), {**read(0.0), "found": False}, 100.0),
        "not found": house({**read(0.0), "found": False, "ring_m2": None}, None, 100.0),
    }
    readings = {"joined": "wrong", "a little large": "fits"}
    table = fk.coverage_table(houses, readings)
    today = rule(table, fk.TODAY)
    assert today["reread"] == 0 and today["after"] == {
        "inside": 2,
        "over twice": 2,
        "no footprint": 1,
    }
    built = rule(table, RULE)
    assert built["houses"] == ["joined", "a little large"] and built["why"] == {"larger": 2}
    assert built["replaced"] == {"wrong": 1, "fits": 1}
    assert built["after"] == {"inside": 3, "over twice": 1, "no footprint": 1}
    assert rule(table, f"over 2 times: {fk.BUILT}")["houses"] == ["joined"]
    always = rule(table, f"always: {fk.BUILT}")
    assert always["houses"] == ["fits", "joined", "a little large"]
    assert always["replaced"] == {"unread": 1, "wrong": 1, "fits": 1}
    # House by house, what the built rule replaces.
    assert fk.changes(houses, readings) == [
        {
            "house": "joined",
            "why": "larger",
            "read_before": "wrong",
            "ratio_before": 2.3,
            "ratio_after": 1.12,
            "code_before": None,
            "code_after": None,
            "moved_m": [0.0, 0.0],
        },
        {
            "house": "a little large",
            "why": "larger",
            "read_before": "fits",
            "ratio_before": 1.6,
            "ratio_after": 1.2,
            "code_before": None,
            "code_after": None,
            "moved_m": [0.0, 0.0],
        },
    ]


def scored(iou: float, area: float) -> dict[str, float]:
    return {"iou": iou, "area_pct": area, "perimeter_pct": area / 2, "dist_mean_m": 1.0}


def test_the_truth_table_scores_a_rule_on_the_houses_it_changes_and_the_rest() -> None:
    houses = {
        "a": house(
            read(230.0, truth=scored(0.5, 100.0)), read(112.0, truth=scored(0.9, 5.0)), 100.0
        ),
        "b": house(
            read(110.0, truth=scored(0.9, 8.0)), read(90.0, truth=scored(0.8, -12.0)), 100.0
        ),
    }
    table = fk.truth_table(houses)
    today, built = rule(table, fk.TODAY), rule(table, RULE)
    assert (today["iou"], today["area_abs_pct"], today["changed"]) == (0.7, 54.0, 0)
    assert (built["changed"], built["nearer"], built["farther"]) == (1, 1, 0)
    assert (built["iou"], built["area_abs_pct"], built["worst_area_pct"]) == (0.9, 6.5, 8.0)
    always = rule(table, f"always: {fk.BUILT}")
    assert (always["changed"], always["nearer"], always["farther"]) == (2, 1, 1)
    assert always["area_abs_pct"] == 8.5 and always["area_pct"] == -3.5


def test_the_drawings_table_is_the_mean_error_a_quantity() -> None:
    houses = {
        "a": house(
            read(230.0, drawings={"perimeter_m": 20.0}),
            read(112.0, drawings={"perimeter_m": -4.0}),
            100.0,
        ),
        "b": house(
            read(110.0, drawings={"perimeter_m": 6.0}),
            read(90.0, drawings={"perimeter_m": -10.0}),
            100.0,
        ),
    }
    table = fk.drawings_table(houses)
    assert rule(table, fk.TODAY)["perimeter_m"] == 13.0
    built = rule(table, RULE)
    assert (built["changed"], built["perimeter_m"], built["perimeter_m_n"]) == (1, 5.0, 2)
    assert rule(table, f"always: {fk.BUILT}")["perimeter_m"] == 7.0


# ------------------------------------------------------------------ a run


def run_folder(tmp_path: Path) -> tuple[Path, Path, Path]:
    source, out = tmp_path / "run", tmp_path / "keep"
    cached_house(source, "h000", alone())
    cached_house(source, "h001", joined())
    cached_house(source, "h002", joined())
    record = {**on_record(), "outline": [list(p) for p in ring(*WALLS)]}
    on_file = tmp_path / "structures.json"
    on_file.write_text(json.dumps({"houses": {"h000": record, "h001": record, "h002": None}}))
    return source, out, on_file


def test_a_run_sweeps_reports_and_draws_a_coverage_runs_houses(tmp_path: Path) -> None:
    source, out, on_file = run_folder(tmp_path)
    readings = tmp_path / "readings.json"
    readings.write_text(json.dumps({"houses": {"h001": {"reading": "wrong", "why": "two roofs"}}}))
    base = ["--out", str(out), "--from", str(source), "--structures", str(on_file)]
    assert fk.main(["sweep", *base, "--sets", "coverage"]) == 0
    swept = fk.load_sweep(out, "coverage")
    assert sorted(swept) == ["h000", "h001", "h002"]
    assert len(swept["h001"]["reads"]) == 13 and list(swept["h002"]["reads"]) == [fk.TODAY]
    assert swept["h001"]["footprint_m2"] == 160.0 and len(swept["h001"]["footprint_ring"]) == 4
    # A house already swept is not read again.
    before = (out / "sweep" / "coverage" / "h001.json").stat().st_mtime_ns
    assert fk.main(["sweep", *base, "--sets", "coverage"]) == 0
    assert (out / "sweep" / "coverage" / "h001.json").stat().st_mtime_ns == before

    assert fk.main(["report", *base, "--readings", str(readings)]) == 0
    doc = json.loads((out / "footprint_keep.json").read_text())
    assert doc["houses"] == {"fairfax": 0, "habs": 0, "coverage": 3}
    assert doc["built"] == {"candidate": fk.BUILT, "over": shell.KEEP_OVER}
    built = rule(doc["coverage"], RULE)
    assert built["houses"] == ["h001"] and built["replaced"] == {"wrong": 1}
    assert built["after"] == {"inside": 2, "no footprint": 1}
    assert rule(doc["coverage"], fk.TODAY)["after"] == {
        "inside": 1,
        "over twice": 1,
        "no footprint": 1,
    }
    (change,) = doc["changes"]
    assert change["house"] == "h001" and change["ratio_before"] > 2.2 > 1.3 > change["ratio_after"]
    text = (out / "footprint_keep.md").read_text()
    assert RULE in text and "h001" in text and (out / "manifest.json").is_file()

    assert fk.main(["pictures", *base, "--houses", "h001,h002,h404"]) == 0
    assert sorted(p.name for p in (out / "pictures").iterdir()) == ["h001.png", "h002.png"]
    from PIL import Image

    with Image.open(out / "pictures" / "h001.png") as image:
        assert image.mode == "RGB" and max(image.size) <= fk.PICTURE_PX + 1
        colours = {c for _, c in image.getcolors(1 << 24) or []}
    assert {(255, 0, 255), (0, 255, 255), (255, 255, 0)} <= colours  # today, kept, footprint


def test_the_product_stage_drafts_the_joined_house_only_with_the_rule(tmp_path: Path) -> None:
    source, out, on_file = run_folder(tmp_path)
    base = ["--out", str(out), "--from", str(source), "--structures", str(on_file)]
    assert fk.main(["product", *base, "--part", "2/3"]) == 0  # the second of three houses
    assert [p.name for p in (out / "product").iterdir()] == ["h001.json"]
    rows = json.loads((out / "product" / "h001.json").read_text())
    assert list(rows) == ["size check only", "kept to the footprint"]
    before, after = rows["size check only"], rows["kept to the footprint"]
    assert before["outcome"] == "refused" and before["size_ratio"] > 2
    assert "kept_to_footprint" not in before
    assert after["outcome"] == "drafted" and after["labels"] == ["siding", "roof", "gutter"]
    assert after["kept_to_footprint"]["why"] == "larger" and after["size_ratio"] < 1.4
    assert after["wall_height"]["reads"] == 9 and before["wall_height"]["reads"] == 9


def test_the_setups_harness_keeps_nothing_unless_a_setup_says_so() -> None:
    assert all(s.keep == "off" for s in ls.SETUPS.values())
    kept, plain = fk.product_setups()[1], fk.product_setups()[0]
    assert (plain.keep, kept.keep) == ("off", "larger") and plain.derive == kept.derive
    assert plain == ls.SETUPS["wall planes"].__class__(
        **{**vars_of(ls.SETUPS["wall planes"]), "name": "size check only"}
    )
    rows = ls.score(as_points(alone()), PIN, box_lonlat(), [plain, kept], structure=on_record())
    assert rows["size check only"] == rows["kept to the footprint"]  # a roof that fits


def vars_of(setup: ls.Setup) -> dict[str, Any]:
    from dataclasses import fields

    return {f.name: getattr(setup, f.name) for f in fields(setup)}
