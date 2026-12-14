"""Consent for the smart search (CLIP) model download.

The smart search files are the largest download the app makes: about
600 MB from huggingface.co, plus the tokenizer vocabulary from OpenAI's
CDN. The app fetches none of them until the owner says yes, either in
the smart search prompt shown after an import or analysis, or by ticking
smart search in the Analyze prompt.

The answer is stored in the library's settings so it is asked once:

* ``download`` keeps ``clip_download_consent = "granted"`` (and the
  Smart search switch on).
* ``skip`` keeps ``"declined"`` and turns the Smart search switch
  (``model_clip``) off, so neither the prompt nor an analysis brings the
  download back. Turning the switch on again in Settings → Models asks
  again before anything downloads.

Files already on disk need no consent: nothing is downloaded. And a
visual encoder already on disk counts as an earlier yes (it was fetched
after the Analyze prompt, before this prompt existed): such users keep
indexing new imports, and their first search may still fetch the text
encoder, unless they chose "skip" since.

Every path that can start the download checks first: the
``/api/v1/clip/extract`` endpoint, the search-index phase of an
analysis, text search and the Documents smart album. The rule itself
lives in :mod:`bpp.db.clip_consent` so the DB layer can use it. The
CLI (``bpp analyze`` / ``bpp run``) still downloads without asking, as
the README says.
"""

from __future__ import annotations

from typing import Any

from bpp.db.clip_consent import (  # noqa: F401  (re-exported)
    CLIP_LEGAL_ID,
    CONSENT_KEY,
    DECLINED,
    GRANTED,
    TOGGLE_KEY,
    approved,
    consent,
    download_allowed,
    missing_clip_files,
)
from bpp.errors import ConsentNeededError, ValidationError

CHOICES = ("download", "skip")


def require_download_consent(conn) -> None:
    """Refuse (409 ``consent_needed``) a smart search download the owner
    hasn't approved. Nothing is fetched before this passes."""
    missing = missing_clip_files()
    if missing and not approved(conn, missing):
        total = round(sum(m.size_mb for m in missing))
        raise ConsentNeededError(
            "Smart search download not approved",
            user_message=(
                f"Smart search needs a one-time {total} MB download. "
                "Approve it when asked, then try again."
            ),
            size_mb=total,
        )


def smart_search_on(config) -> bool:
    """The Smart search switch (on unless switched off)."""
    from bpp.scoring.toggles import toggle_on

    return toggle_on(config.get(TOGGLE_KEY, True))


def consent_state(conn, config) -> dict[str, Any]:
    """What the smart search prompt shows: each file still to download
    (name, size, host), the total, the stored answer and the switch."""
    missing = missing_clip_files()
    return {
        "needs_consent": bool(missing) and not approved(conn, missing),
        "consent": consent(conn),
        "enabled": smart_search_on(config),
        "files": [{"name": m.name, "size_mb": m.size_mb, "host": m.host} for m in missing],
        "total_mb": round(sum(m.size_mb for m in missing), 1),
    }


def record_explicit_download(conn, legal_id: str) -> None:
    """A Download click on a smart search file in Settings → Models is
    the owner's yes: store it, so search and indexing may use the files."""
    from bpp.db.settings import set_setting

    if legal_id == CLIP_LEGAL_ID:
        set_setting(conn, CONSENT_KEY, GRANTED)


def record_choice(conn, choice: str) -> None:
    """Store the owner's answer. ``skip`` also switches smart search off."""
    from bpp.db.settings import set_settings

    if choice not in CHOICES:
        raise ValidationError(
            "choice must be 'download' or 'skip'", field="choice", value=str(choice)
        )
    if choice == "download":
        set_settings(conn, {CONSENT_KEY: GRANTED, TOGGLE_KEY: "true"})
    else:
        set_settings(conn, {CONSENT_KEY: DECLINED, TOGGLE_KEY: "false"})
