"""What a gather records about its lidar (EVAL_REPORT 161; ``basis.geo.trace``).

* :func:`lidar_trace` reads every stored record the gatherer can leave: lidar used (federal or
  the second source), none at the point, a failed read, lidar not asked; the shell drafted,
  refused, unread or off; the footprint on record found, not found, not asked. A record made
  before section 161 (no ``settings``) reads the same way.
* The gatherer stores the settings in force with the lidar record, always, and hands them to
  the store for the timeline event of a gather with no record.
* The settings recorded are named as ``config.py`` names them and cover every setting of the
  gather's configuration that shapes the lidar and the shell.

Scripted sources and stub readers; no network."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import gather as g
from basis.geo import lidar, noaa, structures, trace, usgs_tiles
from basis.geo.gather import GatherConfig
from basis.geo.http import SourceError

from .test_gather import servers, setup
from .test_lidar_read_area import BASE, HOUSE, no_parcel_layer
from .test_lidar_second_source import NAME, Readers
from .test_structures_and_size_check import feature

KEYS = {
    "outcome",
    "source",
    "project",
    "year",
    "code",
    "shell",
    "shell_code",
    "footprint_on_record",
}
SHELL = {"method": "basis.geo.shell (EVAL_REPORT 105)", "code": None, "refusals": []}
FOUND = {"source": structures.SOURCE, "outline": [[0, 0], [1, 0], [1, 1]], "area_m2": 1.0}


def used(**more: Any) -> dict[str, Any]:
    return {"project": "P_2018", "year": 2018, "code": None, **more}


# --------------------------------------------------------------------------- the reading


def test_a_federal_record_with_a_drafted_shell_and_a_footprint() -> None:
    got = trace.lidar_trace([], used(shell=SHELL, structure=FOUND))
    assert got == {
        "outcome": "used",
        "source": "us-3dep-lidar",
        "project": "P_2018",
        "year": 2018,
        "code": None,
        "shell": "drafted",
        "shell_code": None,
        "footprint_on_record": True,
    }
    assert trace.FEDERAL_LIDAR_SOURCE == g.LIDAR_SOURCE == "us-3dep-lidar"


def test_a_second_source_record_names_its_source() -> None:
    got = trace.lidar_trace([], used(source=noaa.SOURCE, source_name=noaa.NAME, project=NAME))
    assert (got["outcome"], got["source"], got["project"]) == ("used", noaa.SOURCE, NAME)


@pytest.mark.parametrize(
    ("shell", "state", "code"),
    [
        (None, "off", None),
        (SHELL, "drafted", None),
        ({**SHELL, "code": E.GEO_SHELL_WALLS_UNREAD}, "refused", E.GEO_SHELL_WALLS_UNREAD),
        ({"code": E.GEO_LIDAR_UNREADABLE, "detail": "bad tile"}, "unread", E.GEO_LIDAR_UNREADABLE),
        ({"code": E.GEO_NO_LIDAR}, "unread", E.GEO_NO_LIDAR),
    ],
)
def test_the_shell_is_drafted_refused_unread_or_off(
    shell: dict[str, Any] | None, state: str, code: str | None
) -> None:
    record = used() if shell is None else used(shell=shell)
    got = trace.lidar_trace([], record)
    assert (got["shell"], got["shell_code"]) == (state, code)
    assert trace.shell_state(record) == (state, code)


@pytest.mark.parametrize(
    ("structure", "found"),
    [
        (None, None),
        (FOUND, True),
        ({"source": structures.SOURCE, "code": E.GEO_NO_STRUCTURE}, False),
        ({"source": structures.SOURCE, "code": E.GEO_SOURCE_HTTP}, False),
    ],
)
def test_the_footprint_on_record_is_found_not_found_or_not_asked(
    structure: dict[str, Any] | None, found: bool | None
) -> None:
    record = used(shell=SHELL) if structure is None else used(shell=SHELL, structure=structure)
    assert trace.lidar_trace([], record)["footprint_on_record"] is found


def test_the_summarys_own_code_is_kept_with_used() -> None:
    got = trace.lidar_trace([], used(code=E.GEO_LIDAR_FOOTPRINT_UNCERTAIN))
    assert (got["outcome"], got["code"]) == ("used", E.GEO_LIDAR_FOOTPRINT_UNCERTAIN)


def none(source: str) -> dict[str, Any]:
    return {"source": source, "kind": "lidar", "status": "none", "code": E.GEO_NO_LIDAR}


def test_none_failed_and_off_are_read_from_the_outcomes() -> None:
    other = {"source": "state", "kind": "current", "status": "failed", "code": E.GEO_SOURCE_HTTP}
    failed = {
        "source": noaa.SOURCE,
        "kind": "lidar",
        "status": "failed",
        "code": E.GEO_LIDAR_UNREADABLE,
    }
    cases = [
        ([other], ("off", None, None)),  # no source of kind lidar was asked
        ([], ("off", None, None)),
        ([other, none(g.LIDAR_SOURCE)], ("none", g.LIDAR_SOURCE, E.GEO_NO_LIDAR)),
        # the last source asked is the one that decided
        ([none(g.LIDAR_SOURCE), none(noaa.SOURCE)], ("none", noaa.SOURCE, E.GEO_NO_LIDAR)),
        ([none(g.LIDAR_SOURCE), failed], ("failed", noaa.SOURCE, E.GEO_LIDAR_UNREADABLE)),
        # Three sources (GEO_LIDAR_FALLBACK=noaa+usgs). None at all three: the last one asked.
        (
            [none(g.LIDAR_SOURCE), none(noaa.SOURCE), none(usgs_tiles.SOURCE)],
            ("none", usgs_tiles.SOURCE, E.GEO_NO_LIDAR),
        ),
        # A source that failed and a later one with none: not read, and the failure is named.
        # The address was not shown to have no lidar (the failed source may hold it).
        (
            [none(g.LIDAR_SOURCE), failed, none(usgs_tiles.SOURCE)],
            ("failed", noaa.SOURCE, E.GEO_LIDAR_UNREADABLE),
        ),
        # Two that failed: the last of them.
        (
            [
                none(g.LIDAR_SOURCE),
                failed,
                {**failed, "source": usgs_tiles.SOURCE, "code": E.GEO_SOURCE_TIMEOUT},
            ],
            ("failed", usgs_tiles.SOURCE, E.GEO_SOURCE_TIMEOUT),
        ),
        (
            [{**failed, "source": g.LIDAR_SOURCE, "code": E.GEO_SOURCE_TIMEOUT}],
            ("failed", g.LIDAR_SOURCE, E.GEO_SOURCE_TIMEOUT),
        ),
    ]
    for sources, (outcome, source, code) in cases:
        got = trace.lidar_trace(sources, None)
        assert (got["outcome"], got["source"], got["code"]) == (outcome, source, code), sources
        assert set(got) == KEYS
        assert (got["shell"], got["project"], got["footprint_on_record"]) == (None, None, None)


def test_a_record_wins_over_the_outcomes_and_junk_reads_as_nothing() -> None:
    # A second-source record beside the federal index's "none": used, not none.
    got = trace.lidar_trace([none(g.LIDAR_SOURCE)], used(source=noaa.SOURCE))
    assert (got["outcome"], got["source"]) == ("used", noaa.SOURCE)
    for junk in (None, "lidar", 3, {"kind": "lidar"}, [None, "x", 4]):
        assert trace.lidar_trace(junk, None)["outcome"] == "off"
    for junk in ({}, [], "x", 0):
        assert trace.lidar_trace([none(g.LIDAR_SOURCE)], junk)["outcome"] == "none"
    odd = trace.lidar_trace([], {"project": 7, "year": True, "source": "", "code": 9})
    assert (odd["project"], odd["year"], odd["source"], odd["code"]) == (
        None,
        None,
        g.LIDAR_SOURCE,
        None,
    )


def test_settings_are_written_on_the_trace_only_where_there_is_no_record() -> None:
    settings = GatherConfig().lidar_settings()
    assert trace.SETTINGS not in trace.lidar_trace([], used(), settings=settings)
    got = trace.lidar_trace([none(g.LIDAR_SOURCE)], None, settings=settings)
    assert got[trace.SETTINGS] == settings and got[trace.SETTINGS] is not settings
    assert trace.SETTINGS not in trace.lidar_trace([none(g.LIDAR_SOURCE)], None)


# --------------------------------------------------------------------------- the settings


def test_every_lidar_setting_of_the_configuration_is_recorded_by_its_name() -> None:
    """A new lidar or shell setting that is not recorded fails here."""
    # MEASURE_DRAFTS_OVERHEAD_CHECK (EVAL_REPORT 175) is recorded only while it is on, so a
    # gather made with it off stores the record as before.
    assert "MEASURE_DRAFTS_OVERHEAD_CHECK" not in GatherConfig().lidar_settings()
    # GEO_SOURCE_DATES (EVAL_REPORT 178) likewise: off in a bare configuration.
    assert "GEO_SOURCE_DATES" not in GatherConfig().lidar_settings()
    # MEASURE_DRAFTS_OVERHEAD_SEGMENTER (EVAL_REPORT 188) only while the check is on and the
    # segmenter is not the default.
    assert "MEASURE_DRAFTS_OVERHEAD_SEGMENTER" not in GatherConfig(overhead=True).lidar_settings()
    assert (
        "MEASURE_DRAFTS_OVERHEAD_SEGMENTER"
        not in GatherConfig(overhead_segmenter="sam3").lidar_settings()
    )
    # GEO_SHELL_SIDE_GRADE_RULE (EVAL_REPORT 200) only while it is not section 153's line.
    assert "GEO_SHELL_SIDE_GRADE_RULE" not in GatherConfig().lidar_settings()
    # GEO_SHELL_KEEP_BY (EVAL_REPORT 201) only while it is not the outline drawn.
    assert "GEO_SHELL_KEEP_BY" not in GatherConfig().lidar_settings()
    # GEO_SHELL_KEEP_LEFT_OUT (EVAL_REPORT 202) only while it is on.
    assert "GEO_SHELL_KEEP_LEFT_OUT" not in GatherConfig().lidar_settings()
    # GEO_SHELL_UPPER_ROOF (EVAL_REPORT 206) only while it is on.
    assert "GEO_SHELL_UPPER_ROOF" not in GatherConfig().lidar_settings()
    # GEO_SHELL_ROUGH_ROOFS (EVAL_REPORT 209) only while it is on.
    assert "GEO_SHELL_ROUGH_ROOFS" not in GatherConfig().lidar_settings()
    recorded = GatherConfig(
        overhead=True,
        source_dates=True,
        overhead_segmenter="sam3",
        shell_side_grade_rule="ramp",
        shell_keep_by="grid",
        shell_keep_left_out="flag",
        shell_upper_roof="flag",
        shell_rough_roofs="retry",
    ).lidar_settings()
    assert recorded["GEO_SHELL_SIDE_GRADE_RULE"] == "ramp"
    assert recorded["GEO_SHELL_KEEP_BY"] == "grid"
    assert recorded["GEO_SHELL_KEEP_LEFT_OUT"] == "flag"
    assert recorded["GEO_SHELL_UPPER_ROOF"] == "flag"
    assert recorded["GEO_SHELL_ROUGH_ROOFS"] == "retry"
    # by the name config.py documents: the environment variable of a Settings field
    assert all(name == name.upper() and name.lower() in Settings.model_fields for name in recorded)
    not_lidar = {"extent_m", "max_px", "history", "tolerance_pct"}  # the views and the site check
    lidar_fields = {f.name for f in fields(GatherConfig)} - not_lidar
    held_as = {
        "lidar_tile_max_mb": "lidar_tile_max_bytes",  # the one field in another unit
        "measure_drafts_overhead_check": "overhead",  # the drafts' setting, on or off here
        "measure_drafts_overhead_segmenter": "overhead_segmenter",
    }
    names = {name.lower().removeprefix("geo_") for name in recorded}
    assert {held_as.get(name, name) for name in names} == lidar_fields
    assert (
        GatherConfig(lidar_tile_max_bytes=250_000_000).lidar_settings()["GEO_LIDAR_TILE_MAX_MB"]
        == 250
    )
    assert (
        GatherConfig(lidar_tile_max_bytes=1_500_000).lidar_settings()["GEO_LIDAR_TILE_MAX_MB"]
        == 1.5
    )
    # the ones the change names: the fallback, the suffix-year rule, the area, max nodes, the
    # datum, pieces, old classes, wall planes, the outline, height reads, side grades, keep
    assert set(recorded) >= {
        "GEO_LIDAR_FALLBACK",
        "GEO_LIDAR_SUFFIX_YEAR",
        "GEO_LIDAR_AREA",
        "GEO_LIDAR_MAX_NODES",
        "GEO_LIDAR_DATUM",
        "GEO_SHELL_PIECES",
        "GEO_SHELL_OLD_CLASSES",
        "GEO_SHELL_WALL_PLANES",
        "GEO_LIDAR_OUTLINE",
        "GEO_SHELL_HEIGHT_READS",
        "GEO_SHELL_SIDE_GRADES",
        "GEO_SHELL_KEEP",
    }


def test_the_settings_recorded_are_the_deployments_own() -> None:
    settings = Settings(_env_file=None, basis_env="test")  # type: ignore[call-arg]
    recorded = GatherConfig.of(settings).lidar_settings()
    assert recorded == {name: getattr(settings, name.lower()) for name in recorded}
    changed = settings.model_copy(
        update={
            "geo_lidar_fallback": "off",
            "geo_shell_keep": "off",
            "geo_shell_height_reads": 3,
            "geo_lidar_suffix_year": False,
            "geo_lidar_max_nodes": 7,
        }
    )
    got = GatherConfig.of(changed).lidar_settings()
    assert {k: v for k, v in got.items() if v != recorded[k]} == {
        "GEO_LIDAR_FALLBACK": "off",
        "GEO_SHELL_KEEP": "off",
        "GEO_SHELL_HEIGHT_READS": 3,
        "GEO_LIDAR_SUFFIX_YEAR": False,
        "GEO_LIDAR_MAX_NODES": 7,
    }


# --------------------------------------------------------------------------- the gatherer


async def gathered(
    tmp_path: Path, config: GatherConfig
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """``(the stored lidar record, the completed event's lidar member)``."""
    router = servers()
    router.on("USA_Structures_View", {"features": [feature(HOUSE)]})
    store, gatherer, gid, _ = setup(tmp_path, router, config, no_parcel_layer())
    assert await gatherer.run(gid) == "succeeded"
    (event,) = [detail for name, detail in store.events if name == "geo.completed"]
    return store.finished[gid]["lidar"], event["lidar"]


ON = GatherConfig(
    **BASE, structure=True, lidar_fallback="noaa", shell_height_reads=3, shell_keep="larger"
)


async def test_a_gather_that_used_the_lidar_stores_its_settings_with_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, federal=True)
    stored, event = await gathered(tmp_path, ON)
    assert stored is not None
    # every setting, the ones that changed nothing included: GEO_SHELL_KEEP=larger did not
    # fire on this roof (no kept_to_footprint) and is still on the record
    assert stored[trace.SETTINGS] == ON.lidar_settings()
    assert stored[trace.SETTINGS]["GEO_SHELL_KEEP"] == "larger"
    assert "kept_to_footprint" not in stored["shell"]
    assert event == {
        "outcome": "used",
        "source": g.LIDAR_SOURCE,
        "project": "P_2018",
        "year": 2018,
        "code": None,
        "shell": "drafted",
        "shell_code": None,
        "footprint_on_record": True,
    }


