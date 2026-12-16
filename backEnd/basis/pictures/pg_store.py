"""The ``step_pictures`` rows in Postgres (migration ``0045``, EVAL_REPORT 170): the sink
:class:`~basis.pictures.record.Pictures` writes through, one short transaction a row."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.db.models import StepPicture
from basis.db.session import session_scope
from basis.pictures.record import NewPicture, PictureSink


def row_of(picture: NewPicture) -> StepPicture:
    return StepPicture(
        study_id=picture.study_id,
        source=picture.source,
        work_id=picture.work_id,
        step=picture.step,
        label=picture.label,
        position=picture.position,
        revision=picture.revision,
        status=picture.status,
        uri=picture.uri,
        sha256=picture.sha256,
        bytes=picture.bytes,
        content_type=picture.content_type,
        width=picture.width,
        height=picture.height,
        code=picture.code,
        detail=picture.detail,
    )


def pg_picture_sink(sessionmaker: async_sessionmaker[AsyncSession]) -> PictureSink:
    """Write each row in its own transaction, so a picture's row never waits on, or rolls
    back with, the step's own writes."""

    async def write(picture: NewPicture) -> None:
        async with session_scope(sessionmaker) as session:
            session.add(row_of(picture))

    return write


async def study_pictures(session: AsyncSession, study_id: uuid.UUID) -> Sequence[StepPicture]:
    """The study's rows in the order they were written."""
    found = await session.scalars(
        select(StepPicture)
        .where(StepPicture.study_id == study_id)
        .order_by(StepPicture.created_at, StepPicture.id)
    )
    return list(found)
