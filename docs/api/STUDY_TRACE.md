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
(docs/api/STUDY_RESULT.md). Those are unchanged.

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
```

| Option | |
|---|---|
| `--verify` | open every stored file the trace names and compare it with its recorded sha256 |
| `--payloads` | inline each call's stored request and response in the document (implies `--verify`) |
| `--max-payload-bytes N`, `--max-total-payload-bytes N` | the caps on inlined content: 256 KiB a file and 32 MiB in all by default |
| `--out FILE` | write the whole document as one JSON file |
| `--follow` | print each new entry once as it appears, reading again every `--interval` seconds (2 by default, by `study_events.seq` and new `llm_calls`), until the study waits at a review gate or ends and a read brings nothing new; then the totals, problems, gaps and verdict |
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
| `parent_seq`, `depth` | the step attempt a call is nested under and 1; null and 0 at the top level |
| `at` | when it began (section 4.3) |
| `recorded_at` | when its row was written |
| `kind` | one of the kinds below |
| `name` | an event's type (`review.decided`); a step's activity id (`analyze_photo:<document id>:r1`); a call's operation and requested model (`chat <model>`); `<table>.row` for a row no event stands for |
| `actor` | `{type, user_id, display}`: `engineer`, `operator`, `model` or `system`; the person's display name (else email) when one acted |
| `org_id`, `study_id` | the firm and the study, on every entry |
| `stage`, `revision` | as the row carries them |
| `run` | `{id, run_id}`: the `runs` row and Temporal's run id, where the row names an execution |
| `step` | `{activity, activity_id, attempt}` on a step attempt and on a call |
| `duration_ms` | a step attempt's duration, a call's elapsed time, a stage visit's length, a gather's or capture's started-to-finished time |
| `status` | `ok`, `error`, `cancelled`, `open` (started, no end recorded), or null when the row says nothing about an outcome |
| `code` | the row's `BASIS-<AREA>-<nnn>` code |
| `request_id` | the API request that wrote the row (never a provider's request id, which is `detail.provider_request_id`) |
| `ids` | `source` (the table) and `id` (the row), and what it links to: `event_seq`, `entity_type`, `entity_id`, `document_id`, `review_id`, `correction_id`, `signature_id`, `client_error_id`, `gather_id`, `capture_id`, `call_id`, `parent_id`, `idempotency_key` |
| `detail` | the row's own facts (below) |

### 4.1 Kinds, and where each comes from

Every `study_events` row is exactly one entry. A row of another table that an event stands for
is carried on that event's entry and gets no entry of its own; a row no event stands for gets
one (`<table>.row`) and is a gap.

| `kind` | From | `detail` |
|---|---|---|
| `run` | `run.started`, `run.ended` | `outcome` on the end |
| `stage` | `stage.entered`, `stage.failed`, `gate.opened` | on `stage.entered`: `visit` `{left_at, gate_opened_at, decided_at, decision, review_wait_ms, step_attempts}` |
| `step` | `activity.completed`, `activity.failed`, `activity.cancelled` (one entry an attempt); an `activity_results` row with no end row (`status` `open`) | `event`, `error`, `worker_started_at`, `calls` (the attempt's calls summed); for an open one `result_status`, `age_ms` |
| `model_call` | an `llm_calls` row of kind `chat` | the ledger's columns (section 4.4), `files`, `attached_by` or `unattached` |
| `external_call` | an `llm_calls` row of another kind (document analysis, localization) | as a model call, with `quantity`, `unit`, `unit_price_usd` |
| `user_action` | an event an engineer caused (`study.created`, `review.decided`, `correction.recorded`, `entity.corrected`, ...) | the event's `detail`, `before`, `after` |
| `operator_action` | an event an operator caused (`operator.document_accessed`, `operator.trace_accessed`) | the event's `detail` |
| `model_change` | an event the model caused (a row it wrote or changed) | the event's `detail`, `before`, `after` |
| `system` | any other event | the event's `detail` |
| `input` | `document.uploaded` | `document` `{kind, filename, content_type, bytes, sha256, uri}`, `files` |
| `output` | `export.written` | `uri`, `sha256`, `assets_csv`, `report`, `files` |
| `signature` | `report.signed` and the other signing events | `signature` (the `report_signatures` row), `files` |
| `gather` | `geo.*` events | on the last one: `gather` `{status, code, reason, pin_version, sources, started_at, finished_at}` (never the coordinates) |
| `capture` | `capture.*` events | on the last one: `capture` `{status, code, reason, views, started_at, finished_at}` |
| `alert` | an `alerts` row | `kind`, `key`, `payload` |
| `client_error` | `client.error` and the `client_errors` row | `kind`, `screen`, `route`, `http_status`, `failed_request_id` |

An event type the builder has never seen still gets its entry, with the kind its actor gives it.

### 4.2 Which step a call belongs to

A call is nested under a step attempt only when that can be proved from the rows. It is, when
exactly one attempt fits all of: the same run (`llm_calls.run_id` is the `runs` row whose
Temporal run id the attempt's end row carries), the same activity name, the same attempt
number, and the call's row written inside the attempt's window (from the end row's time minus
its duration, to the end row's time). A step that started and has no end row is a candidate
from its start on. When several attempts fit (the same activity running for several photos at
once), the one whose activity id contains the call's entity id is taken, if it is the only one.
`detail.attached_by` says which (`window` or `entity`). Otherwise the call stays at the top
level, `detail.unattached` says why, and it is a `call_unattached` gap. A call is never
attached by a guess.

### 4.3 Time and order

`at` and `recorded_at` are the database clock. A step attempt's and a call's `at` is its row's
time minus its measured duration (the row is written when the work ends); the worker's own
start is `detail.worker_started_at`. Entries are ordered by `at`, then by the rows' own order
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
| `error` | `error.type` |
| `request_uri`, `response_uri` | the content references (`gen_ai.input.messages_ref`, `gen_ai.output.messages_ref`); the content itself is opt-in there and `payloads` here |

Also on a call: `prompt_name`, `prompt_version`, `prompt_sha256`, `reasoning_effort`,
`cost_usd`, `price_row`, `pricing_version`, `latency_ms`, `elapsed_ms`, `image_count`,
`image_bytes`, `build_sha`, `request_sha256`, `response_sha256`. No trace or span ids are
stored: a study is one trace (its id), and an entry's `ids.id` is its span.

### 4.5 Stored files

An entry that names stored files lists them in `detail.files`: `{role, uri, sha256, check}`,
with `bytes` and, on a mismatch, `actual_sha256`. `role` is `request`, `response`, `export`,
`assets_csv`, `report:<name>`, `signed_report` or `upload`. `check`:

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
`model_calls`, `external_calls`, `call_errors`, `input_tokens`, `output_tokens`,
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
| `step_open` | a step was started (`activity_results`) and no end is recorded: it is running now, or the worker stopped mid-attempt |
| `step_end_not_recorded` | `activity_results` says the step ended and the timeline has no end row for it |
| `step_attempt_missing` | a later attempt of a step is recorded and an earlier one is not |
| `step_without_timing` | an attempt's end row has no start or no duration |
| `run_open` | a run has no end: in progress, or it ended without `run.ended` |
| `run_record_mismatch` | the `runs` table and the run events disagree |
| `run_version_unknown` | the run's workflow version was not recorded |
| `stage_without_steps` | the study entered a processing stage and no step attempt began while it was there |
| `call_unattached` | a paid call belongs to no recorded step attempt |
| `call_payload_not_stored` | a call's row has no stored request or no stored response |
| `files_not_checked` | stored files the trace names were not opened |
| `file_missing` | a stored file is not in storage |
| `file_hash_mismatch` | a stored file's bytes no longer match the sha256 recorded when it was written (a call's request or response, the export, a report file, the signed report, an upload) |
| `file_unreadable` | a stored file could not be read |
| `files_purged` | the retention purge deleted the study's uploads and call payloads (the exports are kept, and still checked) |
| `event_seq_hole` | between two of the study's events, `seq` values belong to no row of any study: a write that rolled back, or a deleted row |
| `event_out_of_order` | `seq` and the recorded time disagree about which of two events came first |
| `event_without_actor` | an event is attributed to a person and names no user |
| `action_without_request_id` | an engineer's action carries no request id |
| `row_without_event` | a row (document, review, correction, signature, gather, capture, browser error) has no timeline event that stands for it |
| `event_row_missing` | an event names a row its table does not hold |
| `gather_open`, `capture_open` | a gather or capture has not finished |
| `worker_steps_not_recorded` | a gather or capture is recorded as requested, started and finished only: its worker writes no step events |
| `quiet_range` | nothing was recorded for more than 2 minutes while the study was in a processing stage, or is processing now |

| Problem | |
|---|---|
| `study_failed`, `study_stalled` | the study's state |
| `run_not_completed` | a run ended with an outcome other than completed |
| `stage_failed` | a stage failed |
| `step_failed`, `step_cancelled` | a step attempt failed or was cancelled (not open once a later attempt of the step completed) |
| `call_failed` | a paid call ended in an error (not open once its step attempt completed) |
| `corrections_refused` | a rejection's corrections were refused |
| `gather_failed`, `gather_source_failed` | a gather failed, or one of its public sources did |
| `capture_failed`, `capture_part_failed` | a capture failed, or a part of it did |
| `client_error` | a user hit an error in the browser on this study |
| `alert` | an operator alert was raised for the study |

## 7. An example (test data)

The console view of the test suite's small study with five things broken on purpose: a step
whose first attempt failed and whose retry worked, a step that started and never ended, a paid
call made outside any step, a stored answer deleted from storage, and a gather that failed.

```text
study     c0768cff-f714-43ff-ad7d-344f74ae82da  Harbor House
firm      0c677a50-7c24-4bcc-919e-15861ed44310  Acme Engineering
created   2026-12-01T12:00:00+00:00 by Ada (128cd355-9d68-406b-987d-07d9b40253f1)
state     completed at completed, revision 1
run       4159ab84-e82f-4c42-ab92-8d5cfc118e30  temporal temporal-1  2026-12-01T12:00:01+00:00 to 2026-12-01T12:03:20+00:00  completed  version v1

