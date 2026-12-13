"""The date a photo was taken, read from the right EXIF section (ARK-1048).

Fallback order, each step tested on its own:
  1. Exif sub-IFD DateTimeOriginal (what cameras write)
  2. DateTimeOriginal misplaced in IFD0 (some tools write it there)
  3. Exif sub-IFD DateTimeDigitized (then the IFD0 copy)
  4. IFD0 DateTime (the modify date: last resort inside EXIF)
  5. the file's modification time

All images are synthetic (tests/_exif_fixtures.py).
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys

import pytest
from PIL import Image
from PIL.ExifTags import Base as ExifBase

from bpp.exif_utils import (
    DATE_SOURCE_DIGITIZED,
    DATE_SOURCE_FILE,
    DATE_SOURCE_MODIFIED,
    DATE_SOURCE_ORIGINAL,
    extract_exif_date,
    extract_exif_metadata,
    get_date,
    get_date_with_source,
    parse_exif_datetime,
)
from tests._exif_fixtures import make_camera_image

# A fixed mtime far from every EXIF date used below, so a fallback to the
# file date can never pass for an EXIF read by accident.
_MTIME = datetime.datetime(2001, 2, 3, 4, 5, 6).timestamp()


def _img(tmp_path, name="p.jpg", **kw):
    kw.setdefault("mtime", _MTIME)
    return make_camera_image(str(tmp_path / name), **kw)


class TestFallbackOrder:
    def test_original_beats_modify_date(self, tmp_path):
        """The audit repro: taken 2019-06-07, edited 2026-11-01."""
        p = _img(tmp_path, original="2019:06:07 10:11:12", modified="2026:11:01 09:00:00")
        assert extract_exif_date(p) == datetime.datetime(2019, 6, 7, 10, 11, 12)
        assert get_date_with_source(p) == (
            datetime.datetime(2019, 6, 7, 10, 11, 12),
            DATE_SOURCE_ORIGINAL,
        )

    def test_original_only_is_read_not_file_date(self, tmp_path):
        p = _img(tmp_path, original="2019:06:07 10:11:12")
        assert get_date(p) == datetime.datetime(2019, 6, 7, 10, 11, 12)

    def test_misplaced_original_in_ifd0_is_read(self, tmp_path):
        p = _img(
            tmp_path,
            ifd0_extra={ExifBase.DateTimeOriginal: "2018:05:04 03:02:01"},
            modified="2026:11:01 09:00:00",
        )
        assert get_date_with_source(p) == (
            datetime.datetime(2018, 5, 4, 3, 2, 1),
            DATE_SOURCE_ORIGINAL,
        )

    def test_sub_ifd_original_beats_misplaced_ifd0_copy(self, tmp_path):
        p = _img(
            tmp_path,
            original="2019:06:07 10:11:12",
            ifd0_extra={ExifBase.DateTimeOriginal: "2018:05:04 03:02:01"},
        )
        assert get_date(p) == datetime.datetime(2019, 6, 7, 10, 11, 12)

    def test_digitized_when_no_original(self, tmp_path):
        p = _img(tmp_path, digitized="2017:01:02 03:04:05", modified="2026:11:01 09:00:00")
        assert get_date_with_source(p) == (
            datetime.datetime(2017, 1, 2, 3, 4, 5),
            DATE_SOURCE_DIGITIZED,
        )

    def test_original_beats_digitized(self, tmp_path):
        # A film scan: shot 1999, scanned 2015.
        p = _img(tmp_path, original="1999:12:31 23:59:00", digitized="2015:03:03 12:00:00")
        assert get_date(p) == datetime.datetime(1999, 12, 31, 23, 59, 0)

    def test_modify_date_when_nothing_else(self, tmp_path):
        p = _img(tmp_path, modified="2023:01:20 08:00:00")
        assert get_date_with_source(p) == (
            datetime.datetime(2023, 1, 20, 8, 0, 0),
            DATE_SOURCE_MODIFIED,
        )

    def test_file_date_when_no_exif_date(self, tmp_path):
        p = _img(tmp_path)  # Make/Model only
        assert extract_exif_date(p) is None
        dt, source = get_date_with_source(p)
        assert source == DATE_SOURCE_FILE
        assert dt == datetime.datetime.fromtimestamp(_MTIME)

    def test_file_date_when_no_exif_at_all(self, tmp_path):
        p = str(tmp_path / "plain.png")
        Image.new("RGB", (8, 8)).save(p)
        os.utime(p, (_MTIME, _MTIME))
        assert get_date_with_source(p) == (
            datetime.datetime.fromtimestamp(_MTIME),
            DATE_SOURCE_FILE,
        )


class TestBadValuesFallThrough:
    def test_zeroed_original_falls_to_digitized(self, tmp_path):
        # Cameras with an unset clock write all zeros.
        p = _img(tmp_path, original="0000:00:00 00:00:00", digitized="2016:06:06 06:06:06")
        assert get_date_with_source(p) == (
            datetime.datetime(2016, 6, 6, 6, 6, 6),
            DATE_SOURCE_DIGITIZED,
        )

    def test_garbage_original_falls_to_modify_date(self, tmp_path):
        p = _img(tmp_path, original="not a date", modified="2021:07:07 07:07:07")
        assert get_date_with_source(p)[1] == DATE_SOURCE_MODIFIED

    def test_all_bad_falls_to_file_date(self, tmp_path):
        p = _img(tmp_path, original="    :  :     :  :  ", modified="")
        assert get_date_with_source(p)[1] == DATE_SOURCE_FILE

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2019:06:07 10:11:12", datetime.datetime(2019, 6, 7, 10, 11, 12)),
            (b"2019:06:07 10:11:12\x00", datetime.datetime(2019, 6, 7, 10, 11, 12)),
            ("2019:06:07 10:11:12\x00\x00", datetime.datetime(2019, 6, 7, 10, 11, 12)),
            ("2019-06-07 10:11:12", datetime.datetime(2019, 6, 7, 10, 11, 12)),
            ("2019:06:07T10:11:12", datetime.datetime(2019, 6, 7, 10, 11, 12)),
            ("2019:06:07 10:11:12.345+02:00", datetime.datetime(2019, 6, 7, 10, 11, 12)),
            ("2019:06:07 10:11", datetime.datetime(2019, 6, 7, 10, 11, 0)),
            ("0000:00:00 00:00:00", None),
            ("", None),
            ("    :  :     :  :  ", None),
            ("2019:13:40 10:11:12", None),
            (None, None),
            (20190607, None),
        ],
    )
    def test_parse_exif_datetime(self, raw, expected):
        assert parse_exif_datetime(raw) == expected, f"raw={raw!r}"


class TestExposureFieldsFromSubIfd:
    """ISO, aperture, shutter, focal length and lens live in the sub-IFD."""

    def test_camera_style_exposure_fields(self, tmp_path):
        p = _img(
            tmp_path,
            original="2019:06:07 10:11:12",
            exif_ifd_extra={
                ExifBase.ISOSpeedRatings: 400,
                ExifBase.FNumber: 2.8,
                ExifBase.ExposureTime: 0.004,
                ExifBase.FocalLength: 35.0,
                ExifBase.LensModel: "Test Lens 35mm",
            },
        )
        meta = extract_exif_metadata(p)
        assert meta["camera_make"] == "TestCam"
        assert meta["camera_model"] == "Synthetic 1"
        assert meta["iso"] == 400
        assert meta["aperture"] == 2.8
        assert meta["shutter_speed"] == "1/250"
        assert meta["focal_length"] == 35.0
        assert meta["lens"] == "Test Lens 35mm"

    def test_iso_written_as_tuple(self, tmp_path):
        p = _img(tmp_path, exif_ifd_extra={ExifBase.ISOSpeedRatings: (100, 200)})
        assert extract_exif_metadata(p)["iso"] == 100


# Builds the HEIC in a child process: the x265 encoder crashes when it
# runs inside the test process next to the ML libraries conftest loads.
_HEIC_WRITER = """
import sys
import pillow_heif
from PIL.ExifTags import Base
from tests._exif_fixtures import make_camera_image
pillow_heif.register_heif_opener()
make_camera_image(sys.argv[1], original="2019:06:07 10:11:12",
                  modified="2026:11:01 09:00:00",
                  exif_ifd_extra={Base.ISOSpeedRatings: 64}, fmt="HEIF",
                  mtime=float(sys.argv[2]))
"""


class TestHeic:
    def test_heic_original_beats_modify_date(self, tmp_path):
        pillow_heif = pytest.importorskip("pillow_heif")
        pillow_heif.register_heif_opener()
        p = str(tmp_path / "p.heic")
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run(
            [sys.executable, "-c", _HEIC_WRITER, p, str(_MTIME)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if done.returncode != 0:  # no HEVC encoder in this build
            pytest.skip(f"HEIF encoding unavailable: {done.stderr[-300:]}")
        assert get_date_with_source(p) == (
            datetime.datetime(2019, 6, 7, 10, 11, 12),
            DATE_SOURCE_ORIGINAL,
        )
        assert extract_exif_metadata(p)["iso"] == 64
