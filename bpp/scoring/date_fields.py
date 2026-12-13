"""The date fields of an analysis result (ARK-1048).

One place builds ``date`` / ``date_day`` / ``date_month`` /
``date_source`` for a scored photo or video, so the image and video
paths and the analysis-cache upgrade can't drift apart.
"""

from __future__ import annotations

import datetime
import json
from typing import Any

from bpp.exif_utils import get_date_with_source, read_exif_snapshot
from bpp.utils.json_utils import safe_json_loads


def date_fields(filepath: str) -> dict[str, str]:
    """The four date fields for *filepath* (see :mod:`bpp.exif_utils`)."""
    return _fields(*get_date_with_source(filepath))


def _fields(dt: datetime.datetime, source: str) -> dict[str, str]:
    return {
        "date": dt.isoformat(),
        "date_day": dt.strftime("%Y-%m-%d"),
        "date_month": dt.strftime("%Y-%m"),
        "date_source": source,
    }


def upgrade_cached_result(result: dict[str, Any], filepath: str) -> tuple[dict[str, Any], bool]:
    """Bring an analysis-cache entry from before v45 up to date.

    Entries without ``date_source`` were dated by the old IFD0-only read.
    Returning them as they are would write the old date back over the
    corrected one on the next analyze, so their date fields are read
    again, and the exposure fields the old read missed are added to
    ``exif_json`` (stored keys keep their values). Current entries come
    back unchanged. Returns ``(result, changed)``.
    """
    if "date_source" in result:
        return result, False
    snap = read_exif_snapshot(filepath)  # one open for the date and the details
    if snap is not None and snap.taken is not None:
        upgraded = {**result, **_fields(*snap.taken)}
    else:
        upgraded = {**result, **date_fields(filepath)}
    if snap is not None and not result.get("is_video"):
        old = safe_json_loads(result.get("exif_json"), expected_type=dict, context="exif_json")
        merged = {**snap.meta, **(old or {})}
        if merged:
            upgraded["exif_json"] = json.dumps(merged)
    return upgraded, True
