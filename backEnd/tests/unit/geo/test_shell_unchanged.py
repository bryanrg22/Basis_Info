"""The outline harness changed nothing production computes: the shell record
(:func:`basis.geo.shell.as_record` of :func:`basis.geo.shell.derive`) is the one the code before
it (commit b5d30f3f, main) gave, on synthetic houses here and, where the private cache is
present, on the cached HABS houses of EVAL_REPORT 105.

Two checks, because a digest of floating-point numbers is only the same on the machine that
made it (CI's Linux gave four other digests for the synthetic houses, 2026-12-14: the last
digits of a fitted plane depend on the processor and the linear-algebra library):

* everywhere, every value of the synthetic records against ``shell_unchanged_records.json``:
  keys, counts, text and whole numbers exactly, decimals to one part in a thousand million;
* on the machine the digests were pinned on (macOS, arm64), byte for byte by sha256.

The pinned digests were printed by :func:`digests` run on b5d30f3f's ``basis`` package (``git
archive b5d30f3f backEnd/basis`` first on ``PYTHONPATH``), then by the same function on this
branch: equal. The records file was written by :func:`synthetic_records` on that machine, where
their digests are the pinned ones (the test below holds the file to them)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import sys
from pathlib import Path
from typing import Any

import pytest

from basis.geo import shell

from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points

SYNTHETIC = {
    "gable_class6": dict(roof="gable", density=6.0),
    "hip_class6": dict(roof="hip", density=4.0, seed=3),
    "hip_own": dict(roof="hip", density=6.0, roof_class=1, seed=5),
    "flat_own": dict(roof="flat", density=3.4, roof_class=1, seed=7),
}
PINNED_SYNTHETIC = {
    "gable_class6": "b8e18f76b983cfb6f5b42843fe9a9d55351688a570cb939cc3675df595b401c3",
    "hip_class6": "48c869b73286d9fc3b1ece138b4038dbeb954ab5baf3180a97faf6e00bf9d337",
    "hip_own": "01f998379057112d64d3eb93a9f2faaf1dbdbae63906fcaeda9876d0a5186dfc",
    "flat_own": "7ce17aad9fe6cf6a65c77b2e99d0f6a53de22164bfaa50cbdb17bd931f835d67",
}
HABS = ("ga0157", "il0491", "mo1222", "mo1223", "mo1224", "mo1857", "va1914", "la0726")
PINNED_HABS = {
    "ga0157": "803745e5cee122119867a2433fead1d61d2b6289802d5ab643993fc18cbdac40",
    "il0491": "a785b8e4bd32c27ea9fc1a670de86a5c9a2f4860fe322f9aadceb2e8e0d1e3ef",
    "mo1222": "316f45aa1c603c6d8ee0067f39b32a305d02227a3ad36b3b3ca42bd40d995186",
    "mo1223": "3c542d52b4312fbbdaa4418fd6fdc3c990d3b17b58d89d8cc4c48c435589acd2",
    "mo1224": "c6d1f74c0df34e83005c87c9974e0b62eae2f79662ffe0ebe27cad63d97fa8c6",
    "mo1857": "af719f051624ac6f6596078d0814694cd92a3896ed2ea557870954d982e2de1d",
    "va1914": "17b9b21dfe16d9edba4d6bff9dbadc7207eb9bcb7c6e08a74bb7be8438ca2906",
    "la0726": "e62fbd23526901c6a1d8c5edc61c0e6224f05fdc90d1f82dcdb860507ab08eb9",
}


RECORDS = Path(__file__).with_name("shell_unchanged_records.json")
PINNED_ON = sys.platform == "darwin" and platform.machine() == "arm64"
TOLERANCE = 1e-9


def record_digest(record: Any) -> str:
    text = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def digest(s: shell.Shell) -> str:
    return record_digest(shell.as_record(s))


def synthetic_records() -> dict[str, Any]:
    return {
        name: shell.as_record(shell.derive(points(cloud(**kw)), LON, LAT, box_m(40)))  # type: ignore[arg-type]
        for name, kw in SYNTHETIC.items()
    }


def synthetic_digests() -> dict[str, str]:
    return {name: record_digest(record) for name, record in synthetic_records().items()}


def differences(got: Any, want: Any, at: str = "") -> list[str]:
    """Where two records differ: structure, text and whole numbers exactly, decimals to
    ``TOLERANCE`` (relative, and absolute for values near zero)."""
    if isinstance(want, dict) and isinstance(got, dict):
        if sorted(got) != sorted(want):
            return [f"{at}: keys {sorted(got)} for {sorted(want)}"]
        return [d for k in sorted(want) for d in differences(got[k], want[k], f"{at}.{k}")]
    if isinstance(want, list) and isinstance(got, list):
        if len(got) != len(want):
            return [f"{at}: {len(got)} items for {len(want)}"]
        return [d for i, w in enumerate(want) for d in differences(got[i], w, f"{at}[{i}]")]
    if isinstance(want, float) and isinstance(got, float):
        if math.isclose(got, want, rel_tol=TOLERANCE, abs_tol=TOLERANCE):
            return []
        return [f"{at}: {got!r} for {want!r}"]
    if type(got) is not type(want) or got != want:
        return [f"{at}: {got!r} for {want!r}"]
    return []


def habs_digests(geo: Path) -> dict[str, str]:
    from evals import measure_points
    from evals import measure_truth as mt
    from evals.measure_eval import mercator_box

    out = {}
    houses = {h.id: h for h in mt.load_all()}
    for hid in HABS:
        folder = geo / hid
        if not (folder / "points.npz").is_file():
            continue
        meta = json.loads((folder / "points.json").read_text(encoding="utf-8"))
        h = houses[hid]
        s = shell.derive(
            measure_points.load_points(folder),
            h.location.lon,
            h.location.lat,
            mercator_box(meta["box_lonlat"]),
        )
        out[hid] = digest(s)
    return out


def digests() -> dict[str, str]:
    got = synthetic_digests()
    data = os.environ.get("BASIS_EVAL_DATA_DIR")
    if data:
        got.update(habs_digests(Path(data) / "measure_truth" / "geo"))
    return got


def test_the_shell_record_is_unchanged_on_synthetic_houses() -> None:
    want = json.loads(RECORDS.read_text(encoding="utf-8"))
    got = json.loads(json.dumps(synthetic_records()))
    assert sorted(got) == sorted(want) == sorted(SYNTHETIC)
    assert [d for name in sorted(want) for d in differences(got[name], want[name], name)] == []


def test_the_records_file_is_the_one_the_digests_were_pinned_on() -> None:
    want = json.loads(RECORDS.read_text(encoding="utf-8"))
    assert {name: record_digest(record) for name, record in want.items()} == PINNED_SYNTHETIC


def test_the_shell_record_is_byte_identical_where_it_was_pinned() -> None:
    if not PINNED_ON:
        pytest.skip("the digests were pinned on macOS arm64; decimals are compared elsewhere")
    assert synthetic_digests() == PINNED_SYNTHETIC


@pytest.mark.parametrize(
    ("got", "want", "found"),
    [
        ({"a": 1.0}, {"a": 1.0 + 1e-12}, 0),
        ({"a": 1.0}, {"a": 1.0 + 1e-6}, 1),
        ({"a": 0.0}, {"a": 1e-12}, 0),
        ({"a": 1}, {"a": 1.0}, 1),
        ({"a": 2}, {"a": 3}, 1),
        ({"a": [1.0, 2.0]}, {"a": [1.0]}, 1),
        ({"a": 1.0}, {"b": 1.0}, 1),
        ({"a": None}, {"a": 0.0}, 1),
        ({"a": "eave"}, {"a": "ridge"}, 1),
        ({"a": [{"b": 1.0}, {"b": 5.0}]}, {"a": [{"b": 1.0}, {"b": 5.1}]}, 1),
        ({"a": True}, {"a": 1}, 1),
    ],
)
def test_the_comparison_lets_only_the_last_digits_differ(got: Any, want: Any, found: int) -> None:
    assert len(differences(got, want)) == found


def test_the_shell_record_is_unchanged_on_the_cached_habs_houses() -> None:
    data = os.environ.get("BASIS_EVAL_DATA_DIR")
    geo = Path(data) / "measure_truth" / "geo" if data else None
    if geo is None or not (geo / "mo1222" / "points.npz").is_file():
        pytest.skip("the private HABS point cache is not here")
    got = habs_digests(geo)
    assert got == {h: PINNED_HABS[h] for h in got}
    assert len(got) >= 7
