"""``evals.predict_rooms``: grouping, heuristic and reconciliation on a photo directory.

Offline: per-photo requests go to the fixture vision provider (the real per-photo
pipeline on the synthetic fixture photos) and room requests to a fixture room provider
(order-independent: it recognises each image and answers with that photo's labels merged
by label) or to a :class:`ScriptedProvider` when a test needs exact answers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fixtures import fixture_path
from llm_fakes import PHOTO_MODEL, PHOTO_USAGE, FixtureVisionProvider, photo_labels

from basis.llm import ScriptedProvider, ScriptedTurn, Usage, prompts
from basis.llm.errors import ProviderAccountError, ProviderBadResponse, ProviderUnavailable
from basis.llm.provider import ChatProvider, ChatRequest, ChatResponse
from basis.vision.overlap import ModelPairOverlap
from basis.vision.prep import prepare_image
from basis.vision.reconcile import ModelRoomInventory
from basis.vision.schemas import ModelPhotoAnalysis
from basis.vision.surface_material import ModelSurfaceMaterial
from evals import account_stop, predict_photos, predict_rooms

KITCHEN = "photos/01_kitchen.jpg"
BATHROOM = "photos/02_bathroom.jpg"
BEDROOM = "photos/03_bedroom.jpg"
# Package-style names -> fixture photo.
PACKAGE = {
    "21_1st Floor Kitchen photo 1.JPG": KITCHEN,
    "22_1st Floor Kitchen photo 2.JPG": KITCHEN,
    "45_Basement Bath.JPG": BATHROOM,
}


def labels_by_image() -> dict[str, dict[str, Any]]:
    by_hash = {}
    for file, entry in photo_labels().items():
        by_hash[prepare_image(fixture_path(*file.split("/")).read_bytes()).sha256] = entry
    return by_hash


@dataclass
class FixtureRoomProvider:
    """Answers a room request from the fixture labels of each image in it."""

    name: str = "fixture-rooms"
    requests: list[ChatRequest] = field(default_factory=list)

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        known = labels_by_image()
        merged: dict[str, dict[str, Any]] = {}
        number = 0
        for message in request.messages:
            for image in message.images:
                number += 1
                digest = hashlib.sha256(base64.b64decode(image.data_base64)).hexdigest()
                for c in known[digest]["components"]:
                    entry = merged.setdefault(c["label"], {"count": 0, "indices": []})
                    entry["count"] = max(entry["count"], c["count"])
                    entry["indices"].append(number)
        parsed = ModelRoomInventory.model_validate(
            {
                "objects": [
                    {
                        "label": label,
                        "count": e["count"],
                        "image_indices": e["indices"],
                        "material": "unknown",
                        "attachment": "permanent",
                        "confidence": 0.8,
                        "note": "fixture" if label == "other" else None,
                    }
                    for label, e in merged.items()
                ]
            }
        )
        return ChatResponse(
            parsed=parsed, usage=PHOTO_USAGE, model=PHOTO_MODEL, provider=self.name, raw={"n": 1}
        )


@dataclass
class Router:
    """Per-photo requests to ``photos``, room requests to ``rooms``."""

    photos: ChatProvider
    rooms: ChatProvider
    name: str = "router"

    async def complete(self, request: ChatRequest) -> ChatResponse:
        if request.response_model is ModelPhotoAnalysis:
            return await self.photos.complete(request)
        assert request.response_model is ModelRoomInventory
        return await self.rooms.complete(request)


@dataclass
class TypedRouter:
    """Requests by response model: per-photo, room, overlap and material providers."""

    photos: ChatProvider
    rooms: ChatProvider | None = None
    overlap: ChatProvider | None = None
    materials: ChatProvider | None = None
    name: str = "typed-router"

    async def complete(self, request: ChatRequest) -> ChatResponse:
        target = {
            ModelPhotoAnalysis: self.photos,
            ModelRoomInventory: self.rooms,
            ModelPairOverlap: self.overlap,
            ModelSurfaceMaterial: self.materials,
        }[request.response_model]  # type: ignore[index]
        assert target is not None, f"unexpected {request.response_model}"
        return await target.complete(request)


def pair_turn(*shared: tuple[str, int]) -> ScriptedTurn:
    return ScriptedTurn(
        parsed=ModelPairOverlap.model_validate(
            {
                "same_area": bool(shared),
                "shared": [{"label": label, "count": count} for label, count in shared],
                "note": None,
            }
        ),
        usage=Usage(input_tokens=1000, output_tokens=100),
    )


@pytest.fixture
def photo_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "photos"
    directory.mkdir()
    for name, fixture in PACKAGE.items():
        shutil.copy(fixture_path(*fixture.split("/")), directory / name)
    (directory / "notes.txt").write_text("not a photo")
    return directory


def use(monkeypatch: pytest.MonkeyPatch, provider: ChatProvider | None) -> None:
    for module in (predict_rooms, predict_photos):
        monkeypatch.setattr(
            module.ProviderPool, "from_settings", staticmethod(lambda settings: provider)
        )


async def run(*argv: str) -> int:
    return await predict_rooms.run(predict_rooms.parse_args(list(argv)))


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def results_of(out: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((out / "results.json").read_text())
    return data


def counts_of(out: Path) -> tuple[int, int, int]:
    summary = results_of(out)["summary"]
    return summary["passed"], summary["failed"], summary["test_error"]


def cases_by_id(out: Path) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in results_of(out)["cases"]}


def test_room_outcome_fails_an_unusable_model_output_only() -> None:
    assert predict_rooms.room_outcome({"needs_review": False, "review_reason": None}) == "passed"
    assert (
        predict_rooms.room_outcome({"needs_review": True, "review_reason": "dropped_objects:1"})
        == "passed"
    )
    assert (
        predict_rooms.room_outcome({"needs_review": False, "review_reason": "single_photo"})
        == "passed"
    )
    assert (
        predict_rooms.room_outcome({"needs_review": True, "review_reason": "invalid_model_output"})
        == "failed"
    )
    assert (
        predict_rooms.room_outcome(
            {"needs_review": True, "review_reason": "overlap_merge:failed_pairs:2"}
        )
        == "failed"
    )


async def test_run_writes_the_heuristic_the_reconciled_inventory_and_raw_records(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photos, rooms = FixtureVisionProvider(), FixtureRoomProvider()
    use(monkeypatch, Router(photos, rooms))
    out = tmp_path / "out"
    assert await run("--photos", str(photo_dir), "--out", str(out)) == 0
    assert len(photos.requests) == 3 and len(rooms.requests) == 2  # 3 photos, 2 rooms

    grouping = json.loads((out / "rooms.json").read_text())
    assert [(r["room_id"], r["name"], r["floor"], r["room_type"]) for r in grouping] == [
        ("b_bath", "Bath", 0, "bathroom"),
        ("1_kitchen", "Kitchen", 1, "kitchen"),
    ]
    kitchen = grouping[1]
    assert kitchen["photos"] == [
        "21_1st Floor Kitchen photo 1.JPG",
        "22_1st Floor Kitchen photo 2.JPG",
    ]
    cabinets = next(o for o in kitchen["heuristic_objects"] if o["label"] == "kitchen_cabinet")
    assert (cabinets["count"], cabinets["image_indices"], cabinets["files"]) == (
        6,
        [1, 2],
        kitchen["photos"],
    )

    heuristic = json.loads((out / "room_inventory.heuristic.json").read_text())
    assert heuristic == {
        "1_kitchen": {"kitchen_cabinet": 6, "countertop": 1},
        "b_bath": {"bathtub": 1, "toilet": 1},
    }
    assert json.loads((out / "room_inventory.json").read_text()) == heuristic

    raw = jsonl(out / "room_raw.jsonl")
    assert [(r["room_id"], r["repeat"], r["images"], r["source"]) for r in raw] == [
        ("b_bath", 1, 1, "model"),
        ("1_kitchen", 1, 2, "model"),
    ]
    record = raw[1]
    countertop = next(o for o in record["objects"] if o["label"] == "countertop")
    assert countertop["image_indices"] == [1, 2] and countertop["files"] == record["files"]
    [call] = record["calls"]
    assert (call["images"], call["attempts"], call["model"], call["errors"]) == (
        2,
        1,
        PHOTO_MODEL,
        [],
    )
    assert call["response"]["objects"] and call["cost_usd"] == pytest.approx(0.01)
    assert record["cost_usd"] == pytest.approx(0.01) and not record["needs_review"]

    # The per-photo records are kept so a later run can reuse them.
    assert len(jsonl(out / "photo_raw.jsonl")) == 3
    summary = json.loads((out / "run.json").read_text())
    assert (summary["photos"], summary["rooms"], summary["repeats"]) == (3, 2, 1)
    assert summary["prompts"] == {
        "photo_analysis": "photo_analysis/v1",
        "room_inventory": "room_inventory/v1",
        "photo_overlap": None,
        "surface_material": None,
    }
    assert summary["spent_usd"] == pytest.approx(5 * 0.01)  # 3 photos + 2 rooms
    assert summary["per_photo_source"] == "computed" and summary["rejected"] == {}
    # The run record (evals.record): both steps' prompts, one ledger line per call.
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.predict_rooms"
    assert manifest["calls"]["count"] == 5
    declared = manifest["components"]["prompts"]
    assert [(p["name"], p["version"], p["calls"]) for p in declared] == [
        ("photo_analysis", "v1", 3),
        ("room_inventory", "v1", 2),
    ]
    assert all(p["sha256"] == prompts.load(p["name"], p["version"]).sha256 for p in declared)
    assert [i["name"] for i in manifest["data"]["inputs"]] == ["photos"]
    assert len((out / "llm_calls.jsonl").read_text().splitlines()) == 5
    assert "wrote" in (out / "console.log").read_text()
    # One case per (room, repeat), both passed; the run files under the room step at the
    # room prompt's version, not under photo_analysis (which made more calls).
    results = results_of(out)
    assert results["summary"]["total"] == 2 and counts_of(out) == (2, 0, 0)
    assert [(c["id"], c["kind"]) for c in results["cases"]] == [
        ("b_bath#1", "room"),
        ("1_kitchen#1", "room"),
    ]
    assert results["cases"][1]["detail"] == {
        "source": "model",
        "review_reason": None,
        "objects": 2,
        "images": 2,
        "calls": 1,
    }
    assert (
        "**results: 2 passed, 0 failed, 0 test errors (2 cases)**"
        in (out / "report.md").read_text()
    )
    assert manifest["tree"] == {"component": "room_inventory", "version": "v1", "link": None}


async def test_the_run_is_filed_under_room_inventory_in_the_verification_tree(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASIS_EVAL_DATA_DIR", str(tmp_path / "data"))
    use(monkeypatch, Router(FixtureVisionProvider(), FixtureRoomProvider()))
    out = tmp_path / "data" / "predictions" / "rooms_v2"
    assert await run("--photos", str(photo_dir), "--out", str(out), "--room-prompt", "v2") == 0
    link = tmp_path / "data" / "verification" / "room_inventory" / "v2" / "rooms_v2"
    assert link.is_symlink() and link.resolve() == out.resolve()
    manifest = json.loads((out / "manifest.json").read_text())
    assert (manifest["tree"]["component"], manifest["tree"]["version"]) == ("room_inventory", "v2")
    assert manifest["tree"]["path"] == "room_inventory/v2/rooms_v2"


async def test_repeats_aliases_and_rejected_images(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copy(fixture_path("photos", "03_bedroom.jpg"), photo_dir / "29_2nd Floor Bed 2 .JPG")
    shutil.copy(
        fixture_path("photos", "03_bedroom.jpg"),
        photo_dir / "30_2nd Floor Bed 2 Seating Area.JPG",
    )
    shutil.copy(fixture_path("malformed", "tiny.jpg"), photo_dir / "60_Attic.JPG")
    aliases = tmp_path / "aliases.json"
    aliases.write_text(json.dumps({"2_bed_2_seating_area": "2_bed_2"}))
    rooms = FixtureRoomProvider()
    use(monkeypatch, Router(FixtureVisionProvider(), rooms))
    out = tmp_path / "out"
    code = await run(
        "--photos", str(photo_dir), "--out", str(out), "--repeats", "2", "--aliases", str(aliases)
    )
    assert code == 0
    inventory = json.loads((out / "room_inventory.json").read_text())
    assert set(inventory) == {"b_bath", "1_kitchen", "2_bed_2"}
    assert inventory["2_bed_2"] == {"repeats": [{"carpet": 1, "other": 1}] * 2}
    raw = jsonl(out / "room_raw.jsonl")
    bed = [r for r in raw if r["room_id"] == "2_bed_2"]
    assert [(r["repeat"], r["images"]) for r in bed] == [(1, 2), (2, 2)]
    assert len(rooms.requests) == 6  # 3 rooms x 2 repeats
    summary = json.loads((out / "run.json").read_text())
    assert summary["aliases"] == {"2_bed_2_seating_area": "2_bed_2"}
    assert list(summary["rejected"]) == ["60_Attic.JPG"]
    assert summary["rejected"]["60_Attic.JPG"].startswith("too_small")
    assert summary["photos"] == 6 and summary["rooms"] == 3
    # 3 rooms x 2 repeats passed, plus the rejected photo as one failed case (rejected
    # once, before any repeat, so its id is the file).
    results = results_of(out)
    assert results["summary"]["total"] == 7 and counts_of(out) == (6, 1, 0)
    assert results["summary"]["by_kind"] == {
        "photo": {"passed": 0, "failed": 1, "test_error": 0},
        "room": {"passed": 6, "failed": 0, "test_error": 0},
    }
    rejected = cases_by_id(out)["60_Attic.JPG"]
    assert rejected["outcome"] == "failed" and rejected["detail"].startswith("too_small")
    assert {c["id"] for c in results["cases"] if c["kind"] == "room"} == {
        f"{room}#{repeat}" for room in ("b_bath", "1_kitchen", "2_bed_2") for repeat in (1, 2)
    }


async def test_per_photo_output_is_reused_without_per_photo_calls(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FixtureVisionProvider())
    vision_out = tmp_path / "vision"
    code = await predict_photos.run(
        predict_photos.parse_args(
            ["--photos", str(photo_dir), "--out", str(vision_out), "--repeats", "2"]
        )
    )
    assert code == 0
    photos, rooms = FixtureVisionProvider(), FixtureRoomProvider()
    use(monkeypatch, Router(photos, rooms))
    out = tmp_path / "out"
    code = await run(
        "--photos",
        str(photo_dir),
        "--out",
        str(out),
        "--per-photo",
        str(vision_out),
        "--per-photo-repeat",
        "2",
    )
    assert code == 0
    assert photos.requests == [] and len(rooms.requests) == 2
    assert not (out / "photo_raw.jsonl").exists()
    summary = json.loads((out / "run.json").read_text())
    assert summary["per_photo_source"].endswith("photo_raw.jsonl repeat 2")
    assert summary["prompts"]["photo_analysis"] is None
    assert summary["spent_usd"] == pytest.approx(2 * 0.01)
    # The per-photo analyses still reach the room request as text.
    text = rooms.requests[1].messages[-1].content
    assert "Image 1: kitchen; kitchen_cabinet x6" in text


async def test_scripted_answers_fallback_and_files_per_object(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = Usage(input_tokens=1000, output_tokens=100)
    bad = ScriptedTurn(
        raise_error=ProviderBadResponse("bad json", provider="scripted", usage=usage)
    )
    scripted = ScriptedProvider(
        [
            bad,  # b_bath: twice unusable -> heuristic, needs_review
            bad,
            ScriptedTurn(  # 1_kitchen: one countertop in both photos, a sink out of range
                parsed=ModelRoomInventory.model_validate(
                    {
                        "objects": [
                            {
                                "label": "countertop",
                                "count": 1,
                                "image_indices": [2, 1],
                                "material": "granite",
                                "attachment": "permanent",
                                "confidence": 0.9,
                                "note": None,
                            },
                            {
                                "label": "sink",
                                "count": 1,
                                "image_indices": [3],
                                "material": "metal",
                                "attachment": "permanent",
                                "confidence": 0.9,
                                "note": None,
                            },
                        ]
                    }
                ),
                usage=usage,
            ),
        ],
        model="gpt-4.1-mini",
    )
    use(monkeypatch, Router(FixtureVisionProvider(), scripted))
    out = tmp_path / "out"
    assert await run("--photos", str(photo_dir), "--out", str(out), "--concurrency", "1") == 0
    bath, kitchen = jsonl(out / "room_raw.jsonl")
    assert (bath["source"], bath["needs_review"], bath["review_reason"]) == (
        "heuristic",
        True,
        "invalid_model_output",
    )
    assert bath["calls"][0]["attempts"] == 2 and len(bath["calls"][0]["errors"]) == 2
    assert {o["label"] for o in bath["objects"]} == {"bathtub", "toilet"}
    [countertop] = kitchen["objects"]
    assert countertop["image_indices"] == [1, 2]
    assert countertop["files"] == [
        "21_1st Floor Kitchen photo 1.JPG",
        "22_1st Floor Kitchen photo 2.JPG",
    ]
    assert kitchen["dropped"][0]["object"]["label"] == "sink"
    assert kitchen["review_reason"] == "dropped_objects:1"
    inventory = json.loads((out / "room_inventory.json").read_text())
    assert inventory == {"b_bath": {"bathtub": 1, "toilet": 1}, "1_kitchen": {"countertop": 1}}
    assert json.loads((out / "run.json").read_text())["room_results_needing_review"] == 2
    # The bath's model output was unusable twice (the heuristic stood in): failed. The
    # kitchen has its inventory, flagged for a dropped object: passed.
    assert counts_of(out) == (1, 1, 0)
    cases = cases_by_id(out)
    assert cases["b_bath#1"]["outcome"] == "failed"
    assert cases["b_bath#1"]["detail"]["review_reason"] == "invalid_model_output"
    assert cases["1_kitchen#1"]["outcome"] == "passed"
    assert cases["1_kitchen#1"]["detail"]["review_reason"] == "dropped_objects:1"
    assert "| `b_bath#1` | room | failed |" in (out / "report.md").read_text()


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("cycle", "loop"),
        ("not_a_map", "JSON object"),
        ("bad_json", "cannot read aliases"),
        ("no_per_photo", "does not exist"),
        ("wrong_repeat", "no records for repeat 3"),
    ],
)
async def test_unusable_inputs_exit_2_before_any_call(
    photo_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: str,
    message: str,
) -> None:
    provider = ScriptedProvider([])
    use(monkeypatch, provider)
    aliases = tmp_path / "aliases.json"
    per_photo = tmp_path / "vision"
    per_photo.mkdir()
    argv = ["--photos", str(photo_dir), "--out", str(tmp_path / "out")]
    if setup == "cycle":
        aliases.write_text(json.dumps({"a": "b", "b": "a"}))
        argv += ["--aliases", str(aliases)]
    elif setup == "not_a_map":
        aliases.write_text(json.dumps(["a", "b"]))
        argv += ["--aliases", str(aliases)]
    elif setup == "bad_json":
        aliases.write_text("{")
        argv += ["--aliases", str(aliases)]
    elif setup == "wrong_repeat":
        (per_photo / "photo_raw.jsonl").write_text(
            json.dumps({"file": "x.jpg", "repeat": 1, "analysis": None}) + "\n"
        )
        argv += ["--per-photo", str(per_photo), "--per-photo-repeat", "3"]
    else:
        argv += ["--per-photo", str(per_photo)]
    assert await run(*argv) == 2
    assert message in capsys.readouterr().err
    assert provider.requests == []


async def test_no_provider_is_an_error(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, None)
    assert await run("--photos", str(photo_dir), "--out", str(tmp_path / "o")) == 2


@dataclass
class FlakyRoomProvider:
    """Fails the first ``failures`` room requests with a transient error, then answers."""

    failures: int
    inner: FixtureRoomProvider = field(default_factory=FixtureRoomProvider)
    calls: int = 0
    name: str = "flaky-rooms"

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        if self.calls <= self.failures:
            raise ProviderUnavailable("azure returned 500")
        return await self.inner.complete(request)


async def test_a_transient_provider_error_on_one_room_is_retried(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rooms = FlakyRoomProvider(failures=1)
    use(monkeypatch, Router(FixtureVisionProvider(), rooms))
    monkeypatch.setattr(predict_rooms, "RETRY_DELAYS_S", (0.0, 0.0))
    out = tmp_path / "out"
    assert await run("--photos", str(photo_dir), "--out", str(out), "--concurrency", "1") == 0
    assert rooms.calls == 3 and len(rooms.inner.requests) == 2  # 2 rooms, one retried
    assert len(json.loads((out / "room_inventory.json").read_text())) == 2


async def test_a_persistent_provider_error_still_fails_the_run(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rooms = FlakyRoomProvider(failures=99)
    use(monkeypatch, Router(FixtureVisionProvider(), rooms))
    monkeypatch.setattr(predict_rooms, "RETRY_DELAYS_S", (0.0,))
    with pytest.raises(ProviderUnavailable):
        await run("--photos", str(photo_dir), "--out", str(tmp_path / "out"), "--concurrency", "1")
    # Every attempt failed: the retry happened, the error propagated, nothing was written.
    assert rooms.calls >= 2 and rooms.inner.requests == []
    assert not (tmp_path / "out" / "room_inventory.json").exists()
    # The record still says what happened: the run errored, and the room whose retries
    # ran out is a test error with the outage's code, never a failure of the room step.
    out = tmp_path / "out"
    assert json.loads((out / "manifest.json").read_text())["status"] == "error"
    results = results_of(out)
    assert results["summary"]["test_error"] >= 1 and results["summary"]["passed"] == 0
    assert results["summary"]["failed"] == 0
    first = results["cases"][0]
    assert (first["id"], first["kind"], first["outcome"]) == ("b_bath#1", "room", "test_error")
    assert first["observed_error"] == "BASIS-PROVIDER-007"
    assert "azure returned 500" in first["observed_message"]


@dataclass
class RefusedRooms:
    """Every room request is refused: the Anthropic credit rejection of EVAL_REPORT 26.12."""

    calls: int = 0
    name: str = "anthropic"

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        raise ProviderAccountError(
            "Your credit balance is too low to access the Anthropic API.",
            provider="anthropic",
            status=400,
            code="invalid_request_error",
        )


async def test_an_account_error_stops_the_room_step_at_the_first_room(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rooms = RefusedRooms()
    use(monkeypatch, Router(FixtureVisionProvider(), rooms))
    monkeypatch.setattr(predict_rooms, "RETRY_DELAYS_S", (0.0, 0.0))
    out = tmp_path / "out"
    code = await run("--photos", str(photo_dir), "--out", str(out), "--concurrency", "1")
    assert code == account_stop.ACCOUNT_STOPPED
    assert rooms.calls == 1  # not retried like an outage, no second room
    run_json = json.loads((out / "run.json").read_text())
    assert run_json["complete"] is False
    assert run_json["stopped"]["provider"] == "anthropic"
    assert "credit balance is too low" in run_json["stopped"]["message"]
    # What ran before the stop is kept; nothing claims to be the room inventory.
    assert {"photo_raw.jsonl", "rooms.json"} <= set(run_json["files_written"])
    assert not (out / "room_inventory.json").exists()
    # Both rooms are test errors with the account error's code: the first was refused by
    # the provider, the second by the account guard before its call was made.
    results = results_of(out)
    assert results["summary"]["total"] == 2 and counts_of(out) == (0, 0, 2)
    assert {(c["id"], c["observed_error"]) for c in results["cases"]} == {
        ("b_bath#1", "BASIS-PROVIDER-001"),
        ("1_kitchen#1", "BASIS-PROVIDER-001"),
    }
    assert json.loads((out / "manifest.json").read_text())["status"] == "stopped"


def test_argument_limits() -> None:
    with pytest.raises(SystemExit):
        predict_rooms.parse_args(["--photos", "p", "--out", "o", "--repeats", "0"])
    with pytest.raises(SystemExit):
        predict_rooms.parse_args(["--photos", "p", "--out", "o", "--concurrency", "0"])


async def test_overlap_merge_replaces_the_reconciliation_call(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The two kitchen photos share no object: their counts add (6 + 6 cabinets).
    overlap = ScriptedProvider([pair_turn()], model="gpt-4.1-mini")
    use(monkeypatch, TypedRouter(FixtureVisionProvider(), overlap=overlap))
    out = tmp_path / "out"
    assert await run("--photos", str(photo_dir), "--out", str(out), "--overlap", "merge") == 0
    assert len(overlap.requests) == 1  # one pair; the one-photo bath has none
    assert json.loads((out / "room_inventory.json").read_text()) == {
        "b_bath": {"bathtub": 1, "toilet": 1},
        "1_kitchen": {"kitchen_cabinet": 12, "countertop": 2},
    }
    bath, kitchen = jsonl(out / "room_raw.jsonl")
    assert bath["overlap"] is None and bath["calls"] == []
    [pair] = kitchen["overlap"]
    assert (pair["a"], pair["b"]) == (
        "21_1st Floor Kitchen photo 1.JPG",
        "22_1st Floor Kitchen photo 2.JPG",
    )
    assert pair["overlap"]["shared"] == [] and kitchen["review_reason"] == "overlap_merge"
    assert kitchen["cost_usd"] == pytest.approx(pair["cost_usd"]) and pair["cost_usd"] > 0
    summary = json.loads((out / "run.json").read_text())
    assert summary["prompts"]["room_inventory"] is None
    assert summary["prompts"]["photo_overlap"] == "photo_overlap/v1"
    assert summary["overlap"] == "merge" and summary["materials"] == "none"
    # No room-inventory call was made: the run files under the room step, but not as a
    # test of a room prompt version.
    manifest = json.loads((out / "manifest.json").read_text())
    assert (manifest["tree"]["component"], manifest["tree"]["version"]) == (
        "room_inventory",
        "overlap_merge_v1",
    )
    assert counts_of(out) == (2, 0, 0)


async def test_overlap_hints_prompt_v2_model_effort_and_material_second_look(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = Usage(input_tokens=1000, output_tokens=100)

    def answer(*objects: dict[str, Any]) -> ScriptedTurn:
        return ScriptedTurn(
            parsed=ModelRoomInventory.model_validate({"objects": list(objects)}), usage=usage
        )

    def entry(label: str, indices: list[int], material: str = "wood") -> dict[str, Any]:
        return {
            "label": label,
            "count": 1,
            "image_indices": indices,
            "material": material,
            "attachment": "permanent",
            "confidence": 0.9,
            "note": None,
        }

    rooms = ScriptedProvider(
        [answer(entry("bathtub", [1])), answer(entry("wainscoting", [1, 2]))],
        model="gpt-6.1-sol",
    )
    overlap = ScriptedProvider([pair_turn(("kitchen_cabinet", 6))], model="gpt-6.1-sol")
    materials = ScriptedProvider(
        [
            ScriptedTurn(
                parsed=ModelSurfaceMaterial.model_validate(
                    {"material": "wallpaper", "confidence": 0.8, "evidence": "embossed pattern"}
                ),
                usage=usage,
            )
        ],
        model="gpt-6.1-sol",
    )
    use(monkeypatch, TypedRouter(FixtureVisionProvider(), rooms, overlap, materials))
    out = tmp_path / "out"
    code = await run(
        "--photos",
        str(photo_dir),
        "--out",
        str(out),
        "--concurrency",
        "1",
        "--room-prompt",
        "v2",
        "--model",
        "gpt-6.1-sol",
        "--reasoning-effort",
        "low",
        "--overlap",
        "hint",
        "--materials",
        "sensitive",
        "--max-tokens",
        "6000",
        "--materials-model",
        "claude-sonnet-5-5",
    )
    assert code == 0
    every = rooms.requests + overlap.requests + materials.requests
    assert {r.max_tokens for r in every} == {6000}
    _, kitchen_request = rooms.requests
    assert kitchen_request.model == "gpt-6.1-sol" and kitchen_request.reasoning_effort == "low"
    assert kitchen_request.prompt_version == "room_inventory/v2"
    text = kitchen_request.messages[-1].content
    assert "kitchen_cabinet: Image 1 x6" in text
    assert "Images 1 and 2: same objects in both: kitchen_cabinet x6." in text
    assert [r.model for r in overlap.requests] == ["gpt-6.1-sol"]
    assert [r.model for r in materials.requests] == ["claude-sonnet-5-5"]
    _, kitchen = jsonl(out / "room_raw.jsonl")
    [obj] = kitchen["objects"]
    assert (obj["label"], obj["material"], obj["note"]) == ("wainscoting", "wallpaper", None)
    [look] = kitchen["second_look"]
    assert (look["before"], look["applied"]) == ("wood", True)
    summary = json.loads((out / "run.json").read_text())
    assert summary["prompts"] == {
        "photo_analysis": "photo_analysis/v1",
        "room_inventory": "room_inventory/v2",
        "photo_overlap": "photo_overlap/v1",
        "surface_material": "surface_material/v3",
    }
    assert (summary["room_model"], summary["reasoning_effort"]) == ("gpt-6.1-sol", "low")
    assert (summary["overlap_model"], summary["materials_model"]) == (
        "gpt-6.1-sol",
        "claude-sonnet-5-5",
    )
    # Filed under the room prompt asked for, whatever the other steps called.
    manifest = json.loads((out / "manifest.json").read_text())
    assert (manifest["tree"]["component"], manifest["tree"]["version"]) == ("room_inventory", "v2")
    assert counts_of(out) == (2, 0, 0)


def test_new_arguments_are_checked() -> None:
    base = ["--photos", "p", "--out", "o"]
    args = predict_rooms.parse_args(base)
    assert (args.room_prompt, args.overlap, args.materials, args.model) == (
        "v1",
        "none",
        "none",
        None,
    )
    for bad in (["--overlap", "always"], ["--materials", "all"]):
        with pytest.raises(SystemExit):
            predict_rooms.parse_args(base + bad)


async def test_an_unreleased_room_prompt_is_refused(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, TypedRouter(FixtureVisionProvider()))
    with pytest.raises(LookupError, match="not released"):
        await run("--photos", str(photo_dir), "--out", str(tmp_path / "o"), "--room-prompt", "v9")


async def test_single_photo_rooms_can_skip_the_call(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rooms = FixtureRoomProvider()
    use(monkeypatch, TypedRouter(FixtureVisionProvider(), rooms))
    out = tmp_path / "out"
    code = await run(
        "--photos", str(photo_dir), "--out", str(out), "--single-photo-rooms", "per-photo"
    )
    assert code == 0
    assert len(rooms.requests) == 1  # the kitchen only; the one-photo bath has no call
    bath, kitchen = jsonl(out / "room_raw.jsonl")
    assert (bath["source"], bath["review_reason"], bath["calls"]) == (
        "heuristic",
        "single_photo",
        [],
    )
    assert not bath["needs_review"] and kitchen["source"] == "model"
    assert json.loads((out / "room_inventory.json").read_text())["b_bath"] == {
        "bathtub": 1,
        "toilet": 1,
    }
    assert json.loads((out / "run.json").read_text())["single_photo_rooms"] == "per-photo"


async def test_only_rooms_reconciles_the_named_rooms_and_refuses_an_unknown_one(
    photo_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """EVAL_REPORT 121: the outside group alone, so a pairwise run pays for its pairs only."""
    overlap = ScriptedProvider([pair_turn(("kitchen_cabinet", 6))], model="gpt-4.1-mini")
    use(monkeypatch, TypedRouter(FixtureVisionProvider(), overlap=overlap))
    out = tmp_path / "out"
    code = await run(
        "--photos", str(photo_dir), "--out", str(out), "--overlap", "merge",
        "--only-rooms", "1_kitchen",
    )  # fmt: skip
    assert code == 0
    assert json.loads((out / "room_inventory.json").read_text()) == {
        "1_kitchen": {"kitchen_cabinet": 6, "countertop": 2}
    }
    assert [r["room_id"] for r in jsonl(out / "room_raw.jsonl")] == ["1_kitchen"]
    assert json.loads((out / "run.json").read_text())["rooms"] == 1
    bad = tmp_path / "bad"
    code = await run("--photos", str(photo_dir), "--out", str(bad), "--only-rooms", "x_nowhere")
    assert code == 2
    assert "--only-rooms: no such room: x_nowhere" in capsys.readouterr().err
    assert not (bad / "room_inventory.json").exists()


def test_max_images_per_call_is_within_what_an_answer_can_index() -> None:
    base = ["--photos", "p", "--out", "o"]
    assert predict_rooms.parse_args(base).max_images_per_call is None
    assert (
        predict_rooms.parse_args([*base, "--max-images-per-call", "13"]).max_images_per_call == 13
    )
    for bad in ("0", "21"):
        with pytest.raises(SystemExit):
            predict_rooms.parse_args([*base, "--max-images-per-call", bad])


async def test_max_images_per_call_reaches_the_reconciliation_call(
    photo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FixtureVisionProvider())
    one, split = tmp_path / "one", tmp_path / "split"
    base = ["--photos", str(photo_dir), "--only-rooms", "1_kitchen"]
    assert await run(*base, "--out", str(one)) == 0
    assert await run(*base, "--out", str(split), "--max-images-per-call", "1") == 0
    [together] = jsonl(one / "room_raw.jsonl")
    [apart] = jsonl(split / "room_raw.jsonl")
    assert [c["images"] for c in together["calls"]] == [2]
    assert [c["images"] for c in apart["calls"]] == [1, 1]
