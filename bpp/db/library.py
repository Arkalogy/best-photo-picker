"""Library management: import folders, detect missing files."""

from __future__ import annotations

import errno
import os
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bpp.config import DEFAULTS, parse_scan_extensions
from bpp.db.library_copy import (
    _copy_atomically,
    _photo_record,
    _remove_stale_tmp,
    _sha256_file,
    _slot_for,
    _unique_dest_path,  # noqa: F401  (tests import it from here)
    active_import,
)
from bpp.db.photos import bulk_upsert_photos, check_missing
from bpp.io_scan import scan_images
from bpp.utils.logging import get_logger
from bpp.utils.retry import retry_io

log = get_logger(__name__)

DEFAULT_LIBRARY_PATH = os.path.expanduser("~/Pictures/BestPhotoPicker")
#: The app's own list (photos, camera RAW, video): one list for every import.
DEFAULT_EXTENSIONS = parse_scan_extensions(DEFAULTS["scan_extensions"])


@dataclass
class ImportResult:
    """Outcome of a folder import."""

    imported: int = 0
    skipped: int = 0
    errors: int = 0
    batch_name: str = ""
    imported_paths: list[str] = field(default_factory=list)
    #: files an earlier, interrupted import had copied but never recorded;
    #: recorded now instead of copied again (counted in imported_paths too)
    adopted: int = 0
    #: the copy stopped at the caller's cancel; rows so far are kept
    cancelled: bool = False
    #: Live Photo companions (and motion clips) left out of the copy
    sidecars_skipped: int = 0


#: Rows are written every this many copied files, so a kill mid-import
#: (the desktop quit is a SIGKILL after 3 s) loses at most this many rows.
IMPORT_ROW_FLUSH_EVERY = 100


def get_library_path(config: dict[str, Any] | None = None) -> str:
    """Return the library root path from config or default."""
    if config and config.get("library_path"):
        return os.path.abspath(config["library_path"])
    return DEFAULT_LIBRARY_PATH


def get_library_dirs(library_path: str) -> dict[str, str]:
    """Return standard subdirectory paths for a library root.

    All data is organized under the single library_path:
      photos/   — imported photo batches
      data/     — photopicker.db, analysis_cache.db, analysis.json
      cache/    — web_thumbs/, face_crops/
      logs/     — server.log
    """
    library_path = os.path.abspath(library_path)
    return {
        "root": library_path,
        "photos": os.path.join(library_path, "photos"),
        "data": os.path.join(library_path, "data"),
        "cache": os.path.join(library_path, "cache"),
        "logs": os.path.join(library_path, "logs"),
        "thumbs": os.path.join(library_path, "cache", "web_thumbs"),
        "face_crops": os.path.join(library_path, "cache", "face_crops"),
        "pet_crops": os.path.join(library_path, "cache", "pet_crops"),
    }


def ensure_library_dirs(library_path: str) -> dict[str, str]:
    """Create all standard library subdirectories and return their paths.

    Raises ValidationError for a library whose own folders or fixed
    files are links leading elsewhere (see ``library_layout``). The
    switch route and ``bpp serve`` open a library through here; code
    that reaches into a library by another way calls
    ``check_library_layout`` itself.
    """
    from bpp.db.library_layout import check_library_layout

    check_library_layout(library_path)
    dirs = get_library_dirs(library_path)
    for key in ("photos", "data", "cache", "logs", "thumbs", "face_crops", "pet_crops"):
        os.makedirs(dirs[key], exist_ok=True)
    return dirs


