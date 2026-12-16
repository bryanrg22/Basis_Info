"""What a gather's stored record says about its lidar, in a few words (EVAL_REPORT 161).

One reading of ``geo_gathers.sources`` and ``geo_gathers.lidar`` (:mod:`basis.geo.gather`), used
by everything that has to say which lidar a study's measurements stand on: the ``geo.completed``
timeline event (:mod:`basis.geo.pg_store`), the exterior drafts' choice of a shell
(:mod:`basis.activities.draft_inputs`) and the operators' list across studies
(``GET /v1/ops/measure-sources``). Pure, and it reads a record made before this module as it
reads a new one: nothing here needs a key an older gather did not store.

``outcome`` is what the gather distinguishes:

* ``used``: a lidar record was stored (``source`` the federal index's id, or the second or
  third source's where the ones before it had none, ``GEO_LIDAR_FALLBACK``);
* ``none``: every source asked has no lidar at the point (``source`` the last one asked,
  ``code`` ``GEO_NO_LIDAR``);
* ``failed``: a source could not be read and none after it gave lidar (``source`` and ``code``
  the failure's, the last where more than one failed; it is also an incident and a
  ``geo.source_failed`` event). A source that failed followed by one with none is ``failed``,
  not ``none``: the address was not shown to have no lidar;
* ``off``: the gather did not ask (``GEO_LIDAR`` off): no source of kind ``lidar`` is in its
  outcomes.

``shell`` (only with ``used``): ``drafted`` (a building shell with no part refused),
``refused`` (a shell with a part refused: ``shell_code`` is the first refusal's code),
``unread`` (the points could not be read for it: ``shell_code`` says why) or ``off``
(``GEO_SHELL`` off: no shell beside the summary). ``footprint_on_record``: whether the building
footprint on record was found at the pin (``GEO_STRUCTURE``), null when it was not asked.
``captured`` (only with ``used``, and only where the record stores one): when the survey was
flown (``GEO_SOURCE_DATES``, :mod:`basis.geo.source_dates`, EVAL_REPORT 178); absent for a record
made without it, so its outcome and timeline event are what they were.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal

from basis.geo import source_dates

#: The federal lidar index's id in a gather's outcomes (and the default ``source`` of a lidar
#: record, which names its source only when it is another one).
FEDERAL_LIDAR_SOURCE: Final = "us-3dep-lidar"
LIDAR_KIND: Final = "lidar"
SETTINGS: Final = "settings"  # the member of a lidar record holding the settings in force

Outcome = Literal["used", "none", "failed", "off"]
ShellState = Literal["drafted", "refused", "unread", "off"]


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _year(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def lidar_outcomes(sources: Any) -> list[Mapping[str, Any]]:
    """The gather's outcomes of kind ``lidar``, in the order the sources were asked."""
    if not isinstance(sources, Sequence) or isinstance(sources, str | bytes):
        return []
    return [o for o in sources if isinstance(o, Mapping) and o.get("kind") == LIDAR_KIND]


def shell_state(lidar: Mapping[str, Any]) -> tuple[ShellState, str | None]:
    """``(state, code)`` of the shell stored beside a lidar summary (module doc)."""
    shell = lidar.get("shell")
    if not isinstance(shell, Mapping):
        return "off", None
    code = _text(shell.get("code"))
    if shell.get("method") is None:
        return "unread", code
    return ("drafted", None) if code is None else ("refused", code)


def footprint_on_record(lidar: Mapping[str, Any]) -> bool | None:
    """Whether the footprint on record was found at the pin; None when no gather asked. A
    record of one found has its ``outline``; one of none found, or of a source that failed,
    has a ``code`` and no outline (:meth:`basis.geo.gather.Gatherer._structure`)."""
    structure = lidar.get("structure")
    if not isinstance(structure, Mapping):
        return None
    return isinstance(structure.get("outline"), list)


def captured(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """The stored ``captured`` of a lidar record, as stored where it reads as a date
    (:func:`basis.geo.source_dates.from_record`); None for a record without one."""
    found = source_dates.from_record(record.get("captured"))
    return None if found is None else found.record()


def lidar_trace(
    sources: Any, lidar: Any, *, settings: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The lidar outcome of one finished gather (module doc), JSON-ready, always with the same
    keys. ``settings``: the lidar settings in force (:meth:`GatherConfig.lidar_settings`),
    written here only when the gather stored no lidar record: a record carries its own."""
    out: dict[str, Any] = {
        "outcome": "off",
        "source": None,
        "project": None,
        "year": None,
        "code": None,
        "shell": None,
        "shell_code": None,
        "footprint_on_record": None,
    }
    if isinstance(lidar, Mapping) and lidar:
        state, shell_code = shell_state(lidar)
        out.update(
            outcome="used",
            source=_text(lidar.get("source")) or FEDERAL_LIDAR_SOURCE,
            project=_text(lidar.get("project")),
            year=_year(lidar.get("year")),
            code=_text(lidar.get("code")),
            shell=state,
            shell_code=shell_code,
            footprint_on_record=footprint_on_record(lidar),
        )
        if (dated := captured(lidar)) is not None:
            out["captured"] = dated
        return out
    asked = lidar_outcomes(sources)
    if asked:
        # One source that could not be read is enough to say the lidar was not read: a
        # later source with none does not show the address has none (the failed one may).
        unread = [o for o in asked if o.get("status") != "none"]
        said = unread[-1] if unread else asked[-1]
        out.update(
            outcome="failed" if unread else "none",
            source=_text(said.get("source")),
            code=_text(said.get("code")),
        )
    if settings is not None:
        out[SETTINGS] = dict(settings)
    return out


__all__ = [
    "FEDERAL_LIDAR_SOURCE",
    "LIDAR_KIND",
    "SETTINGS",
    "captured",
    "footprint_on_record",
    "lidar_outcomes",
    "lidar_trace",
    "shell_state",
]
