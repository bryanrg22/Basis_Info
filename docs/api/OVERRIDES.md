# Engineer overrides: Not counted, the unit price, the traced measurement, and what the app may offer

The engineer owns every value Basis drafts. Two overrides the app needed and the API lacked
(web/FRONTEND_BACKLOG.md section 14) are built here, each behind a setting and reported by
`GET /v1/capabilities`. Both follow the same rule: the model's or the cost table's value is
kept beside the engineer's, with who, when and why; nothing is deleted. Measured and
argued in docs/review_2026-10-15/EVAL_REPORT.md section 90. A third, the traced measurement
(section 4), follows in section 97. Code: `basis/api/routes/capabilities.py`,
`basis/api/routes/objects.py`, `basis/domain/price_overrides.py`, `basis/activities/apply_corrections.py`,
`basis/activities/process_assets.py`, `basis/domain/cost_trail.py`, `basis/domain/traced.py`.

## 1. `GET /v1/capabilities`

Any signed-in user, with or without a firm (401 without a sign-in).

```json
{"object_exclusion": true, "unit_cost_override": true, "traced_measurement": true,
 "room_create": false}
```

| Member | Setting | Default | Meaning |
|---|---|---|---|
| `object_exclusion` | `OBJECT_EXCLUSION` | true | section 2 is accepted |
| `unit_cost_override` | `UNIT_COST_OVERRIDE` | true | section 3 is accepted |
| `traced_measurement` | `TRACED_MEASUREMENT` | true | section 4 is accepted |
| `site_drafts` | `SITE_DRAFTS` with `TRACED_MEASUREMENT` | off | `POST .../property/site-drafts` drafts a site item from a box (docs/api/MEASURE_DRAFTS.md) |
| `facade_measure` | `GEO_FACADE` with `TRACED_MEASUREMENT` | false | section 4.1 is accepted |
| `facade_no_lens` | `GEO_FACADE_NO_LENS` with `GEO_FACADE` and `TRACED_MEASUREMENT` | false | section 4.1's `facade.no_lens` is accepted |
| `raised_measure` | `MEASURE_RAISED_PLANE` with `TRACED_MEASUREMENT` | false | section 4.2 is accepted |
| `room_create` | none | always false | the rooms review has no `room_create` correction yet |

Each flag is what its route enforces at that moment: a route whose flag is false refuses
(409 or 422), it never drops the request silently. A client that gets anything but a 200
offers none of them (the app asks once per session).

## 2. Not counted: `PATCH /v1/studies/{study_id}/photos/{document_id}/objects/{object_id}`

Engineer role. Only while the study waits at its edit stage (`components_review`;
`rooms_review` for a study whose workflow has the single rooms review), on the current
revision, once the photo is localized: the same gate as `POST` and `DELETE` on the objects
(docs/api/PHOTOS.md has the photos; `basis/api/routes/objects.py` the gate). No
`Idempotency-Key`: the request sets a state, so a repeat changes nothing (as
`PATCH /v1/orgs/{id}`).

```json
{"counted": false, "reason": "A reflection in the window, not a second window"}
{"counted": true}
{"counted": true, "reason": "It is a second window after all"}
```

* `counted: false` with a `reason` (1 to 500 characters, no NUL, not blank as
  [REPRICE.md](REPRICE.md) section 4 defines it; stored trimmed) marks a
  **counted** instance Not counted, a model detection or an engineer's own object alike. The
  row stays (a model detection is the photo's evidence): it gets `excluded_at`,
  `excluded_by`, `exclusion_reason` and `counted: false` (migration 0033).
* `counted: true` counts it again: the exclusion is cleared, `counted` is true. The reason is
  optional and goes on the timeline.
* The answer (200) is the object as `GET .../objects` lists it.

Every object in `GET .../objects`, in `GET .../evidence` and in the answers of `POST`,
`DELETE` and `PATCH` carries

```json
"exclusion": {"by": "<user id>", "by_name": "Erin Engineer", "at": "2026-11-05T18:30:00Z",
              "reason": "A reflection in the window, not a second window"}
```

or `null`. `by_name` is the person's display name now (null when they have none).

What an exclusion changes: the instance leaves every count of counted instances, because
each reads `counted`: the per-label `counts` of `GET .../objects`, the rooms'
`suggested_counts` (`GET /v1/studies/{id}/rooms`), the report's photo exhibit (only counted
outlines are drawn) and the duplicate guard of `POST .../objects` (an excluded instance
guards nothing, so a box drawn over it of its own label is promoted from it, `derived_from`,
like any candidate). It does not change a room's inventory row: an inventory count is the
engineer's decision at the components review (a `component` correction's `count`), and the
suggested count beside it now leaves the excluded instance out.

**Changing a detection's type** is this route and an add: mark the model's box Not counted
(reason "Type changed to mirror: ...") and `POST .../objects` a box of the new label at the
same place. There is no relabel endpoint: the model's detection stays as it was found.

