"""Tie an outside photo whose group is named for no side to the side it shows, by matching it
against the photos whose groups are named for a side (EVAL_REPORT 192, ``COUNTED_SIDES_TIE``).

Section 191 counts a window, door or garage door once per side of the building, from the
photos of groups named for a side ("Property Left Side"). A group named for a thing ("Parking
Lot", "Gas Meter") ties to no side and adds nothing, though on the client study the parking-lot
photo shows the left side's windows best. Two photos of one wall taken from nearby share
features (siding courses, window trim, the garage door, the drive in front): the standard way
to find which photos of a collection see the same surface is local features matched between
the pair and verified by one geometric model, the inliers counted (Lowe 2004; structure from
motion's image-pair verification, Schoenberger and Frahm 2016; Hartley and Zisserman 4.8).

* **Features.** RootSIFT (Arandjelovic and Zisserman 2012) on the photo oriented by its EXIF and
  downsized to 1,024 px on the long side (the size every vision step reads), at most 4,000.
* **Matches.** Lowe's ratio test at 0.8, kept only when mutual (each the other's nearest).
* **Verified.** A homography by MAGSAC++ (``cv2.USAC_MAGSAC``, Barath et al. 2020) at 4 px: a
  wall is a plane, so its matches agree with one homography; the inliers are the score. The
  fundamental matrix (any rigid scene) was measured too and passes more false pairs (192.4).
* **Not one small object.** The inliers count only when their convex hull covers at least
  :data:`MIN_SPREAD` of the photo: identical door hardware in two rooms matched 11 inliers
  over 0.65 % of the photo (192.6).
* **The decision.** A side's score is its best photo's inliers. The photo is tied to a side when
  that side scores at least :data:`TIE_INLIERS` and no other side does; two or more sides at the
  threshold is a corner or two alike sides (``two_sides``), and below it on every side the photo
  is refused. Neither is tied: a refusal keeps today's flag (``site:COUNT_UNTIED_VIEWS``).

Local matching cannot tell two identical surfaces apart (the "doppelganger" failure of
structure from motion: Cai et al. 2023), and section 16.3 found the fundamental matrix passes
identical cabinet doors in two kitchen photos; the threshold was chosen on development photos
so that no wrong tie, inside a house or across houses, passes it (192.5).

Pure CPU work, no I/O: call :func:`view_features` and :func:`tie_view` on a thread
(``asyncio.to_thread``), never on the event loop (``tests/unit/test_event_loop_image_work.py``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

import cv2
import numpy as np
import numpy.typing as npt
from PIL import Image, ImageOps

from basis.vision.prep import ImageRejected, decode_photo

# The long side a photo is read at (the size every vision step reads: basis.vision.prep).
MAX_SIDE: Final = 1024
# RootSIFT keypoints kept per photo (the strongest).
FEATURES: Final = 4000
# Lowe's ratio: a match is kept when its distance is under this share of the second best.
RATIO: Final = 0.8
# MAGSAC++'s inlier threshold, in pixels of a photo 1,024 px on its long side.
REPROJECTION_PX: Final = 4.0
# The random state MAGSAC++ starts from: the same photos give the same inliers.
SEED: Final = 192
# A side's inliers at or over this tie the photo (EVAL_REPORT 192.5: the middle of the
# development photos' safe range, 13 to 15: at 12 a corner view ties to one of its sides, over
# 15 a right tie is lost).
TIE_INLIERS: Final = 14
# The inliers count only when their convex hull covers at least this share of the photo: a
# match on one small object (identical door hardware, a meter) is not a wall (EVAL_REPORT
# 192.6: a door knob matched 11 inliers over 0.65 % of the photo; every right tie 5 % or more).
MIN_SPREAD: Final = 0.02
# The fewest matches a homography is fitted to (four points determine one; fewer than eight
# leave nothing to verify).
MIN_MATCHES: Final = 8

Outcome = Literal["tied", "two_sides", "refused"]


@dataclass(frozen=True, slots=True)
class Features:
    """One photo's RootSIFT keypoints (``points``, pixels of the downsized photo) and their
    descriptors; ``size`` is the downsized photo's (width, height)."""

    points: npt.NDArray[np.float32]
    descriptors: npt.NDArray[np.float32]
    size: tuple[int, int]

    @property
    def count(self) -> int:
        return int(self.points.shape[0])


