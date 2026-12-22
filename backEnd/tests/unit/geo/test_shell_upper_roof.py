"""The roof that starts a level above the main eave (:func:`basis.geo.shell.upper_roof`,
EVAL_REPORT 206): a taller block whose own eaves are not on the roof's outline is not in the
wall height, and its roof planes say so. Synthetic clouds whose roofs are known; no network."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.catalogue import code_for_reason
from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig

from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points, stack
from .test_shell_keep import alone, drafts_of, footprint_feature, gathered, ground, on_record

#: The centre block: 8 m east-west, 9 m north-south, its ridge north-south, so its eaves face
#: east and west and end on the wings; its gable ends are on the outline.
BLOCK = (-4.0, -4.5, 4.0, 4.5)
WINGS = ((-12.0, -4.5, -4.0, 4.5), (4.0, -4.5, 12.0, 4.5))


def _roof(
    box: tuple[float, float, float, float],
    eave: float,
    pitch_deg: float,
    ridge: str,
    seed: int,
    density: float = 8.0,
) -> list[np.ndarray]:
    """A gable roof over ``box`` (west, south, east, north) whose ridge runs ``ridge`` ("ns" or
    "ew"), its eaves ``eave`` above the ground at elevation 100."""
    rng = np.random.default_rng(seed)
    w, s, e, n = box
    count = int((e - w) * (n - s) * density)
    x, y = rng.uniform(w, e, count), rng.uniform(s, n, count)
    slope = math.tan(math.radians(pitch_deg))
    inward = (
        (e - w) / 2 - np.abs(x - (w + e) / 2)
        if ridge == "ns"
        else (n - s) / 2 - np.abs(y - (s + n) / 2)
    )
    z = 100.0 + eave + slope * inward + rng.normal(0, 0.02, count)
    ones = np.ones(count, dtype=np.int64)
    return [x, y, z, ones * lidar.BUILDING, ones, ones]


def block_between_wings(block_eave: float = 6.0, block_pitch: float = 30.0) -> list[np.ndarray]:
    """A two-storey block between two one-storey wings: the wings' eaves (3 m) are the only
    eaves on the outline; the block's own eaves end on the wings' roofs."""
    return stack(
        _roof(BLOCK, block_eave, block_pitch, "ns", 1),
        _roof(WINGS[0], 3.0, 25.0, "ew", 2),
        _roof(WINGS[1], 3.0, 25.0, "ew", 3),
        ground((-12.0, -4.5, 12.0, 4.5)),
    )


def block_between_wings_at(lon: float, lat: float) -> shell.ShellPoints:
    """:func:`block_between_wings` around a gather's own pin."""
    from basis.geo.geometry import to_mercator

    e, n, z, cls, rn, nr = block_between_wings()
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return shell.ShellPoints(cx + e / k, cy + n / k, z, cls, rn, nr)


def read(cols: list[np.ndarray], **kw: Any) -> tuple[shell.Shell, shell.Seen, dict[str, Any]]:
    seen = shell.Seen()
    how: dict[str, Any] = {"overhang_m": 0.5, **kw}
    return shell.derive(points(cols), LON, LAT, box_m(40), seen=seen, **how), seen, how


# ------------------------------------------------------------------ the rule on planes


def plane(slope_deg: float) -> tuple[np.ndarray, float]:
    t = math.radians(slope_deg)
    return np.array([math.sin(t), 0.0, math.cos(t)]), 0.0


def of(parts: list[tuple[int, float, float]], eave: float = 3.0, loose: int = 0) -> shell.UpperRoof:
    """``parts``: (returns, the height the plane's returns start at, slope) a plane; ``loose``
    returns on no plane."""
    z = np.concatenate(
        [np.linspace(foot, foot + 2.0, n) for n, foot, _ in parts] + [np.full(loose, 9.0)]
    )
    label = np.concatenate(
        [np.full(n, k) for k, (n, _, _) in enumerate(parts)] + [np.full(loose, -1)]
    )
    return shell.upper_roof_of(z, label.astype(np.int64), [plane(s) for _, _, s in parts], eave)


def test_the_constants_are_the_ones_section_206_measured() -> None:
    assert shell.UPPER_ROOF_SLOPE_DEG == 10.0
    assert shell.UPPER_ROOF_FOOT_PCT == 5.0
    assert shell.UPPER_ROOF_SHARE == 0.20
    assert shell.LEVEL_GAP_M == 1.5  # a level, as the main eave's own rule groups them


