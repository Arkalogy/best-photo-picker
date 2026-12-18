"""Live Photo sidecar handling at scan time (before any row exists).

Companion of :mod:`bpp.db.live_photo`, which owns the filename rule and
the DB-side tagging. These helpers decide, for a list of files found on
disk, which ones are sidecars of a parent in the same scan, confirming
the filename heuristic by perceptual hash on a probe sample.
"""

from __future__ import annotations

import os

from bpp.db.live_photo import (
    _SIDECAR_MIN_CONFIRM_RATE,
    _SIDECAR_PHASH_MAX_HAMMING,
    _SIDECAR_PROBE_SIZE,
    _phash_confirms_sidecar,
    is_live_photo_sidecar_filename,
)
from bpp.utils.logging import get_logger

log = get_logger(__name__)


def split_scan_for_confirmed_sidecars(
    image_paths: list[str],
    *,
    max_hamming: int = _SIDECAR_PHASH_MAX_HAMMING,
    compute_hashes=None,
    on_progress=None,
    parent_alive=None,
) -> tuple[list[str], list[dict]]:
    """Pre-scan split for the analyze pipeline: pull phash-confirmed Live
    Photo sidecars out of the to-score list so the expensive scoring / face /
    CLIP passes never run on them.

    This is the performance complement to
    :func:`detect_and_link_live_photo_sidecars`. Scoring a sidecar (faces +
    CLIP + aesthetics, many model inferences) is wasted compute — it's a
    near-identical motion frame nobody composed. But we must NEVER drop a
    photo on its filename alone, so confirmation is by perceptual hash, not
    by name: one cheap decode of the candidate AND its parent, compared.

    A path is moved to the sidecar list only when ALL hold:
      * its filename matches ``<base>_<N>.<ext>`` (single-digit N),
      * its parent ``<base>.<ext>`` is in the SAME directory in this batch,
      * the parent is alive per ``parent_alive`` (when provided),
      * both decode to a perceptual hash, and
      * those hashes are within ``max_hamming`` bits.

    ``parent_alive`` mirrors :func:`detect_and_link_live_photo_sidecars`'s
    DB-side criteria: a parent that is soft-deleted, hidden, or itself a
    sidecar can never anchor a hidden child (the tagger skips it), so a
    candidate confirmed against it here would linger as a visible,
    score-less ghost. Real case: the user trashes the parent in a
    duplicate review and keeps the ``_1`` copy — that copy is now their
    photo and must be scored, not skipped.

    Everything else stays in the to-score list — a ``_N`` file whose hash
    diverges from its parent (a genuinely distinct photo that merely shares
    the naming convention), one we can't hash, or one whose parent isn't in
    the batch. The filename pattern alone never drops anything.

    The returned sidecar records carry exactly the columns
    ``bulk_upsert_photos`` needs to store the sidecar WITHOUT scoring it —
    including the ``phash`` / ``ahash`` we just computed. Storing them with
    hashes lets the phash backfill thread's
    ``detect_and_link_live_photo_sidecars(require_phash_match=True)`` tag +
    link them to their parents (whose hashes land in the same pass) without a
    second decode. Tagging itself is deliberately left to that one path so
    the linking logic lives in exactly one place.

    Args:
        image_paths: the scan's full file list.
        max_hamming: phash-confirmation budget (default 2 bits).
        compute_hashes: ``(filepath) -> (dhash, ahash)``; defaults to
            :func:`bpp.dedupe.phash.compute_hashes_from_file`. Injectable for
            tests so they need no real image decode.
        on_progress: optional ``(done, total)`` callback ticked per parent
            decoded, so a large pre-pass isn't a silent stall.

    Returns:
        ``(paths_to_score, sidecar_records)``.
    """
    if compute_hashes is None:
        from bpp.dedupe.phash import compute_hashes_from_file as compute_hashes

    pairs = _sidecar_candidate_pairs(image_paths, parent_alive)
    if not pairs:
        return list(image_paths), []

    confirmed, cand_hashes = _confirm_sidecars_by_phash(
        pairs, compute_hashes, max_hamming, on_progress
    )
    if not confirmed:
        return list(image_paths), []

    to_score = [p for p in image_paths if p not in confirmed]
    records: list[dict] = []
    for cand_path in confirmed:
        try:
            stat = os.stat(cand_path)
        except OSError:
            # Can't stat → leave it in the scoring list rather than write a
            # half-row. Better to score a sidecar than to drop a file we
            # can't even read the size of.
            to_score.append(cand_path)
            continue
        c_dhash, c_ahash = cand_hashes[cand_path]
        records.append(
            {
                "filepath": cand_path,
                "original_filename": os.path.basename(cand_path),
                "file_size": stat.st_size,
                "file_mtime": stat.st_mtime,
                "phash": c_dhash,
                "ahash": c_ahash,
            }
        )

    log.info(
        "Live Photo pre-scan: %d phash-confirmed sidecar(s) skipped from scoring "
        "(of %d '_N' candidate pairs)",
        len(records),
        len(pairs),
    )
    return to_score, records


