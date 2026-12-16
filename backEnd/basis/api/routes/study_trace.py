"""``GET /v1/ops/studies/{id}/trace``: one study's whole trace, for Basis developers
(docs/api/STUDY_TRACE.md, EVAL_REPORT 164).

Everything recorded about a study in one ordered document: who did what, every step attempt
with its duration, every paid call with its model, tokens, cost and the references to its
stored prompt and answer, the files in and out, and what is missing (``gaps``) or went wrong
(``problems``), with a ``verdict`` that is ``complete`` only when no gap is open
(:func:`basis.audit.study_trace.build_trace`).

Operators only (``OPS_OPERATOR_UIDS``, :func:`~basis.api.operators.require_operator`): a firm
role, owner included, never grants it, and there is no firm-facing form of this route.

Every open is recorded, as an open of a firm's file is (docs/api/OPS_DOCUMENTS.md): before
anything is read, an ``operator.trace_accessed`` row is appended to the study's timeline
(``actor_type`` ``operator``, ``actor_id`` the operator's ``users`` row, ``detail`` the
required ``reason`` and what was asked for), because the trace exposes the firm's prompts
and files. ``reason`` is required; the firm sees the row on its own timeline.

The work stays off the event loop: the rows are read in one short transaction that is closed
before any file is opened, files are hashed on threads, the document is assembled and
serialised on a thread, and the response is a page of entries (``limit``, ``cursor``) or, with
``format=ndjson``, a stream of one JSON line per entry.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from typing import Annotated, Any, Final, Literal

from fastapi import Depends, Query, Response
from fastapi.responses import StreamingResponse

from basis.api.errors import NotFound
from basis.api.operators import require_operator
from basis.api.routes.common import (
    MAX_SEQ_CURSOR_LENGTH,
    get_storage,
    problems,
    read_router,
    seq_cursor,
)
from basis.api.routes.ops_documents import (
    DETAIL_STUDY_NOT_FOUND,
    NO_STORE,
    OPERATOR_ACTOR,
    Reason,
)
from basis.api.schemas.study_trace import StudyTraceOut
from basis.api.users import CurrentUserDep, SessionmakerDep, StudyIdPath
from basis.audit import study_trace
from basis.audit.trace_files import PAYLOAD_ROLES, FileRead, FileRef, read_files, referenced_files
from basis.db.models import Study
from basis.db.repositories.study_event import StudyEventRepository
from basis.db.repositories.study_trace import StudyTraceRepository, TraceRows
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.storage import Storage

ACCESS_EVENT: Final = "operator.trace_accessed"
DEFAULT_PAGE: Final = 500
MAX_PAGE: Final = 2000
#: The route's own payload caps: a page's inlined prompts and answers stay a bounded body.
MAX_PAYLOAD_BYTES: Final = 256 * 1024
MAX_TOTAL_PAYLOAD_BYTES: Final = 8 * 1024 * 1024
JSON_MEDIA_TYPE: Final = "application/json"
NDJSON_MEDIA_TYPE: Final = "application/x-ndjson"
NDJSON_LINES_PER_CHUNK: Final = 200

logger = logging.getLogger(__name__)

reads = read_router(tags=["ops"])

StorageDep = Annotated[Storage, Depends(get_storage)]


def _dump(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _call_ids(entries: list[dict[str, Any]]) -> set[str]:
    return {e["ids"]["call_id"] for e in entries if "call_id" in e["ids"]}


def ndjson_chunks(document: dict[str, Any]) -> Iterator[bytes]:
    """The document as lines: first everything but the entries (``"record": "head"``), then
    one line an entry (``"record": "entry"``). Starlette runs a plain iterator on a thread."""
    head = {key: value for key, value in document.items() if key != "entries"}
    yield _dump({"record": "head", **head}) + b"\n"
    entries = document["entries"]
    for start in range(0, len(entries), NDJSON_LINES_PER_CHUNK):
        yield b"".join(
            _dump({"record": "entry", **entry}) + b"\n"
            for entry in entries[start : start + NDJSON_LINES_PER_CHUNK]
        )


@reads.get(
    "/ops/studies/{study_id}/trace",
    summary="One study's whole trace, any firm (platform operators; every open is recorded)",
    description="Everything recorded about the study in one ordered list with one envelope: "
    "the timeline's events, every paid call with its model, tokens, cost and stored prompt "
    "and answer references (nested under the step attempt it belongs to where that can be "
    "proved), the files in and out, gathers and captures; `totals` per stage and per step; "
    "`problems` (what went wrong) and `gaps` (what the trace cannot show), each naming the "
    "entry and the reason; and a `verdict` whose `complete` is true only when no gap is "
    "open. `verify` opens every stored file the trace names and compares it with its "
    "recorded sha256; `payloads` inlines the page's stored prompts and answers (bounded). "
    "Without `verify` the verdict is never complete. `format=ndjson` streams the whole trace, "
    "one JSON line an entry after a `head` line. Each open appends `operator.trace_accessed` "
    "to the study's timeline (the operator, the reason) before anything is read; the firm "
    "sees it. Operators only (`OPS_OPERATOR_UIDS`; docs/api/STUDY_TRACE.md).",
    response_class=Response,
    dependencies=[Depends(require_operator)],
    responses={
        200: {
            "model": StudyTraceOut,
            "description": "The trace: a page of entries as JSON, or the whole trace as "
            "newline-delimited JSON.",
            "content": {NDJSON_MEDIA_TYPE: {}},
        },
        **problems(403, 404),
    },
)
async def get_study_trace(
    study_id: StudyIdPath,
    reason: Reason,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    storage: StorageDep,
    verify: Annotated[
        bool,
        Query(
            description="Open every stored file the trace names (requests, responses, "
            "exports, signed reports, uploads) and compare it with its recorded sha256."
        ),
    ] = False,
    payloads: Annotated[
        bool,
        Query(
            description="Inline the stored request and response of the page's calls (at "
            "most 256 KiB each and 8 MiB in all; `truncated` marks a cut one)."
        ),
    ] = False,
    format: Annotated[
        Literal["json", "ndjson"],
        Query(description="`json`: one page. `ndjson`: the whole trace, one line an entry."),
    ] = "json",
    limit: Annotated[
        int, Query(ge=1, le=MAX_PAGE, description="Entries per page (`json`).")
    ] = DEFAULT_PAGE,
    cursor: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=MAX_SEQ_CURSOR_LENGTH,
            description="The previous page's `next_cursor` (`json`).",
        ),
    ] = None,
) -> Response:
    after = seq_cursor(cursor)
    why = reason.strip()
    # The open is recorded and committed first, and no transaction is open while the files
    # are read: an open that then fails is still an access that was granted.
    async with session_scope(sessionmaker) as session:
        study = await session.get(Study, study_id)
        if study is None:
            raise NotFound(DETAIL_STUDY_NOT_FOUND, code=E.STUDY_NOT_FOUND)
        await StudyEventRepository(session).record(
            study_id,
            ACCESS_EVENT,
            actor=OPERATOR_ACTOR,
            actor_id=user.id,
            stage=study.current_stage,
            revision=study.revision,
            entity_type="study",
            entity_id=study_id,
            detail={
                "reason": why,
                "verify": verify,
                "payloads": payloads,
                "format": format,
                "limit": limit if format == "json" else None,
                "cursor": after,
            },
        )
    async with session_scope(sessionmaker) as session:
        rows = await StudyTraceRepository(session).load(study_id)
    if rows is None:  # the study was just read, and a study row is never deleted
        raise NotFound(DETAIL_STUDY_NOT_FOUND, code=E.STUDY_NOT_FOUND)
    logger.info(
        "operator opened a study's trace",
        extra={
            "study_id": str(study_id),
            "org_id": str(rows.study.org_id),
            "operator": str(user.id),
            "verify": verify,
            "payloads": payloads,
        },
    )
    whole = format == "ndjson"
    document = await _document(
        rows,
        storage,
        verify=verify,
        payloads=payloads,
        after=None if whole else after,
        limit=None if whole else limit,
    )
    headers = {"Cache-Control": NO_STORE, "X-Content-Type-Options": "nosniff"}
    if whole:
        return StreamingResponse(
            ndjson_chunks(document), media_type=NDJSON_MEDIA_TYPE, headers=headers
        )
    body = await asyncio.to_thread(_dump, document)
    return Response(content=body, media_type=JSON_MEDIA_TYPE, headers=headers)


async def _document(
    rows: TraceRows,
    storage: Storage,
    *,
    verify: bool,
    payloads: bool,
    after: int | None,
    limit: int | None,
) -> dict[str, Any]:
    """The page (``limit`` None: every entry) of the study's trace, with the files opened
    that were asked for: all of them with ``verify``, the page's stored prompts and answers
    with ``payloads``."""

    def cut(document: dict[str, Any]) -> dict[str, Any]:
        size = len(document["entries"]) if limit is None else limit
        return study_trace.page(document, after=after, limit=max(size, 1))

    if not verify and not payloads:
        return cut(await asyncio.to_thread(study_trace.build_trace, rows))
    wanted: set[str] = set()
    if payloads:
        # The page is known only once the entries are ordered, which no file changes.
        wanted = _call_ids(cut(await asyncio.to_thread(study_trace.build_trace, rows))["entries"])

    def in_page(ref: FileRef) -> bool:
        return ref.role in PAYLOAD_ROLES and ref.row_id in wanted

    refs = referenced_files(rows)
    files: dict[str, FileRead] = await read_files(
        storage,
        refs if verify else [ref for ref in refs if in_page(ref)],
        keep=in_page if payloads else None,
        max_payload_bytes=MAX_PAYLOAD_BYTES,
        max_total_payload_bytes=MAX_TOTAL_PAYLOAD_BYTES,
    )
    return cut(
        await asyncio.to_thread(
            study_trace.build_trace,
            rows,
            files=files,
            payload_ids=wanted if payloads else None,
            max_payload_bytes=MAX_PAYLOAD_BYTES,
            max_total_payload_bytes=MAX_TOTAL_PAYLOAD_BYTES,
        )
    )


__all__ = ["ACCESS_EVENT", "reads"]
