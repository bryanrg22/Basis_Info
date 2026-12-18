"""``python -m evals.typed_address_more``: more typed addresses through the product's own search
and placement check, with the three further tiers on as they ship (EVAL_REPORT 196).

Sections 174, 177 and 195 rest on 30 addresses whose first pin came from a real typed search
(the capture's search of the line in the viewer). This harness adds houses that have never had
one, by the same method, and scores them with section 195's harness unchanged:

1. the product's capture is asked for each new address on a running local stack (a study,
   ``PUT .../property/pin`` with the typed line only, ``POST .../property/captures``), exactly
   as :mod:`evals.typed_address_runs` does; the capture searches the line, runs the placement
   check with the shipped tiers and stores where the search landed (``searched``) and what the
   check decided. No pin is confirmed and no gather is asked: only the pin is in question;
2. the searched point becomes the first pin of a case in section 177's format, and
   :mod:`evals.pin_tiers_together` runs the product's ``check_pin`` from it in its six setups,
   judged by its own frozen rule;
3. the live capture's decision is compared with the harness's ``shipped`` setup from the same
   point (the first time the three tiers are measured inside a live capture and by replay on the
   same addresses), and the counts are added to section 195's.

**Which houses, frozen before any capture** (:func:`choose`, ``freeze``): the houses of section
130's draw in draw order that section 140 labelled with an address on record (the same list
:func:`evals.typed_address_runs.private_addresses` gave section 174), less the 20 section 174
typed and less every house that already has a search pin (section 140's 29-house sample); the
first ``--n`` of what is left. Truth is section 140's labelled footprint, with section 182's
overhead label where the check alone refuses (section 195's rule, not restated here).

**The page loads.** One per address. Before each one the harness reads every local database's
``capture_navigations`` (each stack keeps its own ledger, so the product's governor sees only
its own) and waits or stops by :func:`may_load`: at most :data:`LOADS_PER_HOUR` in any hour and
:data:`LOADS_PER_DAY` in any 24 hours, all databases together, and :data:`GAP_S` between two
loads. A capture that ends or pauses on a block signal (:data:`basis.capture.signals.BLOCK_CODES`)
or with the breaker open stops the run at once (:func:`blocked`): nothing is retried and nothing
answers a challenge.

Stages, each resumable from its files under ``--out``: ``addresses``, ``freeze``, ``capture``
(the stack running), ``cases`` (writes ``source/`` for :mod:`evals.pin_tiers_together`),
``pictures`` (the search's pin and the check on the capture's straight-down view),
``report`` (after ``python -m evals.pin_tiers_together run --source177 OUT/source ...``).

Nothing paid: the stack runs with no model keys; the viewer is signed out. Private addresses,
points and pictures stay in ``--out``.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

COMPONENT: Final = "typed_address_more"
VERSION: Final = "v1"
#: The cases' set name in section 177's format; its group is ``typed_more:earth``.
SET: Final = "typed_more"
START: Final = "earth"
#: The run's own caps, tighter than the product's (6 an hour, 30 a day).
LOADS_PER_HOUR: Final = 5
LOADS_PER_DAY: Final = 30
#: Seconds between two page loads, and the random extra on top (neither fast nor regular).
GAP_S: Final = 12 * 60.0
GAP_JITTER_S: Final = 120.0
POLL_S: Final = 20.0
#: A capture that has not finished by then is recorded as unfinished and the run stops.
CAPTURE_BUDGET_S: Final = 30 * 60.0
HOUR: Final = timedelta(hours=1)
DAY: Final = timedelta(days=1)
#: The members a live check and a replayed one must share to be the same decision
#: (:data:`evals.pin_tiers_together.DECISION`).
DECISION: Final = ("status", "by", "code", "point", "outline")


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _now() -> datetime:
    return datetime.now(UTC)


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


# ------------------------------------------------------------------ which houses


def choose(
    in_order: Sequence[str], typed_before: Sequence[str], searched_before: Sequence[str], n: int
) -> list[str]:
    """The first ``n`` ids of ``in_order`` (the draw's order) that no earlier section typed and
    that have no search pin yet. The order is never changed and nothing is picked by hand."""
    used = set(typed_before) | set(searched_before)
    out: list[str] = []
    for hid in in_order:
        if hid in used or hid in out:
            continue
        out.append(hid)
        if len(out) >= n:
            break
    return out


def lines_digest(rows: Sequence[Mapping[str, Any]]) -> str:
    """One hash over the chosen ids and their typed lines, in order: what ``freeze`` pins."""
    h = hashlib.sha256()
    for row in rows:
        h.update(f"{row['id']}\t{row['line']}\n".encode())
    return h.hexdigest()


def run_addresses(args: argparse.Namespace) -> int:
    from evals import typed_address_runs as tar

    before = [r["id"] for r in _read(args.typed / "addresses.json") if r["kind"] == "private"]
    cases = [c for c in _read(args.source177 / "cases.json") if c["set"] == "s140"]
    labelled = {c["id"] for c in cases}
    searched = [c["id"] for c in cases if START in c["starts"]]
    census = _read(args.source177 / "census.json")
    # The list is read only as far as the choice needs (the draw's later houses are kept in
    # another run's folder): a longer read never changes the first n chosen.
    want = len(before) + len(searched) + args.n
    while True:
        listed = tar.private_addresses(args.labels, args.coverage, want)
        # A house section 177 did not carry has no labelled case and no recorded Census answer.
        in_order = [
            r["id"] for r in listed if r["id"] in labelled and census.get(r["line"]) is not None
        ]
        chosen = choose(in_order, before, searched, args.n)
        if len(chosen) >= args.n or len(listed) < want:
            break
        want += args.n
    by_id = {r["id"]: r for r in listed}
    # The same list in the same order as section 174 read it, or nothing is chosen.
    if [r["id"] for r in listed[: len(before)]] != before:
        raise SystemExit("the draw's order is not the one section 174 typed its houses from")
    rows = [by_id[hid] for hid in chosen]
    _write(args.out / "addresses.json", rows)
    print(
        f"{len(rows)} addresses chosen of {len(in_order)} in order "
        f"({len(before)} typed before, {len(searched)} with a search pin): " + " ".join(chosen)
    )
    return 0


def _git_sha() -> str | None:
    try:
        got = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            cwd=Path(__file__).parent,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return got.stdout.strip()


def frozen_doc(rows: Sequence[Mapping[str, Any]], *, sha: str | None, at: str) -> dict[str, Any]:
    return {
        "frozen_at": at,
        "commit": sha,
        "ids": [r["id"] for r in rows],
        "lines_sha256": lines_digest(rows),
        "rule": (
            "section 130's draw in draw order, labelled with an address on record by section "
            "140 (evals.typed_address_runs.private_addresses), less section 174's 20 and every "
            "house with a search pin already (section 140's sample); the first n"
        ),
        "truth": (
            "section 140's labelled footprint; where the check alone refuses and section 182 "
            "labelled the house from its overhead sheet, that label"
        ),
        "scoring": "evals.pin_tiers_together.judge and summarize, unchanged (section 195)",
        "caps": {
            "loads_per_hour": LOADS_PER_HOUR,
            "loads_per_day": LOADS_PER_DAY,
            "gap_s": GAP_S,
            "counted_over": "every local database's capture_navigations",
        },
        "on_block": "stop at once; nothing retried",
    }


def run_freeze(args: argparse.Namespace) -> int:
    path = args.out / "frozen.json"
    if path.is_file():
        raise SystemExit(f"{path} exists: the choice is frozen once")
    rows = _read(args.out / "addresses.json")
    _write(path, frozen_doc(rows, sha=_git_sha(), at=_now().isoformat(timespec="seconds")))
    print("frozen:", len(rows), "addresses")
    return 0


def still_frozen(rows: Sequence[Mapping[str, Any]], frozen: Mapping[str, Any]) -> bool:
    """The addresses are the ones frozen: the same ids in the same order with the same lines."""
    return [r["id"] for r in rows] == list(frozen["ids"]) and lines_digest(rows) == frozen[
        "lines_sha256"
    ]


# ------------------------------------------------------------------ the caps


def may_load(
    loads: Sequence[datetime],
    now: datetime,
    *,
    per_hour: int = LOADS_PER_HOUR,
    per_day: int = LOADS_PER_DAY,
    gap_s: float = GAP_S,
) -> datetime | None:
    """None when one more page load may be made now; else the first moment it may. ``loads``
    are the load times of every ledger together, any order; one made at exactly the window's
    edge has aged out, as in :func:`basis.capture.governor.admit`."""
    times = sorted(loads)
    wait: list[datetime] = []
    for cap, window in ((per_hour, HOUR), (per_day, DAY)):
        inside = [t for t in times if t > now - window]
        if len(inside) >= cap:
            wait.append(inside[len(inside) - cap] + window)
    if times and (now - times[-1]).total_seconds() < gap_s:
        wait.append(times[-1] + timedelta(seconds=gap_s))
    return max(wait) if wait else None


async def ledger_loads(server_url: str, since: datetime) -> dict[str, list[datetime]]:
    """Every page load since ``since`` in every database of the local server that keeps the
    capture's ledger, by database. Read only."""
    import asyncpg

    from evals import typed_address_runs as tar

    base = tar._pg_url(server_url)
    root = base.rsplit("/", 1)[0]
    conn = await asyncpg.connect(base)
    try:
        names = [
            r["datname"]
            for r in await conn.fetch("select datname from pg_database where not datistemplate")
        ]
    finally:
        await conn.close()
    out: dict[str, list[datetime]] = {}
    for name in sorted(names):
        conn = await asyncpg.connect(f"{root}/{name}")
        try:
            if not await conn.fetchval("select to_regclass('public.capture_navigations')"):
                continue
            rows = await conn.fetch(
                "select created_at from capture_navigations "
                "where kind = 'load' and created_at > $1 order by created_at",
                since,
            )
        finally:
            await conn.close()
        if rows:
            out[name] = [r["created_at"] for r in rows]
    return out


# ------------------------------------------------------------------ capture


def blocked(capture: Mapping[str, Any]) -> str | None:
    """The code when a capture's last pause or failure is a block signal or the open breaker
    (the site said stop, or the product is waiting one out); None otherwise. A spent cap is not
    a block: the product waits for the window and goes on."""
    from basis.capture.signals import BLOCK_CODES
    from basis.errors.codes import E

    code = capture.get("code")
    if code in BLOCK_CODES or code == E.CAPTURE_BREAKER_OPEN:
        return str(code)
    return None


def kept_live(pin: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """What is kept of the pin a capture left: the check's decision in the harness's own
    members, and where the search landed."""
    check = (pin or {}).get("placement_check")
    if not check:
        return None
    building = check.get("building")
    return {
        "status": check.get("status"),
        "by": check.get("by"),
        "code": check.get("code"),
        "why": check.get("why"),
        "searched": check.get("searched"),
        "point": check.get("point"),
        "moved_m": check.get("moved_m"),
        "applied": check.get("applied"),
        "outline": None if building is None else building.get("outline"),
        "geocoder": check.get("geocoder"),
        "parcel": check.get("parcel"),
        "dwelling": check.get("dwelling"),
    }


async def capture_one(api: Any, row: Mapping[str, Any], state: dict[str, Any]) -> str | None:
    """One address through the product's capture: asked, polled to its end, the pin read.
    Returns the block code when the capture met a block signal (the caller stops), else None.
    The pin is not confirmed and no gather is asked."""
    from evals import typed_address_runs as tar

    if "capture_id" not in state:
        await tar._start(api, row, state)
    sid = state["study_id"]
    deadline = time.monotonic() + CAPTURE_BUDGET_S
    while True:
        r = await api.call("GET", f"/v1/studies/{sid}/property/captures/{state['capture_id']}")
        cap = r.json()
        state["capture_status"] = cap.get("status")
        state["capture_code"] = cap.get("code")
        code = blocked(cap)
        if code is not None:
            state["blocked"] = code
            state["capture"] = {k: cap.get(k) for k in ("status", "code", "message", "resume_at")}
            return code
        if cap.get("status") in tar.TERMINAL:
            break
        if time.monotonic() > deadline:
            state["unfinished"] = True
            return None
        await _pause(POLL_S)
    state["capture"] = {
        k: cap.get(k) for k in ("status", "code", "message", "started_at", "finished_at")
    }
    state["views"] = len(cap.get("views") or [])
    state["notes"] = [n.get("code") for n in cap.get("notes") or []]
    prop = (await api.call("GET", f"/v1/studies/{sid}/property")).json()
    state["pin_after_capture"] = prop.get("pin")
    state["live"] = kept_live(prop.get("pin"))
    state["done"] = True
    return None


async def run_capture(args: argparse.Namespace) -> int:
    from evals import typed_address_runs as tar

    rows = _read(args.out / "addresses.json")
    if not still_frozen(rows, _read(args.out / "frozen.json")):
        raise SystemExit("addresses.json is not what frozen.json froze")
    path = args.out / "captures.json"
    runs: dict[str, dict[str, Any]] = _read(path) if path.is_file() else {}
    stop_path = args.out / "stopped.json"
    if stop_path.is_file():
        raise SystemExit(f"{stop_path} exists: the run was stopped and is not resumed")
    email, password = tar._signin(args.signin)
    api = tar.Api(args.api, email, password)
    rng = random.Random()
    try:
        await api.join()
        for row in rows:
            state = runs.setdefault(row["id"], {})
            if state.get("done") or state.get("error") or state.get("unfinished"):
                continue
            if "capture_id" not in state:
                while True:
                    now = _now()
                    by_db = await ledger_loads(args.database_url, now - DAY)
                    loads = [t for times in by_db.values() for t in times]
                    until = may_load(loads, now)
                    if until is None:
                        break
                    wait = (until - now).total_seconds() + rng.uniform(0.0, GAP_JITTER_S)
                    if wait > args.max_wait_s:
                        _write(
                            stop_path,
                            {
                                "why": "the caps allow no more page loads within the wait",
                                "at": now.isoformat(timespec="seconds"),
                                "next_allowed": until.isoformat(timespec="seconds"),
                                "loads_24h": {k: len(v) for k, v in by_db.items()},
                            },
                        )
                        print("STOP caps", until.isoformat(timespec="seconds"), flush=True)
                        return 4
                    print(_now().isoformat(timespec="seconds"), "waiting", round(wait), flush=True)
                    await _pause(wait)
                state["loads_24h_before"] = {k: len(v) for k, v in by_db.items()}
            try:
                code = await capture_one(api, row, state)
            except Exception as exc:
                state["error"] = f"{type(exc).__name__}: {exc}"[:300]
                code = None
            _write(path, runs)
            live = state.get("live") or {}
            print(
                _now().isoformat(timespec="seconds"),
                row["id"],
                state.get("capture_status"),
                state.get("capture_code"),
                live.get("status"),
                live.get("by"),
                live.get("code"),
                state.get("error", ""),
                flush=True,
            )
            if code is not None or state.get("unfinished") or state.get("error"):
                # A block signal, a capture that never ended, or the API failing: stop here.
                _write(
                    stop_path,
                    {
                        "why": "block signal"
                        if code
                        else "capture unfinished"
                        if state.get("unfinished")
                        else "error",
                        "code": code,
                        "id": row["id"],
                        "at": _now().isoformat(timespec="seconds"),
                    },
                )
                print("STOP", code or state.get("error") or "unfinished", flush=True)
                return 3
    finally:
        await api.aclose()
        _write(path, runs)
    print("all addresses captured")
    return 0


# ------------------------------------------------------------------ cases


def cases_of(
    rows: Sequence[Mapping[str, Any]], runs: Mapping[str, Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The captured addresses as section 177's cases (``set`` :data:`SET`, first pin the
    search's point, truth the labelled footprint), and why each of the others is no case."""
    cases: list[dict[str, Any]] = []
    left: dict[str, str] = {}
    for row in rows:
        state = runs.get(row["id"]) or {}
        live = state.get("live") or {}
        searched = live.get("searched")
        if not state.get("done"):
            left[row["id"]] = "not captured"
            continue
        if searched is None:
            left[row["id"]] = "the capture placed no point"
            continue
        truth = row["truth"]
        cases.append(
            {
                "id": row["id"],
                "set": SET,
                "kind": row["kind"],
                "line": row["line"],
                "starts": {START: [float(searched[0]), float(searched[1])]},
                "truth": {"ring": truth["ring"], "point": None, "from_search": False},
                "state": truth.get("state"),
            }
        )
    return cases, left


def run_cases(args: argparse.Namespace) -> int:
    rows = _read(args.out / "addresses.json")
    cases, left = cases_of(rows, _read(args.out / "captures.json"))
    recorded = _read(args.source177 / "census.json")
    census = {c["line"]: recorded[c["line"]] for c in cases}
    source = args.out / "source"
    _write(source / "cases.json", cases)
    _write(source / "census.json", census)
    _write(
        source / "checks.json",
        {f"{SET}:{c['id']}:{START}": {"set": SET, "id": c["id"], "start": START} for c in cases},
    )
    _write(args.out / "not_cases.json", left)
    print(len(cases), "cases;", len(left), "not cases:", left)
    return 0


# ------------------------------------------------------------------ pictures


def scored_for_picture(got: Mapping[str, Any]) -> dict[str, Any]:
    """What :func:`evals.typed_address_runs.pin_pictures` draws from: where the search landed,
    where the pin is after the check, and the capture's end."""
    pin = got.get("pin") or {}
    check = pin.get("placement_check") or {}
    final = None if pin.get("lon") is None else [float(pin["lon"]), float(pin["lat"])]
    cap = got.get("capture") or {}
    return {
        "searched": check.get("searched"),
        "final": final,
        "capture": {"status": cap.get("status"), "code": cap.get("code")},
    }


async def run_pictures(args: argparse.Namespace) -> int:
    """Per captured address, the capture's own straight-down view twice: where the search put
    the pin, and what the check did (searched red, the pin after the check green, the building
    named blue, the labelled house yellow). Private: Google imagery of private houses."""
    import asyncpg

    from evals import typed_address_runs as tar

    rows = {r["id"]: r for r in _read(args.out / "addresses.json")}
    runs = _read(args.out / "captures.json")
    only = set(args.only.split(",")) if args.only else None
    conn = await asyncpg.connect(tar._pg_url(args.database_url))
    try:
        for hid, state in runs.items():
            if not state.get("done") or (only is not None and hid not in only):
                continue
            got = await tar.collect_study(conn, state["study_id"])
            sheets = tar.pin_pictures(rows[hid], got, scored_for_picture(got), args.storage)
            folder = args.out / "pictures" / hid
            folder.mkdir(parents=True, exist_ok=True)
            for k, img in enumerate(sheets, start=2):
                img.convert("RGB").save(folder / f"{k:02d}.jpg", quality=85)
            print(hid, len(sheets), "pictures", flush=True)
    finally:
        await conn.close()
    return 0


# ------------------------------------------------------------------ report


def live_against_replay(
    runs: Mapping[str, Mapping[str, Any]], done: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The live capture's check against the harness's ``shipped`` setup from the same searched
    point: the same decision member for member (:data:`DECISION`), or which members differ."""
    rows = []
    for key, row in sorted(done.items()):
        live = (runs.get(row["id"]) or {}).get("live") or {}
        replay = row["shipped"]["check"]
        differ = [k for k in DECISION if live.get(k) != replay.get(k)]
        rows.append({"key": key, "id": row["id"], "same": not differ, "differ": differ})
    return {
        "compared": len(rows),
        "same": sum(r["same"] for r in rows),
        "differ": [r for r in rows if not r["same"]],
    }


def added(a: Mapping[str, int], b: Mapping[str, int]) -> dict[str, int]:
    """Two count rows added, member by member."""
    return {k: int(a.get(k, 0)) + int(b.get(k, 0)) for k in sorted(set(a) | set(b))}


def combined(
    new: Mapping[str, Mapping[str, int]], before: Mapping[str, Mapping[str, Mapping[str, int]]]
) -> dict[str, dict[str, dict[str, int]]]:
    """The new group's counts added to section 195's, per setup: the typed addresses (195's 30
    and the new ones), every check that starts from a search pin (with section 140's 29), and
    every check."""
    out: dict[str, dict[str, dict[str, int]]] = {}
    for name, groups in (
        ("typed search", ("typed30:earth",)),
        ("every search pin", ("typed30:earth", "s140:earth")),
        ("all", ("all",)),
    ):
        out[name] = {}
        for config, row in new.items():
            total = dict(row)
            for group in groups:
                total = added(total, before[group][config])
            out[name][config] = total
    return out


def run_report(args: argparse.Namespace) -> int:
    from evals import pin_tiers_together as ptt
    from evals import record

    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    runs = _read(args.out / "captures.json")
    done = _read(args.run / "checks.json")
    doc = ptt.summarize(done)
    group = f"{SET}:{START}"
    new = doc["table"].get(group) or {}
    before = _read(args.before / "pin_tiers_together.json")["table"]
    stop_path = args.out / "stopped.json"
    meta_path = args.run / "run_meta.json"
    out = {
        "frozen": _read(args.out / "frozen.json"),
        "addresses": len(_read(args.out / "addresses.json")),
        "captured": sum(bool(s.get("done")) for s in runs.values()),
        "not_cases": _read(args.out / "not_cases.json"),
        "stopped": _read(stop_path) if stop_path.is_file() else None,
        "new": new,
        "combined": combined(new, before),
        "changed": doc["changed"],
        "order": doc["order"],
        "regression": doc["regression"],
        "tiers_on_refused": doc["tiers_on_refused"],
        "still_refused": doc["still_refused"],
        "dwelling_after_geocoder": doc["dwelling_after_geocoder"],
        "live_against_replay": live_against_replay(runs, done),
        "requests": _read(meta_path) if meta_path.is_file() else None,
        "per_house": {
            row["id"]: {
                "alone": row["alone"]["judged"]["result"],
                "shipped": row["shipped"]["judged"]["result"],
                "by": row["shipped"]["check"]["by"],
                "code": row["shipped"]["check"]["code"],
                "moved_m": row["shipped"]["check"]["moved_m"],
            }
            for row in done.values()
        },
    }
    statuses: dict[str, int] = {}
    for s in runs.values():
        name = str(s.get("capture_status"))
        statuses[name] = statuses.get(name, 0) + 1
    out["capture_status"] = statuses
    live = {r["key"]: r for r in out["live_against_replay"]["differ"]}
    for key, row in sorted(done.items()):
        shipped = row["shipped"]["judged"]["result"]
        ok = shipped != ptt.OTHER and row["order"]["holds"] and key not in live
        rec.case(
            key,
            record.PASSED if ok else record.FAILED,
            kind="case",
            detail={
                "alone": row["alone"]["judged"]["result"],
                "shipped": shipped,
                "order": row["order"],
                "live_differs": (live.get(key) or {}).get("differ"),
            },
        )
    _write(args.out / "typed_address_more.json", out)
    print(json.dumps({k: v for k, v in out.items() if k != "frozen"}, indent=1))
    rec.finish(
        {
            "new": new,
            "typed search": out["combined"]["typed search"],
            "live_against_replay": {k: out["live_against_replay"][k] for k in ("compared", "same")},
        }
    )
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals.typed_address_more", description=__doc__)
    p.add_argument(
        "stage", choices=("addresses", "freeze", "capture", "cases", "pictures", "report")
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--labels", type=Path, help="section 140's labelled run (addresses)")
    p.add_argument("--coverage", type=Path, help="section 130's run (addresses)")
    p.add_argument("--typed", type=Path, help="section 174's run directory (addresses)")
    p.add_argument("--source177", type=Path, help="section 177's run directory")
    p.add_argument("--n", type=int, default=20, help="how many new addresses (addresses)")
    p.add_argument("--api", default="http://127.0.0.1:8880", help="the stack's API (capture)")
    p.add_argument("--signin", type=Path, help="the emulator test account's file (capture)")
    p.add_argument("--database-url", help="any database of the local server (capture)")
    p.add_argument("--max-wait-s", type=float, default=2 * 3600.0, help="longest cap wait")
    p.add_argument("--storage", type=Path, help="the stack's local storage folder (pictures)")
    p.add_argument("--only", default="", help="house ids, comma-separated (pictures)")
    p.add_argument("--run", type=Path, help="the pin_tiers_together run directory (report)")
    p.add_argument("--before", type=Path, help="section 195's run directory (report)")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.stage == "addresses":
        return run_addresses(args)
    if args.stage == "freeze":
        return run_freeze(args)
    if args.stage == "capture":
        return asyncio.run(run_capture(args))
    if args.stage == "cases":
        return run_cases(args)
    if args.stage == "pictures":
        return asyncio.run(run_pictures(args))
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
