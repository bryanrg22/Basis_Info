<!-- Bryan reads the top half; keep it short, plain and visual. One change per pull request.
     No jargon above the fold, numbers over adjectives, short bullets, no attribution lines,
     no AI credits. Everything technical goes in the folded "Details" block at the end.
     Private pictures (a client's house, a study's photos or figures) never go here.
     A technical word is either explained in a few plain words where it first appears
     ("lidar: a public laser scan of the ground and buildings, flown by government planes") or
     left out. docs/DEVELOPING.md section 9 explains each part. -->

## The problem

Two or three sentences in everyday words: what was wrong or missing, as an engineer or a
customer would notice it.

## What it changes in Basis

The impact on the product: what the engineer sees or does differently, what gets more accurate
or faster in the report, or what we (Basis) can now see or fix.

## Where it fits

The project this belongs to and which step of it, for example "Better measurements (Google
Earth and public 3D scans): step 2 of 4, filling in houses the first scans miss". Say what the
step before was and what comes next.

## What changes

One plain sentence: what an engineer (or Basis) gets after this that it did not have before.

## Before and after

| | Before | After |
|---|---|---|
| The thing that changed | how it was | how it is now |

Show it, do not describe it: a screenshot, a short excerpt of real output before and after, or
a chart. A Mermaid block renders on GitHub, for example:

```mermaid
xychart-beta
    title "Seconds to download a 80 MB lidar tile"
    x-axis ["1 connection", "8 connections"]
    y-axis "seconds" 0 --> 700
    bar [687, 188]
```

## What was measured

- 3 to 5 bullets, each one number and what it means ("11 of 15 houses finish in time, was 4").
- A chart when there is more than one number to compare.
- "Nothing measured" and why, when that is the case.

## Is it safe

- What the tests prove, in a line or two.
- What was broken on purpose, and whether it was caught ("38 of 38 caught").
- CI green; anything that must be done in order to ship it (a deploy order, a migration).

## Not checked

- Short bullets: what this does not cover or could not be tested.

<details>
<summary>Details for reviewers</summary>

### What changed, technically

- The behaviour, by area (API, workflow, activity, vision, classify, report, web).
- New or changed setting, with its default and the EVAL_REPORT section that chose it.
- New error codes (`BASIS-<AREA>-<nnn>`), routes, migration number, workflow patch name.
- EVAL_REPORT section, where the run records are (verification tree, run ids).

### Tests

- New test files and the invariant each protects (the same words as the LEDGER rows).
- Edge cases and races covered; the regression check that the existing path is unchanged.

### Gates

From `backEnd/`, provider keys unset: `ruff check .`, `ruff format --check .`, `mypy`,
`python -m basis.errors.catalogue --check`, `python -m basis.api.openapi --check`,
`python -m evals.freeze_rule_fingerprints --check`, unit suite, integration and slow suite,
`node --test web/tests/*.test.cjs` when `web/` changed, `python3 tooling/check_no_client_data.py --ci`.
State each result (counts, duration) or why one was skipped.

### Checklist

- [ ] Research the standard first: the design cites what the established work does.
- [ ] Every number is recorded (EVAL_REPORT section, LEDGER rows, verification tree).
- [ ] Docs updated: `docs/api/*.md` and `openapi.json` for routes, `ERROR_CODES.md` for codes,
      `README.md` or `docs/DEVELOPING.md` where behaviour or process changed.
- [ ] No client data, no secrets, no provider name in customer-facing text.
- [ ] No paid run and no cloud change without approval recorded in the PR.
- [ ] EVAL_REPORT section number and migration number checked against open PRs.

</details>
