"""One-time re-date of existing libraries (ARK-1048, schema v45).

Libraries analyzed before the fix hold dates read from the wrong EXIF
field. The re-date pass corrects a stored date only when it can prove
the old code produced it; anything else (a date set by hand) is kept.
It never deletes a row and never drops metadata. All images and
metadata are synthetic.
"""

from __future__ import annotations

import datetime
import json
import os
import threading

import pytest
from PIL.ExifTags import Base as ExifBase

from bpp.db.connection import init_db
from bpp.db.migrate import get_version
from bpp.db.photos_redate import redate_photos
from bpp.exif_utils import (
    DATE_SOURCE_FILE,
    DATE_SOURCE_LEGACY,
    DATE_SOURCE_MODIFIED,
    DATE_SOURCE_ORIGINAL,
    DATE_SOURCE_USER,
)
from tests._exif_fixtures import make_camera_image

_MTIME = datetime.datetime(2001, 2, 3, 4, 5, 6).timestamp()
_MTIME_ISO = datetime.datetime.fromtimestamp(_MTIME).isoformat()


@pytest.fixture()
def conn(tmp_path):
    return init_db(str(tmp_path / "lib.db"))


def _add(conn, filepath, date, *, date_source=None, exif_json=None, deleted=False):
    """A photo row as an older version stored it (date_source NULL)."""
    day = date[:10] if date else None
    month = date[:7] if date else None
    cur = conn.execute(
        "INSERT INTO photos (filepath, original_filename, file_size, file_mtime, "
        "date, date_day, date_month, date_source, exif_json, deleted_at) "
        "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
        (
            filepath,
            os.path.basename(filepath),
            _MTIME,
            date,
            day,
            month,
            date_source,
            exif_json,
            "2026-01-01T00:00:00" if deleted else None,
        ),
    )
    conn.commit()
    return cur.lastrowid


def _row(conn, pid):
    r = conn.execute(
        "SELECT date, date_day, date_month, date_source, exif_json FROM photos WHERE id=?",
        (pid,),
    ).fetchone()
    return dict(r)


def _edited_photo(tmp_path, name="edited.jpg", **extra):
    """Taken 2019-06-07, edited/exported 2026-11-01 (the audit repro)."""
    return make_camera_image(
        str(tmp_path / name),
        original="2019:06:07 10:11:12",
        modified="2026:11:01 09:00:00",
        mtime=_MTIME,
        **extra,
    )


