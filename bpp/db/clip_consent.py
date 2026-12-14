"""Has the owner approved the smart search (CLIP) download?

The rule every path that could fetch the smart search files checks
before it does: the web endpoints, analysis, search, and the Documents
smart album here in the DB layer (which is why it lives here, not in
``bpp.web``). The full story is in :mod:`bpp.web.clip_consent`.

* ``"granted"`` in the library settings: yes.
* ``"declined"`` (the owner chose Skip): no.
* Never asked, with the visual encoder on disk: yes, from before this
  prompt existed (they set smart search up).
* Files all on disk: nothing would download, so always allowed.
"""

from __future__ import annotations

from typing import Any

#: Library setting holding the owner's answer ("granted" / "declined").
CONSENT_KEY = "clip_download_consent"
GRANTED = "granted"
DECLINED = "declined"
#: The Smart search switch in Settings → Models.
TOGGLE_KEY = "model_clip"
#: The registry entry every smart search file belongs to.
CLIP_LEGAL_ID = "openai_clip_vit_b32_onnx"


def missing_clip_files() -> list[Any]:
    """The smart search files not on disk yet (manifest entries)."""
    from bpp.scoring.model_manifest import all_models

    return [m for m in all_models() if m.legal_entry_id == CLIP_LEGAL_ID and not m.is_present()]


def consent(conn) -> str | None:
    """The stored answer: ``"granted"``, ``"declined"`` or None (never asked)."""
    from bpp.db.settings import get_setting

    return get_setting(conn, CONSENT_KEY)


def _already_has_smart_search(missing: list[Any]) -> bool:
    """The visual encoder is on disk: smart search was set up before."""
    from bpp.scoring.model_manifest import CLIP_VISUAL_NAME

    return all(m.name != CLIP_VISUAL_NAME for m in missing)


def approved(conn, missing: list[Any]) -> bool:
    """The owner said yes: now, or earlier by setting smart search up."""
    answer = consent(conn)
    if answer == GRANTED:
        return True
    return answer != DECLINED and _already_has_smart_search(missing)


def download_allowed(conn) -> bool:
    """True when using smart search downloads nothing, or the owner said
    yes (now, or earlier by setting it up; see the module docstring)."""
    missing = missing_clip_files()
    return not missing or approved(conn, missing)
