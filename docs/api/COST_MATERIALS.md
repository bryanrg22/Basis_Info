# A component is priced by its material

EVAL_REPORT 117. The cost table (`COST_TABLE_PATH`, `basis/domain/cost_table.py`) used to have
one row per component label, and each row is one line of the cost book: the driveway row is
the 4-inch concrete line. An asphalt driveway was priced on it, at 3.7 times the book's asphalt
line, and nothing told the engineer the table had not looked at the material. The table now
says which materials each row's line is for and may carry a row per material; pricing picks
the row for the component's label **and** material, and says on the cost trail which row
priced the asset and what it assumes.

Nothing here adds a route. It changes what `GET /v1/studies/{id}/assets` (and the export)
returns on `cost.trail`, adds three review reasons and one result blocker, and one setting.

## 1. The table

A row may list `materials`: the values of the component vocabulary
(`basis/vision/schemas.py` `Material`) its cost line is for. A label may carry `variants`:
more rows, each with its own book line, source, assumption and `materials`, in the label's
takeoff unit.

```json
"driveway": {
  "unit": "SF", "material": ..., "labor": ..., "total_incl_op": ...,
  "source": "RSMeans Residential 2020 32 06 10.10 0310, p. 644",
  "assumption": "4-inch concrete",
  "materials": ["concrete"],
  "variants": [
    {"unit": "SF", "material": ..., "labor": ..., "equipment": ..., "total_incl_op": ...,
     "source": "RSMeans Residential 2020 32 06 10.10 0021, p. 644",
     "assumption": "2-inch asphaltic concrete, no base",
     "materials": ["asphalt"]}
  ]
}
```

* A row with **no** `materials` prices the label whatever it is made of (an outlet, a
  refrigerator, a light fixture: the book does not price it by a material of the vocabulary).
  A table written before section 117 has no `materials` anywhere and prices exactly as before.
* A row with `variants` must list its own `materials`; no material appears twice under one
  label; every listed material is a value of the vocabulary (a misspelt one would match no
  component and leave that material unpriced); `unknown` and `other` are never listed (they
  name no material); a variant is in the label's takeoff unit. A table that breaks any of
  these is refused when the worker starts.
* A variant's name is `<label>@<its first material>`: `driveway@asphalt`.

The prices are licensed and stay in the private file. In the firm's table today 26 of the 72
labels are priced by material, with 33 rows in other materials: the 15 labels and 25 rows of
section 117.3, and the 11 labels and 8 rows of section 122.3, which read the other 57 labels
against the cost book (stairs, railings, baseboards, wainscoting, built-in and closet
shelving, floor tile, ceiling finishes, blinds, bathroom accessories and retaining walls).

The other 46 labels list no materials, each for a reason section 122.3 records:

* **The line names no material** (26): equipment and devices, priced by size, capacity or
  grade. A refrigerator recorded as `metal` or an outlet recorded as `plastic` is priced the
  same.
* **The label is the material** (7): `carpet`, `hardwood_floor`, `laminate_flooring`,
  `vinyl_flooring`, `concrete_floor`, `concrete_pad`, `mirror`.
* **The book prints the item in one material, or its line in another material is another
  item** (11): vanities (wood casework), toilets (vitreous china), crown moldings (wood), a
  shed; and kitchen cabinets, interior doors, vents and signs, whose other-material lines are
  outdoor casework, closet bi-folds, ceiling diffusers and other kinds of sign. Declaring them
  would leave another material unpriced with no line of the book for the item to price it
  from.
* **Open** (2): `fireplace` and `shower`. The book does print them in other materials, but the
  material the photo analysis records for them describes a part (a wood mantel, a glass
  door), so declaring them would leave rows unpriced for the wrong reason (section 122.5).

A row may be the same book line under two labels: a tile wainscot (`wainscoting@ceramic`) is
the wall tile's line (`wall_finish@ceramic`). A line the book prices per riser or per linear
foot is converted to the label's unit by the row's stated assumption (`stairs@fabric`: box
stairs with pine treads for carpet at 14 risers per flight), as the label's own row is.

A row in another material is only as good as the material recorded. Section 122.7 opened the
photographs behind the rows its new lines priced on the recorded exports: a stair recorded as
metal was a painted wood stair, priced by a steel stair row at 4.87 times the wood flight with
nothing on the row to say so, and a ceiling recorded as wood was open joists. A material match
is never flagged. Those two rows (`stairs@metal`, `ceiling_finish@wood`) were removed on
2026-12-01: a stair recorded metal or steel and a ceiling recorded wood are left unpriced
(section 2, last row) until the engineer corrects the material or sets a price. Of the 33
rows that remain, 14 are more than twice their label's own row or under half of it, so one
misread material can still be a large change in dollars; what to do about that in general is
open (section 122.9). Before adding a row for a material, open the photographs of the rows it
would price.

