"""Write rules for ``photos.date_source`` (schema v45).

An upsert (re-analysis, re-import, sidecar tagging) leaves the four date
columns as they are when any of these holds:

* it carries no date (a Live Photo sidecar row, a partial write);
* the stored date was set by hand (``user``);
* the stored date is ``legacy`` (kept by the one-time re-date because it
  could not be proved machine-made) and the new date is not the camera's
  own taken date (``exif_original`` / ``exif_digitized``): a legacy label
  never blocks a fix from the camera, and still guards against weaker
  sources;
* the new date is only the file's modification time and a date is
  already stored: copying or relocating a file changes its mtime, so a
  file date never replaces a date already known.

Otherwise the new date wins. An upsert that repeats the stored date
without saying where it came from keeps the stored label, so writers
that predate v45 don't send the row back to the re-date. Labels:
:mod:`bpp.exif_utils`.
"""

from __future__ import annotations

from bpp.exif_utils import (
    DATE_SOURCE_DIGITIZED,
    DATE_SOURCE_FILE,
    DATE_SOURCE_LEGACY,
    DATE_SOURCE_ORIGINAL,
    DATE_SOURCE_USER,
)

#: The columns that move together when a photo's date changes.
DATE_COLUMNS = ("date", "date_day", "date_month", "date_source")

_KEEP_STORED = (
    "(excluded.date IS NULL OR (photos.date IS NOT NULL AND ("
    f"photos.date_source = '{DATE_SOURCE_USER}'"
    f" OR (photos.date_source = '{DATE_SOURCE_LEGACY}'"
    " AND COALESCE(excluded.date_source, '') NOT IN "
    f"('{DATE_SOURCE_ORIGINAL}', '{DATE_SOURCE_DIGITIZED}'))"
    f" OR excluded.date_source = '{DATE_SOURCE_FILE}')))"
)

_NEW_SOURCE = (
    "CASE WHEN excluded.date_source IS NULL AND excluded.date IS photos.date "
    "THEN photos.date_source ELSE excluded.date_source END"
)


def guard_date(col: str, update_expr: str) -> str:
    """The ``SET`` expression of an upsert for *col*, with the rules above.

    *update_expr* is the caller's ``col=...`` expression; columns other
    than the date columns pass through. SQLite evaluates every ``SET``
    expression against the row as it was, so the four columns agree.
    """
    if col not in DATE_COLUMNS:
        return update_expr
    new_value = _NEW_SOURCE if col == "date_source" else update_expr.split("=", 1)[1]
    return f"{col}=CASE WHEN {_KEEP_STORED} THEN photos.{col} ELSE {new_value} END"
