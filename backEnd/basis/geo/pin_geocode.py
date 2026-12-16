"""The geocoder tier of the placement check (``CAPTURE_PIN_GEOCODER``, EVAL_REPORT 177; off).

The placement check (:mod:`basis.geo.pin_check`, EVAL_REPORT 140) reads the records round the
point the capture's search put the pin on: the national address points within 1 km and the
building footprints within 100 m. When the search lands far from the house (section 174: 808 m
on a road, 210 m on a commercial building, 3.1 km on a townhouse row) the records round that
point hold nothing for the typed address and the check refuses. This tier asks a second,
independent source where the address is, the free US Census Geocoder, and reads the same records
round its point.

**The standard it follows.** Geocoders rank their answers by match level: an address point or
rooftop first, then a parcel, then a number interpolated along a street's address range, then a
street, ZIP or city centroid; when the better level has no answer the next is tried (the
"cascade"). The Census Geocoder only interpolates (its own FAQ: the coordinate is "calculated
along an address range" of TIGER/Line's potential ranges), so its point is the lowest of these
levels: on the street, a median 32 m from the house's outline (EVAL_REPORT 140.4). So the point
is never the answer here. It only says *where to look*: the records round it (an address point
carrying the typed number and street, the one footprint whose recorded address is the typed
one) still decide, by the check's own rules, with nothing tied by position.

1. Asked only after the check refused for want of a record (``E.GEO_PIN_NO_ADDRESS_POINT``,
   ``E.GEO_PIN_OFF_BUILDING``), with a house number and street typed, never where the records
   already disagree (two address points, two footprints carrying the address), never over a
   building a record named. A check that named a building is never changed.
2. The geocoder's answer is used only when its state (and ZIP, where both have one) is the typed
   line's: a match in another town is not this address.
3. Round its point: the footprints, and the address points when the point is farther than
   :data:`basis.geo.pin_check.NEAR_M` from the search's (nearer, NAD's 1 km circle round the
   search's point already covered it).
4. The records decide as :func:`basis.geo.pin_check.decide` does, with the pin's own building
   never taken (``use_pin`` false). Two places carrying the address (one near the search, one
   near the geocoder; or two near the geocoder) are sources that disagree: refused
   (``E.GEO_PIN_AMBIGUOUS``), the engineer places the pin.
5. A geocoder that fails, is slow (more than :data:`BUDGET_S`) or matches nothing is recorded
   and the refusal stands: it never stops or delays a capture past that budget.

Only the typed address line is sent (the Census Geocoder's one-line form); nothing about the
study or the person. The Census Bureau's address ranges are federal work.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import structures
from basis.geo.http import PoliteClient, SourceError

logger = logging.getLogger(__name__)

CENSUS_URL: Final = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
CENSUS_BENCHMARK: Final = "Public_AR_Current"
CENSUS_SOURCE: Final = "us-census-geocoder"  # its entry in sources.json holds the terms
#: The longest the tier waits for the geocoder, retries included. The Census Geocoder answered a
#: one-line request in 0.2 to 2 s in section 177's runs; a slower answer is dropped, not waited
#: for, so a down geocoder costs a capture at most this.
BUDGET_S: Final = 15.0

#: The two-letter codes of the states, DC and the territories the Census Geocoder covers.
STATES: Final = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH "
    "NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU AS MP".split()
)
_PLACE: Final = re.compile(r"(?:^|\s)([A-Z]{2})(?:\s+(\d{5})(?:-\d{4})?)?$")


@dataclass(frozen=True, slots=True)
class Geocoded:
    """A geocoder's answer for a typed line: ``point`` ``(lon, lat)`` or why none."""

    point: tuple[float, float] | None
    matched: str | None = None
    state: str | None = None
    zip: str | None = None
    why: str | None = None


Geocoder = Callable[[str], Awaitable[Geocoded]]


def typed_place(line: str) -> tuple[str | None, str | None]:
    """The state and five-digit ZIP at the end of a typed line, after its first comma
    (``"..., Springfield, IL 62701"`` -> ``("IL", "62701")``), each ``None`` when not typed. A
    line with no comma has no place typed (``"601 Example Rd"``: ``RD`` is no state)."""
    parts = [p.strip() for p in line.upper().split(",")]
    tail = [p for p in parts[1:] if p]
    if not tail:
        return None, None
    found = _PLACE.search(tail[-1])
    if found is None or found[1] not in STATES:
        return None, None
    return found[1], found[2]


