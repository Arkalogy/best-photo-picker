"""Synthetic camera-style EXIF images for date-taken tests (ARK-1048).

Real cameras and phones write the capture fields (DateTimeOriginal,
DateTimeDigitized, ISO, FNumber, ExposureTime, FocalLength, LensModel)
into the Exif sub-IFD, and only Make / Model / DateTime ("modified")
into IFD0. Editors (Lightroom, Apple Photos export) rewrite IFD0
DateTime to the edit or export time and keep the sub-IFD as it was.

These helpers build images that way, with made-up values only: no
real photo, camera serial, place or person is used.
"""

from __future__ import annotations

import os
from typing import Any

from PIL import Image
from PIL.ExifTags import IFD
from PIL.ExifTags import Base as ExifBase


def make_camera_image(
    path: str,
    *,
    original: str | None = None,
    digitized: str | None = None,
    modified: str | None = None,
    ifd0_extra: dict[int, Any] | None = None,
    exif_ifd_extra: dict[int, Any] | None = None,
    fmt: str = "JPEG",
    mtime: float | None = None,
) -> str:
    """Write a small synthetic image with EXIF laid out the way cameras do.

    *original* / *digitized* go to the Exif sub-IFD, *modified* to IFD0
    DateTime. *ifd0_extra* and *exif_ifd_extra* add raw tags to each
    section (used for misplaced-tag and exposure-field tests). *mtime*,
    when given, pins the file's modification time.
    """
    img = Image.new("RGB", (64, 48), (120, 130, 140))
    exif = img.getexif()
    exif[ExifBase.Make] = "TestCam"
    exif[ExifBase.Model] = "Synthetic 1"
    if modified is not None:
        exif[ExifBase.DateTime] = modified
    for tag, val in (ifd0_extra or {}).items():
        exif[tag] = val
    sub = exif.get_ifd(IFD.Exif)
    if original is not None:
        sub[ExifBase.DateTimeOriginal] = original
    if digitized is not None:
        sub[ExifBase.DateTimeDigitized] = digitized
    for tag, val in (exif_ifd_extra or {}).items():
        sub[tag] = val
    img.save(path, fmt, exif=exif.tobytes())
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path
