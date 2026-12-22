# Public records of the property: `/v1/studies/{id}/property/public`, `GET /v1/ops/geo-incidents`

Government imagery, parcels and lidar around a study's pin, gathered in the background by a
worker of its own (`python -m basis.geo`) and kept with the study's files. The design and when
each source is preferred are in `docs/review_2026-10-15/PROPERTY_CAPTURE.md` section 10; the
measurements in EVAL_REPORT 101. On by default since 2026-12-18 (`PUBLIC_GEO`, EVAL_REPORT 194); a
deployment that does not run the worker sets it false. `GET /v1/capabilities` says `public_geo`.

## 1. Asking for them

`POST /v1/studies/{id}/property/public` (engineer), body `{"force": false}` (optional):

| Answer | When |
|---|---|
| 202 with the gather, `status: queued` | Accepted; the workflow `public-geo-{gather id}` was started. |
| 200 with the recent gather | A gather at the pin's current point (within 1 m) succeeded within `GEO_RECENT_HOURS` (12) and `force` is false. Confirming the pin or editing its address does not call for a new gather. |
| 409 `geo-off` (`BASIS-GEO-001`) | `PUBLIC_GEO` is off. |
| 422 `geo-no-point` (`BASIS-GEO-002`) | No pin, or a pin with only an address (the sources are asked by point). |
| 409 `geo-in-progress` (`BASIS-GEO-003`) | One is queued or running (one per study, a unique index). |
| 503 (`BASIS-GEO-004`) | The workflow did not start; the gather is marked failed so nothing is left queued. Repeat. |

`POST .../property/captures` (docs/api/PROPERTY_CAPTURE.md) also queues a gather when
`PUBLIC_GEO` is on and the pin has a point. A gather that cannot be queued or started there is
logged with `BASIS-GEO-004` and never fails the capture.

## 2. Reading them

`GET /v1/studies/{id}/property/public` (viewer):

