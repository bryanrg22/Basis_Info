# Property pictures: `/v1/studies/{id}/property`, `GET /v1/ops/capture-incidents`

Dated views of a study's property, taken in the background by a worker of their own
(`python -m basis.capture`) and kept with the study's files. The design and the engineer's use
are in `docs/review_2026-10-15/PROPERTY_CAPTURE.md`; the measurements in EVAL_REPORT 98 and 99
(history, imagery dates, leaf-off, street level, clean views). On by
default since 2026-12-18 (`PROPERTY_CAPTURE`, EVAL_REPORT 194); a deployment that does not run the
worker sets it false, or a capture waits for a worker that never comes; `GET /v1/capabilities` says `property_capture`.

## 1. The pin

`GET /v1/studies/{id}/property` (viewer) answers the pin, the newest capture with its views,
and `enabled`. The `ETag` is the pin's version (`"0"` and `pin: null` while none).

`PUT /v1/studies/{id}/property/pin` (engineer) writes the whole pin:

| Member | Meaning |
|---|---|
| `address` | What the capture searches for when there is no point (1 to 300 characters). |
| `lat`, `lon` | The point every view is centred on. Both or neither. |
| `confirmed` | The engineer's word that the point is on the right house. Needs a point. |

Rules: a point that differs from the stored one is the engineer's (`source: engineer`); no
point clears it and the next capture searches the address; a new address with a point the
search had found clears that point too; moving the point withdraws an earlier confirmation
unless the same request confirms it; an unchanged document writes nothing. `If-Match` with the
`ETag` writes only while it is current: 412 `BASIS-CAPTURE-016` with the current `ETag`
otherwise; `*` only over a saved pin. Each write records `property.pin_set` (engineer, before
and after) on the timeline.

**The wrong property.** The app's "Change the address" on a confirmed house (EVAL_REPORT 205)
is this route with the new address and no point: the point, `place_label`, `placement_check`
and the confirmation go, the old views and the old public records read `stale`, and the next
capture is a new one. Rows already measured at the old place keep their quantity until the
engineer measures them again; the API does not flag them (open, section 205.6).

The capture's search fills a pin that has only an address: `source: search`,
`place_label` (what the search matched), `confirmed: false`, version + 1, and the
`property.pin_placed` event. It never moves a point that is already there.

### The placement check (`CAPTURE_PIN_CHECK`, EVAL_REPORT 140)

A search puts a typed address where its index puts it, which is not always on the building:
on the street in front, on the lot's centre, or on a neighbour. The lidar shell measures the
building at the pin, so a pin off the building measures the wrong roof or none. With
`CAPTURE_PIN_CHECK` at `move` (the default since section 140) or `record`, the capture asks, right after the search lands and
before the pin is stored, which building the typed address names near that point, and stores
the answer on the pin as `placement_check` (null when nothing checked the point: the engineer
placed it, the check is `off`, or the pin predates migration `0043`):

