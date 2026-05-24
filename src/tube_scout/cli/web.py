"""Spec 023 quickstart §5 — ``tube-scout web start`` launcher.

The admin web UI lives at ``tube_scout.web.app:create_app`` (spec 008).
Operators following the spec 023 quickstart copy-paste ``tube-scout web
start`` to launch it and then open ``http://localhost:8765/admin/login``.
This module owns the thin Typer wrapper that shells the operator into
``uvicorn`` with the factory-aware invocation contract.

The launcher is deliberately *thin* — the Starlette factory, middleware
stack, and DB lifespan all live in :mod:`tube_scout.web.app`. The CLI's
sole job is converting operator-facing flags (``--host`` / ``--port``)
into the matching ``uvicorn.run`` keyword arguments.
"""

from __future__ import annotations

import uvicorn

import typer

__all__ = ["web_app"]

_FACTORY_TARGET = "tube_scout.web.app:create_app"

web_app = typer.Typer(
    help="Launch the admin web UI (spec 008 Starlette app).",
    no_args_is_help=True,
)


@web_app.command(name="start")
def start_command(
    host: str = typer.Option(
        "127.0.0.1",
        "--host",
        help="Interface to bind. Default: 127.0.0.1 (loopback).",
    ),
    port: int = typer.Option(
        8765,
        "--port",
        help="TCP port to bind. Default: 8765 (matches quickstart §5).",
    ),
    reload: bool = typer.Option(
        False,
        "--reload",
        help="Enable uvicorn auto-reload (dev only; do not use in prod).",
    ),
) -> None:
    """Launch the spec 008 admin web UI via ``uvicorn``.

    Args:
        host: Bind address. The default ``127.0.0.1`` matches the
            quickstart so ``http://localhost:8765/admin/login`` works
            out-of-the-box. Override to ``0.0.0.0`` for remote access.
        port: Listening port. The default ``8765`` matches the
            quickstart documentation.
        reload: Enable uvicorn's auto-reload watcher. Off by default
            because reload mode keeps a file watcher alive that breaks
            the WAL-checkpoint lifespan shutdown.

    The command never returns under normal operation — uvicorn owns the
    main thread until the operator sends ``Ctrl-C``.
    """
    uvicorn.run(
        _FACTORY_TARGET,
        host=host,
        port=port,
        factory=True,
        reload=reload,
    )
