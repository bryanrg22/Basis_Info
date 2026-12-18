"""The street view reader (EVAL_REPORT 184): the gridded pictures, the two passes, the label
file the ``score`` stage reads, the money under the cap, and the words of the labeller's
labels turned into classes. Scripted models only: nothing here calls a provider."""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image

from basis.llm.call import CallContext
from basis.llm.provider import Budget, BudgetExceededError, ScriptedProvider, ScriptedTurn, Usage
from evals import record
from evals import street_measure as sm
from evals import street_read as sr
from evals.measure_vlm import ModelSetup
from tests.unit.evals import test_street_measure as tsm

SETUP = ModelSetup("sol", "gpt-6.1-sol", "low", 6000, "test")
W, H = 1600, 1200


def _png(tmp_path: Path, name: str = "view0.png") -> Path:
    path = tmp_path / name
    Image.new("RGB", (W, H), (120, 120, 120)).save(path)
    return path


def _ctx(tmp_path: Path, remaining: float = 10.0) -> tuple[CallContext, record.FileLedgerRecorder]:
    recorder = record.FileLedgerRecorder(tmp_path)
    ctx = CallContext(
        study_id=uuid.uuid4(),
        run_id=None,
        activity="test",
        budget=Budget(remaining_usd=remaining),
        recorder=recorder,
    )
    return ctx, recorder


def _read(
    eave: list[tuple[float, float]],
    foot: list[tuple[float, float]],
    *,
    readable: bool = True,
    porch: bool = False,
    wing: bool = False,
) -> sr.ReadAnswer:
    return sr.ReadAnswer(
        house_readable=readable,
        refusal=None if readable else "the house is blurred",
        visible="a house" if readable else "a blur",
        eave_points=[sr.Pt(x=x, y=y) for x, y in eave],
        foot_points=[sr.Pt(x=x, y=y) for x, y in foot],
        foot_is_porch_front=porch,
        seen_wall_is_a_lower_wing=wing,
        storeys=1,
        windows=3,
        doors=1,
        garage_doors=0,
        wall_material="brick",
        roof_material="asphalt_shingle",
        site_items=["driveway", "fence"],
        notes="",
    )


def _usage() -> Usage:
    return Usage(input_tokens=2000, output_tokens=400)


# ------------------------------------------------------------------ the pictures


def test_the_grid_numbers_are_the_views_own_pixels_at_any_zoom() -> None:
    img = Image.new("RGB", (W, H), (0, 0, 0))
    img.putpixel((1234, 777), (255, 255, 255))
    for box in ((0, 0, W, H), (1000, 600, 1480, 960)):
        jpeg, size = sr.grid_image(img, box, major=100, minor=50)
        out = np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), dtype=float)
        k = size[0] / (box[2] - box[0])
        # a major line stands where the view's x = 1300 falls in the sent picture
        col = round((1300 - box[0]) * k)
        assert out[size[1] // 2, col] > 40, box
        assert size == sr.sent_size(box)
    assert sr.sent_size((0, 0, W, H)) == (sr.SENT_W, sr.SENT_H)
    assert sr.sent_size((1000, 600, 1480, 960)) == (1200, 900)


def test_the_refine_crop_holds_every_point_at_four_to_three_inside_the_view() -> None:
    pts = [(1100.0, 731.0), (1500.0, 726.0), (1150.0, 988.0)]
    box = sr.refine_box(pts, W, H)
    assert box[0] <= 1100 - sr.REFINE_PAD_PX and box[2] >= 1500 + sr.REFINE_PAD_PX
    assert box[1] <= 726 - sr.REFINE_PAD_PX and box[3] >= 988 + sr.REFINE_PAD_PX
    assert (box[2] - box[0]) / (box[3] - box[1]) == pytest.approx(4 / 3, rel=0.01)
    assert 0 <= box[0] and box[2] <= W and 0 <= box[1] and box[3] <= H
    # one point: the minimum size; at a corner: moved inside
    small = sr.refine_box([(5.0, 5.0)], W, H)
    assert small[:2] == (0, 0) and small[2] - small[0] >= sr.REFINE_MIN_W
    # wider than the view: the view
    assert sr.refine_box([(0.0, 600.0), (1600.0, 600.0)], W, H) == (0, 0, W, H)
    with pytest.raises(ValueError):
        sr.refine_box([], W, H)


def test_points_outside_the_view_are_dropped_and_counted() -> None:
    kept, dropped = sr.inside_view([sr.Pt(x=10, y=10), sr.Pt(x=-1, y=5), sr.Pt(x=5, y=1201)], W, H)
    assert kept == [(10, 10)] and dropped == 2


def test_pass_two_moves_drops_or_keeps_each_ring_for_its_reason() -> None:
    box = (1000, 600, 1480, 960)
    eave = [(1100.0, 700.0), (1200.0, 700.0), (1300.0, 700.0), (1400.0, 700.0)]
    foot = [(1100.0, 900.0), (1200.0, 900.0)]
    answer = sr.RefineAnswer(
        points=[
            sr.Refined(id="e1", x=1101, y=705, visible=True),  # moved (case of the id ignored)
            sr.Refined(id="E2", x=1200, y=700, visible=False),  # hidden: dropped
            sr.Refined(id="E3", x=1300, y=500, visible=True),  # outside the crop: kept
            sr.Refined(id="F1", x=1100, y=902, visible=True),
            sr.Refined(id="F2", x=1200, y=900, visible=False),  # a hidden foot is not guessed
        ],
        notes="",
    )
    got_eave, got_foot, notes = sr.apply_refine(eave, foot, answer, box)
    assert got_eave == [(1101, 705), (1300.0, 700.0), (1400.0, 700.0)]
    assert got_foot == [(1100, 902)]
    assert any("E2 not visible" in n for n in notes)
    assert any("E3 moved outside" in n for n in notes)
    assert any("E4 not answered" in n for n in notes)
    assert any("F2 not visible" in n for n in notes)


# ------------------------------------------------------------------ the two passes


def _synthetic(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any], Path]:
    case = tsm._case()
    labels = tsm._labels()
    return case, labels, _png(tmp_path)


