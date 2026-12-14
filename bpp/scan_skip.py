"""Which folders a recursive photo scan never walks into.

Import, Analyze in place and the command line all find photos through
``bpp.io_scan.scan_images``. A natural first import is the whole
Pictures folder, which also holds the app's own library and Apple
Photos' library package; without these rules the scan would bring in
every thumbnail and face crop as a "photo" and copy Photos' internal
originals and previews. The rules, checked for every folder below the
scan root (the root itself is always scanned):

1. **The app's own libraries.** In a folder holding ``data/photopicker.db``
   (a Best Photo Picker library), its ``photos``, ``data``, ``cache``,
   ``logs`` and older libraries' flat ``web_thumbs`` folders are skipped:
   the photos are copies already in that library, the rest is the app's
   cache. Anything else a user keeps in
   that folder is read. Callers also name folders to skip whole, even
   before they hold a database: Import skips the library it imports
   into, the command line its working and output folders. Named folders
   are compared by their real path, so a link to one, or a scan started
   through a link, still skips it. Scanning a library root itself reads
   its ``photos`` (rule 4). A bare ``photopicker.db`` or
   ``analysis_cache.db`` is not a marker: older setups wrote them next
   to the user's own photos.
2. **The app's earlier exports.** In a folder holding the ``.bpp-export``
   marker (written when an export starts, so a cancelled export has it
   too) or an older export's ``report.json`` and ``report.csv``, the
   ``selected``,
   ``selected-<date>-<time>`` and ``thumbnails`` folders are the app's
   picks and gallery thumbnails. Other files in that folder are read.
3. **The app's cache folders, anywhere.** ``cache/web_thumbs``,
   ``cache/face_crops`` and ``cache/pet_crops`` hold the app's own
   thumbnails and crops, even in a library copied without its database.
4. **The app's folders at the scan root.** ``logs``, ``web_thumbs`` and
   ``face_crops`` are skipped when they sit directly in the scanned
   folder. So is a ``cache`` there that holds the app's thumbnail or
   crop folders, and a ``data`` there when the scanned folder is laid
   out as a library (``data/photopicker.db``, or ``photos`` beside such
   a ``cache``, as in a library copied without its database). Scanning a
   library root so reads only ``photos``. A ``data`` or ``cache`` folder
   of the user's own is read, at any depth, even one holding an older
   setup's ``analysis_cache.db`` or ``analysis.json``.
5. **Photo and media app libraries, on every system.** Folders ending in
   ``.photoslibrary``, ``.photolibrary``, ``.migratedphotolibrary``,
   ``.aplibrary``, ``.lrdata``, ``.imovielibrary`` or ``.fcpbundle``
   (any letter case). Their contents are an app's internal files, also
   on a NAS that backs up a Mac. Apple Photos libraries aren't imported
   directly: export the photos from Photos first.
6. **App bundles, on a Mac only.** A folder ending in ``.app``,
   ``.bundle``, ``.framework`` or ``.plugin`` that is a real bundle
   (``Contents/Info.plist`` or ``Resources/Info.plist`` inside). A
   user's folder that is only named like one ("Trip.App") is read.
7. **Hidden folders and files.** Any name starting with ``.``: macOS
   ``.Trashes``, ``.Spotlight-V100``, ``.fseventsd``, AppleDouble
   ``._IMG_1.jpg`` files, ``.DS_Store``, ``.thumbnails``.
8. **System and NAS folders, in any letter case.** ``$RECYCLE.BIN``,
   ``System Volume Information``, ``lost+found``, ``__pycache__``, and
   the Synology / QNAP thumbnail and recycle folders ``@eaDir``,
   ``#recycle``, ``#snapshot``, ``@Recycle``, ``@Recently-Snapshot``.
   Matched in any case on every system: Windows writes ``$Recycle.Bin``,
   and a Linux NAS reads Windows- and Mac-made drives.
9. **~/Library on a Mac**, when the scan starts at the home folder.
10. **Link loops.** With links followed, each real folder is walked
    once and each real file returned once (by its own path, not a
    link's, when both are found).
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable

from bpp.utils.logging import get_logger

log = get_logger(__name__)

#: Rule 1: the file that marks a library, and the library's own folders.
LIBRARY_MARKER = os.path.join("data", "photopicker.db")
LIBRARY_APP_DIRS = frozenset({"photos", "data", "cache", "logs", "web_thumbs"})

#: Rule 2: the marker an export writes when it starts, an older export's
#: report files, and the folders an export writes beside them.
EXPORT_MARKER = ".bpp-export"
EXPORT_REPORTS = ("report.json", "report.csv")
EXPORT_SUBDIRS = frozenset({"selected", "thumbnails"})
_KEPT_STAGING = re.compile(r"^selected-\d{8}-\d{6}$")

#: Rule 4: the app's folders, skipped only directly under the scan root.
ROOT_ONLY_DIRS = frozenset({"logs", "web_thumbs", "face_crops"})

#: Rule 3: the app's cache folders, skipped at any depth under a ``cache`` folder.
CACHE_SUBDIRS = frozenset({"web_thumbs", "face_crops", "pet_crops"})

#: Rule 5: photo and media app library packages (lower case), every system.
PHOTO_LIBRARY_PACKAGES = frozenset(
    {".photoslibrary", ".photolibrary", ".migratedphotolibrary", ".aplibrary"}
)
MEDIA_LIBRARY_PACKAGES = PHOTO_LIBRARY_PACKAGES | frozenset(
    {".lrdata", ".imovielibrary", ".fcpbundle"}
)

#: Rule 6: app bundle extensions (lower case), skipped on a Mac when real.
APP_BUNDLES = frozenset({".app", ".bundle", ".framework", ".plugin"})
_BUNDLE_PLISTS = (os.path.join("Contents", "Info.plist"), os.path.join("Resources", "Info.plist"))

#: Rule 8: system and NAS folders, any depth, compared case-folded.
SYSTEM_DIRS = frozenset(
    name.casefold()
    for name in (
        "$RECYCLE.BIN",
        "System Volume Information",
        "lost+found",
        "__pycache__",
        "@eaDir",
        "#recycle",
        "#snapshot",
        "@Recycle",
        "@Recently-Snapshot",
    )
)

#: What the user is told about an Apple Photos library.
PHOTOS_LIBRARY_MESSAGE = (
    "Apple Photos libraries aren't imported directly; export the photos from Photos first."
)


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def photo_library_package(path: str) -> str | None:
    """The Apple Photos (or iPhoto / Aperture) library ``path`` is or
    sits inside, or None. Import and the command line refuse such a
    source with :data:`PHOTOS_LIBRARY_MESSAGE`."""
    current = os.path.normpath(os.path.abspath(path))
    while True:
        if _ext(os.path.basename(current)) in PHOTO_LIBRARY_PACKAGES:
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def is_bpp_library(path: str) -> bool:
    """True when ``path`` is a Best Photo Picker library (rule 1)."""
    return os.path.isfile(os.path.join(path, LIBRARY_MARKER))


def _is_app_cache(path: str) -> bool:
    """True when ``path`` (a ``cache`` folder) holds the app's thumbnail
    or crop folders (rule 4)."""
    return any(os.path.isdir(os.path.join(path, d)) for d in CACHE_SUBDIRS)


def _is_library_shaped(root: str) -> bool:
    """True when the scan root is laid out as a library (rule 4): it has
    the library marker, or ``photos`` beside the app's ``cache``."""
    if is_bpp_library(root):
        return True
    return os.path.isdir(os.path.join(root, "photos")) and _is_app_cache(
        os.path.join(root, "cache")
    )


