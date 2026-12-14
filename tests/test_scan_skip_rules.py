"""ARK-1049: a recursive scan (Import, Analyze in place, the command
line) reads only the user's own photos. It skips the app's own
libraries and cache folders, Apple Photos and other macOS package
folders, and hidden or system folders, at any depth. The rules are
listed in ``bpp/scan_skip.py``."""

from __future__ import annotations

import os

from bpp.io_scan import scan_images


def _touch(path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return str(path)


def _scan(root, **kw) -> list[str]:
    return scan_images(str(root), recursive=True, extensions=["jpg", "jpeg", "heic"], **kw)


def test_an_apple_photos_library_is_skipped(tmp_path):
    real = _touch(tmp_path / "trip" / "a.jpg")
    _touch(tmp_path / "Photos Library.photoslibrary" / "originals" / "0" / "ABC.heic")
    _touch(tmp_path / "Photos Library.photoslibrary" / "resources" / "derivatives" / "0" / "c.jpeg")
    assert _scan(tmp_path) == [real]


def test_a_photos_library_deep_in_the_tree_is_skipped(tmp_path):
    real = _touch(tmp_path / "old mac" / "keep.jpg")
    _touch(tmp_path / "old mac" / "iPhoto Library.photolibrary" / "Masters" / "x.jpg")
    _touch(tmp_path / "old mac" / "Aperture.aplibrary" / "Masters" / "y.jpg")
    _touch(tmp_path / "old mac" / "Photos.migratedphotolibrary" / "z.jpg")
    assert _scan(tmp_path) == [real]


def test_other_media_library_packages_are_skipped(tmp_path):
    # App bundles (.app, .framework) are in test_scan_skip_edges.py.
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "Catalog Previews.lrdata" / "0" / "p.jpg")
    _touch(tmp_path / "iMovie Library.imovielibrary" / "still.jpg")
    _touch(tmp_path / "Movie.fcpbundle" / "r.jpg")
    assert _scan(tmp_path) == [real]


def test_package_folders_are_matched_case_insensitively(tmp_path):
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "Old.PhotosLibrary" / "originals" / "b.jpg")
    assert _scan(tmp_path) == [real]


def test_a_bpp_library_inside_the_source_is_skipped_whole(tmp_path):
    # The ticket's repro: importing ~/Pictures, which holds the app's
    # own library (~/Pictures/BestPhotoPicker).
    real = _touch(tmp_path / "Pictures" / "IMG_1.jpg")
    lib = tmp_path / "Pictures" / "BestPhotoPicker"
    _touch(lib / "data" / "photopicker.db")
    _touch(lib / "cache" / "face_crops" / "9.jpg")
    _touch(lib / "cache" / "web_thumbs" / "123.jpg")
    _touch(lib / "photos" / "batch" / "IMG_1.jpg")
    assert _scan(tmp_path / "Pictures") == [real]


def test_a_named_skip_path_is_skipped_even_without_its_database(tmp_path):
    # The active library (or a CLI workdir) is passed in by the caller,
    # so it is skipped before its database exists.
    real = _touch(tmp_path / "a.jpg")
    _touch(tmp_path / "MyLibrary" / "photos" / "b.jpg")
    _touch(tmp_path / "out" / "best" / "c.jpg")
    found = _scan(tmp_path, skip_paths=[str(tmp_path / "MyLibrary"), str(tmp_path / "out")])
    assert found == [real]


def test_a_skip_path_above_the_scan_root_does_not_hide_the_root(tmp_path):
    # Analyze in place on the library's own photos folder.
    real = _touch(tmp_path / "lib" / "photos" / "batch" / "a.jpg")
    found = _scan(tmp_path / "lib" / "photos", skip_paths=[str(tmp_path / "lib")])
    assert found == [real]


def test_the_apps_cache_folders_are_skipped_at_any_depth(tmp_path):
    # A library copied without its database still holds the app's crops.
    real = _touch(tmp_path / "backup" / "keep.jpg")
    _touch(tmp_path / "backup" / "old library" / "cache" / "web_thumbs" / "1.jpg")
    _touch(tmp_path / "backup" / "old library" / "cache" / "face_crops" / "2.jpg")
    _touch(tmp_path / "backup" / "old library" / "cache" / "pet_crops" / "3.jpg")
    assert _scan(tmp_path) == [real]


def test_scanning_a_library_root_still_reads_its_photos(tmp_path):
    real = _touch(tmp_path / "photos" / "batch" / "a.jpg")
    _touch(tmp_path / "data" / "photopicker.db")
    _touch(tmp_path / "cache" / "web_thumbs" / "1.jpg")
    _touch(tmp_path / "logs" / "l.jpg")
    assert _scan(tmp_path) == [real]


def test_hidden_folders_are_skipped_at_any_depth(tmp_path):
    real = _touch(tmp_path / "2024" / "a.jpg")
    _touch(tmp_path / ".Trashes" / "501" / "deleted.jpg")
    _touch(tmp_path / "2024" / ".thumbnails" / "t.jpg")
    _touch(tmp_path / "2024" / ".Spotlight-V100" / "s.jpg")
    assert _scan(tmp_path) == [real]