def _gray(image: Image.Image) -> npt.NDArray[np.uint8]:
    oriented = ImageOps.exif_transpose(image) or image
    rgb = oriented.convert("RGB")
    rgb.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    return np.asarray(rgb.convert("L"), dtype=np.uint8)


def image_features(image: Image.Image) -> Features:
    """RootSIFT features of a decoded photo (oriented, downsized to :data:`MAX_SIDE`)."""
    gray = _gray(image)
    sift = cv2.SIFT.create(nfeatures=FEATURES)
    keypoints, descriptors = sift.detectAndCompute(gray, None)
    height, width = gray.shape
    if descriptors is None or not keypoints:
        return Features(
            np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), (width, height)
        )
    # RootSIFT: L1-normalise, then the square root (Hellinger distance as L2).
    d = descriptors.astype(np.float32)
    d /= np.abs(d).sum(axis=1, keepdims=True) + 1e-7
    points = np.asarray([k.pt for k in keypoints], dtype=np.float32)
    return Features(points, np.sqrt(d).astype(np.float32), (width, height))


def view_features(data: bytes) -> Features:
    """RootSIFT features of a photo file (any format the photo steps read). Raises
    :class:`basis.vision.prep.ImageRejected` for a file that is not a readable photo."""
    return image_features(decode_photo(data))


def _matches(
    probe: Features, ref: Features
) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.float32]]:
    """The probe's and the reference's points of the mutual ratio-test matches."""
    empty = np.zeros((0, 2), np.float32)
    if probe.count < MIN_MATCHES or ref.count < MIN_MATCHES:
        return empty, empty
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    forward = matcher.knnMatch(probe.descriptors, ref.descriptors, k=2)
    backward = matcher.knnMatch(ref.descriptors, probe.descriptors, k=1)
    nearest = {pair[0].queryIdx: pair[0].trainIdx for pair in backward if pair}
    kept = [
        pair[0]
        for pair in forward
        if len(pair) == 2
        and pair[0].distance < RATIO * pair[1].distance
        and nearest.get(pair[0].trainIdx) == pair[0].queryIdx
    ]
    if not kept:
        return empty, empty
    return (
        probe.points[[m.queryIdx for m in kept]],
        ref.points[[m.trainIdx for m in kept]],
    )


@dataclass(frozen=True, slots=True)
class Match:
    """One photo matched in another: the inliers of one homography, and their spread (the
    area of their convex hull as a share of the probe photo's)."""

    inliers: int
    spread: float

    @property
    def score(self) -> int:
        """The inliers, or 0 when they sit on one small object (under :data:`MIN_SPREAD`)."""
        return self.inliers if self.spread >= MIN_SPREAD else 0


def match(probe: Features, ref: Features) -> Match:
    """The matches of ``probe`` in ``ref`` that one homography explains (MAGSAC++)."""
    a, b = _matches(probe, ref)
    if len(a) < MIN_MATCHES:
        return Match(0, 0.0)
    scale = max(probe.size) / MAX_SIDE if max(probe.size) else 1.0
    cv2.setRNGSeed(SEED)
    _, mask = cv2.findHomography(
        a, b, cv2.USAC_MAGSAC, REPROJECTION_PX * scale, maxIters=5000, confidence=0.999
    )
    if mask is None:
        return Match(0, 0.0)
    kept = mask.ravel().astype(bool)
    n = int(kept.sum())
    if n < 3:
        return Match(n, 0.0)
    hull = float(cv2.contourArea(cv2.convexHull(a[kept])))
    width, height = probe.size
    return Match(n, hull / float(width * height))