TIME (UTC)                    +ELAPSED  KIND            NAME                                           WHO     ATT  DURATION  TOKENS IN/OUT  COST USD  STATUS
2026-12-01 12:00:00.000  +00:00:00.000  user_action     study.created                                  Ada       -         -              -         -  -
2026-12-01 12:00:00.500  +00:00:00.500  input           document.uploaded                              Ada       -         -              -         -  -
2026-12-01 12:00:01.000  +00:00:01.000  run             run.started                                    system    -         -              -         -  -
2026-12-01 12:00:02.000  +00:00:02.000  stage           stage.entered extracting r1                    system    -    18.00s              -         -  -
2026-12-01 12:00:03.000  +00:00:03.000  step            analyze_photo:a22e1b21:r1                      system    1    10.00s       1000/100    0.0125  ok
2026-12-01 12:00:07.000  +00:00:07.000  model_call        chat gpt-test photo_countables/v3            system    1     2.00s       1000/100    0.0125  ok
2026-12-01 12:01:00.000  +00:01:00.000  user_action     review.decided                                 Ada       -         -              -         -  -
2026-12-01 12:01:02.500  +00:01:02.500  external_call   [unattached] localization gpt-test             system    1     2.00s              -    0.0007  ok
2026-12-01 12:01:03.000  +00:01:03.000  step            measure_rooms:r1                               system    1     1.00s              -         -  error BASIS-PROVIDER-007
2026-12-01 12:01:05.000  +00:01:05.000  step            measure_rooms:r1                               system    2     2.00s              -         -  ok
2026-12-01 12:01:08.000  +00:01:08.000  step            price_assets:r1                                system    -         -              -         -  open
2026-12-01 12:02:31.000  +00:02:31.000  gather          geo.failed                                     system    -    20.00s              -         -  error BASIS-GEO-009
...

