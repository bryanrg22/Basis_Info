"""The terrain's height under a view, read from the viewer's own measure tool (EVAL_REPORT
128.1 and 129.3; ``CAPTURE_TERRAIN_ALTITUDE``).

The altitude a search lands on is the height of whatever the viewer's 3D surface shows at the
place: a roof, a tree. Section 128.1 measured it a median 3.66 m above the viewer's terrain
(0.05 to 12.03 m, 16 places). The capture stored it as each view's ``ground_alt_m`` and aimed
its cameras at it, so the camera sat that much further from the ground than the recorded
range and ground lengths read a median 2.2 % short on the close view.

The viewer's measure tool reports the terrain under a measured line ("Elevation estimate:
Min, Median, Max"), on a roof as on open ground (128.1: it measures on the ground). A line
drawn across the view's centre gives the terrain under the pin; the capture then aims every
camera at that height.

:func:`parse_elevation` reads the tool's text; :func:`plausible` refuses a reading that cannot
be the ground under the place the search found. Nothing here estimates: a reading that is
absent or refused leaves the capture on the search's altitude with a note
(``E.CAPTURE_TERRAIN_UNREAD``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

#: The label the measure tool puts before its terrain reading.
ELEVATION_KEY: Final = "Elevation estimate"
FT_TO_M: Final = 0.3048
#: The search's altitude is on or above the terrain (128.1: 0.05 to 12.03 m above). A reading
#: more than this above it is not the ground under the place.
ABOVE_SEARCH_MAX_M: Final = 5.0
#: A reading more than this below the search's altitude is not under the place either: the
#: tallest surface a pin lands on is a building's roof.
BELOW_SEARCH_MAX_M: Final = 200.0

_MINUS: Final = chr(0x2212)  # the typographic minus the viewer may print below sea level
_MEDIAN: Final = re.compile(
    r"Median:[ "
    + chr(0xA0)
    + r"]*([-"
    + _MINUS
    + r"]?[0-9][0-9,]*(?:[.][0-9]+)?)[ "
    + chr(0xA0)
    + r"]*(m|ft)(?![A-Za-z])"
)


def _reading(texts: Sequence[str]) -> str | None:
    """The text of the tool's elevation reading: the rest of the entry that starts with the
    label, or the entry after the label when the two are separate."""
    for k, text in enumerate(texts):
        if text == ELEVATION_KEY:
            return texts[k + 1] if k + 1 < len(texts) else None
        if text.startswith(ELEVATION_KEY + "\n") or text.startswith(ELEVATION_KEY + ":"):
            return text[len(ELEVATION_KEY) + 1 :].strip()
    return None


def parse_elevation(texts: Sequence[str]) -> float | None:
    """The median terrain height in metres from the page's accessible texts while the measure
    tool shows a line, None when it shows no elevation or one that does not parse."""
    reading = _reading(texts)
    if reading is None:
        return None
    found = _MEDIAN.search(reading)
    if found is None:
        return None
    number = found.group(1).replace(",", "").replace(_MINUS, "-")
    try:
        value = float(number)
    except ValueError:
        return None
    return value * FT_TO_M if found.group(2) == "ft" else value


def plausible(terrain_m: float, search_alt_m: float) -> bool:
    """Whether a terrain reading can be the ground under the place the search landed on."""
    return -ABOVE_SEARCH_MAX_M <= search_alt_m - terrain_m <= BELOW_SEARCH_MAX_M
