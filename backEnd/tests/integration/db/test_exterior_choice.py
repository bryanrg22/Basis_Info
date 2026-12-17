"""Which gather the exterior drafts stand on, and the reason when there is none
(``basis.activities.draft_inputs.exterior_choice``, EVAL_REPORT 161), on Postgres.

* The defect section 161 found: a gather without a shell was passed over, so an OLDER gather's
  shell was drafted from while a NEWER gather of the same pin had found no lidar, or had failed
  to read it. Now the newest succeeded gather that asked for the lidar decides.
* The reason tells apart: no gather at all (none made, the newest failed, one still running);
  a gather that found no lidar at the address (with ``BASIS-GEO-010``); a lidar read that failed
  (with its code); lidar read but no shell beside it (``GEO_SHELL`` off); a shell whose points
  could not be read. Before, the first three read "no public records gather stored a building
  shell (GEO_SHELL)", as if a setting were off.
* What does not change: no pin, an unconfirmed pin, a shell gathered around an earlier pin, the
  newest of two shells, and a gather that did not ask for the lidar or failed as a whole (it is
  passed over, and the shell before it stands).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from dbtest_support import Factory
from sqlalchemy.ext.asyncio import AsyncSession

from basis.activities.draft_inputs import ExteriorChoice, exterior_choice, exterior_source
from basis.db.models import GeoGather, PropertyPin
from basis.errors.codes import E
from basis.geo import noaa, trace, usgs_tiles

pytestmark = pytest.mark.integration

LAT, LON = 41.60, -93.60
T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
SHELL = {"method": "basis.geo.shell (EVAL_REPORT 105)", "code": None, "refusals": []}
FEDERAL = trace.FEDERAL_LIDAR_SOURCE


def outcome(status: str, code: str | None = None, source: str = FEDERAL) -> dict[str, Any]:
    return {"source": source, "kind": "lidar", "status": status, "code": code, "seconds": 0.1}


OK = [outcome("ok")]
NO_LIDAR = [outcome("none", E.GEO_NO_LIDAR)]
VIEW_ONLY = [{"source": "state", "kind": "current", "status": "ok", "year": 2020}]


class Study:
    """One study with a pin, and gathers added oldest first (each an hour after the last)."""

    def __init__(self, session: AsyncSession, study_id: uuid.UUID) -> None:
        self.session, self.id, self.hour = session, study_id, 0

    async def pin(self, *, confirmed: bool = True, point: bool = True, north: float = 0.0) -> None:
        self.session.add(
            PropertyPin(
                study_id=self.id,
                address=None if point else "a typed address",
                lat=LAT + north if point else None,
                lon=LON if point else None,
                source="engineer",
                confirmed=confirmed,
                version=1,
            )
        )
        await self.session.flush()

    async def gather(
        self,
        *,
        status: str = "succeeded",
        sources: list[dict[str, Any]] | None = None,
        lidar: dict[str, Any] | None = None,
        north: float = 0.0,
        code: str | None = None,
    ) -> uuid.UUID:
        self.hour += 1
        ended = status in ("succeeded", "failed")
        row = GeoGather(
            id=uuid.uuid4(),
            study_id=self.id,
            status=status,
            pin_version=1,
            lat=LAT + north,
            lon=LON,
            sources=sources if sources is not None else [],
            lidar=lidar,
            code=code,
            created_at=T0 + timedelta(hours=self.hour),
            finished_at=T0 + timedelta(hours=self.hour, minutes=5) if ended else None,
        )
        self.session.add(row)
        await self.session.flush()
        return row.id

    async def shell(self, project: str = "P_2018", **more: Any) -> uuid.UUID:
        return await self.gather(
            sources=OK, lidar={"project": project, "year": 2018, "shell": SHELL}, **more
        )

    async def choice(self) -> ExteriorChoice:
        return await exterior_choice(self.session, self.id)


@pytest.fixture
async def study(session: AsyncSession) -> Study:
    return Study(session, (await Factory(session).study()).id)


# --------------------------------------------------------------------------- the pin, as before


async def test_no_pin_no_point_or_no_confirmation_come_first(study: Study) -> None:
    assert await study.choice() == ExteriorChoice(None, "the study has no pin on the building")
    await study.pin(point=False)
    await study.shell()
    assert (await study.choice()).reason == "the study has no pin on the building"


async def test_an_unconfirmed_pin_drafts_nothing(study: Study) -> None:
    await study.pin(confirmed=False)
    await study.shell()
    assert await study.choice() == ExteriorChoice(
        None, "the pin is not confirmed (nothing is measured before it)"
    )


# --------------------------------------------------------------------------- the shell, as before


async def test_the_newest_of_two_shells_is_the_source(study: Study) -> None:
    await study.pin()
    await study.shell("P_2012")
    newest = await study.shell("P_2018")
    got = await study.choice()
    assert got.source is not None and (got.reason, got.code) == (None, None)
    assert (got.source.gather_id, got.source.project) == (str(newest), "P_2018")
    assert await exterior_source(study.session, study.id) == (got.source, None)


async def test_a_shell_gathered_around_an_earlier_pin_is_of_another_place(study: Study) -> None:
    await study.pin(north=0.001)  # the pin has moved 111 m since
    await study.shell()
    assert await study.choice() == ExteriorChoice(
        None, "the newest shell was gathered around an earlier pin"
    )


# --------------------------------------------------------------------------- the defect


@pytest.mark.regression
async def test_a_newer_gather_with_no_lidar_is_not_passed_over_for_an_older_shell(
    study: Study,
) -> None:
    """Until section 161 the older shell was drafted from here."""
    await study.pin()
    await study.shell()
    await study.gather(sources=NO_LIDAR, lidar=None)
    got = await study.choice()
    assert got.source is None
    assert got.reason == (
        "the newest public records gather found no lidar at this address (BASIS-GEO-010)"
    )
    assert got.code == E.GEO_NO_LIDAR == "BASIS-GEO-010"


@pytest.mark.regression
async def test_a_newer_gather_whose_lidar_read_failed_is_not_passed_over_either(
    study: Study,
) -> None:
    await study.pin()
    await study.shell()
    await study.gather(sources=[outcome("failed", E.GEO_SOURCE_TIMEOUT)], lidar=None)
    got = await study.choice()
    assert got.source is None and got.code == E.GEO_SOURCE_TIMEOUT
    assert got.reason == (
        f"the lidar could not be read at the newest public records gather ({E.GEO_SOURCE_TIMEOUT})"
    )


@pytest.mark.regression
async def test_a_newer_gather_with_lidar_but_no_shell_or_an_unread_one_is_not_passed_over(
    study: Study,
) -> None:
    """The same rule for the two other ways a gather that asked has no shell to draft from."""
    await study.pin()
    await study.shell()
    await study.gather(sources=OK, lidar={"project": "P_2020", "year": 2020})
    got = await study.choice()
    assert got.source is None and "stored no building shell (GEO_SHELL is off)" in (
        got.reason or ""
    )
    await study.gather(
        sources=OK, lidar={"project": "P_2021", "shell": {"code": E.GEO_LIDAR_UNREADABLE}}
    )
    got = await study.choice()
    assert (got.source, got.code) == (None, E.GEO_LIDAR_UNREADABLE)


async def test_the_second_source_failing_after_the_first_had_none_is_a_failed_read(
    study: Study,
) -> None:
    await study.pin()
    await study.gather(
        sources=[*NO_LIDAR, outcome("failed", E.GEO_LIDAR_UNREADABLE, noaa.SOURCE)], lidar=None
    )
    got = await study.choice()
    assert got.code == E.GEO_LIDAR_UNREADABLE and "could not be read" in (got.reason or "")


async def test_a_source_that_failed_before_one_with_none_is_still_a_failed_read(
    study: Study,
) -> None:
    """Three sources: the second could not be read and the third has none. The address was
    not shown to have no lidar, so the reason is the failure, which another gather may mend."""
    await study.pin()
    await study.gather(
        sources=[
            *NO_LIDAR,
            outcome("failed", E.GEO_SOURCE_TIMEOUT, noaa.SOURCE),
            outcome("none", E.GEO_NO_LIDAR, usgs_tiles.SOURCE),
        ],
        lidar=None,
    )
    got = await study.choice()
    assert got.code == E.GEO_SOURCE_TIMEOUT and "could not be read" in (got.reason or "")
    await study.gather(
        sources=[*NO_LIDAR, outcome("none", E.GEO_NO_LIDAR, noaa.SOURCE)], lidar=None
    )
    assert (await study.choice()).code == E.GEO_NO_LIDAR


async def test_a_newer_gather_that_did_not_ask_for_the_lidar_leaves_the_shell_before_it(
    study: Study,
) -> None:
    """``GEO_LIDAR`` off says nothing about the lidar: not the newest record of it."""
    await study.pin()
    older = await study.shell()
    await study.gather(sources=VIEW_ONLY, lidar=None)
    got = await study.choice()
    assert got.source is not None and got.source.gather_id == str(older)


async def test_a_newer_gather_that_failed_as_a_whole_or_is_running_leaves_the_shell_before_it(
    study: Study,
) -> None:
    await study.pin()
    older = await study.shell()
    await study.gather(status="failed", code=E.GEO_GATHER_FAILED)
    await study.gather(status="running")
    got = await study.choice()
    assert got.source is not None and got.source.gather_id == str(older)


async def test_a_shell_after_a_gather_with_no_lidar_is_the_source(study: Study) -> None:
    """The newest decides in both directions: lidar found later is drafted from."""
    await study.pin()
    await study.gather(sources=NO_LIDAR, lidar=None)
    newest = await study.shell()
    got = await study.choice()
    assert got.source is not None and got.source.gather_id == str(newest)


async def test_newest_is_by_when_a_gather_finished(study: Study, session: AsyncSession) -> None:
    await study.pin()
    first = await study.shell()
    second = await study.gather(sources=NO_LIDAR, lidar=None)
    # the first one finished last (it was slower): it is the newest record
    row = await session.get(GeoGather, first)
    assert row is not None
    row.finished_at = T0 + timedelta(days=1)
    await session.flush()
    got = await study.choice()
    assert got.source is not None and got.source.gather_id == str(first) != str(second)


# --------------------------------------------------------------------------- the reasons


async def test_no_gather_at_all_says_so(study: Study) -> None:
    await study.pin()
    assert await study.choice() == ExteriorChoice(
        None, "no public records gather has been made for this study"
    )


async def test_a_gather_still_running_says_so(study: Study) -> None:
    await study.pin()
    await study.gather(status="queued")
    assert await study.choice() == ExteriorChoice(None, "no public records gather has finished yet")


async def test_only_a_failed_gather_names_its_code(study: Study) -> None:
    await study.pin()
    await study.gather(status="failed", code=E.GEO_GATHER_FAILED)
    assert await study.choice() == ExteriorChoice(
        None,
        f"no public records gather has succeeded: the newest failed ({E.GEO_GATHER_FAILED})",
        E.GEO_GATHER_FAILED,
    )
    # a failed gather with no code (none is written that way) still reads as a sentence
    await study.gather(status="failed")
    assert await study.choice() == ExteriorChoice(
        None, "no public records gather has succeeded: the newest failed"
    )


async def test_only_gathers_that_did_not_ask_say_the_lidar_was_not_asked(study: Study) -> None:
    await study.pin()
    await study.gather(sources=VIEW_ONLY, lidar=None)
    assert await study.choice() == ExteriorChoice(
        None, "no public records gather asked for the lidar (GEO_LIDAR)"
    )


async def test_lidar_with_no_shell_beside_it_is_the_shell_setting(study: Study) -> None:
    await study.pin()
    await study.gather(sources=OK, lidar={"project": "P_2018", "year": 2018})
    assert await study.choice() == ExteriorChoice(
        None,
        "the newest public records gather read the lidar but stored no building shell "
        "(GEO_SHELL is off)",
        cause="no_shell",
    )


async def test_a_shell_whose_points_could_not_be_read_names_its_code(study: Study) -> None:
    await study.pin()
    await study.gather(
        sources=OK, lidar={"project": "P_2018", "shell": {"code": E.GEO_LIDAR_UNREADABLE}}
    )
    assert await study.choice() == ExteriorChoice(
        None,
        f"the shell could not be read ({E.GEO_LIDAR_UNREADABLE})",
        E.GEO_LIDAR_UNREADABLE,
        cause="no_shell",
    )


async def test_a_gather_around_an_earlier_pin_is_stale_whatever_it_found(study: Study) -> None:
    await study.pin(north=0.001)
    await study.gather(sources=NO_LIDAR, lidar=None)
    assert await study.choice() == ExteriorChoice(
        None, "the newest lidar read was gathered around an earlier pin"
    )


async def test_every_reason_with_a_gather_names_the_public_records_or_the_pin(
    study: Study,
) -> None:
    """The app chooses the engineer's next step from the sentence (``notUsedHint`` in
    ``web/live/measure-drafts.js``): "no public records gather" and "could not be read" send
    them to gather again; no lidar at the address does not (gathering again finds none)."""
    await study.pin()
    await study.gather(sources=NO_LIDAR, lidar=None)
    reason = (await study.choice()).reason or ""
    assert "no public records gather" not in reason and "could not be read" not in reason
    await study.gather(sources=[outcome("failed", E.GEO_SOURCE_HTTP)], lidar=None)
    assert "could not be read" in ((await study.choice()).reason or "")
