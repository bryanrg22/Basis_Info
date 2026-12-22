# Review rules: what is flagged, what each gate approves, what going back redoes

This page is for two readers: an engineer at a firm who reviews studies in Basis, and a
developer who changes the code behind the review. It says, gate by gate, which items Basis
marks **needs review**, why, at what threshold, what the engineer checks and can change, what
approving does, and what is kept or done again when the engineer goes back.

Every statement was checked against the code on `main` at 3b4eed8 (2026-11-05); sections 3, 6.2 and 7.2 were brought up to date for the engineer overrides (#159, merged 2026-11-06). The "Where in
the code" column names the place a developer can read to confirm it (paths are under
`backEnd/basis/`). When the code changes, this page changes with it.

## 1. Words used on this page

| Word | Meaning |
|---|---|
| **Gate** | A point where the study stops and waits for the engineer. There are four, in this order: **appraisal**, **rooms**, **components**, **assets**. |
| **Flag** ("needs review") | A mark Basis puts on an item it is unsure of, with a **reason** (a short text such as `missing:improvements.gla_sqft`) and, for most reasons, an error **code** (`BASIS-CHECK-020`) listed in `docs/ERROR_CODES.md`. A flag points the engineer at the item. It never stops anything. |
| **Approve** | The engineer accepts the gate as it is. An approval cannot carry changes. |
| **Request corrections** | The engineer sends changes (the API calls them *corrections* and the decision *reject*). Basis starts a new **revision** with the changes applied and opens the same gate again. |
| **Revision** | A numbered copy of the study's results. Every request for corrections, reopen and restore makes a new one. Old revisions are never changed. |
| **Reopen** | Take a **completed** study back to a gate of your choice, on a new revision (`POST /v1/studies/{id}/reopen`). |
| **Restore** | Make an earlier revision the current one again, as a new revision (`POST /v1/studies/{id}/revisions/{n}/restore`). |
| **Blocker** | A missing input that the dollars would depend on. Unlike a flag, a blocker withholds the report until it is fixed. |
| **Convention** | A firm's earlier ruling on how to classify a component, learned from approved studies and reused on the next ones. |

## 2. The four rules that matter most

1. **Every gate opens on every study, flagged or not.** A flag only tells the engineer where
   to look first. (`StudyWorkflow._await_decision` waits at each gate unconditionally;
   `workflow/study_workflow.py`.)
2. **A flag never blocks approving, and never blocks signing.** The decision route and the
   workflow do not read any flag. What withholds the report is a **blocker** (section 7.3).
   (`api/routes/decisions.py`, `StudyWorkflow.validate_decide`; no `needs_review` check in
   either.)
3. **An approval carries no changes.** To change anything, request corrections. An approval
   with corrections is refused (422 `approval_with_corrections`;
   `StudyWorkflow.validate_decide`, `api/routes/decisions.py`).
4. **Going back never deletes anything.** A request for corrections, a reopen and a restore
   each add a revision. Earlier revisions, their reports and their signatures stay as they
   were (`activities/apply_corrections.py`, `activities/carry_revision.py`).

## 3. The gates at a glance

| Gate | The engineer checks | Changes the engineer can send | Approving moves the study to | Where in the code |
|---|---|---|---|---|
| Appraisal | The fields read from the appraisal, above all the nine critical ones (section 4.1) | Correct a field's value; add a field the reading missed | the rooms gate (it opens when the photos are done) | `workflow/contracts.py` `CORRECTION_TYPES`; `db/repositories/review.py` `DECISION_TRANSITIONS` |
| Rooms | How the photos are grouped into rooms: names, types, floors, which photo is in which room | Rename a room or change its type or floor; merge two rooms; move a photo to another room | building each room's inventory, then the components gate | same |
| Components | Each room's components and counts, and the photos Basis was unsure of | Correct a component (label, material, attachment, count); remove a wrong row; add a component to a room; send a photo to be analyzed again; mark a found object Not counted; set a unit price on a component | classifying, measuring and pricing the assets, then the assets gate | same |
| Assets | Each asset's class, recovery period, quantity and cost, and the study result | Correct an asset (category, bucket, recovery period, IRS section, measured quantity typed or traced, unit price), which stands in later revisions until changed or reset; remove a row from the study; reprice with the current inputs; set the building model | learning the firm's conventions, then the export (report and schedule) and `completed` | same |

A study started before the components gate existed (patch `components-gate-v1`) has one
rooms gate that takes both the grouping and the component changes
(`SINGLE_ROOMS_GATE_TYPES` in `workflow/contracts.py`). Every study started now has four
gates.

While a gate waits, Basis sends a reminder every **7 days** (setting
`review_reminder_days`) and marks the study **stalled** after **30 days** (setting
`review_deadline_days`). A late decision still works. (`StudyWorkflow._await_decision`;
`config.py`.)

## 4. Appraisal gate

### 4.1 When the appraisal is flagged

The appraisal is flagged as a whole (one flag on the extraction, with every reason listed)
when any of the following holds. The reasons appear in `review_reasons` and their codes in
`review_codes` on `GET /v1/studies/{id}/extraction`.

The **nine critical fields** are: property address, contract price, year built, total rooms,
bedrooms, bathrooms, gross living area (GLA), final market value, and the effective date of
the appraisal. When a UAD 3.6 report is read from its PDF, the total room count is not
required (that form does not print it; its XML does). (`extraction/field_mappings.py`, fields
marked `critical=True`, `CRITICAL_FIELDS`; `extraction/uad36_pdf.py` `NOT_CARRIED`.)

| Flag (reason) | When | Threshold and where it is set | Code | Where in the code |
|---|---|---|---|---|
| `missing:<field>` | A critical field is empty | none | BASIS-CHECK-020 | `extraction/confidence.py` `review_gate` |
| `low_confidence:<field>=<c><<t>` | A critical field's confidence is below the threshold | **0.90**, setting `extraction_review_threshold` (`EXTRACTION_REVIEW_THRESHOLD`). The threshold is stored on the extraction, so a later correction is judged by the same number | BASIS-CHECK-021 | `review_gate`; `config.py:308`; `activities/extract_fields.py` `_with_corrections` |
| `type:<field>` | A value does not read as its type (a number, a date) | none | BASIS-CHECK-023 | `extraction/validation.py` `validate_fields` |
| `range:<field>` | A number is outside its plausible range (table below), a percentage is outside 0 to 100, or a date is before 1900-01-01 or more than a year after today | code constants, no setting | BASIS-CHECK-024 | `validate_fields`, `_ranges`, `EARLIEST_DATE` |
| `rooms_vs_bed_bath:...` | Total rooms is less than bedrooms plus bathrooms | none | none (no catalogue code) | `validate_fields` |
| `value_vs_cost:...` | The final market value differs from the cost approach's value by more than **50 %** | code constant | none (no catalogue code) | `validate_fields` |
| `value_vs_contract:...` | The final market value differs from the contract price by more than **20 %** | code constant | BASIS-CHECK-026 | `validate_fields` |
| `basement_vs_gla:...` | The basement area is more than **1.5 times** the GLA | code constant | BASIS-CHECK-025 | `validate_fields` |
| `gla_vs_sketch:improvements.gla_sqft,sketch.living_area_sqft` | The living area on the appraisal's sketch differs from the GLA box by more than the tolerance. Only with `TAKEOFF_SKETCH=on` (default off) and a sketch whose area table was read | **1 %** of the GLA, setting `takeoff_sketch_gla_tolerance` (`TAKEOFF_SKETCH_GLA_TOLERANCE`); EVAL_REPORT 96.2. The tolerance is stored on the extraction (`raw.sketch.gla_tolerance`), so a later correction is judged by the same number | BASIS-CHECK-031 | `extraction/validation.py` `gla_vs_sketch`; `extraction/pipeline.py` `with_sketch`; `activities/extract_fields.py` `_with_corrections` |
| `sources_disagree:<field>` | Two readers of the PDF give different values for a critical field (older `pipeline` reading only) | none | BASIS-CHECK-027 | `extraction/sections.py` |
| `azure_di_rejected` | The document reader refused the PDF; only its text layer was read | none | BASIS-CHECK-028 | `extraction/pipeline.py` |
| `xml_pdf_mismatch:<field>` | A UAD 3.6 XML value is not printed next to its caption on the report PDF | none | BASIS-CHECK-029 | `extraction/mismo36.py` `locate_fields` |
| `no_report_pdf` | A UAD 3.6 XML arrived without its report PDF | none | BASIS-CHECK-030 | `activities/appraisal_sources.py` |

Any one reason flags the appraisal, whatever its severity: severity only tells the engineer
whether a value is unusable (error) or suspicious (warning). No appraisal uploaded at all is
also flagged, with no fields to show (`activities/extract_fields.py`).

Plausible ranges (`extraction/validation.py` `_ranges`; "year" is the current year):