def inliers(probe: Features, ref: Features) -> int:
    """:func:`match`'s inliers alone (whatever their spread)."""
    return match(probe, ref).inliers


@dataclass(frozen=True, slots=True)
class Reference:
    """A photo whose group is named for a side: its key (the document), its side, features."""

    key: str
    side: str
    features: Features


@dataclass(frozen=True, slots=True)
class Tie:
    """What :func:`tie_view` decided for one photo. ``side`` is set when tied; ``matched`` is
    the reference photo of the best side with the highest score, ``score`` its score (its
    inliers, :attr:`Match.score`) and ``spread`` theirs; ``second`` the next side's score;
    ``scores`` every side's best, by side."""

    outcome: Outcome
    side: str | None
    score: int
    second: int
    matched: str | None
    spread: float
    threshold: int
    scores: Mapping[str, int] = field(default_factory=dict)
    note: str | None = None

    @property
    def sides(self) -> tuple[str, ...]:
        """The sides at or over the threshold."""
        return tuple(s for s, n in self.scores.items() if n >= self.threshold)


def tie_view(probe: Features, references: Sequence[Reference], threshold: int = TIE_INLIERS) -> Tie:
    """The side ``probe`` shows, if one side's photos match it at ``threshold`` and no other
    side's do (module doc). The result does not depend on the references' order."""
    ordered = sorted(references, key=lambda r: (r.side, r.key))
    best: dict[str, tuple[Match, str]] = {}
    for ref in ordered:
        found = match(probe, ref.features)
        held = best.get(ref.side)
        if held is None or found.score > held[0].score:
            best[ref.side] = (found, ref.key)
    scores = {side: m.score for side, (m, _) in best.items()}
    ranked = sorted(best.items(), key=lambda kv: (-kv[1][0].score, kv[0]))
    if not ranked:
        return Tie("refused", None, 0, 0, None, 0.0, threshold, scores)
    side, (top, key) = ranked[0]
    second = ranked[1][1][0].score if len(ranked) > 1 else 0
    if top.score < threshold:
        return Tie("refused", None, top.score, second, key, top.spread, threshold, scores)
    if second >= threshold:
        return Tie("two_sides", None, top.score, second, key, top.spread, threshold, scores)
    return Tie("tied", side, top.score, second, key, top.spread, threshold, scores)


def tie_photos(
    probes: Mapping[str, bytes | None],
    references: Sequence[tuple[str, str, bytes | None]],
    threshold: int = TIE_INLIERS,
) -> dict[str, Tie]:
    """:func:`tie_view` for each photo file in ``probes`` (by key) against ``references``
    (key, side, file). A reference whose file is missing or unreadable is left out; a probe
    whose file is is refused with a note. CPU work: call it on a thread."""
    refs: list[Reference] = []
    for key, side, data in references:
        if data is None:
            continue
        try:
            refs.append(Reference(key, side, view_features(data)))
        except ImageRejected:
            continue
    out: dict[str, Tie] = {}
    for key, data in probes.items():
        if not refs:
            out[key] = Tie(
                "refused",
                None,
                0,
                0,
                None,
                0.0,
                threshold,
                {},
                "no photo of a group named for a side could be read",
            )
            continue
        try:
            features = None if data is None else view_features(data)
        except ImageRejected:
            features = None
        if features is None:
            out[key] = Tie(
                "refused", None, 0, 0, None, 0.0, threshold, {}, "the photo could not be read"
            )
            continue
        out[key] = tie_view(features, refs, threshold)
    return out


__all__ = [
    "FEATURES",
    "MAX_SIDE",
    "MIN_SPREAD",
    "RATIO",
    "REPROJECTION_PX",
    "SEED",
    "TIE_INLIERS",
    "Features",
    "Match",
    "Reference",
    "Tie",
    "image_features",
    "inliers",
    "match",
    "tie_photos",
    "tie_view",
    "view_features",
]