class TestSchema:
    def test_v45_adds_date_source(self, conn):
        cols = {r[1] for r in conn.execute("PRAGMA table_info(photos)").fetchall()}
        assert "date_source" in cols
        assert get_version(conn) >= 45

    def test_v45_is_idempotent(self, conn):
        from bpp.db.migrations_v45 import _migrate_v45

        _migrate_v45(conn)
        _migrate_v45(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(photos)").fetchall()]
        assert cols.count("date_source") == 1

    def test_v45_upgrades_a_v44_table(self, tmp_path):
        """A v44 photos table (no date_source) gains the column, rows intact."""
        import sqlite3

        from bpp.db.migrations_v45 import _migrate_v45

        c = sqlite3.connect(str(tmp_path / "old.db"))
        c.execute("CREATE TABLE photos (id INTEGER PRIMARY KEY, filepath TEXT, date TEXT)")
        c.execute("INSERT INTO photos (filepath, date) VALUES ('/x.jpg', '2026-11-01T09:00:00')")
        _migrate_v45(c)
        row = c.execute("SELECT filepath, date, date_source FROM photos").fetchone()
        assert row == ("/x.jpg", "2026-11-01T09:00:00", None)


class TestCorrections:
    def test_modify_date_replaced_by_taken_date(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2026-11-01T09:00:00")  # what the old code stored
        res = redate_photos(conn)
        assert res.corrected == 1
        assert _row(conn, pid) | {"exif_json": None} == {
            "date": "2019-06-07T10:11:12",
            "date_day": "2019-06-07",
            "date_month": "2019-06",
            "date_source": DATE_SOURCE_ORIGINAL,
            "exif_json": None,
        }

    def test_file_date_replaced_when_only_sub_ifd_original(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "o.jpg"), original="2018:03:04 05:06:07", mtime=_MTIME)
        pid = _add(conn, p, _MTIME_ISO)  # old code fell back to the file date
        assert redate_photos(conn).corrected == 1
        assert _row(conn, pid)["date"] == "2018-03-04T05:06:07"

    def test_file_date_from_import_time_mtime_also_counts(self, conn, tmp_path):
        """The file was touched since analysis: the stored file_mtime proves it."""
        p = make_camera_image(str(tmp_path / "o.jpg"), original="2018:03:04 05:06:07")
        pid = _add(conn, p, _MTIME_ISO)  # file_mtime column holds _MTIME
        assert redate_photos(conn).corrected == 1
        assert _row(conn, pid)["date"] == "2018-03-04T05:06:07"

    def test_missing_date_is_filled(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        pid = _add(conn, p, None)
        assert redate_photos(conn).corrected == 1
        assert _row(conn, pid)["date"] == "2019-06-07T10:11:12"

    def test_binned_photo_is_corrected_too(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2026-11-01T09:00:00", deleted=True)
        redate_photos(conn)
        assert _row(conn, pid)["date"] == "2019-06-07T10:11:12"

    def test_already_right_date_only_gets_its_source(self, conn, tmp_path):
        p = make_camera_image(
            str(tmp_path / "cam.jpg"),
            original="2020:01:01 12:00:00",
            modified="2020:01:01 12:00:00",
            mtime=_MTIME,
        )
        pid = _add(conn, p, "2020-01-01T12:00:00")
        res = redate_photos(conn)
        assert (res.corrected, res.unchanged) == (0, 1)
        assert _row(conn, pid)["date_source"] == DATE_SOURCE_ORIGINAL

    def test_no_exif_keeps_file_date(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "plain.jpg"), mtime=_MTIME)
        pid = _add(conn, p, _MTIME_ISO)
        res = redate_photos(conn)
        assert res.corrected == 0
        assert _row(conn, pid)["date"] == _MTIME_ISO
        assert _row(conn, pid)["date_source"] == DATE_SOURCE_FILE

    def test_modify_date_only_stays(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "m.jpg"), modified="2023:01:20 08:00:00", mtime=_MTIME)
        pid = _add(conn, p, "2023-01-20T08:00:00")
        redate_photos(conn)
        assert _row(conn, pid)["date"] == "2023-01-20T08:00:00"
        assert _row(conn, pid)["date_source"] == DATE_SOURCE_MODIFIED


class TestNeverLosesUserData:
    def test_hand_set_date_is_kept_and_marked_legacy(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2015-08-09T10:00:00")  # matches nothing the old code reads
        res = redate_photos(conn)
        assert (res.corrected, res.kept) == (0, 1)
        assert _row(conn, pid)["date"] == "2015-08-09T10:00:00"
        assert _row(conn, pid)["date_source"] == DATE_SOURCE_LEGACY

    def test_user_date_is_never_touched(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2026-11-01T09:00:00", date_source=DATE_SOURCE_USER)
        res = redate_photos(conn)
        assert res.checked == 0
        assert _row(conn, pid)["date"] == "2026-11-01T09:00:00"

    def test_missing_file_is_left_for_a_later_run(self, conn, tmp_path):
        pid = _add(conn, str(tmp_path / "offline.jpg"), "2026-11-01T09:00:00")
        res = redate_photos(conn)
        assert res.skipped == 1
        assert _row(conn, pid)["date"] == "2026-11-01T09:00:00"
        assert _row(conn, pid)["date_source"] is None

    def test_no_row_is_ever_deleted(self, conn, tmp_path):
        for i in range(5):
            _add(conn, _edited_photo(tmp_path, name=f"{i}.jpg"), "2026-11-01T09:00:00")
        _add(conn, str(tmp_path / "gone.jpg"), "2026-11-01T09:00:00")
        before = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        redate_photos(conn)
        assert conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0] == before

    def test_exif_json_gains_fields_and_keeps_existing_ones(self, conn, tmp_path):
        p = _edited_photo(
            tmp_path,
            exif_ifd_extra={ExifBase.ISOSpeedRatings: 200, ExifBase.FNumber: 4.0},
        )
        old = {"width": 64, "height": 48, "camera_make": "Kept Make", "note": "kept"}
        pid = _add(conn, p, "2026-11-01T09:00:00", exif_json=json.dumps(old))
        res = redate_photos(conn)
        assert res.exif_enriched == 1
        meta = json.loads(_row(conn, pid)["exif_json"])
        assert meta["iso"] == 200
        assert meta["aperture"] == 4.0
        assert meta["camera_make"] == "Kept Make", "existing values must win"
        assert meta["note"] == "kept"

    def test_gps_columns_untouched(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2026-11-01T09:00:00")
        conn.execute("UPDATE photos SET gps_lat=1.5, gps_lon=2.5 WHERE id=?", (pid,))
        conn.commit()
        redate_photos(conn)
        row = conn.execute("SELECT gps_lat, gps_lon FROM photos WHERE id=?", (pid,)).fetchone()
        assert tuple(row) == (1.5, 2.5)


class TestIdempotent:
    def test_second_run_is_a_no_op(self, conn, tmp_path):
        p = _edited_photo(tmp_path)
        _add(conn, p, "2026-11-01T09:00:00")
        _add(conn, _edited_photo(tmp_path, name="b.jpg"), "2015-08-09T10:00:00")
        first = redate_photos(conn)
        snapshot = conn.execute("SELECT * FROM photos ORDER BY id").fetchall()
        second = redate_photos(conn)
        assert first.checked == 2
        assert second.checked == 0 and second.corrected == 0
        assert [tuple(r) for r in conn.execute("SELECT * FROM photos ORDER BY id")] == [
            tuple(r) for r in snapshot
        ]

    def test_offline_file_is_corrected_when_it_returns(self, conn, tmp_path):
        p = str(tmp_path / "later.jpg")
        pid = _add(conn, p, "2026-11-01T09:00:00")
        redate_photos(conn)
        _edited_photo(tmp_path, name="later.jpg")
        assert redate_photos(conn).corrected == 1
        assert _row(conn, pid)["date"] == "2019-06-07T10:11:12"

    def test_cancel_stops_between_batches(self, conn, tmp_path):
        for i in range(4):
            _add(conn, _edited_photo(tmp_path, name=f"{i}.jpg"), "2026-11-01T09:00:00")
        cancel = threading.Event()
        cancel.set()
        res = redate_photos(conn, cancel=cancel, batch_size=2)
        assert res.checked == 0
        assert redate_photos(conn, batch_size=2).corrected == 4


class TestLaterWritesRespectProvenance:
    def test_update_photo_date_marks_user(self, conn, tmp_path):
        from bpp.db.photos_dates import update_photo_date

        pid = _add(conn, str(tmp_path / "x.jpg"), "2026-11-01T09:00:00")
        update_photo_date(conn, pid, "2010-10-10T10:10:10")
        assert _row(conn, pid)["date_source"] == DATE_SOURCE_USER

    @pytest.mark.parametrize("protected", [DATE_SOURCE_USER])
    def test_reanalysis_keeps_protected_dates(self, conn, tmp_path, protected):
        # `legacy` yields to a camera date: test_photos_redate_safety.py.
        from bpp.db.photos import bulk_upsert_photos

        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2010-10-10T10:10:10", date_source=protected)
        bulk_upsert_photos(
            conn,
            [
                {
                    "filepath": p,
                    "date": "2019-06-07T10:11:12",
                    "date_day": "2019-06-07",
                    "date_month": "2019-06",
                    "date_source": DATE_SOURCE_ORIGINAL,
                }
            ],
        )
        row = _row(conn, pid)
        assert (row["date"], row["date_day"], row["date_month"], row["date_source"]) == (
            "2010-10-10T10:10:10",
            "2010-10-10",
            "2010-10",
            protected,
        )

    def test_reanalysis_updates_machine_dates(self, conn, tmp_path):
        from bpp.db.photos import bulk_upsert_photos

        p = _edited_photo(tmp_path)
        pid = _add(conn, p, "2026-11-01T09:00:00", date_source=DATE_SOURCE_MODIFIED)
        bulk_upsert_photos(
            conn,
            [
                {
                    "filepath": p,
                    "date": "2019-06-07T10:11:12",
                    "date_day": "2019-06-07",
                    "date_month": "2019-06",
                    "date_source": DATE_SOURCE_ORIGINAL,
                }
            ],
        )
        assert _row(conn, pid)["date"] == "2019-06-07T10:11:12"
        assert _row(conn, pid)["date_source"] == DATE_SOURCE_ORIGINAL


class TestAnalysisCacheUpgrade:
    """Cached analysis results from before the fix carry the old date; a
    cache hit must not write it back over the corrected one."""

    def test_legacy_cached_result_gets_the_new_date(self, tmp_path):
        from bpp.scoring.date_fields import upgrade_cached_result

        p = _edited_photo(tmp_path, exif_ifd_extra={ExifBase.ISOSpeedRatings: 100})
        cached = {
            "filepath": p,
            "date": "2026-11-01T09:00:00",
            "date_day": "2026-11-01",
            "date_month": "2026-11",
            "blur_raw": 12.0,
            "exif_json": json.dumps({"width": 64, "height": 48}),
        }
        upgraded, changed = upgrade_cached_result(cached, p)
        assert changed
        assert upgraded["date"] == "2019-06-07T10:11:12"
        assert upgraded["date_day"] == "2019-06-07"
        assert upgraded["date_month"] == "2019-06"
        assert upgraded["date_source"] == DATE_SOURCE_ORIGINAL
        assert upgraded["blur_raw"] == 12.0
        assert json.loads(upgraded["exif_json"])["iso"] == 100

    def test_current_cached_result_is_left_alone(self, tmp_path):
        from bpp.scoring.date_fields import upgrade_cached_result

        p = _edited_photo(tmp_path)
        cached = {"filepath": p, "date": "2019-06-07T10:11:12", "date_source": "exif_original"}
        upgraded, changed = upgrade_cached_result(cached, p)
        assert not changed
        assert upgraded == cached

    def test_date_fields(self, tmp_path):
        from bpp.scoring.date_fields import date_fields

        p = _edited_photo(tmp_path)
        assert date_fields(p) == {
            "date": "2019-06-07T10:11:12",
            "date_day": "2019-06-07",
            "date_month": "2019-06",
            "date_source": DATE_SOURCE_ORIGINAL,
        }


class TestOnLibraryOpen:
    """Phase 5b: corrected dates re-cluster the time-windowed groups and
    say so in the activity log."""

    def test_corrections_recluster_and_are_logged(self, conn, tmp_path, monkeypatch, caplog):
        from bpp.web.state_init_phases import redate_on_open

        calls = []
        monkeypatch.setattr(
            "bpp.db.dedupe.assign_near_duplicate_clusters", lambda c: calls.append("dup") or 0
        )
        monkeypatch.setattr(
            "bpp.db.moments.assign_moment_clusters", lambda c: calls.append("mom") or 0
        )
        _add(conn, _edited_photo(tmp_path), "2026-11-01T09:00:00")
        with caplog.at_level("INFO"):
            assert redate_on_open(conn) is True
        assert calls == ["dup", "mom"]
        assert any(
            r.getMessage().startswith("Corrected the taken date of 1 photo(s)")
            for r in caplog.records
        )

    def test_nothing_to_check_is_quiet(self, conn, monkeypatch, caplog):
        from bpp.web.state_init_phases import redate_on_open

        monkeypatch.setattr(
            "bpp.db.dedupe.assign_near_duplicate_clusters",
            lambda c: pytest.fail("must not recluster"),
        )
        with caplog.at_level("INFO"):
            assert redate_on_open(conn) is False
        assert not [r for r in caplog.records if "taken date" in r.getMessage()]

    def test_failure_is_logged_not_raised(self, conn, monkeypatch, caplog):
        from bpp.web.state_init_phases import redate_on_open

        def boom(*a, **k):
            raise RuntimeError("disk gone")

        monkeypatch.setattr("bpp.db.photos_redate.redate_photos", boom)
        with caplog.at_level("WARNING"):
            assert redate_on_open(conn) is False
        assert any("date check failed" in r.getMessage().lower() for r in caplog.records)

    def test_moved_dates_refresh_albums_and_reload_analysis(self):
        """Source contract: phase 5b refreshes smart albums and reloads the
        analysis when the date check moved dates."""
        import inspect

        from bpp.web.state_init_phases import check_dates_after_phase5

        src = inspect.getsource(check_dates_after_phase5)
        assert "refresh_smart_albums(conn)" in src
        assert "ctx.invalidate_analysis()" in src
