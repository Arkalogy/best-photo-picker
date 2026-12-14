"""Safety cases for the one-time re-date (ARK-1048 review findings).

1. A file date alone never moves a stored date (copied or relocated
   files carry a new mtime).
2. The "old code used the file date" check works whatever time zone the
   library was analyzed in.
3. Upserts without a date keep the date and its label, so a second
   library open does nothing.
4. Each file is opened once; progress is reported.
5. A build that predates v45 refuses to open a v45 library.

All images and metadata are synthetic.
"""

from __future__ import annotations

import datetime
import os
import threading
import time

import pytest

from bpp.db.connection import init_db
from bpp.db.photos_redate import redate_photos
from bpp.exif_utils import (
    DATE_SOURCE_DIGITIZED,
    DATE_SOURCE_FILE,
    DATE_SOURCE_LEGACY,
    DATE_SOURCE_MODIFIED,
    DATE_SOURCE_ORIGINAL,
)
from tests._exif_fixtures import make_camera_image

_MTIME = datetime.datetime(2001, 2, 3, 4, 5, 6, 250000).timestamp()


@pytest.fixture()
def conn(tmp_path):
    return init_db(str(tmp_path / "lib.db"))


def _add(conn, filepath, date, *, file_mtime=_MTIME, date_source=None):
    cur = conn.execute(
        "INSERT INTO photos (filepath, original_filename, file_size, file_mtime, "
        "date, date_day, date_month, date_source) VALUES (?, ?, 1, ?, ?, ?, ?, ?)",
        (
            filepath,
            os.path.basename(filepath),
            file_mtime,
            date,
            date[:10] if date else None,
            date[:7] if date else None,
            date_source,
        ),
    )
    conn.commit()
    return cur.lastrowid


def _row(conn, pid):
    r = conn.execute("SELECT date, date_source FROM photos WHERE id=?", (pid,)).fetchone()
    return tuple(r)


def _as_wall_time_in(ts: float, offset_hours: float) -> str:
    """The isoformat the old code wrote for mtime *ts* on a machine whose
    clock was UTC+offset (what datetime.fromtimestamp gave there)."""
    utc = datetime.datetime.fromtimestamp(ts, tz=datetime.UTC).replace(tzinfo=None)
    return (utc + datetime.timedelta(hours=offset_hours)).isoformat()


class TestFileDateNeverMovesAStoredDate:
    def test_copied_photo_without_exif_keeps_its_date(self, conn, tmp_path):
        """Reviewer repro: the old file date (2019) became the copy date.
        relocate_missing keeps file_mtime, so the stored date still
        matches it while the file on disk now has today's mtime."""
        old = datetime.datetime(2019, 5, 5, 10, 0, 0, 123456).timestamp()
        p = make_camera_image(str(tmp_path / "scan.jpg"))  # no EXIF date, mtime = now
        stored = datetime.datetime.fromtimestamp(old).isoformat()
        pid = _add(conn, p, stored, file_mtime=old)
        res = redate_photos(conn)
        assert res.corrected == 0
        assert _row(conn, pid) == (stored, DATE_SOURCE_FILE)

    def test_relocated_video_keeps_its_date(self, conn, tmp_path):
        p = tmp_path / "clip.mp4"
        p.write_bytes(b"\x00\x00\x00\x18ftypmp42not-a-real-video")
        stored = datetime.datetime.fromtimestamp(_MTIME).isoformat()
        pid = _add(conn, str(p), stored, file_mtime=_MTIME)
        res = redate_photos(conn)
        assert res.corrected == 0
        assert _row(conn, pid) == (stored, DATE_SOURCE_FILE)

    def test_unmatched_date_without_exif_is_kept(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "scan2.jpg"))
        pid = _add(conn, p, "2019-05-05T10:00:00", file_mtime=time.time() - 9e6)
        redate_photos(conn)
        assert _row(conn, pid) == ("2019-05-05T10:00:00", DATE_SOURCE_LEGACY)

    def test_file_date_that_still_matches_is_labelled_not_moved(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "plain.jpg"), mtime=_MTIME)
        stored = datetime.datetime.fromtimestamp(_MTIME).isoformat()
        pid = _add(conn, p, stored)
        res = redate_photos(conn)
        assert (res.corrected, res.unchanged) == (0, 1)
        assert _row(conn, pid) == (stored, DATE_SOURCE_FILE)

    def test_reanalysis_file_date_does_not_replace_a_stored_date(self, conn, tmp_path):
        from bpp.db.photos import bulk_upsert_photos

        p = make_camera_image(str(tmp_path / "scan.jpg"))
        pid = _add(conn, p, "2019-05-05T10:00:00", date_source=DATE_SOURCE_FILE)
        bulk_upsert_photos(
            conn,
            [
                {
                    "filepath": p,
                    "date": "2026-12-13T09:00:00",
                    "date_day": "2026-12-13",
                    "date_month": "2026-12",
                    "date_source": DATE_SOURCE_FILE,
                }
            ],
        )
        assert _row(conn, pid) == ("2019-05-05T10:00:00", DATE_SOURCE_FILE)


