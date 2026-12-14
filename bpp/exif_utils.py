"""EXIF metadata extraction utilities.

The date a photo was taken
--------------------------
Cameras and phones write the capture fields into the **Exif sub-IFD**
(``exif.get_ifd(IFD.Exif)``), not into IFD0, which is all
``Image.getexif()`` returns at the top level. Editors and exporters
(Lightroom, Apple Photos, most phone editors) rewrite IFD0 ``DateTime``
to the edit or export time and leave the sub-IFD alone. So the taken
date is read in this order, first usable value wins
(:func:`get_date_with_source`):

1. ``DateTimeOriginal`` from the Exif sub-IFD, then a copy misplaced in
   IFD0 (a few tools write it there) -> ``exif_original``
2. ``DateTimeDigitized`` (sub-IFD, then IFD0) -> ``exif_digitized``.
   Same as 1 on cameras; the scan date for scanned film.
3. IFD0 ``DateTime``, the file's modify date -> ``exif_modified``.
   Right for unedited files, the edit date for edited ones, so it only
   counts when nothing above is present.
4. The file's modification time -> ``file_mtime``.

A value is usable when it parses as a calendar date and time
(:func:`parse_exif_datetime`): all-zero or blank dates, which cameras
with an unset clock write, fall through to the next step. Times are
kept as the camera's local wall-clock time, with no time-zone shift
(``OffsetTimeOriginal`` is not applied), because the per-day limit,
the calendar and On This Day all mean "the day it was where it was
taken". XMP-only dates are not read.

The source label is stored in ``photos.date_source`` (schema v45). Two
more labels exist there: ``user`` (set by hand in the app, never
overwritten) and ``legacy`` (a date stored before v45 that the one-time
re-date could not prove was machine-made, so it was kept as is; only the
camera's own taken date replaces it later). Write rules:
:mod:`bpp.db.photos_date_source`; the re-date: :mod:`bpp.db.photos_redate`.
"""

from __future__ import annotations

import datetime
import os
from dataclasses import dataclass
from typing import Any

from PIL import Image
from PIL.ExifTags import IFD
from PIL.ExifTags import Base as ExifBase

from bpp.utils.logging import get_logger
from bpp.utils.retry import retry_io

log = get_logger(__name__)

# Where photos.date came from (schema v45, photos.date_source).
DATE_SOURCE_ORIGINAL = "exif_original"
DATE_SOURCE_DIGITIZED = "exif_digitized"
DATE_SOURCE_MODIFIED = "exif_modified"
DATE_SOURCE_FILE = "file_mtime"
DATE_SOURCE_USER = "user"
DATE_SOURCE_LEGACY = "legacy"

_EXIF_DT_FORMATS = ("%Y:%m:%d %H:%M:%S", "%Y:%m:%d %H:%M")


def _format_shutter_speed(val: float) -> str:
    """Format exposure time as a human-readable string."""
    if val >= 1:
        return f"{val:.1f}s" if val != int(val) else f"{int(val)}s"
    if val <= 0:
        return "unknown"
    recip = round(1.0 / val)
    return f"1/{recip}"


def _parse_gps_coord(coord: Any, ref: str | None) -> float | None:
    """Convert EXIF GPS coordinate to decimal degrees."""
    if coord is None or ref is None:
        return None
    try:
        if isinstance(coord, (tuple, list)) and len(coord) == 3:
            deg = float(coord[0])
            minutes = float(coord[1])
            sec = float(coord[2])
            decimal = deg + minutes / 60.0 + sec / 3600.0
        else:
            decimal = float(coord)
        if ref in ("S", "W"):
            decimal = -decimal
        return round(decimal, 6)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _safe_float(val: Any) -> float | None:
    """Safely convert an EXIF value to float."""
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> int | None:
    """Safely convert an EXIF value to int."""
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return None


def extract_exif_metadata(filepath: str) -> dict[str, Any]:
    """Extract common EXIF metadata from an image file.

    Returns a dict with available fields:
      width, height, camera_make, camera_model, lens, iso,
      aperture, shutter_speed, focal_length, gps_lat, gps_lon
    Empty dict on error.
    """
    try:
        img = retry_io(Image.open, filepath, label="exif_meta_open")
    except Exception:
        return {}
    with img:
        return _metadata_from(img, filepath)


def _metadata_from(img: Any, filepath: str) -> dict[str, Any]:
    """:func:`extract_exif_metadata` on an image that is already open."""
    result: dict[str, Any] = {}
    try:
        result["width"] = img.width
        result["height"] = img.height

        exif = img.getexif()
        if not exif:
            return result
        sub = _exif_sub_ifd(exif)

        def tag(t: int) -> Any:
            # Exposure fields live in the Exif sub-IFD; some tools
            # put them in IFD0, so fall back to it.
            val = sub.get(t)
            return exif.get(t) if val is None else val

        # Camera
        make = exif.get(ExifBase.Make)
        if make and isinstance(make, str):
            result["camera_make"] = make.strip()
        model = exif.get(ExifBase.Model)
        if model and isinstance(model, str):
            result["camera_model"] = model.strip()

        # Lens (tag 42036)
        lens = tag(ExifBase.LensModel)
        if lens and isinstance(lens, str):
            result["lens"] = lens.strip()

        # ISO
        iso_raw = tag(ExifBase.ISOSpeedRatings)
        if isinstance(iso_raw, (tuple, list)):
            iso_raw = iso_raw[0] if iso_raw else None
        iso = _safe_int(iso_raw)
        if iso is not None:
            result["iso"] = iso

        # Aperture (F-number)
        fnum = _safe_float(tag(ExifBase.FNumber))
        if fnum is not None:
            result["aperture"] = round(fnum, 1)

        # Shutter speed
        exp_time = _safe_float(tag(ExifBase.ExposureTime))
        if exp_time is not None and exp_time > 0:
            result["shutter_speed"] = _format_shutter_speed(exp_time)

        # Focal length
        fl = _safe_float(tag(ExifBase.FocalLength))
        if fl is not None:
            result["focal_length"] = round(fl, 1)

        # GPS
        try:
            gps_ifd = exif.get_ifd(IFD.GPSInfo)
            if gps_ifd:
                lat = _parse_gps_coord(gps_ifd.get(2), gps_ifd.get(1))
                lon = _parse_gps_coord(gps_ifd.get(4), gps_ifd.get(3))
                if lat is not None:
                    result["gps_lat"] = lat
                if lon is not None:
                    result["gps_lon"] = lon
        except Exception:
            log.debug("GPS extraction failed for %s", filepath)

    except Exception as e:
        log.debug("EXIF metadata extraction failed for %s: %s", filepath, e)

    return result


