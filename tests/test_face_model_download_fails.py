"""A face model download that fails: the analysis says so and goes on
without grouping faces, and the next one fetches the model again."""

from __future__ import annotations

import io
import os
import sqlite3
from typing import ClassVar
from unittest.mock import patch

import pytest

from bpp.utils import download as dl

GOOD = b"good model bytes"


@pytest.fixture(autouse=True)
def _no_skipped_downloads(monkeypatch):
    monkeypatch.setenv("BPP_SKIP_DOWNLOADS", "")


def _library() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    return conn


# ── a dropped connection is not a tampered file ──────────────────────


class _CutShort(io.BytesIO):
    """A response whose server announced more bytes than arrived."""

    headers: ClassVar[dict[str, str]] = {"Content-Length": str(len(GOOD) * 10)}


def test_a_dropped_connection_is_reported_as_one(tmp_path):
    dest = tmp_path / "m.onnx"
    with (
        patch.object(dl, "_run_policy_gate"),
        patch.object(dl.urllib.request, "urlopen", return_value=_CutShort(GOOD)),
        pytest.raises(ConnectionError) as failure,
    ):
        dl.download_file("https://example.com/m.onnx", str(dest), registry_id="x", sha256="0" * 64)
    assert dl.plain_reason(failure.value) == "the connection dropped"
    assert not dest.exists()


def test_a_dropped_face_model_download_does_not_stop_the_analysis(tmp_path, monkeypatch):
    """It was taken for a tampered file, which fails the whole analysis."""
    from bpp.scoring import face_embed_sface_runtime as sface

    monkeypatch.setattr(sface, "_SFACE_MODEL_PATH", str(tmp_path / "sface.onnx"))
    monkeypatch.setattr(sface, "_enforce_sface_policy", lambda: None)
    with (
        patch.object(dl, "_run_policy_gate"),
        patch("bpp.registry.policy.is_load_blocked", return_value=False),
        patch.object(dl.urllib.request, "urlopen", return_value=_CutShort(GOOD)),
    ):
        assert sface.ensure_sface_model(), "the user has to be told"
    assert list(tmp_path.glob("sface*")) == [], "no partial file may stay"


@pytest.mark.parametrize("license_blocked", [False, True])
def test_a_failed_download_does_not_make_dlib_the_librarys_model(monkeypatch, license_blocked):
    """The next analysis has to fetch SFace again, not find dlib recorded.
    With SFace's license not accepted, dlib is a fair choice."""
    from bpp.errors import BppError
    from bpp.web import face_phase_classes as phases

    conn = _library()
    monkeypatch.setattr(phases, "embedding_method", lambda conn: "dlib")
    monkeypatch.setattr("bpp.registry.policy.is_load_blocked", lambda _id: license_blocked)
    if license_blocked:
        assert phases.MethodReconcilerPhase._resolve(conn) == "dlib"
    else:
        with pytest.raises(BppError, match="sface"):
            phases.MethodReconcilerPhase._resolve(conn)


def test_the_face_step_does_not_repeat_a_failed_face_model_download(monkeypatch):
    """It ran without any status: the page looked stuck."""
    from bpp.web import face_worker
    from bpp.web.analyze_model_preflight import apply_run_download_skips

    said: list[dict] = []
    monkeypatch.setattr("bpp.scoring.face.ensure_face_models", lambda toggles: [])
    monkeypatch.setattr("bpp.scoring.face_embed.ensure_sface_model", lambda: ["no model"])
    config = face_worker.prepare_face_models(said.append, {})
    apply_run_download_skips(config)
    assert "sface_yunet" in os.environ["BPP_SKIP_DOWNLOADS"]
    assert {"type": "warning", "message": "no model"} in said


@pytest.mark.parametrize(("on_disk", "maker"), [(True, "sface"), (False, "dlib")])
def test_unmarked_faces_are_not_credited_to_a_model_that_was_never_here(
    tmp_path, monkeypatch, on_disk, maker
):
    """A pick records who made the stored faces. Crediting dlib's to SFace
    would mix the two models' faces in the next analysis."""
    from bpp.scoring import face_embed
    from bpp.scoring.face_threshold import remember_faces_method

    conn = _library()
    file = tmp_path / "sface.onnx"
    if on_disk:
        file.write_bytes(b"model")
    monkeypatch.setattr(face_embed, "_SFACE_MODEL_PATH", str(file))
    monkeypatch.setattr(face_embed, "_sface_available", lambda: True)
    conn.execute("CREATE TABLE face_embeddings (id INTEGER PRIMARY KEY, producing_model_id TEXT)")
    conn.execute("INSERT INTO face_embeddings (producing_model_id) VALUES (NULL)")
    remember_faces_method(conn)
    key = "face_embedding_method_extracted"
    assert conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()[0] == maker


@pytest.mark.parametrize(("picked", "skipped"), [(None, True), ("sface", True), ("dlib", False)])
def test_the_analysis_skips_only_the_face_step_that_needs_the_model(monkeypatch, picked, skipped):
    """It failed the whole analysis after the photos were scored, and
    left a face step to resume on the next start."""
    from bpp.web import analyze_face_extract, analyze_phases

    conn = _library()
    if picked:
        conn.execute("INSERT INTO settings VALUES ('face_embedding_method', ?)", (picked,))
    ran: list[int] = []
    monkeypatch.setattr("bpp.scoring.face_embed._sface_available", lambda: True)
    monkeypatch.setattr(
        analyze_face_extract,
        "run_face_extraction_subprocess",
        lambda photos, *a, **kw: (ran.append(len(photos)), (2, 1, 0))[1],
    )
    photos = [{"filepath": "/a.jpg", "face_count": 2}]
    result = analyze_phases.run_face_phase(
        conn, photos, {"model_sface": False}, emit=lambda msg: None, cancel_event=None
    )
    assert (result, ran) == (((0, 0), []) if skipped else ((2, 1), [1]))