| Field | Range | Field | Range |
|---|---|---|---|
| Year built | 1700 to year + 1 | Tax year | 1900 to year + 1 |
| GLA (sq ft) | 100 to 50,000 | Basement area (sq ft) | 0 to 50,000 |
| Total rooms | 1 to 200 | Bedrooms, bathrooms | 0 to 100 |
| Stories | 1 to 150 | Effective age (years) | 0 to 300 |
| Garage cars, fireplaces | 0 to 50 | Site area (sq ft) | 1 to 500,000,000 |
| Contract, offering, final and appraised value ($) | 1 to 100,000,000 | Days on market | 0 to 10,000 |
| Remaining economic life (years) | 0 to 200 | | |

### 4.2 Why a PDF appraisal is always flagged today

Each field carries a confidence that depends on who read it:

| Read by | Confidence | Where in the code |
|---|---|---|
| A UAD 3.6 XML file | 1.0 | `extraction/mismo36.py` `CONFIDENCE` |
| The document reader (Azure Document Intelligence) | the reader's own score | `extraction/azure_di.py` |
| The PDF's text layer or a table | 0.80 | `extraction/field_mappings.py` `REGEX_CONFIDENCE`, `TABLE_CONFIDENCE` |
| A language model, including the default `grounded` reading | at most 0.60 | `field_mappings.py` `LLM_CONFIDENCE_CAP`; `extraction/grounded.py` |
| The engineer (a correction or an added field) | 1.0 | `activities/extract_fields.py` `_with_corrections` |

The default reading of a PDF appraisal (`EXTRACTION_METHOD=grounded`) has a model read every
field, so every critical field it reads is at 0.60, below 0.90. **Every PDF appraisal is
therefore flagged, with a `low_confidence` reason for each critical field**. A field the
engineer corrects is at 1.0, so the flag clears only when every critical field has been
corrected in the same request for corrections (section 4.5 explains why the same one) and no
other reason holds. This is on purpose: a model's value is a suggestion the engineer confirms
(`tests/unit/extraction/test_grounded_extraction.py` asserts it). A UAD 3.6 XML appraisal is
flagged only for the other reasons in the table. The 0.90
threshold comes from the legacy code; no evaluation has tuned it (section 10).

### 4.3 What the engineer does

* **Correct a field** (`extraction_field`): a new text, number or date value. It is written
  as the engineer's value with confidence 1.
* **Settle a sketch that disagrees with the GLA** (`gla_vs_sketch`): the appraiser computes
  the GLA on the sketch, so one of the two figures is wrong. Correct the GLA field if the
  sketch is right, or the `sketch.living_area_sqft` field if the box is (both are ordinary
  `extraction_field` corrections). On the next revision the flag is judged again on the
  corrected fields and, once they agree, the takeoff uses the sketch's footprint and garage.
  Approving without correcting is allowed: the takeoff then ignores the sketch and says so
  on the roof, siding, gutter and landscaping rows (`takeoff_inputs.sketch_check`).
* **Add a field the reading missed** (`extraction_field_add`): the field, one value, the
  page it is printed on, the printed words as evidence, and a reason (required). A field the
  extraction already has is corrected instead (422 `correction_field_exists`).

(`activities/corrections.py` `EXTRACTION_FIELD_VALUES`; `extraction/added_fields.py`;
`api/routes/decisions.py`.)

### 4.4 What approving records and does

The decision (who, when) is stored, the engineer's unsent draft for the gate is discarded, and
the study moves to the rooms gate, which opens once the photo work running in the background
is done. The approved fields become the inputs of everything after: the rooms' floor areas,
the building's cost, the cost year and the location factor. (`db/repositories/review.py`;
`StudyWorkflow._lifecycle`; `activities/process_assets.py` module doc.)

### 4.5 Requesting corrections at the appraisal gate

A new revision starts. The rooms, photo assignments, components and photo outlines are copied
as they are. The appraisal is **read again** from the same document: the document reader's
earlier analysis is reused (not paid again), the model reading runs again, and then this
request's corrections and added fields overwrite the fields they name. The flag is worked out
again over the corrected fields, and the appraisal gate opens again. (`activities/
apply_corrections.py` table; `activities/extract_fields.py` module doc.)

**Corrections from an earlier request are not re-applied.** Each request reads the document
again and applies only its own corrections, so a value corrected in the first request shows
the reading's value again after the second; correct it again. (`activities/extract_fields.py`,
"What survives a second appraisal rejection".)

## 5. Rooms gate

### 5.1 What is flagged

Nothing at the rooms gate is flagged per room: a room's flag comes from the room step, which
runs only after this gate is approved. What the engineer sees here:

* **Photos Basis was unsure of** (the workflow's `flagged_photos` list on
  `GET /v1/studies/{id}/workflow`). A photo is on it when its analysis is flagged or failed:

| Photo flag (reason) | When | Threshold and where it is set | Code | Where in the code |
|---|---|---|---|---|
| `ambiguous` | The model could not tell the room | none | BASIS-CHECK-040 | `vision/analyze.py` `review` |
| `low_room_confidence:<c>` | The model's own confidence in the room is below the threshold | **0.5**, code constant `ROOM_REVIEW_THRESHOLD` (no setting) | BASIS-CHECK-041 | `vision/analyze.py:109`, `review` |
| `invalid_model_output[:<calls>]` | The model's answer was unusable twice; the photo gets no components | 2 attempts, code constant `MAX_ATTEMPTS` | BASIS-CHECK-042 | `vision/analyze.py`; `vision/schemas.py` `ambiguous_analysis` |
| `count_fusion_fallback:<why>` | The second counting model failed or took longer than **80 s**; the first model's counts stand | `FUSION_DEADLINE_S`, code constant | BASIS-CHECK-043 | `vision/analyze.py` `_apply_fusion` |
| (no reason) | The analysis failed for good (an unreadable image, a photo the provider refuses) or the study's budget ran out before it; the photo has no rows | the study budget, setting `study_budget_usd` | BASIS-BUDGET-005 when the budget was already spent | `StudyWorkflow._analyze_one`, `_flag` |

* **The Unassigned room**: a photo the model could not place, and whose file name names no
  room, is put there so the engineer can move it (`vision/rooms.py` `UNASSIGNED`).

The photo's own reason is kept in its stored analysis; no API route returns it today, only the
photo's id in `flagged_photos`.

### 5.2 What the engineer does

* **Room** (`room`): a new name, room type or floor; or merge the room into another
  (`merge_into`).
* **Move a photo** (`photo_room`): to another room of the same revision.

(`activities/corrections.py` `ROOM_FIELDS`, `PHOTO_ROOM_FIELDS`.)

### 5.3 What approving does

The grouping is fixed. Basis builds each room's inventory from its photos (the room step,
model calls), lets the photo outlines still running finish, and opens the components gate. A
photo analyzed again later stays in the room approved here. (`StudyWorkflow.
_grouping_then_components`; `activities/analyze_photo.py` `keep_room`.)

### 5.4 Requesting corrections at the rooms gate

A new revision starts with the appraisal, the rooms (renames and merges applied), the photo
assignments (moves applied), the components and the photo outlines copied. **No photo is
analyzed again**: the room types and floors of the file-name rooms are voted again from the
photos' earlier answers (no model call), and the rooms gate opens again.
(`activities/apply_corrections.py` table; `activities/reconcile_rooms.py` `vote_only`.)

## 6. Components gate

### 6.1 What is flagged

