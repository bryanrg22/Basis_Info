"""The lidar walk's pictures (EVAL_REPORT 170, ``basis.geo.step_pictures`` and the gather's
``_walk_pictures``).

A scripted 16 x 10 m gable house (``shell_points``) read by a stub reader and a mocked aerial
server; an in-memory picture index. What is protected: every step of the walk leaves exactly
one row, saved with the file it names (the bytes in storage hash to the row's sha256) or
missing with its code; the points the walk was drawn from are kept and read back equal; a step
that cannot be drawn never fails the gather and never leaves a saved row; the numbers printed
on the last picture are the shell's; ``STEP_PICTURES`` off writes nothing and the gather's
summary is the same either way.
"""

from __future__ import annotations

import hashlib
import io
import math
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from basis.errors.codes import E
from basis.geo import gather as g
from basis.geo import lidar, shell, step_pictures
from basis.geo.gather import GatherConfig, Gatherer
from basis.geo.store import GatherRow, MemoryGeoStore
from basis.pictures import MemoryPictureSink, Pictures
from basis.storage import LocalStorage

from .test_gather import LAT, LON, servers, shell_points, sources

ON = GatherConfig(extent_m=60, max_px=256, history=False, lidar=True, shell=True)
SLUGS = [slug for _, _, slug in step_pictures.STEPS]


def _gatherer(
    tmp_path: Path, pictures: Pictures | None, *, keep_points: bool = True
) -> tuple[MemoryGeoStore, Gatherer, uuid.UUID, LocalStorage]:
    store = MemoryGeoStore()
    gid, sid = uuid.uuid4(), uuid.uuid4()
    store.gathers[gid] = GatherRow(gid, sid, "queued", 3, LAT, LON)
    store.appraisal[sid] = 1.15 * 43_560
    storage = LocalStorage(tmp_path)
    gatherer = Gatherer(
        store,
        storage,
        "bucket",
        servers().client(retries=0),
        config=ON,
        sources=sources(),
        pictures=pictures,
        keep_points=keep_points,
    )
    return store, gatherer, gid, storage


