"""ARK-1049 review follow-ups: the scan skips the app's earlier outputs
and workdirs by their own files, sees through links, keeps a user's
folder that only looks like a package, matches system folders in any
letter case, never walks a link loop, and leaves out ~/Library when
the home folder is scanned on a Mac."""

from __future__ import annotations

import os

import pytest

from bpp import scan_skip
from bpp.io_scan import scan_images


def _touch(path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return str(path)


def _scan(root, **kw) -> list[str]:
    return scan_images(str(root), recursive=True, extensions=["jpg"], **kw)


@pytest.fixture()
def on_mac(monkeypatch):
    monkeypatch.setattr(scan_skip, "_is_macos", lambda: True)


@pytest.fixture()
def not_mac(monkeypatch):
    monkeypatch.setattr(scan_skip, "_is_macos", lambda: False)


# ── 2. the app's earlier outputs and workdirs, by their own files ──────────


def test_an_earlier_export_folder_inside_the_input_is_not_read_again(tmp_path):
    real = _touch(tmp_path / "2024" / "a.jpg")
    old = tmp_path / "best-of-2023"  # an earlier `bpp run --out` with another name
    _touch(old / "report.json")
    _touch(old / "report.csv")
    _touch(old / "selected" / "001_a.jpg")
    _touch(old / "selected-20261201-101500" / "002_b.jpg")
    _touch(old / "thumbnails" / "001_a.jpg")
    mine = _touch(old / "my own.jpg")  # a photo the user put next to the export
    assert _scan(tmp_path) == sorted([real, mine])


def test_a_users_selected_folder_without_export_reports_is_read(tmp_path):
    real = _touch(tmp_path / "selected" / "a.jpg")
    thumbs = _touch(tmp_path / "trip" / "thumbnails" / "b.jpg")
    assert _scan(tmp_path) == sorted([real, thumbs])


def test_a_nested_library_skips_its_own_folders_but_keeps_the_users(tmp_path):
    # `bpp serve --library ~/Photos/2024` makes a photo folder a library.
    lib = tmp_path / "2024"
    _touch(lib / "data" / "photopicker.db")
    _touch(lib / "photos" / "batch" / "copy.jpg")
    _touch(lib / "cache" / "x.jpg")
    _touch(lib / "logs" / "l.jpg")
    mine = _touch(lib / "beach.jpg")
    trip = _touch(lib / "Trip" / "a.jpg")
    assert _scan(tmp_path) == sorted([mine, trip])


def test_a_cancelled_export_inside_the_input_is_not_read_again(tmp_path):
    # A cancelled export writes no reports, only the photos done so far;
    # the folder is still recognized as the app's export.
    import threading

    from bpp.output.export import export_selected

    src = tmp_path / "Pictures"
    real = [_touch(src / "2024" / "a.jpg"), _touch(src / "2024" / "b.jpg")]
    out = src / "best-of-2024"
    cancel = threading.Event()
    result = export_selected(
        [{"filepath": p} for p in real],
        [],
        str(out),
        strip_metadata=False,
        on_progress=lambda i, _total, _name: cancel.set(),
        cancel_event=cancel,
    )
    assert result.cancelled and result.exported == 1
    assert not (out / "report.json").exists()
    assert os.listdir(out / "selected")  # the photo written before the cancel
    assert _scan(src) == sorted(real)


def test_a_nested_library_with_the_older_flat_web_thumbs_is_skipped(tmp_path):
    # Older libraries kept thumbnails in <library>/web_thumbs.
    lib = tmp_path / "2024"
    _touch(lib / "data" / "photopicker.db")
    _touch(lib / "web_thumbs" / "123.jpg")
    mine = _touch(lib / "beach.jpg")
    assert _scan(tmp_path) == [mine]


def test_a_photo_folder_holding_bare_app_databases_is_read(tmp_path):
    # Older `bpp web --workdir` and `--out` set to the photo folder wrote
    # these next to the user's photos.
    _touch(tmp_path / "Trip" / "analysis_cache.db")
    _touch(tmp_path / "Trip" / "photopicker.db")
    real = _touch(tmp_path / "Trip" / "a.jpg")
    assert _scan(tmp_path) == [real]


# ── 3. links resolved before the skip check ────────────────────────────────


def test_a_skip_path_given_by_its_real_path_is_skipped_under_a_linked_input(tmp_path):
    real_input = tmp_path / "real"
    keep = _touch(real_input / "a.jpg")
    _touch(real_input / "out" / "picked.jpg")
    link = tmp_path / "link"
    os.symlink(real_input, link)
    found = _scan(link, skip_paths=[str(real_input / "out")])
    assert found == [keep.replace(str(real_input), str(link))]


# ── 4. app-like folder names: only real bundles, only on a Mac ─────────────


def test_a_users_folder_named_like_an_app_is_read(tmp_path, on_mac):
    real = _touch(tmp_path / "Trip.App" / "a.jpg")
    plug = _touch(tmp_path / "Spark.plugin" / "b.jpg")
    assert _scan(tmp_path) == sorted([real, plug])


def test_a_real_app_bundle_is_skipped_on_a_mac(tmp_path, on_mac):
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "Some.app" / "Contents" / "Info.plist")
    _touch(tmp_path / "Some.app" / "Contents" / "Resources" / "icon.jpg")
    _touch(tmp_path / "Kit.framework" / "Resources" / "Info.plist")
    _touch(tmp_path / "Kit.framework" / "Resources" / "r.jpg")
    assert _scan(tmp_path) == [real]


def test_app_bundles_are_read_off_a_mac(tmp_path, not_mac):
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "Some.app" / "Contents" / "Info.plist")
    icon = _touch(tmp_path / "Some.app" / "Contents" / "Resources" / "icon.jpg")
    assert _scan(tmp_path) == sorted([real, icon])


def test_photo_library_packages_are_skipped_on_every_platform(tmp_path, not_mac):
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "Photos Library.photoslibrary" / "originals" / "b.jpg")
    assert _scan(tmp_path) == [real]


# ── 5. system folders in any letter case ───────────────────────────────────


def test_system_folders_match_in_any_letter_case(tmp_path):
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "$Recycle.Bin" / "S-1-5" / "x.jpg")
    _touch(tmp_path / "system volume information" / "y.jpg")
    _touch(tmp_path / "@EADIR" / "z.jpg")
    assert _scan(tmp_path) == [real]


# ── 6. link loops and ~/Library ────────────────────────────────────────────


def test_a_link_loop_is_walked_once_with_links_followed(tmp_path):
    real = _touch(tmp_path / "photos" / "a.jpg")
    os.symlink(tmp_path / "photos", tmp_path / "photos" / "again")
    os.symlink(tmp_path / "photos", tmp_path / "alias")
    found = _scan(tmp_path, follow_symlinks=True)
    assert found == [real]


def test_a_linked_file_twice_is_returned_once(tmp_path):
    real = _touch(tmp_path / "a.jpg")
    os.symlink(tmp_path / "a.jpg", tmp_path / "b.jpg")
    assert _scan(tmp_path, follow_symlinks=True) == [real]


def test_scanning_the_home_folder_on_a_mac_skips_library(tmp_path, monkeypatch, on_mac):
    monkeypatch.setenv("HOME", str(tmp_path))
    real = _touch(tmp_path / "Pictures" / "a.jpg")
    _touch(tmp_path / "Library" / "Caches" / "x.jpg")
    assert _scan(tmp_path) == [real]


def test_a_library_folder_elsewhere_is_read(tmp_path, monkeypatch, on_mac):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    real = _touch(tmp_path / "Library" / "a.jpg")
    assert _scan(tmp_path) == [real]
