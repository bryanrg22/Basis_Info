"""``python -m basis.audit.study_trace <study id>``: one study's trace at a terminal
(docs/api/STUDY_TRACE.md section 7, EVAL_REPORT 164). For Basis developers.

::

    python -m basis.audit.study_trace <study id>                  # the console view
    python -m basis.audit.study_trace <study id> --verify         # and open every stored file
    python -m basis.audit.study_trace <study id> --out trace.json --payloads
    python -m basis.audit.study_trace <study id> --follow         # watch a running study
    python -m basis.audit.study_trace <study id> --save-pictures DIR  # open every step picture

The console view is one aligned line per entry: the time (UTC), the time since the trace's
first entry, the kind, the name (a step's calls indented under it), who, the attempt, the
duration, a call's tokens and cost, and the status and code. It ends with the totals, then
what went wrong (``problems``), then what the trace cannot show (``gaps``), then what it does
not check, and last the verdict: nothing that is missing is left off the screen.

``--out FILE`` writes the whole document as one JSON file. ``--verify`` opens every stored
file the trace names (requests, responses, exports, signed reports, uploads) and compares
its bytes with the recorded sha256; ``--payloads`` also inlines each call's stored request
and response (bounded per file and in total; it implies ``--verify``). Without either, the
trace says the files were not checked and is never ``complete``. ``--follow`` prints new
entries as they are written, polling ``study_events`` by ``seq`` and ``llm_calls`` by time,
until the study waits at a review gate or ends. ``--save-pictures DIR`` copies every saved step
picture (EVAL_REPORT 170: a lidar step, a capture's screenshot, a photo's marks) into ``DIR``,
each only after its bytes hash to the recorded sha256 (it implies ``--verify``).

Reads ``BASIS_ENV``, ``DATABASE_URL`` and ``GCS_BUCKET`` like every process; without
``GCS_BUCKET`` the stored files are read from the local storage directory (``--storage-dir``,
default the one the API uses in dev). **It never writes**: every read runs in a transaction
PostgreSQL refuses writes in, and opening a trace this way is not recorded on the study's
timeline (the operator route records it; this command needs the database's own credentials).

Exit status: 0 when the trace is complete and healthy, 1 when it has an open gap or problem,
2 for a bad argument, 3 when there is no such study.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final, TextIO

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.audit import study_trace
from basis.audit.trace_files import (
    DEFAULT_MAX_PAYLOAD_BYTES,
    DEFAULT_MAX_TOTAL_PAYLOAD_BYTES,
    PAYLOAD_ROLES,
    FileRead,
    read_files,
    referenced_files,
)
from basis.db.repositories.study_trace import StudyTraceRepository, TraceRows, read_only
from basis.storage import Storage

PROG: Final = "python -m basis.audit.study_trace"
EXIT_OK: Final = 0
EXIT_FINDINGS: Final = 1
EXIT_USAGE: Final = 2
EXIT_NO_STUDY: Final = 3
DEFAULT_INTERVAL_S: Final = 2.0
#: The statuses at which ``--follow`` stops: the study waits for an engineer, or is done.
SETTLED: Final = frozenset({"waiting_review", "completed", "failed", "archived", "stalled"})
#: A finding prints this many of its entries unless ``--every-finding`` is given.
ITEMS_SHOWN: Final = 5
NAME_WIDTH: Final = 46
WHO_WIDTH: Final = 18
_UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

HEADER: Final = (
    f"{'TIME (UTC)':<23}  {'+ELAPSED':>13}  {'KIND':<15} {'NAME':<{NAME_WIDTH}} "
    f"{'WHO':<{WHO_WIDTH}} {'ATT':>3} {'DURATION':>9}  {'TOKENS IN/OUT':>15} {'COST USD':>9}  "
    "STATUS"
)


# --------------------------------------------------------------------------- rendering


def _parse(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 2] + ".."


def short(text: str) -> str:
    """``text`` with every UUID cut to its first eight characters."""
    return _UUID.sub(lambda match: match.group(0)[:8], text)


def elapsed(ms: int) -> str:
    """``+HH:MM:SS.mmm`` (``+Nd`` first once past a day); a negative value keeps its sign."""
    sign = "-" if ms < 0 else "+"
    ms = abs(ms)
    days, rest = divmod(ms, 86_400_000)
    hours, rest = divmod(rest, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    clock = f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    return f"{sign}{days}d{clock}" if days else f"{sign}{clock}"


def duration(ms: int | None) -> str:
    if ms is None:
        return "-"
    if ms < 1000:
        return f"{ms}ms"
    if ms < 60_000:
        return f"{ms / 1000:.2f}s"
    if ms < 3_600_000:
        return f"{ms // 60_000}m{(ms % 60_000) // 1000:02d}s"
    return f"{ms // 3_600_000}h{(ms % 3_600_000) // 60_000:02d}m"


def _who(entry: dict[str, Any]) -> str:
    actor = entry["actor"]
    return actor["display"] or (
        actor["type"] if actor["user_id"] is None else f"{actor['type']} {actor['user_id'][:8]}"
    )


def _spend(entry: dict[str, Any]) -> tuple[str, str]:
    """The tokens and the cost columns: a call's own, a step's calls summed."""
    detail = entry["detail"]
    if entry["kind"] in (study_trace.KIND_MODEL_CALL, study_trace.KIND_EXTERNAL_CALL):
        tokens = (
            f"{detail['input_tokens']}/{detail['output_tokens']}"
            if entry["kind"] == study_trace.KIND_MODEL_CALL
            else f"{detail['quantity'] or '-'} {detail['unit'] or ''}".strip()
        )
        return tokens, f"{float(detail['cost_usd']):.4f}"
    calls = detail.get("calls")
    if isinstance(calls, dict):
        return (
            f"{calls['input_tokens']}/{calls['output_tokens']}",
            f"{float(calls['cost_usd']):.4f}",
        )
    return "-", "-"


def _is_start(entry: dict[str, Any]) -> bool:
    event = str(entry["detail"].get("event") or "")
    return event == study_trace.STEP_STARTED or event.endswith(study_trace.WORK_STEP_STARTED)


def _name(entry: dict[str, Any]) -> str:
    name = short(str(entry["name"]))
    detail = entry["detail"]
    if entry["kind"] in (study_trace.KIND_MODEL_CALL, study_trace.KIND_EXTERNAL_CALL):
        # The marker first: the column is cut at its width, and this must not be what goes.
        if detail.get("unattached"):
            name = f"[unattached] {name}"
        prompt = detail.get("prompt_version") or detail.get("prompt_name")
        if prompt:
            name += f" {prompt}"
    elif entry["kind"] == study_trace.KIND_PICTURE:
        picture = detail.get("picture") or {}
        name += f" {picture.get('source')} {picture.get('label')}"
    elif _is_start(entry):
        # An attempt's or a work step's start row (EVAL_REPORT 167); its end follows.
        name += " (start)"
    elif entry["kind"] == study_trace.KIND_STAGE and entry["stage"]:
        name += f" {entry['stage']}"
        if entry["revision"] is not None:
            name += f" r{entry['revision']}"
    return "  " * int(entry["depth"]) + name


def entry_line(entry: dict[str, Any], first_at: datetime | None) -> str:
    """One aligned line for an entry."""
    at = _parse(entry["at"])
    assert at is not None
    stamp = at.strftime("%Y-%m-%d %H:%M:%S.") + f"{at.microsecond // 1000:03d}"
    since = elapsed(0 if first_at is None else int((at - first_at).total_seconds() * 1000))
    attempt = (entry["step"] or {}).get("attempt")
    tokens, cost = _spend(entry)
    status = " ".join(str(v) for v in (entry["status"], entry["code"]) if v) or "-"
    return (
        f"{stamp:<23}  {since:>13}  {entry['kind']:<15} "
        f"{_clip(_name(entry), NAME_WIDTH):<{NAME_WIDTH}} "
        f"{_clip(_who(entry), WHO_WIDTH):<{WHO_WIDTH}} "
        f"{'-' if attempt is None else attempt:>3} {duration(entry['duration_ms']):>9}  "
        f"{tokens:>15} {cost:>9}  {status}"
    )


def head_lines(document: dict[str, Any]) -> list[str]:
    study = document["study"]
    lines = [
        f"study     {study['id']}  {study['name']}",
        f"firm      {study['org']['id']}  {study['org']['name'] or '-'}",
        f"created   {study['created_at']} by {study['created_by']['display'] or '-'} "
        f"({study['created_by']['user_id']})",
        f"state     {study['status']} at {study['stage']}, revision {study['revision']}"
        + (f", purged {study['purged_at']}" if study["purged_at"] else ""),
        f"workflow  {study['workflow_id'] or '-'}",
    ]
    for run in study["runs"]:
        lines.append(
            f"run       {run['id']}  temporal {run['run_id']}  {run['started_at']} to "
            f"{run['ended_at'] or '(open)'}  {run['outcome'] or '-'}  "
            f"version {run['workflow_version']}"
        )
    return lines


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return [
        "  "
        + "  ".join(
            c.ljust(w) if i == 0 else c.rjust(w)
            for i, (c, w) in enumerate(zip(row, widths, strict=True))
        )
        for row in rows
    ]


def totals_lines(document: dict[str, Any]) -> list[str]:
    totals = document["totals"]
    study = totals["study"]
    lines = [
        "",
        "TOTALS",
        f"  entries {study['entries']} ({study['events']} events of {study['event_types']} "
        f"types), from {study['first_at']} to {study['last_at']}"
        + ("" if study["span_ms"] is None else f" ({duration(study['span_ms'])})"),
        f"  runs {study['runs']}, steps {study['steps']}, attempts {study['step_attempts']}, "
        f"failed or cancelled {study['step_failures']}, step time {duration(study['step_ms'])}",
        f"  model calls {study['model_calls']}, other paid calls {study['external_calls']}, "
        f"call errors {study['call_errors']}, tokens in {study['input_tokens']} "
        f"(cached {study['cache_read_input_tokens']}), out {study['output_tokens']} "
        f"(reasoning {study['reasoning_output_tokens']}), cost ${float(study['cost_usd']):.4f}",
        "  by kind: "
        + ", ".join(f"{kind} {count}" for kind, count in totals["by_kind"].items() if count),
        "",
        "BY STAGE",
    ]
    rows = [
        [
            "stage",
            "visits",
            "time",
            "review wait",
            "attempts",
            "failed",
            "step time",
            "calls",
            "tokens in",
            "tokens out",
            "cost",
        ]
    ]
    for line in totals["by_stage"]:
        rows.append(
            [
                str(line["stage"] or "(none)"),
                str(line["visits"]),
                duration(line["time_ms"]),
                duration(line["review_wait_ms"]),
                str(line["step_attempts"]),
                str(line["step_failures"]),
                duration(line["step_ms"]),
                str(line["model_calls"] + line["external_calls"]),
                str(line["input_tokens"]),
                str(line["output_tokens"]),
                f"{float(line['cost_usd']):.4f}",
            ]
        )
    lines += _table(rows)
    lines += ["", "BY STEP"]
    rows = [
        [
            "activity",
            "steps",
            "attempts",
            "failed",
            "step time",
            "longest",
            "calls",
            "tokens in",
            "tokens out",
            "cost",
        ]
    ]
    for line in totals["by_step"]:
        rows.append(
            [
                str(line["activity"] or "(none)"),
                str(line["steps"]),
                str(line["step_attempts"]),
                str(line["step_failures"]),
                duration(line["step_ms"]),
                duration(line["step_ms_max"]),
                str(line["model_calls"] + line["external_calls"]),
                str(line["input_tokens"]),
                str(line["output_tokens"]),
                f"{float(line['cost_usd']):.4f}",
            ]
        )
    lines += _table(rows)
    return lines


def finding_lines(title: str, findings: list[dict[str, Any]], shown: int | None) -> list[str]:
    """A findings block: every code with its count, and its entries (the first ``shown``,
    None for all the document holds) with the reason of each."""
    count = sum(f["count"] for f in findings)
    opened = sum(f["open"] for f in findings)
    lines = ["", f"{title}: {count} ({opened} open)" if findings else f"{title}: none"]
    for finding in findings:
        lines.append(
            f"  {finding['code']}: {finding['count']} ({finding['open']} open). {finding['what']}"
        )
        items = finding["items"] if shown is None else finding["items"][:shown]
        for item in items:
            where = "-" if item["entry"] is None else f"#{item['entry']}"
            state = "open" if item["open"] else "resolved"
            lines.append(f"    {where:>6}  {state:<8}  {short(item['reason'])}")
        hidden = finding["count"] - len(items)
        if hidden:
            lines.append(
                f"    ... and {hidden} more of this code (--every-finding prints them; "
                "--out writes them)"
            )
    return lines


def request_lines(document: dict[str, Any], shown: int | None) -> list[str]:
    """The API requests on the trace (EVAL_REPORT 166): each id with its users and what it
    reached (the first ``shown``, None for all)."""
    requests = document.get("requests", [])
    lines = ["", f"REQUESTS (API request ids on the trace): {len(requests)}"]
    if not requests:
        return lines
    rows = [["request id", "entries", "events", "steps", "calls", "cost", "runs", "users"]]
    chosen = requests if shown is None else requests[:shown]
    for row in chosen:
        rows.append(
            [
                row["request_id"],
                f"#{row['first_seq']}-#{row['last_seq']}",
                str(row["events"]),
                str(row["steps"]),
                str(row["calls"]),
                f"{float(row['cost_usd']):.4f}",
                str(len(row["runs_started"])),
                ", ".join(u[:8] for u in row["user_ids"]) or "-",
            ]
        )
    lines += _table(rows)
    if len(chosen) < len(requests):
        lines.append(f"  ... and {len(requests) - len(chosen)} more (--out writes them)")
    return lines


def tail_lines(document: dict[str, Any], *, shown: int | None = ITEMS_SHOWN) -> list[str]:
    """Everything after the entries: totals, requests, problems, gaps, what is not checked,
    the verdict (last, so it is what is left on the screen)."""
    lines = totals_lines(document)
    lines += request_lines(document, shown)
    lines += finding_lines("PROBLEMS (what the rows say went wrong)", document["problems"], shown)
    lines += finding_lines(
        "GAPS (what this trace cannot show, or what does not add up)", document["gaps"], shown
    )
    lines += ["", "NOT CHECKED (no gap above does not mean these are fine)"]
    lines += [f"  - {text}" for text in document["not_checked"] + document["known_limits"]]
    pictures = document["pictures"]
    if pictures["saved"] or pictures["missing"]:
        by = ", ".join(
            f"{source} {n['saved']} saved {n['missing']} missing"
            for source, n in pictures["by_source"].items()
        )
        lines += [
            "",
            f"pictures: {pictures['saved']} saved ({pictures['bytes']} bytes), "
            f"{pictures['missing']} missing; {by}",
        ]
    payloads = document["payloads"]
    if payloads["requested"]:
        lines += [
            "",
            f"payloads: {payloads['included']} inlined ({payloads['bytes']} bytes), "
            f"{payloads['truncated']} truncated, {payloads['omitted']} left out at the total "
            f"cap, {payloads['missing']} not read",
        ]
    verdict = document["verdict"]
    lines += [
        "",
        "VERDICT  "
        + verdict["summary"]
        + ("" if verdict["files_checked"] else " Stored files were NOT opened (--verify)."),
    ]
    return lines


def render(document: dict[str, Any], *, shown: int | None = ITEMS_SHOWN) -> list[str]:
    """The whole console view of a document."""
    first_at = _parse(document["totals"]["study"]["first_at"])
    lines = head_lines(document) + ["", HEADER]
    lines += [entry_line(entry, first_at) for entry in document["entries"]]
    return lines + tail_lines(document, shown=shown)


# --------------------------------------------------------------------------- reading


async def load(
    sessionmaker: async_sessionmaker[AsyncSession], study_id: uuid.UUID
) -> TraceRows | None:
    async with read_only(sessionmaker) as session:
        return await StudyTraceRepository(session).load(study_id)


async def refresh(sessionmaker: async_sessionmaker[AsyncSession], rows: TraceRows) -> TraceRows:
    async with read_only(sessionmaker) as session:
        return await StudyTraceRepository(session).refresh(rows)


async def document_for(
    rows: TraceRows,
    storage: Storage | None,
    *,
    verify: bool,
    payloads: bool,
    max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
    max_total_payload_bytes: int = DEFAULT_MAX_TOTAL_PAYLOAD_BYTES,
) -> dict[str, Any]:
    """The trace of ``rows``, with the stored files opened when ``verify`` or ``payloads``
    asks (hashing and assembly on threads, never on the event loop)."""
    files: dict[str, FileRead] | None = None
    if (verify or payloads) and storage is not None:
        files = await read_files(
            storage,
            referenced_files(rows),
            keep=(lambda ref: ref.role in PAYLOAD_ROLES) if payloads else None,
            max_payload_bytes=max_payload_bytes,
            max_total_payload_bytes=max_total_payload_bytes,
        )
    return await asyncio.to_thread(
        study_trace.build_trace,
        rows,
        files=files,
        payload_ids=[str(call.id) for call in rows.calls] if payloads else None,
        max_payload_bytes=max_payload_bytes,
        max_total_payload_bytes=max_total_payload_bytes,
    )


def exit_status(document: dict[str, Any]) -> int:
    verdict = document["verdict"]
    return EXIT_OK if verdict["complete"] and verdict["healthy"] else EXIT_FINDINGS


def write_document(document: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


async def follow(
    sessionmaker: async_sessionmaker[AsyncSession],
    rows: TraceRows,
    *,
    out: TextIO,
    interval: float = DEFAULT_INTERVAL_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    max_polls: int | None = None,
) -> TraceRows:
    """Print each entry once as it appears, reading again every ``interval`` seconds, until
    the study is settled (:data:`SETTLED`) and a read brought nothing new; returns the rows
    as last read. A step shows as ``open`` when it starts and again when its end row is
    written; a call shows when its ledger row is. ``max_polls`` bounds the reads (tests)."""
    printed: set[tuple[str, str]] = set()
    first_at: datetime | None = None
    polls = 0
    while True:
        document = await asyncio.to_thread(study_trace.build_trace, rows)
        if first_at is None:
            first_at = _parse(document["totals"]["study"]["first_at"])
        fresh = 0
        for entry in document["entries"]:
            key = (entry["ids"]["source"], entry["ids"]["id"])
            if key not in printed:
                printed.add(key)
                fresh += 1
                print(entry_line(entry, first_at), file=out, flush=True)
        polls += 1
        # Settled on the first read: everything is printed. Later: one more read that
        # brings nothing, so rows written with the last step are not cut off.
        if rows.study.status.value in SETTLED and (fresh == 0 or polls == 1):
            return rows
        if max_polls is not None and polls >= max_polls:
            return rows
        await sleep(interval)
        rows = await refresh(sessionmaker, rows)


# --------------------------------------------------------------------------- the command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="One study's whole trace, at a terminal or as one JSON file. Read-only.",
    )
    parser.add_argument("study_id", type=uuid.UUID, help="the study's id")
    parser.add_argument("--out", type=Path, default=None, help="write the document here (JSON)")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="open every stored file the trace names and compare it with its recorded sha256",
    )
    parser.add_argument(
        "--payloads",
        action="store_true",
        help="inline each call's stored request and response (implies --verify)",
    )
    parser.add_argument(
        "--max-payload-bytes", type=int, default=DEFAULT_MAX_PAYLOAD_BYTES, metavar="N"
    )
    parser.add_argument(
        "--max-total-payload-bytes",
        type=int,
        default=DEFAULT_MAX_TOTAL_PAYLOAD_BYTES,
        metavar="N",
    )
    parser.add_argument(
        "--follow",
        action="store_true",
        help="keep printing new entries until the study waits at a review gate or ends",
    )
    parser.add_argument(
        "--interval", type=float, default=DEFAULT_INTERVAL_S, help="seconds between reads"
    )
    parser.add_argument(
        "--storage-dir",
        type=Path,
        default=None,
        help="local storage root (the folder that holds the bucket folders), instead of the "
        "default storage",
    )
    parser.add_argument(
        "--save-pictures",
        type=Path,
        default=None,
        metavar="DIR",
        help="copy every saved step picture (EVAL_REPORT 170) into DIR to open them, each "
        "checked against its recorded sha256 first (implies --verify)",
    )
    parser.add_argument(
        "--every-finding", action="store_true", help="print every entry of every finding"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="no entry lines: the head and the summary only"
    )
    return parser


def _storage(args: argparse.Namespace, settings: Any) -> Storage:
    if args.storage_dir is not None:
        from basis.storage import LocalStorage

        return LocalStorage(args.storage_dir)
    from basis.api.app import default_storage

    return default_storage(settings)[0]


async def run(
    args: argparse.Namespace,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage | None,
    *,
    out: TextIO,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    """The command against a sessionmaker and a storage (None: no stored file is opened)."""
    rows = await load(sessionmaker, args.study_id)
    if rows is None:
        print(f"no study {args.study_id}", file=sys.stderr)
        return EXIT_NO_STUDY
    shown = None if args.every_finding else ITEMS_SHOWN
    if args.follow:
        for line in [
            *head_lines(await asyncio.to_thread(study_trace.build_trace, rows)),
            "",
            HEADER,
        ]:
            print(line, file=out)
        rows = await follow(sessionmaker, rows, out=out, interval=args.interval, sleep=sleep)
    document = await document_for(
        rows,
        storage,
        verify=args.verify or args.payloads or args.save_pictures is not None,
        payloads=args.payloads,
        max_payload_bytes=args.max_payload_bytes,
        max_total_payload_bytes=args.max_total_payload_bytes,
    )
    if args.follow:
        lines = tail_lines(document, shown=shown)
    elif args.quiet:
        lines = head_lines(document) + tail_lines(document, shown=shown)
    else:
        lines = render(document, shown=shown)
    for line in lines:
        print(line, file=out)
    if args.out is not None:
        await asyncio.to_thread(write_document, document, args.out)
        print(f"wrote {args.out}", file=out)
    if args.save_pictures is not None and storage is not None:
        for line in await save_pictures(storage, document, args.save_pictures):
            print(line, file=out)
    return exit_status(document)


_EXTENSIONS: Final = {"image/jpeg": ".jpg", "image/png": ".png", "application/x-npz": ".npz"}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def save_pictures(storage: Storage, document: dict[str, Any], folder: Path) -> list[str]:
    """Copy every saved step picture the document lists into ``folder`` as
    ``<seq>-<source>-<label><ext>``, only where its bytes still hash to the recorded sha256
    (a picture that does not is named, never written). Returns what was done, a line each."""
    lines: list[str] = []
    wrote = 0
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    for entry in document["entries"]:
        if entry["kind"] != study_trace.KIND_PICTURE:
            continue
        picture = entry["detail"]["picture"]
        if picture["status"] != "saved" or not picture["uri"]:
            continue
        try:
            data = await storage.read(picture["uri"])
        except Exception as exc:
            lines.append(f"  not saved: {picture['uri']} ({type(exc).__name__})")
            continue
        digest = await asyncio.to_thread(_sha256, data)
        if digest != picture["sha256"]:
            lines.append(f"  not saved: {picture['uri']} (its bytes no longer match the sha256)")
            continue
        extension = _EXTENSIONS.get(str(picture["content_type"]), "")
        safe = "".join(c if c.isalnum() or c in "-." else "-" for c in str(picture["label"]))
        name = f"{entry['seq']:04d}-{picture['source']}-{safe}{extension}"
        await asyncio.to_thread((folder / name).write_bytes, data)
        wrote += 1
    lines.insert(0, f"saved {wrote} picture{'s' if wrote != 1 else ''} into {folder}")
    return lines


async def _main(args: argparse.Namespace) -> int:
    from basis.config import get_settings
    from basis.db.engine import create_engine
    from basis.db.session import create_sessionmaker

    settings = get_settings()
    engine = create_engine(settings)
    try:
        wants = args.verify or args.payloads or args.save_pictures is not None
        storage = _storage(args, settings) if wants else None
        return await run(args, create_sessionmaker(engine), storage, out=sys.stdout)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.interval <= 0:
        print("--interval must be positive", file=sys.stderr)
        return EXIT_USAGE
    if args.max_payload_bytes < 0 or args.max_total_payload_bytes < 0:
        print("the payload caps cannot be negative", file=sys.stderr)
        return EXIT_USAGE
    try:
        return asyncio.run(_main(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
