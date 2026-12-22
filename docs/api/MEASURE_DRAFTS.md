# AI-drafted measurements: what an asset carries, how the engineer verifies, what the report waits for

Step 6 of `docs/review_2026-10-15/AI_MEASUREMENT_PLAN.md` (EVAL_REPORT 110). Basis drafts the
quantities its measured methods beat today's formulas on, prices each at once as a **draft**,
flags it for review, and withholds the report while an unverified draft could move more dollars
than `MEASURE_DRAFT_VERIFY_USD` (the maintainer's pricing rule (a), plan section 8.3). Both
are on by default (the exterior drafts since EVAL_REPORT 162, for a study that asked for a gather;
the interior since 194); with them off every row is what it was (byte for byte, tested).

| Setting | Default | What it drafts | Measured in |
|---|---|---|---|
| `MEASURE_DRAFTS_EXTERIOR` | unset (since 2026-12-15, EVAL_REPORT 162; false until then). Unset: every study that asked for a public records gather, in any state, and no other, so a study nobody gathered for is priced as before. `true`: every study (one never gathered for says so on its rows). `false`: none | roof, siding and gutter rows from the building shell a gather stored (`GEO_SHELL`, docs/api/PUBLIC_GEO.md) around the **confirmed** pin | EVAL_REPORT 105 (wall face 32.5 % -> 6.4 % mean absolute error, gutter 49 % -> 6 %) |
| `MEASURE_DRAFTS_CUT_ROOF` | `refuse` (since 2026-12-15, EVAL_REPORT 132; `draft` is the behaviour before) | `refuse`: a shell whose roof comes within 1 m of the edge of the area read (`reaches_box_edge`) drafts no roof and no gutter row (its walls are never drafted); the rows keep today's formula with `draft_not_used` | EVAL_REPORT 131.2 (199 houses: 9 such shells, all 9 drafts wrong by the picture) |
| `MEASURE_DRAFTS_SIZE_CHECK` | `refuse` | `refuse`: the drafted roof's plan area is compared with the building footprint on record at the pin, which the gather stores beside the shell (`GEO_STRUCTURE`, docs/api/PUBLIC_GEO.md). Under half or over twice it, no roof, siding or gutter row is drafted from the shell and each keeps today's formula with the reason; inside the range each drafted row carries the comparison (`size_check`); with no footprint on record the drafts stand and say they were not checked. `off`: no comparison | EVAL_REPORT 133 (199 houses: drafts a reader called wrong 13 to 2, drafts read as following the roof 135 to 134) |
| `MEASURE_DRAFTS_SHAPE_CHECK` | `flag` (since 2026-12-18, EVAL_REPORT 194; `off` until then) | the drafted roof's outline against the building footprint on record at the pin in shape and place: the footprint is moved onto the roof by up to 4 m (it is drawn from imagery and sits off the building), and under 0.6 of the area the two cover together shared, the roof disagrees. `flag`: the roof, siding and gutter rows are drafted and priced as before and each carries `measure:DRAFT_SHAPE_DIFFERS` (`BASIS-MEASURE-013`); `refuse`: none is drafted and each waits for the engineer with the reason (`draft_not_used`, `BASIS-MEASURE-004`). Either way each drafted row says what was compared (`shape_check`), or that no footprint was on record. `off`: nothing compared, the rows as before | EVAL_REPORT 173 (170 drafted coverage roofs: 11 marked, 3 of the 7 read wrong on the pictures, 1 that fits, 7 unclear); with the squared outline, 10 of 171 marked, 2 of the 7, 2 that fit, 6 unclear (EVAL_REPORT 194) |
| `MEASURE_DRAFTS_OVERHEAD_CHECK` | `off` | the drafted roof's outline against the roof the gather's own straight-down picture shows at the pin. When on, the geo worker outlines the roof under the pin on the gather's current public view with the local building segmenter (no paid call; a view coarser than 0.16 m a pixel is not read) and stores it beside the shell (`lidar.overhead`, or its `code` `BASIS-GEO-033` and `why`). The picture's outline is moved onto the draft by up to 2 m (registration), and where more than 20 % of the drafted roof then lies where the picture shows no roof (a neighbour's strip, a lobe into a tree), the roof disagrees. `flag`: the roof, siding and gutter rows are drafted and priced as before and each carries `measure:DRAFT_OVERHEAD_DIFFERS` (`BASIS-MEASURE-014`); `refuse`: none is drafted and each waits with the reason (`draft_not_used`, `BASIS-MEASURE-004`). Each drafted row says what was compared (`overhead_check`), or why it was not checked. A gather made with it off has no outline, and its drafts say so when the check is turned on later. `off`: no outline made, nothing compared, the rows and the gather's record as before | EVAL_REPORT 175 (170 drafted coverage roofs: 42 compared, 128 not checked, mostly a 0.6 m picture; 1 of the 7 read wrong caught, 1 of 34 fitting roofs marked; Fairfax surveyed roofs: 2 of 5 lobes caught, 2 of 27 good marked) |
| `MEASURE_DRAFTS_OVERHEAD_SEGMENTER` | `mask2former` | what outlines the roof at the pin for `MEASURE_DRAFTS_OVERHEAD_CHECK`. `mask2former`: the local segmenter, as above. `sam3`: SAM 3 asked for "building" (a paid call of about $0.0004 a gather through the localizer, a `localization` row in the study's `llm_calls` with its cost and seconds, refused with the reason when `STUDY_BUDGET_USD` is spent); the instance at the pin, so a neighbour's touching roof is not taken in; the federal 0.6 m picture is read (up to 0.65 m a pixel); the record names `segmenter: "sam3"` and is judged at 30 % outside (the line chosen on the development houses). A failed call is no outline and its reason: the rows stand unchecked and say why. The gather's `lidar.settings` names the segmenter only when it is not the default | EVAL_REPORT 188 (an outline on 128 of 170 drafted coverage roofs against 45; 3 of 91 fitting drafts flagged at 30 %; the strip house h171 lies 26 % outside, so it is caught at 20 % or 25 %, not at 30 %) |
| `MEASURE_DRAFTS_STORIES_CHECK` | `off` | the wall height a siding row is drafted on against the storeys the appraisal prints (`improvements.stories`). The lidar reads a wall height as one storey under 5 m (16.4 ft) and two under 8 m (26.2 ft), the shell's own `stories_estimate`. `flag`: where that is fewer whole storeys than the appraisal's, the siding row is drafted and priced as before and carries the review reason `measure:DRAFT_UNDER_STORIES`; every drafted siding row carries the comparison (`stories_check`). A storey and a half counts as one; one storey is never marked; an appraisal without storeys is said and not marked (EVAL_REPORT 207) |
| `MEASURE_DRAFTS_INTERIOR` | true (since 2026-12-18, EVAL_REPORT 194; false until then) | floor, wall, trim, countertop and cabinet-run rows of each kitchen, bedroom, bathroom and living room with photos (one vision call a room) | EVAL_REPORT 107 (wall area 25 -> 12 %, countertop 313 -> 21 %, cabinet run 270 -> 29 %) |
| `MEASURE_INTERIOR_MODEL`, `_REASONING_EFFORT`, `_MAX_TOKENS` | `claude-sonnet-5-5`, `low`, 1200 | the room call's model (section 107's pick; prompt `measure_interior_reference/v1`) | EVAL_REPORT 107.7 |
| `MEASURE_DRAFT_VERIFY_USD` | 250 | the exposure above which an unverified draft holds the report | EVAL_REPORT 110.4 |

To turn it off, `MEASURE_DRAFTS_INTERIOR=false` must be set on the API (it starts the workflow and puts the flag on its
input, patch `measure-drafts-v1`) and on the worker (the activity honours its own setting).

## 1. On the asset: `GET .../assets` (`takeoff.inputs`)

A drafted row's takeoff carries:

| `takeoff.inputs.` | Meaning |
|---|---|
| `quantity_source` | `draft` (today's rows say `appraisal_derived` or name the room area's source) |
| `drawn_by` | `model:lidar-shell@v1` (exterior) or `model:<model>@measure_interior_reference-v1` (interior). Operators' to see: the formula and every customer-facing sentence say "drafted by Basis" |
| `draft` | the draft's record (below) |
| `measurement` | **exterior only**: the shape as a measurement record (docs/api/OVERRIDES.md section 4, the same record an engineer's trace makes): the walls as one closed line with `height_ft` the main eave (siding), the roof's outline as an area (roof), the eave edges as lines (gutter), in `lonlat`, `drawn_by` as above, `verified: false`, `image.source` naming the lidar project and the gather, `image.pixel_size_m` 0.5 (the lidar grid; no capture date, so `measure:IMAGE_UNDATED`). The measure tool draws it dashed with its edges and a Verified box (EVAL_REPORT 104) |
| `draft_factor`, `shape_quantity` | the factor applied to the shape (siding 0.85: the 15 % openings share; roof: the lidar planes' slope factor, `roof_area / roof_plan`), and the shape's own quantity. The row's quantity is the shape's times the factor |
| `replaced_formula`, `replaced_quantity` / `replaced_missing_input` | what today's formulas wrote (or the missing input that held the row: an interior countertop's `cabinet_run`) |
| `draft_expected_error_pct` | the method's measured mean absolute error for that quantity |
| `draft_not_used` (+ `draft_not_used_code`) | on a roof, siding or gutter row with `MEASURE_DRAFTS_EXTERIOR` on and no draft: why, and the code of the cause (the table under this one). The causes: no pin, the pin not confirmed or moved since the gather, no gather or none that succeeded, no lidar at the address, a lidar read that failed, lidar read with no shell beside it, a shell that could not be read, a part the shell refused, a shell stored before the outline was kept, with `MEASURE_DRAFTS_CUT_ROOF=refuse` a roof at the edge of the area read, with `MEASURE_DRAFTS_SIZE_CHECK=refuse` a roof under half or over twice the footprint on record, or on a siding row with `MEASURE_DRAFTS_WALL_HEIGHT=reread` a wall height that did not hold when the points were read again) |
| `kept_to_footprint` | on a roof, siding or gutter row drafted from a shell whose roof was kept to the footprint on record (`GEO_SHELL_KEEP`, docs/api/PUBLIC_GEO.md, EVAL_REPORT 154): what was done, in words ("the roof the lidar first gave was 2.34 times the building footprint on record at the pin (374.0 m2 against 160.0 m2, USA Structures), so it was read again from the points within 2 m of that footprint: a neighbouring roof or a tree joined to it is left out, and so is any part of this building the footprint does not show"). Absent on every other row |
| `kept_left_out` | on a roof, siding or gutter row drafted from a kept shell whose gather marked what the second read left out as a possible part of this building (`GEO_SHELL_KEEP_LEFT_OUT=flag` at the gather, docs/api/PUBLIC_GEO.md, EVAL_REPORT 202): how much, in words ("the second read left out about 41.3 m2 of roof (81 of 441 roof points, 18 %) that lies on roof planes: it may be a part of this building the footprint on record does not show (a porch roof, a lean-to, an attached garage, an addition) rather than a neighbour's roof or a tree; this row was drafted without it and is not changed"). The row also carries the review reason `measure:DRAFT_KEPT_LEFT_OUT`. The quantity is the one drafted without the mark |
| `upper_roof` | on a siding row drafted from a shell whose gather marked a roof that starts a storey above the wall height (`GEO_SHELL_UPPER_ROOF=flag` at the gather, docs/api/PUBLIC_GEO.md, EVAL_REPORT 206): how much of the roof and how high, in words ("about 28 % of the roof starts about 19.9 ft above the ground, a storey or more above the 10.0 ft wall height read at the roof's outer edge: a part of this building may be taller than the wall height this row uses (a two-storey block behind a porch roof or between lower wings); check the wall height against a photo of the house; this row was drafted on the lower height and is not changed"). The row also carries the review reason `measure:DRAFT_UPPER_ROOF`. The quantity is the one drafted without the mark, and the roof and gutter rows carry neither |
| `rough_roof` | on a roof, siding or gutter row drafted from a shell the gather found only on its second read (`GEO_SHELL_ROUGH_ROOFS=retry` at the gather, docs/api/PUBLIC_GEO.md, EVAL_REPORT 209): how the roof was found, in words ("the lidar's usual read found no building at the pin: this survey's roof points are rougher than its flatness limit allows (0.1 m off a flat roof surface), so the roof was read again with the limit at 0.15 m. A rougher roof is harder to tell from a tree: check the outline on the picture"). No review reason of its own: the row is the unverified draft it would be, and the size and shape checks apply as to any drafted roof. Absent on every other row. |
| `stories_check` | on a drafted siding row with `MEASURE_DRAFTS_STORIES_CHECK=flag` (EVAL_REPORT 207): the wall height the row uses against the appraisal's storeys, in words. Agreeing: "the wall height read is 20.3 ft, which reads as 2 storeys; the appraisal gives 2 storeys". Under: "the appraisal gives 2 storeys, and the wall height read is 10.0 ft, which reads as 1 storey (2 storeys read from 16.4 ft): the lidar may have read the edge of a porch roof or a lower wing and not the main walls; check the wall height against a photo of the house; this row was drafted on the height read and is not changed", with the review reason `measure:DRAFT_UNDER_STORIES`. Nothing to compare: "not checked: the appraisal gives no number of storeys". The quantity is the one drafted without the check, and the roof and gutter rows carry neither |
| `MEASURE_DRAFTS_CUT_ROOF`, `MEASURE_DRAFTS_SIZE_CHECK`, `MEASURE_DRAFTS_WALL_HEIGHT` | on every roof, siding or gutter row a stored shell was read for, drafted or refused, whatever the values (EVAL_REPORT 161): the three draft settings in force when the row was written, by setting name (`"MEASURE_DRAFTS_CUT_ROOF": "refuse"`). A drafted row's `draft` record carries the same three as `draft.settings`, which stays when the engineer verifies or replaces the draft. Before, a row said what a rule found only while the rule was on, so a row drafted with a rule off read like one the rule let through. Absent where no shell was read (no pin, no gather, no lidar): no rule ran |
| `size_check` | on a drafted roof, siding or gutter row with `MEASURE_DRAFTS_SIZE_CHECK=refuse`: the comparison in words ("the drafted roof is 1.10 times the building footprint on record at the pin (187.2 m2 against 170.0 m2, USA Structures)"), or "not checked: no building footprint on record at the pin" |
| `shape_check` | on a drafted roof, siding or gutter row with `MEASURE_DRAFTS_SHAPE_CHECK` `flag` or `refuse`: the comparison in words ("the drafted roof agrees in shape and place with the building footprint on record at the pin (USA Structures): they share 0.74 of the area they cover together (0.82 with the footprint moved 1.5 m onto the roof), their centres are 1.2 m apart"), what failed where they disagree, or "not checked: no building footprint outline on record at the pin". `MEASURE_DRAFTS_SHAPE_CHECK` itself is on the row and on `draft.settings` only while the check is on |
| `overhead_check` | on a drafted roof, siding or gutter row with `MEASURE_DRAFTS_OVERHEAD_CHECK` `flag` or `refuse`: the comparison in words ("the drafted roof agrees with the roof the overhead picture shows at the pin (current-ma-2025): 4% of it lies where the picture shows no roof, and they share 0.86 of the area they cover together with the picture's outline moved 0.7 m"), what failed where they disagree, or why it was not checked ("not checked: the picture is 0.60 m a pixel, coarser than 0.16 m: too coarse to outline a roof's edge", or "not checked: no roof outline from the overhead picture was stored"). `MEASURE_DRAFTS_OVERHEAD_CHECK` itself is on the row and on `draft.settings` only while the check is on |
| `source_dates` | on a drafted roof, siding or gutter row whose gather stored the dates (`GEO_SOURCE_DATES`, EVAL_REPORT 178): when each source the draft stands on was captured and how that is known, in one line, with a warning where they fall in different years ("lidar survey 2018-04-09 (data); footprint on record 2023-07-02 (published). Captured 5 years apart (...): a building changed between them would make them disagree"). The `draft` record carries the same as `draft.source_dates` (each date as docs/api/PUBLIC_GEO.md describes it) and `draft.source_dates_text`, which stay when the engineer verifies or replaces the draft. Absent on a row from a gather made without them. The quantity is unchanged |
| `wall_height` | on a drafted siding row with `MEASURE_DRAFTS_WALL_HEIGHT=reread` (the default; EVAL_REPORT 135): the wall height the row is drafted on, in words ("read 9 times, each leaving out 1 % of the points: 9 within 10 % of their median 3.02 m (2.98 to 3.05 m); one read of all the points: 3.01 m"), or "one read: the shell was stored without re-reads" for a gather made before `GEO_SHELL_HEIGHT_READS`. The siding is drafted on the median; where fewer than 85 % of the re-reads are within 10 % of it the row is not drafted and `draft_not_used` carries the same sentence. The roof and gutter rows do not use the height |

**Why a row was not drafted** (`draft_not_used`, `draft_not_used_code`; EVAL_REPORT 161,
`basis.activities.draft_inputs.exterior_choice`). The drafts stand on the newest succeeded
gather that asked for the lidar, taken at the pin's point: the gather the Property page shows.
A gather that did not ask (`GEO_LIDAR` off) or failed as a whole says nothing about the lidar
and is passed over. Until section 161 any gather without a shell was passed over, so a study
whose newest gather found no lidar was drafted from an older gather's shell, and the first
three sentences below all read "no public records gather stored a building shell (GEO_SHELL)".

| `draft_not_used` | `draft_not_used_code` |
|---|---|
| the study has no pin on the building | `BASIS-MEASURE-004` |
| the pin is not confirmed (nothing is measured before it) | `BASIS-MEASURE-004` |
| no public records gather has been made for this study | `BASIS-MEASURE-004` |
| no public records gather has finished yet | `BASIS-MEASURE-004` |
| no public records gather has succeeded: the newest failed (`<code>`) | the gather's code (`BASIS-GEO-004`, `-015`) |
| no public records gather asked for the lidar (GEO_LIDAR) | `BASIS-MEASURE-004` |
| the newest public records gather found no lidar at this address (BASIS-GEO-010) | `BASIS-GEO-010` |
| the lidar could not be read at the newest public records gather (`<code>`) | the failure's code (`BASIS-GEO-005`, `-006`, `-011`, ...) |
| the newest public records gather read the lidar but stored no building shell (GEO_SHELL is off) | `BASIS-MEASURE-004` |
| the shell could not be read (`<code>`) | the shell's code (`BASIS-GEO-011`) |
| the newest shell was gathered around an earlier pin; the newest lidar read was gathered around an earlier pin | `BASIS-MEASURE-004` |
| a part the stored shell refused, or a draft rule refused (the cut roof, the size check, the wall height re-reads), in its own words | `BASIS-MEASURE-004` |

The code is the cause's own where the catalogue has one for it; every other cause keeps
`BASIS-MEASURE-004`, the general "not drafted" code, as before. The sentence is for the
engineer; count by the code, or across studies with `GET /v1/ops/measure-sources`
(docs/api/MEASURE_SOURCES.md).

`takeoff.inputs.draft`:

```json
{"drawn_by": "model:claude-sonnet-5-5@measure_interior_reference-v1",
 "verified": false,
 "quantity": "42.00", "unit": "SF",
 "expected_error_pct": "20.8", "error_source": "EVAL_REPORT 107.4: countertop, 3 kitchens",
 "source": "3 photos of the room",
 "replaces": {"missing_input": "cabinet_run"},
 "photos": ["<document id>", "..."],
 "answer": {"floor_area_sf": "235.0", "countertop_sf": "42.0", "...": "..."},
 "notes": "...", "confidence": "low", "room_fully_seen": false,
 "exposure_usd": "229.67", "verify_above_usd": "250", "blocks": false}
```

`replaces` is today's `{formula, quantity}` or `{missing_input}`; an exterior record adds
`factor`, `factor_reason` and `settings` (the three draft settings in force, by setting name). `error_source` names the evaluation that measured the expected
error, for operators and the audit trail. The takeoff's `formula` and `assumptions`, which reach
the evidence export, say only the sample ("expected error about 20.8 % (measured on 3 kitchens)"),
never an internal report. `exposure_usd` is the expected error times the row's priced total
(`null` when the cost table cannot price the row: it moves no dollars, and its own `unpriced`
blocker holds the report); `blocks` is true while it is pending and above `verify_above_usd`
(the threshold when it was priced: a new threshold applies at the next pricing).

The row's review reasons carry `measure:DRAFT_UNVERIFIED` (`BASIS-MEASURE-001`) while the draft is
pending, so it needs review whatever its exposure.

## 2. In the result: `GET .../result`

While any row's draft `blocks`, `blockers` has one entry:

```json
{"code": "measure:draft_unverified",
 "message": "3 measurements drafted by Basis are not verified and could each move more than $250.00 (its expected error times its price)",
 "assets": 3,
 "fix": "verify or edit this measurement in the measure tool"}
```

and, as for every blocker, the allocation is withheld, so no report is rendered or signed
(docs/api/STUDY_RESULT.md). It is not recorded for the operators (`client_errors`): verifying is
the engineer's ordinary review step, not a missing input.

## 3. Verifying, editing, replacing: the existing `asset` correction at the assets review

| The engineer sends | The row becomes | `takeoff.inputs.draft` |
|---|---|---|
| the stored `measurement` back with `verified: true` (an untouched draft; the measure tool's "Verified") | the same quantity (shape x factor), `quantity_source: engineer` | `verified: true`; no `blocks` |
| an edit: `measurement` with `drawn_by: engineer` and the draft as its `original` | the edited shape x the draft's factor (the engineer checked the outline; the slope and the openings stay the draft's) | `replaced_by: engineer`, `engineer_quantity`; the draft's own numbers unchanged; the measurement keeps the draft as `original` |
| a typed `quantity`, `quantity_unit`, `quantity_source` | the typed quantity | `replaced_by: engineer`; an exterior draft's shape kept as `draft.measurement` |
| the stored measurement back with `verified: false` | still the draft | unchanged (still pending) |

A row with a quantity correction is now processed first among the rows of its kind, so a quantity
measured once per property or room lands on the corrected row (EVAL_REPORT 110.6: the rows' order
is by id, new each revision; before, the corrected row could come second, get 0, and the other row
price the draft again). This ordering applies with either draft setting on; with both off the order
is today's (which can double count a corrected multi-row quantity: reported in EVAL_REPORT 110.6).

An interior draft has no shape (the model answers numbers): it is verified by a typed quantity or
by the engineer's own trace on the room's photo.

The factor applied to an engineer's measurement is the factor of the draft planned for that row in
the new revision. When none is planned (the setting turned off since, or the shell no longer drafts
that part), the measurement is taken as it is, as for any trace (docs/api/OVERRIDES.md section 4):
a verified roof outline then prices its plan area, not its surface. A fresh trace with no draft as
its `original` is likewise taken as it is.

## 4. The room measurements step (`measure_rooms`, patch `measure-drafts-v1`)

Runs once per execution, before its first `process_assets`, on the rooms of a measured type with
photos; each room one call (one more on an unusable answer), every call in `llm_calls` about its
room, the study's budget checked for the worst case first (`BASIS-MEASURE-005`). A refused or
failed room (`BASIS-MEASURE-002`) keeps today's rows; a failed step (`BASIS-MEASURE-003`) flags the
assets review and every room keeps today's rows. Later revisions (an assets rejection, a reprice)
use the same drafts, followed along `rooms.carried_from`, while the room has exactly the photos
measured and its type; a reopened execution measures again on its first assets run.

## 5. What the app shows and lacks

See `web/FRONTEND_BACKLOG.md` (section 23).

## Part two. Draft it: `POST /v1/studies/{id}/property/site-drafts`

The measure tool's "Draft it" (EVAL_REPORT 111; `docs/review_2026-10-15/AI_MEASUREMENT_PLAN.md`
step 6). The engineer drags a box over a driveway, patio, deck, pool, walk or parking area on a
top-down view of the property and asks Basis to draft its outline. The route runs SAM 3 on the
whole view with the box alone, no phrase (`basis.vision.site_items`, the setup EVAL_REPORT 106.3
measured best: a median area error of 13.6 % on the county's 3-inch ortho, driveways 11.8 %), and
answers with the draft as a measurement record, or a coded refusal in plain words. Nothing is stored
on the study but the paid call and an event: the draft becomes the study's only when the engineer
sends it as an `asset` correction (docs/api/OVERRIDES.md section 4), as it is or edited, verified
or not. Off by default (`SITE_DRAFTS=off`); `GET /v1/capabilities` says `site_drafts` (true only
with `TRACED_MEASUREMENT` on too).

### 6. The request

Engineers (a viewer is 403, a stranger 404), with an `Idempotency-Key` (every `POST`):

```json
{"asset_id": "<an asset of the study's current revision>",
 "view": {"kind": "capture", "id": "<a view of GET .../property>"},
 "box": {"x1": 98.5, "y1": 375.1, "x2": 336.9, "y2": 477.3},
 "family": "driveway",
 "unit": "SF"}
```

| Member | Meaning |
|---|---|
| `asset_id` | The asset the draft is for (the paid call is recorded against it). |
| `view` | `kind` `capture` (a view of `GET .../property`: the close aerial or a dated one) or `public` (a view of `GET .../property/public`), and its `id`. |
| `box` | The box in the view's own pixels (x right, y down), 0 to 100,000, at least 4 pixels a side, left to right and top to bottom, inside the view's frame (422 otherwise). It is sent to SAM 3 as it is, normalized to the view. |
| `family` | `driveway`, `parking`, `walk`, `patio`, `pool_deck`, `pool`, `deck` or `fence`. A fence is answered with the refusal `BASIS-SITE-008` and no call (EVAL_REPORT 106.6). |
| `unit` | `SF` (default) or `SY`: the unit of the asset the draft is for; the same outline is measured in it. |

### 7. The answer

200, one of:

```json
{"status": "drafted", "family": "driveway", "unit": "SF", "quantity": "1002.39",
 "expected_error_pct": "33",
 "measurement": {"unit": "SF", "space": "lonlat", "shapes": [{"kind": "area", "ring": [[...]]}],
                 "image": {"source": "...", "pixel_size_m": 0.0762, "captured_on": "2025-06-02"},
                 "drawn_by": "model:sam3@site-v1", "verified": false,
                 "view": {"kind": "public", "width": 977, "height": 977, "id": "...", "label": "..."},
                 "quantity": "1002.39", "area_sf": "1002.39", "method": "local_tangent_plane_wgs84",
                 "expected_error_pct": "3.12", "shape_count": 1, "corner_count": 9, "cutout_count": 0},
 "refusal": null}
```

```json
{"status": "refused", "family": "patio", "unit": "SF", "quantity": null,
 "expected_error_pct": null, "measurement": null,
 "refusal": {"code": "BASIS-SITE-003",
             "message": "Basis found nothing to outline in the box. Draw the box closer around the item, or trace it by hand."}}
```

* `measurement` is the record `basis.domain.traced.measure` makes of the draft (the body plus what
  it computes); the tool takes its body (the computed keys removed) as the trace's base, so an
  untouched draft is sent as it is and an edit keeps it as `original`.
* `expected_error_pct` (top level) is the larger of the outline's one-pixel bound and the method's
  measured 90th percentile for the family (driveway 33, patio 46, deck 28, pool 53; the largest for
  a family not measured): a starting outline, not a measurement. The record's own
  `expected_error_pct` is `traced`'s one-pixel bound, what the server stores once it is sent.
* A public view carries a year only, so its draft is undated (`measure:IMAGE_UNDATED` once sent).
* `refusal.message` never names a provider (AGENTS.md).

| Refusal | When | Call made |
|---|---|---|
| `BASIS-SITE-001` | the view is not a straight-down one (an oblique or street view, no pixel size) | no |
| `BASIS-SITE-002` | its pixel is coarser than `SITE_DRAFT_MAX_PIXEL_M` (0.16 m) | no |
| `BASIS-SITE-003` | SAM 3 found nothing overlapping the box (box IoU 0.5) | yes |
| `BASIS-SITE-004` | the outline runs off the picture's edge | yes |
| `BASIS-SITE-005` | the outline covers less than 3 m² | yes |
| `BASIS-SITE-006` | the outline is not a measurable shape | yes |
| `BASIS-SITE-007` | the call failed, or did not answer within `SITE_DRAFT_TIMEOUT_S` (30 s) | yes (recorded as an error) |
| `BASIS-SITE-008` | a fence | no |

### 8. Refused before any call (nothing spent)

| Answer | When |
|---|---|
| 409 `site-drafts-off` (`BASIS-MEASURE-006`) | `SITE_DRAFTS` or `TRACED_MEASUREMENT` is off (after the access check: a stranger still gets 404). |
| 404 (`BASIS-MEASURE-007`) | The view is not a view of this study (or its image was purged). |
| 404 (`BASIS-MEASURE-008`) | The asset is not an asset of the study's current revision. |
| 409 `gate-not-open` (`BASIS-MEASURE-009`) | The study is not waiting at the assets review: a draft goes with its corrections. |
| 409 `budget-exhausted` (`BASIS-MEASURE-010`) | `STUDY_BUDGET_USD` less the study's recorded spend is under `SITE_DRAFT_RESERVE_USD` (0.05). |
| 503 (`BASIS-MEASURE-011`), `Retry-After` | No segmentation model is configured (`LOCALIZER_URL` or `REPLICATE_API_TOKEN`). |
| 429 (`BASIS-MEASURE-012`), `Retry-After` | More than `SITE_DRAFTS_PER_MIN` (6) drafts by one person in a minute, besides the mutation limit. |

### 9. What is recorded

* The SAM 3 call in `llm_calls` (`kind` `localization`, `activity` `site_draft`, `entity_type`
  `asset` and the asset, the study's stage and revision, no run), so `GET .../spend` and the
  study's budget count it; a failed or timed-out call is recorded with `status` `error`.
* A `measurement.drafted` event on the timeline (actor the engineer; `entity_id` the asset; `code`
  the refusal's, if any; `detail` the status, family, view, `drawn_by`, quantity, unit and cost).
* The same `Idempotency-Key` answers again from the stored response without a second call.

Transactions: the checks read in one short transaction; the view's image is read and the call made
with no connection held (EVAL_REPORT 32); the ledger row and the event are written after it. CPU
work (decoding the view, tracing the mask's outline) runs on threads.

### 10. Not built

The draft is not stored until sent (a reload before sending loses it, as an unsent trace is kept
only by the assets review's draft); a vision model proposing the boxes (M2v) is not offered (EVAL
106.5: the two models measured put their boxes too far off); the draft's method error (the 90th
percentile) is not stored with the measurement once sent, only `traced`'s one-pixel bound.

## Part three. Where there is no lidar: the aerial 3D surface (`MEASURE_DRAFTS_EARTH`, off)

About 2 % of US addresses have no lidar after the extra sources (EVAL_REPORT 130, 155, 163),
and since section 169 their roof, siding and gutter rows wait for the engineer. EVAL_REPORT 176
drafts them from the heights of the aerial 3D surface instead. The property capture reads those
heights (`CAPTURE_EARTH_SURFACE`, docs/api/PROPERTY_CAPTURE.md section 6), and they are read
into a building by `basis.geo.earth_surface.derive`. Both settings are off. With either off,
every row is what it was, byte for byte (tested).

| Setting | Default | What it does |
|---|---|---|
| `CAPTURE_EARTH_SURFACE` | `false` | The capture's `surface` step: the camera straight down at 120 m, and the pointer over a 51 x 51 grid 0.6 m apart (30 m across), centred on the building footprint on record when it lies within 15 m of the pin, else on the pin, and grown by 3 m bands on any side the building runs to, up to 21 m from the centre. Each point's height is read from the viewer's status bar, about 6.5 minutes a house. The record is stored on the capture (`property_captures.surface`, migration 0047). |
| `MEASURE_DRAFTS_EARTH` | `off` | `no_lidar`: a study whose newest gather found no lidar at the address (`BASIS-GEO-010`) has its roof, siding and gutter rows drafted from the newest succeeded capture's surface. `no_shell`: the same, and also where the lidar was read but no shell was stored. `off`: nothing. A lidar shell always wins. |

**What a drafted row carries.** The same fields as a lidar draft (section 1), with these
differences:
* `measure_source` is `earth_draft`.
* `drawn_by` is `model:earth-surface@v1`.
* `capture_id` names the capture, in place of the gather.
* The source in words reads "aerial 3D surface (<date>), property capture <id>".
* `image.pixel_size_m` is 0.6, the grid's spacing.
* `draft_expected_error_pct` is section 176's measured error.
* `MEASURE_DRAFTS_EARTH` is on the row and on `draft.settings`.
* `source_dates` (on `draft`, each date's record) and `source_dates` in `inputs` (one line), as on a
  lidar row (EVAL_REPORT 178): the Google Earth imagery date the capture's aerial views show
  (the surface is Google's mesh of that imagery; unknown where no view showed one) and the
  footprint on record's picture date where the gather stored it.
* `kept_to_footprint`, where the raised surface ran to the grid's edge or held over 1.5 times
  the footprint on record (a tree crown or a neighbour's roof joined on) and was kept to that
  footprint by the lidar's rule (EVAL_REPORT 154: the footprint moved onto it up to 4 m, the
  raised cells within 2 m of it): "the roof the aerial 3D surface first gave was 1.62 times the
  building footprint on record at the pin ...".

The size and shape checks compare against the footprint on record, as they do for a lidar
draft. The row is flagged `measure:DRAFT_UNVERIFIED` and is verified, edited or replaced like
any other draft (section 3). The operators' count in `GET /v1/ops/measure-sources` adds
`from_earth_draft`. No customer-facing sentence names a provider.

**What is drafted, and only from what was read.**
* The roof: the outline of the raised surface at the eave, times the fitted roof's slope factor.
* The siding: the walls 18 in inside that outline, times the fitted eave height, less the 15 %
  openings share.
* The gutters: the outline's edges that the fitted roof slopes down to.

The fitted roof is one of three primitives, flat, gable (ridge either way) or hip, chosen by BIC
on the heights. A roof no single primitive fits is cut into two or three rectangular wings
(an L or a T), and each wing is fitted on its own (section 176.5). The lawn is never drafted.

**Why a row was not drafted.** With the setting on, a row the surface does not draft gets two
reasons. `draft_not_used` is the lidar's sentence (Part one) followed by the surface's, and
`draft_not_used_code` stays the lidar cause's code (`BASIS-GEO-010` where no lidar was found).
The surface's code is written in its sentence, so it can be counted from there:

| The surface's sentence | Its code |
|---|---|
| no property pictures have been taken | none |
| the pin is not confirmed on the building | none |
| the aerial 3D surface could not be read | `BASIS-AERIAL-001` |
| the newest property pictures did not read the aerial 3D surface | `BASIS-AERIAL-005` |
| the aerial 3D surface was read around an earlier pin | none |
| nothing stands 2 m above the ground near the pin, or the ground round the building falls over one in three | `BASIS-AERIAL-002` |
| the raised surface under the pin runs to the edge of the area read, after the grid was grown and the building kept to any footprint on record | `BASIS-AERIAL-003` |
| a part the surface did not read: no simple roof or set of wings fits it, a flat roof's gutters | `BASIS-AERIAL-004` |

**Not built.** The engineer's page does not yet say that a draft came from the aerial surface,
or that its expected error is larger (web/FRONTEND_BACKLOG.md section 22). No house has been
captured end to end by the product's runner against the live viewer. Section 176's houses were
read by a probe that mirrors the runner step for step (EVAL_REPORT 176.6).
