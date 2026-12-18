"""``python -m evals.pin_tiers_together``: the placement check's three further tiers on
together, as the product ships them (EVAL_REPORT 195).

Section 194 turned ``CAPTURE_PIN_GEOCODER``, ``CAPTURE_PIN_PARCEL`` and
``CAPTURE_PIN_DWELLING`` on by default. Each was measured on its own: the parcel tier in
section 174, the geocoder tier (and the two together) in section 177, the dwelling tier in
section 182, whose regression ran all three on the same checks but recorded only whether the
dwelling tier was asked, never which building the check named. This harness runs the product's
own :func:`basis.geo.pin_check.check_pin` on section 177's 458 checks (the 30 typed addresses
of section 174 among them, and the 48 checks the check alone refuses) in six configurations,
on one set of recorded public answers, and counts each against the truth:

``alone``, ``geocoder``, ``parcel``, ``dwelling``
    the check with no further tier, and with each tier on by itself;
``geocoder_parcel``
    section 177's ``both``;
``shipped``
    the tiers :class:`basis.config.Settings` turns on by default (:func:`shipped_tiers`),
    handed to the check exactly as :func:`basis.capture.worker.pin_checker` hands them.

**What counts as right, frozen before the run** (:func:`judge`):

* A check is judged as section 177 judged it (:func:`evals.pin_geocoder.judge` on the labelled
  footprint or the measured point, then :func:`evals.pin_geocoder.pictured`): ``house``,
  ``another building``, ``refused`` or ``unchecked``.
* Except where the check alone refuses and section 182 labelled the house from its overhead
  sheet (16 houses, :func:`evals.pin_dwelling.scored_cases`): there section 182's label is the
  truth, because section 140's label was an outbuilding at two of them. A building named at a
  complex (``none``) is ``another building``; a building named where the labeller could not say
  is ``named, unlabelled`` and never counted as right.
* A refusal is never wrong. A tier naming ``another building`` where the check alone refused is
  the failure this harness looks for.

**Order effects** (:func:`order_effect`). The check asks the dwelling tier first, then the
geocoder, then the parcel. Per check: which tiers name a building by themselves, what the
shipped check answers, and whether that is what the single tiers predict (the check alone when
it names a building; else the one tier that names one; else a refusal). Two tiers naming
different buildings, or the shipped check differing from the prediction, is an order effect.
One order is fixed in the code and measured here as a what-if (:func:`dwelling_after`): the
dwelling rule is asked on the buildings round the search's pin only, so when the geocoder's
second look finds two or more buildings carrying the address round its own point, the rule is
never asked there. The what-if asks it on those buildings and judges the answer; nothing in
the product is changed.

Stages: ``run`` (resumable; ``--answers`` is a copy of section 182's remembered public
answers, so the public servers are asked only for what that run never asked, and the count of
real requests is recorded), ``compare`` (two runs member for member), ``report``.

Nothing paid; no Google page load. Private addresses and points stay in ``--out``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

COMPONENT: Final = "pin_tiers_together"
VERSION: Final = "v1"
CONFIGS: Final = ("alone", "geocoder", "parcel", "dwelling", "geocoder_parcel", "shipped")
SINGLE: Final = ("geocoder", "parcel", "dwelling")
TIER_SETTINGS: Final = {
    "geocoder": "capture_pin_geocoder",
    "parcel": "capture_pin_parcel",
    "dwelling": "capture_pin_dwelling",
}
HOUSE: Final = "house"
OTHER: Final = "another building"
REFUSED: Final = "refused"
UNCHECKED: Final = "unchecked"
UNLABELLED: Final = "named, unlabelled"
RESULTS: Final = (HOUSE, OTHER, REFUSED, UNCHECKED, UNLABELLED)
#: The members two checks must share to be the same decision.
DECISION: Final = ("status", "by", "code", "point", "outline")
RECORD_CODES: Final = ("BASIS-GEO-028", "BASIS-GEO-030")


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _count(items: Sequence[str]) -> dict[str, int]:
    return {r: items.count(r) for r in RESULTS if r in items}


# ------------------------------------------------------------------ the configurations


def shipped_tiers() -> tuple[str, ...]:
    """The tiers on by default, read from the settings class itself (not from this process's
    environment or a ``.env``): what a fresh install runs."""
    from basis.config import Settings

    return tuple(t for t in SINGLE if Settings.model_fields[TIER_SETTINGS[t]].default is True)


def tiers_of(config: str) -> tuple[str, ...]:
    if config == "alone":
        return ()
    if config in SINGLE:
        return (config,)
    if config == "geocoder_parcel":
        return ("geocoder", "parcel")
    if config == "shipped":
        return shipped_tiers()
    raise ValueError(config)


def tier_kwargs(
    tiers: Sequence[str], *, layers: Sequence[Any], census: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The check's keyword arguments for ``tiers``, as :func:`basis.capture.worker.pin_checker`
    builds them, with the Census Geocoder's recorded answer in place of a live request."""
    from basis.geo import pin_dwelling as pdw
    from evals import pin_geocoder as pg

    return {
        "parcels": list(layers) if "parcel" in tiers else None,
        "geocoder": pg.recorded_geocoder(census) if "geocoder" in tiers else None,
        "dwelling": pdw.DEFAULT if "dwelling" in tiers else None,
    }


