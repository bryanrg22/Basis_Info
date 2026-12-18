"""``python -m evals.tie_untied_views``: tie an outside photo whose group is named for no side to
the side it shows, by image matching against the photos named for a side (EVAL_REPORT 192).

Section 191 counts windows and doors per side from the photo groups named for a side; a group
named for a thing ("Parking Lot") adds nothing and is flagged (``site:COUNT_UNTIED_VIEWS``).
This harness hides each photo's name and asks every candidate which side it shows, matching
it against the other photos of the same house whose names say a side.

**The candidates** (all local, free, on the CPU; no model call):

* ``sift_h``: RootSIFT, mutual ratio-test matches, inliers of one homography by MAGSAC++.
* ``sift_h_spread``: ``sift_h`` counted only when the inliers' convex hull covers 2 % of the
  photo (not one small object): the product's :mod:`basis.vision.view_tie`.
* ``sift_f``: the same matches, inliers of a fundamental matrix (any rigid scene, not one
  plane), the verification of section 16.3's overlap test.
* ``orb_h``: ORB (binary, about four times faster to extract), Hamming ratio-test matches, the
  homography.
* ``global``: one vector per photo, cosine similarity: HSV colour histograms on a 2 x 2 grid
  and gradient-orientation histograms on a 4 x 4 grid (a GIST-like descriptor, Oliva and
  Torralba 2001). Learned embeddings (DINOv2, CLIP) are not on the machine; their weights need
  a download (192.2).
* ``combined``: ``sift_h_spread`` at a lower threshold, tied only when the global descriptor's best
  side is the same side.

**The decision** (every candidate): a side's score is its best reference photo's; the photo is
tied when one side reaches the threshold and no other does (``two_sides`` when two do: a
corner view, not counted; ``refused`` when none does: today's flag).

**Truth** (private, ``labels/untied_views_v1.json``): every photo's sides read from the
pictures (two for a corner view, none for a sign or another building, unknown for a
close-up). Development: the HABS houses mo1857 and ga0157 (13 photos). Held out: the client
study's 13 outside photos, scored once with the thresholds chosen on development. Across
houses: every photo of one house matched against another house's named photos, where any tie
is wrong. Inside: the client's inside photos in different rooms, pairs at the threshold being
false matches (the doppelganger stress test of section 16.3).

**Choosing the threshold** (on development only): of the thresholds with no wrong tie (inside
a house or across houses), those with the most right ties; the longest unbroken run of them,
and its middle, rounded down.

Usage (from ``backEnd/``)::

    python -m evals.tie_untied_views --dry-run          # synthetic photos (CI)
    python -m evals.tie_untied_views --labels $BASIS_EVAL_DATA_DIR/labels/untied_views_v1.json \\
        --out $BASIS_EVAL_DATA_DIR/verification/tie_untied_views/v1/run_<date>
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import cv2
import numpy as np
import numpy.typing as npt
from PIL import Image, ImageOps

from basis.vision import view_tie as vt
from evals import record

COMPONENT: Final = "tie_untied_views"
VERSION: Final = "v1"
METHODS: Final[tuple[str, ...]] = (
    "sift_h",
    "sift_h_spread",
    "sift_f",
    "orb_h",
    "global",
    "combined",
)
# Global descriptor: the best side must lead the second by this much cosine to tie.
GLOBAL_MARGIN: Final = 0.02
# Thresholds swept: inliers for the local candidates, cosine for the global one.
INLIER_GRID: Final[tuple[int, ...]] = tuple(range(4, 61))
COSINE_GRID: Final[tuple[float, ...]] = tuple(round(0.80 + 0.005 * i, 3) for i in range(41))


# ------------------------------------------------------------------------ the photos


@dataclass(frozen=True, slots=True)
class Photo:
    """One photo: its house (set), file, the side its name says (``None``: named for no
    side), the sides it shows (``None``: cannot be read), and the split."""

    house: str
    file: str
    name: str | None
    truth: tuple[str, ...] | None
    split: str

    @property
    def key(self) -> str:
        return f"{self.house}/{self.file}"


@dataclass(slots=True)
class Feats:
    """Every candidate's description of one photo."""

    sift: vt.Features
    orb_points: npt.NDArray[np.float32]
    orb_descriptors: npt.NDArray[np.uint8] | None
    vector: npt.NDArray[np.float32]
    seconds: dict[str, float] = field(default_factory=dict)


