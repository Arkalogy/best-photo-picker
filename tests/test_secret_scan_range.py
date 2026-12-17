"""``scripts/secret-scan.sh --range``: the scan CI runs on a pull request."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    not (shutil.which("gitleaks") and shutil.which("git")), reason="gitleaks isn't installed"
)


@pytest.fixture
def repo(tmp_path):
    """A repository with this one's scan script and rules, and one commit."""

    def git(*args: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        cmd = ["git", *identity, "-c", "core.hooksPath=/dev/null", *args]
        return subprocess.run(
            cmd, cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(name: str, text: str) -> str:
        (tmp_path / name).write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", name)
        return git("rev-parse", "HEAD")

    def scan(commits: str) -> int:
        script = tmp_path / "scripts" / "secret-scan.sh"
        return subprocess.run([str(script), "--range", commits], cwd=tmp_path).returncode

    git("init", "-q")
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "secret-scan.sh", tmp_path / "scripts")
    shutil.copy(ROOT / ".gitleaks.toml", tmp_path)
    return commit, scan


def _secret() -> str:
    # Put together here, so this file holds nothing a scan would report.
    return "aws_key = '" + "AKIA" + "Z7QXW3LMNBVR5T2K" + "'\n"


def test_a_secret_in_the_range_fails_even_if_a_later_commit_removes_it(repo):
    commit, scan = repo
    base = commit("a.py", "x = 1\n")
    commit("b.py", _secret())
    commit("b.py", "y = 2\n")
    assert scan(f"{base}..HEAD") != 0


def test_clean_commits_pass_and_older_ones_are_not_scanned(repo):
    commit, scan = repo
    base = commit("old.py", _secret())
    commit("new.py", "x = 1\n")
    assert scan(f"{base}..HEAD") == 0


def test_an_unknown_commit_is_an_error_not_a_pass(repo):
    commit, scan = repo
    commit("a.py", "x = 1\n")
    assert scan("0123456789012345678901234567890123456789..HEAD") != 0
