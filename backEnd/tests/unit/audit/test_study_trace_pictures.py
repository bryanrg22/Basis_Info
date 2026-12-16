"""The trace lists the study's step pictures (EVAL_REPORT 170, ``basis.audit.study_trace``).

Synthetic rows (``tracetest_support``): ``TraceSeed.picture`` writes a ``step_pictures`` row,
saved with its file or missing with a code. What is protected (no false positive): the trace
lists exactly the rows, never a file storage holds without a row; a saved picture's file is
opened and its sha256 compared like every other file (a deleted or changed file is a gap); a
missing picture is a gap that names its code; the totals count what the rows say.
"""

from __future__ import annotations

from typing import Any

from tracetest_support import TraceSeed, clean_study, stored

from basis.api.schemas.study_trace import StudyTraceOut
from basis.audit.study_trace import KINDS, build_trace
from basis.audit.trace_files import FileRead, referenced_files
from basis.errors.codes import E


def trace(seed: TraceSeed, files: dict[str, Any] | None = None) -> dict[str, Any]:
    return build_trace(seed.rows(), files=seed.files() if files is None else files)


def pictures(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in document["entries"] if e["kind"] == "picture"]


def codes(document: dict[str, Any], group: str) -> list[str]:
    return [f["code"] for f in document[group]]


def gathered(seed: TraceSeed) -> Any:
    gather = seed.gather(130)
    for position, (step, label) in enumerate(
        (("pin", "01-pin"), ("all dots", "03-all-dots"), ("outline", "05-outline")), start=1
    ):
        seed.picture(
            140 + position,
            work_id=gather.id,
            step=step,
            label=label,
            position=position,
            data=f"jpeg {label}".encode(),
        )
    return gather


def test_a_study_without_pictures_reads_as_before():
    document = trace(clean_study())
    assert pictures(document) == []
    assert document["pictures"] == {"saved": 0, "missing": 0, "bytes": 0, "by_source": {}}
    assert "picture_not_saved" not in codes(document, "gaps")
    assert "picture" in KINDS


def test_every_saved_picture_is_one_entry_with_its_file_checked():
    seed = clean_study()
    gather = gathered(seed)
    document = trace(seed)
    listed = pictures(document)
    assert [e["detail"]["picture"]["label"] for e in listed] == [
        "01-pin",
        "03-all-dots",
        "05-outline",
    ]
    for entry in listed:
        assert entry["name"] == "picture.saved" and entry["status"] == "ok"
        assert entry["ids"]["gather_id"] == str(gather.id)
        [file] = entry["detail"]["files"]
        assert file["check"] == "ok" and file["role"].startswith("picture:lidar:")
        assert file["uri"] == entry["detail"]["picture"]["uri"]
    total = sum(len(f"jpeg {label}") for label in ("01-pin", "03-all-dots", "05-outline"))
    assert document["pictures"] == {
        "saved": 3,
        "missing": 0,
        "bytes": total,
        "by_source": {"lidar": {"saved": 3, "missing": 0, "bytes": total}},
    }
    # The gather itself has no step rows here (worker_steps_not_recorded); the pictures add
    # no gap of their own.
    assert not {"picture_not_saved", "file_missing", "file_hash_mismatch"} & set(
        codes(document, "gaps")
    )
    StudyTraceOut.model_validate(document)


def test_a_missing_picture_is_a_gap_that_names_its_code_and_why():
    seed = clean_study()
    gather = gathered(seed)
    seed.picture(
        150,
        work_id=gather.id,
        step="on the photo",
        label="07-on-the-photo",
        position=7,
        missing_code=E.PICTURE_INPUT_MISSING,
    )
    document = trace(seed)
    [entry] = [e for e in pictures(document) if e["name"] == "picture.missing"]
    assert entry["status"] == "error" and entry["code"] == E.PICTURE_INPUT_MISSING
    assert "files" not in entry["detail"]
    [gap] = [g for g in document["gaps"] if g["code"] == "picture_not_saved"]
    assert gap["items"][0]["reason"].startswith("lidar on the photo 07-on-the-photo")
    assert E.PICTURE_INPUT_MISSING in gap["items"][0]["reason"]
    assert "aerial was not there" in gap["items"][0]["reason"]
    assert document["pictures"]["missing"] == 1 and document["pictures"]["saved"] == 3
    StudyTraceOut.model_validate(document)


def test_a_deleted_or_changed_picture_file_is_a_gap_never_a_listed_ok():
    seed = clean_study()
    gathered(seed)
    files = seed.files()
    first, second = (e.uri for e in seed.pictures[:2])
    assert first is not None and second is not None
    files[first] = FileRead(present=False)
    files[second] = stored(b"other bytes")
    document = trace(seed, files)
    checks = {e["detail"]["picture"]["uri"]: e["detail"]["files"][0] for e in pictures(document)}
    assert checks[first]["check"] == "missing"
    assert checks[second]["check"] == "mismatch"
    assert {"file_missing", "file_hash_mismatch"} <= set(codes(document, "gaps"))


def test_a_file_in_storage_without_a_row_is_not_listed():
    seed = clean_study()
    gathered(seed)
    files = seed.files()
    stray = seed.uri("pictures/lidar/99-not-recorded.jpg")
    files[stray] = stored(b"a file nobody recorded")
    document = trace(seed, files)
    assert stray not in {e["detail"]["picture"]["uri"] for e in pictures(document)}
    assert stray not in {f.uri for f in referenced_files(seed.rows())}
    assert document["pictures"]["saved"] == 3


def test_pictures_after_the_purge_read_purged_not_missing():
    seed = clean_study()
    gathered(seed)
    seed.study.purged_at = seed.at(3000)
    files = {
        uri: FileRead(present=False) if "/pictures/" in uri else read
        for uri, read in seed.files().items()
    }
    document = trace(seed, files)
    for entry in pictures(document):
        assert entry["detail"]["files"][0]["check"] == "purged"


def test_unopened_picture_files_say_not_checked():
    seed = clean_study()
    gathered(seed)
    document = build_trace(seed.rows(), files=None)
    for entry in pictures(document):
        assert entry["detail"]["files"][0]["check"] == "not_checked"
    assert document["verdict"]["files_checked"] is False


def test_every_source_is_counted_and_photos_name_their_document():
    seed = clean_study()
    photo = seed.documents[0]
    capture = seed.capture(130)
    seed.picture(140, source="capture", work_id=capture.id, step="current", label="current-0.full")
    seed.picture(
        141, source="photo", work_id=photo.id, step="marks drawn", label="r1-drawn-1", position=None
    )
    document = trace(seed)
    by_source = document["pictures"]["by_source"]
    assert set(by_source) == {"capture", "photo"}
    [photo_entry] = [e for e in pictures(document) if e["detail"]["picture"]["source"] == "photo"]
    assert photo_entry["ids"]["document_id"] == str(photo.id)
    [capture_entry] = [
        e for e in pictures(document) if e["detail"]["picture"]["source"] == "capture"
    ]
    assert capture_entry["ids"]["capture_id"] == str(capture.id)