def test_hidden_and_macos_metadata_files_are_skipped(tmp_path):
    real = _touch(tmp_path / "2024" / "a.jpg")
    _touch(tmp_path / "2024" / "._a.jpg")  # AppleDouble resource fork
    _touch(tmp_path / "2024" / ".DS_Store")
    _touch(tmp_path / "2024" / ".hidden.jpg")
    assert _scan(tmp_path) == [real]


def test_system_and_nas_folders_are_skipped(tmp_path):
    real = _touch(tmp_path / "2024" / "a.jpg")
    _touch(tmp_path / "2024" / "@eaDir" / "a.jpg" / "SYNOPHOTO_THUMB_XL.jpg")
    _touch(tmp_path / "#recycle" / "gone.jpg")
    _touch(tmp_path / "$RECYCLE.BIN" / "S-1-5" / "x.jpg")
    _touch(tmp_path / "System Volume Information" / "y.jpg")
    _touch(tmp_path / "lost+found" / "z.jpg")
    assert _scan(tmp_path) == [real]


def test_normal_nested_photo_folders_are_still_scanned(tmp_path):
    expected = sorted(
        [
            _touch(tmp_path / "2023" / "12" / "a.jpg"),
            _touch(tmp_path / "2024" / "01" / "Birthday party" / "b.jpg"),
            _touch(tmp_path / "2024" / "data" / "c.jpg"),  # a user's own "data"
            _touch(tmp_path / "Library" / "d.jpg"),
            _touch(tmp_path / "Leo.v2" / "e.jpg"),  # a dot in a plain folder name
            _touch(tmp_path / "Exports" / "photos" / "f.jpg"),
        ]
    )
    assert _scan(tmp_path) == expected


def test_import_of_a_pictures_folder_brings_only_real_photos(tmp_path):
    """End to end: import ~/Pictures into a library that lives inside it."""
    from PIL import Image

    from bpp.db.connection import init_db
    from bpp.db.library import ensure_library_dirs, import_folder

    pictures = tmp_path / "Pictures"
    lib = pictures / "BestPhotoPicker"
    dirs = ensure_library_dirs(str(lib))
    conn = init_db(os.path.join(dirs["data"], "photopicker.db"))

    def jpeg(path, color):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (16, 16), color).save(str(path), "JPEG")

    jpeg(pictures / "2024" / "real.jpg", "red")
    jpeg(lib / "cache" / "face_crops" / "9.jpg", "blue")
    jpeg(lib / "cache" / "web_thumbs" / "123.jpg", "green")
    jpeg(pictures / "Photos Library.photoslibrary" / "originals" / "0" / "ABC.jpeg", "white")
    jpeg(pictures / ".hidden" / "h.jpg", "black")

    result = import_folder(conn, str(pictures), str(lib))
    assert result.imported == 1
    assert [os.path.basename(p) for p in result.imported_paths] == ["real.jpg"]


def test_import_skips_the_target_library_even_before_it_has_a_database(tmp_path):
    from PIL import Image

    from bpp.db.connection import init_db
    from bpp.db.library import import_folder

    pictures = tmp_path / "Pictures"
    lib = pictures / "NewLibrary"
    for path, color in (
        (pictures / "real.jpg", "red"),
        (lib / "photos" / "earlier" / "x.jpg", "blue"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (16, 16), color).save(str(path), "JPEG")
    conn = init_db(str(tmp_path / "elsewhere.db"))  # no data/photopicker.db in the library

    result = import_folder(conn, str(pictures), str(lib))
    assert [os.path.basename(p) for p in result.imported_paths] == ["real.jpg"]


def test_users_own_data_and_cache_folders_at_the_top_are_read(tmp_path):
    expected = sorted(
        [
            _touch(tmp_path / "data" / "a.jpg"),
            _touch(tmp_path / "cache" / "2024" / "b.jpg"),
        ]
    )
    assert _scan(tmp_path) == expected


def test_app_data_and_cache_folders_at_the_top_are_skipped(tmp_path):
    """A library copied without its database still holds analysis files
    and the thumbnail folders: those are the app's, not photos."""
    real = _touch(tmp_path / "photos" / "a.jpg")
    _touch(tmp_path / "data" / "analysis.json")
    _touch(tmp_path / "data" / "stray.jpg")
    _touch(tmp_path / "cache" / "web_thumbs" / "t.jpg")
    _touch(tmp_path / "cache" / "stray.jpg")
    assert _scan(tmp_path) == [real]


def test_a_users_data_folder_with_an_older_database_is_read(tmp_path):
    """Older setups wrote analysis files next to the user's own photos:
    that alone does not make the folder the app's (only
    data/photopicker.db marks a library, rule 1)."""
    expected = sorted(
        [
            _touch(tmp_path / "data" / "a.jpg"),
            _touch(tmp_path / "data" / "2024" / "b.jpg"),
        ]
    )
    _touch(tmp_path / "data" / "analysis_cache.db")
    _touch(tmp_path / "data" / "analysis.json")
    assert _scan(tmp_path) == expected