def kept(check: Mapping[str, Any]) -> dict[str, Any]:
    building = check.get("building")
    return {
        "status": check.get("status"),
        "by": check.get("by"),
        "code": check.get("code"),
        "why": check.get("why"),
        "point": check.get("point"),
        "moved_m": check.get("moved_m"),
        "outline": None if building is None else building["outline"],
        "geocoder": check.get("geocoder"),
        "parcel": check.get("parcel"),
        "dwelling": check.get("dwelling"),
    }


def same(a: Mapping[str, Any], b: Mapping[str, Any], keys: Sequence[str] = DECISION) -> bool:
    return all(a.get(k) == b.get(k) for k in keys)


# ------------------------------------------------------------------ judging


def judge(
    check: Mapping[str, Any],
    case: Mapping[str, Any],
    start: Sequence[float],
    *,
    alone_refused: bool,
    want: Any = None,
    labelled: bool = False,
) -> dict[str, str]:
    """A kept check against the truth (module docstring). ``as_177`` is section 177's judgment
    always; ``result`` is the frozen one: section 182's label (``want``: the dwelling's ring,
    ``"none"`` or None for ambiguous, when ``labelled``) where the check alone refused."""
    from evals import address_pins as ap
    from evals import pin_geocoder as pg

    shaped = {**check, "building": None if check["outline"] is None else check}
    as_177 = pg.pictured(check, pg.judge(shaped, case["truth"], start), case)
    result = as_177
    if alone_refused and labelled and as_177 not in (REFUSED, UNCHECKED):
        if want is None:
            result = UNLABELLED
        elif want == "none":
            result = OTHER
        else:
            result = HOUSE if ap.same_ring(check["outline"], want) else OTHER
    return {"result": result, "as_177": as_177}


def order_effect(row: Mapping[str, Any]) -> dict[str, Any]:
    """What the single tiers predict for the shipped check, and whether it holds.

    ``named``: the tiers that by themselves name a building where the check alone does not.
    ``predicted``: the configuration whose decision the shipped check should repeat (``alone``
    when the check alone names a building or no tier does; the one naming tier otherwise;
    None when two tiers name different buildings: ``conflict``). ``only_together``: the shipped
    check names a building no single tier named."""
    alone = row["alone"]["check"]
    shipped = row["shipped"]["check"]
    tiers = shipped_tiers()
    named_alone = alone["status"] in ("on_building", "moved")
    named = [
        t
        for t in tiers
        if not named_alone and row[t]["check"]["status"] in ("on_building", "moved")
    ]
    outlines = {json.dumps(row[t]["check"]["outline"]) for t in named}
    conflict = len(outlines) > 1
    predicted: str | None = None if conflict else (named[0] if named else "alone")
    shipped_named = shipped["status"] in ("on_building", "moved")
    if predicted is None:
        holds = False
    elif predicted == "alone" and not named_alone:
        # No single tier names a building: the shipped check must refuse too (its reason and
        # code may be a tier's own), unless the tiers only work together.
        holds = not shipped_named
    else:
        holds = same(row[predicted]["check"], shipped)
    return {
        "named": named,
        "conflict": conflict,
        "predicted": predicted,
        "holds": holds,
        "only_together": shipped_named and not named_alone and not named,
    }


# ------------------------------------------------------------------ the run


