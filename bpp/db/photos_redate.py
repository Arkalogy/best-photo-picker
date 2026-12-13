"""One-time re-date of photos stored before schema v45 (ARK-1048).

Before v45 the taken date was read from IFD0 only, so edited or
exported photos got the edit date and photos with only a camera
``DateTimeOriginal`` got the file date (see :mod:`bpp.exif_utils`).
Those dates sit in ``photos.date`` with ``date_source IS NULL``.

:func:`redate_photos` reads each such file once and decides per row:

* **No stored date:** fill it from the file (EXIF, else its mtime).
  ``corrected``.
* **The file has an EXIF date** (taken, digitized or modify date):
  - equal to the stored date: label it. ``unchanged``.
  - the stored date is provably what the old code wrote (its IFD0 read,
    or the file's mtime, now or at import, in *any* time zone): replace
    it with the EXIF date. ``corrected``.
  - anything else, most likely a date set by hand: keep it, label it
    ``legacy``. ``kept``.
* **No EXIF date:** a file date alone never moves a stored date (a copy
  or a relocation gives the file a new mtime). If the stored date is a
  file mtime it is labelled ``file_mtime`` (``unchanged``), else
  ``legacy`` (``kept``).
* **The file can't be read now** (offline drive): row untouched, still
  NULL, tried again at the next open. ``skipped``.

The mtime comparison is time-zone independent: the old code wrote
``datetime.fromtimestamp(mtime)`` in whatever zone the machine (or a UTC
Docker container) was in, so a stored date counts as that mtime when it
differs from the UTC time by a whole zone offset (a multiple of 15
minutes between -12:00 and +14:00) with the same seconds and fraction.

The same pass adds the exposure fields (ISO, aperture, shutter, focal
length, lens) the old code never read to ``exif_json``; keys already
there keep their values. GPS columns are not touched.

Safe by construction: no row is deleted, a stored date only changes for
a real EXIF date when the old code provably wrote the stored one, every
row it reads is labelled once (upserts keep labels, see
:mod:`bpp.db.photos_date_source`), so a second run reads nothing. Each
file is opened once. It runs in the background on library open, after
the smart-album refresh (``state_init`` phase 5), in batches, reports
progress, and stops between batches when the library is switched.
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bpp.exif_utils import (
    DATE_SOURCE_FILE,
    DATE_SOURCE_LEGACY,
    read_exif_snapshot,
)
from bpp.utils.json_utils import safe_json_loads
from bpp.utils.logging import get_logger

log = get_logger(__name__)

_BATCH = 500
_ZONE_STEP_US = 15 * 60 * 1_000_000
_ZONE_MIN = datetime.timedelta(hours=-12)
_ZONE_MAX = datetime.timedelta(hours=14)


@dataclass
class RedateResult:
    """What one :func:`redate_photos` run did (row counts)."""

    checked: int = 0
    corrected: int = 0
    unchanged: int = 0
    kept: int = 0
    skipped: int = 0
    exif_enriched: int = 0


def _parse_stored(stored: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(stored).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def is_mtime_in_some_zone(stored: str, ts: float | None) -> bool:
    """Whether *stored* is ``fromtimestamp(ts)`` as written in any time zone."""
    when = _parse_stored(stored)
    if when is None or not ts:
        return False
    try:
        utc = datetime.datetime.fromtimestamp(ts, tz=datetime.UTC).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return False
    offset = when - utc
    us = offset // datetime.timedelta(microseconds=1)
    return _ZONE_MIN <= offset <= _ZONE_MAX and us % _ZONE_STEP_US == 0


def _old_ifd0_read(raw: Any) -> str | None:
    """The date the pre-v45 read made of IFD0 (strict format, no fallback)."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.datetime.strptime(raw, "%Y:%m:%d %H:%M:%S").isoformat()
    except ValueError:
        return None


