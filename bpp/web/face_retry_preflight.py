"""Before "Re-extract faces" deletes the stored faces: can the model that
will make the new ones run?

The extraction resolves its model after the wipe
(``MethodReconcilerPhase._resolve``) and refuses to run when the picked
or default model can't. Found that late, every face is already gone.
This is the same decision, taken first, without downloading anything.
"""

from __future__ import annotations

import sqlite3

from bpp.errors import ConflictError


def _dlib_can_run() -> bool:
    from bpp.scoring.face_recognition_loader import load_face_recognition

    return load_face_recognition() is not None


def _why_sface_cannot_run() -> str | None:
    """None when SFace's license is accepted, its file is here and it loads."""
    from bpp.registry.policy import is_load_blocked
    from bpp.scoring import face_embed
    from bpp.scoring.face_embed_sface_runtime import sface_file_present

    if is_load_blocked("sface_yunet"):
        return "is switched off; its license needs accepting (Settings → Models)"
    if not sface_file_present():
        return "isn't on this computer yet; Analyze downloads it"
    face_embed._reset_sface_cache()  # an earlier failure says nothing about the file now
    if not face_embed._sface_loads():
        return "couldn't load; its file may need downloading again (Settings → Models)"
    return None


def _why_not(conn: sqlite3.Connection) -> str | None:
    """Why the extraction could not run, or None."""
    from bpp.scoring.face_embed_sface_runtime import sface_file_present
    from bpp.web.face_phase_classes import _default_waiting_for_its_file

    row = conn.execute("SELECT value FROM settings WHERE key='face_embedding_method'").fetchone()
    picked = row[0] if row else None
    if picked not in (None, "", "sface", "dlib"):
        from bpp.scoring.face_embed import is_known_method

        if is_known_method(picked):
            return None  # another embedder: its own checks run in the extraction
        return (
            f"The face model {picked!r} comes from a plugin that isn't loaded. Enable "
            "plugins (BPP_ENABLE_PLUGINS=1) or pick another model in Settings → Models."
        )
    why = None
    if picked != "dlib":
        why = _why_sface_cannot_run()
        if why is None:
            return None
        waiting = not sface_file_present() and _default_waiting_for_its_file(conn, "dlib")
        if picked == "sface" or waiting:
            return f"The face recognition model {why}."
    # dlib makes the faces: picked, or the fallback for a default that can't run.
    if _dlib_can_run():
        return None
    if why:
        return f"The face recognition model {why}."
    return "The dlib face model this library uses isn't installed (bppicker[dlib])."


def refuse_if_extraction_cannot_run(conn: sqlite3.Connection) -> None:
    why = _why_not(conn)
    if why:
        raise ConflictError(
            "The face model can't run; re-extract refused before the wipe",
            user_message=f"{why} Nothing was changed: your faces are kept.",
            blocker="face_model_missing",
        )


def keep_who_made_the_faces(conn: sqlite3.Connection) -> None:
    """Record the stored faces' embedder before they are deleted, when
    only the faces themselves say it (their producer tags). The extraction
    that follows reads it to decide whether dlib may go on. Does NOT commit."""
    from bpp.scoring.face_threshold import _EXTRACTED_METHOD_KEY, _setting, faces_evidence

    known = faces_evidence(conn)
    if known and not _setting(conn, _EXTRACTED_METHOD_KEY):
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (_EXTRACTED_METHOD_KEY, known),
        )