def test_the_read_labels_score_as_the_labellers_do_and_pass_two_corrects_pass_one(
    tmp_path: Path,
) -> None:
    case, truth, png = _synthetic(tmp_path)
    eave = [tuple(p) for p in truth["eave0"]]
    foot = [tuple(p) for p in truth["base0"]]
    off = 6.0  # pass 1 places every point 6 px low; pass 2 puts it back
    provider = ScriptedProvider(
        [
            ScriptedTurn(
                parsed=_read([(x, y + off) for x, y in eave], [(x, y + off) for x, y in foot]),
                usage=_usage(),
            ),
            ScriptedTurn(
                parsed=sr.RefineAnswer(
                    points=[
                        *(
                            sr.Refined(id=f"E{i}", x=x, y=y, visible=True)
                            for i, (x, y) in enumerate(eave, 1)
                        ),
                        *(
                            sr.Refined(id=f"F{i}", x=x, y=y, visible=True)
                            for i, (x, y) in enumerate(foot, 1)
                        ),
                    ],
                    notes="",
                ),
                usage=_usage(),
            ),
        ],
        model="gpt-6.1-sol",
    )
    ctx, recorder = _ctx(tmp_path)
    read = asyncio.run(sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1))
    assert provider.remaining_turns == 0
    assert read.readable and read.failed is None
    assert np.allclose(read.eave, eave) and np.allclose(read.foot, foot)
    assert read.eave_pass1[0][1] == pytest.approx(eave[0][1] + off)
    # every call on the ledger with its prompt version, tokens and cost
    rows = record.read_ledger(tmp_path)
    assert [r["prompt_version"] for r in rows] == ["street_view_read/v1", "street_view_refine/v1"]
    assert all(r["input_tokens"] == 2000 and r["output_tokens"] == 400 for r in rows)
    assert all(float(r["cost_usd"]) > 0 for r in rows)
    assert sum(c.cost_usd for c in read.calls) == pytest.approx(
        sum(float(r["cost_usd"]) for r in rows)
    )
    # the pass-2 picture is the crop of the pass-1 points, the rings named in the message
    second = provider.requests[1]
    assert "E1 at (" in second.messages[0].content and "F2 at (" in second.messages[0].content
    assert second.response_model is sr.RefineAnswer
    # the label file, scored by the same stage as the labeller's
    labels = sr.to_labels(SETUP, 1, [read])
    assert labels["by"] == "gpt-6.1-sol"
    got = sm.score_house(case, labels, None)
    assert got["methods"]["roof / lidar"] == pytest.approx(tsm.EAVE_H, abs=0.02)
    assert got["methods"]["footprint / foot"] == pytest.approx(tsm.EAVE_H, abs=0.02)
    # pass 1 alone would be off: the refinement is what the score sees
    pass1 = {**labels, "eave0": labels["eave0_pass1"], "base0": labels["base0_pass1"]}
    assert abs(sm.score_house(case, pass1, None)["methods"]["roof / lidar"] - tsm.EAVE_H) > 0.02


def test_a_refusal_takes_one_call_and_scores_as_a_refusal(tmp_path: Path) -> None:
    case, _, png = _synthetic(tmp_path)
    provider = ScriptedProvider(
        [ScriptedTurn(parsed=_read([], [], readable=False), usage=_usage())]
    )
    ctx, recorder = _ctx(tmp_path)
    read = asyncio.run(sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1))
    assert len(provider.requests) == 1 and not read.readable
    labels = sr.to_labels(SETUP, 1, [read])
    assert labels["eave0"] == [] and labels["refused_by_model"]
    assert sm.score_house(case, labels, None)["refused"] == "refused: the house is blurred"


