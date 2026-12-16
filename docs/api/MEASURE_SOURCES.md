# Which sources a study's outside measurements stand on (`GET /v1/ops/measure-sources`)

For the platform operators' question across every firm: which houses used the lidar, which did
not and why, which have property captures and saved street views, and how many of the outside
rows stand on a lidar draft. One row a study, read from what the tables already hold; nothing
is stored and no file is opened (EVAL_REPORT 161).

The same facts for one study are on its own records: the gather on
`GET /v1/studies/{id}/property/public` (docs/api/PUBLIC_GEO.md), the gather's outcome on the
`geo.completed` timeline event (docs/api/TIMELINE_AND_AUDIT.md), and each row's source on
`GET .../assets` (`takeoff.inputs`, docs/api/MEASURE_DRAFTS.md).

## 1. Who

Platform operators only: a verified token whose uid is in `OPS_OPERATOR_UIDS`
(`basis.api.operators.require_operator`, as for `GET /v1/ops/geo-incidents`). A firm role,
owner included, never grants it: 403 `not-operator` (`BASIS-API-043`). 401 without a token.

## 2. The request

`GET /v1/ops/measure-sources?limit=50&cursor=...&org_id=...`

| Parameter | |
|---|---|
| `limit` | studies per page, 1 to 100, default 50 |
| `cursor` | the previous page's `next_cursor` (opaque); a value this list did not issue is 422 `invalid-cursor` (`BASIS-API-030`) |
| `org_id` | only this firm's studies; an unknown firm is an empty page |

Studies newest first (by when the study was created, then its id), archived ones included.
`next_cursor` continues with older studies and is null on the last page. A `limit` or `org_id`
that is not valid is 422.

## 3. A row

```json
{"study_id": "...", "property_name": "Elm house", "status": "waiting_review", "revision": 1,
 "created_at": "2026-12-01T12:00:00Z", "org_id": "...", "firm_name": "Acme Engineering",
 "pin": {"placed": true, "confirmed": true, "check": "on_building", "check_code": null},
 "gathers": 2,
 "gather": {"id": "...", "status": "succeeded", "code": "BASIS-GEO-014",
            "requested_at": "...", "finished_at": "...", "stale": false,
            "lidar": {"outcome": "used", "source": "us-3dep-lidar", "project": "IA_Test_2020",
                      "year": 2020, "code": null, "shell": "refused",
                      "shell_code": "BASIS-GEO-017", "footprint_on_record": true,
                      "settings": {"GEO_LIDAR": true, "GEO_LIDAR_FALLBACK": "noaa", "...": "..."}}},
 "captures": 3, "captures_succeeded": 2, "saved_street_views": 2,
 "exterior": {"rows": 4, "from_lidar_draft": 3, "drafts_unverified": 1, "not_drafted": 1,
              "reasons": [{"reason": "no walls drafted (BASIS-GEO-017)",
                           "code": "BASIS-MEASURE-004", "rows": 1}]}}
```

| Member | Meaning |
|---|---|
| `study_id`, `property_name`, `status`, `revision`, `created_at`, `org_id`, `firm_name` | the study and its firm, as `GET /v1/ops/studies/{id}/documents` names them. `revision` is the current one: the rows counted |
| `pin` | null when the study has no pin. `placed`: it has a point, not an address alone. `confirmed`: the engineer confirmed it is on the building (nothing is measured before that). `check`, `check_code`: the typed-address check of the search's point (`CAPTURE_PIN_CHECK`, docs/api/PROPERTY_CAPTURE.md): `on_building`, `moved`, `refused` or `unchecked`; null when nothing checked this point |
| `gathers` | how many gathers of the public records the study has, any status |
| `gather` | the newest gather by when it was asked for, whatever its status (the one `GET .../property/public` shows); null when there is none. `stale`: gathered more than 1 m from the pin's current point |
| `gather.lidar` | null until the gather has succeeded. Then the lidar outcome, the member the `geo.completed` event carries (docs/api/TIMELINE_AND_AUDIT.md): `outcome` `used` / `none` / `failed` / `off`, `source`, `project`, `year`, `code`, `shell` `drafted` / `refused` / `unread` / `off`, `shell_code` (the first part the shell refused), `footprint_on_record` |
| `gather.lidar.captured` | when the survey was captured, as its lidar record stores it (`GEO_SOURCE_DATES`, EVAL_REPORT 178): `start`, `end`, `precision` `day` / `range` / `year` / `unknown`, `how` `data` / `published` / `name` / `unknown`, `note` (docs/api/PUBLIC_GEO.md). Null for a gather made without it, with no lidar, or whose stored date cannot be read |
| `gather.lidar.settings` | the lidar settings the gather ran under, by setting name, as stored on its lidar record (docs/api/PUBLIC_GEO.md). Null for a gather made before they were stored and for a gather with no lidar record, whose `geo.completed` event carries them |
| `captures`, `captures_succeeded` | property captures of the study (docs/api/PROPERTY_CAPTURE.md): all, and those that finished |
| `saved_street_views` | street-level views the engineer saved |
| `exterior.rows` | the roof, siding and gutter rows of the current revision. A second row of a quantity measured once (quantity 0, naming the first) is not counted |
| `exterior.from_lidar_draft` | rows whose inputs keep a draft drawn from the lidar shell: still unverified, verified, or replaced by the engineer's own measurement (the record stays) |
| `exterior.drafts_unverified` | of those, the ones nobody has verified |
| `exterior.not_drafted`, `exterior.reasons` | rows the lidar did not draft, which keep the appraisal's formula, and why: `takeoff.inputs.draft_not_used` and `draft_not_used_code` as written, grouped, most rows first (the sentences and codes: docs/api/MEASURE_DRAFTS.md) |

A study priced with the exterior drafts off (`MEASURE_DRAFTS_EXTERIOR` false, or left unset on a
study that never asked for a gather: EVAL_REPORT 162) has rows with neither a draft nor a reason:
`rows` counts them and the other three are 0.

**The newest gather and the gather the drafts stand on.** The drafts stand on the newest
*succeeded* gather that *asked for the lidar* (docs/api/MEASURE_DRAFTS.md). `gather` here is the
newest of any status, so the two differ while a newer gather is queued, running or failed, or
when the newest one ran with `GEO_LIDAR` off. A drafted row names its own gather
(`takeoff.inputs.gather_id` on `GET .../assets`).

## 4. What is not in it

No address, owner name or coordinate: the pin and the gather are reported by what they are,
never by where. The study's name is the firm's own text, as on the other operator routes. No
photograph or document is opened, so nothing is written to a study's timeline; the API log has
one line a request ("operator listed measure sources", the count and the firm filter).

Not recorded anywhere, so not here (EVAL_REPORT 161.6): a Street View panorama the engineer
opened but did not save, a wall photo the measure tool refused, and the version of the code
that ran a gather or priced a row.

## 5. Cost

Seven queries a page whatever its size (the studies, the pins, the newest gathers, their
counts, the captures, the saved views, the outside takeoffs of the current revisions). The
whole of a gather's lidar record is read to summarize it; at 100 studies a page that is at most
100 records.
