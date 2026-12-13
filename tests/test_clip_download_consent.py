"""The smart search (CLIP) model is about 600 MB from huggingface.co. The
app must never fetch it until the owner says yes, and must remember the
answer: "download" is kept as a consent record, "skip" turns the Smart
search switch (``model_clip``) off. Files already on disk need no
consent, since nothing is downloaded.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from bpp.scoring.model_manifest import ModelEntry

_CLIP_ID = "openai_clip_vit_b32_onnx"


_FILES = (
    ("CLIP visual encoder", "clip-visual.onnx", 336, "huggingface.co"),
    ("CLIP text encoder", "clip-text.onnx", 242, "huggingface.co"),
    ("CLIP BPE vocabulary", "clip-vocab.txt.gz", 1.3, "openaipublic.azureedge.net"),
)


def _clip_entries(tmp_path, *, present: bool | set[str]) -> list[ModelEntry]:
    """The smart search files; *present* is all, none, or a set of names."""
    out = []
    for name, filename, size_mb, host in _FILES:
        path = tmp_path / filename
        if present is True or (isinstance(present, set) and name in present):
            path.write_bytes(b"x")
        out.append(
            ModelEntry(
                name=name,
                path=path,
                url=f"https://{host}/{filename}",
                sha256="0" * 64,
                size_mb=size_mb,
                host=host,
                legal_entry_id=_CLIP_ID,
            )
        )
    return out


@pytest.fixture
def app(tmp_path, monkeypatch):
    from bpp.web.app import create_app

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    lib = tmp_path / "lib"
    lib.mkdir()
    app = create_app(workdir=str(lib), library_path=str(lib))
    app.config["TESTING"] = True
    ctx = app.extensions["bpp"]
    monkeypatch.setattr(ctx, "load_analysis_if_needed", lambda: [{"x": 1}])
    # Never start the real worker: it would fetch the model itself.
    monkeypatch.setattr(ctx.clip_worker, "start", lambda *a, **k: True)
    return app


@pytest.fixture
def clip_missing(tmp_path):
    with patch(
        "bpp.scoring.model_manifest.all_models",
        return_value=_clip_entries(tmp_path, present=False),
    ):
        yield


@pytest.fixture
def downloads(monkeypatch):
    """Record calls to the CLIP model download instead of fetching."""
    from bpp.scoring import clip_embed

    calls: list[int] = []
    monkeypatch.setattr(clip_embed, "ensure_model", lambda: calls.append(1))
    monkeypatch.setattr("bpp.web.bp_clip.clip_is_available", lambda: False)
    return calls


def _setting(app, key):
    from bpp.db.settings import get_setting

    return get_setting(app.extensions["bpp"].get_conn(), key)


# ── POST /api/v1/clip/extract: the server-side gate ──────────────────


def test_extract_refuses_to_download_without_consent(app, clip_missing, downloads):
    resp = app.test_client().post("/api/v1/clip/extract")
    assert resp.status_code == 409
    body = resp.get_json()
    assert body["code"] == "consent_needed"
    assert downloads == []


def test_extract_downloads_once_consent_is_recorded(app, clip_missing, downloads):
    client = app.test_client()
    assert (
        client.post("/api/v1/clip/download-consent", json={"choice": "download"}).status_code == 200
    )
    resp = client.post("/api/v1/clip/extract")
    assert resp.status_code == 202
    assert downloads == [1]


def test_extract_needs_no_consent_when_the_files_are_on_disk(app, tmp_path, monkeypatch):
    monkeypatch.setattr("bpp.web.bp_clip.clip_is_available", lambda: True)
    with patch(
        "bpp.scoring.model_manifest.all_models",
        return_value=_clip_entries(tmp_path, present=True),
    ):
        resp = app.test_client().post("/api/v1/clip/extract")
    assert resp.status_code == 202


# ── /api/v1/clip/download-consent ────────────────────────────────────


def test_consent_state_lists_size_host_and_purpose(app, clip_missing):
    body = app.test_client().get("/api/v1/clip/download-consent").get_json()
    assert body["needs_consent"] is True
    assert body["consent"] is None
    assert body["enabled"] is True
    assert body["total_mb"] == pytest.approx(579.3)
    assert {f["host"] for f in body["files"]} == {
        "huggingface.co",
        "openaipublic.azureedge.net",
    }
    assert [f["name"] for f in body["files"]] == [
        "CLIP visual encoder",
        "CLIP text encoder",
        "CLIP BPE vocabulary",
    ]


def test_download_choice_is_remembered(app, clip_missing):
    client = app.test_client()
    resp = client.post("/api/v1/clip/download-consent", json={"choice": "download"})
    assert resp.status_code == 200
    assert _setting(app, "clip_download_consent") == "granted"
    body = client.get("/api/v1/clip/download-consent").get_json()
    assert body["needs_consent"] is False
    assert body["consent"] == "granted"


def test_skip_choice_turns_smart_search_off_and_is_remembered(app, clip_missing):
    client = app.test_client()
    resp = client.post("/api/v1/clip/download-consent", json={"choice": "skip"})
    assert resp.status_code == 200
    assert _setting(app, "model_clip") == "false"
    assert _setting(app, "clip_download_consent") == "declined"
    body = client.get("/api/v1/clip/download-consent").get_json()
    assert body["enabled"] is False
    assert body["consent"] == "declined"


def test_skip_after_a_download_yes_withdraws_the_consent(app, clip_missing, downloads):
    client = app.test_client()
    client.post("/api/v1/clip/download-consent", json={"choice": "download"})
    client.post("/api/v1/clip/download-consent", json={"choice": "skip"})
    assert client.post("/api/v1/clip/extract").status_code == 409
    assert downloads == []


def test_consent_choice_must_be_download_or_skip(app):
    resp = app.test_client().post("/api/v1/clip/download-consent", json={"choice": "maybe"})
    assert resp.status_code == 400


def test_no_consent_needed_when_the_files_are_on_disk(app, tmp_path):
    with patch(
        "bpp.scoring.model_manifest.all_models",
        return_value=_clip_entries(tmp_path, present=True),
    ):
        body = app.test_client().get("/api/v1/clip/download-consent").get_json()
    assert body["needs_consent"] is False
    assert body["files"] == []


# ── Analyze's search-index phase and search itself ───────────────────


def test_analyze_search_phase_skips_the_download_without_consent(app, clip_missing, monkeypatch):
    from bpp.scoring import clip_embed
    from bpp.web.analyze_phases import run_clip_phase

    calls: list[int] = []
    monkeypatch.setattr(clip_embed, "ensure_model", lambda: calls.append(1))
    monkeypatch.setattr(clip_embed, "is_available", lambda: True)
    conn = app.extensions["bpp"].get_conn()
    computed = run_clip_phase(conn, [{"filepath": "a.jpg"}], emit=lambda m: None, cancel_event=None)
    assert computed == 0
    assert calls == []


def test_search_never_loads_the_text_model_without_consent(app, clip_missing, monkeypatch):
    from bpp.web import bp_search

    calls: list[str] = []
    monkeypatch.setattr(bp_search, "compute_text_embedding", lambda q: calls.append(q))
    ctx = app.extensions["bpp"]
    monkeypatch.setattr(ctx, "load_clip_embeddings", lambda: {1: [0.0]})
    assert bp_search._semantic_search(ctx.get_conn(), ctx, "beach") == []
    assert calls == []


def test_search_skips_the_text_model_when_nothing_is_indexed(app, tmp_path, monkeypatch):
    from bpp.web import bp_search

    calls: list[str] = []
    monkeypatch.setattr(bp_search, "compute_text_embedding", lambda q: calls.append(q))
    ctx = app.extensions["bpp"]
    monkeypatch.setattr(ctx, "load_clip_embeddings", lambda: {})
    with patch(
        "bpp.scoring.model_manifest.all_models",
        return_value=_clip_entries(tmp_path, present=True),
    ):
        assert bp_search._semantic_search(ctx.get_conn(), ctx, "beach") == []
    assert calls == []


# ── The Analyze prompt's list ────────────────────────────────────────


def test_pending_list_names_each_models_kind(app, clip_missing):
    body = app.test_client().get("/api/v1/models/pending").get_json()
    assert {m["kind"] for m in body["models"]} == {"semantic_search"}


def test_pending_list_leaves_out_smart_search_when_it_is_switched_off(app, clip_missing):
    client = app.test_client()
    client.post("/api/v1/clip/download-consent", json={"choice": "skip"})
    body = client.get("/api/v1/models/pending").get_json()
    assert body["models"] == []
    assert body["total_mb"] == 0


# ── Upgrading users: the model is already here ───────────────────────
# Someone who downloaded the visual encoder before this prompt existed
# said yes to smart search back then. Their search and new imports'
# indexing must keep working: fetching the text encoder on the first
# search is part of the feature they already have.


@pytest.fixture
def visual_only(tmp_path):
    with patch(
        "bpp.scoring.model_manifest.all_models",
        return_value=_clip_entries(tmp_path, present={"CLIP visual encoder"}),
    ):
        yield


def test_upgrade_keeps_indexing_new_imports(app, visual_only, monkeypatch):
    monkeypatch.setattr("bpp.web.bp_clip.clip_is_available", lambda: True)
    assert app.test_client().post("/api/v1/clip/extract").status_code == 202


def test_upgrade_is_not_asked_again(app, visual_only):
    body = app.test_client().get("/api/v1/clip/download-consent").get_json()
    assert body["needs_consent"] is False


def test_upgrade_keeps_search(app, visual_only, monkeypatch):
    from bpp.web import bp_search

    calls: list[str] = []
    monkeypatch.setattr(bp_search, "compute_text_embedding", lambda q: calls.append(q))
    ctx = app.extensions["bpp"]
    monkeypatch.setattr(ctx, "load_clip_embeddings", lambda: {1: [0.0]})
    bp_search._semantic_search(ctx.get_conn(), ctx, "beach")
    assert calls == ["beach"]


def test_upgrade_analysis_still_indexes(app, visual_only, monkeypatch):
    from bpp.scoring import clip_embed
    from bpp.web.analyze_phases import run_clip_phase

    calls: list[int] = []
    monkeypatch.setattr(clip_embed, "ensure_model", lambda: calls.append(1))
    monkeypatch.setattr(clip_embed, "is_available", lambda: True)
    monkeypatch.setattr("bpp.db.photos.get_photo_id_map_by_paths", lambda conn, paths: {})
    conn = app.extensions["bpp"].get_conn()
    run_clip_phase(conn, [], emit=lambda m: None, cancel_event=None)
    assert calls == [1]


def test_an_explicit_skip_still_blocks_the_text_model(app, visual_only, monkeypatch):
    from bpp.web import bp_search

    client = app.test_client()
    client.post("/api/v1/clip/download-consent", json={"choice": "skip"})
    calls: list[str] = []
    monkeypatch.setattr(bp_search, "compute_text_embedding", lambda q: calls.append(q))
    ctx = app.extensions["bpp"]
    monkeypatch.setattr(ctx, "load_clip_embeddings", lambda: {1: [0.0]})
    assert bp_search._semantic_search(ctx.get_conn(), ctx, "beach") == []
    assert calls == []


# ── Settings → Models: an explicit Download click is a yes ───────────


@pytest.mark.parametrize(("legal_id", "expected"), [(_CLIP_ID, "granted"), ("opencv_yunet", None)])
def test_models_picker_download_records_the_yes(app, tmp_path, legal_id, expected):
    from bpp.web import bp_models, download_gates, model_download_jobs

    started: list[str] = []
    with (
        patch.object(
            bp_models,
            "_model_path_url_sha",
            return_value=(str(tmp_path / "m.onnx"), "https://x/y", None),
        ),
        patch.object(download_gates, "resolve_legal_id", return_value=legal_id),
        patch.object(download_gates, "enforce_download_status_gate"),
        patch.object(download_gates, "enforce_download_license_gate"),
        patch.object(
            model_download_jobs,
            "start",
            side_effect=lambda key, label, work: (
                (started.append(key), None)[1]
                or (type("J", (), {"to_dict": lambda self: {"job": key}})(), True)
            ),
        ),
    ):
        resp = app.test_client().post("/api/v1/models/redownload", json={"name": "CLIP visual"})
    assert resp.status_code == 202
    assert started
    assert _setting(app, "clip_download_consent") == expected


# ── Consent already settled: the Analyze prompt doesn't offer it again ──


def test_pending_list_leaves_out_smart_search_once_the_owner_said_yes(app, clip_missing):
    client = app.test_client()
    client.post("/api/v1/clip/download-consent", json={"choice": "download"})
    body = client.get("/api/v1/models/pending").get_json()
    assert body["models"] == []


def test_pending_list_leaves_out_smart_search_for_an_upgrader(app, visual_only):
    # Only the text model is missing: an earlier yes, nothing to ask.
    body = app.test_client().get("/api/v1/models/pending").get_json()
    assert body["models"] == []


# ── The Documents smart album is another way to the text model ───────


@pytest.fixture
def indexed(monkeypatch):
    """One photo with a CLIP vector; record text-model loads."""
    import numpy as np

    from bpp.scoring import clip_embed

    calls: list[str] = []
    monkeypatch.setattr(
        "bpp.db.clip.load_clip_matrix", lambda conn: ([1], np.ones((1, 512), np.float32))
    )
    monkeypatch.setattr(clip_embed, "compute_text_embedding", lambda q: calls.append(q))
    return calls


@pytest.mark.parametrize("answer", ["skip", None])
def test_documents_album_never_loads_the_text_model_unapproved(app, tmp_path, indexed, answer):
    from bpp.db.smart_album_document import _refresh_document_album
    from bpp.db.smart_album_queries import _get_document_ids

    client = app.test_client()
    if answer:
        client.post("/api/v1/clip/download-consent", json={"choice": answer})
    conn = app.extensions["bpp"].get_conn()
    # Nothing on disk: neither an earlier yes nor a new one.
    with patch(
        "bpp.scoring.model_manifest.all_models",
        return_value=_clip_entries(tmp_path, present=False),
    ):
        assert _get_document_ids(conn, {}) == []
        _refresh_document_album(conn)
    assert indexed == []


def test_documents_album_after_a_skip_with_the_visual_model_on_disk(app, visual_only, indexed):
    from bpp.db.smart_album_queries import _get_document_ids

    app.test_client().post("/api/v1/clip/download-consent", json={"choice": "skip"})
    assert _get_document_ids(app.extensions["bpp"].get_conn(), {}) == []
    assert indexed == []


def test_documents_album_still_works_when_approved(app, visual_only, indexed):
    from bpp.db.smart_album_queries import _get_document_ids

    app.test_client().post("/api/v1/clip/download-consent", json={"choice": "download"})
    _get_document_ids(app.extensions["bpp"].get_conn(), {})
    assert len(indexed) == 1
