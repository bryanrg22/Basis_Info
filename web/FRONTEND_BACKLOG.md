# Frontend backlog: what the API offers that `web/live` does not use yet (2026-11-01)

A brief for the frontend work (Bryan, with Codex). The backend side of each item is built,
tested and documented; the links are the contracts. `docs/api/openapi.json` is the source
of truth. Items are in the order they matter for a first firm.

## Rules that apply to every screen

- **Never name a provider.** Nothing a customer or engineer sees says OpenAI, Anthropic,
  Azure, Replicate or SAM 3. An outage reads as "Basis is temporarily unavailable". The
  operator page (`web/developer/`, `GET /v1/ops/health`) is the only place with provider
  names.
- **Every write is conditional.** The intake, the firm profile, the report answers and the
  gate drafts carry an `ETag`; send it back as `If-Match` and handle 412 by reloading and
  asking the user to reapply (`docs/api/STUDY_RESULT.md`, `REPORT.md`).
- **Every error has a code.** Problem responses carry `code` (`BASIS-<AREA>-<nnn>`,
  `docs/ERROR_CODES.md`) and `request_id`; show the message, keep the code for support.

- **Errors are recorded.** `live/errors.js` (loaded first) reports every error a user hits
  to `POST /v1/client-errors` with the user, firm, study, screen, last actions, stack and
  the failed request; a screen reports its own with `Basis.reportError(err, context)`
  (`docs/api/CLIENT_ERRORS.md`). The operator page `developer/client-errors.html` lists
  them; the system-health page (not in the repository yet) should link to it.
- **Demo requests (operators).** `GET /v1/ops/demo-requests` lists the public site's
  "Book a demo" requests newest first (name, email, company, role, note, page, when, from
  which address, and whether the email went out: `notification` queued, sent or failed with
  `notify_error`), operators only, with a keyset cursor (`docs/api/DEMO_REQUESTS.md`
  section 5). The developer page could list them beside the client errors; nothing in the
  app reads them yet. The public form (`web/site/directions/demo.html`, on the landing branch) posts
  to `POST /v1/demo-requests`; on release its `basis-api` meta must name the deployed API.

## 1. Starting a study (built 2026-12-21, EVAL_REPORT 203)

`POST /v1/studies/{id}/start` refuses 422 `intake-required` without the study inputs, and
until 2026-12-21 the app never asked for them, so its own button could not start a study.
Built: Start a new study uploads the files and opens **Study inputs** for the new study;
saving there starts it; the study's page says what a draft still needs; a refused start reads
in plain words and stays on the page (`live/intake-view.js`, `live/live-app.js`). Once the
study starts the inputs are locked (409 `intake-locked`) and the page shows them read-only.

Still open, for the design:

- **A new draft on Home.** "Needs attention" lists five studies and ranks drafts last
  (`live/firm-model.js` `rank`), so with more than five waiting, the study an engineer created
  a minute ago is under "more in the Library". It is in "Your activity" and in the Library.
- **Client name and Property address** on the start page are not saved (no field on
  `POST /v1/studies`); the address is typed again on the Property page, where the pin is set.
- **Adding files to a draft.** A draft whose appraisal did not finish uploading says so and
  cannot be completed from the app (the API side is under Resumable uploads, section 2).
- **Inputs while the files upload.** The inputs page opens after the last file is confirmed;
  the upload already runs in the tab's background and could run under that page.
- **Wording.** "Dwelling-unit income share (0–1)" is the API's phrase for the 80 % test. A
  save the API refuses for a reason the browser's checks did not catch first (a land value
  above the price, a placed-in-service date before the acquisition date) still lists the
  API's field names.
- **Changing the inputs of a started study** has no route yet (`docs/api/STUDY_RESULT.md`,
  "Locked once the study starts").

## 2. Resume and history