def _merged_exif(stored: str | None, fresh: dict[str, Any]) -> str | None:
    """``exif_json`` with newly readable keys added, or None if unchanged."""
    old = safe_json_loads(stored, expected_type=dict, context="exif_json") if stored else None
    old = old or {}
    merged = {**fresh, **old}
    return None if merged == old else json.dumps(merged)


def _check_row(row: tuple[Any, ...], res: RedateResult) -> tuple[Any, ...] | None:
    """The UPDATE parameters for one row, or None to leave it untouched."""
    pid, filepath, stored, stored_mtime, exif_json = row
    try:
        now_mtime = os.stat(filepath).st_mtime if filepath else None
    except OSError:
        now_mtime = None
    if now_mtime is None:
        res.skipped += 1
        return None
    res.checked += 1
    snap = read_exif_snapshot(filepath)
    new_exif = _merged_exif(exif_json, snap.meta) if snap and snap.meta else None
    if new_exif is not None:
        res.exif_enriched += 1
    was_mtime = bool(stored) and any(
        is_mtime_in_some_zone(stored, ts) for ts in (stored_mtime, now_mtime)
    )
    if not stored:
        res.corrected += 1
        if snap and snap.taken:
            new_date, source = snap.taken[0].isoformat(), snap.taken[1]
        else:
            new_date = datetime.datetime.fromtimestamp(now_mtime).isoformat()
            source = DATE_SOURCE_FILE
    elif snap is None or snap.taken is None:
        # A file date alone never moves a stored date.
        new_date = stored
        source = DATE_SOURCE_FILE if was_mtime else DATE_SOURCE_LEGACY
        if was_mtime:
            res.unchanged += 1
        else:
            res.kept += 1
    else:
        taken, source = snap.taken[0].isoformat(), snap.taken[1]
        old_ifd0 = _old_ifd0_read(snap.ifd0_date)
        if stored[:19] == taken[:19]:
            res.unchanged += 1
            new_date = stored
        elif was_mtime or (old_ifd0 is not None and stored[:19] == old_ifd0[:19]):
            res.corrected += 1
            new_date = taken
        else:
            res.kept += 1
            new_date, source = stored, DATE_SOURCE_LEGACY
    return (new_date, new_date[:10], new_date[:7], source, new_exif, pid)


def redate_photos(
    conn: sqlite3.Connection,
    *,
    cancel: threading.Event | None = None,
    batch_size: int = _BATCH,
    progress: Callable[[int, int], None] | None = None,
) -> RedateResult:
    """Check every photo stored before v45 once; see the module docstring.

    Commits after each batch, so an interrupted run keeps its progress
    and the next run picks up the rest. *progress* gets ``(done, total)``
    before the first batch and after each one.
    """
    res = RedateResult()
    total = conn.execute("SELECT COUNT(*) FROM photos WHERE date_source IS NULL").fetchone()[0]
    if not total:
        return res
    done = 0
    if progress is not None:
        progress(done, total)
    last_id = 0
    while True:
        if cancel is not None and cancel.is_set():
            log.info("Date check stopped at %d/%d: library switched or cleared", done, total)
            break
        rows = conn.execute(
            "SELECT id, filepath, date, file_mtime, exif_json FROM photos "
            "WHERE date_source IS NULL AND id > ? ORDER BY id LIMIT ?",
            (last_id, batch_size),
        ).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        updates = []
        for row in rows:
            try:
                params = _check_row(tuple(row), res)
            except Exception:
                log.debug("Date check failed for photo %s", row[0], exc_info=True)
                res.skipped += 1
                continue
            if params is not None:
                updates.append(params)
        if updates:
            conn.executemany(
                "UPDATE photos SET date=?, date_day=?, date_month=?, date_source=?, "
                "exif_json=COALESCE(?, exif_json) WHERE id=? AND date_source IS NULL",
                updates,
            )
            conn.commit()
        done = min(done + len(rows), total)
        if progress is not None:
            progress(done, total)
    return res
