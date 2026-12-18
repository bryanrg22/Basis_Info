"""The roof outline an overhead picture shows at the pin (EVAL_REPORT 175).

The lidar roof draft is checked against a second outline of the roof itself, drawn from the
straight-down picture the gather already stored (its current view, ``Gatherer._aerial``):
the check of :func:`basis.domain.measure_drafts.overhead_verdict`
(``MEASURE_DRAFTS_OVERHEAD_CHECK``). This module makes that outline; nothing here compares.

* **Segmenter.** The local Mask2Former the worker already runs for the surface crops
  (:class:`basis.vision.surface_segmenter.LocalMask2Former`, ADE20K panoptic, no paid call):
  its ``building`` and ``house`` segments. ADE20K's ``building`` is a stuff class, so every
  roof in the picture is one segment; the roof at the pin is the 4-connected part of the mask
  under the pin (else the nearest within :data:`PIN_REACH_M`), its holes filled (a tree crown
  or a skylight over the roof). EVAL_REPORT 175.3 measured it against SAM 3's "roof" on the
  same 33 county pictures, both against the county's survey.
* **Picture.** A square of :data:`CROP_M` round the pin cut from the stored view (the size
  the Fairfax pictures of EVAL_REPORT 128 were), on the view's own pixels. A view coarser
  than :data:`MAX_PIXEL_M` is not read: the 0.6 m federal picture blurs a 3.5 m strip into
  six pixels (EVAL_REPORT 171.3: SAM 3 on NAIP 0.628 against 0.810 on the 3-inch photo), so
  the check says "not checked" there rather than compare against a smear.
* **Outline.** Traced with production's mask-to-ring (:func:`basis.vision.site_items.
  mask_to_ring`, 0.3 m Douglas-Peucker) and stored as a lon/lat ring with what it was read
  from, the segmenter's name, its area and the seconds it took. A picture with no roof at the
  pin, a roof under :data:`MIN_ROOF_M2`, a roof that runs off the cut square, or a segmenter
  that fails is stored as the reason, never as an outline.

Pure but for the segmenter's call; the caller runs :func:`outline_at` on a thread (it decodes
and segments a picture: CPU work off the event loop).
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

import numpy as np
import numpy.typing as npt

from basis.errors.codes import E
from basis.geo.geometry import from_mercator, to_mercator

Mask = npt.NDArray[np.bool_]
logger = logging.getLogger(__name__)

#: The ADE20K classes read as roof from above (the checkpoint's names, normalized).
ROOF_CLASSES: Final = frozenset({"building", "house"})
#: The cut square's side on the ground (m): EVAL_REPORT 128's Fairfax pictures were 62 to 77 m.
CROP_M: Final = 80.0
#: The coarsest view read (m a pixel): the registry's sharp class (basis.vision.site_items).
MAX_PIXEL_M: Final = 0.16
#: The smallest roof kept (m2): section 171's floor for SAM 3's roof under the pin.
MIN_ROOF_M2: Final = 20.0
#: How far from the pin the roof may begin when the pin's own pixel is not roof (m): a pin
#: on the eave, the walk or the drive.
PIN_REACH_M: Final = 3.0
#: Production's mask-to-ring tolerance on the ground (basis.vision.site_items.TOLERANCE_M).
TOLERANCE_M: Final = 0.3


class BuildingSegmenter(Protocol):
    """``image`` (RGB) -> every segment as ``(ADE20K class name, mask)``."""

    @property
    def name(self) -> str: ...

    def segments_sync(self, image: Any) -> list[tuple[str, Mask]]: ...


@dataclass(frozen=True, slots=True)
class View:
    """A stored north-up view: its bytes, its Web Mercator box and its label."""

    data: bytes
    xmin: float
    ymin: float
    xmax: float
    ymax: float
    label: str


def _normal(name: str) -> str:
    return name.strip().lower().replace("_", " ").replace("-", " ")


def roof_mask(segments: Sequence[tuple[str, Mask]]) -> Mask | None:
    """The union of the roof classes' segments, or None with none."""
    out: Mask | None = None
    for name, mask in segments:
        if _normal(name) not in ROOF_CLASSES:
            continue
        out = mask.copy() if out is None else out | mask
    return out


