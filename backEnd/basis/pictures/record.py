"""Save a step's picture and index it (EVAL_REPORT 170).

:class:`Pictures` is what a source holds: :meth:`Pictures.save` draws a picture on a thread,
stores it and writes its ``step_pictures`` row; :meth:`Pictures.keep` stores bytes the source
already has (a screenshot); :meth:`Pictures.refer` indexes a file the source stored itself (a
capture's clean view, a photo's upload) without storing it twice; :meth:`Pictures.missing`
records a picture that cannot be made. Every row says what is true: ``saved`` only after the
storage accepted the bytes, with the sha256 of exactly those bytes; ``missing`` with the code
otherwise:

* the drawing raised: ``E.PICTURE_RENDER_FAILED``;
* the storage refused the bytes: ``E.PICTURE_STORE_FAILED``;
* what it is drawn on is not there (:class:`NoInput`): ``E.PICTURE_INPUT_MISSING``.

Nothing here ever raises into the step: a picture is evidence about the step, never a reason
for the step to fail. A row whose own write fails leaves a log line with
``E.PICTURE_NOT_RECORDED`` (the trace lists rows, so that picture is not listed even if its file
is in storage). Hashing, sizing and
drawing run on a thread (``asyncio.to_thread``): never CPU work on the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final

from basis.errors.codes import E
from basis.storage import Storage

logger = logging.getLogger(__name__)

SOURCE_CAPTURE: Final = "capture"
SOURCE_LIDAR: Final = "lidar"
SOURCE_PHOTO: Final = "photo"
STATUS_SAVED: Final = "saved"
STATUS_MISSING: Final = "missing"
#: An error message kept on a missing row is cut to this many characters.
MAX_ERROR_CHARS: Final = 500


@dataclass(frozen=True, slots=True)
class Where:
    """Which picture: the study, the source, the gather, capture or photo it belongs to, the
    step, the picture's own name, its place in a numbered walk and a photo's revision."""

    study_id: uuid.UUID
    source: str
    work_id: uuid.UUID | None
    step: str
    label: str
    position: int | None = None
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class Drawn:
    """A drawn picture: its bytes, their type, and what it shows (caption, legend, numbers)."""

    data: bytes
    content_type: str
    detail: Mapping[str, Any] = field(default_factory=dict)


class NoInput(Exception):
    """What the picture is drawn on is not there (``E.PICTURE_INPUT_MISSING``)."""


@dataclass(frozen=True, slots=True)
class NewPicture:
    """One ``step_pictures`` row, as written."""

    study_id: uuid.UUID
    source: str
    work_id: uuid.UUID | None
    step: str
    label: str
    status: str
    position: int | None = None
    revision: int | None = None
    uri: str | None = None
    sha256: str | None = None
    bytes: int | None = None
    content_type: str | None = None
    width: int | None = None
    height: int | None = None
    code: str | None = None
    detail: dict[str, Any] | None = None


PictureSink = Callable[[NewPicture], Awaitable[None]]


class MemoryPictureSink:
    """The rows in a list, for the tests; ``fail`` makes every write raise."""

    def __init__(self) -> None:
        self.rows: list[NewPicture] = []
        self.fail = False

    async def __call__(self, picture: NewPicture) -> None:
        if self.fail:
            raise RuntimeError("the row could not be written")
        self.rows.append(picture)

    def saved(self) -> list[NewPicture]:
        return [r for r in self.rows if r.status == STATUS_SAVED]

    def missing(self) -> list[NewPicture]:
        return [r for r in self.rows if r.status == STATUS_MISSING]


@dataclass(frozen=True, slots=True)
class _Facts:
    sha256: str
    size: int
    width: int | None
    height: int | None


def facts(data: bytes, content_type: str) -> _Facts:
    """The sha256, the byte count and, for an image, its size in pixels (on a thread)."""
    width = height = None
    if content_type.startswith("image/"):
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
        except Exception:  # an image Pillow cannot read is still stored and hashed
            width = height = None
    return _Facts(hashlib.sha256(data).hexdigest(), len(data), width, height)


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]


class Pictures:
    """Saves and indexes a study's step pictures (module doc). ``enabled`` False
    (``STEP_PICTURES=false``) makes every call a no-op that returns None."""

    def __init__(
        self, storage: Storage | None, sink: PictureSink | None, *, enabled: bool = True
    ) -> None:
        self._storage = storage
        self._sink = sink
        self.enabled = enabled and storage is not None and sink is not None

    @classmethod
    def off(cls) -> Pictures:
        return cls(None, None, enabled=False)

    async def save(self, where: Where, uri: str, draw: Callable[[], Drawn]) -> NewPicture | None:
        """Draw (on a thread), store at ``uri`` and index. A drawing that raises
        :class:`NoInput` or anything else, and a storage that refuses, leave a ``missing``
        row with the code."""
        if not self.enabled:
            return None
        try:
            drawn, found = await asyncio.to_thread(_draw_and_measure, draw)
        except NoInput as exc:
            return await self.missing(where, E.PICTURE_INPUT_MISSING, str(exc))
        except Exception as exc:
            logger.warning(
                "step picture not drawn",
                extra={"error_code": E.PICTURE_RENDER_FAILED, "step": where.step},
                exc_info=True,
            )
            return await self.missing(where, E.PICTURE_RENDER_FAILED, _error(exc))
        return await self._store(where, uri, drawn, found)

    async def keep(self, where: Where, uri: str, drawn: Drawn) -> NewPicture | None:
        """Store bytes the source already has (a screenshot, a picture drawn in a batch)."""
        if not self.enabled:
            return None
        found = await asyncio.to_thread(facts, drawn.data, drawn.content_type)
        return await self._store(where, uri, drawn, found)

    async def refer(self, where: Where, uri: str, drawn: Drawn) -> NewPicture | None:
        """Index a file the source has just stored at ``uri`` itself (``drawn.data`` is what
        it stored), without storing it again."""
        if not self.enabled:
            return None
        found = await asyncio.to_thread(facts, drawn.data, drawn.content_type)
        return await self._row(where, uri, drawn, found)

    async def refer_stored(
        self,
        where: Where,
        uri: str,
        *,
        sha256: str,
        size: int,
        content_type: str,
        detail: Mapping[str, Any] | None = None,
    ) -> NewPicture | None:
        """Index a file stored earlier whose sha256 and size its own row recorded (an upload),
        without reading it."""
        if not self.enabled:
            return None
        return await self._write(
            NewPicture(
                **_where(where),
                status=STATUS_SAVED,
                uri=uri,
                sha256=sha256,
                bytes=size,
                content_type=content_type,
                detail=dict(detail or {}),
            )
        )

    async def missing(
        self, where: Where, code: str, why: str, detail: Mapping[str, Any] | None = None
    ) -> NewPicture | None:
        """A picture that could not be made: a ``missing`` row with the code and why."""
        if not self.enabled:
            return None
        return await self._write(
            NewPicture(
                **_where(where),
                status=STATUS_MISSING,
                code=code,
                detail={**dict(detail or {}), "why": why[:MAX_ERROR_CHARS]},
            )
        )

    async def _store(
        self, where: Where, uri: str, drawn: Drawn, found: _Facts
    ) -> NewPicture | None:
        assert self._storage is not None
        try:
            await self._storage.put(uri, drawn.data, drawn.content_type)
        except Exception as exc:
            logger.warning(
                "step picture not stored",
                extra={"error_code": E.PICTURE_STORE_FAILED, "step": where.step, "uri": uri},
                exc_info=True,
            )
            return await self.missing(
                where, E.PICTURE_STORE_FAILED, _error(exc), {"uri_tried": uri}
            )
        return await self._row(where, uri, drawn, found)

    async def _row(self, where: Where, uri: str, drawn: Drawn, found: _Facts) -> NewPicture | None:
        return await self._write(
            NewPicture(
                **_where(where),
                status=STATUS_SAVED,
                uri=uri,
                sha256=found.sha256,
                bytes=found.size,
                content_type=drawn.content_type,
                width=found.width,
                height=found.height,
                detail=dict(drawn.detail),
            )
        )

    async def _write(self, picture: NewPicture) -> NewPicture | None:
        assert self._sink is not None
        try:
            await self._sink(picture)
        except Exception:
            logger.warning(
                "step picture row not written",
                extra={
                    "error_code": E.PICTURE_NOT_RECORDED,
                    "study_id": str(picture.study_id),
                    "step": picture.step,
                    "uri": picture.uri,
                },
                exc_info=True,
            )
            return None
        return picture


def _where(where: Where) -> dict[str, Any]:
    return {
        "study_id": where.study_id,
        "source": where.source,
        "work_id": where.work_id,
        "step": where.step,
        "label": where.label,
        "position": where.position,
        "revision": where.revision,
    }


def _draw_and_measure(draw: Callable[[], Drawn]) -> tuple[Drawn, _Facts]:
    drawn = draw()
    return drawn, facts(drawn.data, drawn.content_type)


def at(where: Where, *, step: str | None = None, label: str | None = None, **more: Any) -> Where:
    """``where`` with another step, label, position or revision."""
    changes: dict[str, Any] = dict(more)
    if step is not None:
        changes["step"] = step
    if label is not None:
        changes["label"] = label
    return replace(where, **changes)