def test_points_given_with_a_refusal_are_not_used(tmp_path: Path) -> None:
    _, _, png = _synthetic(tmp_path)
    provider = ScriptedProvider(
        [ScriptedTurn(parsed=_read([(800, 600)], [], readable=False), usage=_usage())]
    )
    ctx, recorder = _ctx(tmp_path)
    read = asyncio.run(sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1))
    assert read.eave == [] and sr.view_labels(read)["eave0"] == []


def test_no_usable_answer_is_a_failure_not_a_refusal(tmp_path: Path) -> None:
    _, _, png = _synthetic(tmp_path)
    provider = ScriptedProvider([ScriptedTurn(parsed=None, usage=_usage())] * 2)
    ctx, recorder = _ctx(tmp_path)
    read = asyncio.run(sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1))
    assert read.failed and len(provider.requests) == 2  # two attempts, no pass 2
    labels = sr.view_labels(read)
    assert labels["read_failed"] and labels["eave0"] == []
    assert len(record.read_ledger(tmp_path)) == 2  # both attempts paid and recorded


def test_every_eave_point_hidden_on_the_crop_is_a_refusal(tmp_path: Path) -> None:
    _, _, png = _synthetic(tmp_path)
    provider = ScriptedProvider(
        [
            ScriptedTurn(parsed=_read([(700, 600), (900, 600)], []), usage=_usage()),
            ScriptedTurn(
                parsed=sr.RefineAnswer(
                    points=[
                        sr.Refined(id="E1", x=700, y=600, visible=False),
                        sr.Refined(id="E2", x=900, y=600, visible=False),
                    ],
                    notes="",
                ),
                usage=_usage(),
            ),
        ]
    )
    ctx, recorder = _ctx(tmp_path)
    read = asyncio.run(sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1))
    labels = sr.view_labels(read)
    assert labels["eave0"] == [] and "dropped on the zoomed crop" in labels["visible"]


def test_a_porch_front_foot_and_a_lower_wing_carry_the_labellers_keys(tmp_path: Path) -> None:
    _, _, png = _synthetic(tmp_path)
    provider = ScriptedProvider(
        [ScriptedTurn(parsed=_read([(700, 600)], [(700, 800)], porch=True, wing=True))]
    )
    ctx, recorder = _ctx(tmp_path)
    read = asyncio.run(
        sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1, refine=False)
    )
    labels = sr.view_labels(read)
    assert labels["base0_at"] == "roof" and labels["seen_wall_is_a_lower_wing"] is True
    assert labels["openings_front"] == {"windows": 3, "doors": 1, "garage_doors": 0}
    assert labels["site"] == ["driveway", "fence"]


def test_a_call_over_the_budget_is_never_sent(tmp_path: Path) -> None:
    _, _, png = _synthetic(tmp_path)
    provider = ScriptedProvider([ScriptedTurn(parsed=_read([(700, 600)], []))])
    ctx, recorder = _ctx(tmp_path, remaining=0.001)
    with pytest.raises(BudgetExceededError):
        asyncio.run(sr.read_view(provider, ctx, recorder.records, SETUP, "x", 0, png, 1))
    assert provider.requests == [] and record.read_ledger(tmp_path) == []


# ------------------------------------------------------------------ the run


def _prepared(tmp_path: Path) -> Path:
    run = tmp_path / "cases"
    for house in ("h1", "h0"):
        folder = run / house
        folder.mkdir(parents=True)
        case = {**tsm._case(), "house": house, "outcome": "prepared"}
        case["seen"] = {**case["seen"], "facing_deg": 180.0}  # the wall at y = 15 faces south
        case["views"] = [
            {**v, "file": f"view{i}.png", "pano": f"p{i}"} for i, v in enumerate(case["views"])
        ]
        (folder / "case.json").write_text(json.dumps(case))
        for i in range(2):
            _png(folder, f"view{i}.png")
    return run


def test_the_run_writes_each_view_as_it_finishes_and_does_not_pay_twice(tmp_path: Path) -> None:
    run = _prepared(tmp_path)
    found = sr.prepared_views(run)
    assert [(h, i) for h, i, _ in found] == [("h0", 0), ("h0", 1), ("h1", 0), ("h1", 1)]
    out = tmp_path / "out"
    jobs = [(SETUP, 1, h, i, p) for h, i, p in found]
    reader = sr.FakeReader(refuse=["h0"])
    ctx, recorder = _ctx(out)
    reads = asyncio.run(sr.run_reads(reader, ctx, recorder.records, jobs, out, concurrency=2))
    assert len(reads) == 4 and len(reader.requests) == 2 + 2 * 2  # h0 refused: one call a view
    again = asyncio.run(sr.run_reads(reader, ctx, recorder.records, jobs, out, concurrency=2))
    assert len(reader.requests) == 6 and [r.eave for r in again] == [r.eave for r in reads]
    written = sr.write_labels(out, {"sol": SETUP})
    assert sorted(p.name for p in written) == ["h0.json", "h1.json"]
    h1 = json.loads((out / "labels_gpt-6.1-sol_r1" / "h1.json").read_text())
    assert h1["eave0"] == [[700.0, 603.0], [900.0, 601.0]] and h1["view1"]["eave0"]
    h0 = json.loads((out / "labels_gpt-6.1-sol_r1" / "h0.json").read_text())
    assert h0["eave0"] == [] and h0["view1"]["refused_by_model"]