def part_at(mask: Mask, row: int, col: int, reach_px: float) -> tuple[Mask, float] | None:
    """The 4-connected part of ``mask`` holding ``(row, col)``, else the part with the nearest
    pixel within ``reach_px``, its holes filled, and how far that pixel was (pixels); None
    when no part is that close."""
    from scipy import ndimage

    labels, count = ndimage.label(mask)
    if count == 0:
        return None
    h, w = mask.shape
    if 0 <= row < h and 0 <= col < w and labels[row, col]:
        k, dist = int(labels[row, col]), 0.0
    else:
        r = int(math.ceil(reach_px))
        r0, r1 = max(0, row - r), min(h, row + r + 1)
        c0, c1 = max(0, col - r), min(w, col + r + 1)
        window = labels[r0:r1, c0:c1]
        rr, cc = np.nonzero(window)
        if not len(rr):
            return None
        d = np.hypot(rr + r0 - row, cc + c0 - col)
        i = int(np.argmin(d))
        if d[i] > reach_px:
            return None
        k, dist = int(window[rr[i], cc[i]]), float(d[i])
    part = np.asarray(ndimage.binary_fill_holes(labels == k), dtype=bool)
    return part, dist


@dataclass(frozen=True, slots=True)
class Cut:
    """The square cut round the pin: its pixels and their Mercator georeference."""

    image: Any  # PIL.Image.Image, RGB
    x0: float  # Mercator x of the cut's left edge
    y0: float  # Mercator y of its top edge
    merc_px: float  # Mercator metres a pixel, east
    merc_py: float  # Mercator metres a pixel, north
    ground_px: float  # ground metres a pixel at the pin
    row: int  # the pin's pixel
    col: int