def test_a_roof_that_all_starts_at_the_eave_has_no_upper_roof() -> None:
    got = of([(100, 3.0, 30.0), (100, 3.0, 30.0)])
    assert (got.share, got.height_m, got.planes, got.returns, got.marked) == (
        0.0,
        None,
        0,
        200,
        False,
    )


def test_planes_that_start_a_level_up_are_counted_by_their_returns() -> None:
    got = of([(300, 3.0, 25.0), (60, 6.0, 30.0), (40, 6.4, 30.0)])
    assert got.planes == 2 and got.returns == 400
    assert got.share == pytest.approx(0.25)
    # where they start: the median by returns, each plane's foot the 5th percentile of its returns
    assert got.height_m == pytest.approx(6.0 + 0.05 * 2.0, abs=0.01)
    assert got.marked is True


@pytest.mark.parametrize(
    ("upper", "marked"), [(100, True), (99, False)], ids=["a fifth", "under a fifth"]
)
def test_the_mark_starts_at_a_fifth_of_the_planed_returns(upper: int, marked: bool) -> None:
    got = of([(500 - upper, 3.0, 25.0), (upper, 6.0, 30.0)])
    assert got.share == pytest.approx(upper / 500) and got.marked is marked


@pytest.mark.parametrize(
    ("foot", "counted"), [(4.41, True), (4.39, False)], ids=["a level up", "under a level"]
)
def test_a_plane_counts_from_a_level_above_the_main_eave(foot: float, counted: bool) -> None:
    # the foot is the 5th percentile of returns spread over 2 m: 0.1 m above the lowest
    got = of([(300, 3.0, 25.0), (200, foot, 30.0)])
    assert (got.planes == 1) is counted


@pytest.mark.parametrize(
    ("slope", "counted"), [(10.1, True), (9.9, False), (0.0, False)], ids=["10.1", "9.9", "flat"]
)
def test_a_flat_strip_or_deck_above_the_eave_is_not_a_taller_block(
    slope: float, counted: bool
) -> None:
    got = of([(300, 3.0, 25.0), (200, 6.0, slope)])
    assert (got.planes == 1) is counted and got.marked is counted


def test_returns_on_no_plane_are_not_in_the_share() -> None:
    assert of([(300, 3.0, 25.0), (100, 6.0, 30.0)], loose=600).share == pytest.approx(0.25)


def test_a_plane_with_no_returns_and_a_roof_with_none_are_read_as_nothing() -> None:
    z, label = np.array([3.0, 3.1, 3.2]), np.array([0, 0, 0], dtype=np.int64)
    got = shell.upper_roof_of(z, label, [plane(30.0), plane(30.0)], 3.0)
    assert got.planes == 0 and got.returns == 3
    none = shell.upper_roof_of(np.array([]), np.array([], dtype=np.int64), [], 3.0)
    assert (none.share, none.marked, none.returns) == (0.0, False, 0)


def test_a_lower_main_eave_counts_more_of_the_same_roof() -> None:
    parts = [(300, 3.0, 25.0), (100, 6.0, 30.0)]
    assert of(parts, eave=3.0).planes == 1 and of(parts, eave=5.0).planes == 0
    assert of(parts, eave=1.0).planes == 2


# ------------------------------------------------------------------ on a derived shell


def test_a_block_between_wings_is_drafted_on_the_wings_height_and_marked() -> None:
    s, seen, how = read(block_between_wings())
    # The defect: the main eave is the wings', the block's own eaves are not on the outline.
    assert s.eave_main_m == pytest.approx(3.0, abs=0.25)
    assert s.ridge_m is not None and s.ridge_m > 7.5
    got = shell.upper_roof(s, seen, how)
    assert got is not None and got.marked is True
    assert got.share == pytest.approx(72 / (72 + 144), abs=0.06)  # the block's plan share
    assert got.height_m == pytest.approx(6.0, abs=0.35)


def test_a_house_of_one_height_is_not_marked() -> None:
    s, seen, how = read(alone())
    got = shell.upper_roof(s, seen, how)
    assert got is not None and (got.share, got.marked, got.height_m) == (0.0, False, None)


def test_a_block_less_than_a_level_above_its_wings_is_not_marked() -> None:
    s, seen, how = read(block_between_wings(block_eave=4.2))
    got = shell.upper_roof(s, seen, how)
    assert got is not None and got.marked is False


def test_a_two_storey_house_read_at_its_own_eave_is_not_marked() -> None:
    cols = stack(cloud(ground=False, eave=6.0), ground((-8.5, -5.5, 8.5, 5.5)))
    s, seen, how = read(cols)
    assert s.eave_main_m == pytest.approx(6.0, abs=0.25)
    got = shell.upper_roof(s, seen, how)
    assert got is not None and got.marked is False and got.share == 0.0