async def test_the_second_source_is_named_on_the_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch)
    stored, event = await gathered(tmp_path, ON)
    assert stored is not None and stored[trace.SETTINGS]["GEO_LIDAR_FALLBACK"] == "noaa"
    assert (event["outcome"], event["source"], event["project"], event["year"]) == (
        "used",
        noaa.SOURCE,
        NAME,
        2015,
    )


async def test_no_lidar_at_the_point_says_which_source_was_asked_last_and_under_what(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, second="none")
    for config, source in ((ON, noaa.SOURCE), (GatherConfig(**BASE, structure=True), "federal")):
        stored, event = await gathered(tmp_path, config)
        assert stored is None
        assert (event["outcome"], event["code"]) == ("none", E.GEO_NO_LIDAR)
        assert event["source"] == (g.LIDAR_SOURCE if source == "federal" else source)
        # no record to carry them: the event does, so "none" under the fallback and "none"
        # without it can be told apart
        assert event[trace.SETTINGS] == config.lidar_settings()


async def test_a_lidar_read_that_failed_is_failed_with_its_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, second="fails")
    stored, event = await gathered(tmp_path, ON)
    assert stored is None
    assert (event["outcome"], event["source"], event["code"]) == (
        "failed",
        noaa.SOURCE,
        E.GEO_LIDAR_UNREADABLE,
    )

    async def broken(*_a: Any, **_kw: Any) -> Any:
        raise SourceError(E.GEO_SOURCE_TIMEOUT, "no answer")

    monkeypatch.setattr(lidar, "summarize", broken)
    stored, event = await gathered(tmp_path, ON)
    assert stored is None
    assert (event["outcome"], event["source"], event["code"]) == (
        "failed",
        g.LIDAR_SOURCE,
        E.GEO_SOURCE_TIMEOUT,
    )


