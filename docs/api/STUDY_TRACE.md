# One study's whole trace (`GET /v1/ops/studies/{id}/trace`, `python -m basis.audit.study_trace`)

For a Basis developer who has to find out what happened to one study: everything recorded
about it, from every table that records something, in one time-ordered list with one envelope,
with totals, and with what is missing or wrong said out loud. It is read from what the tables
and storage already hold; nothing is stored, no table was added, and reading it changes nothing
but the access row the route writes (EVAL_REPORT 164).

It is for Basis developers only. There is no firm-facing form of it and no screen in the firm's
app: the route is under `/v1/ops` (platform operators) and the command needs the database.

The same facts, one table at a time, are on the firm's own routes: `GET .../timeline`,
`.../timeline/steps`, `.../audit` (docs/api/TIMELINE_AND_AUDIT.md) and `.../spend`, `.../calls`
(docs/api/STUDY_RESULT.md). Those are unchanged. The rows written for developers only (every
attempt's `activity.started`, a gather's and a capture's `*.step_started` / `*.step_ended`,
EVAL_REPORT 167) are on this trace and on none of those routes
(docs/api/TIMELINE_AND_AUDIT.md "Rows for Basis developers only"). So are the ledger rows of a
model call's failed attempts that reported no usage (`developer_only`, EVAL_REPORT 168,
section 11 below): `GET .../spend`, `.../calls` and the export leave them out.

## 1. Two ways to read it

**The command** (read-only: every read runs in a `READ ONLY` transaction, so PostgreSQL itself
refuses a write):

```bash
cd backEnd
python -m basis.audit.study_trace <study id>                       # the console view
python -m basis.audit.study_trace <study id> --verify              # and open every stored file
python -m basis.audit.study_trace <study id> --verify --out t.json # and write the document
python -m basis.audit.study_trace <study id> --payloads --out t.json   # with prompts and answers
python -m basis.audit.study_trace <study id> --follow              # watch a running study
python -m basis.audit.study_trace <study id> --save-pictures pics  # and copy every step picture out
```

| Option | |
|---|---|
| `--verify` | open every stored file the trace names and compare it with its recorded sha256 |
| `--payloads` | inline each call's stored request and response in the document (implies `--verify`) |
| `--max-payload-bytes N`, `--max-total-payload-bytes N` | the caps on inlined content: 256 KiB a file and 32 MiB in all by default |
| `--out FILE` | write the whole document as one JSON file |
| `--follow` | print each new entry once as it appears, reading again every `--interval` seconds (2 by default, by `study_events.seq` and new `llm_calls`; each read also counts the rows below what it has read, so a row that commits late is read and shown, not passed over: `event_out_of_order`), until the study waits at a review gate or ends and a read brings nothing new; then the totals, problems, gaps and verdict |
| `--save-pictures DIR` | copy every step picture the trace lists (section 12) into `DIR`, named `<seq>-<source>-<label>`, after checking its sha256; a picture whose bytes do not match is not copied (implies `--verify`) |
| `--storage-dir DIR` | a local storage root (the folder that holds the bucket folders) instead of the configured storage |
| `--every-finding` | print every entry of every finding (the first 5 of each code otherwise) |
| `--quiet` | no entry lines: the head and the ending only |

Exit status: 0 complete and healthy, 1 an open gap or problem, 2 a bad argument, 3 no such
study. It reads `DATABASE_URL` and the storage settings as the API does.

**The route**, for platform operators:

`GET /v1/ops/studies/{study_id}/trace?reason=...&verify=true&payloads=false&format=json&limit=500&cursor=...`

| Parameter | |
|---|---|
| `reason` | required, 3 to 300 characters, not blank: why the operator is opening this firm's study. Recorded (section 2) |
| `verify` | open every stored file the trace names and compare it with its recorded sha256; default false |
| `payloads` | inline the stored request and response of the calls on this page, at most 256 KiB each and 8 MiB in all; their sha256 is checked as they are read; default false |
| `format` | `json` (default): one page of entries. `ndjson`: the whole trace as lines, a `"record": "head"` line (everything but the entries) and then one `"record": "entry"` line an entry |
| `limit` | entries a page, 1 to 2000, default 500 (`json`) |
| `cursor` | the previous page's `next_cursor`, an entry's `seq` (`json`); a value that is not a number is 422 `invalid-cursor` |

`totals`, `problems`, `gaps` and `verdict` are always those of the whole trace, never of the
page. `verify` reads every stored file the study names, its uploads included, on each request
that asks for it: ask once, not on every page. `Cache-Control: no-store`. The rows are read in one short transaction that is closed
before a file is opened; files are hashed on threads, eight at a time; the document is built
and serialised on a thread.

Who: a verified token whose uid is in `OPS_OPERATOR_UIDS`
(`basis.api.operators.require_operator`). A firm role, owner included, never grants it: 403
`not-operator` (`BASIS-API-043`). 401 without a token, 404 `BASIS-STUDY-001` for an unknown
study, 422 for a missing or blank reason. Provider and model names appear here, as on the
operator ops page; nothing a customer sees carries them.

## 2. Every open through the route is recorded

Before anything is read, the route appends `operator.trace_accessed` to the study's timeline
(append-only), as an operator's open of a firm's file is recorded (docs/api/OPS_DOCUMENTS.md):
`actor_type` `operator`, `actor_id` the operator's `users` row, `entity_type` `study`, `detail`
`{reason, verify, payloads, format, limit, cursor}`. The firm sees the row on its own
`GET .../timeline`, and the trace itself lists it (kind `operator_action`), so each page read is
one more entry. A refused open (403, 404, 422) records nothing. The command writes nothing: who
ran it is not recorded (section 9).

## 3. The document (`schema_version` 1)