def cut_square(
    view: View,
    lon: float,
    lat: float,
    side_m: float = CROP_M,
    max_pixel_m: float = MAX_PIXEL_M,
) -> Cut | str:
    """The square of ``side_m`` on the ground round the pin, cut from the view, or why not (a
    view coarser than ``max_pixel_m`` is not read)."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(view.data)) as img:
            img.load()
            rgb = img.convert("RGB")
    except (OSError, ValueError, SyntaxError) as exc:
        return f"the picture does not decode ({type(exc).__name__})"
    width, height = rgb.size
    if width < 2 or height < 2 or view.xmax <= view.xmin or view.ymax <= view.ymin:
        return "the picture has no size"
    sx = (view.xmax - view.xmin) / width
    sy = (view.ymax - view.ymin) / height
    scale = math.cos(math.radians(lat))  # ground metres per Mercator metre at the pin
    ground = math.sqrt(sx * sy) * scale
    if ground > max_pixel_m:
        return (
            f"the picture is {ground:.2f} m a pixel, coarser than {max_pixel_m:g} m: "
            "too coarse to outline a roof's edge"
        )
    px, py = to_mercator(lon, lat)
    col_f, row_f = (px - view.xmin) / sx, (view.ymax - py) / sy
    if not (0 <= col_f < width and 0 <= row_f < height):
        return "the pin is outside the picture"
    half = side_m / 2 / scale  # Mercator metres
    c0 = max(0, int(math.floor((px - half - view.xmin) / sx)))
    c1 = min(width, int(math.ceil((px + half - view.xmin) / sx)))
    r0 = max(0, int(math.floor((view.ymax - (py + half)) / sy)))
    r1 = min(height, int(math.ceil((view.ymax - (py - half)) / sy)))
    if c1 - c0 < 2 or r1 - r0 < 2:
        return "the pin is outside the picture"
    image = rgb.crop((c0, r0, c1, r1))
    return Cut(
        image,
        view.xmin + c0 * sx,
        view.ymax - r0 * sy,
        sx,
        sy,
        ground,
        int(math.floor(row_f)) - r0,
        int(math.floor(col_f)) - c0,
    )


def outline_at(
    view: View,
    lon: float,
    lat: float,
    segmenter: BuildingSegmenter,
    *,
    max_pixel_m: float = MAX_PIXEL_M,
) -> dict[str, Any]:
    """The overhead outline record of the roof at the pin (module doc): ``outline`` (a lon/lat
    ring), ``area_m2``, ``picture``, ``pixel_size_m``, ``segmenter``, ``pin_to_roof_m`` and
    ``seconds``; or ``code`` and ``why`` with no outline. ``max_pixel_m``: the product's limit
    (an evaluation may read a coarser view to measure it). CPU: run it on a thread."""
    started = time.perf_counter()
    base: dict[str, Any] = {"picture": view.label, "segmenter": segmenter.name}

    def none(why: str, code: str = E.GEO_NO_OVERHEAD_OUTLINE) -> dict[str, Any]:
        return {
            **base,
            "code": code,
            "why": why,
            "seconds": round(time.perf_counter() - started, 2),
        }

    cut = cut_square(view, lon, lat, max_pixel_m=max_pixel_m)
    if isinstance(cut, str):
        return none(cut)
    base["pixel_size_m"] = round(cut.ground_px, 4)
    try:
        segments = segmenter.segments_sync(cut.image)
    except Exception as exc:  # the model, torch or the weights download
        return none(f"the segmenter failed: {type(exc).__name__}: {exc}"[:300])
    mask = roof_mask(segments)
    if mask is None or not mask.any():
        return none("no roof in the picture")
    found = part_at(mask, cut.row, cut.col, PIN_REACH_M / cut.ground_px)
    if found is None:
        return none(f"no roof in the picture within {PIN_REACH_M:g} m of the pin")
    return _traced(cut, *found, base, none, started)


def _traced(
    cut: Cut,
    part: Mask,
    dist_px: float,
    base: dict[str, Any],
    none: Callable[[str], dict[str, Any]],
    started: float,
) -> dict[str, Any]:
    """The record of the roof part at the pin (``part`` on ``cut``'s pixels), or why it is not
    kept: under :data:`MIN_ROOF_M2`, running off the square, or no ring."""
    from basis.vision.site_items import mask_to_ring

    area = float(part.sum()) * cut.ground_px**2
    if area < MIN_ROOF_M2:
        return none(f"the roof at the pin is {area:.0f} m2, under {MIN_ROOF_M2:g} m2")
    if part[0, :].any() or part[-1, :].any() or part[:, 0].any() or part[:, -1].any():
        return none(
            f"the roof at the pin runs off the {CROP_M:g} m square read: it is joined to "
            "other roofs in the picture"
        )
    ring_px = mask_to_ring(part, TOLERANCE_M / cut.ground_px)
    if len(ring_px) < 3:
        return none("the roof at the pin does not trace to an outline")
    ring = [
        list(from_mercator(cut.x0 + x * cut.merc_px, cut.y0 - y * cut.merc_py)) for x, y in ring_px
    ]
    return {
        **base,
        "code": None,
        "outline": [[round(p[0], 8), round(p[1], 8)] for p in ring],
        "area_m2": round(area, 1),
        "pin_to_roof_m": round(dist_px * cut.ground_px, 2),
        "seconds": round(time.perf_counter() - started, 2),
    }


# ------------------------------------------------------------------ SAM 3 (EVAL_REPORT 188)

#: The segmenter's name on a SAM 3 outline record.
SAM3_SEGMENTER: Final = "sam3"
#: The phrase SAM 3 is asked for and the instance score kept (EVAL_REPORT 188.4: "building"
#: outlines the whole house, wings and garage with it; "roof" splits a house into its roof
#: sections and flags 22 of 85 fitting drafts at 20 %).
SAM3_PHRASE: Final = "building"
SAM3_THRESHOLD: Final = 0.5
#: The coarsest view SAM 3 reads (m a pixel): the federal 0.6 m picture included. SAM 3 keeps
#: touching roofs apart there (EVAL_REPORT 188.4: an outline on 128 of 170 drafted houses
#: against Mask2Former's 45 at 0.16 m), and no line quiet enough was found on the sharp
#: pictures alone.
SAM3_MAX_PIXEL_M: Final = 0.65


class RoofLocalizer(Protocol):
    """SAM 3 as :class:`basis.vision.localize.ReplicateSam3Localizer` serves it: raw prompts
    in one prediction, each prompt's instances, and the call (seconds, dollars)."""

    async def run_prompts(
        self, image: Any, prompts: Sequence[Any], *, threshold: float
    ) -> tuple[list[list[Any]], Any]: ...


def rescaled(cut: Cut, width: int, height: int) -> Cut:
    """The cut's georeference for the same square resampled to ``width`` x ``height`` pixels
    (SAM 3 answers on the picture as sent, at most 1,024 px a side)."""
    w0, h0 = cut.image.size
    fx, fy = w0 / width, h0 / height
    return Cut(
        cut.image,
        cut.x0,
        cut.y0,
        cut.merc_px * fx,
        cut.merc_py * fy,
        cut.ground_px * math.sqrt(fx * fy),
        min(height - 1, int(cut.row / fy)),
        min(width - 1, int(cut.col / fx)),
    )


def instance_at(
    instances: Sequence[tuple[float, Mask]], row: int, col: int, reach_px: float
) -> tuple[Mask, float, int] | None:
    """Of SAM 3's instances ``(score, mask)``, the roof at the pin: the instance whose part
    holds the pin (else whose nearest pixel is within ``reach_px``), the nearer first, then the
    higher score, then the first; its part at the pin with holes filled (:func:`part_at`), how
    far it was (pixels) and its index. Each instance is one roof, so a neighbour's roof that
    touches this one stays out of it, unlike a class mask (:func:`roof_mask`)."""
    best: tuple[tuple[float, float, int], Mask, float] | None = None
    for i, (score, mask) in enumerate(instances):
        found = part_at(mask, row, col, reach_px)
        if found is None:
            continue
        key = (found[1], -score, i)
        if best is None or key < best[0]:
            best = (key, found[0], found[1])
    if best is None:
        return None
    return best[1], best[2], best[0][2]


def _none_of(base: dict[str, Any], started: float) -> Callable[[str], dict[str, Any]]:
    def none(why: str) -> dict[str, Any]:
        return {
            **base,
            "code": E.GEO_NO_OVERHEAD_OUTLINE,
            "why": why,
            "seconds": round(time.perf_counter() - started, 2),
        }

    return none


def outline_of_instances(
    cut: Cut, instances: Sequence[tuple[float, Mask]], base: dict[str, Any], started: float
) -> dict[str, Any]:
    """The outline record of the SAM 3 instance at the pin on ``cut`` (masks at the size the
    picture was sent at), or why there is none: :func:`outline_at`'s reasons and checks.
    CPU: run it on a thread."""
    none = _none_of(base, started)
    if not instances:
        return none("no roof in the picture")
    height, width = instances[0][1].shape
    at = rescaled(cut, width, height) if (width, height) != cut.image.size else cut
    found = instance_at(instances, at.row, at.col, PIN_REACH_M / at.ground_px)
    if found is None:
        return none(f"no roof in the picture within {PIN_REACH_M:g} m of the pin")
    part, dist_px, _ = found
    return _traced(at, part, dist_px, base, none, started)


def _sent(cut: Cut) -> Any:
    from basis.vision.prep import prepare_image

    buf = io.BytesIO()
    cut.image.save(buf, format="PNG")
    return prepare_image(buf.getvalue())


async def outline_at_sam3(
    view: View,
    lon: float,
    lat: float,
    localizer: RoofLocalizer,
    *,
    ledger: Callable[[Any], Awaitable[None]] | None = None,
    phrase: str = SAM3_PHRASE,
    threshold: float = SAM3_THRESHOLD,
    max_pixel_m: float = SAM3_MAX_PIXEL_M,
) -> dict[str, Any]:
    """:func:`outline_at` with SAM 3 (a paid call) in place of the local segmenter: the same
    square, the instance at the pin (:func:`instance_at`), the same record plus the call's
    ``cost_usd`` and ``predict_seconds``. ``ledger`` is awaited with every call made, failed
    ones too (the paid-call ledger). A call that fails, or is refused by the budget, is no
    outline, with the reason: the drafts then stand unchecked and say why."""
    from basis.vision.localize import VisualPrompt
    from basis.vision.schemas import ComponentLabel

    started = time.perf_counter()
    base: dict[str, Any] = {"picture": view.label, "segmenter": SAM3_SEGMENTER}
    none = _none_of(base, started)
    cut = await asyncio.to_thread(cut_square, view, lon, lat, max_pixel_m=max_pixel_m)
    if isinstance(cut, str):
        return none(cut)
    base["pixel_size_m"] = round(cut.ground_px, 4)
    try:
        image = await asyncio.to_thread(_sent, cut)
        prompt = VisualPrompt(label=ComponentLabel.ROOF, text=phrase)
        found, call = await localizer.run_prompts(image, [prompt], threshold=threshold)
    except Exception as exc:  # the call, the budget, the response
        failed = getattr(exc, "call", None)
        if failed is not None and ledger is not None:
            await _ledgered(ledger, failed)
        return none(f"the segmenter failed: {type(exc).__name__}: {exc}"[:300])
    if ledger is not None:
        await _ledgered(ledger, call)
    base["cost_usd"] = call.cost_usd
    base["predict_seconds"] = call.predict_seconds
    instances = [(float(i.score), i.mask.decode()) for i in found[0] if i.mask is not None]
    return await asyncio.to_thread(outline_of_instances, cut, instances, base, started)


async def _ledgered(ledger: Callable[[Any], Awaitable[None]], call: Any) -> None:
    """Write the call's ledger row; a ledger that fails is logged, never the outline's end."""
    try:
        await ledger(call)
    except Exception:
        logger.exception("the SAM 3 call's ledger row was not written")


#: The ledger's activity for the gather's SAM 3 call.
SAM3_ACTIVITY: Final = "geo.gather.overhead"


@dataclass
class Sam3Outliner:
    """``MEASURE_DRAFTS_OVERHEAD_SEGMENTER=sam3`` in the geo worker: :func:`outline_at_sam3`
    with every call a row of the study's ``llm_calls`` (``kind`` localization, the predict
    seconds at the backend's rate, the cost as metered, the latency), and the study's budget
    (``STUDY_BUDGET_USD`` less what its ledger has spent) checked before the call.
    ``localizer`` None: SAM 3 is not set up in this worker, and the record says so."""

    localizer: Any | None
    recorder: Any  # basis.llm.recorder.Recorder, with spent_usd(study_id)
    study_budget_usd: float

    async def outline(self, view: View, lon: float, lat: float, study_id: Any) -> dict[str, Any]:
        from basis.llm.call import CallContext, step_entry
        from basis.llm.provider import Budget
        from basis.llm.recorder import KIND_LOCALIZATION, STATUS_ERROR, STATUS_OK

        started = time.perf_counter()
        base: dict[str, Any] = {"picture": view.label, "segmenter": SAM3_SEGMENTER}
        if self.localizer is None:
            return _none_of(base, started)(
                "SAM 3 is not set up in this worker (no REPLICATE_API_TOKEN or LOCALIZER_URL)"
            )
        spent = 0.0
        if hasattr(self.recorder, "spent_usd"):
            spent = float(await self.recorder.spent_usd(study_id))
        budget = Budget(remaining_usd=max(0.0, self.study_budget_usd - spent))
        ctx = CallContext(
            study_id=study_id,
            run_id=None,
            activity=SAM3_ACTIVITY,
            budget=budget,
            recorder=self.recorder,
        )
        localizer = self.localizer
        version = getattr(localizer, "version", None)
        model = str(getattr(localizer, "model", None) or type(localizer).__name__)
        reserve = 30.0 * float(getattr(localizer, "usd_per_second", 0.0) or 0.0)

        async def ledger(call: Any) -> None:
            ok = call.status == "succeeded"
            await self.recorder.record(
                step_entry(
                    ctx,
                    kind=KIND_LOCALIZATION,
                    provider=str(getattr(localizer, "provider", type(localizer).__name__)),
                    model=f"{model}@{version}" if version else model,
                    quantity=call.predict_seconds,
                    unit="second",
                    unit_price_usd=float(getattr(localizer, "usd_per_second", 0.0) or 0.0),
                    cost_usd=call.cost_usd,
                    status=STATUS_OK if ok else STATUS_ERROR,
                    error=None if ok else f"prediction {call.status}",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    response_id=call.prediction_id,
                    params={"prompts": list(call.prompts), "what": "overhead outline"},
                    response={"status": call.status, "predict_seconds": call.predict_seconds},
                )
            )
            budget.charge(call.cost_usd)

        try:
            budget.reserve(reserve)
        except Exception as exc:  # BudgetExceededError: no call is made
            return _none_of(base, started)(f"the segmenter failed: {type(exc).__name__}: {exc}")
        return await outline_at_sam3(view, lon, lat, localizer, ledger=ledger)


__all__ = [
    "CROP_M",
    "SAM3_ACTIVITY",
    "SAM3_MAX_PIXEL_M",
    "SAM3_PHRASE",
    "SAM3_SEGMENTER",
    "SAM3_THRESHOLD",
    "RoofLocalizer",
    "Sam3Outliner",
    "instance_at",
    "outline_at_sam3",
    "outline_of_instances",
    "rescaled",
    "MAX_PIXEL_M",
    "MIN_ROOF_M2",
    "PIN_REACH_M",
    "ROOF_CLASSES",
    "BuildingSegmenter",
    "Cut",
    "View",
    "cut_square",
    "outline_at",
    "part_at",
    "roof_mask",
]