| Status | `type` ends with | Code | When |
|---|---|---|---|
| 422 | `validation` | `BASIS-API-013` | `counted` is not a JSON boolean (`errors[].loc` `["body"]`); a missing, blank or over-500-character reason to exclude, or one with a NUL (`["body", "not_counted", "reason"]`); a reason over 500 to count again (`["body", "counted", "reason"]`); an unknown member |
| 403 | `forbidden` | | a viewer |
| 404 | `not-found` | `BASIS-OBJECT-005` | no such photo in the study (or a study the caller cannot see) |
| 404 | `not-found` | `BASIS-OBJECT-004` | no such object on this photo at the current revision (another photo's, a deleted one, one of an older revision) |
| 409 | `stale-state` | `BASIS-OBJECT-007` | the study is not at its edit stage |
| 409 | `gate-not-open` | `BASIS-OBJECT-008` | at the stage, but the photos are still being prepared |
| 409 | `localization-pending` | `BASIS-OBJECT-001` | the photo's localization is not recorded yet |
| 409 | `study-archived` | | the study is archived |
| 409 | `not-counted` | `BASIS-OBJECT-010` | excluding an uncounted candidate (a model instance under its count threshold): it is in no count |
| 409 | `not-excluded` | `BASIS-OBJECT-011` | counting again a candidate nobody excluded: add it instead (`POST .../objects`, `candidate`) |
| 409 | `object-exclusion-off` | `BASIS-OBJECT-012` | `OBJECT_EXCLUSION=false` |

Repeating the current state (excluding with the same reason, counting a counted object)
answers 200 and records nothing; excluding an excluded object with a new reason replaces the
reason, person and time (the event keeps the old ones).

Timeline and audit (docs/api/TIMELINE_AND_AUDIT.md): `object.excluded` and `object.restored`
events, with `before`/`after` the counted state and the exclusion; the audit listing's
`object_excluded` and `object_restored` items.

**Revisions.** A rejection, a reopen and a restore copy a photo's objects into the new
revision (`PhotoObjectRepository.carry`) with their exclusions, so an exclusion holds in
every later revision until someone counts the object again; the decided revision's rows are
never changed. A photo the same rejection flags for re-analysis (a `photo` correction) is
localized again: its new detections start counted, and its old objects, excluded or added,
stay with the old revision (as an engineer's added objects always have).

## 3. The unit price: `unit_cost` on `asset` and `component` corrections

On `POST /v1/studies/{id}/decisions` (and a gate draft, which is checked the same way), a
`reject` at `components_review` may carry `component` corrections, and at `assets_review`
`asset` corrections, with

```json
{"entity_type": "component", "entity_id": "<component>", "after": {
   "unit_cost": 512.40, "unit_cost_source": "Acme Cabinets quote 2024-118, installed"},
 "reason": "Contractor's quote on file; the table line is a stock cabinet"}
```

* `unit_cost`: a JSON number above 0 and at most 10,000,000, in dollars per **takeoff unit**
  (the asset's `takeoff.unit`: EA, SF, LF, SY) to the cent (at most two decimals: the price
  used is the price entered, never rounded); `null` clears an override.
* `unit_cost_source`: 1 to 300 characters, where the price comes from (a quote, an invoice, a
  guide's line); required with a number, absent or null when clearing.
* `reason`: required, not blank, for setting and for clearing.
* The price may come alone or with the correction's other fields (a `component`'s `count`,
  an `asset`'s `bucket` or measured quantity); a price alone changes no identification (the
  component's label, count and confidence stay) and no classification (the asset is
  classified as an uncorrected one is: a price-only `asset` correction is not a manual
  classification and does not become a firm convention).

Refused with a 422 naming the correction, before anything is written: a bad value
(`correction_value` at `after`), a missing reason (`correction_reason` at `reason`), a price on
a concealed row of the structure model (an asset with no component: its total is a share of
the building's replacement cost, not a unit price; correct the square-foot model instead,
docs/api/REPRICE.md section 6; `correction_value` at `after`), and any price while
`UNIT_COST_OVERRIDE=false`. The workflow's activities check the same rules
(`BASIS-CORRECT-044`, `BASIS-CORRECT-045`).

**Where it lives.** `apply_corrections` stores the price on the component row of the new
revision (`components.raw`: `unit_cost_override` for a component's, `asset_unit_cost_override`
for an asset's, each `{unit_cost, source, reason, by, by_name, at, level, correction_id,
revision}` read from the correction row) and records an `entity.corrected` event on the new
component (`detail.level`, `detail.asset_id` for an asset's). Every later copy of the
component carries it: later rejections at any gate, a reprice, a reopen and a restore at the
components review or after. A clearing correction removes it.

**What prices.** `process_assets` prices a component's asset at the asset's own price if one
is set, else the component's (the asset's wins), else the cost table, by the row for the
component's label and material (docs/api/COST_MATERIALS.md: the trail's `base.row`,
`base.materials` and `base.assumption` say which row and what it assumes):

* `cost.unit_cost` is the engineer's price and `cost.total` it times the quantity, rounded
  half up to the cent; no year, location or overhead factor is applied (the price is taken
  as the price at the study's cost year and place);
* `cost.override` is `{unit_cost, source, reason, by, by_name, at, level, correction_id,
  revision}`;
* `cost.trail.kind` is `engineer_price` and `cost.trail.replaced` the cost table's own pricing
  of the same quantity: a `unit_price` with its base row, unit cost and total, or an
  `unpriced` with why (docs/api/COST_INDICES.md, "Per-asset cost trail");
* `cost.source_row` reads "engineer's unit price 512.4 per EA: <source> (set by <name> on
  <date>; reason: <reason>); replaces: <the table's own source_row>";
* the review reasons that describe the table's price (`cost:YEAR_INDEX_MISSING`,
  `cost:YEAR_INDEX_CONVERTED`, `cost:LOCATION_STATE_MISMATCH`, `cross:COST_ROW_MISSING`,
  `cross:COST_NEEDS_QUANTITY`, `cost:MATERIAL_ASSUMED`, `cost:MATERIAL_ROW_MISSING`,
  `cost:MATERIAL_MISMATCH`) are not written for that row; the classification's and the
  quantity's are, and so is the range check on the price itself (`cross:COST_ABOVE_RANGE` or
  `BELOW`, a guard against a typo).

**Fail-safe money (EVAL_REPORT 78).** A price is not a quantity: a row whose quantity is a
missing input (`input:<code>`) stays unpriced with its blocker until the quantity is measured,
and its trail carries the waiting `override`. A row the cost table could not price (no row,
a row in another unit than the takeoff, or no row for the component's material:
`cost:MATERIAL_ROW_MISSING`, EVAL_REPORT 117) is priced by the engineer's price and its
`unpriced` or `cost_material` blocker goes: an engineer's price with its source is the
engineer's evidence, not a substitute value.

**The table's price is by material (EVAL_REPORT 117, docs/api/COST_MATERIALS.md).** Before
section 117 the unit price was the only way to price an asphalt driveway as asphalt, and
nothing said the table's row was 4-inch concrete. The table now prices the row by its
material where it has a row for it (on live run 8 the asphalt row gives the dollars the
engineer had entered from the book), says what the row assumes on the trail
(`base.materials`, `base.assumption`), flags a row whose material was not identified
(`cost:MATERIAL_ASSUMED`) and leaves unpriced a row whose material it has no row for, which
the unit price is then the way to price.

**Everything downstream** reads the cost rows: the structure model's carve-out (an itemized
row inside the model takes its engineer's total), the reconciliation, the allocation, the
result, the export (`assets[].cost_trail`), the client report (Appendix 1 marks the line
"engineer's price: $<price> per <unit>: <source>", section 7 says what the mark means, and the
methodology counts the lines) and the depreciation schedule (each line's basis is its
allocated cost; the CSV and XLSX columns are unchanged, so a study without an engineer's price
exports byte-identical files).

## 4. The traced measurement: `measurement` on `asset` corrections

Today's measured quantity is three typed fields (`quantity`, `quantity_unit`,
`quantity_source`, EVAL_REPORT 78): a number and a sentence about where it came from. An
engineer who sizes a driveway on aerial imagery or a site plan can send the shape itself
instead. The server computes the quantity from it and keeps the shape, the image it was traced
on (what it is, its date, its pixel size), the scale, the method and an expected error, and
flags what a reviewer should look at. The IRS guide wants take-offs "carefully documented"
(Publication 5653, ch. 4 C.8); the research and the error figures are
docs/review_2026-10-15/REMOTE_INSPECTION_AND_MEASUREMENT.md sections 2, 5 and 7.2; the method
was chosen in EVAL_REPORT 97. A typed number keeps working exactly as before.

On `POST /v1/studies/{id}/decisions` (a `reject` at `assets_review`) and on a gate draft
(checked the same way):

```json
{"entity_type": "asset", "entity_id": "<asset>", "after": {"measurement": {
   "unit": "SF",
   "space": "image",
   "shapes": [{"kind": "area", "ring": [[120, 80], [940, 80], [940, 410], [120, 410]],
               "cutouts": [[[300, 200], [380, 200], [380, 260], [300, 260]]]}],
   "scale": {"points": [[120, 450], [460, 450]], "length": 34.0, "unit": "ft"},
   "image": {"source": "Site plan sheet C1 (Smith Surveying, 2019), uploaded by the owner",
             "document_id": "<a document of this study>", "captured_on": "2019-08-02"}}}}
```

```json
{"entity_type": "asset", "entity_id": "<asset>", "after": {"measurement": {
   "unit": "LF",
   "space": "lonlat",
   "shapes": [{"kind": "line", "path": [[-88.90012, 43.80031], [-88.89961, 43.80031],
                                        [-88.89961, 43.80072]]}],
   "image": {"source": "Wisconsin statewide orthoimagery, 6 inch, county viewer",
             "captured_on": "2020-04-18", "pixel_size_m": 0.1524}}},
 "reason": "Fence traced on the 2020 county flight"}
```

**The body.** Every key below; any other key, anywhere in the object, is refused.

| Member | Meaning |
|---|---|
| `unit` | `SF`, `SY` or `LF`. `EA` is counted, not traced |
| `space` | `lonlat`: WGS84 `[longitude, latitude]` in degrees (an aerial layer). `image`: `[x, y]` pixels of an uploaded image or plan, with `scale` |
| `shapes` | 1 to 50 of `{"kind": "area", "ring": [...], "cutouts": [[...], ...]}` or `{"kind": "line", "path": [...]}`, not mixed. A ring is 3 to 500 points with no closing point needed (a repeated first point at the end is dropped); a path 2 to 500 points; up to 20 cutouts per ring; at most 5,000 points in the whole measurement |
| `scale` | `{"points": [[x1, y1], [x2, y2]], "length": 34.0, "unit": "ft" or "m"}`: two pixels the engineer clicked and the real length between them. Required with `image`, refused with `lonlat` |
| `image.source` | 1 to 300 characters: what the image is and where it came from (stored trimmed). Required |
| `image.document_id` | optional: a document of this study (the uploaded plan) |
| `image.captured_on` | optional `YYYY-MM-DD`: when the image was flown or drawn |
| `image.pixel_size_m` | optional, `lonlat` only: metres per pixel on the ground |
| `height_ft` | optional: only with `SF` or `SY` and line shapes, a wall face (length x height) |
| `raised` | optional, `lonlat` on a `view` of kind `capture` only: `{"height_m": ..., "camera_m": ...}`, the traced shapes' height above the ground and the camera's (section 4.2) |
| `drawn_by` | optional: `engineer` (the default when absent) or `model:<name>@<version>` for a draft a model made (letters, digits and `. _ - / +`; the version names the drafting method so one change's drafts can be found) |
| `verified` | optional `true` or `false`: the engineer's own mark that the measurement was checked against the picture |
| `view` | optional: the picture it was drawn on, so it can be drawn again: `kind` (`capture`, `public` or `document`), `id` and/or `label` (1 to 200 characters, at least one), and `width` with `height` (the pixel frame the points are in, both or neither, above 0 and at most 100,000) |
| `original` | optional: the measurement this one replaced (an engineer's edit of a model's draft or of an earlier trace), a whole body checked and computed by the same rules; it may not hold an `original` of its own (an edit of an edit keeps the first original) |

`SF` and `SY` take area shapes (the rings' areas less their cutouts) or line shapes with
`height_ft`; `LF` takes line shapes only. The correction may carry the measurement alone or
with a classification (`category`, `bucket`, `recovery_period`, `irs_section`) or a unit
price (section 3), as the typed quantity can; never with `quantity`, `quantity_unit` or
`quantity_source` (one way to state a quantity). A `reason` follows the rule of the fields it
comes with: a measurement alone needs none, as a typed quantity needs none; with a unit price,
the price's reason is required.

**Provenance** (EVAL_REPORT 104). `drawn_by`, `verified`, `view` and `original` change
nothing about the quantity, the price or the review flags: an unverified model draft is priced
exactly as an engineer's trace (whether an unverified draft may price the report is the
maintainer's decision, AI_MEASUREMENT_PLAN.md section 8.3). They are stored as sent (text
trimmed); a body without them is stored and read exactly as before. The takeoff's formula adds
"verified by the engineer" or "not verified" when `verified` is given and "replaces 812.40 SF
drafted by Basis" (or "traced by the engineer") when `original` is; a model's draft reads
"drafted by Basis", never the model's name (the record keeps `drawn_by`). Refused with the
`correction_value` 422 like every other key: a `drawn_by` that is neither form, a `verified`
that is not a JSON boolean, a `view` with an unknown key, another `kind`, no `id` or `label`,
blank or over-long text, one of `width` and `height` alone or out of range, an `original` that
is not a valid body (its problems named under `measurement.original...`) or that holds its own
`original`. With an `original` and cutouts the body is 8 levels deep; a facade's `original` with `other_walls` is 10, the request schema's limit (8 before EVAL_REPORT 186).

In `takeoffs.inputs["measurement"]` the `original` is recorded like the measurement: its body
plus its own `quantity`, `area_sf` or `length_ft`, `method`, `expected_error_pct` and counts.

**How the quantity is computed** (`basis/domain/traced.py`). Image space is planar: the area
or length in pixels times the scale (feet per pixel = the scale's length over the distance
between its two points). Lon/lat space uses a local tangent plane on the WGS84 ellipsoid (the
meridional and prime-vertical radii of curvature at the shape's mean latitude): it matched
the ellipsoid's exact area to better than 0.0000002 % on every test shape from 100 SF to 10
acres at 25 to 49 degrees north, where screen pixels of a web map with no latitude correction
are 22 to 132 % too large and a mean-radius sphere (what Turf.js and OpenLayers do) 0.01 to
0.38 % off (EVAL_REPORT 97). The quantity is rounded half up to 0.01, SY is SF over 9, and it
must be above 0 and at most 10,000,000.

**The expected error**, stored with the measurement as a percentage bound: one pixel of
uncertainty on every edge. An area is off by at most perimeter x pixel size / area (the
cutouts' perimeters included), a line by 2 x pixel size / length per line. In image space the
pixel is one pixel at the scale, plus the scale's own uncertainty: 2 pixels over the scale's
distance in pixels, counted twice for an area. In lon/lat space the pixel is
`image.pixel_size_m`; without it the error is unknown (`null`). A wall's height is typed, so
its uncertainty is not counted.

**Refused** with a 422 naming the correction, before anything is written, every problem in
plain words with where it is (for example `measurement.shapes[0].ring crosses or touches
itself (two of its edges meet)`):

| `errors[].type` at `["body", "corrections", <i>, "after"]` | When |
|---|---|
| `correction_value` | an unknown key; a unit other than SF, SY, LF; a space other than lonlat, image; a number that is not a finite JSON number (a boolean is not one); a longitude outside -180 to 180 or a latitude outside -85 to 85; a pixel outside 0 to 100,000; `length` or `height_ft` not above 0 or above 100,000; `pixel_size_m` not above 0, above 100, or in image space; too few or too many shapes, points or cutouts; a ring that crosses or touches itself, folds back, repeats a corner or has no area; a cutout with a corner outside its ring; a shape with no area left once its cutouts are out; the scale's points under 2 pixels apart, or the scale missing in image space or given in lon/lat; a missing, blank or over-300-character `source`; a `document_id` that is not a UUID; a `captured_on` that is not a `YYYY-MM-DD` date; `height_ft` where it does not belong or missing where it does; area and line shapes mixed; a quantity that rounds to 0 or exceeds 10,000,000; the typed quantity's fields beside it; `measurement` on a correction that is not an `asset` one; any measurement while `TRACED_MEASUREMENT=false`; a `raised` the rules of section 4.2 refuse, or any `raised` while `MEASURE_RAISED_PLANE=false` |
| `correction_target` | `image.document_id` is not a document of this study (checked after the targets) |

Strings with NUL, numbers that are NaN or infinite, an object nested more than 10 levels and
an object under any field other than `measurement` are refused by the request schema itself
(422 `BASIS-API-013`). The workflow's activities check the same rules (`BASIS-CORRECT-046`),
so a draft, a decision and the worker agree.

**What it changes.** `process_assets` replaces the asset's takeoff exactly as a typed
quantity does: the missing-input blocker it supplies is lifted, the takeoff's `quantity` and
`unit` are the computed ones, its `formula` reads, for example, "5,844.12 SF traced by the
engineer on Wisconsin statewide orthoimagery (captured 2020-04-18), 1 area of 15 corners;
expected error up to 3.40 %", and its `inputs` (`takeoff_inputs` in the export, `quantity.inputs`
in the cost trail) carry `quantity_source: "engineer"`, `measured_by_engineer` (the image's
source text), `computed_quantity` (what the takeoff had computed, or null when that was a
missing input) and `measurement`: the body as stored (closing points dropped, text trimmed, a
document id normalized) plus `quantity`, `area_sf` or `length_ft`, `method`
(`local_tangent_plane_wgs84` or `image_scale`), `expected_error_pct` (a string, or null),
`shape_count`, `corner_count`, `cutout_count` and, in image space, `scale_ft_per_px`. The row
is then priced as any other (by the cost table, or by the engineer's unit price).

The asset is rebuilt from the correction as any asset correction is (`method: manual`, the
corrected asset's classification unless the correction changes it), exactly as for a typed
quantity: so at approval it becomes a firm convention like every corrected asset
(REVIEW_RULES.md 7.4). A unit price alone is the only correction that is not.

**Review flags** (written on the asset's `review_reasons`; never a refusal, never a change of
the quantity):

| Reason | When | Setting | Code |
|---|---|---|---|
| `measure:IMAGE_UNDATED` | no `captured_on`: undated imagery cannot show the property as placed in service | none | BASIS-ASSETS-021 |
| `measure:IMAGE_AFTER_SERVICE` | `captured_on` is more than this many days after the intake's placed-in-service date: the image may show work done after the purchase | `MEASURE_IMAGE_AFTER_SERVICE_DAYS`, 365 | BASIS-ASSETS-022 |
| `measure:ERROR_UNKNOWN` | lon/lat with no `pixel_size_m`, or a facade with a `building` whose `error_pct` is not given (4.1) | none | BASIS-ASSETS-023 |
| `measure:COARSE` | the expected error is above this percentage | `MEASURE_ERROR_FLAG_PCT`, 10 (the worst case independent studies report for Google Earth on a driveway-sized area, REMOTE_INSPECTION_AND_MEASUREMENT.md section 5) | BASIS-ASSETS-024 |
| `measure:SIDE_DISAGREES` | a wall sized by its side (4.1, `facade.side`) measured a length more than 10 % from the side's width: part of the side, or another wall's height | none (`basis.geo.facade.SIDE_MATCH_PCT`, 10) | BASIS-ASSETS-025 |

**Not done** (open, the maintainer's): the measurement is not kept on the component row the
way a unit price is, so, like a typed quantity, it applies to the revision the rejection
builds and a later assets rejection that does not send it again recomputes the takeoff
(EVAL_REPORT 97 "Surprises"); a measurement on a concealed row of the structure model is
accepted and, like a typed quantity there, does not change the row's quantity; areas that
overlap each other and cutouts that overlap each other are not detected; nothing compares the
traced total with the lot; no exhibit (the image with the shape) is stored or printed; the
client report does not print the source. A model's draft reaches a correction only through the
measure tool's Draft it (docs/api/MEASURE_DRAFTS.md, EVAL_REPORT 111: `drawn_by
model:sam3@site-v1`; drafts the pipeline makes are a separate change, EVAL_REPORT 110); no review flag is raised for an unverified draft (EVAL_REPORT 104, the maintainer's
decision); the server does not check that `view` names a view or document of the study (it is a
pointer for drawing it again, `image.document_id` is the checked one).

### 4.1 A facade on a photo: `space: "facade"` (EVAL_REPORT 109, 111, 152, 186 and 187)

The siding of one wall measured on a study photo: the wall's four corners and each opening's
four corners, scaled by a known dimension of the wall (its length, its height from grade to
the eave, or both), measured by single-view metrology
(`basis.geo.facade.measure`; A. Criminisi, I. Reid and A. Zisserman, "Single View Metrology",
2000). The quantity is the face net of the openings. Accepted while `GEO_FACADE` is on (and
`TRACED_MEASUREMENT`); otherwise a 422 `correction_value` "facade measurements are turned off".

```json
{"entity_type": "asset", "entity_id": "<the siding>", "after": {"measurement": {
   "unit": "SF",
   "space": "facade",
   "facade": {"wall": [[376, 827], [1375, 868], [1354, 303], [388, 408]],
              "openings": [{"kind": "window", "corners": [[...], [...], [...], [...]]},
                           {"kind": "door", "corners": [[...], [...], [...], [...]]}],
              "wall_length_ft": 39.3701,
              "wall_length_from": "the lidar shell's west side (2021 lidar)",
              "lens": {"focal_length_35mm": 28, "from": "photo"}},
   "image": {"source": "Photo west-wall.jpg of this study", "document_id": "<the photo>"},
   "view": {"kind": "document", "id": "<the photo>", "label": "west-wall.jpg",
            "width": 1600, "height": 1200},
   "drawn_by": "engineer", "verified": true}},
 "reason": "Facade measured on photo west-wall.jpg: 5 windows, 1 door, 96.15 LF of opening trim"}
```

| Member | Meaning |
|---|---|
| `unit` | `SF` or `SY` (LF is refused: a facade is an area) |
| `facade.wall` | four `[x, y]` pixels of the photo as shown (`view.width` x `view.height`): bottom-left, bottom-right, top-right, top-left as the photo shows them (grade and eave at the wall's two ends); refused when out of the frame, in another order (the bottom edge lower than the top, left before right), not a convex quadrilateral |
| `facade.openings` | up to 100 of `{"kind": "window" \| "door" \| "garage" \| "other", "corners": [4 points, the same order]}`: the outside of each opening's trim; an opening off the wall is refused, named |
| `facade.wall_length_ft` | the wall's length, above 0 and at most 1,000. Optional when `wall_height_ft` is given; one of the two is required |
| `facade.wall_length_from` | where the length comes from, 1 to 200 characters (typed by the engineer, the lidar shell's side, a plan); required with `wall_length_ft`, refused without it |
| `facade.wall_height_ft` | the wall's height from grade to the eave, above 0 and at most 1,000 (EVAL_REPORT 152): the lidar shell's `eave_main_m` in feet, or a measured one. Alone, the photo gives the wall's length; with `wall_length_ft`, the wall is the rectangle given and no lens is needed |
| `facade.wall_height_from` | where the height comes from, 1 to 200 characters; required with `wall_height_ft`, refused without it |
| `facade.building` | optional (EVAL_REPORT 157): the rest of the building, so the quantity is the whole building's siding and not this one wall's. `{"walls_ft", "height_ft", "from"}` and optionally `gather_id` and `error_pct`: the length of all the building's walls together (above 0, at most 100,000), their height (above 0, at most 1,000), where the two come from (1 to 200 characters), the public records gather whose lidar shell they are, and the measured error of a siding drafted from that source in percent (0 to 100). See "The rest of the building" below |
| `facade.lens` | optional `{"focal_length_35mm": 0 to 5000, "from": "photo" \| "engineer"}`: the 35 mm equivalent (CIPA DC-008, on the diagonal), so the horizontal field of view is `2 atan(width / hypot(width, height) x 43.27 / 2 / f35)`. Without it the focal length comes from the wall's own vanishing points (EVAL 109: eave 3.8 % against 1.9 %), and a wall whose verticals are parallel is refused `BASIS-GEO-024`. With both the length and the height given no lens is needed and neither refusal for want of one applies |
| `image.document_id` | required: the photo, a document of this study (`correction_target` otherwise) |
| `view` | required, `kind` `document`, with `width` and `height` |

`shapes`, `scale`, `height_ft` and `image.pixel_size_m` are refused with it. The metrology's
refusals come back in the 422 with their code: `BASIS-GEO-023` (not a quadrilateral, or the wall
under 120 px wide), `-024` (no lens and no vanishing point), `-025` (seen more than 70 degrees off
square, or corners more than 12 degrees from a rectangle under the lens).

What it computes and keeps (`takeoffs.inputs["measurement"]`): the body plus `quantity` (the net
face), `area_sf`, `method` `single_view_metrology`, `expected_error_pct` (the first-order error
of the net face for 3 px a corner; the wall's length is the engineer's, its uncertainty not
counted, as a typed wall height's is not), `shape_count` (1 + openings), `corner_count`,
`cutout_count` (the openings), and `facade_measured`: `height_ft`, `gross_sf`, `openings_sf`,
`net_sf`, `trim_lf`, `windows`, `doors` (doors and garage doors), each opening's `kind`,
`width_ft`, `height_ft`, `area_sf`, `focal_from` (`field of view`, `vanishing points` or
`square-on`), `hfov_deg`, `view_deg`, `skew_deg` and the expected errors of the height, the
openings and the net face. The takeoff's formula reads, for example, "631.27 SF net siding
measured by the engineer on Photo west-wall.jpg of this study (undated): a wall 39.3701 ft long
(the lidar shell's west side (2021 lidar)) x 18.39 ft high, 6 openings (5 windows, 1 door) 92.59
SF out, trim 96.15 LF; expected error up to 1.15 % (the wall's length not counted); verified by the
engineer". The window and door counts are in the record and, by the measure tool, in the
correction's `reason`; nothing writes them to the window and door rows (open).

With `wall_height_ft` (EVAL_REPORT 152) `facade_measured` also has `ruler` (`height` or `both`),
`length_ft` (the wall's length: measured on the photo under `height`, the one given under
`both`) and `ruler_gap_pct`: under `both` with a lens, how far the height the photo gives the
length is from the height given, in percent (positive: the length is too long for this wall or
the height too short; null without a lens, when nothing in the photo can check the two). The
expected errors are then the length's (under `height`), the openings' and the net face's; a wall
with both rulers and no opening has none (`expected_error_pct` "0.00": its face is the two
numbers given). The formula names what was given and what was measured: "a wall 34.92 ft long
(measured on the photo) x 18.2 ft high (the lidar shell's eave (2021 lidar))". A record sized by
the length alone has none of the three members and is what it was. Nothing is flagged for
review from `ruler_gap_pct`: EVAL_REPORT 204 measured lines from 5 to 30 % and none told a right
wall from a wrong one well enough.

**The rest of the building** (`facade.building`, EVAL_REPORT 157). A facade is one wall; the
siding row is the whole building's. With `building` the quantity is

    this wall's net face, as measured on the photo
    + (walls_ft x height_ft - this wall's gross face) x (1 - 0.15)

that is, the other walls' face from the building's own dimensions, less the 15 % of openings
today's formula assumes, because nobody measured those walls' openings. Measuring a wall
therefore changes the building's row by `0.15 x the wall's gross face - its openings`: on the
measured walls that is about 0.4 % of the row a wall, and it took the row's error on that
wall's account from 2.7 % of the wall to 1.0 % (157.5). One wall's share of openings is not
spread over the others: it told another wall of the same house no better than 15 % does
(157.4).

`GET .../property/public` offers the block ready to send, `lidar.shell.building_walls`
(`gather_id`, `walls_ft`, `height_ft`, `from`, `error_pct`, and `gross_sf` for display; with
`GEO_FACADE`, where the study's pin is confirmed and the siding can be drafted from its shell).
They are the siding draft's own walls and height. **A `building` that names a `gather_id` is
checked**: the gather must be the one the study's building shell is from (`correction_target`
otherwise, also when the study has no shell), and `walls_ft`, `height_ft` and `error_pct` must be
that shell's to the cent (`correction_value`, naming the shell's value). So a quantity that says
it is completed from the lidar is. Without `gather_id` the figures are the engineer's own (a
plan, a tape) and are not checked against anything.

