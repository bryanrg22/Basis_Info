"""When each outside source was captured (EVAL_REPORT 178; ``basis.geo.source_dates``).

* The lidar points' GPS time: adjusted standard time to a day, standard time, week seconds
  (unknown, said so), times that make no date, strays, the local solar day, the leap seconds,
  and a real LAZ tile with and without GPS time through the product's decoder.
* The published windows: the 3DEP work unit matched by name or by the days flown, the index
  down, malformed, or listing none; NOAA's catalogue (range, one day, January 1 as a year).
* Pictures and records: an image catalogue's date field and NAIP's file name, a catalogue that
  cannot be read, the registry's year and range, the footprint's picture date.
* The record: the most direct date chosen, where the dates disagree, the years apart, a stored
  record read back (and an old or a malformed one not).
* The gather: with ``GEO_SOURCE_DATES`` the lidar record, the footprint and the current view
  carry their dates, and a 3DEP index that is down never fails it; off, no request is made and
  the record is the record as before.

Scripted sources and stub readers; no network."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from geotest_support import Router, source

from basis.activities.draft_inputs import shell_source
from basis.domain import measure_drafts as md
from basis.geo import gather as g
from basis.geo import imagery, lidar, shell, source_dates, trace
from basis.geo.gather import GatherConfig
from basis.geo.source_dates import Captured, Flown

from .test_gather import LAT, LON, servers, setup, shell_points
from .test_lidar_read_area import BASE, HOUSE, no_parcel_layer
from .test_structures_and_size_check import feature, footprint
from .test_wall_height_rereads import house_record

TODAY = date(2026, 12, 16)
EPOCH = datetime(1980, 1, 6, tzinfo=UTC)


def adjusted(at: datetime) -> float:
    """``at`` (UTC) as adjusted standard GPS time, leap seconds included."""
    return (at - EPOCH).total_seconds() + source_dates.leap_seconds(at.date()) - 1e9


def flown(times: list[float], lon: float = -90.0) -> Flown:
    return source_dates.flown_days(np.array(times), lon=lon, today=TODAY)


# ------------------------------------------------------------------ the points' GPS time


def test_adjusted_standard_time_gives_the_day_flown() -> None:
    noon = datetime(2020, 4, 18, 18, 0, tzinfo=UTC)  # noon at 90 W
    got = flown([adjusted(noon) + s for s in range(100)])
    assert (got.first, got.last, got.time, got.points, got.strays) == (
        date(2020, 4, 18),
        date(2020, 4, 18),
        "adjusted",
        100,
        0,
    )
    assert got.days == (("2020-04-18", 100),)
    assert "adjusted standard GPS time" in got.note and "one day" in got.note
    cap = source_dates.flown_captured("us-3dep-lidar", got)
    assert (cap.precision, cap.how, cap.text) == ("day", "data", "2020-04-18")


def test_two_flights_make_a_range_and_strays_are_left_out() -> None:
    a = adjusted(datetime(2017, 3, 2, 17, tzinfo=UTC))
    b = adjusted(datetime(2017, 3, 9, 17, tzinfo=UTC))
    stray = adjusted(datetime(2019, 1, 1, 17, tzinfo=UTC))
    got = flown([a] * 500 + [b] * 500 + [stray] * 3)
    assert (got.first, got.last, got.strays) == (date(2017, 3, 2), date(2017, 3, 9), 3)
    assert [d for d, _ in got.days] == ["2017-03-02", "2017-03-09"]
    cap = source_dates.flown_captured("x", got)
    assert (cap.precision, cap.text) == ("range", "2017-03-02 to 2017-03-09")
    assert "3 points with other times left out" in got.note


def test_times_before_september_2011_are_negative_and_still_adjusted() -> None:
    got = flown([adjusted(datetime(2008, 4, 3, 16, tzinfo=UTC))] * 10)
    assert (got.first, got.time) == (date(2008, 4, 3), "adjusted")


def test_week_seconds_do_not_say_the_week_and_the_date_is_unknown() -> None:
    got = flown([86_400.0 * 2 + s for s in range(50)])
    assert (got.first, got.time) == (None, "week")
    assert "week seconds" in got.note
    cap = source_dates.flown_captured("x", got)
    assert (cap.precision, cap.how, cap.start) == ("unknown", "unknown", None)


def test_week_seconds_mixed_with_adjusted_times_are_left_out_and_counted() -> None:
    day = adjusted(datetime(2019, 6, 1, 17, tzinfo=UTC))
    got = flown([day] * 200 + [1000.0] * 5)
    assert (got.first, got.strays) == (date(2019, 6, 1), 5)


def test_standard_time_without_the_offset_is_read_as_standard() -> None:
    at = datetime(2015, 5, 5, 17, tzinfo=UTC)
    standard = adjusted(at) + 1e9
    got = flown([standard] * 20)
    assert (got.first, got.time) == (date(2015, 5, 5), "standard")


def test_times_that_make_no_date_are_unknown_never_guessed() -> None:
    got = flown([5e10] * 10)  # far in the future either way
    assert (got.first, got.time) == (None, "implausible")
    assert flown([]).time == "none" and flown([float("nan")]).time == "none"
    none = source_dates.flown_days(None, lon=0, today=TODAY)
    assert none.first is None and "no GPS time" in none.note


def test_the_day_is_the_local_solar_day_at_the_house() -> None:
    # 02:00 UTC is 8 pm the evening before at 90 W: a night flight dated by its evening
    evening = adjusted(datetime(2020, 4, 19, 2, 0, tzinfo=UTC))
    assert flown([evening] * 10, lon=-90.0).first == date(2020, 4, 18)
    assert flown([evening] * 10, lon=0.0).first == date(2020, 4, 19)


def test_the_leap_seconds_are_taken_off() -> None:
    # 18 s after midnight UTC on GPS's clock is still the day before in UTC at 0 E... minus
    # the leap seconds: 10 s past midnight GPS time is 8 s before midnight UTC
    at = datetime(2020, 1, 1, tzinfo=UTC)
    t = (at - EPOCH).total_seconds() + 10 - 1e9
    assert flown([t] * 5, lon=0.0).first == date(2019, 12, 31)
    assert source_dates.leap_seconds(date(2020, 1, 1)) == 18
    assert source_dates.leap_seconds(date(1980, 2, 1)) == 0


def _laz(point_format: int, times: list[float] | None) -> bytes:
    import laspy

    header = laspy.LasHeader(point_format=point_format, version="1.2")
    header.scales = np.array([0.01, 0.01, 0.01])
    header.offsets = np.array([0.0, 0.0, 0.0])
    las = laspy.LasData(header)
    n = 4 if times is None else len(times)
    las.x = np.arange(n, dtype=float)
    las.y = np.arange(n, dtype=float)
    las.z = np.zeros(n)
    las.classification = np.full(n, 2, dtype=np.uint8)
    if times is not None:
        las.gps_time = np.array(times)
    out = io.BytesIO()
    las.write(out, do_compress=True)
    return out.getvalue()


def test_the_readers_keep_the_gps_time_of_a_real_tile_and_none_without_it() -> None:
    t = adjusted(datetime(2021, 7, 4, 17, tzinfo=UTC))
    with_time = lidar.decode_laz(_laz(1, [t, t + 1, t + 2]))
    assert with_time.t is not None and with_time.t.tolist() == pytest.approx([t, t + 1, t + 2])
    assert lidar.decode_laz(_laz(0, None)).t is None
    returns = shell.decode_laz_returns(_laz(1, [t, t, t]))
    assert returns.t is not None and returns.within((0, 0, 1, 1)).t.size == 2  # type: ignore[union-attr]
    # concatenated parts keep their times only when every part has them
    both = lidar.Points.concat([with_time, with_time])
    assert both.t is not None and both.t.size == 6
    assert lidar.Points.concat([with_time, lidar.decode_laz(_laz(0, None))]).t is None


def test_the_points_dated_are_those_over_the_building_else_the_area() -> None:
    x = np.array([0.0, 1.0, 5.0, 9.0])
    y = np.array([0.0, 1.0, 5.0, 9.0])
    box = (0.0, 0.0, 10.0, 10.0)
    mask, over = source_dates.points_over(x, y, box, [(4.0, 4.0), (6.0, 4.0), (6.0, 6.0)])
    assert (mask.tolist(), over) == ([False, False, True, False], "building")
    mask, over = source_dates.points_over(x, y, box, None)
    assert (int(mask.sum()), over) == (4, "area")
    mask, over = source_dates.points_over(x, y, box, [(20.0, 20.0), (21.0, 21.0)])
    assert over == "area"  # an outline with no point inside: the area


# ------------------------------------------------------------------ published windows

INDEX = {
    "features": [
        {
            "attributes": {
                "workunit": "IL_WestCentral_1_2017",
                "project": "IL_WestCentral_2017",
                "lpc_link": "https://rockyweb.usgs.gov/x/USGS_LPC_IL_WestCentral_2017_LAS_2019",
                "collect_start": 1_489_536_000_000,  # 2017-03-15
                "collect_end": 1_493_510_400_000,  # 2017-04-30
            }
        },
        {
            "attributes": {
                "workunit": "IL_Old_2008",
                "project": "IL_Old",
                "lpc_link": "https://rockyweb.usgs.gov/x/IL_Old_2008",
                "collect_start": 1_207_008_000_000,  # 2008-04-01
                "collect_end": 1_207_612_800_000,  # 2008-04-08
            }
        },
        {"attributes": {"project": "no work unit name"}},
        "not an object",
    ]
}


def test_a_staging_folder_name_matches_its_work_unit() -> None:
    assert source_dates.normal_name("USGS_LPC_IL_WestCentral_2017_LAS_2019") == (
        "il_westcentral_2017"
    )
    units = source_dates.work_units_of(INDEX)
    assert [u.name for u in units] == ["IL_WestCentral_1_2017", "IL_Old_2008"]
    got = source_dates.match_work_unit(units, "USGS_LPC_IL_WestCentral_2017_LAS_2019", None)
    assert got is not None and (got[0].name, got[1]) == ("IL_WestCentral_1_2017", "name")
    got = source_dates.match_work_unit(units, "IL_WestCentral_1_2017", None)
    assert got is not None and got[1] == "name"


def test_a_survey_no_work_unit_is_named_as_is_matched_by_the_days_flown_alone() -> None:
    units = source_dates.work_units_of(INDEX)
    days = flown([adjusted(datetime(2008, 4, 3, 17, tzinfo=UTC))] * 5)
    got = source_dates.match_work_unit(units, "IL_FullState", days)
    assert got is not None and (got[0].name, got[1]) == ("IL_Old_2008", "date")
    assert source_dates.match_work_unit(units, "IL_FullState", None) is None
    # a day inside no window, or inside two, matches nothing
    assert (
        source_dates.match_work_unit(
            units, "IL_FullState", flown([adjusted(datetime(2012, 1, 1, 17, tzinfo=UTC))])
        )
        is None
    )
    twice = [*units, source_dates.WorkUnit("Other", "", "", date(2008, 1, 1), date(2008, 12, 31))]
    assert source_dates.match_work_unit(twice, "IL_FullState", days) is None


async def window(
    router: Router, survey: str, days: Flown | None = None
) -> tuple[Captured, str | None]:
    client = router.client(retries=0)
    try:
        return await source_dates.work_unit_window(client, LON, LAT, survey, days, "us-3dep-lidar")
    finally:
        await client.aclose()


async def test_the_3dep_index_gives_the_work_units_collection_window() -> None:
    router = Router()
    router.on("3DEPElevationIndex", INDEX)
    cap, unit = await window(router, "USGS_LPC_IL_WestCentral_2017_LAS_2019")
    assert unit == "IL_WestCentral_1_2017"
    assert (cap.start, cap.end, cap.precision, cap.how) == (
        date(2017, 3, 15),
        date(2017, 4, 30),
        "range",
        "published",
    )
    assert "WESM" in cap.note and "named as the survey" in cap.note
    (request,) = router.requests
    assert "collect_end" in str(request.url) and "esriGeometryPoint" in str(request.url)


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (httpx.Response(500, content=b"down"), "could not be read (BASIS-GEO-"),
        (
            httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
            "could not be read (BASIS-GEO-",
        ),
        ({"error": {"code": 400}}, "answered with an error"),
        ({"features": []}, "lists no work unit"),
        ({"features": INDEX["features"][:1]}, "none of the 1 3DEP work units"),
    ],
)
async def test_an_index_that_is_down_or_says_nothing_leaves_the_window_unknown(
    answer: Any, why: str
) -> None:
    router = Router()
    router.on("3DEPElevationIndex", answer)
    cap, unit = await window(router, "MN_FullState")
    assert (cap.precision, cap.how, unit) == ("unknown", "unknown", None)
    assert why in cap.note


def test_noaas_catalogue_dates_a_survey_by_its_range_day_or_year() -> None:
    dates = {"9": ["2017-07-10", "2017-07-14"], "8": ["2010-07-23"], "7": ["2009-01-01"], "6": []}
    got = source_dates.noaa_captured("n", "NOAA 9: 2017 Lidar", dates)
    assert got is not None and (got.text, got.precision) == ("2017-07-10 to 2017-07-14", "range")
    got = source_dates.noaa_captured("n", "NOAA 8: Lidar", dates)
    assert got is not None and (got.text, got.precision) == ("2010-07-23", "day")
    got = source_dates.noaa_captured("n", "NOAA 7: Lidar", dates)
    assert got is not None and (got.text, got.precision) == ("2009", "year")
    got = source_dates.noaa_captured("n", "NOAA 6: Lidar", dates)
    assert got is not None and got.precision == "unknown"
    assert source_dates.noaa_captured("n", "MN_FullState", dates) is None
    assert source_dates.title_year("NOAA 9: 2017 USFS Lidar: Tiller, OR") == 2017
    assert source_dates.title_year("NOAA 9") is None


def test_the_packaged_noaa_dates_are_read_and_built_from_the_catalogue() -> None:
    packaged = source_dates.noaa_dates()
    assert len(packaged) > 900 and all(isinstance(v, list) for v in packaged.values())
    built = source_dates.noaa_dates_of(
        {
            "features": [
                {
                    "id": "DigitalCoast_DAV:id_12",
                    "properties": {
                        "start_datetime": "2001-02-03T00:00:00Z",
                        "end_datetime": "2001-02-05T00:00:00Z",
                    },
                },
                {"id": "DigitalCoast_DAV:id_3", "properties": {"datetime": "1999-09-09T00:00:00Z"}},
                {"id": "DigitalCoast_DAV:id_4", "properties": {}},
                {"id": "bad", "properties": {"datetime": "1999-09-09"}},
            ]
        },
        fetched_on="2026-12-16",
    )
    assert built["surveys"] == {"3": ["1999-09-09"], "12": ["2001-02-03", "2001-02-05"]}
    assert source_dates.noaa_dates(Path("/nonexistent/noaa_dates.json")) == {}


# ------------------------------------------------------------------ pictures and records


def test_a_naip_file_name_carries_its_acquisition_day() -> None:
    assert source_dates.naip_name_date("m_3909451_ne_15_060_20220710_20220819") == date(2022, 7, 10)
    assert source_dates.naip_name_date("m_3909451_ne_15_060_20220710") == date(2022, 7, 10)
    assert source_dates.naip_name_date("m_3909451_ne_15_060_20221340") is None
    assert source_dates.naip_name_date("NAIP2022_CONUS") is None


def test_the_catalogue_items_give_a_date_field_first_then_the_naip_name() -> None:
    days, field = source_dates.catalogue_dates(
        [
            {
                "attributes": {
                    "acquisition_date": 1_657_411_200_000,
                    "Name": "m_1_aa_15_060_20200101",
                }
            },
            {"attributes": {"name": "m_3909451_ne_15_060_20220711_20220819"}},
            {"attributes": {"SrcImgDate": "20220712"}},
            {"attributes": {"Name": "Overview"}},
            "junk",
        ]
    )
    assert days == [date(2022, 7, 10), date(2022, 7, 11), date(2022, 7, 12)]
    assert field == "acquisition_date"


async def acquired(router: Router, src: Any, year: int | None) -> Captured:
    client = router.client(retries=0)
    try:
        return await imagery.acquired_at(client, src, LAT, LON, year)
    finally:
        await client.aclose()


async def test_the_current_view_is_dated_by_its_catalogue_kept_to_the_views_year() -> None:
    router = Router()
    router.on(
        "S/ImageServer/query",
        {
            "features": [
                {"attributes": {"acquisition_date": 1_657_411_200_000}},  # 2022-07-10
                {"attributes": {"acquisition_date": 1_594_339_200_000}},  # 2020-07-10
            ]
        },
    )
    got = await acquired(router, source(), 2022)
    assert (got.text, got.precision, got.how) == ("2022-07-10", "day", "published")
    assert "acquisition_date" in got.note
    got = await acquired(router, source(), None)
    assert got.text == "2020-07-10 to 2022-07-10" and "2 catalogue items" in got.note
    assert "Category%3D1" in str(router.requests[0].url) or "Category=1" in str(
        router.requests[0].url
    )


async def test_a_view_with_no_catalogue_keeps_the_registrys_year_and_says_why() -> None:
    router = Router()
    router.on("S/ImageServer/query", httpx.Response(503, content=b"busy"))
    got = await acquired(router, source(), 2020)
    assert (got.text, got.precision) == ("2020", "year") and "could not be read" in got.note
    router = Router()
    router.on("S/ImageServer/query", {"features": [{"attributes": {"Name": "Overview"}}]})
    got = await acquired(router, source(), 2020)
    assert got.precision == "year" and "gives no day at the point" in got.note
    router = Router()
    tiles = source(protocol="wms", url="https://t.test/wms")
    got = await acquired(router, tiles, 2021)
    assert got.text == "2021" and router.requests == []  # no catalogue asked


def test_the_registry_dates_a_picture_by_its_year_or_its_range() -> None:
    got = source_dates.registry_year("pa", 2022, "2021-2023 by region")
    assert (got.text, got.precision) == ("2022", "year") and "2021-2023" in got.note
    got = source_dates.registry_year("pa", None, "2021-2023 by region")
    assert got.text == "2021 to 2023"
    assert source_dates.registry_year("n", 2019, None).text == "2019"
    assert source_dates.registry_year("n", None, "by county").precision == "unknown"


def test_the_footprint_on_record_is_dated_by_its_picture() -> None:
    got = source_dates.structure_captured("us-usa-structures", "2024-03-05")
    assert (got.text, got.precision, got.how) == ("2024-03-05", "day", "published")
    assert source_dates.structure_captured("us-usa-structures", None).precision == "unknown"
    assert source_dates.structure_captured("us-usa-structures", "soon").precision == "unknown"


def test_earth_imagery_dates_and_a_capture_that_shows_none() -> None:
    got = source_dates.earth_captured(
        "google-earth-web", [(date(2022, 8, 6), "status-bar"), (None, "no date shown")]
    )
    assert (got.text, got.how) == ("2022-08-06", "published") and "1 of 2 views" in got.note
    got = source_dates.earth_captured("g", [(None, "the viewer showed no imagery date")])
    assert got.precision == "unknown" and "the viewer showed no imagery date" in got.note


# ------------------------------------------------------------------ the record


def _day(on: date, how: Any = "data") -> Captured:
    return source_dates.day("s", source_dates.LIDAR, on, how, "n")


def test_the_most_direct_date_is_chosen() -> None:
    pts = _day(date(2017, 4, 1))
    pub = source_dates.span(
        "s", "lidar survey", date(2017, 3, 1), date(2017, 5, 1), "published", "w"
    )
    named = source_dates.year("s", "lidar survey", 2017, "name", "n")
    unknown = source_dates.unknown("s", "lidar survey", "why")
    assert source_dates.best(pts, pub, named) is pts
    assert source_dates.best(unknown, pub, named) is pub
    assert source_dates.best(unknown, None, named) is named
    assert source_dates.best(unknown) is unknown and source_dates.best(None) is None


def test_the_record_says_where_the_dates_disagree() -> None:
    days = flown([adjusted(datetime(2019, 2, 1, 17, tzinfo=UTC))] * 10)
    pub = source_dates.span(
        "s", "lidar survey", date(2018, 3, 1), date(2018, 12, 1), "published", "w"
    )
    named = source_dates.year("s", "lidar survey", 2017, "name", "n")
    rec = source_dates.lidar_record("s", days, pub, named, "WU")
    assert rec["captured"]["how"] == "data" and rec["captured"]["start"] == "2019-02-01"
    words = rec["dates"]["disagrees"]
    assert "outside the published window 2018-03-01 to 2018-12-01" in words
    assert "the name says 2017" in words
    assert rec["dates"]["work_unit"] == "WU"
    assert rec["dates"]["points"]["flown"]["days"] == [["2019-02-01", 10]]
    agreeing = source_dates.lidar_record(
        "s",
        days,
        source_dates.span("s", "l", date(2019, 1, 1), date(2019, 3, 1), "published", "w"),
        source_dates.year("s", "l", 2019, "name", "n"),
    )
    assert agreeing["dates"]["disagrees"] is None
    # no points read: the window is the date, and nothing is said of the points
    none = source_dates.lidar_record("s", None, pub, named)
    assert none["captured"]["how"] == "published" and "not read" in none["dates"]["points"]["note"]


def test_sources_captured_years_apart_are_said_to_be() -> None:
    lidar_2017 = source_dates.year("a", "lidar survey", 2017, "name", "n")
    footprint = source_dates.day("b", "footprint on record", date(2023, 5, 1), "published", "n")
    words = source_dates.spread([lidar_2017, footprint])
    assert words is not None and words.startswith("captured 6 years apart")
    assert "lidar survey 2017, footprint on record 2023-05-01" in words
    same = source_dates.day("b", "footprint on record", date(2017, 9, 1), "published", "n")
    assert source_dates.spread([lidar_2017, same]) is None
    assert source_dates.spread([lidar_2017, source_dates.unknown("c", "x", "y")]) is None
    text = source_dates.draft_text([lidar_2017, footprint])
    assert text.startswith(
        "lidar survey 2017 (name); footprint on record 2023-05-01 (published). Captured 6"
    )


def test_a_stored_date_reads_back_and_an_old_or_malformed_one_does_not() -> None:
    cap = source_dates.span("s", "w", date(2017, 3, 1), date(2017, 5, 1), "published", "n")
    assert source_dates.from_record(cap.record()) == cap
    assert source_dates.from_record(None) is None
    assert (
        source_dates.from_record({"precision": "day", "how": "data", "start": "2017-01-01"}) is None
    )
    assert source_dates.from_record({**cap.record(), "start": "2018-01-01"}) is None  # after end
    assert source_dates.from_record({**cap.record(), "how": "guessed"}) is None
    gone = source_dates.unknown("s", "w", "why").record()
    assert source_dates.from_record(gone) == source_dates.unknown("s", "w", "why")
    assert source_dates.gather_sources(None, None) == []
    assert source_dates.gather_sources({"project": "old"}, [{"kind": "current"}]) == []
    assert source_dates.draft_sources({"structure": {"captured": "junk"}}) == []


def test_the_lidar_outcome_carries_the_date_only_where_one_is_stored() -> None:
    used = [{"source": "us-3dep-lidar", "kind": "lidar", "status": "ok"}]
    dated = source_dates.day("us-3dep-lidar", "lidar survey", date(2018, 4, 9), "data", "n")
    got = trace.lidar_trace(used, {"project": "P_2018", "captured": dated.record()})
    assert got["captured"] == dated.record()
    # a record before the dates, or a malformed one: the outcome as it always was
    for record in ({"project": "P_2018"}, {"project": "P_2018", "captured": {"how": "x"}}):
        assert "captured" not in trace.lidar_trace(used, record)
    assert "captured" not in trace.lidar_trace([], None)


# ------------------------------------------------------------------ the gather

GPS_DAY = datetime(2018, 5, 20, 17, tzinfo=UTC)


def dated_readers(monkeypatch: pytest.MonkeyPatch) -> None:
    b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)

    async def found(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> Any:
        days = source_dates.flown_days(
            np.array([adjusted(GPS_DAY)] * 50), lon=lon, today=TODAY, over="building"
        )
        return lidar.LidarSummary(
            "USGS_LPC_IA_Test_2018_LAS_2019",
            2018,
            "u",
            10,
            100.0,
            0.1,
            9,
            10,
            b,
            1,
            5,
            flown=days,
        )

    async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)


WESM = {
    "features": [
        {
            "attributes": {
                "workunit": "IA_Test_2018",
                "lpc_link": "https://x/IA_Test_2018",
                "collect_start": 1_525_132_800_000,  # 2018-05-01
                "collect_end": 1_527_724_800_000,  # 2018-05-31
            }
        }
    ]
}


async def run_gather(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GatherConfig, index: Any = WESM
) -> tuple[Any, Router]:
    dated_readers(monkeypatch)
    router = servers()
    router.on("USA_Structures_View", {"features": [feature(HOUSE, IMAGE_DATE=1_709_596_800_000)]})
    router.on("3DEPElevationIndex", index)
    router.on(
        "Latest/ImageServer/query",
        {"features": [{"attributes": {"acquisition_date": 1_594_339_200_000}}]},  # 2020-07-10
    )
    router.routes.insert(0, router.routes.pop())  # before the picture route of servers()
    store, gatherer, gid, _ = setup(tmp_path, router, config, no_parcel_layer())
    assert await gatherer.run(gid) == "succeeded"
    return store.finished[gid], router


ON = GatherConfig(**BASE, structure=True, source_dates=True)


async def test_the_gather_stores_each_sources_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done, router = await run_gather(tmp_path, monkeypatch, ON)
    rec = done["lidar"]
    assert "flown" not in rec  # the reader's own record is never stored as itself
    assert rec["captured"] == {
        "source": g.LIDAR_SOURCE,
        "what": "lidar survey",
        "start": "2018-05-20",
        "end": "2018-05-20",
        "precision": "day",
        "how": "data",
        "note": rec["captured"]["note"],
    }
    assert "over the building" in rec["captured"]["note"]
    assert rec["dates"]["published"]["start"] == "2018-05-01"
    assert rec["dates"]["work_unit"] == "IA_Test_2018"
    # a staging name's last year is the year the points were delivered, not flown: the
    # record says so beside the name's year, and the points' day is the date shown
    assert rec["dates"]["name"]["start"] == "2019-01-01"
    assert rec["dates"]["disagrees"] == "the name says 2019, the survey was flown 2018-05-20"
    assert rec["structure"]["captured"]["start"] == "2024-03-05"
    (current,) = [o for o in done["sources"] if o["kind"] == "current"]
    assert current["captured"]["start"] == "2020-07-10"
    assert rec["settings"]["GEO_SOURCE_DATES"] is True
    read = source_dates.gather_sources(rec, done["sources"])
    assert [c.what for c in read] == ["lidar survey", "overhead picture", "footprint on record"]
    words = source_dates.spread(read)
    assert words is not None and "6 years apart" in words


async def test_a_3dep_index_that_is_down_never_fails_the_gather(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done, _ = await run_gather(tmp_path, monkeypatch, ON, httpx.Response(500, content=b"down"))
    rec = done["lidar"]
    assert rec["captured"]["how"] == "data"  # the points still date it
    assert rec["dates"]["published"]["precision"] == "unknown"
    assert "could not be read" in rec["dates"]["published"]["note"]
    assert not [o for o in done["sources"] if o.get("status") == "failed"]


async def test_off_no_request_is_made_and_the_record_is_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = GatherConfig(**BASE, structure=True)
    done, router = await run_gather(tmp_path, monkeypatch, off)
    on, _ = await run_gather(tmp_path / "on", monkeypatch, ON)
    asked = [str(r.url) for r in router.requests]
    assert not any("3DEPElevationIndex" in u or "ImageServer/query" in u for u in asked)
    rec = done["lidar"]
    assert {"captured", "dates", "flown"}.isdisjoint(rec)
    assert "captured" not in rec["structure"] and "GEO_SOURCE_DATES" not in rec["settings"]
    assert all("captured" not in o for o in done["sources"])
    # with it on, only the dates are added: every other member is the same (a step's measured
    # `seconds` is wall-clock time, which differs between any two runs, so it is left out)
    drop = {"captured", "dates", "settings"}
    same = {k: v for k, v in on["lidar"].items() if k not in drop}
    same["structure"] = {k: v for k, v in same["structure"].items() if k != "captured"}
    assert _untimed(same) == _untimed({k: v for k, v in rec.items() if k != "settings"})


def _untimed(value: Any) -> Any:
    """``value`` with every ``seconds`` member removed, at any depth."""
    if isinstance(value, dict):
        return {k: _untimed(v) for k, v in value.items() if k != "seconds"}
    if isinstance(value, list):
        return [_untimed(v) for v in value]
    return value


def test_a_summary_made_before_the_dates_were_read_loads() -> None:
    b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
    old = lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)
    assert old.flown is None
    assert source_dates.gather_sources({"project": "P_2018", "year": 2018}, []) == []


# ------------------------------------------------------------------ the drafted rows

DATED_LIDAR: dict[str, Any] = {
    "project": "IA_Test_2017",
    "year": 2017,
    "captured": source_dates.year("us-3dep-lidar", "lidar survey", 2017, "name", "n").record(),
    "structure": {
        "captured": source_dates.day(
            "us-usa-structures", "footprint on record", date(2023, 5, 1), "published", "n"
        ).record()
    },
}


def rows(dates: tuple[Captured, ...]) -> dict[str, md.Draft]:
    source = md.ShellSource(
        "g-1", "IA_Test_2017", 2017, house_record([3.0] * 9), footprint(170.0), dates=dates
    )
    return md.exterior_drafts(source, {}, {})[0]


def test_every_drafted_row_says_when_its_sources_were_captured_and_counts_the_same() -> None:
    dates = tuple(source_dates.draft_sources(DATED_LIDAR))
    assert [c.what for c in dates] == ["lidar survey", "footprint on record"]
    dated, plain = rows(dates), rows(())
    assert set(dated) == set(plain) == {"siding", "roof", "gutter"}
    for label, draft in dated.items():
        before = plain[label]
        text = draft.inputs["source_dates"]
        assert text.startswith("lidar survey 2017 (name); footprint on record 2023-05-01")
        assert "Captured 6 years apart" in text
        assert draft.record["source_dates"][0]["start"] == "2017-01-01"
        # only the dates are added: the quantity and everything else is the row as before
        assert {k: v for k, v in draft.inputs.items() if k != "source_dates"} == before.inputs
        assert {
            k: v for k, v in draft.record.items() if k not in ("source_dates", "source_dates_text")
        } == before.record
        assert "source_dates" not in before.inputs and "source_dates" not in before.record
        # the date stays on the record when the engineer verifies or replaces it
        kept = md.resolved(draft.record, verified=True, by="engineer", quantity="1 SF")
        assert kept["source_dates"] == draft.record["source_dates"]


def test_a_gather_made_before_the_dates_gives_rows_as_before() -> None:
    old = {"project": "IA_Test_2017", "year": 2017, "structure": {"area_m2": 1.0}}
    assert source_dates.draft_sources(old) == []
    assert source_dates.draft_sources({**old, "captured": {"start": "junk"}}) == []
    assert source_dates.draft_sources(None) == []


def test_the_activity_reads_the_dates_off_the_stored_record() -> None:
    shell = house_record([3.0] * 9)
    src = shell_source("g-1", DATED_LIDAR, shell)
    assert [c.what for c in src.dates] == ["lidar survey", "footprint on record"]
    old = shell_source("g-1", {"project": "IA_Test_2017", "year": 2017}, shell)
    assert old.dates == () and old.dated == {}
