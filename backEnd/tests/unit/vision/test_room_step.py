"""The pipeline's room step (:mod:`basis.vision.room_step`, EVAL_REPORT section 16.5).

Offline: scripted providers keyed by model and prompt family. The database side is in
``tests/unit/activities/test_reconcile_rooms.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fixtures import fixture_path
from llm_fakes import ModelKeyedProvider

from basis.activities.process_assets import asset_components
from basis.db.models import Component as ComponentRow
from basis.llm import Budget, ScriptedTurn, Usage
from basis.llm.call import CallContext
from basis.llm.errors import ProviderBadResponse, ProviderConfigError, ProviderRequestRejected
from basis.llm.prompts import PromptError
from basis.llm.recorder import MemoryRecorder
from basis.vision import room_step
from basis.vision.prep import prepare_image
from basis.vision.reconcile import ModelInventoryObject, ModelRoomInventory, RoomPhoto
from basis.vision.rooms import ROOM_INVENTORY_SOURCE, ROOM_MANUAL_SOURCE
from basis.vision.schemas import (
    Attachment,
    Component,
    ComponentLabel,
    Material,
    PhotoAnalysis,
    RoomType,
)
from basis.vision.surface_material import ModelSurfaceMaterial, SurfaceMaterial

MODEL = "claude-sonnet-5-5"
USAGE = Usage(input_tokens=1000, output_tokens=200)
IMAGE = prepare_image(fixture_path("photos", "01_kitchen.jpg").read_bytes())


def comp(label: str, count: int = 1, material: str = "unknown") -> Component:
    return Component.model_validate(
        {
            "label": label,
            "count": count,
            "material": material,
            "attachment": "permanent",
            "confidence": 0.8,
        }
    )


def photo(name: str, *components: Component) -> RoomPhoto:
    return RoomPhoto(
        file=name,
        image=IMAGE,
        analysis=PhotoAnalysis(
            room_type=RoomType.KITCHEN, room_confidence=0.9, components=list(components)
        ),
    )


def config(**changes: Any) -> room_step.RoomStepConfig:
    values: dict[str, Any] = {
        "prompt_version": "v3",
        "model": MODEL,
        "reasoning_effort": "low",
        "single_photo": "per_photo",
        "materials": "sensitive",
    }
    values.update(changes)
    return room_step.load_config(**values)


def call() -> CallContext:
    return CallContext(
        study_id=uuid.uuid4(),
        run_id=None,
        activity="reconcile_rooms",
        budget=Budget(remaining_usd=5.0),
        recorder=MemoryRecorder(),
    )


def inventory(*objects: tuple[str, int, list[int], str]) -> ScriptedTurn:
    return ScriptedTurn(
        parsed=ModelRoomInventory(
            objects=[
                ModelInventoryObject(
                    label=ComponentLabel(label),
                    count=count,
                    image_indices=indices,
                    material=Material(material),
                    attachment=Attachment.PERMANENT,
                    confidence=0.8,
                    note=None,
                )
                for label, count, indices, material in objects
            ]
        ),
        usage=USAGE,
    )


def look(material: SurfaceMaterial, confidence: float = 0.9) -> ScriptedTurn:
    return ScriptedTurn(
        parsed=ModelSurfaceMaterial(material=material, confidence=confidence, evidence="x"),
        usage=USAGE,
    )


def bad() -> ScriptedTurn:
    return ScriptedTurn(
        raise_error=ProviderBadResponse("no", provider="x", usage=USAGE, model=MODEL)
    )


def test_load_config_pins_the_released_prompts() -> None:
    loaded = config()
    assert loaded.room_prompt.version_id == "room_inventory/v3"
    assert loaded.materials_prompt is not None
    assert loaded.materials_prompt.version_id == "surface_material/v3"
    assert config(materials="none").materials_prompt is None
    with pytest.raises(PromptError):
        config(prompt_version="v99")


async def test_a_one_photo_room_is_its_photo_analysis_without_a_call() -> None:
    chat = ModelKeyedProvider(turns={})
    single = photo("a", comp("kitchen_cabinet", 6), comp("kitchen_cabinet", 2), comp("window", 1))
    out = await room_step.inventory_room(
        "r", [single], config(materials="none"), call=call(), provider=chat
    )
    assert out.step == "per_photo" and not chat.requests and not out.needs_review
    # Merged by label within the photo, as the heuristic merge does.
    assert out.result.inventory.counts() == {"kitchen_cabinet": 8, "window": 1}


async def test_a_one_photo_room_is_reconciled_when_asked() -> None:
    chat = ModelKeyedProvider(
        turns={(MODEL, "room_inventory"): [inventory(("kitchen_cabinet", 5, [1], "wood"))]}
    )
    out = await room_step.inventory_room(
        "r",
        [photo("a", comp("kitchen_cabinet", 6))],
        config(single_photo="reconcile", materials="none"),
        call=call(),
        provider=chat,
    )
    assert out.step == "model" and out.result.inventory.counts() == {"kitchen_cabinet": 5}


async def test_a_multi_photo_room_gets_one_call_with_the_configured_model_and_effort() -> None:
    chat = ModelKeyedProvider(
        turns={(MODEL, "room_inventory"): [inventory(("kitchen_cabinet", 8, [1, 2], "wood"))]}
    )
    photos = [photo("a", comp("kitchen_cabinet", 6)), photo("b", comp("kitchen_cabinet", 8))]
    out = await room_step.inventory_room(
        "r", photos, config(materials="none"), call=call(), provider=chat
    )
    [request] = chat.requests
    assert request.prompt_version == "room_inventory/v3"
    assert (request.model, request.reasoning_effort) == (MODEL, "low")
    assert out.step == "model" and out.result.inventory.counts() == {"kitchen_cabinet": 8}
    assert out.result.files_for(out.result.inventory.objects[0]) == ["a", "b"]


async def test_an_unusable_answer_falls_back_to_the_heuristic_and_flags() -> None:
    chat = ModelKeyedProvider(turns={(MODEL, "room_inventory"): [bad(), bad()]})
    photos = [photo("a", comp("kitchen_cabinet", 6)), photo("b", comp("kitchen_cabinet", 8))]
    out = await room_step.inventory_room(
        "r", photos, config(materials="none"), call=call(), provider=chat
    )
    assert out.step == "heuristic" and out.needs_review
    assert out.result.inventory.counts() == {"kitchen_cabinet": 8}


async def test_the_sensitive_second_look_runs_on_every_wall_and_tile_surface() -> None:
    chat = ModelKeyedProvider(
        turns={
            (MODEL, "room_inventory"): [
                inventory(
                    ("wainscoting", 1, [1], "wood"),
                    ("tile", 1, [2], "ceramic"),
                    ("kitchen_cabinet", 4, [1], "wood"),
                )
            ],
            (MODEL, "surface_material"): [
                look(SurfaceMaterial.WALLPAPER),
                look(SurfaceMaterial.PORCELAIN),
            ],
        }
    )
    photos = [
        photo("a", comp("wainscoting", 1, "wood"), comp("kitchen_cabinet", 4)),
        photo("b", comp("tile", 1, "ceramic")),
    ]
    out = await room_step.inventory_room("r", photos, config(), call=call(), provider=chat)
    materials = {o.label.value: o.material for o in out.result.inventory.objects}
    # Agreed-on materials are still checked ("sensitive"); wallpaper is its own material now.
    assert materials == {
        "wainscoting": Material.WALLPAPER,
        "tile": Material.PORCELAIN,
        "kitchen_cabinet": Material.WOOD,
    }
    looked = [r for r in chat.requests if r.prompt_version.startswith("surface_material")]
    assert [r.prompt_version for r in looked] == ["surface_material/v3"] * 2
    assert {r.model for r in looked} == {MODEL}
    assert [x.label for x in out.looks] == ["wainscoting", "tile"]
    assert all(x.applied for x in out.looks)


async def test_the_second_look_reaches_a_one_photo_room_too() -> None:
    chat = ModelKeyedProvider(
        turns={(MODEL, "surface_material"): [look(SurfaceMaterial.PAINTED_MASONRY)]}
    )
    out = await room_step.inventory_room(
        "r", [photo("a", comp("wall_finish", 1, "concrete"))], config(), call=call(), provider=chat
    )
    assert out.step == "per_photo"
    assert out.result.inventory.objects[0].material is Material.PAINTED_MASONRY


async def test_a_refused_second_look_keeps_the_material_without_a_retry() -> None:
    refused = ScriptedTurn(
        raise_error=ProviderRequestRejected("Could not process image", provider="x", status=400)
    )
    chat = ModelKeyedProvider(turns={(MODEL, "surface_material"): [refused]})
    out = await room_step.inventory_room(
        "r", [photo("a", comp("wall_finish", 1, "concrete"))], config(), call=call(), provider=chat
    )
    [looked] = out.looks
    assert looked.answer is None and not looked.applied and looked.attempts == 1
    assert "Could not process image" in looked.errors[0]
    assert out.result.inventory.objects[0].material is Material.CONCRETE
    assert len(chat.requests) == 1


async def test_a_configuration_error_in_the_second_look_propagates() -> None:
    config_error = ScriptedTurn(
        raise_error=ProviderConfigError("model: x", provider="anthropic", status=404)
    )
    chat = ModelKeyedProvider(turns={(MODEL, "surface_material"): [config_error]})
    with pytest.raises(ProviderConfigError):
        await room_step.inventory_room(
            "r",
            [photo("a", comp("wall_finish", 1, "concrete"))],
            config(),
            call=call(),
            provider=chat,
        )


async def test_the_disagree_trigger_skips_surfaces_every_photo_agrees_on() -> None:
    chat = ModelKeyedProvider(turns={})
    out = await room_step.inventory_room(
        "r",
        [photo("a", comp("tile", 1, "ceramic"))],
        config(materials="disagree"),
        call=call(),
        provider=chat,
    )
    assert not chat.requests and out.looks == []


def test_analysis_from_rows_rebuilds_counts_and_keeps_corrections() -> None:
    rows = [
        {
            "label": "kitchen_cabinet",
            "material": "wood",
            "attachment": "permanent",
            "confidence": 0.9,
            "raw": {"count": 6},
        },
        # A reviewer's free-text material and an unknown label are not fatal.
        {
            "label": "Pantry Shelving",
            "material": "reclaimed oak",
            "attachment": None,
            "confidence": None,
            "raw": {},
        },
        {
            "label": "window",
            "material": None,
            "attachment": "removable",
            "confidence": 1.0,
            "raw": {"count": True, "note": "x" * 999},
        },
    ]
    analysis = room_step.analysis_from_rows("kitchen", rows, 0.7)
    assert analysis.room_type is RoomType.KITCHEN and analysis.room_confidence == 0.7
    cabinet, unknown, window = analysis.components
    assert (cabinet.count, cabinet.material) == (6, Material.WOOD)
    assert (unknown.label, unknown.note) == (ComponentLabel.OTHER, "Pantry Shelving")
    assert (unknown.material, unknown.attachment, unknown.count) == (
        Material.OTHER,
        Attachment.UNKNOWN,
        1,
    )
    assert (window.count, window.material, window.attachment) == (
        1,
        Material.UNKNOWN,
        Attachment.REMOVABLE,
    )
    assert window.note is not None and len(window.note) <= 200


def test_a_corrected_room_type_outside_the_vocabulary_is_other() -> None:
    assert room_step.analysis_from_rows("Main Kitchen", []).room_type is RoomType.OTHER


# --------------------------------------------------------------------------- process_assets


def row(room: uuid.UUID | None, doc: uuid.UUID | None, label: str, inventory: bool = False) -> Any:
    raw = {"source": ROOM_INVENTORY_SOURCE if inventory else "vision", "count": 1}
    return ComponentRow(
        id=uuid.uuid4(), room_id=room, document_id=doc, label=label, raw=raw, revision=1
    )


def test_assets_come_from_the_inventory_of_a_reconciled_room_only() -> None:
    kitchen, bath = uuid.uuid4(), uuid.uuid4()
    photo_a, photo_b, photo_c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    per_photo = [
        row(kitchen, photo_a, "kitchen_cabinet"),
        row(kitchen, photo_b, "kitchen_cabinet"),
        row(bath, photo_c, "toilet"),
        row(None, photo_c, "other"),
    ]
    inventory_rows = [row(kitchen, None, "kitchen_cabinet", inventory=True)]
    orphan = [row(None, None, "window", inventory=True)]
    chosen = asset_components([*per_photo, *inventory_rows, *orphan])
    assert chosen == [per_photo[2], per_photo[3], inventory_rows[0]]


def test_without_any_inventory_every_per_photo_row_is_an_asset() -> None:
    """Regression: ROOM_RECONCILE off (or the step failed) builds assets as before."""
    room = uuid.uuid4()
    rows = [row(room, uuid.uuid4(), "kitchen_cabinet"), row(room, uuid.uuid4(), "countertop")]
    assert asset_components(rows) == rows


def test_a_component_an_engineer_added_to_a_room_is_always_an_asset() -> None:
    """A ``room_component`` correction's row counts in a reconciled room (beside its
    inventory) and in a per-photo room (beside its per-photo rows)."""
    reconciled, plain = uuid.uuid4(), uuid.uuid4()
    inventory = row(reconciled, None, "window", inventory=True)
    per_photo = row(reconciled, uuid.uuid4(), "window")
    plain_photo = row(plain, uuid.uuid4(), "toilet")

    def added(room: uuid.UUID) -> Any:
        manual = row(room, None, "electrical_outlet")
        manual.raw = {"source": ROOM_MANUAL_SOURCE, "count": 3}
        return manual

    in_reconciled, in_plain = added(reconciled), added(plain)
    chosen = asset_components([inventory, per_photo, in_reconciled, plain_photo, in_plain])
    assert chosen == [inventory, in_reconciled, plain_photo, in_plain]


# --------------------------------------------------------------------------- second-look model


async def test_the_second_look_runs_on_its_own_model_when_set() -> None:
    """EVAL_REPORT 28.2's split: the reconciliation call on a cheaper model, the material
    second look kept on Sonnet at its own effort."""
    reconciler = "gpt-6-luna"
    chat = ModelKeyedProvider(
        turns={
            (reconciler, "room_inventory"): [inventory(("wainscoting", 1, [1, 2], "wood"))],
            (MODEL, "surface_material"): [look(SurfaceMaterial.WALLPAPER)],
        }
    )
    photos = [
        photo("a", comp("wainscoting", 1, "wood")),
        photo("b", comp("wainscoting", 1, "wood")),
    ]
    split = config(
        model=reconciler,
        reasoning_effort="minimal",
        materials_model=MODEL,
        materials_reasoning_effort="medium",
    )
    assert (split.look_model, split.look_reasoning_effort) == (MODEL, "medium")
    out = await room_step.inventory_room("r", photos, split, call=call(), provider=chat)
    [reconciled, looked] = chat.requests
    assert (reconciled.model, reconciled.reasoning_effort) == (reconciler, "minimal")
    assert (looked.model, looked.reasoning_effort) == (MODEL, "medium")
    assert looked.prompt_version == "surface_material/v3"
    assert out.result.inventory.objects[0].material is Material.WALLPAPER
    assert [x.model for x in out.looks] == [MODEL]


def test_without_a_second_look_model_the_look_follows_the_reconciler() -> None:
    plain = config(model="gpt-6-luna", reasoning_effort="minimal")
    assert (plain.look_model, plain.look_reasoning_effort) == ("gpt-6-luna", "minimal")


# --------------------------------------------------------------------------- outside model

SOL = "gpt-6.1-sol"


def outside_photos(count: int) -> list[RoomPhoto]:
    return [photo(f"{n:02d}_view", comp("window", 3)) for n in range(1, count + 1)]


async def test_an_outside_room_is_read_in_one_call_by_the_outside_model() -> None:
    """EVAL_REPORT 121: thirteen outside photographs seen together by ROOM_OUTSIDE_MODEL,
    not split into two slices whose larger count is kept."""
    chat = ModelKeyedProvider(
        turns={(SOL, "room_inventory"): [inventory(("window", 28, [1, 7, 13], "unknown"))]}
    )
    set_ = config(materials="none", outside_model=SOL, outside_reasoning_effort="medium")
    for room_type in ("exterior", "parking"):
        chat.turns[(SOL, "room_inventory")] = [inventory(("window", 28, [1, 7, 13], "unknown"))]
        chat.requests.clear()
        out = await room_step.inventory_room(
            "x", outside_photos(13), set_, call=call(), provider=chat, room_type=room_type
        )
        [request] = chat.requests
        assert (request.model, request.reasoning_effort) == (SOL, "medium")
        assert request.prompt_version == "room_inventory/v3"
        assert sum(len(m.images) for m in request.messages) == 13
        assert out.step == "model" and out.result.inventory.counts() == {"window": 28}
        assert [c.images for c in out.result.calls] == [13]


async def test_without_the_setting_an_outside_room_is_split_and_the_larger_slice_kept() -> None:
    """The regression: the room step as it was."""
    chat = ModelKeyedProvider(
        turns={
            (MODEL, "room_inventory"): [
                inventory(("window", 9, [1], "unknown")),
                inventory(("window", 17, [1], "unknown")),
            ]
        }
    )
    out = await room_step.inventory_room(
        "x",
        outside_photos(13),
        config(materials="none"),
        call=call(),
        provider=chat,
        room_type="exterior",
    )
    assert [(r.model, sum(len(m.images) for m in r.messages)) for r in chat.requests] == [
        (MODEL, 7),
        (MODEL, 6),
    ]
    assert out.result.inventory.counts() == {"window": 17}
    # The count is the larger slice's and the room now says so (the count is unchanged).
    assert (out.needs_review, out.result.review_reason) == (True, "outside_slices:2")


async def test_the_outside_model_leaves_every_other_room_to_the_room_model() -> None:
    set_ = config(materials="none", outside_model=SOL, outside_reasoning_effort="high")
    for room_type in ("kitchen", "mechanical", None):
        chat = ModelKeyedProvider(
            turns={
                (MODEL, "room_inventory"): [
                    inventory(("window", 4, [1], "unknown")),
                    inventory(("window", 5, [1], "unknown")),
                ]
            }
        )
        out = await room_step.inventory_room(
            "r", outside_photos(13), set_, call=call(), provider=chat, room_type=room_type
        )
        assert [(r.model, r.reasoning_effort) for r in chat.requests] == [(MODEL, "low")] * 2
        assert out.result.inventory.counts() == {"window": 5}


async def test_a_one_photo_outside_room_stays_its_photo_and_two_photos_take_the_outside_model() -> (
    None
):
    set_ = config(materials="none", outside_model=SOL, outside_reasoning_effort="low")
    silent = ModelKeyedProvider(turns={})
    one = await room_step.inventory_room(
        "x", outside_photos(1), set_, call=call(), provider=silent, room_type="exterior"
    )
    assert one.step == "per_photo" and silent.requests == []
    chat = ModelKeyedProvider(
        turns={(SOL, "room_inventory"): [inventory(("window", 4, [1, 2], "unknown"))]}
    )
    two = await room_step.inventory_room(
        "x", outside_photos(2), set_, call=call(), provider=chat, room_type="exterior"
    )
    assert [r.model for r in chat.requests] == [SOL] and two.result.inventory.counts() == {
        "window": 4
    }


async def test_an_outside_room_over_twenty_photos_is_split_in_slices_of_twenty() -> None:
    chat = ModelKeyedProvider(
        turns={
            (SOL, "room_inventory"): [
                inventory(("window", 30, [1], "unknown")),
                inventory(("window", 12, [1], "unknown")),
            ]
        }
    )
    set_ = config(materials="none", outside_model=SOL, outside_reasoning_effort="low")
    out = await room_step.inventory_room(
        "x", outside_photos(23), set_, call=call(), provider=chat, room_type="exterior"
    )
    assert [sum(len(m.images) for m in r.messages) for r in chat.requests] == [12, 11]
    assert out.result.inventory.counts() == {"window": 30}
    assert (out.needs_review, out.result.review_reason) == (True, "outside_slices:2")


async def test_the_second_look_of_an_outside_room_stays_on_its_own_model() -> None:
    chat = ModelKeyedProvider(
        turns={
            (SOL, "room_inventory"): [inventory(("wall_finish", 1, [1, 2], "ceramic"))],
            ("claude-sonnet-5-5", "surface_material"): [look(SurfaceMaterial.CERAMIC)],
        }
    )
    set_ = config(
        materials="sensitive",
        materials_model="claude-sonnet-5-5",
        materials_reasoning_effort="low",
        outside_model=SOL,
        outside_reasoning_effort="low",
    )
    photos = [
        photo("a", comp("wall_finish", 1, "ceramic")),
        photo("b", comp("wall_finish", 1, "ceramic")),
    ]
    await room_step.inventory_room(
        "x", photos, set_, call=call(), provider=chat, room_type="exterior"
    )
    assert [r.model for r in chat.requests] == [SOL, "claude-sonnet-5-5"]


def test_the_outside_rooms_are_the_two_types_section_120_calls_outside() -> None:
    from basis.domain import counted_items

    assert room_step.OUTSIDE_ROOM_TYPES == counted_items.OUTSIDE_ROOMS == {"exterior", "parking"}
    assert room_step.OUTSIDE_ROOM_TYPES <= room_step.RECONCILE_ROOM_TYPES
    off = config()
    assert off.outside_model is None and not off.reads_outside("exterior")
    # An effort with no model is not kept: the setting is the model.
    assert config(outside_reasoning_effort="high").outside_reasoning_effort is None


# --------------------------------------------------------------------------- read in slices


@pytest.mark.parametrize(
    ("count", "slices"),
    [(20, [20]), (21, [11, 10]), (40, [20, 20]), (41, [14, 14, 13])],
)
async def test_an_outside_room_past_the_one_call_limit_is_read_in_slices_and_says_so(
    count: int, slices: list[int]
) -> None:
    """EVAL_REPORT 121: twenty photographs are one call; twenty-one are two slices whose
    larger count is kept, the rule the setting exists to replace, so the room is flagged."""
    turns = [inventory(("window", 10 + n, [1], "unknown")) for n in range(len(slices))]
    chat = ModelKeyedProvider(turns={(SOL, "room_inventory"): turns})
    set_ = config(materials="none", outside_model=SOL, outside_reasoning_effort="low")
    out = await room_step.inventory_room(
        "x", outside_photos(count), set_, call=call(), provider=chat, room_type="exterior"
    )
    assert [sum(len(m.images) for m in r.messages) for r in chat.requests] == slices
    assert {r.model for r in chat.requests} == {SOL}
    assert out.result.inventory.counts() == {"window": 10 + len(slices) - 1}  # the larger
    if len(slices) == 1:
        assert (out.needs_review, out.result.review_reason) == (False, None)
    else:
        assert out.needs_review
        assert out.result.review_reason == f"outside_slices:{len(slices)}"


async def test_an_inside_room_read_in_slices_is_not_flagged() -> None:
    """Thirteen photographs of one room show the same room twice: the larger slice is the
    room's count, and nothing is said."""
    for room_type in ("kitchen", "mechanical", None):
        chat = ModelKeyedProvider(
            turns={
                (MODEL, "room_inventory"): [
                    inventory(("window", 4, [1], "unknown")),
                    inventory(("window", 5, [1], "unknown")),
                ]
            }
        )
        out = await room_step.inventory_room(
            "r",
            outside_photos(13),
            config(materials="none"),
            call=call(),
            provider=chat,
            room_type=room_type,
        )
        assert len(chat.requests) == 2
        assert (out.needs_review, out.result.review_reason) == (False, None)


