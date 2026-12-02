# The study report and the preparer's schedule

What the export step writes for the engineer to sign and the preparer to import, and how to
fetch it. Design and decisions: `docs/review_2026-10-15/STUDY_REPORT_SPEC.md` section 11.
Code: `basis/report/` (model, schedule, exhibit, render, the Typst template and the bundled
IBM Plex Sans), `basis/activities/export_report.py`, `basis/api/routes/report.py`,
`basis/db/repositories/report.py` (inputs and signatures, migration 0020); the client is
`web/live/live-report.js` (the Schedule screen's "Client report").

## Files

After the assets review is approved, the export step writes, next to `rev-<n>.json`:

| File | What |
|---|---|
| `rev-<n>.report.pdf` | The report, in ATG chapter 4 D.1-D.9 order with Exhibits A (photographs with each object a schedule line counts outlined and numbered, captioned with the report lines; an outlined object the study does not count, such as a window on a neighbouring house or furniture whose row was removed, is not marked, and each caption also names what the study records in the photograph and never outlines (a floor, a driveway, siding) with the line it supports, as Appendix 1's "seen in" already says of the line: EVAL_REPORT 115 and 116), B (cost source reconciliation by system) and C (the C.1-C.13 checklist), and Appendix 1 (every line). |
| `rev-<n>.schedule.csv`, `rev-<n>.schedule.xlsx` | The preparer's schedule in the generic layout, one row per report line: IRC section, asset class, life (GDS and ADS), method, convention, dates acquired and placed in service, basis, bonus eligibility, statutory bonus default and its source, authority. Rows sum to the depreciable basis to the cent. Vendor import layouts are rendered on request (below), not stored. |

The `export.written` event records them under `detail.report`: `files` (uri and sha256 of
each) and `draft`, or `skipped` (`code`, `message`) when there is nothing to report.

## What is checked before anything is written

* The allocation exists. When the result withheld it (`summary.basis.allocation` is null;
  `summary.basis.missing` names why), the report is skipped with `BASIS-REPORT-002` and the
  export completes as before.
* Every total ties to the cent: lines, classes, categories, schedule rows, and price plus
  capitalized costs less land, all against the depreciable basis (`BASIS-REPORT-003`).
* Every export asset is on exactly one line: a priced line, folded into the line its
  quantity was measured with (`takeoff_inputs.measured_with_asset`: the site-wide
  landscaping, the roof, and a driveway or fence several photo groups show, which is one
  item: docs/api/REVIEW_RULES.md 7.6), or listed as awaiting a measurement outside the totals
  (`BASIS-REPORT-004`).

Systems with no priced line (`summary.basis.not_produced`) are disclosed in the limiting
conditions, not refused.

## Order of the lines (EVAL_REPORT 118)

Lines are ordered by class, category, location and description. Lines equal on all four keep
the order of the export's assets, which is the same in every revision of a study
(docs/api/REVISIONS.md section 8), so two revisions with the same content print the same
schedule: the reports differ in the revision number, the study date and the signature only.
A line that stands for several rows (a quantity measured once for all of them) lists the
carrying row first, then the others in the export's order. Everything it prints is the
carrying row's: the category, the class, the dollars and the material, which is the material
the cost table priced the quantity on (docs/api/COST_MATERIALS.md). Which row carries is
settled when the assets are built, an engineer's decision first (REVISIONS.md section 8). An
export whose rows record no lineage (written before EVAL_REPORT 118) is reported as it always
was: ties by asset id (for a copy made by a reopen at the assets review, by the id of the
asset each row copies).

## Renovations (EVAL_REPORT 102)

A study whose result has `renovations` or `component_ages` (docs/api/RENOVATIONS.md) adds, in
section 8 of the report: "Components depreciated on their own age" (line, age, year installed,
life, rate and the rate it replaced, source); "Renovations placed in service after the building"
(each project's dates, invoices, capitalized amount and who confirmed it, the estimates that
apportion it, the bonus default and its source, and its lines, numbered after the
acquisition's); "Dispositions of replaced components" (each removed line with its basis,
depreciation allowed or allowable and adjusted basis, the totals by tax year, the method of each,
and the note that a portion of the building is disposed of only with the partial disposition
election, made on the timely filed original return for that year and not later by Form 3115);
and "Renovation evidence" (invoices, after photographs, dated views as corroboration only). The
preparer's schedule (CSV, XLSX and every vendor profile) lists the acquisition's lines, then
each renovation's with its own acquisition and placed-in-service dates and bonus default (a QIP
line as 15-year straight line); the acquisition's rows sum to the depreciable basis, each
renovation's to its capitalized amount, all of them to the two together (`BASIS-REPORT-003`
otherwise). Dispositions are not schedule rows: they are the preparer's entries for the year
(Form 4797 and the asset's removal), listed in the report and the result. The convention for 5,
7 and 15-year lines is half-year as printed; mid-quarter is the preparer's 40 % test, not
applied to the dispositions either. A study without them renders the same bytes as before.

## Draft and final

The report is a DRAFT (watermark, placeholders) until it has the firm's profile, the study's
answers (taxpayer; who photographed the property and when, so the certification states a
site visit only when there was one) and the engineer's signature in Basis (below). The
export step's draft carries the inputs stored when it ran.

## Fetching

`GET /v1/studies/{id}/report?format=pdf|csv|xlsx[&revision=n][&variant=final|draft][&profile=<name>]`,
for a viewer or above of the study. The default revision is the latest exported. The response is
the file as an attachment, with the recorded sha256 as a strong `ETag` (`If-None-Match` gives
304). `format=pdf` is the signed report once the revision is signed (file name
`...-report-signed.pdf`), else the draft; `variant=draft` always gives the draft.

| Case | Answer |
|---|---|
| Nothing exported, revision never exported, file or bytes missing | 404 `BASIS-REPORT-006` |
| The export skipped the report | 404 with the skip's code (usually `BASIS-REPORT-002`) and its message |
| Another firm's study | 404 |
| An unknown `profile` | 422 (`profile` is ignored for `format=pdf`, as `variant` is for the schedule) |

## Vendor import profiles

`GET /v1/studies/{id}/report?format=csv|xlsx&profile=<name>` renders the same schedule rows in
a fixed-asset package's import layout, from the stored export, at request time: the export step
writes only the generic files. Every profile keeps each line's allocated cost, so its rows sum
to the depreciable basis to the cent, and the bytes are deterministic (the `ETag` is their
sha256; `If-None-Match` gives 304). The file name ends `-schedule-<profile>.csv|xlsx`. Research,
sources and every mapping decision: `STUDY_REPORT_SPEC.md` 11.5.1; code `basis/report/vendors.py`.

| `profile` | Package | Format the package reads | Built from | Verified against the software |
|---|---|---|---|---|
| `generic` (default) | any; the stored file | csv, xlsx | Form 4562 Part III columns | n/a (it is the stored file) |
| `fixed_assets_cs` | Thomson Reuters Fixed Assets CS | xlsx (its Import Spreadsheet), csv | Thomson Reuters' published import fields and limits: 45-character description without quotes or commas, Method `M`, Life, ADS Life, Real property `R`, Force Mid Qtr `N`, memos carrying the line and the bonus default | **no** |
| `sage` | Sage Fixed Assets Depreciation | xlsx, csv (Custom Import Helper, columns mapped by name) | the user guide's Appendix C: Property Type `P`/`R`, dates MM/DD/YYYY, method `MA` + `168 Allow %` when the statutory bonus default applies else `MF`, Declining Balance % 200/150/100, lives as YYMM (`2706`), Mid-Quarter Flag `N` | **no** |
| `proconnect` | Intuit ProConnect Tax; Lacerte (csv or xls only) | xlsx, csv | Intuit's own Depreciation template and data rules: its 17 headings in order, 25-character description, mm/dd/yyyy, Category 1-8, Method numbers (53, 57, 66, 85, 87); Form and Activity numbers left for the preparer (they depend on the return) | **no** |
| `cch` | CCH ProSystem fx Fixed Assets (User Defined Import) | xlsx, csv | the published mechanism only (headings mapped in a translation table; each distinct method value mapped once): plain headings, `MACRS 200DB`/`MACRS 150DB`/`MACRS SL`, `Half-Year`/`Mid-Month` | **no** (layout not published) |
| `bloomberg` | Bloomberg Tax Fixed Assets (Import wizard) | csv | the published mechanism only (the Import Guide is not public): the same plain layout as `cch` with Bloomberg-style headings | **no** (layout not published) |

None of the five has been imported into the real software: each is built to the vendor's
published specification and waits for a preparer's confirmation (the first import with a
partner). Bonus depreciation is the preparer's election in every package; the profiles carry
the schedule's statutory default (Fixed Assets CS and ProConnect apply it themselves and have
no import field, Sage takes it as the `MA` method with the percentage, CCH and Bloomberg get it
as a `Bonus Default %` column to map or ignore). Mid-quarter is likewise the preparer's 40 %
test: every profile says half-year.

