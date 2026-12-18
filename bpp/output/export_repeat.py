"""Exporting again to a folder that already holds an export.

Photos are written into ``<folder>/selected`` without clearing it, so a
second export to the same folder used to leave the first one's photos
beside the new ones, including those the user had since dropped. The
app gives a repeated export a folder of its own instead: nothing is
deleted, and each folder holds exactly one export with its gallery and
report. The command line keeps its fixed path, which scripts read, and
says what is already there.
"""

from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import os
from typing import Any

from bpp.scan_skip import EXPORT_MARKER, is_export_folder
from bpp.utils.logging import get_logger

log = get_logger(__name__)

#: Starts the marker's second line until the export has finished.
_UNFINISHED = "unfinished: "


def holds_earlier_export(outdir: str) -> bool:
    """Whether ``outdir`` is this app's export folder and still has an
    export in it: photos in ``selected``, a zip bundle, or the photos kept
    from a bundle that was cancelled or failed."""
    from bpp.output.export_modes import ZIP_BUNDLE_NAME

    try:
        if not is_export_folder(outdir):
            return False
        names = os.listdir(outdir)
    except OSError:
        return False
    if ZIP_BUNDLE_NAME in names or any(n.startswith(("selected-", ".bundle-")) for n in names):
        return True
    try:
        return bool(os.listdir(os.path.join(outdir, "selected")))
    except OSError:  # no ``selected`` folder, or it can't be read
        return False


def export_key(
    selected: list[dict[str, Any]],
    mode: str,
    fmt: str,
    *,
    max_size: int | None = None,
    quality: int = 85,
    strip_metadata: bool = True,
) -> str:
    """Names what an export writes: the same key gives the same file names
    and contents, so writing it again replaces every photo of the first
    try. Every option that changes a written file is part of it (removing
    metadata turns ``a.heic`` into ``a.jpg``: finishing an export in place
    with another choice would leave the first try's files beside it)."""
    what = [mode, fmt, max_size, quality, strip_metadata, [item["filepath"] for item in selected]]
    return hashlib.sha256(json.dumps(what).encode()).hexdigest()


def mark_export_folder(outdir: str, *, unfinished: str | None = None) -> None:
    """Mark ``outdir`` as this app's export, so a later scan of a folder
    holding it skips its ``selected`` photos. Written before any photo with
    the export's key, and again without it once the export has finished."""
    os.makedirs(outdir, exist_ok=True)
    try:
        with open(os.path.join(outdir, EXPORT_MARKER), "w", encoding="utf-8") as f:
            f.write("Best Photo Picker export folder. Photo scans skip its selected photos.\n")
            if unfinished:
                f.write(f"{_UNFINISHED}{unfinished}\n")
    except OSError as e:
        log.warning("Couldn't write the export marker in %s: %s", outdir, e)


def _is_unfinished(outdir: str, key: str) -> bool:
    """Whether ``outdir`` holds a cancelled or failed try of this export."""
    try:
        with open(os.path.join(outdir, EXPORT_MARKER), encoding="utf-8") as f:
            return f"{_UNFINISHED}{key}" in f.read(1000).splitlines()
    except (OSError, UnicodeDecodeError):
        return False


def folder_for_export(outdir: str, key: str) -> str:
    """``outdir``, or a new dated folder name inside it when it already
    holds another export. Trying an interrupted one again (same ``key``)
    goes where it was, and finishes it. The export creates the folder."""
    if not holds_earlier_export(outdir):
        return outdir
    earlier = sorted(glob.glob(os.path.join(glob.escape(outdir), "export-*")), reverse=True)
    for folder in (outdir, *(f for f in earlier if not os.path.islink(f))):
        if _is_unfinished(folder, key):
            return folder
    base = os.path.join(outdir, _dt.datetime.now().strftime("export-%Y%m%d-%H%M%S"))
    path, n = base, 2
    while os.path.lexists(path):
        path, n = f"{base}-{n}", n + 1
    return path


def warn_if_repeated(outdir: str) -> None:
    """For the command line, before it exports into ``outdir`` again."""
    if holds_earlier_export(outdir):
        log.warning(
            "%s already holds an export. Its photos stay beside the new ones; "
            "use another folder to get only the new ones.",
            outdir,
        )
