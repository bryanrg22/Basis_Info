"""The outside rows drafted from the aerial 3D surface where there is no lidar (EVAL_REPORT 176,
``MEASURE_DRAFTS_EARTH``, off by default).

About 2 % of US addresses have no lidar after the extra sources (EVAL_REPORT 130, 155, 163);
since section 169 their roof, siding and gutter rows wait for the engineer. With the setting
on, a study with no lidar shell whose property capture read the surface's heights round the
pin (``CAPTURE_EARTH_SURFACE``, :mod:`basis.capture.surface`) has them drafted from that
surface instead (:func:`basis.geo.earth_surface.derive`): the same rows, the same review and
verification as a lidar draft (:func:`basis.domain.measure_drafts.exterior_drafts` with
:data:`EARTH`), saying they came from the aerial surface, with the error section 176 measured.

What it drafts, and only from what it read: the roof (the raised surface's outline at the
eave, times the fitted roof's slope factor), the siding (the walls 18 in inside it, times the
fitted eave height, less the openings share) and the gutters (the outline's edges a gable or
hip roof slopes to). A part it could not read (a roof no simple shape fits, a flat roof's
gutters) waits for the engineer with the reason; a building it could not find drafts nothing.
A building kept to the footprint on record (a crown or a neighbour's roof joined to it) says so
on every row, as a lidar draft does (``kept_to_footprint``).
The lawn is not drafted (nothing measures it).

A lidar shell always wins: this is used only where :func:`basis.activities.draft_inputs.
exterior_choice` found none. Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal

from basis.domain import measure_drafts as md
from basis.domain.measurements import Derived
from basis.geo import source_dates
from basis.geo.earth_surface import EarthShell

DRAWN_BY: Final = "model:earth-surface@v1"
#: The takeoff input naming the capture the surface was read in.
SOURCE_KEY: Final = "capture_id"
EarthMode = Literal["off", "no_lidar", "no_shell"]
#: The setting's name on every drafted row (EVAL_REPORT 161's rule: the settings a row was
#: drafted under travel with it).
SETTING: Final = "MEASURE_DRAFTS_EARTH"

# The method's measured mean absolute error per drafted row, in percent, with the section that
# measured it: EVAL_REPORT 176, the surface read on the typed-address houses against their
# lidar drafts (no house there has both drawings and a surface read; see the section).
# EVAL_REPORT 176.10: the larger of the mean absolute error on every drafted house with a
# reference (drawings, else the lidar) and on the houses held out from the method's development.
EARTH_ERROR_PCT: Final[dict[str, tuple[Decimal, str]]] = {
    "siding": (Decimal("18.1"), "EVAL_REPORT 176.10: wall face, two held-out houses (six: 14.5)"),
    "roof": (Decimal("17.4"), "EVAL_REPORT 176.10: roof surface, two held-out houses (five: 8.8)"),
    "gutter": (Decimal("11.3"), "EVAL_REPORT 176.10: gutter, two held-out houses (five: 8.5)"),
}

EARTH: Final = md.DraftMethod(
    drawn_by=DRAWN_BY,
    words="the aerial 3D surface",
    errors=EARTH_ERROR_PCT,
    pixel_size_m=0.6,  # the grid's spacing (basis.capture.surface.STEP_M)
    assumptions={
        "siding": (
            "walls: the aerial 3D surface's roof outline less an 18 in overhang",
            "wall height: the fitted roof's eave above the ground round the house; 15% "
            "openings; gable ends not added",
        ),
        "roof": (
            "roof surface: the outline's plan area x the slope of a gable, hip or flat roof "
            "fitted to the surface's heights (one to each wing of an L or a T)",
        ),
        "gutter": ("gutters on the outline's edges the fitted roof slopes down to",),
    },
    source_key=SOURCE_KEY,
)


@dataclass(frozen=True, slots=True)
class EarthSource:
    """The surface a study's outside rows are drafted from: the capture that read it, when,
    and what :func:`basis.geo.earth_surface.derive` read from it."""

    capture_id: str
    captured_on: str | None  # the capture's date, ISO
    shell: EarthShell
    #: The building footprint on record at the pin (the newest gather's ``structure``), for
    #: the size and shape checks; None when there is none.
    structure: Mapping[str, Any] | None = None
    #: When the sources the drafts stand on were captured (EVAL_REPORT 178): the Google Earth
    #: imagery the views show, and the footprint on record's picture where it is dated;
    #: written on every drafted row as a lidar draft's are.
    dates: tuple[source_dates.Captured, ...] = ()

    @property
    def text(self) -> str:
        when = f" ({self.captured_on})" if self.captured_on else ""
        return f"aerial 3D surface{when}, property capture {self.capture_id}"


def shell_record(shell: EarthShell) -> dict[str, Any]:
    """The surface's read in the lidar shell's record shape (the keys
    :func:`~basis.domain.measure_drafts.exterior_drafts` reads): the eaves as edges, the
    refusals by part, never cut (a building at the grid's edge is refused whole)."""
    rec = shell.record()
    return {
        **rec,
        "eave_main_m": shell.eave_m,
        "edges": [{"kind": "eave", "start": a, "end": b} for a, b in shell.eaves],
        "reaches_box_edge": False,
    }


def as_shell_source(source: EarthSource) -> md.ShellSource:
    return md.ShellSource(
        gather_id=source.capture_id,
        project=None,
        year=None,
        shell=shell_record(source.shell),
        structure=source.structure,
        dates=source.dates,
        described=source.text,
    )


def earth_drafts(
    source: EarthSource,
    replaced: Mapping[str, Derived],
    missing: Mapping[str, str],
    *,
    mode: EarthMode,
    size_check: md.SizeCheck = "off",
    shape_check: md.ShapeCheck = "off",
) -> tuple[dict[str, md.Draft], dict[str, str], dict[str, str]]:
    """``(drafts by label, why each label was not drafted, the settings in force)``. The
    lidar's cut-roof rule does not arise (a building the grid cuts is refused whole) and there
    are no re-reads of the wall height, so the rows record ``refuse`` and ``eave`` for those:
    what was applied. The size and shape checks against the footprint on record apply as to a
    lidar draft."""
    settings = {SETTING: mode}
    drafts, skipped = md.exterior_drafts(
        as_shell_source(source),
        replaced,
        missing,
        cut_roof="refuse",
        size_check=size_check,
        wall_height="eave",
        shape_check=shape_check,
        method=EARTH,
        settings=settings,
    )
    in_force = {**md.draft_settings("refuse", size_check, "eave", shape_check), **settings}
    return drafts, skipped, in_force


__all__ = [
    "DRAWN_BY",
    "EARTH",
    "EARTH_ERROR_PCT",
    "SETTING",
    "EarthMode",
    "EarthSource",
    "as_shell_source",
    "earth_drafts",
    "shell_record",
]