async def _spy_check(
    client: Any, line: str, start: Sequence[float], kw: Mapping[str, Any]
) -> tuple[dict[str, Any], Any]:
    """The product's check, and the geocoder tier's second look when it was asked (the
    footprints it merged, for :func:`dwelling_after`). The spy replaces
    ``pin_geocode.second_look`` for the call only and hands its answer on unchanged."""
    from basis.geo import pin_check as pc
    from basis.geo import pin_geocode

    seen: list[Any] = []
    original = pin_geocode.second_look

    async def spy(*args: Any, **kwargs: Any) -> Any:
        got = await original(*args, **kwargs)
        seen.append(got)
        return got

    pin_geocode.second_look = spy
    try:
        check = await pc.check_pin(
            client,
            line,
            (float(start[0]), float(start[1])),
            radius_m=pc.PIN_RADIUS_M,
            margin_m=pc.PIN_MARGIN_M,
            use_pin=pc.PIN_DECIDES,
            **kw,
        )
    finally:
        pin_geocode.second_look = original
    return check, (seen[0] if seen else None)


async def dwelling_after(client: Any, line: str, look: Any) -> dict[str, Any] | None:
    """The what-if: the dwelling rule asked on the buildings the geocoder's second look read,
    when two or more of them carry the typed address and the look itself tied nothing. None
    when the case does not arise. Returns the tier's record and the outline it would name."""
    from basis.geo import pin_check as pc
    from basis.geo import pin_dwelling as pdw

    parts = pc.split_line(line)
    if look is None or parts is None or look.decision is not None:
        return None
    key = pc.address_key(*parts)
    cands = pdw.carrying(look.footprints, key)
    if len(cands) < 2:
        return None
    got, _ = await pdw.dwelling_tie(client, key, parts[0], look.footprints, [], pdw.DEFAULT)
    ring = (
        None
        if got.footprint is None
        else [[round(x, 7), round(y, 7)] for x, y in got.footprint.ring]
    )
    return {"carrying": len(cands), "record": pdw.record(got), "outline": ring}


async def run_run(args: argparse.Namespace) -> int:
    from basis.geo import registry
    from evals import pin_dwelling as pd

    cases = {(c["set"], c["id"]): c for c in _read(args.source177 / "cases.json")}
    census = _read(args.source177 / "census.json")
    recorded = _read(args.source177 / "checks.json")
    wants = {k[1]: v for k, v in pd._wants(args.source182).items() if k[0] == "refused"}
    path = args.out / "checks.json"
    done: dict[str, Any] = _read(path) if path.is_file() and not args.again else {}
    layers = list(registry.load())
    client = pd.disk_client(args.answers)
    only = set(args.only.split(",")) if args.only else None
    try:
        for n, (key, rec) in enumerate(recorded.items()):
            if key in done or (only is not None and rec["id"] not in only):
                continue
            case = cases[(rec["set"], rec["id"])]
            start = case["starts"][rec["start"]]
            line = case["line"]
            row: dict[str, Any] = {"set": rec["set"], "id": rec["id"], "start": rec["start"]}
            looks: dict[str, Any] = {}
            for config in CONFIGS:
                kw = tier_kwargs(tiers_of(config), layers=layers, census=census.get(line))
                check, looks[config] = await _spy_check(client, line, start, kw)
                row[config] = {"check": kept(check)}
            alone_refused = row["alone"]["check"]["status"] == "refused"
            for config in CONFIGS:
                row[config]["judged"] = judge(
                    row[config]["check"],
                    case,
                    start,
                    alone_refused=alone_refused,
                    want=wants.get(rec["id"]),
                    labelled=rec["id"] in wants,
                )
            row["order"] = order_effect(row)
            after = None
            if row["shipped"]["check"]["status"] == "refused":
                after = await dwelling_after(client, line, looks["shipped"])
            if after is not None:
                named = {**row["shipped"]["check"], "status": "moved", "outline": after["outline"]}
                after["judged"] = (
                    REFUSED
                    if after["outline"] is None
                    else judge(
                        named,
                        case,
                        start,
                        alone_refused=True,
                        want=wants.get(rec["id"]),
                        labelled=rec["id"] in wants,
                    )["result"]
                )
            row["dwelling_after_geocoder"] = after
            done[key] = row
            print(
                n,
                key,
                *(row[c]["judged"]["result"][:7] for c in CONFIGS),
                "order_ok" if row["order"]["holds"] else "ORDER",
                flush=True,
            )
            if n % 25 == 0:
                _write(path, done)
    finally:
        asked, seconds = client.asked, round(client.seconds, 1)
        await client.aclose()
        _write(path, done)
    meta_path = args.out / "run_meta.json"
    meta = _read(meta_path) if meta_path.is_file() else {"asked": 0, "seconds": 0.0}
    meta = {
        "asked": meta["asked"] + asked,
        "seconds": round(meta["seconds"] + seconds, 1),
        "shipped_tiers": list(shipped_tiers()),
        "checks": len(done),
    }
    _write(meta_path, meta)
    print("requests made of the public servers:", asked, "in", seconds, "s", flush=True)
    return 0


