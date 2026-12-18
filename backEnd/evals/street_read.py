"""A vision model doing section 145's labeller's job on the street views (EVAL_REPORT 184).

The stages run from :mod:`evals.street_measure` (``read``, ``openings``, ``compare``); this
module holds them so the measuring module stays the geometry.

``read``
    Each prepared view (``<run>/<house>/view<i>.png``, :func:`evals.street_measure.prepare`)
    goes to a model in two passes, as section 109 placed corners:

    1. the whole view under a coordinate grid whose numbers are the view's own pixels
       (``street_view_read``): the eave points, the wall's foot points, the storeys, the wall
       and roof materials, the windows, doors and garage doors on the seen wall, the site
       items, or a refusal (a blurred house, no eave to read);
    2. a zoomed crop around the pass-1 points under a fine grid, the points drawn as numbered
       rings (``street_view_refine``): each point moved onto the gutter's bottom edge or the
       wall's foot, or marked not visible (dropped: a hidden foot is never guessed).

    The answers become ``labels_<model>_r<n>/<house>.json`` in the labeller's format
    (``eave0``, ``base0``, ``storeys``, ``material``, ``openings_front``, ``site``,
    ``visible``, ``base0_at``, ``seen_wall_is_a_lower_wing``) with ``by`` set to the model, so
    the ``score`` stage reads them as it reads the labeller's. View 1's reading is kept under
    ``view1`` in the same file. Every call goes through :func:`basis.llm.call.call_model` with
    the run's ledger (:class:`evals.record.FileLedgerRecorder`): model, prompt version and
    sha256, effort, tokens, cost and latency in ``llm_calls.jsonl``. The run's budget is the
    task's cap less what every earlier run under the same root spent
    (:func:`spent_usd`), so the cap holds across the pilot and the full run.

``openings``
    SAM 3 (the product's Replicate localizer, phrase set ``v3``: "house window", "front door",
    "garage door") on each view; an instance is on the seen wall when its box's centre falls
    between the seen wall's two corners as the footprint places them (:func:`wall_span`),
    and counted at the product's per-class thresholds. Every prediction is a ledger row.

``compare``
    Every label directory scored by :func:`evals.street_measure.score_house` and compared with
    the labeller's: heights by method against the lidar and the drawings, refusals, storeys,
    materials, openings and site items, the points' pixel distance from the labeller's, cost,
    tokens and latency per call, and the repeat-to-repeat noise.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import random
import statistics
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field, field_validator

from basis.llm import prompts
from basis.llm.call import CallContext
from basis.llm.cost import estimate_usd
from basis.llm.provider import ChatProvider, ChatRequest, ImagePart, Message
from basis.llm.recorder import CallRecord
from evals.measure_vlm import ModelSetup

READ_PROMPT: Final = "street_view_read"
REFINE_PROMPT: Final = "street_view_refine"
PROMPT_VERSION: Final = "v1"
# The view goes out at three quarters of its 1600 x 1200 pixels: 1.08 MP, under Claude's
# 1.15 MP (so neither provider rescales it again) and at OpenAI's 768 px short side tiles.
SENT_W: Final = 1200
SENT_H: Final = 900
READ_MAJOR_PX: Final = 100
READ_MINOR_PX: Final = 50
REFINE_MAJOR_PX: Final = 50
REFINE_MINOR_PX: Final = 10
REFINE_PAD_PX: Final = 60
REFINE_MIN_W: Final = 480
REFINE_MIN_H: Final = 360
# A refined point may sit this many view pixels outside the crop (a line drawn on its edge).
REFINE_SLACK_PX: Final = 2.0
MAX_EAVE: Final = 6
MAX_FOOT: Final = 4
NOTE_MAX: Final = 600
MARK_RADIUS: Final = 9

WallMaterial = Literal[
    "brick",
    "stone",
    "stucco",
    "vinyl_siding",
    "wood_siding",
    "wood_shingle",
    "fiber_cement",
    "metal_siding",
    "block",
    "other",
    "not_readable",
]
RoofMaterial = Literal[
    "asphalt_shingle",
    "wood_shingle",
    "metal",
    "tile",
    "slate",
    "rolled_or_flat",
    "other",
    "not_readable",
]
SiteItem = Literal[
    "driveway",
    "walkway",
    "porch",
    "steps",
    "deck",
    "patio",
    "fence",
    "carport",
    "detached_garage",
    "retaining_wall",
    "hedge_or_shrubs",
    "street_tree",
    "utility_pole",
    "vehicles",
]
SITE_ITEMS: Final[tuple[str, ...]] = SiteItem.__args__  # type: ignore[attr-defined]


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > NOTE_MAX:
        return value[: NOTE_MAX - 1] + "…"
    return value


class Pt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x: float
    y: float


Count = Annotated[int, Field(ge=0, le=60)]


class ReadAnswer(BaseModel):
    """Pass 1 (``street_view_read``): what the model fills for one view."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    house_readable: bool
    refusal: str | None
    visible: str = Field(max_length=NOTE_MAX)
    eave_points: list[Pt] = Field(max_length=MAX_EAVE)
    foot_points: list[Pt] = Field(max_length=MAX_FOOT)
    foot_is_porch_front: bool
    seen_wall_is_a_lower_wing: bool
    storeys: Annotated[int, Field(ge=1, le=5)] | None
    windows: Count
    doors: Count
    garage_doors: Count
    wall_material: WallMaterial
    roof_material: RoofMaterial
    site_items: list[SiteItem] = Field(max_length=len(SITE_ITEMS))
    notes: str = Field(max_length=NOTE_MAX)

    @field_validator("visible", "notes", "refusal", mode="before")
    @classmethod
    def _clip_text(cls, value: Any) -> Any:
        return _clip(value)


