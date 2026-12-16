"""``GET /v1/ops/measure-sources`` over HTTP (docs/api/MEASURE_SOURCES.md, EVAL_REPORT 161), on
the real app and database:

* operators only: 401 without a token, 403 for a firm's owner, 200 for an operator;
* one row a study, newest first, any firm, with the firm's name; ``org_id`` keeps one firm's;
* a study with nothing says so (no pin, no gather, zero counts);
* the pin by what it is (placed, confirmed, the typed-address check), the newest gather with
  its lidar outcome for each case (used with a shell drafted or refused, the second source,
  none at the address, a failed read, not asked), a gather that has not succeeded, a gather
  made around an earlier pin, the settings the record stored;
* the counts of captures (all, succeeded) and saved street views;
* the roof, siding and gutter rows of the current revision only: on a lidar draft, unverified,
  not drafted with the reasons most rows first; an interior row and a second row of a quantity
  measured once are not counted;
* no address, owner or coordinate anywhere in the response;
* paging: ``limit`` and ``next_cursor`` walk every study once (studies created in the same
  instant included); a cursor this list did not issue is 422 invalid-cursor; ``limit`` and
  ``org_id`` out of range are 422.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, build_api_app
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from basis.db.enums import Bucket, ClassificationMethod
from basis.db.models import (
    Asset,
    GeoGather,
    PropertyCapture,
    PropertyPin,
    SavedStreetView,
    Study,
    Takeoff,
)
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import noaa, trace
from basis.geo.gather import GatherConfig
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

OPERATOR = "ops-admin"
URL = "/v1/ops/measure-sources"
LAT, LON = 41.6012345, -93.6054321  # a made-up point; it must never be served
ADDRESS = "410 Made Up Lane, Nowhere"
T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
SETTINGS = GatherConfig().lidar_settings()
NO_LIDAR = "the newest public records gather found no lidar at this address (BASIS-GEO-010)"
UNCONFIRMED = "the pin is not confirmed (nothing is measured before it)"
DATED = {
    "source": "us-3dep-lidar",
    "what": "lidar survey",
    "start": "2018-04-09",
    "end": "2018-04-09",
    "precision": "day",
    "how": "data",
    "note": "flown",
}


@pytest.fixture
async def ops(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    app = build_api_app(
        api_settings(database_url, ops_operator_uids=(OPERATOR,)), sessionmaker, storage, verifier
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as c:
        yield Api(c)


class Rows:
    """Direct writes of what the workers and the engineer leave; each call commits."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self.sm, self.hour = sessionmaker, 0

    async def add(self, *rows: Any) -> None:
        async with session_scope(self.sm) as session:
            session.add_all(rows)

    async def pin(self, sid: str, **kw: Any) -> None:
        values = {
            "study_id": uuid.UUID(sid),
            "address": ADDRESS,
            "lat": LAT,
            "lon": LON,
            "source": "engineer",
            "confirmed": True,
            "version": 1,
        }
        await self.add(PropertyPin(**{**values, **kw}))

    async def gather(self, sid: str, **kw: Any) -> uuid.UUID:
        self.hour += 1
        status = kw.get("status", "succeeded")
        at = T0 + timedelta(hours=self.hour)
        values = {
            "id": uuid.uuid4(),
            "study_id": uuid.UUID(sid),
            "status": status,
            "pin_version": 1,
            "lat": LAT,
            "lon": LON,
            "sources": [],
            "lidar": None,
            "code": E.GEO_COMPLETED if status == "succeeded" else None,
            "created_at": at,
            "finished_at": at + timedelta(minutes=3) if status in ("succeeded", "failed") else None,
        }
        row = GeoGather(**{**values, **kw})
        await self.add(row)
        return row.id

    async def capture(self, sid: str, status: str) -> None:
        await self.add(PropertyCapture(study_id=uuid.UUID(sid), status=status, pin_version=1))

    async def street_view(self, sid: str, by: uuid.UUID) -> None:
        await self.add(
            SavedStreetView(
                study_id=uuid.UUID(sid),
                pano_id=f"pano-{uuid.uuid4().hex[:8]}",
                heading_deg=10.0,
                pitch_deg=0.0,
                zoom=1.0,
                saved_by=by,
            )
        )

    async def takeoff(self, sid: str, inputs: dict[str, Any], *, revision: int = 1) -> None:
        asset = Asset(
            id=uuid.uuid4(),
            study_id=uuid.UUID(sid),
            revision=revision,
            category="Exterior",
            bucket=Bucket.Y27_5,
            recovery_period=Decimal("27.5"),
            method=ClassificationMethod.RULE,
        )
        await self.add(asset)
        await self.add(
            Takeoff(
                study_id=asset.study_id,
                asset_id=asset.id,
                quantity=Decimal("10"),
                unit="SF",
                inputs=inputs,
            )
        )


