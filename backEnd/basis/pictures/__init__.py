"""A picture of every measuring step, kept with the study (EVAL_REPORT 170, ``STEP_PICTURES``).

The founder's rule (2026-12-16): keep the original input and a picture of what every step saw
and produced, everywhere, so a Basis developer (and later the engineer) can see exactly what
each step did. :mod:`basis.pictures.record` saves a picture to the study's storage and indexes
it in ``step_pictures`` (one row a picture, ``saved`` or ``missing`` with the reason);
:mod:`basis.pictures.draw` holds the drawing helpers the sources share. The sources: the
property capture (:mod:`basis.capture.runner`), the lidar walk (:mod:`basis.geo.step_pictures`)
and a photo's marks (:mod:`basis.pictures.photo_marks`). The developer study trace lists every
row (:mod:`basis.audit.study_trace`).
"""

from basis.pictures.record import (
    SOURCE_CAPTURE,
    SOURCE_LIDAR,
    SOURCE_PHOTO,
    STATUS_MISSING,
    STATUS_SAVED,
    Drawn,
    MemoryPictureSink,
    NewPicture,
    NoInput,
    Pictures,
    PictureSink,
    Where,
)

__all__ = [
    "SOURCE_CAPTURE",
    "SOURCE_LIDAR",
    "SOURCE_PHOTO",
    "STATUS_MISSING",
    "STATUS_SAVED",
    "Drawn",
    "MemoryPictureSink",
    "NewPicture",
    "NoInput",
    "PictureSink",
    "Pictures",
    "Where",
]