@pytest.fixture
def lidar_here(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    async def found(*_a: Any, **_k: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    reads: list[Any] = []

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead | None:
        reads.append(box)
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    return reads


async def test_every_step_leaves_one_saved_picture_whose_file_matches_its_row(
    tmp_path: Path, lidar_here: list[Any]
) -> None:
    sink = MemoryPictureSink()
    store, gatherer, gid, storage = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    assert await gatherer.run(gid) == "succeeded"
    assert sink.missing() == []
    rows = sink.saved()
    assert [r.label for r in rows] == ["points", *SLUGS]
    assert [r.position for r in rows] == [0, 1, 2, 3, 4, 5, 6, 7]
    prefix = f"{g.gather_prefix('bucket', store.gathers[gid].study_id, gid)}lidar/"
    for row in rows:
        assert row.source == "lidar" and row.work_id == gid
        assert row.uri is not None and row.uri.startswith(prefix)
        data = await storage.read(row.uri)
        assert hashlib.sha256(data).hexdigest() == row.sha256 and len(data) == row.bytes
        if row.content_type == "image/jpeg":
            with Image.open(io.BytesIO(data)) as image:
                assert (image.width, image.height) == (row.width, row.height)
                assert image.format == "JPEG"


async def test_the_points_kept_are_the_points_read(tmp_path: Path, lidar_here: list[Any]) -> None:
    sink = MemoryPictureSink()
    _, gatherer, gid, storage = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    await gatherer.run(gid)
    [kept] = [r for r in sink.saved() if r.label == "points"]
    assert kept.uri is not None
    with np.load(io.BytesIO(await storage.read(kept.uri))) as got:
        want = shell_points(LON, LAT)
        assert np.array_equal(got["x"], want.x) and np.array_equal(got["z"], want.z)
        assert np.array_equal(got["cls"], want.cls.astype(np.uint8))
        assert kept.detail is not None and kept.detail["points"] == len(want.x)


async def test_points_off_keeps_the_walk_only(tmp_path: Path, lidar_here: list[Any]) -> None:
    sink = MemoryPictureSink()
    _, gatherer, gid, _ = _gatherer(
        tmp_path, Pictures(LocalStorage(tmp_path), sink), keep_points=False
    )
    await gatherer.run(gid)
    assert [r.label for r in sink.rows] == SLUGS


async def test_the_last_picture_prints_the_shells_numbers(
    tmp_path: Path, lidar_here: list[Any]
) -> None:
    sink = MemoryPictureSink()
    store, gatherer, gid, _ = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    await gatherer.run(gid)
    got = store.finished[gid]["lidar"]["shell"]
    [last] = [r for r in sink.saved() if r.label == "07-on-the-photo"]
    printed = last.detail or {}
    for key in ("perimeter_m", "gutter_m", "eave_main_m", "roof_area_m2", "wall_face_m2"):
        assert printed[key] == pytest.approx(got[key], abs=0.01), key
    assert printed["code"] is None


async def test_off_writes_nothing_and_the_summary_is_the_same(
    tmp_path: Path, lidar_here: list[Any]
) -> None:
    sink = MemoryPictureSink()
    store_on, gatherer, gid, _ = _gatherer(tmp_path / "on", Pictures(LocalStorage(tmp_path), sink))
    await gatherer.run(gid)
    off_sink = MemoryPictureSink()
    store_off, gatherer, gid_off, storage = _gatherer(
        tmp_path / "off", Pictures(LocalStorage(tmp_path / "off"), off_sink, enabled=False)
    )
    await gatherer.run(gid_off)
    assert off_sink.rows == []
    assert not [u for u in await storage.list("gs://bucket/studies/") if "/lidar/" in u]

    def plain(summary: dict[str, Any]) -> dict[str, Any]:
        out = dict(summary)
        out["shell"] = {k: v for k, v in summary["shell"].items() if k != "seconds"}
        return out

    assert plain(store_on.finished[gid]["lidar"]) == plain(store_off.finished[gid_off]["lidar"])


async def test_no_aerial_leaves_the_photo_steps_missing_and_the_rest_saved(
    tmp_path: Path, lidar_here: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = MemoryPictureSink()
    _, gatherer, gid, _ = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    original = Gatherer._walk_pictures

    async def no_aerial(self: Gatherer, *args: Any) -> None:
        self._aerial = None
        await original(self, *args)

    async def none_stored(self: Gatherer, row: Any) -> None:
        return None

    monkeypatch.setattr(Gatherer, "_walk_pictures", no_aerial)
    monkeypatch.setattr(Gatherer, "_stored_aerial", none_stored)
    assert await gatherer.run(gid) == "succeeded"
    missing = {r.label: r.code for r in sink.missing()}
    assert missing == {
        "01-pin": E.PICTURE_INPUT_MISSING,
        "07-on-the-photo": E.PICTURE_INPUT_MISSING,
    }
    assert {r.label for r in sink.saved()} == {"points", *SLUGS} - set(missing)


async def test_a_step_that_cannot_be_drawn_is_missing_and_the_gather_succeeds(
    tmp_path: Path, lidar_here: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any) -> Any:
        raise ValueError("planted: the slice drawing broke")

    monkeypatch.setitem(step_pictures._DRAWERS, "side slice", broken)
    sink = MemoryPictureSink()
    store, gatherer, gid, storage = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    assert await gatherer.run(gid) == "succeeded"
    [row] = sink.missing()
    assert row.label == "06-side-slice" and row.code == E.PICTURE_RENDER_FAILED
    assert row.uri is None and "planted" in (row.detail or {})["why"]
    listed = await storage.list("gs://bucket/studies/")
    assert listed and not [u for u in listed if u.endswith("06-side-slice.jpg")]
    assert store.finished[gid]["lidar"]["shell"]["code"] is None


async def test_the_whole_walk_failing_is_one_missing_row(
    tmp_path: Path, lidar_here: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any) -> Any:
        raise RuntimeError("planted: the walk itself broke")

    monkeypatch.setattr(step_pictures, "walk", broken)
    sink = MemoryPictureSink()
    _, gatherer, gid, _ = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    assert await gatherer.run(gid) == "succeeded"
    assert [(r.label, r.code) for r in sink.missing()] == [("walk", E.PICTURE_RENDER_FAILED)]


async def test_storage_refusing_a_picture_is_missing_not_saved(
    tmp_path: Path, lidar_here: list[Any]
) -> None:
    class Refusing(LocalStorage):
        async def put(self, uri: str, data: bytes, content_type: str) -> None:
            if "/lidar/" in uri:
                raise OSError("planted: the bucket refused")
            await super().put(uri, data, content_type)

    sink = MemoryPictureSink()
    _, gatherer, gid, _ = _gatherer(tmp_path, Pictures(Refusing(tmp_path), sink))
    assert await gatherer.run(gid) == "succeeded"
    assert sink.saved() == []
    assert {r.code for r in sink.missing()} == {E.PICTURE_STORE_FAILED}
    assert len(sink.missing()) == 1 + len(SLUGS)


async def test_the_index_failing_never_fails_the_gather(
    tmp_path: Path, lidar_here: list[Any]
) -> None:
    sink = MemoryPictureSink()
    sink.fail = True
    store, gatherer, gid, _ = _gatherer(tmp_path, Pictures(LocalStorage(tmp_path), sink))
    assert await gatherer.run(gid) == "succeeded"
    assert store.finished[gid]["lidar"]["shell"]["code"] is None


def test_a_refused_shell_still_draws_the_dots_and_says_why() -> None:
    """A shell the reader refused (no roof found) still has its points: the dots are drawn,
    and the outline steps say there is no outline."""
    points = shell_points(LON, LAT)
    flat = shell.ShellPoints(
        points.x,
        points.y,
        np.full(points.z.shape, 100.0),
        np.full(points.cls.shape, 2),
        points.return_number,
        points.number_of_returns,
        points.project,
    )
    seen = shell.Seen()
    x0, y0 = points.x.min(), points.y.min()
    x1, y1 = points.x.max(), points.y.max()
    got = shell.derive(flat, LON, LAT, (x0, y0, x1, y1), seen=seen)
    assert got.code is not None
    box = lidar.box_around(LON, LAT, 40)
    steps = step_pictures.walk(step_pictures.WalkInput(LON, LAT, box, got, seen, None, "P", 1, 10))
    assert [s.slug for s in steps] == SLUGS
    drawn = {s.slug for s in steps if s.drawn is not None}
    assert {"02-area-read", "03-all-dots"} <= drawn
    for s in steps:
        assert (s.drawn is None) != (s.missing is None)


@pytest.mark.parametrize(("ridge_along", "bearing"), [("east", 0.0), ("north", 90.0)])
def test_the_side_slice_crosses_the_ridge(ridge_along: str, bearing: float) -> None:
    """The 16 x 10 m house's longest walls run east; its ridge runs east (a plain gable) or
    north (across the longest wall, as a hip roof's can): the slice is cut so it crosses the
    ridge either way, and the roof in it rises and falls."""
    points = shell_points(LON, LAT)
    if ridge_along == "north":
        k = math.cos(math.radians(LAT))
        from basis.geo.geometry import to_mercator

        cx, _ = to_mercator(LON, LAT)
        east = (points.x - cx) * k
        roof = points.cls == 6
        z = points.z.copy()
        z[roof] = 103.0 + math.tan(math.radians(30)) * (8.5 - np.abs(east[roof]))
        points = shell.ShellPoints(
            points.x,
            points.y,
            z,
            points.cls,
            points.return_number,
            points.number_of_returns,
            points.project,
        )
    seen = shell.Seen()
    box = (points.x.min(), points.y.min(), points.x.max(), points.y.max())
    got = shell.derive(points, LON, LAT, box, seen=seen)
    steps = step_pictures.walk(
        step_pictures.WalkInput(
            LON, LAT, lidar.box_around(LON, LAT, 40), got, seen, None, "P", 1, 1
        )
    )
    [cut] = [s for s in steps if s.slug == "06-side-slice"]
    assert cut.drawn is not None
    off = abs(cut.drawn.detail["slice_bearing_deg"] - bearing) % 180.0
    assert min(off, 180.0 - off) < 3.0  # a bearing and its opposite are the same cut
    assert cut.drawn.detail["dots_in_slice"] > 20
