"""Re-extract faces checks that its model can run before it deletes the
stored faces. It deleted them, then the extraction refused to run and
said the faces were kept."""

from __future__ import annotations

import sqlite3

import pytest

from bpp.errors import ConflictError

PRESENT, ABSENT, BLOCKED, BROKEN = "present", "absent", "blocked", "broken"


@pytest.fixture
def library(tmp_path, monkeypatch):
    """A library with one unmarked face; ``set_up(sface, dlib=True)``."""
    from bpp.scoring import face_embed  # first: the two import each other
    from bpp.scoring import face_embed_sface_runtime as runtime
    from bpp.web import face_retry_preflight as preflight

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE face_embeddings (id INTEGER PRIMARY KEY, producing_model_id TEXT)")
    conn.execute("INSERT INTO face_embeddings (producing_model_id) VALUES (NULL)")

    def set_up(sface: str, dlib: bool = True, **settings: str) -> sqlite3.Connection:
        file = tmp_path / "sface.onnx"
        if sface != ABSENT:
            file.write_bytes(b"model")
        monkeypatch.setattr(runtime, "_SFACE_MODEL_PATH", str(file))
        monkeypatch.setattr("bpp.registry.policy.is_load_blocked", lambda _id: sface == BLOCKED)
        monkeypatch.setattr(face_embed, "_reset_sface_cache", lambda: None)
        monkeypatch.setattr(face_embed, "_sface_loads", lambda: sface == PRESENT)
        # A failed load leaves SFace marked unavailable in this process.
        monkeypatch.setattr(face_embed, "_sface_available", lambda: sface == PRESENT)
        monkeypatch.setattr(preflight, "_dlib_can_run", lambda: dlib)
        for key, value in settings.items():
            conn.execute(
                "INSERT INTO settings VALUES (?, ?)", (f"face_embedding_method{key}", value)
            )
        return conn

    return set_up


@pytest.mark.parametrize(
    ("sface", "dlib", "settings", "says"),
    [
        (ABSENT, True, {}, "isn't on this computer"),  # nothing recorded, download failed
        (ABSENT, True, {"": "sface"}, "isn't on this computer"),
        (BROKEN, True, {"": "sface"}, "couldn't load"),
        (BLOCKED, True, {"": "sface"}, "license"),
        (BROKEN, False, {}, "couldn't load"),  # the default can't run, and no dlib to fall back on
        (BLOCKED, False, {}, "license"),
        (PRESENT, False, {"": "dlib"}, "dlib"),  # dlib picked, and it is gone
        (ABSENT, False, {"_extracted": "dlib"}, "isn't on this computer"),
        (PRESENT, True, {"": "gone_plugin"}, "plugin that isn't loaded"),
    ],
)
def test_it_refuses_while_the_faces_are_still_there(library, sface, dlib, settings, says):
    from bpp.web.face_retry_preflight import refuse_if_extraction_cannot_run

    conn = library(sface, dlib, **settings)
    with pytest.raises(ConflictError) as refusal:
        refuse_if_extraction_cannot_run(conn)
    assert says in refusal.value.user_message, refusal.value.user_message
    assert "faces are kept" in refusal.value.user_message


@pytest.mark.parametrize(
    ("sface", "dlib", "settings"),
    [
        (PRESENT, False, {}),
        (PRESENT, False, {"": "sface"}),
        (ABSENT, True, {"_extracted": "dlib"}),  # a dlib library goes on with dlib
        (ABSENT, True, {"": "dlib"}),
        (BROKEN, True, {}),  # here and can't run: dlib it is
        (BLOCKED, True, {}),
        (ABSENT, False, {"": "buffalo_s"}),  # the extraction checks its own
    ],
)
def test_it_lets_an_extraction_that_can_run_through(library, sface, dlib, settings):
    from bpp.web.face_retry_preflight import refuse_if_extraction_cannot_run

    refuse_if_extraction_cannot_run(library(sface, dlib, **settings))


def test_what_only_the_faces_said_about_their_model_outlives_them(library):
    """Faces marked as dlib's, nothing else recorded, SFace's file absent:
    once they were deleted nothing said "dlib" any more, and the
    extraction refused to go on."""
    from bpp.web.face_phase_classes import _default_waiting_for_its_file
    from bpp.web.face_retry_preflight import (
        keep_who_made_the_faces,
        refuse_if_extraction_cannot_run,
    )

    conn = library(ABSENT)
    conn.execute("UPDATE face_embeddings SET producing_model_id = 'dlib'")
    refuse_if_extraction_cannot_run(conn)
    keep_who_made_the_faces(conn)
    conn.execute("DELETE FROM face_embeddings")
    assert _default_waiting_for_its_file(conn, "dlib") is None


def test_nothing_is_recorded_for_faces_that_say_nothing(library):
    from bpp.web.face_retry_preflight import keep_who_made_the_faces

    conn = library(PRESENT)
    keep_who_made_the_faces(conn)
    assert conn.execute("SELECT * FROM settings").fetchall() == []


def test_the_route_checks_before_it_wipes():
    """The check is worth nothing after the wipe, or not called at all."""
    import inspect

    from bpp.web import bp_faces_extract

    body = inspect.getsource(bp_faces_extract.api_faces_retry)
    check, wipe = "refuse_if_extraction_cannot_run(ctx", "_wipe_faces_and_restart(ctx"
    assert check in body and wipe in body
    assert body.index(check) < body.index(wipe)