def load_rgb(path: Path, crop: Sequence[float] | None) -> Image.Image:
    with Image.open(path) as raw:
        image = (ImageOps.exif_transpose(raw) or raw).convert("RGB")
    if crop:
        w, h = image.size
        image = image.crop((int(crop[0] * w), int(crop[1] * h), int(crop[2] * w), int(crop[3] * h)))
    return image


def global_vector(rgb: npt.NDArray[np.uint8]) -> npt.NDArray[np.float32]:
    """HSV colour histograms (8 x 4 x 4) on a 2 x 2 grid and gradient-orientation histograms
    (8 bins, magnitude-weighted) on a 4 x 4 grid, each normalised, square-rooted (Hellinger),
    the whole L2-normalised."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    h, w = gray.shape
    parts: list[npt.NDArray[np.float64]] = []
    for i in range(2):
        for j in range(2):
            cell = hsv[i * h // 2 : (i + 1) * h // 2, j * w // 2 : (j + 1) * w // 2]
            hist = cv2.calcHist([cell], [0, 1, 2], None, [8, 4, 4], [0, 180, 0, 256, 0, 256])
            flat = hist.ravel().astype(np.float64)
            parts.append(flat / (flat.sum() + 1e-9))
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    mag, ang = cv2.cartToPolar(gx, gy, angleInDegrees=True)
    ang = ang % 180
    for i in range(4):
        for j in range(4):
            rows = slice(i * h // 4, (i + 1) * h // 4)
            cols = slice(j * w // 4, (j + 1) * w // 4)
            hist, _ = np.histogram(ang[rows, cols], bins=8, range=(0, 180), weights=mag[rows, cols])
            parts.append(hist / (hist.sum() + 1e-9))
    v = np.sqrt(np.concatenate(parts))
    return (v / (np.linalg.norm(v) + 1e-9)).astype(np.float32)


def describe(image: Image.Image) -> Feats:
    t0 = time.perf_counter()
    sift = vt.image_features(image)
    t1 = time.perf_counter()
    small = image.copy()
    small.thumbnail((vt.MAX_SIDE, vt.MAX_SIDE), Image.Resampling.LANCZOS)
    rgb = np.asarray(small, dtype=np.uint8)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    t2 = time.perf_counter()
    orb = cv2.ORB.create(nfeatures=vt.FEATURES)
    kps, des = orb.detectAndCompute(gray, None)
    t3 = time.perf_counter()
    vector = global_vector(rgb)
    t4 = time.perf_counter()
    return Feats(
        sift,
        np.asarray([k.pt for k in kps], dtype=np.float32).reshape(-1, 2),
        None if des is None else np.asarray(des, dtype=np.uint8),
        vector,
        {"sift_ms": (t1 - t0) * 1e3, "orb_ms": (t3 - t2) * 1e3, "global_ms": (t4 - t3) * 1e3},
    )


# ------------------------------------------------------------------------ pair scores


def _mutual(a: npt.NDArray[Any], b: npt.NDArray[Any], norm: int) -> list[tuple[int, int]]:
    matcher = cv2.BFMatcher(norm)
    forward = matcher.knnMatch(a, b, k=2)
    backward = matcher.knnMatch(b, a, k=1)
    nearest = {p[0].queryIdx: p[0].trainIdx for p in backward if p}
    return [
        (p[0].queryIdx, p[0].trainIdx)
        for p in forward
        if len(p) == 2
        and p[0].distance < vt.RATIO * p[1].distance
        and nearest.get(p[0].trainIdx) == p[0].queryIdx
    ]


def fundamental_inliers(probe: vt.Features, ref: vt.Features) -> int:
    """``sift_f``: the same matches as the product, a fundamental matrix by MAGSAC++ (1.5 px)."""
    if probe.count < vt.MIN_MATCHES or ref.count < vt.MIN_MATCHES:
        return 0
    pairs = _mutual(probe.descriptors, ref.descriptors, cv2.NORM_L2)
    if len(pairs) < vt.MIN_MATCHES:
        return 0
    a = probe.points[[i for i, _ in pairs]]
    b = ref.points[[j for _, j in pairs]]
    scale = max(probe.size) / vt.MAX_SIDE
    cv2.setRNGSeed(vt.SEED)
    _, mask = cv2.findFundamentalMat(a, b, cv2.USAC_MAGSAC, 1.5 * scale, 0.999, 5000)
    return 0 if mask is None else int(mask.sum())


def orb_inliers(probe: Feats, ref: Feats, size: tuple[int, int]) -> int:
    if (
        probe.orb_descriptors is None
        or ref.orb_descriptors is None
        or len(probe.orb_descriptors) < vt.MIN_MATCHES
        or len(ref.orb_descriptors) < vt.MIN_MATCHES
    ):
        return 0
    pairs = _mutual(probe.orb_descriptors, ref.orb_descriptors, cv2.NORM_HAMMING)
    if len(pairs) < vt.MIN_MATCHES:
        return 0
    a = probe.orb_points[[i for i, _ in pairs]]
    b = ref.orb_points[[j for _, j in pairs]]
    scale = max(size) / vt.MAX_SIDE
    cv2.setRNGSeed(vt.SEED)
    _, mask = cv2.findHomography(
        a, b, cv2.USAC_MAGSAC, vt.REPROJECTION_PX * scale, maxIters=5000, confidence=0.999
    )
    return 0 if mask is None else int(mask.sum())


@dataclass(frozen=True, slots=True)
class PairScore:
    sift_h: int
    spread: float
    sift_f: int
    orb_h: int
    cosine: float
    ms: Mapping[str, float]


def score_pair(probe: Feats, ref: Feats) -> PairScore:
    t0 = time.perf_counter()
    m = vt.match(probe.sift, ref.sift)
    t1 = time.perf_counter()
    f = fundamental_inliers(probe.sift, ref.sift)
    t2 = time.perf_counter()
    o = orb_inliers(probe, ref, probe.sift.size)
    t3 = time.perf_counter()
    c = float(probe.vector @ ref.vector)
    t4 = time.perf_counter()
    return PairScore(
        m.inliers,
        m.spread,
        f,
        o,
        c,
        {
            "sift_h": (t1 - t0) * 1e3,
            "sift_f": (t2 - t1) * 1e3,
            "orb_h": (t3 - t2) * 1e3,
            "global": (t4 - t3) * 1e3,
        },
    )


# ------------------------------------------------------------------------ decisions


@dataclass(frozen=True, slots=True)
class Trial:
    """One probe against one house's named photos: each reference's side and pair score."""

    kind: str  # "within" (the probe's own house) or "across" (another house: no true side)
    probe: Photo
    refs: tuple[tuple[Photo, PairScore], ...]

    @property
    def truth(self) -> tuple[str, ...] | None:
        return self.probe.truth if self.kind == "within" else ()

    @property
    def possible(self) -> bool:
        """A right tie exists: the probe shows one side and a reference names it."""
        t = self.truth
        return t is not None and len(t) == 1 and any(r.name == t[0] for r, _ in self.refs)


def side_scores(trial: Trial, value: Callable[[PairScore], float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for ref, score in trial.refs:
        side = str(ref.name)
        out[side] = max(out.get(side, float("-inf")), value(score))
    return out


def decide_local(scores: Mapping[str, float], t: float) -> tuple[str, str | None]:
    passing = sorted(s for s, n in scores.items() if n >= t)
    if not passing:
        return "refused", None
    if len(passing) > 1:
        return "two_sides", None
    return "tied", passing[0]


def decide_global(scores: Mapping[str, float], t: float) -> tuple[str, str | None]:
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked or ranked[0][1] < t:
        return "refused", None
    second = ranked[1][1] if len(ranked) > 1 else float("-inf")
    if ranked[0][1] - second < GLOBAL_MARGIN:
        return "two_sides" if second >= t else "refused", None
    return "tied", ranked[0][0]


VALUE: Final[Mapping[str, Callable[[PairScore], float]]] = {
    "sift_h": lambda s: s.sift_h,
    "sift_h_spread": lambda s: s.sift_h if s.spread >= vt.MIN_SPREAD else 0,
    "sift_f": lambda s: s.sift_f,
    "orb_h": lambda s: s.orb_h,
    "global": lambda s: s.cosine,
}


def decide(method: str, trial: Trial, t: float) -> tuple[str, str | None]:
    if method == "global":
        return decide_global(side_scores(trial, VALUE["global"]), t)
    if method == "combined":
        outcome, side = decide_local(side_scores(trial, VALUE["sift_h_spread"]), t)
        if outcome != "tied":
            return outcome, side
        cos = side_scores(trial, VALUE["global"])
        best = sorted(cos.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        return ("tied", side) if best == side else ("refused", None)
    return decide_local(side_scores(trial, VALUE[method]), t)


def grade(trial: Trial, outcome: str, side: str | None) -> str:
    """``right``, ``wrong``, ``tied_unknown`` (a close-up whose side cannot be read),
    ``two_sides`` or ``refused``."""
    if outcome != "tied":
        return outcome
    truth = trial.truth
    if truth is None:
        return "tied_unknown"
    return "right" if tuple(truth) == (side,) else "wrong"


@dataclass(slots=True)
class Tally:
    right: int = 0
    wrong: int = 0
    tied_unknown: int = 0
    two_sides: int = 0
    refused: int = 0
    possible: int = 0
    trials: int = 0
    wrong_cases: list[str] = field(default_factory=list)
    right_cases: list[str] = field(default_factory=list)

    def add(self, trial: Trial, g: str, side: str | None) -> None:
        self.trials += 1
        self.possible += trial.possible
        setattr(self, g, getattr(self, g) + 1)
        label = f"{trial.kind}:{trial.probe.key}->{side}"
        if g == "wrong":
            self.wrong_cases.append(label)
        if g == "right":
            self.right_cases.append(label)


def tally(method: str, trials: Iterable[Trial], t: float) -> Tally:
    out = Tally()
    for trial in trials:
        outcome, side = decide(method, trial, t)
        out.add(trial, grade(trial, outcome, side), side)
    return out


def grid(method: str) -> tuple[float, ...]:
    return COSINE_GRID if method == "global" else tuple(float(t) for t in INLIER_GRID)


def choose(method: str, dev: Sequence[Trial]) -> dict[str, Any]:
    """The threshold from development trials (module doc): of the thresholds with no wrong tie,
    those with the most right ties; the longest unbroken run of them in the grid (a low
    threshold can be safe by calling a corner two sides while the next ones tie it wrongly),
    and the middle of that run (rounded down for inliers)."""
    sweep = [(t, tally(method, dev, t)) for t in grid(method)]
    safe = [s.wrong == 0 for _, s in sweep]
    if not any(safe):
        return {"threshold": None, "why": "every threshold swept ties a development photo wrongly"}
    best = max(s.right for (_, s), ok in zip(sweep, safe, strict=True) if ok)
    runs: list[list[float]] = []
    current: list[float] = []
    for (t, s), ok in zip(sweep, safe, strict=True):
        if ok and s.right == best:
            current.append(t)
        else:
            if current:
                runs.append(current)
            current = []
    if current:
        runs.append(current)
    run = max(runs, key=len)  # the first of the longest
    low, high = run[0], run[-1]
    if method == "global":
        pick = round((low + high) / 2, 3)
    else:
        pick = float(int((low + high) // 2))
    return {
        "threshold": pick,
        "safe_from": low,
        "safe_to": high,
        "dev_right": best,
        "runs": [[r[0], r[-1]] for r in runs],
    }


# ------------------------------------------------------------------------ labels and trials


@dataclass(slots=True)
class Corpus:
    photos: list[Photo]
    feats: dict[str, Feats]
    scores: dict[tuple[str, str], PairScore]  # (probe key, reference key)

    def named(self, house: str) -> list[Photo]:
        return [p for p in self.photos if p.house == house and p.name is not None]

    def trials(self, split: str | None = None) -> list[Trial]:
        """Every probe of the split against its own house's other named photos (within) and
        against every other house's named photos (across)."""
        out: list[Trial] = []
        houses = sorted({p.house for p in self.photos})
        for probe in self.photos:
            if split is not None and probe.split != split:
                continue
            own = [r for r in self.named(probe.house) if r.key != probe.key]
            if own:
                out.append(Trial("within", probe, self._refs(probe, own)))
            for house in houses:
                other = self.named(house)
                if house == probe.house or not other:
                    continue
                if split == "dev" and other[0].split != "dev":
                    continue  # development never sees a held-out photo
                out.append(Trial("across", probe, self._refs(probe, other)))
        return out

    def _refs(self, probe: Photo, refs: Sequence[Photo]) -> tuple[tuple[Photo, PairScore], ...]:
        return tuple((r, self.scores[(probe.key, r.key)]) for r in refs)