- **Gate drafts.** Corrections typed at a gate are lost on reload today. Save them with
  `PUT /v1/studies/{id}/drafts/{stage}` as the user edits, load on entry, delete on submit
  (the API deletes the submitter's draft itself). `docs/api/` drafts section.
- **Resumable uploads.** On a draft study, list documents from `GET /v1/studies/{id}`:
  an unconfirmed one (`uploaded_at` null) gets a new signed URL from
  `POST .../documents/{doc}/upload-url`; re-registering the same bytes is a 409 to treat
  as "already there".
- **Restart a cancelled study:** `POST .../restart` (owner).
- **Reopen, history, restore** (`docs/api/REVISIONS.md`): a completed study's
  "Reopen at…" action with the warning the API returns (what will be recomputed);
  a Versions panel from `GET .../revisions`; a diff view from
  `GET .../revisions/{a}/diff/{b}`; "Restore this version".
- **Per-user activity** (`GET /v1/me/activity`, 90-day default window, paginated) for
  the user's own history page; **firm activity** (`GET /v1/orgs/{id}/activity`, owners)
  for the admin page. Both replace the "Mock" tags on `#activity` and `#admin`.
- **Audit and timeline** for a study (`GET .../audit`, `GET .../timeline`): the
  `#audit` screen is still the design mock.

## 3. Library

- `GET /v1/studies` now takes `q`, `status` (repeatable), `created_by`,
  `include_archived`, `sort` and returns `total`; the app downloads everything and
  filters in the browser. Move search, filters and sort to the server
  (`docs/api/STUDY_LIBRARY.md`). Add Archive (`DELETE`) and Unarchive (`POST .../unarchive`).
- Studies carry `created_by_name` and `created_by_email`: show the person, not the id.

## 4. Firm onboarding

- **Firms are set up by Basis, not self-serve.** `POST /v1/orgs` is off by default on the backend
  (**landed in #162**, `FIRM_SELF_SERVE`; 403 `firm-self-serve-off`, `BASIS-FIRM-011`); firms are created with `python -m basis.admin create-firm`, which also invites
  their first owner. The "not a member" screen offers no way to create a firm: it says to ask the
  firm's admin for an invitation, or to contact Basis to set up a new firm, with "Check for an
  invitation" and "Use another account" (`web/live/live-team.js`). The sample API has no
  `POST /v1/orgs`. **Rename** (`PATCH /v1/orgs/{id}`, owner) is unchanged; see section 15.
- **Invitations are emailed** now; the list shows `emailed_at` and the last error. Show
  it on the Team page.
- **Firm profile form:** add `limiting_conditions` (editable list) and the engineer's
  `email`. **Study details form:** add interviews and prior depreciation (look-back
  studies).
- **Retention:** the firm's `retention_days` (owners) once #115 lands; show the purge rule.

## 5. Report

- The schedule download has vendor profiles: `GET .../report?format=csv|xlsx&profile=…`
  (`fixed_assets_cs`, `sage`, `proconnect`, `cch`, `bloomberg`, default `generic`);
  add a picker next to the download buttons (`docs/api/REPORT.md`).
- `report/state` now says when the answers or the profile changed after signing; show it.

## 6. Smaller

- Reprice (`GET`/`POST .../assets/reprice`): a "Rebuild prices" action after an intake
  or cost-index change.
- Spend (`GET .../spend`, owners): a cost line on the study page.
- Result (`GET .../result`): the basis worksheet and the reconciliation, today only in
  the PDF.
- `room_aliases` is always sent as `{}`.

## 7. Photos the analysis skipped (found in live run 6, EVAL_REPORT 63)

- A photo whose analysis failed for good (provider outage, budget) is in the workflow
  view's `flagged_photos` (`GET .../workflow`, `docs/api/WORKFLOW.md`) but has no room, so
  the rooms page never shows it and the study page's note ("they stay visible in the rooms
  review") is wrong for it. Show the unplaced photos as a section of their own on the rooms
  page with the re-analyze action (a `photo` correction at the rooms gate), name them in
  the note, and count them out of "N of M analyzed" (`completed_photos` includes them).
  The API side landed with EVAL_REPORT 64: `GET .../rooms` returns `unplaced`, the photos
  no room of the revision holds, each with `analyzed` (false: the analysis never produced
  a result for it), the same list on every page. Render it as its own section on the rooms
  page with the re-analyze action.

## 8. Found by the live walkthrough of every screen (EVAL_REPORT 64)

Plain bugs an engineer would hit on the first day, in the order they bite:

- **Activity page shows invented history in live mode** (`#activity`): the mock feed
  (Alex Morgan, Harbor House, "Illustrative events") renders for a signed-in engineer and
  nothing calls `GET /v1/me/activity`. Until the page is wired (section 2), live mode must
  show "not connected yet", never the mock events.
- **Settings in live mode are the mock** (`#settings`): Profile shows the mock user,
  Workspace the mock firm, Cost sources "preview". Wire Profile to `/v1/me`, Workspace to
  the firm (`PATCH /v1/orgs/{id}`, section 4), Cost sources to `docs/api/COST_INDICES.md`.
- **Flagged photos never reach a completed study's page**: the workflow view is polled
  only while a study processes, so on a completed study the "N flagged photos" note and the
  Workflow line ("—") are empty. Fetch `GET .../workflow` once on a completed study too, and
  count flagged photos out of "N of M analyzed" (`completed_photos` includes them).
- **Provider and layer names shown to the engineer** (Bryan's rule): the photo viewer
  prints "SAM 3 · … · model 1bf97763"; the assets table and asset page print the method
  token (`cache`, `rule`, `llm`, `manual`). Say "Basis outlines", and "firm convention",
  "rules table", "model", "engineer".
- ~~Stale copy on Team & invitations ("No email is sent…")~~ fixed with EVAL_REPORT 64;
  `emailed_at` and the last send error are still not shown (section 4).
- **Broken image on the landing page**: `assets/kitchen.webp` is referenced by
  `app.js` (the hero preview) and is not in `web/assets` (two 404s on every load).
- **Report preview header** says "Local PDF · not uploaded" for an API-rendered preview.
- **Schedule table**: unpriced assets print "0.0000 SF  $0.00" on some rows and "—" on
  others; one presentation for "not priced".

## 9. Found by the Report & sign verification (EVAL_REPORT 72)

- **The results page does not follow the export**: approving the assets review sends the
  engineer to Results, which does not poll (only the progress page does), so the step stays
  "In progress" and the report step "Not started" until they open another screen. Poll
  `GET .../workflow` on Results while the study is `processing`, or send the approval to the
  progress page as the other gates do.
- ~~No way to make the new revision a changed signed report needs~~: fixed with EVAL_REPORT 72
  (Report & sign offers "Start a new revision", `POST .../reopen` at the assets review, and
  lists every earlier revision's signed PDF).
- ~~The firm profile's expected 404 before the owner saves it was recorded as a client error on
  every Report & sign load~~: fixed with EVAL_REPORT 72 (`api.request(..., {expect:[404]})`).
- **Rail on narrow screens**: the sidebar rail stays at 320 px and takes a fifth of the width
  (Codex noted it in EVAL_REPORT 67); the report step itself fits with no horizontal scroll.

## 10. Missing inputs (EVAL_REPORT 78)

* **Blockers on the result and the report screens.** `GET .../result` `blockers` lists every
  reason the report is withheld, each with `message`, `assets` and `fix`
  (docs/api/STUDY_RESULT.md). Show them where the engineer would look for the report, with a
  link to the screen each fix names. *Partly built (section 23):* Results lists each blocker's
  message and fix, and the drafted measurements' held rows with Verify; the report screen does
  not list them, and the other fixes are not links yet.
* **Unpriced rows on the assets review.** A row with an `input:<code>` review reason shows
  "missing input" with the reason's text from its cost row (`source_row`), not a $0.
* **Measured quantity.** On an unpriced asset that needs one (`input:exterior_area`,
  `input:room`, `input:cabinet_run`, `cross:COST_NEEDS_QUANTITY`), offer quantity, unit and
  "where measured" fields; they go into the `asset` correction (`quantity`, `quantity_unit`,
  `quantity_source`) with the rejection.

## 11. Support opened a file (EVAL_REPORT 79)

* **The study history row.** `GET .../timeline` has `operator.document_accessed` rows with
  `actor_type` `operator` (Basis support) and `detail` `filename` and `reason`. The results
  page's history shows the actor word ("Operator") and the event name. It should read "Basis
  support opened <filename>: <reason>" so the firm understands who looked at its file and why
  (docs/api/OPS_DOCUMENTS.md 4).

## 12. iPhone photos (HEIC) before upload (EVAL_REPORT 81)

* **The upload list's preview.** `web/upload-review.js` previews a chosen photo from the local
  file (`URL.createObjectURL(file)`). Chrome, Edge and Firefox cannot show a HEIC, so an iPhone
  photo shows a broken image there until it is uploaded (Safari shows it). After the upload the
  app shows every photo from `GET .../documents/{id}/image`, a JPEG for HEIC
  (docs/api/PHOTOS.md), so only this pre-upload preview is affected. Show the photo icon instead
  when the browser cannot decode the file (the `<img>`'s `error` event), or name the format.

## 13. Found by the UI review of every screen (November 2026)

What the engineer asked for that the API cannot do yet, and what it offers that the app does
not use. Nothing here is built in the app; each needs the backend first or is a follow-up.

- **Remove an asset.** An asset correction takes category, recovery class and period, IRS
  section and a measured quantity (positive only, `check_quantity`); nothing removes or
  excludes an asset. The Assets page offers Edit only. Needs an audited exclusion (who, why)
  that the allocation and the report respect.
- **Change an approved step while the study is still in review.** `POST .../reopen` reopens
  completed studies only (409 `study-not-completed`). Mid-study, the only way back is to
  request corrections at the step that is open. The completed-study path ("Change
  Components" and friends) is built on the read-only review pages and on Report & sign.
- **Change type or exclude a found object on a photo; remove a component.** Superseded by section
  14: removing an inventory row is the supported `component_remove` correction (reason required),
  now offered as Remove row; excluding and retyping a model detection is `object_exclusion`
  (**landed in #159**).
- **Unpriced-asset guidance.** `BASIS-CHECK-012`'s fix text (the generated error catalogue)
  says "Price it by hand, or add the row to the cost table". Pricing by hand exists since #159
  (an engineer's unit price on the asset or its component), so the text now matches; the app's
  Assets page should point an unpriced row at that price field.
- **Unit cost.** **Landed in #159**; section 14 (`unit_cost_override`).
- **Which result checks the engineer has dealt with.** `GET .../result` reports each worksheet
  and structure check as `ok`, `warning`, `error` or `not_checked`, with no acknowledged or
  resolved state. Results therefore shows every warning as "to review", even on an approved
  study where the engineer has already looked at it. Telling decided checks from open ones
  needs an acknowledgement (who, when, note) recorded against the revision.
- **What the signed report said.** `GET .../report/state` gives the firm profile and report
  answers versions the signature used, not their values, and `profile.set` firm activity names
  the changed fields only (owner only). After a change, Report & sign shows "signed with version
  1 · now version 2" and links to the signed PDF's first page. Showing the signed and current
  value of each changed field needs the signed inputs kept with the signature. **Partly landed
  in #158**: the signature now keeps the letterhead it printed (`letterhead`: name, address,
  phone, logo sha256) and the signer details' version, and `report/state` carries the signer's
  details now (`signer`); the report answers' signed values are still versions only.
- **Delivery state in the study list.** Home and Library read `GET .../report/state` once per
  finished study (six at a time) to tell Update required, Needs signature and Signed apart;
  until a study's answer arrives it reads Checking… and counts as neither Report to sign nor
  Finished. `GET /v1/studies` carrying each study's delivery state would make that one request.

## 14. Engineer overrides: what the app needs from the API (November 2026)

Engineers must be able to override everything Basis decides. The app builds every override in
live mode where the API supports it (component type/count/material/attachment, remove a row,
add a row, rename and merge rooms, move a photo, asset classification and measured quantity,
add or delete an engineer's object). Four things the API lacks are built fully against the
in-browser sample API (`index.html?mode=live&api=sample`, `web/live/sample-api.js`, its
`PROPOSED` section) and appear in live mode only when the API says it offers them. Delete the
`PROPOSED` section once the backend has these.

**Landed 2026-11-06:** capabilities, Not counted and the unit price in #159 (`docs/api/OVERRIDES.md`;
PATCH is allowed from the browser since #159); each engineer's signer details and the signed
letterhead in #158 (`docs/api/SIGNERS.md`). Not built: create a room, the report narrative, Reset
to AI after sending. The sample's P0 to P2 can go once the app reads the real routes; keep P3.

* **Capabilities** (**landed in #159**: `object_exclusion` and `unit_cost_override` true by
  default, settings `OBJECT_EXCLUSION` and `UNIT_COST_OVERRIDE`; `room_create` always false).
  `GET /v1/capabilities` (any member) answers
  `{"object_exclusion": bool, "unit_cost_override": bool, "room_create": bool}`. The app asks once
  per session, outside the error capture; anything but a 200 means none, so today's API (404)
  shows exactly what it showed before.
* **Not counted on a photo object** (`object_exclusion`; **landed in #159**: 409 on an uncounted
  candidate; the 422 path of a bad body names the variant, e.g. `["body","not_counted","reason"]`).
  `PATCH /v1/studies/{study_id}/photos/{document_id}/objects/{object_id}` with
  `{"counted": false, "reason": "<1-500 chars>"}`; `{"counted": true}` counts it again. Engineer
  role, at the edit stage only (409 otherwise), model and engineer-added instances alike; nothing
  is deleted. The object (and every instance in `GET .../objects`) carries
  `exclusion: {"by", "by_name", "at", "reason"}` or `null`; excluded instances are
  `counted: false` and leave the per-label counts. The app draws them struck through with who
  and why.
  **Changing a detection's type uses the same concept**: the app marks the AI's box Not counted
  (reason "Type changed to <label>: <why>") and adds an engineer object with the new label at the
  same box (`POST .../objects`, box + label, SAM 3 outlines it, the duplicate guard applies). So the
  backend needs this one new concept, not a relabel endpoint.
* **Unit price override** (`unit_cost_override`; **landed in #159**). Two correction fields on `asset` and
  `component` corrections (decision route, a `reject`): `unit_cost` (number > 0, at most
  10,000,000, USD per takeoff unit; `null` clears it) and `unit_cost_source` (1-300 chars,
  required with a number); the correction's `reason` is required. A `component` override prices
  every asset taken off that component. The next revision's asset reports `cost.unit_cost` = the
  override and `cost.override: {"unit_cost", "source", "reason", "by", "by_name", "at", "level",
  "correction_id", "revision"}`. Built on the backend branch of the overrides
  (`docs/api/OVERRIDES.md` there), whose shape the sample API now answers in: `unit_cost` a
  decimal string as entered (`"512.4"`, like every money value), at most two decimals in the
  request, `level` `asset` (wins) or `component`, and `cost.trail.kind` `engineer_price` with the
  table's own pricing kept as `trail.replaced`; a price alone clears only the table's pricing
  review reasons.
* **Create a room** (`room_create`; **not built**, the capability is false). `rooms_review` accepts only `room` and `photo_room`
  corrections (`backEnd/basis/workflow/contracts.py`), so the API cannot create a room. Main's live
  Rooms editor sent `room_create` for New room and `room_delete` for Remove, both refused with 422.
  Fixed in the app: Remove is now Merge (`room` `{"merge_into": <id>}`, supported) and New room
  shows only with this capability. Proposed: `{"entity_type": "room_create", "entity_id":
  "<client uuid>", "before": null, "after": {"name", "room_type", "floor"}}` at `rooms_review`;
  `photo_room` corrections in the same decision may name that id; empty rooms are dropped.
* **Report narrative text** (not built; requested November 2026). The engineer should be able to
  edit the report's prose (the property description, the methodology and the findings Basis
  writes), with the AI's text kept and shown struck through beside the engineer's, who changed
  it and why, and Reset to AI, like every other override. Needs the narrative sections as data
  (a `GET .../report/narrative` with section id, the generated text and its version), a write
  that records the engineer's text with a reason against the next revision, and the export to
  render the engineer's text where it exists. The report must say the section was edited.
* **Reset to AI after sending** (**not built**). The app's Reset to AI drops a row's unsent corrections. After a
  correction is applied the rows do not say what the AI found, so the app cannot show the AI's
  original value struck through on later revisions. Wanted: each corrected row carries its
  model values (`ai: {label, count, material, attachment, unit_cost}`), and a correction that
  restores them.
* **The letterhead a report was signed with** (**landed in #158**: `SignatureOut.letterhead`
  `{name, address, phone, logo_sha256}` as signed, and `signer_details_version`). "Changed after signing" compares the signed
  engineer and license with the profile now (`SignatureOut.engineer`), but the signature keeps
  only `firm_profile_version` for the letterhead, so the app can show today's firm name and
  address but not the signed ones (it links page 1 of the signed PDF instead). Wanted: the
  signature (or `GET .../report/state`) carries the signed profile's `name`, `address` and
  `phone`, or a `GET /v1/orgs/{org_id}/profile?version=<n>` for a past version.

## 15. Firm pages: what the app needs from the API (November 2026)

**Merge gate for PR #160: backend #161 must ship first** (done: #161 merged before #160, 2026-11-06). This frontend delegates search to
`q` and promises #161's fields; an older property-name-only API cannot satisfy that contract.
#161 does not require this frontend. After it ships, update the sample's base search contract
and remove the P4 search proposal; retain the still-proposed summary/file-number additions.

Home, Library, Activity, Team, Settings, Report & sign and onboarding are built for an admin and an
engineer against the in-browser sample API (`index.html?mode=live&api=sample&role=admin|engineer`,
`&onboarding=invited|nofirm|new-firm`; `web/live/sample-api.js`, its `PROPOSED` section, P4 to P7).
Against today's API each page shows what exists and says what it cannot (noted per item). Delete the
proposed routes from the sample once the backend has them.

* **P4. What identifies a study, and search over it.** (Search **landed in #161**; `summary` and
  the file number are **not built**.) `StudyOut` (list and detail) carries
  `summary: {address, city, state, zip, county, parcel_number, client, borrower, taxpayer,
  file_number}` or `null`: the appraisal's subject address, county and assessor's parcel number
  (`subject.property_address`, `subject.city`, `subject.state`, `subject.zip`, `subject.county`,
  `subject.assessors_parcel`, UAD36_INTAKE / `uad36_map.py`), its lender/client and borrower
  (`subject.lender_client`, `subject.borrower`), the taxpayer from the report answers, and a new
  firm file number (one optional line on the study, settable at Start a study and afterwards; the
  app's Start a study already shows a Client field it cannot send). `GET /v1/studies?q=` matches
  every word, case- and accent-insensitive, against the property name, each of those fields and the
  creator's name and email. Backend PR #161 implements server search over the property name,
  intake state/ZIP, taxpayer, appraisal address/county/borrower/owner/parcel, creator and signer
  (all words, case/accent-insensitive; 200 characters, 10 distinct words). It does not add
  `summary`, a file number, or lender/client search. **The Library now sends `q` to the server**
  after a 250 ms debounce and follows every cursor page (no 5,000-row cutoff), with
  `include_archived=true` so the Archived filter still finds matches. Status, engineer and sort controls apply to those server
  results. A match is never discarded for lacking a local field; `match` only annotates the
  returned fields. Pending and error states do not claim zero matches; changing or clearing a
  query cannot show an older response. The frontend checks the 200-code-point limit; the
  server validates distinct words using its Unicode casefold; a query-field 422 is shown as an
  actionable limit message without a retry button. Abandoned searches stop before another page
  request, and cache keys use opaque sequences so a typed name/address never enters load-error
  log context. Pending searches preserve previous rows/chips with an explicit busy notice;
  whitespace-only changes do not refetch. Counts are announced through the persistent status
  node outside the app. Until `summary` exists, the extra
  identity columns are still unavailable. The broader file/client examples remain sample-only.
* **P5. The member directory for every member.** (Each member's `signer` **landed in #158**; the
  list is still owners only, so the directory for engineers and viewers is **not built**.) `GET /v1/orgs/{org_id}/members` answers every
  member, read-only below owner (today owners only, `OwnedOrg`), and each member carries `signer`
  (P6's details, or `null`). The engineer's Team page lists colleagues with their role, signer
  credentials and open studies; today it falls back to the people the firm's studies name, and
  says the full list is shown to admins. Activity and Home resolve actor names from it.
* **P6. Each engineer's signer details.** (**Landed in #158**. A stale tag is 412
  `BASIS-REPORT-016`, not the sample's `BASIS-FIRM-011`, which the API now uses for
  `firm-self-serve-off` (#162); the sample should answer `BASIS-REPORT-016`.) `GET /v1/me/signer` → `{"signer": {"name",
  "credentials", "license_number", "license_state"} | null, "version", "updated_at"}` with
  `ETag: "<version>"`; `PUT /v1/me/signer` with `If-Match` (412 with the current ETag when it
  changed; a new code, `BASIS-FIRM-011` in the sample). The form currently limits name and
  credentials to 200 / 100 characters; the license number up to 50 and its two-letter jurisdiction go together (50 states,
  DC, GU, MP, PR, VI). Backend PR #158 implements the `signer` envelope above, adds `user_id`,
  accepts up to 500 characters for name/credentials and uses its report conflict codes. Settings
  edits it;
  onboarding asks for it once after an invitation is accepted; Report & sign shows it read-only
  ("Signing as … Edit in Settings") and signs with it: the app sends it as `engineer` in
  `POST .../report/sign`, which matches #158's `SignIn.engineer` field (the personal profile envelope
  and report state use `signer`). #158 also renders the saved signer in the preview and uses their
  saved details when signing; the sample PDF remains static. Without P6 nothing is stored per
  person: the sign dialog asks for the signer's details each time, prefilled with their name (and with the firm profile's engineer of
  record only when its email is theirs), and Settings says so instead of showing a form.
* **P7. The firm's activity for every member.** (**Not built**; the app's fallback to
  `/v1/me/activity` and the firm's own events works against the real API.) `GET /v1/orgs/{org_id}/feed?since&until&actor_id&
  study_id&limit&cursor` → `{org_id, items, since, until, next_cursor}`: the `study_events` of every
  study of the firm, newest first, each item an `ActivityItemOut` plus `actor_name` and
  `property_address`, default window 30 days, 200 a page. Today `/v1/me/activity` is the caller's
  own events and `/v1/orgs/{id}/activity` is owners only and about the firm, not its studies; the
  app falls back to "Your activity" and an admin also gets the firm events. The app shows decisions,
  gate openings, signatures, the report written, uploads (a creation, its uploads and its start read
  as one entry), reopenings, archive and retries; it leaves out activities, stage moves and the
  corrections a decision already counts (`firm-model.js` `studyEntry`).
* **Delivery state on the study list** (section 13): Home, the Library and the study page read
  `GET .../report/state` once per finished study, six at a time; 14 studies is fine, a firm's year
  is not.
* **Invitations: resend.** An invitation is emailed once (FIRMS.md 3.1); the Team page's Resend
  revokes and invites again, which is a new invitation row. A `POST .../invitations/{id}/resend`
  that re-queues the email on the same row would keep one row per person.
* **A firm's own name in Settings**: `PATCH /v1/orgs/{org_id}` exists; the letterhead form saves the
  report profile (`PUT .../profile`), whose `name` is printed on reports. Renaming the firm itself
  is not on the page yet.

## 16. The appraisal's sketch (EVAL_REPORT 96; `TAKEOFF_SKETCH`, default off)

Nothing here is visible until the setting is on. With it on:

* **Sketch fields at the appraisal review.** The extraction's fields gain a `sketch` section:
  `living_area_sqft`, `ground_floor_area_sqft`, `garage_area_sqft`, `patio_area_sqft`, each with
  `page`, `source` (`azure` or `regex`) and confidence 0.80, and no `regions` (nothing to
  highlight yet). They are not in the field catalogue, so the app has no label for them and the
  "add a missing field" correction refuses their keys. The app does not show or group them.
* **The sketch against the GLA** (`gla_vs_sketch`, BASIS-CHECK-031; decided 2026-11-23). When
  the sketch's living area and the GLA box differ by more than the tolerance, the extraction is
  flagged: `review_reasons` gains `gla_vs_sketch:improvements.gla_sqft,sketch.living_area_sqft`,
  `review_codes` gains BASIS-CHECK-031, and the issue's message gives both figures, the page of
  the sketch and what to do. The app has no wording for this reason and does not show the
  sketch fields beside the GLA, which is where the engineer would correct one of them (either is
  an ordinary `extraction_field` correction by field id). The takeoff repeats the outcome on
  `takeoff_inputs.sketch_check` of the roof, siding, gutter and landscaping assets.
* **The browser's error catalogue is behind.** `web/live/error-catalogue.js` has 304 of the
  backend's 311 codes: BASIS-DEMO-001 to 006 (section 95) and BASIS-CHECK-031 are missing.
  `python3 web/scripts/sync-error-catalogue.py backEnd` adds exactly those seven and changes no
  existing entry (checked 2026-11-23, not committed: the file is the app's).
* **Where a quantity came from.** `takeoff_inputs.footprint_source: "sketch"` and formulas that
  read "1200 SF ground floor on the appraisal sketch" on the roof, siding and gutter rows; a
  patio the sketch dimensions arrives as a measured SF quantity instead of `needs_measurement`.
* **The whole reading** (every row, its rectangles, why a field was withheld) is in the
  extraction's `raw.sketch`, which no route returns.
* **The outline** (EVAL_REPORT 100; `TAKEOFF_SKETCH_OUTLINE`, default off, with
  `TAKEOFF_SKETCH`). When the appraisal PDF's sketch is line work, the `sketch` section gains
  `ground_perimeter_ft` and `upper_perimeter_ft` with `source: "drawing"` (a new value of a
  field's `source`), the page, confidence 0.80 and no `regions`; `raw_text` says which rows'
  outlines were joined and whether parts of a floor on separate pages were summed. The roof
  and siding rows then cite them (`takeoff_inputs.perimeter_field`, `ground_perimeter_field`,
  `upper_perimeter_field`) and their assumptions say the perimeter was read from the sketch's
  outline. The app shows none of it. `raw.sketch.outline` (no route returns it) also keeps each
  believed outline as corner points in feet (`matched[].outline_ft`), enough to draw the
  footprint beside the page, and the reason when nothing could be read (`raster` for a sketch
  that is a picture).

## 21. Built from sections 17 to 20 (the Property area, November 2026)

Sections 17 (the traced measurement, PR #178), 18 (property pictures, PRs #180 and #181), 19
(public records, the public geo sources branch, no PR yet) and 20 (renovations, PR #183) are on
their branches,
not on main yet; when they merge, delete from them what is listed here as built. The app's side
is `live/property.js` (`web/README.md`, "The Property area"; design in `DESIGN_NOTES.md`,
"Property"), built against the sample API's PROPOSED P8 and P9, and shown only when
`GET /v1/capabilities` says `property_capture`, `public_geo` or `traced_measurement`.

**Built:**

* 17: offering the tracing only with `traced_measurement`; the `measurement` on an `asset`
  correction in lon/lat with the image's source, `captured_on` and `pixel_size_m`, never with the
  typed quantity; the server's computation in the browser for the live readout; the shape's
  problems in the server's words before sending; the traced quantity on the row; the four
  `measure:` flags' sentences (`live/review-reasons.js`) and, after saving, the flags it will raise.
* 18: the capability; the pin card (confirm, move by clicking the house, the address) with
  `If-Match` and the 412 reload; the status in plain words with `resume_at` in local time,
  polling every 10 s while it runs; Take them again (`force` when the pin moved or the capture failed) with 409 and
  429/503 `Retry-After`; the views with date, season, pixel size and source; the four sides; street
  level as "not available" with the note; the history strip (leaf, year only, undated, at placed in
  service, the suggested view); the compare; measuring opened on `measure_on`; the notes; no
  measuring on an unconfirmed pin.
* 19: the public image with credit and year, the series by year with the coarse years marked,
  the parcel outlines (under the pin and adjacent) with the lot area and the layer's acres, the
  site check (agree, adjacent, the flagged disagreement linking to the appraisal), the lidar peak,
  eaves and outline, the gather status and Gather them again when stale.
* 20: the aerial bracket input: from the compare, a project's `aerial` or a component label's
  `exterior_brackets` entry, with `If-Match` and the 412 reload.

**Not built:**

* 17: a later assets rejection does not send the measurement again (the backend's "Not done";
  the maintainer decides whether the app repeats it or the backend keeps it); the 422's per-shape
  `detail` placed next to the shape (it shows as the send's error message). Measuring on a photo
  with a scale and `document_id`, and showing a sent row's measurement on the asset page, are
  built (section 22); measuring on an uploaded plan (a PDF page) is not.
* 18: prefilling the pin from the appraisal's subject address (the form prefills from the study's
  summary when the API has one); choosing history dates (the API does not offer it);
  `green_share`; the capture list beyond the last successful one; the operator incidents page.
* 19: the site check as a review flag at the appraisal gate beside `site.area_sqft` (the
  Property area shows it and links to the appraisal); `gather.sources` per source; a public view's
  `terms_url`.
* 20: the projects editor (key, kind, scope, dates, invoices, capitalized amount, QIP), tagging
  photographs, component ages and removals at the assets review, the renovation schedule, the
  reprice after a change. The bracket form lists the projects the document already has and the
  outside components of the assets.
* Asked of the backend: compare the pin's point, not its version, when marking views stale
  (confirming the pin makes every view stale today); an `image.view_id` on the measurement.

**Found in the live walkthrough (2026-11-24; fixed: the measure list, the stale public-records
banner, the saved-measurement sentence). Still open:**

* *Reopening at a gate shows 0 assets* until the page is reloaded: the revision's assets are copied
  after the reopen answers, and the page does not load them again.
* *"Usually ready within two minutes"* on a queued capture: a capture is paced (8 to 20 s between
  moves) and took 7 to 8 minutes in every live run. Say "a few minutes" or count the steps.
* *"No parcel found" does not say why*: no parcel layer covers the county (Sangamon County, IL,
  in the walkthrough) reads the same as a point between parcels. `gather.sources` has the outcome
  of each source.
* *The address search's point is often the street*, not the house (the walkthrough's landed in
  an intersection, and the heights card then found no building). The confirm card could show
  the parcel or the building outline under the point, or ask the engineer to click the roof.
* A traced measurement lives in the unsent corrections, which a reload loses (the gate drafts
  item above). Fixed for the assets gate in section 22.

## 22. The measure tool (EVAL_REPORT 104, November 2026)

Built on the API as it is (`docs/api/OVERRIDES.md` section 4 with the provenance keys,
`docs/api/GATE_DRAFTS_AND_RESUME.md`), in `live/property.js` (the tool, the dialog, the
read-only card), `live/property-model.js` (its geometry, tested against the server's numbers),
`live/live-review.js` (the assets gate's draft) and `live/new-design.js` (Measure on the list).

**What the app now uses:**

* `measurement.drawn_by`, `verified`, `view` (`kind`, `id`, `label`, `width`, `height`) and
  `original` on an `asset` correction: every measurement the tool sends says who drew it, the
  engineer's Verified mark, the picture it was drawn on (a capture view, a public view, or a
  photo with its pixel frame), and, when it edits a stored measurement, that measurement as
  `original` (its own original when it has one).
* `space: image` with `scale` and `image.document_id`: any component with an area or a length is
  measured on one of the study's photos (the evidence's first), the scale set from two clicked
  points and a typed known length (hints: door 80 in, door 36 in wide, base cabinet 34.5 in high
  and 24 in deep, counter 36 in). The points are in the pixels of `GET .../documents/{id}/image`
  as shown; `view.width`/`height` record that frame.
* `takeoff.inputs.measurement` after the rerun: shown read-only on the asset page with its
  lengths on its own picture (lon/lat on any capture view when its own is gone), who drew it,
  whether it was verified, the expected error and the imagery date; a model's unverified draft
  is tagged Draft on the Assets list; Edit measurement opens it with the stored measurement as
  the base an edit replaces.
* `GET`/`PUT`/`DELETE .../drafts/assets_review`: the assets review's corrections are saved as
  the engineer's draft on every change (If-Match on its version, a 412 re-read and saved again,
  an empty list deleted) and restored when the gate is opened again with nothing pending, so a
  traced measurement survives a reload. A stale draft is not restored. An API without the route
  (404) leaves the corrections on the page as before.

Measure is offered on every row with an area or a length; the dialog's photos are the asset's
own as thumbnails and the rest in one list. Found in passing: in sample mode the error capture posts
to the static server (`/sample/v1/client-errors`, 501) when a gitignored sample photo is missing.

**Photo | Diagram** (EVAL_REPORT 104.1): on a georeferenced top-down view the picture can be swapped
for a clean plan in the same pixels (lot lines from `public.parcels`, the study's lon/lat
measurements from `takeoff.inputs.measurement` and the pending assets draft, a legend, north, a
scale bar from `pixel_size_m`), under the unchanged overlay; kept per browser. It also draws
`lidar.building.outline` (EVAL_REPORT 104.2: the roof outline, overhangs included), which the measure
tool snaps to in both modes; north arrow, scale bar and source sit in the stage's corners (labels kept
clear of them), the key in a strip under the picture.

**Not built (open):** the other three gates' drafts (section 2: their corrections need titles
rebuilt from rows); showing another engineer's draft (`others`) and a stale draft to carry over;
a 422 at save time placed next to its correction (it is a toast); cut-outs drawn on a photo are
offered but not exercised in the browser; snapping to the building outline (no outline polygon is
stored, AI_MEASUREMENT_PLAN.md section 2) and to right angles; slope typed onto an area; colour by
asset type with a legend; the diagram in the report; phones (measuring needs a larger screen, as
before); a later assets rejection still does not resend the measurement (section 17).

## 23. AI-drafted measurements (EVAL_REPORT 110, November 2026)

`docs/api/MEASURE_DRAFTS.md`. Behind `MEASURE_DRAFTS_EXTERIOR` and `MEASURE_DRAFTS_INTERIOR`
(both off), a drafted row carries `takeoff.inputs.quantity_source: draft`, the record
`takeoff.inputs.draft` and, for the roof, siding and gutter, `takeoff.inputs.measurement`
(`drawn_by: model:lidar-shell@v1`, `verified: false`).

Built in `live/measure-drafts.js` (the text, the ordering, the correction body, the asset page's
card and the held rows; its pure part is tested in node), with hooks in `live/new-design.js`
(Assets and Results), `live/live-review.js` (the asset page, the Review & send lines),
`live/property.js` (the measure tool's readout and saved panel), `live/review-reasons.js` and
`live/property.css`. The sample API follows the real API with `&drafts=on` (or
`create({measureDrafts:true})`): with `&property=confirmed`, the roof (held) and the gutters (below
the threshold) drafted from the lidar shell and the siding not drafted (the shell refused the
walls); with the default pin (not confirmed) all three say why; the kitchen's countertop (supplying
the missing cabinet run) and floor drafted from its photos, both held; the
`measure:draft_unverified` blocker until they are verified. Tests:
`web/tests/measure-drafts-display.test.cjs`.

**What the app now uses (the six items):**

1. **The factor.** Beside the measure tool's total, for a trace that descends from the draft (its
   base is the draft, or a measurement whose original is): "2,212.63 SF in plan × 1.1180 (the roof
   planes' slope, 26.6 degrees on average) = 2,473.72 SF on the row" (`factor`, `factor_reason`;
   the record's own quantity when untouched, the shape x factor rounded half even for an edit, as
   `_with_factor` does); the same line on the asset page's card, on the saved panel, in the Review
   & send list and as the title of the Assets row's queued quantity. A fresh trace with no draft as
   its original gets no factor (the server takes it as it is).
2. **The blocker.** Results lists every `blockers` entry in the API's words with its fix; for
   `measure:draft_unverified`, the held rows (pending, `blocks` true, highest `exposure_usd` first)
   with a Verify action each. The Assets page shows the same held rows above the schedule. Verify on
   an exterior draft opens the measure tool on it (from Results, on the asset's page); on an
   interior draft it is Use this number. A queued row says "Verified · Review & send".
3. **Interior drafts.** The asset page's card: `draft.quantity`, "Drafted by Basis from N photos of
   the room · not verified · expected error about X %", the model's `answer` (length, width,
   ceiling, floor, walls, perimeter, countertop, cabinet run as present) and `notes`, and Use this
   number, which queues `quantity`, `quantity_unit`, `quantity_source: "verified Basis draft from
   the room photos"` through the existing correction path (merged into a pending correction, a
   pending measurement dropped: one way to state a quantity). The page's own Measure button stays
   the way to trace it on the room's photo.
4. **Was and who acted.** "Was 2,610 SF (today's formula)." or "Was: no quantity, so the row was
   unpriced (the cabinet run was missing)." from `replaces`; once acted on, "Basis drafted 42 SF;
   engineer verified." (`verified` true, or `replaced_by` with the same `engineer_quantity`) or
   "...; engineer changed it to 40 SF."
5. **Why not drafted.** `draft_not_used` on the card with the fix per reason: no pin or the pin not
   confirmed (confirm it on the Property page, with a link; drafted at the next assets run), a shell
   gathered around an earlier pin, none stored or unreadable (gather the public records again),
   anything else (measure it with Measure).
6. **Exposure.** On the card and as the title of the Draft tag on the Assets list: "Could move about
   $1,950.08 (its expected error times its price), more than $250: it holds the report until you
   verify it." or "..., not more than $250: it does not hold the report."; a held draft's tag and
   card are amber; an unpriced draft says it moves no dollars yet.

**Not built (open):** the report screen does not list the blockers (Results does; section 10);
the other blockers' fixes are text, not links to their screens (section 10); the Draft tag's
exposure is a title (hover), not visible text, on the Assets list; a typed quantity on the Assets
row still shows the old number struck through even when it is the same (existing display);
`draft_not_used_code` (`BASIS-MEASURE-004`) is not shown; an interior draft's `confidence` and
`room_fully_seen` are not shown; checked in a desktop browser only (phones not looked at).

## 24. Draft it and the facade mode (EVAL_REPORT 111, November 2026)

Built in `live/property.js` (the tool and the dialog), `live/property-model.js` (the facade
metrology ported from `basis/geo/facade.py` and checked against the server's numbers,
`web/tests/fixtures/facade-reference.json`), `live/property.css`, and the sample API
(`live/sample-property.js` P11 and P12, `live/sample-api.js`).

**What the app now uses:**

* `GET /v1/capabilities` `site_drafts` and `facade_measure`: each part is offered only when true.
* `POST .../property/site-drafts` (docs/api/MEASURE_DRAFTS.md): on a top-down view, for a site
  item with an area (driveway, parking, walk, patio, pool deck, pool, deck), the engineer chooses
  Box, drags a box, picks what it is and presses Draft it; the answer's `measurement` becomes the
  trace's base (drawn with a length on every edge, "Drafted by Basis · not verified · a starting
  outline, expected error up to N %"), sent as it is once verified or edited with the draft kept as
  `original` and drawn dashed; Undo takes the draft back whole and Redo puts it back; a refusal's
  `message` is shown as it comes; 429 and 503 read as Basis being busy or unavailable. Not offered
  for a line (a fence), the siding, a roof or a lawn.
* `measurement.space: "facade"` (OVERRIDES.md 4.1): on a photo, for an area asset, a Trace | Facade
  switch (the siding opens in Facade, on its photo with a lens when it has one): the wall's four
  corners and each window's, door's and garage door's four corners clicked in any order (put in
  order for the body), corners dragged, the wall's length typed or picked from
  `lidar.shell.sides`, the lens from the document's `camera.focal_length_35mm` or typed; the net
  siding, wall height, gross face, openings with their sizes, trim, counts and the expected error
  computed live as the server will; the metrology's refusals in plain words; saved as the
  correction's measurement with the counts in its `reason`.
* `documents[].camera` (`focal_length_mm`, `focal_length_35mm`, `model`) from `GET /v1/studies/{id}`.
* `lidar.shell` (`sides` with `side`, `azimuth_deg`, `width_m`) from `GET .../property/public`.
* **The keyboard on the facade's corners** (built November 2026, as the trace's): Enter or Space on
  a focused corner selects it (a pointer press selects it too); the arrow keys move it a screen
  pixel a press, Shift ten, kept on the photo as a drag is, the numbers recomputed live, focus kept
  on it; Delete or Backspace removes it: a corner of the quad being clicked is dropped, and a
  finished wall or opening goes back to its three other corners, finished again by one click where
  the corner belongs (an opening keeps its number); Escape drops the selection, then the corners
  being clicked, then closes; Mod+Z undoes, Mod+Shift+Z and Mod+Y redo, with Redo and Delete corner
  buttons beside Undo; each corner's label says the keys. Tested in
  `web/tests/measure-drafts-display.test.cjs` and checked with real key presses in the browser.

**A wall on a photo completed with the rest of the building (EVAL_REPORT 157, December 2026;
the API takes it, the app does not send it):** the Facade mode measures one wall, and saving it
on the building's siding row replaces the whole building's siding with that one wall. The API
now takes `measurement.facade.building` (docs/api/OVERRIDES.md 4.1), and
`lidar.shell.building_walls` from `GET .../property/public` is that block ready to send
(without its `gross_sf`). What the app can do with it:

* In Facade mode on the siding row, when `building_walls` is there, send it as
  `facade.building` and show the result as two parts: this wall as measured, and the other
  walls from the lidar less 15 % openings (assumed). The saved quantity is then the building's.
  The server refuses a `building` that is not the study's shell, so the app sends it as given.
* Show `facade_measured.building.measured_pct` ("this wall is 21 % of the building's walls")
  so the engineer sees how much of the row is measured and how much assumed.
* When there is no `building_walls` (no shell, pin not confirmed, siding refused), say that the
  saved quantity is this one wall only, or let the engineer type the building's walls and
  height (`building` without `gather_id`; the row is then flagged, its error unknown).
* The browser's own arithmetic (`live/property-model.js`) does not know `building`; the server's
  record has the numbers.
* The facade's ruler can be `lidar.shell.building_walls.height_ft` (`wall_height_ft`, EVAL_REPORT
  152), so nobody picks a side.

**A roof kept to the footprint on record (EVAL_REPORT 154, December 2026; the API returns it,
the app does not show it):** `lidar.shell.kept_to_footprint` from `GET .../property/public` is
true when the lidar's first roof was over 1.5 times the building footprint on record and the
shell was read again from the points near that footprint, and each roof, siding and gutter row
drafted from such a shell carries `inputs.kept_to_footprint`, a sentence that says what was
done. What the app can do with them:

* Where the outline is drawn (the property page, the measure tool's wall lengths), say beside
  it that it was kept to the footprint on record, so the engineer knows a wing or an addition
  the footprint does not show would be missing.
* On the row, show the sentence with the other draft notes (`size_check`, `wall_height`).
  About one house in seven gets it.

**A side's own wall height on a sloping lot (EVAL_REPORT 153, December 2026; the API returns it,
the app does not use it):** each of `lidar.shell.sides[]` from `GET .../property/public` now
carries `grade_m` and `wall_height_m` (null on a gather made before this). What the tool can do
with them:

* Where every side's `wall_height_m` equals `eave_main_m` (about two houses in three), nothing
  changes: the eave is the ruler for any wall, as in the entry below.
* Where a side's differs (its ground is 0.5 m or more from the building's), the ruler for a
  photo of that wall is that side's `wall_height_m`, in feet, sent as `facade.wall_height_ft`.
  The engineer then has to say which side the photo shows: offer the four sides with their
  heights, and say plainly that the lot slopes (for example "west wall 14.8 ft, the building
  10.9 ft"). On the two sloped walls measured, the building's one height was 22 and 28 % short
  and the side's own was 2 and 3 % short.
* `grade_m` null means no ground was read at that side (paving, a neighbour's roof): the
  side shows the building's height, and the engineer's own figure overrides either.

**The wall's height as the ruler (EVAL_REPORT 152, December 2026; the API takes it, the app does
not use it):** `facade.wall_height_ft` with `wall_height_from` (OVERRIDES.md 4.1), alone or with
the length. What the tool can do with it:

* Offer the lidar shell's eave (`lidar.shell.eave_main_m` from `GET .../property/public`, in
  feet) as the wall's height, beside the typed length and the side picker. On the measured
  walls it sizes a photo as well as the drawing's own length does (length 2.1 %, siding 2.9 %
  with the file's lens), and it needs no choice of side.
* With the height alone the record's `facade_measured.length_ft` is the wall's length as the
  photo gives it: show which of `lidar.shell.sides[].width_m` it is within 10 % of (none for a
  wing, a bay or a gable end) as a check on which wall this is; `basis.geo.facade.matching_sides`
  is the server's rule. Two sides of the same width both match: the length says the size agrees,
  not which of them it is.
* With both given, send no lens question to the engineer for a photo that has none (no lens is
  needed), and show `ruler_gap_pct` when there is one, as a number to look at and not as an
  alarm: EVAL_REPORT 204 found no line that marks two in three wrong walls and at most one right
  wall in ten (opposite sides of a house are about as long as each other, and the gap cannot
  tell them apart).
* The browser's port (`live/property-model.js`) measures by the length only; the height and
  both are the server's until the port follows (`web/tests/fixtures/facade-reference.json`
  holds length-only walls, unchanged).

**Not built (open):** a stored facade measurement read back on the asset page (the read-only card
draws shapes, not a facade); an edit of a stored facade keeping it as `original` (the body takes
it; the tool starts afresh, or from the unsent correction); the window and door counts written to
their own rows (they are the correction's note); picking the wall on the diagram instead of a
compass side; snapping a facade corner to the photo's edges; the photo's date (`captured_on` is
not read from the EXIF, so a facade is flagged undated); deleting a finished wall's corner while
another opening is half clicked is refused until that one is finished or dropped (Escape); phones
(measuring needs a larger screen).

## 25. Found walking a real study (live run 8, EVAL_REPORT 112, November 2026)

Fixed in `live/property.js` and `live/property-model.js`: Measure on a row counted EA and priced
per SF or LF (`cost.trail.priced_per`); the appraisal's address prefilled from the extracted
fields; the public records started by confirming the house; the Draft it box carried by the
georeference. Open, each the maintainer's to design:

* **The order.** The roof, siding and gutter drafts need the house confirmed and the public
  records gathered before the assets are priced. Say so where the engineer approves components
  (a line with a link to Property while the pin is unconfirmed), or reprice when the shell arrives.
* **A lidar draft in the measure tool** carries the hand trace's flags ("no capture date", "too
  coarse") and the trace's error bound beside the draft's own; show one error (the draft's) and
  the survey's year as its date.
* **Two error figures on Draft it** (the method's "up to 33 %" in the banner, the trace bound
  under the total): one figure, with what it means.
* **Exterior drafts in the held list** read "Siding · Electrical Meter" (the photo group it was
  seen in): say "Whole building".
* **Type another number on a room draft's card** (today: Use this number, or trace; typing is in
  Correct).
* **89 unpriced rows one at a time**: a way to handle a kind together ("other", furniture: not
  counted, or one price), and the outside items listed with Measure first.
* **The Property page's length** (about three screens): the public image by year and the compare
  as one picture area with the main picture, not three stacked.
* **Many-cornered drafts**: 49 handles hide the outline at 100 %; show handles on hover or thin
  the outline.


## 26. Removing a row and standing corrections at the assets review (EVAL_REPORT 114 and 115, November 2026)

Built, in the existing Assets page and Correct dialog (no new page; `live/row-removal.js`,
`live/live-review.js`, `live/new-design.js`, styles `.rr-*` in `live/property.css`):

* **A panel of the rows with no price**, under the held drafts: each kind with its count and what
  it needs (measure it, enter it, price it or remove it), Show (filters the table to the kind),
  Remove all (one required reason for the kind) and Undo until it is sent. It says the report is
  withheld only while the result's blockers say so.
* **Remove from the study** in the Correct dialog, for any row with a component; a queued removal
  is struck in the table with its reason and Undo, and drops that row's pending edit (the API
  refuses the pair).
* **Reset to Basis AI** in the Correct dialog on a row whose earlier correction stands
  (`takeoff.inputs.asset_correction`): queues `{reset: true}`. Under each field the dialog says
  whose value the row has now: "Basis AI" or, for a field the engineer set earlier, "Set by you".

Open, each the maintainer's to design:

* **A standing correction is not marked in the table.** The row shows the engineer's values and
  its provenance chip, but nothing says "set by you in revision 2, still applied"; the dialog is
  the only place the reset is offered, and a queued reset reads "Edited by you" like any edit.
  The dialog cannot show what Basis AI's value was (the API serves the row as built, not the
  model's original beside it: docs/api/OVERRIDES.md section 6).
* **Review & send lists every correction flat** (90 lines for the 87 removals of live run 8);
  group removals by kind with the shared reason.
* **Reset asks for no confirmation and takes the dialog's optional reason**; a reason may deserve
  to be required, as it is for a removal.
* **The report's first exhibit photo** now carries no marks when nothing in it is counted; the
  Report & sign preview is the PDF, so nothing changes in the app.
* **A room's last row cannot be removed** (the API's rule at both gates); the dialog shows the
  API's refusal, with no hint beforehand.
* **Outlines the room does not list** (live run 8: nine windows on the neighbouring houses, in
  the photo taken toward the street). The photo view says "Photos now show 9 · inventory 0" and
  its first action is **Use 9**, which would add them; Not counted is one object at a time, each
  with its own reason dialog. A "none of these are this property's" action for the whole group,
  with one reason, is the missing control. The room's card on the Components page shows nothing
  about it.
* **A queued reset** now reads "back to Basis AI's values (your earlier correction of this row is
  dropped)" in Review & send (it read "reset: — → true").