def test_the_spend_of_every_run_under_the_root_counts_against_the_cap(tmp_path: Path) -> None:
    for name, costs in (("pilot", [0.5, 0.25]), ("full", [1.0])):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "llm_calls.jsonl").write_text(
            "".join(json.dumps({"cost_usd": c}) + "\n" for c in costs)
        )
    assert sr.spent_usd(tmp_path) == pytest.approx(1.75)
    assert sr.spent_usd(tmp_path / "missing") == 0.0
    assert sr.run_budget(50.0, 1.75, 0.5) == pytest.approx(47.75)
    assert sr.run_budget(2.0, 1.75, 0.5) == 0.0


def test_the_worst_case_reservation_covers_a_real_calls_answer_budget() -> None:
    sonnet = ModelSetup("sonnet", "claude-sonnet-5-5", "low", 1200, "test")
    assert sr.worst_case_usd(sonnet) > (1200 + 4096) * 10 / 1e6  # output ceiling at $10/M
    assert sr.worst_case_usd(SETUP) > 6000 * 10 / 1e6


# ------------------------------------------------------------------ the labeller's words


@pytest.mark.parametrize(
    ("text", "walls", "roofs"),
    [
        ("brick veneer walls, asphalt shingle hip roof", {"brick"}, {"asphalt_shingle"}),
        ("vinyl siding, metal roof (low gable), block skirting", {"vinyl_siding"}, {"metal"}),
        (
            "painted wood lap siding (clapboard), asphalt shingle roof",
            {"wood_siding"},
            {"asphalt_shingle"},
        ),
        (
            "wood shingle walls painted dark green, asphalt shingle gable roof",
            {"wood_shingle"},
            {"asphalt_shingle"},
        ),
        (
            "stucco walls, low-slope roofs (rolled or metal, light)",
            {"stucco"},
            {"rolled_or_flat", "metal"},
        ),
        (
            "brick (common bond), painted trim, slate or asphalt roof (not readable)",
            {"brick"},
            set(),
        ),
        (
            "walls behind the porch dark painted (siding not readable in shade),"
            " asphalt shingle hip roof",
            set(),
            {"asphalt_shingle"},
        ),
        ("brick walls, gable roof", {"brick"}, set()),
        ("brick walls, asphalt_shingle roof", {"brick"}, {"asphalt_shingle"}),
    ],
)
def test_materials_in_words_become_classes(text: str, walls: set[str], roofs: set[str]) -> None:
    assert sr.wall_classes(text) == walls
    assert sr.roof_classes(text) == roofs


def test_site_words_name_what_is_there_and_what_is_said_absent() -> None:
    present, absent = sr.site_kinds(
        ["concrete driveway", "no fence in front", "no porch", "front steps and walk", "a hedge"]
    )
    assert present == {"driveway", "steps", "walkway", "hedge_or_shrubs"}
    assert absent == {"fence", "porch"}
    assert sr.site_kinds(["porch", "utility_pole"]) == ({"porch", "utility_pole"}, set())


# ------------------------------------------------------------------ the openings and the points


def test_the_seen_walls_span_holds_its_own_windows_and_not_a_neighbours() -> None:
    case = {**tsm._case(), "seen": {"edge": [[-5.0, 15.0], [5.0, 15.0]], "obliquity_deg": 0.0}}
    span = sr.wall_span(case, 0)
    assert span is not None
    centre = tsm._px(tsm.VIEW0, (0, 0), (0.0, 15.0, 101.0))
    neighbour = tsm._px(tsm.VIEW0, (0, 0), (12.0, 15.0, 101.0))
    assert span[0] < centre[0] < span[1] and not span[0] < neighbour[0] < span[1]
    # the corners at the wall's foot (wider than at the camera's level in a view pitched up)
    for x in (-5.0, 5.0):
        foot = tsm._px(tsm.VIEW0, (0, 0), (x, 15.0, tsm.WALL_GRADE))
        level = tsm._px(tsm.VIEW0, (0, 0), (x, 15.0, tsm.ROAD + tsm.CAMERA_H))
        assert abs(foot[0] - 800) > abs(level[0] - 800)
        assert span[0] - 0.5 <= foot[0] <= span[1] + 0.5
    instances = [
        {"label": "window", "score": 0.9, "box_px": [centre[0] - 20, 500, centre[0] + 20, 560]},
        {"label": "window", "score": 0.6, "box_px": [centre[0] - 20, 500, centre[0] + 20, 560]},
        {"label": "window", "score": 0.9, "box_px": [neighbour[0] - 5, 500, neighbour[0] + 5, 560]},
        {"label": "exterior_door", "score": 0.8, "box_px": [centre[0], 600, centre[0] + 9, 700]},
        {"label": "exterior_door", "score": 0.9, "box_px": [centre[0], 600, centre[0] + 9, 700]},
    ]
    counts = sr.opening_counts(instances, span)
    # the product's thresholds: windows at 0.65, front doors at 0.85
    assert counts["window"] == {"view": 2, "wall": 1}
    assert counts["exterior_door"] == {"view": 1, "wall": 1}
    assert counts["garage_door"] == {"view": 0, "wall": 0}
    assert sr.opening_counts(instances, None)["window"]["wall"] == 0