def import_folder(
    conn: sqlite3.Connection,
    source_dir: str,
    library_path: str,
    extensions: list[str] | None = None,
    batch_name: str | None = None,
    on_progress: Callable[[int, int, str, str], None] | None = None,
    import_live_photo_sidecars: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    on_compare: Callable[[int, int], None] | None = None,
) -> ImportResult:
    """Import photos from source_dir into the library.

    Scans source_dir, dedups by SHA-256 against the library, copies into
    library/photos/{batch_name}/ (adopting a file an interrupted run copied
    but never recorded), and writes the photos rows as it goes — every
    IMPORT_ROW_FLUSH_EVERY files and before any abort. Stops between files
    when ``cancel_check()`` is true, keeping what it has written.

    on_progress(current, total, filename, status) is called after each file;
    status is one of "imported", "skipped", "error".

    import_live_photo_sidecars controls whether iPhone Live Photo motion
    sidecars (IMG_xxxx_1.HEIC / IMG_xxxx_1.JPG) are imported at all.
    Default False — a sidecar whose parent is in the same source folder
    and shows the same picture is left out (``result.sidecars_skipped``
    counts them; ``on_compare(done, total)`` runs while they are compared).
    When True, sidecars are imported and linked (is_live_photo_sidecar=1)
    but remain hidden from the grid and smart albums.
    See bpp/db/live_photo.py for the full detection assumptions.
    """
    if extensions is None:
        extensions = DEFAULT_EXTENSIONS

    if batch_name is None:
        batch_name = os.path.basename(os.path.abspath(source_dir))
    else:
        # Sanitize: strip path separators and traversal components.
        batch_name = os.path.basename(batch_name)
        if batch_name in ("", ".", ".."):
            raise ValueError(f"Invalid batch name: {batch_name!r}")

    photos_dir = get_library_dirs(library_path)["photos"]
    batch_dir = os.path.join(photos_dir, batch_name)
    if os.path.islink(batch_dir):
        # Copies would land wherever the link leads, outside the library.
        raise ValueError(f"Batch folder {batch_name!r} is a link to another location")
    os.makedirs(batch_dir, exist_ok=True)
    _remove_stale_tmp(batch_dir)
    with active_import(batch_dir):
        return _import_into(
            conn,
            source_dir,
            batch_dir,
            batch_name,
            extensions,
            on_progress,
            import_live_photo_sidecars,
            cancel_check,
            on_compare,
        )


def _import_into(
    conn: sqlite3.Connection,
    source_dir: str,
    batch_dir: str,
    batch_name: str,
    extensions: list[str],
    on_progress: Callable[[int, int, str, str], None] | None,
    import_live_photo_sidecars: bool,
    cancel_check: Callable[[], bool] | None,
    on_compare: Callable[[int, int], None] | None,
) -> ImportResult:
    """The scan, copy and record loop of :func:`import_folder`, run with
    the batch folder marked as active."""
    from bpp.db.live_photo import filter_sidecar_paths
    from bpp.db.live_photo_scan import link_imported_sidecars

    # The library being imported into is never a source (when the user
    # imports ~/Pictures and the library is ~/Pictures/BestPhotoPicker):
    # skipped by path, so even a library without its database yet is.
    library_root = os.path.dirname(os.path.dirname(batch_dir))
    images = scan_images(
        source_dir, extensions=extensions, recursive=True, skip_paths=[library_root]
    )

    skipped_sidecars: list[str] = []
    if not import_live_photo_sidecars:
        images, skipped_sidecars = filter_sidecar_paths(
            images, on_progress=on_compare, cancel_check=cancel_check
        )
        if skipped_sidecars:
            log.info(
                "Import scan: skipped %d Live Photo sidecar(s) "
                "(enable 'Import Live Photo sidecars' to include them)",
                len(skipped_sidecars),
            )

    total = len(images)
    log.info(
        "Import scan: %d candidate file(s) found in %s (batch=%s)",
        total,
        source_dir,
        batch_name,
    )
    result = ImportResult(batch_name=batch_name, sidecars_skipped=len(skipped_sidecars))

    # Within-batch dedup set: hashes of photos imported in *this* call.
    # Cross-batch dedup is handled by an indexed SELECT per source file
    # below — pre-loading the full sha256 column was N rows of pure
    # waste when importing 1 photo into a 50K-photo library, and the
    # idx_photos_sha256 index makes the per-row lookup essentially free.
    seen_hashes: set[str] = set()

    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            bulk_upsert_photos(conn, pending)
            pending.clear()

    try:
        for i, src_path in enumerate(images):
            if cancel_check is not None and cancel_check():
                result.cancelled = True
                log.info("Import cancelled after %d of %d file(s); their rows are kept", i, total)
                break
            filename = os.path.basename(src_path)
            try:
                status = _import_one(
                    conn, src_path, batch_dir, batch_name, seen_hashes, result, pending
                )
            except OSError as e:
                if e.errno == errno.ENOSPC:
                    log.error("Disk full while importing %s", src_path)
                    raise OSError("Disk is full. Free up space and try again.") from e
                log.warning("Failed to import %s: %s", src_path, e)
                result.errors += 1
                status = "error"
            except Exception as e:
                log.warning("Failed to import %s: %s", src_path, e)
                result.errors += 1
                status = "error"
            # Outside the per-file try: a row-write failure is not that
            # file's error (its copy succeeded) and must surface as itself.
            if len(pending) >= IMPORT_ROW_FLUSH_EVERY:
                flush()
            if on_progress:
                on_progress(i + 1, total, filename, status)
        flush()
    finally:
        # Any abort (disk full, Ctrl-C, a hook raising): the files already
        # copied keep their rows. The normal path flushed above, so this
        # only acts, and only logs on failure, when something broke.
        if pending:
            try:
                flush()
            except Exception:
                log.warning(
                    "Could not record the files copied before the import aborted", exc_info=True
                )

    if result.imported_paths:
        if link_imported_sidecars(
            conn,
            result.imported_paths,
            hash_first=import_live_photo_sidecars and not result.cancelled,
            on_progress=on_compare,
            cancel_check=cancel_check,
        ):
            result.cancelled = True  # stopped while comparing pictures
        _dispatch_post_import(conn, result.imported_paths)

    # Always log the import outcome (not just when something was
    # imported) — when a user reports "import didn't do anything",
    # the breadcrumb showing 100% skipped is what tells support
    # whether the run actually executed.
    log.info(
        "Import complete: %d imported, %d skipped, %d errors (batch=%s, dest=%s)%s%s",
        result.imported + result.adopted,
        result.skipped,
        result.errors,
        batch_name,
        batch_dir,
        f"; {result.adopted} adopted from an earlier interrupted import" if result.adopted else "",
        "; cancelled" if result.cancelled else "",
    )

    return result