def parse_census(answer: object) -> Geocoded:
    """The Census Geocoder's one-line JSON answer: its first match (the service orders them), or
    no match. Raises :class:`SourceError` when the answer is not the service's shape."""
    result = answer.get("result") if isinstance(answer, dict) else None
    matches = result.get("addressMatches") if isinstance(result, dict) else None
    if not isinstance(matches, list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE,
            f"the geocoder answered without matches: {str(answer)[:200]}",
            url=CENSUS_URL,
        )
    if not matches:
        return Geocoded(None, why="the geocoder matched no address range for the typed line")
    first = matches[0] if isinstance(matches[0], dict) else {}
    coords = first.get("coordinates") or {}
    parts = first.get("addressComponents") or {}
    try:
        point = (float(coords["x"]), float(coords["y"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE, "the geocoder's match has no coordinates", url=CENSUS_URL
        ) from exc
    if not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE, "the geocoder's match is off the globe", url=CENSUS_URL
        )
    return Geocoded(
        point,
        matched=str(first.get("matchedAddress") or "") or None,
        state=str(parts.get("state") or "").upper() or None,
        zip=str(parts.get("zip") or "")[:5] or None,
    )


async def census(client: PoliteClient, line: str) -> Geocoded:
    """The Census Geocoder's point for ``line`` (only the line is sent)."""
    answer = await client.get(
        CENSUS_URL, {"address": line, "benchmark": CENSUS_BENCHMARK, "format": "json"}
    )
    return parse_census(answer.json())  # an error page raises SourceError


def census_geocoder(client: PoliteClient) -> Geocoder:
    async def geocode(line: str) -> Geocoded:
        return await census(client, line)

    return geocode


def mismatch(answer: Geocoded, line: str) -> str | None:
    """Why the answer is not the typed line's place, or ``None``: another state, or another ZIP
    where both carry one. A line typed without a state is compared on its ZIP only."""
    state, zip_code = typed_place(line)
    if state is not None and answer.state is not None and state != answer.state:
        return f"the geocoder matched the address in another state ({answer.state})"
    if zip_code is not None and answer.zip is not None and zip_code != answer.zip:
        return "the geocoder matched the address in another ZIP code"
    return None


async def ask(
    geocoder: Geocoder, line: str, outcomes: list[dict[str, Any]], *, budget_s: float | None = None
) -> Geocoded | None:
    """The geocoder's answer, or ``None`` when it failed or took longer than ``budget_s``
    (:data:`BUDGET_S` when None; recorded in ``outcomes`` either way; never raised)."""
    started = time.monotonic()
    try:
        got = await asyncio.wait_for(geocoder(line), BUDGET_S if budget_s is None else budget_s)
    except SourceError as exc:
        outcomes.append(_outcome(started, "failed", exc.code))
        return None
    except TimeoutError:
        outcomes.append(_outcome(started, "failed", E.GEO_SOURCE_TIMEOUT))
        return None
    except Exception:  # an optional tier: any other failure is recorded, never raised
        logger.warning("the geocoder tier failed", exc_info=True)
        outcomes.append(_outcome(started, "failed", E.GEO_SOURCE_BAD_RESPONSE))
        return None
    outcomes.append(_outcome(started, "ok" if got.point is not None else "none"))
    return got


def _outcome(started: float, status: str, code: str | None = None) -> dict[str, Any]:
    return {
        "source": CENSUS_SOURCE,
        "status": status,
        "code": code,
        "seconds": round(time.monotonic() - started, 2),
    }


@dataclass(frozen=True, slots=True)
class SecondLook:
    """What the records round the geocoder's point said. ``decision`` is set only when they tie
    a building or refuse because the sources disagree; ``point`` is the geocoder's point when
    it was the typed line's place (the parcel tier may look round it too)."""

    record: dict[str, Any]
    footprints: tuple[pc.Footprint, ...]
    decision: pc.Decision | None = None
    point: tuple[float, float] | None = None
    found: pc.AddressPoint | None = None


async def second_look(
    client: PoliteClient,
    geocoder: Geocoder,
    line: str,
    parts: tuple[str, str],
    key: str,
    pin: tuple[float, float],
    footprints: Sequence[pc.Footprint],
    found: pc.AddressPoint | None,
    outcomes: list[dict[str, Any]],
    *,
    radius_m: float,
    margin_m: float,
    budget_s: float | None = None,
) -> SecondLook:
    """The records round the geocoder's point for the typed line (the module docstring's rules
    2 to 5). ``footprints`` and ``found`` are what the check read round the search's ``pin``."""
    rec: dict[str, Any] = {
        "asked": True,
        "source": CENSUS_SOURCE,
        "found": False,
        "point": None,
        "to_search_m": None,
        "matched": None,
        "tied": False,
        "why": None,
    }
    kept = tuple(footprints)
    answer = await ask(geocoder, line, outcomes, budget_s=budget_s)
    if answer is None:
        rec["why"] = "the geocoder did not answer"
        return SecondLook(rec, kept)
    if answer.point is None:
        rec["why"] = answer.why or "the geocoder matched nothing"
        return SecondLook(rec, kept)
    g = answer.point
    rec.update(
        found=True,
        point=[round(g[0], 7), round(g[1], 7)],
        to_search_m=round(pc.ground_m(pin, g), 1),
        matched=answer.matched,
    )
    wrong_place = mismatch(answer, line)
    if wrong_place is not None:
        rec["why"] = wrong_place
        return SecondLook(rec, kept)
    started = time.monotonic()
    try:
        near_g = await pc.footprints_near(client, g)
    except SourceError as exc:
        outcomes.append(pc._outcome(structures.SOURCE, started, "failed", exc.code))
        rec["why"] = "the footprints round the geocoder's point could not be read"
        return SecondLook(rec, kept, point=g)
    outcomes.append(pc._outcome(structures.SOURCE, started, "ok" if near_g else "none"))
    merged = pc.merge_footprints(kept, near_g)
    found_g = found
    if pc.ground_m(pin, g) > pc.NEAR_M:
        started = time.monotonic()
        try:
            found_g = await pc.address_point(client, parts[0], parts[1], g)
        except SourceError as exc:
            outcomes.append(pc._outcome(pc.NAD_SOURCE, started, "failed", exc.code))
            found_g = None
        else:
            outcomes.append(
                pc._outcome(pc.NAD_SOURCE, started, "ok" if found_g.point else "none", found_g.code)
            )
            if found_g.point is not None and pc.ground_m(g, found_g.point) > (
                pc.NEAR_M - pc.POINT_RADIUS_M
            ):
                started = time.monotonic()
                try:
                    more = await pc.footprints_near(client, found_g.point)
                except SourceError as exc:
                    outcomes.append(pc._outcome(structures.SOURCE, started, "failed", exc.code))
                else:
                    outcomes.append(pc._outcome(structures.SOURCE, started, "ok"))
                    merged = pc.merge_footprints(merged, more)
    merged_t = tuple(merged)
    disagree = _disagreeing_places(found, found_g)
    if disagree is not None:
        rec["why"] = disagree
        decision = pc.Decision("refused", None, None, None, None, disagree, E.GEO_PIN_AMBIGUOUS)
        return SecondLook(rec, merged_t, decision, g, found_g)
    decision = pc.decide(
        pin, merged_t, key, found_g, radius_m=radius_m, margin_m=margin_m, use_pin=False
    )
    if decision.status in ("on_building", "moved"):
        rec["tied"] = True
        return SecondLook(rec, merged_t, decision, g, found_g)
    rec["why"] = (
        "nothing on record round the geocoder's point ties the typed address to one building"
        if decision.code == E.GEO_PIN_NO_ADDRESS_POINT
        else decision.why
    )
    return SecondLook(rec, merged_t, None, g, found_g)


def _disagreeing_places(
    near_search: pc.AddressPoint | None, near_g: pc.AddressPoint | None
) -> str | None:
    """Why the address points read round the two points are not one place, or ``None``."""
    if near_g is not None and near_g.code == E.GEO_PIN_AMBIGUOUS:
        return (
            f"{near_g.candidates} places carry the typed number and street near the geocoder's "
            "point"
        )
    if (
        near_search is not None
        and near_search.point is not None
        and near_g is not None
        and near_g.point is not None
        and pc.ground_m(near_search.point, near_g.point) > pc.SAME_PLACE_M
    ):
        return (
            "the address point near the search's point and the one near the geocoder's point "
            "are two places"
        )
    return None


__all__ = [
    "BUDGET_S",
    "CENSUS_BENCHMARK",
    "CENSUS_SOURCE",
    "CENSUS_URL",
    "Geocoded",
    "Geocoder",
    "SecondLook",
    "ask",
    "census",
    "census_geocoder",
    "mismatch",
    "parse_census",
    "second_look",
    "typed_place",
]