def test_sam_view_sends_the_product_phrases_counts_on_the_wall_and_records_the_call(
    tmp_path: Path,
) -> None:
    from basis.vision.localize import DEFAULT_PHRASE_SET, PHRASE_SETS, Box, FakeLocalizer, Instance
    from basis.vision.schemas import ComponentLabel as L

    case = {**tsm._case(), "seen": {"edge": [[-5.0, 15.0], [5.0, 15.0]], "obliquity_deg": 0.0}}
    centre = tsm._px(tsm.VIEW0, (0, 0), (0.0, 15.0, 101.0))
    cx = centre[0] / W

    def inst(label: L, score: float, x: float) -> Instance:
        return Instance(
            label=label,
            phrase="",
            score=score,
            box=Box(x1=x - 0.01, y1=0.4, x2=x + 0.01, y2=0.5),
            area=0.0002,
        )

    window, door = (
        PHRASE_SETS[DEFAULT_PHRASE_SET][L.WINDOW][0],
        PHRASE_SETS[DEFAULT_PHRASE_SET][L.EXTERIOR_DOOR][0],
    )
    localizer = FakeLocalizer(
        {
            window: [inst(L.WINDOW, 0.9, cx), inst(L.WINDOW, 0.9, 0.02)],
            door: [inst(L.EXTERIOR_DOOR, 0.7, cx + 0.05)],
        },
        seconds_per_call=2.0,
    )
    ctx, _ = _ctx(tmp_path)
    got = asyncio.run(sr.sam_view(localizer, ctx, case, 0, _png(tmp_path)))
    (_sha, texts, threshold) = localizer.calls[0]
    assert threshold == 0.25 and window in texts and door in texts
    assert got["counts"]["window"] == {"view": 2, "wall": 1}
    assert got["counts"]["exterior_door"] == {"view": 0, "wall": 0}  # 0.70 is under the door's 0.85
    assert got["instances"][0]["box_px"][0] == pytest.approx((cx - 0.01) * W, abs=1)
    (row,) = record.read_ledger(tmp_path)
    assert row["kind"] == "localization" and float(row["cost_usd"]) == pytest.approx(
        2.0 * 0.000975, rel=0.01
    )


def test_a_points_distance_is_read_against_the_labellers_line_at_its_x() -> None:
    line = [[100.0, 500.0], [300.0, 520.0]]
    assert sr.polyline_y(line, 200.0) == pytest.approx(510.0)
    assert sr.polyline_y(line, 50.0) == 500.0 and sr.polyline_y(line, 400.0) == 520.0
    assert sr.polyline_y([], 1.0) is None
    assert sr.point_offsets([[200.0, 515.0], [100.0, 497.0]], line) == pytest.approx([5.0, 3.0])


def test_the_paired_interval_holds_zero_for_equal_samples_and_not_for_a_shift() -> None:
    a = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    lo, hi = sr.bootstrap_diff(a, a)
    assert lo == hi == 0.0
    lo, hi = sr.bootstrap_diff([v + 2 for v in a], a)
    assert lo == hi == pytest.approx(2.0)
    lo, hi = sr.bootstrap_diff([1.0, 5.0, 2.0, 8.0], [2.0, 1.0, 4.0, 3.0])
    assert lo < 0 < hi
    with pytest.raises(ValueError):
        sr.bootstrap_diff([], [])


# ------------------------------------------------------------------ the compare stage


def _row(house: str, truth: float, **methods: float) -> dict[str, Any]:
    return {"house": house, "lidar_wall_m": truth, "methods": methods, "labels": {}}