def _exif_sub_ifd(exif: Any) -> Any:
    """The Exif sub-IFD as a mapping ({} when absent or unreadable)."""
    try:
        return exif.get_ifd(IFD.Exif) or {}
    except Exception:
        return {}


def parse_exif_datetime(val: Any) -> datetime.datetime | None:
    """Parse an EXIF date/time value; None when it isn't a usable date.

    Accepts ``str`` or ``bytes``, strips NUL padding, and reads the first
    19 characters, so sub-second and time-zone suffixes are ignored.
    Tolerates ``-`` date separators and a ``T`` between date and time.
    All-zero, blank and impossible dates return None.
    """
    if isinstance(val, bytes):
        val = val.decode("ascii", errors="ignore")
    if not isinstance(val, str):
        return None
    text = val.replace("\x00", "").strip()
    if len(text) < 16:
        return None
    text = text[:19]
    date_part, time_part = text[:10].replace("-", ":"), text[11:]
    candidate = f"{date_part} {time_part}"
    for fmt in _EXIF_DT_FORMATS:
        try:
            return datetime.datetime.strptime(candidate, fmt)
        except ValueError:
            continue
    return None


def _taken_from(exif: Any) -> tuple[datetime.datetime, str] | None:
    """The taken date and its source from an image's EXIF (module docstring)."""
    if not exif:
        return None
    sub = _exif_sub_ifd(exif)
    steps = (
        (sub, ExifBase.DateTimeOriginal, DATE_SOURCE_ORIGINAL),
        (exif, ExifBase.DateTimeOriginal, DATE_SOURCE_ORIGINAL),
        (sub, ExifBase.DateTimeDigitized, DATE_SOURCE_DIGITIZED),
        (exif, ExifBase.DateTimeDigitized, DATE_SOURCE_DIGITIZED),
        (exif, ExifBase.DateTime, DATE_SOURCE_MODIFIED),
    )
    for section, tag, source in steps:
        dt = parse_exif_datetime(section.get(tag))
        if dt is not None:
            return dt, source
    return None


def extract_exif_date_with_source(filepath: str) -> tuple[datetime.datetime, str] | None:
    """The taken date from EXIF and which field it came from, or None.

    See the module docstring for the order.
    """
    try:
        img = retry_io(Image.open, filepath, label="exif_open")
        with img:
            return _taken_from(img.getexif())
    except Exception as e:
        log.debug("EXIF extraction failed for %s: %s", filepath, e)
    return None


@dataclass(frozen=True)
class ExifSnapshot:
    """Everything the re-date needs from one file, read in one open.

    ``taken``: :func:`extract_exif_date_with_source`'s answer.
    ``meta``: :func:`extract_exif_metadata`'s answer.
    ``ifd0_date``: what the pre-v45 read saw (IFD0 ``DateTimeOriginal``
    or else ``DateTime``, raw), so the re-date can tell its dates apart.
    """

    taken: tuple[datetime.datetime, str] | None
    meta: dict[str, Any]
    ifd0_date: Any


def read_exif_snapshot(filepath: str) -> ExifSnapshot | None:
    """Open *filepath* once and read an :class:`ExifSnapshot`; None when
    the file can't be opened as an image (a video, a damaged file)."""
    try:
        img = retry_io(Image.open, filepath, label="exif_snapshot_open")
    except Exception:
        return None
    try:
        with img:
            meta = _metadata_from(img, filepath)
            exif = img.getexif()
            ifd0 = exif.get(ExifBase.DateTimeOriginal) or exif.get(ExifBase.DateTime)
            return ExifSnapshot(taken=_taken_from(exif), meta=meta, ifd0_date=ifd0)
    except Exception as e:
        log.debug("EXIF snapshot failed for %s: %s", filepath, e)
        return None


def extract_exif_date(filepath: str) -> datetime.datetime | None:
    """The taken date from EXIF, or None if no EXIF date is usable."""
    found = extract_exif_date_with_source(filepath)
    return found[0] if found else None


def get_file_date(filepath: str) -> datetime.datetime:
    """Fallback: use file modification time if EXIF date is unavailable."""
    mtime = retry_io(os.path.getmtime, filepath, label="file_mtime")
    return datetime.datetime.fromtimestamp(mtime)


def get_date_with_source(filepath: str) -> tuple[datetime.datetime, str]:
    """The best available date for a file and its ``date_source`` label."""
    found = extract_exif_date_with_source(filepath)
    if found is not None:
        return found
    return get_file_date(filepath), DATE_SOURCE_FILE


def get_date(filepath: str) -> datetime.datetime:
    """Get the best available date for an image (EXIF preferred, mtime fallback)."""
    return get_date_with_source(filepath)[0]