## 2. Which row prices a component

| The component's material | The row | `base.material_match` | The asset |
|---|---|---|---|
| listed by one of the label's rows | that row | `material` | as any priced row |
| the label's row lists no materials | the label's row | `label` | as any priced row |
| not identified: none, `unknown`, `other`, or a word outside the vocabulary (free text an older revision holds: `Asphalt shingle`) | the label's row, with the material it assumes | `assumed` | priced; flagged `cost:MATERIAL_ASSUMED` |
| identified, and no row of the label lists it | none | (no base: the row is unpriced) | **not priced**; `cost:MATERIAL_ROW_MISSING`; the result's blocker `cost_material` |

The last row is the money rule (`AGENTS.md`, EVAL_REPORT 78): another material's price is a
substitute value, so it does not reach dollars. The row keeps its quantity; its cost row has no
amounts and its source says what is missing, for example:

> missing: no cost row for 'window' in aluminum: the cost table prices it in vinyl, plastic,
> wood (window); not priced as another material

The engineer clears it in one of two ways, both existing controls:

1. **Set the unit price at the assets review** (docs/api/OVERRIDES.md section 3), with the
   cost book's line for the material as its source. The trail becomes `engineer_price` and
   keeps the table's refusal as `replaced` (`kind` `unpriced`, `missing` the text above).
2. **Correct the material at the components review** (`component` correction, `material`).
   The next revision prices the row for the corrected material. The value is one of the
   vocabulary's (or null): anything else is refused with a 422 at the correction's `after`
   whose message lists the allowed values (`BASIS-CORRECT-049` in the workflow), so a
   correction can never name a material the table cannot compare. Before this change the
   field took any text.