def test_errors_pool_the_repeats_and_skip_refusals_and_houses_without_truth() -> None:
    by_rep = {
        1: [_row("a", 3.0, **{"roof / lidar": 3.3}), _row("b", 2.0, **{"roof / lidar": 1.8})],
        2: [
            _row("a", 3.0, **{"roof / lidar": 2.7}),
            {"house": "b", "refused": "x", "lidar_wall_m": 2.0, "methods": {"roof / lidar": 9.0}},
        ],
        3: [{"house": "c", "lidar_wall_m": None, "methods": {"roof / lidar": 3.0}}],
    }
    errs = sr.height_errors(by_rep, "lidar_wall_m", "roof / lidar")
    assert errs == {"a": pytest.approx([10.0, -10.0]), "b": pytest.approx([-10.0])}
    noise = sr.repeat_noise(by_rep, "lidar_wall_m", "roof / lidar")
    assert noise["mae_by_repeat"][1] == pytest.approx(10.0)
    assert noise["house_spread_median_pct"] == pytest.approx(20.0)
    table = {r["method"]: r for r in sr.method_rows({"m": by_rep}, "lidar_wall_m")}
    assert table["roof / lidar"]["m"] == {
        "n": 3,
        "mae_pct": pytest.approx(10.0),
        "mean_pct": pytest.approx(-10 / 3),
        "within_10": 3,
    }
    assert "depth / lidar" not in table  # no reader measured it: no row
    (pol,) = sr.policy_rows({"m": by_rep}, "lidar_wall_m", "roof / lidar")
    assert abs(pol["worst_pct"]) == pytest.approx(10.0)  # signed: the largest by size
    assert pol == {
        "reader": "m",
        "possible": 4,  # a in two repeats, b in two (one refused); c has no truth
        "measured": 3,
        "mae_pct": pytest.approx(10.0),
        "worst_pct": pytest.approx(pol["worst_pct"]),
        "over_10": 0,
        "over_20": 0,
    }


def test_the_storey_baseline_and_lidar_eave_join_every_methods_heights() -> None:
    row = {"house": "a", "methods": {"roof / lidar": 3.0}, "labels": {"storeys": 2}, "lidar_m": 3.4}
    got = sr.heights(row)
    assert got["9 ft x storeys"] == pytest.approx(2 * 2.7432)
    assert got["lidar eave"] == 3.4 and got["roof / lidar"] == 3.0


def test_the_pick_is_the_cheapest_within_the_noise_of_the_best() -> None:
    houses = "abcdefgh"
    best = [1.0, 2.0, 1.5, 2.5, 1.0, 2.0, 1.5, 2.5]
    near = [b + d for b, d in zip(best, [0.5, -0.5, 0.4, -0.4, 0.6, -0.3, 0.2, -0.2], strict=True)]
    far = [b + 8 for b in best]

    def model(errs: list[float]) -> dict[int, list[dict[str, Any]]]:
        return {
            1: [
                _row(h, 10.0, **{"checked": 10 + e / 10}) for h, e in zip(houses, errs, strict=True)
            ]
        }

    # ``checked`` is recomputed from the row: give each row the methods it reads
    def fill(by: dict[int, list[dict[str, Any]]]) -> dict[int, list[dict[str, Any]]]:
        for rows in by.values():
            for r in rows:
                r["methods"]["roof / lidar"] = r["methods"]["checked"]
        return by

    models = {"dear": fill(model(best)), "cheap": fill(model(near)), "cheapest": fill(model(far))}
    pick = sr.paired_pick(
        models, "lidar_wall_m", "roof / lidar", {"dear": 1.0, "cheap": 0.1, "cheapest": 0.01}
    )
    assert pick["best"] == "dear" and pick["pick"] == "cheap"
    assert set(pick["within_noise"]) == {"dear", "cheap"}
    lo, _hi = pick["interval_vs_best_pct"]["cheapest"]
    assert lo > 0
    few = sr.paired_pick(
        {"m": {1: [_row("a", 3.0, **{"roof / lidar": 3.0})]}}, "lidar_wall_m", "roof / lidar", {}
    )
    assert few["pick"] is None


def test_counts_read_view_zero_or_the_larger_of_both_views_and_none_on_a_refusal() -> None:
    lab = {
        "eave0": [[1, 1]],
        "openings_front": {"windows": 2, "doors": 0, "garage_doors": 0},
        "view1": {
            "eave0": [[1, 1]],
            "openings_front": {"windows": 1, "doors": 1, "garage_doors": 0},
        },
    }
    assert sr.read_counts(lab) == {"windows": 2, "doors": 0, "garage_doors": 0}
    assert sr.read_counts(lab, both_views=True) == {"windows": 2, "doors": 1, "garage_doors": 0}
    assert sr.read_counts({"eave0": [], "openings_front": {"windows": 3}}) is None
    refused_v0 = {**lab, "eave0": []}
    assert sr.read_counts(refused_v0, both_views=True) == {
        "windows": 1,
        "doors": 1,
        "garage_doors": 0,
    }