class TestTimeZoneIndependent:
    @pytest.mark.parametrize("offset", [-7, 0, 5.5, 9, 13.75])
    def test_mtime_fallback_from_any_zone_is_corrected(self, conn, tmp_path, offset):
        p = make_camera_image(str(tmp_path / "o.jpg"), original="2018:03:04 05:06:07", mtime=_MTIME)
        pid = _add(conn, p, _as_wall_time_in(_MTIME, offset))
        assert redate_photos(conn).corrected == 1
        assert _row(conn, pid) == ("2018-03-04T05:06:07", DATE_SOURCE_ORIGINAL)

    def test_file_date_from_another_zone_is_labelled_file(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "plain.jpg"), mtime=_MTIME)
        stored = _as_wall_time_in(_MTIME, -5)
        pid = _add(conn, p, stored)
        redate_photos(conn)
        assert _row(conn, pid) == (stored, DATE_SOURCE_FILE)

    def test_not_a_whole_zone_offset_is_kept(self, conn, tmp_path):
        p = make_camera_image(str(tmp_path / "o.jpg"), original="2018:03:04 05:06:07", mtime=_MTIME)
        stored = _as_wall_time_in(_MTIME, 3 + 7 / 60)  # +3:07 is no zone: a hand edit
        pid = _add(conn, p, stored)
        redate_photos(conn)
        assert _row(conn, pid) == (stored, DATE_SOURCE_LEGACY)

    @pytest.mark.parametrize(
        ("new_source", "replaced"),
        [
            (DATE_SOURCE_ORIGINAL, True),
            (DATE_SOURCE_DIGITIZED, True),
            (DATE_SOURCE_MODIFIED, False),
            (DATE_SOURCE_FILE, False),
        ],
    )
    def test_legacy_label_yields_only_to_a_camera_date(self, conn, tmp_path, new_source, replaced):
        """A `legacy` label never blocks a later fix from the camera's own
        taken date, and still protects against weaker sources."""
        from bpp.db.photos import bulk_upsert_photos

        p = make_camera_image(str(tmp_path / "x.jpg"))
        pid = _add(conn, p, "2010-10-10T10:10:10", date_source=DATE_SOURCE_LEGACY)
        bulk_upsert_photos(
            conn,
            [
                {
                    "filepath": p,
                    "date": "2019-06-07T10:11:12",
                    "date_day": "2019-06-07",
                    "date_month": "2019-06",
                    "date_source": new_source,
                }
            ],
        )
        expected = (
            ("2019-06-07T10:11:12", new_source)
            if replaced
            else ("2010-10-10T10:10:10", DATE_SOURCE_LEGACY)
        )
        assert _row(conn, pid) == expected


class TestSecondOpenDoesNothing:
    def test_upsert_without_date_keeps_date_and_label(self, conn, tmp_path):
        """Live Photo sidecar rows are upserted with no date
        (analyze_run_steps): that must not reset the label."""
        from bpp.db.photos import bulk_upsert_photos

        p = make_camera_image(
            str(tmp_path / "IMG_1_1.jpg"), original="2019:06:07 10:11:12", mtime=_MTIME
        )
        pid = _add(conn, p, None)
        redate_photos(conn)
        before = _row(conn, pid)
        bulk_upsert_photos(conn, [{"filepath": p, "is_live_photo_sidecar": 1}])
        assert _row(conn, pid) == before
        assert redate_photos(conn).checked == 0

    def test_upsert_with_same_date_and_no_label_keeps_label(self, conn, tmp_path):
        from bpp.db.photos import bulk_upsert_photos

        p = make_camera_image(
            str(tmp_path / "a.jpg"),
            original="2019:06:07 10:11:12",
            modified="2026:11:01 09:00:00",
        )
        pid = _add(conn, p, "2026-11-01T09:00:00")
        redate_photos(conn)
        assert _row(conn, pid) == ("2019-06-07T10:11:12", DATE_SOURCE_ORIGINAL)
        # An importer that knows the date but not where it came from.
        bulk_upsert_photos(
            conn,
            [
                {
                    "filepath": p,
                    "date": "2019-06-07T10:11:12",
                    "date_day": "2019-06-07",
                    "date_month": "2019-06",
                }
            ],
        )
        assert _row(conn, pid) == ("2019-06-07T10:11:12", DATE_SOURCE_ORIGINAL)

    def test_second_library_open_rechecks_nothing(self, conn, tmp_path, monkeypatch):
        from bpp.db.photos import bulk_upsert_photos
        from bpp.web.state_init_phases import redate_on_open

        reclusters = []
        monkeypatch.setattr(
            "bpp.db.dedupe.assign_near_duplicate_clusters", lambda c: reclusters.append(1) or 0
        )
        monkeypatch.setattr("bpp.db.moments.assign_moment_clusters", lambda c: 0)
        p = make_camera_image(
            str(tmp_path / "e.jpg"),
            original="2019:06:07 10:11:12",
            modified="2026:11:01 09:00:00",
        )
        _add(conn, p, "2026-11-01T09:00:00")
        assert redate_on_open(conn) is True
        bulk_upsert_photos(conn, [{"filepath": p, "is_live_photo_sidecar": 1}])
        assert redate_on_open(conn) is False
        assert reclusters == [1]


