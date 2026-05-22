"""Deprecation alias helpers — spec 021.

This module is a placeholder created in spec 021 Phase 1 (T004). The
actual helper implementations (``resolve_alias``, ``_emit_warning``,
``_quiet_flag_present``) land in T008 per the plan at
``specs/021-cli-vocabulary-consistency/plan.md`` and the contract at
``specs/021-cli-vocabulary-consistency/contracts/cli-options.md``.

Spec 021 mandates that the CLI option ``--channel <alias>`` (deprecated
in 0.6.2, removed in 0.7.0) be received alongside the canonical
``--department <alias>`` form and that the helpers in this module
resolve the pair into a single ``alias`` string, emitting a one-line
stderr deprecation warning when the deprecated form is used.
"""

from __future__ import annotations

import os
import sys

import typer


def resolve_alias(
    *,
    department: str | None,
    channel: str | None,
    new_flag: str = "--department",
    old_flag: str = "--channel",
    removal_version: str = "0.7.0",
) -> str:
    """Resolve the department alias from --department / --channel pair.

    Args:
        department: Value from the canonical --department option.
        channel: Value from the deprecated --channel alias.
        new_flag: Canonical flag name (for messages).
        old_flag: Deprecated flag name (for messages).
        removal_version: Release in which old_flag is removed.

    Returns:
        The resolved alias string.

    Raises:
        typer.BadParameter: If neither option was provided.
        typer.Exit: With code=2, if both options were provided.
    """
    if department is not None and channel is not None:
        message = (
            f"Error: Conflicting options: {old_flag} is the deprecated "
            f"alias for {new_flag}; pass only one."
        )
        sys.stderr.write(message + "\n")
        raise typer.Exit(code=2)
    if department is not None:
        return department
    if channel is not None:
        _emit_warning(
            old_flag=old_flag, new_flag=new_flag, removal=removal_version
        )
        return channel
    raise typer.BadParameter(
        f"Either {new_flag} or (deprecated) {old_flag} is required."
    )


def _emit_warning(*, old_flag: str, new_flag: str, removal: str) -> None:
    """Write deprecation warning to stderr unless suppressed."""
    if os.environ.get("TUBE_SCOUT_NO_DEPRECATION_WARN") == "1":
        return
    if _quiet_flag_present():
        return
    sys.stderr.write(
        f"{old_flag} is deprecated; use {new_flag} instead. "
        f"Removal scheduled for {removal}.\n"
    )


def _quiet_flag_present() -> bool:
    """Return True if --quiet appears in sys.argv[1:]."""
    return "--quiet" in sys.argv[1:]
