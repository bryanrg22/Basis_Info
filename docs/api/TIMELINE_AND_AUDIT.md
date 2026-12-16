# Timeline, audit trail, provenance, and the activity views

Three questions about any study, answered from the database without reading a worker log,
and two about people (sections "Your activity" and "Firm activity"):

1. **What happened, when, and how long did each step take?** `GET /v1/studies/{id}/timeline`
   (every recorded event, in order) and `GET /v1/studies/{id}/timeline/steps` (per activity:
   attempts and duration; per stage visit: duration and review wait). The same document is in
   the export as `summary.timeline`.
2. **What did the engineer do?** `GET /v1/studies/{id}/audit`: every decision, correction,
   manual object edit, intake and report-answers change, upload, start, retry, cancel,
   archive, unarchive and signature, in order, with before and after, paginated.
3. **Who produced this row?** Every row the output routes return (`/fields`, `/rooms` with
   its photos and inventory, `/assets`) and every row of the export carries `provenance`:
   `model`, `engineer_added` or `engineer_modified`, with the correction, the step, the time,
   the reviewer, and the values before and after.

All three are viewer routes. Failures carry their error code (`BASIS-<area>-<nnn>`,
[docs/ERROR_CODES.md](../ERROR_CODES.md)).

4. **What did I do?** `GET /v1/me/activity`: the caller's own timeline events across every
   study they can see, newest first, windowed and paginated.
5. **What happened to the firm?** `GET /v1/orgs/{org_id}/activity` (owner): invitations,
   members, roles and the report profile, from the append-only `org_events`.

## The timeline

One append-only table, `study_events` (migration `0013_study_events`): a row per occurrence,
written in the same transaction as the change it records where there is one (a decision, a
stage move, a correction applied to a row), so a rollback removes both. `seq` is the
insertion order. Rows can never be updated or deleted (the `forbid_mutation()` trigger that
protects `reviews` and `corrections`).

```
GET /v1/studies/{id}/timeline?limit=200&cursor=<next_cursor>&event_type=activity.failed&event_type=stage.failed
```

```json
{
  "study_id": "5f0c6a52-...",
  "items": [
    {"seq": 41, "at": "2026-10-29T18:02:11.482Z", "event_type": "stage.entered", "actor_type": "system",
     "actor_id": null, "stage": "extracting", "revision": 1, "before": {"stage": "uploading", "revision": 1},
     "after": {"stage": "extracting", "revision": 1}, "workflow_id": null, "run_id": null,
     "activity": null, "activity_id": null, "attempt": null, "started_at": null, "duration_ms": null,
     "entity_type": null, "entity_id": null, "code": null, "request_id": "0193a1b2-...", "detail": null},
    {"seq": 57, "at": "2026-10-29T18:05:40.010Z", "event_type": "activity.failed", "actor_type": "system",
     "workflow_id": "study-5f0c6a52-...", "run_id": "0193...", "activity": "ingest_appraisal",
     "activity_id": "ingest_appraisal:r1", "attempt": 1, "started_at": "2026-10-29T18:02:12.001Z",
     "duration_ms": 207998, "code": "BASIS-WF-001",
     "detail": {"error": "TimeoutError: activity Heartbeat timeout [BASIS-WF-001]"}, "...": null}
  ],
  "next_cursor": "57"
}
```

| Member | Meaning |
|---|---|
| `event_type` | A dotted name from the vocabulary below: repeatable, each value 1 to 100 characters without a NUL (else 422), the same rule on the activity routes. |
| `actor_type`, `actor_id` | Who caused it: `engineer` (`actor_id` is the user), `model` (a model call's output), `system` (the workflow, a rule, bookkeeping), `operator` (Basis support opened an uploaded file; `actor_id` the operator, migration `0030`). |
| `stage`, `revision` | The study's at the time. |
| `workflow_id`, `run_id`, `activity`, `activity_id`, `attempt` | The Temporal execution and the activity attempt, on activity events. |
| `started_at`, `duration_ms` | An attempt's start (the worker's clock) and its duration (measured on the worker, so it never depends on two clocks). |
| `entity_type`, `entity_id`, `before`, `after` | The row an event is about and what changed. |
| `code` | The error code of a failure or refusal. |
| `request_id` | The `X-Request-Id` of the API request that caused it: on the API's own events, and since migration `0044` / patch `request-origin-v1` (EVAL_REPORT 166) on the events the workflow writes too: each activity attempt, `run.started`/`run.ended` and the corrections an activity applies carry the request that started the run, the decision that moved it on, the retry or the cancellation. Null on a row written before, and on a run no request started (`detail.origin` `system`). A client may send its own `X-Request-Id` (docs/api/STUDY_TRACE.md section 9). |
| `detail` | The rest: counts, reasons, the correction ids an applied correction came from, an export's URI. |