class TestCostAndProgress:
    def test_each_file_is_opened_once(self, conn, tmp_path, monkeypatch):
        from PIL import Image

        opened: list[str] = []
        real_open = Image.open

        def counting_open(fp, *a, **k):
            opened.append(str(fp))
            return real_open(fp, *a, **k)

        for i in range(3):
            p = make_camera_image(
                str(tmp_path / f"{i}.jpg"),
                original="2019:06:07 10:11:12",
                modified="2026:11:01 09:00:00",
            )
            _add(conn, p, "2026-11-01T09:00:00")
        monkeypatch.setattr(Image, "open", counting_open)
        redate_photos(conn)
        assert sorted(opened) == sorted(str(tmp_path / f"{i}.jpg") for i in range(3))

    def test_progress_is_reported_per_batch(self, conn, tmp_path):
        for i in range(5):
            _add(conn, make_camera_image(str(tmp_path / f"{i}.jpg")), None)
        seen: list[tuple[int, int]] = []
        redate_photos(conn, batch_size=2, progress=lambda d, t: seen.append((d, t)))
        assert seen == [(0, 5), (2, 5), (4, 5), (5, 5)]

    def test_store_shows_progress_while_running(self, conn, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from bpp.web.state_init_phases import redate_on_open

        monkeypatch.setattr("bpp.db.dedupe.assign_near_duplicate_clusters", lambda c: 0)
        monkeypatch.setattr("bpp.db.moments.assign_moment_clusters", lambda c: 0)
        for i in range(3):
            _add(conn, make_camera_image(str(tmp_path / f"{i}.jpg")), None)
        store = SimpleNamespace(date_check_running=False, date_check_done=0, date_check_total=0)
        snapshots = []
        real = redate_photos

        def spy(c, **kw):
            cb = kw["progress"]

            def wrapped(d, t):
                cb(d, t)
                snapshots.append(
                    (store.date_check_running, store.date_check_done, store.date_check_total)
                )

            kw["progress"] = wrapped
            return real(c, **kw)

        monkeypatch.setattr("bpp.db.photos_redate.redate_photos", spy)
        redate_on_open(conn, store=store)
        assert snapshots[0] == (True, 0, 3)
        assert snapshots[-1] == (True, 3, 3)
        assert store.date_check_running is False

    def test_status_endpoint_carries_date_check_progress(self):
        import inspect

        from bpp.web import bp_core

        assert '"date_check_progress"' in inspect.getsource(bp_core.api_status)

    def test_date_check_runs_after_the_smart_album_refresh(self):
        """Source contract: phase 5 refreshes smart albums first, then
        checks dates, so a long check never delays the albums."""
        import inspect

        from bpp.web import state_init

        src = inspect.getsource(state_init.init_app_db)
        assert src.index("_backfill_dup_clusters_and_refresh(") < src.index(
            "_check_dates_after_phase5("
        )
        assert src.index("_check_dates_after_phase5(") < src.index(
            "ctx.smart_album_backfill_done.set()"
        )


class TestOlderBuilds:
    def test_a_build_before_v45_refuses_a_v45_library(self, tmp_path, monkeypatch):
        """What keeps an older build from rewriting dates under stale labels."""
        from bpp.db import migrations, schema
        from bpp.db.schema_migrate import _migrate

        conn = init_db(str(tmp_path / "v45.db"))
        monkeypatch.setattr(schema, "SCHEMA_VERSION", 44)
        monkeypatch.setattr(
            migrations, "MIGRATIONS", tuple(m for m in migrations.MIGRATIONS if m[0] <= 44)
        )
        with pytest.raises(RuntimeError, match="Refusing to open"):
            _migrate(conn)


def test_cancel_still_reports_running_false(conn, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from bpp.web.state_init_phases import redate_on_open

    _add(conn, make_camera_image(str(tmp_path / "a.jpg")), None)
    cancel = threading.Event()
    cancel.set()
    store = SimpleNamespace(date_check_running=False, date_check_done=0, date_check_total=0)
    assert redate_on_open(conn, cancel=cancel, store=store) is False
    assert store.date_check_running is False
