"""A second export to a folder that already holds one gets a folder of
its own: photos dropped from the picks don't stay beside the new ones."""

from __future__ import annotations

import os

import pytest

from bpp.output import export_repeat
from bpp.output.export import export_selected
from tests._export_utils_shared import _make_selected


@pytest.fixture
def exported(tmp_path):
    """Three photos exported to ``out``; returns (photos, out)."""
    photos = _make_selected(tmp_path, n=3)
    out = str(tmp_path / "out")
    export_selected(photos, photos, out, gallery=True)
    return photos, out


def _names(folder: str) -> list[str]:
    return sorted(os.listdir(os.path.join(folder, "selected")))


def test_dropped_photos_are_not_in_the_second_export(exported):
    photos, out = exported
    before = _names(out)
    again = export_repeat.folder_for_export(out, "key")
    assert os.path.dirname(again) == out
    export_selected(photos[:1], photos, again, gallery=True)
    assert len(_names(again)) == 1
    assert len(os.listdir(os.path.join(again, "thumbnails"))) == 1
    assert _names(out) == before, "the earlier export is left as it is"


def test_a_scan_of_the_folder_reads_neither_export(exported):
    from bpp.io_scan import scan_images

    photos, out = exported
    export_selected(photos, photos, export_repeat.folder_for_export(out, "key"), gallery=True)
    assert scan_images(out, extensions=["jpg"], recursive=True) == []


def test_a_folder_without_an_earlier_export_is_used_as_is(tmp_path):
    new = str(tmp_path / "new")
    assert export_repeat.folder_for_export(new, "key") == new
    mine = tmp_path / "mine" / "selected"
    mine.mkdir(parents=True)
    (mine / "holiday.jpg").write_bytes(b"x")  # the user's own folder of that name
    assert export_repeat.folder_for_export(str(tmp_path / "mine"), "key") == str(tmp_path / "mine")


def test_an_emptied_export_folder_is_used_again(exported):
    _photos, out = exported
    for name in _names(out):
        os.remove(os.path.join(out, "selected", name))
    assert export_repeat.folder_for_export(out, "key") == out


def test_two_exports_in_one_second_get_two_folders(exported, monkeypatch):
    import datetime

    class Frozen(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 17, 8, 0, 0)

    monkeypatch.setattr(export_repeat._dt, "datetime", Frozen)
    _photos, out = exported
    first = export_repeat.folder_for_export(out, "key")
    os.mkdir(first)
    second = export_repeat.folder_for_export(out, "key")
    assert os.path.basename(first) == "export-20261217-080000"
    assert os.path.basename(second) == "export-20261217-080000-2"


def test_the_command_line_says_the_folder_holds_an_export(exported, caplog):
    _photos, out = exported
    export_repeat.warn_if_repeated(out)
    assert "already holds an export" in caplog.text


def test_the_app_gives_the_second_export_its_own_folder(tmp_path):
    from bpp.web.app import create_app
    from bpp.web.state import get_ctx

    root = tmp_path / "lib"
    for d in ("photos", "data", "cache", "logs"):
        (root / d).mkdir(parents=True)
    app = create_app(library_path=str(root))
    app.config["TESTING"] = True
    photos = _make_selected(root / "photos", n=2)
    with app.app_context():
        get_ctx().state["analysis"] = photos
    out = str(root / "out")
    folders = []
    with app.test_client() as client:
        for picks in (photos, photos[:1]):
            reply = client.post(
                "/api/v1/export",
                json={"outdir": out, "selected_paths": [p["filepath"] for p in picks]},
            )
            assert reply.status_code == 200, reply.data
            folders.append(reply.get_json()["outdir"])
    assert folders[0] == out
    assert os.path.dirname(folders[1]) == out
    assert [len(_names(f)) for f in folders] == [2, 1]


def test_an_interrupted_export_is_finished_where_it_was(tmp_path):
    import threading

    photos = _make_selected(tmp_path, n=3)
    out = str(tmp_path / "out")
    stop = threading.Event()
    export_selected(
        photos, photos, out, on_progress=lambda *_: stop.set(), cancel_event=stop, gallery=True
    )
    assert len(_names(out)) == 1
    same = export_repeat.export_key(photos, "copy", "original")
    other = export_repeat.export_key(photos[1:], "copy", "original")
    assert export_repeat.folder_for_export(out, other) != out, "other picks: not mixed in"
    assert export_repeat.folder_for_export(out, same) == out
    export_selected(photos, photos, out, gallery=True)
    assert len(_names(out)) == 3
    assert export_repeat.folder_for_export(out, same) != out, "finished: the next one is new"


def test_an_interrupted_export_in_its_own_folder_is_finished_there(exported):
    _photos, out = exported
    nested = export_repeat.folder_for_export(out, "key")
    export_repeat.mark_export_folder(nested, unfinished="key")
    assert export_repeat.folder_for_export(out, "key") == nested


def test_a_second_zip_export_does_not_replace_the_first_archive(tmp_path):
    import zipfile

    photos = _make_selected(tmp_path, n=2)
    out = str(tmp_path / "out")
    export_selected(photos, photos, out, mode="zip")
    archive = os.path.join(out, "best-photos.zip")
    before = zipfile.ZipFile(archive).namelist()
    again = export_repeat.folder_for_export(out, export_repeat.export_key(photos[:1], "zip", "x"))
    assert again != out
    export_selected(photos[:1], photos, again, mode="zip")
    assert zipfile.ZipFile(archive).namelist() == before
    assert len(zipfile.ZipFile(os.path.join(again, "best-photos.zip")).namelist()) == 1


def test_photos_kept_from_a_cancelled_zip_count_as_an_export(tmp_path):
    out = tmp_path / "out"
    (out / "selected-20260101-000000").mkdir(parents=True)
    export_repeat.mark_export_folder(str(out))
    assert export_repeat.holds_earlier_export(str(out))


@pytest.mark.parametrize("change", [{"strip_metadata": False}, {"max_size": 800}, {"quality": 60}])
def test_an_interrupted_export_is_not_finished_with_other_options(tmp_path, change):
    """Each option changes the written files (without metadata removal a
    HEIC stays a HEIC): finishing in place would leave both versions."""
    import threading

    photos = _make_selected(tmp_path, n=3)
    out = str(tmp_path / "out")
    stop = threading.Event()
    export_selected(photos, photos, out, on_progress=lambda *_: stop.set(), cancel_event=stop)
    key = export_repeat.export_key
    assert export_repeat.folder_for_export(out, key(photos, "copy", "original")) == out
    assert export_repeat.folder_for_export(out, key(photos, "copy", "original", **change)) != out


def test_a_linked_folder_is_never_picked_to_finish_an_export(exported, tmp_path):
    _photos, out = exported
    elsewhere = tmp_path / "elsewhere"
    export_repeat.mark_export_folder(str(elsewhere), unfinished="key")
    os.symlink(elsewhere, os.path.join(out, "export-linked"), target_is_directory=True)
    assert os.path.realpath(export_repeat.folder_for_export(out, "key")) != str(elsewhere.resolve())