class Refined(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(max_length=4)
    x: float
    y: float
    visible: bool


class RefineAnswer(BaseModel):
    """Pass 2 (``street_view_refine``): every ring's corrected position."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    points: list[Refined] = Field(max_length=MAX_EAVE + MAX_FOOT)
    notes: str = Field(max_length=NOTE_MAX)

    @field_validator("notes", mode="before")
    @classmethod
    def _clip_notes(cls, value: Any) -> Any:
        return _clip(value)


# ------------------------------------------------------------------ the pictures sent

Box = tuple[int, int, int, int]
Mark = tuple[str, float, float]


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size)


def sent_size(box: Box, limit: tuple[int, int] = (SENT_W, SENT_H)) -> tuple[int, int]:
    """The pixel size a crop of the view goes out at: scaled to fit ``limit``, aspect kept."""
    w, h = box[2] - box[0], box[3] - box[1]
    if w <= 0 or h <= 0:
        raise ValueError(f"empty box {box}")
    k = min(limit[0] / w, limit[1] / h)
    return max(1, round(w * k)), max(1, round(h * k))


def grid_image(
    image: Image.Image,
    box: Box,
    *,
    major: int,
    minor: int,
    marks: Sequence[Mark] = (),
) -> tuple[bytes, tuple[int, int]]:
    """The crop ``box`` of the view (view pixels) as a JPEG at :func:`sent_size`, with grid
    lines every ``minor`` view pixels (light) and every ``major`` (stronger, numbered with
    the view pixel they stand on), and each mark drawn as a numbered ring. The numbers are
    the view's own coordinates, so an answer read off them is in the view's pixels at any
    zoom (the labeller's gridded crops, section 145.5)."""
    out_w, out_h = sent_size(box)
    k = out_w / (box[2] - box[0])
    crop = image.convert("RGB").crop(box).resize((out_w, out_h), Image.Resampling.LANCZOS)
    layer = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = _font(14)

    def px(v: float, origin: int) -> float:
        return (v - origin) * k

    for axis in ("x", "y"):
        lo, hi = (box[0], box[2]) if axis == "x" else (box[1], box[3])
        start = (lo // minor) * minor
        for v in range(start, hi + 1, minor):
            if v < lo:
                continue
            strong = v % major == 0
            colour = (255, 40, 40, 200) if strong else (255, 255, 255, 70)
            p = px(v, lo)
            if axis == "x":
                d.line((p, 0, p, out_h), fill=colour, width=1)
            else:
                d.line((0, p, out_w, p), fill=colour, width=1)
    canvas = Image.alpha_composite(crop.convert("RGBA"), layer)
    d = ImageDraw.Draw(canvas)
    for v in range(((box[0] + major - 1) // major) * major, box[2] + 1, major):
        p = px(v, box[0])
        if p + 7 * len(str(v)) + 5 > out_w:
            continue  # a number at the right edge would be cut to a misleading part
        for y in (2, out_h - 18):
            d.rectangle((p + 1, y, p + 7 * len(str(v)) + 5, y + 15), fill=(255, 255, 255))
            d.text((p + 3, y), str(v), fill=(200, 0, 0), font=font)
    for v in range(((box[1] + major - 1) // major) * major, box[3] + 1, major):
        p = px(v, box[1])
        if p + 16 > out_h:
            continue
        for x in (2, out_w - 7 * len(str(v)) - 8):
            d.rectangle((x, p + 1, x + 7 * len(str(v)) + 4, p + 16), fill=(255, 255, 255))
            d.text((x + 2, p + 1), str(v), fill=(200, 0, 0), font=font)
    for name, mx, my in marks:
        cx, cy = px(mx, box[0]), px(my, box[1])
        r = MARK_RADIUS
        ring = (0, 230, 0) if name.startswith("E") else (40, 140, 255)
        d.ellipse((cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1), outline=(0, 0, 0), width=3)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=ring, width=2)
        d.rectangle((cx + r + 2, cy - r - 14, cx + r + 30, cy - r + 2), fill=(0, 0, 0))
        d.text((cx + r + 4, cy - r - 14), name, fill=ring, font=font)
    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, format="JPEG", quality=90)
    return buf.getvalue(), (out_w, out_h)


def refine_box(points: Sequence[tuple[float, float]], width: int, height: int) -> Box:
    """The crop pass 2 is shown: the points' bounding box padded by :data:`REFINE_PAD_PX`, at
    least :data:`REFINE_MIN_W` x :data:`REFINE_MIN_H`, grown to the view's 4:3, and moved
    inside the view (cut to it when larger)."""
    if not points:
        raise ValueError("no points to refine")
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    x0, x1 = min(xs) - REFINE_PAD_PX, max(xs) + REFINE_PAD_PX
    y0, y1 = min(ys) - REFINE_PAD_PX, max(ys) + REFINE_PAD_PX
    w, h = max(x1 - x0, REFINE_MIN_W), max(y1 - y0, REFINE_MIN_H)
    aspect = width / height
    if w / h < aspect:
        w = h * aspect
    else:
        h = w / aspect
    w, h = min(w, width), min(h, height)
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    left = min(max(cx - w / 2, 0.0), width - w)
    top = min(max(cy - h / 2, 0.0), height - h)
    return (
        int(math.floor(left)),
        int(math.floor(top)),
        int(math.ceil(left + w)),
        int(math.ceil(top + h)),
    )


def inside_view(
    points: Sequence[Pt], width: int, height: int
) -> tuple[list[tuple[float, float]], int]:
    """The points inside the view, and how many fell outside (dropped)."""
    kept = [(p.x, p.y) for p in points if 0 <= p.x <= width and 0 <= p.y <= height]
    return kept, len(points) - len(kept)


def apply_refine(
    eave: Sequence[tuple[float, float]],
    foot: Sequence[tuple[float, float]],
    answer: RefineAnswer,
    box: Box,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]], list[str]]:
    """Pass 2's answer on pass 1's points: a ring moved inside the crop takes its new place;
    a ring marked not visible is dropped; a ring the answer left out, or moved outside the
    crop, keeps its pass-1 place (the reason is returned). Ids are ``E1..`` and ``F1..`` in
    pass-1 order."""
    by_id = {r.id.strip().upper(): r for r in answer.points}
    notes: list[str] = []

    def one(prefix: str, pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for i, p in enumerate(pts, start=1):
            key = f"{prefix}{i}"
            r = by_id.get(key)
            if r is None:
                notes.append(f"{key} not answered: pass-1 place kept")
                out.append(p)
            elif not r.visible:
                notes.append(f"{key} not visible on the crop: dropped")
            elif not (
                box[0] - REFINE_SLACK_PX <= r.x <= box[2] + REFINE_SLACK_PX
                and box[1] - REFINE_SLACK_PX <= r.y <= box[3] + REFINE_SLACK_PX
            ):
                notes.append(f"{key} moved outside the crop: pass-1 place kept")
                out.append(p)
            else:
                out.append((r.x, r.y))
        return out

    return one("E", eave), one("F", foot), notes


# ------------------------------------------------------------------ the requests


def read_text(width: int, height: int) -> str:
    return (
        f"The picture is {width} x {height} pixels in the grid's coordinates; its centre is at "
        f"x = {width // 2}. The grid's red lines are every {READ_MAJOR_PX} px, numbered; the "
        f"faint lines every {READ_MINOR_PX} px. Read the house at the centre."
    )


def refine_text(box: Box, marks: Sequence[Mark]) -> str:
    rings = ", ".join(f"{n} at ({x:.0f}, {y:.0f})" for n, x, y in marks)
    return (
        f"The crop shows x from {box[0]} to {box[2]} and y from {box[1]} to {box[3]} of the "
        f"full picture. Red lines every {REFINE_MAJOR_PX} px, numbered; faint lines every "
        f"{REFINE_MINOR_PX} px. The rings: {rings}."
    )


def _request(
    setup: ModelSetup,
    prompt_name: str,
    jpeg: bytes,
    text: str,
    ref: str,
    response_model: type[BaseModel],
    ctx: CallContext,
) -> ChatRequest:
    prompt = prompts.load(prompt_name, PROMPT_VERSION)
    return ChatRequest(
        model=setup.model,
        system=prompt.text,
        messages=(
            Message(
                role="user",
                content=text,
                images=(
                    ImagePart(
                        data_base64=base64.b64encode(jpeg).decode("ascii"),
                        detail="high",
                        ref=ref,
                    ),
                ),
            ),
        ),
        response_model=response_model,
        max_tokens=setup.max_tokens,
        reasoning_effort=setup.effort,
        prompt_version=prompt.version_id,
        study_id=str(ctx.study_id),
        activity=ctx.activity,
    )


def worst_case_usd(setup: ModelSetup) -> float:
    """What :func:`basis.llm.call.call_model` reserves for one call of ``setup`` (one image,
    the longer prompt and message)."""
    chars = max(
        len(prompts.load(READ_PROMPT, PROMPT_VERSION).text),
        len(prompts.load(REFINE_PROMPT, PROMPT_VERSION).text),
    )
    return estimate_usd(setup.model, setup.max_tokens, chars + 600, 1)


# ------------------------------------------------------------------ one view


@dataclass(slots=True)
class CallNote:
    """One call's ledger figures (every attempt of it summed)."""

    prompt: str
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    seconds: float = 0.0
    attempts: int = 0
    answered: bool = False
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ViewRead:
    """One model's reading of one view, both passes."""

    house: str
    view: int
    model: str
    repeat: int
    answer: dict[str, Any] | None = None
    eave_pass1: list[tuple[float, float]] = field(default_factory=list)
    foot_pass1: list[tuple[float, float]] = field(default_factory=list)
    eave: list[tuple[float, float]] = field(default_factory=list)
    foot: list[tuple[float, float]] = field(default_factory=list)
    refine_box: Box | None = None
    refine_notes: list[str] = field(default_factory=list)
    dropped_outside: int = 0
    calls: list[CallNote] = field(default_factory=list)
    failed: str | None = None

    @property
    def readable(self) -> bool:
        return bool(self.answer and self.answer.get("house_readable") and self.eave)


def _ledger_note(
    prompt: str, records: Sequence[CallRecord], entity: uuid.UUID, attempts: Mapping[str, Any]
) -> CallNote:
    mine = [r for r in records if r.entry.entity_id == entity]
    return CallNote(
        prompt=prompt,
        cost_usd=float(sum((r.cost_usd for r in mine), 0)),
        input_tokens=sum(r.entry.usage.input_tokens for r in mine),
        output_tokens=sum(r.entry.usage.output_tokens for r in mine),
        reasoning_tokens=sum(r.entry.usage.reasoning_output_tokens for r in mine),
        seconds=float(attempts.get("seconds") or 0.0),
        attempts=int(attempts.get("attempts") or 0),
        errors=list(attempts.get("errors") or []),
    )


async def read_view(
    provider: ChatProvider,
    ctx: CallContext,
    records: Sequence[CallRecord],
    setup: ModelSetup,
    house: str,
    view: int,
    png: Path,
    repeat: int,
    *,
    refine: bool = True,
) -> ViewRead:
    """Pass 1 on the gridded view, then pass 2 on the zoomed crop of its points (skipped on a
    refusal, a failure, or with ``refine`` off). The image work runs on a thread."""
    from evals.predict_multiview import call_with_retries

    out = ViewRead(house, view, setup.model, repeat)
    image = await asyncio.to_thread(lambda: Image.open(png).convert("RGB"))
    width, height = image.size
    full: Box = (0, 0, width, height)
    jpeg, _ = await asyncio.to_thread(
        grid_image, image, full, major=READ_MAJOR_PX, minor=READ_MINOR_PX
    )
    entity = uuid.uuid4()
    request = _request(
        setup,
        READ_PROMPT,
        jpeg,
        read_text(width, height),
        f"{house}:view{view}:grid",
        ReadAnswer,
        ctx,
    )
    parsed, attempts = await call_with_retries(provider, request, ctx.about("street_view", entity))
    note = _ledger_note(READ_PROMPT, records, entity, attempts)
    out.calls.append(note)
    if not isinstance(parsed, ReadAnswer):
        out.failed = "; ".join(note.errors) or "no usable answer"
        return out
    note.answered = True
    out.answer = parsed.model_dump(mode="json")
    eave, n_eave = inside_view(parsed.eave_points, width, height)
    foot, n_foot = inside_view(parsed.foot_points, width, height)
    out.dropped_outside = n_eave + n_foot
    if not parsed.house_readable:
        return out
    out.eave_pass1, out.foot_pass1 = eave, foot
    out.eave, out.foot = list(eave), list(foot)
    if not refine or not eave:
        return out
    box = refine_box([*eave, *foot], width, height)
    marks: list[Mark] = [(f"E{i}", x, y) for i, (x, y) in enumerate(eave, start=1)]
    marks += [(f"F{i}", x, y) for i, (x, y) in enumerate(foot, start=1)]
    crop, _ = await asyncio.to_thread(
        grid_image, image, box, major=REFINE_MAJOR_PX, minor=REFINE_MINOR_PX, marks=marks
    )
    entity2 = uuid.uuid4()
    request2 = _request(
        setup,
        REFINE_PROMPT,
        crop,
        refine_text(box, marks),
        f"{house}:view{view}:refine",
        RefineAnswer,
        ctx,
    )
    parsed2, attempts2 = await call_with_retries(
        provider, request2, ctx.about("street_view", entity2)
    )
    note2 = _ledger_note(REFINE_PROMPT, records, entity2, attempts2)
    out.calls.append(note2)
    out.refine_box = box
    if not isinstance(parsed2, RefineAnswer):
        out.refine_notes.append("pass 2 gave no usable answer: pass-1 points kept")
        return out
    note2.answered = True
    out.eave, out.foot, out.refine_notes = apply_refine(eave, foot, parsed2, box)
    return out


# ------------------------------------------------------------------ the label file


def _xy(points: Sequence[tuple[float, float]]) -> list[list[float]]:
    return [[round(float(x), 1), round(float(y), 1)] for x, y in points]


def view_labels(read: ViewRead) -> dict[str, Any]:
    """One view's reading in the labeller's keys (``eave0`` is empty on a refusal or a
    failure, and ``visible`` then says why: the ``score`` stage's refusal)."""
    a = read.answer or {}
    if read.failed is not None:
        return {"eave0": [], "visible": f"read failed: {read.failed}", "read_failed": True}
    if not a.get("house_readable") or not read.eave:
        why = a.get("refusal") or (
            "every eave point dropped on the zoomed crop" if a.get("house_readable") else ""
        )
        return {
            "eave0": [],
            "visible": f"refused: {why}".strip(),
            "refused_by_model": True,
            "seen": a.get("visible"),
        }
    out: dict[str, Any] = {
        "visible": a.get("visible"),
        "eave0": _xy(read.eave),
        "eave_line": "bottom of gutter and fascia",
        "base0": _xy(read.foot),
        "storeys": a.get("storeys"),
        "material": f"{a.get('wall_material')} walls, {a.get('roof_material')} roof",
        "wall_material": a.get("wall_material"),
        "roof_material": a.get("roof_material"),
        "openings_front": {
            "windows": a.get("windows"),
            "doors": a.get("doors"),
            "garage_doors": a.get("garage_doors"),
        },
        "site": list(a.get("site_items") or []),
        "eave0_pass1": _xy(read.eave_pass1),
        "base0_pass1": _xy(read.foot_pass1),
        "refine_box": None if read.refine_box is None else list(read.refine_box),
        "refine_notes": read.refine_notes,
        "note": a.get("notes"),
    }
    if a.get("foot_is_porch_front") and read.foot:
        out["base0_at"] = "roof"
    if a.get("seen_wall_is_a_lower_wing"):
        out["seen_wall_is_a_lower_wing"] = True
    return out


def to_labels(setup: ModelSetup, repeat: int, reads: Sequence[ViewRead]) -> dict[str, Any]:
    """The house's label file: view 0's reading at the top level (what ``score`` reads, as
    the labeller's eave was on view 0), view 1's under ``view1``."""
    by_view = {r.view: r for r in reads}
    top = view_labels(by_view[0]) if 0 in by_view else {"eave0": [], "visible": "not read"}
    labels: dict[str, Any] = {
        "by": setup.model,
        "reader": {
            "effort": setup.effort,
            "answer_budget_tokens": setup.max_tokens,
            "temperature": "not sent (reasoning models refuse it)",
            "prompts": [f"{READ_PROMPT}/{PROMPT_VERSION}", f"{REFINE_PROMPT}/{PROMPT_VERSION}"],
            "repeat": repeat,
        },
        **top,
    }
    if 1 in by_view:
        labels["view1"] = view_labels(by_view[1])
    return labels


# ------------------------------------------------------------------ the money


def spent_usd(root: Path) -> float:
    """Every ``llm_calls.jsonl`` row's cost under ``root`` (each run of the task), so the
    cap holds across runs."""
    total = 0.0
    if not root.exists():
        return 0.0
    for path in sorted(root.rglob("llm_calls.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                total += float(json.loads(line).get("cost_usd") or 0.0)
    return total


def run_budget(cap_usd: float, spent: float, margin_usd: float) -> float:
    """What this run may spend: the cap less what was spent less a margin for the calls in
    flight when the last reservation passes (concurrency x the largest call)."""
    return max(0.0, cap_usd - spent - margin_usd)


# ------------------------------------------------------------- normalising the labeller's words


def wall_classes(text: str | None) -> set[str]:
    """The wall cladding classes a label's words name (``read`` answers name one class; the
    labeller wrote words). Empty: nothing readable named."""
    t = (text or "").lower()
    walls = t.split(" walls")[0] if " walls" in t else t
    out: set[str] = set()
    if "not readable" in walls and "brick" not in walls:
        return out
    pairs = (
        ("brick", "brick"),
        ("stucco", "stucco"),
        ("vinyl", "vinyl_siding"),
        ("clapboard", "wood_siding"),
        ("lap siding", "wood_siding"),
        ("wood siding", "wood_siding"),
        ("wood_siding", "wood_siding"),
        ("wood shingle", "wood_shingle"),
        ("wood_shingle", "wood_shingle"),
        ("stone", "stone"),
        ("fiber cement", "fiber_cement"),
        ("fiber_cement", "fiber_cement"),
        ("metal siding", "metal_siding"),
        ("metal_siding", "metal_siding"),
    )
    head = t.split(",")[0]
    for key, cls in pairs:
        if key in head:
            out.add(cls)
    return out


def roof_classes(text: str | None) -> set[str]:
    """The roof covering classes a label's words name; empty when none or "not readable"
    (a label naming two possibilities, "rolled or metal", accepts either)."""
    t = (text or "").lower()
    roof = next((part for part in t.split(",") if "roof" in part), "")
    if not roof or "not readable" in roof:
        return set()
    out: set[str] = set()
    for key, cls in (
        ("asphalt", "asphalt_shingle"),
        ("wood shingle", "wood_shingle"),
        ("wood_shingle", "wood_shingle"),
        ("metal", "metal"),
        ("tile", "tile"),
        ("slate", "slate"),
        ("rolled", "rolled_or_flat"),
        ("flat", "rolled_or_flat"),
    ):
        if key in roof:
            out.add(cls)
    return out


SITE_WORDS: Final[tuple[tuple[str, str], ...]] = (
    ("driveway", "driveway"),
    ("drive", "driveway"),
    ("sidewalk", "walkway"),
    ("walk", "walkway"),
    ("porch", "porch"),
    ("steps", "steps"),
    ("deck", "deck"),
    ("patio", "patio"),
    ("fence", "fence"),
    ("carport", "carport"),
    ("canopy", "carport"),
    ("hedge", "hedge_or_shrubs"),
    ("shrub", "hedge_or_shrubs"),
    ("brush", "hedge_or_shrubs"),
    ("tree", "street_tree"),
    ("pole", "utility_pole"),
    ("vehicle", "vehicles"),
    ("trailer", "vehicles"),
    ("retaining", "retaining_wall"),
)


def site_kinds(items: Sequence[str]) -> tuple[set[str], set[str]]:
    """``(present, absent)``: the site kinds a label's items name, an item opening with
    "no " naming what is absent ("no fence in front")."""
    present: set[str] = set()
    absent: set[str] = set()
    for item in items:
        t = item.lower().strip()
        if t in SITE_ITEMS:
            present.add(t)
            continue
        negative = t.startswith("no ")
        for key, kind in SITE_WORDS:
            if key in t:
                (absent if negative else present).add(kind)
    return present, absent - present


# ------------------------------------------------------------------ comparing


def polyline_y(points: Sequence[Sequence[float]], x: float) -> float | None:
    """The labelled line's y at ``x`` (linear between its points, flat past its ends)."""
    pts = sorted((float(p[0]), float(p[1])) for p in points)
    if not pts:
        return None
    if x <= pts[0][0]:
        return pts[0][1]
    if x >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
        if x0 <= x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return None


def point_offsets(
    model: Sequence[Sequence[float]], labeller: Sequence[Sequence[float]]
) -> list[float]:
    """For each model point, its vertical pixel distance from the labeller's line at its x
    (absolute). Empty when either side has no points."""
    out = []
    for p in model:
        y = polyline_y(labeller, float(p[0]))
        if y is not None:
            out.append(abs(float(p[1]) - y))
    return out


def bootstrap_diff(
    a: Sequence[float], b: Sequence[float], n: int = 4000, seed: int = 7
) -> tuple[float, float]:
    """The 95 % interval of the mean of ``a - b`` (paired), resampling the pairs."""
    if len(a) != len(b) or not a:
        raise ValueError("paired samples of equal, non-zero length")
    diffs = [x - y for x, y in zip(a, b, strict=True)]
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


# ------------------------------------------------------------------ the read stage

MODEL_KEYS: Final = ("sol", "opus", "sonnet", "luna")


class FakeReader:
    """A provider for ``--dry-run`` and the tests: pass 1 answers a readable house with two
    eave points and one foot point around the picture's middle (or, for a house named in
    ``refuse``, a refusal); pass 2 moves every ring 3 px down. No tokens, so no dollars."""

    name = "fake-reader"

    def __init__(self, refuse: Sequence[str] = ()) -> None:
        self.refuse = set(refuse)
        self.requests: list[ChatRequest] = []

    async def complete(self, request: ChatRequest) -> Any:
        from basis.llm.provider import ChatResponse, Usage, request_params

        self.requests.append(request)
        ref = request.messages[0].images[0].ref or ""
        house = ref.split(":")[0]
        parsed: BaseModel
        if request.response_model is ReadAnswer:
            readable = house not in self.refuse
            parsed = ReadAnswer(
                house_readable=readable,
                refusal=None if readable else "the house is blurred",
                visible="a one-storey house" if readable else "a blurred house",
                eave_points=[Pt(x=700, y=600), Pt(x=900, y=598)] if readable else [],
                foot_points=[Pt(x=800, y=800)] if readable else [],
                foot_is_porch_front=False,
                seen_wall_is_a_lower_wing=False,
                storeys=1,
                windows=2,
                doors=1,
                garage_doors=0,
                wall_material="brick",
                roof_material="asphalt_shingle",
                site_items=["driveway"],
                notes="",
            )
        else:
            rings = request.messages[0].content.split("The rings: ")[1].rstrip(".")
            points = []
            for part in rings.split("), "):
                name, _, rest = part.partition(" at (")
                x, y = (float(v) for v in rest.rstrip(")").split(", "))
                points.append(Refined(id=name.strip(), x=x, y=y + 3, visible=True))
            parsed = RefineAnswer(points=points, notes="")
        return ChatResponse(
            parsed=parsed,
            usage=Usage(input_tokens=0, output_tokens=0),
            model=request.model,
            provider=self.name,
            request_params=request_params(request),
        )


def prepared_views(run: Path, houses: Sequence[str] = ()) -> list[tuple[str, int, Path]]:
    """``(house, view index, png)`` of every prepared case (``houses`` limits them)."""
    out = []
    for case_path in sorted(run.glob("*/case.json")):
        case = json.loads(case_path.read_text(encoding="utf-8"))
        if case.get("outcome") != "prepared" or (houses and case["house"] not in houses):
            continue
        for i, v in enumerate(case.get("views") or []):
            png = case_path.parent / v["file"]
            if png.is_file():
                out.append((case["house"], i, png))
    return out


def read_name(model: str, repeat: int) -> str:
    return f"{model}_r{repeat}"


def _read_record(read: ViewRead) -> dict[str, Any]:
    from dataclasses import asdict

    return asdict(read)


def _read_from(record: Mapping[str, Any]) -> ViewRead:
    calls = [CallNote(**c) for c in record.get("calls") or []]
    data = {k: v for k, v in record.items() if k != "calls"}
    for key in ("eave_pass1", "foot_pass1", "eave", "foot"):
        data[key] = [tuple(p) for p in data.get(key) or []]
    if data.get("refine_box") is not None:
        data["refine_box"] = tuple(data["refine_box"])
    return ViewRead(**data, calls=calls)


def write_labels(out: Path, setups: Mapping[str, ModelSetup]) -> list[Path]:
    """Every ``reads/<model>_r<n>/<house>_view<i>.json`` assembled into
    ``labels_<model>_r<n>/<house>.json``."""
    written = []
    by_model = {s.model: s for s in setups.values()}
    for folder in sorted((out / "reads").glob("*_r*")):
        model, _, rep = folder.name.rpartition("_r")
        setup = by_model.get(model)
        if setup is None:
            continue
        houses: dict[str, list[ViewRead]] = {}
        for path in sorted(folder.glob("*_view*.json")):
            read = _read_from(json.loads(path.read_text(encoding="utf-8")))
            houses.setdefault(read.house, []).append(read)
        target = out / f"labels_{folder.name}"
        target.mkdir(parents=True, exist_ok=True)
        for house, reads in houses.items():
            path = target / f"{house}.json"
            path.write_text(
                json.dumps(to_labels(setup, int(rep), reads), indent=1), encoding="utf-8"
            )
            written.append(path)
    return written


async def run_reads(
    provider: ChatProvider,
    ctx: CallContext,
    records: Sequence[CallRecord],
    jobs: Sequence[tuple[ModelSetup, int, str, int, Path]],
    out: Path,
    *,
    concurrency: int,
    refine: bool = True,
) -> list[ViewRead]:
    """Every job read and written as it finishes (``reads/<model>_r<n>/<house>_view<i>.json``),
    so a stopped run keeps what it paid for; a job whose file exists is not read again."""
    semaphore = asyncio.Semaphore(concurrency)

    async def one(job: tuple[ModelSetup, int, str, int, Path]) -> ViewRead:
        setup, repeat, house, view, png = job
        path = out / "reads" / read_name(setup.model, repeat) / f"{house}_view{view}.json"
        if path.is_file():
            return _read_from(json.loads(path.read_text(encoding="utf-8")))
        async with semaphore:
            read = await read_view(
                provider, ctx, records, setup, house, view, png, repeat, refine=refine
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_read_record(read), indent=1), encoding="utf-8")
        cost = sum(c.cost_usd for c in read.calls)
        print(
            f"{setup.model} r{repeat} {house} view{view}: "
            f"{'refused' if not read.readable else f'{len(read.eave)} eave, {len(read.foot)} foot'}"
            f"{' FAILED ' + read.failed if read.failed else ''} ${cost:.4f}",
            flush=True,
        )
        return read

    return list(await asyncio.gather(*(one(j) for j in jobs)))


def read_stage(args: Any) -> int:
    """``street_measure read``: the jobs, the budget under the cap, the run record."""
    from basis.config import load_settings
    from basis.llm.provider import Budget
    from evals import measure_eval, measure_vlm, record

    out = Path(args.out)
    root = Path(args.root)
    run = record.EvalRun.begin(
        out, harness=__name__, args=args, component="street_measure", version="v2"
    )
    setups: dict[str, ModelSetup] = {}
    try:
        settings = load_settings()
        all_setups = measure_vlm.models_from_settings(settings)
        keys = [k.strip() for k in args.models.split(",") if k.strip()]
        unknown = [k for k in keys if k not in all_setups]
        if unknown:
            raise ValueError(f"unknown models {unknown}; known {list(all_setups)}")
        setups = {k: all_setups[k] for k in keys}
        for name in (READ_PROMPT, REFINE_PROMPT):
            run.prompt(prompts.load(name, PROMPT_VERSION))
        houses = [h for h in args.houses.split(",") if h] if args.houses else []
        views = {int(v) for v in args.views.split(",")}
        found = [v for v in prepared_views(Path(args.run), houses) if v[1] in views]
        if args.limit:
            found = found[: args.limit]
        run.input("cases", args.run)
        repeats = range(args.repeat_start, args.repeat_start + args.repeats)
        jobs = [(setups[k], r, h, i, p) for k in keys for r in repeats for h, i, p in found]
        worst = max(worst_case_usd(s) for s in setups.values())
        spent = spent_usd(root)
        budget_usd = run_budget(args.cap_usd, spent, worst * args.concurrency * 2)
        planned = sum(2 * worst_case_usd(s) for s, *_ in jobs)
        print(
            f"{len(jobs)} view reads ({len(found)} views, models {keys}, repeats "
            f"{list(repeats)}); spent before ${spent:.4f} of the ${args.cap_usd:.2f} cap; this "
            f"run may spend ${budget_usd:.4f}; worst case if every view takes two calls at the "
            f"reservation ${planned:.2f}",
            file=sys.stderr,
        )
        run.note(
            spent_before_usd=round(spent, 6),
            cap_usd=args.cap_usd,
            run_budget_usd=round(budget_usd, 6),
            jobs=len(jobs),
        )
        if args.estimate:
            run.finish({"estimate_only": True, "cost_usd": 0.0})
            return 0
        budget = Budget(remaining_usd=budget_usd)
        ctx = CallContext(
            study_id=uuid.uuid4(),
            run_id=None,
            activity="evals.street_read",
            budget=budget,
            recorder=run.recorder,
        )
        provider: Any = (
            FakeReader(args.refuse.split(","))
            if args.dry_run
            else (measure_eval.m5_provider(settings))
        )
        started = time.monotonic()
        reads = asyncio.run(
            run_reads(
                provider,
                ctx,
                run.recorder.records,
                jobs,
                out,
                concurrency=args.concurrency,
                refine=not args.no_refine,
            )
        )
        write_labels(out, setups)
        for r in reads:
            run.case(
                f"read/{read_name(r.model, r.repeat)}/{r.house}/view{r.view}",
                "failed" if r.failed else "passed",
                kind="street_read",
                detail={
                    "readable": r.readable,
                    "cost_usd": sum(c.cost_usd for c in r.calls),
                    "calls": len(r.calls),
                    "errors": [e for c in r.calls for e in c.errors],
                },
            )
        total = spent_usd(root)
        print(
            f"this run ${budget.spent_usd:.4f} (ledger); the task's total ${total:.4f} of "
            f"${args.cap_usd:.2f}",
            file=sys.stderr,
        )
        run.finish(
            {
                "dry_run": bool(args.dry_run),
                "reads": len(reads),
                "failed": sum(1 for r in reads if r.failed),
                "cost_usd": budget.spent_usd,
                "task_total_usd": total,
                "seconds": round(time.monotonic() - started, 1),
            }
        )
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        if setups:
            write_labels(out, setups)  # what was paid for stays scoreable
        run.finish(None, status=record.STATUS_FAILED, exit_code=2, error=str(exc))
        return 2
    return 0


# ------------------------------------------------------------------ SAM 3 openings

OPENING_LABELS: Final = ("window", "exterior_door", "garage_door")


def wall_span(case: Mapping[str, Any], view: int) -> tuple[float, float] | None:
    """The x pixels (left, right) between which the seen wall stands in view ``view``: its
    two footprint corners projected 3 m below and 3 m above the camera (a view pitched up
    leans a vertical line in toward the top, so the wall's foot stands wider than its eave).
    None when a corner is behind the camera."""
    import numpy as np

    from evals.street_measure import _view_of

    v = case["views"][view]
    cam = v["camera_local_m"]
    pts = []
    for corner in case["seen"]["edge"]:
        for dz in (-3.0, 3.0):
            pts.append([corner[0] - cam[0], corner[1] - cam[1], dz])
    xy, front = _view_of(v).pixel(np.array(pts, dtype=float))
    if not bool(np.all(front)):
        return None
    xs = [float(p[0]) for p in xy]
    return max(0.0, min(xs)), min(float(v["width"]), max(xs))


def on_wall(box_px: Sequence[float], span: tuple[float, float]) -> bool:
    """Whether an instance's box (view pixels x1, y1, x2, y2) is centred inside ``span``."""
    cx = (box_px[0] + box_px[2]) / 2
    return span[0] <= cx <= span[1]


def opening_counts(
    instances: Sequence[Mapping[str, Any]], span: tuple[float, float] | None
) -> dict[str, dict[str, int]]:
    """Per label: instances over the product's count threshold in the whole view and on the
    seen wall."""
    from basis.vision.localize import count_threshold

    out: dict[str, dict[str, int]] = {}
    for label in OPENING_LABELS:
        mine = [
            i for i in instances if i["label"] == label and i["score"] >= count_threshold(label)
        ]
        out[label] = {
            "view": len(mine),
            "wall": sum(1 for i in mine if span is not None and on_wall(i["box_px"], span)),
        }
    return out


async def sam_view(
    localizer: Any, ctx: CallContext, case: Mapping[str, Any], view: int, png: Path
) -> dict[str, Any]:
    from basis.vision.localize import CANDIDATE_THRESHOLD, phrases_for
    from basis.vision.prep import prepare_image
    from basis.vision.schemas import ComponentLabel
    from evals.predict_boxes import record_calls

    data = await asyncio.to_thread(png.read_bytes)
    image = await asyncio.to_thread(prepare_image, data)
    phrases = phrases_for([ComponentLabel(label) for label in OPENING_LABELS])
    started = time.monotonic()
    loc = await localizer.localize(image, phrases, threshold=CANDIDATE_THRESHOLD)
    await record_calls(ctx.about("street_view", uuid.uuid4()), localizer, loc.calls, "v3")
    w, h = image.original_width, image.original_height
    instances = [
        {
            "label": i.label.value,
            "phrase": i.phrase,
            "score": round(i.score, 4),
            "box_px": [i.box.x1 * w, i.box.y1 * h, i.box.x2 * w, i.box.y2 * h],
            "mask": None if i.mask is None else i.mask.model_dump(mode="json"),
        }
        for i in loc.instances
    ]
    span = wall_span(case, view)
    return {
        "house": case["house"],
        "view": view,
        "span_px": span,
        "instances": instances,
        "counts": opening_counts(instances, span),
        "cost_usd": loc.cost_usd,
        "predict_seconds": loc.predict_seconds,
        "seconds": round(time.monotonic() - started, 2),
        "sent_px": [image.width, image.height],
    }


def openings_stage(args: Any) -> int:
    """``street_measure openings``: SAM 3 on every prepared view, under the same cap."""
    from basis.config import load_settings
    from basis.llm.provider import Budget
    from evals import record
    from evals.predict_boxes import make_localizer

    out = Path(args.out)
    run = record.EvalRun.begin(
        out, harness=__name__, args=args, component="street_measure", version="v2"
    )
    try:
        spent = spent_usd(Path(args.root))
        budget = Budget(remaining_usd=run_budget(args.cap_usd, spent, 0.5))
        localizer = make_localizer(load_settings(), budget)
        if localizer is None:
            raise ValueError("SAM 3 needs REPLICATE_API_TOKEN")
        ctx = CallContext(
            study_id=uuid.uuid4(),
            run_id=None,
            activity="evals.street_read.openings",
            budget=budget,
            recorder=run.recorder,
        )
        cases = {
            json.loads(p.read_text())["house"]: json.loads(p.read_text())
            for p in Path(args.run).glob("*/case.json")
        }
        found = prepared_views(Path(args.run))

        async def go() -> list[dict[str, Any]]:
            res = []
            for house, view, png in found:
                target = out / "openings" / f"{house}_view{view}.json"
                if target.is_file():
                    res.append(json.loads(target.read_text()))
                    continue
                got = await sam_view(localizer, ctx, cases[house], view, png)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(got), encoding="utf-8")
                print(house, view, got["counts"], f"${got['cost_usd']:.4f}", flush=True)
                res.append(got)
            return res

        rows = asyncio.run(go())
        for r in rows:
            run.case(f"sam3/{r['house']}/view{r['view']}", "passed", detail=r["counts"])
        run.finish(
            {
                "views": len(rows),
                "cost_usd": budget.spent_usd,
                "task_total_usd": spent_usd(Path(args.root)),
            }
        )
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        run.finish(None, status=record.STATUS_FAILED, exit_code=2, error=str(exc))
        return 2
    return 0


# ------------------------------------------------------------------ the compare stage

LABELLER: Final = "labeller"
HEIGHT_TRUTHS: Final = ("lidar_wall_m", "habs_wall_m", "habs_m")
# The methods of 145.5 in the order its table ranked them, then the baselines.
METHOD_ORDER: Final = (
    "checked",
    "depth / depth foot",
    "roof / depth foot",
    "roof / lidar",
    "depth / lidar",
    "footprint / lidar",
    "roof / lidar, camera 2.5 m",
    "roof / lidar, camera 2.2 m",
    "footprint / lidar, camera 2.2 m",
    "footprint / lidar, camera 2.5 m",
    "roof / road",
    "depth / road",
    "footprint / road",
    "footprint / foot",
    "roof / foot",
    "depth / foot",
    "footprint / depth foot",
    "depth only",
    "lidar eave",
    "9 ft x storeys",
)


@dataclass(frozen=True, slots=True)
class Reader:
    """One reading of every view: the labeller, or a model's repeat."""

    model: str  # LABELLER or the model id
    repeat: int
    labels: Path
    effort: str | None = None

    @property
    def name(self) -> str:
        return LABELLER if self.model == LABELLER else f"{self.model} r{self.repeat}"


def find_readers(labeller: Path, reads: Sequence[Path]) -> list[Reader]:
    """The labeller first, then every ``labels_<model>_r<n>`` of the read runs."""
    out = [Reader(LABELLER, 0, labeller)]
    for folder in reads:
        for d in sorted(folder.glob("labels_*_r*")):
            model, _, rep = d.name.removeprefix("labels_").rpartition("_r")
            first = next(iter(sorted(d.glob("*.json"))), None)
            effort = None
            if first is not None:
                effort = (json.loads(first.read_text()).get("reader") or {}).get("effort")
            out.append(Reader(model, int(rep), d, effort))
    return out


def score_reader(
    run: Path, captures: Path, reader: Reader, *, pass1: bool = False
) -> list[dict[str, Any]]:
    """The ``score`` stage's rows for one reader (``pass1``: the model's points before the
    zoomed pass)."""
    from evals import street_measure as sm

    rows = []
    for case_path in sorted(run.glob("*/case.json")):
        case = json.loads(case_path.read_text(encoding="utf-8"))
        if case.get("outcome") != "prepared":
            rows.append({"house": case["house"], "refused": case.get("outcome")})
            continue
        lp = reader.labels / f"{case['house']}.json"
        if not lp.is_file():
            rows.append({"house": case["house"], "refused": "not labelled"})
            continue
        labels = json.loads(lp.read_text(encoding="utf-8"))
        if pass1 and "eave0_pass1" in labels:
            labels = {**labels, "eave0": labels["eave0_pass1"], "base0": labels["base0_pass1"]}
        metas = sm._capture_metas(captures / case["house"])
        meta = metas.get(case["views"][0]["pano"]) if case.get("views") else None
        row = sm.score_house(case, labels, meta)
        row["labels"] = {
            k: v
            for k, v in labels.items()
            if k in ("visible", "storeys", "material", "by", "openings_front", "site")
        }
        row["label_file"] = labels
        rows.append(row)
    return rows


def heights(row: Mapping[str, Any]) -> dict[str, float]:
    """Every method's height of a scored row, with the baselines and ``checked`` (as
    :func:`evals.street_measure.method_table` adds them)."""
    from evals import street_measure as sm

    got: dict[str, float] = {k: v for k, v in (row.get("methods") or {}).items() if v is not None}
    storeys = (row.get("labels") or {}).get("storeys")
    if storeys:
        got["9 ft x storeys"] = sm.STORY_WALL_HEIGHT_M * float(storeys)
    if row.get("lidar_m") is not None:
        got["lidar eave"] = float(row["lidar_m"])
    c = sm.checked(dict(row))
    if c is not None:
        got["checked"] = c
    return got


def height_errors(
    rows_by_repeat: Mapping[int, Sequence[Mapping[str, Any]]], truth: str, method: str
) -> dict[str, list[float]]:
    """``{house: [signed % error per repeat that measured it]}``."""
    out: dict[str, list[float]] = {}
    for rows in rows_by_repeat.values():
        for r in rows:
            t = r.get(truth)
            v = heights(r).get(method) if not r.get("refused") else None
            if t and v is not None:
                out.setdefault(r["house"], []).append(100.0 * (v - t) / t)
    return out


def method_rows(
    readers: Mapping[str, Mapping[int, Sequence[Mapping[str, Any]]]], truth: str
) -> list[dict[str, Any]]:
    """One row per method: for each reader (repeats pooled), the house-repeats scored, the
    mean absolute error and the share within 10 %."""
    out = []
    for method in METHOD_ORDER:
        line: dict[str, Any] = {"method": method}
        for name, by_rep in readers.items():
            errs = [e for es in height_errors(by_rep, truth, method).values() for e in es]
            line[name] = (
                None
                if not errs
                else {
                    "n": len(errs),
                    "mae_pct": statistics.fmean(abs(e) for e in errs),
                    "mean_pct": statistics.fmean(errs),
                    "within_10": sum(abs(e) <= 10 for e in errs),
                }
            )
        if any(line[n] for n in readers):
            out.append(line)
    return out


def policy_rows(
    readers: Mapping[str, Mapping[int, Sequence[Mapping[str, Any]]]], truth: str, method: str
) -> list[dict[str, Any]]:
    """One method as a product would run it, per reader: of the house-repeats that have the
    truth, how many got a height, and of those the mean absolute error, the worst error and
    how many were off by more than 10 % and 20 % (a refusal or no height is not an error)."""
    # a refused row carries no truth: the houses with the truth are taken from every reader
    with_truth = {
        r["house"] for by in readers.values() for rows in by.values() for r in rows if r.get(truth)
    }
    out = []
    for name, by_rep in readers.items():
        possible = sum(1 for rows in by_rep.values() for r in rows if r["house"] in with_truth)
        errs = [e for es in height_errors(by_rep, truth, method).values() for e in es]
        out.append(
            {
                "reader": name,
                "possible": possible,
                "measured": len(errs),
                "mae_pct": statistics.fmean(abs(e) for e in errs) if errs else None,
                "worst_pct": max(errs, key=abs) if errs else None,
                "over_10": sum(abs(e) > 10 for e in errs),
                "over_20": sum(abs(e) > 20 for e in errs),
            }
        )
    return out


def repeat_noise(
    by_rep: Mapping[int, Sequence[Mapping[str, Any]]], truth: str, method: str
) -> dict[str, Any]:
    """The noise of one model's repeats for one method: the mean absolute error of each
    repeat, and per house the spread (largest less smallest height, in % of the truth)."""
    per_repeat = {}
    for rep, rows in by_rep.items():
        errs = [abs(e) for es in height_errors({rep: rows}, truth, method).values() for e in es]
        per_repeat[rep] = statistics.fmean(errs) if errs else None
    spreads = []
    for es in height_errors(by_rep, truth, method).values():
        if len(es) > 1:
            spreads.append(max(es) - min(es))
    return {
        "mae_by_repeat": per_repeat,
        "house_spread_median_pct": statistics.median(spreads) if spreads else None,
        "house_spread_max_pct": max(spreads) if spreads else None,
    }


def paired_pick(
    models: Mapping[str, Mapping[int, Sequence[Mapping[str, Any]]]],
    truth: str,
    method: str,
    cost_by_model: Mapping[str, float],
) -> dict[str, Any]:
    """The project's rule on one method: the best model by mean absolute error over the houses
    every model measured (repeats averaged per house); for each other model the paired 95 %
    interval of its error less the best's; the cheapest model whose interval holds 0 (within
    the noise of the best) is the pick."""
    per_model = {
        m: {
            h: statistics.fmean(abs(e) for e in es)
            for h, es in height_errors(by_rep, truth, method).items()
        }
        for m, by_rep in models.items()
    }
    common = sorted(set.intersection(*(set(v) for v in per_model.values()))) if per_model else []
    if len(common) < 2:
        return {"houses": common, "pick": None, "why": "fewer than two houses every model measured"}
    mae = {m: statistics.fmean(v[h] for h in common) for m, v in per_model.items()}
    best = min(mae, key=lambda m: mae[m])
    within = {}
    for m in mae:
        if m == best:
            within[m] = (0.0, 0.0)
            continue
        within[m] = bootstrap_diff(
            [per_model[m][h] for h in common], [per_model[best][h] for h in common]
        )
    eligible = [m for m, (lo, _hi) in within.items() if lo <= 0.0]
    pick = min(eligible, key=lambda m: cost_by_model.get(m, math.inf))
    return {
        "houses": common,
        "mae_pct": mae,
        "best": best,
        "interval_vs_best_pct": within,
        "within_noise": eligible,
        "pick": pick,
    }


def _p90(values: Sequence[float]) -> float:
    """The 90th percentile by nearest rank (the largest of fewer than ten)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def ledger_rows(reads: Sequence[Path]) -> list[dict[str, Any]]:
    out = []
    for folder in reads:
        path = folder / "llm_calls.jsonl"
        if path.is_file():
            out += [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return out


def call_table(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per model and pass: calls (every attempt), tokens in, out and reasoning per call, cost
    per call and in all, latency per call (the provider's round trip)."""
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for r in rows:
        if r.get("kind") not in (None, "chat"):
            continue
        groups.setdefault((str(r["model"]), str(r.get("prompt_version"))), []).append(r)
    out = []
    for (model, prompt), rs in sorted(groups.items()):
        lat = [float(r["latency_ms"]) / 1000 for r in rs if r.get("latency_ms") is not None]
        out.append(
            {
                "model": model,
                "prompt": prompt,
                "calls": len(rs),
                "failed": sum(1 for r in rs if r.get("status") != "ok"),
                "effort": rs[0].get("reasoning_effort"),
                "temperature": rs[0].get("temperature"),
                "input_tokens": statistics.fmean(float(r["input_tokens"] or 0) for r in rs),
                "output_tokens": statistics.fmean(float(r["output_tokens"] or 0) for r in rs),
                "reasoning_tokens": statistics.fmean(
                    float(r.get("reasoning_output_tokens") or 0) for r in rs
                ),
                "cost_per_call_usd": statistics.fmean(float(r["cost_usd"] or 0) for r in rs),
                "cost_usd": sum(float(r["cost_usd"] or 0) for r in rs),
                "latency_s_median": statistics.median(lat) if lat else None,
                "latency_s_p90": _p90(lat) if lat else None,
            }
        )
    return out


def count_truths(labeller_rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per house, what the labeller read on the seen wall (and, where a side was transcribed,
    the drawing's openings)."""
    out: dict[str, dict[str, Any]] = {}
    for r in labeller_rows:
        lab = r.get("label_file")
        if not lab:
            continue
        mat = lab.get("material")
        present, absent = site_kinds(lab.get("site") or [])
        drawn = (r.get("facade_truth") or {}).get("openings")
        out[r["house"]] = {
            "storeys": lab.get("storeys"),
            "habs_storeys": r.get("habs_stories"),
            "walls": wall_classes(mat),
            "roofs": roof_classes(mat),
            "openings": lab.get("openings_front") or {},
            "drawing": None
            if drawn is None
            else {"windows": drawn.get("window", 0), "doors": drawn.get("door", 0)},
            "site_present": present,
            "site_absent": absent,
        }
    return out


OPENING_KINDS: Final = (
    ("windows", "window"),
    ("doors", "exterior_door"),
    ("garage_doors", "garage_door"),
)


def read_counts(label: Mapping[str, Any], both_views: bool = False) -> dict[str, int] | None:
    """A model's counts on the seen wall: view 0's, or (``both_views``) the larger of view 0's
    and view 1's per kind (the labeller counted with both views). None on a refusal."""
    views = [label] + ([label["view1"]] if both_views and label.get("view1") else [])
    got: dict[str, int] | None = None
    for v in views:
        o = v.get("openings_front")
        if not v.get("eave0") or o is None:
            continue
        got = got or {}
        for k, _ in OPENING_KINDS:
            if o.get(k) is not None:
                got[k] = max(got.get(k, 0), int(o[k]))
    return got


def count_rows(
    reads: Mapping[str, Mapping[int, Sequence[Mapping[str, Any]]]],
    truths: Mapping[str, Mapping[str, Any]],
    sam: Mapping[str, Mapping[int, Mapping[str, Any]]],
    *,
    against: str = "labeller",
) -> list[dict[str, Any]]:
    """Openings on the seen wall against the labeller's counts (``against="drawing"``: the
    transcribed sides): per reader and kind, the house-repeats compared, exact, within one,
    the mean absolute and signed error."""
    out = []

    def line(name: str, pairs: Sequence[tuple[str, dict[str, int]]]) -> None:
        for kind, _ in OPENING_KINDS:
            errs = []
            for house, got in pairs:
                t = truths[house]["openings"] if against == "labeller" else truths[house]["drawing"]
                if not t or t.get(kind) is None or kind not in got:
                    continue
                errs.append(got[kind] - int(t[kind]))
            if errs:
                out.append(
                    {
                        "reader": name,
                        "kind": kind,
                        "n": len(errs),
                        "exact": sum(e == 0 for e in errs),
                        "within_1": sum(abs(e) <= 1 for e in errs),
                        "mae": statistics.fmean(abs(e) for e in errs),
                        "mean": statistics.fmean(errs),
                        "errors": errs,
                    }
                )

    for name, by_rep in reads.items():
        for both in (False, True):
            pairs = []
            for rows in by_rep.values():
                for r in rows:
                    lab = r.get("label_file")
                    if r["house"] in truths and lab:
                        got = read_counts(lab, both)
                        if got is not None:
                            pairs.append((r["house"], got))
            line(f"{name}{' (both views)' if both else ''}", pairs)
    sam_pairs = []
    for house, views in sam.items():
        if house in truths and 0 in views:
            c = views[0]["counts"]
            sam_pairs.append((house, {k: c[lab]["wall"] for k, lab in OPENING_KINDS}))
    line("SAM 3 (view 0, product thresholds)", sam_pairs)
    return out


def class_rows(
    reads: Mapping[str, Mapping[int, Sequence[Mapping[str, Any]]]],
    truths: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Storeys, wall and roof material and site items against the labeller (and storeys
    against the drawings), per reader with the repeats pooled."""
    out = []
    for name, by_rep in reads.items():
        tallies: dict[str, list[int]] = {
            k: [0, 0] for k in ("storeys", "storeys_drawn", "wall", "roof")
        }
        site = {"labelled_present": 0, "found": 0, "said_absent": 0, "contradicted": 0, "extra": 0}
        unread = {"wall": 0, "roof": 0}  # the answers that were "not_readable" (counted wrong)
        refusals = {
            "refused_as_labeller": 0,
            "labeller_refused_reads": 0,
            "wrongly_refused": 0,
            "readable_reads": 0,
            "failed": 0,
        }
        for rows in by_rep.values():
            for r in rows:
                lab = r.get("label_file")
                if lab is None:
                    continue
                if lab.get("read_failed"):
                    refusals["failed"] += 1
                if r["house"] not in truths:
                    # the labeller refused the house on view 0 (h000: a privacy blur on the 2007
                    # panorama); its view 1 is another year's panorama the labeller did not judge
                    refusals["labeller_refused_reads"] += 1
                    refusals["refused_as_labeller"] += int(not lab.get("eave0"))
                    continue
                refusals["readable_reads"] += 1
                if not lab.get("eave0"):
                    refusals["wrongly_refused"] += 1
                    continue
                t = truths[r["house"]]
                for key, truth in (("storeys", t["storeys"]), ("storeys_drawn", t["habs_storeys"])):
                    if truth is not None and lab.get("storeys") is not None:
                        tallies[key][0] += int(int(lab["storeys"]) == int(truth))
                        tallies[key][1] += 1
                wall = lab.get("wall_material") or wall_classes(lab.get("material"))
                roof = lab.get("roof_material") or roof_classes(lab.get("material"))
                for key, truth, got in (("wall", t["walls"], wall), ("roof", t["roofs"], roof)):
                    if truth:
                        hit = got in truth if isinstance(got, str) else bool(set(got) & truth)
                        tallies[key][0] += int(hit)
                        tallies[key][1] += 1
                        unread[key] += int(got == "not_readable")
                present, _ = site_kinds(lab.get("site") or [])
                site["labelled_present"] += len(t["site_present"])
                site["found"] += len(present & t["site_present"])
                site["said_absent"] += len(t["site_absent"])
                site["contradicted"] += len(present & t["site_absent"])
                site["extra"] += len(present - t["site_present"] - t["site_absent"])
        out.append(
            {
                "reader": name,
                **{k: tuple(v) for k, v in tallies.items()},
                "site": site,
                "refusals": refusals,
                "not_readable": unread,
            }
        )
    return out


def pixel_rows(
    reads: Mapping[str, Mapping[int, Sequence[Mapping[str, Any]]]],
    labeller: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The model's eave and foot points against the labeller's lines on view 0: the median
    and 90th percentile vertical distance in view pixels, before and after the zoomed pass."""
    out = []
    for name, by_rep in reads.items():
        line: dict[str, Any] = {"reader": name}
        for key, lab_key in (("eave", "eave0"), ("foot", "base0")):
            for stage, suffix in (("pass 1", "_pass1"), ("pass 2", "")):
                offs: list[float] = []
                for rows in by_rep.values():
                    for r in rows:
                        lab = r.get("label_file") or {}
                        ref = (labeller.get(r["house"]) or {}).get(lab_key) or []
                        if lab.get("eave0") and ref:
                            offs += point_offsets(lab.get(f"{lab_key}{suffix}") or [], ref)
                line[f"{key} {stage}"] = (
                    None
                    if not offs
                    else {
                        "n": len(offs),
                        "median_px": statistics.median(offs),
                        "p90_px": _p90(offs),
                    }
                )
        out.append(line)
    return out


def load_sam(folder: Path | None) -> dict[str, dict[int, dict[str, Any]]]:
    out: dict[str, dict[int, dict[str, Any]]] = {}
    if folder is None or not (folder / "openings").is_dir():
        return out
    for path in sorted((folder / "openings").glob("*_view*.json")):
        d = json.loads(path.read_text())
        out.setdefault(d["house"], {})[int(d["view"])] = d
    return out


def street_sides(run: Path) -> dict[str, dict[str, Any]]:
    """Per house, the side of the lidar outline facing the street camera
    (:func:`basis.geo.photo_walls.street_side`, section 180's rule) and the compass side of
    the wall section 145 scored (the seen wall): the openings counted on view 0 are that
    side's when the two agree."""
    from basis.geo import photo_walls as pw
    from evals import street_measure as sm

    out = {}
    for case_path in sorted(run.glob("*/case.json")):
        case = json.loads(case_path.read_text())
        if case.get("outcome") != "prepared":
            continue
        ring_raw = (case.get("shell") or {}).get("roof_outline_m") or case.get("footprint_local_m")
        ring = [(float(p[0]), float(p[1])) for p in ring_raw]
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        s = pw.street_side(ring, tuple(case["camera_local_m"]))
        seen = sm.side_name(case["seen"]["facing_deg"])
        out[case["house"]] = {
            "street_side": s.side,
            "refused": s.code,
            "seen_wall_side": seen,
            "agree": s.side == seen,
        }
    return out


def md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    def cell(v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, float):
            return f"{v:.1f}"
        return str(v)

    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)


def view_costs(reads: Sequence[Path]) -> dict[str, dict[str, float]]:
    """Per model: the mean dollars, seconds and calls of one view's reading (both passes;
    a refusal is one call)."""
    per: dict[str, list[tuple[float, float, int]]] = {}
    for folder in reads:
        for path in (folder / "reads").glob("*/*_view*.json"):
            d = json.loads(path.read_text())
            calls = d.get("calls") or []
            per.setdefault(d["model"], []).append(
                (
                    sum(float(c["cost_usd"]) for c in calls),
                    sum(float(c["seconds"]) for c in calls),
                    len(calls),
                )
            )
    return {
        m: {
            "views": len(v),
            "usd_per_view": statistics.fmean(c for c, _, _ in v),
            "seconds_per_view": statistics.fmean(s for _, s, _ in v),
            "calls_per_view": statistics.fmean(n for _, _, n in v),
            "usd": sum(c for c, _, _ in v),
        }
        for m, v in sorted(per.items())
    }


def error_spread(
    rows: Sequence[Mapping[str, Any]], reader: str, kind: str
) -> dict[str, Any] | None:
    """For a count check: the share of house-repeats whose count is within 0, 1 and 2 of the
    truth, so a threshold's false alarms can be read off."""
    line = next((r for r in rows if r["reader"] == reader and r["kind"] == kind), None)
    if line is None:
        return None
    errs = line["errors"]
    return {
        "n": len(errs),
        **{f"within_{k}": sum(abs(e) <= k for e in errs) for k in (0, 1, 2)},
        "worst": max(errs, key=abs),
    }


def compare_stage(args: Any) -> int:
    """``street_measure compare``: every table of EVAL_REPORT 184 from the recorded files
    ($0: no call)."""
    from evals import record

    run, captures, out = Path(args.run), Path(args.captures), Path(args.out)
    reads = [Path(p) for p in args.reads]
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component="street_measure", version="v2"
    )
    try:
        rec.input("cases", run)
        rec.input("labeller", args.labels)
        for p in reads:
            rec.input(f"read_{p.name}", p / "llm_calls.jsonl")
        readers = find_readers(Path(args.labels), reads)
        display: dict[str, str] = {LABELLER: "labeller (section 145)"}
        by_model: dict[str, dict[int, list[dict[str, Any]]]] = {}
        by_model_p1: dict[str, dict[int, list[dict[str, Any]]]] = {}
        for reader in readers:
            rows = score_reader(run, captures, reader)
            by_model.setdefault(reader.model, {})[reader.repeat] = rows
            if reader.model != LABELLER:
                display[reader.model] = f"{reader.model} ({reader.effort})"
                by_model_p1.setdefault(reader.model, {})[reader.repeat] = score_reader(
                    run, captures, reader, pass1=True
                )
            for r in rows:
                rec.case(
                    f"score/{reader.name}/{r['house']}",
                    "passed",
                    detail={
                        "refused": r.get("refused"),
                        "checked": None if r.get("refused") else heights(r).get("checked"),
                    },
                )
        models = {m: v for m, v in by_model.items() if m != LABELLER}
        labeller_rows = by_model[LABELLER][0]
        labeller_points = {r["house"]: r.get("label_file") or {} for r in labeller_rows}
        costs = view_costs(reads)
        cost_by_model = {m: c["usd_per_view"] for m, c in costs.items()}
        truths = count_truths(labeller_rows)
        sam = load_sam(Path(args.openings) if args.openings else None)
        counts = count_rows(models, truths, sam)
        counts_drawn = count_rows(
            models, {h: t for h, t in truths.items() if t["drawing"]}, sam, against="drawing"
        )
        sides = street_sides(run)
        # Section 180's per-side unit: the counts belong to the outline side facing the
        # street only where that side is the wall the views were scored on.
        counts_side = count_rows(
            models, {h: t for h, t in truths.items() if (sides.get(h) or {}).get("agree")}, sam
        )
        result: dict[str, Any] = {
            "display": display,
            "calls": call_table(ledger_rows(reads)),
            "view_costs": costs,
            "heights": {t: method_rows(by_model, t) for t in HEIGHT_TRUTHS},
            "heights_pass1": {
                t: method_rows({f"{m} pass 1": v for m, v in by_model_p1.items()}, t)
                for t in HEIGHT_TRUTHS
            },
            "policy": {
                t: policy_rows(by_model, t, "checked") for t in ("lidar_wall_m", "habs_wall_m")
            },
            "noise": {
                m: {
                    meth: repeat_noise(v, "lidar_wall_m", meth)
                    for meth in ("checked", "roof / lidar", "depth / depth foot", "depth / lidar")
                }
                for m, v in models.items()
            },
            "pick": {
                meth: paired_pick(models, "lidar_wall_m", meth, cost_by_model)
                for meth in ("checked", "roof / lidar", "depth / lidar", "depth / depth foot")
            },
            "pixels": pixel_rows(models, labeller_points),
            "classes": class_rows(by_model, truths),
            "counts": counts,
            "counts_drawn": counts_drawn,
            "counts_street_side": counts_side,
            "sides": sides,
            "count_spread": {
                f"{m}{suffix} / {k}": error_spread(counts_side, f"{m}{suffix}", k)
                for m in [*models, "SAM 3 (view 0, product thresholds)"]
                for suffix in ("", " (both views)")
                for k in ("windows", "doors")
                if not (m.startswith("SAM") and suffix)
            },
            "truths": {
                h: {k: (sorted(v) if isinstance(v, set) else v) for k, v in t.items()}
                for h, t in truths.items()
            },
            "sam": {
                h: {
                    str(i): {
                        "counts": v["counts"],
                        "span_px": v["span_px"],
                        "cost_usd": v["cost_usd"],
                    }
                    for i, v in views.items()
                }
                for h, views in sam.items()
            },
            "per_house": {
                m: {
                    rep: {
                        r["house"]: {
                            "refused": r.get("refused"),
                            "lidar_wall_m": r.get("lidar_wall_m"),
                            "habs_wall_m": r.get("habs_wall_m"),
                            "habs_m": r.get("habs_m"),
                            "heights": heights(r) if not r.get("refused") else {},
                        }
                        for r in rows
                    }
                    for rep, rows in v.items()
                }
                for m, v in by_model.items()
            },
        }
        (out / "compare.json").write_text(json.dumps(result, indent=1, default=_jsonable))
        (out / "compare.md").write_text(render_compare(result))
        rec.finish(
            {
                "readers": len(readers),
                "cost_usd": 0.0,
                "spent_reading_usd": sum(c["usd"] for c in costs.values()),
            }
        )
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        rec.finish(None, status=record.STATUS_FAILED, exit_code=2, error=str(exc))
        raise
    return 0


def _jsonable(value: Any) -> Any:
    if isinstance(value, set):
        return sorted(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value).__name__)


def render_compare(res: Mapping[str, Any]) -> str:
    """The tables as Markdown, one per sub-step, each with what its columns mean."""
    disp = res["display"]
    names = list(disp)
    parts = ["# Street views read by four models against the labeller (EVAL_REPORT 184)\n"]
    parts.append("## Calls: tokens, cost, latency (every attempt from the ledger)\n")
    parts.append(
        md_table(
            [
                "Model",
                "Prompt",
                "Effort",
                "Calls",
                "Failed",
                "Tokens in",
                "Tokens out",
                "of which reasoning",
                "$ a call",
                "$ in all",
                "Latency median s",
                "p90 s",
            ],
            [
                [
                    c["model"],
                    c["prompt"],
                    c["effort"],
                    c["calls"],
                    c["failed"],
                    round(c["input_tokens"]),
                    round(c["output_tokens"]),
                    round(c["reasoning_tokens"]),
                    f"{c['cost_per_call_usd']:.4f}",
                    f"{c['cost_usd']:.3f}",
                    c["latency_s_median"],
                    c["latency_s_p90"],
                ]
                for c in res["calls"]
            ],
        )
    )
    parts.append("\n## One view's reading (both passes; a refusal is one call)\n")
    parts.append(
        md_table(
            ["Model", "Views read", "Calls a view", "$ a view", "Seconds a view", "$ in all"],
            [
                [
                    disp.get(m, m),
                    c["views"],
                    round(c["calls_per_view"], 2),
                    f"{c['usd_per_view']:.4f}",
                    c["seconds_per_view"],
                    f"{c['usd']:.3f}",
                ]
                for m, c in res["view_costs"].items()
            ],
        )
    )
    for truth, rows in res["heights"].items():
        parts.append(
            f"\n## Wall height by method against `{truth}`"
            " (mean absolute error %, house-repeats scored)\n"
        )
        parts.append(
            md_table(
                ["Method", *[disp[n] for n in names]],
                [
                    [
                        r["method"],
                        *[
                            ("" if r.get(n) is None else f"{r[n]['mae_pct']:.1f} ({r[n]['n']})")
                            for n in names
                        ],
                    ]
                    for r in rows
                ],
            )
        )
    for truth, rows in res["policy"].items():
        parts.append(
            f"\n## The `checked` policy as a product would run it, against `{truth}`"
            " (house-repeats with the truth; a refusal is not an error)\n"
        )
        parts.append(
            md_table(
                ["Reader", "With truth", "Measured", "MAE %", "Worst %", "Over 10 %", "Over 20 %"],
                [
                    [
                        disp[r["reader"]],
                        r["possible"],
                        r["measured"],
                        r["mae_pct"],
                        r["worst_pct"],
                        r["over_10"],
                        r["over_20"],
                    ]
                    for r in rows
                ],
            )
        )
    parts.append("\n## Pass 1 alone (before the zoomed crop), against `lidar_wall_m`\n")
    p1 = res["heights_pass1"]["lidar_wall_m"]
    p1_names = [k for k in (p1[0] if p1 else {}) if k != "method"]
    parts.append(
        md_table(
            ["Method", *p1_names],
            [
                [
                    r["method"],
                    *[
                        ("" if r.get(n) is None else f"{r[n]['mae_pct']:.1f} ({r[n]['n']})")
                        for n in p1_names
                    ],
                ]
                for r in p1
            ],
        )
    )
    parts.append("\n## Repeat-to-repeat noise (against `lidar_wall_m`)\n")
    rows = []
    for m, by in res["noise"].items():
        for meth, n in by.items():
            rows.append(
                [
                    disp[m],
                    meth,
                    " / ".join(
                        "" if v is None else f"{v:.1f}" for v in n["mae_by_repeat"].values()
                    ),
                    n["house_spread_median_pct"],
                    n["house_spread_max_pct"],
                ]
            )
    parts.append(
        md_table(
            [
                "Model",
                "Method",
                "MAE % repeat 1 / 2 / 3",
                "Spread across repeats, median house %",
                "largest %",
            ],
            rows,
        )
    )
    parts.append(
        "\n## The pick (cheapest within the noise of the best;"
        " paired 95 % interval of the error less the best's)\n"
    )
    rows = []
    for meth, p in res["pick"].items():
        if p.get("pick") is None:
            rows.append([meth, "", "", "", p.get("why")])
            continue
        rows.append(
            [
                meth,
                len(p["houses"]),
                disp[p["best"]],
                disp[p["pick"]],
                "; ".join(
                    f"{disp[m]} {p['mae_pct'][m]:.1f} % [{lo:+.1f}, {hi:+.1f}]"
                    for m, (lo, hi) in p["interval_vs_best_pct"].items()
                ),
            ]
        )
    parts.append(
        md_table(["Method", "Houses", "Best", "Pick", "Each model: MAE [interval vs best]"], rows)
    )
    parts.append("\n## Points against the labeller's lines (view 0, vertical pixels)\n")
    keys = ["eave pass 1", "eave pass 2", "foot pass 1", "foot pass 2"]
    parts.append(
        md_table(
            ["Model", *[f"{k} median (p90, n)" for k in keys]],
            [
                [
                    disp[r["reader"]],
                    *[
                        (
                            ""
                            if r[k] is None
                            else f"{r[k]['median_px']:.1f} ({r[k]['p90_px']:.0f}, {r[k]['n']})"
                        )
                        for k in keys
                    ],
                ]
                for r in res["pixels"]
            ],
        )
    )
    parts.append(
        "\n## Refusals, storeys, materials, site items (against the labeller; repeats pooled)\n"
    )
    parts.append(
        md_table(
            [
                "Reader",
                "Refused where the labeller refused (h000)",
                "Readable views refused",
                "Failed",
                "Storeys",
                "Storeys vs drawings",
                "Wall material",
                "Roof material",
                "Site: labeller's found",
                "Site: said absent but listed",
                "Site: not in the labels",
            ],
            [
                [
                    disp[c["reader"]],
                    "{} of {}".format(
                        c["refusals"]["refused_as_labeller"],
                        c["refusals"]["labeller_refused_reads"],
                    ),
                    f"{c['refusals']['wrongly_refused']} of {c['refusals']['readable_reads']}",
                    c["refusals"]["failed"],
                    "{} of {}".format(*c["storeys"]),
                    "{} of {}".format(*c["storeys_drawn"]),
                    "{} of {} ({} not readable)".format(*c["wall"], c["not_readable"]["wall"]),
                    "{} of {} ({} not readable)".format(*c["roof"], c["not_readable"]["roof"]),
                    f"{c['site']['found']} of {c['site']['labelled_present']}",
                    f"{c['site']['contradicted']} of {c['site']['said_absent']}",
                    c["site"]["extra"],
                ]
                for c in res["classes"]
            ],
        )
    )
    for key, title in (
        ("counts", "the labeller's counts"),
        (
            "counts_street_side",
            "the labeller's counts, houses whose street side is the scored wall",
        ),
        ("counts_drawn", "the measured drawings (transcribed sides)"),
    ):
        parts.append(f"\n## Openings on the seen wall against {title}\n")
        parts.append(
            md_table(
                [
                    "Reader",
                    "Kind",
                    "House-repeats",
                    "Exact",
                    "Within 1",
                    "Mean absolute",
                    "Mean signed",
                ],
                [
                    [
                        disp.get(c["reader"].split(" (")[0], c["reader"])
                        + (" (both views)" if "both views" in c["reader"] else ""),
                        c["kind"],
                        c["n"],
                        c["exact"],
                        c["within_1"],
                        c["mae"],
                        f"{c['mean']:+.2f}",
                    ]
                    for c in res[key]
                ],
            )
        )
    parts.append("\n## The street side (section 180) and the wall scored\n")
    parts.append(
        md_table(
            ["House", "Side facing the street", "Seen wall's side", "Agree"],
            [
                [h, s["street_side"] or s["refused"], s["seen_wall_side"], s["agree"]]
                for h, s in res["sides"].items()
            ],
        )
    )
    parts.append(
        "\n## Count error spread on the street side (for a check against an engineer's count)\n"
    )
    parts.append(
        md_table(
            ["Reader / kind", "n", "Exact", "Within 1", "Within 2", "Worst"],
            [
                [k, v["n"], v["within_0"], v["within_1"], v["within_2"], v["worst"]]
                for k, v in res["count_spread"].items()
                if v
            ],
        )
    )
    return "\n".join(parts) + "\n"


# ------------------------------------------------------------------ the founder pictures

MODEL_COLOURS: Final = {
    "gpt-6.1-sol": (230, 60, 60),
    "claude-opus-5-5": (40, 190, 70),
    "claude-sonnet-5-5": (50, 120, 255),
    "gpt-6-luna": (240, 180, 0),
}
OPENING_COLOURS: Final = {
    "window": (0, 200, 255),
    "exterior_door": (255, 130, 0),
    "garage_door": (255, 0, 200),
}


def rle_mask(rle: Mapping[str, Any]) -> Any:
    """A SAM 3 mask (run lengths over the row-major flattening, zeros first) as a bool array."""
    import numpy as np

    counts = list(rle["counts"])
    values = np.arange(len(counts)) % 2 == 1
    return np.repeat(values, counts).reshape(int(rle["height"]), int(rle["width"]))


def _caption(img: Image.Image, lines: Sequence[str]) -> Image.Image:
    font = _font(26)
    pad, line_h = 14, 34
    out = Image.new("RGB", (img.width, img.height + pad * 2 + line_h * len(lines)), (255, 255, 255))
    out.paste(img, (0, 0))
    d = ImageDraw.Draw(out)
    for k, text in enumerate(lines):
        d.text((pad, img.height + pad + k * line_h), text, fill=(20, 20, 20), font=font)
    return out


def _points(
    d: ImageDraw.ImageDraw,
    pts: Sequence[Sequence[float]],
    colour: tuple[int, int, int],
    *,
    square: bool = False,
    r: int = 9,
) -> None:
    for x, y in pts:
        box = (x - r, y - r, x + r, y + r)
        if square:
            d.rectangle(box, outline=colour, width=4)
        else:
            d.ellipse(box, outline=(255, 255, 255), fill=colour, width=2)
    if len(pts) > 1:
        line: list[tuple[float, float]] = sorted((float(p[0]), float(p[1])) for p in pts)
        d.line(line, fill=colour, width=3)


def founder_pictures(
    view_png: Path,
    house: str,
    labeller: Mapping[str, Any],
    models: Mapping[str, Mapping[str, Any]],
    measured: Mapping[str, Mapping[str, float | None]],
    truth: tuple[str, float],
    sam: Mapping[str, Any] | None,
    out: Path,
) -> list[Path]:
    """The step-by-step pictures of one view: (1) the view and the labeller's points, (2) each
    model's eave and foot points with its height against the truth, (3) SAM 3's opening
    masks. ``measured[name]`` maps a method to the height it gave."""
    out.mkdir(parents=True, exist_ok=True)
    base = Image.open(view_png).convert("RGB")
    truth_name, truth_m = truth
    written = []

    img = base.copy()
    d = ImageDraw.Draw(img)
    _points(d, labeller.get("eave0") or [], (255, 255, 255), square=True)
    _points(d, labeller.get("base0") or [], (255, 255, 255), square=True)
    lines = [
        f"1. {house}, view 0 as every model received it"
        " (1200 x 900 with a grid; drawn here at 1600 x 1200).",
        "White squares: the labeller's eave (top) and wall-foot (bottom) points, section 145.",
        f"Truth: {truth_name} {truth_m:.2f} m.",
    ]
    path = out / "1_the_view_and_the_labeller.jpg"
    _caption(img, lines).save(path, quality=88)
    written.append(path)

    img = base.copy()
    d = ImageDraw.Draw(img)
    _points(d, labeller.get("eave0") or [], (255, 255, 255), square=True)
    lines = [
        "2. Each model's eave and foot points after the zoomed pass"
        " (white squares: the labeller's eave)."
    ]
    for model, lab in models.items():
        colour = MODEL_COLOURS.get(model, (200, 200, 200))
        _points(d, lab.get("eave0") or [], colour)
        _points(d, lab.get("base0") or [], colour)
        got = measured.get(model) or {}
        parts = []
        for method, value in got.items():
            if value is None:
                parts.append(f"{method}: no height")
            else:
                parts.append(f"{method} {value:.2f} m ({100 * (value - truth_m) / truth_m:+.0f} %)")
        name = {
            (230, 60, 60): "red",
            (40, 190, 70): "green",
            (50, 120, 255): "blue",
            (240, 180, 0): "yellow",
        }.get(colour, "grey")
        lines.append(
            f"   {name}: {model}: " + ("; ".join(parts) if lab.get("eave0") else "refused")
        )
    path = out / "2_each_models_points_and_height.jpg"
    _caption(img, lines).save(path, quality=88)
    written.append(path)

    if sam is not None:
        import numpy as np

        arr = np.asarray(base, dtype=np.float32).copy()
        for inst in sam.get("instances") or []:
            if inst.get("mask") is None:
                continue
            from basis.vision.localize import count_threshold
            from basis.vision.schemas import ComponentLabel

            if inst["score"] < count_threshold(ComponentLabel(inst["label"])):
                continue
            mask = rle_mask(inst["mask"])
            mask_img = Image.fromarray(mask.astype(np.uint8) * 255).resize(
                base.size, Image.Resampling.NEAREST
            )
            m = np.asarray(mask_img) > 0
            arr[m] = 0.45 * arr[m] + 0.55 * np.array(
                OPENING_COLOURS.get(inst["label"], (255, 255, 255))
            )
        img = Image.fromarray(arr.astype(np.uint8))
        d = ImageDraw.Draw(img)
        span = sam.get("span_px")
        if span:
            for x in span:
                d.line((x, 0, x, img.height), fill=(255, 0, 255), width=4)
        c = sam["counts"]
        lines = [
            "3. SAM 3's masks at the product's counting thresholds:"
            " blue windows, orange front doors, pink garage doors.",
            "Magenta lines: where the seen wall (the lidar outline's street edge) stands;"
            " only masks between them count.",
            "On the wall: {} windows, {} doors, {} garage doors (whole view: {}, {}, {}).".format(
                *(c[k]["wall"] for k in OPENING_LABELS), *(c[k]["view"] for k in OPENING_LABELS)
            ),
            "The labeller: {} windows, {} doors, {} garage doors.".format(
                *(
                    (labeller.get("openings_front") or {}).get(k, "?")
                    for k in ("windows", "doors", "garage_doors")
                )
            ),
        ]
        path = out / "3_sam3_openings.jpg"
        _caption(img, lines).save(path, quality=88)
        written.append(path)
    return written


def founder_stage(args: Any) -> int:
    """``street_measure founder``: the pictures of one view from a compare run ($0)."""
    run, cmp_dir = Path(args.run), Path(args.compare)
    res = json.loads((cmp_dir / "compare.json").read_text())
    house, rep = args.house, int(args.repeat)
    case = json.loads((run / house / "case.json").read_text())
    labeller = json.loads((Path(args.labels) / f"{house}.json").read_text())
    truth_key = next(
        k
        for k in ("habs_wall_m", "lidar_wall_m")
        if res["per_house"]["labeller"]["0"][house].get(k)
    )
    truth = (truth_key, float(res["per_house"]["labeller"]["0"][house][truth_key]))
    methods = [m.strip() for m in args.methods.split(",")]
    models: dict[str, dict[str, Any]] = {}
    measured: dict[str, dict[str, float | None]] = {}
    for folder in (Path(p) for p in args.reads):
        for d in sorted(folder.glob(f"labels_*_r{rep}")):
            model = d.name.removeprefix("labels_").rpartition("_r")[0]
            if (d / f"{house}.json").is_file():
                models[model] = json.loads((d / f"{house}.json").read_text())
                hts = res["per_house"][model][str(rep)][house]["heights"]
                measured[model] = {m: hts.get(m) for m in methods}
    sam = None
    if args.openings:
        p = Path(args.openings) / "openings" / f"{house}_view0.json"
        sam = json.loads(p.read_text()) if p.is_file() else None
    png = run / house / case["views"][0]["file"]
    for path in founder_pictures(
        png, house, labeller, models, measured, truth, sam, Path(args.out)
    ):
        print(path)
    return 0