def _import_one(
    conn: sqlite3.Connection,
    src_path: str,
    batch_dir: str,
    batch_name: str,
    seen_hashes: set[str],
    result: ImportResult,
    pending: list[dict[str, Any]],
) -> str:
    """One source file: dedup by SHA-256, copy (or adopt the copy an
    interrupted run left) and queue its row. Returns the progress status,
    ``"imported"`` or ``"skipped"``; errors propagate to the caller."""
    filename = os.path.basename(src_path)
    sha = _sha256_file(src_path)
    if (
        sha in seen_hashes
        or conn.execute("SELECT 1 FROM photos WHERE sha256 = ? LIMIT 1", (sha,)).fetchone()
    ):
        result.skipped += 1
        return "skipped"
    dest_path, adopt = _slot_for(conn, batch_dir, filename, sha, os.path.getsize(src_path))
    if adopt:
        result.adopted += 1
    else:
        _copy_atomically(src_path, dest_path + ".tmp", dest_path)
        result.imported += 1
    pending.append(_photo_record(dest_path, filename, batch_name, sha))
    seen_hashes.add(sha)
    result.imported_paths.append(dest_path)
    return "imported"


def _dispatch_post_import(conn: sqlite3.Connection, imported_paths: list[str]) -> None:
    """Plugin event bus: post-import fires after the DB commit so
    plugins can react to the new filepaths (side-cache priming, EXIF
    enrichment, external mirroring). Best-effort."""
    from bpp.db.event_hooks import dispatch_post_import
    from bpp.db.photos import get_photo_id_map_by_paths

    id_map = get_photo_id_map_by_paths(conn, imported_paths)
    imported_ids = [id_map[fp] for fp in imported_paths if fp in id_map]
    dispatch_post_import(conn, imported_ids, list(imported_paths))


def _batch_folder(base: str, batch: object, dirs: dict[str, str]) -> str | None:
    """The folder ``base/batch`` when clear_library may remove it, else None.

    Batch names are read back from the library database, which travels
    with the library folder, so they are checked here and not only when
    an import writes them: one plain path component, a real folder (not
    a link) that resolves inside the library, and never one of the
    library's own folders (photos/, data/, cache/, logs/).
    """
    from bpp.utils.path_validation import is_path_under_any

    if not isinstance(batch, str) or batch in ("", ".", "..") or os.path.basename(batch) != batch:
        return None
    folder = os.path.join(base, batch)
    if os.path.islink(folder) or not os.path.isdir(folder):
        return None
    # samefile, not a string compare: on a case-insensitive volume
    # "Data" is the library's data/ folder.
    own = any(os.path.exists(p) and os.path.samefile(folder, p) for p in dirs.values())
    if own or not is_path_under_any(folder, [dirs["root"]]):
        log.warning(
            "Not removing batch folder %s: it is not a batch folder of this library", folder
        )
        return None
    return folder