@pytest.fixture
def rows(sessionmaker: async_sessionmaker[AsyncSession]) -> Rows:
    return Rows(sessionmaker)


def lidar_outcome(status: str, code: str | None = None, source: str | None = None) -> Any:
    return {
        "source": source or trace.FEDERAL_LIDAR_SOURCE,
        "kind": "lidar",
        "status": status,
        "code": code,
    }


def drafted(label: str, **record: Any) -> dict[str, Any]:
    draft = {"drawn_by": md.SHELL_DRAWN_BY, "verified": False, **record}
    return {"component": label, "quantity_source": "draft", md.DRAFT: draft}


def kept(label: str, reason: str, code: str) -> dict[str, Any]:
    return {"component": label, "draft_not_used": reason, "draft_not_used_code": code}


async def listed(api: Api, **params: Any) -> dict[str, Any]:
    response = await api.get(OPERATOR, URL, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def one(api: Api, sid: str) -> dict[str, Any]:
    (item,) = [i for i in (await listed(api))["items"] if i["study_id"] == sid]
    return item


# --------------------------------------------------------------------------- who may read


async def test_only_an_operator_may_read(ops: Api, api: Api) -> None:
    await ops.create_study("alice")
    assert (await ops.client.get(URL)).status_code == 401
    refused = await ops.get("alice", URL)  # the owner of her firm; not an operator
    assert refused.status_code == 403
    assert refused.headers["content-type"].startswith("application/problem+json")
    assert refused.json()["code"] == E.API_NOT_OPERATOR
    assert refused.json()["type"].endswith("/not-operator")
    assert (await ops.get(OPERATOR, URL)).status_code == 200
    # an app with no operators configured grants nobody
    assert (await api.get(OPERATOR, URL)).status_code == 403


# --------------------------------------------------------------------------- the row


async def test_a_study_with_nothing_says_so(ops: Api, seed: Seed) -> None:
    study = await ops.create_study("alice", "Elm house")
    body = await listed(ops)
    assert body["next_cursor"] is None
    (item,) = body["items"]
    assert item == {
        "study_id": study["id"],
        "property_name": "Elm house",
        "status": study["status"],
        "revision": 1,
        "created_at": item["created_at"],
        "org_id": str(await seed.personal_org("alice")),
        "firm_name": item["firm_name"],
        "pin": None,
        "gathers": 0,
        "gather": None,
        "captures": 0,
        "captures_succeeded": 0,
        "saved_street_views": 0,
        "exterior": {
            "rows": 0,
            "from_lidar_draft": 0,
            "from_earth_draft": 0,
            "drafts_unverified": 0,
            "not_drafted": 0,
            "reasons": [],
        },
    }
    assert isinstance(item["firm_name"], str) and item["firm_name"]
    assert datetime.fromisoformat(item["created_at"]).tzinfo is not None


async def test_an_empty_platform_is_an_empty_page(ops: Api) -> None:
    assert await listed(ops) == {"items": [], "next_cursor": None}


async def test_a_study_drafted_from_the_lidar(ops: Api, rows: Rows, seed: Seed) -> None:
    sid = (await ops.create_study("alice"))["id"]
    alice = await seed.user("alice")
    await rows.pin(
        sid, source="search", placement_check={"status": "refused", "code": E.GEO_PIN_AMBIGUOUS}
    )
    await rows.gather(sid, status="failed", code=E.GEO_GATHER_FAILED)  # an earlier try
    lidar = {
        "project": "IA_Test_2020",
        "year": 2020,
        "shell": {"method": "m", "code": E.GEO_LIDAR_FOOTPRINT_UNCERTAIN},
        "structure": {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE},
        trace.SETTINGS: SETTINGS,
    }
    newest = await rows.gather(sid, sources=[lidar_outcome("ok")], lidar=lidar)
    for status in ("succeeded", "succeeded", "failed"):
        await rows.capture(sid, status)
    await rows.street_view(sid, alice.id)
    await rows.street_view(sid, alice.id)
    await rows.takeoff(sid, drafted("roof"))
    await rows.takeoff(sid, drafted("gutter", verified=True))
    await rows.takeoff(sid, drafted("roof", replaced_by="engineer"))
    refused = f"no walls drafted ({E.GEO_LIDAR_FOOTPRINT_UNCERTAIN})"
    await rows.takeoff(sid, kept("siding", refused, E.MEASURE_EXTERIOR_NOT_DRAFTED))
    # not counted: an interior row, a second row of a quantity measured once, another revision
    await rows.takeoff(sid, {"component": "flooring", "draft_not_used": "x"})
    await rows.takeoff(sid, {**drafted("roof"), "measured_with_asset": str(uuid.uuid4())})
    await rows.takeoff(sid, drafted("roof"), revision=2)
    await rows.takeoff(sid, {"quantity_source": "engineer"})  # inputs with no component

    item = await one(ops, sid)
    assert item["pin"] == {
        "placed": True,
        "confirmed": True,
        "check": "refused",
        "check_code": E.GEO_PIN_AMBIGUOUS,
    }
    assert item["gathers"] == 2
    gather = item["gather"]
    assert (gather["id"], gather["status"], gather["code"]) == (
        str(newest),
        "succeeded",
        E.GEO_COMPLETED,
    )
    assert gather["stale"] is False and gather["finished_at"] > gather["requested_at"]
    assert gather["lidar"] == {
        "outcome": "used",
        "source": trace.FEDERAL_LIDAR_SOURCE,
        "project": "IA_Test_2020",
        "year": 2020,
        "code": None,
        "shell": "refused",
        "shell_code": E.GEO_LIDAR_FOOTPRINT_UNCERTAIN,
        "footprint_on_record": False,
        "captured": None,
        "settings": json.loads(json.dumps(SETTINGS)),
    }
    assert (item["captures"], item["captures_succeeded"], item["saved_street_views"]) == (3, 2, 2)
    assert item["exterior"] == {
        "rows": 4,
        "from_lidar_draft": 3,
        "from_earth_draft": 0,
        "drafts_unverified": 1,
        "not_drafted": 1,
        "reasons": [{"reason": refused, "code": E.MEASURE_EXTERIOR_NOT_DRAFTED, "rows": 1}],
    }


@pytest.mark.parametrize(
    ("sources", "lidar", "expected"),
    [
        (
            [lidar_outcome("none", E.GEO_NO_LIDAR)],
            None,
            {"outcome": "none", "source": trace.FEDERAL_LIDAR_SOURCE, "code": E.GEO_NO_LIDAR},
        ),
        (
            [lidar_outcome("failed", E.GEO_SOURCE_TIMEOUT)],
            None,
            {
                "outcome": "failed",
                "source": trace.FEDERAL_LIDAR_SOURCE,
                "code": E.GEO_SOURCE_TIMEOUT,
            },
        ),
        (
            [{"source": "state", "kind": "current", "status": "ok"}],
            None,
            {"outcome": "off", "source": None, "code": None},
        ),
        (
            [lidar_outcome("none", E.GEO_NO_LIDAR), lidar_outcome("ok", source=noaa.SOURCE)],
            {"source": noaa.SOURCE, "project": "noaa-1234", "year": 2019},
            {
                "outcome": "used",
                "source": noaa.SOURCE,
                "project": "noaa-1234",
                "year": 2019,
                "shell": "off",
            },
        ),
        (
            [lidar_outcome("ok")],
            {
                "project": "P_2018",
                "shell": {"method": "m", "code": None},
                "structure": {"outline": [[0, 0]]},
            },
            {"outcome": "used", "shell": "drafted", "year": None, "footprint_on_record": True},
        ),
        (
            [lidar_outcome("ok")],
            {"project": "P_2018", "shell": {"code": E.GEO_LIDAR_UNREADABLE}},
            {"outcome": "used", "shell": "unread", "shell_code": E.GEO_LIDAR_UNREADABLE},
        ),
        (  # GEO_SOURCE_DATES (EVAL_REPORT 178): the survey's date as stored
            [lidar_outcome("ok")],
            {"project": "P_2018", "captured": DATED},
            {"outcome": "used", "shell": "off", "captured": DATED},
        ),
        (  # a malformed stored date is not shown
            [lidar_outcome("ok")],
            {"project": "P_2018", "captured": {**DATED, "precision": "exactly"}},
            {"outcome": "used", "shell": "off"},
        ),
    ],
)
async def test_the_newest_gathers_lidar_outcome_case_by_case(
    ops: Api, rows: Rows, sources: list[Any], lidar: Any, expected: dict[str, Any]
) -> None:
    sid = (await ops.create_study("alice"))["id"]
    await rows.gather(sid, sources=sources, lidar=lidar)
    got = (await one(ops, sid))["gather"]["lidar"]
    blank = dict.fromkeys(
        (
            "source",
            "project",
            "year",
            "code",
            "shell",
            "shell_code",
            "footprint_on_record",
            "captured",
        )
    )
    used = {"source": trace.FEDERAL_LIDAR_SOURCE, "project": "P_2018"}
    base = {**blank, **(used if expected["outcome"] == "used" else {})}
    # a record from before the settings were stored, and a gather with no record: null here
    assert got == {**base, **expected, "settings": None}


async def test_a_study_whose_newest_gather_found_no_lidar_and_kept_the_formula(
    ops: Api, rows: Rows
) -> None:
    """The owner's question, answered on one row: which house did not use the lidar, and why."""
    sid = (await ops.create_study("alice"))["id"]
    await rows.pin(sid)
    await rows.gather(sid, sources=[lidar_outcome("none", E.GEO_NO_LIDAR)])
    for label in ("roof", "siding", "gutter"):
        await rows.takeoff(sid, kept(label, NO_LIDAR, E.GEO_NO_LIDAR))
    await rows.takeoff(sid, kept("roof", UNCONFIRMED, E.MEASURE_EXTERIOR_NOT_DRAFTED))
    item = await one(ops, sid)
    assert item["gather"]["lidar"]["outcome"] == "none"
    assert item["exterior"] == {
        "rows": 4,
        "from_lidar_draft": 0,
        "from_earth_draft": 0,
        "drafts_unverified": 0,
        "not_drafted": 4,
        "reasons": [
            {"reason": NO_LIDAR, "code": E.GEO_NO_LIDAR, "rows": 3},
            {"reason": UNCONFIRMED, "code": E.MEASURE_EXTERIOR_NOT_DRAFTED, "rows": 1},
        ],
    }


@pytest.mark.parametrize("status", ["queued", "running", "failed"])
async def test_a_newest_gather_that_has_not_succeeded_reports_no_lidar(
    ops: Api, rows: Rows, status: str
) -> None:
    sid = (await ops.create_study("alice"))["id"]
    await rows.gather(sid, sources=[lidar_outcome("ok")], lidar={"project": "P_2018"})
    code = E.GEO_GATHER_FAILED if status == "failed" else None
    newest = await rows.gather(sid, status=status, code=code)
    gather = (await one(ops, sid))["gather"]
    assert (gather["id"], gather["status"], gather["code"]) == (str(newest), status, code)
    assert gather["lidar"] is None
    assert (gather["finished_at"] is None) == (status != "failed")


async def test_a_gather_made_around_an_earlier_pin_is_stale(ops: Api, rows: Rows) -> None:
    sid = (await ops.create_study("alice"))["id"]
    await rows.pin(sid, lat=LAT + 0.001)  # the pin has moved 111 m since
    await rows.gather(sid, sources=[lidar_outcome("ok")], lidar={"project": "P_2018"})
    assert (await one(ops, sid))["gather"]["stale"] is True


async def test_a_pin_with_an_address_alone_is_not_placed(ops: Api, rows: Rows) -> None:
    sid = (await ops.create_study("alice"))["id"]
    await rows.pin(sid, lat=None, lon=None, confirmed=False)
    assert (await one(ops, sid))["pin"] == {
        "placed": False,
        "confirmed": False,
        "check": None,
        "check_code": None,
    }


async def test_the_rows_counted_are_the_current_revisions(
    ops: Api, rows: Rows, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await ops.create_study("alice"))["id"]
    await rows.takeoff(sid, drafted("roof"))
    await rows.takeoff(sid, kept("roof", NO_LIDAR, E.GEO_NO_LIDAR), revision=2)
    await rows.takeoff(sid, kept("siding", NO_LIDAR, E.GEO_NO_LIDAR), revision=2)
    first = (await one(ops, sid))["exterior"]
    assert (first["rows"], first["from_lidar_draft"], first["not_drafted"]) == (1, 1, 0)
    async with session_scope(sessionmaker) as session:
        await session.execute(update(Study).where(Study.id == uuid.UUID(sid)).values(revision=2))
    item = await one(ops, sid)
    assert item["revision"] == 2
    assert (item["exterior"]["rows"], item["exterior"]["from_lidar_draft"]) == (2, 0)
    assert item["exterior"]["reasons"] == [{"reason": NO_LIDAR, "code": E.GEO_NO_LIDAR, "rows": 2}]


async def test_one_studys_records_never_count_for_another(ops: Api, rows: Rows, seed: Seed) -> None:
    quiet = (await ops.create_study("alice", "Quiet"))["id"]
    busy = (await ops.create_study("alice", "Busy"))["id"]
    alice = await seed.user("alice")
    await rows.pin(busy)
    await rows.gather(busy, sources=[lidar_outcome("ok")], lidar={"project": "P_2018"})
    await rows.capture(busy, "succeeded")
    await rows.street_view(busy, alice.id)
    await rows.takeoff(busy, drafted("roof"))
    item = await one(ops, quiet)
    assert (item["pin"], item["gather"], item["gathers"]) == (None, None, 0)
    assert (item["captures"], item["captures_succeeded"], item["saved_street_views"]) == (0, 0, 0)
    assert item["exterior"]["rows"] == 0
    assert (await one(ops, busy))["exterior"]["rows"] == 1


async def test_nothing_says_where_the_property_is_or_whose(ops: Api, rows: Rows) -> None:
    sid = (await ops.create_study("alice", "Elm house"))["id"]
    check = {
        "status": "moved",
        "code": None,
        "searched": [LON, LAT],
        "point": [LON + 0.0001, LAT],
        "moved_m": 8.3,
        "why": "the address point of 410 Made Up Lane is on this building",
        "address_point": {"address": ADDRESS, "point": [LON, LAT]},
    }
    await rows.pin(sid, place_label="Made Up Lane 410", source="search", placement_check=check)
    lidar = {
        "project": "P_2018",
        "bbox": [LON - 0.001, LAT - 0.001, LON + 0.001, LAT + 0.001],
        "shell": {"method": "m", "roof_outline": [[LON, LAT]], "centre": [LON, LAT]},
        "structure": {"outline": [[LON, LAT]], "owner": "Pat Owner"},
    }
    await rows.gather(sid, sources=[lidar_outcome("ok")], lidar=lidar)
    response = await ops.get(OPERATOR, URL)
    text = response.text
    for secret in (str(LAT), str(LON), "41.60", "93.60", "Made Up", "Pat Owner", "Nowhere"):
        assert secret not in text, secret

    def keys(value: Any) -> set[str]:
        if isinstance(value, dict):
            return set(value) | {k for v in value.values() for k in keys(v)}
        if isinstance(value, list):
            return {k for v in value for k in keys(v)}
        return set()

    forbidden = {"lat", "lon", "address", "place_label", "owner", "bbox", "outline", "email"}
    forbidden |= {"searched", "point", "address_point", "why", "roof_outline", "centre"}
    assert not keys(response.json()) & forbidden
    assert (await one(ops, sid))["pin"]["check"] == "moved"


# --------------------------------------------------------------------------- firms and pages


async def test_any_firm_newest_first_and_one_firm_by_org_id(ops: Api, seed: Seed) -> None:
    first = (await ops.create_study("alice", "A1"))["id"]
    second = (await ops.create_study("bob", "B1"))["id"]
    third = (await ops.create_study("alice", "A2"))["id"]
    alice, bob = await seed.personal_org("alice"), await seed.personal_org("bob")
    everyone = (await listed(ops))["items"]
    assert [i["study_id"] for i in everyone] == [third, second, first]
    assert [i["org_id"] for i in everyone] == [str(alice), str(bob), str(alice)]
    assert everyone[0]["firm_name"] == everyone[2]["firm_name"] != everyone[1]["firm_name"]
    assert [i["study_id"] for i in (await listed(ops, org_id=str(alice)))["items"]] == [
        third,
        first,
    ]
    assert [i["study_id"] for i in (await listed(ops, org_id=str(bob)))["items"]] == [second]
    assert await listed(ops, org_id=str(uuid.uuid4())) == {"items": [], "next_cursor": None}


async def test_an_archived_study_is_listed(ops: Api) -> None:
    sid = (await ops.create_study("alice"))["id"]
    assert (await ops.delete("alice", f"/v1/studies/{sid}")).status_code == 200
    assert (await one(ops, sid))["status"] == "archived"


async def test_the_pages_walk_every_study_once(
    ops: Api, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    made = [(await ops.create_study("alice", f"S{n}"))["id"] for n in range(5)]
    other = (await ops.create_study("bob", "B"))["id"]
    # three of them created in the same instant: the id breaks the tie
    async with session_scope(sessionmaker) as session:
        await session.execute(
            update(Study)
            .where(Study.id.in_([uuid.UUID(s) for s in made[1:4]]))
            .values(created_at=T0)
        )
    whole = [i["study_id"] for i in (await listed(ops, limit=100))["items"]]
    assert sorted(whole) == sorted([*made, other]) and len(whole) == 6
    tied = whole[-3:]
    assert sorted(tied) == sorted(made[1:4]) and tied == sorted(tied, reverse=True)
    for limit in (1, 2, 4, 6, 7):
        seen: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            params = {"limit": limit, **({} if cursor is None else {"cursor": cursor})}
            body = await listed(ops, **params)
            assert len(body["items"]) <= limit
            seen += [i["study_id"] for i in body["items"]]
            cursor = body["next_cursor"]
            pages += 1
            assert pages <= 6, f"a cursor that does not move on (limit {limit})"
            if cursor is None:
                break
        assert seen == whole, limit
        assert pages == -(-6 // limit), limit  # no empty last page
    # the cursor keeps the firm filter the caller sends with it
    alice_only = await listed(ops, limit=2, org_id=(await listed(ops))["items"][1]["org_id"])
    assert alice_only["next_cursor"] is not None and len(alice_only["items"]) == 2


@pytest.mark.parametrize(
    "cursor",
    ["x", "2026-12-01T12:00:00+00:00", "2026-12-01T12:00:00|" + str(uuid.UUID(int=1)), "a|b"],
)
async def test_a_cursor_this_list_did_not_issue_is_refused(ops: Api, cursor: str) -> None:
    await ops.create_study("alice")
    response = await ops.get(OPERATOR, URL, params={"cursor": cursor})
    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/invalid-cursor") and body["code"] == E.API_INVALID_CURSOR


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": "many"},
        {"org_id": "not-a-uuid"},
        {"cursor": ""},
        {"cursor": "c" * 81},
    ],
)
async def test_parameters_out_of_range_are_refused(ops: Api, params: dict[str, Any]) -> None:
    response = await ops.get(OPERATOR, URL, params=params)
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")


async def test_the_default_page_is_fifty_and_the_most_is_a_hundred(
    ops: Api, sessionmaker: async_sessionmaker[AsyncSession], seed: Seed
) -> None:
    owner = await seed.user("alice")
    org = await seed.personal_org("alice")
    async with session_scope(sessionmaker) as session:
        session.add_all(
            Study(org_id=org, created_by=owner.id, property_name=f"S{n}") for n in range(103)
        )
    assert len((await listed(ops))["items"]) == 50
    page = await listed(ops, limit=100)
    assert len(page["items"]) == 100 and page["next_cursor"] is not None
    rest = await listed(ops, limit=100, cursor=page["next_cursor"])
    assert len(rest["items"]) == 3 and rest["next_cursor"] is None


async def test_a_page_costs_the_same_queries_whatever_its_size(
    ops: Api, rows: Rows, seed: Seed, db_engine: AsyncEngine
) -> None:
    """No table is read one study at a time: seven statements for the list itself."""
    statements: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    async def counted() -> list[str]:
        statements.clear()
        event.listen(db_engine.sync_engine, "before_cursor_execute", note)
        try:
            await listed(ops)
        finally:
            event.remove(db_engine.sync_engine, "before_cursor_execute", note)
        return [s for s in statements if s.lstrip().upper().startswith("SELECT")]

    alice = await seed.user("alice")

    async def study() -> None:
        sid = (await ops.create_study("alice"))["id"]
        await rows.pin(sid)
        await rows.gather(sid, sources=[lidar_outcome("ok")], lidar={"project": "P_2018"})
        await rows.capture(sid, "succeeded")
        await rows.street_view(sid, alice.id)
        await rows.takeoff(sid, drafted("roof"))

    await study()
    await listed(ops)  # the operator's own user row exists from here on
    one_study = await counted()
    for _ in range(5):
        await study()
    six_studies = await counted()
    assert len(six_studies) == len(one_study)
    tables = ("studies", "property_pins", "geo_gathers", "property_captures", "takeoffs")
    of_the_list = [s for s in one_study if any(f"FROM {t}" in s for t in tables)]
    assert len(of_the_list) == 6  # studies, pins, gathers twice, captures, takeoffs
    assert sum("FROM saved_street_views" in s for s in one_study) == 1