async def test_a_gather_that_did_not_ask_is_off(tmp_path: Path) -> None:
    off = GatherConfig(extent_m=9.6, max_px=64, history=False, lidar=False)
    stored, event = await gathered(tmp_path, off)
    assert stored is None and event["outcome"] == "off"
    assert event[trace.SETTINGS]["GEO_LIDAR"] is False
    assert {
        k: v for k, v in event.items() if k not in ("outcome", trace.SETTINGS)
    } == dict.fromkeys(KEYS - {"outcome"})


async def test_the_shell_off_and_the_shell_unread_are_told_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, federal=True)
    no_shell = GatherConfig(extent_m=9.6, max_px=64, history=False, lidar=True, shell=False)
    stored, event = await gathered(tmp_path, no_shell)
    assert stored is not None and "shell" not in stored
    assert stored[trace.SETTINGS]["GEO_SHELL"] is False
    assert (event["outcome"], event["shell"], event["footprint_on_record"]) == ("used", "off", None)

    async def unreadable(*_a: Any, **_kw: Any) -> Any:
        raise SourceError(E.GEO_LIDAR_UNREADABLE, "bad tile")

    monkeypatch.setattr("basis.geo.shell.read_points", unreadable)
    stored, event = await gathered(tmp_path, ON)
    assert stored is not None and stored["shell"]["code"] == E.GEO_LIDAR_UNREADABLE
    assert (event["shell"], event["shell_code"]) == ("unread", E.GEO_LIDAR_UNREADABLE)