def test_count_rows_compare_each_reader_and_sam_to_the_truth() -> None:
    truths = {
        "a": {"openings": {"windows": 4, "doors": 1, "garage_doors": 0}, "drawing": None},
        "b": {"openings": {"windows": 2, "doors": None, "garage_doors": 0}, "drawing": None},
    }

    def lab(w: int, d: int) -> dict[str, Any]:
        return {"eave0": [[1, 1]], "openings_front": {"windows": w, "doors": d, "garage_doors": 0}}

    reads = {
        "m": {1: [{"house": "a", "label_file": lab(4, 1)}, {"house": "b", "label_file": lab(5, 0)}]}
    }
    sam = {
        "a": {
            0: {
                "counts": {
                    "window": {"wall": 3},
                    "exterior_door": {"wall": 0},
                    "garage_door": {"wall": 0},
                }
            }
        }
    }
    rows = {(r["reader"], r["kind"]): r for r in sr.count_rows(reads, truths, sam)}
    assert rows[("m", "windows")]["errors"] == [0, 3]
    assert rows[("m", "windows")]["exact"] == 1 and rows[("m", "windows")]["within_1"] == 1
    assert rows[("m", "doors")]["n"] == 1  # the labeller could not count b's doors
    sam_w = rows[("SAM 3 (view 0, product thresholds)", "windows")]
    assert sam_w["errors"] == [-1]
    spread = sr.error_spread(list(rows.values()), "m", "windows")
    assert spread == {"n": 2, "within_0": 1, "within_1": 1, "within_2": 1, "worst": 3}


def test_classes_score_refusals_storeys_materials_and_site_items() -> None:
    truths = {
        "a": {
            "storeys": 1,
            "habs_storeys": 1,
            "walls": {"brick"},
            "roofs": {"asphalt_shingle"},
            "openings": {},
            "drawing": None,
            "site_present": {"driveway", "porch"},
            "site_absent": {"fence"},
        }
    }
    good = {
        "eave0": [[1, 1]],
        "storeys": 1,
        "wall_material": "brick",
        "roof_material": "metal",
        "site": ["driveway", "fence", "street_tree"],
    }
    reads = {
        "m": {
            1: [{"house": "a", "label_file": good}, {"house": "h000", "label_file": {"eave0": []}}],
            2: [
                {"house": "a", "label_file": {"eave0": [], "read_failed": True}},
                {"house": "h000", "label_file": {**good, "view1": {"eave0": []}}},
            ],
        }
    }
    (row,) = sr.class_rows(reads, truths)
    assert row["refusals"] == {
        "refused_as_labeller": 1,  # view 0 refused in repeat 1, read in repeat 2
        "labeller_refused_reads": 2,  # its view 1 (another year's panorama) is not judged
        "wrongly_refused": 1,
        "readable_reads": 2,
        "failed": 1,
    }
    assert row["storeys"] == (1, 1) and row["wall"] == (1, 1) and row["roof"] == (0, 1)
    assert row["not_readable"] == {"wall": 0, "roof": 0}
    (unread,) = sr.class_rows(
        {"m": {1: [{"house": "a", "label_file": {**good, "roof_material": "not_readable"}}]}},
        truths,
    )
    assert unread["roof"] == (0, 1) and unread["not_readable"]["roof"] == 1
    assert row["site"] == {
        "labelled_present": 2,
        "found": 1,
        "said_absent": 1,
        "contradicted": 1,
        "extra": 1,
    }


def test_points_are_compared_before_and_after_the_zoomed_pass() -> None:
    labeller = {
        "a": {"eave0": [[0.0, 100.0], [100.0, 100.0]], "base0": [[0.0, 300.0], [100.0, 300.0]]}
    }
    lab = {
        "eave0": [[50.0, 102.0]],
        "eave0_pass1": [[50.0, 110.0]],
        "base0": [[50.0, 301.0]],
        "base0_pass1": [[50.0, 290.0]],
    }
    (row,) = sr.pixel_rows({"m": {1: [{"house": "a", "label_file": lab}]}}, labeller)
    assert row["eave pass 1"]["median_px"] == 10.0 and row["eave pass 2"]["median_px"] == 2.0
    assert row["foot pass 1"]["median_px"] == 10.0 and row["foot pass 2"]["median_px"] == 1.0


def test_the_call_table_averages_every_attempt_per_model_and_prompt() -> None:
    rows = [
        {
            "kind": "chat",
            "model": "m",
            "prompt_version": "p/v1",
            "status": "ok",
            "input_tokens": 100,
            "output_tokens": 10,
            "reasoning_output_tokens": 4,
            "cost_usd": "0.01",
            "latency_ms": 1000,
            "reasoning_effort": "low",
            "temperature": None,
        },
        {
            "kind": "chat",
            "model": "m",
            "prompt_version": "p/v1",
            "status": "error",
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_output_tokens": None,
            "cost_usd": "0",
            "latency_ms": 3000,
        },
        {"kind": "localization", "model": "sam", "cost_usd": "1"},
    ]
    (line,) = sr.call_table(rows)
    assert line["calls"] == 2 and line["failed"] == 1 and line["cost_usd"] == pytest.approx(0.01)
    assert line["input_tokens"] == 50 and line["latency_s_p90"] == 3.0 and line["effort"] == "low"


