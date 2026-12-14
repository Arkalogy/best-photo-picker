"""Schema migration steps from v45 on.

New file because :mod:`bpp.db.migrations_latest` is near the 500-LOC
cap. Add later steps here until this one fills up too.
"""

from __future__ import annotations

import sqlite3

from bpp.db.dialect import dialect
from bpp.utils.logging import get_logger

log = get_logger(__name__)


def _migrate_v45(conn: sqlite3.Connection) -> None:
    """Add ``photos.date_source``: where each photo's date came from (v45).

    Values are the ``DATE_SOURCE_*`` labels in :mod:`bpp.exif_utils`.
    NULL means "stored before v45, not checked yet": the one-time
    re-date (:func:`bpp.db.photos_redate.redate_photos`, run in the
    background on library open) reads those files again and fills it.
    The step itself only adds the column and a partial index over the
    unchecked rows, so it is instant on any library size and changes no
    existing value.

    Idempotent: skips the column when it already exists.
    """
    cols = dialect.column_names(conn, "photos")
    if not cols:
        log.info("Migration v45: photos table not present yet, skipping")
        return
    if "date_source" not in cols:
        conn.execute("ALTER TABLE photos ADD COLUMN date_source TEXT")
    # Mirrored in the canonical schema (INDEXES_SQL).
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_photos_date_unchecked "
        "ON photos (id) WHERE date_source IS NULL"
    )
    log.info("Migration v45: added date_source column to photos")