def test_the_planes_are_the_shell_s_own() -> None:
    # the same points, seed and wall-plane rule give the planes the shell's edges were read on
    s, seen, how = read(block_between_wings(), wall_planes="drop")
    assert seen.plane is not None and seen.building is not None
    got = shell.upper_roof(s, seen, how)
    assert got is not None
    assert got.returns == int((seen.plane[seen.building] >= 0).sum())


def test_reading_it_changes_nothing_of_the_shell() -> None:
    s, seen, how = read(block_between_wings())
    before = json.dumps(shell.as_record(s), sort_keys=True)
    shell.upper_roof(s, seen, how)
    plain = shell.derive(points(block_between_wings()), LON, LAT, box_m(40), overhang_m=0.5)
    assert json.dumps(shell.as_record(s), sort_keys=True) == before
    assert shell.as_record(plain) == shell.as_record(s)


def test_the_same_points_give_the_same_note() -> None:
    a = shell.upper_roof(*read(block_between_wings()))
    b = shell.upper_roof(*read(block_between_wings()))
    assert a is not None and a == b


@pytest.mark.parametrize("missing", ["building", "east", "north", "z"])
def test_without_what_the_read_worked_on_there_is_no_note(missing: str) -> None:
    s, seen, how = read(block_between_wings())
    setattr(seen, missing, None)
    assert shell.upper_roof(s, seen, how) is None


def test_a_read_with_no_building_or_no_main_eave_has_no_note() -> None:
    s, seen, how = read(ground((0.0, 0.0, 0.0, 0.0)))
    assert s.eave_main_m is None and shell.upper_roof(s, seen, how) is None
    flat = stack(cloud(ground=False, roof="rough"), ground((-8.5, -5.5, 8.5, 5.5)))
    s, seen, how = read(flat)
    if s.eave_main_m is None:
        assert shell.upper_roof(s, seen, how) is None


def test_the_record_is_plain_numbers_rounded_for_storing() -> None:
    got = shell.upper_roof(*read(block_between_wings()))
    assert got is not None
    record = shell.upper_roof_record(got)
    assert set(record) == {"method", "share", "height_m", "planes", "returns", "marked"}
    assert record["method"] == "basis.geo.shell.upper_roof (EVAL_REPORT 206)"
    assert record["share"] == round(got.share, 4) and record["marked"] is True
    assert record["height_m"] == round(got.height_m or 0.0, 3)
    assert json.loads(json.dumps(record)) == record
    none = shell.upper_roof_record(shell.UpperRoof(0.0, None, 0, 10, False))
    assert none["height_m"] is None and none["marked"] is False


# ------------------------------------------------------------------ the gather


async def test_the_gather_stores_the_upper_roof_only_with_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored: dict[str, dict[str, Any]] = {}
    reads: dict[str, int] = {}
    for name, config in (
        ("default", {}),
        ("off", {"shell_upper_roof": "off"}),
        ("flag", {"shell_upper_roof": "flag"}),
    ):
        got, calls, _, _ = await gathered(
            tmp_path,
            monkeypatch,
            block_between_wings_at,
            {"features": [footprint_feature()]},
            shell_height_reads=3,
            **config,
        )
        got["shell"].pop("seconds")
        stored[name], reads[name] = got, len(calls)
        monkeypatch.undo()
    # Named or not, off is the gather it was, to the member.
    assert stored["off"] == stored["default"]
    assert "upper_roof" not in stored["default"]["shell"]
    assert "GEO_SHELL_UPPER_ROOF" not in stored["default"]["settings"]
    # With flag: no read more, the same shell, and the note and the settings say so.
    assert reads["flag"] == reads["default"] == 1 + 3
    note = stored["flag"]["shell"]["upper_roof"]
    assert note["marked"] is True and note["height_m"] == pytest.approx(6.0, abs=0.35)
    assert stored["flag"]["settings"]["GEO_SHELL_UPPER_ROOF"] == "flag"
    without = json.loads(json.dumps(stored["flag"]))
    without["shell"].pop("upper_roof")
    without["settings"].pop("GEO_SHELL_UPPER_ROOF")
    assert without == json.loads(json.dumps(stored["default"]))