| Member | Meaning |
|---|---|
| `enabled` | `PUBLIC_GEO`. |
| `gather` | The newest gather: `status` (`queued`, `running`, `succeeded`, `failed`), `code`, `message` (what to tell the engineer), times, `pin_version`, `stale` (the pin moved more than 1 m since; a confirmation or an address edit does not count), and `sources`: every source asked with its `status` (`ok`; `blank`: the point is outside its coverage; `none`: nothing there; `failed` with its `code`), `seconds` and `year`. |
| `current` | The best public top-down image at the point (pixel size first, then leaf-off within four years of the newest, then recency: `basis/geo/registry.py`), or null. |
| `history` | One view per year, newest first; the current view appears in it as its year's view. |
| `parcels` | The parcel under the pin (`under_pin: true`) and the same owner's adjacent ones: `parcel_id`, `owner`, `address`, `area_sqft` / `area_acres` (the polygon on the WGS84 ellipsoid), `layer_acres` (the layer's own figure), values, `year_built`, `building_area_sqft`, `stories` (null where the state's layer has none), `geometry` (GeoJSON, lon/lat), `credit`, `terms_class`. |
| `site_check` | The parcel against the appraisal's site area (`site.area_sqft`), computed when read so a later extraction counts: `status` `agree`, `adjacent_match` (`BASIS-GEO-013`, a note: the owner's adjacent parcels together match), `disagree` (`BASIS-GEO-012`, `flag: true`: show it as a review flag), `no_appraisal`, `no_parcel`; `difference_pct`, the figures compared, `tolerance_pct` (`GEO_SITE_TOLERANCE_PCT`, 5). Null until a gather succeeded. |
| `lidar` | The federal 3DEP project at the point (`project`, `year`, `points`, `density_per_m2`) and the building under the pin: `footprint_m2` / `footprint_sqft` (the roof's outline as flown, overhangs included), `peak_m` (99th percentile above the ground around it), `max_m`, `eave_m` (5th percentile: the eaves), `ground_elevation_m`, `reaches_box_edge`, `outline` (the roof outline from the lidar, including the overhangs, not the walls: `[longitude, latitude]` corners counter-clockwise, the first not repeated, traced along the 0.5 m cells' edges and simplified by Douglas-Peucker to one cell's diagonal, 0.71 m, EVAL_REPORT 104.2; with `GEO_LIDAR_OUTLINE=alpha` the alpha shape of the roof's points at 1.5 point spacings, simplified alike, and the cells' outline where none can be drawn; with `GEO_LIDAR_OUTLINE=fitted` squared lines along the cells' boundary, each placed on the outermost roof points beside it (a wall of 5 m or more that is over 20 degrees off the building's direction keeps its own), and the cells' outline where none can be fitted, EVAL_REPORT 139; with `GEO_LIDAR_OUTLINE=squared` rectangles along the building's direction, every edge on the outermost roof points moved out half a point spacing, only right angles, and the cells' outline where it is refused (under 30 roof points, two pieces, off the cells by over 1 m on average, or a wall at an angle drawn as a staircase), EVAL_REPORT 172; with `GEO_LIDAR_DATUM=nad83` moved from the tiles' NAD 83(2011) numbers onto the pin's WGS 84 by the published difference, about a metre; EVAL_REPORT 129.1 and 129.2; `[]` for a gather made before it was kept); `building` null with `code` `BASIS-GEO-016` when no building points are near the pin; `code` `BASIS-GEO-017` and `reaches_box_edge` true when the building comes within 1 m of the edge of the area read (the footprint may be cut there, or be a block of attached roofs running to it; a building that just fits is flagged too). Attached roofs merged well inside the area are not flagged: treat a lidar footprint as a check on the sketch, never as a measurement (EVAL_REPORT 101.5). `skipped` lists newer projects over the point that had no point there; the next one is read, up to three. Where lidar reads a building alone it reads 1 to 9 % over a traced outline; 4 of 14 public sites gave one (EVAL_REPORT 101.5). |

A public view (`PublicViewOut`):

| Member | Meaning |
|---|---|
| `kind`, `label`, `source_id` | `current` or `history`; the registry entry (`basis/geo/sources.json`). |
| `year`, `year_label`, `leaf_off` | The imagery's year (read at the point where a mosaic mixes years), the source's range when it mixes them, the season as the source states it. |
| `lat`, `lon`, `pixel_size_m` | The centre (the pin) and ground metres per pixel there. |
| `crs`, `bbox`, `bbox_lonlat`, `width`, `height` | The exact georeference: north up in EPSG:3857, `bbox` in its metres. |
| `credit`, `terms_class`, `terms_url` | Show and print the credit with the image. `terms_class`: `public-domain`, `open-with-credit`, `no-terms-stated`, `restricted`. |
| `content_type`, `sha256`, `captured_at`, `stale` | The image; `stale` when the pin moved more than 1 m since. |

To measure on a public view: exactly as on a property-capture view (PROPERTY_CAPTURE.md section
3): east = `(x - width / 2) * pixel_size_m`, north = `(height / 2 - y) * pixel_size_m`, then to
lon/lat around `lat`, `lon`; Mercator is conformal, so the pixel is square on the ground and the
scale changes by about one part in 10^5 across a view. For the exact inverse use `bbox`
(`basis.geo.geometry.pixel_to_lonlat`). Send the view's `source_id`, `year` and `pixel_size_m`
with PR #178's `measurement`.

`GET .../property/public/views/{view_id}/image` (viewer): the JPEG or PNG as the source served it
(stitched tiles are re-encoded as JPEG), `ETag` its sha256 (304 on `If-None-Match`),
`Cache-Control: private, max-age=3600`. Stored under `gs://<bucket>/studies/<id>/public/<gather
id>/`, so the retention purge removes it with the study's files; after a purge it answers 404.

**The shell** (`lidar.shell`, with `GEO_SHELL`, default true since EVAL_REPORT 162; EVAL_REPORT
105 and 111): the building shell
drafted from the same lidar, unpriced: `code` (its first refusal, or null), `wall_outline` (the
roof outline less the overhang prior, `[longitude, latitude]` corners), `overhang_m`,
`perimeter_m`, `eave_main_m` (the main eave: the wall height), and `sides`: one per side square to
the outline's main wall direction, `{side, azimuth_deg, width_m, edges}`, the side's width as an
elevation of it shows it (the edges facing within 60 degrees, projected on its axis:
`basis.geo.facade.side_width`, the rule EVAL_REPORT 109.4 scored at -4.1 and +3.8 % where the wall
is the whole side; a wing, block or porch on that side reads long). The measure tool offers a
side's width as a facade's wall length, to be checked. `shell` is null without `GEO_SHELL` or for a
gather made before it. `GEO_LIDAR_DATUM` (default `nad83` since 2026-12-15, EVAL_REPORT 132) and `GEO_LIDAR_OUTLINE`
(default `squared` since 2026-12-18, EVAL_REPORT 194; `grid` until then) place and draw the
shell's roof outline as they do the summary's; the walls, eaves and gutters follow it. The stored
summary and shell then carry `datum_shift_m` (`[east, north]` metres the points were moved) and
`outline_method` (`squared`, `alpha` or `fitted`; absent when the cells' outline was drawn), which this route
does not return yet. `fitted` (EVAL_REPORT 139; off) is closer to county roof outlines than the
cells' outline (overlap 0.829 against 0.805 on 33 houses) and has a building's own corners (11.8
against 18.4, the county's 11.6; 96 % of them right angles), and the drafted roof row reads about
6.5 % smaller with it; it is off because a jog of 1 to 1.5 m is drawn in one read of the points and
not in another (21 of 145 houses move over 5 % between reads, against 10). `GEO_SHELL_PIECES=one`
(the default since 2026-12-15; `all` is the behaviour before; EVAL_REPORT 131.1) keeps the shell's roof to one connected piece, so the
outline and the roof's area are the same roof; the stored shell then carries `pieces` (`one`),
which this route does not return either.

**Old projects' point classes** (`GEO_SHELL_OLD_CLASSES`, default `read`; EVAL_REPORT 134.1):
before the LAS 1.4 overlap flag a swath's overlap points were classed 17 and 18, and a group of
2007 Florida projects keeps off-nadir returns in class 7; all three are noise or bridge deck in
today's table and were never roof. With `read`, where the area's own points show an old project
(class 17 at 1 % of them or more; class 7 at 10 % with next to none below the ground) the
shell's own classification may take a roof from them; the stored shell then carries
`old_classes` (`read`). `off` is the shell as before.

**Wall planes** (`GEO_SHELL_WALL_PLANES`, default `drop`; EVAL_REPORT 150): the roof's sloped
area is each roof cell's plan area over the cosine of its fitted plane's slope. With `drop` a
plane steeper than 72.5 degrees (a wall, a dormer's cheek, the edge of a tree) is not a roof
plane: its points belong to no plane, so they neither multiply the roof's area nor vote on
which edges are eaves. The outline and the plan area do not change. The stored shell then
carries `wall_planes` (`drop`), which this route does not return. `keep` is the shell as before.

**A project named by its work unit** (`GEO_LIDAR_SUFFIX_YEAR`, default true; EVAL_REPORT 134.2,
154.8):
the projects published since 2021 end in a letter and two digits (`AL_SWCentral_1_B22`) and
carry no four-digit year, so they rank after every dated project and their `year` is null.
True reads the two digits as the year (2022) for the ranking and for `year`, so the newest
survey is the one read. It was off until the joined roofs of the denser new surveys were read
again kept to the footprint (`GEO_SHELL_KEEP`); with that it drafts as often as the older
survey (18 of 19 houses against 17). False ranks such a project after every dated one.

**The footprint on record** (`GEO_STRUCTURE`, default true, with `GEO_SHELL`; EVAL_REPORT 133):
the gather also asks the national building-footprint layer (USA Structures, Oak Ridge National
Laboratory and FEMA) for the footprint at the pin: the one that holds the pin, else the nearest
outline within 10 m. It is stored beside the shell as `lidar.structure` (`source`, `name`,
`area_m2`, `distance_m`, `outline`, `occupancy`, `occupancy_class`, `height_m`,
`footprint_source`, `image_date`, `credit`, `terms_class`, `terms_url`), or with only a `code`
when there is none there (`BASIS-GEO-027`) or the source failed (the source's code, and an
incident). The gather's `sources` gains an entry of `kind` `structure`. Nothing is drafted or
priced from it: it is the second source the drafts' size check compares the roof with
(docs/api/MEASURE_DRAFTS.md). This route does not return `structure` yet.

**The wall height read again** (`GEO_SHELL_HEIGHT_READS`, default 9, with `GEO_SHELL`;
EVAL_REPORT 135): one read of the main eave can hang on a handful of points, so the gather
reads it that many more times from the same points, each read leaving out 1 % of them and
fitting the roof planes with its own seed, and stores the result beside the shell as
`shell.wall_height`: `reads`, `heights_m` (each read's main eave, null where it found none),
`median_m`, `agree` (reads within 10 % of the median), `steady` (at least 85 % of the reads
agree) and `method`. The shell's own `eave_main_m` is the one read of all the points, as
before, and is what this route returns; `wall_height` is not returned yet. The siding draft
uses the median, and drafts nothing where the reads are not steady
(docs/api/MEASURE_DRAFTS.md). `1` stores no re-reads.

**Each side's own wall height** (`GEO_SHELL_SIDE_GRADES`, default `read`, with `GEO_SHELL`;
EVAL_REPORT 153): `eave_main_m` is the main eave above the median ground around the whole
building, which on a sloping lot is not the height of any one wall. The gather also reads the
ground at each side (the median of the lidar ground points 0.5 to 2 m outside the roof outline
on that side; none where fewer than 5 are there) and stores it beside the shell as
`shell.side_grades`: `method`, `strip_m` and `sides[]` of `{side, azimuth_deg, grade_m,
points}`. This route then returns two more members on each of `sides[]`: `grade_m` (that
side's ground less the building's; minus is lower ground and a taller wall; null where no
ground was read) and `wall_height_m`, which is `eave_main_m - grade_m` where the side's ground
is 0.5 m or more from the building's and `eave_main_m` otherwise (the rule,
`basis.geo.facade.side_height_m`). Both are null on a shell stored before this or with the
setting `off`. On the walls measured another way the rule is 3.3 % off against 7.4 % for the
one height, and changes nothing on a level lot; about a third of houses have a side over the
line. The siding draft still uses the building's height (docs/api/MEASURE_DRAFTS.md).

**The ramp in place of the one line** (`GEO_SHELL_SIDE_GRADE_RULE`, default `line`, with
`GEO_SHELL_SIDE_GRADES`; EVAL_REPORT 200): under the squared roof outline a side read just
under 0.5 m keeps the building's height, and one measured sloped wall is 19 % short that way.
With `ramp` the gather reads each side's ground 0.5 to 3 m outside the roof outline and stores
`shell.side_grades` with `strip_m: [0.5, 3.0]` and `rule: "ramp"`; this route then returns
`wall_height_m` as `eave_main_m` less a share of `grade_m` that rises from none at 0.25 m to
all of it at 0.5 m. The rule is read from the stored record, not from the setting in force
when the route answers, so a record gathered under `line` (no `rule` member) is served as
before. The gather's `settings` carry `GEO_SHELL_SIDE_GRADE_RULE` only when it is `ramp`.

**A roof kept to the footprint on record** (`GEO_SHELL_KEEP`, default `larger`, with `GEO_SHELL`
and `GEO_STRUCTURE`; EVAL_REPORT 154): the lidar joins a roof to a neighbour's roof or to a tree
crown that touches it. Where the roof's outline holds over 1.5 times the footprint on record,
the shell is read a second time from the points inside that footprint or within 2 m of it. The
footprint is first moved, by up to 4 m, onto the roof the lidar saw, and only where the move
covers a tenth more of the footprint (a footprint that sits right stays where it is drawn). The
second read replaces the first where it finds a building; otherwise the first stands. The
stored shell then carries `kept_to_footprint`: `method`, `why` (`larger`), `roof_before_m2`,
`footprint_m2`, `over`, `margin_m`, `align` and `moved_m` (`[east, north]`, metres), and this
route returns `shell.kept_to_footprint: true` (false on every other shell). The wall-height
re-reads and each side's ground are read on the kept building. What a kept shell leaves out is
anything outside the footprint's 2 m margin, a neighbour's roof and a tree, and also any part
of this building the footprint does not show; a page that draws the outline should say it was
kept to the footprint. With the setting on the footprint is asked for before the shell (the
same one request as before). `off`: the roof as the lidar gives it.

**Which area that line is put to** (`GEO_SHELL_KEEP_BY`, default `outline`; EVAL_REPORT 201):
`outline` compares the area of the roof outline as drawn (`GEO_LIDAR_OUTLINE`) with 1.5 times
the footprint, as before. The line was measured on the grid outline, and the squared outline
(the default since EVAL_REPORT 194) holds another area for the same roof (4 % less to 8 % more
on 8 houses in 10), so a roof near the line is read again under one outline and not under the
other: 4 of 218 stored houses, in both directions. `grid` compares the area of the roof's own
grid outline whichever outline is drawn, so the same roof is kept, or not, under every
outline. `kept_to_footprint` then also carries `by: "grid"` and its `roof_before_m2` is that
area; the gather's `settings` carry `GEO_SHELL_KEEP_BY` only when it is `grid`. Nothing else
in the record changes, and with the default the record is the record it was.

**What the second read left out** (`GEO_SHELL_KEEP_LEFT_OUT`, default `off`; EVAL_REPORT 202):
with `flag`, `kept_to_footprint` also carries `left_out`: `points_first` and `points_lost` (the
first roof's points and how many the second read left out), `plan_first_m2` and `plan_kept_m2`
(the roof cells of each read), `planes` (each roof plane of the first read that lost a point:
`slope_deg`, `plan_m2`, `points`, `points_lost`), `on_planes` (the share of the points left out
that lay on a roof plane; a tree's do not), `height_lost_m` and `height_kept_m` (medians above
the ground), `long_m` and `short_m` (the extent of what was left out along and across its own
long direction), `beside` (the share within 1 m of a point that was kept), `rule` (the three
lines below) and `marked`. `marked` is true when the roof cells lost are 10 m2 or more, 0.8 or
more of the points left out lay on a roof plane, and they are 35 % of the first roof's points
or less: what a footprint that does not show a porch roof, a lean-to, an attached garage or an
addition leaves out, where a neighbour's roof joined on is more of the roof and a tree is not
on planes. A marked record puts `measure:DRAFT_KEPT_LEFT_OUT` on the rows drafted from it
(docs/api/MEASURE_DRAFTS.md). The shell is the same shell either way: no area, height, outline
or refusal changes, and this route returns nothing new. The gather's `settings` carry
`GEO_SHELL_KEEP_LEFT_OUT` only when it is `flag`; with the default the record is the record
it was. On the stored houses the mark fell on 4 of the 6 second reads that left out 10 m2 or
more of the building's own roof and on 4 of the 15 that did not.

**A roof that starts a storey above the wall height** (`GEO_SHELL_UPPER_ROOF`, default `off`;
EVAL_REPORT 206): the wall height (`eave_main_m`) is read from the eave edges of the roof's
outline, so a taller block whose own eaves are not on the outline is not in it (a two-storey
block inside a wrap-around porch, or between lower wings with its gable ends on the outline),
and the re-reads agree on the lower height. With `flag`, `shell` also carries `upper_roof`:
`share` (of the building's returns that lie on a roof plane, the share on planes of 10 degrees
or steeper whose foot, the 5th percentile of the plane's heights above the ground, is 1.5 m or
more above the wall height), `height_m` (where those planes start, the median by returns;
null when there are none), `planes`, `returns`, `method` and `marked`, true from a share of
0.20. A marked record puts `measure:DRAFT_UPPER_ROOF` on the siding row drafted from it
(docs/api/MEASURE_DRAFTS.md). The shell is the same shell either way: no area, height, outline
or refusal changes, and this route returns nothing new. The gather's `settings` carry
`GEO_SHELL_UPPER_ROOF` only when it is `flag`; with the default the record is the record it
was. On stored points the mark fell on the study house that showed the case, on none of the 7
houses whose wall height agrees with a drawing, on 5 of 166 stored houses and on 7 of 34
houses read after the rule was written; a flat-roofed taller block is not seen.

**A roof rougher than the flatness limit** (`GEO_SHELL_ROUGH_ROOFS`, default `off`; EVAL_REPORT
209): where a project has no building class the shell finds the roof itself, from points whose
neighbours lie within 0.10 m of a plane. On some surveys a clear roof's points are rougher,
most fail, and the shell is refused (`BASIS-GEO-018`). With `retry`, where the first read
finds no building and a footprint is on record at the pin (the footprint is then asked for
before the shell, the same one request), the shell is read once more with the limit at 0.15 m.
If that read finds a building it is the shell stored, and it carries `rough_roof`: `method`,
`why`, `planar_std_m` (0.15) and `usual_m` (0.1); the wall-height re-reads are made with the
same limit, and each row drafted from it says so (docs/api/MEASURE_DRAFTS.md). A first read
that finds a building is never read again, and with no footprint on record nothing is: a
rougher roof is harder to tell from a tree, and the draft step's size check needs the
footprint. This route returns nothing new. The gather's `settings` carry
`GEO_SHELL_ROUGH_ROOFS` only when it is `retry`. On stored points 5 of 14 refused houses are
read and none of 204 drafted records changes; of 23 tree spots given a made-up footprint, 2
are drafted (one refused by the size check, one flagged by the shape check).

**The building's walls for a wall measured on a photo** (EVAL_REPORT 157, with `GEO_FACADE`):
`shell.building_walls` is `{gather_id, walls_ft, height_ft, gross_sf, error_pct, from}` when
this gather's shell is the one the study's exterior drafts use (the pin confirmed, the gather
at the pin) and its siding can be drafted; null otherwise, and always null while `GEO_FACADE`
is off. `walls_ft` is every wall's length together and `height_ft` the wall height, both the
siding draft's own under the deployment's draft settings (the re-read median where
`MEASURE_DRAFTS_WALL_HEIGHT` is `reread`; none where the size check or the re-reads refuse the
siding); `gross_sf` is the two multiplied; `error_pct` is the measured error of a siding
drafted from the shell (6.4, EVAL_REPORT 105.1). Sent as `measurement.facade.building`
(docs/api/OVERRIDES.md 4.1, without `gross_sf`) it completes one wall measured on a photo to
the whole building's siding, and the decision route checks it is this shell's.

**Each side as a wall photo's ruler** (EVAL_REPORT 186, with `GEO_FACADE`): under the same
conditions as `building_walls`, each of `shell.sides[]` has `ruler`, `{side, width_ft,
height_ft, from, gather_id, captured}`: the side's width in feet, its own wall height (the
siding draft's `height_ft`, less the side's ground where the gather kept it and it is 0.5 m or
more from the building's, EVAL_REPORT 153), where the two come from, and when the lidar was
flown (`captured`, the date record of `lidar.dates`; for a gather made before
`GEO_SOURCE_DATES`, the survey's year with `how` `name`). Null otherwise. Sent with `tied_by` as
`measurement.facade.side` (docs/api/OVERRIDES.md 4.1) it sizes a photo of that wall by the
side's height and checks the photo's length against the side's width; the decision route
checks it is this shell's.

**Which side each outside photo shows** (`GEO_PHOTO_WALLS`, default false; EVAL_REPORT 180).
An engineer's outside photos carry no position or direction, only names ("Property Front",
"Property Left Side", "North Elevation"). With the setting on, the shell carries:

- `shell.street`: the side facing the street, from where the newest succeeded property
  capture's street picture was taken (`camera_lat`, `camera_lon`, kept with every street
  picture, `CAPTURE_STREET_VIEW`: the panorama's position as the page's address gives it, or
  its own record with `CAPTURE_STREET_LOOKUP`, the two within 6 mm on section 145's 18
  panoramas, EVAL_REPORT 183): the side whose outward direction is nearest the bearing from the
  outline's centre to the camera. `{side, bearing_deg, off_deg, distance_m, code, why,
  taken}`. `side` is null with `code` `BASIS-GEO-034` (no street picture with a camera
  position, or the camera inside the outline) or `BASIS-GEO-035` (the camera more than 35
  degrees off every side: a corner). `taken` is the street picture's date as the capture read
  it (`what` `Street View panorama`, `how` `published`): the month the panorama was taken,
  `precision` `range` from its first to its last day, where the capture kept the panorama's own
  record (`CAPTURE_STREET_LOOKUP`; the service gives no day; EVAL_REPORT 183); else `unknown`
  with the reason; null with no street picture.
- on each of `sides[]`: `view` (`front`, `left`, `right`, `rear`: the side as an engineer names
  its elevation, standing in front of the house and facing it, so `left` is the viewer's left),
  `faces_street`, both null with no side facing the street; and `photo_groups[]` of `{room_id,
  name, word, tied_by}`: the outside photo groups (room type `exterior`) of the study's current
  revision whose name has exactly one side word for this side. `tied_by` is `compass word`
  (the name says `north` ... `west`; no street side needed) or `street side` (a relative word
  turned by `street`).
- `shell.photo_groups_untied[]` of `{room_id, name, why}`: the outside groups that name no one
  side (no side word: a detail view; two: a corner view; a relative word with no street side;
  a compass side the outline does not have).

Read only: nothing is stored and no quantity, price or draft changes. A photo group's side is
what its wall photo is measured against (`sides[].width_m` the check of the photo's length,
`sides[].wall_height_m` its ruler; EVAL_REPORT 152, 153). With the setting off the four members
are null or empty and the response is as before.

**The area of lidar read** (`GEO_LIDAR_AREA`, default `footprint`, with `GEO_SHELL` and
`GEO_STRUCTURE`; EVAL_REPORT 136): the lidar is read over the parcel under the pin plus 10 m,
or over an 80 m square at the pin where no parcel source has the lot. A building wider than
the square was cut at its edge and refused (`BASIS-GEO-017`). With `footprint`, where there is
no parcel, the gather asks the footprint on record first (the same one request, made before
the lidar instead of after, so `sources` lists it first) and grows the square to hold it plus
10 m, never further than 250 m from the pin; the stored `lidar.box_lonlat` is the area read
and `lidar.area` is `footprint`. A footprint already inside the square changes nothing: the
same area, the same record, no `area` key. A parcel's area is never grown: the lot is the
property, and the cut at its edge is what refuses one unit of an attached row. Where the
larger area cannot be read (more tiles than `GEO_LIDAR_MAX_NODES`, which a building of several
hectares can be), the square is read instead and the record says so: `area` `fixed` and
`area_note` with the reason. A lot of more tiles than the limit (a campus, a plant, a farm)
was not read at all (`BASIS-GEO-011`, an incident): with `footprint` the footprint on record
is asked and the part of the lot round the building is read, the 80 m square at the pin grown
to the footprint and cut to the lot's own area; `area` is then `lot_part`, with an `area_note`.
`fixed` is the gather as before. This route does not return `area` or `area_note` yet.

**Where the federal index has no lidar** (`GEO_LIDAR_FALLBACK`, default `noaa+usgs` since
EVAL_REPORT 165, `noaa` before; with `GEO_SHELL`; EVAL_REPORT 137): the federal index lists no project for about 7 % of people, most
of them in Oregon, Washington, North Carolina and Maryland. There the gather reads the same
area from NOAA's Digital Coast surveys (public, credit requested, no key), once, for the
summary and the shell. `lidar` is then that survey: `project` is its name ("NOAA 6209: 2015
NCFMP Lidar: Statewide North Carolina (Phase 3)"), `year` the year it was flown, and `credit`,
`terms_class` (`open-with-credit`) and `terms_url` are NOAA's: show the credit the record
carries, never a fixed one. The stored record also holds `source`
(`us-noaa-digital-coast-lidar`) and `source_name`, which this route does not return yet; a
record from the federal source has neither. `sources` lists the federal source with no lidar
(`BASIS-GEO-010`) and then the second one. Many of these surveys class ground and nothing
else, so `building` in the summary is often null (`BASIS-GEO-016`) while the shell, which
classifies the roof itself, is drafted. A survey flown before 2012 is usually too thin and the
shell refuses it. Where NOAA has no survey either (about a third of those addresses) the next paragraph's
source is read (with `noaa` there is no lidar, as before). A survey is found in an index bundled with the code
(`basis/geo/noaa_ept.json`; `python -m basis.geo.noaa --write` rewrites it from NOAA's
catalogue). `off` is the gather as before.

**Where NOAA has no survey either** (`GEO_LIDAR_FALLBACK=noaa+usgs`, the default since
EVAL_REPORT 165; EVAL_REPORT 155): USGS's
newest work units are published as plain tiles before they reach the federal index. With
`noaa+usgs` the gather reads them after NOAA: the work units at the pin from the 3DEP index
service, the tiles over the area from The National Map (or the work unit's own tile list where
that fails), each tile downloaded whole (tens to hundreds of MB), decoded and cut to the area.
`lidar` is then that work unit: `project` its name, `year` its first flight, `credit`,
`terms_class` (`public-domain`) and `terms_url` the federal source's; the stored record holds
`source` (`us-usgs-3dep-lidar-tiles`), `source_name` and `tile_lookup` (`tnm` or `vpc`).
`sources` lists the federal source, NOAA, then the tiles. Tiles over `GEO_LIDAR_TILE_MAX_MB`
an address are not downloaded (`BASIS-GEO-032`), and a read past `GEO_LIDAR_TILE_DEADLINE_S`
stops (`BASIS-GEO-006`); either is an incident and the gather goes on with no lidar. A
download heartbeats as it goes. A tile that states its coordinate system only in GeoTIFF keys
(no WKT record; one 2013 work unit of the 15 measured) is passed over, as a system that is not
read, after it is downloaded (EVAL_REPORT 165).

**A tile over several connections** (`GEO_LIDAR_TILE_CONNECTIONS`, 1 to 8, default 8 since
EVAL_REPORT 165; EVAL_REPORT 163): USGS's download server sends a tile at about 120 KB/s a
connection, so a tile is read in parts over up to that many connections at once (1: one
stream, the request before 163 and the default before 165). Over eight, 11 of the 15 houses
measured were read inside the 600 s deadline, the largest tile (385 MB) in 485 s, where one
stream finishes 4 of them. The first request is the plain download; a further connection is
opened every 20 s for the second half of the largest part still unread, on condition the file
is unchanged (`Range` with `If-Range`), and is used only where the server answers exactly that
range of the same file (`206`, `Content-Range`, the same `ETag`); otherwise the download goes
on over the connections it has. At most that many read at once: a connection that has read its
part frees its place, and another may open (20 s or more after the last) for the second half
of the largest part left (EVAL_REPORT 165). The parts are joined in memory, never on disk:
the reading process peaked at 0.94 GB on the largest tile measured (385 MB).
The stored record says the most connections a tile was read over at once
(`tile_connections`). If the server refuses a further connection (`429` or `503`), it is asked
for again after the `Retry-After` the server sent (at least 20 s; one over 120 s ends the
opening for that tile instead), or with none after 40 to 60 s and then 80 to 120 s; after three
refusals no more are opened for that tile, and the download goes on over the connections it
has (EVAL_REPORT 165). A refusal never fails the read: it is recorded as an incident
(`BASIS-GEO-005` with the status and the count, source `us-usgs-3dep-lidar-tiles`) and a
`geo.source_failed` event whose `status` is `throttled` and whose `refusals` is the count,
while the read itself succeeds and stays `ok` in `sources`. A file that changes while it is
read is refused (`BASIS-GEO-007`), never joined from two versions.

**The settings the lidar was read under** (`lidar.settings` on the stored record;
EVAL_REPORT 161): every setting that shapes which lidar is chosen and what shell is drawn, by
setting name, with the value in force when the gather ran: `GEO_LIDAR`, `GEO_LIDAR_MAX_NODES`,
`GEO_LIDAR_DATUM`, `GEO_LIDAR_OUTLINE`, `GEO_LIDAR_AREA`, `GEO_LIDAR_FALLBACK`,
`GEO_LIDAR_TILE_MAX_MB`, `GEO_LIDAR_TILE_DEADLINE_S`, `GEO_LIDAR_TILE_CONNECTIONS`, `GEO_LIDAR_SUFFIX_YEAR`, `GEO_SHELL`, `GEO_SHELL_PIECES`, `GEO_SHELL_OLD_CLASSES`,
`GEO_SHELL_WALL_PLANES`, `GEO_SHELL_SIDE_GRADES`, `GEO_SHELL_KEEP`, `GEO_SHELL_HEIGHT_READS`
and `GEO_STRUCTURE`. The shell's own record marks a setting only where it changed the shell, so
before this a result did not say which rules it was produced under when a rule did not fire.
This route does not return `settings`; operators read it on `GET /v1/ops/measure-sources`
(docs/api/MEASURE_SOURCES.md). A gather that stores no lidar record (none at the address, a
failed read, `GEO_LIDAR` off) writes the same settings on its `geo.completed` timeline event
(`detail.lidar.settings`, docs/api/TIMELINE_AND_AUDIT.md), which also says in a few words what
the gather found (`detail.lidar.outcome`). A gather made before section 161 has neither.

**When each source was captured** (`GEO_SOURCE_DATES`, default true; EVAL_REPORT 178). Every
date is one object, `captured`: `source`, `what` (`lidar survey`, `overhead picture`,
`footprint on record`, `Google Earth imagery`, `parcel record`), `start` and `end` (ISO days;
a single day has both the same, a year runs 1 January to 31 December, null when unknown),
`precision` (`day`, `range`, `year`, `unknown`), `how` (`data`: read from the source's own data,
the lidar points' GPS time; `published`: the source's published metadata; `name`: the year in
its name; `unknown`) and `note` (where the date came from, or why it is unknown). Nothing is
guessed: a date that cannot be known is `unknown` with the reason.

| Member | Meaning |
|---|---|
| `lidar.captured` | The survey's most direct date: the days its points over the building were flown (from the points' adjusted standard GPS time, the local solar day at the house; points of another day under 1 % are left out as strays), else its published collection window, else the year in its name. Null for a gather made without it. |
| `lidar.dates` | Each of those side by side: `points`, `published` (the 3DEP work unit's `collect_start` to `collect_end` from USGS's WESM index, matched by the survey's name, else by being the one work unit at the point whose window holds the days flown; NOAA's catalogue dates, packaged in `basis/geo/noaa_dates.json`; the USGS work unit read), `name`, `work_unit`, and `disagrees`: words where the points fall outside the published window or the name's year is not the year flown (a staging name such as `..._2015_LAS_2017` ends in the year the points were delivered). |
| `current.taken`, `history[].taken` | The picture's acquisition date: the image service's catalogue date at the point (`acquisition_date`, `date`, `SrcImgDate`, or NAIP's file name, which holds the day flown), kept to the view's year; else the registry's year or range with the reason. (`captured_at` is when Basis fetched the picture, not when it was taken.) The current view only is asked (one request); history views carry the registry's year. Null for a gather made without it. |
| `source_dates` | Null until a gather succeeded. `sources`: every date the records hold, in one list (the lidar's, the current picture's, the footprint on record's picture date, the parcel under the pin, which has no date Basis reads, and the newest succeeded Google Earth capture's imagery date, the range of the days its views show, or why none was read); `spread`: words where they were captured in different years (`captured 6 years apart (lidar survey 2018-04-09, footprint on record 2023-07-02): a building changed between them would make them disagree`), else null. |

A source that cannot be asked is a date `unknown` with the reason, never a failed gather. The
footprint's date is stored on `lidar.structure.captured`; each outcome in `gather.sources` that
stored a picture carries its `captured`. Each drafted exterior row carries them too
(docs/api/MEASURE_DRAFTS.md). Street View panoramas, parcels and the Census geocoder carry no
date yet (web/FRONTEND_BACKLOG.md). With it off no request is made and the records are as before.

## 3. Failures (operators)

Each source is asked on its own: one failing never stops the others. A failure is the source's
outcome in `gather.sources` with its code, a `geo.source_failed` event on the study's timeline, a
log line from the geo worker with `error_code`, and a row in `geo_incidents` per code and source
(occurrences, first and last seen, the newest occurrence's study, gather, request URL, HTTP
status and detail).

| Code | What |
|---|---|
| 005 | HTTP error after the retries (429 and 5xx retried), or the connection failed |
| 006 | No answer within `GEO_REQUEST_TIMEOUT_S` after the retries |
| 007 | An answer that is not usable (an error document, an image that does not decode) |
| 008 | No imagery source covers the point (an outcome, not an incident) |
| 009 | No parcel under the point, or no open parcel layer for the state (an outcome) |
| 010 | No lidar project covers the point (an outcome) |
| 011 | A lidar tile or the project's metadata could not be read |
| 015 | The gather step itself failed after its retries: the gather is `failed` |
| 016 | Lidar covers the point but has no building points near the pin (an outcome) |
| 017 | The lidar building comes within 1 m of the edge of the area read: cut, or attached roofs (an outcome) |

`GET /v1/ops/geo-incidents` (operators, `OPS_OPERATOR_UIDS`): the incident rows, newest first,
with the catalogue's meaning of each code.

Timeline events: `geo.requested` (engineer, or system when the capture queued it), `geo.started`,
`geo.source_failed`, `geo.site_area_checked` (the check's result, `code` 012 or 013 when it is
not `agree`), `geo.completed` (`BASIS-GEO-014`, views and failures counted), `geo.failed`.

**Its steps (EVAL_REPORT 167; for Basis developers only).** Each source read is a step on
the developers' study trace, never on the firm's timeline: a
`geo.step_started` row before it and a `geo.step_ended` row after it (the two share
`detail.step_id`), with the worker's start, the duration, the `outcome` (`ok`, `none`, `blank`,
`failed`, `error`, `cancelled`) and the code. The steps are `parcels`, `imagery year`, `imagery`
(`detail.view` `current` or `history`, `detail.source`, `detail.year`), `lidar` with each
`lidar source` inside it, `structure`, `lidar shell` and `site check`, all inside the worker's
attempt, itself a step (`detail.level` `attempt`, the attempt's Temporal ids). A source that
fails is a `failed` step with the same code as its incident and its `geo.source_failed` event; a
step whose worker died has a start and no end, which the operators' study trace reports
(`step_open`, docs/api/STUDY_TRACE.md). Every row the gather writes, and every log line of the
geo worker while it runs, carries the study, the firm, the gather and the API request that asked
for it (`request_id`: read from the gather's `geo.requested` row) and the user. A gather run
before this has none of these, and the trace says so (`worker_steps_not_recorded`). The full
list is in docs/api/TIMELINE_AND_AUDIT.md.

## 4. Gentleness

These are public government servers. One request at a time per host and at least
`GEO_HOST_INTERVAL_S` (1 s) between two, across every gather of the worker process; 10 s to
connect and `GEO_REQUEST_TIMEOUT_S` (60 s) for an answer; `GEO_RETRIES` (3) more tries of a
timeout, a connection error, 429 or 5xx, waiting 2, 4, 8 s (times 0.5 to 1.5) or the server's
`Retry-After` when longer (at most 120 s); never a retry of another 4xx. One geo worker per
deployment (the spacing is per process). The measured gather made 43 requests in 67 s
(EVAL_REPORT 101).

## 5. Running it

```bash
uv sync --locked --group dev          # includes the geo group (laspy, lazrs, geographiclib)
uv run python -m basis.geo
uv run python -m basis.geo.retest --out results.json   # re-test every registry source live
```

In Docker Compose the `geo-worker` service runs it (the backend image built with the `geo`
group, `EXTRA_GROUPS="--group geo"`); it starts with `docker compose up` and waits for gathers.

**A picture of every lidar step** (`STEP_PICTURES`, on; EVAL_REPORT 170). When the shell read
runs, the worker draws seven pictures on a thread, as the walk-through draws them: the pin on the
aerial, the box read, every dot by height, the roof dots, the outline and the walls with each
side's length, a side slice across the ridge with the wall top and the ridge, and the drafts on
the photo. Each is a JPEG under the gather's folder (`studies/<id>/public/<gather>/lidar/`),
with the raw dots read
(`points.npz`, `STEP_PICTURES_LIDAR_POINTS`) beside them, and one `step_pictures` row each. A
picture that cannot be drawn or stored is a `missing` row with its code; the gather goes on.
About 1.2 to 1.5 MB of pictures and 0.4 to 1.3 MB of points a gather (four houses, EVAL_REPORT
170). Operators see them on the study's trace (`docs/api/STUDY_TRACE.md` section 12).

The worker needs Postgres, Temporal and storage like the study worker, and outbound HTTPS to the
sources in `basis/geo/sources.json`, raw.githubusercontent.com (the lidar index),
s3-us-west-2.amazonaws.com (the lidar tiles) and, with `GEO_LIDAR_FALLBACK=noaa`,
noaa-nos-coastal-lidar-pds.s3.amazonaws.com (the second source's tiles); with `noaa+usgs` also
index.nationalmap.gov, tnmaccess.nationalmap.gov and rockyweb.usgs.gov (the third source);
with `GEO_SOURCE_DATES` index.nationalmap.gov (the 3DEP index's work units) and the current
picture's image service (its catalogue).