def _is_real_bundle(path: str) -> bool:
    return any(os.path.isfile(os.path.join(path, p)) for p in _BUNDLE_PLISTS)


def _is_export_folder(path: str) -> bool:
    if os.path.isfile(os.path.join(path, EXPORT_MARKER)):
        return True
    return all(os.path.isfile(os.path.join(path, r)) for r in EXPORT_REPORTS)


class ScanPruner:
    """Applies the skip rules to one ``os.walk`` from ``root``."""

    def __init__(
        self,
        root: str,
        skip_paths: Iterable[str] | None = None,
        follow_symlinks: bool = False,
    ) -> None:
        self.root = os.path.normpath(root)
        self._skip = {_real(p) for p in (skip_paths or ()) if p}
        self._home = _real(os.path.expanduser("~")) if _is_macos() else None
        self._follow = follow_symlinks
        self._visited = {_real(root)} if follow_symlinks else set()

    def _reason(self, dirpath: str, name: str, at_root: bool) -> str | None:
        folded = name.casefold()
        if name.startswith("."):
            return "hidden"
        if folded in SYSTEM_DIRS:
            return "system"
        if at_root and name in ROOT_ONLY_DIRS:
            return "app folder"
        full = os.path.join(dirpath, name)
        if at_root and name == "cache" and _is_app_cache(full):
            return "app folder"
        if at_root and name == "data" and _is_library_shaped(dirpath):
            return "app folder"
        if name in CACHE_SUBDIRS and os.path.basename(dirpath) == "cache":
            return "app cache"
        if _ext(name) in MEDIA_LIBRARY_PACKAGES:
            return "package"
        if _ext(name) in APP_BUNDLES and _is_macos() and _is_real_bundle(full):
            return "app bundle"
        if (name in EXPORT_SUBDIRS or _KEPT_STAGING.match(name)) and _is_export_folder(dirpath):
            return "earlier export"
        if _real(full) in self._skip:
            return "named"
        if not at_root and name in LIBRARY_APP_DIRS and is_bpp_library(dirpath):
            return "app library"
        if at_root and name == "Library" and self._home and _real(dirpath) == self._home:
            return "macOS Library"
        return None

    def prune(self, dirpath: str, dirnames: list[str]) -> None:
        """Drop skipped folders from ``dirnames`` in place, so os.walk
        never descends into them."""
        at_root = os.path.normpath(dirpath) == self.root
        kept = []
        for name in dirnames:
            reason = self._reason(dirpath, name, at_root)
            if reason is None:
                kept.append(name)
                continue
            full = os.path.join(dirpath, name)
            if reason == "package" and photo_library_package(full):
                log.info("Skipping %s: %s", full, PHOTOS_LIBRARY_MESSAGE)
            elif reason in ("package", "app bundle", "app library", "earlier export", "named"):
                log.info("Skipping %s (%s)", full, reason)
            else:
                log.debug("Skipping %s (%s)", full, reason)
        if self._follow:
            kept = self._once_each(dirpath, kept)
        dirnames[:] = kept

    def _once_each(self, dirpath: str, names: list[str]) -> list[str]:
        """With links followed: drop folders whose real folder was already
        walked (a loop, or two links to one place). A real folder wins
        over a link to it."""
        paths = {n: os.path.join(dirpath, n) for n in names}
        ordered = sorted(names, key=lambda n: os.path.islink(paths[n]))
        once = set()
        for name in ordered:
            real = _real(paths[name])
            if real in self._visited:
                log.debug("Skipping %s: already scanned as %s", paths[name], real)
                continue
            self._visited.add(real)
            once.add(name)
        return [n for n in names if n in once]


def unique_real_files(paths: list[str]) -> list[str]:
    """With links followed: one path per real file, its own path when
    the scan found it (else the first link to it), in sorted order."""
    chosen: dict[str, str] = {}
    for path in paths:
        real = _real(path)
        prev = chosen.get(real)
        if prev is None or (os.path.islink(prev) and not os.path.islink(path)):
            chosen[real] = path
    return sorted(chosen.values())
