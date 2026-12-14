"""Which cached scores were made while a scoring model's license was
not accepted, and must be made again once it is.

A new install scores its first import before any license is accepted:
the face, expression, pose and composition models are refused, so the
photo is scored without them. The analysis cache is keyed by path, size
and modified time only, so without a mark those scores would come back
unchanged after the user accepts the licenses and analyzes again.

Each cached result therefore carries the ids of the scoring models that
were refused when it was made (:data:`STAMP_KEY`). A cached result is
stale when one of those models is no longer refused.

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

#: Registry kinds that never take part in scoring a photo.
NOT_SCORING_KINDS = frozenset({"face_embedder", "semantic_search", "inpainter"})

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


def with_license_stamp(result: dict[str, Any], refused: frozenset[str]) -> dict[str, Any]:
    """A copy of ``result`` to cache, marked with the models that were
    ``refused`` when its scoring started."""
    return {**result, STAMP_KEY: sorted(refused)}


def license_stale(cached: dict[str, Any]) -> bool:
    """True when ``cached`` was scored without a model that may load now.

    Takes the mark out of ``cached`` either way, so a result that is
    still good goes to the caller without it.
    """
    stamp = cached.pop(STAMP_KEY, None)
    blocked, faces_usable = _refused()
    if not isinstance(stamp, list):  # cached before the mark existed
        return faces_usable and not cached.get("face_count")
    return any(model_id not in blocked for model_id in stamp)


def _reset_for_tests() -> None:
    global _memo
    with _memo_lock:
        _memo = None
