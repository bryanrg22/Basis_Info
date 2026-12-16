"""When each outside source a measurement stands on was captured (EVAL_REPORT 178;
``GEO_SOURCE_DATES``).

Every source Basis measures a house from was captured on some day: the lidar flown, the
overhead picture photographed, the footprint on record digitised from a picture of some date.
A building changed between them (an addition, a new house on an empty lot) shows as a
disagreement only if the dates are on the record. This module states one source's date as
precisely as the source allows, with how it was known, and never guesses one:

* ``precision``: ``day`` (one day), ``range`` (a first and a last day: a survey flown over
  weeks, or the days the points over the house were flown), ``year`` (only the year is known)
  or ``unknown``;
* ``how``: ``data`` (read from the data itself: the GPS time of the lidar points over the
  house), ``published`` (the source's own metadata for the place: the 3DEP work unit's
  collection dates, NOAA's catalogue, an image catalogue's acquisition date, the footprint
  layer's image date), ``name`` (a year in the survey's or the layer's name: the weakest) or
  ``unknown`` (``note`` says why);
* ``note``: in words, how it was known or why it is not.

The standards each reader follows (EVAL_REPORT 178.1):

* **Lidar point GPS time** (ASPRS LAS 1.4, the global encoding's bit 0): each point carries
  the time it was measured, as *adjusted standard GPS time* (seconds since the GPS epoch,
  1980-01-06 00:00:00, minus 10^9) or, in older files, *GPS week seconds* (0 to 604,800,
  which do not say which week). USGS's Lidar Base Specification has required adjusted
  standard time since its first edition. The Entwine tiles Basis reads keep each point's time
  but write the header bit as 0 whatever the source was (seen on every tile read), so the kind
  of time is told from the values: every time inside one week's seconds is week time (the
  date is then unknown, and so is a survey flown in the one week of September 2011 whose
  adjusted times fall in the same span); otherwise adjusted, and a date after today read that
  way is tried as standard time (no 10^9 taken off) before it is refused. The leap seconds
  GPS time runs ahead of UTC by are taken off, and the day is the local solar day at the
  house (UTC plus the longitude's hours), so a flight in the American evening is not dated
  the next day. Days holding under :data:`MIN_DAY_SHARE` of the points are left out as
  strays, and counted.
* **3DEP Work unit Extent Spatial Metadata (WESM)**: ``collect_start`` and ``collect_end``,
  the first and last day data were collected for the work unit (USGS's WESM data dictionary).
  The work unit is the one at the pin whose name is the survey's (the Entwine tiles' names
  are the work unit's or the USGS staging folder's), else the one whose collection window
  holds the days the points were flown (said so: ``matched_by``).
* **NOAA Digital Coast**: the STAC catalogue's ``start_datetime`` and ``end_datetime`` per
  survey (``noaa_dates.json``); a survey with only ``datetime`` has one day, except January 1,
  which the catalogue uses for a year it has no day for (stated as the year).
* **Image catalogues** (NAIP and the state orthophotos): the catalogue item at the point,
  its date field (``acquisition_date``, ``date``) or, for NAIP, the acquisition day in the
  quarter-quad's file name (``m_<quad>_<quarter>_<zone>_<res>_<YYYYMMDD>[_<processed>]``,
  USDA FPAC's naming). A source with neither is dated by the year the registry gives it.
* **USA Structures**: ``IMAGE_DATE``, the date of the picture the footprint was drawn on.

Pure, except :func:`work_unit_window`, which asks the 3DEP index once (a failure is a date
unknown with the reason, never a failed gather).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

import numpy as np
from numpy.typing import NDArray

Precision = Literal["day", "range", "year", "unknown"]
How = Literal["data", "published", "name", "unknown"]

GPS_EPOCH: Final = datetime(1980, 1, 6, tzinfo=UTC)
WEEK_S: Final = 604_800.0
ADJUSTED_OFFSET_S: Final = 1e9
#: GPS time minus UTC from each date on (the leap seconds since the GPS epoch; IERS Bulletin C).
LEAP_SECONDS: Final[tuple[tuple[date, int], ...]] = (
    (date(1981, 7, 1), 1),
    (date(1982, 7, 1), 2),
    (date(1983, 7, 1), 3),
    (date(1985, 7, 1), 4),
    (date(1988, 1, 1), 5),
    (date(1990, 1, 1), 6),
    (date(1991, 1, 1), 7),
    (date(1992, 7, 1), 8),
    (date(1993, 7, 1), 9),
    (date(1994, 7, 1), 10),
    (date(1996, 1, 1), 11),
    (date(1997, 7, 1), 12),
    (date(1999, 1, 1), 13),
    (date(2006, 1, 1), 14),
    (date(2009, 1, 1), 15),
    (date(2012, 7, 1), 16),
    (date(2015, 7, 1), 17),
    (date(2017, 1, 1), 18),
)
#: No airborne lidar a house is measured from is older than this (the first state-wide
#: surveys date from the late 1990s; the NOAA catalogue's oldest is 1996).
EARLIEST: Final = date(1993, 1, 1)
#: A day holding fewer of the points than this share is a stray (a point with a bad time),
#: left out of the days flown and counted.
MIN_DAY_SHARE: Final = 0.01
DAY_S: Final = 86_400.0

LIDAR: Final = "lidar survey"
OVERHEAD: Final = "overhead picture"
FOOTPRINT: Final = "footprint on record"
EARTH: Final = "Google Earth imagery"
STREET: Final = "Street View panorama"
PARCEL: Final = "parcel record"


@dataclass(frozen=True, slots=True)
class Captured:
    """One source's capture date (module doc). ``start`` and ``end`` are equal for a day,
    the first and the last of the year for a year, None for unknown."""

    source: str
    what: str
    start: date | None
    end: date | None
    precision: Precision
    how: How
    note: str

    @property
    def years(self) -> tuple[int, int] | None:
        if self.start is None or self.end is None:
            return None
        return self.start.year, self.end.year

    @property
    def text(self) -> str:
        """The date in a few words: ``2020-04-18``, ``2020-04-15 to 2020-12-05``, ``2017``
        or ``unknown``."""
        if self.start is None or self.end is None:
            return "unknown"
        if self.precision == "year":
            first, last = self.start.year, self.end.year
            return str(first) if first == last else f"{first} to {last}"
        if self.start == self.end:
            return self.start.isoformat()
        return f"{self.start.isoformat()} to {self.end.isoformat()}"

    def record(self) -> dict[str, Any]:
        """JSON-ready, the shape every stored date has (``start`` and ``end`` ISO dates)."""
        return {
            "source": self.source,
            "what": self.what,
            "start": None if self.start is None else self.start.isoformat(),
            "end": None if self.end is None else self.end.isoformat(),
            "precision": self.precision,
            "how": self.how,
            "note": self.note,
        }


def unknown(source: str, what: str, why: str) -> Captured:
    return Captured(source, what, None, None, "unknown", "unknown", why)


def day(source: str, what: str, on: date, how: How, note: str) -> Captured:
    return Captured(source, what, on, on, "day", how, note)


def span(source: str, what: str, first: date, last: date, how: How, note: str) -> Captured:
    """A day where ``first`` is ``last``, else a range (the two put in order)."""
    first, last = min(first, last), max(first, last)
    return Captured(source, what, first, last, "day" if first == last else "range", how, note)


def year(
    source: str, what: str, first: int, how: How, note: str, last: int | None = None
) -> Captured:
    last = first if last is None else last
    return Captured(source, what, date(first, 1, 1), date(last, 12, 31), "year", how, note)


def _iso(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def from_record(value: Any) -> Captured | None:
    """A stored date read back; None for anything that is not one (a record made before
    dates were stored, a malformed one)."""
    if not isinstance(value, Mapping):
        return None
    precision, how = value.get("precision"), value.get("how")
    if precision not in ("day", "range", "year", "unknown") or how not in (
        "data",
        "published",
        "name",
        "unknown",
    ):
        return None
    start, end = _iso(value.get("start")), _iso(value.get("end"))
    if precision != "unknown" and (start is None or end is None or start > end):
        return None
    return Captured(
        str(value.get("source") or ""),
        str(value.get("what") or ""),
        None if precision == "unknown" else start,
        None if precision == "unknown" else end,
        precision,
        how,
        str(value.get("note") or ""),
    )


def ms_date(value: Any) -> date | None:
    """An ArcGIS date (milliseconds since 1970, UTC) as a date; None for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, UTC).date()
    except (OverflowError, OSError, ValueError):
        return None