def _sidecar_candidate_pairs(image_paths: list[str], parent_alive) -> list[tuple[str, str]]:
    """``(candidate_path, parent_path)`` for every ``_N`` file whose parent
    is in the same directory of this batch (filename-only; nothing is
    decoded yet). Collected up front so the decode total can be reported
    and each parent decoded at most once."""
    # Map (dir, lower_filename) -> original path, so a candidate can find its
    # parent's real path within this batch (same directory only).
    by_dir: dict[tuple[str, str], str] = {}
    for p in image_paths:
        by_dir[(os.path.dirname(p), os.path.basename(p).lower())] = p

    pairs: list[tuple[str, str]] = []
    for p in image_paths:
        result = is_live_photo_sidecar_filename(os.path.basename(p))
        if result is None:
            continue
        parent_filename, _ = result
        parent_path = by_dir.get((os.path.dirname(p), parent_filename.lower()))
        if parent_path is None or parent_path == p:
            continue
        if parent_alive is not None and not parent_alive(parent_path):
            continue  # dead parent can never anchor a hidden child — score it
        pairs.append((p, parent_path))
    return pairs


def _confirm_sidecars_by_phash(
    pairs: list[tuple[str, str]],
    compute_hashes,
    max_hamming: int,
    on_progress,
    *,
    give_up_early: bool = True,
) -> tuple[set[str], dict[str, tuple[int | None, int | None]]]:
    """Decode each distinct parent once and every candidate once; returns
    the confirmed candidate paths and the candidates' hashes (reused for
    the sidecar records, so there is no second decode). ``give_up_early``
    stops when few of the first ones match, where missing the rest only
    costs time."""
    parent_hashes: dict[str, tuple[int | None, int | None]] = {}
    cand_hashes: dict[str, tuple[int | None, int | None]] = {}
    confirmed: set[str] = set()
    total = len({pp for _, pp in pairs})
    done = 0
    # Only arm the early-abort probe when there's meaningfully more than one
    # probe slice to save — a library at or below the probe size is decoded in
    # full regardless (aborting would save nothing).
    probe_active = give_up_early and len(pairs) > _SIDECAR_PROBE_SIZE
    for i, (cand_path, parent_path) in enumerate(pairs):
        # After the probe slice, bail if the confirm rate is too low to be a
        # Live-Photo library — the rest flow to scoring undecoded.
        if probe_active and i == _SIDECAR_PROBE_SIZE:
            rate = len(confirmed) / _SIDECAR_PROBE_SIZE
            if rate < _SIDECAR_MIN_CONFIRM_RATE:
                log.info(
                    "Live Photo pre-scan: only %.0f%% of the first %d '_N' "
                    "candidates confirmed (< %.0f%% threshold) — not a "
                    "Live-Photo library; aborting pre-scan and scoring the "
                    "remaining %d candidate(s) normally",
                    rate * 100,
                    _SIDECAR_PROBE_SIZE,
                    _SIDECAR_MIN_CONFIRM_RATE * 100,
                    len(pairs) - _SIDECAR_PROBE_SIZE,
                )
                break
        if parent_path not in parent_hashes:
            parent_hashes[parent_path] = compute_hashes(parent_path)
            done += 1
            if on_progress is not None:
                on_progress(done, total)
        p_dhash, p_ahash = parent_hashes[parent_path]
        # If the parent couldn't be hashed, the candidate can never be
        # confirmed (both sides must match) — skip the wasted decode and leave
        # it in the to-score list.
        if p_dhash is None or p_ahash is None:
            continue
        c_dhash, c_ahash = compute_hashes(cand_path)
        cand_hashes[cand_path] = (c_dhash, c_ahash)
        if _phash_confirms_sidecar(c_dhash, c_ahash, p_dhash, p_ahash, max_hamming):
            confirmed.add(cand_path)
    return confirmed, cand_hashes


