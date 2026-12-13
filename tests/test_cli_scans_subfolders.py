"""ARK-1050: `bpp analyze` and `bpp run` (the Docker NAS recipe) read
subfolders by default, like the app; --no-recursive reads the top
folder only. Their own working and output folders are never input."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from bpp import commands
from bpp.cli import build_parser

JPEG = b"\xff\xd8\xff" + b"\x00" * 32


def _would_analyze(argv: list[str]) -> str:
    args = build_parser().parse_args(argv)
    args.extensions = ".jpg"
    with patch("bpp.commands.analyze.get_logger") as get_logger:
        fn = commands.do_run if args.command == "run" else commands.do_analyze
        assert fn(args) == 0
    return " ".join(str(c) for c in get_logger.return_value.method_calls)


@pytest.fixture()
def year_month(tmp_path):
    photos = tmp_path / "photos"
    (photos / "2024" / "06").mkdir(parents=True)
    (photos / "2024" / "06" / "a.jpg").write_bytes(JPEG)
    (photos / "2023").mkdir()
    (photos / "2023" / "b.jpg").write_bytes(JPEG)
    return photos


def test_analyze_reads_year_and_month_subfolders(tmp_path, year_month):
    logged = _would_analyze(
        ["analyze", "--input", str(year_month), "--out", str(tmp_path / "w"), "--dry-run"]
    )
    assert "Would analyze %d images', 2" in logged


def test_analyze_no_recursive_reads_only_the_top_folder(tmp_path, year_month):
    logged = _would_analyze(
        [
            "analyze",
            "--input",
            str(year_month),
            "--out",
            str(tmp_path / "w"),
            "--dry-run",
            "--no-recursive",
        ]
    )
    assert "No images found" in logged


def test_run_reads_subfolders_but_not_its_own_output(tmp_path, year_month):
    out = year_month / "best"
    out.mkdir()
    (out / "picked.jpg").write_bytes(JPEG)  # an earlier run's pick
    (out / ".workdir").mkdir()
    logged = _would_analyze(
        ["run", "--input", str(year_month), "--out", str(out), "--k", "5", "--dry-run"]
    )
    assert "Would analyze %d images', 2" in logged


def test_analyze_skips_a_workdir_inside_the_input(tmp_path, year_month):
    work = year_month / "work"
    (work / "cache").mkdir(parents=True)
    (work / "cache" / "x.jpg").write_bytes(JPEG)
    (work / "stray.jpg").write_bytes(JPEG)
    logged = _would_analyze(
        ["analyze", "--input", str(year_month), "--out", str(work), "--dry-run"]
    )
    assert "Would analyze %d images', 2" in logged


def test_run_does_not_reread_an_earlier_runs_output_by_another_name(tmp_path, year_month):
    old = year_month / "best-2023"
    (old / "selected").mkdir(parents=True)
    (old / "selected" / "001_a.jpg").write_bytes(JPEG)
    (old / "thumbnails").mkdir()
    (old / "thumbnails" / "001_a.jpg").write_bytes(JPEG)
    (old / "report.json").write_text("{}")
    (old / "report.csv").write_text("")
    logged = _would_analyze(
        ["run", "--input", str(year_month), "--out", str(tmp_path / "best"), "--dry-run"]
    )
    assert "Would analyze %d images', 2" in logged
