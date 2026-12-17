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
