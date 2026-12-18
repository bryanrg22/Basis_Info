"""Tie a photo named for no side to the side it shows by image matching (EVAL_REPORT 192,
``basis.vision.view_tie``).

Made-up walls (random shapes, a distinct texture per seed) photographed again from another
place (a perspective warp and noise): the photo of a wall ties to that wall's side; a photo of
nothing on the house is refused; a corner view (half of one wall beside half of another) is
two sides, never tied; one small identical object on two different walls (a door knob) is not a
wall; the threshold is inclusive; the answer does not depend on the references' order and is
the same every time; an unreadable file is refused with a note.
"""

from __future__ import annotations

import io
import random

import pytest
from PIL import Image

from basis.vision import view_tie as vt
from evals.tie_untied_views import side_by_side, synthetic_wall, warped


def jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90)
    return out.getvalue()


@pytest.fixture(scope="module")
def walls() -> dict[str, Image.Image]:
    return {s: synthetic_wall(n) for n, s in enumerate(("front", "left", "right", "rear"))}


@pytest.fixture(scope="module")
def refs(walls: dict[str, Image.Image]) -> list[vt.Reference]:
    return [vt.Reference(f"ref-{s}", s, vt.image_features(img)) for s, img in walls.items()]


def test_a_photo_of_a_wall_ties_to_its_side(
    walls: dict[str, Image.Image], refs: list[vt.Reference]
) -> None:
    probe = vt.image_features(warped(walls["left"], 7))
    tie = vt.tie_view(probe, refs)
    assert (tie.outcome, tie.side, tie.matched) == ("tied", "left", "ref-left")
    assert tie.score >= vt.TIE_INLIERS > tie.second
    assert tie.spread >= vt.MIN_SPREAD
    assert tie.sides == ("left",)
    assert set(tie.scores) == {"front", "left", "right", "rear"}


def test_a_photo_of_nothing_on_the_house_is_refused(refs: list[vt.Reference]) -> None:
    tie = vt.tie_view(vt.image_features(synthetic_wall(99)), refs)
    assert (tie.outcome, tie.side) == ("refused", None)
    assert tie.score < vt.TIE_INLIERS


def test_a_corner_view_is_two_sides_never_tied(
    walls: dict[str, Image.Image], refs: list[vt.Reference]
) -> None:
    corner = side_by_side(warped(walls["front"], 3), warped(walls["right"], 4))
    tie = vt.tie_view(vt.image_features(corner), refs)
    assert (tie.outcome, tie.side) == ("two_sides", None)
    assert set(tie.sides) == {"front", "right"}
    assert tie.second >= vt.TIE_INLIERS


def test_one_small_identical_object_on_two_walls_is_not_a_wall() -> None:
    """A doppelganger: two different walls that carry the same small fitting. Its matches are
    many but sit on 1 % of the photo, so they do not count (192.6)."""
    knob = synthetic_wall(500, (60, 60))
    a = synthetic_wall(501)
    b = synthetic_wall(502)
    a.paste(knob, (100, 100))
    b.paste(knob, (420, 300))
    probe = vt.image_features(a)
    found = vt.match(probe, vt.image_features(b))
    assert found.inliers >= vt.TIE_INLIERS  # the fitting alone passes on inliers...
    assert found.spread < vt.MIN_SPREAD and found.score == 0  # ...not on its spread
    tie = vt.tie_view(probe, [vt.Reference("b", "rear", vt.image_features(b))])
    assert tie.outcome == "refused"


def test_the_threshold_is_inclusive_and_a_side_alone_ties(
    walls: dict[str, Image.Image],
) -> None:
    probe = vt.image_features(warped(walls["rear"], 11))
    ref = vt.Reference("r", "rear", vt.image_features(walls["rear"]))
    score = vt.match(probe, ref.features).score
    assert vt.tie_view(probe, [ref], threshold=score).outcome == "tied"
    assert vt.tie_view(probe, [ref], threshold=score + 1).outcome == "refused"


def test_the_answer_does_not_depend_on_order_and_repeats(
    walls: dict[str, Image.Image], refs: list[vt.Reference]
) -> None:
    probe = vt.image_features(warped(walls["front"], 5))
    first = vt.tie_view(probe, refs)
    shuffled = list(refs)
    for seed in range(4):
        random.Random(seed).shuffle(shuffled)
        assert vt.tie_view(probe, shuffled) == first


def test_a_sides_best_photo_is_the_one_matched(walls: dict[str, Image.Image]) -> None:
    """Two photos of the front: the side's score is its better photo's, and that photo is
    named."""
    probe = vt.image_features(warped(walls["front"], 21, shift=0.02))
    far = vt.Reference("far", "front", vt.image_features(warped(walls["front"], 22, 0.15)))
    near = vt.Reference("near", "front", vt.image_features(walls["front"]))
    a, b = vt.match(probe, far.features), vt.match(probe, near.features)
    tie = vt.tie_view(probe, [far, near])
    assert tie.score == max(a.score, b.score)
    assert tie.matched == ("near" if b.score >= a.score else "far")


def test_no_reference_is_a_refusal() -> None:
    tie = vt.tie_view(vt.image_features(synthetic_wall(3)), [])
    assert (tie.outcome, tie.score, tie.scores) == ("refused", 0, {})


def test_a_blank_photo_has_no_features_and_is_refused(refs: list[vt.Reference]) -> None:
    blank = vt.image_features(Image.new("RGB", (640, 480), (128, 128, 128)))
    assert blank.count == 0
    assert vt.tie_view(blank, refs).outcome == "refused"


def test_files_unreadable_or_missing_are_refused_with_a_note(
    walls: dict[str, Image.Image],
) -> None:
    left = jpeg(walls["left"])
    out = vt.tie_photos(
        {"ok": jpeg(warped(walls["left"], 9)), "missing": None, "garbage": b"not a photo"},
        [("L", "left", left), ("F", "front", jpeg(walls["front"])), ("gone", "rear", None)],
    )
    assert (out["ok"].outcome, out["ok"].side, out["ok"].matched) == ("tied", "left", "L")
    assert "rear" not in out["ok"].scores  # the unreadable reference is left out
    for key in ("missing", "garbage"):
        assert out[key].outcome == "refused" and out[key].note == "the photo could not be read"
    none = vt.tie_photos({"p": left}, [("x", "left", b"broken")])
    assert none["p"].outcome == "refused"
    assert none["p"].note == "no photo of a group named for a side could be read"


def test_a_photo_is_read_upright_and_at_the_vision_steps_size(
    walls: dict[str, Image.Image],
) -> None:
    big = walls["front"].resize((2560, 1920))
    features = vt.view_features(jpeg(big))
    assert max(features.size) == vt.MAX_SIDE
    assert features.count > 0 and features.descriptors.shape[1] == 128
