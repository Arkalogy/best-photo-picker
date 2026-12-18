"""Scores cached while a scoring model's license was not accepted are
made again once it is, and a new install's first import downloads
nothing."""

from __future__ import annotations

import os

import pytest
from PIL import Image

from bpp.scoring import aggregate
from bpp.scoring import score_cache_license as scl

pytestmark = pytest.mark.no_preaccept_permissive


def _stale(cached, toggles=None) -> bool:
    return scl.is_stale(cached, scl.take_marks(cached), toggles)


@pytest.fixture
def new_install(tmp_path, monkeypatch):
    """No accepted licenses and no model files."""
    log_path = tmp_path / "acceptance.jsonl"
    monkeypatch.setenv("BPP_ACCEPTANCE_LOG_PATH", str(log_path))
    monkeypatch.setenv("BPP_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("BPP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    scl._reset_for_tests()
    yield log_path
    scl._reset_for_tests()


def _accept_attribution_bundle(log_path) -> None:
    from bpp.registry.acceptance_log import AcceptanceRow, append_row
    from bpp.registry.attribution_bundle import is_attribution_entry
    from bpp.registry.model_registry import iter_entries

    for entry in [e for e in iter_entries() if is_attribution_entry(e)]:
        append_row(
            AcceptanceRow(
                model_id=entry.id,
                model_sha256="",
                ack_text_version=entry.ack_text_version,
                ack_text_sha256=entry.ack_text_sha256,
                use_context_text_version="",
                use_context_text_sha256="",
                use_context_at_acceptance="personal",
                separate_rights_asserted=False,
                terms_url=entry.terms_url,
                terms_permalink_url=entry.terms_permalink_url or "",
                terms_retrieved_at=entry.terms_retrieved_at,
                accepted_at="2026-01-01T00:00:00+00:00",
                source_of_rights_note="",
                checkbox_responses={"permissive_attribution_acknowledged": True},
                event="accept",
            ),
            path=log_path,
        )


def test_a_new_install_has_the_scoring_models_refused(new_install):
    blocked = scl.blocked_scoring_models()
    assert "opencv_yunet" in blocked
    assert "mediapipe_face_landmarker" in blocked
    # People, smart search and object removal never score a photo.
    not_scoring = {"sface_yunet", "openai_clip_vit_b32_onnx", "lama_inpaint_research"}
    assert not (blocked & not_scoring), sorted(blocked & not_scoring)


def test_accepting_the_licenses_unblocks_the_scoring_models(new_install):
    before = scl.blocked_scoring_models()
    _accept_attribution_bundle(new_install)
    after = scl.blocked_scoring_models()
    assert "opencv_yunet" in before - after, sorted(before - after)


def test_an_unstamped_score_is_kept_while_no_face_detector_may_load(new_install):
    cached = {"face_count": 0}
    assert _stale(cached) is False
    assert cached == {"face_count": 0}


def test_an_unstamped_faceless_score_is_made_again_once_faces_may_load(new_install):
    """A score cached by an older version carries no mark: it may be a
    first import scored before the licenses were accepted."""
    _accept_attribution_bundle(new_install)
    assert _stale({"face_count": 0}) is True
    assert _stale({"face_count": 2}) is False, "faces were found: the models ran"
    restamped = scl.with_license_stamp({"face_count": 0}, scl.blocked_scoring_models())
    assert _stale(restamped) is False, "made again once, not on every analyze"


def test_the_stamp_never_reaches_the_caller(new_install):
    cached = scl.with_license_stamp({"face_count": 0}, scl.blocked_scoring_models())
    assert cached[scl.STAMP_KEY], "a new install has refused models to record"
    assert _stale(cached) is False
    assert scl.STAMP_KEY not in cached


@pytest.fixture
def scored_calls(tmp_path, monkeypatch):
    """One photo, a cache, and a stand-in scorer that counts its calls."""
    photo = tmp_path / "a.jpg"
    Image.new("RGB", (10, 10), (200, 10, 10)).save(str(photo), "JPEG")
    db_path = str(tmp_path / "analysis_cache.db")
    aggregate.init_analysis_db(db_path)
    calls: list[str] = []

    def fake_analyze(filepath, *_args, **_kw):
        calls.append(filepath)
        return {"filepath": filepath, "face_count": len(calls), "date_source": "exif"}

    monkeypatch.setattr(aggregate, "analyze_single_image", fake_analyze)
    return (str(photo), 1024, db_path), calls


def test_scores_from_before_acceptance_are_made_again_after_it(new_install, scored_calls):
    args, calls = scored_calls
    first = aggregate.process_one(args)
    assert scl.STAMP_KEY not in first
    again = aggregate.process_one(args)
    assert len(calls) == 1, "nothing changed: the cached score is used"
    assert again == first

    _accept_attribution_bundle(new_install)

    rescored = aggregate.process_one(args)
    assert len(calls) == 2, "the licenses were accepted: the photo is scored again"
    assert rescored["face_count"] == 2
    aggregate.process_one(args)
    assert len(calls) == 2, "the new score is cached"


def test_a_first_import_on_a_new_install_downloads_nothing(new_install, tmp_path, monkeypatch):
    import urllib.request

    from bpp.db.connection import init_db
    from bpp.web import analyze_finalize
    from bpp.web.import_worker import ImportWorker

    root = tmp_path / "library"
    for d in ("photos", "data", "cache", "logs"):
        (root / d).mkdir(parents=True)
    src = tmp_path / "source"
    src.mkdir()
    for i in range(2):
        Image.new("RGB", (64, 64), (i * 90, 80, 40)).save(str(src / f"img_{i}.jpg"), "JPEG")
    workdir = str(root / "data")
    conn = init_db(os.path.join(workdir, "photopicker.db"))

    fetched: list[str] = []

    def no_network(url, *_a, **_kw):
        fetched.append(getattr(url, "full_url", url))
        raise AssertionError(f"network request during a new install's import: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    monkeypatch.setattr(analyze_finalize, "finalize_import_in_worker", lambda ctx: None)

    worker = ImportWorker()
    events: list[dict] = []
    monkeypatch.setattr(worker, "_emit", events.append)
    worker._do_import(conn, str(src), str(root), workdir, {}, [".jpg"], None)

    assert fetched == []
    assert not [e for e in events if e.get("type") == "error"], events
    scored = conn.execute(
        "SELECT COUNT(*) FROM photos WHERE aggregate_score IS NOT NULL"
    ).fetchone()[0]
    assert scored == 2, events


@pytest.fixture
def model_files(tmp_path, monkeypatch):
    """Every built-in model file moved to an empty folder. Returns a
    function that puts one model's file there, as a download would."""
    import dataclasses

    from bpp.scoring.model_lifecycle import (
        ModelRegistry,
        declared_legal_id,
        ensure_builtin_model_files_registered,
    )

    ensure_builtin_model_files_registered()
    folder = tmp_path / "model-files"
    folder.mkdir()
    moved = {}
    for i, (name, entry) in enumerate(ModelRegistry._entries.items()):
        moved[name] = dataclasses.replace(
            entry, path=str(folder / f"{i}.bin"), legal_id=declared_legal_id(entry), reset=_noop
        )
    monkeypatch.setattr(ModelRegistry, "_entries", moved)

    def arrive(model_id: str) -> None:
        paths = [e.path for e in moved.values() if e.legal_id == model_id]
        assert paths, f"no file is registered for {model_id}"
        for path in paths:
            with open(path, "wb") as f:
                f.write(b"model")

    return arrive


def _noop() -> None:
    return None


def _with_toggles(args, **toggles):
    return (*args, 0.5, toggles)


def test_a_score_made_while_a_download_failed_is_made_again_once_it_works(
    new_install, scored_calls, model_files
):
    args, calls = scored_calls
    _accept_attribution_bundle(new_install)
    first = aggregate.process_one(_with_toggles(args, model_yunet=False))  # its download failed
    assert scl.MISSING_KEY not in first, "the mark is for the cache, not the caller"
    aggregate.process_one(_with_toggles(args))
    assert len(calls) == 1, "the model is still missing: scoring again would change nothing"

    model_files("opencv_yunet")

    rescored = aggregate.process_one(_with_toggles(args))
    assert len(calls) == 2, "the download worked: the photo is scored with the model"
    assert rescored["face_count"] == 2
    aggregate.process_one(_with_toggles(args))
    assert len(calls) == 2, "the new score is cached"


@pytest.mark.parametrize(
    ("model_id", "switch"),
    [
        ("mediapipe_pose_landmarker_lite", "model_pose"),  # a helper model
        ("mediapipe_blazeface_full_range", "model_blazeface_fr"),  # a detector
        ("ultralytics_yolov11n_pets", "model_pets"),  # a scorer
    ],
)
@pytest.mark.parametrize("why", [scl.STAMP_KEY, scl.MISSING_KEY])
def test_a_model_that_is_switched_off_makes_no_score_stale(
    new_install, model_files, monkeypatch, model_id, switch, why
):
    """Accepting the license of (or downloading) a model the user has
    switched off must not score the library again; switching it on does."""
    monkeypatch.setattr(scl, "_refused", lambda: (frozenset(), True))  # all accepted
    model_files(model_id)
    marks = {scl.STAMP_KEY: [], scl.MISSING_KEY: [], why: [model_id]}
    assert scl.is_stale({"face_count": 1}, marks, {switch: False}) is False
    assert scl.is_stale({"face_count": 1}, marks, {switch: True}) is True


def test_correcting_a_cached_date_keeps_the_marks(
    new_install, scored_calls, model_files, monkeypatch
):
    args, _calls = scored_calls
    aggregate.process_one(args)
    monkeypatch.setattr(aggregate, "upgrade_cached_result", lambda cached, _fp: (cached, True))
    again = aggregate.process_one(args)
    assert scl.STAMP_KEY not in again
    monkeypatch.undo()
    key = aggregate._cache_key(args[0])
    saved = aggregate._get_cached(args[2], *key)
    assert "opencv_yunet" in saved[scl.STAMP_KEY], "the saved score forgot what it lacks"


def test_a_model_still_switched_off_is_not_forgotten_by_a_rescore(tmp_path, monkeypatch):
    """Two downloads failed; both files arrive while one model is off. The
    rescore for the other kept no mark for it, so switching it on later
    reused the score made without it."""
    photo = tmp_path / "photo.jpg"
    Image.new("RGB", (16, 16), "red").save(photo)
    db = str(tmp_path / "cache.db")
    aggregate.init_analysis_db(db)
    missing = {"mediapipe_pose_landmarker_lite", "ultralytics_yolov11n_pets"}
    calls: list[dict] = []
    monkeypatch.setattr(scl, "_refused", lambda: (frozenset(), True))
    monkeypatch.setattr(
        scl,
        "_missing_models",
        lambda ids=None: frozenset(missing if ids is None else missing & ids),
    )

    def scorer(path, _side, _confidence, toggles, **_kw):
        calls.append(dict(toggles))
        return {"filepath": path, "date_source": "exif", "pose": toggles["model_pose"]}

    monkeypatch.setattr(aggregate, "analyze_single_image", scorer)

    def run(pose: bool, pets: bool):
        toggles = {"model_pose": pose, "model_pets": pets}
        return aggregate.process_one((str(photo), 1024, db, 0.5, toggles))

    run(False, False)
    missing.clear()
    run(False, True)
    assert run(True, True)["pose"] is True
    assert len(calls) == 3, calls
    assert run(True, True)["pose"] is True and len(calls) == 3, "then it is cached"
