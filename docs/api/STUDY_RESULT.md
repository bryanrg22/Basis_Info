# Study intake and result: basis and land allocation

The purchase price, the capitalized acquisition costs, the land, the use and the dates are not
in the appraisal or the photographs: the taxpayer or their CPA supplies them (the **intake**).
From them Basis computes the depreciable basis and scales the revision's replacement-cost
schedule to it (the **result**). Method and sources: `docs/review_2026-10-15/BASIS_RESEARCH.md`;
arithmetic: `basis/domain/basis.py`; the intake rules: `basis/domain/intake.py`.

```
B = purchase price − land            (building basis)
CC = Σ capitalized acquisition costs
T = B + CC                           (the depreciable basis)
f = T / Σ RCN;  row_i = RCN_i × f;  Σ row_i = T to the cent
```

## The intake

Set at creation (`POST /v1/studies`, optional `intake` member) or later with
`PUT /v1/studies/{id}/intake` (engineer role; the whole document each time; no
`Idempotency-Key`). `GET /v1/studies/{id}` returns it as `intake` (null until set) with its
`intake_version`, and `GET /v1/studies/{id}/intake` (viewer role) returns it with its entity tag
(below: two engineers cannot overwrite each other's intake unknowingly).
**A study cannot start without it** (below). The takeoff reads
`study.intake.placed_in_service_date` (the cost year), `.state` (the location cost index) and
`.property_use` (27.5 or 39 years for the building and the classification rules' property
class); `.zip` is recorded for the city cost index, a follow-up.

```json
{
  "purchase_price": "650000.00",
  "acquisition_costs": [
    {"category": "title_insurance_owner", "amount": "1250.00"},
    {"category": "recording_fees", "amount": "180.00", "description": "county recorder"}
  ],
  "land_method": "appraisal_site_value",
  "appraisal_site_value": "90000.00",
  "appraisal_effective_date": "2025-03-14",
  "assessor_land_value": "70000",
  "assessor_improvement_value": "430000",
  "property_use": "residential_rental",
  "dwelling_unit_income_share": "1",
  "transient_lodging": false,
  "placed_in_service_date": "2025-05-01",
  "acquisition_date": "2025-04-15",
  "state": "NY",
  "zip": "12345"
}
```

| Field | Rule |
|---|---|
| `purchase_price` | dollars to the cent, above 0; the contract price from the closing statement |
| `acquisition_costs[]` | required, `[]` when the closing statement has no capitalizable line (so `CC = 0` is a statement, not an omission); `{category, amount, description?}`, at most 100. Capitalized categories (Reg. 1.263(a)-2(f), Pub. 551): `abstract_fees`, `title_search`, `title_insurance_owner`, `legal_fees`, `recording_fees`, `survey`, `transfer_taxes`, `broker_commission`, `appraisal_buyer`, `inspection`, `utility_connection`, `seller_obligations_paid`, `other_facilitative`, and `improvements_before_service` (a renovation made after the purchase and before the property was placed in service, the CPA's capitalized amount: it is added to the reconciliation's target, price less land plus the improvements, and spread over the classes pro rata like the closing costs; docs/api/RENOVATIONS.md). Refused with the reason in `errors[].detail`: `points`, `loan_origination`, `mortgage_insurance`, `loan_assumption_fee`, `credit_report`, `appraisal_lender`, `prepaid_interest`, `escrow_taxes`, `escrow_insurance`, `casualty_insurance`, `property_tax_proration`, `prepaid_rent`, `utilities_before_closing`, `refinancing_fees` |
| `land_method` | `appraisal_site_value` (needs `appraisal_site_value`; `appraisal_effective_date` for the date check), `land_appraisal` (needs `land_appraisal_value`; `land_appraisal_date`), `flat_percentage` (needs `flat_land_percentage`, percent of the price, and `flat_land_source`). There is no assessor method and no residual: `assessor_land_value` + `assessor_improvement_value` (both or neither, not both 0) are a check only |
| `property_use` | `residential_rental` (27.5 years) needs `dwelling_unit_income_share` ≥ 0.8 and `transient_lodging: false`; otherwise `nonresidential` (39 years) |
| `placed_in_service_date` | required; when the property was ready and available for its use |
| `acquisition_date` | optional; not after `placed_in_service_date` |
| `state`, `zip` | `^[A-Z]{2}$`, `^\d{5}(-\d{4})?$`; when left out they are filled from the appraisal's `subject.state` / `subject.zip` (newest extraction) and the stored `location_source` says `appraisal`; `intake` when the client gave either |

A violated rule is a `422` problem of type `.../validation` with the rule in `errors[].detail`,
for example `points is not a capitalized acquisition cost: points are prepaid interest, deducted
over the loan's term (Pub. 527); a loan cost, not basis (Pub. 551)`. Nothing is stored on a 422.
`403` for a viewer, `404` for a study not visible, `409 stale-state` for an archived study,
`409 intake-locked` once the study has started (below).

### Versions and concurrent edits (`ETag`, `If-Match`)

The intake carries a version, `intake_version`: 0 while the study has none, 1 for the first
intake (at creation or the first `PUT`), and one more for every write after that, whether or not
the document changed. Its entity tag is the version in quotes, a strong tag (RFC 9110 section
8.8.3):

```http
GET /v1/studies/5f0c6a52-.../intake

200 OK
ETag: "3"

{"study_id": "5f0c6a52-...", "intake": {"purchase_price": "650000.00", "...": "..."}, "intake_version": 3}
```

A client that edits the intake sends the tag back (RFC 9110 section 13.1.1, the lost-update
case):

```http
PUT /v1/studies/5f0c6a52-.../intake
If-Match: "3"

200 OK
ETag: "4"
```

| `If-Match` | Outcome |
|---|---|
| the current tag (or a list holding it) | written; `intake_version` + 1; the response's `ETag` is the new tag |
| any other tag, a weak tag (`W/"3"`), or something that is not a quoted tag | `412 precondition-failed` (`BASIS-STUDY-018`); nothing written, no event; the response's `ETag` is the current tag. Read the intake again, reapply the change, retry with the new tag |
| `*` | written only over an existing intake; on a study with none `412` |
| absent | written (clients that predate the tag compare by reading first), unless the deployment sets `INTAKE_REQUIRE_IF_MATCH=true`: then `428 precondition-required` (`BASIS-STUDY-019`) |

The comparison is made under the study's row lock (`SELECT ... FOR UPDATE`, then `UPDATE ...
WHERE intake_version = <seen>`), so of two concurrent writes with the same tag exactly one
succeeds and the other is a 412. An archived study is still `409 stale-state` first, whatever
the tag. The `study.intake_set` event keeps the intake before and after, and `detail`
`{"version_before": 3, "version_after": 4, "if_match": true}` (`if_match` false: an
unconditional write).

**Invalidation.** The result's pricing depends on the intake (the cost year, the location
factor, the property class). `GET /v1/studies/{id}/result` is computed from the intake as it is
now and checks its pricing against the intake version each priced row recorded when it was
priced, so a client holding a version can tell whether the numbers it shows were priced with
the intake it saved (the result section below says how a stale pricing is reported).

### Locked once the study starts (`409 intake-locked`, EVAL_REPORT 62)

`PUT /v1/studies/{id}/intake` is accepted only while the study is `uploading`. From the start
on (during the run, at a review gate, once completed, once the report is signed) it answers
`409 intake-locked` (`BASIS-STUDY-036`), nothing is written and no event is recorded, whatever
`If-Match` says. An archived study is still `409 stale-state` first.

Why: `POST .../start` is the moment the engineer commits the inputs (it refuses an incomplete
intake, above), and from then on the intake is read by the run and priced into every output:
the cost year, the location factor and the property class go into each cost row's trail, the
basis into the result, the export (`summary.basis`), the report and, once signed, a PDF that
cannot change. An intake replaced in place after that would leave a result, an export or a
signed report computed from inputs the study no longer shows, with nothing marking them stale
(the pricing records the intake version it used, so a stale pricing could be *detected*, but a
signed report could not be). Systems that version inputs feeding a committed output do the same:
a closed accounting period is not edited, it is reopened; a signed envelope is not changed, a new
version is sent. Changing the inputs of a started study is therefore a **reopen with new
inputs** (a new revision that runs the study again on them and is exported and signed on its
own), not an edit in place. **Open:** the reopen that exists (`POST .../reopen`,
docs/api/REVISIONS.md) takes a completed study back to a gate on the rows of its last revision
and keeps its intake; `POST .../restart` runs a cancelled study again from its uploads on the
intake as it is. Neither takes a new intake yet, so today a started study's intake does not
change at all: that is the safe side of the rule, and the reopen that accepts an intake is the
next step on this page.

The lock is decided under the study's row lock, so a write racing a start cannot slip through:
with the start first, the write is `409 intake-locked`; with the write first, the start runs on
the intake as written (tested on the routes). The result (`GET .../result`) still reads the
stored intake; reads are never refused.

### Required before `start`

`POST /v1/studies/{id}/start` refuses a study whose intake lacks a field the output cannot be
produced without (WORKFLOW_REVIEW 2026-10-29 section 5; `basis.domain.intake.missing_for_start`):
the contract price, the closing costs, the land source with its value, the use, the
placed-in-service date and the state. The answer is `422` of type `.../intake-required` with one
`errors` entry per missing field (`loc` `["intake", <field>]`, `type` `missing`, `detail` saying
what needs it); nothing changes on the study. It is checked before the appraisal (`409
appraisal-required`), so a client without an intake step sees it first.

```json
{
  "type": "https://basis.invalid/problems/intake-required",
  "title": "Unprocessable Content",
  "status": 422,
  "detail": "The study's intake lacks 1 field(s) a start needs: state. Replace it with PUT /v1/studies/{id}/intake (docs/api/STUDY_RESULT.md).",
  "instance": "/v1/studies/5f0c6a52-.../start",
  "errors": [
    {"loc": ["intake", "state"],
     "detail": "the location cost index is by state; the appraisal's subject.state is read only after the study starts, so the intake must carry it (zip is recorded for the city index)",
     "type": "missing"}
  ]
}
```

With no intake at all, `errors` lists all six (`purchase_price`, `acquisition_costs`,
`land_method`, `property_use`, `placed_in_service_date`, `state`). The document's own rules make
the first five present on any stored intake, so on a stored intake the one field that can be
missing is `state`: the appraisal fills it only when an extraction already exists at `PUT` time,
which is after the start, and a `zip` alone does not locate the cost index (the index is by
state; the RSMeans city index by ZIP is a follow-up). Studies started before this rule
(EVAL_REPORT section 37) have no intake and run on the deployment's `PROPERTY_CLASS`, `COST_YEAR`
and `COST_LOCATION_FACTOR` settings, as before.

## The result

`GET /v1/studies/{id}/result[?revision=n]` (viewer role). Computed live from the stored intake
and the revision's assets with their cost estimates; the same document is written into the
export at `export_report` as `summary.basis`, so the stored export is the frozen copy and this
route follows a later intake change.

```json
{
  "revision": 3,
  "intake": true,
  "missing": [],
  "worksheet": {
    "purchase_price": "650000.00",
    "acquisition_costs": [{"category": "recording_fees", "amount": "180.00", "description": null,
                            "authority": "Reg. 1.263(a)-2(f)(2)(ii)(H): title registration; Pub. 551"}],
    "capitalized_costs": "180.00",
    "land": "90000.00",
    "land_method": "appraisal_site_value",
    "land_source": "the appraisal's opinion of site value as of 2025-03-14",
    "building_basis": "560000.00",
    "total_basis": "560180.00",
    "property_use": "residential_rental",
    "recovery_period": "27.5",
    "placed_in_service_date": "2025-05-01",
    "acquisition_date": "2025-04-15",
    "state": "NY", "zip": "12345", "location_source": "intake",
    "checks": [
      {"code": "land_share_of_price", "severity": "ok", "message": "land is 13.8 % of the price (expected 5–60 %)"},
      {"code": "land_hierarchy", "severity": "ok", "message": "appraisal_site_value is the best available source"},
      {"code": "land_vs_appraisal_site_value", "severity": "ok", "message": "land is the site value"},
      {"code": "land_vs_assessor_ratio", "severity": "ok", "message": "the assessor's ratio 14.0 % of the price implies land 91000.00; the chosen land differs by -1.1 %"},
      {"code": "land_value_date", "severity": "ok", "message": "the land value is dated 2025-03-14, 32 days from 2025-04-15 (window 365 days)"},
      {"code": "recovery_period", "severity": "ok", "message": "residential rental property, 27.5 years: 100.0 % of gross rental income from dwelling units, not transient (§168(e)(2)(A))"},
      {"code": "placed_in_service_date", "severity": "ok", "message": "placed in service 2025-05-01 (ready and available for its use; mid-month convention)"}
    ]
  },
  "schedule": {
    "assets": 3, "priced": 2, "rcn_total": "16477.00",
    "by_bucket": [{"bucket": "y5", "assets": 2, "rcn": "16477.00"}, {"bucket": "y27_5", "assets": 1, "rcn": "0.00"}],
    "unpriced": ["…asset id…"], "land": []
  },
  "structure": {"building_rcn": {"amount": "…", "source": "appraisal_cost_approach", "…": "…"},
                "components": ["…"], "concealed": ["…"], "outside_model": "…"},
  "depreciation": {"rate": "0.214300", "method": "appraisal_physical_depreciation", "source": "…", "checks": ["…"]},
  "reconciliation": {"status": "reconciled", "building_basis": "560000.00", "rcnld_total": "…", "gap": "…",
                     "gap_share": "…", "tolerance": "0.10", "implied_uniform_factor": "…", "causes": ["…"], "checks": ["…"]},
  "allocation": {
    "building_basis": "560000.00", "closing_costs": "180.00", "total": "560180.00",
    "rcn_total": "16477.00", "rcnld_total": "…", "depreciated": true,
    "factor": "1.037161514", "rows_sum": "560180.00", "residual_cents": 0,
    "by_bucket": [{"bucket": "y5", "rows": 2, "rcn": "16477.00", "allocated": "560180.00", "percent": "100.0",
                   "share": "1.000000", "building": "560000.00", "closing_costs": "180.00"}],
    "by_system": null,
    "by_system_reason": "2 of 2 rows are not mapped to a building system; the schedule is grouped by bucket only",
    "assets": [{"asset_id": "…", "category": "Carpet", "bucket": "y5", "rcn": "1368.52", "allocated": "46526.52", "rounding_cents": 0}, "…"],
    "checks": [{"code": "uniform_factor", "severity": "error", "message": "the schedule's replacement cost new 16477.00 is below the basis 560180.00: scaling every row up by 33.997693755 is the pro-rata step-up the ATG rejects (ch. 3 D(3)–(5)); the schedule is missing items (see not_produced)"}]
  },
  "not_produced": [{"system": "Foundations", "reason": "concealed building system; priced from areas and a systems cost model; no building-systems cost model yet (STUDY_REPORT_SPEC 5.3); …"}, "…"]
}
```

* `worksheet`: the basis with every check (`ok`, `warning`, `error`, `not_checked`). Checks:
  `land_share_of_price` (5–60 %), `land_hierarchy` (a preferred source was available),
  `land_flat_percentage` (always a warning: the rule-of-thumb approach), `land_vs_appraisal_site_value`
  (within 5 %), `land_vs_assessor_ratio` (within 5 %), `land_value_date` (within 365 days of
  the acquisition), `recovery_period`, `placed_in_service_date`.
* `schedule`: the revision's replacement cost new by bucket, whatever the intake; `unpriced`
  assets have no cost (no quantity or no cost row); `land` assets are not depreciable and
  stay out of the allocation.
* `structure` (the structure model, docs/review_2026-10-15/STRUCTURE_MODEL.md; present when
  the study has an appraisal extraction and `STRUCTURE_STEP=on`): `building_rcn` (the
  building's replacement cost new: `source` `square_foot_model` (the RSMeans model sized by
  the matrix, the default) or `appraisal_cost_approach` (`STRUCTURE_RCN_SOURCE`, or whenever
  no living area sizes a model), with `formula`, `inputs`, `assumptions`, `checks`,
  `needs_review` and the model chosen; since 2026-10-31 the square-foot model's `inputs` add
  `baths`, `model_baths`, `heating`, `cooling` and `modifications`, and its `formula` the
  facing page's modifications and alternatives the appraisal's baths, heating and cooling call
  for, STRUCTURE_MODEL.md section 9.1), `components` (the nine RSMeans components: `share`, `top_down`, `itemized`,
  `residual`, `clamped`, `concealed`), `concealed` (the schedule's concealed rows: label, the
  engineer's row as `system`, bucket, component, RCN) and `outside_model` (priced itemized
  rows the model does not include).
* `depreciation`: the rate on every row (`appraisal_physical_depreciation`, else `age_life`),
  its source and checks (`depreciation_age_life`, `depreciation_uniform`); each priced row's
  `rcnld` is in `allocation.assets` and `schedule.by_bucket`.
* `reconciliation`: `status` `reconciled` (|gap| within `tolerance`, 10 %), `unreconciled`
  or `not_checked`; `building_basis` (B), `rcn_total`, `rcnld_total`, `gap` (B − RCNLD),
  `gap_share`; `implied_uniform_factor` (T / ΣRCN: what the old step-up would have been, a
  diagnostic only); `by_component`, `unassigned_remainders` (a component whose residual no
  row holds: Specialties with `STRUCTURE_SPECIALTIES_RESIDUAL=report`; empty by default, where
  the residual is the `specialties_residual` building row), `outside_model`,
  `unpriced_assets`, `appraisal_check` (the appraiser's own depreciated cost against the price
  less the appraisal's site value); `causes`: the guide's five (ATG ch. 3 D(6)) each with what
  this study's data says; `checks`.
* `allocation`: one factor on every priced row: with `depreciated: true` (the structure path,
  only when the reconciliation is `reconciled`) the factor is `T / ΣRCNLD` and the
  `rcnld_factor` check says so; without structure inputs it is `T / ΣRCN` and the
  `uniform_factor` check is a warning for a write-down (f < 1, ATG ch. 3 A(6)) and an error
  for a step-up (f > 1, ATG ch. 3 D(3)–(5)). `by_bucket` with `percent` (to 0.1), `rcnld` and
  the pro-rata block (`building` + `closing_costs` = `allocated`; the columns sum to B and
  CC); `by_system` (the twelve building systems; every row is mapped by its label, a row with
  no label is Miscellaneous Building Components); `assets` with `rcnld`, `label`,
  `concealed` and the cents the largest-remainder rule moved; `rows_sum` equals `total` by
  construction. `assets` (and every list of rows in the result) are in the revision's row
  order: by room, label and category, rows equal on those in an order that is the same in
  every revision of the study (docs/api/REVISIONS.md section 8, EVAL_REPORT 118). The order
  matters to the cent: the depreciation and the allocation each round to the cent so that
  they sum, and each gives its last cents to the first of the rows whose remainders tie, so
  two revisions with the same content now allocate every row the same. A revision built
  before that order was recorded is listed, and its cents placed, in asset-id order, as it
  always was.
* `not_produced`: the concealed systems no priced structure row answers in this schedule (all
  thirteen when the structure model did not run), so the gap is explicit. The Specialties
  residual is a remainder, not a system, and is never listed.
* `cost_index`: the time index the revision's dollars rest on (COST_INDICES.md section 10):
  `cost_year`, `status` (`published`: the year's RSMeans index is loaded; `missing`: no
  index for the year, the latest loaded one is applied and every priced row is flagged
  `cost:YEAR_INDEX_MISSING`; `converted`: the stored value is a conversion from another
  series, flagged `cost:YEAR_INDEX_CONVERTED`), `factor`, `applied` (the index value and
  citation), and when not `published` `needed` (the value the engineer must enter, in words),
  `how` (`POST /v1/cost-indices`, the CLI, or the refresh job) and `assumption` (the text
  written on every priced row). Null without structure inputs.
* `missing`: `["intake"]` (no worksheet, no allocation; the schedule is still returned),
  `cost_index` (no loaded index for the cost year; see `cost_index`),
  `building_rcn` (no cost approach and no living area), `depreciation` (no rate), or
  `allocation` (nothing priced, or the reconciliation is `unreconciled` or `not_checked`: the
  allocation is withheld rather than scaled, and the diagnosis says what to fix), or
  `blockers` (below). Nothing is fabricated.
* `blockers` (EVAL_REPORT 78): every reason a dollar the report would show would stand on
  something missing. While one remains the allocation is withheld, so no report is rendered
  and none can be signed (`409 REPORT_NOT_SIGNABLE`); the export's report-skipped reason names
  each. Each is `{code, message, assets, fix}`: what is missing in the reviewer's words, how
  many assets it holds (0 for a study-level input) and where the engineer supplies it.

  | `code` | when | where it is fixed |
  |---|---|---|
  | `input:gla` | no living area: no room has a floor area | appraisal review: `improvements.gla_sqft` |
  | `input:stories` | no story count: the smoke alarms and the building model's type (and, with `MEASURE_FORMULA_FALLBACK=true`, the footprint formulas of the roof, siding, gutters and landscaping) | appraisal review: `improvements.stories`, or `structure_model` at the assets review |
  | `input:garage_area` | a garage room with no garage SF and no car count | appraisal review: `cost_approach.garage_sqft` or `improvements.garage_cars` |
  | `input:basement_area` | a basement room with no printed basement area | appraisal review: `improvements.basement_area_sqft` |
  | `input:basement_finish` | the basement's finished share is not printed | appraisal review: `improvements.basement_finish_percent` |
  | `input:site_area` | no site area for landscaping (only with `MEASURE_FORMULA_FALLBACK=true`) | appraisal review: `site.area_sqft` or `site.area_acres` |
  | `input:roof_area`, `input:siding_area`, `input:gutter_length`, `input:landscaping_area` | no measurement of the roof, the walls (siding), the eaves (gutters) or the lawn: no lidar draft at the address, the lidar's draft refused (the row's `draft_not_used` says why), or no public records gather asked for; Basis does not estimate these from the appraisal's area and stories (EVAL_REPORT 169, `MEASURE_FORMULA_FALLBACK` false, the default). One blocker per quantity: the first row of the label waits, its other rows are measured with it | assets review, on that row: trace it in the measure tool (a traced `measurement`) or type the quantity (an `asset` correction's `quantity`, `quantity_unit`, `quantity_source`: docs/api/OVERRIDES.md section 4) |
  | `input:exterior_area`, `input:room` | a measured item in an exterior room, or in no room | assets review: the measured quantity (an `asset` correction's `quantity`, `quantity_unit`, `quantity_source`, or a traced `measurement`: docs/api/OVERRIDES.md section 4) |
  | `input:room_type` | a measured item in a room of unknown type | rooms review: the room's type |
  | `input:count` | a counted item with no count | components review: the count |
  | `input:cabinet_run` | a cabinet or countertop run (the room's perimeter is not one) | assets review: the measured quantity |
  | `input:model_class` | no quality rating: the RSMeans class would be assumed | appraisal review: `improvements.quality`, or `structure_model` |
  | `input:cost_data_date` | the cost approach prints no cost-data date | appraisal review: `cost_approach.effective_date_of_cost_data` |
  | `input:location` | no ZIP or state with an RSMeans location factor | appraisal review: `subject.zip` or `subject.state` |
  | `input:cost_year` | no placed-in-service date or effective date within the index | appraisal review: the effective date |
  | `input:takeoff_areas_typical` | `TAKEOFF_AREAS=typical` | the setting |
  | `unpriced` | the cost table has no row, or prices per a unit the takeoff does not measure | the cost table, or the measured quantity at the assets review |
  | `cost_material` | the cost table prices these assets' labels in other materials than theirs (`cost:MATERIAL_ROW_MISSING`; another material's price is not used: docs/api/COST_MATERIALS.md, EVAL_REPORT 117); `assets` counts them | assets review: the unit price (the cost book's line for the material); or components review: the material |
  | `unclassified` | the classifier was unavailable or gave no usable answer | assets review: the asset's class |
  | `appraisal_fields` | no extracted appraisal fields | the appraisal review |
  | `building_rcn`, `depreciation`, `cost_index` | as in `missing` | as in `missing` |
  | `measure:draft_unverified` | a row priced on a measurement Basis drafted (`MEASURE_DRAFTS_EXTERIOR`, `MEASURE_DRAFTS_INTERIOR`), not verified, whose exposure (its expected error times its priced total) was above `MEASURE_DRAFT_VERIFY_USD` (default $250) when it was priced; `assets` counts them (docs/api/MEASURE_DRAFTS.md, EVAL_REPORT 110) | assets review: verify or edit this measurement in the measure tool, or enter the measured quantity |

  A row held by a missing input is written with quantity 0, no cost, the review reason
  `input:<code>` and its cost row reading `missing input: <what>`: no typical area, default
  count, assumed story or placeholder price is ever recorded as if measured. The roof, siding,
  gutter and landscaping rows also say where their quantity came from (EVAL_REPORT 169): the
  takeoff inputs `measure_source` (`lidar_draft`, `engineer`, `waiting`, `with_row`) and
  `measure_source_text` (for example "no measurement: entered by the engineer (roofer's
  report)", or "waiting for the engineer: no lidar was read for this study ..."). Depreciation is
  the appraisal's physical depreciation, else the age-life ratio of its printed ages; the total
  depreciation never stands in for physical.

All money is a string with two decimals; the factor has nine places and is applied at full
precision; rows round half up and the residual cents go to the largest remainders (the rule is
stated in `basis/domain/basis.py`). The example's allocation block mixes two states for
brevity: a reconciled structure path carries `rcnld` on every row and a factor near 1.

### Renovations and component ages (EVAL_REPORT 102)

Two members appear only when they have something to say, so a study without renovations or
ages answers exactly as before (byte for byte; EVAL_REPORT 102):

* `component_ages`: every acquisition row an engineer gave its own age (docs/api/OVERRIDES.md
  section 7): `{asset_id, label, category, effective_age, year_installed, economic_life, rate,
  replaced_rate, source, source_detail, reason, rcn, rcnld}`. `rate` is `age / life` and is what
  the row was depreciated at instead of `replaced_rate` (the appraiser's); `effective_age` and
  `rate` are null when the age cannot be used (blocker `component_age`).
* `renovations` (the study has a renovations document, or its assets were built with one;
  docs/api/RENOVATIONS.md): `version` (the document's) and `built_with_version` (the assets'),
  `projects[]` (each with its dates, invoices, capitalized amount, `bonus` default from its own
  contract or work-start date, and for an after-service project `estimate_total`, `factor`
  (capitalized / estimates, 9 places), `estimate_gap_share`, `rows[]` `{asset_id, label,
  category, bucket, schedule_class (the bucket or qip), estimate, allocated, rounding_cents,
  qip_reason}`, `by_class[]` and `rows_sum` = the capitalized amount), `dispositions[]`
  `{asset_id, label, category, project, bucket, parent (building or own_asset),
  parent_placed_in_service, disposition_date, tax_year, share, unadjusted_basis, bonus,
  depreciation_by_year[], allowed_or_allowable, adjusted_basis, treatment (election_required
  or whole_asset), method, reason}`, `dispositions_by_year[]`, `exterior_brackets`,
  `acquisition_bonus_rate`, `renovations_basis` (the after-service schedules' total) and
  `checks[]` (warnings).

A project's rows are not in `schedule`, `structure`, `reconciliation` or `allocation`: those are
the acquisition's, as if the project's photographs had not been taken. A renovation blocker (in
`blockers`, listed in docs/api/RENOVATIONS.md section 4) withholds the allocation like any other.

## What the takeoff drew on: `summary.takeoff` in the export

Next to `summary.basis`, the export's summary carries `takeoff`: what the revision's quantities
and prices were drawn from, read back from the stored rows (EVAL_REPORT section 37). Every asset
row already carries its own `takeoff_inputs` (`room_area_source`: `gla_share`,
`basement_share`, `garage_area`, `typical_for_room_type`, `default_150_sf`; `quantity_source:
appraisal_derived` for the roof, siding, gutters and landscaping; `needs_measurement` for a site
item the appraisal cannot size; `quantity_source: engineer` with `measured_by_engineer` and
`computed_quantity` for a quantity the engineer measured, and `measurement`, an object, when it was
traced: the shape, the image's source, date and pixel size, the scale, the method and the expected
error, docs/api/OVERRIDES.md section 4); with `TAKEOFF_SKETCH=on` and a sketch table in the
appraisal, `sketch_check` on the roof, siding, gutter, landscaping, garage and patio rows: one
sentence saying whether the appraisal's sketch was used, with its living area, the printed GLA, how
far apart they are and the tolerance, and `footprint_source: sketch` when the footprint is the
sketch's ground floor, EVAL_REPORT 96; with `TAKEOFF_SKETCH_OUTLINE=on` as well and an outline read
from the PDF's line work, `perimeter_field` on the roof and `ground_perimeter_field` and
`upper_perimeter_field` on the siding read `sketch.ground_perimeter_ft (drawing, page N)`, the
assumptions say "perimeter read from the appraisal sketch's outline" in place of the 1.5:1
rectangle, and `sketch_outline` gives the reason when an outline that was read is not used,
EVAL_REPORT 100), its `cost_source` text and its `cost_trail` (how its cost was reached, as data,
recorded when it was priced: docs/api/COST_INDICES.md, "Per-asset cost
trail"); `summary.takeoff` is the study-level view the end-to-end scorer prints.

```json
{
  "cost_year": 2024,
  "location_factor": "1.010",
  "cost_year_source": "placed in service 2024-03-01 (intake)",
  "location_source": "zip 10001 (intake): 100-102 New York 1.01, RSMeans Residential 2020 Location Factors - Residential p.720",
  "cost_year_assumption": "no published cost index for 2024 is loaded; the latest, 239.1 (Jan 2020, est.), is applied. Enter the 2024 Historical Cost Index (RSMeans quarterly Construction Cost Index or the year's book; POST /v1/cost-indices or python -m basis.costs.refresh enter) before the study is signed",
  "property_class": "nonresidential",
  "property_class_source": "intake property_use",
  "area_sources": {"appraisal_derived": 4, "gla_share": 212, "typical_for_room_type": 9},
  "needs_measurement": 15
}
```

* `cost_year`, `location_factor`: the cost rows' values (one per revision; null when the rows
  disagree or none has one).
* `cost_year_source`, `location_source`: in order of preference the intake (`placed in service
  <date> (intake)`, `zip <#####> (intake): <city row>`, `state <XX> (intake): mean of <n> <XX>
  cities`), the appraisal (`appraisal effective date <date> (<field> (<source>))`, `zip` /
  `state ... (subject.zip|subject.state (<source>))`), the setting (`COST_YEAR setting`,
  `COST_LOCATION_FACTOR setting`); the location source cites the RSMeans Residential 2020
  Location Factors row (or the cities averaged) with its page (EVAL_REPORT 45,
  COST_INDICES.md); a candidate that was given but unusable (a year before the 1970-2020
  Historical Cost Index, a ZIP or state not in the table) is named after a semicolon.
* `cost_year_assumption`: present when no index is loaded for the cost year (the store,
  docs/api/COST_INDICES.md, holds the 2020 books and whatever the firm or the refresh job added):
  the rows are priced at the latest loaded index and flagged `cost:YEAR_INDEX_MISSING`; null
  otherwise. `cost_year_conversion`: present when the year's stored value is a conversion from
  another series (`cost:YEAR_INDEX_CONVERTED`). Each asset's `cost_source` text carries the
  index values and citations behind both factors.
* `property_class`, `property_class_source`: `intake property_use` or `PROPERTY_CLASS setting`.
* The source members are null on an export whose rows were written before section 37, or
  priced from the settings alone with no intake: nothing is inferred from text.
* `area_sources`: the assets by quantity source; `needs_measurement`: the site items awaiting one.