def filter_sidecar_paths(
    paths: list[str], *, compute_hashes=None, on_progress=None, cancel_check=None
) -> tuple[list[str], list[str]]:
    """Split a list of file paths into (non_sidecars, sidecars).

    Used at import scan time when ``import_live_photo_sidecars=False``
    to drop sidecar files before they are ever copied into the library.

    A still is dropped only when its name matches the ``_N.ext`` pattern,
    its parent (same directory, parent filename) is ALSO in the input
    list, and the two show the same picture by perceptual hash. The name
    alone is no proof: ``beach_1.jpg`` beside ``beach.jpg`` is usually
    another photo. One that can't be compared is imported.

    A video named like a photo in the same folder (``IMG_4214.HEIC`` +
    ``IMG_4214.MOV``, how iPhone Live Photos export) is that photo's
    motion clip and is skipped by name. A numbered clip with no still of
    its own (``IMG_4214_1.MOV``) is imported: nothing here can show it to
    be a copy rather than another video.

    ``compute_hashes`` is ``(filepath) -> (dhash, ahash)``, as in
    :func:`split_scan_for_confirmed_sidecars`. ``on_progress(done,
    total)`` is called while pictures are compared; once
    ``cancel_check()`` is true no more are opened.

    Returns:
        non_sidecars: paths to import normally
        sidecars: paths that were identified as sidecars and skipped
    """
    from bpp.constants import PHOTO_EXTENSIONS, RAW_EXTENSIONS, VIDEO_EXTENSIONS

    if compute_hashes is None:
        from bpp.dedupe.phash import compute_hashes_from_file as compute_hashes

    stills = {
        (os.path.dirname(p), os.path.splitext(os.path.basename(p))[0].lower())
        for p in paths
        if os.path.splitext(p)[1].lower() in PHOTO_EXTENSIONS | RAW_EXTENSIONS
    }
    sidecars = {
        p
        for p in paths
        if os.path.splitext(p)[1].lower() in VIDEO_EXTENSIONS
        and (os.path.dirname(p), os.path.splitext(os.path.basename(p))[0].lower()) in stills
    }
    pairs = [
        (candidate, parent)
        for candidate, parent in _sidecar_candidate_pairs(paths, None)
        if os.path.splitext(candidate)[1].lower() not in VIDEO_EXTENSIONS
    ]
    if pairs:

        def hashes(path: str) -> tuple[int | None, int | None]:
            if cancel_check is not None and cancel_check():
                return None, None
            return compute_hashes(path)

        # Every pair: a companion missed here would be copied.
        confirmed, _ = _confirm_sidecars_by_phash(
            pairs, hashes, _SIDECAR_PHASH_MAX_HAMMING, on_progress, give_up_early=False
        )
        sidecars |= confirmed
    return [p for p in paths if p not in sidecars], [p for p in paths if p in sidecars]


def hash_imported_sidecar_pairs(
    conn, paths: list[str], *, compute_hashes=None, on_progress=None, cancel_check=None
) -> int:
    """Give the just-imported ``_N`` files and their parents their
    perceptual hashes now, so the caller can link the companions (and hide
    them) at once. Without hashes they stayed in the grid as photos until
    a later pass computed them. Only rows that have no hash are written.
    ``on_progress(done, total)`` is called per file; once ``cancel_check()``
    is true no more are opened. Returns the number of files hashed."""
    if compute_hashes is None:
        from bpp.dedupe.phash import compute_hashes_from_file as compute_hashes

    # Paired by the rows' names, as the linker does (a copy renamed on a
    # name collision keeps its original name there), and with the rows
    # already in the same folders: a companion can arrive after its
    # photo, or the photo after its companion.
    new = set(paths)
    named: dict[str, str] = {}  # folder/original name -> the row's file
    for folder in {os.path.dirname(p) for p in paths}:
        rows_there = conn.execute(
            "SELECT filepath, original_filename FROM photos WHERE filepath >= ? AND filepath < ?"
            " AND deleted_at IS NULL AND is_live_photo_sidecar = 0",
            (folder + os.sep, folder + chr(ord(os.sep) + 1)),
        ).fetchall()
        for filepath, original in rows_there:
            if os.path.dirname(filepath) == folder:
                named[os.path.join(folder, original or os.path.basename(filepath))] = filepath
    pairs = [
        (named[candidate], named[parent])
        for candidate, parent in _sidecar_candidate_pairs(sorted(named), None)
        if new & {named[candidate], named[parent]}
    ]
    todo = sorted({p for pair in pairs for p in pair})
    rows = []
    for done, path in enumerate(todo, 1):
        if cancel_check is not None and cancel_check():
            break
        dhash, ahash = compute_hashes(path)
        if dhash is not None and ahash is not None:
            rows.append((dhash, ahash, path))
        if on_progress is not None:
            on_progress(done, len(todo))
    conn.executemany(
        "UPDATE photos SET phash = ?, ahash = ? WHERE filepath = ? AND phash IS NULL", rows
    )
    return len(rows)


def link_imported_sidecars(
    conn, paths: list[str], *, hash_first: bool, on_progress=None, cancel_check=None
) -> bool:
    """After an import: link the Live Photo sidecars whose picture matches
    their parent's, and commit, so other connections (the page) see them
    hidden. ``hash_first`` when sidecars were imported on request: they
    have no hashes yet. Returns whether it was cancelled while comparing."""
    from bpp.db.live_photo import detect_and_link_live_photo_sidecars

    if hash_first:
        hash_imported_sidecar_pairs(conn, paths, on_progress=on_progress, cancel_check=cancel_check)
    detect_and_link_live_photo_sidecars(conn, require_phash_match=True)
    conn.commit()
    return bool(hash_first and cancel_check is not None and cancel_check())
