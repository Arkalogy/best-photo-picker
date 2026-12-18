"""Which cached scores were made without a scoring model that can run
now, and must be made again with it.

A new install scores its first import before any license is accepted:
the face, expression, pose and composition models are refused, so the
photo is scored without them. The analysis cache is keyed by path, size
and modified time only, so without a mark those scores would come back
unchanged after the user accepts the licenses and analyzes again.

Each cached result therefore carries the ids of the scoring models that
were refused when it was made (:data:`STAMP_KEY`), and of the allowed
ones whose file wasn't on this computer (:data:`MISSING_KEY`: a download
that failed). A cached result is stale when one of those models could
take part now: its license allows it, its file arrived, and it is
switched on. A model that is switched off changes no score, so accepting
its license or downloading it makes nothing stale until it is turned on.

Results cached before this mark existed carry none. One of those with
no face found may be such a first-import score, so it is made again,
once, when a face detector may load; the new result carries a mark.
"""

from __future__ import annotations

import threading
from typing import Any

#: Key holding the refused model ids inside a cached result. Removed
#: before the result is handed to a caller.
STAMP_KEY = "_license_blocked"

#: Key holding the ids of allowed models whose file was missing. Removed
#: the same way.
MISSING_KEY = "_models_missing"

#: Registry kinds that never take part in scoring a photo.
NOT_SCORING_KINDS = frozenset({"face_embedder", "semantic_search", "inpainter"})

#: Switches of the built-in scoring models that no registered detector or
#: scorer names by model id (those carry their own switch).
_HELPER_SWITCHES = {
    "mediapipe_face_landmarker": "model_face_landmarker",
    "mediapipe_hand_landmarker": "model_hand_landmarker",
    "mediapipe_pose_landmarker_lite": "model_pose",
    "mediapipe_selfie_segmenter": "model_segmentation",
    "nudenet_320n": "model_nudity",
    "ultralytics_yolov11n_pets": "model_pets",
}

_memo_lock = threading.Lock()
_memo: tuple[Any, frozenset[str], bool] | None = None


def _refused() -> tuple[frozenset[str], bool]:
    """(ids of the scoring models a license gate refuses right now,
    whether any face detector may load).

    Worked out again only when the acceptance log, the use-context
    declaration or the registry's entries change, so scoring a photo
    costs two ``stat`` calls.
    """
    global _memo
    from bpp.registry.model_registry import list_entries
    from bpp.registry.policy import is_load_blocked
    from bpp.scoring.model_load_gate import _inputs_signature

    entries = [e for e in list_entries() if e.kind not in NOT_SCORING_KINDS]
    key = (_inputs_signature(), tuple((e.id, e.status) for e in entries))
    with _memo_lock:
        if _memo is not None and _memo[0] == key:
            return _memo[1], _memo[2]
    blocked = frozenset(e.id for e in entries if is_load_blocked(e.id))
    faces_usable = any(e.kind == "face_detector" and e.id not in blocked for e in entries)
    with _memo_lock:
        _memo = (key, blocked, faces_usable)
    return blocked, faces_usable


def blocked_scoring_models() -> frozenset[str]:
    """Ids of the scoring models a license gate refuses right now. Read
    it before scoring a photo and hand it to :func:`with_license_stamp`,
    so the mark is the state the photo was scored under."""
    return _refused()[0]


def _missing_models(ids: frozenset[str] | None = None) -> frozenset[str]:
    """Ids of the scoring models with a file that isn't on this computer
    (only those in ``ids`` when given)."""
    from bpp.registry.model_registry import get_entry
    from bpp.scoring.model_lifecycle import (
        ModelRegistry,
        bundled_path_of,
        declared_legal_id,
        ensure_builtin_model_files_registered,
        file_present,
    )

    ensure_builtin_model_files_registered()
    missing = set()
    for file in ModelRegistry.all():
        model_id = declared_legal_id(file)
        if model_id is None or (ids is not None and model_id not in ids):
            continue
        entry = get_entry(model_id)
        if entry is None or entry.kind in NOT_SCORING_KINDS:
            continue
        if not file_present(file.path, bundled_path_of(file)):
            missing.add(model_id)
    return frozenset(missing)


def _switched_on(model_id: str, model_toggles: dict[str, Any]) -> bool:
    """Whether this run uses the model. One with no switch is always on."""
    from bpp.scoring.face_detector_registry import list_detectors
    from bpp.scoring.registry import iter_scorers

    switch = _HELPER_SWITCHES.get(model_id)
    if switch is None:
        for user in (*list_detectors(), *iter_scorers()):
            if user.registry_id == model_id:
                switch = user.toggle_key
                break
    return switch is None or bool(model_toggles.get(switch, True))


def with_license_stamp(
    result: dict[str, Any],
    refused: frozenset[str],
    earlier: dict[str, Any] | None = None,
    model_toggles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A copy of ``result`` to cache, marked with the models that were
    ``refused`` when its scoring started and the allowed ones whose file
    is still missing now that it has ended.

    ``earlier`` are the marks of the result this one replaces. A model
    named there that is switched off for this run still took no part in
    it, so its mark is kept: the result is scored again once that model
    is switched on."""
    toggles = model_toggles or {}
    still_out = {
        m
        for key in (STAMP_KEY, MISSING_KEY)
        for m in (earlier or {}).get(key) or []
        if isinstance(m, str) and not _switched_on(m, toggles)
    }
    return {
        **result,
        STAMP_KEY: sorted(refused),
        MISSING_KEY: sorted((_missing_models() | still_out) - refused),
    }


def take_marks(cached: dict[str, Any]) -> dict[str, Any]:
    """Remove the marks from ``cached`` and return them, so the caller
    gets a clean result and can still save it with its marks."""
    return {key: cached.pop(key) for key in (STAMP_KEY, MISSING_KEY) if key in cached}


def is_stale(
    cached: dict[str, Any], marks: dict[str, Any], model_toggles: dict[str, Any] | None = None
) -> bool:
    """True when ``cached`` was scored without a model that can take part
    in a run with these switches."""
    toggles = model_toggles or {}
    blocked, faces_usable = _refused()
    stamp = marks.get(STAMP_KEY)
    if not isinstance(stamp, list):  # cached before the mark existed
        return faces_usable and not cached.get("face_count")
    if any(m not in blocked and _switched_on(m, toggles) for m in stamp):
        return True
    absent = marks.get(MISSING_KEY)
    if not isinstance(absent, list):
        return False
    waiting = frozenset(m for m in absent if m not in blocked and _switched_on(m, toggles))
    return bool(waiting) and bool(waiting - _missing_models(waiting))


def _reset_for_tests() -> None:
    global _memo
    with _memo_lock:
        _memo = None
