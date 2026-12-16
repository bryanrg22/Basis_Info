"""A photo with its marks, kept whenever the marks are made or changed (EVAL_REPORT 170,
``basis.pictures.photo_marks``); and the picture index itself (``basis.pictures.record``).

A synthetic photo (``tests/fixtures/synthetic/photos``) and scripted instances; in-memory
storage and index. What is protected: only counted instances are drawn, numbered in reading
order, and the caption counts what was left out; the picture is drawn on the photo as the
localizer saw it; every change keeps its own file; a photo that cannot be read or prepared is
a missing row, never a saved one; the index never raises into the step that keeps a picture;
off, nothing is written.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from pathlib import Path

import numpy as np
import pytest
from capturetest_support import MemoryStorage
from PIL import Image

from basis.errors.codes import E
from basis.pictures import Drawn, MemoryPictureSink, NoInput, Pictures, Where
from basis.pictures.photo_marks import (
    STEP_CHANGED,
    STEP_LOCALIZED,
    MarkedObject,
    draw_marks,
    index_original,
    save_photo_marks,
)
from basis.vision.localize import Rle
from basis.vision.prep import prepare_image

PHOTO = Path(__file__).resolve().parents[2] / "fixtures/synthetic/photos/01_kitchen.jpg"
STUDY, DOC = uuid.uuid4(), uuid.uuid4()


def marked(
    label: str, x1: float, y1: float, *, counted: bool = True, excluded: bool = False
) -> MarkedObject:
    mask = np.zeros((40, 60), dtype=bool)
    mask[int(y1 * 40) : int(y1 * 40) + 8, int(x1 * 60) : int(x1 * 60) + 10] = True
    return MarkedObject(
        id=str(uuid.uuid4()),
        label=label,
        x1=x1,
        y1=y1,
        x2=x1 + 10 / 60,
        y2=y1 + 8 / 40,
        mask=Rle.encode(mask).model_dump(),
        area=80 / 2400,
        counted=counted,
        source="model",
        excluded=excluded,
    )


OBJECTS = [
    marked("window", 0.6, 0.1),
    marked("window", 0.1, 0.1),
    marked("countertop", 0.3, 0.6),
    marked("window", 0.8, 0.5, counted=False),  # a candidate under the threshold
    marked("light_fixture", 0.5, 0.05, counted=False, excluded=True),  # Not counted
]


def test_only_counted_instances_are_drawn_in_reading_order() -> None:
    drawn = draw_marks(PHOTO.read_bytes(), OBJECTS, title="marks")
    detail = drawn.detail
    assert detail["counted"] == 3 and detail["excluded"] == 1 and detail["candidates"] == 1
    assert [n["label"] for n in detail["numbers"]] == ["window", "window", "countertop"]
    # Reading order: top to bottom, then left to right.
    first, second = (n["id"] for n in detail["numbers"][:2])
    assert first == OBJECTS[1].id and second == OBJECTS[0].id
    assert detail["by_label"] == {"window": 2, "countertop": 1}
    prepared = prepare_image(PHOTO.read_bytes())
    assert detail["prepared_px"] == [prepared.width, prepared.height]
    with Image.open(io.BytesIO(drawn.data)) as image:
        assert image.format == "JPEG" and image.width == 1024  # a landscape photo


@pytest.mark.parametrize(("size", "width"), [((800, 600), 1024), ((3000, 2000), 1024)])
def test_the_photo_is_drawn_at_the_size_the_localizer_saw(
    size: tuple[int, int], width: int
) -> None:
    """At 1024 px wide, the prepared photo's size: a small upload enlarged to it so the
    numbers stay legible, a large one never drawn larger (EVAL_REPORT 170.4)."""
    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 140, 160)).save(buffer, format="JPEG")
    drawn = draw_marks(buffer.getvalue(), OBJECTS, title="marks")
    with Image.open(io.BytesIO(drawn.data)) as image:
        assert image.width == width


def test_the_marks_change_the_pixels_where_they_are() -> None:
    plain = draw_marks(PHOTO.read_bytes(), [], title="marks")
    one = draw_marks(PHOTO.read_bytes(), OBJECTS[:1], title="marks")
    assert plain.detail["counted"] == 0 and one.detail["counted"] == 1
    with Image.open(io.BytesIO(plain.data)) as a, Image.open(io.BytesIO(one.data)) as b:
        # The photo sits under the caption band, which is taller with more lines: compare
        # the photo parts (the bottom rows of each).
        assert a.width == b.width
        rows = min(a.height, b.height) - 160
        top_a, top_b = np.asarray(a)[-rows:], np.asarray(b)[-rows:]
        diff = np.abs(top_a.astype(np.int16) - top_b.astype(np.int16)).sum(axis=2)
    ys, xs = np.nonzero(diff > 120)
    assert len(xs) > 50  # the outline and its tag
    # Where they changed is round the window (box 0.6..0.77 across): right half of the photo.
    assert np.median(xs) / diff.shape[1] > 0.5


def test_an_unreadable_photo_is_no_input() -> None:
    with pytest.raises(NoInput):
        draw_marks(b"not a photo", OBJECTS, title="marks")


async def test_each_change_keeps_its_own_file_and_row() -> None:
    storage, sink = MemoryStorage(), MemoryPictureSink()
    pictures = Pictures(storage, sink)  # type: ignore[arg-type]
    for step, objects in ((STEP_LOCALIZED, OBJECTS), (STEP_CHANGED, OBJECTS[:2])):
        await save_photo_marks(
            pictures,
            "bucket",
            study_id=STUDY,
            document_id=DOC,
            revision=1,
            step=step,
            photo=PHOTO.read_bytes(),
            objects=objects,
            why="test",
        )
    rows = sink.saved()
    assert [r.step for r in rows] == [STEP_LOCALIZED, STEP_CHANGED]
    assert len({r.uri for r in rows}) == 2
    for row in rows:
        assert row.uri is not None
        assert row.uri.startswith(f"gs://bucket/studies/{STUDY}/pictures/photos/{DOC}/r1-")
        data = storage.objects[row.uri][0]
        assert hashlib.sha256(data).hexdigest() == row.sha256
        assert row.source == "photo" and row.work_id == DOC and row.revision == 1
    assert [r.detail["counted"] for r in rows if r.detail] == [3, 2]


async def test_a_photo_that_could_not_be_read_is_missing() -> None:
    storage, sink = MemoryStorage(), MemoryPictureSink()
    pictures = Pictures(storage, sink)  # type: ignore[arg-type]
    for photo in (None, b"not a photo"):
        await save_photo_marks(
            pictures,
            "bucket",
            study_id=STUDY,
            document_id=DOC,
            revision=2,
            step=STEP_CHANGED,
            photo=photo,
            objects=OBJECTS,
            why="test",
        )
    assert sink.saved() == [] and storage.objects == {}
    assert [r.code for r in sink.missing()] == [E.PICTURE_INPUT_MISSING] * 2


async def test_the_original_is_indexed_where_it_is_never_copied() -> None:
    storage, sink = MemoryStorage(), MemoryPictureSink()
    pictures = Pictures(storage, sink)  # type: ignore[arg-type]
    data = PHOTO.read_bytes()
    uri = f"gs://bucket/studies/{STUDY}/uploads/{DOC}.jpg"
    await index_original(
        pictures,
        study_id=STUDY,
        document_id=DOC,
        revision=1,
        uri=uri,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        content_type="image/jpeg",
    )
    [row] = sink.saved()
    assert row.uri == uri and row.bytes == len(data) and storage.objects == {}


# ------------------------------------------------------------------ the index itself


def where(label: str = "x") -> Where:
    return Where(STUDY, "lidar", None, "step", label)


def png() -> Drawn:
    buffer = io.BytesIO()
    Image.new("RGB", (30, 20), (1, 2, 3)).save(buffer, "PNG")
    return Drawn(buffer.getvalue(), "image/png", {"what": "a test"})


async def test_a_saved_row_carries_the_hash_size_and_pixels_of_exactly_the_bytes_stored() -> None:
    storage, sink = MemoryStorage(), MemoryPictureSink()
    pictures = Pictures(storage, sink)  # type: ignore[arg-type]
    row = await pictures.save(where(), "gs://bucket/studies/s/p.png", png)
    assert row is not None and row.status == "saved"
    data = storage.objects["gs://bucket/studies/s/p.png"][0]
    assert row.sha256 == hashlib.sha256(data).hexdigest() and row.bytes == len(data)
    assert (row.width, row.height) == (30, 20)


async def test_each_failure_is_one_missing_row_with_its_code_and_nothing_raises() -> None:
    storage, sink = MemoryStorage(), MemoryPictureSink()
    pictures = Pictures(storage, sink)  # type: ignore[arg-type]

    def no_input() -> Drawn:
        raise NoInput("nothing to draw on")

    def broken() -> Drawn:
        raise ZeroDivisionError("planted")

    await pictures.save(where("a"), "gs://bucket/studies/s/a.png", no_input)
    await pictures.save(where("b"), "gs://bucket/studies/s/b.png", broken)
    storage.fail = True
    await pictures.save(where("c"), "gs://bucket/studies/s/c.png", png)
    await pictures.keep(where("d"), "gs://bucket/studies/s/d.png", png())
    assert [(r.label, r.code) for r in sink.rows] == [
        ("a", E.PICTURE_INPUT_MISSING),
        ("b", E.PICTURE_RENDER_FAILED),
        ("c", E.PICTURE_STORE_FAILED),
        ("d", E.PICTURE_STORE_FAILED),
    ]
    assert all(r.uri is None and r.sha256 is None for r in sink.rows)
    assert "planted" in (sink.rows[1].detail or {})["why"]
    sink.fail = True
    storage.fail = False
    assert await pictures.save(where("e"), "gs://bucket/studies/s/e.png", png) is None


async def test_off_writes_nothing() -> None:
    storage, sink = MemoryStorage(), MemoryPictureSink()
    pictures = Pictures(storage, sink, enabled=False)  # type: ignore[arg-type]
    assert await pictures.save(where(), "gs://bucket/studies/s/p.png", png) is None
    assert await pictures.keep(where(), "gs://bucket/studies/s/p.png", png()) is None
    assert await pictures.missing(where(), E.PICTURE_RENDER_FAILED, "x") is None
    await save_photo_marks(
        pictures,
        "bucket",
        study_id=STUDY,
        document_id=DOC,
        revision=1,
        step=STEP_LOCALIZED,
        photo=PHOTO.read_bytes(),
        objects=OBJECTS,
        why="test",
    )
    assert storage.objects == {} and sink.rows == []
    assert Pictures.off().enabled is False