Each row also has its study's firm in the table (`study_events.org_id`, migration `0044`: set by
the database from the study on every insert, the rows before it backfilled, a row naming
another firm refused). The timeline does not return it (every row of a study's timeline is the
study's firm); the developer trace does (docs/api/STUDY_TRACE.md).

### Event vocabulary

| `event_type` | Actor | When | Carries |
|---|---|---|---|
| `study.created`, `study.intake_set`, `study.archived`, `study.unarchived` | engineer | the study routes | `intake_set`: `before`/`after` the intake documents, `detail` `{version_before, version_after, if_match}` (the intake's version, docs/api/STUDY_RESULT.md); `archived` and `unarchived` once per change, decided under the row lock (a repeat or a concurrent request records nothing); `unarchived`: `after.status` the status it came back to (docs/api/STUDY_LIBRARY.md) |
| `study.renovations_set` | engineer | `PUT .../renovations` (docs/api/RENOVATIONS.md) | `before`/`after` the renovations documents, `detail` `{version_before, version_after, if_match}`. Not in the audit listing yet (no `renovations` kind) |
| `document.uploaded` | engineer | an upload confirmed | `entity_id` the document; `detail` kind, filename, bytes, sha256. Once per document: of two confirmations at once only the one that set `uploaded_at` records it (EVAL_REPORT 62) |
| `study.started` | engineer | `POST .../start` moved the study to `extracting` | `detail.workflow_id` |
| `run.started`, `run.ended` | system | the Temporal execution | `detail.outcome` on the end; since patch `request-origin-v1`: `detail.origin` (`api` or `system`, what started the run or, on the end, the latest request it acted on) and for `api` `detail.requested_by` (the user), with the request in `request_id` |
| `stage.entered` | engineer or system | the study row moved (a decision moves it first; the workflow's `transition` converges) | `before`/`after` stage and revision |
| `gate.opened` | system | the workflow opened a review gate (the study is `waiting_review` there) | |
| `activity.completed`, `activity.failed`, `activity.cancelled` | system | one attempt of an activity ended | `attempt`, `started_at`, `duration_ms`; `code` and `detail.error` on a failure; since patch `request-origin-v1` `detail.origin` and `detail.requested_by` as on `run.started`, the request in `request_id` |
| `review.decided` | engineer | a decision was recorded | `entity_id` the review; `detail` decision, comment, corrections, the stage it moved to |
| `correction.recorded` | engineer | each correction the decision carried | `entity_type`/`entity_id` the row of the decided revision; `before`/`after`; `detail.correction_id` |
| `entity.corrected`, `entity.added`, `entity.moved`, `entity.merged` | engineer | `apply_corrections`, `extract_fields` or `process_assets` applied a correction | `entity_id` the **new** row (the merged room's old id for `merged`); `before`/`after`; `detail.carried_from`, `detail.correction_ids`, `detail.reasons`; an asset correction that stands from an earlier revision (EVAL_REPORT 114) names the engineer who made it in `actor_id` and that revision in `detail.standing_from_revision` (EVAL_REPORT 166: before, such an event had no `actor_id`). An added appraisal field (`extraction_field_add`) is an `entity.added` with `entity_type` `extraction_field`, `entity_id` the new field row, `before` null, `after` the correction's `after` (key, value, page, evidence), `detail.key`, `detail.extraction_id` (the extraction it was added to) |
| `entity.removed` (`component`) | engineer | `apply_corrections` left a component row out of the next revision (a `component_remove` correction) | `entity_id` the **removed** row of the decided revision (it has no successor); `before` its `label`, `material`, `attachment`, `count`, `room_id`, `document_id`; `after` null; `detail.kind` (`room_inventory`, `room_manual`, `per_photo`), `detail.correction_ids`, `detail.reasons`, `detail.from_revision`. Not a photo object: see below |
| `entity.added`, `entity.deleted` (`photo_object`) | engineer | a manual instance added or soft-deleted on a photo | `after`/`before` the instance |
| `object.excluded`, `object.restored` (`photo_object`) | engineer | an instance (the model's or an engineer's) marked Not counted, or counted again (`PATCH .../objects/{id}`, docs/api/OVERRIDES.md, EVAL_REPORT 90); a repeat of the current state records nothing | `entity_id` the object; `before`/`after` `{counted, exclusion: {by, at, reason} \| null}` (a new reason on an excluded object keeps the old one in `before`); `detail` `document_id`, `label`, `source`, `reason` |
| `revision.carried` | system | `apply_corrections` finished copying a revision | `detail.applied`, `detail.from_revision` |
| `corrections.refused` | system | `apply_corrections` refused a rejection's corrections; the revision started without them | `code`, `detail.reason` |
| `inventory.rebuilt` | model | `reconcile_rooms` replaced a room's inventory rows | `entity_id` the room; `detail.deleted` (row ids), `written`, `step`, `model` |
| `room.voted` | model | `reconcile_rooms`' vote changed a file-name room's `room_type` or `floor` (the name is never changed; a room an engineer corrected is never voted) | `entity_id` the room; `before`/`after` `{room_type, floor}`; `detail.sources` (`file_name`, `model` or `none` per field), `photos`, `answers` |
| `stage.failed`, `stage.failure_cleared` | system | `record_failure` | `code`, `detail.reason`, `detail.marked` |
| `study.stalled`, `review.reminded` | system | the review deadline and reminders | `detail.waiting_days` |
| `study.retry_requested`, `study.cancel_requested` | engineer | `POST .../retry`, `POST .../cancel` | |
| `study.restarted` | engineer | `POST .../restart` reset a study whose execution had closed without completing (cancelled, terminated, timed out, failed before v0.9) to `extracting` on a new revision for a new execution (docs/api/GATE_DRAFTS_AND_RESUME.md); a `stage.entered` row goes with it | `before` `{stage, revision, status}` it left, `after` `{stage, revision}`, `detail.workflow_id` |
| `study.reopened`, `revision.restored` | engineer | `POST .../reopen`, `POST .../revisions/{n}/restore` moved a completed study to a review gate on a new revision for a resumed execution (docs/api/REVISIONS.md) | `before`/`after` the stage and revision left and entered; `detail.from_revision` (the revision copied), `reason`, `recomputed`, `reviews`, `carried`, `workflow_id`; a `stage.entered` row goes with it |
| `revision.carried` (resumed) | system | `carry_revision` copied the source revision into the new one | `detail.from_revision`, `to_revision`, `through` (the gate), `reason`, the row counts |
| `export.written` | system | the export | `detail.uri`, `sha256`, `assets_csv` |
| `study.purged` | system | the retention purge deleted the study's uploaded files from storage (docs/api/RETENTION_AND_ALERTS.md); the export, the signed report and every row stay | `detail`: `retention_days`, `rule_from`, `eligible_since`, `documents`, `pages`, `objects_deleted`, `objects_kept`, `missing` |
| `client.error` | engineer | the web app reported an error this user hit in the browser while on the study (`POST /v1/client-errors`, docs/api/CLIENT_ERRORS.md); written only when the reporter can see the study | `entity_type` `client_error`, `entity_id` the `client_errors` record (the whole event), `code` the failed request's catalogue code, `request_id` the report's own, `stage`/`revision` the study row's; `detail`: `kind`, `level`, `error_type`, `message` (500 chars), `route`, `screen`, `client_revision`, `client_stage`, `http` {method, route, status, code, request_id}, `build_sha`, `event_id`. Not an engineer action: the audit does not list it; `GET /v1/me/activity` does |
| `convention.promoted` | engineer | `promote_conventions` promoted an approved asset's ruling to the firm's conventions | `actor_id` the approving reviewer; `entity_id` the asset; `detail` key, bucket, `agrees_with_rules`, `rule_key`, outcome (`created`, `confirmed`, `replaced`), approvals, method, cited |
| `convention.replaced` | engineer | the approved answer differed from the firm's convention for the key, which it replaced | `code` `BASIS-ASSETS-013`; `before` the replaced convention, `after` the new one; `detail.key` |
| `operator.document_accessed` | operator | Basis support opened one of the study's uploaded files (`GET /v1/ops/studies/{id}/documents/{id}/content`, docs/api/OPS_DOCUMENTS.md); recorded before the bytes are read | `entity_type` `document`, `entity_id` the document, `actor_id` the operator's user; `detail`: `reason`, `client_error_id`, `filename`, `kind`, `sha256`, `bytes`. Not an engineer action: the audit does not list it |
| `operator.trace_accessed` | operator | Basis support opened the study's whole trace (`GET /v1/ops/studies/{id}/trace`, docs/api/STUDY_TRACE.md), which shows its prompts, answers and file references; recorded before anything is read | `entity_type` `study`, `entity_id` the study, `actor_id` the operator's user; `detail`: `reason`, `verify`, `payloads`, `format`, `limit`, `cursor`. Not an engineer action: the audit does not list it |
| `measurement.drafted` | engineer | `POST .../property/site-drafts` answered (docs/api/MEASURE_DRAFTS.md): Basis drafted a site item's outline from the engineer's box, or refused | `entity_type` `asset`, `entity_id` the asset; `code` the refusal's `BASIS-SITE-<nnn>`; `detail` status, family, view, `drawn_by`, quantity, unit, cost |
| `property.pin_set` | engineer | `PUT .../property/pin` wrote the property's pin (docs/api/PROPERTY_CAPTURE.md) | `entity_type` `property_pin`; `before`/`after` address, point, source, confirmed, version; `detail` the versions |
| `property.street_view_saved`, `property.street_view_removed` | engineer | `POST`/`DELETE .../property/street-views` saved or removed a street-level view (docs/api/PROPERTY_CAPTURE.md section 8) | `entity_type` `saved_street_view`, `entity_id` the view; `after` (saved) or `before` (removed): `pano_id`, `heading_deg`, `pitch_deg`, `zoom`, `note`, `label` (the component a view was saved for, or null) |
| `property.pin_placed` | system | The capture's address search put the found point on a pin that had none (unconfirmed) | `before`/`after` the point and version; `detail.capture_id`, `detail.label` |
| `capture.requested` | engineer | `POST .../property/captures` queued a capture | `entity_id` the capture; `detail.pin_version` |
| `capture.started`, `capture.completed` | system | The capture worker began (`detail.first`: not a resume) or finished it | `entity_id` the capture; `code` `BASIS-CAPTURE-012` on completion, `detail.views` |
| `capture.paused` | system | A block signal, an open breaker or a spent cap paused the capture; it resumes on its own | `code` the `BASIS-CAPTURE-<nnn>`; `detail`: `reason` (the engineer's sentence), `resume_at`, `signal`, `http_status`, `evidence` (the prefix of the screenshot, HTML and page record) |
| `capture.failed` | system | The capture failed (blank view, no place, timeout, crash, gave up, could not start) | `code`; `detail` as for `capture.paused`, without `resume_at` |
| `capture.part_failed` | system | A part did not work while the capture went on: history, street level, an unread date (EVAL_REPORT 99) | `code` 018 to 021; `detail`: `reason` (the engineer's sentence), `part`, `signal`, `evidence` where a page was involved |
| `geo.requested` | engineer, or system | A gather of the public records was queued (`POST .../property/public`, or beside a capture) | `entity_id` the gather; `detail.pin_version` (docs/api/PUBLIC_GEO.md) |
| `geo.started`, `geo.completed` | system | The geo worker began or finished the gather | `entity_id` the gather; `code` `BASIS-GEO-014` on completion, `detail.views`, `detail.failed`, and since EVAL_REPORT 161 `detail.lidar`: which lidar the gather used or why none (below) |
| `geo.source_failed` | system | One public source failed; the others went on. Also, with `detail.status` `throttled` (EVAL_REPORT 163): the lidar tile server refused a further connection (HTTP 429 or 503) and the tiles were read over fewer; that read did not fail and its outcome in the gather's `sources` is `ok` | `code` the `BASIS-GEO-<nnn>`; `detail`: `source`, `kind`, `status` (`failed` or `throttled`), `detail`, `seconds` |
| `geo.site_area_checked` | system | The parcel was checked against the appraisal's site area | `code` `BASIS-GEO-012` (flag) or `-013` (adjacent parcels match), none when they agree; `detail` the check |
| `geo.failed` | system | The gather failed (the step after its retries, or the workflow did not start) | `code`; `detail.reason` |

**The lidar on `geo.completed`** (`detail.lidar`, EVAL_REPORT 161; `basis.geo.trace`): always
the same eight members, so a reader of the timeline can tell a house measured from the lidar
from one that was not, and why.

| Member | Meaning |
|---|---|
| `outcome` | `used` (a lidar record was stored), `none` (every source asked has no lidar at the point), `failed` (a source could not be read and none after it gave lidar; a `geo.source_failed` event says the same) or `off` (the gather did not ask: `GEO_LIDAR` off). A source that failed followed by one with none is `failed`: the address was not shown to have no lidar |
| `source` | the lidar source's id as the gather's `sources` list it: `us-3dep-lidar` (the federal index), or `us-noaa-digital-coast-lidar` or `us-usgs-3dep-lidar-tiles` (the second and third sources, read where the ones before had none; `GEO_LIDAR_FALLBACK`). With `none`, the last source asked; with `failed`, the source that failed; null with `off` |
| `project`, `year` | the survey and the year it was flown, with `used` (`year` null where the survey does not say) |
| `code` | with `none` `BASIS-GEO-010`, with `failed` the failure's `BASIS-GEO-<nnn>`; with `used` the summary's own code (no building near the pin, a building at the edge of the area read) or null |
| `shell` | with `used`: `drafted` (a building shell with no part refused), `refused` (a part was refused), `unread` (its points could not be read) or `off` (`GEO_SHELL` off); null otherwise |
| `shell_code` | the first part the shell refused (`refused`) or why it could not be read (`unread`); null otherwise |
| `footprint_on_record` | whether the building footprint on record was found at the pin (`GEO_STRUCTURE`); null when the gather did not ask or stored no lidar |
| `settings` | **only when the gather stored no lidar record** (`none`, `failed`, `off`): the eighteen lidar settings in force, by setting name (`GEO_LIDAR`, `GEO_LIDAR_FALLBACK`, `GEO_SHELL` and the rest, docs/api/PUBLIC_GEO.md). A gather that stored a record keeps them on the record (`geo_gathers.lidar.settings`), not here |

An event written before section 161 has no `detail.lidar`; the gather's own row still says
what it found (`GET .../property/public`).

Not recorded per row, on purpose: the model's `photo_objects` (SAM 3 candidates, tens per
photo) and the rows a model call wrote (components, fields): the activity event carries the
step, and the rows carry `created_at` and their lineage. Nor an engineer's gate drafts
(`review_drafts`, docs/api/GATE_DRAFTS_AND_RESUME.md): a draft changes nothing about the study
and is saved on every edit; its corrections enter the trail as `correction.recorded` when the
decision is submitted, and `review.decided` carries `detail.draft_discarded`. Studies that ran before the table
existed have no events; their outputs still get `provenance` and an audit listing, which read
the tables.

### Steps and stages

```
GET /v1/studies/{id}/timeline/steps
```

```json
{
  "study_id": "5f0c6a52-...",
  "steps": [
    {"activity": "ingest_appraisal", "activity_id": "ingest_appraisal:r1",
     "started_at": "...", "ended_at": "...", "duration_ms": 215400,
     "attempts": [{"attempt": 1, "started_at": "...", "ended_at": "...", "duration_ms": 207998,
                   "outcome": "failed", "code": "BASIS-WF-001", "error": "..."},
                  {"attempt": 2, "started_at": "...", "ended_at": "...", "duration_ms": 7402,
                   "outcome": "completed", "code": null, "error": null}],
     "outcome": "completed", "code": null}
  ],
  "stages": [
    {"stage": "extracting", "revision": 1, "entered_at": "...", "entered_by": "engineer",
     "left_at": "...", "duration_ms": 221000, "gate_opened_at": null, "decided_at": null,
     "decision": null, "review_wait_ms": null},
    {"stage": "appraisal_review", "revision": 1, "entered_at": "...", "entered_by": "system",
     "left_at": "...", "duration_ms": 3600000, "gate_opened_at": "...", "decided_at": "...",
     "decision": "approve", "review_wait_ms": 3599000}
  ]
}
```

A **step** is one activity id: every attempt that ended, the first start, the last end, the
attempts' durations summed, and the last attempt's outcome and code (an OpenTelemetry span:
a start, an end, a status set only on failure, an `error.type`-like code). A **stage** is one
visit of the study to a stage at a revision: entered when the row moved, left when the next
move happened (open while the study is there), and for a review stage when the workflow
opened the gate and when the engineer decided, so the review wait is separable from the
processing time. Temporal's history cannot give per-attempt timing (`ActivityTaskStarted` is
written only when the attempts end), which is why the worker records it. An attempt
that started and never ended is shown by the developers' study trace
(docs/api/STUDY_TRACE.md), not here (see "Rows for Basis developers only" below).

The export's `summary.timeline` is `{"events": [...], "steps": [...], "stages": [...]}` with
the same members, as of the export, without the export step's own events (`export_report`
attempts, `export.written`): exporting the same revision twice yields byte-identical files,
which a retried export's record of its earlier attempt would break. The API's timeline has
them.

### Rows for Basis developers only (EVAL_REPORT 167)

Five event types are written for Basis developers and are never returned to a firm:

| `event_type` | What it records |
|---|---|
| `activity.started` | One attempt of an activity began: written by the worker's interceptor before the attempt runs, in its own transaction. An attempt with this row and no end row started and never ended (its worker was killed, or it is running now). `attempt`, `started_at`, the Temporal ids, `detail.origin` and `detail.requested_by`, the request in `request_id`; no `duration_ms` |
| `geo.step_started`, `geo.step_ended` | One step of a public-records gather began or ended: the worker's attempt (`detail.level` `attempt`) and, inside it, each source read: `parcels`, `imagery year`, `imagery` (`detail.view` `current` or `history`), `lidar` with each `lidar source` inside it, `structure`, `lidar shell`, `site check`. `entity_id` the gather; the attempt's Temporal ids; `started_at`; on the end `duration_ms` and `code`; `detail`: `step`, `step_id` (the two rows share it), `parent_step_id`, `source`, `view`, `year`, `gather_id`, and on the end `outcome` (`ok`, `none`, `blank`, `failed`, `error`, `cancelled`, `paused`) and `error` (the exception's type only; its message is on the worker's log line). The request that asked for the gather in `request_id` |
| `capture.step_started`, `capture.step_ended` | One step of a property capture: the worker's attempt, `locate` (the page load, the `pin check` inside it), each `view` (`detail.label`), `history`, `street`, `terrain`; as for the gather's, `outcome` `paused` when a block signal or a cap paused the capture in it |

They are read by the developers' study trace (`GET /v1/ops/studies/{id}/trace`, `python -m
basis.audit.study_trace`; docs/api/STUDY_TRACE.md). Every read a firm reaches leaves them out:
`GET .../timeline` (asked for by `event_type` too: the answer is an empty page), its steps,
the audit, `GET /v1/me/activity` and the export's `summary.timeline` are what they were before
the rows existed (`StudyEventRepository`, `OPERATOR_ONLY_EVENTS`; a firm's view of the same run
with and without them is compared in `tests/api/test_timeline_operator_only.py`). The web app's
"Recorded events" list reads the timeline, so it shows none of them either.

**Paging by `seq` while a study runs.** A row's `seq` is taken when it is inserted, and it
becomes visible when its transaction commits, so a row can become visible after a row with a
higher `seq` (EVAL_REPORT 167). A client that pages on with `next_cursor` while the study is
running can therefore pass over a row that commits late; reading the timeline again from the
start shows it. The developers' `--follow` reads such rows (it counts what it has read); the
timeline's cursor does not, and is not changed here.

## The audit listing

```
GET /v1/studies/{id}/audit?limit=200&cursor=<next_cursor>
```

```json
{
  "study_id": "5f0c6a52-...",
  "items": [
    {"kind": "decision", "at": "...", "by": "<user>", "stage": "rooms_review", "revision": 1,
     "action": "rejected", "entity_type": "review", "entity_id": "<review>", "reason": "Kitchen is two rooms",
     "review_id": "<review>", "correction_id": null, "before": null, "after": null, "changed": [], "produced": []},
    {"kind": "correction", "at": "...", "by": "<user>", "stage": "rooms_review", "revision": 1,
     "action": "modified", "entity_type": "room", "entity_id": "<room r1>", "before": {"name": "Kitchen"},
     "after": {"name": "Main Kitchen"}, "changed": ["name"], "reason": null,
     "review_id": "<review>", "correction_id": "<correction>", "produced": ["<room r2>"]},
    {"kind": "object_added", "at": "...", "by": "<user>", "stage": null, "revision": 1, "action": "added",
     "entity_type": "photo_object", "entity_id": "<object>", "after": {"label": "light_fixture", "box": [0.1, 0.1, 0.2, 0.3], "mask_source": "none", "derived_from": null, "document_id": "<photo>"}, "...": null},
    {"kind": "document", "at": "...", "by": "<user>", "stage": null, "revision": null, "action": "uploaded",
     "entity_type": "document", "entity_id": "<document>", "after": {"kind": "appraisal", "filename": "appraisal.pdf", "bytes": 48213, "sha256": "..."}, "...": null}
  ],
  "next_cursor": null
}
```

| `kind` | `action` | Source |
|---|---|---|
| `decision` | `approved`, `rejected` | `reviews` (the comment as `reason`) |
| `correction` | `modified` (extraction_field, room, component, asset; a unit price on a component or asset too, EVAL_REPORT 90), `added` (room_component, extraction_field_add), `moved` (photo_room), `merged` (room with `merge_into`), `reanalyzed` (photo), `removed` (component_remove) | `corrections`, with the rejection it belonged to and, when recorded, `produced`: the rows of the next revision it produced (none for a removal) |
| `object_added`, `object_deleted` | `added`, `deleted` | manual `photo_objects` (`created_by`/`created_at`, `deleted_by`/`deleted_at`) |
| `object_excluded`, `object_restored` | `excluded`, `restored` | the `object.excluded` and `object.restored` events (`before`/`after` the counted state and the exclusion) |
| `intake` | `added`, `modified` | the `study.intake_set` events (`before`/`after` the intake, `changed` its fields) |
| `report_answers` | `added`, `modified` | the `study.report_answers_set` events, the same way |
| `document` | `uploaded` | `document.uploaded`: `entity_id` the document, `after` its kind, filename, bytes, sha256 |
| `started` | `started` | `study.started`: `after.workflow_id` |
| `retry`, `cancel` | `requested` | `study.retry_requested` (`after.already_requested`, the stage retried), `study.cancel_requested` (`after.reason`) |
| `archived`, `unarchived` | `archived`, `unarchived` | `study.archived`, `study.unarchived` (`after.status`) |
| `report_signed` | `signed` | `report.signed`: `entity_id` the signature, `after` the attested engineer, the statement version and the hashes (docs/api/REPORT.md) |
| `reopened`, `restored` | `reopened`, `restored` | `study.reopened`, `revision.restored` (`after` the gate and the new revision; `before` the completed revision; docs/api/REVISIONS.md) |

For an item read from an event, `entity_type`/`entity_id` are the event's, or `study` and
the study's id when the event names no row; `by` is the event's actor (null for a start the
workflow made itself).

Pagination: `limit` (1 to 1000, default 200) and `cursor`. The listing is assembled from
`reviews`, `corrections`, manual `photo_objects` and `study_events`, each with its own time
column, sorted by `(at, seq, kind, entity_id)` (`seq` the event's insertion order, so several
events of one request, which share its transaction time, keep their order), and cut at the
page; `next_cursor` names the last item's sort key, so a page never skips or repeats an item
as actions are appended (every source is append-only or soft-deleting). An undecodable cursor
is 422 `invalid-cursor`. The assembly reads one study's engineer actions, bounded by what
engineers did to it rather than by the pipeline's output, which is why it is not a SQL union
of four shapes.

Deletion exists in three forms, all listed, and none deletes a stored row (every revision's
rows stay as history):

* a manual photo object soft-deleted (`DELETE /v1/studies/{id}/photos/{document_id}/objects/{object_id}`,
  `object_deleted`; the row keeps who and when). This is a localized instance on a photo, what
  the room's `suggested_counts` are read from; a model instance cannot be deleted;
* a room merged into another (`merged`: the room is gone from the next revision, its photos and
  rows are in the target);
* a component row removed from the next revision (`removed`, a `component_remove` correction at
  the components review, or the single rooms review; reason required): an erroneous room
  inventory row, an engineer's added row or a photo's row is not copied into the next
  revision, so no later revision has it (`entity.removed` on the timeline). It never touches
  the photo's objects: after it, the room's `suggested_counts` still show the photo's count for
  the label while the inventory count drops, so the removal can be checked against the photos.
  Refused (422 at the decision route, `ValidationError` in `apply_corrections`): no reason, the
  same row removed twice or also corrected, a row the rejection rebuilds anyway (an inventory
  row of a room whose photo the same decision flags for re-analysis or of a merged room, a
  flagged photo's row), and the last inventory row of a reconciled room.

Assets are never deleted; they are corrected, or their component is removed.

## Provenance

```json
"provenance": {
  "origin": "engineer_modified",
  "correction_id": "<correction>", "review_id": "<review>", "stage": "components_review", "revision": 1,
  "at": "2026-10-29T18:40:02.117Z", "by": "<user>",
  "before": {"material": "wood", "count": 6}, "after": {"material": "laminate", "count": 8},
  "changed": ["count", "material"], "carried_from": "<component r1>"
}
```

| `origin` | Meaning |
|---|---|
| `model` | The pipeline wrote the row and no engineer changed it on the way (the rules table and the cache count as the model's: deterministic code, not the engineer). |
| `engineer_added` | The row exists because an engineer added it: a `room_component` correction (the component, and the asset built from it), or an `extraction_field_add` (an appraisal field the extraction lacked: `before` and `carried_from` null, `after` the key, value, page and evidence; carried into later revisions with the same provenance). |
| `engineer_modified` | An engineer's correction was applied when the row was copied into its revision. `before` is read from the copied row (`carried_from`), `after` is the correction's values, `changed` the fields it set. A row carried unchanged into later revisions keeps this: the value is still the engineer's. |

How it is resolved (`basis.db.repositories.provenance`): the append-only `corrections` table
is the source of truth, joined to the row's lineage. `apply_corrections` copies a revision's
rows into the next and names each copy's parent (`components.raw.carried_from`,
`rooms.carried_from`, an extraction's `raw.carried_from`; a photo assignment is keyed by its
document; an asset reaches its parent through its component). A correction at revision `r`
targets a row of revision `r` and is applied to that row's copy at `r + 1`, so walking a
row's ancestors and looking each up in `corrections` finds the correction that produced it;
the nearest ancestor with one wins. Where it is on the rows: `/fields` items, `/rooms` items
and their `photos[]` and `inventory[]`, `/assets` items (the takeoff and cost share the
asset's: an engineer cannot edit them directly), and the same members in the export's
`extraction[].fields[]`, `rooms[]`, `photos[]`, `components[]` and `assets[]`.

An added appraisal field resolves through its extraction's lineage: the first ancestor
extraction that lacks the key and carries an `extraction_field_add` of it names the addition
(only for a field whose source is `manual`: a value the model read is never attributed to an
earlier addition). A removed component row has no successor, so no row's provenance names
the removal; it is on the timeline (`entity.removed`) and in the audit listing.

What survives a second appraisal rejection: each appraisal rejection re-extracts from the
document and applies only that rejection's corrections, so a correction or added field of an
earlier appraisal rejection is not re-applied (the reviewer sees the re-extracted value at the
gate). Every later stage's rejection copies the extraction with its fields, added ones
included.

Rooms copied before `rooms.carried_from` existed have no lineage: a renamed one reports
`engineer_modified` with no correction named. Everything else resolves for old studies too.

## Firm conventions

An engineer's approved ruling classifies the same component in the firm's later studies
(docs/review_2026-10-15/CLASSIFICATION_CONVENTIONS.md section 5). When the assets review is
approved, `promote_conventions` writes one convention per context key (`label|material|
attachment|room|property_class|rules version`) into `classification_cache`, scoped by the
study's firm: from every `manual` asset (the correction's reason is kept as the rationale)
and every `llm` asset with a verified reference citation; never from `rule` assets. A later
approval with the same answer adds to `approvals`, including an approved `cache` asset (the
engineer let the convention stand); a different answer replaces the convention and is
recorded as `convention.replaced`. A failure of the step is
logged with `BASIS-ASSETS-012` and does not stop the export.

The router checks the firm's conventions first, then the rules table, then the model. A
convention is looked up in three tiers, most specific first (CLASSIFICATION_CONVENTIONS.md
section 9): the asset's exact context key; the same label and room whatever material and
attachment the photo step read; the label alone (any room), which beats the model and a
contested rule row but not a rule row the guide names outright. An asset classified from a
convention has `method` `cache`, is not sent to review for disagreeing with the rules
table, and carries where the position came from, as of its classification, in `/assets`
items and the export's `assets[]`:

```json
"convention": {
  "key": "toilet|porcelain|permanent|bathroom|residential_rental|2026-10-29.1",
  "matched_tier": "label_room",
  "study_id": "<study whose approval seeded it>", "reviewer_id": "<user>",
  "approved_at": "2026-10-29T18:40:02.117Z", "approvals": 3,
  "rule_key": "toilet", "agrees_with_rules": false,
  "citation": null,
  "origin": "decision"
}
```

`origin` is `decision` for a ruling an engineer's correction seeded and `model` for an
approved model answer; a decision outranks a model answer at every tier
(CLASSIFICATION_CONVENTIONS.md section 11). An asset classified before this member existed
has none.

`key` is the served ruling's key: at `matched_tier` `exact` it is the asset's own; at
`label_room` or `label` it is the ruling the asset's context met (here a toilet read as
`ceramic`, or with no material, served by the porcelain ruling). An asset classified
before the hierarchy existed has no `matched_tier` member and reads as `exact`. The
asset's `rationale` names the tier too (`matched: label and room (ruling keyed ...)`).
`agrees_with_rules` is null when the rules table has no row for the key; `citation` is
`firm convention, uncited` for a ruling without citations (a cited one has its citations
re-verified and listed like any other). `convention` is null for every other method. The
row's `provenance` stays `model` (deterministic code applied an earlier decision); the
convention member says whose decision. When the study is approved, an asset let stand
adds an approval to the ruling named in its `convention.key`, whatever the tier.

When the firm's rulings disagree with equal weight at the tier that would have served
(two bedroom carpet rulings, one glued and one loose-laid), none serves: the rules table
or the model classifies the asset and `review_reasons` carries
`convention_conflict:<tier>` (`BASIS-ASSETS-014`) so the engineer settles it; the approved
ruling becomes the exact convention, which wins next time.

## Where the error codes show

| Surface | Member |
|---|---|
| a problem response | `code` next to `type` |
| `GET .../workflow` → `status` | `failure_code` next to `failure`; `GET /v1/studies/{id}` → `failure_code` next to `failure_reason` |
| a timeline event (`activity.failed`, `stage.failed`, `corrections.refused`, `convention.replaced`) | `code` |
| `/assets` and `/extraction` | `review_codes`, the codes behind `review_reasons` |
| `activity_results.error`, the worker log, Temporal | `[BASIS-...]` at the end of the message |

## Your activity

```
GET /v1/me/activity?limit=50&cursor=<next_cursor>&event_type=review.decided&since=2026-08-01T00:00:00Z&until=...
```

```json
{
  "items": [
    {"seq": 912, "at": "...", "event_type": "review.decided", "actor_type": "engineer", "actor_id": "<me>",
     "study_id": "<study>", "property_name": "1200 Harbor Blvd, Oxnard CA", "stage": "rooms_review",
     "revision": 1, "entity_type": "review", "entity_id": "<review>", "detail": {"decision": "approve", "...": null}, "...": null}
  ],
  "since": "2026-08-03T14:02:11.482Z",
  "until": null,
  "next_cursor": "912"
}
```

The caller's own `study_events` rows (`actor_id` is them) across every study of the firms
they belong to now, newest first (`seq` descending), each with the study's id and current
property name and every member of a timeline event. A study the caller can no longer see (a
firm they were removed from) is not listed: this is the caller's view of their work, not a
personal record kept past the firm.

| Parameter | Meaning |
|---|---|
| `limit`, `cursor` | 1 to 200 per page (default 50); `next_cursor` continues with older events. |
| `event_type` | Repeatable: only these types. |
| `since`, `until` | RFC 3339, inclusive, on the event's time; a naive time is read as UTC. `since` after `until` is an empty page, not an error (an interval with nothing in it, as Stripe's `created[gte]`/`[lte]` and GitHub's `since`/`until` answer). |

**The cap.** Three years of history should not all show up, and two mechanisms do that, not
one: a page is at most 200 rows, and the window defaults to the last 90 days when `since` is
absent. A page cap alone lets a client walk the whole history; a window alone still answers
one large page. The response says which window it applied (`since`, `until`); a client that
pages passes that `since` back, since the default is evaluated per request and would drift
by the time between pages (nothing is skipped or repeated either way, the cursor is `seq`;
only the oldest rows would fall out of a drifted window; a row that commits after a page has
passed its `seq` is the exception, as for the timeline: "Paging by `seq` while a study runs").

Served by `ix_study_events_actor_id_seq` (migration `0022`); the join to `org_members`
applies the caller's current memberships.

## Firm activity

```
GET /v1/orgs/{org_id}/activity?limit=50&cursor=<next_cursor>&event_type=member.removed&since=...&until=...
```

Owner only (404 for a non-member, 403 below owner, like the other firm routes). The firm's
`org_events` (migration `0022`): one append-only row per action on the firm that is not
about a study, written in the same transaction as the change by the repository that makes
it, so the API and the operator CLI (`python -m basis.admin`) record alike and a refused
request (removing the last owner, 409) leaves nothing. Same pagination and filters as
"Your activity", no default window (a firm's history is short). Rows can never be updated
or deleted (`forbid_mutation()`).

```json
{
  "org_id": "<firm>",
  "items": [
    {"seq": 31, "at": "...", "event_type": "member.removed", "actor_type": "engineer", "actor_id": "<owner>",
     "subject_user_id": "<member>", "entity_type": "member", "entity_id": "<member>", "request_id": "...",
     "before": {"role": "engineer"}, "after": null, "detail": {"self": false, "invitations_revoked": []}}
  ],
  "next_cursor": null
}
```

| `event_type` | Actor | Carries |
|---|---|---|
| `org.created` | the creator (`POST /v1/orgs`; also `subject_user_id`), or system (the CLI) | `after.name` |
| `org.renamed` | an owner (`PATCH /v1/orgs/{org_id}`) | `before`/`after` `{name}`; the current name again records nothing |
| `invitation.created` | engineer, or system from the CLI | `entity_id` the invitation; `after` `{email, role, expires_at}`; `detail.replaced` the expired invitation it closed, if any |
| `invitation.revoked` | engineer, or system | `before` `{email, role, expires_at}`; `detail.reason`: `revoked` (an owner revoked it), `member_removed` (the member's removal revoked their open invitations; `subject_user_id` the member), `expired` (re-inviting closed an expired one) |
| `invitation.accepted` | the invitee (also `subject_user_id`) | `after` `{email, role}` the role the member has afterwards; `detail.role_before` the role they already had (null when they joined) |
| `invitation.declined` | the invitee (also the subject) | `before` `{email, role, expires_at}` |
| `member.role_changed` | an owner | `subject_user_id` the member; `before`/`after` `{role}`; setting the current role records nothing |
| `member.removed` | an owner | `subject_user_id` the member; `before` `{role}`; `detail.self` (an owner left), `detail.invitations_revoked` |
| `profile.set` | an owner | the report profile written (`PUT /v1/orgs/{org_id}/profile`); `detail` `{version_before, version_after, if_match, changed}` (the fields the write set or changed). The profile itself is not copied into the event (its logo is up to 512 KB); `firm_profiles` holds the current one |

What is not here: a member's study actions (the per-study timeline and "Your activity"), and
the cost index store's runs (`cost_index_runs`). What was recorded before this table: only
end states (the `invitations` row says who accepted it and when; a removed membership left
no row), so a member removed and re-invited, or a role changed twice, had no record of who
did what when. Nothing is backfilled.