* **The cost table's assumption is not shown** where the engineer sets a price: the driveway's
  row is priced as 4-inch concrete whatever its material (EVAL_REPORT 116.4); the dialog shows
  "Cost table: $5.81" with no word of what that row assumes. The API now says it (section 27).

## 27. The cost row's material and assumption (EVAL_REPORT 117, November 2026)

The cost table prices a row by its label **and** material where it has a row per material
(docs/api/COST_MATERIALS.md). Nothing in the app shows it yet; every item reads fields the API
already returns on `GET /v1/studies/{id}/assets` (`cost.trail.base`, or `cost.trail.replaced.base`
on a row the engineer priced) and on the result.

* **Beside "Cost table: $x"** (the Correct dialog and the asset's cost detail), print the row
  and what it assumes, from `base.row`, `base.materials`, `base.assumption` and `base.source`:
  "priced as asphalt: 2-inch asphaltic concrete, no base (RSMeans Residential 2020 32 06 10.10
  0021, p. 644)". `base.materials` empty means the line is for any material: print the
  assumption and source alone, as the row's cost source does today.
* **A material that was not identified** (`base.material_match` `assumed`, the review reason
  `cost:MATERIAL_ASSUMED`): say "priced as vinyl; the material was not identified" and offer the
  two ways to settle it: the unit price here, or the material at the components review (a
  reopen when the gate has passed). On live run 8 that is 16 of 286 rows (windows, exterior
  doors, bathtubs, sinks, a garage door, a countertop).