async def test_the_slices_reason_joins_another_reason_and_a_fallback_does_not_carry_it() -> None:
    # A dropped object in one slice: both reasons, the dropped one first.
    dropped = ModelKeyedProvider(
        turns={
            (MODEL, "room_inventory"): [
                inventory(("window", 4, [1], "unknown"), ("window", 2, [99], "unknown")),
                inventory(("window", 6, [1], "unknown")),
            ]
        }
    )
    out = await room_step.inventory_room(
        "x",
        outside_photos(13),
        config(materials="none"),
        call=call(),
        provider=dropped,
        room_type="parking",
    )
    assert out.result.review_reason == "dropped_objects:1; outside_slices:2"
    # An unusable answer: the largest per-photo count stands in for the whole room, flagged
    # as that; no slice's count was kept, so the slices reason is not added.
    failing = ModelKeyedProvider(turns={(MODEL, "room_inventory"): [bad(), bad()]})
    out = await room_step.inventory_room(
        "x",
        outside_photos(13),
        config(materials="none"),
        call=call(),
        provider=failing,
        room_type="exterior",
    )
    assert out.step == "heuristic" and out.result.review_reason == "invalid_model_output"
    # The same when the first slice answered and the second did not: two calls were made,
    # and the room's count is still the fallback's, not a slice's.
    second = ModelKeyedProvider(
        turns={(MODEL, "room_inventory"): [inventory(("window", 4, [1], "unknown")), bad(), bad()]}
    )
    out = await room_step.inventory_room(
        "x",
        outside_photos(13),
        config(materials="none"),
        call=call(),
        provider=second,
        room_type="exterior",
    )
    assert len(out.result.calls) == 2 and out.step == "heuristic"
    assert out.result.review_reason == "invalid_model_output"


def test_the_reconciler_of_a_room_is_the_model_its_record_names() -> None:
    off = config()
    assert off.reconciler("exterior") == (MODEL, "low")
    on = config(outside_model=SOL, outside_reasoning_effort="medium")
    assert on.reconciler("exterior") == on.reconciler("parking") == (SOL, "medium")
    assert on.reconciler("kitchen") == on.reconciler(None) == (MODEL, "low")