# ------------------------------------------------------------------ lidar: the points' GPS time


@dataclass(frozen=True, slots=True)
class Flown:
    """The days the points over the house were flown, read from their GPS time."""

    first: date | None
    last: date | None
    days: tuple[tuple[str, int], ...]  # (ISO day, points) for every day kept
    points: int  # the points read
    strays: int  # points on days left out (under MIN_DAY_SHARE)
    time: Literal["adjusted", "standard", "week", "none", "implausible"]
    over: Literal["building", "area"]
    note: str

    def record(self) -> dict[str, Any]:
        return {
            "first": None if self.first is None else self.first.isoformat(),
            "last": None if self.last is None else self.last.isoformat(),
            "days": [list(d) for d in self.days],
            "points": self.points,
            "strays": self.strays,
            "time": self.time,
            "over": self.over,
            "note": self.note,
        }


def leap_seconds(on: date) -> int:
    """GPS time minus UTC on ``on`` (0 before the first leap second after the epoch)."""
    out = 0
    for since, value in LEAP_SECONDS:
        if on >= since:
            out = value
    return out


def _days(seconds_since_epoch: NDArray[np.float64], lon: float) -> NDArray[np.int64]:
    """Whole days since the GPS epoch, of the local solar day at ``lon`` (UTC plus
    ``lon / 15`` hours), the leap seconds taken off (the latest table entry before each)."""
    leap = np.zeros(seconds_since_epoch.shape)
    for since, value in LEAP_SECONDS:
        at = (datetime(since.year, since.month, since.day, tzinfo=UTC) - GPS_EPOCH).total_seconds()
        leap = np.where(seconds_since_epoch >= at + value, value, leap)
    local = seconds_since_epoch - leap + lon / 15.0 * 3600.0
    return np.floor(local / DAY_S).astype(np.int64)