def test_the_ninetieth_percentile_is_by_nearest_rank() -> None:
    assert sr._p90([1.0, 2.0]) == 2.0
    assert sr._p90([float(v) for v in range(1, 11)]) == 9.0
    assert sr._p90([5.0]) == 5.0


def test_the_compare_stage_scores_a_model_run_like_the_labeller(tmp_path: Path) -> None:
    run = _prepared(tmp_path)
    labeller = tmp_path / "labels"
    labeller.mkdir()
    (labeller / "h1.json").write_text(json.dumps({**tsm._labels(), "storeys": 1}))
    out = tmp_path / "read"
    jobs = [(SETUP, rep, h, i, p) for rep in (1, 2) for h, i, p in sr.prepared_views(run)]
    ctx, recorder = _ctx(out)
    asyncio.run(
        sr.run_reads(sr.FakeReader(refuse=["h0"]), ctx, recorder.records, jobs, out, concurrency=2)
    )
    sr.write_labels(out, {"sol": SETUP})
    args = SimpleNamespace(
        run=str(run),
        captures=str(tmp_path / "captures"),
        labels=str(labeller),
        reads=[str(out)],
        openings=None,
        out=str(tmp_path / "cmp"),
    )
    assert sr.compare_stage(args) == 0
    res = json.loads((tmp_path / "cmp" / "compare.json").read_text())
    readers = set(res["display"])
    assert readers == {"labeller", "gpt-6.1-sol"}
    roof = next(r for r in res["heights"]["lidar_wall_m"] if r["method"] == "roof / lidar")
    assert roof["labeller"]["mae_pct"] == pytest.approx(0.0, abs=0.5)
    assert roof["gpt-6.1-sol"]["n"] == 2  # h1 in two repeats; h0 refused
    # pass 1 is scored on the points before the zoomed pass (3 px higher in the scripted reader)
    p1 = next(r for r in res["heights_pass1"]["lidar_wall_m"] if r["method"] == "roof / lidar")
    assert p1["gpt-6.1-sol pass 1"]["mean_pct"] != pytest.approx(roof["gpt-6.1-sol"]["mean_pct"])
    (cls,) = [c for c in res["classes"] if c["reader"] == "gpt-6.1-sol"]
    # h0 has no labeller file (the labeller refused its view 0): refused in both repeats
    assert cls["refusals"]["labeller_refused_reads"] == 2
    assert cls["refusals"]["refused_as_labeller"] == 2
    assert res["sides"]["h1"] == {
        "street_side": "south",
        "refused": None,
        "seen_wall_side": "south",
        "agree": True,
    }
    md = (tmp_path / "cmp" / "compare.md").read_text()
    assert "## The pick" in md and "gpt-6.1-sol (low)" in md


def test_a_mask_decodes_row_major_zeros_first_and_the_founder_pictures_draw_it(
    tmp_path: Path,
) -> None:
    mask = sr.rle_mask({"height": 2, "width": 3, "counts": [1, 2, 3]})
    assert mask.tolist() == [[False, True, True], [False, False, False]]
    rle = {"height": 12, "width": 16, "counts": [16 * 4 + 6, 4, 16 * 8 - 10 + 16 * 0]}
    rle["counts"][-1] = 12 * 16 - sum(rle["counts"][:-1])
    sam = {
        "instances": [{"label": "window", "score": 0.9, "mask": rle}],
        "span_px": [100.0, 1500.0],
        "counts": {k: {"view": 1, "wall": 1} for k in ("window", "exterior_door", "garage_door")},
    }
    lab = {"eave0": [[700.0, 600.0], [900.0, 600.0]], "base0": [[800.0, 800.0]]}
    paths = sr.founder_pictures(
        _png(tmp_path),
        "x",
        {**lab, "openings_front": {"windows": 1}},
        {"gpt-6.1-sol": lab, "gpt-6-luna": {"eave0": []}},
        {"gpt-6.1-sol": {"checked": 3.1}, "gpt-6-luna": {"checked": None}},
        ("lidar_wall_m", 3.0),
        sam,
        tmp_path / "founder",
    )
    assert [p.name for p in paths] == [
        "1_the_view_and_the_labeller.jpg",
        "2_each_models_points_and_height.jpg",
        "3_sam3_openings.jpg",
    ]
    third = np.asarray(Image.open(paths[2]).convert("RGB"), dtype=float)
    # the mask's cell (rows 4, columns 6 to 9 of the 16 x 12 grid) is tinted blue on the view
    assert third[int(4.5 * 100), int(7.5 * 100), 2] > third[int(4.5 * 100), int(7.5 * 100), 0] + 40
    assert Image.open(paths[0]).height > H  # the caption below the view