* **A room**, when the room step was unsure of its inventory (`needs_review` on each room of
  `GET /v1/studies/{id}/rooms`, from the room's inventory rows):

| Room flag (reason) | When | Threshold and where it is set | Code | Where in the code |
|---|---|---|---|---|
| `dropped_objects:<n>` | The model listed objects that point at no photo of the room; they were dropped | none | BASIS-CHECK-050 | `vision/reconcile.py` `reconcile_room`; `vision/room_step.py` `room_call` |
| `invalid_model_output` | The model's answer was unusable twice; the room's inventory is the simple merge of its photos' lists | 2 attempts | BASIS-CHECK-052 | `vision/reconcile.py` `reconcile_room` |

A room with more than **10** photos is read in several calls of at most 10 (code constant
`MAX_IMAGES_PER_CALL`, `vision/reconcile.py:69`); that alone is not a flag. A one-photo room
takes its photo's list as its inventory and records the reason `single_photo`, but **is not
flagged** (`vision/room_step.py` `_reconcile_path`; setting `room_single_photo`).

* **The photos** of section 5.1, still in `flagged_photos`.
* **The whole gate** is flagged (in `needs_review_stages`) when the room step flagged a room,
  when it failed (rooms then keep their photos' own lists), or when a photo was skipped
  because the budget ran out (`StudyWorkflow._reconcile_rooms`, `_flag`).

The photo outlines (SAM 3) never flag anything; a failed outline is logged and ignored
(`StudyWorkflow._localize_one`).

### 6.2 What the engineer does

* **Correct a component** (`component`): label, material, attachment, count (a whole number
  from 1 to 10,000).
* **Remove a wrong row** (`component_remove`): a reason is required. Refused when the row is
  rebuilt by the same request anyway (a row of a room whose photo is sent for re-analysis, or
  of a merged room) or is the room's last inventory row.
* **Add a component to a room** (`room_component`): label and count, optionally material and
  attachment.
* **Send a photo to be analyzed again** (`photo`): any photo of the study, including one that
  failed.
* While the gate is open, the engineer can also draw or tap objects on a photo, and delete
  their own; those apply at once, not through the decision (`api/routes/objects.py`).
* **Mark a found object Not counted** (`PATCH .../photos/{document_id}/objects/{object_id}`,
  a reason of 1 to 500 characters): the object stays on the photo as evidence, struck through,
  with who, when and why, and it leaves the room's counts. Counting it again undoes it. It
  applies at once, like drawing an object (`db/repositories/photo_object.py` `exclude`,
  `restore`; docs/api/OVERRIDES.md).
* **Set a unit price on a component** (`unit_cost` with `unit_cost_source`, and a reason, on a
  `component` correction): every asset taken off that component is priced at it
  (`domain/price_overrides.py`).

(`activities/corrections.py`; `domain/counts.py` `MAX_COUNT`; `domain/removals.py`;
`api/routes/decisions.py`.)

### 6.3 What approving does

Basis builds the assets: it classifies every component (the firm's conventions first, then
the rules table, then a model for the rest), measures it, prices it, and opens the assets gate
(`activities/process_assets.py`).

### 6.4 Requesting corrections at the components gate

A new revision starts with the appraisal, the rooms and every photo's room copied, and the
components and outlines of every photo **not** sent for re-analysis copied with the
corrections, removals and additions applied. The photos sent for re-analysis are analyzed and
outlined again (model calls) in the rooms approved at the rooms gate. Then the room step runs
again, and **only rooms whose photos changed are rebuilt**; the other rooms keep their
inventories with the corrections applied. A correction of a row that is rebuilt would be lost,
so it is refused up front (422 `correction_rebuilt`). (`activities/apply_corrections.py`
table; `activities/reconcile_rooms.py`; `api/routes/decisions.py`.)

A `component` correction's `material` is a value of the material vocabulary or null (422
`correction_value` listing the values otherwise; EVAL_REPORT 117): the cost table prices the
row by it (docs/api/COST_MATERIALS.md), so free text would name no cost row.

## 7. Assets gate

### 7.1 What is flagged

Each asset is flagged on its own (`needs_review`, `review_reasons`, `review_codes` on
`GET /v1/studies/{id}/assets`, which can filter by `needs_review`). An asset gathers every
reason that applies.

**Classification** (`classify/router.py`):

| Flag (reason) | When | Code |
|---|---|---|
| `citation_unverified` | A citation could not be found in the reference text, or the model's answer (or a cited convention) has no verified citation | BASIS-ASSETS-007 |
| `missing_evidence` | The model answered without searching the references | BASIS-ASSETS-008 |
| `rule_contested:<rule>` | The rules-table row used is marked contested (the authorities disagree) | BASIS-ASSETS-005 |
| `model:<reason>` | The model itself asked for review | BASIS-ASSETS-009 |
| `classifier_unavailable` | No model is configured for classification; the asset is put in the building class, marked `Unclassified` | BASIS-ASSETS-006 |
| `tool_cap_exceeded`, `iteration_cap`, `invalid_output`, `timeout`, `budget_exceeded`, `provider_error:<type>`, `no_answer` | The model gave no usable answer within its limits: **3** reference look-ups, **4** turns, **60 s** (code constants in `classify/residual.py` `LoopLimits`, no setting); the asset is put in the building class, marked `Unclassified`, confidence 0 | BASIS-CHECK-060 to 066 |
| `convention_conflict:<tier>` | The firm's own rulings for this component disagree with equal weight, so the rules table or the model decided instead | BASIS-ASSETS-014 |
| `validation:<check>` | The class is inconsistent: an IRS section that cannot hold the bucket (1245: 5, 7, 15 years; 1250: 15, 27.5, 39), land, a missing or unknown section, a building bucket of the other property class, a recovery period that is not the bucket's, a structural-looking label as personal property, a personal-property-looking label in the building | BASIS-CHECK-001 to 008 |

There is **no confidence threshold** for classification: a low model confidence does not flag
an asset by itself. A model answer with no search or no verified citation has its confidence
capped at 0.3 (`MISSING_EVIDENCE_CONFIDENCE`) and is flagged for that reason. An asset served
by a firm convention is **not** flagged for disagreeing with the rules table or with the
label checks (overriding them is what a convention is for); it is flagged only for an
inconsistent class or an unverified citation (`_from_cache`, `errors_only=True`).

**Measuring and pricing** (`activities/process_assets.py`, `domain/cross_validation.py`):

| Flag (reason) | When | Threshold (code constants unless named) | Code |
|---|---|---|---|
| `cross:SECTION_1245_SF_LARGE` | A section 1245 asset measured in square feet is larger than **100 sq ft** | `SECTION_1245_SF_THRESHOLD` | BASIS-CHECK-010 |
| `cross:COST_ROW_MISSING` | The cost table has no row for the label | none | BASIS-CHECK-012 |
| `cross:COST_NEEDS_QUANTITY` | The cost table prices the label per area or length, but the takeoff only counts it | none | BASIS-CHECK-011 |
| `cross:COST_BELOW_RANGE` / `cross:COST_ABOVE_RANGE` | The unit cost is below **half** the typical minimum, or above **twice** the typical maximum, for the 12 labels with a typical range | `LOW_TOLERANCE` 0.5, `HIGH_TOLERANCE` 2, `COST_RANGES` | BASIS-CHECK-013, 014 |
| `cross:COST_TOTAL_MISMATCH` | The total differs from quantity times unit cost by more than **$0.01** | in `check_takeoff_cost` | BASIS-CHECK-015 |
| `input:<what>` | A quantity would stand on a missing input (no GLA, no stories, no count, a cabinet run not measured, ...), or on no measurement: the roof, siding, gutter and landscaping rows no lidar draft, aerial surface draft (`MEASURE_DRAFTS_EARTH`, off) or engineer sized (`input:roof_area`, `input:siding_area`, `input:gutter_length`, `input:landscaping_area`; no formula from the appraisal's area and stories stands in, EVAL_REPORT 169): the row is written **unpriced** | `MEASURE_FORMULA_FALLBACK` (false; true prices those four on the formulas as before); `domain/money_inputs.py` `INPUTS` names each input and where to supply it | none (no catalogue code); also a blocker |
| `cost:not_priced` | The row could not be priced for another named reason (a cost year before the index, a bad location factor) | none | none (no catalogue code) |
| `cost:YEAR_INDEX_MISSING` | No cost index is loaded for the study's cost year; the latest one is applied | none | BASIS-COST-001 |
| `cost:YEAR_INDEX_CONVERTED` | The year's index is converted from a public price series, not published by RSMeans | none | BASIS-COST-002 |
| `cost:LOCATION_STATE_MISMATCH` | The study's ZIP is listed under another state; the state's average factor is used | none | BASIS-COST-006 |
| `cost:MATERIAL_ASSUMED` | The cost table prices the label by material and the row's material was not identified (none, `unknown`, `other`, or free text outside the material vocabulary): priced on the label's row and the material that row assumes (docs/api/COST_MATERIALS.md) | `COST_MATERIALS` | BASIS-COST-007 |
| `cost:MATERIAL_ROW_MISSING` | The row's material is identified and the cost table has no row for its label in that material: the row is written **unpriced** (another material's price is not used) | `COST_MATERIALS` (`strict`, the default) | BASIS-COST-008; also a blocker (`cost_material`) |
| `cost:MATERIAL_MISMATCH` | The same case under `COST_MATERIALS=flag`: priced on the label's row | `COST_MATERIALS=flag` | BASIS-COST-009 |
| `cost:ENGINEER_MATERIAL_NOT_PRICED` | One item seen in several rows that share one quantity: an engineer set the material on a row that does not carry the quantity, and the carrying row's material is a different one, so the engineer's material changes neither the price nor the printed line. On both rows; each row's `takeoff.inputs.material_not_priced` names the other row's photo group and the two materials in words. Not written when the two agree, when the other row's material is the photo analysis's reading, or once the engineer clears or matches it (docs/api/REVISIONS.md section 8) | `ROW_ORDER=stable` (the default) | BASIS-COST-010 |

The three `cost:MATERIAL_*` reasons above are written only on a row with a quantity of its own:
a row whose quantity another row carries has no dollars, so the cost table is not asked about
its material and it is never unpriced or a `cost_material` blocker for it (EVAL_REPORT 118.9).
| `takeoff:upper_bound` | The quantity is an upper bound (landscaping: the whole unbuilt lot) | none | BASIS-ASSETS-010 |
| `measure:IMAGE_UNDATED` | The engineer's traced measurement names no capture date for its image | none | BASIS-ASSETS-021 |
| `measure:IMAGE_AFTER_SERVICE` | The traced image was captured more than **365 days** after the intake's placed-in-service date (it may show work done after the purchase; no intake, no check) | `MEASURE_IMAGE_AFTER_SERVICE_DAYS` | BASIS-ASSETS-022 |
| `measure:ERROR_UNKNOWN` | A shape traced in lon/lat with no pixel size, or a wall on a photo completed with a building whose error nobody stated (EVAL_REPORT 157): its expected error is unknown | none | BASIS-ASSETS-023 |
| `measure:COARSE` | The traced measurement's expected error (one pixel on every edge, plus the scale's) is above **10 %** | `MEASURE_ERROR_FLAG_PCT` | BASIS-ASSETS-024 |
| `measure:SIDE_DISAGREES` | A wall photo sized by the side of the building it is tied to measured a length more than **10 %** from the side's width (part of the side, or a height that is not this wall's; EVAL_REPORT 186) | none | BASIS-ASSETS-025 |
| `measure:SIDE_NOT_PHOTOGRAPHED:<sides>` | With `COUNTED_SIDES=max` (7.7): no outside photo group is named for the sides listed (front, left, right, rear, or the compass four), so their windows and doors are not in the row's count, which is never filled with a guess (EVAL_REPORT 191). Type the property's count on the row or upload a photo of the side in a group named for it. On the carrying row | `COUNTED_SIDES` (`max`) | BASIS-ASSETS-026 |
| `site:SAME_ITEM_SUGGESTED` | Another row of the study has the same site label and may be the same item seen in another photo group (7.6): a second driveway, parking lot, sidewalk, fence, patio, pad, deck, porch or retaining wall row. Also (7.7) a second row of outside equipment in another outside photo group (an air conditioner, an electrical panel, a sign, a shed, a pool), priced as it stands until the engineer says; a window or door row in a group whose type does not say which side of the wall it is (`other`, `ambiguous`, `mechanical`) beside an opening counted once; and with `COUNTED_ITEMS=suggest` a window or door row seen from the other side of the wall. Nothing is folded; `takeoff.inputs.same_item_suggested` names the row. Never on a row holding anything an engineer set | `SITE_ITEMS` (`suggest`, the default), `COUNTED_ITEMS` | BASIS-CHECK-068 |
| `site:SAME_ITEM_FOLDED:<photo group>` | Under `SITE_ITEMS=once`, or `COUNTED_ITEMS=once` for a window, exterior door or garage door seen from both sides of the wall (7.7): Basis folded this row onto the row of the photo group named; it is written at quantity 0 and $0.00 and nothing waits for it. If it is a second item, its measurement or count is missing until the engineer splits it (`own_item`) | `SITE_ITEMS` (`once`), `COUNTED_ITEMS` (`once`, the default) | BASIS-CHECK-069 |
| `site:SAME_ITEM_CARRIER:<photo groups>` | Under `SITE_ITEMS=once` or `COUNTED_ITEMS=once`: Basis folded the rows of the photo groups named onto this row; its quantity is the whole item's. For an opening the message ends with what the photographs count from outside and from inside | `SITE_ITEMS` (`once`), `COUNTED_ITEMS` (`once`, the default) | BASIS-CHECK-070 |
| `site:COUNT_SUMMED_OVER_VIEWS` | The row carries a window's, exterior door's or garage door's count for the whole property (7.7), and the count is the sum of several photo groups of the side that was counted. Views of one wall or one corner show some of the same openings, so the sum can be over the property's count; `takeoff.inputs.counted_once` has both sides' counts. The one place to correct the label's count | `COUNTED_ITEMS` | BASIS-CHECK-071 |
| `site:COUNT_BELOW_OTHER_SIDE` | The engineer's count on the carrying row leaves the opening (that row and the rows standing apart) with fewer than the side that counts fewer shows by itself (7.7) | `COUNTED_ITEMS` | BASIS-CHECK-072 |
| `site:ROWS_COUNT_OVER_PROPERTY` | Rows of one opening that an engineer decided something about count more, together, than the property's count (7.7). Nothing of theirs is changed; on each such row and on the carrying row | `COUNTED_ITEMS` | BASIS-CHECK-073 |
| `site:COUNT_NOT_SUBTRACTED` | A window or door row holds an engineer's quantity that is not a count (square feet, a traced shape), so nothing was taken out of the property's count for it and its openings may be counted again (7.7). On that row and on the carrying row | `COUNTED_ITEMS` | BASIS-CHECK-074 |
| `site:COUNT_ROW_APART:<photo groups>` | A window or door row an engineer decided something about stands on its own line with its own count, and the carrying row holds the rest of the property's count (7.7). On the row apart (naming the carrying row's group) and on the carrying row (naming the rows apart) | `COUNTED_ITEMS` | BASIS-CHECK-075 |
| `site:COUNT_UNTIED_VIEWS:<photo groups>` | With `COUNTED_SIDES=max` (7.7): outside photo groups named for no side of the building (a meter, a parking lot, a corner) show this window, door or garage door; their counts are not added, so their openings are taken to be on the sides counted. Check them against the sides: a group showing a wall no side's photo shows means the count is low (EVAL_REPORT 191). On the carrying row | `COUNTED_SIDES` (`max`) | BASIS-CHECK-078 |
| `site:COUNT_VIEW_TIED:<photo group> -> <side>` | With `COUNTED_SIDES=max` and `COUNTED_SIDES_TIE=image_match` (7.7): a photo of an outside group named for no side matched one side's named photos by local image features (that side at 14 inliers or more over 2 % of the photo, no other side) and its count joins that side's largest count. Open the photo beside the one it matched (`by_side.sides[].photos[]`: `tied_by`, `score`, `matched_file`): if it shows another side or two sides, type the property's count. Image matching cannot tell two identical walls apart (EVAL_REPORT 192). On the carrying row | `COUNTED_SIDES_TIE` (`image_match`) | BASIS-CHECK-079 |
| `outside_slices:<n>` | The row's count rests on a room photographed from outside that had more photographs than one call takes (ten; twenty with `ROOM_OUTSIDE_MODEL`), so the room step read it in `<n>` slices and kept the largest slice's count of each label. Outside, the slices are different walls of the building, so the count can be low by a wall (EVAL_REPORT 121). On every counted row of that room that holds a count of its own, and on the row that carries an opening's count (7.7) when any row of the opening (its own, one folded into it, one standing apart) came from such a room, whichever side was counted: the comparison of the sides rested on it. `takeoff.inputs.outside_slices` names the rows, their groups and sides. A folded row and a measured row say nothing. An engineer's count on the row answers it (the record stays with `answered_by`, the reason goes; a reset brings it back), and a sliced row whose count the engineer typed no longer weighs on its carrying row. The room itself is flagged at the components gate. The count is not changed | none (`vision/reconcile.py` `MAX_IMAGES_PER_CALL`, `MAX_IMAGES_IN_ONE_CALL`) | BASIS-CHECK-077 |
| `measure:DRAFT_UNVERIFIED` | The row is priced on a measurement Basis drafted (the lidar shell, the aerial 3D surface where there is no lidar, or the room's photos: docs/api/MEASURE_DRAFTS.md) that the engineer has not verified; above an exposure (expected error x price) of **$250** it also holds the report (`blockers` `measure:draft_unverified`) | `MEASURE_DRAFTS_EXTERIOR`, `MEASURE_DRAFTS_EARTH` (off; EVAL_REPORT 176), `MEASURE_DRAFTS_INTERIOR`, `MEASURE_DRAFT_VERIFY_USD` | BASIS-MEASURE-001 |
| `measure:DRAFT_SHAPE_DIFFERS` | With `MEASURE_DRAFTS_SHAPE_CHECK=flag`: the lidar shell's drafted roof does not match the building footprint on record at the pin in shape or place (moved onto the roof by up to 4 m, the footprint shares under 0.6 of the area the two cover together). On the roof, siding and gutter rows drafted from that shell, beside `measure:DRAFT_UNVERIFIED`; `takeoff.inputs.shape_check` says what failed. The quantities are the drafted ones. With `refuse` the rows are not drafted and wait instead (EVAL_REPORT 173) | `MEASURE_DRAFTS_SHAPE_CHECK` (`flag`; EVAL_REPORT 194) | BASIS-MEASURE-013 |
| `measure:DRAFT_OVERHEAD_DIFFERS` | With `MEASURE_DRAFTS_OVERHEAD_CHECK=flag`: once the overhead picture's roof outline at the pin is moved onto the draft by up to 2 m, more than 20 % of the lidar shell's drafted roof lies where the picture shows no roof (a neighbour's strip, a lobe into a tree). On the roof, siding and gutter rows drafted from that shell, beside `measure:DRAFT_UNVERIFIED`; `takeoff.inputs.overhead_check` says what failed. The quantities are the drafted ones. With `refuse` the rows are not drafted and wait instead. No outline (a view coarser than 0.16 m, no roof at the pin in it): the rows stand, unmarked, and say they were not checked (EVAL_REPORT 175). With `MEASURE_DRAFTS_OVERHEAD_SEGMENTER=sam3` the outline is SAM 3's "building" at the pin (the 0.6 m picture read) and the line is 30 % (EVAL_REPORT 188) | `MEASURE_DRAFTS_OVERHEAD_CHECK` (off) | BASIS-MEASURE-014 |
| `measure:DRAFT_KEPT_LEFT_OUT` | With `GEO_SHELL_KEEP_LEFT_OUT=flag` at the gather: the lidar roof was read a second time from the points within 2 m of the building footprint on record (`GEO_SHELL_KEEP`), and what that second read left out looks like a part of this building and not a neighbour's roof or a tree: 10 m2 or more of roof, 0.8 or more of the points left out lying on a roof plane, and 35 % of the first roof's points or less (a porch roof, a lean-to, an attached garage or an addition the footprint does not show). On the roof, siding and gutter rows drafted from that shell, beside `measure:DRAFT_UNVERIFIED`; `takeoff.inputs.kept_left_out` says how much was left out. The rows are drafted and priced as before, without that part. On the stored houses the mark fell on 4 of the 6 second reads that left out the building's own roof and on 4 of the 15 that did not (EVAL_REPORT 202) | `GEO_SHELL_KEEP_LEFT_OUT` (off) | BASIS-MEASURE-015 |
| `measure:DRAFT_UPPER_ROOF` | With `GEO_SHELL_UPPER_ROOF=flag` at the gather: a fifth or more of the lidar roof lies on sloped planes (10 degrees or steeper) that start 1.5 m or more above the wall height the siding row uses. That wall height is read from the eave edges of the roof's outline, so a taller block whose own eaves are not on the outline is not in it (a two-storey block inside a wrap-around porch, or between lower wings). On the siding row alone, beside `measure:DRAFT_UNVERIFIED`; `takeoff.inputs.upper_roof` says how much of the roof and how high. The row is drafted and priced as before, on the lower height. On stored points the mark fell on the study house that showed the case, on none of the 7 houses whose wall height agrees with a drawing, on 5 of 166 stored houses (3 read as taller, 2 not told apart) and on 7 of 34 houses read after the rule was written, each read as taller (EVAL_REPORT 206) | `GEO_SHELL_UPPER_ROOF` (off) | BASIS-MEASURE-016 |
| `measure:DRAFT_UNDER_STORIES` | With `MEASURE_DRAFTS_STORIES_CHECK=flag`: the wall height the siding row is drafted on reads as fewer whole storeys than the appraisal prints (a wall height under 5 m reads as one storey, under 8 m as two). The appraisal is the second source for the one number the siding row hangs on; the usual cause is a wall height read at a porch roof, a garage or a lower wing (EVAL_REPORT 206). On the siding row alone, beside `measure:DRAFT_UNVERIFIED`; `takeoff.inputs.stories_check` gives both numbers. The row is drafted and priced as before, on the height read. Against Fairfax County's own dwelling records the mark fell on 5 of 27 houses on record as two storeys (drafted on 3.3 to 4.0 m), on none of the 22 drafted at 5.3 m or more, and on none of the 7 houses whose wall height agrees with a drawing; the roof-plane mark above falls on 4 of the 5 (EVAL_REPORT 207) | `MEASURE_DRAFTS_STORIES_CHECK` (off) | BASIS-MEASURE-017 |

**Concealed building rows** (the structure model, setting `structure_step`, on by default;
`domain/structure.py`):

| Flag (reason) | When | Code |
|---|---|---|
| `structure:building_rcn_review` | The building's cost new needs review. With the default `structure_rcn_source=square_foot` it **always** does, so every concealed row carved from it carries this reason; with the appraisal's figure, only when its checks warn | none (no catalogue code) |
| `structure:component_clamped` | A row's itemized assets exceeded its share of the building, so the share was clamped | none |
| `structure:residual_zero` | Nothing is left in the row after the itemized assets | none |
| `structure:residual_unidentified` | The specialties residual row, always: unidentified content stays with the building until the engineer identifies it | none |
| `structure:assumed_quantity` | A small system's quantity is assumed (exterior locks with no door in the photos; site utility lines, always) | none |
| `input:stories` | The smoke alarm row cannot be counted without the number of stories | none |

Checks marked "info" never flag: a mechanical-room note, a 39-year asset counted in units, a
unit unusual for its bucket, a cost that includes a year or location adjustment
(`domain/validators.py` `Issue.needs_review`; `domain/cross_validation.py`).

### 7.2 What the engineer does

* **Correct an asset** (`asset`): category, bucket, recovery period, IRS section, and a
  measured quantity: typed (`quantity`, `quantity_unit` EA/SF/LF/SY, `quantity_source`, given
  together) or traced (`measurement`: the shape the engineer traced on an image, in lon/lat or
  in pixels with a scale; the server computes the SF, SY or LF, keeps the shape, the image's
  source, date and pixel size and an expected error, and raises the `measure:` flags above;
  never both; docs/api/OVERRIDES.md section 4). The corrected asset is rebuilt with the
  engineer's values, no model call, and goes through the class checks and the measuring and
  pricing checks again, so it can still be flagged. A quantity-only correction, typed or
  traced, is still an engineer's correction of the asset (`manual`), so at approval it
  becomes the firm's convention for that component (7.4); a price-only one is not.
* **Set a unit price** (`unit_cost` up to 10,000,000 USD per takeoff unit with
  `unit_cost_source`, and a reason, on an `asset` correction; it wins over a component's
  price): the asset is priced at it, with no year, location or overhead factor; the cost
  table's own price is kept beside it as `replaced`; the table's pricing flags go, the
  classification's and the quantity's stay. A price never stands in for a missing quantity:
  that row stays unpriced and its blocker stands (`domain/price_overrides.py`,
  `activities/process_assets.py`; docs/api/OVERRIDES.md).
* **Remove a row from the study** (`component_remove`, as at the components gate: `entity_id`
  the asset's `component_id`, `after` exactly `{}`, a reason required): the assets review is
  where the engineer sees that a row has no price or does not belong (furniture, an item the
  photos could not name), so it can be left out here without going back a gate. The row's
  component is not copied into the next revision and no asset is built for it. Refused: a
  removal and an `asset` correction of the same row in one decision (422
  `correction_duplicate`: send one or the other), a concealed row of the building model (it
  has no component), an id that is not a component of the decided revision, and a room's last
  inventory row, as at the components gate. Removing the row that carried a whole-property
  quantity (the roof, the siding) passes the quantity to the item's next row. The photo's
  outlines stay as evidence; Exhibit A marks only what a schedule line counts
  (docs/api/REPORT.md).
* **Say two rows are one item, or that a row is its own** (`same_item_as`, `own_item` on an
  `asset` correction; 7.6): instead of removing the second row of a driveway four photo
  groups show, which took its photograph's link to the schedule line with it.
* **Go back to Basis's values** (`asset` with `after` exactly `{"reset": true}`): drops the
  engineer's standing correction of the row (7.5) and its link to another row (7.6). Nothing
  may ride with it (422), and the JSON `true` is required. On a row with neither it changes
  nothing.
* **Reprice** (`POST .../assets/reprice`): rebuild the prices with the current intake and cost
  indexes, keeping every classification.
* **Set the building model** (`structure_model`): the building type or class the square-foot
  model uses.

(`activities/corrections.py` `ASSET_FIELDS`; `activities/process_assets.py` `_write_manual`,
`traced_by_engineer`; `domain/traced.py`; `api/routes/reprice.py`; `workflow/contracts.py`
`CORRECTION_TYPES`; `api/routes/decisions.py` `check_removal_targets`;
`activities/apply_corrections.py` `_validate_removals`; EVAL_REPORT 114.)

### 7.3 Flags and blockers are different

A flag asks the engineer to look; a **blocker** withholds the report. The study result
(`GET /v1/studies/{id}/result`, `blockers`) lists one blocker for each of: a row unpriced for a
missing input (`input:<what>`), rows unpriced because the cost table lacks them, rows marked
`Unclassified`, no appraisal fields at all, a location or cost year taken from a setting rather
than the study, no building cost new, no depreciation inputs, and no cost index loaded for the
year. While any blocker remains there is no allocation, so no report is produced and none can
be signed. (`evidence/result.py` `report_blockers`, `compute_result`; docs/api/STUDY_RESULT.md.)

### 7.4 What approving does

1. **The firm learns from the study** (the conventions step): every asset the engineer
   corrected becomes the firm's ruling for that component; every model answer with at least
   one verified citation becomes an approved answer, **even if it was flagged**; every asset
   served by a convention adds one approval to it (if the convention still gives that
   answer). Rules-table answers are never stored. A
   failure here is logged and does not stop the study. (`activities/promote_conventions.py`.)
2. Basis waits for every photo outline to be recorded, writes the export (the report and the
   preparer's schedule, unless a blocker withholds the report) and marks the study
   `completed`. Signing is a separate step (docs/api/REPORT.md).

So approving an asset as it stands is a ruling: the next study of the same firm will reuse
it.

### 7.5 Requesting corrections at the assets gate

A new revision starts with everything up to the components copied. Then the assets step runs
again for the whole revision:

* a **corrected** asset takes the engineer's values, with no model call;
* **a correction from an earlier revision stands** (`CORRECTIONS_STAND`, default on;
  EVAL_REPORT 114): a row the engineer corrected before (a class, a typed quantity, a traced
  measurement, a verified draft) is built with that correction again, with no model call,
  until the engineer corrects the row again or resets it (7.2). A new correction adds to the
  standing one field by field (a class sent after a quantity keeps the quantity), a new
  quantity replaces the standing one, and a traced shape and a typed quantity replace each
  other. The row is followed by its component's `carried_from` chain, so a rejection at any
  gate, a reopen and a restore keep it; a concealed row of the building model is followed by
  its label. The corrections that stand are those of the revision the rows descend from: after
  a restore of revision *n* they are revision *n*'s (or, when *n* built no assets, the nearest
  revision before it that did), and a correction made in a later revision does not come back
  (EVAL_REPORT 120). A row's age and its removal by a renovation follow the same rule. A removed row has no component in the new revision, so nothing stands for it.
  The row's takeoff says so: `inputs.asset_correction` (`from_asset_id`, `after`). Before
  this, a second round of corrections rebuilt every row and silently undid the first (on live
  run 8, eleven drafts verified in revision 2 were unverified again in revision 3). A unit
  price always stood (it is kept on the component);
* **every other component is classified again from the start** (conventions and rules cost
  nothing; the model is called and paid again, and its answer can differ), then measured and
  priced again. Classifications are carried over only by a reprice.

(`activities/process_assets.py` `_prepare`, `_rebuild`, `_overrides`;
`activities/standing_corrections.py`.)

### 7.6 One item seen in several photo groups

A photo group that shows the driveway gets a driveway row. A driveway is seen from the
street, the front, the side and the parking area, so one driveway was four rows (live run 8;
four to seven over seven runs of the same property), each unpriced until the engineer
measures or prices it. Which rows
are one item is decided in this order (`domain/site_items.py`; EVAL_REPORT 119):

1. **The engineer's link**, on an `asset` correction, kept on the row and carried to every
   later revision as the row's age is (`activities/item_links.py`). It is read from the
   revision these rows descend from, the nearest one of their own history that has assets
   (the same reading a row's age, its standing corrections and the row that carried use:
   `line_annotations.source_revision`, EVAL_REPORT 120), so a rejection at any gate, a
   reopen and a restore of an older revision keep it (a restore keeps the restored
   revision's links, not a later one's):

   | Field | Meaning |
   |---|---|
   | `same_item_as: "<asset id>"` | The row is that row's item, seen in another photograph. Any two rows of the photographs on the same schedule may be linked, whatever their labels and whatever `SITE_ITEMS` is (the same air conditioner in two groups, a parking area that is the end of the driveway). The linked row holds no quantity and no dollars. A quantity or a unit price standing on it is set aside while the link stands (`same_item.quantity_set_aside`, `same_item.unit_price_set_aside`) and comes back when the link is cleared. This is the only way a row holding an engineer's value is written at 0 |
   | `own_item: true` | The row is its own item (the back fence, the second patio): Basis never folds it and never suggests it again |
   | `same_item_as: null`, `own_item: false` or `null` | Clears the link: the row is Basis's again. `{"reset": true}` clears it too |

   Refused with a 422 before anything is recorded (`BASIS-CORRECT-050` if it reaches the
   activity): a `same_item_as` that is not an asset id, that names the row itself, an asset
   that is not in the decided revision, a row of the building model, a row the same decision
   removes (`component_remove`), a row of another schedule (a renovation project's row and
   the acquisition's) or a row whose own links lead back to this one (A is B's item and B is
   A's, in one decision or with a link already standing); `own_item` that is not a JSON
   boolean or null; the two together as a link and a split; a link sent with a quantity or a
   measurement (state the quantity on the row that carries the item); and either field on a
   row of the building model. A reason is optional and kept. A link to a row that is removed
   in a later decision goes with it: the linked row is its own again.
2. **The engineer's values.** A row holding anything an engineer set (a typed or traced
   quantity, a unit price, a class or any other standing correction of the asset, an age, a
   removal by a renovation, or the row's material, which picks the cost table's row:
   EVAL_REPORT 117) is never folded and never suggested by Basis. It is the test the carry
   of a shared quantity uses (`process_assets._engineers`, EVAL_REPORT 118), so an engineer's
   material counts under `ROW_ORDER=stable` only (`id` reads none). An unmeasured
   driveway row is a count of 1 and an engineer's unit price multiplies it, so folding such a
   row would take its dollars off the schedule. When one row of an item holds an engineer's
   value, that row carries the item, whichever row it was; when two do, both stand as they
   are, and neither is written at 0 until the engineer links them.
3. **Basis's rule** for the rows left, `SITE_ITEMS`, by the row's own label:

   | Value | Driveway, parking lot, sidewalk, fence | Patio, concrete pad, deck, porch, retaining wall |
   |---|---|---|
   | `suggest` (default) | Suggested only: flagged, nothing folded | Suggested only |
   | `once` | One item per property: one row carries it (below: which), the others are folded, and every fold is flagged on both rows | Suggested only |
   | `per_group` | Every row alone, no flag, as before the setting | Every row alone |

   **Why the default is `suggest`.** A folded row is written at $0.00 and nothing waits for
   it. Where the fold is right that is the point; where it is wrong (a second fence nobody
   measured) a missing measurement has become a priced zero, which the project's rule about
   money forbids, and the app has no screen yet that shows a folded row or splits one. On
   seven runs of the client property `once` folds 48 rows: by the engineer's schedule (one
   line per site system) all 48 are right; by a physical reading of the photographs 14 are
   two different things, about two a study. So Basis says what it thinks and the engineer
   decides, and under `suggest` a study's rows and dollars are exactly what they were before
   the setting. The default is the maintainer's to change to `once` once the app shows folded
   rows and has merge and split controls (`web/FRONTEND_BACKLOG.md` 29).

   The first list is the paving, the walks and the fencing: they run across the property and
   the engineer's schedule carries each as one line. The second is the labels where a row is,
   or may be, the quantity: a porch and a deck are counted, a property often has two, and the
   measurement showed no duplicate of a patio, a pad or a retaining wall. A rules-table alias
   is not in the rule: a row labelled `gate` is classed as a fence and a `walkway` as a
   sidewalk, but neither is folded or suggested with them (a gate is counted, not a run of
   fence; the photographs' vocabulary has neither label, and none of the 128 site rows of
   the seven runs had one). Not touched by the rule: a renovation project's rows, a patio the
   appraisal's sketch already dimensions, and the roof, siding, gutter and landscaping (once
   per property since before the setting, unchanged).

**What a folded row looks like** (under `once`, or linked by the engineer). Quantity 0 in the
carrying row's unit; formula `counted once per property: see asset <id>` or `the same item,
set by the engineer: see asset <id>`; `takeoff.inputs.measured_with_asset` (the same member a
second roof row has), `quantity_source` `same_item` and `same_item` `{role: "with", asset,
component, by: "basis" | "engineer", rule: "once_per_property" |
"opening_counted_once" | "same_item_as"}`; cost total
0.00 with no unit cost, `source_row` `same item as asset <id>: its dollars are on that row`,
trail kind `same_item` with `item`. A row Basis folded is flagged
`site:SAME_ITEM_FOLDED:<the carrying row's photo group>` and the carrying row
`site:SAME_ITEM_CARRIER:<the photo groups folded into it>`, so both are in the needs-review
list; a row the engineer linked is not flagged (the link is the engineer's). The row that
carries the item has `same_item` `{role: "carrier", components: [...], by: [...]}` and is
otherwise what the row always was: for a driveway, a count that waits for the engineer's
measurement (`cross:COST_NEEDS_QUANTITY`). A suggested row is unchanged but for the flag and
`same_item_suggested` `{asset, component}`. A reprice decides the folds and their flags again.

**In the report** the item is one line at "Whole property" with the photo groups it was seen
in, and the caption of every photograph that shows it names that line (a removed duplicate's
photograph named none). The methodology table's count of quantities leaves folded rows out. A
reopen or a restore at the assets gate copies the rows with these pointers naming the copied
rows (`activities/carry_revision.py`).

**Not changed:** removing a row still works and still takes its photograph's link. Removing
the row that holds the engineer's measurement takes the measurement with it (7.2: nothing
stands for a removed row), and the item waits again on its next row; it is never priced on a
number whose row is gone.

**Which row carries, and how this meets a quantity several rows share.** A roof, siding,
gutter or landscaping quantity is one number for the property and one row carries it (section
7.1's `cost:ENGINEER_MATERIAL_NOT_PRICED` row; EVAL_REPORT 118). An item several rows show is
the other case of the same thing, and one order picks the carrying row for both
(`process_assets._write`; EVAL_REPORT 119.9):

1. A row the engineer linked to another row (`same_item_as`) never carries: it is built after
   every other row and folded into the row that carries. This outranks the order below, so
   linking the row that carries the roof to the other roof row moves the roof to that row.
2. Among the rest, the first row in the carry order: a row the engineer decided something
   about, then the row that carried in the revision these rows descend from, then the order
   that is the same in every revision (`ROW_ORDER=stable`). So the row that carries a
   driveway under `once`, and the row a suggestion names under `suggest`, is the same row in
   every revision, and an engineer's class, price, age or material on a folded row brings
   the carry to it. With `ROW_ORDER=id` the row follows the ids, as before that setting.
3. Where the two differ: of several rows that share one quantity, only one can hold it, so a
   second row the engineer decided something about is still written at 0 (and flagged
   `cost:ENGINEER_MATERIAL_NOT_PRICED` when its engineer's material is not the one priced).
   Two rows of a site label may be two items, so Basis's rule leaves such a row standing;
   only the engineer's link writes it at 0, and then the same flag applies: the item is
   priced and printed as the carrying row's material, and both rows say so
   (`takeoff.inputs.material_not_priced`).
4. A row linked to a row that carries nothing (the second roof row, at 0) is folded into the
   row that carries that quantity: its `measured_with_asset` and `same_item.asset` name that
   row, and that row's `same_item` lists it. A row naming a row at 0 would print as a line of
   its own at $0.00.

A folded row is never asked for a price, so neither its material nor a missing cost row
leaves it unpriced; the row that carries is priced as any row, by its own material.

### 7.7 One counted item priced in several photo groups

A counted row is priced on its count, so a thing two photo groups show is priced twice. On
seven recorded runs of the client property (EVAL_REPORT 123) the one garage door was a row
in the garage and a row outside in every run, the windows were counted from the rooms and
again from the facades (61 to 69 priced for a house of about 30), and the one air conditioner
was a row in two outside groups. `COUNTED_ITEMS` (`domain/counted_items.py`) acts on the rows
7.6 left alone (a row the engineer linked or marked `own_item`).

| Value | Window, exterior door, garage door with a row inside and a row outside | Air conditioner, electrical panel, heating or cooling unit, sign, shed, pool in several outside groups |
|---|---|---|
| `once` (default) | One item per property, counted on the side whose rows count more (outside on a tie). One row carries the count; every other row nobody decided anything about is folded onto it, flagged on both rows; a row an engineer decided stands apart (below) | Suggested only (`site:SAME_ITEM_SUGGESTED`); priced as it stands |
| `suggest` | The other side's rows are suggested; nothing is folded | Suggested only |
| `per_group` | Every row priced on its own count, as before the setting | Every row alone |

The default is Bryan's to decide (EVAL_REPORT 123.8 puts `once` and `suggest` side by side).

* **Sides.** `exterior` and `parking` groups are outside. `other` (any unknown room type),
  `ambiguous` and `mechanical` say nothing of the side: a window or door row there is in
  neither count and is suggested to be the counted opening's (a furnace room's window is very
  likely one of those counted outside). Every other room type is inside. For equipment a
  `mechanical` group is a place the unit may be seen again only for what stands outside only
  (condenser, shed, pool, sign): a panel or furnace there is the furnace room's.
* **Why the larger side.** An opening is counted from the schedule, and where there is none
  from the exterior elevations, which the IRS guide likens to photographs of the exterior
  (123.1). No two rooms share a window, so the inside count is a floor; the outside sum is a
  ceiling where views overlap. The carrying row therefore says when it is a sum of several
  groups (`site:COUNT_SUMMED_OVER_VIEWS`) and carries both counts (`takeoff.inputs.counted_once`
  `{rule, count, counted_on, outside, inside, outside_rows, inside_rows}`, with `carried`,
  `apart`, `engineer_count`, `photographs` and `not_subtracted` when they apply; the row's own
  count as `own_count`, `quantity_source` `counted_once`).
* **Which row carries.** The row that carried in the revision these rows descend from (by its
  own `counted_once` record, read through the revision a restore's rows come from), else the
  row of the counted side nobody decided anything about with the largest count, the first of
  equals in the carry order of 118, else the first such row of the other side. It does not
  move when another row's count grows or the rows come in another order; a row an engineer
  decided is never made the carrying row. When the rows set apart (below) hold the whole
  count, the carrying row, if nobody decided anything about it, is folded into the largest of
  them like any other row (no line of 0 prints) and keeps its record, so it carries again
  once the engineer's decision is taken off.
* **Every fold is said on both rows**: the folded row `site:SAME_ITEM_FOLDED:<carrying row's
  group>`, the carrying row `site:SAME_ITEM_CARRIER:<folded groups> (the photographs count N
  from outside and M from inside)`. A folded row that reads another material or class than the
  carrying row is flagged on both (`site:FOLDED_ROW_DIFFERS:<group>`;
  `takeoff.inputs.folded_row_differs`): the opening is priced and classed as the carrying row
  reads it.
* **What the engineer sets on the carrying row is about the whole line**: a count typed there
  is what it is priced at (`site:COUNT_BELOW_OTHER_SIDE` when the opening then counts fewer
  than the side that counts fewer shows by itself); a class, a unit price, an age, a removal or
  a material there is the line's.
* **A row the engineer decided anything about stands apart** (a quantity, a class or other
  correction, a unit price, an age, a removal, its material; the same test the carry order
  uses). It is its own line with its own count (the photographs', or the number typed,
  exactly) and its own price and class; its count still counts on its side, and the carrying
  row holds the rest of the property's count, never below 0. That subtraction takes the row's
  windows or doors to be among those counted on the other row; the carrying row's formula
  says so in words and both rows are flagged, each naming the other
  (`site:COUNT_ROW_APART:<group>`). Rows apart that count more than the property's count are
  left as set and flagged (`site:ROWS_COUNT_OVER_PROPERTY`), the carrying row holding none.
  This differs from 7.6 and from the carry of a shared quantity (118), where a decided row
  takes the carry: a roof is one thing, so a decision about any of its rows is about the roof;
  a window line is many things, so a decision about the bedroom's row is about the bedroom's
  windows. To put a decision on every window, set it on the carrying row; to say a decided
  row's windows are not among the counted ones, send `own_item: true` on it.
* **A quantity that is not a count** (square feet, a traced shape, a fraction) on a window or
  door row: the row is priced as measured, is in neither count, and it and the carrying row
  are flagged `site:COUNT_NOT_SUBTRACTED`; the carrying row's record lists it.
* **A row linked across the wall** with `same_item_as` still counts on its side (the link says
  which line it is on, not that its room has no window); linked to a row on its own side, its
  count is the other row's (the two views overlap).
* **Why equipment is only suggested.** Two rows of a label may be one unit seen twice or two
  units, a row is a unit at a price of thousands, and on the seven runs folding by label
  merged two different things in 8 cases of 22 (a disconnect switch and the meter pedestal,
  both read as panels).
* **What stays as it was:** an opening seen from one side only (rooms' windows with no
  outside photograph, or the reverse); every other counted label (lights, vents, fixtures);
  a renovation project's rows; a row in no room or with no count.
* **What this does not settle:** how far two outside views overlap. On the same seven runs
  the windows are still priced 6 to 31 % over the top of what the photographs allow after the
  rule, and the outside lights, which nothing folds, 13 to 31 % over. Counting every outside
  photograph as one group (what merging the outside groups at the rooms review, 5.2, makes
  the room step do) errs the other way in stored predictions (123.3).

**Counted by side (`COUNTED_SIDES`, off by default; EVAL_REPORT 191).** With `max` (and
`COUNTED_ITEMS=once`) the outside count of a window, exterior door or garage door is not the
outside groups' rows added but each side of the building counted once: the photos of a side
are the outside photos in groups whose name says the side (`Property Front`, `Rear`,
`North elevation`; `basis.geo.photo_walls.view_of`), a side's count is the largest count of any
one of its photos (each photo's own per-photo row), and the sides are added. Outside rows
alone are then one opening too (several outside groups are views of the sides counted).
`takeoff.inputs.counted_once.by_side` records `{rule: side_max, count, sides: [{side, count,
photos: [{document, file, group, count, taken: null, uploaded}]}], missing, untied}`; the
photos' files carry no date taken (152.6), so `taken` is null and `uploaded` is the latest the
photo can have been taken. A side no group is named for is listed in `missing` and flagged
`measure:SIDE_NOT_PHOTOGRAPHED`, never filled; a group named for no side is listed in `untied`
and flagged `site:COUNT_UNTIED_VIEWS`, its count not added. With `COUNTED_SIDES_TIE=image_match`
(off; EVAL_REPORT 192) each photo of such a group that shows an opening is first matched against
the photos of the groups named for a side (`basis.vision.view_tie`: RootSIFT, mutual ratio-test
matches, the inliers of one homography): a photo one side's photos match at 14 inliers or more
(over 2 % of the photo) and no other side's do counts toward that side's largest count, marked
`tied_by: image_match` with its `score` and `matched` photo, and the row is flagged
`site:COUNT_VIEW_TIED`; two sides at the threshold (a corner view) or none leaves it untied and
flagged as before. `by_side.ties` keeps every photo asked about that shows the label. The rule stands aside, the outside
rows added as before and `by_side.stood_aside` saying why, when no outside group is named for
a side, when the names mix front/left and compass words, when a group named for no side shows
more of the label than the sides together, when the sides' photos show none where the groups'
rows count some, and when an engineer decided anything about an outside row of the label (or
added one). Inside still wins when it counts more. On the client study's restored revision 1 the
window row's count falls 38 % (from over the top of one person's unverified count of the
property to inside it) and the exterior door's 25 %; the garage door's is unchanged, and no
row of another label changes. The study's total and its recovery classes do not move: the
structure model puts the dollars in the building's concealed residual instead.

A folded row is as in 7.6, with `rule` `opening_counted_once` and the formula `counted once
per property: see asset <id>`; it keeps its own `count`. In the report the folded rows fold
into the carrying row's line ("Whole property", seen in every group); with rows apart that
line reads "Whole property, other than line N", each row apart is its own line, and a
photograph taken from the counted side also names the lines set apart.

## 8. Going back

| What | Who and when | What is copied into the new revision | What runs again | Gates passed again | Where in the code |
|---|---|---|---|---|---|
| Request corrections at a gate | Engineer, at the open gate | Everything the gate does not recompute, with the corrections applied | See 4.5, 5.4, 6.4, 7.5 | The same gate, then the ones after it | `activities/apply_corrections.py`; `StudyWorkflow._reject` |
| Reopen at the appraisal gate | Engineer, on a `completed` study | The appraisal and its fields, the rooms, photo assignments, components (photos' and engineer-added) and photo outlines | Room step, assets, export (the appraisal is not read again unless corrections are requested there) | appraisal, rooms, components, assets | `workflow/contracts.py` `CARRIED_THROUGH`, `RECOMPUTED_AFTER`; `activities/carry_revision.py` |
| Reopen at the rooms gate | same | the same | Room step, assets, export | rooms, components, assets | same |
| Reopen at the components gate | same | the same, plus each room's inventory | Assets, export | components, assets | same |
| Reopen at the assets gate | same | the same, plus the assets with their quantities, costs and citations | Export (and the conventions step, which skips what this study already taught) | assets | same |
| Restore revision *n* | Engineer, on a `completed` study, *n* not the current revision | Revision *n*'s rows, up to the last gate *n* reached | Everything after that gate | That gate and the ones after it | `api/routes/revisions.py` `restore_revision`; `db/repositories/revision.py` `gate_reached` |

What a reopen or restore never does: analyze a photo again, outline it again, re-vote the
rooms, or draft a room's measurements again when its photos are unchanged
(`MEASURE_DRAFTS_CARRY`, default on: the room takes the draft an earlier run of the study made
from the same photos, at the same model and prompt version; EVAL_REPORT 116). Flags are copied with the rows they are on, so a flagged asset or appraisal is still
flagged in the new revision. The earlier revision's export, report and signature are kept.
The steps after the gate run again in full: the room step rebuilds every room's inventory
after a reopen at the appraisal or rooms gate (model calls), and the assets step classifies
every component again after a reopen at the appraisal, rooms or components gate.
(docs/api/REVISIONS.md; `StudyWorkflow._resumed`.)

The app's report page offers one reopen today: **Start a new revision**, which reopens at the
assets gate (`web/live/live-report.js`). A "Change <step>" control for the other gates is not
in `web/` on `main`; the API supports all four.

## 9. The study-wide lists on the progress page

`GET /v1/studies/{id}/workflow` returns two lists from the running workflow:

* `flagged_photos`: every photo whose analysis was flagged or failed (section 5.1).
* `needs_review_stages`: the gates with something to look at. A gate is added when:

| Gate | Added when | Where in the code |
|---|---|---|
| `appraisal_review` | The appraisal is flagged (section 4.1) | `StudyWorkflow._extract` |
| `rooms_review` | The rooms' re-vote failed | `StudyWorkflow._reconcile_rooms` |
| `components_review` | The room step failed or flagged a room, or a photo was skipped for budget | `_reconcile_rooms`, `_flag` |
| `assets_review` | Any asset is flagged, or the assets step was skipped because the budget could not cover it | `StudyWorkflow._process_assets` |
| any gate | The corrections sent from it were refused when applied (the revision then starts without them and the gate asks again) | `StudyWorkflow._reject` |

Neither list is ever emptied while the execution runs: a gate or photo stays listed after a
later revision fixes it. A reopen or restore starts a new execution with empty lists.
(`StudyWorkflow._mark_needs_review`, `_flag`.)

## 10. Not measured, not verified

* **Thresholds not tuned on data**: the appraisal threshold 0.90 (legacy value), the photo
  room-confidence floor 0.5 (marked "eval-tuned later" in the code), the cost ranges and their
  tolerances (legacy table). No EVAL_REPORT section chose them.
* **Not verified in a running app**: what the screens show for each flag. This page reads the
  API and the code, not `web/`.
* Every rule above was read in the code. The appraisal and photo thresholds were also run
  through the real functions on 2026-11-05 (no model calls): critical fields at 0.60, 0.80 and
  0.89 are flagged and at 0.90 are not; a 20.25 % value gap to the contract price is flagged
  and 20.0 % is not; room confidence 0.49 is flagged and 0.5 is not.

## 11. Docs that disagree with the code

Not fixed here; listed so they can be.

1. **README.md, "Workflow lifecycle"** shows three gates (no components gate), says a rooms
   rejection re-analyzes the flagged photos, and lists `room`, `component`, `photo` at the
   rooms gate. The code has four gates; a rooms rejection re-analyzes nothing; photo
   re-analysis is a components-gate correction (`workflow/contracts.py` `CORRECTION_TYPES`).
2. **README.md, "Object localization"** says the rooms gate waits for every outline and that
   objects are edited at the rooms gate. The outlines run behind the rooms gate
   (`rooms_gate_waits_for_localization`, default false) and objects are edited at the
   components gate (`api/routes/objects.py` `EDIT_STAGE`).
3. **README.md, "Room step"** says a rooms rejection rebuilds the rooms of flagged photos; it
   is a components rejection that does.
4. **docs/api/WORKFLOW.md** says the photos run "analysis, localization, the room step" in
   parallel with the appraisal; with the components gate the room step runs after the rooms
   gate is approved.
5. **`needs_review_stages`** is described as "Stages whose output needs an engineer's
   attention because the budget ran out" (`api/schemas/workflow.py`, `openapi.json`). The
   workflow also adds a gate for a flagged appraisal, a failed or flagged room step, flagged
   assets and refused corrections (section 9).
6. **`vision/analyze.py` module doc** says `single` is the default photo mode; the setting
   `vision_photo_mode` defaults to `decomposed` (`config.py:278`).
7. **The error catalogue** lists `single_photo` (BASIS-CHECK-051) as a flag, but it does not
   flag the room. It has no code for `rooms_vs_bed_bath`, `value_vs_cost`, `input:<what>`,
   `cost:not_priced` or any `structure:` reason, so `review_codes` leaves those out.
8. **AGENTS.md's settings rule** (every setting in `config.py`'s header and `.env.example`):
   `EXTRACTION_REVIEW_THRESHOLD`, `REVIEW_REMINDER_DAYS` and `REVIEW_DEADLINE_DAYS` are in
   neither.