def read_labels(path: Path, root: Path) -> tuple[list[Photo], dict[str, tuple[Path, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    photos: list[Photo] = []
    where: dict[str, tuple[Path, Any]] = {}
    for house, spec in sorted(data["sets"].items()):
        for file, label in sorted(spec["photos"].items()):
            truth = label.get("truth")
            photo = Photo(
                house,
                file,
                label.get("name"),
                None if truth is None else tuple(truth),
                str(spec["split"]),
            )
            photos.append(photo)
            where[photo.key] = (root / spec["root"] / file, spec.get("crop"))
    return photos, where


def build(photos: list[Photo], images: Mapping[str, Image.Image]) -> Corpus:
    feats = {p.key: describe(images[p.key]) for p in photos}
    scores: dict[tuple[str, str], PairScore] = {}
    named = [p for p in photos if p.name is not None]
    for probe in photos:
        for ref in named:
            if ref.key != probe.key:
                scores[(probe.key, ref.key)] = score_pair(feats[probe.key], feats[ref.key])
    return Corpus(photos, feats, scores)


def interior_pairs(rooms_label: Path, root: Path, threshold: int) -> dict[str, Any]:
    """The client's inside photos: every pair in different engineer rooms matched both ways.
    A pair at ``threshold`` is a view through a doorway into the next room or a false match
    (each is opened, 192.6); a pair on different floors (no stair in either) can only be a
    false match."""
    data = json.loads(rooms_label.read_text(encoding="utf-8"))
    items = [i for i in data["items"] if i.get("room_type") != "exterior"]
    feats = {}
    for item in items:
        feats[item["file"]] = vt.image_features(load_rgb(root / item["file"], None))
    rows = []
    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            if a["engineer_label"] == b["engineer_label"]:
                continue
            ab = vt.match(feats[a["file"]], feats[b["file"]])
            ba = vt.match(feats[b["file"]], feats[a["file"]])
            h = max(ab.inliers, ba.inliers)
            hs_ = max(ab.score, ba.score)
            f = max(
                fundamental_inliers(feats[a["file"]], feats[b["file"]]),
                fundamental_inliers(feats[b["file"]], feats[a["file"]]),
            )
            rows.append(
                {
                    "a": a["file"],
                    "b": b["file"],
                    "sift_h": h,
                    "sift_h_spread": hs_,
                    "spread": round(max(ab.spread, ba.spread), 4),
                    "sift_f": f,
                    "floors_differ": a.get("floor") != b.get("floor")
                    and "stairs" not in (a.get("room_type"), b.get("room_type")),
                }
            )
    hs = sorted(r["sift_h"] for r in rows)
    fs = sorted(r["sift_f"] for r in rows)
    return {
        "photos": len(items),
        "pairs": len(rows),
        "sift_h_at_threshold": sum(1 for r in rows if r["sift_h"] >= threshold),
        "sift_h_spread_at_threshold": sum(1 for r in rows if r["sift_h_spread"] >= threshold),
        "floors_differ_pairs": sum(1 for r in rows if r["floors_differ"]),
        "floors_differ_max": {
            k: max((r[k] for r in rows if r["floors_differ"]), default=0)
            for k in ("sift_h", "sift_h_spread", "sift_f")
        },
        "sift_h_max": hs[-1] if hs else 0,
        "sift_h_p99": hs[int(0.99 * (len(hs) - 1))] if hs else 0,
        "sift_f_max": fs[-1] if fs else 0,
        "sift_f_p99": fs[int(0.99 * (len(fs) - 1))] if fs else 0,
        "top": sorted(rows, key=lambda r: -r["sift_h"])[:8],
        "top_f": sorted(rows, key=lambda r: -r["sift_f"])[:8],
    }


# ------------------------------------------------------------------------ tables


def table(corpus: Corpus, chosen: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for split in ("dev", "held_out"):
        trials = corpus.trials(split)
        for method in METHODS:
            pick = chosen[method].get("threshold")
            if pick is None:
                continue
            for kind in ("within", "across"):
                sub = [t for t in trials if t.kind == kind]
                s = tally(method, sub, pick)
                out.append(
                    {
                        "split": split,
                        "method": method,
                        "kind": kind,
                        "threshold": pick,
                        "trials": s.trials,
                        "possible": s.possible,
                        "right": s.right,
                        "wrong": s.wrong,
                        "tied_unknown": s.tied_unknown,
                        "two_sides": s.two_sides,
                        "refused": s.refused,
                        "wrong_cases": s.wrong_cases,
                        "right_cases": s.right_cases,
                    }
                )
    return out


def sweep_rows(corpus: Corpus, method: str) -> list[dict[str, Any]]:
    rows = []
    for split in ("dev", "held_out"):
        trials = corpus.trials(split)
        for t in grid(method):
            s = tally(method, trials, t)
            rows.append(
                {
                    "split": split,
                    "threshold": t,
                    "right": s.right,
                    "wrong": s.wrong,
                    "tied_unknown": s.tied_unknown,
                    "two_sides": s.two_sides,
                    "refused": s.refused,
                }
            )
    return rows


def timings(corpus: Corpus) -> dict[str, float]:
    feats = list(corpus.feats.values())
    pairs = list(corpus.scores.values())
    out = {k: statistics.median(f.seconds[k] for f in feats) for k in feats[0].seconds}
    for method in ("sift_h", "sift_f", "orb_h", "global"):
        out[f"pair_{method}_ms"] = statistics.median(p.ms[method] for p in pairs)
    return out


def markdown(doc: Mapping[str, Any]) -> str:
    lines = [
        "| Split | Candidate | Trials | Threshold | Right | Wrong | Tied, side unknown | "
        "Two sides | Refused | Right tie possible |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in doc["table"]:
        lines.append(
            f"| {r['split']} {r['kind']} | {r['method']} | {r['trials']} | {r['threshold']:g} | "
            f"{r['right']} | {r['wrong']} | {r['tied_unknown']} | {r['two_sides']} | "
            f"{r['refused']} | {r['possible']} |"
        )
    lines.append("")
    lines.append("Thresholds chosen on development: " + json.dumps(doc["chosen"]))
    if doc.get("timings"):
        lines.append(
            "Median ms: " + json.dumps({k: round(v, 2) for k, v in doc["timings"].items()})
        )
    if doc.get("interior"):
        i = doc["interior"]
        lines.append(
            f"Inside pairs in different rooms: {i['pairs']}; at the threshold: sift_h "
            f"{i['sift_h_at_threshold']}, sift_h_spread {i['sift_h_spread_at_threshold']}; "
            f"sift_h max {i['sift_h_max']} (sift_f max {i['sift_f_max']})"
        )
    return "\n".join(lines)


def run_corpus(corpus: Corpus) -> dict[str, Any]:
    dev = corpus.trials("dev")
    chosen = {m: choose(m, dev) for m in METHODS}
    return {
        "chosen": chosen,
        "table": table(corpus, chosen),
        "sweep": {m: sweep_rows(corpus, m) for m in METHODS},
        "pairs": [
            {
                "probe": a,
                "ref": b,
                "sift_h": s.sift_h,
                "spread": round(s.spread, 4),
                "sift_f": s.sift_f,
                "orb_h": s.orb_h,
                "cosine": round(s.cosine, 4),
            }
            for (a, b), s in sorted(corpus.scores.items())
        ],
        "timings": timings(corpus),
    }


# ------------------------------------------------------------------------ synthetic


def synthetic_wall(seed: int, size: tuple[int, int] = (640, 480)) -> Image.Image:
    """A made-up wall: random rectangles, circles and lines on a random background, distinct
    texture per seed (enough corners for SIFT)."""
    rng = np.random.default_rng(seed)
    w, h = size
    canvas = np.full((h, w, 3), rng.integers(60, 200, 3), dtype=np.uint8)
    for _ in range(160):
        colour = tuple(int(c) for c in rng.integers(0, 255, 3))
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        kind = int(rng.integers(0, 3))
        if kind == 0:
            cv2.rectangle(
                canvas,
                (x, y),
                (x + int(rng.integers(8, 60)), y + int(rng.integers(8, 60))),
                colour,
                -1,
            )
        elif kind == 1:
            cv2.circle(canvas, (x, y), int(rng.integers(4, 30)), colour, -1)
        else:
            cv2.line(canvas, (x, y), (int(rng.integers(0, w)), int(rng.integers(0, h))), colour, 3)
    return Image.fromarray(canvas)


def warped(image: Image.Image, seed: int, shift: float = 0.08) -> Image.Image:
    """The same wall from another place: a perspective warp of its corners by up to
    ``shift`` of the size, and some noise."""
    rng = np.random.default_rng(seed)
    a = np.asarray(image)
    h, w = a.shape[:2]
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    jitter = rng.uniform(-shift, shift, (4, 2)) * np.array([w, h], dtype=np.float64)
    dst = (src + jitter).astype(np.float32)
    m = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(a, m, (w, h), borderMode=cv2.BORDER_REFLECT)
    noise = rng.normal(0, 4, out.shape)
    return Image.fromarray(np.clip(out + noise, 0, 255).astype(np.uint8))


def side_by_side(left: Image.Image, right: Image.Image) -> Image.Image:
    """A corner view: the left half of one wall beside the right half of another."""
    w, h = left.size
    out = Image.new("RGB", (w, h))
    out.paste(left.crop((0, 0, w // 2, h)), (0, 0))
    out.paste(right.crop((w // 2, 0, w, h)), (w // 2, 0))
    return out


def synthetic() -> tuple[list[Photo], dict[str, Image.Image]]:
    """Two made-up houses. ``dev``: walls front (2 photos), left, right named; a parking
    photo of the left wall, a corner of front and right, and a photo of nothing on the house.
    ``held_out``: a front, a rear and an untied photo of the rear."""
    walls = {s: synthetic_wall(n) for n, s in enumerate(("front", "left", "right", "rear"))}
    other = synthetic_wall(99)
    photos = [
        Photo("dev", "front1", "front", ("front",), "dev"),
        Photo("dev", "front2", "front", ("front",), "dev"),
        Photo("dev", "left", "left", ("left",), "dev"),
        Photo("dev", "right", "right", ("right",), "dev"),
        Photo("dev", "parking", None, ("left",), "dev"),
        Photo("dev", "corner", None, ("front", "right"), "dev"),
        Photo("dev", "shed", None, (), "dev"),
        Photo("held", "front", "front", ("front",), "held_out"),
        Photo("held", "rear", "rear", ("rear",), "held_out"),
        Photo("held", "untied", None, ("rear",), "held_out"),
    ]
    held_walls = {s: synthetic_wall(50 + n) for n, s in enumerate(("front", "rear"))}
    images = {
        "dev/front1": walls["front"],
        "dev/front2": warped(walls["front"], 1),
        "dev/left": walls["left"],
        "dev/right": walls["right"],
        "dev/parking": warped(walls["left"], 2),
        "dev/corner": side_by_side(warped(walls["front"], 3), warped(walls["right"], 4)),
        "dev/shed": other,
        "held/front": held_walls["front"],
        "held/rear": held_walls["rear"],
        "held/untied": warped(held_walls["rear"], 5),
    }
    return photos, images


# ------------------------------------------------------------------------ command


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.tie_untied_views", description=__doc__)
    p.add_argument("--out", type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--labels", type=Path, help="labels/untied_views_v<n>.json")
    p.add_argument("--rooms", type=Path, help="labels/photo_rooms_v1.json (inside stress test)")
    p.add_argument("--data", type=Path, help="the eval data directory (BASIS_EVAL_DATA_DIR)")
    return p.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    if args.dry_run:
        photos, images = synthetic()
        doc = run_corpus(build(photos, images))
        print(markdown(doc))
        return 0
    if args.data is None and os.environ.get("BASIS_EVAL_DATA_DIR"):
        args.data = Path(os.environ["BASIS_EVAL_DATA_DIR"])
    if args.out is None or args.labels is None or args.data is None:
        print("give --labels, --data and --out, or --dry-run", file=sys.stderr)
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rec.dataset(args.labels)
    photos, where = read_labels(args.labels, args.data)
    images = {key: load_rgb(path, crop) for key, (path, crop) in where.items()}
    corpus = build(photos, images)
    doc = run_corpus(corpus)
    pick = doc["chosen"]["sift_h_spread"].get("threshold")
    if args.rooms is not None and pick is not None:
        rec.dataset(args.rooms)
        doc["interior"] = interior_pairs(args.rooms, args.data / "inputs" / "photos", int(pick))
    for row in doc["table"]:
        rec.case(
            f"{row['split']}/{row['kind']}/{row['method']}",
            "passed" if row["wrong"] == 0 else "failed",
            kind="tie",
            detail={k: row[k] for k in ("threshold", "right", "wrong", "refused", "two_sides")},
        )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "tie_untied_views.json").write_text(
        json.dumps(doc, indent=1) + "\n", encoding="utf-8"
    )
    md = markdown(doc)
    (args.out / "tie_untied_views.md").write_text(md + "\n", encoding="utf-8")
    print(md)
    rec.finish({"photos": len(photos), "pairs": len(corpus.scores)})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