def flown_days(
    gps_time: NDArray[np.float64] | None,
    *,
    lon: float,
    today: date,
    over: Literal["building", "area"] = "area",
) -> Flown:
    """The days the points were flown (module doc). Never raises: no time, week time or
    times that make no date between :data:`EARLIEST` and ``today`` give no day and say why."""

    def none(kind: Literal["week", "none", "implausible"], n: int, why: str) -> Flown:
        return Flown(None, None, (), n, 0, kind, over, why)

    if gps_time is None:
        return none("none", 0, "the points carry no GPS time")
    t = np.asarray(gps_time, dtype=np.float64)
    t = t[np.isfinite(t)]
    n = int(t.size)
    if n == 0:
        return none("none", 0, "no point with a GPS time over the house")
    in_week = (t >= 0) & (t <= WEEK_S)
    if in_week.all():
        return none(
            "week",
            n,
            "the points carry GPS week seconds, which do not say which week they were flown",
        )
    left_out = int(in_week.sum())
    t = t[~in_week]
    lo = (EARLIEST - GPS_EPOCH.date()).days
    hi = (today + timedelta(days=1) - GPS_EPOCH.date()).days
    kind: Literal["adjusted", "standard"] = "adjusted"
    days = _days(t + ADJUSTED_OFFSET_S, lon)
    if np.median(days) > hi:
        kind, days = "standard", _days(t, lon)
    plausible = (days >= lo) & (days <= hi)
    if not plausible.any():
        return none(
            "implausible",
            n,
            f"the points' GPS times give no date between {EARLIEST.year} and today",
        )
    days = days[plausible]
    counts = np.bincount(days - days.min())
    keep = np.nonzero(counts >= max(1, MIN_DAY_SHARE * days.size))[0]
    kept = [(int(k) + int(days.min()), int(counts[k])) for k in keep]
    strays = int(days.size - sum(c for _, c in kept)) + int((~plausible).sum()) + left_out
    on = [(GPS_EPOCH.date() + timedelta(days=d), c) for d, c in kept]
    first, last = on[0][0], on[-1][0]
    words = "adjusted standard GPS time" if kind == "adjusted" else "standard GPS time"
    where = "over the building" if over == "building" else "over the area read"
    count = "one day" if len(on) == 1 else f"{len(on)} days"
    note = f"read from the GPS time ({words}) of {n:,} points {where}: flown on {count}"
    if strays:
        note += f" ({strays:,} points with other times left out)"
    return Flown(
        first,
        last,
        tuple((d.isoformat(), c) for d, c in on),
        n,
        strays,
        kind,
        over,
        note,
    )


