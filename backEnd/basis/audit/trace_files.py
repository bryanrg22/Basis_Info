"""The stored files a study's trace names, and what reading them found
(:mod:`basis.audit.study_trace`, docs/api/STUDY_TRACE.md section 6).

A trace names files by URI with the sha256 recorded when they were written: each paid call's
stored request and response (``llm_calls``), each export and its report files
(``export.written``), each signed report (``report_signatures``), each confirmed upload
(``documents``) and each saved step picture (``step_pictures``, EVAL_REPORT 170).
:func:`referenced_files` lists them from the rows (pure);
:func:`read_files` opens each one through the storage abstraction and returns what it found:
whether the object exists, its size and the sha256 of its bytes (hashed on a thread, never on
the event loop), and its bytes where the caller asked to keep them (a call's request and
response, bounded per file and in total). The builder compares what was found with what was
recorded; nothing here decides what is a gap.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final

from basis.db.repositories.study_trace import TraceRows
from basis.storage.base import ObjectNotFound, Storage

ROLE_REQUEST: Final = "request"
ROLE_RESPONSE: Final = "response"
ROLE_EXPORT: Final = "export"
ROLE_REPORT: Final = "report"
ROLE_ASSETS_CSV: Final = "assets_csv"
ROLE_SIGNED_REPORT: Final = "signed_report"
ROLE_UPLOAD: Final = "upload"
#: A step picture (EVAL_REPORT 170); the role carries the source and step after a colon.
ROLE_PICTURE: Final = "picture"
#: The roles whose bytes are a model call's prompt or answer (what ``payloads`` inlines).
PAYLOAD_ROLES: Final = frozenset({ROLE_REQUEST, ROLE_RESPONSE})

DEFAULT_MAX_PAYLOAD_BYTES: Final = 256 * 1024
DEFAULT_MAX_TOTAL_PAYLOAD_BYTES: Final = 32 * 1024 * 1024
READ_CONCURRENCY: Final = 8
EXPORT_EVENT: Final = "export.written"


@dataclass(frozen=True, slots=True)
class FileRef:
    """One stored file a row names: where it is, the sha256 recorded for it (None when the
    row recorded none), what it is, and the row."""

    uri: str
    sha256: str | None
    role: str
    source: str  # the table of the row that names it
    row_id: str


@dataclass(frozen=True, slots=True)
class FileRead:
    """What opening one URI found. ``present`` False: the object does not exist. ``error``:
    it could not be read for another reason (the storage's error type; the URI is not one
    the storage can address). ``content`` holds at most the caller's per-file cap of the
    bytes, and only where the caller asked to keep them; ``kept`` False with ``content`` None
    on a file that was to be kept means the total cap was reached before it."""

    present: bool
    size: int | None = None
    sha256: str | None = None
    content: bytes | None = None
    kept: bool = False
    error: str | None = None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def referenced_files(rows: TraceRows) -> list[FileRef]:
    """Every stored file the study's rows name, in the rows' order."""
    refs: list[FileRef] = []
    for call in rows.calls:
        if call.request_uri:
            refs.append(
                FileRef(
                    call.request_uri, call.request_sha256, ROLE_REQUEST, "llm_calls", str(call.id)
                )
            )
        if call.response_uri:
            refs.append(
                FileRef(
                    call.response_uri,
                    call.response_sha256,
                    ROLE_RESPONSE,
                    "llm_calls",
                    str(call.id),
                )
            )
    for event in rows.events:
        if event.event_type != EXPORT_EVENT or not isinstance(event.detail, dict):
            continue
        refs.extend(export_files(event.detail, str(event.id)))
    for signature in rows.signatures:
        refs.append(
            FileRef(
                signature.pdf_uri,
                signature.pdf_sha256,
                ROLE_SIGNED_REPORT,
                "report_signatures",
                str(signature.id),
            )
        )
    for document in rows.documents:
        if document.uploaded_at is not None:
            refs.append(
                FileRef(
                    document.gcs_uri, document.sha256, ROLE_UPLOAD, "documents", str(document.id)
                )
            )
    for picture in rows.pictures:
        if picture.status == "saved" and picture.uri:
            refs.append(
                FileRef(
                    picture.uri,
                    picture.sha256,
                    f"{ROLE_PICTURE}:{picture.source}:{picture.step}",
                    "step_pictures",
                    str(picture.id),
                )
            )
    return refs


def export_files(detail: dict[str, object], row_id: str) -> list[FileRef]:
    """The files one ``export.written`` event names: the export itself with its sha256, the
    assets table (the event records no sha256 for it) and each report file with its own."""
    refs: list[FileRef] = []
    uri = _text(detail.get("uri"))
    if uri is not None:
        refs.append(FileRef(uri, _text(detail.get("sha256")), ROLE_EXPORT, "study_events", row_id))
    table = _text(detail.get("assets_csv"))
    if table is not None:
        refs.append(FileRef(table, None, ROLE_ASSETS_CSV, "study_events", row_id))
    report = detail.get("report")
    files = report.get("files") if isinstance(report, dict) else None
    if isinstance(files, dict):
        for name in sorted(files):
            entry = files[name]
            if isinstance(entry, dict) and _text(entry.get("uri")) is not None:
                refs.append(
                    FileRef(
                        str(entry["uri"]),
                        _text(entry.get("sha256")),
                        f"{ROLE_REPORT}:{name}",
                        "study_events",
                        row_id,
                    )
                )
    return refs


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def read_files(
    storage: Storage,
    refs: Iterable[FileRef],
    *,
    keep: Callable[[FileRef], bool] | None = None,
    max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
    max_total_payload_bytes: int = DEFAULT_MAX_TOTAL_PAYLOAD_BYTES,
) -> dict[str, FileRead]:
    """Open every file once (by URI) and return what was found, keyed by URI.

    ``keep`` chooses the files whose bytes are returned (None: none): at most
    ``max_payload_bytes`` of each, and no more once ``max_total_payload_bytes`` have been kept
    in all, in the order of ``refs``. Every file is hashed whole whatever is kept. Reads run
    ``READ_CONCURRENCY`` at a time; hashing runs on a thread.
    """
    if max_payload_bytes < 0 or max_total_payload_bytes < 0:
        raise ValueError("the payload caps cannot be negative")
    unique: dict[str, FileRef] = {}
    wanted: set[str] = set()
    for ref in refs:
        unique.setdefault(ref.uri, ref)
        if keep is not None and keep(ref):
            wanted.add(ref.uri)

    async def one(uri: str) -> tuple[str, FileRead, bytes | None]:
        try:
            data = await storage.read(uri)
        except ObjectNotFound:
            return uri, FileRead(present=False), None
        except Exception as exc:  # a URI the storage cannot address, a storage outage
            return uri, FileRead(present=False, error=type(exc).__name__), None
        digest = await asyncio.to_thread(_digest, data)
        return uri, FileRead(present=True, size=len(data), sha256=digest), data

    found: dict[str, FileRead] = {}
    kept_total = 0
    uris = list(unique)
    # A few files at a time, in the order of ``refs``: no more than READ_CONCURRENCY files'
    # bytes are held at once, and the total cap falls on the same files every time.
    for start in range(0, len(uris), READ_CONCURRENCY):
        batch = await asyncio.gather(*(one(uri) for uri in uris[start : start + READ_CONCURRENCY]))
        for uri, read, data in batch:
            room = max_total_payload_bytes - kept_total
            if data is not None and uri in wanted and room > 0:
                content = data[: min(max_payload_bytes, room)]
                kept_total += len(content)
                read = FileRead(
                    present=True, size=read.size, sha256=read.sha256, content=content, kept=True
                )
            found[uri] = read
    return found


__all__ = [
    "DEFAULT_MAX_PAYLOAD_BYTES",
    "DEFAULT_MAX_TOTAL_PAYLOAD_BYTES",
    "PAYLOAD_ROLES",
    "FileRead",
    "FileRef",
    "export_files",
    "read_files",
    "referenced_files",
]
