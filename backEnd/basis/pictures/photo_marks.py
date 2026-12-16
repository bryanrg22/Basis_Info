"""A photo with its marks drawn on it, kept whenever the marks are made or changed
(EVAL_REPORT 170, ``STEP_PICTURES``).

The marks are the photo's counted instances (``photo_objects`` at the revision): the
localizer's (``localize_photo``) and an engineer's (``POST``/``DELETE``/``PATCH
.../photos/{id}/objects``). Their boxes and masks are data; until section 170 no picture of
them was ever kept, so what an engineer saw marked on a photo at a given moment could not be
shown. :func:`draw_marks` draws them the way the marks prompt draws them
(:func:`basis.vision.marks.render_marks`, mask outlines with a numbered tag each, in reading
order) on the photo prepared exactly as the localizer saw it (:func:`basis.vision.prep.
prepare_image`: masks are at that resolution), with a caption that names each number's label
and who made it. :func:`save_photo_marks` reads the rows and the photo and saves the picture
under ``studies/<id>/pictures/photos/<document>/``; the photo itself is indexed where it is
(the upload is the original and is never copied).

An excluded instance (Not counted) and the localizer's candidates under their threshold are
not drawn; the caption counts them.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from PIL import Image

from basis.errors.codes import E
from basis.pictures import draw
from basis.pictures.record import SOURCE_PHOTO, Drawn, NoInput, Pictures, Where

logger = logging.getLogger(__name__)

#: The marks picture's longer side: the size of the prepared photo the localizer was shown
#: (``basis.vision.prep.MAX_SIDE``); a smaller upload is enlarged to it so the numbers stay
#: legible. Drawing at 1600 px added bytes, not detail: a 191 KB median picture for 800 x 600
#: uploads against 114 KB at 1024 (52 photos, EVAL_REPORT 170.4).
LONG_SIDE_PX: Final = 1024
STEP_LOCALIZED: Final = "marks drawn"
STEP_CHANGED: Final = "marks changed"
STEP_ORIGINAL: Final = "original"


@dataclass(frozen=True, slots=True)
class MarkedObject:
    """One instance as drawn: its label, its box (fractions), its mask (``Rle`` JSON) and
    who made it; ``counted`` False is a candidate or an excluded instance (not drawn)."""

    id: str | None
    label: str
    x1: float
    y1: float
    x2: float
    y2: float
    mask: dict[str, Any] | None
    area: float
    counted: bool
    source: str
    excluded: bool = False


def object_of(row: Any) -> MarkedObject:
    """A ``photo_objects`` row as drawn."""
    return MarkedObject(
        id=str(row.id),
        label=row.label,
        x1=row.x1,
        y1=row.y1,
        x2=row.x2,
        y2=row.y2,
        mask=row.mask,
        area=row.area,
        counted=bool(row.counted),
        source=row.source,
        excluded=row.excluded_at is not None,
    )


def draw_marks(photo: bytes, objects: Sequence[MarkedObject], *, title: str) -> Drawn:
    """The prepared photo with every counted instance outlined and numbered in reading order
    (top to bottom, then left to right), under a caption naming each number (CPU: a thread)."""
    from basis.vision.localize import Box, Instance, Rle
    from basis.vision.marks import Mark, render_marks
    from basis.vision.prep import ImageRejected, prepare_image
    from basis.vision.schemas import ComponentLabel

    try:
        prepared = prepare_image(photo)
    except ImageRejected as exc:
        raise NoInput(f"the photo cannot be prepared: {exc}") from exc
    counted = sorted((o for o in objects if o.counted), key=lambda o: (o.y1, o.x1, o.label))
    marks = [
        Mark(
            number,
            Instance(
                label=ComponentLabel(o.label),
                phrase=o.label,
                score=1.0,
                box=Box(x1=o.x1, y1=o.y1, x2=o.x2, y2=o.y2),
                mask=None if o.mask is None else Rle.model_validate(o.mask),
                area=o.area,
            ),
        )
        for number, o in enumerate(counted, start=1)
    ]
    marked = render_marks(prepared.jpeg, marks, style="outline", long_side=LONG_SIDE_PX)
    import io

    with Image.open(io.BytesIO(marked)) as image:
        picture = image.convert("RGB")
    by_label: dict[str, list[str]] = {}
    for number, o in enumerate(counted, start=1):
        by_label.setdefault(o.label, []).append(f"{number}{'*' if o.source == 'manual' else ''}")
    lines = [
        f"{label}: {len(numbers)} (mark{'' if len(numbers) == 1 else 's'} {', '.join(numbers)})"
        for label, numbers in sorted(by_label.items())
    ]
    excluded = sum(1 for o in objects if o.excluded)
    candidates = sum(1 for o in objects if not o.counted and not o.excluded)
    lines.append(
        f"{len(counted)} counted (* drawn by the engineer); {excluded} marked Not counted and "
        f"{candidates} candidate{'' if candidates == 1 else 's'} under the threshold, not drawn."
    )
    out = draw.captioned(picture, title, lines[:14])
    return Drawn(
        draw.jpeg(out),
        "image/jpeg",
        {
            "counted": len(counted),
            "by_label": {label: len(numbers) for label, numbers in by_label.items()},
            "numbers": [
                {"number": n, "id": o.id, "label": o.label, "source": o.source}
                for n, o in enumerate(counted, start=1)
            ],
            "excluded": excluded,
            "candidates": candidates,
            "prepared_px": [prepared.width, prepared.height],
        },
    )


def marks_uri(bucket: str, study_id: uuid.UUID, document_id: uuid.UUID, name: str) -> str:
    return f"gs://{bucket}/studies/{study_id}/pictures/photos/{document_id}/{name}.jpg"


async def save_photo_marks(
    pictures: Pictures,
    bucket: str,
    *,
    study_id: uuid.UUID,
    document_id: uuid.UUID,
    revision: int,
    step: str,
    photo: bytes | None,
    objects: Sequence[MarkedObject],
    why: str,
) -> None:
    """Save the marked photo (``photo`` None: it could not be read, a ``missing`` row). The
    file name carries the revision and a fresh id, so every change keeps its own picture."""
    if not pictures.enabled:
        return
    name = f"r{revision}-{'drawn' if step == STEP_LOCALIZED else 'changed'}-{uuid.uuid4().hex[:12]}"
    where = Where(study_id, SOURCE_PHOTO, document_id, step, name, revision=revision)
    if photo is None:
        await pictures.missing(where, E.PICTURE_INPUT_MISSING, "the photo could not be read")
        return
    title = f"The photo's marks ({why}), revision {revision}"
    await pictures.save(
        where,
        marks_uri(bucket, study_id, document_id, name),
        lambda: draw_marks(photo, objects, title=title),
    )


async def index_original(
    pictures: Pictures,
    *,
    study_id: uuid.UUID,
    document_id: uuid.UUID,
    revision: int,
    uri: str,
    sha256: str | None,
    size: int | None,
    content_type: str,
) -> None:
    """The upload itself, indexed as the marks' original (never copied)."""
    if not pictures.enabled:
        return
    where = Where(study_id, SOURCE_PHOTO, document_id, STEP_ORIGINAL, "upload", revision=revision)
    if sha256 is None or size is None:
        await pictures.missing(
            where, E.PICTURE_INPUT_MISSING, "the upload has no recorded sha256 or size"
        )
        return
    await pictures.refer_stored(
        where,
        uri,
        sha256=sha256,
        size=size,
        content_type=content_type,
        detail={"what": "the photo as uploaded"},
    )