* **A material the table has no row for** (the review reason `cost:MATERIAL_ROW_MISSING`; the
  row has no cost; the result's blocker `cost_material` counts them): the row needs its own
  state, not the generic "no cost row" one, because the fix is the unit price with the cost
  book's line for the material, or the material. The cost row's `source_row` names the material
  and the materials the table does price ("... in aluminum: the cost table prices it in vinyl,
  plastic, wood"); print it. On live run 8 that is 4 rows.
* **The result's blocker `cost_material`** needs its line in the blockers list (message and fix
  come with it, like the others).
* **Review & send** for a `component` correction's `material` could say when the new material
  has a cost row and when it has none; the API does not offer that lookup (the table's
  materials per label are not on any route). Recorded as not built.
* **The catalogue** (`web/live/error-catalogue.js`, regenerated with this change: 394 codes)
  carries BASIS-COST-007 to 009 and BASIS-CORRECT-049, so a flagged row's "what and fix" text
  already reads from it.
* **The Correct dialog's Material field is free text, and the API now refuses free text.** A
  `component` correction's `material` must be one of the material vocabulary's values (or null);
  anything else is a 422 at the correction's `after`, whose message lists the values
  (docs/api/COST_MATERIALS.md section 2). The Add a component dialog already offers the list
  (`M.MATERIALS`); the Correct dialog should offer the same list instead of a text box. Until
  it does, an engineer who types "Asphalt shingle" gets the API's refusal when sending. The
  sample API (mock mode) still accepts free text. Not changed here: the dialog is the app's.
* **Done here (a plain bug in a live helper, with node tests):** the Assets page's "rows have
  no price" panel (`web/live/row-removal.js`) counts `cost_material` among the blockers that
  withhold the report and words these rows' need as "the cost table has no row for this
  material: correct the material, set a price, or remove it"; a queued price answers such a
  row. The wording and the panel's design are open to change.

## 28. Rows that are the same row in every revision (EVAL_REPORT 118, November 2026)

Backend only; nothing in the app was changed. What the API now gives that the app does not use:

* **`takeoff.inputs.lineage`** on every asset of a revision built with `ROW_ORDER=stable` (the
  default): the id of the first row of the row's `carried_from` chain, the same in every
  revision. Two revisions' assets with the same `lineage` are the same row, so the Assets
  table can keep a row's place, its selection and its open panel across a rejection or a
  reopen without asking for the diff (docs/api/REVISIONS.md section 8). Absent on a revision
  built before.
* **The order of `GET .../result` `allocation.assets`** is no longer asset-id order for such a
  revision: by room, label and category, the same in every revision. The app looks rows up by
  `asset_id`, so nothing breaks; a table that showed them in the order given now shows a
  meaningful one.
* **`GET .../assets` is still paged by asset id** (`OutputRepository`: the cursor is the id),
  so the Assets table's own order changes with every revision unless the app sorts it. Not
  changed here: it needs a keyset on the stable order, which is its own piece of API work.
* **A quantity measured once for several rows** keeps its carrying row from one revision to
  the next, so "measured with <row>" on the other rows points at the same row each time, and
  after a reopen at the assets review it points at a row of the open revision (it pointed at
  the revision before). The carrying row follows the engineer: a class, a unit price, an age,
  a removal or a material set on one of the rows moves the quantity and its dollars to that
  row in the next revision. The item is priced and printed as the carrying row's material; the
  other rows' readings are shown on their own rows only, and nothing says when they differ.
  The Correct dialog on a row at 0 that is "measured with" another does not say so yet.
* **`cost:ENGINEER_MATERIAL_NOT_PRICED`** (BASIS-COST-010, in the regenerated
  `web/live/error-catalogue.js`: 395 codes) on two rows of one item: the engineer set a
  material on a row that does not carry the item's quantity, and the carrying row's material
  is another, so the engineer's material is not the one priced or printed. Each row's
  `takeoff.inputs.material_not_priced` is a sentence naming the other row's photo group and
  the two materials, ready to show under the flag; the app shows the catalogue's "what and
  fix" for the reason today and not that sentence. The fix is a `component` correction of
  `material` on either row (docs/api/COST_MATERIALS.md section 4).
* **`takeoff.inputs.ordered_as`** on the rows of a revision that is a copy (a reopen at the
  assets review) of one built before the lineage was recorded: the id of the asset each row
  copies. Not for display.

## 29. One item seen in several photo groups: what the API offers and the app does not use (EVAL_REPORT 119, November 2026)

Backend only; nothing in `web/` was designed or looked at in a browser (the generated error
catalogue `live/error-catalogue.js` was regenerated: 399 codes). The rules are
docs/api/REVIEW_RULES.md 7.6, the fields docs/api/OVERRIDES.md 9.

**A decision for the maintainer: the default.** `SITE_ITEMS` ships as `suggest`: Basis flags
the second and later rows of a site label as probably the same item and folds nothing, so a
study's rows and dollars are what they were. `once` is built and tested: a driveway, parking
lot, sidewalk or fence becomes one row that waits for one measurement and the other rows go
to quantity 0 and $0.00 (on seven runs of the client property, 69 such rows become 21). It is
not the default because a folded row waits for nothing, a wrong fold is a missing measurement
at $0.00, and the app has no screen that shows a folded row and no control that splits one.
**The default is yours to change to `once` once the two items marked (needed for `once`) below
exist.** (Both exist in the app since section 33, seen on the sample only.)

What the app gets today under the default, read from the code and not seen running:

* A suggested row carries `review_reasons` `site:SAME_ITEM_SUGGESTED` (code BASIS-CHECK-068,
  in the regenerated catalogue, so it reads as a known code with its fix) and
  `takeoff.inputs.same_item_suggested` `{asset, component}`. It is in the needs-review list
  like any flagged row. Nothing else about it changes.

What the app does not show or offer yet:

* **A suggestion to confirm or decline.** "The same driveway as the Front row?" with Yes (an
  `asset` correction `{"same_item_as": "<that asset id>"}`) and No (`{"own_item": true}`). On
  live run 8's rows that is three questions for the one driveway, two for the fence and four
  for the porch, so a "yes to all of this label" belongs with it.
* **(needed for `once`) A folded row shown as what it is.** It reads today as an ordinary row
  at 0. `takeoff.inputs.same_item` is `{role: "with", asset, component, by, rule}` (`by`
  `basis`: folded by the rule; `engineer`: linked by hand) and `cost.trail.kind` is
  `same_item` with `cost.trail.item`; a row Basis folded is flagged
  `site:SAME_ITEM_FOLDED:<group>` and the carrying row `site:SAME_ITEM_CARRIER:<groups>`
  (BASIS-CHECK-069 and 070). Grouping the folded rows under the row that carries them, with
  "seen in Street, Front, Side", is the natural reading; the carrying row has `same_item`
  `{role: "carrier", components: [...]}`.
* **(needed for `once`) Keep separate** on a folded row: `{"own_item": true}` (the back fence,
  the second patio). The row then waits for its own measurement.
* **Same item as...** on any row, with a picker of the other rows (the same label first):
  the control that replaces removing a duplicate, so the photograph keeps its link to the
  report line. The API refuses a quantity in the same correction, a row the same decision
  removes, a row of another schedule and a circle of links; a quantity or a unit price
  already on the row is set aside while the link stands (`same_item.quantity_set_aside`,
  `unit_price_set_aside`): say so before the engineer confirms.
* **Undo** for both: `{"same_item_as": null}` or `{"own_item": false}`; Reset to Basis AI
  clears them too. The row's standing link is `takeoff.inputs.item_link` (`own`, or
  `same_as_component`, with the reason and the revision it was set in), the same way a standing
  correction is `takeoff.inputs.asset_correction`.
* **Review & send** shows a queued `same_item_as` and `own_item` as raw fields; they need words
  ("the same item as the Front row", "kept as its own item").
* **The sample API** (`live/sample-api.js`) neither suggests, folds nor links: mock mode shows
  every row alone, as `SITE_ITEMS=per_group`.
* Under `once`, read from the code: the "rows have no price yet" panel lists rows whose
  `cost.total` is null (`live/row-removal.js`), so it would list the one driveway row where it
  listed four; Measure is offered only on a row not measured with another
  (`live/property-model.js`), so only on the carrying row.
* **The row that carries is the same row in every revision** (section 28's order: a row the
  engineer decided something about, then the row that carried before), so a grouping under
  the carrying row does not move between revisions. A row the engineer linked whose material
  they also set, when it is not the carrying row's, is flagged with the carrying row
  `cost:ENGINEER_MATERIAL_NOT_PRICED` and both carry `takeoff.inputs.material_not_priced`
  (section 28): the same words as for a shared roof, nothing new to draw.