def points_over(
    x: NDArray[np.float64],
    y: NDArray[np.float64],
    box: Sequence[float],
    outline_mercator: Sequence[tuple[float, float]] | None,
) -> tuple[NDArray[np.bool_], Literal["building", "area"]]:
    """The points to date: those inside the building's outline box (Mercator) where a
    building was found and holds points, else those in the area read."""
    x0, y0, x1, y1 = box
    area = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    if outline_mercator:
        xs = [p[0] for p in outline_mercator]
        ys = [p[1] for p in outline_mercator]
        on = area & (x >= min(xs)) & (x <= max(xs)) & (y >= min(ys)) & (y <= max(ys))
        if on.any():
            return on, "building"
    return area, "area"


def flown_captured(source: str, flown: Flown) -> Captured:
    if flown.first is None or flown.last is None:
        return unknown(source, LIDAR, flown.note)
    return span(source, LIDAR, flown.first, flown.last, "data", flown.note)


# ------------------------------------------------------------------ lidar: published windows

_PREFIX: Final = re.compile(r"^(?:USGS_LPC_|USGS_Lidar_Point_Cloud_)", re.IGNORECASE)
_LAS_SUFFIX: Final = re.compile(r"_LAS_\d{4}$", re.IGNORECASE)


def normal_name(name: str) -> str:
    """A survey's name as the 3DEP index names its work unit: the staging folder's
    ``USGS_LPC_`` prefix and ``_LAS_<year>`` suffix dropped, lower case."""
    return _LAS_SUFFIX.sub("", _PREFIX.sub("", name.strip())).lower()


@dataclass(frozen=True, slots=True)
class WorkUnit:
    name: str
    project: str
    link: str
    start: date | None
    end: date | None

    def names(self) -> set[str]:
        tail = self.link.rstrip("/").rsplit("/", 1)[-1] if self.link else ""
        return {normal_name(n) for n in (self.name, tail) if n}


def work_units_of(document: Any) -> list[WorkUnit]:
    """The work units in a 3DEP index answer (``features[].attributes``); malformed entries
    are passed over."""
    if not isinstance(document, Mapping) or not isinstance(document.get("features"), list):
        return []
    out: list[WorkUnit] = []
    for feature in document["features"]:
        attrs = feature.get("attributes") if isinstance(feature, Mapping) else None
        if not isinstance(attrs, Mapping) or not isinstance(attrs.get("workunit"), str):
            continue
        out.append(
            WorkUnit(
                str(attrs["workunit"]),
                str(attrs.get("project") or ""),
                str(attrs.get("lpc_link") or ""),
                ms_date(attrs.get("collect_start")),
                ms_date(attrs.get("collect_end")),
            )
        )
    return out


