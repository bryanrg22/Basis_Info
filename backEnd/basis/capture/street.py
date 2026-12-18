"""Ground-level pictures of the front of the property, where the street-level imagery covers
it (EVAL_REPORT 99, 99.1). Off by default (``CAPTURE_STREET_VIEW``); it needs a headed browser
(``CAPTURE_HEADLESS=false``, under a virtual display on a server).

The path, built and tried:

1. one page load of the documented panorama address
   (``/maps/@?api=1&map_action=pano&viewpoint=<lat>,<lon>``), which opens the panorama
   nearest the point;
2. the page's address then names the panorama: ``@<lat>,<lon>,3a,...`` (where the camera
   stands) and ``!1s<panorama id>`` (:func:`parse_pano`);
3. the camera turns to the house (:func:`heading_deg`, from the panorama to the pin) with a
   move of the page's address, and the picture is taken.

What EVAL_REPORT 99 found, headless, in both of Chromium's headless modes, with WebGL working
(the top-down viewer renders on the same browser): the panorama lookup
(``/maps/photometa/si/v1``) answers HTTP 500, even at the panorama's own position, and the
imagery tiles (``streetviewpixels-pa.clients6.google.com/v1/tile``) answer HTTP 403, so the
panorama is black. The top-down viewer's own street-level mode makes the same lookup and gets
the same 500. The same panorama renders in a regular, headed browser. So the failure is the
service refusing this browser, not its graphics; making it work would mean presenting the
browser as something it is not, which is the maintainer's decision, not taken here.

EVAL_REPORT 99.1 (2026-11-24): in a headed Chromium (a real window, signed out, the same
address), the lookup answers 400 then 200, every imagery tile 200, and the panorama renders,
twice in two page loads. Two things followed: the page's address now gives the camera height
as ``278a`` where section 99 saw ``3a``, so :data:`_POSITION` takes any number before ``a``;
and a lookup 4xx is no longer a refusal by itself (the headed browser's first lookup is a 400
before the 200), only a 5xx is, as headless saw, or a 401/403 on the tiles, or a black frame.

Each outcome has its own code and no retry: no panorama near the pin
(``E.CAPTURE_STREET_NO_COVERAGE``), or the panorama refused or black
(``E.CAPTURE_STREET_REFUSED``). Neither
fails the capture or opens the breaker: they are not signs of our pace (the 403 comes on the
first request of a fresh browser).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import unquote, urlsplit

from basis.capture.signals import PageRecord

MAPS_ORIGIN: Final = "https://www.google.com"
STREET_FOV_DEG: Final = 75.0
STREET_PITCH_DEG: Final = 90.0  # the address's ``t``: 90 looks at the horizon
TILE_HOSTS: Final = ("streetviewpixels-pa.clients6.google.com",)
# A panorama a visitor uploaded (a photo sphere, often indoors) rather than the service's own
# street imagery: its id starts with one of these (EVAL_REPORT 99.1: the panorama nearest a
# pin inside the Wisconsin State Capitol was a visitor's 2019 photo of the rotunda, id
# CIHM0og...; the service's own beside it had a plain 22-character id). Observed, not
# documented by the service.
CONTRIBUTED_PREFIXES: Final = ("CIHM0og", "AF1Qip")
# The service's own panoramas have ids of exactly 22 URL-safe base-64 characters (EVAL_REPORT
# 145.3: all 185 distinct panoramas of the service's own that the lookups returned for 209
# houses, 199 drawn by population and 10 public HABS houses, and the 18 the captures landed
# on); a visitor's photo sphere has a longer id (the 9 distinct visitors' panoramas the lookups
# returned were 36 or 44 characters, starting CAoS; one more, 28 characters, CIABIhAl..., came
# from the page, not the lookup: the HABS house of section 103 whose "street" picture was a
# visitor's photo of the neighbouring cottage), or one of the prefixes above (CIHM0og... ids
# are 22 long). The characters are listed, not a shorthand class.
SERVICE_PANO_ID: Final = re.compile(r"[A-Za-z0-9_-]{22}")
VisitorRule = Literal["prefixes", "id_shape"]
# The stored street picture is the band free of the page's interface (EVAL_REPORT 99.1, on
# 1440 x 900 and 1440 x 1240 screenshots): the place card at the top left ends 195 to 215 px
# down, and the compass, zoom, mini map, logo and footer start 165 px above the bottom.
STREET_CROP_TOP_PX: Final = 230
STREET_CROP_BOTTOM_PX: Final = 180
LOOKUP_PATH: Final = "/maps/photometa/"
# The panorama a lookup asks about, in its address (``...!1e2!2s<panorama id>!...``).
_LOOKUP_PANO: Final = re.compile(r"!1e2!2s(?P<id>[A-Za-z0-9_-]{10,})!")
_POSITION: Final = re.compile(
    r"/@(?P<lat>-?\d+(?:\.\d+)?),(?P<lon>-?\d+(?:\.\d+)?),\d+(?:\.\d+)?a,(?:[\d.]+y,)?"
    r"(?:(?P<h>[\d.]+)h,)?"
)
_PANO: Final = re.compile(r"!1s(?P<id>[A-Za-z0-9_-]{10,})!2e")


def pano_lookup_address(lat: float, lon: float, origin: str = MAPS_ORIGIN) -> str:
    """The documented address that opens the panorama nearest a point."""
    return f"{origin}/maps/@?api=1&map_action=pano&viewpoint={lat:.7f},{lon:.7f}"


def pano_address(
    pano_id: str, lat: float, lon: float, heading: float, origin: str = MAPS_ORIGIN
) -> str:
    """The address of panorama ``pano_id`` (standing at ``lat``, ``lon``) looking along
    ``heading``."""
    return (
        f"{origin}/maps/@{lat:.7f},{lon:.7f},3a,{STREET_FOV_DEG:g}y,{heading:.1f}h,"
        f"{STREET_PITCH_DEG:g}t/data=!3m4!1e1!3m2!1s{pano_id}!2e0"
    )


@dataclass(frozen=True, slots=True)
class Pano:
    pano_id: str
    lat: float
    lon: float


def parse_pano(address: str) -> Pano | None:
    """The panorama an address names, None when it names none (an empty id: no panorama was
    found near the point)."""
    text = unquote(address)
    position = _POSITION.search(text)
    pano = _PANO.search(text)
    if position is None or pano is None:
        return None
    return Pano(pano["id"], float(position["lat"]), float(position["lon"]))


def lookup_pano(url: str) -> str | None:
    """The panorama a lookup address asks about (its answer carries the panorama's position,
    elevation, date and depth map: EVAL_REPORT 145.2), None for any other address."""
    if LOOKUP_PATH not in url:
        return None
    found = _LOOKUP_PANO.search(unquote(url))
    return None if found is None else found["id"]


@dataclass(frozen=True, slots=True)
class Taken:
    """What the panorama's own lookup says of it (EVAL_REPORT 183): where its camera stood and
    the year and month its imagery was taken. The service gives no day."""

    pano_id: str
    lat: float
    lon: float
    year: int
    month: int

    @property
    def month_text(self) -> str:
        """The month as the capture stores it on the street view (``imagery_date``)."""
        return f"{self.year:04d}-{self.month:02d}"


# The stored text of a panorama's month (``imagery_date`` on a street view): 4 digits, a hyphen,
# 2 digits. The digits are listed, not a shorthand class.
_MONTH_TEXT: Final = re.compile(r"(?P<y>[0-9]{4})-(?P<m>[0-9]{2})")
#: The first year of the service's street imagery (2007; section 145.3's oldest panorama is
#: 2007-08); a year before it in a lookup is not a date this reader trusts.
FIRST_STREET_YEAR: Final = 2007
LOOKUP_DATE_NOTE: Final = "the panorama's own record: the year and month it was taken (no day)"


def read_taken(body: bytes, pano_id: str, *, this_year: int) -> Taken | None:
    """The panorama's camera position and month from the page's own lookup answer (the
    ``/maps/photometa/`` reply the page fetched; :meth:`CaptureBrowser.pano_lookup`), None
    when the answer is not of the shape EVAL_REPORT 145.2 found, names another panorama, or
    carries a position or a month that cannot be (nothing is guessed). The positions, found on
    2026-12-15 and checked on every capture of section 145 (the service does not document them):
    ``[1][0][1][1]`` the panorama id, ``[1][0][5][0][1][0][2:4]`` latitude and longitude,
    ``[1][0][6][7][0:2]`` year and month. Section 183 compared the position with the one the
    page's address gives on all 18 panoramas section 145 captured: within 6 mm. CPU work
    (a JSON answer of about 365 KB): call it on a thread."""
    import json

    text = body.decode("utf-8", "replace")
    if text.startswith(")]}'"):
        text = text[text.find("\n") + 1 :]
    try:
        root = json.loads(text)[1][0]
        found = str(root[1][1])
        lat, lon = float(root[5][0][1][0][2]), float(root[5][0][1][0][3])
        year, month = int(root[6][7][0]), int(root[6][7][1])
    except (ValueError, IndexError, KeyError, TypeError):
        return None
    if found != pano_id:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (lat, lon) == (0.0, 0.0):
        return None
    if not (FIRST_STREET_YEAR <= year <= this_year and 1 <= month <= 12):
        return None
    return Taken(found, lat, lon, year, month)


def month_of(text: str | None) -> tuple[int, int] | None:
    """The ``(year, month)`` a street view's stored ``imagery_date`` names (``2026-09``), None
    for any other text (an aerial view's ``M/D/YYYY``, or nothing)."""
    if text is None:
        return None
    found = _MONTH_TEXT.fullmatch(text)
    if found is None or not 1 <= int(found["m"]) <= 12:
        return None
    return int(found["y"]), int(found["m"])


def contributed(pano_id: str, rule: VisitorRule = "prefixes") -> bool:
    """Whether the panorama is a visitor's upload, not street imagery: its id starts with one
    of :data:`CONTRIBUTED_PREFIXES`, or (``rule="id_shape"``, ``STREET_VIEW_VISITOR_RULE``)
    it is not the service's 22-character shape (:data:`SERVICE_PANO_ID`)."""
    if pano_id.startswith(CONTRIBUTED_PREFIXES):
        return True
    return rule == "id_shape" and SERVICE_PANO_ID.fullmatch(pano_id) is None


def crop_street(png: bytes) -> tuple[bytes, int, int]:
    """The band of a street-level screenshot free of the page's interface, as a PNG with its
    width and height. CPU work: call it on a thread."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(png)) as image:
        image.load()
        width, height = image.size
        top, bottom = STREET_CROP_TOP_PX, height - STREET_CROP_BOTTOM_PX
        if bottom - top < 100:
            raise ValueError(f"screenshot {width}x{height} is too short to crop the interface off")
        band = image.crop((0, top, width, bottom))
        out = io.BytesIO()
        band.save(out, "PNG")
        return out.getvalue(), width, bottom - top


def heading_deg(from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> float:
    """The compass heading from one point to another (initial great-circle bearing)."""
    phi1, phi2 = math.radians(from_lat), math.radians(to_lat)
    dlon = math.radians(to_lon - from_lon)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return math.degrees(math.atan2(y, x)) % 360


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine distance in metres."""
    radius = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(a))


def refused(page: PageRecord) -> str | None:
    """Why the service refused the panorama, from the failed responses; None when it did
    not (a 401/403 on the imagery tiles, or a 5xx on the panorama lookup; a 4xx lookup alone
    is not: a headed browser's first lookup is a 400 before the 200, EVAL_REPORT 99.1)."""
    for response in page.failed:
        host = (urlsplit(response.url).hostname or "").lower()
        if host in TILE_HOSTS and response.status in (401, 403):
            return f"the panorama's imagery was refused (HTTP {response.status})"
    for response in page.failed:
        if LOOKUP_PATH in urlsplit(response.url).path and response.status >= 500:
            return f"the panorama lookup failed (HTTP {response.status})"
    return None