def test_the_setting_ships_off_reaches_the_gather_and_is_in_the_example_file() -> None:
    plain = Settings(_env_file=None, env="test")
    assert plain.geo_shell_upper_roof == "off"
    assert GatherConfig.of(plain).shell_upper_roof == "off"
    assert GatherConfig().shell_upper_roof == "off"
    assert "GEO_SHELL_UPPER_ROOF" not in GatherConfig.of(plain).lidar_settings()
    on = Settings(_env_file=None, env="test", geo_shell_upper_roof="flag")
    assert GatherConfig.of(on).shell_upper_roof == "flag"
    assert GatherConfig.of(on).lidar_settings()["GEO_SHELL_UPPER_ROOF"] == "flag"
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            env="test",
            geo_shell_upper_roof="refuse",  # type: ignore[arg-type]
        )
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nGEO_SHELL_UPPER_ROOF=\n" in text


# ------------------------------------------------------------------ the rows


NOTE: dict[str, Any] = {
    "method": "basis.geo.shell.upper_roof (EVAL_REPORT 206)",
    "share": 0.2833,
    "height_m": 6.04,
    "planes": 6,
    "returns": 797,
    "marked": True,
}


def rows_of(note: Any = None, **over: Any) -> dict[str, md.Draft]:
    """The rows drafted from the block-between-wings shell stored with ``note``."""
    structure = {
        "source": "us-usa-structures",
        "name": "USA Structures",
        **on_record(-12.0, -4.5, 12.0, 4.5),
    }
    s, _, _ = read(block_between_wings())
    stored = {**shell.as_record(s), **over}
    if note is not None:
        stored["upper_roof"] = note
    return drafts_of(stored, structure)


def test_a_marked_record_marks_the_siding_row_alone_and_changes_no_quantity() -> None:
    plain, marked = rows_of(), rows_of(NOTE)
    assert set(plain) == set(marked) == {"roof", "siding", "gutter"}
    for label, row in marked.items():
        before = plain[label]
        assert (row.quantity, row.unit, row.formula) == (
            before.quantity,
            before.unit,
            before.formula,
        )
        assert row.measurement == before.measurement and row.record == before.record
        assert before.flags == () and "upper_roof" not in before.inputs
    assert marked["siding"].flags == (md.UPPER_ROOF_FLAG,)
    assert marked["roof"].flags == () and marked["gutter"].flags == ()
    assert "upper_roof" not in marked["roof"].inputs and "upper_roof" not in marked["gutter"].inputs
    text = marked["siding"].inputs["upper_roof"]
    assert isinstance(text, str)
    assert text.startswith("about 28 % of the roof starts about 19.8 ft above the ground")
    assert "check the wall height against a photo of the house" in text
    assert "is not changed" in text
    assert "EVAL" not in text and "shell" not in text and "lidar" not in text  # nothing internal
    without = {k: v for k, v in marked["siding"].inputs.items() if k != "upper_roof"}
    assert without == plain["siding"].inputs


def test_the_flag_has_its_code_and_stands_beside_the_other_flags() -> None:
    assert md.UPPER_ROOF_FLAG == "measure:DRAFT_UPPER_ROOF"
    assert code_for_reason(md.UPPER_ROOF_FLAG) == E.MEASURE_DRAFT_UPPER_ROOF
    assert E.MEASURE_DRAFT_UPPER_ROOF == "BASIS-MEASURE-016"


@pytest.mark.parametrize(
    "note",
    [
        {**NOTE, "marked": False},
        {**NOTE, "marked": "yes"},
        {k: v for k, v in NOTE.items() if k != "marked"},
        {**NOTE, "height_m": None},
        {**NOTE, "share": None},
        {**NOTE, "share": 0},
        {**NOTE, "height_m": 2.0},  # not above the wall height: nothing to say
        "marked",
        [],
    ],
)
def test_a_record_that_is_not_marked_or_cannot_be_put_in_words_drafts_as_before(note: Any) -> None:
    plain, got = rows_of(), rows_of(note)
    for label, row in got.items():
        assert row.flags == () and row.inputs == plain[label].inputs


def test_the_sentence_rounds_as_a_row_reads_and_gives_the_wall_height_read() -> None:
    s, _, _ = read(block_between_wings())
    stored = {
        **shell.as_record(s),
        "upper_roof": {**NOTE, "share": 0.716, "height_m": 6.8},
        "eave_main_m": 4.009,
    }
    text = md.upper_roof_text(stored)
    assert text is not None
    assert text.startswith("about 72 % of the roof starts about 22.3 ft above the ground, a storey")
    assert "above the 13.2 ft wall height read at the roof's outer edge" in text
    assert md.upper_roof_text({**stored, "eave_main_m": None}) is None
    assert md.upper_roof_text({"eave_main_m": 3.0}) is None