## Determinism

The same export, inputs and photographs give the same bytes. Typst renders with the bundled
font only, and the PDF timestamp is the report date, the day the assets review was approved.
The XLSX has pinned document properties and zip times, in every profile. Measured: Mac and the
Linux worker image give byte-identical PDFs (STUDY_REPORT_SPEC 11.8.1).

## Inputs

Written whole, each with a version that is its entity tag (`ETag: "<n>"`); `If-Match` makes
the write conditional exactly as on the intake (412 with the current `ETag` when someone saved
since; `*` only over an existing document).

| Route | Role | Body |
|---|---|---|
| `GET`, `PUT /v1/orgs/{org_id}/profile` | member reads; owner writes | `name`, `address`, `phone`, `logo_png` (base64 PNG, at most 512 KB), `engineer` (**deprecated**: `name`, `credentials`, `license_number`, `license_state`; only a draft's placeholder, see docs/api/SIGNERS.md 4), `limiting_conditions`. 404 `BASIS-REPORT-013` until saved; 412 `BASIS-REPORT-011`. |
| `GET`, `PUT /v1/me/signer` | each user, their own | the name, credentials and license the user signs with (docs/api/SIGNERS.md). 412 `BASIS-REPORT-016`. |
| `GET`, `PUT /v1/studies/{id}/report-answers` | viewer reads; engineer writes | `taxpayer_name`, `photographs` (`engineer_site_visit` or `taxpayer_supplied`), `photographed_by`, `photographed_on`, `interviews`, `prior_depreciation`. 412 `BASIS-REPORT-012`; a `study.report_answers_set` timeline event. |

## Signing

1. `GET /v1/studies/{id}/report/state`: the current revision, whether it was exported or its
   report skipped, the files, `missing_for_final` (`firm`, `study`, `signature`) and the
   signature.
2. `GET /v1/studies/{id}/report/preview`: the current revision's report rendered now from its
   export and the stored inputs, unsigned (a DRAFT). Its `ETag` is the sha256 of the bytes;
   rendering is deterministic, so the same inputs give the same tag. It names its reader as
   the preparer when the reader may sign and has saved signer details (docs/api/SIGNERS.md 3),
   so two engineers get different tags.
3. `POST /v1/studies/{id}/report/sign` (engineer or owner; `Idempotency-Key`):

   ```json
   {"revision": 1, "reviewed_sha256": "<the preview's ETag, unquoted>",
    "attest": true, "statement_version": 1}
   ```

   The report prints the signer's saved details (`PUT /v1/me/signer`). `engineer`
   (`{"name", "credentials", "license_number", "license_state"}`) is optional: with saved
   details it must name them; without, it is printed as before this change, unless
   `REPORT_SIGNER_DETAILS_REQUIRED` is on (docs/api/SIGNERS.md 3).

   Checked in order, nothing written unless all pass:

   | Case | Answer |
   |---|---|
   | Archived, not the current revision, not exported, report skipped | 409 `BASIS-REPORT-007` |
   | Firm profile or study answers not saved | 409 `BASIS-REPORT-008` |
   | Already signed | 409 `BASIS-REPORT-009` |
   | No saved signer details and no `engineer` (or saved details required) | 409 `BASIS-REPORT-014` |
   | `engineer` differs from the saved signer details | 409 `BASIS-REPORT-015` |
   | The preview rendered now is not the one reviewed (an input, the signer's details or the export changed) | 412 `BASIS-REPORT-010`, the current preview's `ETag` |
   | `attest` not true, another `statement_version` | 422 |

   Then the final PDF (the signature block: time in UTC, signature id, name, credentials,
   license, firm) is stored at `rev-<n>.report.signed.<signature id>.pdf`, and the
   `report_signatures` row (one per revision, never updated) and the `report.signed` event
   (signer's email, the sha256 of the export, the reviewed preview and the signed PDF, the
   signer details' source and version, the letterhead) are written in one transaction. The
   answer is the signature (201), with `signer_details_version` and `letterhead` (the firm
   profile's name, address, phone and logo sha256 as signed).

A firm profile, answers or signer details changed after signing do not change the signed PDF. A new revision
is signed on its own. What the signature is and is not (ESIGN/UETA elements, no PAdES
certificate, no PE seal): STUDY_REPORT_SPEC 11.13.

Two signings at once take the study's row lock before any check, so the second re-reads under
the lock, finds the signature and is refused (409 `BASIS-REPORT-009`) before it renders or
stores anything: one row, one signed PDF, one event (EVAL_REPORT 62). An answers write that
takes the lock first makes the signing a 412 `BASIS-REPORT-010` (the preview reviewed is no
longer the report); one that takes it after lands after the signature and is reported below.

## After signing

The inputs stay writable: the firm's profile serves every study, and the answers may be
corrected for the next revision. The signed PDF is what was signed (its sha256 is the
signature's `pdf_sha256`), and `GET .../report/state` says whether the stored inputs still
match it:

| Member | Meaning |
|---|---|
| `signature.firm_profile_version`, `signature.report_answers_version` | the versions of the two inputs the signed report was rendered with (also in the `report.signed` event's `detail`) |
| `changed_since_signing` | `[]`: nothing was written since; `["study"]`: the answers were; `["firm"]`: the profile was; `["signer"]`: the signer's saved details now differ from `signature.engineer` (compared by value, docs/api/SIGNERS.md 3); any combination, in that order; `null` while unsigned, or for a signature recorded before the versions were kept (migration 0027): unknown rather than guessed from timestamps |
| `signer` | the signer's saved details now, to show next to `signature.engineer`; null while unsigned or when the signer saved none |
| `signature.letterhead` | the letterhead as signed, to show next to the current profile; null before migration 0032 |

A client shows a signed report with `changed_since_signing` non-empty as "signed with earlier
inputs"; the change reaches a report only through a new revision, signed on its own. The
preview follows the inputs (its `ETag` changes); the signed file does not.

The web app's Report & sign step offers that path to engineers and owners of a `completed`
study as "Start a new revision": `POST /v1/studies/{id}/reopen` with `stage: assets_review`
(docs/api/REVISIONS.md section 2; the plan is read with `dry_run` first and shown). The
approved assets are carried, only the export reruns, and the new revision's report carries the
stored profile and answers; the engineer previews and signs it on its own. Every earlier
revision's signed PDF stays what it was and is served by number
(`GET .../report?format=pdf&revision=n`); the step lists them from `GET .../revisions`
(EVAL_REPORT 72).