**"Identified" means one of the vocabulary's.** A component whose stored material is free
text (typed before the check existed, or written by an older revision) is not an identified
material with no row: it is a material that was not identified, priced on the label's row and
flagged, and its cost source names the word ("priced as vinyl: the material 'Painted timber'
is not one of the material list's"). Only a material the vocabulary names and the table does
not price (an aluminum window, brick paving) is left unpriced.

An operator can also add the material's row to the cost table; it prices the studies that run
after the worker restarts, never a revision already priced.

A concealed row of the structure model has no material; the small systems' labels list none,
so they are priced as before.

## 3. What the cost trail says

`cost.trail.base` (docs/api/STUDY_RESULT.md "The cost trail") gained three members and one
meaning:

| Member | |
|---|---|
| `row` | The row's name in the table: the label, or `<label>@<material>` |
| `materials` | The materials the row's line is for; `[]` when the line is for any |
| `material` | The component's material as it was compared (lower case); null when it was not identified |
| `material_match` | `material`, `label`, `assumed` (section 2), `other` (`COST_MATERIALS=flag` only), or null for a row priced before section 117 or with `COST_MATERIALS=label` |
| `assumption` | Unchanged: the row's stated assumption (`4-inch concrete`) |
| `source` | Unchanged: the row's book, line and page |

So beside "Cost table: $x" the app can print which row priced the asset and what it assumes:
"priced as asphalt (2-inch asphaltic concrete, no base), RSMeans Residential 2020 32 06 10.10
0021, p. 644", or, for an assumed material, "priced as concrete (4-inch concrete): the material
was not identified". On an engineer-priced row the same members are under `replaced.base`
(what the table would have used). The app part is in `web/FRONTEND_BACKLOG.md` section 27.

## 4. Review reasons and the blocker

| Reason | When | Priced | Code |
|---|---|---|---|
| `cost:MATERIAL_ASSUMED` | the material was not identified and the label is priced by material | yes, on the label's row | BASIS-COST-007 |
| `cost:MATERIAL_ROW_MISSING` | the material is identified and the table has no row for the label in it | no | BASIS-COST-008 |
| `cost:MATERIAL_MISMATCH` | `COST_MATERIALS=flag` only: the same case, priced on the label's row | yes | BASIS-COST-009 |
| `cost:ENGINEER_MATERIAL_NOT_PRICED` | one item seen in several rows: an engineer set the material on a row that does not carry the item's quantity, and the carrying row's material is another one | yes, on the carrying row's material | BASIS-COST-010 |

The first three are written only on a row that has a quantity of its own. A row whose quantity
another row carries (one item seen in several photo groups, measured once) has no dollars: the
table is not asked about its material, so it is never unpriced, never a `cost_material` blocker
and never flagged as assumed (EVAL_REPORT 118.9).

`GET /v1/studies/{id}/result` `blockers` lists `cost_material` with the number of rows left
unpriced for their material; the allocation and the report are withheld while it is there, as
for any unpriced row. Like the other blockers it is recorded for the operators with the rows it
holds (`GET /v1/ops/client-errors`, kind `study_input`; docs/api/CLIENT_ERRORS.md), which is
where a row the cost table lacks shows up across firms. A row that is only
`cost:MATERIAL_ASSUMED` is priced and holds nothing: approving the assets review as it is
accepts the assumption, which the trail and the report's cost source state.

A row the engineer priced carries none of the three (the engineer's price stands on no row).

**A quantity several rows share** (the roof seen in three photograph groups, measured once) is
priced once, on the carrying row, by that row's material; the report prints that material on
the item's line. The other rows have quantity 0 and no dollars, so the table is not asked about
their own material: they are priced at $0.00 on the label's row with `material_match` null and
none of the three reasons, whatever the setting. Correcting the material on any of the rows
makes that row the carrying row (docs/api/REVISIONS.md section 8, EVAL_REPORT 118.9), unless
another row holds the carry by an engineer's quantity, or by another engineer's decision and
the carry from the revision before. Then the engineer's material is not the one priced or
printed, and both rows say so: `cost:ENGINEER_MATERIAL_NOT_PRICED`, with
`takeoff.inputs.material_not_priced` on each naming the other row's photo group and the two
materials in words ("An engineer set this item's material to metal on the row in "Side". The
quantity is carried by this row, so the item is priced and printed as asphalt, this row's
material."). Who carries is not changed for it. The flag goes when the two materials agree or
the other row's material is cleared (EVAL_REPORT 118.10).

## 5. The setting

`COST_MATERIALS` (default `strict`):

| Value | An identified material with no row | A material not identified |
|---|---|---|
| `strict` | not priced, `cost:MATERIAL_ROW_MISSING`, blocker | the label's row, `cost:MATERIAL_ASSUMED` |
| `flag` | the label's row, `cost:MATERIAL_MISMATCH` | the label's row, `cost:MATERIAL_ASSUMED` |
| `label` | the label's row, nothing said (before section 117) | the label's row, nothing said |

Section 117.5 measured the three on the recorded exports and chose `strict`.

## 6. Studies already priced

A revision's dollars never change: a revision priced before this change keeps its prices and
its trails (`material_match` null). The material rows apply to the next pricing of the study:
a new revision after a rejection or a reopen, or a reprice (`POST
/v1/studies/{id}/assets/reprice`, docs/api/REPRICE.md), which carries every classification and
prices every row again with no model call. So a study signed before this change, when it is
reopened or repriced, can show rows flagged `cost:MATERIAL_ASSUMED` and rows left unpriced for
their material that its earlier revisions did not have; an engineer's unit price on a row
stands through it (docs/api/OVERRIDES.md section 8). The setting is not part of the recorded
pricing method (`pricing.priced_with.method`), so changing it does not mark any revision stale.

## 7. Deployment: the API prices too

Two processes price. The worker prices every revision (`process_assets`). The API prices the
**reprice preview** (`GET /v1/studies/{id}/assets/reprice`, docs/api/REPRICE.md): it runs the
rebuild's own code in the API process, inside a rolled-back savepoint, with the API's settings
and the API's copy of the cost table. So:

* **The API and the worker must run the same `COST_MATERIALS` and the same cost table file.**
  With both `strict`, the preview shows the row its rebuild will leave unpriced (its `after`
  has no total) and the rebuild writes exactly the previewed amounts (tested). If the API is on
  `label` and the worker on `strict`, the preview shows no change and the rebuild unprices a
  row; the reverse shows a loss that does not happen.
* `COST_MATERIALS` is part of the reprice fingerprint (with the table's path), so a preview
  computed before the API's setting changed is refused at the POST (409
  `reprice-inputs-changed`). The fingerprint is the API's view only: it cannot see the worker's
  setting, and it carries the table's path, not its contents.
* `COST_MATERIALS` is not part of the recorded pricing method
  (`pricing.priced_with.method`), so a revision is never marked stale because the setting
  changed; each row's trail says how it was priced (`base.material_match`).
* Each process reads the table once, at start: after the file changes, restart the worker and
  the API together. An older build reads a table with `materials` and `variants` as a table
  without them (it ignores the members), so the file can be updated before the code.
* Order: worker before API, as for every change both run; then check one preview against its
  rebuild.
