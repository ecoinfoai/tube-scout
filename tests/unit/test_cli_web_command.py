"""Spec 023 quickstart §5 — ``tube-scout web start`` command surface.

The admin web UI quickstart instructs operators to launch the Starlette
app via ``tube-scout web start``. Before this wave the CLI exposed only
the ``uvicorn --factory tube_scout.web.app:create_app`` invocation; the
``web`` subcommand was absent and operators following the quickstart hit
``Error: No such command 'web'``. This module locks in the command
surface and the ``uvicorn`` invocation contract.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from tube_scout.cli.main import app


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_web_command_group_registered(runner: CliRunner) -> None:
    """Top-level ``tube-scout --help`` must advertise the ``web`` group.

    Operators following ``specs/023-reuse-algorithm-trust/quickstart.md``
    §5 expect ``tube-scout web start`` to exist. The group is registered
    next to ``admin``/``reuse``/``content``.
    """
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    # The Typer help line for the registered subcommand carries the name.
    assert "web" in result.output


def test_web_start_invokes_uvicorn_with_factory(runner: CliRunner) -> None:
    """``tube-scout web start`` shells out to ``uvicorn`` with --factory.

    The admin web UI is wired as a Starlette factory at
    ``tube_scout.web.app:create_app``. The CLI launcher must call
    ``uvicorn.run`` (the in-process API — not a subprocess) with
    ``factory=True`` so each worker gets a fresh app instance.
    """
    with patch("tube_scout.cli.web.uvicorn") as mock_uvicorn:
        result = runner.invoke(app, ["web", "start"])

    assert result.exit_code == 0, result.output
    mock_uvicorn.run.assert_called_once()
    kwargs = mock_uvicorn.run.call_args.kwargs
    # The factory path is the spec 008 canonical one.
    args = mock_uvicorn.run.call_args.args
    target = args[0] if args else kwargs.get("app")
    assert target == "tube_scout.web.app:create_app"
    assert kwargs.get("factory") is True


def test_web_start_default_host_and_port(runner: CliRunner) -> None:
    """Defaults follow the quickstart §5 (127.0.0.1:8765).

    Operators copy-paste ``tube-scout web start`` and then open
    ``http://localhost:8765/admin/login``; the host/port defaults are
    therefore load-bearing for the documented walkthrough.
    """
    with patch("tube_scout.cli.web.uvicorn") as mock_uvicorn:
        result = runner.invoke(app, ["web", "start"])

    assert result.exit_code == 0, result.output
    kwargs = mock_uvicorn.run.call_args.kwargs
    assert kwargs.get("host") == "127.0.0.1"
    assert kwargs.get("port") == 8765


def test_web_start_overrides_host_and_port(runner: CliRunner) -> None:
    """``--host`` and ``--port`` flags must override the defaults."""
    with patch("tube_scout.cli.web.uvicorn") as mock_uvicorn:
        result = runner.invoke(
            app,
            ["web", "start", "--host", "0.0.0.0", "--port", "9000"],
        )

    assert result.exit_code == 0, result.output
    kwargs = mock_uvicorn.run.call_args.kwargs
    assert kwargs.get("host") == "0.0.0.0"
    assert kwargs.get("port") == 9000