| Member | |
|---|---|
| `schema_version` | 1. A change that removes or renames a member raises it |
| `generated_at` | when the rows were read (database clock) |
| `study` | `id`, `name`, `status`, `stage`, `revision`, `created_at`, `purged_at`, `failure_code`; `org` `{id, name}` (the firm); `created_by` `{user_id, display}`; `workflow_id`; `runs`: each execution `{id, run_id, workflow_id, workflow_version, input_revision, started_at, ended_at, outcome}` (`id` is `runs.id`, `run_id` is Temporal's) |
| `verdict` | `complete`, `healthy`, `open_gaps`, `open_problems`, `files_checked`, `summary` (section 6) |
| `entries` | the one time-ordered list (section 4) |
| `totals` | `study` (entries, events, event types, first and last time, span, runs, files named, and the sums below), `by_kind`, `by_event`, `by_stage`, `by_step` (section 5) |
| `requests` | every API request id on the trace and what it reached (section 10) |
| `pictures` | `saved`, `missing`, `bytes`, and `by_source` (`capture`, `lidar`, `photo`) each `{saved, missing, bytes}`: the step pictures the `step_pictures` table lists (section 12) |
| `problems`, `gaps` | findings (section 6) |
| `not_checked`, `known_limits` | what a trace with no gap still does not prove (section 9) |
| `matching`, `clock` | the rule that nests a call under a step, and how times are read (sections 4.2, 4.3) |
| `payloads` | `requested`, `included`, `truncated`, `omitted`, `missing`, `bytes`, `max_bytes_each`, `max_bytes_total` |
| `next_cursor` | the route's `json` format only: the last entry's `seq` when more follow |

## 4. An entry

Every entry has the same envelope, whatever it is:

| Field | |
|---|---|
| `seq` | position in the trace, from 1 |
| `parent_seq`, `depth` | the step attempt a call is nested under (or, for a call the API made, the first event of its request) and 1; null and 0 at the top level |
| `at` | when it began (section 4.3) |
| `recorded_at` | when its row was written |
| `kind` | one of the kinds below |
| `name` | an event's type (`review.decided`); a step's activity id (`analyze_photo:<document id>:r1`), on its start row as on its end row; a gather's or capture's step: the step and what it read (`parcels <layer>`, `imagery history <source> <year>`, `view <label>`); a call's operation and requested model (`chat <model>`); `<table>.row` for a row no event stands for |
| `actor` | `{type, user_id, display}`: `engineer`, `operator`, `model` or `system`; the person's display name (else email) when one acted. A call is the `engineer`'s whose request caused it (`llm_calls.user_id`), else `system` |
| `org_id`, `study_id` | the firm and the study, on every entry: an event's and a call's own `org_id` (migration `0044`, held to the study's firm by a foreign key), the study's for any other row |
| `stage`, `revision` | as the row carries them |
| `run` | `{id, run_id}`: the `runs` row and Temporal's run id, where the row names an execution |
| `step` | `{activity, activity_id, attempt}` on a step attempt and on a call |
| `duration_ms` | a step attempt's duration, a call's elapsed time, a stage visit's length, a gather's or capture's started-to-finished time |
| `status` | `ok`, `error`, `cancelled` (a step attempt, or since EVAL_REPORT 168 a call attempt the caller cancelled), `open` (started, no end recorded), or null when the row says nothing about an outcome |
| `code` | the row's `BASIS-<AREA>-<nnn>` code |
| `request_id` | the API request (`X-Request-Id`) that wrote the row or caused it: on a step, a run's start and end and a call, the request that started the run or moved it on (section 10). Never a provider's request id, which is `detail.provider_request_id` |
| `ids` | `source` (the table) and `id` (the row), and what it links to: `event_seq`, `entity_type`, `entity_id`, `document_id`, `review_id`, `correction_id`, `signature_id`, `client_error_id`, `gather_id`, `capture_id`, `call_id` (the `llm_calls` row), `logical_call_id` (the model call the attempt belongs to, EVAL_REPORT 168), `parent_id`, `idempotency_key`, and on a step's start and end rows each other's row (`end_id`, `start_id`) |
| `detail` | the row's own facts (below) |

### 4.1 Kinds, and where each comes from

Every `study_events` row is exactly one entry. A row of another table that an event stands for
is carried on that event's entry and gets no entry of its own; a row no event stands for gets
one (`<table>.row`) and is a gap.

| `kind` | From | `detail` |
|---|---|---|
| `run` | `run.started`, `run.ended` | `outcome` on the end; `origin` (`api` or `system`) and `requested_by` since EVAL_REPORT 166 |
| `stage` | `stage.entered`, `stage.failed`, `gate.opened` | on `stage.entered`: `visit` `{left_at, gate_opened_at, decided_at, decision, review_wait_ms, step_attempts}` |
| `step` | `activity.completed`, `activity.failed`, `activity.cancelled` (one entry an attempt); `activity.started` (its own entry, before the end row; `status` null, or `open` when the attempt has no end row, EVAL_REPORT 167); an `activity_results` row with no end row and no start row (`status` `open`) | `event`, `error`, `worker_started_at`, `calls` (the attempt's calls summed), `origin` and `requested_by` (since EVAL_REPORT 166); for an open one `result_status`, `age_ms` |
| `model_call` | an `llm_calls` row of kind `chat`: one attempt of a model call since EVAL_REPORT 168 (section 11); the name adds `attempt <n>` from the second | the ledger's columns (section 4.4), `files`, `attached_by` or `unattached` |
| `external_call` | an `llm_calls` row of another kind (document analysis, localization) | as a model call, with `quantity`, `unit`, `unit_price_usd` |
| `user_action` | an event an engineer caused (`study.created`, `review.decided`, `correction.recorded`, `entity.corrected`, ...) | the event's `detail`, `before`, `after` |
| `operator_action` | an event an operator caused (`operator.document_accessed`, `operator.trace_accessed`) | the event's `detail` |
| `model_change` | an event the model caused (a row it wrote or changed) | the event's `detail`, `before`, `after` |
| `system` | any other event | the event's `detail` |
| `input` | `document.uploaded` | `document` `{kind, filename, content_type, bytes, sha256, uri}`, `files` |
| `output` | `export.written` | `uri`, `sha256`, `assets_csv`, `report`, `files` |
| `signature` | `report.signed` and the other signing events | `signature` (the `report_signatures` row), `files` |
| `gather` | `geo.*` events, the steps (`geo.step_started`, `geo.step_ended`, EVAL_REPORT 167) included | on the terminal one (`geo.completed`, `geo.failed`; else the last event that is not a step): `gather` `{status, code, reason, pin_version, sources, started_at, finished_at}` (never the coordinates). On a step row: `event`, `step`, `step_id`, `parent_step_id`, `level` (`attempt` for the activity attempt itself), `source`, `view`, `year`, `outcome`, `error`, `worker_started_at`; `step` `{activity, activity_id, attempt}` |
| `capture` | `capture.*` events, the steps (`capture.step_started`, `capture.step_ended`) included | on the terminal one: `capture` `{status, code, reason, views, started_at, finished_at}`; on a step row as for a gather's (`label` the view's) |
| `alert` | an `alerts` row | `kind`, `key`, `payload` |
| `client_error` | `client.error` and the `client_errors` row | `kind`, `screen`, `route`, `http_status`, `failed_request_id` |
| `picture` | a `step_pictures` row (section 12) | `picture` `{source, step, label, position, status, content_type, bytes, width, height, what}` (`what` the row's own detail: what was drawn, the counts and the figures the picture shows); `gather_id`, `capture_id` or `document_id` by source; `files` for a saved one (role `picture:<source>:<step>`); `code` for a missing one |

An event type the builder has never seen still gets its entry, with the kind its actor gives it.

### 4.2 Which step a call belongs to

A call is nested under a step attempt only when that can be proved from the rows. It is, when
exactly one attempt fits all of: the same run (`llm_calls.run_id` is the `runs` row whose
Temporal run id the attempt's end row carries), the same activity name, the same attempt
number, and the call's row written inside the attempt's window (from the end row's time minus
its duration, to the end row's time). A step that started and has no end row is a candidate
from its start on. When several attempts fit (the same activity running for several photos at
once), the one whose activity id contains the call's entity id is taken, if it is the only one.
`detail.attached_by` says which (`window` or `entity`). A call the API made (no run: a site
item's draft, an object prompt) is nested under the first event of the same API request
(`llm_calls.api_request_id` equal to `study_events.request_id`), `attached_by` `request`.
Otherwise the call stays at the top level, `detail.unattached` says why, and it is a
`call_unattached` gap. A call is never attached by a guess.

### 4.3 Time and order

`at` and `recorded_at` are the database clock. A step attempt's, a gather's or capture's step's
and a call's `at` is its end row's time minus its measured duration (the row is written when the
work ends); a start row's `at` is when it was written; the worker's own start is
`detail.worker_started_at`. Entries are ordered by `at`, then by the rows' own order
(`study_events.seq` among events); a step's calls follow it directly.

### 4.4 A call's facts, and the OpenTelemetry names

The trace uses the tracing vocabulary where it fits (a name, a start, a duration, a status that
is null unless the row says, a parent) and keeps the ledger's column names, which map onto the
OpenTelemetry generative AI conventions:

| `detail` | `gen_ai.*` |
|---|---|
| `kind` | `gen_ai.operation.name` |
| `provider` | `gen_ai.provider.name` |
| `requested_model`, `model` | `gen_ai.request.model`, `gen_ai.response.model` |
| `response_id`, `finish_reason` | `gen_ai.response.id`, `gen_ai.response.finish_reasons` |
| `input_tokens`, `output_tokens` | `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` |
| `cache_read_input_tokens`, `cache_creation_input_tokens` | `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_write.input_tokens` |
| `reasoning_output_tokens` | `gen_ai.usage.reasoning.output_tokens` |
| `max_output_tokens`, `temperature` | `gen_ai.request.max_tokens`, `gen_ai.request.temperature` |
| `error`, `error_kind` | `error.type` (`error_kind` the low-cardinality form, section 11) |
| `call_attempt`, `http_status` | `http.request.resend_count` + 1, `http.response.status_code` |
| `request_uri`, `response_uri` | the content references (`gen_ai.input.messages_ref`, `gen_ai.output.messages_ref`); the content itself is opt-in there and `payloads` here |

Also on a call: `prompt_name`, `prompt_version`, `prompt_sha256`, `reasoning_effort`,
`cost_usd`, `price_row`, `pricing_version`, `latency_ms`, `elapsed_ms`, `image_count`,
`image_bytes`, `build_sha`, `request_sha256`, `response_sha256`; and the attempt's own facts
(section 11): `logical_call_id`, `call_attempt`, `followed_by`, `error_kind`, `http_status`,
`developer_only`, `usage_reported`. No trace or span ids are
stored: a study is one trace (its id), and an entry's `ids.id` is its span.

### 4.5 Stored files

An entry that names stored files lists them in `detail.files`: `{role, uri, sha256, check}`,
with `bytes` and, on a mismatch, `actual_sha256`. `role` is `request`, `response`, `export`,
`assets_csv`, `report:<name>`, `signed_report`, `upload` or `picture:<source>:<step>`. `check`:

| | |
|---|---|
| `not_checked` | the file was not opened (no `verify`, or a call that is not on the page read with `payloads`) |
| `ok` | present, and its bytes hash to the recorded sha256 |
| `no_hash` | present; the row records no sha256 to compare with (the assets CSV) |
| `missing` | not in storage |
| `mismatch` | present; its bytes hash to something else |
| `unreadable` | storage answered with an error |
| `purged` | not in storage, and the study's retention purge deleted that kind of file |

With `payloads`, a request or response file also carries `payload`: `{included, truncated,
bytes, bytes_included, content}` (`content` the parsed JSON, or text when it is cut or is not
JSON), or `{included: false, reason}` when it was not read or the total cap was reached.

## 5. Totals

Each of `totals.study`, a `by_stage` line and a `by_step` line carries: `steps`,
`step_attempts`, `step_failures` (failed or cancelled attempts), `step_ms`, `step_ms_max`,
`model_calls` (one a row, so one an attempt since EVAL_REPORT 168), `external_calls`,
`call_errors`, `retried_attempts` (attempts followed by a retry or a fallback: `model_calls`
minus these is the logical calls), `cancelled_calls`, `developer_only_calls` (failed attempts
with no usage reported, cost 0), `input_tokens`, `output_tokens`,
`cache_read_input_tokens`, `cache_creation_input_tokens`, `reasoning_output_tokens`,
`cost_usd` (a decimal string), `call_latency_ms`. A stage line adds `visits`, `time_ms` and
`review_wait_ms`. A step attempt is counted in the stage visit it began in (the end rows carry
no stage); a call in the stage its own row names, as `GET .../spend` counts it, and one that
names no stage is the line whose `stage` is null. `by_kind` and `by_event` count entries.

## 6. Problems, gaps and the verdict

`problems` is what the rows say went wrong. `gaps` is what the trace cannot show, or what does
not add up. Both are lists of findings, one a code: `{code, what, count, open, items, more}`,
each item `{entry, name, id, open, reason}`: the entry's `seq`, name and row id, and the reason
in words. At most 200 items a code are listed; `more` counts the rest.

An item is `open` until a later row resolves it: a failed attempt whose retry completed is
listed and not open; a failed run a later run followed is not open.

`verdict.complete` is true only when no gap is open, and `verdict.healthy` only when no problem
is open. A trace whose stored files were not all opened is never complete (`files_not_checked`,
`verdict.files_checked` false). The console view ends with the problems, the gaps, what is not
checked and, last, the verdict.

| Gap | |
|---|---|
| `step_open` | a step was started and no end is recorded: it is running now, or the worker stopped mid-attempt. Since EVAL_REPORT 167 from the attempt's own `activity.started` row, naming the attempt number (any attempt, not only the first), and from a gather's or capture's `*.step_started` row (the reason says when the gather or capture has ended since); else from `activity_results` (the first attempt only) |
| `step_start_not_recorded` | an attempt or a work step has an end row and no start row, in a run (or a gather or capture) whose steps record their starts: the start's write failed (a row written before EVAL_REPORT 167 is not one) |
| `step_end_not_recorded` | `activity_results` says the step ended and the timeline has no end row for it |
| `step_attempt_missing` | a later attempt of a step is recorded and an earlier one is not |
| `step_without_timing` | an attempt's end row has no start or no duration |
| `run_open` | a run has no end: in progress, or it ended without `run.ended` |
| `run_record_mismatch` | the `runs` table and the run events disagree |
| `run_version_unknown` | the run's workflow version was not recorded |
| `stage_without_steps` | the study entered a processing stage and no step attempt began while it was there |
| `call_unattached` | a paid call belongs to no recorded step attempt |
| `call_attempts_not_recorded` | a model call recorded as one row for the whole call (no `logical_call_id`: written before EVAL_REPORT 168, or with `LLM_LEDGER_ATTEMPTS` off): an attempt of it that was retried, sent to the other host or failed without usage wrote no row, so whether it had any cannot be seen (section 11) |
| `call_attempt_missing` | a model call's attempts are numbered from 1 and a number has no row (its write failed, or its worker stopped while writing it) |
| `call_final_missing` | a model call has attempts followed by a retry or a fallback and no row for how it ended: in flight now, its worker stopped, or the last row's write failed |
| `call_attempts_inconsistent` | two rows with one attempt number, more than one final row, or an attempt numbered after the final one |
| `call_payload_not_stored` | a call's row has no stored request or no stored response |
| `files_not_checked` | stored files the trace names were not opened |
| `file_missing` | a stored file is not in storage |
| `file_hash_mismatch` | a stored file's bytes no longer match the sha256 recorded when it was written (a call's request or response, the export, a report file, the signed report, an upload) |
| `file_unreadable` | a stored file could not be read |
| `files_purged` | the retention purge deleted the study's uploads and call payloads (the exports are kept, and still checked) |
| `event_seq_hole` | between two of the study's events, `seq` values belong to no row of any study: a write that rolled back, or a deleted row |
| `event_out_of_order` | a row committed after a row with a higher `seq` (for a call, a later recorded time) had already been read, so a reader paging by that order alone would never see it. Found by `--follow`, which reads it on its next poll and shows it: said as resolved. Since EVAL_REPORT 167; before, it compared `created_at` with `seq`, which healthy concurrent writers disagree on (`created_at` is when the row's transaction began, `seq` when the row was inserted), and fired on 8 of 10 healthy lifecycle runs |
| `event_without_actor` | an event is attributed to a person and names no user |
| `action_without_request_id` | an engineer's action carries no request id |
| `step_without_request_id` | a step attempt names no request and does not say that no request caused it (`detail.origin` `system`): written before EVAL_REPORT 166, or its request's id was lost on the way |
| `call_without_request_id` | a paid call names no request and the step it belongs to does not say that no request caused it |
| `call_without_user` | a paid call the API made, or one a request caused, names no user |
| `run_origin_unknown` | a run's `run.started` does not say what started it (written before EVAL_REPORT 166) |
| `row_without_event` | a row (document, review, correction, signature, gather, capture, browser error) has no timeline event that stands for it |
| `event_row_missing` | an event names a row its table does not hold |
| `gather_open`, `capture_open` | a gather or capture has not finished |
| `worker_steps_not_recorded` | a gather or capture that started has no step rows: written before EVAL_REPORT 167, or every step row's write failed. One that is still queued and never started is not one |
| `picture_not_saved` | a step's picture was not kept: the step ran, and drawing it, reading its input or storing it failed. The row says which step and why (`BASIS-PICTURE-001` to `003`); the study itself went on |
| `quiet_range` | nothing was recorded for more than 2 minutes while the study was in a processing stage, or is processing now |

| Problem | |
|---|---|
| `study_failed`, `study_stalled` | the study's state |
| `run_not_completed` | a run ended with an outcome other than completed |
| `stage_failed` | a stage failed |
| `step_failed`, `step_cancelled` | a step attempt failed or was cancelled (not open once a later attempt of the step completed); and a gather's or capture's activity attempt (`level` `attempt`) that ended in an error or was cancelled (not open once a later attempt of it ended ok) |
| `call_failed` | a paid call, or one attempt of a model call, ended in an error (not open once its step attempt completed, or, for an attempt followed by a retry or a fallback, once a later attempt of the same call answered). A cancelled attempt is not one (OpenTelemetry: a cancellation the caller asked for is not an error) |
| `corrections_refused` | a rejection's corrections were refused |
| `gather_failed`, `gather_source_failed` | a gather failed, or one of its public sources did |
| `capture_failed`, `capture_part_failed` | a capture failed, or a part of it did |
| `client_error` | a user hit an error in the browser on this study |
| `alert` | an operator alert was raised for the study |

## 7. An example (test data)

The console view of the test suite's small study (`tests/tracetest_support.py`,
`clean_study`) with five things broken on purpose: a step whose first attempt failed and whose
retry worked, a step that started and never ended, a paid call made by the API with no request
id and no user (a row written before migration `0044`), a stored answer deleted from storage,
and a gather that failed. The rest of the study names its request: the call under
`analyze_photo` is the engineer's (`Ada`), because the request `req-start` that started the
run is hers.

```text
study     bd30fb7c-e0a6-4084-a3ba-a4ab4cd50820  Harbor House
firm      279581d1-3a8e-4095-9cce-56ee4c1dc36b  Acme Engineering
created   2026-12-01T12:00:00+00:00 by Ada (eee9a0f4-d473-4bbf-b7d8-26465017a7b7)
state     completed at completed, revision 1
workflow  study-wf
run       4c9b1094-7d18-4c80-9327-34e5cb6c14a5  temporal temporal-1  2026-12-01T12:00:01+00:00 to 2026-12-01T12:03:20+00:00  completed  version v1

TIME (UTC)                    +ELAPSED  KIND            NAME                                           WHO                ATT  DURATION    TOKENS IN/OUT  COST USD  STATUS
2026-12-01 12:00:00.000  +00:00:00.000  user_action     study.created                                  Ada                  -         -                -         -  -
2026-12-01 12:00:00.500  +00:00:00.500  input           document.uploaded                              Ada                  -         -                -         -  -
2026-12-01 12:00:00.800  +00:00:00.800  user_action     study.started                                  Ada                  -         -                -         -  -
2026-12-01 12:00:01.000  +00:00:01.000  run             run.started                                    system               -         -                -         -  -
2026-12-01 12:00:02.000  +00:00:02.000  stage           stage.entered extracting r1                    system               -    18.00s                -         -  -
2026-12-01 12:00:03.000  +00:00:03.000  step            analyze_photo:9f9663a4:r1                      system               1    10.00s         1000/100    0.0125  ok
2026-12-01 12:00:07.000  +00:00:07.000  model_call        chat gpt-test photo_countables/v3            Ada                  1     2.00s         1000/100    0.0125  ok
2026-12-01 12:00:20.000  +00:00:20.000  stage           stage.entered appraisal_review r1              system               -    41.00s                -         -  -
2026-12-01 12:00:21.000  +00:00:21.000  stage           gate.opened appraisal_review r1                system               -         -                -         -  -
2026-12-01 12:01:00.000  +00:01:00.000  user_action     review.decided                                 Ada                  -         -                -         -  -
2026-12-01 12:01:01.000  +00:01:01.000  stage           stage.entered exporting r1                     system               -     9.00s                -         -  -
2026-12-01 12:01:02.000  +00:01:02.000  step            export_report:r1                               system               1     4.00s                -         -  ok
2026-12-01 12:01:02.500  +00:01:02.500  external_call   [unattached] localization gpt-test photo_cou.. system               1     2.00s                -    0.0007  ok
2026-12-01 12:01:03.000  +00:01:03.000  step            measure_rooms:r1                               system               1     1.00s                -         -  error BASIS-PROVIDER-007
2026-12-01 12:01:05.000  +00:01:05.000  output          export.written                                 system               -         -                -         -  -
2026-12-01 12:01:05.000  +00:01:05.000  step            measure_rooms:r1                               system               2     2.00s                -         -  ok
2026-12-01 12:01:08.000  +00:01:08.000  step            price_assets:r1                                system               -         -                -         -  open
2026-12-01 12:01:10.000  +00:01:10.000  stage           stage.entered completed r1                     system               -         -                -         -  -
2026-12-01 12:02:00.000  +00:02:00.000  signature       report.signed                                  Ada                  -         -                -         -  -
2026-12-01 12:02:11.000  +00:02:11.000  gather          geo.requested                                  Ada                  -         -                -         -  -
2026-12-01 12:02:12.000  +00:02:12.000  gather          geo.started                                    system               -         -                -         -  -
2026-12-01 12:02:32.000  +00:02:32.000  gather          geo.failed                                     system               -    20.00s                -         -  error BASIS-GEO-009
2026-12-01 12:03:20.000  +00:03:20.000  run             run.ended                                      system               -         -                -         -  ok
...

REQUESTS (API request ids on the trace): 6
  request id  entries  events  steps  calls    cost  runs     users
  req-1         #1-#1       1      0      0  0.0000     0  eee9a0f4
  req-2         #2-#2       1      0      0  0.0000     0  eee9a0f4
  req-start    #3-#23       3      4      1  0.0125     1  eee9a0f4
  req-10      #10-#10       1      0      0  0.0000     0  eee9a0f4
  req-15      #19-#19       1      0      0  0.0000     0  eee9a0f4

PROBLEMS (what the rows say went wrong): 2 (1 open)
  step_failed: 1 (0 open). A step attempt failed.
       #14  resolved  measure_rooms:r1 attempt 1 failed with BASIS-PROVIDER-007 (ProviderUnavailable: [BASIS-PROVIDER-007] 503); attempt 2 completed
  gather_failed: 1 (1 open). A gather of the public records failed.
       #22  open      gather 562e23be failed with BASIS-GEO-009: the parcel layer did not answer

GAPS (what this trace cannot show, or what does not add up): 6 (6 open)
  step_open: 1 (1 open). A step was started and no end is recorded for it: it is running now, or the worker stopped mid-attempt.
       #17  open      price_assets:r1 was started at 2026-12-01T12:01:08+00:00 and has no end row 3532000 ms later
  call_unattached: 1 (1 open). A paid call belongs to no recorded step attempt.
       #13  open      call be92fb4c: the call names no run: it was made outside a workflow step (site_draft)
  file_missing: 1 (1 open). A stored file the trace names is not in storage.
        #7  open      response gs://basis-test/studies/bd30fb7c/llm/92462738.response.json is not in storage
  call_without_request_id: 1 (1 open). A paid call names no request and its step does not say that no request caused it: the request that caused it cannot be found from the row.
       #13  open      call be92fb4c (site_draft) names no request
  call_without_user: 1 (1 open). A paid call the API made, or one caused by a request, names no user.
       #13  open      call be92fb4c (site_draft) was made by the API and names no user
  worker_steps_not_recorded: 1 (1 open). A gather or capture is recorded as requested, started and finished only: its worker writes no step events, so what it did in between and how long each part took is not on the trace.
       #22  open      gather 562e23be: no step events between its start and its end

NOT CHECKED (no gap above does not mean these are fine)
  - Whether any recorded value is right: the trace shows what was recorded, not whether a model's answer, a quantity or a dollar figure is correct.
  ...

VERDICT  NOT COMPLETE: 6 open gaps. NOT HEALTHY: 1 open problem.
```

The call on line 7 of that list, as the document holds it (shortened):

```json
{"seq": 7, "parent_seq": 6, "depth": 1,
 "at": "2026-12-01T12:00:07+00:00", "recorded_at": "2026-12-01T12:00:09+00:00",
 "kind": "model_call", "name": "chat gpt-test",
 "actor": {"type": "engineer", "user_id": "eee9a0f4-...", "display": "Ada"},
 "org_id": "279581d1-...", "study_id": "bd30fb7c-...", "stage": "extracting", "revision": 1,
 "run": {"id": "4c9b1094-...", "run_id": "temporal-1"},
 "step": {"activity": "analyze_photo", "activity_id": "analyze_photo:9f9663a4-...:r1", "attempt": 1},
 "duration_ms": 2000, "status": "ok", "code": null, "request_id": "req-start",
 "ids": {"source": "llm_calls", "id": "92462738-...", "call_id": "92462738-...",
         "entity_type": "photo", "entity_id": "9f9663a4-...", "parent_id": "cc4662c0-..."},
 "detail": {"kind": "chat", "provider": "openai", "requested_model": "gpt-test",
            "model": "gpt-test-2026", "prompt_version": "photo_countables/v3",
            "input_tokens": 1000, "output_tokens": 100, "cost_usd": "0.012500",
            "latency_ms": 2000, "finish_reason": "stop", "attached_by": "window",
            "request_uri": "gs://basis-test/studies/bd30fb7c-.../llm/92462738-....request.json",
            "request_sha256": "4953b884...",
            "files": [{"role": "request", "uri": "gs://...request.json", "sha256": "4953b884...",
                       "bytes": 62, "check": "ok"},
                      {"role": "response", "uri": "gs://...response.json", "sha256": "32f41818...",
                       "check": "missing"}]}}
```

## 8. Tracing something down

| The question | Where |
|---|---|
| Who did what, in order | the entries of kind `user_action`, `operator_action`, `input`, `signature`; `actor.display`, `request_id` |
| Which firm | `study.org`, and `org_id` on every entry |
| What ran, and how long each step took | kind `step`: `duration_ms`, `step.attempt`, `status`, `code`; `totals.by_step`, `totals.by_stage` |
| What a model was asked and what it answered | kind `model_call`: `detail.request_uri` and `response_uri`, or `payloads` to inline them; `prompt_version`, `model` |
| What it cost | `detail.cost_usd` on a call, `detail.calls` on its step, `totals` |
| What failed | `problems`; the entry's `status`, `code` and `detail.error` |
| What is missing | `gaps`, and section 9 |
| Is the report the one that was exported | kind `output` and `signature`: `detail.files[].check` with `verify` |

## 9. What the trace does not check

No gap does not mean everything is fine. The document carries these statements in
`not_checked` and `known_limits`, and the console prints them every time:

* Whether any recorded value is right: the trace shows what was recorded, not whether a model's
  answer, a quantity or a dollar figure is correct.
* A model call none of whose rows could be written (the database refused every write while it
  ran, or its worker stopped before the first attempt's row): with no `llm_calls` row it leaves
  nothing to count. Since EVAL_REPORT 168 every attempt writes its row as it ends, a call whose
  rows do not run 1 to n with one final row is a gap, and a call recorded before is a gap too
  (`call_attempts_not_recorded`), so this narrows to a call that wrote nothing at all.
* The attempts inside an external paid step: the document analysis client's own retries and
  the localizer's polling and retries are one row for the step, and a document analysis that
  failed with a 429, a 5xx or a timeout writes no row (EVAL_REPORT 168.8).
* What the firm's users read: opening a screen or downloading a file is not recorded. Running
  the command is not recorded either (it cannot write); the route's opens are.
* The API's request log, the workers' log lines and Temporal's own history (timeouts, signals,
  the retries Temporal scheduled).
* That a stored request is what was sent: a matching sha256 proves the stored bytes are
  unchanged since they were written, not that they are what the provider received.
* The firm's own history (`org_events`: invitations, roles, the report profile) and the gate
  drafts.
* A step picture that was never recorded: a step whose `step_pictures` row could not be written
  (`BASIS-PICTURE-004`, in the worker's log only), a gather or capture that ran before
  EVAL_REPORT 170, a gather that read no lidar (no walk), or `STEP_PICTURES` off. The trace lists
  the rows there are; it does not know which pictures there should have been.
* The rows of each revision's outputs (rooms, components, assets): their changes appear as
  events; the rows themselves are not listed or compared.
* The individual steps of a gather or a capture written before EVAL_REPORT 167: their workers
  recorded no step events then (each such gather or capture is a gap).
* An attempt written before EVAL_REPORT 167 that started and never ended in attempt 2 or later:
  `activity_results` keeps one row a step and a retry does not reset it. Since 167 every attempt
  writes its `activity.started` row before it runs. An attempt killed before that row was
  written (between Temporal handing it to the worker and the row's commit) leaves nothing.
* A request id is the API's `X-Request-Id`: the API makes one for each request unless the
  client sends its own (a valid one is kept, so a client that reuses an id joins two requests
  under it).
* A cancellation from Temporal's own UI or command line, and the `cancel_study` signal, name no
  request: what they cause reads origin `system`.
* A request's id reaches what it caused; what a request read is not recorded (only what it
  wrote or paid for).

A `seq` hole cannot tell a rolled-back write from a deleted row; the events table refuses
updates and deletes (`forbid_mutation()`), which is what makes a deletion unlikely, not this
trace.

## 10. What caused each row: the request id end to end (EVAL_REPORT 166)

One id ties an engineer's request to everything it caused: the API's request id
(`X-Request-Id`, which `RequestIdMiddleware` makes or accepts and which every API log line,
problem response and API-written event already carried). Since migration `0044_trace_ids` and
the workflow patch `request-origin-v1` it is carried on:

| Where | How |
|---|---|
| a run's start | `POST .../start`, `.../restart`, `.../reopen`, `.../revisions/{n}/restore` put the request id and the signed-in user in the workflow's input (`request_id`, `requested_by`); `run.started` carries the id and `detail.origin` `api`, `detail.requested_by` |
| a decision | the review route writes the request id into the outbox message; the relay puts it on the decision (`Decision.request_id`); from the moment the workflow takes the decision, what it schedules carries that request and the reviewer |
| a retry | `POST .../retry` sends the request in the `retry` update's argument; the stage that runs again carries it |
| a cancel | `POST .../cancel` sends the request in the cancellation's reason (JSON `{reason, request_id, user_id}`); the run's end carries it |
| every step | the workflow writes the current origin into a header of each activity it schedules (`basis-origin`, Temporal's context-propagation pattern); the worker's interceptor binds `request_id`, `user_id` and `origin` into the log context for the attempt, so its log lines, the events it writes (`request_id`) and its end row (`detail.origin`, `detail.requested_by`) carry them |
| every call | `llm_calls.api_request_id` and `llm_calls.user_id`: from the log context where the call is made, in an activity or in an API request (a site item's draft, an object prompt) |
| every event and call | `org_id`: the study's firm, set by the database on insert (`org_id_from_study()`), backfilled for the rows written before |

A photo still being analysed in the background for the start keeps the start's request after an
approval moves the study on: the origin is a context variable, which each task copies when it is
created. The run's end (`run.ended`) carries the latest request the run acted on: the last
decision, a retry or the cancellation. A run no request started (a test, a script) says so:
`origin` `system`, no id, and no gap. A cancellation from Temporal's own tools and the
`cancel_study` signal are `system`.

Who an entry names: a step stays `system` (the worker ran it) with the request in `request_id`
and the user in `detail.requested_by`; a paid call that names a user reads as that engineer's
(the money was spent on their request), and the trace nests a call the API made under the first
event of its request (`attached_by` `request`).

An execution that was already running when the patch was deployed carries no origin to the
end: its new rows read as missing, not as `system`, which would be a false claim
(`tests/lifecycle/test_versioning.py` replays every recorded history and checks that no
activity of an execution recorded before the patch gets the header).

`requests` lists each request id on the trace, in order of its first entry:

| Member | |
|---|---|
| `request_id` | the id |
| `user_ids` | the users its entries name (an engineer's action, a call, a run's `requested_by`) |
| `first_seq`, `last_seq`, `first_at` | its first and last entry, and when it began |
| `events`, `steps`, `calls`, `cost_usd` | what it reached: its other entries, the step attempts and paid calls it caused, and what they cost |
| `runs_started` | the runs (`runs.id`) it started |

A row written before the change is not filled in: there is nothing to fill it from. It still
reads as missing (`action_without_request_id`, `step_without_request_id`,
`call_without_request_id`, `call_without_user`, `run_origin_unknown`, and `event_without_actor`
for an applied correction that named no engineer), so the gaps close on new rows only. The firm
is the exception: `org_id` is the study's, which every old row has, so the migration filled it.

The run's version (`runs.workflow_version`, `run_version_unknown`) is the `GIT_SHA` the build was
given. A local stack started from a checkout without `GIT_SHA` now reads it from the checkout
(`<sha>`, or `<sha>-dirty` when `basis/` has uncommitted changes); a run recorded before still
reads `unknown`.

## 11. Every attempt of a model call (EVAL_REPORT 168)

One model call can send several requests: the provider retries a 429 or a 5xx once on the same
host, and the pool then sends the call to the other host of the same model. Until EVAL_REPORT
168 the ledger kept one row for the call, and only when it answered or failed after reaching the
model: a retried or fallen-back attempt, a failure that reported no usage (a 429, a 5xx, a
timeout, a refused request, a bad key) and a call cancelled in flight wrote nothing.

Since 168 (`LLM_LEDGER_ATTEMPTS`, on by default; `basis.llm.attempts`) every attempt is a row,
the way OpenTelemetry's HTTP conventions make every attempt a span:

| Column | |
|---|---|
| `logical_call_id` | the model call; every attempt of it carries the same id |
| `call_attempt` | the attempt's number, from 1 |
| `followed_by` | `retry` (the same host, after a wait) or `fallback` (the other host); null on the row of how the call ended |
| `status` | `ok`, `error`, or `cancelled` (the caller cancelled it: a deadline, an activity Temporal cancelled) |
| `error_kind` | `rate_limited`, `server_error`, `unavailable`, `timeout`, `connection`, `bad_response`, `refusal`, `rejected`, `config`, `not_configured`, `account`, `provider_error`, `cancelled`, `internal` |
| `http_status` | the status the provider answered with, where one came back |
| `developer_only` | the provider reported no usage for this failed attempt: its cost is 0 (the database refuses any other) and no firm-facing read shows it |

The trace's `detail.usage_reported` is false on a developer-only row: its cost of 0 is what is
known, not a proof that nothing was billed (no provider statement was found on whether a
request that failed or timed out on our side is billed; EVAL_REPORT 168.1). A failure that answered (a refusal, invalid JSON, a
truncated answer) reports usage, is priced and charged as before, and is shown to the firm as
before.

The checks: the rows of one `logical_call_id` must be numbered 1 to n with no hole, and exactly
one of them, the last, has no `followed_by`; anything else is a gap (`call_attempt_missing`,
`call_final_missing`, `call_attempts_inconsistent`). A row with no `logical_call_id` of kind
`chat` was recorded as the whole call and is a gap of its own (`call_attempts_not_recorded`):
the trace never reads such a call as complete. Who writes a row: the provider writes the attempt
it retries, the pool the attempt it falls back from, the caller (`call_model`, the classifier's
loop) the last one. A row that carries money is written as before (its write failing fails the
call); a developer-only row is written best effort, and a write that fails leaves a hole the
checks above report.

What a firm sees is unchanged: `GET .../spend`, `.../calls` and the export leave developer-only
rows out, and the budget's sum over every row is the same as the firm's total because those
rows cost 0.
## 12. A picture of every step (`step_pictures`, EVAL_REPORT 170)

Every measuring step keeps its original input and a picture of what it produced, as evidence
for Basis developers and operators (never shown to a firm; provider names only here). One table,
`step_pictures`, indexes them all; a row is written once and never changed.

| Source | Step (`step`) and label | What is kept |
|---|---|---|
| `lidar` | `pin`, `area read`, `all dots`, `roof dots`, `outline`, `side slice`, `on the photo` (labels `01-pin` to `07-on-the-photo`) | the gather's lidar walk, one JPEG a step: the pin on the aerial, the box read, every dot by height, the roof dots, the outline and the walls with each side's length, a side slice across the ridge with the heights, and the drafts on the photo |
| `lidar` | `points` | the raw dots read, every one with its height, class and echo (`.npz`; `STEP_PICTURES_LIDAR_POINTS`) |
| `capture` | the view's kind (`aerial`, `oblique`, `history`, `street`); labels `<view>`, `<view>.full`, `<view>.status` | each stored view (indexed, not copied); when the view is the clean crop, the full screenshot before the crop, with the viewer's panels (`<view>.full.png`); the status strip each view's date was read from (indexed) |
| `capture` | `ruler`, label `terrain` | the terrain reading's screenshot, with the measuring line and its panel on it (`ruler/terrain.png`) |
| `capture` | `evidence`, label the code | the page a failed capture left (indexed) |
| `photo` | `original` | the photo the marks were drawn on (the upload, indexed) |
| `photo` | `marks drawn`, `marks changed` | the photo with every counted mark and its number, the counts by label in the caption: when the localizer drew them, and after each engineer change (add, delete, Not counted, counted again) |

A row is `saved` (its `uri`, `sha256`, `bytes`, and the size in pixels for an image) or
`missing` (its `code` and why in `detail.error`): a picture whose drawing failed
(`BASIS-PICTURE-001`), whose store failed (`-002`) or whose input was not there (`-003`, for
example the capture's ruler when the viewer gave no reading). A missing picture never fails the
study, the gather or the capture: it is a `picture_not_saved` gap on the trace. A picture's own
file is checked like any stored file (section 4.5): a file deleted or changed after it was
written is `missing` or `mismatch`; the retention purge's deletion is `purged`.

Pictures are drawn on a worker thread, never on the event loop. `STEP_PICTURES` (on) keeps
them; off, nothing is drawn or stored and the steps run as before.

