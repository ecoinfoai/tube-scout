"""Argv contract tests for ``tube-scout reuse export`` (spec 024 T038 RED).

Contract: ``specs/024-reuse-enrichment-cleanup/contracts/reuse_export_cli.md``.

These cases poke only the typer argv parser — the heavy export path is
not exercised. The RED expectation is that the ``reuse export`` command
is not yet wired in, so every invocation either crashes with a "no
such command" error (Typer exit code 2) or runs but produces nothing.
"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from tube_scout.cli.main import app


def _runner() -> CliRunner:
    """Construct a runner that tolerates the mix_stderr kwarg removal."""
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


def test_argv_required_department_missing_exit_2() -> None:
    """``reuse export`` without ``--department`` must exit 2 (typer)."""
    result = _runner().invoke(app, ["reuse", "export"])
    assert result.exit_code == 2, (
        f"missing --department must exit 2; got {result.exit_code}, "
        f"output={result.output!r}"
    )


def test_argv_default_format_xlsx(tmp_path: Path) -> None:
    """``--format`` defaults to ``xlsx`` (boundary: department missing → exit 10)."""
    result = _runner().invoke(
        app,
        [
            "reuse",
            "export",
            "--department",
            "ghost",
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    # Department is absent → exit 10 per contract. The argv parser must
    # accept the call without complaining about a missing --format.
    assert result.exit_code == 10, (
        f"unknown department must exit 10; got {result.exit_code}, "
        f"output={result.output!r}"
    )


def test_argv_format_csv_with_sheet(tmp_path: Path) -> None:
    """``--format csv --sheet pair`` parses; department-missing → exit 10."""
    result = _runner().invoke(
        app,
        [
            "reuse",
            "export",
            "--department",
            "ghost",
            "--format",
            "csv",
            "--sheet",
            "pair",
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    assert result.exit_code == 10, (
        f"unknown department must exit 10; got {result.exit_code}, "
        f"output={result.output!r}"
    )


def test_argv_explicit_output_path(tmp_path: Path) -> None:
    """``--output`` is forwarded into the boundary; bad dept → exit 10."""
    out = tmp_path / "out.xlsx"
    result = _runner().invoke(
        app,
        [
            "reuse",
            "export",
            "--department",
            "ghost",
            "--output",
            str(out),
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    assert result.exit_code == 10, (
        f"unknown department must exit 10; got {result.exit_code}, "
        f"output={result.output!r}"
    )


def test_argv_invalid_format_value_exit_2(tmp_path: Path) -> None:
    """``--format`` only accepts ``xlsx`` or ``csv``; anything else exits 2."""
    result = _runner().invoke(
        app,
        [
            "reuse",
            "export",
            "--department",
            "nursing",
            "--format",
            "json",
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    assert result.exit_code == 2, (
        f"invalid --format must exit 2; got {result.exit_code}, "
        f"output={result.output!r}"
    )