def match_work_unit(
    units: Sequence[WorkUnit], survey: str, flown: Flown | None
) -> tuple[WorkUnit, Literal["name", "date"]] | None:
    """The work unit a survey's points came from: the one named as the survey is, else the
    only one whose collection window holds every day the points were flown."""
    wanted = normal_name(survey)
    named = [u for u in units if wanted and wanted in u.names()]
    if named:
        return named[0], "name"
    if flown is None or flown.first is None or flown.last is None:
        return None
    holding = [
        u
        for u in units
        if u.start is not None
        and u.end is not None
        and u.start <= flown.first
        and flown.last <= u.end
    ]
    return (holding[0], "date") if len(holding) == 1 else None


def window_captured(source: str, unit: WorkUnit, matched_by: str) -> Captured:
    by = {
        "name": "named as the survey",
        "date": "whose window holds the days flown",
        "read": "whose tiles were read",
    }.get(matched_by, matched_by)
    if unit.start is None:
        return unknown(
            source, LIDAR, f"the 3DEP work unit {unit.name} ({by}) publishes no collection dates"
        )
    return span(
        source,
        LIDAR,
        unit.start,
        unit.end or unit.start,
        "published",
        f"the collection dates USGS publishes for work unit {unit.name} ({by}; WESM)",
    )


async def work_unit_window(
    client: Any, lon: float, lat: float, survey: str, flown: Flown | None, source: str
) -> tuple[Captured, str | None]:
    """The published collection window of the 3DEP work unit a federal survey's points came
    from, asked of the 3DEP index at the pin (one request, the index the third lidar source
    uses), and the work unit's name. A failed request or no match is a date unknown with the
    reason: it never fails the gather."""
    from basis.geo.http import SourceError
    from basis.geo.usgs_tiles import INDEX_URL

    try:
        fetched = await client.get(
            INDEX_URL,
            {
                "geometry": f"{lon},{lat}",
                "geometryType": "esriGeometryPoint",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "workunit,project,lpc_link,collect_start,collect_end",
                "returnGeometry": "false",
                "f": "json",
            },
        )
        document = fetched.json()
    except SourceError as exc:
        return unknown(source, LIDAR, f"the 3DEP index could not be read ({exc.code})"), None
    except ValueError:
        return unknown(source, LIDAR, "the 3DEP index did not answer in JSON"), None
    if not isinstance(document, Mapping) or "error" in document:
        return unknown(source, LIDAR, "the 3DEP index answered with an error"), None
    units = work_units_of(document)
    if not units:
        return unknown(source, LIDAR, "the 3DEP index lists no work unit at the pin"), None
    matched = match_work_unit(units, survey, flown)
    if matched is None:
        return (
            unknown(
                source,
                LIDAR,
                f"none of the {len(units)} 3DEP work units at the pin is named as the survey "
                f"({survey}) or holds the days flown alone",
            ),
            None,
        )
    unit, by = matched
    return window_captured(source, unit, by), unit.name


_TITLE_YEAR: Final = re.compile(r"(?<![\d])((?:19|20)\d\d)(?![\d])")


def title_year(name: str) -> int | None:
    """The first year in a NOAA survey's stored name (``NOAA 9079: 2017 USFS Lidar: ...``),
    read after the id; None when its title has none."""
    title = name.split(":", 1)[1] if ":" in name else ""
    found = _TITLE_YEAR.search(title)
    return int(found.group(1)) if found else None


def name_captured(source: str, name: str, name_year: int | None) -> Captured:
    if name_year is None:
        return unknown(source, LIDAR, f"the survey's name ({name}) carries no year")
    return year(source, LIDAR, name_year, "name", f"the year in the survey's name ({name})")


