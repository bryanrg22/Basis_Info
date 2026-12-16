"""``python -m evals.typed_address_runs``: the product's own pipeline from a typed street address,
end to end, on a running local stack (EVAL_REPORT 174).

Every lidar measurement before this (sections 130, 138, 159) put the pin at the centre of the
house's footprint; section 140 built the placement check (``CAPTURE_PIN_CHECK=move``) and scored
it on pins from geocoders, but no capture or gather had been run from a typed address. This
harness drives a running stack (the API, the capture worker and the geo worker) through the API
exactly as the app does, address by address:

1. a study, then ``PUT .../property/pin`` with the typed line only (no point);
2. ``POST .../property/captures``: the capture worker searches the line in the viewer, runs the
   placement check, stores the pin (``source: search``) and takes the views;
3. the pin confirmed where the capture left it (``PUT .../property/pin`` with ``confirmed``), as
   the engineer's "Yes, this is the house" does in the app, and ``POST .../property/public``:
   the gather reads the parcel, the lidar and the shell at that point and draws its pictures.
   A pin the placement check refused is not confirmed: it is recorded as refused, the
   engineer's to place (EVAL_REPORT 177; ``--confirm-refused`` confirms it blind, as section
   174's run did).

Stages, each re-runnable and resumable from its files:

``addresses``
    The typed lines: the public HABS houses of ``evals/fixtures/measure_truth`` (their recorded
    address, as an engineer would type it) and the first ``--private`` houses of section 130's
    draw that have an address on record (section 140's labels; draws with replacement, so the
    first *n* are themselves a population-weighted sample). Private lines stay in ``--out``.
``run``
    The API walk above, one capture at a time (the capture worker takes one at a time anyway,
    at its own caps: 6 page loads an hour, 30 a day), gathers as soon as their pin is placed.
``collect``
    From the database: the pin, the check, the capture, the gather, the stored shell, every
    ``step_pictures`` row, and each worker step's seconds (``*.step_ended``).
``score``
    Where each pin landed against the house (the label's footprint for the private houses, the
    measured point for the HABS houses), what the gather drafted (the product's own
    ``exterior_drafts`` on the stored shell), the drafts against measured truth, and the same
    house's building-centre result from section 159 or the HABS centre runs.
``pictures``
    One numbered sheet per address: the typed line, the searched point, the check, the lidar
    walk's pictures, the capture's views and the drafts against truth.
``report``
    ``typed_address_runs.md`` and ``.json`` and an eval-run record.

Nothing paid: the stack runs with no model keys, and only free public sources and the signed-out
viewer are asked. The private houses' addresses, points and pictures never leave ``--out``.

Usage (from ``backEnd/``, the stack running)::

    uv run python -m evals.typed_address_runs addresses --out DIR --labels L --coverage C
    uv run python -m evals.typed_address_runs run --out DIR --api URL --signin FILE [--centre]
    uv run python -m evals.typed_address_runs collect --out DIR --database-url URL
    uv run python -m evals.typed_address_runs score --out DIR --centre-159 GATHERS
    uv run python -m evals.typed_address_runs parcel --out DIR --pins-run P --coverage C
    uv run python -m evals.typed_address_runs parcel --out DIR --typed
    uv run python -m evals.typed_address_runs pictures --out DIR --storage S
    uv run python -m evals.typed_address_runs report --out DIR
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import httpx

COMPONENT: Final = "typed_address_runs"
VERSION: Final = "v1"
FIXTURES: Final = Path(__file__).parent / "fixtures" / "measure_truth"
EMULATOR: Final = "http://127.0.0.1:9099"
#: The emulator's own sign-in endpoint; real Firebase is never asked.
SIGN_IN: Final = "/identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=demo-api-key"
TOKEN_TTL_S: Final = 30 * 60
POLL_S: Final = 20.0
TERMINAL: Final = frozenset({"succeeded", "failed"})


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ------------------------------------------------------------------ addresses


def habs_line(address: str) -> str:
    """A HABS record's address as an engineer types it: the parenthesised alternatives and the
    county dropped (``"Old Plains Highway (Lebanon Cemetery Road), Plains (Archery), Sumter
    County, GA"`` -> ``"Old Plains Highway, Plains, GA"``). Nothing is added: no ZIP the record
    does not carry, no house number it does not give."""
    out = []
    depth = 0
    for ch in address:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    parts = [" ".join(p.split()) for p in "".join(out).split(",")]
    kept = [p for p in parts if p and not p.endswith((" County", " Parish"))]
    return ", ".join(kept)


def habs_addresses(fixtures: Path = FIXTURES) -> list[dict[str, Any]]:
    rows = []
    for path in sorted(fixtures.glob("*.json")):
        doc = _read(path)
        loc = doc.get("location") or {}
        rows.append(
            {
                "id": doc["id"],
                "kind": "habs",
                "line": habs_line(str(doc["address"])),
                "truth": {
                    "point": [float(loc["lon"]), float(loc["lat"])] if "lat" in loc else None,
                    "approximate": "APPROXIMATE" in str(loc.get("how", "")),
                    # The point is itself a map search's pin: not a check on the search.
                    "from_search": "search's pin" in str(loc.get("how", "")),
                    "standing": (doc.get("standing") or {}).get("status"),
                },
            }
        )
    return rows


def private_addresses(labels: Path, coverage: Path, n: int) -> list[dict[str, Any]]:
    """The first ``n`` houses of section 130's draw (in draw order) whose footprint has an
    address on record (section 140's ``label`` stage)."""
    from evals import address_pins as ap

    rows: list[dict[str, Any]] = []
    for folder in sorted((labels / "houses").glob("h*")):
        path = folder / "label.json"
        if not path.is_file():
            continue
        doc = _read(path)
        label = doc.get("label") or {}
        if not label.get("source") or not label.get("number"):
            continue
        house = _read(coverage / "houses" / folder.name / "house.json")
        rows.append(
            {
                "id": folder.name,
                "kind": "private",
                "line": ap.typed(label),
                "truth": {
                    "ring": house["ring"],
                    "centre": house["pin"],
                    "label_source": label["source"],
                    "state": doc.get("state"),
                    "neighbours": [
                        {"ring": nb["ring"], "outbuilding": nb.get("outbuilding")}
                        for nb in doc.get("neighbours") or []
                    ],
                },
            }
        )
        if len(rows) >= n:
            break
    return rows


def run_addresses(args: argparse.Namespace) -> int:
    rows = habs_addresses() + private_addresses(args.labels, args.coverage, args.private)
    _write(args.out / "addresses.json", rows)
    print(
        f"{len(rows)} addresses: {sum(r['kind'] == 'habs' for r in rows)} HABS, "
        f"{sum(r['kind'] == 'private' for r in rows)} private"
    )
    return 0


# ------------------------------------------------------------------ run


class Api:
    """The API as the app calls it, signed in through the local Auth emulator."""

    def __init__(self, base: str, email: str, password: str) -> None:
        self._http = httpx.AsyncClient(base_url=base, timeout=60.0)
        self._email = email
        self._password = password
        self._token: str | None = None
        self._at = 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _auth(self) -> dict[str, str]:
        if self._token is None or time.monotonic() - self._at > TOKEN_TTL_S:
            async with httpx.AsyncClient(timeout=30.0) as client:
                r = await client.post(
                    EMULATOR + SIGN_IN,
                    json={
                        "email": self._email,
                        "password": self._password,
                        "returnSecureToken": True,
                    },
                )
                r.raise_for_status()
                self._token = str(r.json()["idToken"])
                self._at = time.monotonic()
        return {"Authorization": f"Bearer {self._token}"}

    async def call(
        self, method: str, path: str, body: Any = None, headers: Mapping[str, str] | None = None
    ) -> httpx.Response:
        h = {**(await self._auth()), **(headers or {})}
        if method != "GET":
            h.setdefault("Idempotency-Key", str(uuid.uuid4()))
        return await self._http.request(method, path, json=body, headers=h)

    async def join(self) -> None:
        me = (await self.call("GET", "/v1/me")).json()
        for inv in me.get("pending_invitations") or []:
            r = await self.call("POST", f"/v1/invitations/{inv['id']}/accept")
            print("accepted invitation", r.status_code, flush=True)


def _signin(path: Path) -> tuple[str, str]:
    kv = dict(
        line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    return kv["email"], kv["password"]


async def _start(api: Api, row: Mapping[str, Any], state: dict[str, Any]) -> None:
    r = await api.call("POST", "/v1/studies", {"property_name": f"typed-address {row['id']}"})
    r.raise_for_status()
    sid = r.json()["id"]
    state.update(study_id=sid, created_at=_now())
    r = await api.call("PUT", f"/v1/studies/{sid}/property/pin", {"address": row["line"]})
    state["pin_put"] = r.status_code
    r.raise_for_status()
    t0 = time.time()
    r = await api.call("POST", f"/v1/studies/{sid}/property/captures", {})
    state["capture_post"] = r.status_code
    r.raise_for_status()
    state.update(capture_id=r.json()["id"], capture_asked_at=_now(), capture_asked_t=t0)


def centre_of(row: Mapping[str, Any]) -> list[float] | None:
    """The baseline pin every earlier section used: the centre of the house's footprint (the
    private houses, section 130's pin) or the HABS house's measured point."""
    truth = row["truth"]
    point = truth.get("centre") if row["kind"] == "private" else truth.get("point")
    return None if point is None else [float(point[0]), float(point[1])]


async def _start_centre(api: Api, row: Mapping[str, Any], state: dict[str, Any]) -> None:
    """The same study as the engineer would make it, with the point placed by hand on the
    building's centre and confirmed: no search, no check, a gather at that point."""
    point = centre_of(row)
    if point is None:
        state["error"] = "no centre point"
        return
    r = await api.call("POST", "/v1/studies", {"property_name": f"centre {row['id']}"})
    r.raise_for_status()
    sid = r.json()["id"]
    state.update(study_id=sid, created_at=_now())
    r = await api.call(
        "PUT",
        f"/v1/studies/{sid}/property/pin",
        {"address": row["line"], "lat": point[1], "lon": point[0], "confirmed": True},
    )
    state["pin_put"] = r.status_code
    r.raise_for_status()
    state["capture"] = None
    state["pin_after_capture"] = r.json().get("pin") or r.json()
    state["gather_asked_t"] = time.time()
    r = await api.call("POST", f"/v1/studies/{sid}/property/public", {})
    state["gather_post"] = r.status_code
    r.raise_for_status()
    state["gather_id"] = r.json()["id"]


def refused_pin(pin: Mapping[str, Any]) -> bool:
    """The capture left a pin the placement check refused: no building is tied to the typed
    address, so the engineer places the pin by hand (EVAL_REPORT 177)."""
    return ((pin.get("placement_check") or {}).get("status")) == "refused"


async def _advance(api: Api, state: dict[str, Any], *, confirm_refused: bool = False) -> bool:
    """One poll of an address; True when it has nothing left to do. A pin the check refused is
    recorded as refused and not confirmed or gathered (the engineer places it), unless
    ``confirm_refused`` (section 174's run confirmed it blind)."""
    sid = state["study_id"]
    if "capture" not in state:
        r = await api.call("GET", f"/v1/studies/{sid}/property/captures/{state['capture_id']}")
        cap = r.json()
        state["capture_status"] = cap.get("status")
        if cap.get("status") not in TERMINAL:
            return False
        state["capture"] = cap
        state["capture_done_t"] = time.time()
        prop = (await api.call("GET", f"/v1/studies/{sid}/property")).json()
        state["pin_after_capture"] = prop.get("pin")
    pin = state.get("pin_after_capture") or {}
    if pin.get("lat") is None:
        state["gather"] = None
        state["gather_why"] = "the capture placed no point: nothing to gather at"
        return True
    if refused_pin(pin) and not confirm_refused and "gather_id" not in state:
        state["gather"] = None
        state["gather_why"] = "refused: the engineer places the pin"
        state["refused"] = True
        return True
    if "gather_id" not in state:
        r = await api.call("GET", f"/v1/studies/{sid}/property")
        etag = r.headers.get("ETag", "*")
        r = await api.call(
            "PUT",
            f"/v1/studies/{sid}/property/pin",
            {
                "address": pin.get("address"),
                "lat": pin["lat"],
                "lon": pin["lon"],
                "confirmed": True,
            },
            headers={"If-Match": etag},
        )
        state["confirm_put"] = r.status_code
        r.raise_for_status()
        state["gather_asked_t"] = time.time()
        r = await api.call("POST", f"/v1/studies/{sid}/property/public", {})
        state["gather_post"] = r.status_code
        r.raise_for_status()
        state["gather_id"] = r.json()["id"]
        return False
    pub = (await api.call("GET", f"/v1/studies/{sid}/property/public")).json()
    gather = pub.get("gather") or {}
    state["gather_status"] = gather.get("status")
    if gather.get("status") not in TERMINAL:
        return False
    state["gather"] = gather
    state["gather_done_t"] = time.time()
    return True


async def run_api(args: argparse.Namespace) -> int:
    rows = _read(args.out / "addresses.json")
    if args.only:
        rows = [r for r in rows if r["id"] in set(args.only.split(","))]
    path = args.out / ("centre_runs.json" if args.centre else "runs.json")
    runs: dict[str, dict[str, Any]] = _read(path) if path.is_file() else {}
    email, password = _signin(args.signin)
    api = Api(args.api, email, password)
    try:
        await api.join()
        while True:
            open_captures = [
                rid for rid, st in runs.items() if st.get("study_id") and "capture" not in st
            ]
            if args.centre:
                for row in rows:
                    if row["id"] in runs:
                        continue
                    cstate: dict[str, Any] = {"line_kind": row["kind"], "pin": "centre"}
                    runs[row["id"]] = cstate
                    try:
                        await _start_centre(api, row, cstate)
                    except httpx.HTTPError as exc:
                        cstate["error"] = f"start: {exc}"[:300]
                    print(
                        _now(),
                        row["id"],
                        "centre gather asked",
                        cstate.get("gather_post"),
                        flush=True,
                    )
                _write(path, runs)
            elif not open_captures:
                nxt = next((r for r in rows if r["id"] not in runs), None)
                if nxt is not None:
                    state: dict[str, Any] = {"line_kind": nxt["kind"]}
                    runs[nxt["id"]] = state
                    try:
                        await _start(api, nxt, state)
                    except httpx.HTTPError as exc:
                        state["error"] = f"start: {exc}"[:300]
                    print(_now(), nxt["id"], "capture asked", state.get("capture_post"), flush=True)
                    _write(path, runs)
            busy = False
            for rid, st in runs.items():
                if st.get("done") or st.get("error"):
                    continue
                try:
                    done = await _advance(api, st, confirm_refused=args.confirm_refused)
                except httpx.HTTPError as exc:
                    print(_now(), rid, "poll failed", exc, flush=True)
                    busy = True
                    continue
                if done:
                    st["done"] = True
                    print(
                        _now(),
                        rid,
                        "done: capture",
                        st.get("capture_status"),
                        "gather",
                        st.get("gather_status"),
                        flush=True,
                    )
                else:
                    busy = True
            _write(path, runs)
            if not busy and all(r["id"] in runs for r in rows):
                break
            await asyncio.sleep(POLL_S)
    finally:
        await api.aclose()
    print("all addresses done")
    return 0


# ------------------------------------------------------------------ collect


def _pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _j(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


async def collect_study(conn: Any, study_id: str) -> dict[str, Any]:
    """Everything the product recorded for one study, straight from its tables."""
    sid = uuid.UUID(study_id)
    pin = await conn.fetchrow(
        "select address, lat, lon, source, place_label, confirmed, version, placement_check "
        "from property_pins where study_id = $1",
        sid,
    )
    captures = await conn.fetch(
        "select * from property_captures where study_id = $1 order by created_at", sid
    )
    views = await conn.fetch(
        "select label, kind, lat, lon, ground_alt_m, range_m, pixel_size_m, imagery_date, "
        "uri, bytes, width, height from capture_views where study_id = $1 order by captured_at",
        sid,
    )
    gathers = await conn.fetch(
        "select id, status, code, reason, lat, lon, sources, lidar, started_at, finished_at, "
        "created_at from geo_gathers where study_id = $1 order by created_at",
        sid,
    )
    pictures = await conn.fetch(
        "select source, work_id, step, label, position, status, uri, bytes, code, width, height "
        "from step_pictures where study_id = $1 order by created_at",
        sid,
    )
    steps = await conn.fetch(
        "select event_type, duration_ms, code, detail from study_events where study_id = $1 "
        "and event_type like '%.step_ended' order by seq",
        sid,
    )
    cap = dict(captures[-1]) if captures else None
    if cap is not None:
        cap = {k: (_j(v) if k in ("notes",) else v) for k, v in cap.items()}
    gat = dict(gathers[-1]) if gathers else None
    if gat is not None:
        gat["sources"] = _j(gat["sources"])
        gat["lidar"] = _j(gat["lidar"])
    return {
        "pin": None
        if pin is None
        else {**dict(pin), "placement_check": _j(pin["placement_check"])},
        "capture": cap,
        "views": [dict(v) for v in views],
        "gather": gat,
        "pictures": [dict(p) for p in pictures],
        "steps": [
            {
                "kind": r["event_type"].split(".")[0],
                "step": (_j(r["detail"]) or {}).get("step"),
                "label": (_j(r["detail"]) or {}).get("label")
                or (_j(r["detail"]) or {}).get("view"),
                "outcome": (_j(r["detail"]) or {}).get("outcome"),
                "seconds": None if r["duration_ms"] is None else r["duration_ms"] / 1000.0,
                "code": r["code"],
            }
            for r in steps
        ],
    }


async def run_collect(args: argparse.Namespace) -> int:
    import asyncpg

    conn = await asyncpg.connect(_pg_url(args.database_url))
    try:
        for name in ("runs.json", "centre_runs.json"):
            path = args.out / name
            if not path.is_file():
                continue
            runs = _read(path)
            got = {}
            for rid, st in runs.items():
                if st.get("study_id"):
                    got[rid] = await collect_study(conn, st["study_id"])
            _write(args.out / name.replace("runs", "collected"), got)
            print(name, len(got), "studies collected")
    finally:
        await conn.close()
    return 0


# ------------------------------------------------------------------ score

LABELS: Final = ("siding", "roof", "gutter")
#: The draft settings, at their shipped defaults (what a deployment drafts with).
DRAFT_SETTINGS: Final = (
    "measure_drafts_cut_roof",
    "measure_drafts_size_check",
    "measure_drafts_wall_height",
)
TRUTH_KEY: Final = {"siding": "wall_area_gross_sf", "roof": "roof_area_sf", "gutter": "gutter_ft"}


def drafts_of(gather: Mapping[str, Any] | None) -> dict[str, Any]:
    """The rows the product's exterior drafts give from the gather's stored shell, with the
    deployment's draft settings (``MEASURE_DRAFTS_*`` defaults), through the same
    :func:`basis.activities.draft_inputs.shell_source` the pricing activity uses."""
    from basis.activities.draft_inputs import shell_source
    from basis.config import Settings
    from basis.domain import measure_drafts as md
    from basis.errors.codes import E
    from basis.geo import trace

    if gather is None:
        return {"outcome": "no_gather"}
    if gather.get("status") == "failed":
        return {"outcome": "gather_failed", "code": gather.get("code")}
    if gather.get("status") != "succeeded":
        return {"outcome": "not_finished"}
    # The product's own reading of the gather (draft_inputs.exterior_choice).
    found = trace.lidar_trace(gather.get("sources") or [], gather.get("lidar"))
    lidar = gather.get("lidar") or {}
    shell = lidar.get("shell")
    if found["outcome"] == "off":
        return {"outcome": "lidar_off"}
    if found["outcome"] == "none":
        return {"outcome": "no_lidar", "code": found["code"] or E.GEO_NO_LIDAR}
    if found["outcome"] == "failed":
        return {"outcome": "lidar_failed", "code": found["code"]}
    if not isinstance(shell, dict) or shell.get("method") is None:
        return {
            "outcome": "refused",
            "values": {},
            "shell_code": found.get("shell_code") or (shell or {}).get("code"),
            "skipped": {},
            "project": lidar.get("project"),
        }
    default = {k: Settings.model_fields[k].default for k in DRAFT_SETTINGS}
    drafts, skipped = md.exterior_drafts(
        shell_source(str(gather["id"]), lidar, shell),
        {},
        {},
        cut_roof=default["measure_drafts_cut_roof"],
        size_check=default["measure_drafts_size_check"],
        wall_height=default["measure_drafts_wall_height"],
    )
    values: dict[str, float] = {}
    # The quantity the row carries (siding net of openings), for comparing with section 159,
    # which recorded that; ``values`` holds siding's gross face, the drawings' measure.
    net: dict[str, float] = {}
    for label, d in drafts.items():
        if label not in LABELS:
            continue
        values[label] = float(d.shape.quantity if label == "siding" and d.shape else d.quantity)
        net[label] = float(d.quantity)
    labels = [k for k in LABELS if k in values]
    return {
        "outcome": "drafted" if len(labels) == 3 else "partial" if labels else "refused",
        "values": values,
        "net": net,
        "skipped": {k: skipped[k] for k in LABELS if k in skipped},
        "shell_code": shell.get("code"),
        "roof": shell.get("roof_outline") or [],
        "roof_plan_m2": shell.get("roof_plan_m2"),
        "kept_to_footprint": isinstance(shell.get("kept_to_footprint"), dict),
        "project": lidar.get("project"),
        "source": lidar.get("source") or "us-3dep-lidar",
    }


def _ll(value: Any) -> tuple[float, float] | None:
    if not value or len(value) < 2:
        return None
    return float(value[0]), float(value[1])


def place_private(
    point: tuple[float, float] | None, truth: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Where a point lands on a private house's labelled footprint (section 140's rule)."""
    from evals import address_pins as ap

    if point is None:
        return None
    return ap.pin_place(point, truth["ring"], truth.get("neighbours") or [], None)


def place_habs(
    point: tuple[float, float] | None, truth: Mapping[str, Any]
) -> dict[str, Any] | None:
    from evals import address_pins as ap

    if point is None or not truth.get("point"):
        return None
    out: dict[str, Any] = {"to_truth_m": round(ap.ground_m(point, _ll(truth["point"])), 1)}  # type: ignore[arg-type]
    if truth.get("from_search"):
        out["independent"] = False
    return out


def judge_roof(row: Mapping[str, Any], drafted: Mapping[str, Any]) -> str | None:
    """Which building the drafted roof is: the house, another building on record, none on
    record (private: section 140's overlap rule); for a HABS house, whether the roof holds the
    house's measured point."""
    from basis.geo import structures
    from basis.geo.geometry import point_in_ring
    from evals import address_pins as ap

    roof = drafted.get("roof") or []
    if drafted.get("outcome") not in ("drafted", "partial") or len(roof) < 3:
        return None
    truth = row["truth"]
    if row["kind"] == "private":
        at = _ll(truth["centre"])
        assert at is not None
        which, own, _other = ap.name_building(
            roof, truth["ring"], truth.get("neighbours") or [], at
        )
        return which
    point = _ll(truth.get("point"))
    if point is None:
        return None
    ring = [(float(p[0]), float(p[1])) for p in roof]
    if point_in_ring(point[0], point[1], ring):
        return "house"
    return "house_near" if structures.outline_distance_m(point, ring) <= 3.0 else "other"


def against_truth(house_id: str, values: Mapping[str, float]) -> dict[str, Any]:
    from evals import measure_eval as me
    from evals import measure_truth as mt

    house = next((h for h in mt.load_all() if h.id == house_id), None)
    if house is None:
        return {}
    truths = mt.truths(house)
    out: dict[str, Any] = {}
    for label in LABELS:
        t = truths.get(TRUTH_KEY[label])
        v = values.get(label)
        out[label] = {
            "truth": None if t is None else round(t.value, 1),
            "draft": None if v is None else round(v, 1),
            "error_pct": None if t is None or v is None else round(me.error_pct(v, t.value), 1),
        }
    return out


def seconds_by_step(steps: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for s in steps:
        key = f"{s['kind']}:{s['step']}"
        if s.get("seconds") is not None:
            out[key] = round(out.get(key, 0.0) + float(s["seconds"]), 1)
    return out


def score_one(
    row: Mapping[str, Any],
    run: Mapping[str, Any],
    got: Mapping[str, Any],
    centre: Mapping[str, Any] | None,
    before: Mapping[str, Any] | None,
) -> dict[str, Any]:
    pin = got.get("pin") or {}
    check = pin.get("placement_check") or {}
    final = _ll([pin.get("lon"), pin.get("lat")]) if pin.get("lat") is not None else None
    searched = _ll(check.get("searched")) or (final if pin.get("source") == "search" else None)
    place = place_private if row["kind"] == "private" else place_habs
    # A refused pin left unconfirmed is no draft at all: the engineer places it (section 177).
    drafted: dict[str, Any] = (
        {"outcome": "refused_pin"}
        if got.get("gather") is None and refused_pin(pin)
        else drafts_of(got.get("gather"))
    )
    capture = got.get("capture") or {}
    pics = got.get("pictures") or []
    out: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "capture": {
            "status": capture.get("status"),
            "code": capture.get("code"),
            "views": len(got.get("views") or []),
            "notes": capture.get("notes"),
        },
        "place_label": pin.get("place_label"),
        "searched": None if searched is None else list(searched),
        "final": None if final is None else list(final),
        "check": {
            "status": check.get("status"),
            "by": check.get("by"),
            "applied": check.get("applied"),
            "moved_m": check.get("moved_m"),
            "code": check.get("code"),
            "why": check.get("why"),
            "address_point": check.get("address_point"),
            "disagreement": bool(check.get("disagreement")),
        }
        if check
        else None,
        "searched_place": place(searched, row["truth"]),
        "final_place": place(final, row["truth"]),
        "gather": {
            "status": (got.get("gather") or {}).get("status"),
            "code": (got.get("gather") or {}).get("code"),
        },
        "drafts": {k: v for k, v in drafted.items() if k != "roof"},
        "roof_is": judge_roof(row, drafted),
        "pictures": {
            "saved": sum(p["status"] == "saved" for p in pics),
            "missing": sum(p["status"] != "saved" for p in pics),
            "by_source": {
                src: {
                    "saved": sum(p["status"] == "saved" for p in pics if p["source"] == src),
                    "missing": [
                        f"{p['step']}/{p['label']}:{p.get('code')}"
                        for p in pics
                        if p["source"] == src and p["status"] != "saved"
                    ],
                    "bytes": sum(int(p.get("bytes") or 0) for p in pics if p["source"] == src),
                }
                for src in sorted({p["source"] for p in pics})
            },
        },
        "seconds": seconds_by_step(got.get("steps") or []),
        "wall": {
            "capture_s": None
            if run.get("capture_done_t") is None or run.get("capture_asked_t") is None
            else round(run["capture_done_t"] - run["capture_asked_t"], 1),
            "gather_s": None
            if run.get("gather_done_t") is None or run.get("gather_asked_t") is None
            else round(run["gather_done_t"] - run["gather_asked_t"], 1),
        },
    }
    if row["kind"] == "habs":
        out["truth"] = against_truth(row["id"], drafted.get("values") or {})
    if centre is not None:
        cd = drafts_of(centre.get("gather"))
        out["centre"] = {
            "drafts": {k: v for k, v in cd.items() if k != "roof"},
            "roof_is": judge_roof(row, cd),
            "truth": against_truth(row["id"], cd.get("values") or {})
            if row["kind"] == "habs"
            else None,
            "same_roof_iou": _same_roof(drafted.get("roof"), cd.get("roof"), final),
        }
    if before is not None:
        out["section_159"] = {
            "outcome": before.get("outcome"),
            # Section 159 wrote each quantity with its unit ("2818.35 SF").
            "quantities": {
                k: float(str(v).split()[0]) for k, v in (before.get("quantities") or {}).items()
            },
            "overlap": before.get("overlap"),
        }
    return out


def _same_roof(a: Any, b: Any, at: tuple[float, float] | None) -> float | None:
    from evals import address_pins as ap

    if not a or not b or len(a) < 3 or len(b) < 3 or at is None:
        return None
    return round(ap.iou(a, b, at), 3)


def run_score(args: argparse.Namespace) -> int:
    rows = {r["id"]: r for r in _read(args.out / "addresses.json")}
    runs = _read(args.out / "runs.json")
    got = _read(args.out / "collected.json")
    centre = (
        _read(args.out / "centre_collected.json")
        if (args.out / "centre_collected.json").is_file()
        else {}
    )
    before = _read(args.centre_159)["houses"] if args.centre_159 else {}
    scored = []
    for rid, row in rows.items():
        if rid not in got:
            continue
        scored.append(score_one(row, runs.get(rid, {}), got[rid], centre.get(rid), before.get(rid)))
    _write(args.out / "scored.json", scored)
    print(len(scored), "scored")
    return 0


# ------------------------------------------------------------------ parcel

#: Statewide parcel layers with site addresses that the registry does not hold, found free and
#: keyless on 2026-12-16 (EVAL_REPORT 174.6). Measured here only; nothing in the product reads
#: them. ``fields``: the lot id and the one-line site address.
CANDIDATE_LAYERS: Final[tuple[dict[str, Any], ...]] = (
    {
        "id": "wa-parcels-candidate",
        "states": ["WA"],
        "bbox": [-124.9, 45.5, -116.9, 49.1],
        "url": "https://services.arcgis.com/jsIt88o09Q0r1j8h/arcgis/rest/services/"
        "Current_Parcels/FeatureServer/0",
        "fields": {"id": "OBJECTID", "address": "SITUS_ADDRESS"},
    },
    {
        "id": "oh-parcels-candidate",
        "states": ["OH"],
        "bbox": [-84.9, 38.4, -80.5, 42.0],
        "url": "https://services2.arcgis.com/MlJ0G8iWUyC7jAmu/arcgis/rest/services/"
        "OhioStatewidePacels_full_view/FeatureServer/0",
        "fields": {"id": "OBJECTID", "address": "SitusAddressAll"},
    },
    {
        "id": "mt-parcels-candidate",
        "states": ["MT"],
        "bbox": [-116.1, 44.3, -104.0, 49.1],
        "url": "https://gisservice.mt.gov/ArcGIS/rest/services/msdi_cadastral_map_v1/MapServer/1",
        "fields": {"id": "OBJECTID", "address": "AddressLine1"},
    },
)


def candidate_sources() -> list[Any]:
    from basis.geo import registry

    out = []
    for c in CANDIDATE_LAYERS:
        out.append(
            registry.Source.model_validate(
                {
                    "id": c["id"],
                    "kind": "parcels",
                    "name": c["id"],
                    "states": c["states"],
                    "bbox": c["bbox"],
                    "protocol": "arcgis-feature",
                    "url": c["url"],
                    "terms_class": "no-terms-stated",
                    "terms_quote": "measured only (EVAL_REPORT 174)",
                    "terms_url": c["url"],
                    "credit": c["id"],
                    "fields": c["fields"],
                }
            )
        )
    return out


def judge_tie(tie: Any, ring: Sequence[Sequence[float]]) -> dict[str, Any]:
    """The product rule (one building on the lot) and the variant measured beside it (the
    largest of several), each judged against the house's footprint."""
    from evals import address_pins as ap

    def which(f: Any) -> str | None:
        return None if f is None else ("house" if ap.same_ring(list(f.ring), ring) else "other")

    largest = max(tie.on_lot, key=lambda f: f.area_m2) if tie.on_lot else None
    return {
        "strict": which(tie.footprint) or "refused",
        "largest": which(largest) or "refused",
        "house_on_lot": any(ap.same_ring(list(f.ring), ring) for f in tie.on_lot),
        "lots": tie.lots,
        "buildings": tie.buildings,
        "source": tie.source_id,
        "why": tie.why,
    }


async def run_parcel(args: argparse.Namespace) -> int:
    """The parcel tier from section 140's pins: every check that refused for want of a record
    (028, 030), run again with the tier on, through the product's :func:`check_pin`, and the
    tier's own answer with the variant; then a sample of checks that named the house, run
    again with the tier on, which must not change."""
    from basis.geo import pin_check as pc
    from basis.geo import pin_parcel, registry
    from evals import address_pins as ap

    pins_run: Path = args.pins_run
    checks = _read(pins_run / "checks.json")
    pins = _read(pins_run / "pins.json")
    rings = {hid: h["ring"] for hid, h in ap.houses_of(args.coverage)}
    layers = list(registry.load()) + (candidate_sources() if args.candidates else [])
    out_path = args.out / ("parcel_candidates.json" if args.candidates else "parcel.json")
    done: dict[str, Any] = _read(out_path) if out_path.is_file() else {}
    client = ap.EvalClient(host_interval_s=1.0)
    targets: list[tuple[str, str, str]] = []
    for hid, row in sorted(checks.items()):
        for start in ("census", "nominatim"):
            got = row.get(start) or {}
            if got.get("code") in pin_parcel.ANSWERS:
                targets.append((hid, start, "refused"))
    named = [
        (hid, "census", "house")
        for hid, row in sorted(checks.items())
        if (row.get("census") or {}).get("result") == "house"
    ]
    targets += named[:: max(1, len(named) // args.regression)][: args.regression]
    try:
        for hid, start, group in targets:
            key = f"{hid}:{start}"
            if key in done:
                continue
            label = _read(pins_run / "houses" / hid / "label.json")
            line = ap.typed(label["label"])
            pin = tuple(float(v) for v in pins[hid][start]["lonlat"])
            assert len(pin) == 2
            ring = rings[hid]
            t0 = time.monotonic()
            with_tier = await pc.check_pin(
                client,
                line,
                (pin[0], pin[1]),
                radius_m=pc.PIN_RADIUS_M,
                margin_m=pc.PIN_MARGIN_M,
                use_pin=pc.PIN_DECIDES,
                parcels=layers,
            )
            seconds = round(time.monotonic() - t0, 2)
            entry: dict[str, Any] = {
                "group": group,
                "state": label.get("state"),
                "before": (checks[hid].get(start) or {}).get("result"),
                "before_code": (checks[hid].get(start) or {}).get("code"),
                "after": ap.judge_check(with_tier, ring),
                "after_by": with_tier.get("by"),
                "after_status": with_tier.get("status"),
                "parcel": with_tier.get("parcel"),
                "seconds": seconds,
            }
            if group == "refused":
                parts = pc.split_line(line)
                if parts is not None:
                    outcomes: list[dict[str, Any]] = []
                    fps = await pc.footprints_near(client, (pin[0], pin[1]))
                    tie = await pin_parcel.parcel_tie(
                        client, layers, pc.address_key(*parts), (pin[0], pin[1]), fps, outcomes
                    )
                    entry["tier"] = judge_tie(tie, ring)
            done[key] = entry
            print(key, group, entry["before"], "->", entry["after"], entry.get("tier"), flush=True)
            _write(out_path, done)
    finally:
        await client.aclose()
    return 0


async def run_parcel_typed(args: argparse.Namespace) -> int:
    """The parcel tier on this run's own refusals for want of a record: the typed line and the
    search's point, through the product's :func:`check_pin` with the tier on. A private house
    is judged by its footprint; a HABS house by whether the building tied holds its point."""
    from basis.geo import pin_check as pc
    from basis.geo import pin_parcel, registry
    from basis.geo.geometry import point_in_ring
    from evals import address_pins as ap

    rows = {r["id"]: r for r in _read(args.out / "addresses.json")}
    scored = _read(args.out / "scored.json")
    layers = list(registry.load()) + candidate_sources()
    out: dict[str, Any] = {}
    client = ap.EvalClient(host_interval_s=1.0)
    try:
        for s in scored:
            code = (s.get("check") or {}).get("code")
            if code not in pin_parcel.ANSWERS or not s.get("searched"):
                continue
            row = rows[s["id"]]
            pin = (float(s["searched"][0]), float(s["searched"][1]))
            t0 = time.monotonic()
            got = await pc.check_pin(
                client,
                row["line"],
                pin,
                radius_m=pc.PIN_RADIUS_M,
                margin_m=pc.PIN_MARGIN_M,
                use_pin=pc.PIN_DECIDES,
                parcels=layers,
            )
            outline = (got.get("building") or {}).get("outline")
            if row["kind"] == "private":
                after = ap.judge_check(got, row["truth"]["ring"])
            elif outline and row["truth"].get("point"):
                lon, lat = row["truth"]["point"]
                inside = point_in_ring(float(lon), float(lat), outline)
                after = "house" if inside else "other"
            else:
                after = "refused" if got.get("status") == "refused" else "unjudged"
            out[s["id"]] = {
                "kind": row["kind"],
                "before_code": code,
                "after": after,
                "after_by": got.get("by"),
                "parcel": got.get("parcel"),
                "seconds": round(time.monotonic() - t0, 2),
            }
            print(s["id"], code, "->", after, got.get("parcel"), flush=True)
    finally:
        await client.aclose()
    _write(args.out / "parcel_typed.json", out)
    return 0


# ------------------------------------------------------------------ pictures

SHEET_W: Final = 1200
RED: Final = (230, 40, 40)
GREEN: Final = (20, 200, 90)
BLUE: Final = (40, 120, 255)
YELLOW: Final = (255, 210, 0)


def stored_path(storage: Path, uri: str) -> Path:
    """``gs://<bucket>/<name>`` in the local storage's folder (``basis.storage.local``)."""
    rest = uri.removeprefix("gs://")
    return storage / rest


def wrapped(lines: Sequence[str], width_px: int, size: int = 19) -> list[str]:
    """Each line broken at spaces so it fits ``width_px`` in the step pictures' font."""
    from basis.pictures.draw import font

    face = font(size)
    out: list[str] = []
    for line in lines:
        words, cur = line.split(" "), ""
        for w in words:
            trial = w if not cur else f"{cur} {w}"
            if cur and face.getlength(trial) > width_px:
                out.append(cur)
                cur = w
            else:
                cur = trial
        out.append(cur)
    return out


def captioned(picture: Any, title: str, lines: Sequence[str] = (), keys: Any = ()) -> Any:
    from basis.pictures import draw

    return draw.captioned(picture, title, wrapped(lines, picture.width - 32), keys)


def _card(title: str, lines: Sequence[str], width: int = SHEET_W) -> Any:
    from PIL import Image

    return captioned(Image.new("RGB", (width, 8), (250, 250, 248)), title, lines)


def _fit(img: Any, width: int) -> Any:
    if img.width == width:
        return img
    return img.resize((width, max(1, round(img.height * width / img.width))))


def _grid(images: Sequence[Any], cols: int, width: int = SHEET_W) -> Any:
    from PIL import Image

    cell = width // cols
    thumbs = [_fit(i.convert("RGB"), cell) for i in images]
    rows = [thumbs[i : i + cols] for i in range(0, len(thumbs), cols)]
    height = sum(max(t.height for t in r) for r in rows)
    out = Image.new("RGB", (width, max(1, height)), (250, 250, 248))
    y = 0
    for r in rows:
        for k, t in enumerate(r):
            out.paste(t, (k * cell, y))
        y += max(t.height for t in r)
    return out


def to_pixel(point: Sequence[float], view: Mapping[str, Any]) -> tuple[float, float]:
    """A lon/lat on a top-down view (heading 0): PROPERTY_CAPTURE.md section 3, inverted."""
    k = 6_371_008.8 * math.pi / 180
    east = (point[0] - view["lon"]) * k * math.cos(math.radians(view["lat"]))
    north = (point[1] - view["lat"]) * k
    s = float(view["pixel_size_m"])
    return view["width"] / 2 + east / s, view["height"] / 2 - north / s


def _dot(draw: Any, xy: tuple[float, float], colour: tuple[int, int, int], r: int = 11) -> None:
    x, y = xy
    draw.ellipse((x - r, y - r, x + r, y + r), fill=colour, outline=(255, 255, 255), width=3)


def _ring(draw: Any, ring: Sequence[Sequence[float]], view: Mapping[str, Any], colour: Any) -> None:
    pts = [to_pixel(p, view) for p in ring]
    if len(pts) >= 3:
        draw.line([*pts, pts[0]], fill=colour, width=4)


def pin_pictures(
    row: Mapping[str, Any], got: Mapping[str, Any], scored: Mapping[str, Any], storage: Path
) -> list[Any]:
    """Steps 2 and 3: where the search put the pin, and what the check did, on the capture's
    own straight-down view."""
    from PIL import Image, ImageDraw

    view = next((v for v in got.get("views") or [] if v["label"] == "aerial-close"), None)
    check = (got.get("pin") or {}).get("placement_check") or {}
    if view is None or not view.get("pixel_size_m"):
        cap = scored.get("capture") or {}
        return [
            _card(
                "2. Where the search put the pin",
                [
                    "No straight-down picture: the capture "
                    + f"{cap.get('status') or 'did not run'} ({cap.get('code') or 'no code'}).",
                ],
            )
        ]
    base = Image.open(stored_path(storage, view["uri"])).convert("RGB")
    searched = scored.get("searched")
    one = base.copy()
    d = ImageDraw.Draw(one)
    if searched:
        _dot(d, to_pixel(searched, view), RED)
    lines2 = [
        f"The viewer's search for the typed address landed here (red), "
        f"labelled '{(got.get('pin') or {}).get('place_label') or 'no label'}'.",
    ]
    sp = scored.get("searched_place") or {}
    if row["kind"] == "private" and sp:
        lines2.append(
            f"Against the house's footprint on record: {sp.get('place')}, "
            f"{sp.get('to_outline_m')} m from its outline."
        )
    elif sp:
        lines2.append(f"{sp.get('to_truth_m')} m from the house's measured point.")
    two = base.copy()
    d = ImageDraw.Draw(two)
    truth = row["truth"]
    if row["kind"] == "private":
        _ring(d, truth["ring"], view, YELLOW)
    elif truth.get("point"):
        _dot(d, to_pixel(truth["point"], view), YELLOW, 8)
    building = (check.get("building") or {}).get("outline")
    if building:
        _ring(d, building, view, BLUE)
    if searched:
        _dot(d, to_pixel(searched, view), RED, 8)
    final = scored.get("final")
    if final:
        _dot(d, to_pixel(final, view), GREEN)
    status = check.get("status") or "not checked"
    what = {
        "on_building": "the pin is on the building the address names: it stays",
        "moved": f"the address names another building: the pin moved {check.get('moved_m')} m",
        "refused": f"no single building could be tied to the address: {check.get('why')}",
        "unchecked": "the records could not be read: the pin stays unchecked",
    }.get(status, status)
    lines3 = [f"The check: {what}.", f"By: {check.get('by') or 'nothing on record'}."]
    fp = scored.get("final_place") or {}
    if row["kind"] == "private" and fp:
        lines3.append(f"The pin now: {fp.get('place')} (against the footprint on record).")
    keys = [
        (RED, "searched"),
        (GREEN, "pin after the check"),
        (BLUE, "building the address names"),
        (YELLOW, "the house (truth)"),
    ]
    return [
        captioned(_fit(one, SHEET_W), "2. Where the search put the pin", lines2),
        captioned(_fit(two, SHEET_W), "3. What the placement check did", lines3, keys),
    ]


def lidar_picture(got: Mapping[str, Any], scored: Mapping[str, Any], storage: Path) -> Any:
    from PIL import Image

    pics = [
        p
        for p in got.get("pictures") or []
        if p["source"] == "lidar" and p["status"] == "saved" and str(p["uri"]).endswith(".jpg")
    ]
    pics.sort(key=lambda p: p.get("position") or 0)
    g = scored.get("gather") or {}
    dr = scored.get("drafts") or {}
    if not pics:
        return _card(
            "4. The lidar walk",
            [
                f"No walk drawn: gather {g.get('status')} {g.get('code') or ''}; "
                f"drafts: {dr.get('outcome')} {dr.get('code') or ''}.",
            ],
        )
    images = [Image.open(stored_path(storage, p["uri"])) for p in pics]
    return captioned(
        _grid(images, 4),
        "4. The lidar walk (the gather's own seven pictures, at the pin after the check)",
        [
            "1 pin, 2 area read, 3 every dot, 4 roof dots, 5 outline and walls, "
            "6 side slice, 7 drafts on the photo.",
            f"Survey: {dr.get('project')}; drafts: {dr.get('outcome')}"
            + (f" ({dr.get('skipped')})" if dr.get("skipped") else "")
            + f"; the drafted roof is {scored.get('roof_is')}.",
        ],
    )


def earth_picture(got: Mapping[str, Any], storage: Path) -> Any:
    from PIL import Image

    order = ["aerial-close", "aerial-wide", "side-south", "side-west", "side-north", "side-east"]
    views = {v["label"]: v for v in got.get("views") or []}
    images = [Image.open(stored_path(storage, views[k]["uri"])) for k in order if k in views]
    ruler = next(
        (
            p
            for p in got.get("pictures") or []
            if p["source"] == "capture" and p["step"] == "ruler" and p["status"] == "saved"
        ),
        None,
    )
    if ruler is not None:
        images.append(Image.open(stored_path(storage, ruler["uri"])))
    if not images:
        return _card("5. The Earth views", ["No views were taken."])
    return captioned(
        _grid(images, 3),
        "5. The Earth views (signed out), and the ruler that read the ground's height",
        ["Straight down close and wide, the four sides, then the measuring line on screen."],
    )


def truth_picture(row: Mapping[str, Any], scored: Mapping[str, Any]) -> Any:
    dr = scored.get("drafts") or {}
    vals = dr.get("values") or {}
    lines = [f"From the typed address: {dr.get('outcome')}; roof is {scored.get('roof_is')}."]
    centre = scored.get("centre") or {}
    cdr = centre.get("drafts") or {}
    cvals = cdr.get("values") or {}
    units = {"siding": "SF", "roof": "SF", "gutter": "LF"}
    truth = scored.get("truth") or {}
    ctruth = centre.get("truth") or {}
    for label in LABELS:
        t = (truth.get(label) or {}).get("truth")
        a = vals.get(label)
        b = cvals.get(label)
        e = (truth.get(label) or {}).get("error_pct")
        ce = (ctruth.get(label) or {}).get("error_pct")
        lines.append(
            f"{label}: typed address {_q(a)} {units[label]}"
            + (f" ({_pct(e)})" if e is not None else "")
            + f"; building centre {_q(b)}"
            + (f" ({_pct(ce)})" if ce is not None else "")
            + (f"; measured drawings {_q(t)}" if t is not None else "")
        )
    lines.append(
        f"Building centre: {cdr.get('outcome')}, roof is {centre.get('roof_is')}; "
        f"the two drafted roofs overlap {centre.get('same_roof_iou')}."
    )
    before = scored.get("section_159")
    if before:
        lines.append(
            "Section 159 (centre pin, 2026-12-15): "
            f"{before.get('outcome')} {before.get('quantities')}"
        )
    return _card("6. The drafts against the truth", lines)


def _q(v: float | None) -> str:
    return "none" if v is None else f"{v:,.0f}"


def _pct(v: float | None) -> str:
    return "" if v is None else f"{v:+.1f} %"


def run_pictures(args: argparse.Namespace) -> int:
    from PIL import Image

    rows = {r["id"]: r for r in _read(args.out / "addresses.json")}
    got_all = _read(args.out / "collected.json")
    scored = {s["id"]: s for s in _read(args.out / "scored.json")}
    folder = args.out / "pictures"
    for rid, row in rows.items():
        if rid not in scored or rid not in got_all:
            continue
        got, sc = got_all[rid], scored[rid]
        steps = [
            _card(
                f"1. The typed address ({rid})",
                [
                    f"Typed: {row['line']}",
                    "No point was given: the capture searches the line, the check ties it to a "
                    "building, the engineer confirms, the gather measures.",
                ],
            ),
            *pin_pictures(row, got, sc, args.storage),
            lidar_picture(got, sc, args.storage),
            earth_picture(got, args.storage),
            truth_picture(row, sc),
        ]
        out = folder / rid
        out.mkdir(parents=True, exist_ok=True)
        for k, img in enumerate(steps, start=1):
            img.convert("RGB").save(out / f"{k:02d}.jpg", quality=85)
        sheet = Image.new("RGB", (SHEET_W, sum(i.height for i in steps)), (250, 250, 248))
        y = 0
        for img in steps:
            sheet.paste(_fit(img.convert("RGB"), SHEET_W), (0, y))
            y += img.height
        sheet.save(out / "sheet.jpg", quality=80)
        print(rid, "sheet", sheet.size, flush=True)
    return 0


# ------------------------------------------------------------------ report


def _median(values: Sequence[float]) -> float | None:
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    return round(v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2, 1)


def _count(items: Sequence[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        key = str(item)
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))


def _quantity_gap(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> dict[str, Any]:
    """Each quantity drafted from the typed address against the same quantity at the
    building's centre: percent, plus where the typed one is larger."""
    out: dict[str, Any] = {}
    for label in LABELS:
        x, y = (a or {}).get(label), (b or {}).get(label)
        out[label] = None if x is None or not y else round(100.0 * (x - y) / y, 1)
    return out


def summarize(
    rows: Mapping[str, Mapping[str, Any]],
    scored: Sequence[Mapping[str, Any]],
    judged: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Every question of EVAL_REPORT 174, counted over the scored addresses."""
    doc: dict[str, Any] = {"addresses": len(scored), "by_kind": _count([s["kind"] for s in scored])}
    doc["capture"] = {
        "status": _count([s["capture"]["status"] for s in scored]),
        "views": _count([s["capture"]["views"] for s in scored]),
        "notes": _count([n.get("code") for s in scored for n in (s["capture"].get("notes") or [])]),
    }
    doc["check"] = {
        "status": _count([(s.get("check") or {}).get("status") for s in scored]),
        "by": _count([(s.get("check") or {}).get("by") for s in scored]),
        "code": _count([(s.get("check") or {}).get("code") for s in scored]),
        "moved_m": [
            (s["id"], (s.get("check") or {}).get("moved_m"))
            for s in scored
            if (s.get("check") or {}).get("status") == "moved"
        ],
        "disagreement": sum(bool((s.get("check") or {}).get("disagreement")) for s in scored),
    }
    priv = [s for s in scored if s["kind"] == "private"]
    doc["private_place"] = {
        "searched": _count([(s.get("searched_place") or {}).get("place") for s in priv]),
        "final": _count([(s.get("final_place") or {}).get("place") for s in priv]),
        "changes": _count(
            [
                f"{(s.get('searched_place') or {}).get('place')} -> "
                f"{(s.get('final_place') or {}).get('place')}"
                for s in priv
            ]
        ),
    }
    habs = [s for s in scored if s["kind"] == "habs"]
    doc["habs_place"] = [
        {
            "id": s["id"],
            "searched_m": (s.get("searched_place") or {}).get("to_truth_m"),
            "final_m": (s.get("final_place") or {}).get("to_truth_m"),
            "independent": (s.get("searched_place") or {}).get("independent", True),
        }
        for s in habs
    ]
    doc["judged"] = {
        "searched": _count([(judged.get(s["id"]) or {}).get("searched") for s in scored]),
        "final": _count([(judged.get(s["id"]) or {}).get("final") for s in scored]),
        "roof": _count([(judged.get(s["id"]) or {}).get("roof") for s in scored]),
        "rows": {k: dict(v) for k, v in judged.items()},
    }
    doc["gather"] = {
        "status": _count([s["gather"]["status"] for s in scored]),
        "drafts": _count([s["drafts"].get("outcome") for s in scored]),
        "roof_is": _count([s.get("roof_is") for s in scored]),
        "refusal_codes": _count(
            [
                s["drafts"].get("shell_code") or s["drafts"].get("code")
                for s in scored
                if s["drafts"].get("outcome") not in ("drafted",)
            ]
        ),
    }
    truth_rows = []
    for s in habs:
        t = s.get("truth") or {}
        c = (s.get("centre") or {}).get("truth") or {}
        truth_rows.append(
            {
                "id": s["id"],
                "typed": {k: (t.get(k) or {}).get("error_pct") for k in LABELS},
                "centre": {k: (c.get(k) or {}).get("error_pct") for k in LABELS},
                "truth": {k: (t.get(k) or {}).get("truth") for k in LABELS},
            }
        )
    doc["habs_truth"] = truth_rows
    doc["centre"] = [
        {
            "id": s["id"],
            "typed": s["drafts"].get("outcome"),
            "centre": ((s.get("centre") or {}).get("drafts") or {}).get("outcome"),
            "typed_roof_is": s.get("roof_is"),
            "centre_roof_is": (s.get("centre") or {}).get("roof_is"),
            "same_roof_iou": (s.get("centre") or {}).get("same_roof_iou"),
            "gap_pct": _quantity_gap(
                s["drafts"].get("values"),
                ((s.get("centre") or {}).get("drafts") or {}).get("values"),
            ),
        }
        for s in scored
        if s.get("centre")
    ]
    doc["section_159"] = [
        {
            "id": s["id"],
            "typed": s["drafts"].get("outcome"),
            "before": (s.get("section_159") or {}).get("outcome"),
            "gap_pct": _quantity_gap(
                s["drafts"].get("net"), (s.get("section_159") or {}).get("quantities")
            ),
            "centre_gap_pct": _quantity_gap(
                ((s.get("centre") or {}).get("drafts") or {}).get("net"),
                (s.get("section_159") or {}).get("quantities"),
            ),
            "centre_outcome": ((s.get("centre") or {}).get("drafts") or {}).get("outcome"),
        }
        for s in scored
        if s.get("section_159")
    ]
    doc["pictures"] = {
        "saved": sum(s["pictures"]["saved"] for s in scored),
        "missing": sum(s["pictures"]["missing"] for s in scored),
        "by_source": {
            src: {
                "saved": sum(
                    (s["pictures"]["by_source"].get(src) or {}).get("saved", 0) for s in scored
                ),
                "missing": [
                    f"{s['id']}:{m}"
                    for s in scored
                    for m in (s["pictures"]["by_source"].get(src) or {}).get("missing", [])
                ],
                "mb": round(
                    sum((s["pictures"]["by_source"].get(src) or {}).get("bytes", 0) for s in scored)
                    / 1e6,
                    1,
                ),
            }
            for src in ("capture", "lidar")
        },
        "per_address": _count(
            [
                f"capture {(s['pictures']['by_source'].get('capture') or {}).get('saved', 0)}, "
                f"lidar {(s['pictures']['by_source'].get('lidar') or {}).get('saved', 0)}"
                for s in scored
            ]
        ),
    }
    steps = sorted({k for s in scored for k in s["seconds"]})
    doc["seconds"] = {
        k: {
            "n": sum(k in s["seconds"] for s in scored),
            "median": _median([s["seconds"][k] for s in scored if k in s["seconds"]]),
            "max": max(s["seconds"][k] for s in scored if k in s["seconds"]),
        }
        for k in steps
    }
    doc["wall"] = {
        k: {
            "median": _median([s["wall"][k] for s in scored if s["wall"].get(k) is not None]),
            "max": max(
                (s["wall"][k] for s in scored if s["wall"].get(k) is not None), default=None
            ),
        }
        for k in ("capture_s", "gather_s")
    }
    return doc


def markdown_report(doc: Mapping[str, Any], scored: Sequence[Mapping[str, Any]]) -> str:
    """The run's own report: kept in the run's folder (private house ids only, no
    addresses or points)."""
    out = [f"# Typed addresses end to end ({doc['addresses']} addresses)", ""]
    for key in ("capture", "check", "private_place", "judged", "gather", "pictures", "wall"):
        out += [f"## {key}", "", "```", json.dumps(doc[key], indent=1, default=str), "```", ""]
    out += [
        "## per address",
        "",
        "| id | capture | check | by | moved m | searched | final | drafts | roof is | "
        "siding / roof / gutter (typed) | vs centre % | pictures |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in scored:
        chk = s.get("check") or {}
        place = "to_truth_m" if s["kind"] == "habs" else "place"
        vals = s["drafts"].get("values") or {}
        gap: Any = next((c["gap_pct"] for c in doc["centre"] if c["id"] == s["id"]), {})
        out.append(
            f"| {s['id']} | {s['capture']['status']} ({s['capture']['views']}) | "
            f"{chk.get('status')} {chk.get('code') or ''} | {chk.get('by')} | "
            f"{chk.get('moved_m')} | {(s.get('searched_place') or {}).get(place)} | "
            f"{(s.get('final_place') or {}).get(place)} | {s['drafts'].get('outcome')} | "
            f"{s.get('roof_is')} | "
            + " / ".join(_q(vals.get(k)) for k in LABELS)
            + f" | {gap} | {s['pictures']['saved']} saved, {s['pictures']['missing']} missing |"
        )
    out += ["", "## seconds per step", "", "| step | n | median | max |", "|---|---|---|---|"]
    for k, v in doc["seconds"].items():
        out.append(f"| {k} | {v['n']} | {v['median']} | {v['max']} |")
    out += ["", "## HABS against the drawings", "", "```"]
    out += [json.dumps(r) for r in doc["habs_truth"]]
    out += ["```", "", "## section 159 (private, centre pin)", "", "```"]
    out += [json.dumps(r) for r in doc["section_159"]]
    out += ["```", ""]
    return "\n".join(out)


def run_report(args: argparse.Namespace) -> int:
    from evals import record

    rec = record.EvalRun.begin(
        args.out / "report", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rows = {r["id"]: r for r in _read(args.out / "addresses.json")}
    scored = _read(args.out / "scored.json")
    judged_path = args.out / "judged.json"
    judged = _read(judged_path) if judged_path.is_file() else {}
    doc = summarize(rows, scored, judged)
    for name in ("parcel.json", "parcel_candidates.json"):
        if (args.out / name).is_file():
            doc[name.removesuffix(".json")] = summarize_parcel(_read(args.out / name))
    for s in scored:
        finished = s["gather"]["status"] in ("succeeded", "failed") and s["capture"]["status"] in (
            "succeeded",
            "failed",
        )
        rec.case(
            s["id"],
            "passed" if finished else "test_error",
            detail={
                "kind": s["kind"],
                "check": (s.get("check") or {}).get("status"),
                "drafts": s["drafts"].get("outcome"),
                "roof_is": s.get("roof_is"),
                "pictures_missing": s["pictures"]["missing"],
            },
        )
    _write(args.out / "report.json", doc)
    (args.out / "report.md").write_text(markdown_report(doc, scored), encoding="utf-8")
    print(json.dumps({k: doc[k] for k in ("capture", "check", "gather")}, indent=1))
    rec.finish({"addresses": doc["addresses"]})
    return 0


def summarize_parcel(done: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    refused = [v for v in done.values() if v["group"] == "refused"]
    named = [v for v in done.values() if v["group"] == "house"]
    return {
        "refusals": len(refused),
        "by_state": _count([v["state"] for v in refused]),
        "after": _count([v["after"] for v in refused]),
        "strict": _count([(v.get("tier") or {}).get("strict") for v in refused]),
        "largest": _count([(v.get("tier") or {}).get("largest") for v in refused]),
        "why": _count(
            [
                " ".join(((v.get("tier") or {}).get("why") or "tied").split()[1:4])
                if ((v.get("tier") or {}).get("why") or "").split()[:1] != ["no"]
                else ((v.get("tier") or {}).get("why") or "")[:40]
                for v in refused
            ]
        ),
        "regression": {"checked": len(named), "after": _count([v["after"] for v in named])},
        "seconds_median": _median([float(v["seconds"]) for v in refused]),
        "seconds_max": max((float(v["seconds"]) for v in refused), default=None),
    }


# ------------------------------------------------------------------ main


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="evals.typed_address_runs", description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)
    a = sub.add_parser("addresses")
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--labels", type=Path, required=True, help="section 140's first run directory")
    a.add_argument("--coverage", type=Path, required=True, help="section 130's run directory")
    a.add_argument("--private", type=int, default=20)
    r = sub.add_parser("run")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--api", required=True)
    r.add_argument("--signin", type=Path, required=True)
    r.add_argument("--only", default="")
    r.add_argument(
        "--confirm-refused",
        action="store_true",
        help="confirm and gather a pin the check refused (section 174's run); by default it is "
        "recorded as refused, the engineer's to place (EVAL_REPORT 177)",
    )
    r.add_argument(
        "--centre", action="store_true", help="the baseline: gathers at the building's centre"
    )
    c = sub.add_parser("collect")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--database-url", required=True)
    sc = sub.add_parser("score")
    sc.add_argument("--out", type=Path, required=True)
    sc.add_argument("--centre-159", type=Path, default=None, help="section 159's gathers.json")
    pa = sub.add_parser("parcel")
    pa.add_argument("--out", type=Path, required=True)
    pa.add_argument("--pins-run", type=Path, default=None, help="section 140's run directory")
    pa.add_argument("--coverage", type=Path, default=None)
    pa.add_argument("--regression", type=int, default=20)
    pa.add_argument("--candidates", action="store_true", help="add the layers not in the registry")
    pa.add_argument("--typed", action="store_true", help="this run's own refusals instead")
    pi = sub.add_parser("pictures")
    pi.add_argument("--out", type=Path, required=True)
    pi.add_argument("--storage", type=Path, required=True, help="the local storage folder")
    rp = sub.add_parser("report")
    rp.add_argument("--out", type=Path, required=True)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.stage == "addresses":
        return run_addresses(args)
    if args.stage == "run":
        return asyncio.run(run_api(args))
    if args.stage == "collect":
        return asyncio.run(run_collect(args))
    if args.stage == "score":
        return run_score(args)
    if args.stage == "parcel":
        if args.typed:
            return asyncio.run(run_parcel_typed(args))
        if args.pins_run is None or args.coverage is None:
            raise SystemExit("parcel: --pins-run and --coverage, or --typed")
        return asyncio.run(run_parcel(args))
    if args.stage == "report":
        return run_report(args)
    if args.stage == "pictures":
        return run_pictures(args)
    raise SystemExit(f"unknown stage {args.stage}")


if __name__ == "__main__":
    raise SystemExit(main())
