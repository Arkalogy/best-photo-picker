"""What the app offers when faces can't be grouped: the install when its
packages are missing, else the license that is in the way. The install
itself needs no compiler."""

from __future__ import annotations

import pytest

from bpp.scoring import face_cluster, face_embed, face_recognition_loader
from bpp.web import bp_install, install_status
from bpp.web.install_specs import INSTALLABLE_PACKAGES


@pytest.fixture
def computer(monkeypatch):
    """Sets what this computer has; returns the resulting install state."""

    def state(*, scipy: bool, license_accepted: bool) -> dict:
        monkeypatch.setattr(install_status, "_facts_cache", None)
        monkeypatch.setattr(bp_install, "_pip_available", lambda: True)
        monkeypatch.setattr(face_cluster, "can_group", lambda: scipy)
        monkeypatch.setattr(face_recognition_loader, "looks_installed", lambda: False)
        monkeypatch.setattr(
            "bpp.registry.policy.is_load_blocked", lambda _model: not license_accepted
        )
        monkeypatch.setattr("bpp.scoring.face_embed_sface_runtime._SFACE_AVAILABLE", None)
        return install_status.install_state()

    return state


@pytest.mark.parametrize("license_accepted", [True, False])
def test_the_install_is_offered_while_its_packages_are_missing(computer, license_accepted):
    state = computer(scipy=False, license_accepted=license_accepted)
    assert state["face_packages_missing"] and state["face_installable"]
    assert state["face_recognition_available"] is False
    assert face_embed.is_available() is False


def test_an_unaccepted_license_asks_for_that_not_an_install(computer):
    state = computer(scipy=True, license_accepted=False)
    assert state["face_license_needed"] is True
    assert (state["face_packages_missing"], state["face_installable"]) == (False, False)


def test_nothing_is_offered_when_faces_can_be_grouped(computer):
    state = computer(scipy=True, license_accepted=True)
    assert state["face_recognition_available"] is True
    assert not state["face_license_needed"] and not state["face_installable"]


def test_accepting_the_license_shows_at_once(computer):
    # The answer is kept a few seconds; a new acceptance isn't held back.
    from unittest.mock import patch

    computer(scipy=True, license_accepted=False)
    with patch("bpp.registry.policy.is_load_blocked", return_value=False):
        assert install_status.install_state()["face_recognition_available"] is True


def test_the_in_app_install_matches_the_faces_extra_and_needs_no_compiler():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    extras = tomllib.loads((root / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]
    assert INSTALLABLE_PACKAGES["faces"] == extras["faces"]
    assert not any("dlib" in s or "face_recognition" in s for s in extras["faces"])


def test_an_install_waiting_for_the_restart_is_not_ready_yet(monkeypatch):
    import sys

    from bpp.scoring import install_hold

    for name in [m for m in sys.modules if m.partition(".")[0] == "scipy"]:
        monkeypatch.delitem(sys.modules, name)
    assert face_cluster.can_group() is True
    monkeypatch.setattr(install_hold, "_held", {"scipy": "faces"})
    assert face_cluster.can_group() is False