def lidar_record(
    source: str,
    flown: Flown | None,
    published: Captured | None,
    named: Captured,
    work_unit: str | None = None,
) -> dict[str, Any]:
    """What a lidar record stores of its dates: ``captured``, the most direct date known
    (:func:`best`), and ``dates``, each way it was known: ``points`` (the days flown, with the
    reading's detail as ``flown``), ``published`` (the work unit's or the catalogue's window;
    null where the source publishes none Basis reads), ``name`` (the year in the name), the
    ``work_unit`` matched and ``disagrees`` (:func:`disagreement`)."""
    points = (
        flown_captured(source, flown)
        if flown is not None
        else unknown(source, LIDAR, "the points' GPS time was not read")
    )
    chosen = best(points, published, named) or points
    return {
        "captured": chosen.record(),
        "dates": {
            "points": {**points.record(), "flown": None if flown is None else flown.record()},
            "published": None if published is None else published.record(),
            "name": named.record(),
            "work_unit": work_unit,
            "disagrees": disagreement(
                points if points.start is not None else None, published, named
            ),
        },
    }


def best(*candidates: Captured | None) -> Captured | None:
    """The most direct of the dates given: read from the data, then published, then a name;
    an unknown only when nothing else is known (the first unknown's reason)."""
    order = {"data": 0, "published": 1, "name": 2, "unknown": 3}
    given = [c for c in candidates if c is not None]
    if not given:
        return None
    return min(given, key=lambda c: order[c.how])


def disagreement(
    points: Captured | None, window: Captured | None, named: Captured | None
) -> str | None:
    """Words where the dates of one lidar survey disagree: the days flown outside the work
    unit's published window, or the name's year not the year flown."""
    notes: list[str] = []
    if (
        points is not None
        and window is not None
        and points.start is not None
        and points.end is not None
        and window.start is not None
        and window.end is not None
        and (points.start < window.start or points.end > window.end)
    ):
        notes.append(
            f"the points were flown {points.text}, outside the published window {window.text}"
        )
    flown = points if points is not None and points.start is not None else window
    if (
        named is not None
        and named.start is not None
        and flown is not None
        and flown.start is not None
        and flown.end is not None
        and not flown.start.year <= named.start.year <= flown.end.year
    ):
        notes.append(f"the name says {named.start.year}, the survey was flown {flown.text}")
    return "; ".join(notes) or None


# ------------------------------------------------------------------ NOAA's catalogue

NOAA_DATES_PATH: Final = Path(__file__).with_name("noaa_dates.json")


def noaa_dates_of(collection: Mapping[str, Any], *, fetched_on: str) -> dict[str, Any]:
    """The survey dates of NOAA's STAC item collection, by survey id: ``[start, end]`` (ISO
    days) or ``[day]``. Items with no date are left out."""
    out: dict[str, list[str]] = {}
    for feature in collection.get("features") or []:
        if not isinstance(feature, Mapping):
            continue
        found = re.search(r"id_(\d+)$", str(feature.get("id", "")))
        props = feature.get("properties") or {}
        if found is None or not isinstance(props, Mapping):
            continue
        start, end = _iso(props.get("start_datetime")), _iso(props.get("end_datetime"))
        single = _iso(props.get("datetime"))
        if start is not None:
            out[found.group(1)] = [start.isoformat(), (end or start).isoformat()]
        elif single is not None:
            out[found.group(1)] = [single.isoformat()]
    return {
        "about": "NOAA Digital Coast survey dates from the STAC catalogue (basis.geo.source_dates, "
        "EVAL_REPORT 178). Rewrite with python -m basis.geo.noaa --write-dates.",
        "fetched_on": fetched_on,
        "surveys": dict(sorted(out.items(), key=lambda kv: int(kv[0]))),
    }


_noaa_cache: dict[Path, Mapping[str, Any]] = {}


def noaa_dates(path: Path = NOAA_DATES_PATH) -> Mapping[str, Any]:
    if path not in _noaa_cache:
        try:
            _noaa_cache[path] = json.loads(path.read_text(encoding="utf-8")).get("surveys") or {}
        except (OSError, ValueError, AttributeError):
            _noaa_cache[path] = {}
    return _noaa_cache[path]