## 30. One counted item priced in several photo groups: what the API offers and the app does not use (EVAL_REPORT 123, November to December 2026)

Backend only; nothing in `web/` was changed and nothing was looked at in a browser. The rules
are docs/api/REVIEW_RULES.md 7.7. A window, an exterior door or a garage door that has a row
inside and a row outside is now one row carrying the property's count and the other rows at
quantity 0 and $0.00 (`COUNTED_ITEMS`, default `once`), each fold flagged on both rows; a row
the engineer decided anything about stands apart on its own count; a second air conditioner,
panel or sign row in another outside group is suggested as the same item and priced as it
stands.

What the Assets page gets with no change, read from the code and not seen running: the folded
rows are section 29's folded rows (`takeoff.inputs.same_item`, `cost.trail.kind` `same_item`,
`site:SAME_ITEM_FOLDED` and `site:SAME_ITEM_CARRIER`), so whatever is built for a folded
driveway row shows a folded window row.

What the app does not show or offer yet:

* **The row that carries the count reads as its photo group's row** ("Front: windows 43").
  It is the property's count: `takeoff.inputs.counted_once` is `{rule, count, counted_on:
  "outside" | "inside", outside, inside, outside_rows, inside_rows}` (plus `carried`,
  `apart`, `engineer_count`, `photographs`, `not_subtracted` when they apply) and `own_count`
  is what its own group showed. "Windows, whole property: 43 counted outside in 9 groups; 26
  seen again from inside" is the reading, with the folded rows under it by group and their
  own `count`.
* **Where a correction goes decides what it means.** On the carrying row a count, price,
  class, age or material is the whole line's. On any other row it is that room's: the row
  stands apart with its own count and the carrying row holds the rest (`counted_once.apart`
  lists each with its count, `by` and `why`; `site:COUNT_ROW_APART:<group>` on both rows).
  The form should say which before the engineer saves: "This prices the bedroom's 2 windows;
  to price every window, set it on the Windows (whole property) row."
* **The flags to settle**, each on the row to act on: `site:COUNT_SUMMED_OVER_VIEWS` (a sum of
  several outside views, may be high), `site:COUNT_BELOW_OTHER_SIDE` (an engineer's count
  under what the rooms show), `site:ROWS_COUNT_OVER_PROPERTY` (rows apart that count more
  than the property), `site:COUNT_NOT_SUBTRACTED` (a quantity in square feet on a window row
  that the count could not take out), `site:FOLDED_ROW_DIFFERS:<group>` (a folded row read as
  another material or class; `takeoff.inputs.folded_row_differs` has both readings).
* **A suggestion with dollars on it.** `site:SAME_ITEM_SUGGESTED` on a second air
  conditioner, panel, sign, shed or pool row is section 29's question ("The same air
  conditioner as the AC Condenser row?"), but here both rows are priced in full until it is
  answered, so it belongs with the things to settle before approving, with the row's dollars
  beside it. The same flag is on a window or door row of a group whose type does not say its
  side (`other`, `ambiguous`, `mechanical`), naming the carrying row.
* **Merging the outside photo groups at the rooms review** (`room` correction `merge_into`,
  already offered) makes the room step count the outside photographs together. In stored
  predictions that counted low where the separate groups count high (EVAL_REPORT 123.3), so
  it is a second reading for the engineer, not the answer; nothing in the app relates it to
  the flag above.
* **The sample API** (`live/sample-api.js`) counts every row alone, as
  `COUNTED_ITEMS=per_group`.

## 31. Signer details and one-line text: what the API enforces (EVAL_REPORT 125, December 2026)

Nothing to build; two facts for whoever next touches the forms or the sample API.

* **`PUT /v1/me/signer` validates each value as sent** and trims the three texts after. The
  form already trims and takes the jurisdiction from the list (`firm-model.js`, `signerBody`),
  so it is not affected. A value that reaches the API with a tab, a line break or another
  control character at an end, padded past its limit, or a jurisdiction that is not exactly
  one of the 55 codes is 422 at that field (it was accepted before). `trim()` does not remove
  U+001C to U+001F or U+0085; a pasted name carrying one is 422.
* **The sample API's `TEXT` check** (`sample-api.js`) is the one-line pattern as it was
  written before, with `\s`: in JavaScript that refuses a text of only U+FEFF, which the API
  accepts. The pattern the API now publishes lists its characters and reads the same in
  JavaScript (docs/api/openapi.json, any one-line field); copying it would make the sample
  agree. (Copied in section 33.)

## 32. Found in the UI polish at tablet widths (November 2026)

* **Error catalogue texts name internal settings.** `basis/errors/catalogue.py`'s `what` lines put
  setting names in backticks (BASIS-CAPTURE-007: "took longer than its limit
  (`CAPTURE_PAGE_TIMEOUT_S`)"), and the app shows `what` to engineers in its error guidance
  (`live/error-help.js`, `Live.errorText`). The Property status line now shows only the code for
  support beside its own plain sentence; the catalogue's customer-facing wording is the backend's
  to change (or a separate operator-only field).
* **Done in round four of the polish:** the measure tool's foot has its own space (the controls
  scroll above it); a lot's area keeps its figure whole; the four sides' captions have the same
  lines; the diagram's source moved off the drawing's corner; a message sits on the decision bar,
  not on the last table row.
* **Open from the review (rounds four to six), not changed:** where the two reviewers disagreed,
  nothing was changed: the measure tool's dated-picture chips (one reviewer wants them to wrap, as
  they do, the other a single scrolling row with a "More dates" menu), the Results "2 checks to
  review" chip (one keeps it, the other wants a text link and a wider gauge), Home's columns at
  834 px, and the order of the measure panel (the reviewer who asked for the result first in
  round four asked for it last in round six). Named by one reviewer only: the sticky decision bar
  overlays schedule rows while scrolling (since done: the bar is docked and the page reserves its
  height, the maintainer having approved the layout change); the Correct dialog's footer on one row with Remove from
  the study apart from Reset; "Details" as a bordered button like Edit; a small cut-out's edge
  lengths close to the outer edge's. The two error figures on Draft it stay as section 25 leaves
  them.
* **Found by the final screen check (three passes, one per window size); all done since except the
  scale box and the edge-tag rounding, which are left as they are (the scale box moves with the
  pan, and the tags round so they fit on the picture while the table keeps the inches):** the "rows
  have no price" panel's heading still counts a row set to be removed ("3 rows have no price yet",
  then "1 row is set to be removed; 2 rows are left"); the checkboxes (Pin, Parcel, Snap,
  Verified) are the browser's blue, not the green; a few inputs (the Property address, Known
  length) have squarer corners than the dialogs' inputs; the "Needs signature" header pill has no
  dot where "Needs review" has one; the Remove dialog's "Remove the row" is an outline button like
  Cancel; on the asset page "Edit measurement" is a smaller button than "Correct
  classification"; a diagram's scale box can sit over a dimension at some pans; a public image's
  "For seeing, not measuring" mark wraps in its card; edge tags round to whole feet where the
  Edges table shows inches (36' and 35'-10"). Each is small; they are listed for the maintainer.
* **Round seven (the last; the street-level screens added), scores flat with rounds four to six:**
  the two reviewers named no fix in common, so nothing was changed. Both keep the tablet assets
  table and measure layouts as they are. They disagree on the Remove button (one keeps its
  separate treatment, the other wants it a red text button on one footer row). Named by one
  only: the two "expected error" labels on Draft it (section 25's decision), a draft quantity
  beside a green "OK", matching edge names on a cut-out's drawing and table, a grip on the
  before-and-after divider, the asset name shown as a link at tablet width (Sol); empty space in
  the measure panel at 1280, a single scrolling row of picture chips, the Property header's three
  equal buttons with Gather again in the amber notice, and the filled green Measure buttons in
  the schedule competing with Approve assets (Opus).
* **The sample's &costrow=material** gives the primary bedroom's windows a material the cost table
  has no row for (`cost:MATERIAL_ROW_MISSING`, blocker `cost_material`), to see section 27's
  sentence in the "rows have no price" panel. It fits at 834 px.

## 33. One item seen in several photo groups: what the app now shows (December 2026)

Sections 29 and 30 built in `web/` on the sample only (`live/same-items.js`, its styles in
`live/same-items.css`; the sample switches `&same=suggest|once|linked` in
`live/sample-same-items.js` write the API's shapes, read from docs/api/REVIEW_RULES.md 7.6
and 7.7, docs/api/OVERRIDES.md 9, docs/api/REVISIONS.md 8 and docs/api/openapi.json). Nothing
was run against a live API; every screen below was seen on the sample at 1440 x 900,
1280 x 800 and 834 x 1112.

**The two items section 29 marks (needed for `once`) now exist in the app:**

* **A folded row shown as what it is**: under the row that carries it, as "Seen in Street"
  with its own count ("4 windows seen here") and "In the line above" for its dollars; alone
  (a filter that hides the carrying row) it says "Counted on the X row". The asset page and
  its cost card name the row that carries the quantity and dollars instead of 0 and $0.00.
* **Keep separate** on a folded row (`{"own_item": true}`), with Undo.

The `SITE_ITEMS` default is unchanged (`suggest`); changing it is the maintainer's decision.
Not verified: the screens against a live API, and a study with folded rows in an earlier
revision's links beyond the one the sample seeds.

Also built: the suggestion as a question with Yes and No and "Yes to all" per label (the
row's and the named row's dollars beside it when both are priced); Same item as... on the asset
page with a picker (same label first, rows set to be removed left out) that says what is set
aside before the engineer confirms; Undo of a queued answer or of a link standing from an
earlier revision; the carrying row as "Windows, whole property: 12 counted outside in 3
groups; 4 seen again from inside in 3 groups" with a table of each group's count; the Correct
dialog's note on whose change it is (the whole line's, that room's, a folded row's, a linked
row's, a row measured with another); words for every `site:` flag of sections 29 and 30 and for
`cost:ENGINEER_MATERIAL_NOT_PRICED`, whose sentence from the API is shown as sent; words for
the queued `same_item_as` and `own_item` in Review & send. The sample's one-line text check is
now the published pattern (section 31).

**Council, three rounds (Sol and Opus, the polish branch fed the same sample rows as the
other build):** the branch scored 7.7 and 7.3 overall in round one, 7.4 and 7.3 in round two,
7.3 and 7.6 in round three; the other build 6.6 to 6.9 and 6.1 to 6.5. What both named was
changed each round (DESIGN_NOTES, December 2026); what one named or they disagreed on is listed
there as open.

What the app still does not do, and what the API would need:

* **The evidence photo's caption counts the instances on that photograph** ("none counted" under
  the front yard picture of the row carrying 12 windows, because the sample's evidence has no
  window instances on it). Both reviewers read it as contradicting the group's count, and so
  did all three final read-only checks (one per window size). It is the API's evidence, shown
  as it comes; the sample's photographs carry no window outlines. A caption that says what the
  group counted (`counted_once.outside_rows`) rather than what is outlined on the photograph
  may need the evidence to say which group a photograph belongs to (not checked against the API).
* **The catalogue's texts for BASIS-CHECK-068 to 076, BASIS-COST-010 and BASIS-CORRECT-050
  name settings, fields and EVAL_REPORT sections** (section 32's finding, again). The app
  shows its own plain sentences for these codes (`live/error-help.js`, `WHAT` and `FIX`).
* **`takeoff.formula` and `cost.source_row` name the carrying row by its asset id** ("see asset
  <id>"). The app prints "another row" in their place; a group name in the API's text would
  let it say which.
* **A 422 for a link (`correction_value` or `correction_target`) has no code of its own per
  cause.** The app says the five causes together (BASIS-CORRECT-050).
* **Merging outside photo groups** (section 30) is still not related to the count flags.

## 34. A trace above the ground: what the API offers and the app does not use (EVAL_REPORT 128.1 and 129.4, December 2026)

A capture's straight-down view is a perspective picture: its `pixel_size_m` is the ground's
scale, so a roof edge traced at its eave reads long (one house: +5.2 % on the close aerial,
+1.1 % on the wide one; -0.2 % and +0.5 % once corrected, EVAL_REPORT 128.1). The backend now
takes the trace's height and measures it on its own plane (docs/api/OVERRIDES.md section 4.2).
Nothing below is built in the app.

* **The capability.** `GET /v1/capabilities` has `raised_measure` (setting
  `MEASURE_RAISED_PLANE`, default false, with `TRACED_MEASUREMENT`). While it is false a
  measurement carrying `raised` is a 422 ("raised-plane measurements are turned off on this
  deployment").
* **What to send.** For a roof-level trace (gutters, eaves, a roof outline) on a capture's
  straight-down view (the close aerial), the measure tool can add `raised: {"height_m": ...,
  "camera_m": ...}` to the lon/lat measurement, with `view.kind` `capture`. `height_m` is the
  public gather's lidar eave, already served: the shell's `eave_main_m` (docs/api/PUBLIC_GEO.md),
  else `lidar.building.eave_m`. `camera_m` is the view's `range_m` (docs/api/PROPERTY_CAPTURE.md),
  already served; it is the camera's distance to the point, which is its height only for a
  view looking straight down (`tilt_deg` 0), so offer it only there. The points stay as
  traced; the server multiplies lengths by `(camera_m - height_m) / camera_m` and areas by its
  square. A ground-level trace (a driveway, a patio) sends no `raised`.
* **What comes back.** The record adds `raised` as sent and `raised_factor` (the length
  factor, 6 places); the formula adds "on a plane 13.42 ft above the ground seen from 542.3 ft
  (lengths x 0.9753)". The expected error in percent is unchanged.
* **The app's own validator must learn the key.** `live/property-model.js` lists the body's
  keys (`TOP_KEYS`) and refuses any other, so it would refuse a body with `raised`; and its
  `bodyOfRecord` strips the computed keys (`COMPUTED`) when a stored record is sent again,
  which must gain `raised_factor` (the server refuses it as an unknown key in a body). Its
  rules are `basis/domain/traced.py`'s: lon/lat only, a `view` of kind `capture`, exactly the
  two keys, both numbers finite, `height_m` above 0 and at most 1,000, `camera_m` above 0 and
  at most 100,000, the height below the camera; an `original` may carry its own.
* **Two neighbours of this change, for the same pages (EVAL_REPORT 129.1 to 129.3).** With
  `CAPTURE_TERRAIN_ALTITUDE` on, a capture whose ground height could not be read carries a
  note with `part: "terrain"` (BASIS-CAPTURE-026); the Property page already shows any note's
  `message`, so it appears without a change, and the sample API has no such note. With
  `GEO_LIDAR_DATUM` or `GEO_LIDAR_OUTLINE` on, the lidar outline the page draws is moved about
  a metre or drawn as an alpha shape; the stored gather says so (`datum_shift_m`,
  `outline_method`) but `GET .../property/public` does not return either yet.
* **The fitted roof outline (EVAL_REPORT 139; `GEO_LIDAR_OUTLINE=fitted`, off).** Nothing for
  the pages to do while it is off. With it on the lidar outline and the shell's walls the
  Property page and the measure tool draw have a building's own corners (a rectangle is four
  points, not eighteen), which is what an engineer drags; the stored gather carries
  `outline_method: "fitted"` and the route still does not return it. One thing a page could
  use later: a roof whose fitted outline fell back to the cells' has no `outline_method` on
  its shell, so the two can be told apart once the route returns the field.
* **The squared roof outline (EVAL_REPORT 172; `GEO_LIDAR_OUTLINE=squared`, the default
  since EVAL_REPORT 194).** Nothing has to change on the pages. The outline the pages draw is straight
  edges and right angles only (a rectangle is four corners), and the stored gather carries
  `outline_method: "squared"` or `"grid"` where it was refused; the route does not return the
  field yet.
* **The size check (EVAL_REPORT 133).** A drafted roof, siding or gutter row now carries
  `inputs.size_check`, a sentence comparing the drafted roof with the building footprint on
  record at the pin (or saying it was not checked); a row the check refused carries the same
  comparison in `draft_not_used`. Worth showing beside the draft's expected error: it is the
  one place the engineer sees that a second source agrees. The footprint itself
  (`lidar.structure`: its outline, area and image date) is stored with the gather and not
  returned by `GET .../property/public` yet; drawn over the public image beside the lidar
  outline it would show the disagreement at a glance.
* **The shape check (EVAL_REPORT 173; `MEASURE_DRAFTS_SHAPE_CHECK`, `flag` since EVAL_REPORT
  194).** The pages have no sentence of their own for the new reason and show its code in
  words (`web/live/review-reasons.js`). A drafted roof, siding or gutter row whose roof does
  not match the footprint on record in shape or place carries the review reason
  `measure:DRAFT_SHAPE_DIFFERS`, and every drafted row carries `inputs.shape_check`, a sentence
  saying what was compared and what failed. The fix is the engineer's look at the outline: the
  footprint drawn over the lidar outline on the public image (not returned by
  `GET .../property/public` yet, as for the size check) is what would make it quick.
* **The overhead check (EVAL_REPORT 175; `MEASURE_DRAFTS_OVERHEAD_CHECK`, off).** Nothing for
  the pages to do while it is off. With `flag`, a drafted roof, siding or gutter row whose roof
  lies more than a fifth off the roof the gather's picture shows carries
  `measure:DRAFT_OVERHEAD_DIFFERS`, and every drafted row carries `inputs.overhead_check`, a
  sentence. The picture's roof outline (`lidar.overhead.outline`) is stored with the gather and
  not returned by `GET .../property/public` yet: drawn in a second colour over the lidar outline
  on the same public image it shows the strip or lobe at a glance, which is what the engineer
  is asked to look at.
* **What the second read left out (EVAL_REPORT 202; `GEO_SHELL_KEEP_LEFT_OUT`, off).** Nothing
  for the pages to do while it is off. With `flag`, a roof, siding or gutter row drafted from a
  roof that was read again inside the footprint on record, where that second read may have left
  out a part of this building (a porch roof, a lean-to, an attached garage, an addition the
  footprint does not show), carries the review reason `measure:DRAFT_KEPT_LEFT_OUT` and
  `inputs.kept_left_out`, a sentence saying how much roof was left out. The pages have no
  sentence of their own for the reason and show its code in words (`web/live/review-reasons.js`).
  What would make the engineer's look quick is the part itself drawn on the public image: the
  first read's outline in a second colour beside the kept outline, or the points left out. The
  gather stores the measures (`lidar.shell.kept_to_footprint.left_out`: points, roof cells,
  planes, height, extent) but not the first read's outline or the points, and
  `GET .../property/public` returns none of it yet. The fix is the engineer's: draw or enter the
  measurement with the part if it is this building's, or verify the row as drafted.
* **The wall height read again (EVAL_REPORT 135).** A drafted siding row now carries
  `inputs.wall_height`, a sentence saying how many of nine re-reads of the wall height agree
  and what their median is; a siding row whose height did not hold carries the same sentence
  in `draft_not_used`. The measure tool's facade wall height is still the shell's one read
  (`eave_main_m`): the stored `shell.wall_height` (`median_m`, `steady`, `heights_m`) is not
  returned by `GET .../property/public` yet, and where it is not steady the tool would do
  better to offer no height than the one read.
* **The area of lidar read (EVAL_REPORT 136).** A building wider than 80 m is now read whole
  (`lidar.area` `footprint`), so its outline and rows can be drafted where they were refused
  before, and a lot too large to read whole is read round its building (`lidar.area`
  `lot_part`). Where the larger area could not be read the stored `lidar.area_note` says why (a
  very large building, most often) and the outside stays on the appraisal formula; neither key is
  returned by `GET .../property/public` yet. The public image is still `GEO_EXTENT_M` across
  (160 m): the outline of a building wider than that runs off it.
* **A second lidar source (EVAL_REPORT 137).** Where the federal index has no lidar the
  outline, heights and exterior drafts can now come from a NOAA survey. `lidar.credit` and
  `lidar.project` are then NOAA's, and the property page should show the credit the record
  carries (it does: `lidar.credit`) and the year the survey was flown, which is often 2014 or
  2015: a building newer than the survey is not in it. A drafted row's `source` says "NOAA
  Digital Coast lidar, ..." in place of "USGS 3DEP lidar ...". The record's `source` and
  `source_name` are not returned by the route yet.

## 35. A visitor's photo sphere told by its id's shape (EVAL_REPORT 145.3, December 2026)

The save route (`POST .../property/street-views`) and the capture worker now refuse a visitor's
photo sphere by the shape of its id, not only by its prefix (setting `STREET_VIEW_VISITOR_RULE`,
default `id_shape`): the service's own panoramas have ids of exactly 22 URL-safe base-64
characters, and every visitor id seen was 28 to 44 long (`CIABIhAl...` from the page, `CAoS...`
from the viewer's lookup) or started `CIHM0og` / `AF1Qip`. The app's `isVisitorPano`
(`web/live/property-model.js`) still checks the two prefixes only, so for a `CAoS...` or
`CIABIhAl...` panorama the viewer offers Save and the API answers 422
`street-view-visitor-photo`. Not built in the app:

* `isVisitorPano` could also answer true for an id that is not `/^[A-Za-z0-9_-]{22}$/` and
  keep the prefix list (a `CIHM0og...` id is 22 long), so the viewer's line says "a visitor's
  own photo, which cannot be saved" before the engineer presses Save. The viewer already looks
  up the service's own panoramas only (`sources: [GOOGLE]`), so this is reached only when the
  engineer steps onto a visitor's sphere.

## 35. Which building the typed address names: what the API offers and the app does not use (EVAL_REPORT 140, December 2026)

A search puts a typed address where its index puts it: on the building, on the street in front,
on the lot's centre or on a neighbour, and the lidar measures the building at the pin. With
`CAPTURE_PIN_CHECK` the capture now checks the searched point against the building footprints
and address points on record and stores the answer on the pin as `placement_check`
(docs/api/PROPERTY_CAPTURE.md section 1, "The placement check"); the default is `move`, so a
check that ties the address to a building puts the pin on it before the views are taken.
`GET .../property` and
`PUT .../property/pin` already return it; the page does not use it. Nothing below is built.

* **Draw the building under the pin.** On the "Is this the right house?" step, draw
  `placement_check.building.outline` (`[lon, lat]` corners) over the close aerial beside the
  pin, as the lidar outline is drawn. A pin inside the outline reads at a glance; a pin on the
  street beside a highlighted house reads as wrong at a glance.
* **Say it in words when the pin is not on it.** One sentence above the two buttons, from
  `status` and `applied`:
  * `on_building` with `by` `address_point` or `recorded_address`: nothing to add (or "The
    address on record is this building").
  * `moved` and `applied`: "The search put the address 24 m away; the pin was moved onto the
    building the address is recorded for" (`moved_m`), with the searched point
    (`searched`) drawn faintly, so the engineer sees both.
  * `moved` and not `applied` (the setting is `record`): "The address is recorded for the
    building outlined, 24 m from the pin", with a button that sends that point as the pin
    (`point`) without confirming it.
  * `refused`: the `why` text ("two places carry this address", "no building near the pin",
    "the address has no house number and street"), and the advice "Move the pin onto the
    building before confirming it". EVAL_REPORT 174 measured why this matters: of 30 typed
    addresses the check refused 7, 5 of them with the search's point on the wrong place, and
    confirming those 5 without moving the pin drafted another building 3 times (a commercial
    building, a whole townhouse row, an outbuilding); the other 2 drafted nothing.
  * `unchecked`: "The pin could not be checked against the building records".
  * `disagreement` set: say it first ("The search put the pin on another building").
  * `address_point.direction_dropped`: "Matched only without East or West: check the
    street".
  * `address_point.spelling_close`: "Matched a street one letter from the spelling typed:
    check the street" (the check found the address under a corrected spelling).
  * `refused` with code `BASIS-GEO-028` while the pin sits on a building: the record names
    no building here, so the pin is on a building nothing ties to the address (in section
    140 the pin alone was on another building more often than on the house). Say "Nothing on
    record ties this address to the building under the pin" rather than nothing.
  * `by` `parcel` (only with `CAPTURE_PIN_PARCEL` on, EVAL_REPORT 174): the building was tied
    through the lot carrying the typed address, not by a record of the building itself. Say
    "The lot recorded for this address has one building: the pin is on it". A refusal with
    `parcel.why` set ("2 buildings stand on the lot carrying the typed address") is worth
    showing: it tells the engineer which lot to look at. `parcel.match` other than `exact`
    (EVAL_REPORT 177): "The county roll writes this address without its direction" or "...
    as a range of numbers (351-353)": the engineer checks the street.
  * `geocoder.tied` (only with `CAPTURE_PIN_GEOCODER` on, EVAL_REPORT 177): the search put the
    pin far from the house and the building was found by reading the records round a second
    map's point for the address. Say it first and with the distance: "The search put this
    address 3.1 km away; the address records place it here" (`moved_m`), and draw the
    searched point (`searched`) on a wider map, since it is often off the close picture.
  * `by` `dwelling` (only with `CAPTURE_PIN_DWELLING` on, EVAL_REPORT 182): several buildings
    on record carry the address and by far the largest was taken for the house. Say "Several
    buildings carry this address; the pin is on the largest (`ratio` times the next)" and draw
    the others' outlines faintly, so a barn taken for the house is easy to see. A refusal with
    `dwelling.why` set ("2 buildings carry the typed address and the largest (124 m2) is only
    1.57 times the next") says why the engineer must place the pin: show it.
  * `refused` with `geocoder` set and not tied: show `geocoder.point` faintly beside the
    searched point when the two are far apart (`geocoder.to_search_m`): "Another map puts the
    address 236 m from the search's point; neither is tied to a building on record. Place the
    pin on the house." It gives the engineer a second place to look, never a pin.
* **No provider names.** The page names no source; the building footprint needs its credit
  where it is drawn (`basis.geo.structures.CREDIT`, the same credit the size check's footprint
  carries). The address points are public domain.
* **Moving the pin by hand clears the check** (`placement_check` becomes null), so after a
  move the page shows the engineer's point with no sentence.
* **Mock mode.** The sample API (`web/live/sample-property.js`) answers a `search` pin with no
  `placement_check` member; a sample of each status would let the page be built in mock mode.

## 36. Which sources a measurement stands on: what the API offers and the app does not use (EVAL_REPORT 161, December 2026)

The API now says, for every study, which lidar its outside rows stand on or why none, and under
which settings. Nothing below is built; no screen was added.

* **The operators' list across studies** (`GET /v1/ops/measure-sources`,
  docs/api/MEASURE_SOURCES.md): one row a study, newest first, any firm (`org_id` keeps one),
  paged by `next_cursor`. Per study the pin (placed, confirmed, the typed-address check), the
  newest gather and its lidar outcome (`used`, `none`, `failed`, `off`; the source, the survey
  and year; the shell `drafted`, `refused`, `unread` or `off` with the first part refused; the
  footprint on record found or not; the settings in force), the counts of captures and saved
  street views, and of the roof, siding and gutter rows how many stand on a lidar draft, how
  many are still unverified and how many kept the formula, with the reasons. The developer
  pages (`web/developer/`) have no view of it: a table with a firm filter, and a tally by
  `gather.lidar.outcome` at the top, would answer "which houses used the lidar" at a glance.
  No address or coordinate is served, so the table names a study by its name and firm.
* **The lidar outcome on the timeline** (`geo.completed`, `detail.lidar`,
  docs/api/TIMELINE_AND_AUDIT.md): the app has no wording of its own for a `geo.*` event (none
  is named anywhere under `web/`). A line for it could say "Lidar: IA_Test_2020 (2020),
  building drafted", "Lidar: none at this address" or "Lidar: could not be read" from
  `outcome`, `project`, `year` and `shell`. Name no source beyond the survey's own name and the
  credit its record carries.
* **The new "not drafted" sentences** (`takeoff.inputs.draft_not_used`,
  docs/api/MEASURE_DRAFTS.md, the table of causes). `notUsedHint` in
  `web/live/measure-drafts.js` chooses the fix from the sentence. As it is today
  (pinned in `web/tests/measure-drafts-display.test.cjs`): "no public records gather has been
  made", "... has succeeded: the newest failed", "... has finished yet", "the lidar could not be
  read ..." and "... gathered around an earlier pin" send the engineer to the Property page to
  gather again; "found no lidar at this address" and "read the lidar but stored no building
  shell (GEO_SHELL is off)" say "Measure it yourself with Measure", which is right (gathering
  again finds the same). Two it words poorly: for "no public records gather has been made" the
  fix says "Gather the public records again" (there was no first time), and for "no public
  records gather asked for the lidar (GEO_LIDAR)" it also says to gather again, which cannot
  help while the setting is off. Choosing the hint by `draft_not_used_code` instead of the
  sentence would be steadier: `BASIS-GEO-010` is "no lidar here", a `BASIS-GEO-005`, `-006` or
  `-011` is "try the gather again".
* **The draft settings on a row** (`takeoff.inputs.MEASURE_DRAFTS_CUT_ROOF`,
  `MEASURE_DRAFTS_SIZE_CHECK`, `MEASURE_DRAFTS_WALL_HEIGHT`, and `draft.settings`): for the
  audit trail and operators, not for the engineer's card; the asset page lists a takeoff's
  inputs and will show the three as it shows any other input.
* **Mock mode.** The sample API's drafted exterior rows carry the three settings and
  `draft.settings` (the fixture test requires the same fields as the real API). It has no
  `GET /v1/ops/measure-sources` and writes no `geo.completed` event; its not-drafted rows
  have only the two pin reasons (unchanged sentences, `BASIS-MEASURE-004`), none of the new
  ones.

## 37. A pin's first point without the property pictures (EVAL_REPORT 162, December 2026)

Read in `web/live/property.js`, not run in a browser. Nothing below is built.

* **The gap.** The Property page gives a pin its first point only through the property
  pictures: the address form saves an address ("Save and take pictures") and the capture's
  search places the point. With the pictures off (`PROPERTY_CAPTURE=false`; on by default since EVAL_REPORT 194) and public
  records on (`PUBLIC_GEO`), a pin with an address and no point reads "No point yet: the address
  is searched when the pictures are taken", and nothing on the page can place one, so the
  gather has no point to look up (`POST .../property/public` answers 422 `geo-no-point`) and no
  roof, siding or gutter row is drafted from the lidar.
* **What the API already takes.** `PUT .../property/pin` accepts `lat` and `lon` with the
  address (docs/api/PROPERTY_CAPTURE.md); a point sent that way is the engineer's and can be
  confirmed in the same request. A field for the coordinates, or a map to click that needs no
  capture, would let a deployment without the pictures measure a building from the lidar.
* **Why it matters now.** Since section 162 a study that has asked for a gather is drafted with
  no setting to turn on; the first point is the one step that still needs the pictures.

## 38. A study's whole trace: what the API offers and the app does not use (EVAL_REPORT 164, December 2026)

Nothing below is built, and none of it belongs in the firm's app: the trace is for Basis
developers only (platform operators), so the only place a screen could go is the developer
pages (`web/developer/`), never a study's screens.

* **What the API offers.** `GET /v1/ops/studies/{id}/trace?reason=...` (docs/api/STUDY_TRACE.md):
  everything recorded about one study in one time-ordered list with one envelope an entry
  (who, when, how long, which step and attempt, status, code), each paid call nested under the
  step attempt it belongs to with its model, tokens, cost and the references to its stored
  prompt and answer; `totals` per stage and per step; `problems` and `gaps`, each naming the
  entry and the reason; and a `verdict` (`complete`, `healthy`). `verify=true` opens every
  stored file and compares it with its recorded sha256; `payloads=true` inlines the page's
  prompts and answers; `limit` and `cursor` page it, `format=ndjson` streams it.
* **What a developer screen would need to respect.** `reason` is required and every open is
  written to the study's timeline, where the firm reads it: a screen must ask for the reason
  before it loads anything and must not re-fetch on its own (each fetch, each page included, is
  one more access row). The verdict and the open gaps belong at the top and cannot be folded
  away: a trace read without `verify` is never complete, and the page has to say that the
  files were not opened rather than show an empty gaps list. `not_checked` is part of the
  answer and should stay on the screen.
* **What exists instead today.** The command `python -m basis.audit.study_trace <study id>`
  prints the same document at a terminal and writes it as one JSON file (`--out`); it needs
  the database and writes nothing.

## 39. Step starts and a gather's or capture's steps: developers only (EVAL_REPORT 167, December 2026)

Nothing to build, and nothing changes for the firm's app. The rows this section added
(`activity.started` for every attempt, `geo.step_started` / `geo.step_ended`,
`capture.step_started` / `capture.step_ended`) are for Basis developers only: the API leaves
them out of everything a firm reads (`GET .../timeline`, also when asked for by `event_type`,
`.../timeline/steps`, `.../audit`, `GET /v1/me/activity`, the export's `summary.timeline`), so
the study screen's "Recorded events" list shows exactly what it showed before. They are on the
developers' study trace (`GET /v1/ops/studies/{id}/trace`, section 38), the only place a screen
for them could go (`web/developer/`), never a study's screens
(docs/api/TIMELINE_AND_AUDIT.md "Rows for Basis developers only").

## 40. A picture of every measuring step: developers only for now (EVAL_REPORT 170, December 2026)

Nothing changes for the firm's app. The study trace (`GET /v1/ops/studies/{id}/trace`, section
38) now lists one entry of kind `picture` for each step picture (`step_pictures`: the lidar walk
of seven pictures and the points read, each capture view's full screenshot and the ruler
screenshot, the photo's marks after the localizer and after each engineer change), with the
file's `uri` and its check, and `pictures` totals by source. A developer screen (`web/developer/`)
could show them as a strip per gather, capture or photo; no route serves a picture's bytes yet
(the command's `--save-pictures DIR` copies them out).
Whether engineers should see the lidar walk on the Property page (it explains where a drafted
measurement came from) is Bryan's to decide; the API offers no firm route for the pictures yet.

## 41. When each source was captured: what the API offers and the app does not use (EVAL_REPORT 178, December 2026)

* **The dates, one list.** `GET /v1/studies/{id}/property/public` returns `source_dates`:
  `sources`, one entry per source the outside measurements stand on (the lidar survey, the
  current overhead picture, the footprint on record, the parcel, the newest Google Earth
  capture), each with `start`, `end`, `precision` (`day`, `range`, `year`, `unknown`), `how`
  (`data`, `published`, `name`, `unknown`) and a `note`; and `spread`, words where they were
  captured in different years. Show the list beside the property's measurements ("Lidar: flown
  9 April 2018 (from the points)", "Overhead picture: 2 April 2020", "Google Earth: 2 June 2024",
  "Parcel: no date"), and the `spread` sentence as a note when it is not null. Nothing reads it
  yet. docs/api/PUBLIC_GEO.md.
* **How it is known matters.** `how` `data` is the strongest (read from the lidar's own points),
  `published` the source's metadata, `name` only the year in its name (which is wrong by a year or
  more for many surveys: EVAL_REPORT 178.4); show `name` dates as "about", and `unknown` with
  its `note`.
* **The lidar's own disagreement.** `lidar.dates.disagrees` says where the points fall outside the
  published window or the name's year is not the year flown. An engineer comparing a survey by
  its name with a building permit should see it.
* **On each row.** A drafted roof, siding or gutter row carries `takeoff.inputs.source_dates` (one
  line: each source, its date, how known, and the years-apart warning). Show it under the
  quantity's source text on the asset screen.
* **Each picture.** `current.taken` / `history[].taken` is when the picture was taken;
  `captured_at` is only when Basis fetched it. Label the overhead picture with `taken`.
* **Google Earth with no date.** A capture view whose `imagery_date_note` is "the viewer showed no
  imagery date on this view (its date slot is empty)" was not misread: Google showed none for it
  (wide views, and some places at every zoom). Say "Google shows no date for this view", not
  "unreadable".
* **Street View is not dated (to build).** The panel can read the panorama's month from the Maps
  JavaScript API (`StreetViewPanoramaData.imageDate`, "YYYY-MM") when the engineer saves a view;
  the saved-views route takes no date and the table has no column for one yet. Send it with the
  save once the API takes it (a migration and a field; not built in section 178).
* **Parcels and the geocoder.** The parcel layers give no per-parcel date Basis reads (some give a
  layer edit date, which is not when the boundary was drawn): the parcel is listed as unknown
  with that reason. The Census geocoder (EVAL_REPORT 177) asks the current address-range
  benchmark (`Public_AR_Current`) and stores no release date; it is not in the list yet.

## 17. The traced measurement: what the API offers and the app does not use (EVAL_REPORT 97)

The backend accepts a measurement the engineer **traced** instead of typed
(`docs/api/OVERRIDES.md` section 4); the tracing screen is the maintainer's design
(`docs/review_2026-10-15/REMOTE_INSPECTION_AND_MEASUREMENT.md` section 7.3 has the needs).
Nothing below is built in the app.

* **The capability.** `GET /v1/capabilities` has `traced_measurement` (setting
  `TRACED_MEASUREMENT`, default true). Offer tracing only when it is true; the typed
  quantity, unit and "where measured" fields (section 10) stay as they are.
* **The correction.** An `asset` correction's `after.measurement`: `unit` (SF, SY, LF),
  `space` (`lonlat` degrees, or `image` pixels with a `scale`: two clicked points and the
  known length in ft or m), `shapes` (areas with optional cutouts, or lines; a wall face is
  lines with `height_ft`), and `image` (`source` required; optional `document_id` of the
  uploaded plan, `captured_on`, and `pixel_size_m` for aerial imagery). Never with
  `quantity`, `quantity_unit` or `quantity_source`. A bad shape is a 422 at
  `["body", "corrections", <i>, "after"]` whose `detail` names what is wrong and where
  (`measurement.shapes[0].ring crosses or touches itself ...`): show it next to the shape.
* **What comes back.** After the rejection, the asset's `takeoff_inputs.measurement` holds the
  stored shape and the computed `quantity`, `area_sf` or `length_ft`, `method`,
  `expected_error_pct` (a string, or null when unknown), `shape_count`, `corner_count`,
  `cutout_count` and `scale_ft_per_px`; the takeoff's `formula` is a sentence for the row
  ("800.00 SF traced by the engineer on ... (captured ...), 1 area of 4 corners; expected
  error up to 7.00 %"). Showing the value, the image's date and pixel size and the expected
  error next to the quantity is section 7.3's need.
* **The flags.** `measure:IMAGE_UNDATED`, `measure:IMAGE_AFTER_SERVICE`,
  `measure:ERROR_UNKNOWN`, `measure:COARSE` have their sentences in
  `web/live/review-reasons.js` and their codes (BASIS-ASSETS-021 to 024) in the generated
  catalogue; the review list shows them like any other reason.
* **A later rejection.** Like a typed quantity, a traced one applies to the revision its
  rejection builds; a later assets rejection that does not send it again recomputes the
  takeoff (OVERRIDES.md section 4, "Not done"). Until the backend keeps it, the app would have
  to send it again with every later assets rejection, or the maintainer decides to store it
  on the component as the unit price is.

## 18. Property pictures: what the API offers and the app does not use (EVAL_REPORT 98, 99)

The backend takes dated views of the study's property in the background
(`docs/api/PROPERTY_CAPTURE.md`). How the Property area changes the engineer's work is in
`docs/review_2026-10-15/PROPERTY_CAPTURE.md` section 7. The screens are the maintainer's design.
Nothing below is built in the app.

* **The capability.** `GET /v1/capabilities` has `property_capture` (setting
  `PROPERTY_CAPTURE`, default true since EVAL_REPORT 194). Show the Property area only when it is true.
* **The pin, at intake.** As soon as the study has an address:
  - `PUT /v1/studies/{id}/property/pin` with `{address}` and `If-Match` (the `ETag` of
    `GET .../property`, `"0"` before the first save);
  - then `POST .../property/captures` (`{}`), which answers 202 and runs in the background.

  A 412 carries the current `ETag`: read again and reapply. 422 `capture-no-address` means
  there is no pin yet. 409 `capture-in-progress` means one is already running: poll instead.
  409 `capture-off` means the setting is off.
* **Confirming the house.** After the capture, `pin.source` is `search` and `pin.confirmed` is
  false. Show `pin.place_label` and the point on `aerial-wide`. The engineer either confirms
  (`PUT` with the same `lat`/`lon` and `confirmed: true`) or moves the point (`PUT` with the new
  `lat`/`lon`, `confirmed: true`). Views with `stale: true` were taken around an earlier pin:
  offer to take them again (`POST .../captures` with `{"force": true}`). Do not offer measuring
  on an unconfirmed pin.
* **Status.** Poll `GET .../property` while `capture.status` is `queued`, `waiting` or
  `running` (every 10 to 30 s is plenty).
  - Show `capture.message` as given. It never names the imagery provider.
  - While `waiting`, show `resume_at` in the engineer's local time: "Property pictures are
    paused until 3:00 pm; they will resume on their own."
  - On `failed`, show the message and a "Take them again" action.
  - `code` is for support, through the error catalogue.
* **The views.** `capture.views[]`, each with `label`, `kind`, its camera, `pixel_size_m` (null
  on tilted views), `imagery_date` / `imagery_on` (read off the viewer's status bar since
  EVAL_REPORT 99; null with `imagery_date_note` saying why), `leaf`, `source` (show it with the
  image) and `stale`. Views taken since EVAL_REPORT 99 have no viewer interface in them, so the
  date must be shown beside the image, not looked for in it. The image is at
  `GET .../property/views/{view_id}/image` (PNG, `ETag`, 304). `aerial-close` is the one to
  measure on, `aerial-wide` gives context, and `side-*` show each face.
* **Measuring from a "needs measurement" row.** A row with a takeoff blocker for an area or a
  length (driveway, walks, patio, fence) links to `aerial-close`. The engineer traces there.
  Convert pixels to lon/lat around the view's `lat`/`lon` with `pixel_size_m`:
  - east metres = `(x - width / 2) * pixel_size_m`;
  - north metres = `(height / 2 - y) * pixel_size_m` (heading 0);
  - longitude = `lon + east / (111320 * cos(lat))`, latitude = `lat + north / 110540`.

  Send PR #178's `measurement` (section 17) with `space: lonlat` and `image.source` (the view's
  `source`). Set `image.pixel_size_m` to the view's value, and `image.captured_on` to the
  view's `imagery_on` when it has one; leave it out when it is null, which flags
  `measure:IMAGE_UNDATED`.
  Asked of the backend, not built: an `image.view_id` on the measurement, so the row links back
  to the exact view.
* **History (EVAL_REPORT 99).** Views with `kind: history` (`label` `history-YYYY-MM-DD`) are
  top-down views on earlier imagery dates, with `aerial-close`'s camera (the same
  georeference: a shape traced on one lines up on another). Order them by `imagery_on`.
  - Mark each with `leaf` (`leaf-off` "trees bare", `leaf-on` "trees in leaf", `unknown`), and a
    31 December date as "year only".
  - Mark the one nearest the study's placed-in-service date (the intake's) "at placed in
    service".
  - Offer two dates side by side, or one over the other with a slider, for before and after.
  - Measuring: `capture.measure_on` is the suggested view's id (the newest leaf-off top-down
    view, else the newest dated one). Open the measuring tool on it by default and let the
    engineer switch to any other top-down view (`pixel_size_m` not null). Send that view's
    `imagery_on` as `captured_on`.
  - `green_share` is supporting evidence; show it only in a detail view, if at all.
* **Notes.** `capture.notes[]` (`part`, `code`, `message`) are parts that did not work while
  the capture succeeded (history, street level, an unread date). Show each `message` as given,
  quietly, under the views; they need no action.
* **Street level.** `kind: street` (`street-front`) with `camera_lat`/`camera_lon` (where the
  camera stood) and `heading_deg` (towards the house): not taken today (`CAPTURE_STREET_VIEW`
  is off; EVAL_REPORT 99 found it refused headless). Design a place for one ground-level
  picture of the front, never offered for measuring.
* **Not built in the API:**
  - prefilling the pin's address from the appraisal's subject address;
  - choosing which history dates to keep from the app (the plan is the worker's).

  Design the area so those can join it.

## 19. Public records of the property: what the API offers and the app does not use (EVAL_REPORT 101)

`GET /v1/studies/{id}/property/public` (docs/api/PUBLIC_GEO.md), behind `PUBLIC_GEO`
(`GET /v1/capabilities` says `public_geo`). Needs, not a design:

1. **The public image beside the property pictures.** `current` is the image to measure on
   where the state serves one (sharper than the captured view on the test property). Show its
   `credit` with it, always, and its `year` and leaf-off. A traced shape converts exactly as on
   a capture view (`pixel_size_m`, north up); send `source_id`, `year` and `pixel_size_m` with
   the measurement.
2. **A date slider.** `history` is one view per year, newest first, each with its year and
   source; leaf-off years marked. Coarse years (NAIP, `pixel_size_m` 0.6 to 1 m) are for seeing
   what existed, not for measuring: say so on them.
3. **The parcel outline** (`parcels[].geometry`) over the image, the one under the pin and the
   owner's adjacent ones in a second style, with the area and the layer's own acres.
4. **The site check at the appraisal gate.** `site_check.flag` true (`BASIS-GEO-012`) is a review
   flag on the appraisal's site area: show `message` beside `site.area_sqft`. `adjacent_match`
   (`BASIS-GEO-013`) is a note: "the site is these parcels". Nothing to show for `no_appraisal`.
5. **A height panel** from `lidar`: peak, eaves, the roof outline's area (say it includes the
   overhangs), the project's year; nothing when `building` is null.
6. **Status.** `gather.status` and `message`; a source that failed appears in `gather.sources`
   only (the engineer does not need it unless nothing came back). `stale` when the pin moved:
   offer to gather again (`POST .../property/public` with `force`).

## 20. Renovations: what the app needs from the API (EVAL_REPORT 102, November 2026)

Numbered 20: open branches use up to 18 and a parallel branch may take 19. The backend offers
these; the app shows none of them yet. No screen is designed here.

* **A Renovations panel on the study** (engineer writes, viewer reads): `GET`/`PUT
  /v1/studies/{id}/renovations` (docs/api/RENOVATIONS.md), one document with `If-Match` like the
  intake. Per project: key, after or before service, scope, addition (and "it replaced
  components" for an addition), contract, work-start and placed-in-service dates, invoice total,
  the invoices (uploads of kind `other`, with amounts), the CPA's capitalized amount and who
  confirmed it, QIP auto/off, the dated aerial views. For the study: the bonus the CPA says was
  claimed on the acquisition. 409 `renovations-locked` once the revision is exported (offer the
  reopen); 422 `BASIS-STUDY-040` names the member (a file not the study's, dates the intake
  contradicts).
* **Tagging photographs after a project**: a multi-select on the photographs adding their ids to
  a project's `after_photos`. After a change the result says `renovations_changed`: the app offers
  the reprice (`POST .../assets/reprice`), which moves the rows. A room mixing tags shows the
  review reason `renovation:ROOM_MIXED` on its room-level rows: suggest moving the project's
  photographs to a room of their own.
* **A component's age at the assets review**: an `asset` correction's `effective_age` or
  `year_installed`, `economic_life`, `age_source` and `age_source_detail` with a reason
  (docs/api/OVERRIDES.md section 7); `{"effective_age": null}` clears. Show the row's rate and the
  rate it replaced from `GET .../result` `component_ages`.
* **Marking a line removed by a project** at the assets review: `removed_by_project` (a picker of
  the after-service projects), `disposition_date`, optional `removed_share`, with a reason (what
  shows the removal). The result's `renovations.dispositions` gives each line's basis,
  depreciation allowed or allowable, adjusted basis and whether the partial disposition election
  is needed; show them with the note that the election is the preparer's, on the timely original
  return for that year.
* **The renovation schedule**: `renovations.projects[].rows` (estimate and allocated, class,
  QIP), `by_class`, the bonus default with its source, and the warnings in
  `renovations.checks`. The blockers are the result's `blockers` (docs/api/RENOVATIONS.md
  section 4), each with its fix.
* **Not offered by the API yet**: an appraisal's room update status as a suggested age, a
  photograph's EXIF date as a suggested tag (RENOVATIONS.md section 7).

## 21. No formula for an outside measurement: what the API offers and the app does not use (EVAL_REPORT 169)

* **The rows that wait.** With `MEASURE_FORMULA_FALLBACK` false (the default) a roof, siding,
  gutter or landscaping row that no lidar draft and no engineer sized is unpriced with
  `input:roof_area`, `input:siding_area`, `input:gutter_length` or `input:landscaping_area`, and
  the result's `blockers` name each with its fix (docs/api/STUDY_RESULT.md). The assets review
  offers Measure on these rows already (`property-model.js` `needsMeasurement` `offer`: an
  outside row with an area or a length), but does not mark them as needing it: add the four codes
  to `MEASURE_REASONS` so the row reads as waiting for a measurement, not as an ordinary flag.
* **Where the quantity came from.** Each of these rows carries `takeoff.inputs.measure_source`
  (`lidar_draft`, `engineer`, `waiting`, `with_row`) and `measure_source_text` (for example
  "no measurement: entered by the engineer (roofer's report)"). Show the text beside the
  quantity on the asset screen; nothing reads it yet.
* **The second row of a label.** Only the first row of the label waits (one blocker per
  quantity); the others are measured with it (`measured_with_asset`, $0). Entering the value on
  either row prices the property's quantity once.

## 22. Drafts from the aerial 3D surface where there is no lidar (EVAL_REPORT 176)

Behind `CAPTURE_EARTH_SURFACE` and `MEASURE_DRAFTS_EARTH`, both off. Nothing here needs a new
screen; each item is a value the existing screens do not read yet.

* **A third `measure_source`.** A roof, siding or gutter row drafted from the aerial 3D surface
  carries `measure_source` `earth_draft` and `measure_source_text` "drafted by Basis from the
  aerial 3D surface, not verified" ("verified by the engineer" once verified). It is a draft
  like the lidar's: `draft`, `measurement` (dashed in the measure tool, `drawn_by`
  `model:earth-surface@v1`, `image.pixel_size_m` 0.6) and `measure:DRAFT_UNVERIFIED`. The
  assets screen treats any `draft` the same way already; check the wording reads right with
  "aerial 3D surface" in place of "lidar", and that `capture_id` (not `gather_id`) is what
  names the source.
* **Its expected error is larger** (`draft_expected_error_pct`: siding 18.1, roof 17.4,
  gutter 11.3 %, against the lidar's 6.4, 10.4 and 6.2; section 176.10): the verify prompt
  could say so plainly ("from the aerial surface; check it").
* **When its imagery was taken** (`source_dates` on the row, EVAL_REPORT 178): the Google Earth
  imagery date the capture's views show, and the footprint's where dated, as on a lidar row.
* **`GET /v1/ops/measure-sources`** counts these rows apart (`from_earth_draft`, beside
  `from_lidar_draft`); no page reads either count yet.
* **A capture note with part `surface`** (`BASIS-AERIAL-001`): the heights could not be read.
  The Property page already shows it with the other parts' notes (its `message`); nothing to
  add unless the page groups notes by part.

## 23. Which side each outside photo shows (EVAL_REPORT 180)

With `GEO_PHOTO_WALLS` on (default off), `GET .../property/public` says which side of the lidar
shell faces the street and which outside photo groups show each side
(docs/api/PUBLIC_GEO.md, "Which side each outside photo shows"). Nothing reads it yet. What
an engineer's screen needs from it:

* **On a wall photo, its side's measurements.** Where the engineer measures a wall on an
  outside photo (the measure tool's facade mode), the photo's group's `room_id` is in one
  side's `photo_groups[]`: offer that side's `wall_height_m` as the ruler (today the engineer
  types it or the tool uses the building's one `eave_main_m`) and its `width_m` as the check
  of the measured length ("the lidar says this side is 12.0 m; your wall measures 11.7 m"). A
  wall that is not the whole side (a wing, a wall behind a porch) disagrees by a third or more
  (section 180.5); the screen should say so rather than flag it as wrong.
* **The side named in words.** `sides[].view` (`front`, `left`, `right`, `rear`) beside the
  compass side, so the property page reads "Left side (east), 12.0 m wide, 5.6 m to the
  eave", and `shell.street` with its date (`taken`) and what it stood on ("from the street
  picture of 2023-05-02").
* **The groups that tie to nothing.** `photo_groups_untied[]` with the reason: a corner view
  (two side words), a detail view, or no street side known (`shell.street.code`
  `BASIS-GEO-034` / `-035`). One place to rename a group so it ties ("Front Left Corner" to
  "Property Front") would close it; the rename already exists at the rooms gate.
* **Wrong side, engineer's word.** The tie is drafted from names and the street picture's
  position. If the engineer says a group shows another side, the screen needs a way to say so;
  the API has no override for it yet (backend work, section 180.9).

## 42. A wall photo sized by its side (EVAL_REPORT 186, December 2026)

The measure screen's facade tool (behind `GEO_FACADE`, off) can now size a wall photo by the
side of the building the photo's group is tied to. Nothing on screen uses it yet.

* **The ruler to offer.** `GET .../property/public` gives each lidar side a `ruler`:
  `{side, width_ft, height_ft, from, gather_id, captured}`. When the engineer opens a photo of
  a group tied to a side (the entry above, EVAL_REPORT 180), prefill `measurement.facade.side` with that ruler and
  `tied_by` from the tie (`street side` or `compass word`). The API checks the numbers against
  the gather and the tie against the photo's group, so send the ruler as given. `tied_by:
  engineer` is the engineer's own word that the photo shows that side; the API does not check
  the tie then. This is the override the entry above asked for, for this tool only.
* **The answer to show.** The stored `facade.side` says what the photo gave:
  `photo_length_ft`, the side's `width_ft`, `gap_pct`, and `whole_side` (true when the two
  agree within `tolerance_pct`, 10 %, and the wall was then sized by both). Say it in words: "the
  photo shows 39.5 ft of the east side's 98.4 ft: part of that side". A row with
  `measure:SIDE_DISAGREES` needs that sentence next to the flag; it is not an error.
* **A refusal to explain.** A level photo with no lens in its file and parallel walls cannot be
  sized by a height alone (`BASIS-GEO-024`; the message says to give the lens or the wall's
  length and height). Offer the lens field there, not a retry.
* **More walls of the same building.** `measurement.facade.other_walls[]` (up to 11) takes
  the other tied photos, each with its own `image.document_id` and `side`; the row then counts
  every measured wall and the rest from the lidar. One screen to add the next photo of the
  building would use it.
* **Counts per side.** Openings placed on a wall are counted in the measurement's formula only
  (`n windows, n doors`). They do not change the group's window and door rows: a group's rows
  count every photo of the group and one wall photo shows part of it. Carrying them into rows
  needs a decision first (section 186.7).

## 43. A wall photo without its lens (EVAL_REPORT 187, December 2026)

Behind `GEO_FACADE_NO_LENS` (off; `GET /v1/capabilities facade_no_lens`). Nothing on screen uses it.

* **Where to offer it.** On the `BASIS-GEO-024` refusal (a level photo with no lens in its
  file), offer "size it without the lens" next to the lens field: resend the same body with
  `facade.no_lens: "v1"` and no `lens`. Show it only while `facade_no_lens` is true.
* **The answer to show.** `facade_measured.no_lens.sized` is `four corners` (both dimensions
  known: exact, no camera needed) or `near square-on` with `bound_pct`: say "sized as if
  square-on; for any lens up to 50 mm this is within 0.5 %" and show `sized_by` (which
  dimension, from where and when). The bound is already in the expected error.
* **A refusal to explain.** `BASIS-GEO-039`: the photo is turned too far from square-on to size
  without its lens. Offer the lens field, a second known dimension (both typed, or a side the
  photo shows whole), or a straighter photo; not a retry.
* **The height that sizes it.** A near square-on size is only as good as the one dimension
  given. On the client study the lidar's one eave was the porch's for a two-storey front
  (section 187.7): a typed eave height for the main wall would fix it. A field to type the
  wall's height beside the side's would use the API as it is.

## 44. Windows and doors counted by side (EVAL_REPORT 191, December 2026)

Behind `COUNTED_SIDES` (off; with `COUNTED_ITEMS=once`). Nothing on screen uses it.

* **The count's working.** On the row that carries a window, exterior door or garage door,
  `takeoff.inputs.counted_once.by_side` lists each side with its count and its photos (file,
  group, that photo's own count). Show it as the side's photos in a row with the largest one
  marked ("front 8: the larger of photos 04 (5) and 05 (8)"), so the engineer can see which
  photo a side's count came from and open it.
* **Sides with no photo.** `by_side.missing` and the flag `measure:SIDE_NOT_PHOTOGRAPHED`: say
  which sides are not in the count and offer the count field on the row ("the rear has no
  photo: type the property's windows, or add a photo of the rear").
* **Photos tied to no side.** `by_side.untied` and `site:COUNT_UNTIED_VIEWS` name the groups
  (a meter, the parking lot) whose windows were not added. Show their photos beside the sides
  with "not added: are these windows on a side counted?". On the client study the parking-lot
  photo shows the left side's windows best, and the left side is counted low (191.5): the
  natural fix is to let the engineer tie a group to a side (rename the group, or a "this
  photo shows the left side" choice). The rule reads the group's current name, so a rename
  at the rooms review should tie it; that path was not tested in 191.
* **Dates.** Each photo's `taken` is null (the client's files carry no date) and `uploaded` is
  the upload day: show "uploaded <day>, no date in the file".
* **Photos tied by image match** (`COUNTED_SIDES_TIE=image_match`, off; EVAL_REPORT 192). A
  photo of a group named for no side can be tied to a side by matching it against the named
  photos: in `by_side.sides[].photos[]` it carries `tied_by: image_match`, `score` (inliers)
  and `matched` / `matched_file`; `by_side.ties` lists every photo asked about with its
  `outcome` (`tied`, `two_sides`, `refused`). The row is flagged `site:COUNT_VIEW_TIED:<group>
  -> <side>`. Show the photo beside the one it matched ("Parking Lot matched Property Left
  Side at 18 points") with "not this side" (the engineer's count on the row
  answers it today; a per-photo "not this side" choice is not built).

## 45. Room order and titles (EVAL_REPORT 198, December 2026)

Rooms and Components now list rooms in the engineer's photo order and title them with the
floor in front (`web/room-order.js`: `BasisRoomOrder.sort`, `.title`, `.floorLabel`).

* **Still the bare name:** the assets and results pages, the photo viewer's breadcrumb and
  the report and schedule name a room without its floor, so "Bed 2" in the basement and
  "Bed 2" on the second floor read the same there. Use `BasisRoomOrder.title(room)` where a
  room is named on screen; the report's wording is a report decision, not a page one.
* **The API still lists rooms A to Z** (`GET /v1/studies/{id}/rooms`); a page that lists
  rooms sorts them with `BasisRoomOrder.sort(rooms)`.
* **Design is open:** the floor is plain text in the title ("Basement · Bed 2"). A heading
  per floor, or a chip, is a design choice left for Bryan.

## 46. The wrong property (EVAL_REPORT 205, December 2026)

**Built:** "Change the address" on the confirmed house's card (`live/property.js`), under
"Move the pin": what it does, the rows measured at the old address by name, the address box,
and "Change the address and take new pictures". The same address typed another way writes
nothing.

**Open, for the design:**

* The address-to-building check's answer is not on the card. On the run of 205.1 it had
  refused the point ("the nearest building is 3 m from the point") and the card read only
  "Placed by the address search". `GET .../property` returns it (`pin.placement_check`).
* The first set of pictures is confirmed with one press. A side-by-side of the aerial and one
  of the uploaded exterior photographs at that moment would have caught the wrong building.
* After the address changes, the Assets page does not mark the rows measured at the old
  address; only the Property card named them, before the change. The API does not flag them
  either (EVAL_REPORT 205.6).
* On the unconfirmed card, saving the address as it stands still drops the search's point and
  takes no new pictures (as on main; "Take the pictures" brings it back).

## 47. A taller block the wall height does not see (EVAL_REPORT 206, December 2026)

Nothing for the pages to do while `GEO_SHELL_UPPER_ROOF` is off (the default).

* **With `flag`**, a siding row whose lidar roof starts a storey above the wall height the row
  uses carries the review reason `measure:DRAFT_UPPER_ROOF` and `inputs.upper_roof`, a
  sentence ("about 28 % of the roof starts about 19.9 ft above the ground, a storey or more
  above the 10.0 ft wall height read at the roof's outer edge ..."). The pages have no
  sentence of their own for the reason and show its code in words
  (`web/live/review-reasons.js`).
* **What would make the engineer's look quick:** the Measure window's Wall height box beside
  a photo of the house, with the two heights named (the one read at the outer edge, and where
  the higher roof starts: `lidar.shell.upper_roof.height_m`, stored with the gather and not
  returned by `GET .../property/public` yet).
* **Not offered by the API:** two wall heights on one siding row (a taller block and its
  wings measured apart). Today the engineer enters one wall height or traces the walls on a
  photo. Whether a row should hold two is a design and a pricing question, not built.

## 48. A wall height under the appraisal's storeys (EVAL_REPORT 207, December 2026)

Nothing for the pages to do while `MEASURE_DRAFTS_STORIES_CHECK` is off (the default).

* **With `flag`**, a siding row drafted on a wall height that reads as fewer storeys than the
  appraisal prints carries the review reason `measure:DRAFT_UNDER_STORIES` and
  `inputs.stories_check`, a sentence ("the appraisal gives 2 storeys, and the wall height read
  is 10.0 ft, which reads as 1 storey ..."). Every other drafted siding row carries the
  agreeing sentence, or that the appraisal gives no storeys. The pages have no sentence of
  their own for the reason and show its code in words (`web/live/review-reasons.js`).
* **The same look as section 47:** the Measure window's Wall height box beside a photo of the
  house. Where both reasons are on a row (four of the five county houses of section 207), one
  line saying so would do for both.
* **Not offered by the API:** a wall height suggested from the appraisal's storeys. That would
  be a formula in place of a measurement (EVAL_REPORT 169); the row waits for the engineer's
  height.

## 49. A roof found on the lidar's second read (EVAL_REPORT 209, December 2026)

Nothing for the pages to do while `GEO_SHELL_ROUGH_ROOFS` is off (the default).

* **With `retry`**, a roof, siding or gutter row drafted from a roof the lidar found only on
  its second read carries `inputs.rough_roof`, a sentence ("the lidar's usual read found no
  building at the pin ... check the outline on the picture"). No review reason of its own.
  The pages do not show it: the Measure window shows the row as any unverified draft.
* **What it wants:** the sentence beside the outline on the aerial picture, where the
  engineer can compare the two. Two of the five stored houses read this way have an outline
  larger than the house.
* **Not offered by the API:** `GET .../property/public` does not return `rough_roof`; the
  stored gather has it (`lidar.shell.rough_roof`).

## Testing

`web/tests/firm-pages.test.cjs` renders the firm pages (Home, Library, Activity, Team,
Settings), the join page and the sign dialog in a VM, on the sample API through the real API
client, for each role and against the sample with its PROPOSED section removed (today's API).
Those tests do not run a browser: what a render does to the DOM (typed values kept, focus,
layout) is checked by the Playwright captures. The other live screens are covered by their
helper modules' tests only; a browser harness against the local stack (`web/README.md`
"Live mode, locally") is still the gap for them.
