"""Import leaves out a Live Photo's companion, never another photo that
only has a companion's name (``beach_1.jpg`` beside ``beach.jpg``)."""

from __future__ import annotations

import os
import shutil

import cv2
import numpy as np
import pytest

from bpp.db.library import import_folder


def _picture(path, seed: int) -> None:
    """A picture with its own broad light and dark areas."""
    coarse = np.random.default_rng(seed).integers(0, 255, (6, 8), dtype=np.uint8)
    img = cv2.resize(coarse, (320, 240), interpolation=cv2.INTER_CUBIC)
    assert cv2.imwrite(str(path), cv2.cvtColor(img, cv2.COLOR_GRAY2BGR))


@pytest.fixture
def library(tmp_path):
    from bpp.db.connection import init_db

    root = tmp_path / "library"
    for d in ("photos", "data", "cache", "logs"):
        (root / d).mkdir(parents=True)
    return init_db(str(root / "data" / "photopicker.db")), str(root)


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    return folder


def _visible(conn) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT original_filename FROM photos WHERE is_live_photo_sidecar = 0 ORDER BY 1"
        )
    ]


def test_photos_numbered_after_another_are_imported_and_visible(library, source):
    conn, root = library
    for seed, name in enumerate(("beach.jpg", "beach_1.jpg", "beach_2.jpg")):
        _picture(source / name, seed)
    result = import_folder(conn, str(source), root)
    assert (result.imported, result.sidecars_skipped) == (3, 0)
    assert _visible(conn) == ["beach.jpg", "beach_1.jpg", "beach_2.jpg"]


def test_a_companion_with_the_same_picture_is_left_out_and_counted(library, source):
    conn, root = library
    _picture(source / "IMG_4214.jpg", 1)
    shutil.copy(source / "IMG_4214.jpg", source / "IMG_4214_1.jpg")
    with open(source / "IMG_4214_1.jpg", "ab") as f:
        f.write(b"x")  # other bytes, same picture: not a duplicate by checksum
    compared: list[tuple[int, int]] = []
    result = import_folder(
        conn, str(source), root, on_compare=lambda done, total: compared.append((done, total))
    )
    assert (result.imported, result.skipped, result.sidecars_skipped) == (1, 0, 1)
    assert _visible(conn) == ["IMG_4214.jpg"]
    assert compared == [(1, 1)]


def test_a_photo_that_cannot_be_compared_is_imported(library, source):
    conn, root = library
    _picture(source / "a.jpg", 1)
    (source / "a_1.jpg").write_bytes(b"not a picture")
    result = import_folder(conn, str(source), root)
    assert result.sidecars_skipped == 0
    assert _visible(conn) == ["a.jpg", "a_1.jpg"]


def test_cancelling_while_comparing_opens_no_more_pictures(source, monkeypatch):
    from bpp.db.live_photo_scan import filter_sidecar_paths

    opened: list[str] = []

    def hashes(path):
        opened.append(os.path.basename(path))
        return 1, 1

    paths = [str(source / f"{n}{s}.jpg") for n in "abc" for s in ("", "_1")]
    filter_sidecar_paths(paths, compute_hashes=hashes, cancel_check=lambda: len(opened) >= 2)
    assert opened == ["a.jpg", "a_1.jpg"]


def test_companions_after_many_other_numbered_photos_are_still_left_out():
    from bpp.db import live_photo_scan as scan

    n = scan._SIDECAR_PROBE_SIZE + 5
    others = [f"/p/a{i:04d}{s}.jpg" for i in range(n) for s in ("", "_1")]
    live = ["/p/z.jpg", "/p/z_1.jpg"]

    def hashes(path):
        return (1, 1) if path in live else ((0, 0) if "_1" in path else (2**60 - 1, 2**60 - 1))

    _keep, skipped = scan.filter_sidecar_paths(others + live, compute_hashes=hashes)
    assert skipped == ["/p/z_1.jpg"]


def test_a_companion_imported_on_request_is_hidden_right_away(library, source):
    """It stayed in the grid as a photo until a later analysis."""
    conn, root = library
    _picture(source / "IMG_4214.jpg", 1)
    shutil.copy(source / "IMG_4214.jpg", source / "IMG_4214_1.jpg")
    with open(source / "IMG_4214_1.jpg", "ab") as f:
        f.write(b"x")  # other bytes, same picture: not a duplicate by checksum
    _picture(source / "beach.jpg", 2)
    _picture(source / "beach_1.jpg", 3)
    result = import_folder(conn, str(source), root, import_live_photo_sidecars=True)
    assert result.imported == 4
    assert _visible(conn) == ["IMG_4214.jpg", "beach.jpg", "beach_1.jpg"]


def _companion(source, name: str) -> None:
    """The same picture as ``IMG_4214.jpg`` in other bytes."""
    shutil.copy(source / "IMG_4214.jpg", source / name)
    with open(source / name, "ab") as f:
        f.write(b"x")


def test_the_hidden_companion_is_saved_for_every_reader(library, source):
    """The page reads on another connection: the link was not committed."""
    import sqlite3

    conn, root = library
    _picture(source / "IMG_4214.jpg", 1)
    _companion(source, "IMG_4214_1.jpg")
    import_folder(conn, str(source), root, import_live_photo_sidecars=True)
    other = sqlite3.connect(os.path.join(root, "data", "photopicker.db"))
    try:
        assert _visible(other) == ["IMG_4214.jpg"]
    finally:
        other.close()


def test_a_companion_that_arrives_after_its_photo_is_hidden_too(library, source):
    conn, root = library
    _picture(source / "IMG_4214.jpg", 1)
    import_folder(conn, str(source), root, import_live_photo_sidecars=True)
    _companion(source, "IMG_4214_1.jpg")
    result = import_folder(conn, str(source), root, import_live_photo_sidecars=True)
    assert result.imported == 1
    assert _visible(conn) == ["IMG_4214.jpg"]


def test_a_companion_renamed_on_arrival_is_still_matched_to_its_photo(library, source):
    """A stray file had its name in the library folder, so its copy got
    another name: the pair is found by the names the rows keep."""
    conn, root = library
    _picture(source / "IMG_4214.jpg", 1)
    import_folder(conn, str(source), root, import_live_photo_sidecars=True)
    _picture(os.path.join(root, "photos", "source", "IMG_4214_1.jpg"), 9)  # not a row
    _companion(source, "IMG_4214_1.jpg")
    import_folder(conn, str(source), root, import_live_photo_sidecars=True)
    assert _visible(conn) == ["IMG_4214.jpg"]


def test_stopping_while_pictures_are_compared_counts_as_cancelled(library, source):
    conn, root = library
    _picture(source / "IMG_4214.jpg", 1)
    _companion(source, "IMG_4214_1.jpg")
    copied: list[int] = []
    result = import_folder(
        conn,
        str(source),
        root,
        import_live_photo_sidecars=True,
        on_progress=lambda done, *_: copied.append(done),
        cancel_check=lambda: len(copied) == 2,  # after the last copy
    )
    assert result.imported == 2 and result.cancelled