def noaa_captured(
    source: str, survey_name: str, dates: Mapping[str, Any] | None = None
) -> Captured | None:
    """The published dates of the NOAA survey a stored record names (``NOAA <id>: ...``);
    None when the name is not a NOAA survey's."""
    found = re.match(r"NOAA (\d+)", survey_name)
    if found is None:
        return None
    entry = (noaa_dates() if dates is None else dates).get(found.group(1))
    days = [d for d in (_iso(v) for v in entry) if d is not None] if isinstance(entry, list) else []
    if not days:
        return unknown(source, LIDAR, f"NOAA's catalogue gives no date for survey {found.group(1)}")
    note = f"the dates NOAA's catalogue gives survey {found.group(1)}"
    if len(days) == 1 and (days[0].month, days[0].day) == (1, 1):
        return year(source, LIDAR, days[0].year, "published", f"{note} (January 1: the year only)")
    return span(source, LIDAR, days[0], days[-1], "published", note)


# ------------------------------------------------------------------ pictures and records

_NAIP_NAME: Final = re.compile(r"^m_\d{7}_[a-z]{2}_\d{2}_\w+?_(\d{8})(?:_\d{8})?$", re.IGNORECASE)
DATE_FIELDS: Final = ("acquisition_date", "AcquisitionDate", "date", "Date", "SrcImgDate")


def naip_name_date(name: str) -> date | None:
    """The acquisition day in a NAIP quarter-quad's name (module doc); None for another name."""
    found = _NAIP_NAME.match(name.strip())
    if found is None:
        return None
    raw = found.group(1)
    try:
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))
    except ValueError:
        return None


def catalogue_dates(features: Iterable[Mapping[str, Any]]) -> tuple[list[date], str | None]:
    """The acquisition days of the catalogue items at a point, and the field they came from:
    a date field first, else the NAIP name. Items with neither give nothing."""
    days: list[date] = []
    used: str | None = None
    for feature in features:
        attrs = feature.get("attributes") if isinstance(feature, Mapping) else None
        if not isinstance(attrs, Mapping):
            continue
        got: date | None = None
        for field in DATE_FIELDS:
            if field in attrs:
                value = attrs[field]
                got = ms_date(value) if not isinstance(value, str) else _yyyymmdd(value)
                if got is not None:
                    used = used or field
                    break
        if got is None:
            for field in ("Name", "name", "raster_name"):
                value = attrs.get(field)
                if isinstance(value, str) and (got := naip_name_date(value)) is not None:
                    used = used or "the NAIP file name"
                    break
        if got is not None:
            days.append(got)
    return days, used