# ------------------------------------------------------------------ compare, report


def differing(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    """The check keys two runs do not agree on, member for member."""
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def run_compare(args: argparse.Namespace) -> int:
    diff = differing(_read(args.out / "checks.json"), _read(args.other / "checks.json"))
    print(json.dumps({"differing": len(diff), "keys": diff[:20]}))
    return 1 if diff else 0


def drift(
    done: Mapping[str, Any], recorded: Mapping[str, Any], product182: Mapping[str, Any]
) -> dict[str, Any]:
    """Today's code against the decisions the earlier sections recorded on the same checks:
    section 177's ``alone`` / ``geocoder`` / ``parcel`` / ``both`` and section 182's dwelling
    tier by itself (its ``refused`` part) and with the other two (its ``regression`` part)."""
    pairs = (
        ("alone", "alone"),
        ("geocoder", "geocoder"),
        ("parcel", "parcel"),
        ("geocoder_parcel", "both"),
    )
    out: dict[str, Any] = {}
    for mine, theirs in pairs:
        compared = [
            (key, row[mine]["check"], recorded[key][theirs]["check"])
            for key, row in done.items()
            if "check" in (recorded.get(key, {}).get(theirs) or {})
        ]
        out[f"177:{theirs}"] = {
            "compared": len(compared),
            "same": sum(same(a, b) for _, a, b in compared),
            "differ": [k for k, a, b in compared if not same(a, b)],
        }
    refused = product182.get("refused") or {}
    compared = [(k, done[k]["dwelling"]["check"], v["on"]) for k, v in refused.items() if k in done]
    out["182:dwelling"] = {
        "compared": len(compared),
        "same": sum(same(a, b) for _, a, b in compared),
        "differ": [k for k, a, b in compared if not same(a, b)],
    }
    regression = product182.get("regression") or {}
    keys3 = ("status", "by", "code")
    compared = [
        (k, done[k]["shipped"]["check"], v["both"]["on"])
        for k, v in regression.items()
        if k in done
    ]
    out["182:all three"] = {
        "compared": len(compared),
        "same": sum(same(a, b, keys3) for _, a, b in compared),
        "differ": [k for k, a, b in compared if not same(a, b, keys3)],
    }
    return out


def summarize(done: Mapping[str, Any]) -> dict[str, Any]:
    """The counts per group and configuration, the refused group, the changes, the order
    effects and the what-if."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in done.values():
        groups.setdefault(f"{row['set']}:{row['start']}", []).append(row)
    groups["all"] = list(done.values())
    groups["refused alone"] = [
        r for r in done.values() if r["alone"]["check"]["status"] == "refused"
    ]
    table = {
        name: {
            config: _count([r[config]["judged"]["result"] for r in rows]) | {"checks": len(rows)}
            for config in CONFIGS
        }
        for name, rows in sorted(groups.items())
    }
    table_177 = {
        config: _count([r[config]["judged"]["as_177"] for r in groups["refused alone"]])
        for config in CONFIGS
    }
    changed = []
    for key, row in sorted(done.items()):
        before = row["alone"]["judged"]["result"]
        after = row["shipped"]["judged"]["result"]
        if before != after:
            check = row["shipped"]["check"]
            changed.append(
                {
                    "key": key,
                    "id": row["id"],
                    "start": row["start"],
                    "before": before,
                    "after": after,
                    "by": check["by"],
                    "moved_m": check["moved_m"],
                    "as_177": row["shipped"]["judged"]["as_177"],
                    "single_tiers_naming": row["order"]["named"],
                }
            )
    named_alone = [r for r in done.values() if r["alone"]["check"]["status"] != "refused"]
    regression = {
        "checks": len(named_alone),
        "identical": sum(same(r["alone"]["check"], r["shipped"]["check"]) for r in named_alone),
        "tier_asked": sum(
            any(r["shipped"]["check"].get(t) is not None for t in SINGLE) for r in named_alone
        ),
    }
    order = {
        "checks": len(done),
        "holds": sum(r["order"]["holds"] for r in done.values()),
        "conflicts": sorted(k for k, r in done.items() if r["order"]["conflict"]),
        "not_as_predicted": sorted(k for k, r in done.items() if not r["order"]["holds"]),
        "only_together": sorted(k for k, r in done.items() if r["order"]["only_together"]),
        "two_tiers_naming": sorted(k for k, r in done.items() if len(r["order"]["named"]) > 1),
        # A tier asked when it is on by itself and not asked with the others on: an earlier
        # tier answered, or changed the records it looks at.
        "asked_alone_not_shipped": {
            t: sorted(
                k
                for k, r in done.items()
                if r[t]["check"].get(t) is not None and r["shipped"]["check"].get(t) is None
            )
            for t in SINGLE
        },
        "shipped_equals_geocoder_parcel_where_dwelling_not_asked": [
            sum(
                same(r["geocoder_parcel"]["check"], r["shipped"]["check"])
                for r in done.values()
                if r["shipped"]["check"].get("dwelling") is None
            ),
            sum(r["shipped"]["check"].get("dwelling") is None for r in done.values()),
        ],
    }
    refused_shipped = [r for r in done.values() if r["shipped"]["check"]["status"] == "refused"]
    asked_tiers = {
        t: {
            "asked": sum(r["shipped"]["check"].get(t) is not None for r in groups["refused alone"]),
            "tied": sum(
                bool((r["shipped"]["check"].get(t) or {}).get("tied"))
                for r in groups["refused alone"]
            ),
        }
        for t in SINGLE
    }
    whatif = [
        {
            "key": k,
            "carrying": r["dwelling_after_geocoder"]["carrying"],
            "ratio": r["dwelling_after_geocoder"]["record"]["ratio"],
            "tied": r["dwelling_after_geocoder"]["record"]["tied"],
            "judged": r["dwelling_after_geocoder"]["judged"],
        }
        for k, r in sorted(done.items())
        if r.get("dwelling_after_geocoder")
    ]
    return {
        "shipped_tiers": list(shipped_tiers()),
        "table": table,
        "refused_alone_as_177_judged": table_177,
        "changed": changed,
        "regression": regression,
        "order": order,
        "tiers_on_refused": asked_tiers,
        "still_refused": {
            "checks": len(refused_shipped),
            "houses": len({r["id"] for r in refused_shipped}),
            "codes": {
                c: sum(r["shipped"]["check"]["code"] == c for r in refused_shipped)
                for c in sorted({str(r["shipped"]["check"]["code"]) for r in refused_shipped})
            },
        },
        "dwelling_after_geocoder": whatif,
    }


def run_report(args: argparse.Namespace) -> int:
    from evals import record

    # The record is written in the run directory itself, so ``evals.registry`` lists the run.
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    done = _read(args.out / "checks.json")
    doc = summarize(done)
    doc["drift"] = drift(
        done, _read(args.source177 / "checks.json"), _read(args.source182 / "product.json")
    )
    meta_path = args.out / "run_meta.json"
    doc["requests"] = _read(meta_path) if meta_path.is_file() else None
    for key, row in sorted(done.items()):
        alone = row["alone"]["judged"]["result"]
        shipped = row["shipped"]["judged"]["result"]
        named_alone = row["alone"]["check"]["status"] != "refused"
        if named_alone:
            ok = same(row["alone"]["check"], row["shipped"]["check"])
            kind = "regression"
        else:
            ok = shipped != OTHER and row["order"]["holds"]
            kind = "case"
        rec.case(
            key,
            record.PASSED if ok else record.FAILED,
            kind=kind,
            detail={"alone": alone, "shipped": shipped, "order": row["order"]},
        )
    _write(args.out / "pin_tiers_together.json", doc)
    print(json.dumps(doc, indent=1))
    rec.finish(
        {
            "table": {k: doc["table"][k] for k in ("all", "refused alone", "typed30:earth")},
            "order": doc["order"],
            "regression": doc["regression"],
        }
    )
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals.pin_tiers_together", description=__doc__)
    p.add_argument("stage", choices=("run", "compare", "report"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source177", type=Path, help="section 177's run directory")
    p.add_argument("--source182", type=Path, help="section 182's run directory")
    p.add_argument("--answers", type=Path, help="the remembered public answers (run)")
    p.add_argument("--other", type=Path, help="the second run's directory (compare)")
    p.add_argument("--only", default="", help="house ids, comma-separated (run)")
    p.add_argument("--again", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.stage == "run":
        return asyncio.run(run_run(args))
    if args.stage == "compare":
        return run_compare(args)
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