PROBLEMS (what the rows say went wrong): 2 (1 open)
  step_failed: 1 (0 open). A step attempt failed.
       #14  resolved  measure_rooms:r1 attempt 1 failed with BASIS-PROVIDER-007 (ProviderUnavailable: [BASIS-PROVIDER-007] 503); attempt 2 completed
  gather_failed: 1 (1 open). A gather of the public records failed.
       #23  open      gather 32219b24 failed with BASIS-GEO-009: the parcel layer did not answer

GAPS (what this trace cannot show, or what does not add up): 5 (5 open)
  step_open: 1 (1 open). A step was started and no end is recorded for it: it is running now, or the worker stopped mid-attempt.
       #17  open      price_assets:r1 was started at 2026-12-01T12:01:08+00:00 and has no end row 3532000 ms later
  call_unattached: 1 (1 open). A paid call belongs to no recorded step attempt.
       #13  open      call cd28b8dd: the call names no run: it was made outside a workflow step (site_draft)
  file_missing: 1 (1 open). A stored file the trace names is not in storage.
        #7  open      response gs://basis-test/studies/c0768cff/llm/95cb5c55.response.json is not in storage
  worker_steps_not_recorded: 2 (2 open). A gather or capture is recorded as requested, started and finished only: ...
       #23  open      gather 32219b24: no step events between its start and its end
       #25  open      capture 97209f60: no step events between its start and its end