def clear_library(conn: sqlite3.Connection, library_path: str) -> dict[str, int]:
    """Delete all photos from DB and remove imported files from disk.

    Clears: photos, album_photos, face_embeddings, clip_embeddings, dedup_feedback.
    Keeps: albums (structure), presets.
    Removes batch folders under library_path/photos/ (but not the DB).
    Also clears the thumbnail, face_crops and pet_crops caches.
    """
    dirs = get_library_dirs(library_path)

    # Count before delete
    row = conn.execute("SELECT COUNT(*) FROM photos").fetchone()
    count = row[0] if row else 0

    # Get batch folders to remove from disk
    rows = conn.execute(
        "SELECT DISTINCT import_batch FROM photos WHERE import_batch IS NOT NULL"
    ).fetchall()
    batch_names = [r[0] for r in rows]

    log.warning(
        "Clearing library: deleting %d photo(s) across %d batch folder(s) — this is irreversible",
        count,
        len(batch_names),
    )
    # Clear DB tables (CASCADE handles album_photos, face/clip embeddings, feedback)
    conn.execute("DELETE FROM photos")
    # album_photos cleaned by CASCADE, but be explicit for safety
    conn.execute("DELETE FROM album_photos")
    conn.execute("DELETE FROM face_embeddings")
    conn.execute("DELETE FROM clip_embeddings")
    conn.execute("DELETE FROM dedup_feedback")
    conn.commit()

    # Remove batch folders from photos/ dir
    removed_dirs = 0
    for batch in batch_names:
        # Check new layout first, then legacy flat layout
        for base in (dirs["photos"], library_path):
            batch_dir = _batch_folder(base, batch, dirs)
            if batch_dir is not None:
                try:
                    retry_io(shutil.rmtree, batch_dir, label="rmtree_batch")
                    removed_dirs += 1
                    log.info("Removed batch folder: %s", batch_dir)
                except OSError as e:
                    log.warning("Failed to remove batch folder %s: %s", batch_dir, e)
                break

    # Clear cache dirs (thumbnails, face crops and pet crops)
    for cache_dir in (dirs["thumbs"], dirs["face_crops"], dirs["pet_crops"]):
        if os.path.isdir(cache_dir):
            try:
                retry_io(shutil.rmtree, cache_dir, label="rmtree_cache")
            except OSError as e:
                log.warning("Failed to remove cache %s: %s", cache_dir, e)
    # Also check legacy flat thumbs location
    legacy_thumbs = os.path.join(library_path, "web_thumbs")
    if os.path.isdir(legacy_thumbs):
        try:
            retry_io(shutil.rmtree, legacy_thumbs, label="rmtree_thumbs")
        except OSError as e:
            log.warning("Failed to remove legacy thumbnail cache %s: %s", legacy_thumbs, e)

    log.info("Cleared library: %d photos, %d batch folders", count, removed_dirs)
    return {"photos_deleted": count, "folders_removed": removed_dirs}


def backfill_sha256(
    conn: sqlite3.Connection,
    on_progress: Callable[[int, int], None] | None = None,
) -> int:
    """Compute SHA-256 for all photos where sha256 IS NULL.

    Returns the number of photos updated.

    Hashing (the slow part — a full file read per photo) runs with NO open
    write transaction; only the tight batched UPDATE+commit holds the write
    lock, for milliseconds. The previous version opened a transaction on the
    first UPDATE and didn't commit for 200 rows, so the write lock was held
    across ~200 slow file reads (>30s on large HEICs) — long enough to blow
    past the 30s busy_timeout and fail any concurrent foreground write
    (e.g. a person rename's smart-album refresh) with "database is locked".
    on_progress(current, total) is called after each file if provided.
    """
    rows = conn.execute(
        "SELECT id, filepath FROM photos WHERE sha256 IS NULL AND missing = 0"
    ).fetchall()
    if not rows:
        return 0

    total = len(rows)
    log.info("SHA-256 backfill: %d photos need hashing", total)
    updated = 0
    pending: list[tuple[str, int]] = []  # (sha, photo_id) awaiting a flush

    def _flush() -> None:
        if not pending:
            return
        # Tight write: open the transaction, write, commit immediately so the
        # write lock is never held while the NEXT batch is being hashed.
        conn.executemany("UPDATE photos SET sha256 = ? WHERE id = ?", pending)
        conn.commit()
        pending.clear()

    try:
        for i, row in enumerate(rows):
            photo_id = row["id"]
            filepath = row["filepath"]
            try:
                if os.path.isfile(filepath):
                    sha = _sha256_file(filepath)  # slow file read — NO open txn
                    pending.append((sha, photo_id))
                    updated += 1
                    if len(pending) >= 200:
                        _flush()
                        log.info("SHA-256 backfill: %d/%d done", updated, total)
            except Exception as e:
                log.warning("SHA-256 backfill failed for %s: %s", filepath, e, exc_info=True)

            if on_progress:
                on_progress(i + 1, total)
    finally:
        _flush()

    log.info("SHA-256 backfill complete: %d/%d updated", updated, total)
    return updated


def check_missing_files(conn: sqlite3.Connection) -> list[str]:
    """Check all non-missing photos for files that no longer exist on disk."""
    return check_missing(conn, force=True)