Refused (`correction_value`): a `building` that is not an object, a member missing or out of
range, an unknown member; a wall as long as half of `walls_ft` or more ("one side of a building
is shorter than half of all its walls together"); a wall whose gross face is the building's
whole face or more.

With `building`, `facade_measured` keeps the wall's own `gross_sf`, `openings_sf`, `net_sf` as
before and adds `building`: `walls_ft`, `height_ft`, `gross_sf` (the building's face),
`wall_gross_sf`, `wall_net_sf`, `rest_gross_sf`, `rest_net_sf`, `rest_openings_share` ("0.15"),
`measured_pct` (the wall's share of the building's face), `net_sf` (the quantity in SF) and
`corners_error_sf`. `expected_error_pct` is then the whole row's: the corners' part (0.15 of the
wall's gross error and all of its openings' error, added without cancelling) plus `error_pct`
of 0.85 of the building's face; null, and the row flagged `measure:ERROR_UNKNOWN`, when
`error_pct` is not given. The assumed share's own error is not in it. The formula reads, for
example, "1,511.31 SF net siding: 340.19 SF measured by the engineer on Photo front.jpg
uploaded to the study (undated): a wall 39.3701 ft long (typed by the engineer) x 10.50 ft
high, 4 openings (3 windows, 1 door) 73.14 SF out, trim 70.54 LF; plus the building's other
walls, 1,171.11 SF: 170.60 ft of wall x 10.50 ft (the lidar shell's walls (2020)) = 1,791.11
SF, less this wall's 413.33 SF, less 15 % openings (assumed as today's formula does: nobody
measured those walls' openings); expected error up to 6.77 % (the building's walls at the
6.4 % measured for their source; the assumed openings share and the wall's length not
counted)". A body without
`building` is one wall, measured and recorded exactly as before. Walls on other photos are
added with `other_walls` (below).

**A wall photo sized by its side** (`facade.side`, EVAL_REPORT 186). Instead of
`wall_length_ft` and `wall_height_ft` (refused with it), the side of the building's outline the
photo shows:

```json
"side": {"side": "west", "width_ft": 100.0, "height_ft": 10.41,
         "from": "the lidar shell's west side (the building's wall height), USGS 3DEP lidar (2018)",
         "gather_id": "<the gather>", "tied_by": "street side",
         "captured": {"start": "2018-01-01", "end": "2018-12-31", "precision": "year",
                      "how": "name", "note": "..."}}
```

`GET .../property/public` offers each side ready to send as `lidar.shell.sides[].ruler` (with
`GEO_FACADE`, where the gather is the one the study's exterior drafts use and its siding can be
drafted): the side's width (`width_m` in feet), its own wall height (the siding draft's wall
height, less the side's ground on a sloping lot, EVAL_REPORT 153), where they come from, the
gather, and when the lidar was flown (`captured`, as `lidar.dates` gives it; the survey's year
with `how` `name` for a gather made before `GEO_SOURCE_DATES`). The sender adds `tied_by`: how
the photo was tied to the side, `street side` (its group's front, left, right or rear turned by
the side facing the street, EVAL_REPORT 180), `compass word` (its group's name says the side) or
`engineer` (the engineer's own choice).

The wall is sized by the side's height; the photo then gives its length, which is checked
against the side's width. Within 10 % (`basis.geo.facade.SIDE_MATCH_PCT`) the wall is the whole
side and is sized again by both (the agreeing-side rule of EVAL_REPORT 152.3: 2.2 % siding
error against 2.9 % by the height alone). Further, the height alone stands, the row is flagged
`measure:SIDE_DISAGREES` (`BASIS-ASSETS-025`) and the formula says so: the photo shows part of
the side (a wing, a wall behind a porch), or the side's height is not this wall's (a two-storey
wall on a shell whose eave is a porch's). `facade_measured.side` keeps `side`, `tied_by`,
`photo_length_ft`, `width_ft`, `height_ft`, `gap_pct`, `whole_side` and `tolerance_pct`; with
`whole_side` true `ruler` is `both`, otherwise `height`.

**Checked by the route:** a side that names a `gather_id` must be that side of the shell the
study's exterior drafts use, with its width, height and `captured` to the cent
(`correction_target` for another gather or no shell, `correction_value` naming the shell's
value). A side tied by `street side` or `compass word` must be on a photo whose group (current
revision) ties to that side by that rule, with the street picture's camera giving the front
(`correction_value` naming the group and the side it ties to). Without `gather_id` the figures
are the engineer's own; `tied_by` `engineer` is the engineer's own choice of side; neither is
checked against anything.

**More walls: `facade.other_walls`** (EVAL_REPORT 186), with `building` and a `side` on the
first wall: up to 11 walls measured on other photos, each `{"wall", "openings", "side", "image":
{"source", "document_id", "captured_on"?}, "view": {"kind": "document", "id", "width",
"height"}}` and optionally its own `lens` (a wall in `other_walls` with `wall_length_ft` or
`wall_height_ft` instead of `side` is refused: every wall names its side). Each photo must be a
document of this study (`correction_target`). One wall a side: a side named twice is refused.
The quantity is then every measured wall's net face plus the building's face less every
measured wall's gross face, less 15 %; refused when the measured walls' lengths together reach
`walls_ft` or their gross faces the building's face. `facade_measured.other_walls` lists each
wall's measurement (with its `document_id`), `building.walls_measured` their count, and
`corners_error_sf` adds every wall's corners error. The formula names each wall, its photo, its
side and its openings. The window and door counts stay in the record and the correction's
`reason`; nothing writes them to the window and door rows (the engineer types them, open).

**A photo without its lens: `facade.no_lens`** (EVAL_REPORT 187), accepted while
`GEO_FACADE_NO_LENS` is on (`facade_no_lens` above); otherwise a 422 `correction_value` "sizing a
wall photo without its lens is turned off on this deployment", for the first wall, any wall in
`other_walls` and an `original` alike. The one value is `"v1"`; it does not go with `lens` (a
photo with its lens is sized by it). Without a lens, a known height alone cannot size a level,
square-on photo (its verticals are parallel: no vanishing point gives the focal length,
`BASIS-GEO-024`). With `no_lens`:

* **Four corners of a known rectangle.** Both dimensions known (`wall_length_ft` and
  `wall_height_ft` typed, or a `side` the photo shows whole: its photo length within 10 % of the
  side's width) size the wall and its openings with no camera at all.
* **Near square-on.** One dimension known (a side's height, a part of a side, or one typed
  value): the other comes from the wall's shape as if photographed square-on, and the server
  works out how far that could be off for any lens up to 50 mm (35 mm equivalent, uncropped).
  Within 5 % it is measured and the bound is added to every expected error; past 5 % it is
  refused, `BASIS-GEO-039` ("the photo is too far from square-on to size without its lens").
  A side's width check and `SIDE_DISAGREES` work as above.

`facade_measured.no_lens` (and each other wall's) keeps `method`, `sized` (`four corners` or
`near square-on`), `bound_pct`, `max_focal_35mm` and `tolerance_pct` (near square-on only), and
`sized_by` naming the dimensions used and where they came from (the side's source and lidar
date, or "typed by the engineer"). `focal_from` is `no lens, near square-on` for the second
kind. The formula adds ", no lens: sized by the four corners of the known rectangle" or ", no
lens: sized near square-on, within 0.49 % for any lens up to 50 mm (counted in the expected
error)". A body without `no_lens` is measured and stored exactly as before.

The photo's lens: `GET /v1/studies/{id}` lists each document with `camera` (`focal_length_mm`,
`focal_length_35mm`, `model`), read from a photo's EXIF when its upload is confirmed
(`basis.vision.camera`, migration 0040); nothing else of the EXIF is kept, never the location.

### 4.2 A trace above the ground: `raised` (EVAL_REPORT 128.1 and 129.4)

A property capture's straight-down view is a perspective picture: its `pixel_size_m` is the
scale on the ground, and a horizontal thing `h` metres above the ground, seen from a camera `D`
metres above the ground, appears `D / (D - h)` times larger. A roof edge traced at its eave on
the ground scale reads long: on one house, +5.2 % from 80 m and +1.1 % from 640 m, and -0.2 %
and +0.5 % once multiplied by `(D - h) / D` with the lidar eave height (EVAL_REPORT 128.1).
`raised` says where the traced shapes lie, so the server measures them on their own plane.
Accepted while `MEASURE_RAISED_PLANE` is on (and `TRACED_MEASUREMENT`); otherwise a 422
`correction_value` "raised-plane measurements are turned off on this deployment"; an
`original` that carries `raised` counts too.

```json
{"entity_type": "asset", "entity_id": "<the gutters>", "after": {"measurement": {
   "unit": "LF",
   "space": "lonlat",
   "shapes": [{"kind": "line", "path": [[-88.90012, 43.80031], [-88.89961, 43.80031]]}],
   "image": {"source": "Property capture, close aerial", "pixel_size_m": 0.05},
   "view": {"kind": "capture", "id": "<the capture's view>", "width": 1280, "height": 1280},
   "raised": {"height_m": 4.09, "camera_m": 165.29}}}}
```

| Member | Meaning |
|---|---|
| `raised.height_m` | the traced shapes' height above the ground in metres, above 0 and at most 1,000 (the public gather's lidar eave, `eave_main_m`, else `eave_m`) |
| `raised.camera_m` | the camera's height above the ground in metres, above 0 and at most 100,000 and above `height_m` (the capture view's `range_m`: its distance to the point, the camera's height for a view looking straight down, `tilt_deg` 0; the server does not check the tilt) |

Exactly those two keys. Refused with it: a `space` other than `lonlat` (an image in pixels or a
facade), and a `view` that is missing or not of kind `capture` (a public orthophoto or an
uploaded image has no known camera height). The length factor is `(camera_m - height_m) /
camera_m`: lengths (a wall face's traced length too, before its typed height) are multiplied
by it and areas by its square. The expected error's edges and pixel are
multiplied by it too, so the percentage is unchanged; the height's own uncertainty is not
counted. The points are stored exactly as traced, so the shape redraws on the same picture.
The record adds `raised_factor` (the length factor to 6 places), and the formula reads, for
example, "131.32 LF traced by the engineer on Property capture, close aerial (undated), 1 line
of 2 points, on a plane 13.42 ft above the ground seen from 542.3 ft (lengths x 0.9753);
expected error up to 0.24 %" (134.65 LF on the ground scale). A body without `raised` is stored and read exactly as before.

## 5. Shapes against the app's sample API (`web/live/sample-api.js`, PROPOSED)

| Sample | API | Why |
|---|---|---|
| `room_create: true` | `room_create: false` | not built here (section 1) |
| `cost.override.unit_cost` a number | a string with the digits as entered (`"512.4"`) | every money value of the API is a decimal string |
| `cost.override` `{unit_cost, source, reason, by, by_name, at}` | the same plus `level`, `correction_id`, `revision` | additive: which override won, and the correction it came from |
| a price-only override clears the asset's review reasons | only the table's pricing reasons go | the classification and quantity reasons are not the price's to clear |
| `unit_cost` any number > 0 | at most two decimals | the price used is the price entered, to the cent |
| a reason error at `["body", "reason"]` | `["body", "not_counted", "reason"]` | the body is a union by `counted`, so the published schema says the reason is required |
| `counted: false` on a candidate excludes it | 409 `not-counted` | a candidate counts nothing |
| a PATCH needs no key | no key (the same) | a state, not an action |

## 6. What is not built

`room_create`; report narrative edits; "Reset to AI" showing a row's model values on later
revisions (`ai: {...}`); the inventory item showing a component's price before the assets are
built (its `provenance` names the correction); a price on a concealed row (by design).

## 7. Deployment (order matters)

Migration 0031 before either process. Deploy the **worker before the API** (or both at once
with `UNIT_COST_OVERRIDE=false` and `TRACED_MEASUREMENT=false` until the worker is up): a worker without this release
refuses an `asset` or `component` correction carrying `unit_cost` (or an `asset` correction
carrying `measurement`: section 4 needs no migration) as an unknown field, and
the workflow then starts the next revision without any of the rejection's corrections
(`corrections.refused`). No Temporal patch: the workflow's code and command sequence are
unchanged (the prices are read and written by the activities, whose results are recorded in
history); the recorded histories replay (`tests/lifecycle/test_versioning.py`).

## 7. A row's age and its removal by a renovation (EVAL_REPORT 102)

Two more fields of an `asset` correction at the assets review (a `reject` on
`POST /v1/studies/{id}/decisions`, or a gate draft, checked the same way). Neither is a
classification: a correction carrying only these fields leaves the asset to the classifier, as a
price-only one does. Design: docs/review_2026-10-15/RENOVATIONS.md sections 4.1, 4.4 and 4.6.

**The row's age** (the seller's renovation before the sale):

```json
{"entity_type": "asset", "entity_id": "<asset>", "after": {
   "effective_age": 2, "economic_life": 20, "age_source": "appraisal_update_status",
   "age_source_detail": "Kitchen: Fully Updated, 1-5 years (appraisal p.10)"},
 "reason": "The kitchen was redone before the sale; the photographs agree"}
```

* exactly one of `effective_age` (years, a JSON number from 0 to below 200, at most two decimals)
  and `year_installed` (a whole year, 1800-2200; the age is then the years to the acquisition's
  placed-in-service year);
* `economic_life`: years, above 0 and at most 200, above the age (the age-life ratio below 1);
* `age_source`: `engineer_inspection`, `appraisal_update_status`, `aerial_history`, `permit`,
  `invoice` or `taxpayer_statement`; `age_source_detail`: 1 to 300 characters;
* `{"effective_age": null}` alone clears it; the reason is required either way.

The row's physical depreciation becomes `age / life` (six places) instead of the appraiser's
rate; the result lists it in `component_ages` and the report in section 8 ("Components
depreciated on their own age"). A year installed after the placed-in-service year, or an age that
reaches the life, withholds the result (blocker `component_age`).

**The row's removal by a renovation** (the buyer's renovation after service):

```json
{"entity_type": "asset", "entity_id": "<asset>", "after": {
   "removed_by_project": "kitchen-2025", "disposition_date": "2025-03-03", "removed_share": 1},
 "reason": "Demolition photographs of 2025-03-03 and the contractor's scope"}
```

* `removed_by_project`: a project key of an `after_service` project of the study's renovations
  (docs/api/RENOVATIONS.md); `disposition_date`: an ISO date; `removed_share`: above 0 and at
  most 1 (default 1, the whole line);
* `{"removed_by_project": null}` alone clears it; the reason (what shows the removal: the
  Practice Unit's "Relying on capitalization does not substantiate that a disposition occurred")
  is required either way.

The line stays in the acquisition; the result's `renovations.dispositions` takes it out at its
date with its depreciation allowed or allowable (docs/api/STUDY_RESULT.md, "Renovations").

| Status | `errors[].type` | Where | When |
|---|---|---|---|
| 422 | `correction_value` | `after` | a bad age or removal value, a key the renovations do not list as an after-service project |
| 422 | `correction_reason` | `reason` | no reason |

The workflow's activities check the same (`BASIS-CORRECT-047` for an age, `BASIS-CORRECT-048`
for a removal). **Where they live:** on the new row's takeoff (`takeoffs.inputs["component_age"]`,
`["removal"]`, each `{..., reason, from_asset_id, revision}`), carried into every later revision
by `basis/activities/line_annotations.py`: from the latest earlier revision with assets, a
component row by its component's `carried_from` chain, a concealed row of the structure model by
its label (an age or a removal may be set on a concealed row, unlike a unit price).

Deployment: no migration for these fields; the worker before the API (an older worker refuses the
fields as unknown, and the workflow then starts the revision without the rejection's
corrections).

## 8. Removing a row at the assets review, corrections that stand, and reset (EVAL_REPORT 114)

The engineer's control at the assets gate, beside the price (section 3) and the measurement
(section 4). The rules are docs/api/REVIEW_RULES.md 7.2 and 7.5; in short:

| What | Correction | Notes |
|---|---|---|
| Leave a row out of the study | `component_remove`, `entity_id` the asset's `component_id`, `after` `{}`, `reason` required | accepted at `assets_review` as at `components_review`; never with an `asset` correction of the same row (422 `correction_duplicate`); a concealed row has no component and is not removable |
| A correction made once | any `asset` correction | stands in every later revision (`CORRECTIONS_STAND`, default on): the row's takeoff carries `inputs.asset_correction` `{from_asset_id, after}`; a new correction of the row adds to it, a new quantity replaces the old one |
| Back to Basis's values | `asset`, `after` exactly `{"reset": true}` | alone, and the JSON `true`; drops the standing correction; a no-op on a row that has none |

The app: the Assets page's panel of unpriced rows and the Correct dialog's Remove from the study
(`web/live/row-removal.js`); Reset to Basis AI in the Correct dialog on a row whose correction
stands (`web/live/live-review.js` `Live.standingCorrection`). The sample API follows all three.

## 9. Two rows that are one item, and a row that is its own (EVAL_REPORT 119)

One driveway seen in four photo groups was four rows. By default (`SITE_ITEMS=suggest`) Basis
flags the second and later rows of a site label as probably the same item and folds nothing;
the engineer merges and splits with two fields of an `asset` correction. Under `SITE_ITEMS=once`
Basis folds the paving, the walks and the fencing itself and flags every fold. The rules, with
what a folded row looks like on `GET /v1/studies/{id}/assets`, are docs/api/REVIEW_RULES.md
7.6; in short:

| What | Correction (`asset`) | Notes |
|---|---|---|
| This row is that row's item | `after` `{"same_item_as": "<asset id of the other row>"}` | any two rows of the photographs on one schedule, any labels, whatever `SITE_ITEMS` is; the row holds no quantity and no dollars and the report folds it into the other's line; a quantity or a unit price standing on it is set aside while the link stands; never with a quantity or a measurement in the same correction (422) |
| This row is its own item | `after` `{"own_item": true}` | Basis no longer folds or suggests it; it waits for its own measurement |
| Undo either | `{"same_item_as": null}`, `{"own_item": false}`, or `{"reset": true}` | the row is Basis's again |

Both stand in every later revision, as a row's age does, and a restore of an older revision
brings back that revision's. Either may ride with a class or a price in the same correction.
A row holding anything an engineer set is never folded or suggested by Basis; only the
engineer's own `same_item_as` writes such a row at 0. Refused with a 422 (`correction_value`,
or `correction_target` for a row that cannot be named, is removed in the same decision, is on
another schedule or closes a circle of links): the cases listed in REVIEW_RULES 7.6.

```json
{"entity_type": "asset", "entity_id": "<the Side row's asset id>",
 "after": {"same_item_as": "<the Front row's asset id>"},
 "reason": "The same driveway as the Front row; measured there"}
```

**Counted items (EVAL_REPORT 123, REVIEW_RULES 7.7).** The same two fields settle a counted,
priced row. A second air conditioner, panel or sign row in another outside photo group is
suggested as the same item and priced as it stands until the engineer sends `same_item_as`
(one unit seen twice) or `own_item: true` (two units). A window, an exterior door or a garage
door seen inside and outside is folded by Basis onto one row that carries the property's
count (`COUNTED_ITEMS`, default `once`). What an engineer sets differs by row:

| What | Correction (`asset`, or `component` for a material) | What happens |
|---|---|---|
| The property's count | `quantity`, `quantity_unit` `EA`, `quantity_source` on the row that carries the count | that row is priced at it; the photographs' two counts stay in `counted_once`; flagged `site:COUNT_BELOW_OTHER_SIDE` if the opening then counts fewer than the side that counts fewer shows |
| One room's count, price, class, age, removal or material | the field on that room's row | the row stands apart on its own line with its own count, exactly as typed (or the photographs' count), and its own price and class; the carrying row holds the rest of the property's count; both rows flagged `site:COUNT_ROW_APART` |
| Every window's price, class, age or material | the field on the row that carries the count | it is the line's: the carrying row keeps the count and every folded row |
| A quantity that is not a count | square feet, a traced shape, a fraction on any row | the row is priced as measured and is in neither count; it and the carrying row are flagged `site:COUNT_NOT_SUBTRACTED` |
| Count this group apart, not among the others | `{"own_item": true}` on a folded row | the row is priced on its own count beside the property's (a detached building's windows) and is not taken out of it |
| Back to Basis | `{"reset": true}` on a row apart | it folds again and the carrying row takes its count back |