def _yyyymmdd(value: str) -> date | None:
    text = value.strip()
    if re.fullmatch(r"\d{8}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError:
            return None
    return _iso(text)


_YEARS: Final = re.compile(r"(?<!\d)(\d{4})(?:\s*-\s*(\d{4}))?(?!\d)")


def registry_year(source: str, year_of: int | None, year_label: str | None) -> Captured:
    """A picture dated by its registry entry: the year read at the point or the entry's
    year, or the years its label spans; unknown when it has neither."""
    if year_label:
        found = _YEARS.search(year_label)
        if found is not None and found.group(2) is not None:
            first, last = int(found.group(1)), int(found.group(2))
            if year_of is not None and first <= year_of <= last:
                return year(
                    source,
                    OVERHEAD,
                    year_of,
                    "published",
                    f"the year the source gives at the point (its pictures span {year_label})",
                )
            return year(
                source, OVERHEAD, first, "published", f"the source's years ({year_label})", last
            )
    if year_of is not None:
        return year(source, OVERHEAD, year_of, "published", "the year the source is published as")
    return unknown(source, OVERHEAD, "the source states no year for its pictures")


def structure_captured(source: str, image_date: Any) -> Captured:
    """The footprint on record's picture date (``IMAGE_DATE``, as the gather stores it)."""
    on = _iso(image_date)
    if on is None:
        return unknown(source, FOOTPRINT, "the footprint layer gives no picture date for it")
    return day(
        source, FOOTPRINT, on, "published", "the date of the picture the footprint was drawn on"
    )


def earth_captured(source: str, views: Sequence[tuple[date | None, str | None]]) -> Captured:
    """A Google Earth capture's imagery date from its views' ``(imagery_on, imagery_date_note)``
    (the date the viewer shows in its status bar, read by OCR; EVAL_REPORT 99, 178): one day,
    or the range where the views show different days; unknown, with the first view's reason,
    where none shows one."""
    days = [d for d, _ in views if d is not None]
    if not days:
        why = next((n for _, n in views if n), "no view was read")
        return unknown(source, EARTH, f"no view of the capture shows a date: {why}")
    return span(
        source,
        EARTH,
        min(days),
        max(days),
        "published",
        f"the imagery date Google Earth shows in its status bar, on {len(days)} of "
        f"{len(views)} views",
    )


def parcel_captured(source: str) -> Captured:
    return unknown(
        source,
        PARCEL,
        "the parcel layer gives no date Basis reads for the parcel (a legal record, not a picture)",
    )


def gather_sources(lidar: Any, outcomes: Any) -> list[Captured]:
    """The dates a gather stored (``GEO_SOURCE_DATES``), read back: the lidar survey's, the
    current overhead picture's and the footprint on record's. A gather made without them gives
    none; a malformed one is passed over."""
    out: list[Captured] = []
    if isinstance(lidar, Mapping):
        found = from_record(lidar.get("captured"))
        if found is not None:
            out.append(found)
    if isinstance(outcomes, Sequence) and not isinstance(outcomes, str | bytes):
        for outcome in outcomes:
            if (
                isinstance(outcome, Mapping)
                and outcome.get("kind") == "current"
                and outcome.get("status") == "ok"
            ):
                found = from_record(outcome.get("captured"))
                if found is not None:
                    out.append(found)
                    break
    if isinstance(lidar, Mapping) and isinstance(lidar.get("structure"), Mapping):
        found = from_record(lidar["structure"].get("captured"))
        if found is not None:
            out.append(found)
    return out


def draft_sources(lidar: Any) -> list[Captured]:
    """The dates a lidar record holds of the sources its drafts stand on: the survey's, the
    footprint on record's (the size and shape checks) and the overhead picture's (the overhead
    check). None for a record made without them."""
    if not isinstance(lidar, Mapping):
        return []
    out = [from_record(lidar.get("captured"))]
    for part in ("structure", "overhead"):
        held = lidar.get(part)
        if isinstance(held, Mapping):
            out.append(from_record(held.get("captured")))
    return [c for c in out if c is not None]


def draft_text(dates: Sequence[Captured]) -> str:
    """The row's sources and their dates in one line, with :func:`spread`'s warning."""
    line = "; ".join(f"{c.what} {c.text} ({c.how})" for c in dates)
    apart = spread(dates)
    return f"{line}. {apart[0].upper()}{apart[1:]}" if apart else line


def spread(dates: Sequence[Captured]) -> str | None:
    """Words where the sources a measurement stands on were captured in different years
    (``lidar survey 2017, footprint on record 2024``): something built or pulled down between
    them shows as a disagreement only to someone who knows. None when they share a year, or
    fewer than two are known."""
    known = [c for c in dates if c.years is not None]
    if len(known) < 2:
        return None
    firsts = [c.years[0] for c in known if c.years is not None]
    lasts = [c.years[1] for c in known if c.years is not None]
    if max(firsts) <= min(lasts):
        return None
    parts = ", ".join(f"{c.what} {c.text}" for c in known)
    gap = max(firsts) - min(lasts)
    years = "year" if gap == 1 else "years"
    return (
        f"captured {gap} {years} apart ({parts}): a building changed between them would make "
        "them disagree"
    )


__all__ = [
    "Captured",
    "Flown",
    "WorkUnit",
    "best",
    "catalogue_dates",
    "disagreement",
    "flown_captured",
    "flown_days",
    "from_record",
    "match_work_unit",
    "naip_name_date",
    "name_captured",
    "noaa_captured",
    "noaa_dates_of",
    "normal_name",
    "points_over",
    "registry_year",
    "spread",
    "structure_captured",
    "unknown",
    "window_captured",
    "work_units_of",
]