| Member | Meaning |
|---|---|
| `status` | `on_building`: the search's point is on the building the address names. `moved`: the address names a building the point is not on (`point` is on it). `refused`: no single building could be tied to the address (`why`, `code`); the pin stays where the search put it. `unchecked`: the building footprints could not be read (`BASIS-GEO-031`). |
| `by` | What tied the address to the building: `address_point` (the national address points hold the typed number and street there), `recorded_address` (the building's footprint records the typed number and street), `parcel` (with `CAPTURE_PIN_PARCEL` on: the one lot near whose site address is the typed one, and the one building on it; below), `dwelling` (with `CAPTURE_PIN_DWELLING` on: of several buildings carrying the typed address, the one at least 3.5 times the next largest; below), or `null` when refused. The point alone never ties a building: with nothing on record the check is refused (`BASIS-GEO-028` when the point is on a building no record names, `BASIS-GEO-030` when it is on none), never moved to the nearest building, because by position alone the point named another building every time it was measured (section 140.4). The evaluation harness can still score `pin` (the check's own `use_pin` switch); the product does not use it. |
| `applied` | `true` when the pin was moved onto the building (`move` only); the views are then centred on it. |
| `searched`, `point`, `moved_m` | Where the search put the point, a point on the building, and the distance between (`[lon, lat]`, metres). |
| `building` | The building's footprint on record (`outline`, `area_m2`) and `address_on_record` (its footprint records the typed number and street). |
| `address_point` | Whether the address points hold the typed number and street (`found`), how far from the search's point (`to_search_m`), how the source placed it (`placement`), how many places carry it (`places`), `direction_dropped` (matched only ignoring East, West ...), and `spelling_close` (matched one letter away from the street typed, at the only place near carrying it; streets of 8 letters or more in their one spelling). |
| `disagreement` | Set when the search's point is on one building and the records tie the address to another. |
| `why`, `code` | The reason for a refusal: `BASIS-GEO-028` no address point, `-029` two places or two buildings, `-030` no building near, `-031` unchecked. |
| `parcel` | Present only with `CAPTURE_PIN_PARCEL` on and only when the parcel tier was asked (below): `tied`, `source` (the registry's parcel layer), `parcel_id`, `lots` (lots near carrying the typed address), `buildings` (buildings on record standing on the lot) and `why` when nothing was tied. |
| `dwelling` | Present only with `CAPTURE_PIN_DWELLING` on and only when the dwelling tier was asked (below): `tied`, `rule` (`largest`), `min_ratio` (3.5), `buildings` (buildings on record, 40 m2 or more, carrying the typed address), `areas_m2` (theirs, largest first), `ratio` (the largest's area over the next's: the margin), `spread_m` (the greatest distance between two of them), and when nothing was tied `why` and `code` (`BASIS-GEO-036` the largest is not 3.5 times the next, `-037` the buildings stand over 214 m apart: two places, `-038` the second footprint read failed); the check's own `code` stays the refusal it answered. |
| `geocoder` | Present only with `CAPTURE_PIN_GEOCODER` on and only when the geocoder tier was asked (below): `asked`, `source` (`us-census-geocoder`), `found` (it matched the typed line), `point` (its point, `[lon, lat]`, on the street), `to_search_m` (from the search's point), `matched` (the address as it spells it), `tied` (the records read round its point tied the building; `by` says which) and `why` when nothing was tied. |

Two spellings of one address are compared after USPS Publication 28's abbreviations (suffixes,
directions, ordinals, route names); a unit is dropped; a post office box or a rural route box has
no house number, so only the point's own building can answer for it. A hyphenated house
number (Queens' "101-34") is asked for by each run of its digits, since the address points keep
its first part as a prefix, and the full number picks the record. The sources are the
national building footprints (USA Structures, the same layer as the size check, credit in
`basis.geo.structures.CREDIT`) and the USDOT National Address Database (`sources.json`
`us-nad-address-points`, public domain); both are free and keyless, one request each per capture
(two footprint requests when the address point is more than 90 m from the search's point). A
source that fails is recorded in the check's `sources` (operators); the capture never stops for
the check. The engineer's confirmation stays the last word: moving the pin by hand clears
`placement_check`, and nothing is measured before the pin is confirmed.

**The parcel tier (`CAPTURE_PIN_PARCEL`, on since EVAL_REPORT 194; EVAL_REPORT 174).** Where the two records refused
for want of a record (`-028`, `-030`), the check can ask the state's open parcel layer
(`sources.json`, kind `parcels`, with a site-address field) for the lots within 200 m of the
search's point whose site address is the typed one. Exactly one lot, with exactly one building on
record standing on it (its interior point inside the lot, 40 m2 or more), ties the address
(`by: parcel`); two lots, no building or several buildings tie nothing, and the refusal stands
with the tier's reason in `parcel.why`. It never runs over a building a record named, nor where
two address points or two footprints carry the typed address, nor for a line without a house
number. One more request per parcel layer covering the point (two when the lot reaches past the
footprints already read); a layer that fails is recorded in `sources` and the check goes on.

**The geocoder tier (`CAPTURE_PIN_GEOCODER`, on since EVAL_REPORT 194; EVAL_REPORT 177).** On the same refusals
(`-028`, `-030`; never over a building a record named, never where the records disagree, never
for a line without a house number), the check asks a second, independent source where the
typed address is: the US Census Geocoder (`sources.json` `us-census-geocoder`; only the typed
line is sent). Its point is interpolated along a street's address range, so it is never the
pin: the footprints round it, and the address points when it is more than 100 m from the
search's point, are read, and the same records decide by the same rules (`by` stays
`address_point` or `recorded_address`; `geocoder.tied` says the building was found round the
geocoder's point). A match in another state or ZIP is not used. An address point near the search
and another near the geocoder's point, or two near the geocoder's point, are sources that
disagree: refused, `-029`. With `CAPTURE_PIN_PARCEL` on too, the lots round the geocoder's point
are asked when those round the search's point tie nothing. A geocoder that fails, matches
nothing or takes more than 15 s is recorded in `sources` and the refusal stands. A refusal costs
one request to the geocoder and one to three to the records (the footprints round its point; the
address points when it is far from the search's; the footprints round a far address point).

**The dwelling tier (`CAPTURE_PIN_DWELLING`, on since EVAL_REPORT 194; EVAL_REPORT 182).** The footprint layer gives
every building on a lot the lot's address, so a house, its garage and its barn all carry it and
the records disagree (`-028` or `-030` with two or more footprints carrying the typed address).
On those refusals only (never over a building a record named, never where two address points
carry the address, never for a line without a house number), the footprints recording the
typed house number are read once more round the carrying buildings, out to 214 m beyond the
farthest (at most 400 m), so a barn the first read missed counts. The largest is the dwelling
(`by: dwelling`) when it is at least 3.5 times the next; otherwise, or when the buildings stand
more than 214 m apart (two places), or when the read fails, the refusal stands with the tier's
reason in `dwelling.why` and `dwelling.code`. One more footprint request per refusal it answers.
The tier answers only the refusals the parcel and geocoder tiers never see (those need fewer
than two carrying buildings), so the three never meet.

What the page should show (`web/FRONTEND_BACKLOG.md` section 35): the building's outline under
the pin, and in words when the pin is not on it (`moved` and not `applied`, `refused`,
`unchecked`, or a `disagreement`), so a wrong pin is obvious before "Yes, this is the house".

## 2. Captures

`POST /v1/studies/{id}/property/captures` (engineer), body `{"force": false}` (optional):

| Answer | When |
|---|---|
| 202 with the capture, `status: queued` | Accepted; the workflow `property-capture-{capture id}` was started. |
| 200 with the recent capture | A capture taken at the pin's current point (within 1 m) succeeded within `CAPTURE_RECENT_HOURS` (12) and `force` is false. Confirming the pin or editing its address without moving the point does not call for a new capture. |
| 409 `capture-off` (`BASIS-CAPTURE-013`) | `PROPERTY_CAPTURE` is off. |
| 409 `capture-in-progress` (`BASIS-CAPTURE-014`) | One is queued, waiting or running (one per study, a unique index). |
| 422 `capture-no-address` (`BASIS-CAPTURE-015`) | No pin. |
| 503 (`BASIS-CAPTURE-017`) | The workflow did not start; the capture is marked failed so nothing is left queued. Repeat. |

The capture row is committed before the workflow starts, as `POST .../start` does. A pause is
not a refusal: a capture accepted while the breaker is open waits and resumes on its own.

A capture (`CaptureOut`):

| Member | Meaning |
|---|---|
| `status` | `queued`, `waiting`, `running`, `succeeded`, `failed`. |
| `code` | The `BASIS-CAPTURE-<nnn>` of the last pause or of the failure (docs/ERROR_CODES.md). |
| `message` | What to tell the engineer. Never names the imagery provider. |
| `resume_at` | While `waiting`: when it runs again. Show it in the engineer's own time. |
| `pin_version` | The pin it was taken around. |
| `views` | The stored views. |
| `notes` | Parts that did not work while the capture went on: `[{part, code, message}]`, `part` one of `history`, `street`, `date`, `terrain`, `surface` (`BASIS-AERIAL-001`, section 6). The capture still succeeded; `message` is the engineer's sentence. |
| `measure_on` | The id of the view suggested for measuring paved areas: the newest leaf-off top-down view, else the newest dated top-down view, else null. The engineer may pick another. |

`message` by state: queued "Property pictures are queued."; running "Taking property
pictures."; waiting on a pause "Property pictures are paused; they will resume on their own.";
waiting for another capture "Waiting for another property's pictures to finish; this one is
next."; succeeded "Property pictures are ready."; failed, per code (no place: "The address did
not lead to a place. Check the address or drop the pin on the house, then take the pictures
again."; blank, timeout, crash, gave up: take them again later).

`GET .../property/captures?limit=20` (viewer, newest first, at most 50) and
`GET .../property/captures/{capture_id}` (viewer).

## 3. Views

| Member | Meaning |
|---|---|
| `kind`, `label` | `aerial` (`aerial-close`, `aerial-wide`), `oblique` (`side-south`, `side-west`, `side-north`, `side-east`: the face seen), `history` (`history-YYYY-MM-DD`: a dated top-down view with `aerial-close`'s camera, so the same georeference), `street` (`street-front`: a ground-level picture; off by default, see section 7). |
| `lat`, `lon`, `ground_alt_m` | The point looked at (the view's centre) and its altitude: the altitude the search landed on, which is the top of whatever stands at the place (a roof, a tree: a median 3.66 m above the terrain, EVAL_REPORT 128.1); with `CAPTURE_TERRAIN_ALTITUDE` on, the terrain's own height, read with the viewer's measure tool (EVAL_REPORT 129.3). |
| `range_m`, `fov_deg`, `heading_deg`, `tilt_deg` | The camera: distance to the point, vertical field of view, compass heading it looks along, tilt from straight down. |
| `pixel_size_m` | Metres per pixel at the centre, top-down views only: `2 * range * tan(fov / 2) / height`. Null for tilted views, which must not be measured on. EVAL_REPORT 98: 2.0 to 2.6 % finer than the imagery's own scale bar. EVAL_REPORT 128.1 measured why: the camera is aimed at the search's altitude, above the ground, so ground lengths read a median 2.2 % short on `aerial-close`; aimed at the terrain (`CAPTURE_TERRAIN_ALTITUDE`) they read within 0.2 %. A roof still reads long by its height over the camera's (docs/api/OVERRIDES.md section 4.2). |
| `imagery_date`, `imagery_on` | The imagery date as the viewer's status bar shows it (`M/D/YYYY`) and as a date; null when it could not be read. A street view kept with its panorama's own record (`CAPTURE_STREET_LOOKUP`, EVAL_REPORT 183) has the month, `YYYY-MM`, and `imagery_on` null. |
| `imagery_date_note` | How it was read (`status-bar`; a history date adds `, matches the address`), or why it was not (no text reader installed, nothing readable, the status bar and the page address disagreed). |
| `leaf` | `leaf-off`, `leaf-on` or `unknown` on the imagery date, by the month and the property's latitude (EVAL_REPORT 99). `unknown` between seasons, for a date known only to the year (31 December), outside 37 to 49.5° N, or undated. |
| `green_share` | Top-down views: the share of green vegetation pixels (0 to 1), supporting evidence for `leaf`, not the label itself. |
| `camera_lat`, `camera_lon` | Street-level views: where the camera stood; `lat`, `lon` are the house it looks at and `heading_deg` points from one to the other; `tilt_deg` 90 is the horizon. |
| `source` | The provenance line: `CAPTURE_SOURCE_TEXT` for the aerial views, `CAPTURE_STREET_SOURCE_TEXT` for a street-level view. |
| `pin_version`, `stale` | `stale`: taken at another point than the pin's current one (more than 1 m away). A confirmation or an address edit raises the pin's version without making views stale. |
| `width`, `height`, `sha256`, `captured_at` | The image: 1440 x 900, free of the viewer's interface (EVAL_REPORT 99: a taller viewport cropped symmetrically, so the centre and the metres per pixel are unchanged). Views taken before carry the viewer's toolbar and status bar. |

`GET .../property/views/{view_id}/image` (viewer): the PNG, `ETag` its sha256 (304 on
`If-None-Match`), `Cache-Control: private, max-age=3600`. The images live under
`gs://<bucket>/studies/<id>/captures/<capture id>/`, so the retention purge removes them with
the study's other files; after a purge the image answers 404.

To measure on a top-down view (FRONTEND_BACKLOG 18): convert a pixel `(x, y)` to ground metres
from the centre `(width / 2, height / 2)` with `pixel_size_m` (east = `(x - width / 2) * s`,
north = `(height / 2 - y) * s` for heading 0), then to lon/lat around the view's `lat`, `lon`;
send the shape as PR #178's `measurement` with the view's id, `pixel_size_m` and
`imagery_date` as its source.

## 4. Failures, pauses and what they leave (operators)

Every pause and failure has its own code (area `CAPTURE`): a log line from the capture worker
with `error_code`; a `capture.paused` or `capture.failed` event on the study's timeline (code,
the engineer's sentence, `resume_at`, the signal, and the evidence prefix); a row in
`capture_incidents` per code (occurrences, first and last seen, the newest occurrence's study,
capture, address, HTTP status, detail and evidence); and for a page signal the evidence itself
next to the capture's files: `evidence/<time>-<code>/page.png`, `page.html`, `page.json`
(address, HTTP status, title, the failed responses).

| Code | What | Breaker |
|---|---|---|
| 001 | The unusual-traffic page | Opens |
| 002 | A reCAPTCHA | Opens |
| 003 | A consent or sign-in wall | Opens |
| 004 | HTTP 429 on the page or an imagery/data host (not the feedback or survey endpoints) | Opens |
| 005 | A blank or black view | No; the capture fails |
| 006 | The search found no place | No; the capture fails |
| 007 | A load or the imagery timed out | No; the capture fails |
| 008 | The browser crashed, or the step failed after its retries | No; the capture fails |
| 009 | The breaker was open | Waits for it |
| 010 | A cap was spent | Waits for the window |
| 011 | Waited longer than `CAPTURE_MAX_WAIT_HOURS` | Fails |
| 018 | History could not be taken (no history control, or no date read while stepping) | No; a note, the capture goes on |
| 019 | Street level: no panorama near the property | No; a note, no retry |
| 020 | Street level: the panorama refused (tiles 401/403, lookup 5xx) or black | No; a note, no retry |
| 021 | A view's imagery date could not be read | No; one note per capture, the view keeps `imagery_date` null |
| 026 | With `CAPTURE_TERRAIN_ALTITUDE`: the terrain's height was not read, or the reading cannot be the ground there | No; one note per capture, the views keep the search's altitude |

018 to 021 and 026 leave a `capture.part_failed` event (code, the engineer's sentence, `part`,
and the evidence for 018 to 020 and 026) instead of `capture.failed`.

**Its steps (EVAL_REPORT 167; for Basis developers only).** Each part of a capture is a step
on the developers' study trace, never on the firm's timeline: a
`capture.step_started` row before it and a `capture.step_ended` row after it (sharing
`detail.step_id`), with the worker's start, the duration, the `outcome` and the code: `locate`
(the page load or search, with the `pin check` inside it), each `view` (`detail.label`),
`history`, `street`, `terrain` and `surface`, all inside the worker's attempt (`detail.level` `attempt`).
A blank view ends its step `failed` with 005; a timeout or a crash ends it `error` with 007 or
008; a block signal or a spent cap ends it `paused` with the pause's code; a part that did not
work (018 to 021, 026) ends `failed` with its code, except an unread date, which is a note on a
view that was taken. A step whose worker died has a start and no end (`step_open` in the
operators' study trace, docs/api/STUDY_TRACE.md). Every row the capture writes, and every log
line of the capture worker while it runs, carries the study, the firm, the capture, the API
request that asked for it (from the capture's `capture.requested` row) and the user.

A trip of the breaker raises one `capture_blocked` alert (`BASIS-ALERT-005`, keyed
`capture-blocked:<trip>:<opened at>`), emailed by the relay like the other alerts; a signal
while it is open raises none.

`GET /v1/ops/capture-incidents` (operators, `OPS_OPERATOR_UIDS`): the incident rows, newest
first, with the catalogue's meaning of each code. `GET /v1/ops/health` carries the state as
`property_capture` (docs/api/OPS_HEALTH.md section 7).

## 5. Gentleness

One capture at a time across every worker (a lease row); 8 to 20 seconds at random between two
navigations; 6 page loads an hour and 30 a day; 120 camera moves an hour (a move changes the
page's address without loading it); the breaker opens for an hour on a block signal, doubling
per consecutive trip up to a day, and closes on the next success. Every number is a setting
(`CAPTURE_*`, `basis/config.py`), counted in the database so a restart resets nothing.

## 6. History, dates and street level (EVAL_REPORT 99)

- **History** (`CAPTURE_HISTORY`, on): after today's views the camera returns to
  `aerial-close`'s and the viewer's history control is switched on. Its "Older images" arrow
  steps through every date (one camera move each, governed and spaced like any move; no page
  load), and each date is read off the status bar and checked against the page address. Kept:
  the newest date, every date within `CAPTURE_HISTORY_WINDOW_DAYS` (730) of the study's
  placed-in-service date (the intake's, else the appraisal's effective date), and the leaf-off
  dates, up to `CAPTURE_HISTORY_MAX_VIEWS` (6); the walk stops after
  `CAPTURE_HISTORY_MAX_STEPS` (40) steps. A black date is skipped.
- **Clean views** (`CAPTURE_CLEAN_VIEWS`, on): the viewport is `CAPTURE_FRAME_MARGIN_PX` (170)
  taller above and below; the stored view is the band between, and every range is lengthened
  by the same ratio, so `pixel_size_m` is EVAL_REPORT 98's (0.0841 m at `aerial-close`). The
  status bar's strip is kept beside the view (`<label>.status.png`) as the date's evidence.
- **Terrain altitude** (`CAPTURE_TERRAIN_ALTITUDE`, **on** since 2026-12-15; EVAL_REPORT 129.3 and 132): after the
  search, one camera move puts the view straight down over the place and the viewer's own
  measure tool is pressed (its switch, two clicks 40 pixels apart across the centre, Done,
  Close); the terrain height it reports becomes every view's `ground_alt_m` and the point every
  camera is aimed at. Two more camera moves for the governor (each waits its 8 to 20 s) and
  about 5 s for the tool; no page load. A reading that is absent, or more than 5 m above or 200 m below the search's altitude,
  is not used: 026 is noted and the capture is the one the setting off takes. Checked live,
  headless, on one house (310.43 m, against 310.4 m read by hand three days before).
- **The surface's heights** (`CAPTURE_EARTH_SURFACE`, **off**; EVAL_REPORT 176): after the
  views, one camera move puts the view straight down from 120 m (aimed at the terrain's height
  when `CAPTURE_TERRAIN_ALTITUDE` read it) over the centre of the footprint on record the
  placement check tied the pin to, when there is one within 15 m of the pin, else over the pin
  (section 176.5: round the pin alone the grid cut a long house), and the pointer is moved over
  a grid 30 m across, a point every 0.6 m (51 x 51 = 2,601 points). Where the building under
  the pin runs to the grid's edge (the footprint on record can sit several metres off the
  house; section 176.5), a band 3 m wide is read beyond each side it reaches, up to 21 m from
  the centre, the camera unmoved. At each point the viewer's
  status bar shows the height of the 3D surface under the pointer, in whole metres; its strip
  is read with the date reader (tesseract). No page load and no click: one camera move, then
  pointer moves only, which the governor does not count (they change nothing the imagery
  host sees but the tiles already loaded). About 6.5 minutes a capture, about a minute more
  for each band. The grid is stored on
  the capture (`property_captures.surface`, migration 0047: every point's height or null, the
  camera, the step, what it is centred on, the footprint on record it centred on and the pin it
  was read for; since EVAL_REPORT 183 also `viewport_px`, the viewport the grid's pixels assume,
  and `camera_seen`, the camera the page's address named before the pointer's first point and
  after its last, which nothing derives from: they tell a camera that did not arrive from a
  viewport of another size) with a picture of the heights (`surface/heights.jpg`, a step picture).
  Under 90 % of the points read, nothing is stored and `BASIS-AERIAL-001` is noted (part
  `surface`); so is a worker with no text reader. The record is read by
  `MEASURE_DRAFTS_EARTH` (docs/api/MEASURE_DRAFTS.md part three), where there is no lidar.
  The viewer's own ruler cannot do this: its elevation profile follows the terrain, not the
  buildings (section 176.2).
- **Street level** (`CAPTURE_STREET_VIEW`, **off**): one more page load of the panorama nearest
  the pin, the camera aimed at the house, stored as `street-front`. EVAL_REPORT 99 found the
  service refuses a headless browser (lookup 500, tiles 403); 99.1 found it renders in a headed
  one, so street level needs `CAPTURE_HEADLESS=false` (a real window; on a server the capture
  image runs the worker under a virtual display). Refused, it records 020 and goes on. A
  visitor's uploaded photo (a panorama id starting `CIHM0og` or `AF1Qip`, or, under
  `STREET_VIEW_VISITOR_RULE=id_shape`, the default, any id that is not the service's 22 URL-safe
  base-64 characters; EVAL_REPORT 145.3) is not street imagery: 019 with the reason. The stored picture is the band free of the page's interface
  (230 px off the top, 180 px off the bottom). Its `source` is `CAPTURE_STREET_SOURCE_TEXT`
  ("Street-level imagery viewed online; ..."), not the aerial line. With
  `CAPTURE_STREET_LOOKUP` (**off**; EVAL_REPORT 145.7) the answer to the page's own lookup of
  that panorama (its position, elevation, date and depth map, about 365 KB; no request of ours)
  is kept beside the picture as `street-front.lookup.json`, in storage only: no route serves it
  yet. A height measured on the picture needs its depth map (section 145.5: 2 to 5 % from the
  drawings with the depth map's camera height, 7 to 16 % with a fixed one). With it, the
  lookup's own record of where the camera stood and the year and month the panorama was taken
  go on the view (EVAL_REPORT 183): `camera_lat`, `camera_lon` from the record (within 6 mm of
  the page address's on all 18 panoramas of section 145), `imagery_date` `YYYY-MM` with
  `imagery_on` null (the service gives no day). The page made no such lookup, or one of another
  shape: nothing is kept, the view keeps the address's position and no date, and the capture
  goes on.
- **The date reader** is tesseract, a system program (`CAPTURE_TESSERACT`, else `tesseract`
  on the path). The capture worker's image needs it installed; without it every date is null
  with the reason and the capture records 021 once.

## 7. Running it

```bash
uv sync --locked --group dev          # includes the capture group (playwright==1.64.1)
uv run playwright install chromium    # once per machine (the browser is not in the lockfile)
uv run python -m basis.capture
```

The worker needs Postgres, Temporal and storage like the study worker, and a browser that can
render WebGL. Verified on macOS with Metal (EVAL_REPORT 98); a Linux container's software
rendering reports WebGL2 but has not rendered the imagery yet.

In Docker Compose the `capture-worker` service runs it from `Dockerfile.capture` (Chromium
installed in the image); since EVAL_REPORT 170 it starts with `docker compose up` (no profile)
and waits: nothing reaches the viewer until an engineer asks for a study's pictures.

**Everything the viewer showed is kept** (`STEP_PICTURES`, on; EVAL_REPORT 170). Beside each
stored view the worker keeps the full screenshot it was cropped from, panels and status bar
included (`<view>.full.png`), and indexes the view and its status strip; the terrain reading
keeps the screenshot taken with the measuring line and its panel open (`ruler/terrain.png`,
taken before the line is closed); a failed capture's page is indexed. One `step_pictures` row
each; a ruler the viewer did not give is a `missing` row. About 2.6 MB per full screenshot
(PNG, 1440 x 1240 with the margin), so about 16 MB more for a six-view capture; nothing more is
asked of the viewer (no extra load, no extra move). Operators see them on the study's trace
(`docs/api/STUDY_TRACE.md` section 12).

## 8. Looking around: saved street-level views (EVAL_REPORT 126, 127)

The Property page's **Street level** tab embeds the official street-level viewer, with a linked
satellite map of the same service beside it (its terms allow its imagery only with its own
map). The viewer opens at the panorama nearest the pin (within 50 m, then 150 m; the service's
own imagery only, never a visitor's photo sphere), turned toward the house. The engineer drags
to look, clicks the arrows to walk, or clicks the map to stand somewhere else, and saves the
views that matter. Nothing is downloaded or stored but the panorama's id and the engineer's
direction, zoom and note: the page shows a saved view live, and its small picture is drawn live
by the same service. The provider's service terms allow caching the panorama id ("Google ID
Caching"); its static-image page warns that ids may change, so a saved view whose panorama is
no longer offered opens the one nearest the pin, looking the same way, and the engineer is
told. Viewing is in the browser: every panorama opened is a billed load past the provider's
free monthly allowance (EVAL_REPORT 126 has the numbers). This is separate from the capture's
stored `street-front` view (section 6), which stays the stored evidence and is shown under the
viewer on the same tab as "The picture kept with the study".

**Checking a row from the street** (EVAL_REPORT 127). At the assets review, a row whose
component is outside the building (an exterior or parking room, or no room) offers **Check from
the street**: the same viewer in a dialog over the page. A view saved there carries the row's
component `label`, and the page shows it with every outside row of that component, at this
revision and later ones (rows are rebuilt at each revision; the label is what stays). A saved
view changes no quantity, class or dollar and is not printed in the report.

Off by default: `STREET_VIEW_PANEL=false`. It also needs `STREET_VIEW_BROWSER_KEY`, the browser
key the page loads the viewer with; `GET /v1/capabilities` says `street_view: true` and gives
`street_view_key` only while both are set. A browser key is public by design (it is in every
page that uses it): restrict it by HTTP referrer to the app's origins and to the two APIs it
uses (EVAL_REPORT 126 has the steps).

| Route | Who | Answer |
|---|---|---|
| `GET .../property/street-views` | viewer | `items` (oldest first), `limit` (`STREET_VIEW_MAX_SAVED`, 20), `enabled` (new views can be saved). Readable while the viewer is off. |
| `POST .../property/street-views` | engineer | 201 with the saved view. Body: `pano_id` (letters, digits, `-`, `_`; 1 to 200), `heading_deg` in [0, 360), `pitch_deg` in [-90, 90], `zoom` in [0, 5], optional `note` (one line, 1 to 300 characters, trimmed), optional `label` (one line, 1 to 200 characters: the component label of the row the view is saved for). |
| `DELETE .../property/street-views/{view_id}` | engineer | 200 with the views that remain; 404 when the study has no such view. Allowed while the viewer is off. |

A saved view (`StreetViewOut`): `id`, `pano_id`, `heading_deg`, `pitch_deg`, `zoom`, `note`,
`label` (null for a view saved for the property as a whole), `saved_by`, `saved_at`. Rows are never updated; removing one deletes it.

Refusals: 409 `street-view-off` (BASIS-CAPTURE-022) while the viewer is off; 409
`street-view-limit` (BASIS-CAPTURE-023) at `STREET_VIEW_MAX_SAVED` views; 422
`street-view-visitor-photo` (BASIS-CAPTURE-024) for a panorama id starting `CIHM0og` or `AF1Qip`,
or not of the service's 22-character shape under `STREET_VIEW_VISITOR_RULE=id_shape` (the
default; a visitor's photo sphere, as the capture refuses in section 6); 422 `street-view-label-unknown`
(BASIS-CAPTURE-025) for a `label` that no component of the study carries (checked once, at
saving; the API does not check that the component is outside); 422 for anything out of range.
Two saves racing for the last place take turns on a lock, so the limit holds.

The API does not check that a panorama id is near the property: that would need a paid lookup
per save, and an engineer may want a view from down the street. The page says how far a
panorama stands from the pin whenever it is farther than the viewer's own 150 m search
(EVAL_REPORT 126.1).

Timeline: `property.street_view_saved` (engineer; `entity_id` the view, `after` its panorama id,
direction, zoom, note and label) and `property.street_view_removed` (`before` the removed view).