NOT CHECKED (no gap above does not mean these are fine)
  - Whether any recorded value is right: the trace shows what was recorded, not whether a model's answer, a quantity or a dollar figure is correct.
  ...

VERDICT  NOT COMPLETE: 5 open gaps. NOT HEALTHY: 1 open problem.
```

The call on line 7 of that list, as the document holds it (shortened):

```json
{"seq": 7, "parent_seq": 6, "depth": 1,
 "at": "2026-12-01T12:00:07+00:00", "recorded_at": "2026-12-01T12:00:09+00:00",
 "kind": "model_call", "name": "chat gpt-test",
 "actor": {"type": "system", "user_id": null, "display": null},
 "org_id": "0c677a50-...", "study_id": "c0768cff-...", "stage": "extracting", "revision": 1,
 "run": {"id": "4159ab84-...", "run_id": "temporal-1"},
 "step": {"activity": "analyze_photo", "activity_id": "analyze_photo:a22e1b21-...:r1", "attempt": 1},
 "duration_ms": 2000, "status": "ok", "code": null, "request_id": null,
 "ids": {"source": "llm_calls", "id": "95cb5c55-...", "call_id": "95cb5c55-...",
         "entity_type": "photo", "entity_id": "a22e1b21-...", "parent_id": "507fa9ea-..."},
 "detail": {"kind": "chat", "provider": "openai", "requested_model": "gpt-test",
            "model": "gpt-test-2026", "prompt_version": "photo_countables/v3",
            "input_tokens": 1000, "output_tokens": 100, "cost_usd": "0.012500",
            "latency_ms": 2000, "finish_reason": "stop", "attached_by": "window",
            "request_uri": "gs://basis-test/studies/c0768cff-.../llm/95cb5c55-....request.json",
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
* Provider calls that failed before a ledger row was written: a call with no `llm_calls` row
  leaves nothing to count.
* What the firm's users read: opening a screen or downloading a file is not recorded. Running
  the command is not recorded either (it cannot write); the route's opens are.
* The API's request log, the workers' log lines and Temporal's own history (timeouts, signals,
  the retries Temporal scheduled).
* That a stored request is what was sent: a matching sha256 proves the stored bytes are
  unchanged since they were written, not that they are what the provider received.
* The firm's own history (`org_events`: invitations, roles, the report profile) and the gate
  drafts.
* The rows of each revision's outputs (rooms, components, assets): their changes appear as
  events; the rows themselves are not listed or compared.
* The individual steps of a gather or a capture: their workers record no step events.
* A retry that started and never ended: `activity_results` keeps one row a step and a retry
  does not reset it, so a worker killed in attempt 2 or later leaves no row of its own (the
  earlier failed or cancelled attempt stays an open problem). A step killed before it claimed
  its row leaves nothing either.
* The firm is read through `studies.org_id`: `study_events` and `llm_calls` have no `org_id`
  column of their own.
* The API request id is not carried into the workflow: a step or a call cannot be tied to the
  request that started the run.

A `seq` hole cannot tell a rolled-back write from a deleted row; the events table refuses
updates and deletes (`forbid_mutation()`), which is what makes a deletion unlikely, not this
trace.
