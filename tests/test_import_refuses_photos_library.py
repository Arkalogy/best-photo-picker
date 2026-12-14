"""ARK-1049: Import (and the command line) refuse an Apple Photos
library as the source and say why, instead of copying its internal
originals and preview files."""

# Shared fixtures are imported by name and re-bound as test parameters.
# ruff: noqa: F811

from __future__ import annotations

import argparse
import os

from tests._bp_analysis_photos_shared import _suppress_config, bare_app  # noqa: F401


def test_import_refuses_a_photos_library_source(bare_app):
    app, d = bare_app
    source = os.path.join(d, "Photos Library.photoslibrary")
    os.makedirs(os.path.join(source, "originals"))
    with app.test_client() as c:
        resp = c.post("/api/v1/import", json={"source_dir": source})
    assert resp.status_code == 400
    assert "export the photos from Photos first" in resp.get_json()["error"]


def test_import_refuses_a_folder_inside_a_photos_library(bare_app):
    app, d = bare_app
    source = os.path.join(d, "Photos Library.photoslibrary", "originals")
    os.makedirs(source)
    with app.test_client() as c:
        resp = c.post("/api/v1/import", json={"source_dir": source})
    assert resp.status_code == 400
    assert "Apple Photos" in resp.get_json()["error"]


def test_cli_analyze_refuses_a_photos_library(tmp_path):
    from bpp import commands

    source = tmp_path / "Photos Library.photoslibrary"
    (source / "originals").mkdir(parents=True)
    (source / "originals" / "a.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 32)
    ns = argparse.Namespace(
        input=str(source),
        out=str(tmp_path / "work"),
        config=None,
        max=0,
        workers=1,
        debug=False,
        dry_run=True,
        extensions=".jpg",
    )
    assert commands.do_analyze(ns) == 1