async def save_after_change(
    sessionmaker: Any,
    storage: Any,
    bucket: str,
    *,
    enabled: bool,
    study_id: uuid.UUID,
    document_id: uuid.UUID,
    revision: int,
    why: str,
) -> None:
    """The marked photo after an engineer's change, as committed: run after the response is
    sent (a background task, which Starlette runs only once the request's transaction has
    committed and only with a successful response), so it draws what the database holds and
    never a change that rolled back. Reads in its own short transaction; never raises."""
    from basis.db.models import Document
    from basis.db.repositories.photo_object import PhotoObjectRepository
    from basis.db.session import session_scope
    from basis.pictures.pg_store import pg_picture_sink

    pictures = Pictures(storage, pg_picture_sink(sessionmaker), enabled=enabled)
    if not pictures.enabled:
        return
    try:
        async with session_scope(sessionmaker) as session:
            document = await session.get(Document, document_id)
            rows = await PhotoObjectRepository(session).active(study_id, revision, [document_id])
            objects = [object_of(row) for row in rows]
            uri = None if document is None else document.gcs_uri
        photo: bytes | None = None
        if uri is not None:
            try:
                photo = await storage.read(uri)
            except Exception:
                logger.warning("the photo could not be read for its marks' picture", exc_info=True)
        await save_photo_marks(
            pictures,
            bucket,
            study_id=study_id,
            document_id=document_id,
            revision=revision,
            step=STEP_CHANGED,
            photo=photo,
            objects=objects,
            why=why,
        )
    except Exception:
        logger.warning(
            "the marks' picture after a change was not saved",
            extra={"error_code": E.PICTURE_NOT_RECORDED, "study_id": str(study_id)},
            exc_info=True,
        )
